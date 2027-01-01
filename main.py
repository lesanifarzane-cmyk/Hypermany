"""Viva Signal Bot v7 entry point.

Quality-first architecture:
- dynamic high-liquidity Bybit universe
- one cached data bundle per symbol
- aligned 15-minute discovery scans
- independent Swing and Scalp engines
- local educational candidate lifecycle
- Supabase persistence only after closed-candle confirmation
"""
from __future__ import annotations

import json
import os
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

import pandas as pd

from analysis.models import SignalCandidate
from analysis.pattern_engine import candidate_pattern_doctrine_eligibility
from analysis.quality_engine import (
    approach_stage,
    detect_bundle,
    enrich_bundle_candidates,
    evaluate_confirmation,
    is_expired,
    is_invalidated,
    scan_bundle,
)
from bot.commands import start_command_listener
from bot.delivery_policy import (
    final_to_main_enabled, intermediate_results_enabled, policy_snapshot,
    stage_a_enabled,
)
from bot.messages_v7 import (
    CHAT_ID_EXECUTION,
    send_stage_a_watch,
    send_candidate_cancelled,
    send_confirmed,
    send_educational_setup,
    send_setup_update,
    send_message,
    send_startup_message,
    purge_candidate_alert_posts,
    purge_pro_watch_post,
    send_tp1_event,
    send_ladder_event,
    send_reentry_note,
    send_trailing_note,
    send_trade_result,
    send_trade_close_event,
    send_stop_event_to_results,
    attach_results_link,
    send_no_fill_event,
)
from config import env_int, get_settings
from runtime_cost_guard import cost_span
from data.fetcher import get_klines, get_market_bundle
from data.universe import (UNIVERSE, eligible_crypto_symbols,
                           universe_market_eligibility)
from database.candidate_store import (
    add_candidate,
    absorb_update_into_chain,
    chains_last_24h,
    open_chains_for,
    recent_lineage_zone,
    same_alert_lineage,
    cleanup_candidates,
    get_active_candidate_book,
    get_active_candidates,
    init_candidate_store,
    update_candidate,
    supersede_similar,
    find_similar,
    is_material_update,
    supersede_alert_lineage,
)
from database.repository_v7 import (
    acquire_symbol_lock,
    cancel_staged_confirmation,
    hold_staged_confirmation,
    last_confirmed_entry,
    init_v7_schema,
    is_confirmation_published,
    mark_confirmation_published,
    monitor_confirmed_trades,
    repair_legacy_tp1_misclassified_results,
    release_symbol_lock,
    release_unattached_public_code,
    reserve_public_code,
    save_confirmed_signal,
    record_telegram_event,
    set_pro_message_id,
    set_first_tp_message_id,
    set_last_tp_message_id,
    update_symbol_lock,
)

SETTINGS = get_settings()
# Product contract: the Spot lane owns exactly one 100-seat Bybit Spot book.
# Legacy environment values are clamped rather than allowed to silently change
# venue coverage or runtime cost.
SPOT_SYMBOL_LIMIT = env_int("SPOT_SYMBOL_LIMIT", 100, minimum=100, maximum=100)
_SHUTDOWN = False
_BACKGROUND_THREADS: Dict[str, threading.Thread] = {}
_BACKGROUND_THREADS_LOCK = threading.Lock()
# Process-global single-flight slots. Discovery and Spot are independent: a
# 60-minute discovery pass must never prevent Spot from reaching its own clock.
_DISCOVERY_THREAD = [None]
_SPOT_THREAD = [None]
_SCHEDULED_MONITOR_THREAD = [None]
_TELEGRAM_RETENTION_THREAD = [None]
_DATA_RETENTION_THREAD = [None]
_SINGLEFLIGHT_LOCK = threading.Lock()
# Discovery and Spot each build hundreds of pandas frames.  Their heavy bodies
# are serialized, and the guard below derives its safety thresholds from the
# *current cgroup limit* (the migrated service is 750,000,000 bytes, not the old
# 1-GiB container the original constants assumed).
_HEAVY_SCAN_LOCK = threading.Lock()


def _resident_memory_mb() -> float:
    """Current RSS on Linux, best-effort and dependency-free."""
    try:
        with open("/proc/self/statm", encoding="ascii") as stream:
            resident_pages = int(stream.read().split()[1])
        return resident_pages * int(os.sysconf("SC_PAGE_SIZE")) / (1024.0 ** 2)
    except Exception:
        return 0.0


def _memory_limit_mb() -> float:
    """Finite cgroup memory ceiling in MiB (0 when unavailable/unbounded)."""
    for path in ("/sys/fs/cgroup/memory.max",
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = open(path, encoding="ascii").read().strip()
            if not raw or raw.lower() == "max":
                continue
            value = int(raw)
            # Kernel v1 often reports a huge sentinel when memory is unlimited.
            if value <= 0 or value >= (1 << 60):
                continue
            return value / (1024.0 ** 2)
        except Exception:
            continue
    return 0.0


def _ram_guard_mb(name: str, legacy_default: float,
                  cap_ratio: float) -> float:
    """Read an override, but clamp stale 1-GiB values below today's cgroup.

    An explicit lower value remains authoritative.  An old higher value such as
    780/860 MiB can no longer place eviction above a 715-MiB hard kill limit.
    """
    try:
        configured = float(os.getenv(name, "") or legacy_default)
    except (TypeError, ValueError):
        configured = float(legacy_default)
    cap = _memory_limit_mb()
    if cap > 0:
        configured = min(configured, cap * float(cap_ratio))
    return max(64.0, configured)


def _release_transient_memory(lane: str = "") -> Dict[str, float]:
    """Release pass-local arenas before sacrificing useful market history.

    The previous guard inspected the *high-water* RSS first and immediately
    cut the 500-key discovery working set to 128 tapes. A sequential next pass
    then cold-fetched every symbol again. We now collect/``malloc_trim`` first,
    inspect the settled RSS, and evict caches only above a real soft boundary;
    both tiers are clamped to the live cgroup ceiling.
    """
    before = _resident_memory_mb()
    collected = 0
    trimmed = False
    cache_removed = 0
    tape_removed = 0
    history_removed = 0

    def _collect_once() -> None:
        nonlocal collected, trimmed
        try:
            import gc
            collected += int(gc.collect())
        except Exception:
            pass
        try:
            import ctypes
            trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
            if trim is not None:
                trim.argtypes = [ctypes.c_size_t]
                trim.restype = ctypes.c_int
                trimmed = bool(trim(0)) or trimmed
        except Exception:
            pass

    def _evict(cache_keep: int, tape_keep: int, history_keep: int) -> None:
        nonlocal cache_removed, tape_removed, history_removed
        try:
            from data.fetcher import trim_market_cache
            cache_stats = trim_market_cache(
                max_cache_entries=max(0, int(cache_keep)),
                max_tapes=max(0, int(tape_keep)),
            )
            cache_removed += int(cache_stats.get("cache_removed", 0) or 0)
            tape_removed += int(cache_stats.get("tape_removed", 0) or 0)
        except Exception:
            pass
        try:
            from data.history_store import trim_history_memory
            history_stats = trim_history_memory(max_symbols=max(
                0, int(history_keep)))
            history_removed += int(history_stats.get("removed", 0) or 0)
        except Exception:
            pass

    def _keep(name: str, default: int, floor: int) -> int:
        try:
            return max(floor, int(os.getenv(name, str(default)) or default))
        except (TypeError, ValueError):
            return max(floor, int(default))

    # 84% / 92% leave enough room for one pandas copy and Python allocator
    # slack below Railway's SIGKILL edge.  On the migrated 750,000,000-byte
    # service these resolve to about 601 / 658 MiB instead of 780 / 860 MiB.
    pressure_mb = _ram_guard_mb("RAM_GUARD_TRIM_MB", 780.0, 0.84)
    emergency_mb = _ram_guard_mb("RAM_GUARD_EMERGENCY_MB", 860.0, 0.92)
    cap_mb = _memory_limit_mb()

    _collect_once()
    settled = _resident_memory_mb()
    if settled >= pressure_mb:
        # Preserve the normal 100×5 discovery tapes and a top-200 daily-history
        # set. Route DataFrames are disabled by default, so 64 entries are ample
        # for ticker/instrument metadata and explicit legacy opt-ins.
        _evict(
            _keep("RAM_GUARD_ROUTE_CACHE_KEEP", 64, 16),
            _keep("RAM_GUARD_TAPE_KEEP", 560, 32),
            _keep("RAM_GUARD_HISTORY_KEEP", 224, 8),
        )
        _collect_once()
    after_soft = _resident_memory_mb()
    emergency = False
    if after_soft >= emergency_mb:
        emergency = True
        _evict(
            _keep("RAM_GUARD_EMERGENCY_ROUTE_KEEP", 24, 8),
            _keep("RAM_GUARD_EMERGENCY_TAPE_KEEP", 256, 32),
            _keep("RAM_GUARD_EMERGENCY_HISTORY_KEEP", 64, 8),
        )
        _collect_once()
    after = _resident_memory_mb()
    print(
        f"RAM_GUARD lane={str(lane or 'unknown')} "
        f"rss_before_mb={before:.1f} rss_settled_mb={settled:.1f} "
        f"rss_after_mb={after:.1f} cap_mb={cap_mb:.1f} "
        f"soft_mb={pressure_mb:.1f} emergency_mb={emergency_mb:.1f} "
        f"gc={collected} trim={int(trimmed)} emergency={int(emergency)} "
        f"cache_drop={cache_removed} tape_drop={tape_removed} "
        f"history_drop={history_removed}"
    )
    return {"before_mb": before, "settled_mb": settled, "after_mb": after,
            "cap_mb": cap_mb, "soft_mb": pressure_mb,
            "emergency_mb": emergency_mb,
            "collected": float(collected), "trimmed": float(trimmed),
            "emergency": float(emergency),
            "cache_removed": float(cache_removed),
            "tape_removed": float(tape_removed),
            "history_removed": float(history_removed)}


def _release_if_memory_pressure(lane: str) -> bool:
    """Run the expensive collector only near the cgroup safety boundary."""
    # ~558 MiB on the migrated service: early enough that collection can
    # settle before the 601-MiB soft eviction tier, but not on every iteration.
    threshold = _ram_guard_mb("RAM_GUARD_PRESSURE_MB", 700.0, 0.78)
    if _resident_memory_mb() < threshold:
        return False
    _release_transient_memory(lane)
    return True


def _run_heavy_lane(name: str, target):
    """Run one memory-heavy lane at a time, then release transient RSS."""
    wait_started = time.monotonic()
    with _HEAVY_SCAN_LOCK:
        waited = time.monotonic() - wait_started
        if waited >= 0.05:
            print(f"RAM_GUARD lane={name} waited_s={waited:.1f}")
        try:
            return target()
        finally:
            _release_transient_memory(name)


def _start_singleflight(slot: list, name: str, target) -> Optional[threading.Thread]:
    """Start one bounded job, returning ``None`` when that lane is still busy."""
    with _SINGLEFLIGHT_LOCK:
        current = slot[0] if slot else None
        if current is not None and current.is_alive():
            return None
        thread = threading.Thread(target=target, name=name, daemon=True)
        if slot:
            slot[0] = thread
        else:
            slot.append(thread)
        thread.start()
        return thread


def _start_background_once(name: str, target) -> threading.Thread:
    """Start one daemon worker with this name, reusing a live worker on retry."""
    with _BACKGROUND_THREADS_LOCK:
        thread = _BACKGROUND_THREADS.get(name)
        if thread is not None and thread.is_alive():
            return thread
        thread = threading.Thread(target=target, name=name, daemon=True)
        _BACKGROUND_THREADS[name] = thread
        thread.start()
        return thread


def _request_shutdown(signum, _frame) -> None:
    global _SHUTDOWN
    print(f"Received signal {signum}; shutting down after current task")
    _SHUTDOWN = True


def _chart_frame(candidate: SignalCandidate, bundle) -> pd.DataFrame:
    # TLBREAK alerts show the channel break itself: chart the CONTEXT timeframe
    # (4h/1h/1d) where the trendline lives, not the fine-grained trigger chart.
    # Viva 2026-09-14 «چارت ۱ ساعته میذاری پوزیشن رو ۱۵ دقیقه؟!» — the CHART
    # is the position: trigger timeframe, on EVERY setup, with no context-TF
    # preference. (Confirmation evaluation still receives the pattern-TF frame
    # through its own argument; only the picture had been wrong.)
    return bundle.get(candidate.trigger_timeframe)


# Viva 2026-09-14: an in-process dict dies with every deploy — that is what
# re-alerted the already-announced ATOM structure 80 seconds after the -11b
# boot. The alert memory now lives in bot_kv and survives redeploys.
_DEAD_GATE_ALERTED: Dict[str, float] = {}


def _kv_alerted(key: str, ttl_hours: float) -> bool:
    """Persistent first-alert dedup marker across restarts (KV, pruned to TTL)."""
    try:
        from database.bot_kv import get_json as _g, set_json as _s
        now = time.time()
        data = {k: float(v) for k, v in (_g("alert_dedup", {}) or {}).items()
                if now - float(v) < max(0.25, float(ttl_hours)) * 3600}
        if key in data:
            return True
        data[key] = now
        _s("alert_dedup", data)
        return False
    except Exception:
        return False


def _iso_ts(value: str) -> float:
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except Exception:
        return 0.0


def _update_too_fresh(holder: SignalCandidate) -> bool:
    """Viva 2026-09-13: «آپدیت الکی چه دردی داره» — an update may only report
    a price event that happened AFTER the alert (or after the previous
    update). Same-minute echoes are swallowed; the chain stays refreshed."""
    meta = getattr(holder, "metadata", None) or {}
    gap = max(120, int(getattr(SETTINGS, "update_min_gap_seconds", 300) or 300))
    anchor_t = _iso_ts(str(getattr(holder, "created_at", "") or ""))
    last_t = float(meta.get("last_update_ts") or 0.0)
    import time as _tt
    return (_tt.time() - max(anchor_t, last_t)) < gap


def _zone_band(cand, level: float) -> float:
    """R64.5: what counts as «همان ناحیه» — half a candle of ATR, floor 0.75%."""
    try:
        _atr = float((getattr(cand, "metadata", None) or {}).get("atr", 0) or 0)
    except Exception:
        _atr = 0.0
    return max(0.5 * _atr, 0.0075 * abs(float(level or 0.0)), 1e-12)


def _open_zone_key(cand) -> str:
    return (f"{str(getattr(cand, 'setup_code', '') or '').upper()}|"
            f"{str(getattr(cand, 'symbol', '') or '').upper()}|"
            f"{str(getattr(cand, 'trigger_timeframe', '') or '').lower()}|"
            f"{str(getattr(cand, 'direction', '') or '').upper()}")


def _open_zone_lineage(cand) -> str:
    """Stable lifecycle identity used to avoid merging independent structures.

    ``alert_lineage_key`` deliberately ignores a one-candle re-fit of the same
    pattern, while changing when the detector has genuinely selected another
    pivot lifecycle.  Legacy rows without the key retain the zone-only guard.
    """
    metadata = getattr(cand, "metadata", None) or {}
    return str(metadata.get("alert_lineage_key") or "").strip()


def _open_zone_mark(cand) -> None:
    """R64.5 OPEN-ZONE registry: written ONLY after a successful initial-alert
    send (handoff law) — this zone now belongs to that chain until it resolves
    (update / confirm / invalidation) or its own expiry passes."""
    from database.bot_kv import get_json as _g, set_json as _s
    from analysis.setups_v7 import expiry_hours_for
    import time as _t
    key = _open_zone_key(cand)
    level = float(getattr(cand, "zone_mid"))
    _now = _t.time()
    state = {
        k: v for k, v in (_g("open_alert_zone", {}) or {}).items()
        if _now - float((v or {}).get("ts", 0))
           < max(3600.0, float((v or {}).get("ttl_h", 0) or 0) * 3600.0)
    }
    state[key] = {"mid": level, "band": float(_zone_band(cand, level)),
                  "ts": _now,
                  "ttl_h": float(expiry_hours_for(getattr(cand, "style", ""),
                                                  getattr(cand, "trigger_timeframe", ""))),
                  "sid": str(getattr(cand, "signal_id", "") or ""),
                  "lineage": _open_zone_lineage(cand)}
    _s("open_alert_zone", state)


def _open_zone_dup(cand) -> bool:
    """True when THIS lane already speaks for this zone and the chain is
    still unresolved (his 10-03: ALBROX K884147/K948189 — two initial alerts
    on one symbol/tf/zone/setup within 40 minutes must be impossible; the
    follow-up detection waits for the ORIGINAL chain's update/confirm/abort)."""
    from database.bot_kv import get_json as _g
    import time as _t
    entry = _g("open_alert_zone", {}) or {}
    e = entry.get(_open_zone_key(cand))
    if not isinstance(e, dict):
        return False
    now = _t.time()
    ttl = float(e.get("ttl_h") or 0) * 3600.0
    if ttl > 0 and now - float(e.get("ts") or 0) > ttl:
        return False                     # chain's resolution window elapsed
    # A nearby but independently selected pivot lifecycle is not a duplicate.
    # When either side is a legacy row without lineage evidence, retain the
    # conservative zone-only behavior that originally stopped alert floods.
    stored_lineage = str(e.get("lineage") or "").strip()
    candidate_lineage = _open_zone_lineage(cand)
    if stored_lineage and candidate_lineage and stored_lineage != candidate_lineage:
        return False
    level = float(getattr(cand, "zone_mid") or 0.0)
    band = max(float(e.get("band") or 0.0), _zone_band(cand, level))
    return abs(level - float(e.get("mid") or 0.0)) <= band


def _dead_gate_recently_alerted(candidate: SignalCandidate) -> bool:
    # R64.5: the zone-BUCKET, not the float — a hair-shifted re-detection of
    # the SAME structure used to mint a fresh key (6-decimal exact) and alert
    # again. Same zone ⇒ same key ⇒ silent until the chain resolves.
    _lvl = float(candidate.metadata.get("structure_level", 0) or 0)
    _band = _zone_band(candidate, _lvl)
    key = (
        f"{candidate.symbol}:{candidate.style}:{candidate.setup_code}:{candidate.direction}:"
        f"{round(_lvl / _band) if _band > 0 else 0}"
    )
    from analysis.setups_v7 import expiry_hours_for
    expiry_hours = expiry_hours_for(candidate.style, candidate.trigger_timeframe)
    return _kv_alerted(key, expiry_hours)


_SUPPRESSED_EDU_ALERTED: Dict[str, float] = {}


def _suppressed_edu_throttled(candidate) -> bool:
    """Viva 2026-09-11: a pre-TP1 capacity block must never swallow the FIRST
    detailed alert — the compact anchor still goes to the alerts channel,
    throttled per setup identity so 5-min rescans cannot spam it."""
    key = (f"{candidate.symbol}:{candidate.style}:{candidate.setup_code}:{candidate.direction}:"
           f"{round(float(candidate.entry_zone_bottom), 6)}")
    from analysis.setups_v7 import expiry_hours_for
    expiry_hours = expiry_hours_for(candidate.style, candidate.trigger_timeframe)
    return _kv_alerted("sup:" + key, expiry_hours)


_QUIET_RUN = 0

# Structural quality lanes are exempt from the generic PinWall-oriented
# unresolved-chain / same-zone / 24h licence suppression. Their own detector
# geometry, score, sanity and duplicate checks remain active.
# R99o (Viva 10-15, his order): exemption REMOVED — one licence law for
# all 4 setups (exception clause: common anti-spam infra, not entry logic).
_STRUCTURAL_QUALITY_LANES = frozenset()


# Primary (mutually exclusive) discovery exits. Auxiliary diagnostics such as
# ``add_failed`` and ``chain_slot`` accompany ``dup``/``absorbed`` and are not
# included, otherwise reconciliation would double-count candidates.
_FUNNEL_TERMINAL_KEYS = (
    "low_score", "dead_gate", "suppressed_pre_tp1", "dup",
    "ready_new", "absorbed", "license_cap", "same_zone_quiet",
    "sep2pct", "budget_deferred", "educate_failed", "open_zone_dup",
    "control_gated", "stale_at_publication", "freshness_error",
    "score10_private_hold", "score10_hold_refreshed",
    "score10_hold_error", "private_golden_hold", "reservation_failed",
    "funnel_exception",
    "tier_deferred", "bias_only_skip", "weekly_deferred",
    "session_deferred", "weekly_pace_deferred", "hourly_cadence_deferred",
)


def _funnel_terminal_count(setup_tally: dict) -> int:
    return sum(int((setup_tally or {}).get(key, 0) or 0)
               for key in _FUNNEL_TERMINAL_KEYS)


def _reconcile_funnel_tally(tally: dict) -> dict:
    """Persist whether every detector candidate has an accountable exit."""
    for setup_tally in (tally or {}).values():
        accounted = _funnel_terminal_count(setup_tally)
        setup_tally["accounted"] = accounted
        setup_tally["unaccounted"] = max(
            0, int(setup_tally.get("seen", 0) or 0) - accounted)
    return tally


# ── Round-15 cost guard (Viva 09-21: «ببین استفاده الکی نداشته باشیم»).
# A symbol whose trigger timeframes produced no new CLOSED candle cannot
# yield a new detection — re-analysing it every 5 minutes was pure waste. The
# guard keeps a 15-minute freshness window so a budget-deferred scenario is
# still retried, and it never skips a symbol that has an open chain.
_DISCOVERY_TRIGGER_TFS = ("15m", "30m", "1h", "2h", "4h")
_LAST_CLOSED_STAMPS: Dict[str, tuple] = {}
_LAST_FULL_SCAN_AT: Dict[str, float] = {}
_UNCHANGED_RETRY_SECONDS = 900


def _closed_stamp(bundle) -> tuple:
    out = []
    for tf in _DISCOVERY_TRIGGER_TFS:
        try:
            df = bundle.get(tf)
            out.append(str(df["timestamp"].iloc[-1]) if df is not None and len(df) else "-")
        except Exception:
            out.append("?")
    return tuple(out)


def _fastest_scan_tf_seconds() -> float:
    """Seconds of the fastest timeframe this pass actually analyses.

    Discovery hands the bundle 1d/4h/2h/1h/30m/15m/5m. A symbol whose entire
    detection stack closed no new candle cannot yield a new candidate, however
    often the clock fires — so the skip window is one bar of the fastest TF,
    not a fixed 15 minutes.
    """
    try:
        from data.fetcher import _TF_SECONDS as _TFS
        return float(_TFS.get("5m", 300) or 300.0)
    except Exception:
        return 300.0


def _discovery_stamp_map(symbol: str) -> Dict[str, str]:
    previous = _LAST_CLOSED_STAMPS.get(str(symbol or "").upper())
    if not isinstance(previous, (tuple, list)) or \
            len(previous) != len(_DISCOVERY_TRIGGER_TFS):
        return {}
    return {tf: str(previous[index] or "")
            for index, tf in enumerate(_DISCOVERY_TRIGGER_TFS)}


def _discovery_due_tfs(symbol: str, now=None, *, force: bool = False) -> list:
    """Trigger bars due before bundle allocation; open chains fail open.

    ``force`` preserves the pre-prefetch no-loss contract: a symbol with an
    active lifecycle chain is always scanned, even when its closed-bar receipt
    is unchanged.  The optimization may remove duplicate work only for symbols
    with no open chain.
    """
    if force:
        return list(_DISCOVERY_TRIGGER_TFS)
    previous = _discovery_stamp_map(symbol)
    if not previous:
        return list(_DISCOVERY_TRIGGER_TFS)   # first process pass: fail open
    out = []
    try:
        from analysis.tiered_scan import (expected_closed_bar_stamp,
                                          _stamp_equal)
        for tf in _DISCOVERY_TRIGGER_TFS:
            expected = expected_closed_bar_stamp(tf, now=now)
            if not expected or not _stamp_equal(previous.get(tf), expected):
                out.append(tf)
    except Exception:
        return list(_DISCOVERY_TRIGGER_TFS)
    return out


def _discovery_detection_tfs(due_tfs) -> tuple:
    """Smallest exact detector/context bundle for the due trigger profiles."""
    due = ({str(tf).lower() for tf in (due_tfs or ())}
           & set(_DISCOVERY_TRIGGER_TFS))
    required = set()
    profiles = {
        "15m": ("4h", "1h", "15m", "5m"),
        "30m": ("2h", "1h", "30m", "15m"),
        "1h": ("1d", "4h", "1h", "15m"),
        "2h": ("1d", "4h", "2h", "30m"),
        "4h": ("1d", "4h", "1h"),
    }
    for tf in due:
        required.update(profiles.get(tf, (tf,)))
    order = ("1d", "4h", "2h", "1h", "30m", "15m", "5m")
    return tuple(tf for tf in order if tf in required)


def _discovery_actual_due_tfs(symbol: str, bundle, planned_tfs, *,
                              force: bool = False) -> list:
    """Validate venue bars; an open chain remains due on unchanged receipts."""
    previous = _discovery_stamp_map(symbol)
    out = []
    try:
        from analysis.tiered_scan import _stamp_equal
    except Exception:
        _stamp_equal = lambda left, right: str(left or "") == str(right or "")
    for tf in (planned_tfs or ()):
        try:
            frame = bundle.get(tf)
            actual = str(frame["timestamp"].iloc[-1]) \
                if frame is not None and len(frame) else ""
            if actual and (force or tf not in previous
                           or not _stamp_equal(previous.get(tf), actual)):
                out.append(tf)
        except Exception:
            continue
    return out


def _discovery_mark_processed(symbol: str, bundle, processed_tfs) -> None:
    """Commit in-process receipts only after the symbol completed successfully."""
    symbol = str(symbol or "").upper()
    merged = _discovery_stamp_map(symbol)
    for tf in (processed_tfs or ()):
        try:
            frame = bundle.get(tf)
            if frame is not None and len(frame):
                merged[str(tf)] = str(frame["timestamp"].iloc[-1])
        except Exception:
            pass
    if merged:
        _LAST_CLOSED_STAMPS[symbol] = tuple(
            merged.get(tf, "-") for tf in _DISCOVERY_TRIGGER_TFS)
        _LAST_FULL_SCAN_AT[symbol] = time.monotonic()


def _extend_discovery_bundle(bundle, timeframes):
    """Load optional enrichment frames only for symbols that found a core."""
    missing = []
    for tf in (timeframes or ()):
        try:
            frame = bundle.get(tf)
        except Exception:
            frame = None
        if frame is None or not len(frame):
            missing.append(tf)
    if not missing:
        return bundle
    extra = get_market_bundle(
        bundle.symbol, tuple(missing), ticker=dict(bundle.ticker or {}))
    for tf in missing:
        try:
            frame = extra.get(tf)
            if frame is not None and len(frame):
                bundle.frames[tf] = frame
        except Exception:
            pass
    return bundle


def _symbol_may_skip(symbol: str, bundle, open_symbols: set) -> bool:
    """True when this symbol has no new closed candle and no open chain.

    Pure duplicate-work guard (owner 2026-12-02 «هرجا هدر رفتن و مصرف بیهوده
    داریم جلوش رو بگیر»): if not one detection timeframe produced a new CLOSED
    candle since the last analysis AND the last analysis already ran inside this
    bar, re-running the same detectors over the same candles can only reproduce
    the same answer. A symbol with an open chain, a symbol whose frames moved,
    and every first-seen symbol are always analysed — so nothing can be missed,
    only repeated work is dropped.
    """
    try:
        stamp = _closed_stamp(bundle)
        prev = _LAST_CLOSED_STAMPS.get(symbol)
        _LAST_CLOSED_STAMPS[symbol] = stamp
        if prev is None or prev != stamp:
            return False
        if symbol in open_symbols:
            return False
        _bar = _fastest_scan_tf_seconds()
        _window = min(float(_UNCHANGED_RETRY_SECONDS), max(120.0, _bar))
        return (time.monotonic() - _LAST_FULL_SCAN_AT.get(symbol, 0.0)) < _window
    except Exception:
        return False


def _score10_cadence_bypass(candidate) -> bool:
    """Only the canonical finite publication score can bypass hourly cadence."""
    try:
        from analysis.publication_policy import publication_score
        score = publication_score(candidate)
        return score is not None and score >= 10.0
    except Exception:
        return False


def _has_cadence_public_receipt(candidate, publication_kind: str) -> bool:
    """Whether an attempted package produced any user-visible Telegram owner.

    A multi-destination sender can return false after Main succeeded but a
    required mirror failed. That publication has already spent its slot; its
    retry must resume idempotently rather than release capacity to a sixth
    signal in the same hour.
    """
    md = getattr(candidate, "metadata", None)
    md = md if isinstance(md, dict) else {}
    kind = str(publication_kind or "").strip().lower()
    if kind == "alert":
        keys = (
            "education_message_id", "education_chart_message_id",
            "alerts_short_message_id", "education_separator_message_id",
            "pro_separator_message_id",
        )
    elif kind == "confirmation":
        keys = (
            "confirmation_chart_message_id", "confirmation_photo_message_id",
            "confirmation_message_sent", "confirmation_chart_sent",
        )
    else:
        return False
    return any(bool(md.get(key)) for key in keys)


def _settle_publication_cadence(candidate, publication_kind: str,
                                reservation, sent: bool) -> bool:
    """Commit a real/partial publication; release a receipt-free failure."""
    try:
        from analysis.publication_cadence import (commit_publication,
                                                  release_publication)
        if bool(sent) or _has_cadence_public_receipt(candidate, publication_kind):
            committed = commit_publication(candidate, reservation)
            if not committed:
                print(f"PUBLICATION_CADENCE_COMMIT_PENDING | "
                      f"{getattr(candidate, 'signal_id', '?')} | "
                      f"{publication_kind}")
            return bool(committed)
        released = release_publication(candidate, reservation)
        if not released and not getattr(reservation, "bypassed", False):
            print(f"PUBLICATION_CADENCE_RELEASE_PENDING | "
                  f"{getattr(candidate, 'signal_id', '?')} | "
                  f"{publication_kind}")
        return False
    except Exception as exc:
        print(f"PUBLICATION_CADENCE_SETTLE_ERROR | "
              f"{getattr(candidate, 'signal_id', '?')} | "
              f"{publication_kind} | {exc}")
        return False


def _send_confirmed_with_cadence(candidate, chart_df) -> bool:
    """Apply the atomic confirmation book at the final Telegram boundary."""
    try:
        from analysis.publication_cadence import reserve_publication
        reservation = reserve_publication(candidate, "confirmation")
    except Exception as exc:
        candidate.metadata["publication_cadence_last_reason"] = "STORAGE_ERROR"
        print(f"PUBLICATION_CADENCE_RESERVE_ERROR | "
              f"{getattr(candidate, 'signal_id', '?')} | confirmation | {exc}")
        return False
    candidate.metadata["publication_cadence_last_reason"] = reservation.reason
    if not reservation.allowed:
        print(f"PUBLICATION_CADENCE_BLOCK | "
              f"{getattr(candidate, 'setup_code', '?')} | confirmation | "
              f"{reservation.reason} | {getattr(candidate, 'signal_id', '?')}")
        return False
    try:
        sent = bool(send_confirmed(candidate, chart_df))
    except Exception:
        _settle_publication_cadence(
            candidate, "confirmation", reservation, False)
        raise
    _settle_publication_cadence(
        candidate, "confirmation", reservation, sent)
    return sent


def _discovery_universe():
    """Discovery symbols: Radar-nominated when enabled, else top-100 list.

    SMART_MONEY_UNIVERSE_SOURCE=radar switches the source. Any other value
    (including unset) keeps the existing UNIVERSE behaviour unchanged.
    """
    if str(os.getenv("SMART_MONEY_UNIVERSE_SOURCE", "") or "").strip().lower() != "radar":
        return UNIVERSE.get()
    try:
        from smart_money.store import SqlRadarStore
        from smart_money.universe_feed import load_radar_universe
        symbols, metrics = load_radar_universe(SqlRadarStore())
        from data.universe import RADAR_NOMINATED_SYMBOLS as _nominated
        _nominated.clear()
        _nominated.update(symbols)
        print(f"RADAR_UNIVERSE | symbols={len(symbols)}")
        return symbols, metrics
    except Exception as exc:
        print(f"RADAR_UNIVERSE_FAILED | {exc}")
        return [], {}


def run_discovery_scan() -> Dict[str, int]:
    """Find educational setups; never writes unconfirmed rows to Supabase."""
    started = time.monotonic()
    try:
        from data.fetcher import cost_counters as _cost_snapshot
        _market_cost_before = _cost_snapshot()
    except Exception:
        _market_cost_before = {}
    try:
        from data.history_store import history_cost_counters as _hist_snapshot
        _history_cost_before = _hist_snapshot()
    except Exception:
        _history_cost_before = {}
    symbols, metrics = _discovery_universe()
    # Non-bypassable pre-fetch boundary: a venue suffix/rank cannot spend a
    # scanner seat. Every crypto symbol must carry independent native proof and
    # the CRYPTO role; the three explicit macro roles remain futures-only and
    # are admitted by universe_market_eligibility below when needed.
    _raw_symbols = list(symbols)
    symbols = [
        symbol for symbol in _raw_symbols
        if universe_market_eligibility(symbol, metrics.get(symbol, {}))[0]
    ]
    _universe_blocked = len(_raw_symbols) - len(symbols)
    if _universe_blocked:
        print(f"UNIVERSE_PRE_SCAN_BLOCK | count={_universe_blocked}")
    # Load only the lightweight active-book projection ONCE. Production had
    # 635 live/private rows averaging ~24 KB each; rebuilding every full nested
    # candidate merely to collect symbols/counters inflated one discovery pass
    # until the 1 GiB Railway cgroup killed it.
    _open_syms: set = set()
    _scan_open_by_setup: Dict[str, int] = {}
    try:
        _active_book = get_active_candidate_book() or []
        active_symbols = []
        for row in _active_book:
            symbol = str(row.get("symbol") or "").upper()
            setup = str(row.get("setup_code") or "").upper()
            status = str(row.get("status") or "").upper()
            if symbol:
                _open_syms.add(symbol)
            if status in {"EDUCATIONAL", "APPROACHING"} and setup:
                _scan_open_by_setup[setup] = int(
                    _scan_open_by_setup.get(setup, 0) or 0) + 1
            if setup == "PINVAL":
                continue
            if symbol in symbols and symbol not in active_symbols:
                active_symbols.append(symbol)
        if active_symbols:
            symbols = active_symbols + [s for s in symbols if s not in active_symbols]
    except Exception:
        _scan_open_by_setup = {}
    finally:
        _active_book = []
    stats = {"symbols": len(symbols), "detected": 0, "new": 0, "errors": 0,
             "universe_blocked": _universe_blocked}
    # Viva 2026-09-11 («یهو ۱۰۰۰ تا هشدار میاد»): one scan cycle may open only a
    # bounded number of NEW detailed alerts; everything beyond that defers to
    # the next scan instead of flooding the channels in a single burst.
    _edu_budget = {"left": max(1, int(getattr(SETTINGS, "education_max_per_scan", 8) or 8))}
    # Viva 09-17 seesaw fix: WATCH/previews live on a SEPARATE small budget —
    # a flood of two-pivot watches can never starve pins/other families again.
    # R99q15 (his 10-16 «مهم‌ترین قسمت اینه که همه چارت‌ها … قبل از شکست تشخیص
    # داده بشن»): the early-alert lane is the priority lane, so it gets a bigger
    # slice of the cycle than the old 4 — still its OWN pool, so a burst of
    # watches can never starve the break lanes' education budget.
    # Contract marker retained for the source-law test: the effective read is
    # bounded by env_int below, equivalent to os.getenv("VIVA_WATCH_PER_SCAN", "6").
    _watch_budget = {
        "left": env_int("VIVA_WATCH_PER_SCAN", 6, minimum=1, maximum=10_000)
    }
    # R63 (audit W3): the 8-alert cycle budget was FIRST-COME across all
    # setups — the symbol loop order let one noisy family (zones/pins on the
    # first symbols) eat the whole budget and defer time-critical pattern
    # BREAKS to the next cycle (a late break alert = a chased entry). Each
    # setup now has its own share of the cycle, and the break lanes keep a
    # small reserve on top of the shared pool.
    _per_setup_cap = max(2, int(getattr(SETTINGS, "education_max_per_setup_per_scan", 4) or 4))
    _setup_used: Dict[str, int] = {}
    _deferred_edu: list = []          # R99q15: education retry queue (see below)
    _break_reserve = {"left": 2}
    _BREAK_LANES63 = {"TECHCLASSIC", "ALBROX", "TLBREAK"}

    def _budget_ok(cand, relaxed: bool = False) -> bool:
        _sc = str(getattr(cand, "setup_code", "") or "").upper()
        # Score 10 is exceptional by product law: neither the five-slot hourly
        # book nor this process-local burst smoother may delay it. Quality,
        # ownership, duplicate and persistence gates still run normally.
        if _score10_cadence_bypass(cand):
            return True
        # The scan budget is only an in-process anti-burst/fair-share smoother.
        # Durable publication volume is owned solely by publication_cadence.
        _cap = _per_setup_cap * 2 if relaxed else _per_setup_cap
        if _setup_used.get(_sc, 0) >= _cap:
            return False
        if _edu_budget["left"] > 0:
            return True
        return _sc in _BREAK_LANES63 and _break_reserve["left"] > 0

    def _educate(cand, frame, relaxed: bool = False):
        _md9 = getattr(cand, "metadata", None) or {}
        _is_watch = str(_md9.get("viva_state") or "").upper().startswith("S0_WATCH")
        _sc9 = str(getattr(cand, "setup_code", "") or "").upper()
        _exceptional9 = _score10_cadence_bypass(cand)

        # r60.2 send idempotency runs before either budget. A retry that already
        # owns a complete alert is a no-op and must not consume another slot.
        _post_key = ""
        try:
            from database.bot_kv import get_json_fresh as _gj60
            import time as _t60
            _post_key = f"posted|{str(getattr(cand, 'signal_id', '') or '')}"
            _prev = _gj60(_post_key, {}) or {}
            if float(_prev.get("ts") or 0) > _t60.time() - 36 * 3600:
                stats["dup_send_blocked"] = stats.get("dup_send_blocked", 0) + 1
                # Discovery may have pre-reserved immediately before entering
                # this helper. The durable posted marker proves this is a no-op,
                # so that fresh pending token must not consume an hourly slot.
                try:
                    from analysis.publication_cadence import (
                        release_publication, reserve_publication)
                    _dup_res9 = reserve_publication(cand, "alert")
                    if (_dup_res9.allowed
                            and _dup_res9.reason not in {
                                "ALREADY_COMMITTED",
                                "SCORE10_BYPASS_COMMITTED",
                            }):
                        release_publication(cand, _dup_res9)
                except Exception:
                    pass
                return True
        except Exception:
            _post_key = ""

        if not _exceptional9:
            if not _is_watch and not _budget_ok(cand, relaxed):
                stats["edu_cycle_deferred"] = stats.get("edu_cycle_deferred", 0) + 1
                return False
            _b9 = _watch_budget if _is_watch else _edu_budget
            if _is_watch and _b9["left"] <= 0:
                stats["edu_cycle_deferred"] = stats.get("edu_cycle_deferred", 0) + 1
                return False
            if not _is_watch:
                _setup_used[_sc9] = _setup_used.get(_sc9, 0) + 1
                if _edu_budget["left"] <= 0:
                    _b9 = _break_reserve
            _b9["left"] -= 1

        # Exact cross-worker boundary: reserve atomically immediately before the
        # Telegram package. Alert and confirmation own separate five-slot books.
        try:
            from analysis.publication_cadence import reserve_publication
            _cadence9 = reserve_publication(cand, "alert")
        except Exception as _cadence_exc9:
            print(f"PUBLICATION_CADENCE_RESERVE_ERROR | "
                  f"{getattr(cand, 'signal_id', '?')} | alert | {_cadence_exc9}")
            return False
        if not _cadence9.allowed:
            stats["hourly_cadence_deferred"] = int(
                stats.get("hourly_cadence_deferred", 0)) + 1
            try:
                _t(cand)["hourly_cadence_deferred"] = int(
                    _t(cand).get("hourly_cadence_deferred", 0)) + 1
            except Exception:
                pass
            print(f"PUBLICATION_CADENCE_BLOCK | {_sc9} | alert | "
                  f"{_cadence9.reason} | {getattr(cand, 'signal_id', '?')}")
            return False

        try:
            _sent = send_educational_setup(cand, frame)
        except Exception:
            _settle_publication_cadence(cand, "alert", _cadence9, False)
            raise
        if _sent and _post_key:
            try:
                from database.bot_kv import set_json as _sj60
                _sj60(_post_key, {"ts": _t60.time()})
            except Exception:
                pass
        _settle_publication_cadence(cand, "alert", _cadence9, bool(_sent))
        if _sent:
            # R64.5: the zone now belongs to this chain — register it so no
            # follow-up detection of the same zone opens a second alert.
            try:
                _open_zone_mark(cand)
            except Exception as _ozm:
                print(f"open-zone mark warning {getattr(cand, 'symbol', '?')}: {_ozm}")
        return _sent
    # Observability only (no behaviour change): tally where each raw detector
    # candidate goes, per setup, so "0 confirmed" is diagnosable from logs.
    tally = {}

    def _t(cand):
        sc = str(getattr(cand, "setup_code", "?") or "?")
        return tally.setdefault(sc, {
            "seen": 0, "low_score": 0, "dead_gate": 0, "blocked": {},
            "suppressed_pre_tp1": 0, "dup": 0, "ready_new": 0,
            "absorbed": 0, "license_cap": 0, "same_zone_quiet": 0, "sep2pct": 0,
            "budget_deferred": 0, "add_failed": 0, "educate_failed": 0, "chain_slot": 0,
            "open_zone_dup": 0,
            # Branches below used to have only global counters (or none), so a
            # setup could read seen>0 / ready_new=0 with no accountable exit.
            "control_gated": 0, "freshness_error": 0,
            "score10_private_hold": 0, "score10_hold_refreshed": 0,
            "score10_hold_error": 0, "private_golden_hold": 0,
            "reservation_failed": 0,
            "hourly_cadence_deferred": 0, "funnel_exception": 0,
        })
    # Discovery no longer closes between trading sessions. Quality/ownership
    # filters decide what is publishable; the atomic hourly cadence below is
    # the only time-shaped publication quota for futures setup alerts.
    print(
        f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')} UTC] "
        f"Discovery scan started for {len(symbols)} dynamic symbols"
    )
    # Closed-bar moat: the first symbol syncs normally, the rest of the pass
    # waits out a candle boundary that is only seconds away instead of buying a
    # bar twice (see data.fetcher._pair_boundary_gate).
    try:
        from data.fetcher import set_tape_pass as _set_tape_pass
        _set_tape_pass(("1d", "4h", "2h", "1h", "30m", "15m", "5m"))
    except Exception:
        pass
    _boundary_waited = False
    for index, symbol in enumerate(symbols, start=1):
        if _SHUTDOWN:
            break
        _candidate_in_funnel = None
        _candidate_cadence_reservation = None
        _candidate_terminal_before = 0
        try:
            # No-loss prefetch gate: immutable closed bars are compared with the
            # last successfully processed receipts *before* any pandas bundle,
            # copy, resample or venue sync is allocated.  An active lifecycle
            # chain keeps the old fail-open behaviour and is never optimized
            # away merely because the closed-bar receipt is unchanged.
            _open_chain = str(symbol or "").upper() in _open_syms
            _planned_due = _discovery_due_tfs(symbol, force=_open_chain)
            if not _planned_due:
                stats["prefetch_unchanged"] = \
                    stats.get("prefetch_unchanged", 0) + 1
                if index % 10 == 0:
                    _release_if_memory_pressure("discovery-pressure")
                    print(f"  scanned {index}/{len(symbols)} • new educational setups: {stats['new']}")
                continue
            # One boundary wait per pass, only when there is real work. Re-read
            # the expected stamps afterwards in case the wait crossed a close.
            if index > 1 and not _boundary_waited:
                _boundary_waited = True
                try:
                    from data.fetcher import wait_for_pass_boundary as _wait_boundary
                    _waited = _wait_boundary()
                    if _waited:
                        print(f"  boundary wait {_waited:.0f}s — rest of the pass "
                              f"reads the fresh candle once")
                        _planned_due = _discovery_due_tfs(
                            symbol, force=_open_chain)
                except Exception:
                    pass
            _fetch_tfs = _discovery_detection_tfs(_planned_due)
            bundle = get_market_bundle(
                symbol, _fetch_tfs, ticker=metrics.get(symbol, {}))
            # Clock preflight is never trusted as a receipt. Provider lag is
            # checked against the actual returned bars; unchanged data is left
            # unmarked so the next pass retries it.
            _actual_due = _discovery_actual_due_tfs(
                symbol, bundle, _planned_due, force=_open_chain)
            if not _actual_due:
                stats["provider_lag_skip"] = \
                    stats.get("provider_lag_skip", 0) + 1
                continue
            stats["trigger_tfs_scanned"] = int(
                stats.get("trigger_tfs_scanned", 0)) + len(_actual_due)
            with cost_span("detector", lane="discovery",
                           operation="detect_bundle"):
                _core_candidates = detect_bundle(
                    bundle, trigger_tfs=_actual_due)
            # Shared score/context adapters retain their exact historical full
            # bundle, but those optional frames are loaded only for the small
            # minority of symbols whose detector actually produced a core.
            if _core_candidates:
                bundle = _extend_discovery_bundle(
                    bundle,
                    ("1d", "4h", "2h", "1h", "30m", "15m", "5m"))
                candidates = enrich_bundle_candidates(bundle, _core_candidates)
            else:
                candidates = []
            # ── R99q14 PRE-BREAK EARLY-ALERT LAW (Viva 10-15, verbatim: «باید قبل
            # از اینکه قیمت به اضلاع الگوها … برسه اولین هشدار ابتدایی بده .. و
            # بعد از بریک تایید بده … در همه ستاپ‌ها یکسانه … فقط بدون هر ستاپ
            # جدا جدا جراحی بشه»): every enabled setup answers through its OWN
            # engine (TECHCLASSIC's NEAR/READY edges, ALBROX's own zones,
            # PINVAL's own pin lines, TLBREAK's own two-pivot line). The minted
            # WATCH chains ride the standard educational dispatch below — the
            # SAME message, chart and reply-chain the confirmation later joins.
            try:
                from analysis.prebreak_lane import prebreak_candidates
                _pb14 = prebreak_candidates(
                    bundle, trigger_tfs=_actual_due,
                    skip_setups={str(getattr(_c, "setup_code", "") or "").upper()
                                 for _c in candidates})
                if _pb14:
                    # R99q15: the early alerts are dispatched FIRST for the
                    # symbol (they carry their own budget, so ordering only
                    # decides who gets the cycle's slots while they last).
                    candidates = list(_pb14) + list(candidates)
                    stats["prebreak"] = stats.get("prebreak", 0) + len(_pb14)
            except Exception as exc:
                print(f"PRE-BREAK lane skipped {symbol}: {exc}")
            # Legacy TECHCLASSIC preview channel (its flat 8h per-edge cooldown
            # is what let the pre-break warning slip past the break — retired by
            # default, R99q14; the lane above is the one law now).
            if str(os.getenv("TECHCLASSIC_PREVIEW_ALERTS", "0") or "0").strip() == "1":
                try:
                    from analysis.pattern_engine import send_prebreak_alerts
                    send_prebreak_alerts(bundle)
                except Exception as exc:
                    print(f"TECHCLASSIC prebreak skipped {symbol}: {exc}")
            stats["detected"] += len(candidates)
            for candidate in candidates:
                _candidate_in_funnel = candidate
                _candidate_cadence_reservation = None
                _t(candidate)["seen"] += 1
                _candidate_terminal_before = _funnel_terminal_count(_t(candidate))
                _eligible, _eligibility_reason = universe_market_eligibility(
                    candidate.symbol, getattr(candidate, "market", {}) or {})
                if not _eligible:
                    _t(candidate)["universe_blocked"] = \
                        _t(candidate).get("universe_blocked", 0) + 1
                    stats["universe_candidate_blocked"] = \
                        stats.get("universe_candidate_blocked", 0) + 1
                    print(f"CANDIDATE_UNIVERSE_BLOCK | "
                          f"{getattr(candidate, 'signal_id', '?')} | "
                          f"{candidate.symbol} | {_eligibility_reason}")
                    continue
                # r30 anti-flood: this exact scenario was cancelled/expired
                # recently — do NOT resurrect it as a «new» chain (the LTC
                # invalidate→re-find→invalidate loop flooded 113 msgs/20min).
                if _tombstone_hit(candidate):
                    _t(candidate)["dup"] += 1
                    continue
                # TECHCLASSIC 15m remains detectable only as a private research
                # chain.  Stamp it before similarity/absorb so the durable holder
                # can never lose its publication boundary on a fresh scan.
                try:
                    from analysis.setup_timeframes import (
                        mark_techclassic_private_15m,
                        techclassic_private_15m_candidate,
                    )
                    _tc15_private = techclassic_private_15m_candidate(candidate)
                    if _tc15_private:
                        mark_techclassic_private_15m(candidate)
                except Exception as _tc15_admission_exc:
                    _tc15_private = False
                    print(f"TECHCLASSIC_15M_ADMISSION_ERROR | "
                          f"{getattr(candidate, 'signal_id', '?')} | "
                          f"{_tc15_admission_exc}")
                # The permanent score-9 boundary owns both public admission and
                # the internal 15m research lane.  Private admission performs no
                # Telegram/public-code side effect; ordinary candidates enter at
                # the public alert stage.
                try:
                    from analysis.publication_policy import publication_decision
                    _initial_quality = publication_decision(
                        candidate,
                        stage=("private_admission" if _tc15_private else "alert"))
                except Exception as _quality_exc:
                    _t(candidate)["publication_policy_error"] = \
                        _t(candidate).get("publication_policy_error", 0) + 1
                    print(f"INITIAL_PUBLICATION_POLICY_ERROR | "
                          f"{getattr(candidate, 'signal_id', '?')} | {_quality_exc}")
                    continue
                if not _initial_quality.allowed:
                    _t(candidate)["low_score"] += 1
                    _t(candidate)["publication_block"] = \
                        _t(candidate).get("publication_block", 0) + 1
                    continue
                # ── Viva 09-23: the mobile-app CONTROL gate (master pause +
                # per-setup switches from bot_kv['webapp_control']). Fail-open:
                # if the app/KV is unreachable the scanner publishes as before.
                try:
                    from webapp_viva import publish_allowed
                    if not publish_allowed(candidate):
                        stats["gated"] = stats.get("gated", 0) + 1
                        _t(candidate)["control_gated"] = \
                            _t(candidate).get("control_gated", 0) + 1
                        continue
                except Exception:
                    pass
                # Publication-time freshness is independent of detection-time
                # freshness.  A candidate that waited in a budget/retry queue
                # may not mint an identity or a DB row after two more candles
                # have closed.  Revalidate the frozen frame clock; never refit.
                try:
                    from analysis.publication_freshness import initial_publication_freshness
                    _pub_frame = _chart_frame(candidate, bundle)
                    _pub_ok, _pub_ev = initial_publication_freshness(
                        candidate, _pub_frame)
                    if not _pub_ok:
                        stats["stale_at_publication"] = stats.get("stale_at_publication", 0) + 1
                        _t(candidate)["stale_at_publication"] = \
                            _t(candidate).get("stale_at_publication", 0) + 1
                        print(f"PUBLICATION_FRESHNESS_BLOCK | {candidate.setup_code} | "
                              f"{candidate.symbol} | {candidate.trigger_timeframe} | "
                              f"{_pub_ev.get('reason')} | age="
                              f"{_pub_ev.get('immutable_frame_age_bars')}")
                        continue
                except Exception as _pub_exc:
                    stats["freshness_error"] = stats.get("freshness_error", 0) + 1
                    _t(candidate)["freshness_error"] = \
                        _t(candidate).get("freshness_error", 0) + 1
                    print(f"PUBLICATION_FRESHNESS_ERROR | "
                          f"{getattr(candidate, 'signal_id', '?')} | {_pub_exc}")
                    continue
                # Reserve before *any* public alert. A display code is a real
                # position identity, not a random label that may later change.
                # r32: publish-time score snapshot — the chart info box of
                # lifecycle/legacy renders reads this when the row score is 0.
                try:
                    if not _tc15_private:
                        candidate.metadata["publish_score"] = int(candidate.score or 0)
                except Exception:
                    pass
                # Historical score-10 clock metadata is retained only for a
                # future deliberately-higher law.  The active permanent floor is
                # 9 at every time, so score 9 must never receive a watch-only
                # marker that could block its later confirmation.
                try:
                    from analysis.publication_policy import (
                        PUBLICATION_MIN_SCORE, SCORE10_WINDOW_MIN_SCORE,
                        score10_window_active,
                    )
                    _watch_score = float(getattr(candidate, "score", 0) or 0)
                    if (SCORE10_WINDOW_MIN_SCORE > PUBLICATION_MIN_SCORE
                            and score10_window_active()
                            and _watch_score < SCORE10_WINDOW_MIN_SCORE
                            and _initial_quality.allowed and not _tc15_private):
                        candidate.metadata["score10_watch_only"] = True
                        candidate.metadata["score10_watch_only_reason"] = \
                            "QUIET_WINDOW_PUBLIC_WATCH_ONLY"
                        candidate.metadata["score10_window_tz"] = "Asia/Tehran"
                        candidate.metadata.setdefault(
                            "score10_watch_only_started_at",
                            datetime.now(timezone.utc).isoformat(timespec="seconds"))
                except Exception as _score10_exc:
                    print(f"SCORE_WINDOW_POLICY_ERROR | "
                          f"{getattr(candidate, 'signal_id', '?')} | {_score10_exc}")
                # ── R64.5 OPEN-ZONE LAW (his 10-03 and the production ZEC
                # 2026-12-11 pair): this is common anti-flood infrastructure,
                # not a setup-entry exemption.  It therefore runs for EVERY
                # setup before identity reservation.  The key keeps setup,
                # symbol, trigger-TF and direction independent, while an
                # explicit lineage mismatch preserves genuinely separate pivot
                # lifecycles in the same price neighborhood.
                if _open_zone_dup(candidate):
                    stats["open_zone_dup"] = stats.get("open_zone_dup", 0) + 1
                    _t(candidate)["open_zone_dup"] = _t(candidate).get("open_zone_dup", 0) + 1
                    print(f"OPEN_ZONE_DUP | {candidate.setup_code} | {candidate.symbol} | "
                          f"{candidate.trigger_timeframe} | {candidate.direction} | suppressed")
                    continue
                # Public-code reservation is deliberately deferred until every
                # non-public gate below has passed.  The old placement here
                # burned 122,233 orphan registry rows for candidates rejected
                # by capacity, duplicate, session and budget gates.
                _quality_lane = str(getattr(candidate, "setup_code", "") or "").upper() in _STRUCTURAL_QUALITY_LANES
                # ── Viva licence law (his 10-15 restatement, verbatim) ────────
                # «اون ۳ زنجیره ۳ سیگنال همزمان روی یک نماد در یک تایم فریمه
                # … نه اینکه سقف هشدار و تایید … هر ستاپ میتونه روی یک نماد
                # در همه تایم فریمها کلا ۱۸ سیگنال همزمان بده» — the licence
                # is a CONCURRENCY cap: 3 live unfolding chains per (symbol,
                # setup, trigger-tf), 3 per timeframe, free across timeframes.
                # A detection in a live chain's zone refreshes that chain; a
                # new zone opens the next free seat. Different setup or
                # different trigger timeframe = fully independent. A new
                # licence also needs >=2% price distance from the last
                # CONFIRMED price (2026-09-13).
                if SETTINGS.chain_slot_gate_enabled and not _quality_lane:
                    # R99q (Viva 10-15, verbatim: «اون ۳ زنجیره ۳ سیگنال همزمان
                    # روی یک نماد در یک تایم فریمه … نه اینکه سقف هشدار و
                    # تایید … هر ستاپ می‌تونه روی یک نماد در همه تایم فریم‌ها
                    # کلا ۱۸ سیگنال همزمان بده»): the licence is a CONCURRENCY
                    # cap, not a 24h publish quota — at most 3 live unfolding
                    # chains per (symbol, setup, trigger-tf), 3 per timeframe,
                    # free across timeframes. A chain that resolved frees its
                    # seat immediately; no «سقف هشدار و تایید» exists.
                    _trig = str(candidate.trigger_timeframe or "").lower()
                    _concmax = max(1, int(getattr(
                        SETTINGS, "preconfirm_chains_per_symbol_setup_tf",
                        getattr(SETTINGS, "chains_per_symbol_setup_24h", 3)) or 3))
                    try:
                        live_chains = [
                            c for c in open_chains_for(candidate.symbol, candidate.setup_code, _trig)
                            if c.signal_id != candidate.signal_id
                            and str(c.direction).upper() == str(candidate.direction).upper()
                        ]
                    except Exception:
                        live_chains = []
                    # turn-taking («نقش نوبتی»): a detection in the ZONE of a live
                    # chain refreshes that chain; a new zone opens a new seat
                    # while fewer than 3 chains of the tuple are live.
                    _czm = float(candidate.zone_mid or 0.0)
                    _ctol = max(max(float((candidate.metadata or {}).get("atr", 0) or 0),
                                    1e-9) * 0.20, abs(_czm) * 1e-4)

                    def _zone_hit(_c):
                        try:
                            return abs(float(_c.zone_mid or 0.0) - _czm) <= _ctol
                        except Exception:
                            return False

                    # Price proximity alone is not scenario identity. The shared
                    # lineage comparator gives explicit pivot keys precedence,
                    # so a later valid structure in the same zone opens its own
                    # alert instead of mutating/absorbing the old geometry.
                    _sz_live = [c for c in live_chains
                                if _zone_hit(c) and same_alert_lineage(c, candidate)]
                    if _sz_live:
                        holder = _sz_live[0]
                        stats["chain_absorbed"] = stats.get("chain_absorbed", 0) + 1
                        t = _t(candidate)
                        t["absorbed"] = t.get("absorbed", 0) + 1
                        t["chain_slot"] = t.get("chain_slot", 0) + 1
                        try:
                            if is_material_update(holder, candidate):
                                absorb_note = absorb_update_into_chain(holder, candidate)
                                if _update_too_fresh(holder):
                                    # R-4/N2 (audit 09-15): observability only —
                                    # a MATERIAL update (zone moved ≥0.2×ATR or
                                    # structure changed) is never blocked; the
                                    # content-hash inside send_setup_update still
                                    # swallows identical repeats.
                                    stats["update_throttled"] = stats.get("update_throttled", 0) + 1
                                # Strict Law: absorb notes update internal state without spamming Telegram
                                # Only the single official final-warning / touch alert posts to Telegram
                                if send_setup_update(holder, _chart_frame(holder, bundle),
                                                        note_fa=absorb_note or "",
                                                        critical=False):
                                    hm = holder.metadata if isinstance(holder.metadata, dict) else {}
                                    import time as _tt
                                    hm["last_update_ts"] = _tt.time()
                                    holder.metadata = hm
                                    try:
                                        update_candidate(holder)
                                    except Exception:
                                        pass
                        except Exception as exc:
                            print(f"chain absorb warning {candidate.symbol}/{candidate.setup_code}: {exc}")
                        continue
                    if len(live_chains) >= _concmax:
                        stats["chain_license_cap"] = stats.get("chain_license_cap", 0) + 1
                        _t(candidate)["license_cap"] = _t(candidate).get("license_cap", 0) + 1
                        print(
                            f"licence seats full {candidate.symbol}/{candidate.setup_code}/"
                            f"{_trig}: {len(live_chains)} live chains (max {_concmax}) — "
                            "the next seat frees when one chain resolves")
                        continue
                    # same-zone repeat dedupe: a zone already watched in 24h
                    # never re-alerts — that is noise control, not the licence
                    # distance rule (which is the fixed 2% below, Viva 2026-09-13).
                    _atr = max(float((candidate.metadata or {}).get("atr", 0) or 0), 1e-9)
                    try:
                        _quiet = recent_lineage_zone(
                            candidate.symbol, candidate.setup_code,
                            float(candidate.zone_mid),
                            max(_atr * 0.20, abs(float(candidate.zone_mid)) * 1e-4),
                            trigger_tf=str(candidate.trigger_timeframe or "").lower(),
                            candidate=candidate)
                    except Exception:
                        _quiet = None
                    if _quiet is not None and str(_quiet.signal_id) != str(candidate.signal_id):
                        stats["same_zone_quiet"] = stats.get("same_zone_quiet", 0) + 1
                        _t(candidate)["same_zone_quiet"] = _t(candidate).get("same_zone_quiet", 0) + 1
                        continue
                    # THE 2% LAW: the new licence may open only >=2% (fixed,
                    # identical for every setup) away from the price at which
                    # the last signal of this tuple was CONFIRMED.
                    try:
                        _sep = float(getattr(SETTINGS, "license_min_sep_pct", 0.02) or 0.0)
                        _last_px = last_confirmed_entry(candidate.symbol, candidate.trigger_timeframe,
                                                        candidate.setup_code)
                        _px = float(candidate.planned_entry or candidate.entry_zone_bottom or 0.0)
                        if (_sep > 0.0 and _last_px and _px
                                and abs(_px - float(_last_px)) < _sep * abs(float(_last_px))):
                            stats["license_sep_block"] = stats.get("license_sep_block", 0) + 1
                            t = _t(candidate); t["sep2pct"] = t.get("sep2pct", 0) + 1
                            print(
                                f"licence refused {candidate.symbol}/{candidate.setup_code}/"
                                f"{candidate.trigger_timeframe}: {_px:g} is only "
                                f"{abs(_px - float(_last_px)) / abs(float(_last_px)) * 100:.2f}% "
                                f"from last confirmed {_last_px:g} (<{_sep:.0%})"
                            )
                            continue
                    except Exception as exc:
                        print(f"licence distance gate skipped {candidate.signal_id}: {exc}")
                if SETTINGS.skip_dead_gate_candidates and not candidate.execution_ready:
                    # A failing mandatory gate can never be repaired later, so
                    # this candidate can never confirm. Keep it educational,
                    # but do not track it: no Approaching spam, no symbol lock.
                    blocked = [
                        gate for gate, valid in candidate.mandatory_gates.items() if not valid
                    ]
                    candidate.metadata["execution_blocked_gates"] = blocked
                    stats["dead_gate"] = stats.get("dead_gate", 0) + 1
                    t = _t(candidate); t["dead_gate"] += 1
                    for g in blocked:
                        t["blocked"][g] = t["blocked"].get(g, 0) + 1
                    # A private 15m candidate with a dead mandatory gate can
                    # never become GOLDEN/executable.  It is neither persisted
                    # nor converted into the public DEAD_GATE analysis card.
                    if _tc15_private:
                        continue
                    # Viva 2026-09-13 «فقط سیگنال‌های به‌دیتابیس‌رسیده هشدار
                    # و آپدیت می‌گیرند»: a dead-on-arrival alert is recorded as
                    # a DEAD_GATE row (tracks the lineage, consumes NO licence,
                    # is never monitored) and only then may it post. An alert
                    # without a row is a ghost — no updates could ever attach.
                    candidate.status = "DEAD_GATE"
                    try:
                        # This branch really may publish, so identity is minted
                        # here—not for every detector row rejected above/below.
                        reserve_public_code(candidate)
                        _dead_saved = add_candidate(candidate)
                    except Exception as exc:
                        print(f"Dead-gate identity/store failed {candidate.signal_id}: {exc}")
                        _dead_saved = False
                    if not _dead_saved:
                        try:
                            release_unattached_public_code(candidate.signal_id)
                        except Exception:
                            pass
                    if _dead_saved and not _dead_gate_recently_alerted(candidate):
                        _educate(candidate, _chart_frame(candidate, bundle))
                    continue
                # Execution capacity is intentionally NOT checked here. Public
                # watches and pre-confirmation ready chains consume no confirmed
                # seat; the confirmation persistence boundary is the sole place
                # where a third (symbol, trigger, setup) position may be refused.
                previous = find_similar(candidate)
                # A private score-window holder owns this semantic scenario but
                # no Telegram identity.  Refresh it in place so a detector-side
                # score upgrade reaches the 10-second monitor; superseding it
                # would collide with its durable semantic reservation.
                if previous and str(previous.status or "").upper() == "QUALITY_HOLD":
                    try:
                        absorb_update_into_chain(previous, candidate)
                        _mark_quality_hold_dirty(previous.signal_id)
                        stats["score10_hold_refreshed"] = int(
                            stats.get("score10_hold_refreshed", 0)) + 1
                        _t(candidate)["score10_hold_refreshed"] = \
                            _t(candidate).get("score10_hold_refreshed", 0) + 1
                    except Exception as _hold_absorb_exc:
                        _t(candidate)["score10_hold_error"] = \
                            _t(candidate).get("score10_hold_error", 0) + 1
                        print(f"SCORE10_HOLD_REFRESH_ERROR | "
                              f"{candidate.signal_id} | {_hold_absorb_exc}")
                    continue
                # A generated candidate is a separate possible position.  Never
                # inherit an earlier candidate's public code merely because its
                # symbol/trigger matches: multiple paper trades are allowed on
                # that pair and each confirmed trade must retain its own links.
                if previous and not is_material_update(previous, candidate):
                    _t(candidate)["dup"] += 1
                    continue  # identical state: leave the visible alert alone

                # New TECHCLASSIC 15m work is intentionally the only active
                # private-admission lane.  It acquires durable semantic identity
                # without a display code, cadence slot, Telegram message or
                # public concurrency seat; the monitor will release one atomic
                # confirmation package only if the first valid confirmation is
                # graded GOLDEN.
                if _tc15_private:
                    candidate.status = "QUALITY_HOLD"
                    candidate.metadata["techclassic_private_admitted_at"] = \
                        datetime.now(timezone.utc).isoformat(timespec="seconds")
                    candidate.metadata["techclassic_private_release_rule"] = \
                        "FIRST_VALID_CONFIRMATION_MUST_BE_GOLDEN"
                    try:
                        _private_saved = bool(add_candidate(candidate))
                    except Exception as _private_add_exc:
                        _private_saved = False
                        print(f"TECHCLASSIC_15M_PRIVATE_STORE_ERROR | "
                              f"{candidate.signal_id} | {_private_add_exc}")
                    if not _private_saved:
                        _t(candidate)["add_failed"] = \
                            _t(candidate).get("add_failed", 0) + 1
                        _t(candidate)["dup"] += 1
                        continue
                    stats["techclassic_15m_private_admitted"] = int(
                        stats.get("techclassic_15m_private_admitted", 0)) + 1
                    _t(candidate)["private_golden_hold"] = int(
                        _t(candidate).get("private_golden_hold", 0)) + 1
                    print(f"TECHCLASSIC_15M_PRIVATE_ADMIT | {candidate.symbol} | "
                          f"score={candidate.score} | {candidate.signal_id}")
                    continue

                # New rows continue as public WATCH chains. The historical
                # score-window QUALITY_HOLD branch is retired; legacy holders
                # above remain refreshable/releasable after reaching the active floor.
                # Delete Telegram posts only for a proven update of this same
                # scenario lineage. Same-symbol / same-trigger setups can be
                # independent and must remain visible.
                # R62-ARENA (audit W1): the budget is checked BEFORE the prior
                # lineage is superseded — a deferred replacement used to delete
                # the live chain's posts and then never publish its successor.
                _is_watch62 = str((candidate.metadata or {}).get("viva_state") or "").upper().startswith("S0_WATCH")
                if (not _score10_cadence_bypass(candidate)
                        and ((not _is_watch62 and not _budget_ok(candidate))
                             or (_is_watch62 and _watch_budget["left"] <= 0))):
                    stats["edu_cycle_deferred"] = stats.get("edu_cycle_deferred", 0) + 1
                    _t(candidate)["budget_deferred"] = _t(candidate).get("budget_deferred", 0) + 1
                    # ── R99q31h: the same rule the educate path already follows
                    # (R99q15) — a budget deferral is NOT a ghost. Hold it for
                    # the end-of-cycle retry with the freed budget instead of
                    # silently dropping it (that drop is why PINVAL showed
                    # ready_new=4 and 58 straight into the void).
                    try:
                        _deferred_edu.append((candidate, _chart_frame(candidate, bundle)))
                    except Exception as _de31:
                        print(f"deferral queue warning {getattr(candidate, 'signal_id', '?')}: {_de31}")
                    continue  # not persisted; next scan retries when budget frees
                # Keep concurrency ownership and the futures trigger grid. The
                # retired weekly wallet, session licence and legacy hourly pace
                # no longer participate in futures publication.
                try:
                    from analysis import tiered_scan as _tier99j
                    if not _tier99j.concurrent_ok_for_setup(
                            str(getattr(candidate, "setup_code", "") or ""),
                            _scan_open_by_setup):
                        stats["tier_cap_skip"] = stats.get("tier_cap_skip", 0) + 1
                        _t(candidate)["tier_deferred"] = _t(candidate).get("tier_deferred", 0) + 1
                        continue
                    _trig7 = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
                    if _trig7 not in _tier99j.SETUP_TRIGGER_TFS:
                        stats["bias_only_skip"] = stats.get("bias_only_skip", 0) + 1
                        _t(candidate)["bias_only_skip"] = _t(candidate).get("bias_only_skip", 0) + 1
                        continue
                except Exception:
                    pass

                # Reserve the exact cross-worker slot BEFORE superseding an old
                # lineage or minting public identity. A full book therefore
                # cannot delete/replace a visible chain and leave a ghost.
                try:
                    from analysis.publication_cadence import reserve_publication
                    _candidate_cadence_reservation = reserve_publication(
                        candidate, "alert")
                except Exception as _cadence_reserve_exc:
                    _candidate_cadence_reservation = None
                    print(f"PUBLICATION_CADENCE_RESERVE_ERROR | "
                          f"{candidate.signal_id} | alert | {_cadence_reserve_exc}")
                if (_candidate_cadence_reservation is None
                        or not _candidate_cadence_reservation.allowed):
                    stats["hourly_cadence_deferred"] = int(
                        stats.get("hourly_cadence_deferred", 0)) + 1
                    _t(candidate)["hourly_cadence_deferred"] = int(
                        _t(candidate).get("hourly_cadence_deferred", 0)) + 1
                    continue

                # Every gate has passed and this candidate is about to acquire
                # durable/public state. Reserve public identity exactly once.
                try:
                    reserve_public_code(candidate)
                except Exception as exc:
                    stats["errors"] += 1
                    _t(candidate)["reservation_failed"] = \
                        _t(candidate).get("reservation_failed", 0) + 1
                    try:
                        from analysis.publication_cadence import release_publication
                        release_publication(candidate, _candidate_cadence_reservation)
                    except Exception:
                        pass
                    print(f"Public-code reservation failed {candidate.signal_id}: {exc}")
                    continue  # fail closed; never publish an unreserved code
                for prior in supersede_alert_lineage(candidate):
                    try:
                        _prior_setup = str(getattr(prior, "setup_code", "") or "").upper()
                        if _prior_setup:
                            _scan_open_by_setup[_prior_setup] = max(
                                0, int(_scan_open_by_setup.get(_prior_setup, 0) or 0) - 1)
                    except Exception:
                        pass
                    try:
                        release_symbol_lock(prior.symbol, prior.signal_id)
                    except Exception:
                        pass
                    purge_candidate_alert_posts(prior)
                    purge_pro_watch_post(prior)
                # Live alerts replace themselves on meaningful new information;
                # symbol locks would hide those updates, so discovery has no lock.
                if not add_candidate(candidate):
                    _t(candidate)["add_failed"] = _t(candidate).get("add_failed", 0) + 1
                    _t(candidate)["dup"] += 1
                    try:
                        release_unattached_public_code(candidate.signal_id)
                    except Exception:
                        pass
                    try:
                        from analysis.publication_cadence import release_publication
                        release_publication(candidate, _candidate_cadence_reservation)
                    except Exception:
                        pass
                    continue
                _new_setup = str(getattr(candidate, "setup_code", "") or "").upper()
                if _new_setup:
                    _scan_open_by_setup[_new_setup] = int(
                        _scan_open_by_setup.get(_new_setup, 0) or 0) + 1
                # Advisory is asynchronous and isolated: a Gemini timeout can
                # never block detection, confirmation, risk or Telegram send.
                # Gemini is an optional non-execution advisory. Keep its provider
                # import, thread-pool work and persistence fully off unless the
                # operator explicitly enables GEMINI_ADVISOR_ENABLED=1.
                if str(os.getenv("GEMINI_ADVISOR_ENABLED", "0") or "0").strip().lower() \
                        in {"1", "true", "on", "yes"}:
                    try:
                        from ai.gemini_advisor import request_advisory_async
                        request_advisory_async(candidate)
                    except Exception as exc:
                        print(f"Gemini advisory enqueue warning {candidate.signal_id}: {exc}")
                # the detailed alert must exist BEFORE the row counts as a new
                # chain — when the cycle budget is exhausted the candidate is
                # left unpersisted so the very next scan retries it (nothing
                # lost, only smoothed).
                _cand_frame = _chart_frame(candidate, bundle)
                if not _educate(candidate, _cand_frame):
                    _t(candidate)["educate_failed"] = _t(candidate).get("educate_failed", 0) + 1
                    # R99q15 (his 10-16 question «چرا … ۹۰ درصد پینوال هشدار
                    # داده و بعدش کمی آلبروکس و …»): a BUDGET deferral is not a
                    # ghost. ALBROX/TC/TLBREAK chains were minted, deferred by
                    # the cycle budget and retired as UNPOSTED in the same
                    # breath — 22 ALBROX mints are sitting UNPOSTED in prod
                    # right now, i.e. their early alert never reached the
                    # channel. Deferred candidates are now held here and retried
                    # at the END of the cycle (the budget frees as other setups
                    # finish); only a candidate that fails BOTH passes is
                    # ghost-retired as UNPOSTED.
                    _deferred_edu.append((candidate, _cand_frame))
                    continue
                stats["new"] += 1
                _t(candidate)["ready_new"] += 1
                # Quota accounting is already atomically committed by
                # _educate(). Legacy weekly/daily/session/hourly books are not
                # spent by futures publications anymore.
            # Receipt commit is deliberately after detector + funnel work. A
            # symbol-level exception above leaves the bar due for replay.
            _discovery_mark_processed(symbol, bundle, _actual_due)
            if index % 10 == 0:
                _release_if_memory_pressure("discovery-pressure")
                print(f"  scanned {index}/{len(symbols)} • new educational setups: {stats['new']}")
        except Exception as exc:
            stats["errors"] += 1
            if _candidate_in_funnel is not None:
                try:
                    _failed_tally = _t(_candidate_in_funnel)
                    # Do not double-count a candidate that already reached a
                    # terminal branch and was followed by an unrelated symbol-
                    # level failure (for example, the progress logger).
                    if _funnel_terminal_count(_failed_tally) \
                            <= _candidate_terminal_before:
                        _failed_tally["funnel_exception"] = \
                            _failed_tally.get("funnel_exception", 0) + 1
                except Exception:
                    pass
            if (_candidate_in_funnel is not None
                    and _candidate_cadence_reservation is not None):
                _settle_publication_cadence(
                    _candidate_in_funnel, "alert",
                    _candidate_cadence_reservation, False)
            print(f"Discovery error {symbol}: {exc}")
    # ── R99q15 DEFERRED-EDUCATION RETRY (see the deferral above): every chain
    # the cycle budget could not post gets ONE more chance with the freed
    # budget. A candidate that still cannot post is retired as a ghost so the
    # next scan re-mints it (nothing is left monitored-but-unposted).
    for _dc, _dfr in _deferred_edu:
        if _SHUTDOWN:
            break
        try:
            if _educate(_dc, _dfr, relaxed=True):
                stats["edu_retry_posted"] = stats.get("edu_retry_posted", 0) + 1
                stats["new"] += 1
                # _educate owns the same atomic reservation/commit boundary in
                # both the first pass and retry pass; no back-door spend exists.
                continue
        except Exception as _dr_exc:
            print(f"deferred education retry error {getattr(_dc, 'signal_id', '?')}: {_dr_exc}")
        try:
            from database.candidate_store import set_status as _set_st62b
            _set_st62b(_dc.signal_id, "UNPOSTED")
        except Exception as _gh_exc2:
            print(f"ghost-chain retire failed {getattr(_dc, 'signal_id', '?')}: {_gh_exc2}")
    cleanup_candidates()
    try:  # Viva 2026-09-13: the funnel must be READABLE from the DB
        from database.bot_kv import get_json as _gkv, set_json as _skv
        try:
            from analysis.quality_engine import _live_styles as _ls
            _streams = ",".join(_ls())
        except Exception:
            _streams = "?"
        try:
            from analysis import tiered_scan as _tier99s
            _by99 = dict(_scan_open_by_setup)
            _slots99 = {str(_k): {"open": int(_v),
                                  "cap": int(_tier99s.setup_cap(_k))}
                        for _k, _v in _by99.items()}
            # Legacy/Spot wallet remains readable for diagnostics. Futures
            # publication no longer consults or spends this book.
            _lic99 = _tier99s.weekly_licence_snapshot(
                list(_slots99.keys()) + ["PINVAL", "ALBROX", "TLBREAK",
                                         "TECHCLASSIC", "SPOT"])
            for _k in ("PINVAL", "ALBROX", "TLBREAK", "TECHCLASSIC", "SPOT"):
                _slots99.setdefault(_k, {"open": 0,
                                         "cap": int(_tier99s.setup_cap(_k))})
        except Exception:
            _slots99, _lic99 = {}, {}
        # Every ``seen`` candidate must finish in exactly one primary funnel
        # outcome. A non-zero remainder is itself persisted, so the next silent
        # setup can be located without production-log archaeology.
        _reconcile_funnel_tally(tally)
        _summary = {
            "when": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "streams": _streams,
            "detected": stats.get("detected", 0), "new": stats.get("new", 0),
            "errors": stats.get("errors", 0),
            "absorbed": stats.get("chain_absorbed", 0),
            "quiet": stats.get("same_zone_quiet", 0),
            "liccap": stats.get("chain_license_cap", 0),
            "sep2pct": stats.get("license_sep_block", 0),
            "updthrottle": stats.get("update_throttled", 0),
            "deadgate": stats.get("dead_gate", 0),
            "pre_tp1": stats.get("suppressed_pre_tp1", 0),
            "deferred": stats.get("edu_cycle_deferred", 0),
            "tally": tally,
            "slots": _slots99,
            "licence_week": _tier99s.week_key(),
            "licence": _lic99,
        }
        _skv("scan_summary", _summary)
        # keep the last 24 cycles so «چرا این سیکل پیام نداد» is always
        # answerable from the DB after the fact, not just for the newest one
        _hist = _gkv("scan_history", []) or []
        _hist.append(_summary)
        _skv("scan_history", _hist[-24:])
    except Exception:
        pass
    # Viva 09-17 silence pulse: four consecutive empty scans (or any error)
    # prints ONE diagnostic line to the results chat so «چرا پیام نیامد» is
    # answerable from the channel itself, with the exact gate counters.
    global _QUIET_RUN
    if stats.get("detected", 0) == 0 and stats.get("new", 0) == 0:
        _QUIET_RUN += 1
    else:
        _QUIET_RUN = 0
    if _QUIET_RUN >= 4 or stats.get("errors", 0) > 0:
        try:
            from bot.messages_v7 import send_message as _sm9, CHAT_ID_RESULTS, CHAT_ID_ADMIN
            _t9 = tally or {}
            _seen9 = sum(t["seen"] for t in _t9.values())
            _low9 = sum(t["low_score"] for t in _t9.values())
            # R99p (his «یعنی چی؟؟»): the pulse hid 9 counters — show them.
            _dup9 = sum(t.get("dup", 0) for t in _t9.values())
            _add9 = sum(t.get("add_failed", 0) for t in _t9.values())
            _edf9 = sum(t.get("educate_failed", 0) for t in _t9.values())
            _lic9 = " ".join(f"{_sc}:{_t.get('license_cap', 0)}"
                             for _sc, _t in sorted(_t9.items())
                             if _t.get("license_cap"))
            _sm9(
                f"🩺 پالس اسکن • {len(symbols)} نماد • seen={_seen9} • "
                f"absorbed={stats.get('chain_absorbed', 0)} • "
                f"liccap={stats.get('chain_license_cap', 0)} • "
                f"quiet={stats.get('same_zone_quiet', 0)} • "
                f"low_score={_low9} • errors={stats.get('errors', 0)} • "
                f"dup={_dup9} gated={stats.get('gated', 0)} "
                f"sep2={stats.get('license_sep_block', 0)} "
                f"dead={stats.get('dead_gate', 0)} "
                f"pretp1={stats.get('suppressed_pre_tp1', 0)} "
                f"budget={stats.get('edu_cycle_deferred', 0)} "
                f"tier={stats.get('tier_cap_skip', 0)} "
                f"addfail={_add9} edufail={_edf9} • "
                f"liccap_by={_lic9 or '-'} • "
                f"پیام نیامد چون هیچ ستاپی از گیت‌ها عبور نکرد",
                CHAT_ID_RESULTS or CHAT_ID_ADMIN,
            )
            _QUIET_RUN = 0
        except Exception as _p9:
            print(f"scan pulse skipped: {_p9}")
    try:
        from analysis import onchain_free as _oc2
        _ctx_line = _oc2.context_line_fa()
        if _ctx_line:
            print(f"Flow context (context only, never a gate): {_ctx_line}")
            stats["flow_context"] = _ctx_line
    except Exception:
        pass
    duration = time.monotonic() - started
    print(
        f"Discovery scan finished in {duration:.1f}s • "
        f"detected={stats['detected']} new={stats['new']} errors={stats['errors']} • "
        f"deadgate={stats.get('dead_gate', 0)} "
        f"absorbed={stats.get('chain_absorbed', 0)} quiet={stats.get('same_zone_quiet', 0)} "
        f"liccap={stats.get('chain_license_cap', 0)} sep2pct={stats.get('license_sep_block', 0)} "
        f"updthrottle={stats.get('update_throttled', 0)} "
        f"deferred={stats.get('edu_cycle_deferred', 0)}"
    )
    # Per-setup funnel (observability only): seen -> execution-ready/blocked.
    for sc in sorted(tally):
        t = tally[sc]
        blocked = ",".join(f"{g}:{n}" for g, n in sorted(t["blocked"].items())) or "-"
        print(
            f"  funnel {sc:8s} seen={t['seen']} ready_new={t['ready_new']} "
            f"dead_gate={t['dead_gate']}[{blocked}] low_score={t['low_score']} "
            f"dup={t['dup']} absorbed={t.get('absorbed',0)} quiet={t.get('same_zone_quiet',0)} "
            f"liccap={t.get('license_cap',0)} pace={t.get('weekly_pace_deferred',0)} "
            f"week={t.get('weekly_deferred',0)} sep2={t.get('sep2pct',0)} preTp1={t['suppressed_pre_tp1']} "
            f"budget={t.get('budget_deferred',0)} addfail={t.get('add_failed',0)} edufail={t.get('educate_failed',0)}"
        )
    try:
        import analysis.setups_experimental as _exp
        pol = _exp.drain_polarity_rejects()
        if pol:
            print("  polarity-rejects: " + ", ".join(f"{k}:{n}" for k, n in sorted(pol.items())))
        rec = _exp.drain_polarity_recovers()
        if rec:
            print("  polarity-recovers: " + ", ".join(f"{k}:{n}" for k, n in sorted(rec.items())))
        admission = _exp.drain_pinval_admission_rejects()
        if admission:
            print("  pinval-admission-rejects: "
                  + ", ".join(f"{k}:{n}" for k, n in sorted(admission.items())))
    except Exception as _e:
        print(f"polarity-rejects diagnostic unavailable: {_e}")
    try:   # one per-pass cost line — cumulative totals hid LRU regressions
        from data.fetcher import cost_delta as _cd68, market_cache_stats as _mcs68
        _c68 = _cd68(_market_cost_before)
        _m68 = _mcs68()
        try:
            from data.history_store import history_cost_counters as _hc68
            _hnow68 = _hc68()
            _h68 = {k: int(v or 0) - int(_history_cost_before.get(k, 0) or 0)
                    for k, v in _hnow68.items()}
        except Exception:
            _h68 = {}
        stats["venue_req"] = _c68.get("kline_calls", 0)
        stats["cold_tapes"] = _c68.get("tape_cold_fetches", 0)
        stats["candles_dl"] = _c68.get("candles_downloaded", 0)
        stats["tape_evictions"] = _c68.get("tape_evictions", 0)
        print(f"  tape-cost pass venue_req={_c68.get('kline_calls',0)} "
              f"cache_hits={_c68.get('kline_cache_hits',0)} "
              f"cold={_c68.get('tape_cold_fetches',0)} "
              f"growth={_c68.get('tape_growth_fetches',0)} "
              f"small_sync={_c68.get('tape_small_syncs',0)} "
              f"fresh_coalesced={_c68.get('tape_fresh_coalesced',0)} "
              f"idle_skip={_c68.get('tape_idle_skips',0)} "
              f"evict={_c68.get('tape_evictions',0)} "
              f"candles_dl={_c68.get('candles_downloaded',0)} "
              f"resident={_m68.get('tapes',0)}/{_m68.get('tape_cap',0)} "
              f"route_frames={_m68.get('route_entries',0)} "
              f"deep_mem_hit={_h68.get('memory_hits',0)} "
              f"deep_kv={_h68.get('kv_loads',0)}")
    except Exception:
        pass
    # ── R99q15 ADAPTIVE DEEP CADENCE (his 10-16 verbatim: «هر ۶۰ دقیقه نیازه که
    # دوباره اسکن عمیق بکنه .. مگر اینکه موارد خوبی پیدا بکنه بین ۲۰۰ کوین برتر
    # اول مارکت کپ بجز استیبل‌کوین ها و توکنیزه ها»). A pass that produced real
    # new setups opens a burst window: the next deep passes then run on the fast
    # cadence (5 min) instead of 60, and the window closes by itself when the
    # market goes quiet again.
    try:
        from analysis.tiered_scan import mark_deep_result as _mark_deep
        _good = int(stats.get("new", 0) or 0)
        _mark_deep(_good)
        from analysis.tiered_scan import deep_minutes as _deep_min15
        print(f"  deep-cadence: good_finds={_good} interval_now={_deep_min15()}m")
    except Exception as _e15:
        print(f"deep-cadence mark skipped: {_e15}")
    try:
        from data.fetcher import set_tape_pass as _clear_tape_pass
        _clear_tape_pass(())
    except Exception:
        pass
    return stats


# ── SPOT lane (round 15, phase 5) ─────────────────────────────────────────
# Viva 09-22: «هیچی از اسپات نگفتی، آماده است؟» + he handed over VIVA-MON-SPOT.
# The lane runs the SPOT engine (LONG only · bullish shapes only · TLBREAK +
# TECHCLASSIC · 4h/1d/3d/1w · LOG-scale chart · green measured box) on the same
# liquidity watchlist, one full pass per hour, and publishes ONLY fully-formed
# signals — NO daily budget (Viva 09-28, r56: «محدودیت اسپات نداریم … هر وقت
# موقعیت بود بیام بده»): a symbol may break an important pattern/trend area in
# SEVERAL timeframes the same day and every one of them is delivered. The only
# anti-spam layer is the per (symbol, tf, shape) stamp window. Cost-control
# default is off (SPOT_ENGINE_ENABLED=0); the product contract below remains
# unchanged and can be re-enabled explicitly without losing its 1d frame.
def _setup_deep_scan_enabled() -> bool:
    """Whether the broad setup deep scan (discovery pass) may run.

    Owner decision (Hypermany, 2026-12-13): setup deep scan is OFF until the
    per-wallet replacement is live. Default is OFF in code, so a missing or
    stale Railway variable can never re-enable the scan. Set
    SETUP_DEEP_SCAN_ENABLED=1 only by explicit owner instruction.
    """
    return str(os.getenv("SETUP_DEEP_SCAN_ENABLED", "0") or "0").strip().lower() \
        in {"1", "true", "on", "yes"}


def _spot_enabled() -> bool:
    """Whether any Spot discovery/urgent-watch/line-watch work may run.

    Cost-control default is OFF. Set SPOT_ENGINE_ENABLED=1 to resume the lane;
    this local default does not change any already-running deployment's env.
    """
    return str(os.getenv("SPOT_ENGINE_ENABLED", "0") or "0").strip().lower() \
        in {"1", "true", "on", "yes"}


def _spot_stamp(key: str, window_hours: float, commit: bool = True) -> bool:
    """True when this exact spot signal was already published inside the window.

    r29 (Viva 09-25, «موتور اسپات از ۲ روز قبل هیچ فعالیتی نداره»): the old
    call STAMPED BEFORE the send, so one failed chart/Telegram attempt burned
    that (symbol, tf, shape) for the whole dedupe window — with sends failing
    the lane went silent while `found` kept counting. The check is now
    read-only (commit=False); the marker is written ONLY after a successful
    publish."""
    try:
        from database.bot_kv import get_json as _g, set_json as _s
        now = time.time()
        data = {k: float(v) for k, v in (_g("spot_published", {}) or {}).items()
                if now - float(v) < 24 * 3600 * max(1.0, float(window_hours) / 24.0)}
        if key in data:
            return True
        if commit:
            data[key] = now
            _s("spot_published", data)
        return False
    except Exception:
        return False


def _spot_tf_position_hours() -> float:
    try:
        return max(1.0, float(os.getenv("SPOT_ONE_POSITION_HOURS", "24") or 24))
    except Exception:
        return 24.0


def _spot_lane(value: str = "") -> str:
    """Normalize ownership to the legacy LIVE lane or an explicit MACRO lane."""
    return "MACRO" if str(value or "").strip().upper() == "MACRO" else "LIVE"


def _spot_tf_position_key(symbol: str, tf: str, lane: str = "LIVE",
                          geometry_id: str = "") -> str:
    base = f"{str(symbol or '').upper()}|{str(tf or '').upper()}"
    if _spot_lane(lane) == "MACRO":
        base += "|MACRO"
    geometry = str(geometry_id or "").strip().lower()
    return f"{base}|G|{geometry}" if geometry else base


def _spot_tf_position_open(symbol: str, tf: str, lane: str = "LIVE",
                           geometry_id: str = "") -> bool:
    """Return whether this exact Symbol+TF+fingerprint owns a live position.

    The three-argument form keeps rolling-deploy compatibility with historical
    symbol/TF markers. Current detector rows always pass their fingerprint, so
    valid sibling geometries do not suppress one another.
    """
    try:
        from database.bot_kv import get_json as _g
        import time as _t
        data = _g("spot_tf_position", {}) or {}
        ts = float(data.get(_spot_tf_position_key(
            symbol, tf, lane, geometry_id)) or 0)
        return bool(ts and _t.time() - ts < _spot_tf_position_hours() * 3600.0)
    except Exception:
        return False


def _spot_tf_position_commit(symbol: str, tf: str, lane: str = "LIVE",
                             geometry_id: str = "") -> None:
    """Stamp an exact geometry only after a successful Telegram publish."""
    try:
        from database.bot_kv import get_json as _g, set_json as _s
        import time as _t
        data = {k: v for k, v in (_g("spot_tf_position", {}) or {}).items()
                if _t.time() - float(v or 0) < 10 * 24 * 3600.0}
        data[_spot_tf_position_key(symbol, tf, lane, geometry_id)] = _t.time()
        _s("spot_tf_position", data)
    except Exception:
        pass


def _spot_tf_position_clear(symbol: str, tf: str, lane: str = "LIVE",
                            geometry_id: str = "") -> None:
    """Release only the terminal fingerprint's active-position marker."""
    try:
        from database.bot_kv import get_json as _g, set_json as _s
        data = dict(_g("spot_tf_position", {}) or {})
        exact = _spot_tf_position_key(symbol, tf, lane, geometry_id)
        legacy = _spot_tf_position_key(symbol, tf, lane)
        data.pop(exact, None)
        # A lone pre-fingerprint marker can only belong to this rolling-deploy
        # position. Never remove it when exact sibling seats exist.
        exact_prefix = legacy + "|G|"
        if geometry_id and not any(str(key).startswith(exact_prefix) for key in data):
            data.pop(legacy, None)
        elif not geometry_id:
            data.pop(legacy, None)
        _s("spot_tf_position", data)
    except Exception:
        pass


def _spot_symbol_owner_hours() -> float:
    """At least two hourly rounds share one owner; live positions hold longer."""
    try:
        return max(3.0, float(os.getenv("SPOT_SYMBOL_OWNER_HOURS", "6") or 6))
    except Exception:
        return 6.0


def _spot_symbol_position_key(symbol: str, tf: str = "", lane: str = "LIVE",
                              geometry_id: str = "") -> str:
    from analysis.spot_engine import spot_symbol_owner_key
    base = spot_symbol_owner_key(symbol, tf, _spot_lane(lane))
    geometry = str(geometry_id or "").strip().lower()
    return (f"{base}|TF|{str(tf or '').upper()}|G|{geometry}"
            if geometry else base)


def _spot_symbol_position_open(symbol: str, tf: str = "",
                               lane: str = "LIVE",
                               geometry_id: str = "") -> bool:
    """Duplicate guard scoped to the exact current geometry when available."""
    sym = str(symbol or "").upper()
    owner_lane = _spot_lane(lane)
    owner_tf = str(tf or "").lower()
    fingerprint = str(geometry_id or "").strip().lower()
    if not sym:
        return False
    try:
        from analysis.spot_engine import spot_positions_open
        for row in (spot_positions_open() or {}).values():
            if not isinstance(row, dict) or row.get("closed"):
                continue
            if str(row.get("symbol") or "").upper() != sym:
                continue
            row_lane = _spot_lane(row.get("spot_lane")
                                  or ("MACRO" if row.get("spot_macro") else "LIVE"))
            if row_lane != owner_lane:
                continue
            if fingerprint:
                if (str(row.get("tf") or "").lower() == owner_tf
                        and str(row.get("spot_pattern_id") or "").lower()
                        == fingerprint):
                    return True
            elif owner_lane == "LIVE" or str(row.get("tf") or "").lower() == owner_tf:
                return True
        from database.bot_kv import get_json
        marker = get_json("spot_symbol_owner", {}) or {}
        key = _spot_symbol_position_key(sym, owner_tf, owner_lane, fingerprint)
        ts = float(marker.get(key) or 0.0)
        return bool(ts and time.time() - ts < _spot_symbol_owner_hours() * 3600.0)
    except Exception:
        # A dedupe-store fault must not manufacture a fresh public identity.
        return True


def _spot_symbol_position_commit(symbol: str, tf: str = "",
                                 lane: str = "LIVE",
                                 geometry_id: str = "") -> None:
    """Commit this exact owner only after Telegram accepted the package."""
    try:
        from database.bot_kv import get_json, set_json
        now = time.time()
        state = {k: float(v or 0) for k, v in
                 (get_json("spot_symbol_owner", {}) or {}).items()
                 if now - float(v or 0) < 10 * 24 * 3600.0}
        state[_spot_symbol_position_key(
            symbol, tf, lane, geometry_id)] = now
        set_json("spot_symbol_owner", state)
    except Exception:
        pass


def _spot_symbol_position_clear(symbol: str, tf: str = "",
                                lane: str = "LIVE",
                                geometry_id: str = "") -> None:
    try:
        from database.bot_kv import get_json, set_json
        state = dict(get_json("spot_symbol_owner", {}) or {})
        state.pop(_spot_symbol_position_key(
            symbol, tf, lane, geometry_id), None)
        set_json("spot_symbol_owner", state)
    except Exception:
        pass


def _spot_geometry_owner_key(symbol: str, tf: str, geometry_id: str,
                             spot_lane: str = "LIVE") -> str:
    """Exact owner seat: Symbol+TF+fingerprint, never a symbol-wide lock."""
    from analysis.spot_engine import spot_symbol_owner_key
    base = spot_symbol_owner_key(symbol, tf, _spot_lane(spot_lane))
    return (f"{base}|TF|{str(tf or '').upper()}|G|"
            f"{str(geometry_id or '').strip().lower()}")


def _spot_geometry_owner_allows(symbol: str, tf: str, pattern: str,
                                geometry_id: str = "",
                                spot_lane: str = "LIVE") -> bool:
    """Validate only the exact Symbol+TF+fingerprint ownership seat."""
    sym = str(symbol or "").upper()
    lane = str(tf or "").lower()
    family = str(pattern or "").upper()
    fingerprint = str(geometry_id or "").strip().lower()
    if not (sym and lane and family):
        return False
    try:
        from analysis.spot_engine import spot_symbol_owner_key
        from database.bot_kv import get_json
        state = dict(get_json("spot_geometry_owner", {}) or {})
        if fingerprint:
            owner = state.get(_spot_geometry_owner_key(
                sym, lane, fingerprint, spot_lane))
            # Legacy symbol-wide rows remain audit evidence but cannot suppress
            # a current detector-owned fingerprint or its valid sibling.
            if owner is None:
                return True
        else:
            owner = state.get(spot_symbol_owner_key(
                sym, lane, _spot_lane(spot_lane)))
            if owner is None:
                return True
        if not isinstance(owner, dict):
            return False
        if time.time() - float(owner.get("ts") or 0.0) >= \
                _spot_symbol_owner_hours() * 3600.0:
            return True
        return bool(
            str(owner.get("tf") or "").lower() == lane
            and str(owner.get("pattern") or "").upper() == family
            and (not fingerprint or
                 str(owner.get("geometry_id") or "").strip().lower()
                 == fingerprint))
    except Exception:
        # Store uncertainty must not mint an unowned public chain.
        return False


def _spot_geometry_owner_commit(symbol: str, tf: str, pattern: str,
                                geometry_id: str = "",
                                spot_lane: str = "LIVE") -> bool:
    """Commit one exact fingerprint only after Telegram accepts its package."""
    sym = str(symbol or "").upper()
    lane = str(tf or "").lower()
    family = str(pattern or "").upper()
    fingerprint = str(geometry_id or "").strip().lower()
    if not (sym and lane and family and fingerprint):
        return False
    try:
        from database.bot_kv import get_json, set_json
        now = time.time()
        ttl = _spot_symbol_owner_hours() * 3600.0
        raw = dict(get_json("spot_geometry_owner", {}) or {})
        state = {
            key: value for key, value in raw.items()
            if isinstance(value, dict)
            and now - float(value.get("ts") or 0.0) < ttl
        }
        key = _spot_geometry_owner_key(sym, lane, fingerprint, spot_lane)
        current = state.get(key)
        if current and not (
                str(current.get("tf") or "").lower() == lane
                and str(current.get("pattern") or "").upper() == family
                and str(current.get("geometry_id") or "").lower() == fingerprint):
            return False
        state[key] = {"tf": lane, "pattern": family,
                      "geometry_id": fingerprint, "ts": now}
        return set_json("spot_geometry_owner", state) is not False
    except Exception:
        return False


def _spot_geometry_owner_clear(symbol: str, tf: str = "",
                               spot_lane: str = "LIVE",
                               geometry_id: str = "") -> None:
    try:
        from analysis.spot_engine import spot_symbol_owner_key
        from database.bot_kv import get_json, set_json
        state = dict(get_json("spot_geometry_owner", {}) or {})
        if geometry_id:
            state.pop(_spot_geometry_owner_key(
                symbol, tf, geometry_id, spot_lane), None)
        else:
            # Rolling-deploy compatibility: only the old broad key is removed.
            state.pop(spot_symbol_owner_key(
                symbol, tf, _spot_lane(spot_lane)), None)
        set_json("spot_geometry_owner", state)
    except Exception:
        pass


def _spot_candidate_owner_lane(candidate) -> str:
    md = getattr(candidate, "metadata", None) or {}
    return _spot_lane(md.get("spot_lane")
                      or ("MACRO" if md.get("spot_macro") else "LIVE"))


def _spot_item_owner_lane(item: dict) -> str:
    return _spot_lane((item or {}).get("spot_lane")
                      or ("MACRO" if (item or {}).get("spot_macro") else "LIVE"))


def _spot_candidate_stamp_key(candidate) -> str:
    md = getattr(candidate, "metadata", None) or {}
    lane_suffix = ("|MACRO" if _spot_lane(md.get("spot_lane")
                                           or ("MACRO" if md.get("spot_macro") else "LIVE"))
                   == "MACRO" else "")
    return (f"spot|{str(getattr(candidate, 'symbol', '') or '').upper()}|"
            f"{str(getattr(candidate, 'trigger_timeframe', '') or '').upper()}|"
            f"{str(md.get('pattern_type') or '').upper()}|"
            f"{str(md.get('spot_pattern_id') or 'legacy')}{lane_suffix}")


def _spot_candidate_pattern_retired(candidate) -> bool:
    try:
        from analysis.spot_engine import spot_pattern_is_retired
        md = getattr(candidate, "metadata", None) or {}
        return spot_pattern_is_retired(
            getattr(candidate, "symbol", ""), getattr(candidate, "trigger_timeframe", ""),
            str(md.get("spot_pattern_id") or ""))
    except Exception:
        return False


_SPOT_DOMINO_ALERT_PREFIX = {
    # Strongest-only publication: when the scanner first sees a later stage,
    # weaker unsent stages are obsolete and must never be backfilled in the
    # same minute.  Already-published stages remain immutable receipts.
    "initial": ("initial",),
    "touch": ("touch",),
    "break_watch": ("break_watch",),
    "break_close": ("break_close",),
}


def _spot_domino_alert_prefix(stage: str) -> tuple:
    """Return only the strongest currently observed pre-confirmation stage."""
    return _SPOT_DOMINO_ALERT_PREFIX.get(str(stage or "").lower(), ())


def _spot_warning_publication_plan(items) -> list[tuple]:
    """Freeze the one-stage scan plan before any claim/render side effect."""
    from analysis.spot_engine import spot_domino_stage

    plan = []
    for item in list(items or []):
        observed = spot_domino_stage(item)
        for stage in _spot_domino_alert_prefix(observed):
            plan.append((item, stage))
    return plan


def _spot_domino_display_stage(item: dict, domino_stage: str) -> str:
    """Give synthetic/observed nodes truthful, unambiguous public labels."""
    stage = str(domino_stage or "").lower()
    raw = str((item or {}).get("stage") or "").upper()
    if stage == "initial":
        return "INSIDE"
    if stage == "touch":
        return "TOUCH"
    if stage == "break_watch":
        return "RETEST" if raw == "RETEST" else "NEAR_BREAK"
    if stage == "break_close":
        return "BREAK_DOWN" if raw == "BREAK_DOWN" else "BREAK_UP"
    return raw or "INITIAL"


def _spot_atomic_chart_frame(candidate, frame, *, price: float = 0.0,
                             observed_at: str = "", event: str = "SPOT_STAGE",
                             source: str = "SPOT_FRAME_SNAPSHOT"):
    """Materialize one Spot quote that owns candle, tags, card and receipt."""
    if frame is None or getattr(frame, "empty", True):
        return None
    try:
        quote = float(price or frame["close"].iloc[-1])
    except Exception:
        return None
    clock = str(observed_at or datetime.now(timezone.utc).isoformat())
    try:
        from bot.messages_v7 import _materialize_lifecycle_event_snapshot
        return _materialize_lifecycle_event_snapshot(
            candidate, frame, {
                "event": str(event or "SPOT_STAGE"),
                "event_at": clock,
                "live_price": quote,
                "price_source": str(source or "SPOT_FRAME_SNAPSHOT"),
            })
    except Exception:
        return None


def _spot_publish_domino_alert_stage(item: dict, bundles: dict,
                                     domino_stage: str) -> dict:
    """Reserve, render and publish one required Spot alert stage.

    Reservation happens before rendering so every artifact is keyed by the one
    durable public id.  A render failure releases the claim because Telegram
    was never contacted; a send failure remains owned by the publication-state
    machine and is not blindly replayed here.
    """
    result = {"ok": False, "posted": False, "mid": 0, "reason": ""}
    try:
        from analysis.spot_engine import (
            build_spot_alert_candidate, spot_chain_abort_stage,
            spot_chain_claim_stage,
        )
        from bot.messages_v7 import (
            _publication_score_gate, _stage_chart, send_spot_alert,
        )
        payload = dict(item or {})
        payload["_domino_stage"] = str(domino_stage or "").lower()
        payload["stage"] = _spot_domino_display_stage(
            payload, payload["_domino_stage"])
        symbol = str(payload.get("symbol") or "").upper()
        tf = str(payload.get("tf") or "").lower()
        lane = _spot_item_owner_lane(payload)
        geometry = str(payload.get("spot_pattern_id") or "").strip().lower()
        # The complete public boundary (universe + score + geometry) must run
        # before a durable claim and before a 2304×1296 render.  Production
        # evidence showed 86 policy vetoes being labelled SEND_FAILED, leaving
        # 86 pending initial claims and replaying 63 symbols every Spot pass.
        candidate = build_spot_alert_candidate(payload)
        if not _publication_score_gate(candidate, "spot_watch"):
            result["reason"] = "POLICY_BLOCKED"
            return result
        claim = spot_chain_claim_stage(
            symbol, tf, lane, geometry, payload["_domino_stage"],
            public_code=str(payload.get("chain_code") or ""),
            event_at=(payload.get("detected_at") or payload.get("bar_ts")),
            independent_geometry=True)
        if claim.get("committed"):
            result.update({"ok": True, "mid": int(claim.get("message_id") or 0),
                           "reason": "COMMITTED"})
            return result
        if not claim.get("acquired"):
            result["reason"] = str(claim.get("reason") or "CLAIM_BLOCKED")
            return result
        payload["_domino_claim"] = claim
        payload["chain_code"] = str(claim.get("code") or "")
        candidate.signal_id = str(claim.get("code") or candidate.signal_id)
        candidate.metadata = dict(candidate.metadata or {})
        candidate.metadata["public_code"] = candidate.signal_id
        candidate.metadata["spot_domino_stage"] = payload["_domino_stage"]
        if claim.get("chart_required") is False:
            mid = int(send_spot_alert(
                payload, None, signal_id=candidate.signal_id,
                artifact_stage=f"spot_{payload['_domino_stage']}") or 0)
            if not mid:
                result["reason"] = "SEND_FAILED"
                return result
            result.update({"ok": True, "posted": True, "mid": mid,
                           "reason": "TEXT_PROGRESSION",
                           "code": candidate.signal_id,
                           "chart_reused": True})
            return result
        bundle = (bundles or {}).get(symbol)
        frame = bundle.get(tf) if bundle is not None else None
        if frame is None or not len(frame):
            spot_chain_abort_stage(
                symbol, tf, lane, geometry, payload["_domino_stage"],
                str(claim.get("token") or ""))
            result["reason"] = "FRAME_MISSING"
            return result
        ticker_event = bool(payload.get("_event_source") in {"ticker", "live"})
        frame = _spot_atomic_chart_frame(
            candidate, frame,
            price=float(payload.get("close") or 0.0),
            observed_at=str(payload.get("detected_at") or ""),
            event=str(payload.get("stage") or "SPOT_STAGE"),
            source=("SPOT_REALTIME_TICKER" if ticker_event
                    else "SPOT_DETECTION_SNAPSHOT"),
        )
        if frame is None:
            spot_chain_abort_stage(
                symbol, tf, lane, geometry, payload["_domino_stage"],
                str(claim.get("token") or ""))
            result["reason"] = "ATOMIC_SNAPSHOT_MISSING"
            return result
        artifact_stage = f"spot_{payload['_domino_stage']}"
        chart, file_id = _stage_chart(
            candidate, artifact_stage, frame, confirmed=False,
            live_snapshot=True)
        if not chart and not file_id:
            spot_chain_abort_stage(
                symbol, tf, lane, geometry, payload["_domino_stage"],
                str(claim.get("token") or ""))
            result["reason"] = "CHART_MISSING"
            return result
        mid = int(send_spot_alert(
            payload, chart, file_id=file_id, signal_id=candidate.signal_id,
            artifact_stage=artifact_stage) or 0)
        if not mid:
            result["reason"] = "SEND_FAILED"
            return result
        try:
            from analysis.spot_engine import spot_chart_budget_commit
            spot_chart_budget_commit(lane, required_lifecycle=True)
        except Exception:
            pass
        result.update({"ok": True, "posted": True, "mid": mid,
                       "reason": "PUBLISHED", "code": candidate.signal_id})
        return result
    except Exception as exc:
        result["reason"] = f"{type(exc).__name__}: {exc}"
        return result


def _spot_adopt_current_chain_code(candidate) -> str:
    """Adopt the durable geometry-bound Spot id after warning publication."""
    try:
        from analysis.spot_engine import spot_chain_snapshot
        md = dict(getattr(candidate, "metadata", None) or {})
        lane = _spot_candidate_owner_lane(candidate)
        book = spot_chain_snapshot(
            getattr(candidate, "symbol", ""),
            getattr(candidate, "trigger_timeframe", ""), lane)
        pid = str(md.get("spot_pattern_id") or "").lower()
        if (str(book.get("geometry_id") or "").lower() == pid
                and str(book.get("code") or "")):
            md["public_code"] = str(book["code"])
            md["spot_chain_one_id"] = True
            candidate.metadata = md
            candidate.signal_id = str(book["code"])
        return str(md.get("public_code")
                   or getattr(candidate, "signal_id", "") or "")
    except Exception:
        return str(getattr(candidate, "signal_id", "") or "")


def _spot_confirmation_alert_item(candidate, frame) -> dict:
    """Build the truthful closed-break warning that must parent confirmation."""
    md = dict(getattr(candidate, "metadata", None) or {})
    patterns = list(md.get("render_patterns") or md.get("pattern_commands") or [])
    pattern = patterns[0] if patterns else {}
    kind = str(md.get("pattern_type") or pattern.get("type") or "EDGE").upper()
    fa = rule = ""
    try:
        from analysis.patterns import pattern_info
        info = pattern_info(kind) or {}
        fa, rule = str(info.get("fa") or ""), str(info.get("rule_fa") or "")
    except Exception:
        pass
    close = float(getattr(candidate, "planned_entry", 0) or 0.0)
    edge = float(md.get("spot_broken_level") or close)
    atr = float(md.get("atr") or 0.0)
    try:
        if atr <= 0 and frame is not None and len(frame):
            atr = float((frame["high"].astype(float) - frame["low"].astype(float))
                        .tail(14).mean() or 0.0)
    except Exception:
        pass
    return {
        "stage": "BREAK_UP", "_event_source": "closed",
        "symbol": str(getattr(candidate, "symbol", "") or "").upper(),
        "tf": str(getattr(candidate, "trigger_timeframe", "") or "").lower(),
        "side": "HIGH", "pattern": kind, "pattern_fa": fa, "rule_fa": rule,
        "close": close, "edge": edge, "atr": atr,
        "market": dict(getattr(candidate, "market", None) or {}),
        "distance_pct": ((edge - close) / close * 100.0 if close else 0.0),
        "vol_ratio": 0.0, "pattern_commands": patterns,
        "spot_pattern_id": str(md.get("spot_pattern_id") or ""),
        "spot_macro": bool(md.get("spot_macro")),
        "spot_lane": _spot_candidate_owner_lane(candidate),
        "spot_macro_window": int(md.get("spot_macro_window") or 0),
        "chain_code": str(md.get("public_code")
                          or getattr(candidate, "signal_id", "") or ""),
        "bar_ts": str(md.get("spot_break_bar") or md.get("confirm_bar") or ""),
        "detected_at": str(getattr(candidate, "confirmed_at", "") or ""),
        "sig": (f"{str(getattr(candidate, 'symbol', '') or '').upper()}|"
                f"{str(getattr(candidate, 'trigger_timeframe', '') or '').lower()}|"
                f"{kind}|HIGH|CONFIRM_CLOSE"),
    }


def _spot_ensure_confirmation_predecessor(candidate, bundle) -> bool:
    """Validate the confirmation frame without backfilling obsolete alerts.

    A confirmation may attach to the strongest stage that was genuinely
    published earlier, or start directly when no warning was published.  It
    must never manufacture initial/touch/break messages retrospectively.
    """
    try:
        tf = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
        frame = bundle.get(tf) if bundle is not None else None
        return bool(frame is not None and len(frame))
    except Exception as exc:
        print(f"spot confirmation frame warning: {exc}")
        return False


def _spot_hit_pass(bundles: dict) -> int:
    """Publish TP1/TP2/TP3 as text progression under the geometry's one chart."""
    posted = 0
    try:
        from analysis.spot_engine import (
            spot_chain_abort_stage, spot_chain_claim_stage,
            spot_hit_scan, spot_position_commit, spot_positions_open,
        )
        from bot.messages_v7 import send_spot_hit
        for code, pos in list((spot_positions_open() or {}).items()):
            try:
                if not isinstance(pos, dict) or pos.get("closed"):
                    continue
                symbol = str(pos.get("symbol") or "").upper()
                tf = str(pos.get("tf") or "").lower()
                bundle = (bundles or {}).get(symbol)
                frame = bundle.get(tf) if bundle is not None else None
                if frame is None or not len(frame):
                    continue
                price = float(frame["close"].iloc[-1])
                hit = spot_hit_scan(pos, price)
                if not hit:
                    continue
                index = max(1, min(3, int(hit.get("index") or 1)))
                stage = f"h{index}"
                lane = _spot_lane(pos.get("spot_lane")
                                  or ("MACRO" if pos.get("spot_macro") else "LIVE"))
                geometry = str(pos.get("spot_pattern_id") or "").strip().lower()
                claim = spot_chain_claim_stage(
                    symbol, tf, lane, geometry, stage,
                    public_code=str(pos.get("code") or code),
                    event_at=(str(frame["timestamp"].iloc[-1])
                              if "timestamp" in frame.columns else None),
                    independent_geometry=True)
                if claim.get("acquired"):
                    if claim.get("chart_required") is not False:
                        spot_chain_abort_stage(
                            symbol, tf, lane, geometry, stage,
                            str(claim.get("token") or ""))
                        print(f"spot hit visual receipt unavailable {code}/{stage} — deferred")
                        continue
                elif not claim.get("committed"):
                    print(f"spot hit claim blocked {code}/{stage}: {claim.get('reason')}")
                    continue
                mid = int(send_spot_hit(
                    pos, hit, chart=None, file_id="",
                    slot=stage, chain_claim=claim) or 0)
                if not mid:
                    continue
                pos_after = spot_position_commit(
                    code, str(hit.get("kind") or ""), mid)
                posted += 1
                print(f"🪙 spot hit {hit.get('kind')} {symbol} {tf} "
                      f"stage={stage} mid={mid}")
                if str((pos_after or {}).get("closed") or "").upper() == "ALL_TARGETS":
                    _release_terminal_spot_event({
                        "event": "CLOSED", "source": "SPOTBREAK",
                        "public_code": str(pos.get("code") or code),
                        "symbol": symbol, "trigger_timeframe": tf,
                        "close_reason": "ALL_TARGETS",
                    })
            except Exception as exc:
                print(f"spot hit skip {code}: {exc}")
        return posted
    except Exception as exc:
        print(f"spot hit lane skipped: {exc}")
        return posted

def _spot_journey_book(symbol: str, tf: str, slot: str = "", chart: bool = False,
                       mid: int = 0, alert_mid: int = 0,
                       geometry_id: str = "", public_code: str = "",
                       spot_lane: str = "LIVE") -> dict:
    """Deprecated flat-ledger adapter, retained atomically for old receipts.

    Runtime V2 publication uses ``spot_chain_claim_stage/commit_stage`` with
    photo+text ids.  This adapter only adopts legacy s1…s4 records during a
    rolling deployment and may never clobber a newer public code.
    """
    try:
        import time as _t
        from analysis.spot_engine import spot_chain_bind_geometry
        from database.bot_kv import mutate_json
        key = (f"spot_chain|{str(symbol or '').upper()}|{str(tf or '').upper()}"
               + ("|MACRO" if _spot_lane(spot_lane) == "MACRO" else ""))
        fingerprint = str(geometry_id or "").strip().lower()
        code = str(public_code or "").strip()
        conflict = {"value": False}

        def _update(raw):
            meta, _ = spot_chain_bind_geometry(dict(raw or {}), fingerprint)
            if code and meta.get("code") and str(meta.get("code")) != code:
                conflict["value"] = True
                return meta
            if code and not meta.get("code"):
                meta["code"] = code
            if not meta.get("code"):
                conflict["value"] = True
                return meta
            if slot and mid:
                meta[str(slot)] = int(mid)
            if chart:
                meta["charts"] = int(meta.get("charts") or 0) + 1
            if mid:
                value = int(mid)
                meta["mid"] = value
                meta["head"] = int(meta.get("head") or 0) or value
                meta["n"] = int(meta.get("n") or 0) + 1
                if str(slot) in {"s4", "confirm"}:
                    meta["confirm"] = value
                else:
                    meta["last"] = value
            if alert_mid:
                meta["alert"] = int(alert_mid)
            meta["ts"] = _t.time()
            return meta

        stored = dict(mutate_json(key, _update, {}) or {})
        return {} if conflict["value"] else stored
    except Exception:
        return {}


def _spot_confirm_book(cand, mid: int, alert_mid: int = 0) -> None:
    """Open hit monitoring only after the V2 confirmation node is durable."""
    md = dict(getattr(cand, "metadata", None) or {})
    expected_code = str(md.get("public_code")
                        or getattr(cand, "signal_id", "") or "")
    lane = _spot_candidate_owner_lane(cand)
    try:
        from analysis.spot_engine import (
            spot_chain_snapshot, spot_chain_stage_mid, spot_position_open,
        )
        book = spot_chain_snapshot(
            getattr(cand, "symbol", ""),
            getattr(cand, "trigger_timeframe", ""), lane)
        if (str(book.get("code") or "") != expected_code
                or int(spot_chain_stage_mid(book, "confirm") or 0) != int(mid or 0)):
            print("spot confirmation ledger rejected stale geometry/code")
            return
        targets = (md.get("target_ladder") or {}).get("targets") or []
        if targets:
            spot_position_open(cand, [float(x) for x in targets], int(mid or 0))
    except Exception as exc:
        print(f"spot position store skipped: {exc}")

def _spot_update_events_enabled() -> bool:
    """10-11 (his kill-useless-updates law): the r57 update events
    (vol/disp/touch) violate his r51 update-event law -- updates ONLY on
    confirm/cancel/live-cross/final-readiness. OFF unless the Railway
    dashboard explicitly opts back in (no redeploy needed)."""
    return str(os.getenv("SPOT_UPDATE_EVENTS_ENABLED", "0") or "0").strip() == "1"


def _spot_sym_tf_stamped(symbol: str, tf: str,
                         spot_lane: str = "LIVE") -> bool:
    """10-10: True when ANY pattern of this (symbol, tf) holds a fresh spot
    confirm stamp — the ladder's BREAK_UP is then a dup of a published
    CONFIRM chart (kindless + case-proof on purpose)."""
    try:
        from database.bot_kv import get_json as _g
        import time as _t
        window_h = 72.0 if str(tf or "") == "3d" else 36.0
        now = _t.time()
        want = f"spot|{str(symbol or '').upper()}|{str(tf or '').upper()}|"
        data = _g("spot_published", {}) or {}
        want_macro = _spot_lane(spot_lane) == "MACRO"
        for k, v in data.items():
            key_text = str(k).upper()
            if not key_text.startswith(want):
                continue
            if key_text.endswith("|MACRO") != want_macro:
                continue
            if now - float(v) < window_h * 3600.0:
                return True
        return False
    except Exception:
        return False


def _spot_receipt_snapshot(bundle):
    """Keep only four legal-TF timestamps for the deferred Spot receipt.

    The former batch retained every 300–2,000-row derived frame for every
    symbol until publication ended, duplicating the whole Spot pass's live
    working set. Receipt writers read only the last timestamp.
    """
    try:
        from data.fetcher import MarketBundle
        frames = {}
        for tf in ("4h", "1d", "3d", "1w"):
            try:
                frame = bundle.get(tf)
                frames[tf] = (pd.DataFrame({"timestamp": [frame["timestamp"].iloc[-1]]})
                              if frame is not None and len(frame) else None)
            except Exception:
                frames[tf] = None
        return MarketBundle(
            symbol=str(getattr(bundle, "symbol", "") or "").upper(),
            frames=frames, ticker={})
    except Exception:
        return bundle   # fail-open: preserve the old receipt contract


def _commit_spot_receipts(batch, failed_symbols, *, global_failure: bool = False) -> Dict[str, int]:
    """Commit successful symbols only after a complete Spot publication pass."""
    result = {"marked": 0, "deferred": 0, "mark_errors": 0}
    failed = {str(symbol or "").upper() for symbol in (failed_symbols or set())}
    for symbol, bundle, timeframes, module in list(batch or []):
        normalized = str(symbol or "").upper()
        if global_failure or normalized in failed:
            result["deferred"] += 1
            continue
        try:
            module.spot_tf_mark(symbol, bundle, timeframes)
            module.spot_unchanged_mark(symbol, bundle)
            result["marked"] += 1
        except Exception as exc:
            result["deferred"] += 1
            result["mark_errors"] += 1
            print(f"spot receipt commit warning {symbol}: {exc}")
    return result


def _spot_failure_key(symbol: str, tf: str, stage: str,
                      geometry_id: str = "", spot_lane: str = "LIVE") -> str:
    """Stable, queryable identity for one Spot publication failure lane."""
    def clean(value, default):
        text = "".join(
            char for char in str(value or "").strip().upper()
            if char.isalnum() or char in {"_", "-"})
        return (text or default)[:96]

    return "|".join((
        "spot_failure",
        clean(symbol, "UNKNOWN"),
        clean(tf, "ALL"),
        clean(spot_lane, "LIVE"),
        clean(stage, "UNKNOWN"),
        clean(geometry_id, "NO_GEOMETRY"),
    ))


def _spot_failure_receipt(symbol: str, tf: str, *, stage: str, reason: str,
                          geometry_id: str = "", public_code: str = "",
                          spot_lane: str = "LIVE", detail: str = "",
                          retryable: bool = True) -> bool:
    """Persist exact Spot failure identity/reason without blocking the lane."""
    try:
        from database.bot_kv import get_json, set_json
        key = _spot_failure_key(
            symbol, tf, stage, geometry_id=geometry_id, spot_lane=spot_lane)
        previous = get_json(key, {}) or {}
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        payload = {
            "schema": "SPOT_FAILURE_RECEIPT_V1",
            "status": "OPEN" if retryable else "TERMINAL",
            "symbol": str(symbol or "").upper(),
            "tf": str(tf or "").upper(),
            "spot_lane": _spot_lane(spot_lane),
            "stage": str(stage or "").upper(),
            "reason": str(reason or "UNKNOWN")[:160],
            "detail": str(detail or "")[:400],
            "geometry_id": str(geometry_id or "").strip().lower(),
            "public_code": str(public_code or "").strip()[:96],
            "retryable": bool(retryable),
            "attempt_count": int(previous.get("attempt_count") or 0) + 1,
            "first_at": str(previous.get("first_at") or now),
            "last_at": now,
        }
        return bool(set_json(key, payload))
    except Exception:
        return False


def _spot_failure_resolve(symbol: str, tf: str, *, stage: str,
                          geometry_id: str = "", spot_lane: str = "LIVE",
                          resolution: str = "PUBLISHED") -> bool:
    """Close an earlier receipt only after that exact stage succeeds."""
    try:
        from database.bot_kv import get_json, set_json
        key = _spot_failure_key(
            symbol, tf, stage, geometry_id=geometry_id, spot_lane=spot_lane)
        previous = get_json(key, {}) or {}
        if not previous:
            return True
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        payload = dict(previous)
        payload.update({
            "status": "RESOLVED",
            "resolved_at": now,
            "resolution": str(resolution or "PUBLISHED")[:160],
        })
        return bool(set_json(key, payload))
    except Exception:
        return False


def _spot_status_write(reason: str, stats: Optional[Dict[str, int]] = None) -> None:
    """Viva 09-23/24 («چرا اسپات رو فعال نمیکنی؟؟»): the lane's liveness is
    VISIBLE — reason + last-pass counters in KV, surfaced in the app."""
    try:
        from bot.messages_v7 import CHAT_ID_SPOT
        from database.bot_kv import set_json
        set_json("spot_lane_status", {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "enabled": _spot_enabled(), "chat_set": bool(CHAT_ID_SPOT),
            "reason": str(reason or ""), "stats": dict(stats or {}),
        })
    except Exception:
        pass


def _spot_alert_mid_kv(symbol: str, tf: str, pattern: str,
                       geometry_id: str = "", public_code: str = "",
                       spot_lane: str = "LIVE") -> dict:
    """Return a warning target only for the exact geometry and public id."""
    try:
        from database.bot_kv import get_json
        fingerprint = str(geometry_id or "").strip().lower()
        key = (f"spot_alert_mid|{str(symbol or '').upper()}|"
               f"{str(tf or '').lower()}|{str(pattern or '').upper()}")
        if fingerprint:
            key += f"|{fingerprint}"
        if _spot_lane(spot_lane) == "MACRO":
            key += "|MACRO"
        value = get_json(key, {}) or {}
        if fingerprint and str(value.get("geometry_id") or "").lower() != fingerprint:
            return {}
        code = str(public_code or "").strip()
        if code and str(value.get("code") or "").strip() != code:
            return {}
        return value
    except Exception:
        return {}


def run_spot_scan() -> Dict[str, int]:
    """One full Spot pass: 4h short · 1d mid · 3d/1w long.

    Spot scanning is off by default. Returning before cost-counter imports,
    status writes, universe reads or market/history fetches keeps this lane idle.
    The generic candidate/confirmed-result monitors are not changed here.
    """
    stats: Dict[str, int] = {"symbols": 0, "found": 0, "published": 0,
                             "alerts": 0, "errors": 0}
    if not _spot_enabled():
        stats["disabled"] = 1
        return stats
    try:
        from data.fetcher import cost_counters as _spot_cost_snapshot
        _spot_market_cost_before = _spot_cost_snapshot()
    except Exception:
        _spot_market_cost_before = {}
    try:
        from data.history_store import history_cost_counters as _spot_hist_snapshot
        _spot_history_cost_before = _spot_hist_snapshot()
    except Exception:
        _spot_history_cost_before = {}
    try:
        from analysis.spot_engine import (
            prioritize_spot_macro_items, select_best_spot_timeframe,
            spot_fetch_limits, spot_signals_for, SPOT_TRIGGERS)
        from bot.messages_v7 import (CHAT_ID_SPOT, _stage_chart,
                                     tf_channel_publish_confirmed)
        from data.fetcher import get_market_bundle
    except Exception as exc:
        print(f"spot lane import failed: {exc}")
        _spot_status_write(f"import_failed: {exc}", stats)
        return stats
    if not CHAT_ID_SPOT:
        print("spot lane idle: CHAT_ID_SPOT is not set")
        _spot_status_write("no_spot_channel", stats)
        return stats
    try:
        # Exact production contract: Ourbit Hot/Trending may prioritize seats,
        # but every instrument/ticker/candle fact is owned by Bybit Spot. This
        # lightweight catalogue never waits on DynamicUniverse's deep lock.
        from data.universe import current_spot_composition
        symbols, _metrics = current_spot_composition(SPOT_SYMBOL_LIMIT)
    except Exception as exc:
        stats["errors"] += 1
        stats["last_error"] = f"spot universe: {exc}"[:200]
        print(f"spot exact-100 universe failed closed: {exc}")
        _spot_status_write("exact_100_universe_failed", stats)
        return stats
    # Free on-chain context is observability only. The exact 100 venue seats are
    # immutable for this pass and may never be reshuffled by a secondary API.
    _flow_note = ""
    try:
        from analysis import onchain_free as _oc
        _ctx = _oc.context_line_fa()
        if _ctx:
            _flow_note = f" · {_ctx}"
    except Exception as _oc_exc:
        print(f"spot flow context skipped: {_oc_exc}")
    symbols = list(symbols)
    stats["symbols"] = len(symbols)
    try:
        from data.fetcher import set_tape_pass as _set_tape_pass_spot
        _set_tape_pass_spot(("4h", "1d", "3d", "1w"))
    except Exception:
        pass
    if _flow_note:
        print(f"Spot flow context (context only, never a gate){_flow_note}")
    started = time.monotonic()
    _tfs_due = []
    pending = []
    ladder = []          # round 16: TOUCH / NEAR_BREAK / BREAK_DOWN warnings
    # Retain full bundles only for an artifact candidate/alert or an already
    # open Spot position. Deferred receipts carry timestamp-only snapshots.
    bundles = {}
    try:
        from analysis.spot_engine import spot_positions_open as _spot_open_for_hits
        _spot_hit_symbols = {
            str((row or {}).get("symbol") or "").upper()
            for row in (_spot_open_for_hits() or {}).values()
            if isinstance(row, dict) and not row.get("closed")
        }
        _spot_hit_registry_known = True
    except Exception:
        # If the registry was temporarily unreadable, retain all bundles so a
        # later successful hit read cannot lose its frame.
        _spot_hit_symbols = set()
        _spot_hit_registry_known = False
    # Closed-bar receipts are a transaction boundary. They are committed only
    # after detection *and* all publication attempts finish; a crash anywhere
    # before that deliberately replays the pass (downstream sends are idempotent).
    _spot_mark_batch = []
    _spot_failed_symbols = set()
    _spot_global_receipt_failure = False
    # One cached document read per pass, not one JSON decode/search per symbol.
    try:
        from database.bot_kv import get_json as _spot_get_watch
        _spot_watch_snapshot = _spot_get_watch("spot_urgent_watch", {}) or {}
    except Exception:
        _spot_watch_snapshot = {}
    _spot_pins_by_symbol = {}
    try:
        for _watch_key in _spot_watch_snapshot:
            _watch_parts = str(_watch_key).split("|")
            if len(_watch_parts) >= 2 and _watch_parts[0] and _watch_parts[1]:
                _spot_pins_by_symbol.setdefault(
                    _watch_parts[0].upper(), set()).add(_watch_parts[1])
    except Exception:
        _spot_pins_by_symbol = {}
    for _spot_index, symbol in enumerate(symbols, start=1):
        bundle = None
        _pending_before = len(pending)
        _ladder_before = len(ladder)
        try:
            # Decide due/closed bars before deserialising deep daily history or
            # copying/resampling any frame. The post-fetch gate remains the
            # authority, and receipts are still committed at successful end.
            from analysis import tiered_scan as _tier15
            _pins15 = tuple(_spot_pins_by_symbol.get(
                str(symbol).upper(), set()))
            _force_spot_bundle = (not _spot_hit_registry_known
                                  or str(symbol).upper() in _spot_hit_symbols)
            _prefetch_due = _tier15.spot_due_tfs_preflight(
                symbol, tfs=tuple(SPOT_TRIGGERS),
                force=_force_spot_bundle, pinned=_pins15)
            if not _prefetch_due:
                stats["spot_prefetch_skip"] = \
                    stats.get("spot_prefetch_skip", 0) + 1
                continue
            _spot_fetch = _tier15.spot_fetch_tfs(_prefetch_due)
            bundle = get_market_bundle(
                symbol, _spot_fetch,
                ticker=_metrics.get(symbol, {}), category="spot",
                # Deep aggregate history is loaded only when 3d/1w is due.
                limits=spot_fetch_limits())
            _tfs_due = _tier15.spot_due_tfs(
                symbol, bundle, tfs=tuple(_prefetch_due),
                force=_force_spot_bundle, pinned=_pins15)
            if not _tfs_due:
                # Provider has not exposed the expected bar yet. No receipt is
                # written, so the next pass retries instead of losing the close.
                stats["spot_provider_lag_skip"] = \
                    stats.get("spot_provider_lag_skip", 0) + 1
                continue
            stats["spot_tfs_scanned"] = \
                stats.get("spot_tfs_scanned", 0) + len(_tfs_due)
            _view15 = _tier15._TfSubset(bundle, _tfs_due)
            with cost_span("detector", lane="spot_full",
                           operation="spot_signals_for"):
                _spot_candidates = list(spot_signals_for(symbol, _view15))
            for cand in _spot_candidates:
                stats["found"] += 1
                pending.append(cand)
            # ── R99q38c: 3d/1w confirm lane. Their buckets are complete-only,
            # so the same-TF lane can practically never fire on them; their
            # confirmation is the CONFIRM frame's first close beyond the edge
            # (his 10-21: «۳ روزه و هفتگی هیچ هشداری نمیده»). Needs no pin.
            try:
                from analysis.spot_engine import (scan_spot_long_frame_confirms
                                                  as _lfc38,
                                                  build_spot_candidate as _bsc38)
                if any(str(_t) in ("3d", "1w") for _t in (_tfs_due or ())):
                    for _it38 in _lfc38(symbol, bundle):
                        try:
                            pending.append(_bsc38(_it38))
                            stats["found"] += 1
                            stats["long_frame_confirms"] = \
                                stats.get("long_frame_confirms", 0) + 1
                        except Exception as _b38:
                            print(f"long-frame candidate warning {symbol}: {_b38}")
            except Exception as _l38:
                _spot_failed_symbols.add(str(symbol).upper())
                stats["errors"] += 1
                print(f"spot long-frame lane warning {symbol}: {_l38}")
            # the ladder rides the SAME fetched frames — zero extra downloads
            try:
                from analysis.spot_engine import scan_spot_alerts
                _items58 = scan_spot_alerts(symbol, _view15)
                # Preserve the independently verified Ourbit universe contract
                # through the render-only warning path.  Dropping these facts
                # made newly listed native coins fail the final boundary only
                # after an expensive chart/chain reservation.
                _market58 = dict(_metrics.get(symbol, {}) or {})
                for _item58 in _items58:
                    _item58["market"] = dict(_market58)
                ladder.extend(_items58)
                # pin per SYMBOL|TF so the recheck scans one TF, not six
                import time as _time      # R62: `_time` was undefined → spot pins never saved
                # R65 SNAPSHOT: the ladder pins the SHAPE ITSELF (not just the
                # symbol) — the later recheck judges the geometry the alert was
                # born with, so a shifted window can never swap the drawing.
                _pin58 = {}
                for _i58 in _items58:
                    # R64.4: BREAK_DOWN pins TOO — the break already printed,
                    # that is exactly when the confirm lane must be awake. And
                    # the pin lives as long as the BREAKOUT WINDOW of its TF:
                    # the old flat 1h TTL died long before a 4h/1d/3d pattern
                    # broke, so «با بریک و کلوز بازم تایید نمیده» — the urgent
                    # lane was simply asleep at the break. (his 10-03)
                    if str(_i58.get("stage")) not in ("NEAR_BREAK", "TOUCH", "BREAK_DOWN", "BREAK_UP"):
                        continue
                    _pid58 = str(_i58.get("spot_pattern_id") or "").strip().lower()
                    _lane58 = _spot_item_owner_lane(_i58)
                    _tf58 = str(_i58.get("tf") or "")
                    if _spot_symbol_position_open(
                            symbol, _tf58, _lane58, _pid58):
                        stats["pin_symbol_owner_skip"] = \
                            stats.get("pin_symbol_owner_skip", 0) + 1
                        continue
                    if not _spot_geometry_owner_allows(
                            symbol, _tf58,
                            str(_i58.get("pattern") or ""), _pid58, _lane58):
                        stats["pin_geometry_owner_skip"] = \
                            stats.get("pin_geometry_owner_skip", 0) + 1
                        continue
                    _k58 = (f"{symbol}|{_tf58}|{_pid58}"
                            + ("|MACRO" if _lane58 == "MACRO" else ""))
                    _pin58[_k58] = {
                        "ts": _time.time(), "stage": str(_i58.get("stage") or ""),
                        "shape": (_i58.get("pattern_commands") or [None])[0],
                        "geometry_id": _pid58, "spot_lane": _lane58,
                        "market_facts": dict(_i58.get("market") or _market58),
                        "level": float(_i58.get("edge") or 0.0) or None,
                        "side": str(_i58.get("side") or "")}
                if _pin58:
                    from database.bot_kv import get_json as _g58, set_json as _s58
                    _now58 = _time.time()
                    _w58 = {
                        k: v for k, v in (_g58("spot_urgent_watch", {}) or {}).items()
                        if _now58 - float((v or {}).get("ts", 0))
                           < _pin_ttl_sec((str(k).split("|") + [""])[1])
                    }
                    _w58.update(_pin58)
                    _s58("spot_urgent_watch", _w58)
                    # R64.4: the SAME pins feed the ticker line-watch — instant
                    # touch/break alerts for every watched edge (1d/3d/1w
                    # included) with ~one ticker request per 30s TOTAL.
                    try:
                        from analysis.line_watch import upsert as _lwu
                        for _k58, _v58 in _pin58.items():
                            _parts58 = str(_k58).split("|")
                            _sym58 = _parts58[0] if _parts58 else ""
                            _tf58 = _parts58[1] if len(_parts58) > 1 else ""
                            if _v58.get("level"):
                                _lwu(_sym58, _tf58,
                                     level=float(_v58["level"]),
                                     side=str(_v58.get("side") or "HIGH"),
                                     stage=str(_v58.get("stage") or ""),
                                     pattern=str((_v58.get("shape") or {}).get("type") or ""),
                                     geometry_id=str(_v58.get("geometry_id") or ""),
                                     spot_lane=str(_v58.get("spot_lane") or "LIVE"),
                                     market_facts=dict(_v58.get("market_facts") or {}))
                    except Exception as _lw58:
                        print(f"line watch pin warning {symbol}: {_lw58}")
            except Exception as exc:
                _spot_failed_symbols.add(str(symbol).upper())
                stats["errors"] += 1
                print(f"spot ladder scan warning {symbol}: {exc}")
            # Viva Law: No noisy volume/displacement spam in spot channel.
            # Spot updates strictly restricted to 3 stages: TOUCH, BREAK, and CONFIRM.
            # Zero unnecessary event spam to protect channel and server resources.
            # Defer the receipt until candidate + ladder publication below has
            # completed.  Keeping it in memory means a process crash cannot
            # acknowledge a candle whose signal was still pending.
            try:
                if _tfs_due:
                    _spot_mark_batch.append(
                        (symbol, _spot_receipt_snapshot(bundle),
                         tuple(_tfs_due), _tier15))
            except Exception:
                pass
        except Exception as exc:
            _spot_failed_symbols.add(str(symbol).upper())
            stats["errors"] += 1
            print(f"spot scan warning {symbol}: {exc}")
        finally:
            try:
                _needs_artifact = (len(pending) > _pending_before
                                   or len(ladder) > _ladder_before)
                _needs_hit_frame = (not _spot_hit_registry_known
                                    or str(symbol).upper() in _spot_hit_symbols)
                if bundle is not None and (_needs_artifact or _needs_hit_frame):
                    bundles[str(symbol).upper()] = bundle
            except Exception:
                pass
        if _spot_index % 10 == 0:
            _release_if_memory_pressure("spot-pressure")
    # One mutually-exclusive owner seat spans warnings *and* confirmations.
    # Arbitration finishes before any frozen-frame copy or figure allocation;
    # geometry evidence breaks ties only after lifecycle strength.
    from analysis.spot_engine import select_strongest_spot_scan_items
    ladder, pending = select_strongest_spot_scan_items(ladder, pending)
    pending = prioritize_spot_macro_items(pending)
    ladder = prioritize_spot_macro_items(ladder)
    # Strongest-only Spot publication: warnings run before confirmations, but
    # one scan may publish only the strongest observed stage for a geometry.
    # There is no budget gate for required lifecycle charts; earlier unsent
    # stages are superseded, never backfilled as extra charts.
    try:
        from analysis.spot_engine import (
            build_spot_alert_candidate, spot_alert_check, spot_alert_commit,
            spot_break_lock_check, spot_break_lock_commit, spot_domino_stage,
        )
        for aitem, actual_stage in _spot_warning_publication_plan(ladder):
            try:
                raw_stage = str(aitem.get("stage") or "").upper()
                lane = _spot_item_owner_lane(aitem)
                symbol = str(aitem.get("symbol") or "").upper()
                tf = str(aitem.get("tf") or "")
                _warning_geometry = str(
                    aitem.get("spot_pattern_id") or "").strip().lower()
                try:
                    from analysis.spot_terminal import current_chain_is_terminal
                    if current_chain_is_terminal(
                            symbol, tf, lane=lane,
                            geometry_id=_warning_geometry):
                        stats["terminal_warning_skip"] = \
                            stats.get("terminal_warning_skip", 0) + 1
                        continue
                except Exception:
                    pass
                if not _spot_geometry_owner_allows(
                        symbol, tf, str(aitem.get("pattern") or ""),
                        _warning_geometry, lane):
                    stats["geometry_owner_warning_skip"] = \
                        stats.get("geometry_owner_warning_skip", 0) + 1
                    continue
                if _spot_symbol_position_open(
                        symbol, tf, lane, _warning_geometry):
                    stats["symbol_owner_warning_skip"] = \
                        stats.get("symbol_owner_warning_skip", 0) + 1
                    continue
                if raw_stage == "BREAK_UP" and _spot_sym_tf_stamped(symbol, tf, lane):
                    stats["up_dup_skip"] = stats.get("up_dup_skip", 0) + 1
                    continue
                if not spot_break_lock_check(aitem) or not spot_alert_check(aitem):
                    continue

                candidate = build_spot_alert_candidate(aitem)
                try:
                    from analysis.publication_policy import (
                        geometry_publication_decision as _alert_geometry_decision,
                        publication_decision as _alert_score_decision,
                    )
                    score_gate = _alert_score_decision(
                        candidate, stage="spot_watch")
                    geometry_gate = _alert_geometry_decision(
                        candidate, stage="spot_watch")
                    if not score_gate.allowed or not geometry_gate.allowed:
                        stats["quality_gate_skip"] = stats.get("quality_gate_skip", 0) + 1
                        reason = (score_gate.reason if not score_gate.allowed
                                  else geometry_gate.reason)
                        reasons = stats.setdefault("quality_gate_reasons", {})
                        reasons[reason] = int(reasons.get(reason, 0)) + 1
                        continue
                except Exception as exc:
                    _spot_failed_symbols.add(symbol)
                    stats["errors"] += 1
                    print(f"spot alert publication gate warning {symbol}: {exc}")
                    continue

                # ``actual_stage`` came from the frozen owner-wide plan above;
                # never recompute/backfill a weaker node after quality checks.
                plan = (actual_stage,)
                complete = True
                for stage_name in plan:
                    outcome = _spot_publish_domino_alert_stage(
                        aitem, bundles, stage_name)
                    if not outcome.get("ok"):
                        complete = False
                        reason = str(outcome.get("reason") or "UNKNOWN")
                        _failure_geometry = str(
                            aitem.get("spot_pattern_id") or "").strip().lower()
                        _failure_code = str(
                            (getattr(candidate, "metadata", None) or {}).get(
                                "public_code")
                            or getattr(candidate, "signal_id", "") or "")
                        if not _spot_failure_receipt(
                                symbol, tf, stage=stage_name, reason=reason,
                                geometry_id=_failure_geometry,
                                public_code=_failure_code, spot_lane=lane,
                                detail=str(outcome.get("detail") or ""),
                                retryable=reason != "POLICY_BLOCKED"):
                            stats["failure_receipt_write_fail"] = \
                                stats.get("failure_receipt_write_fail", 0) + 1
                        stats["domino_deferred"] = stats.get("domino_deferred", 0) + 1
                        if reason == "POLICY_BLOCKED":
                            stats["quality_gate_skip"] = \
                                stats.get("quality_gate_skip", 0) + 1
                            reasons = stats.setdefault("quality_gate_reasons", {})
                            reasons["SPOT_WARNING_POLICY_BLOCKED"] = \
                                int(reasons.get("SPOT_WARNING_POLICY_BLOCKED", 0)) + 1
                        if reason in {"FRAME_MISSING", "ATOMIC_SNAPSHOT_MISSING",
                                      "CHART_MISSING", "SEND_FAILED"} \
                                or reason.startswith(("RuntimeError", "ValueError")):
                            _spot_failed_symbols.add(symbol)
                            if reason == "CHART_MISSING":
                                stats["chart_fail"] = stats.get("chart_fail", 0) + 1
                            elif reason == "ATOMIC_SNAPSHOT_MISSING":
                                stats["atomic_snapshot_fail"] = \
                                    stats.get("atomic_snapshot_fail", 0) + 1
                            elif reason == "SEND_FAILED":
                                stats["alert_send_fail"] = \
                                    stats.get("alert_send_fail", 0) + 1
                        print(f"spot domino deferred {symbol}|{tf}|{stage_name}: {reason}")
                        break
                    if not _spot_failure_resolve(
                            symbol, tf, stage=stage_name,
                            geometry_id=str(
                                aitem.get("spot_pattern_id") or "").strip().lower(),
                            spot_lane=lane,
                            resolution=("PUBLISHED" if outcome.get("posted")
                                        else "ALREADY_COMMITTED")):
                        stats["failure_receipt_write_fail"] = \
                            stats.get("failure_receipt_write_fail", 0) + 1
                    if outcome.get("posted"):
                        stats["alerts"] = stats.get("alerts", 0) + 1
                if not complete:
                    continue
                spot_alert_commit(aitem)
                if raw_stage in {"BREAK_UP", "BREAK_DOWN"}:
                    spot_break_lock_commit(aitem)
                _spot_geometry_owner_commit(
                    symbol, tf, str(aitem.get("pattern") or ""),
                    str(aitem.get("spot_pattern_id") or ""), lane)
            except Exception as exc:
                _alert_failure_symbol = str(aitem.get("symbol") or "").upper()
                _spot_failed_symbols.add(_alert_failure_symbol)
                stats["errors"] += 1
                if not _spot_failure_receipt(
                        _alert_failure_symbol, str(aitem.get("tf") or ""),
                        stage=str(aitem.get("stage") or "SPOT_WATCH"),
                        reason=f"{type(exc).__name__}",
                        geometry_id=str(
                            aitem.get("spot_pattern_id") or "").strip().lower(),
                        public_code=str(aitem.get("public_code") or ""),
                        spot_lane=_spot_item_owner_lane(aitem), detail=str(exc)):
                    stats["failure_receipt_write_fail"] = \
                        stats.get("failure_receipt_write_fail", 0) + 1
                print(f"spot alert warning {aitem.get('symbol')}: {exc}")
    except ImportError as exc:
        _spot_global_receipt_failure = True
        stats["errors"] += 1
        print(f"spot ladder import failed: {exc}")

    _spot_open_by_setup = None
    for cand in pending:   # 10-11: ONE position per symbol across all TFs
        # The legacy law above governs LIVE; explicit MACRO owners are isolated
        # per 1d/3d/1w timeframe and therefore do not suppress the LIVE owner.
        # Audit-compatible LIVE forms: _spot_tf_position_open(cand.symbol, cand.trigger_timeframe)
        # and _spot_symbol_position_open(cand.symbol); calls below add the lane.
        _cand_lane = _spot_candidate_owner_lane(cand)
        _cand_geometry = str(
            (getattr(cand, "metadata", None) or {}).get(
                "spot_pattern_id") or "").strip().lower()
        # Warnings are published first in this pass.  A candidate was built
        # earlier during detection, so adopt the chain's now-durable one id
        # before rendering/claiming confirmation.
        try:
            from analysis.spot_engine import spot_chain_snapshot
            _md_chain = dict(getattr(cand, "metadata", None) or {})
            _book_chain = spot_chain_snapshot(
                cand.symbol, cand.trigger_timeframe, _cand_lane)
            _pid_chain = str(_md_chain.get("spot_pattern_id") or "").lower()
            if (str(_book_chain.get("geometry_id") or "").lower() == _pid_chain
                    and str(_book_chain.get("code") or "")):
                _md_chain["public_code"] = str(_book_chain["code"])
                _md_chain["spot_chain_one_id"] = True
                cand.metadata = _md_chain
                cand.signal_id = str(_book_chain["code"])
        except Exception:
            pass
        if _spot_candidate_pattern_retired(cand):
            stats["retired_geometry_skip"] = stats.get("retired_geometry_skip", 0) + 1
            continue
        if not _spot_geometry_owner_allows(
                cand.symbol, cand.trigger_timeframe,
                str((cand.metadata or {}).get("pattern_type") or ""),
                str((cand.metadata or {}).get("spot_pattern_id") or ""),
                _cand_lane):
            stats["geometry_owner_skip"] = stats.get("geometry_owner_skip", 0) + 1
            continue
        key = _spot_candidate_stamp_key(cand)
        window = 72.0 if str(cand.trigger_timeframe) == "3d" else 36.0
        if _spot_stamp(key, window, commit=False):
            stats["stamp_skip"] = stats.get("stamp_skip", 0) + 1
            continue
        if _spot_tf_position_open(
                cand.symbol, cand.trigger_timeframe, _cand_lane, _cand_geometry):
            stats["tf_position_skip"] = stats.get("tf_position_skip", 0) + 1
            continue
        if _spot_symbol_position_open(
                cand.symbol, cand.trigger_timeframe, _cand_lane, _cand_geometry):
            stats["symbol_owner_skip"] = stats.get("symbol_owner_skip", 0) + 1
            continue
        try:
            # R99n (Viva 10-15): spot owns its own 30 slots (was choked by
            # the same global pool as futures).
            from analysis import tiered_scan as _tier99
            if _spot_open_by_setup is None:
                try:
                    _spot_open_by_setup = {}
                    for _row99 in (get_active_candidate_book() or []):
                        _status99 = str(_row99.get("status") or "").upper()
                        _setup99 = str(_row99.get("setup_code") or "").upper()
                        if (_status99 in {"EDUCATIONAL", "APPROACHING"}
                                and _setup99):
                            _spot_open_by_setup[_setup99] = int(
                                _spot_open_by_setup.get(_setup99, 0) or 0) + 1
                except Exception:
                    _spot_open_by_setup = {}
            # R99q: the daily TOTAL budget is retired (his «گیت خشک‌کننده») —
            # spot obeys only its own concurrent slots.
            if not _tier99.concurrent_ok_for_setup(
                    str(getattr(cand, "setup_code", "") or "SPOT"),
                    _spot_open_by_setup):
                stats["tier_cap_skip"] = stats.get("tier_cap_skip", 0) + 1
                continue
            # R99q28 (his 10-19, verbatim: «سهمیه اسپات کلا باید باز باشه .. 
            # در اسپات روزانه و ۳ روزه و هفتگی اصلا خیلی پایینه تعدادش با اینکه
            # بهترین کیفیت ها رو داره»): the spot lane no longer spends a weekly
            # wallet or a daily pace. Spot is the highest-quality lane and its
            # own concurrent-slot guard (just above) is the only brake.
            # VIVA_SPOT_UNLIMITED=0 restores the old wallet.
            if str(os.getenv("VIVA_SPOT_UNLIMITED", "1") or "1").strip().lower() in (
                    "0", "false", "off", "no"):
                if not _tier99.weekly_licence_ok(
                        str(getattr(cand, "setup_code", "") or "SPOT")):
                    stats["weekly_licence_skip"] = stats.get("weekly_licence_skip", 0) + 1
                    continue
                if not _tier99.weekly_pace_ok(
                        str(getattr(cand, "setup_code", "") or "SPOT")):
                    stats["weekly_pace_skip"] = stats.get("weekly_pace_skip", 0) + 1
                    continue
        except Exception:
            pass
        # R99h SPOT own-engine consult (fail-open, kill-switch SPOT_OWN_ENGINE_ENABLED=0).
        try:
            if str(os.getenv('SPOT_OWN_ENGINE_ENABLED', '1') or '1').strip() != '0':
                from analysis.spot import spot_entry_check as _sp99, spot_trailing_check as _st99
                _md99s = getattr(cand, 'metadata', None)
                _md99s = _md99s if isinstance(_md99s, dict) else {}
                _fg99s = [str(_k) for _k in _md99s if 'veto' in str(_k).lower()]
                _sp99r = _sp99(broke_closed=True, foreign_gates=_fg99s)
                for _a99s in (_sp99r.get('alarms') or []):
                    print(_a99s)
                    stats['spot_own_alarm'] = stats.get('spot_own_alarm', 0) + 1
                if _sp99r.get('decision') != 'CONFIRM':
                    stats['spot_own_skip'] = stats.get('spot_own_skip', 0) + 1
                    continue
                try:
                    _b99 = bundles.get(cand.symbol.upper())
                    _fr99 = _b99.get(cand.trigger_timeframe) if _b99 is not None else None
                    _live99 = float(_fr99['close'].iloc[-1]) if _fr99 is not None else None
                except Exception:
                    _live99 = None
                _e99 = _md99s.get('entry', _md99s.get('plan_entry', _md99s.get('spot_entry')))
                _s99 = _md99s.get('stop', _md99s.get('initial_stop', _md99s.get('spot_stop', _md99s.get('plan_stop'))))
                if _e99 and _s99 and _live99:
                    _st99r = _st99(entry=_e99, stop=_s99, live=_live99)
                    if _st99r.get('state') == 'STOPPED':
                        print(_st99r['alarms'][0] if _st99r.get('alarms') else 'spot STOPPED')
                        stats['spot_stop_skip'] = stats.get('spot_stop_skip', 0) + 1
                        continue
                stats['spot_own_confirm'] = stats.get('spot_own_confirm', 0) + 1
        except Exception as _sp99e:
            print(f'SPOT own-engine consult skipped: {_sp99e}')
        # Apply the non-bypassable public quality law BEFORE reserving/rendering
        # an artifact. A score-window rejection is a successful analysis result,
        # not a transport failure and must not create a stranded PNG or replay
        # all 97 symbols every hour.
        try:
            from analysis.publication_policy import (
                geometry_publication_decision as _spot_geometry_decision,
                publication_decision as _spot_score_decision,
            )
            _score_gate = _spot_score_decision(cand, stage="confirmation_announce")
            _geometry_gate = _spot_geometry_decision(
                cand, stage="confirmation_announce")
            if not _score_gate.allowed or not _geometry_gate.allowed:
                stats["quality_gate_skip"] = stats.get("quality_gate_skip", 0) + 1
                _reason = (_score_gate.reason if not _score_gate.allowed
                           else _geometry_gate.reason)
                _reasons = stats.setdefault("quality_gate_reasons", {})
                _reasons[_reason] = int(_reasons.get(_reason, 0)) + 1
                continue
        except Exception as _gate_exc:
            _spot_failed_symbols.add(str(cand.symbol).upper())
            stats["errors"] += 1
            print(f"spot publication gate warning {cand.symbol}: {_gate_exc}")
            continue
        try:
            from bot.messages_v7 import _publication_score_gate
            if not _publication_score_gate(cand, "confirmation_announce"):
                stats["quality_gate_skip"] = stats.get("quality_gate_skip", 0) + 1
                _reasons = stats.setdefault("quality_gate_reasons", {})
                _reasons["FINAL_PUBLICATION_BOUNDARY"] = \
                    int(_reasons.get("FINAL_PUBLICATION_BOUNDARY", 0)) + 1
                continue
        except Exception as _gate_exc:
            _spot_failed_symbols.add(str(cand.symbol).upper())
            stats["errors"] += 1
            print(f"spot final publication gate warning {cand.symbol}: {_gate_exc}")
            continue
        try:
            from analysis.spot_engine import spot_chart_budget_available
            # Confirmation is a required domino node; the optional ten-chart
            # discovery pool may never starve it (or Macro work).
            if not spot_chart_budget_available(
                    _cand_lane, required_lifecycle=True):
                stats["required_chart_guard_error"] = \
                    stats.get("required_chart_guard_error", 0) + 1
                continue
        except Exception:
            stats["required_chart_guard_error"] = \
                stats.get("required_chart_guard_error", 0) + 1
            continue
        # R65 SNAPSHOT AT DETECTION (spot): the shape/trend is frozen the
        # moment its chain is born, so the confirmation or the rejection is
        # always judged and drawn on the SAME geometry.
        try:
            from analysis.spot_engine import lock_spot_snapshot as _lss65b
            _lss65b(cand)
        except Exception:
            pass
        try:
            _bundle_for_chart = bundles.get(cand.symbol.upper())
            frame = (_bundle_for_chart.get(cand.trigger_timeframe)
                     if _bundle_for_chart is not None else None)
            if not _spot_ensure_confirmation_predecessor(
                    cand, _bundle_for_chart):
                stats["confirmation_chain_deferred"] = \
                    stats.get("confirmation_chain_deferred", 0) + 1
                continue
            # Reserve the mutually-exclusive strongest node before copying the
            # frame or allocating matplotlib.  The sender receives this exact
            # token and only rechecks it; it must not claim after rendering.
            from analysis.spot_engine import (
                spot_chain_abort_stage as _abort_confirm_claim,
                spot_chain_claim_stage as _claim_confirm_stage,
            )
            _confirm_md = dict(getattr(cand, "metadata", None) or {})
            _confirm_geometry = str(
                _confirm_md.get("spot_pattern_id") or "").strip().lower()
            _confirm_claim = _claim_confirm_stage(
                cand.symbol, cand.trigger_timeframe, _cand_lane,
                _confirm_geometry, "confirm",
                public_code=str(_confirm_md.get("public_code")
                                or getattr(cand, "signal_id", "") or ""),
                event_at=(getattr(cand, "confirmed_at", "")
                          or getattr(cand, "created_at", "")),
                independent_geometry=True)
            if _confirm_claim.get("committed"):
                stats["confirmation_duplicate_skip"] = \
                    stats.get("confirmation_duplicate_skip", 0) + 1
                continue
            if not _confirm_claim.get("acquired"):
                stats["confirmation_claim_skip"] = \
                    stats.get("confirmation_claim_skip", 0) + 1
                continue
            _confirm_reuses_chart = bool(
                _confirm_claim.get("chart_required") is False
                and int(_confirm_claim.get("reuse_photo_mid") or 0) > 0)
            if _confirm_reuses_chart:
                chart, file_id = None, ""
            else:
                confirm_frame = _spot_atomic_chart_frame(
                    cand, frame, event="SPOT_CONFIRM",
                    source="SPOT_CONFIRMATION_SNAPSHOT")
                chart, file_id = (_stage_chart(
                    cand, "confirmation", confirm_frame, confirmed=True,
                    live_snapshot=True)
                    if confirm_frame is not None else (None, ""))
            if not chart and not file_id and not _confirm_reuses_chart:
                _abort_confirm_claim(
                    cand.symbol, cand.trigger_timeframe, _cand_lane,
                    _confirm_geometry, "confirm",
                    str(_confirm_claim.get("token") or ""))
                _spot_failed_symbols.add(str(cand.symbol).upper())
                stats["chart_fail"] = stats.get("chart_fail", 0) + 1
                _confirm_failure_reason = (
                    "ATOMIC_SNAPSHOT_MISSING" if confirm_frame is None
                    else "CHART_MISSING")
                if not _spot_failure_receipt(
                        cand.symbol, cand.trigger_timeframe, stage="CONFIRM",
                        reason=_confirm_failure_reason,
                        geometry_id=_confirm_geometry,
                        public_code=str(
                            _confirm_md.get("public_code")
                            or getattr(cand, "signal_id", "") or ""),
                        spot_lane=_cand_lane,
                        detail="confirmation artifact was not available"):
                    stats["failure_receipt_write_fail"] = \
                        stats.get("failure_receipt_write_fail", 0) + 1
                stats["last_error"] = f"chart None {cand.symbol}:{cand.trigger_timeframe}"
            if chart or file_id or _confirm_reuses_chart:
                # r57 (Viva: «آپدیتهای شکست و تایید به اولین هشدار ریپلای
                # بشه، بعدی با قبلی و همینجوری»): the spot confirm QUOTES its
                # own first ladder warning; the returned mid becomes the
                # chain head that every later spot update quotes.
                _alert_kv = _spot_alert_mid_kv(
                    cand.symbol, cand.trigger_timeframe,
                    str((cand.metadata or {}).get("pattern_type") or ""),
                    str((cand.metadata or {}).get("spot_pattern_id") or ""),
                    str((cand.metadata or {}).get("public_code")
                        or getattr(cand, "signal_id", "") or ""),
                    _cand_lane)
                _pub_mid = tf_channel_publish_confirmed(
                    cand, chart=chart, file_id=file_id,
                    chat_override=CHAT_ID_SPOT,
                    reply_to=int(_alert_kv.get("mid") or 0),
                    chain_claim=_confirm_claim)
                if _pub_mid:
                    if not _spot_failure_resolve(
                            cand.symbol, cand.trigger_timeframe, stage="CONFIRM",
                            geometry_id=_confirm_geometry, spot_lane=_cand_lane,
                            resolution=f"PUBLISHED:{int(_pub_mid)}"):
                        stats["failure_receipt_write_fail"] = \
                            stats.get("failure_receipt_write_fail", 0) + 1
                    # Reusing the immutable initial chart consumes no new chart
                    # budget; a newly rendered confirmation still does.
                    if not _confirm_reuses_chart:
                        try:
                            from analysis.spot_engine import spot_chart_budget_commit
                            spot_chart_budget_commit(
                                _cand_lane, required_lifecycle=True)
                        except Exception:
                            pass
                    _spot_symbol_position_commit(
                        cand.symbol, cand.trigger_timeframe, _cand_lane,
                        _cand_geometry)
                    _spot_geometry_owner_commit(
                        cand.symbol, cand.trigger_timeframe,
                        str((cand.metadata or {}).get("pattern_type") or ""),
                        str((cand.metadata or {}).get("spot_pattern_id") or ""),
                        _cand_lane)
                    stats["published"] += 1
                    if _spot_open_by_setup is not None:
                        _published_setup = str(
                            getattr(cand, "setup_code", "") or "SPOT").upper()
                        _spot_open_by_setup[_published_setup] = int(
                            _spot_open_by_setup.get(_published_setup, 0) or 0) + 1
                    try:  # R99q28: spot is unlimited by his 10-19 law, so it
                        # does not burn the shared weekly wallet either.
                        from analysis import tiered_scan as _tier99w
                        if str(os.getenv("VIVA_SPOT_UNLIMITED", "1") or "1").strip().lower() in (
                                "0", "false", "off", "no"):
                            _tier99w.weekly_licence_incr(
                                str(getattr(cand, "setup_code", "") or "SPOT"))
                        _tier99w.daily_setup_incr(
                            str(getattr(cand, "setup_code", "") or "SPOT"))
                    except Exception:
                        pass
                    _spot_stamp(key, window)      # marker ONLY after success
                    _spot_tf_position_commit(
                        cand.symbol, cand.trigger_timeframe, _cand_lane,
                        _cand_geometry)
                    try:
                        from analysis import tiered_scan as _tier99b
                        _tier99b.daily_count_incr("spot")
                    except Exception:
                        pass
                    try:
                        from bot.messages_v7 import (_public_code as _pc57,
                                                     _spot_chain_get as _scg57,
                                                     _spot_chain_set as _scs57)
                        _code57 = _pc57(cand)
                        _chain57 = _scg57(_code57)
                        _chain57.update({"alert": int(_alert_kv.get("mid") or 0),
                                         "confirm": int(_pub_mid),
                                         "last": int(_pub_mid)})
                        _scs57(_code57, _chain57)
                    except Exception as _ch57_exc:
                        print(f"spot chain store skipped: {_ch57_exc}")
                    _spot_confirm_book(cand, _pub_mid,
                                       alert_mid=int(_alert_kv.get("mid") or 0))
                else:
                    _spot_failed_symbols.add(str(cand.symbol).upper())
                    stats["send_fail"] = stats.get("send_fail", 0) + 1
                    if not _spot_failure_receipt(
                            cand.symbol, cand.trigger_timeframe, stage="CONFIRM",
                            reason="SEND_FAILED", geometry_id=_confirm_geometry,
                            public_code=str(
                                _confirm_md.get("public_code")
                                or getattr(cand, "signal_id", "") or ""),
                            spot_lane=_cand_lane,
                            detail="tf_channel_publish_confirmed returned no message id"):
                        stats["failure_receipt_write_fail"] = \
                            stats.get("failure_receipt_write_fail", 0) + 1
                    stats["last_error"] = f"publish returned 0 {cand.symbol} code={str((cand.metadata or {}).get('public_code') or cand.signal_id)[:28]}"
                    # round 16: a SEND FAILURE does not close the ladder for
                    # its shape (only a real publish does, via the stamp)
            if not chart and not file_id:
                # chart_fail: nothing was sent — keep the alert ladder warm
                pass
        except Exception as exc:
            _spot_failed_symbols.add(str(cand.symbol).upper())
            stats["errors"] += 1
            _exception_md = dict(getattr(cand, "metadata", None) or {})
            if not _spot_failure_receipt(
                    cand.symbol, cand.trigger_timeframe, stage="CONFIRM",
                    reason=f"{type(exc).__name__}",
                    geometry_id=str(
                        _exception_md.get("spot_pattern_id") or "").strip().lower(),
                    public_code=str(
                        _exception_md.get("public_code")
                        or getattr(cand, "signal_id", "") or ""),
                    spot_lane=_cand_lane, detail=str(exc)):
                stats["failure_receipt_write_fail"] = \
                    stats.get("failure_receipt_write_fail", 0) + 1
            stats["last_error"] = f"{type(exc).__name__}: {exc}"[:160]
            print(f"spot publish warning {cand.symbol}: {exc}")
    # ── SPOT HIT DOMINO: h1/h2/h3 are required chart nodes and ride the
    # frames this pass already holds — zero extra requests.
    try:
        stats["hits_posted"] = _spot_hit_pass(bundles)
    except Exception as _hp15:
        _spot_global_receipt_failure = True
        stats["hit_errors"] = stats.get("hit_errors", 0) + 1
        print(f"spot hit lane warning: {_hp15}")

    # Commit receipts per symbol after every detection/publication phase. One
    # broken artifact may replay its own symbol, but cannot force 96 clean
    # symbols through another 500-frame pass. A process crash before this loop
    # still commits nothing, preserving the original crash-safety guarantee.
    _blocking_failures = (int(stats.get("errors", 0) or 0)
                          + int(stats.get("send_fail", 0) or 0)
                          + int(stats.get("alert_send_fail", 0) or 0)
                          + int(stats.get("chart_fail", 0) or 0)
                          + int(stats.get("hit_errors", 0) or 0))
    _receipt_result = _commit_spot_receipts(
        _spot_mark_batch, _spot_failed_symbols,
        global_failure=_spot_global_receipt_failure)
    if _receipt_result["marked"]:
        stats["spot_marked_symbols"] = _receipt_result["marked"]
    if _receipt_result["deferred"]:
        stats["spot_marks_deferred"] = _receipt_result["deferred"]
    if _receipt_result["mark_errors"]:
        stats["mark_errors"] = _receipt_result["mark_errors"]
    stats["spot_failed_symbols"] = len([s for s in _spot_failed_symbols if s])

    stats["dur_s"] = round(time.monotonic() - started, 1)
    try:
        from data.fetcher import cost_delta as _spot_cost_delta, market_cache_stats as _spot_mcs
        _scost = _spot_cost_delta(_spot_market_cost_before)
        _scache = _spot_mcs()
        from data.history_store import history_cost_counters as _spot_hc
        _shnow = _spot_hc()
        _shist = {k: int(v or 0) - int(_spot_history_cost_before.get(k, 0) or 0)
                  for k, v in _shnow.items()}
        # Persist the same per-pass evidence printed below into spot_lane_status.
        stats["venue_req"] = _scost.get("kline_calls", 0)
        stats["cold_tapes"] = _scost.get("tape_cold_fetches", 0)
        stats["candles_dl"] = _scost.get("candles_downloaded", 0)
    except Exception:
        _scost, _scache, _shist = {}, {}, {}
    if _blocking_failures:
        _spot_status_write("retry_pending", stats)
    elif (stats["found"] and not stats["published"] and not stats.get("alerts")
          and stats.get("quality_gate_skip")):
        _spot_status_write("quality_filtered", stats)
    elif stats["found"] and not stats["published"] and not stats.get("alerts"):
        # the lane LIVES but nothing reaches the channel — make that state
        # loud in the app instead of a green «فعال» hiding a dead sender
        _spot_status_write("zero_sent", stats)
    else:
        _spot_status_write("ok", stats)
    print(f"🪙 SPOT pass finished in {stats['dur_s']}s • "
          f"symbols={stats['symbols']} found={stats['found']} "
          f"published={stats['published']} stamp_skip={stats.get('stamp_skip', 0)} "
          f"break_lock_skip={stats.get('break_lock_skip', 0)} "
          f"up_dup_skip={stats.get('up_dup_skip', 0)} "
          f"journey_skip={stats.get('journey_skip', 0)} "
          f"send_fail={stats.get('send_fail', 0)} chart_fail={stats.get('chart_fail', 0)} "
          f"errors={stats['errors']} • venue_req={_scost.get('kline_calls',0)} "
          f"cold={_scost.get('tape_cold_fetches',0)} "
          f"small_sync={_scost.get('tape_small_syncs',0)} "
          f"candles_dl={_scost.get('candles_downloaded',0)} "
          f"resident={_scache.get('tapes',0)}/{_scache.get('tape_cap',0)} "
          f"deep_mem_hit={_shist.get('memory_hits',0)} "
          f"deep_kv={_shist.get('kv_loads',0)}")
    # A deep lane is the only place real spend happens; the 5-minute scheduler
    # line reports the *loop*, so without this the operator sees 0/0 while the
    # pass itself bought thousands of candles. Report the lane's own delta.
    try:
        from data.fetcher import cost_delta as _spot_cost_delta
        _sd = _spot_cost_delta(_spot_market_cost_before)
        try:
            from data.fetcher import set_tape_pass as _clear_tape_pass_spot
            _clear_tape_pass_spot(())
        except Exception:
            pass
        print(f"📉 SPOT COST · kline calls={_sd.get('kline_calls', 0)} "
              f"cache hits={_sd.get('kline_cache_hits', 0)} "
              f"coalesced={_sd.get('tape_fresh_coalesced', 0)} "
              f"idle_skip={_sd.get('tape_idle_skips', 0)} "
              f"cold={_sd.get('tape_cold_fetches', 0)} "
              f"small_sync={_sd.get('tape_small_syncs', 0)} "
              f"candles={_sd.get('candles_downloaded', 0)}")
    except Exception:
        pass
    return stats


def _pinv_window_expired(candidate: SignalCandidate, closed: Optional[pd.DataFrame]) -> bool:
    """Count only closed bars of the pin trigger timeframe after alert creation."""
    if closed is None or closed.empty:
        return is_expired(candidate)
    md = candidate.metadata or {}
    tf = str(md.get("pin_tf") or candidate.trigger_timeframe)
    # Viva 2026-09-14: «روزانه است، ۱۵ دقیقه که نیست» — verdict windows count
    # candles of the pin's OWN timeframe; 4h/1d fell back to 5m before this.
    seconds = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600,
               "4h": 14400, "1d": 86400}.get(tf, 300)
    try:
        # Viva 09-17: NO candle-count limit — the verdict window ends only
        # with expiry/invalidation, whether the confirming close prints on
        # the 5th, 20th or 100th monitor candle.
        return is_expired(candidate)
    except Exception:
        return is_expired(candidate)


def _resolve_pinv_verdict(candidate: SignalCandidate, closed: Optional[pd.DataFrame]) -> None:
    """Pinbar alert lifecycle: within N trigger candles, a close beyond the
    pinbar's confirming extreme = ✅ تأیید; a close beyond the wick = ❌ تأیید
    نشد; running out of candles or expiry = ⚪ بدون تأیید. Every outcome is a
    Telegram reply under the original alert so the loop visibly closes."""
    from bot.messages_v7 import send_verdict_reply
    if closed is None or len(closed) < 2:
        if is_expired(candidate):
            candidate.status = "VERDICT_TIMEOUT"
            update_candidate(candidate)
            send_verdict_reply(candidate, None, "مهلت هشدار تمام شد؛ حرکت تأییدکننده شکل نگرفت.")
        return
    md = candidate.metadata or {}
    pin_ts = str(md.get("pin_ts") or "")
    pin_high = float(md.get("pin_high") or 0)
    pin_low = float(md.get("pin_low") or 0)
    n_candles = int(md.get("pin_verdict_candles") or SETTINGS.alert_verdict_candles)
    if not pin_high or not pin_low:
        candidate.status = "VERDICT_TIMEOUT"
        update_candidate(candidate)
        return
    # Verdict window = N closed candles AFTER THE ALERT, on the pin's own
    # timeframe. (Earlier versions counted candles after the pin candle
    # itself, so a pin one candle old at detection exhausted the whole
    # verdict window before anyone could act — the "cancelled after 21
    # candles in 1 minute" bug.)
    pin_tf = str(md.get("pin_tf") or candidate.trigger_timeframe)
    # R65: canonical table (30m/2h/3d were missing — a 2h pin got a 300 s
    # verdict window and the monitor mass-verdicted it before it could run).
    from analysis.candle_counts import tf_seconds as _tfsec65
    tf_seconds = _tfsec65(str(pin_tf))
    try:
        det = pd.Timestamp(str(candidate.created_at)).tz_localize(None)
        threshold = det - pd.Timedelta(seconds=tf_seconds)
        after = closed[pd.to_datetime(closed["timestamp"]) >= threshold]
    except Exception:
        try:
            ts = pd.Timestamp(pin_ts)
            after = closed[pd.to_datetime(closed["timestamp"]) > ts]
        except Exception:
            after = closed.tail(n_candles)
    direction = candidate.direction
    for _, row in after.iterrows():   # no candle cap (Viva 09-17)
        c = float(row["close"])
        if direction == "LONG":
            if c > pin_high:
                _pinv_done(candidate, True, f"کلوز بالای {pin_high:g} — حرکت صعودی پین‌بار تأیید شد. مدیریت با خودت.")
                return
            if c < pin_low:
                _pinv_done(candidate, False, f"کلوز پایین کف پین‌بار ({pin_low:g}) — سناریو باطل شد.")
                return
        else:
            if c < pin_low:
                _pinv_done(candidate, True, f"کلوز زیر {pin_low:g} — حرکت نزولی پین‌بار تأیید شد. مدیریت با خودت.")
                return
            if c > pin_high:
                _pinv_done(candidate, False, f"کلوز بالای سقف پین‌بار ({pin_high:g}) — سناریو باطل شد.")
                return
    if is_expired(candidate):
        candidate.status = "VERDICT_TIMEOUT"
        update_candidate(candidate)
        tf_fa = {"1m": "۱دقیقه‌ای", "5m": "۵دقیقه‌ای", "15m": "۱۵دقیقه‌ای", "1h": "۱ساعته"}.get(pin_tf, pin_tf)
        send_verdict_reply(candidate, None,
                         f"پس از {len(after)} کندل {tf_fa} (از زمان هشدار) کلوز تأییدکننده نیامد؛ هشدار بدون اجرا بسته شد.")


def _pinv_done(candidate: SignalCandidate, ok: bool, why: str) -> None:
    from bot.messages_v7 import send_verdict_reply
    candidate.status = "VERDICT_YES" if ok else "VERDICT_NO"
    print(f"PINVAL verdict {candidate.signal_id}: {candidate.status}")
    send_verdict_reply(candidate, ok, why)
    update_candidate(candidate)


_TF_SECONDS_LIVE = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}
_TF_MINUTES_LIVE = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60,
                    "2h": 120, "4h": 240, "1d": 1440}
_TF_FA_LIVE = {"5m": "۵دقیقه‌ای", "15m": "۱۵دقیقه‌ای", "30m": "۳۰دقیقه‌ای",
               "1h": "یک‌ساعته", "4h": "۴ساعته", "1d": "روزانه"}


def _watch_edge_at(candidate, ts) -> float:
    """Value of the candidate's reference line AT TIME ts: the fitted
    trend/channel line when the detector stored its two defining points, the
    static breakout edge otherwise, the zone edge as a last resort."""
    md = candidate.metadata or {}
    # R62-ARENA (audit W7): the ⚡ live note reads the SAME sloped edge the
    # close law and TOHOM use — one level everywhere.
    try:
        from analysis.confirm_r62 import confirm_edge_at as _r62_cea
        _v62 = float(_r62_cea(candidate, ts) or 0.0)
        if _v62 > 0 and str(md.get("confirm_edge_source") or "") != "MAJOR_TL":
            return _v62
    except Exception:
        pass
    try:
        _la = pd.Timestamp(str(md["tl_a_ts"])).tz_localize(None)
        _lb = pd.Timestamp(str(md["tl_b_ts"])).tz_localize(None)
        _pa, _pb = float(md["tl_a_price"]), float(md["tl_b_price"])
        _dt = (_lb - _la).total_seconds()
        if _dt:
            _frac = (pd.Timestamp(ts).tz_localize(None) - _la).total_seconds() / _dt
            return float(_pa + (_pb - _pa) * _frac)
    except Exception:
        pass
    for _k in ("viva_breakout_line", "viva_break_line", "viva_watch_line"):
        try:
            _v = float(md.get(_k) or 0.0)
        except Exception:
            _v = 0.0
        if _v > 0:
            return _v
    return float(candidate.entry_zone_top if candidate.direction == "LONG"
                 else candidate.entry_zone_bottom)


def _heal_zone_stop(candidate, live_price) -> bool:
    """r33 (Viva 09-26, «هنوز عدد ابطال بین ناحیه هست»): chains created before
    the r30 clamp still carry (and DISPLAY) an invalidation inside the entry
    zone. One protective repair: LONG stop below the zone floor, SHORT stop
    above the ceiling, using the standard structural buffer. The monitor's
    transition writer persists it once with the rest of this pass.

    The newer canonical stop policy may legitimately own a different value
    (notably Latest LocalBase, or a timeframe cap).  If that policy restores the
    exact stop we started with, the attempted legacy repair is a semantic no-op:
    restore its metadata too and do not create a write/log loop every monitor
    pass.  The effective plan—including TECHCLASSIC—therefore stays unchanged.
    """
    try:
        from copy import deepcopy
        zb = float(candidate.entry_zone_bottom)
        zt = float(candidate.entry_zone_top)
        sl = float(candidate.sl or 0)
        direction = str(candidate.direction or "").upper()
        if zb <= 0 or zt <= 0 or sl <= 0 or not (0 < zb < zt):
            return False
        if (candidate.metadata or {}).get("technical_confirmation_complete"):
            return False
        original_sl = sl
        original_metadata = deepcopy(candidate.metadata or {})
        from analysis.trade_management import structural_buffer
        buf = structural_buffer(float(live_price or sl))
        if direction == "LONG" and sl >= zb:
            candidate.sl = round(zb - buf, 8)
        elif direction == "SHORT" and sl <= zt:
            candidate.sl = round(zt + buf, 8)
        else:
            return False
        candidate.metadata["stop_clamped"] = True
        candidate.metadata["stop_clamp_reason"] = "r33_zone_heal"
        # Zone repair and timeframe/spot/corridor policy are one atomic plan
        # mutation.  Nothing later in a renderer or caption may alter it.
        try:
            from analysis.trade_management import apply_initial_stop_policy
            apply_initial_stop_policy(candidate)
        except Exception:
            pass
        final_sl = float(candidate.sl or 0)
        if abs(final_sl - original_sl) <= max(1e-12, abs(original_sl) * 1e-12):
            candidate.sl = original_sl
            candidate.metadata = original_metadata
            return False
        print(f"🛠 zone-stop heal {candidate.symbol} {candidate.signal_id} → {candidate.sl}")
        return True
    except Exception:
        return False


def _tombstone_key(candidate) -> str:
    """r30 anti-flood tombstone: a CANCELLED/EXPIRED scenario fingerprint."""
    try:
        zm = (float(candidate.entry_zone_bottom) + float(candidate.entry_zone_top)) / 2.0
        return "canceltomb|%s|%s|%s|%.4f" % (
            candidate.symbol, candidate.setup_code, candidate.direction,
            round(zm, 6))
    except Exception:
        return ""


def _tombstone_write(candidate, hours: float = 12.0) -> None:
    key = _tombstone_key(candidate)
    if not key:
        return
    try:
        from database.bot_kv import get_json as _g, set_json as _s
        data = _g("cancel_tombstones", {}) or {}
        data[key] = time.time()
        # prune anything older than 24h
        data = {k: v for k, v in data.items()
                if time.time() - float(v) < 24 * 3600}
        _s("cancel_tombstones", data)
    except Exception as exc:
        print(f"tombstone write skipped: {exc}")


def _tombstone_hit(candidate, hours: float = 12.0) -> bool:
    key = _tombstone_key(candidate)
    if not key:
        return False
    try:
        from database.bot_kv import get_json as _g
        data = _g("cancel_tombstones", {}) or {}
        ts = float(data.get(key) or 0)
        return ts > 0 and time.time() - ts < hours * 3600
    except Exception:
        return False


def _structural_break_edge(candidate) -> float:
    """r51 CONFIRM-TIMING LAW: the break reference of a structural chain —
    the stored breakout/trend line when the lane kept one, else the
    scenario-side zone edge (LONG breaks UP through the top, SHORT down
    through the bottom). 0.0 when the chain carries no edge at all."""
    md = candidate.metadata or {}
    try:   # R62-ARENA: the edge NOW, on its own slope (shared core)
        from analysis.confirm_r62 import confirm_edge_at as _r62_cea
        if md.get("break_line_geo"):
            _v62 = float(_r62_cea(candidate, pd.Timestamp.utcnow()) or 0.0)
            if _v62 > 0:
                return _v62
    except Exception:
        pass
    for _k51 in ("viva_breakout_line", "tl_line"):
        try:
            _v51 = float(md.get(_k51) or 0)
            if _v51 > 0:
                return _v51
        except Exception:
            pass
    try:
        _zt51 = float(candidate.entry_zone_top or 0)
        _zb51 = float(candidate.entry_zone_bottom or 0)
        if candidate.direction == "LONG" and _zt51 > 0:
            return _zt51
        if candidate.direction == "SHORT" and _zb51 > 0:
            return _zb51
    except Exception:
        pass
    return 0.0


def _scenario_out_of_reach(candidate, price) -> bool:
    """Viva 09-21 («۵۱ آپدیت از ۱۸ دلار رفته ۲۸ دلار ربات هنوز منتظر مونده؟»).

    An unconfirmed scenario whose zone is far behind the market is not
    «waiting» — its premise is gone. Distance > `scenario_out_of_reach_atr`
    (default 2.0) from the zone middle, in the scenario's own direction, closes
    the chain with a clear message instead of an hourly heartbeat for days.
    A fresh fast break (≤ fast_break_max_chase_atr) is unaffected.
    """
    try:
        if price is None:
            return False
        md = candidate.metadata or {}
        atr = float(md.get("atr") or 0) or 0.0
        if atr <= 0:
            return False
        px = float(price)
        # r30 (Viva 09-26, «موقع بریک نباید ابطال بشه — باید آپدیت و بعد
        # تأیید بیاد»): a chain the market has ALREADY TOUCHED (or broken)
        # that then ran beyond the zone in the scenario direction is a
        # breakout in progress — the 09-21 close-out was for zones the
        # market never came near, not for this. Monitor, alert the break,
        # confirm on completion; never cancel success.
        # r33 (Viva 09-26, FIL 4H T818632: live 1.018 INSIDE the 0.889-1.05
        # zone was «4.59 ATR away» → cancelled; LTC T101855 72.35 inside
        # 63.37-72.4 → cancelled): distance is measured from the NEAREST zone
        # EDGE, and a price inside the zone is NEVER out of reach — the old
        # mid-based measure murdered approaching chains and «الکی موقعیت‌ها
        # رو خراب می‌کرد». The 09-21 law only ever meant: the market walked
        # far PAST the zone and never gave the entry.
        try:
            _zb = float(candidate.entry_zone_bottom)
            _zt = float(candidate.entry_zone_top)
            if _zb <= px <= _zt:
                return False
            # r30 law kept: a TOUCHED chain that ran BEYOND the zone in the
            # scenario direction is a breakout in progress — monitor, alert,
            # confirm; never cancel success.
            _md30 = candidate.metadata or {}
            # r61.3-R62 (his LTC T739534 fury: the trend broke UP and the
            # chain was cancelled «6.56 ATR away» moments later): an
            # ESTABLISHED break (detector event or a closed close beyond the
            # edge) is a breakout in progress — R62's confirm ladder owns it
            # now; the 09-21 distance close-out never fires on success.
            try:
                from analysis.confirm_r62 import break_established as _be61
                _est61 = bool(_be61(_md30))
            except Exception:
                _est61 = False
            if _est61 or bool(_md30.get("touched")) or bool(_md30.get("live_break_bar")) \
                    or str(_md30.get("tl_stage") or "") == "JUST_BROKE":
                if candidate.direction == "LONG" and px > _zt:
                    return False
                if candidate.direction == "SHORT" and px < _zb:
                    return False
            _edge = _zt if px > _zt else _zb
            return abs(px - _edge) / atr > float(getattr(SETTINGS, "scenario_out_of_reach_atr", 2.0))
        except Exception:
            return False
    except Exception:
        return False


def _live_break_watch(candidate, live_frame) -> Tuple[str, str]:
    """Viva 2026-09-14: an open pattern candle that has already thrust beyond
    the daily/wedge/triangle/channel side is REPORTED NOW, with the live chart
    and the countdown to its close («نباید بگوید فردا در کلوز خبر می‌دهم»).
    One alert per candle; if price falls back inside the flag resets so a
    fresh thrust can speak again. The close still owns confirmation.
    Returns (note, dedup_key); the caller persists dedup_key ONLY after a
    successful Telegram send (HOT-4)."""
    md = candidate.metadata or {}
    tf = str(candidate.trigger_timeframe or "")
    secs = _TF_SECONDS_LIVE.get(tf, 3600)
    if live_frame is None or getattr(live_frame, "empty", True) or len(live_frame) < 3:
        return "", ""
    _row = live_frame.iloc[-1]
    try:
        _ts = pd.Timestamp(_row["timestamp"] if "timestamp" in live_frame.columns
                           else live_frame.index[-1])
    except Exception:
        return "", ""
    now = pd.Timestamp.utcnow().tz_localize(None)
    if (now - _ts).total_seconds() > secs:
        return "", ""        # newest row is already a closed candle; close owns it
    atr = float(md.get("atr") or 0.0) or float(
        (live_frame["high"] - live_frame["low"]).tail(14).mean() or 0.0)
    if atr <= 0:
        return "", ""
    edge = _watch_edge_at(candidate, _ts)
    px = float(_row["close"])
    beyond = px >= edge + 0.05 * atr if candidate.direction == "LONG"         else px <= edge - 0.05 * atr
    _key = _ts.isoformat()
    if not beyond:
        if md.get("live_break_bar"):
            md.pop("live_break_bar", None)
            candidate.metadata = md
        return "", ""
    if str(md.get("live_break_bar") or "") == _key:
        return "", ""
    # ── round 12: «⚡ عبورِ در لحظه» must mean a CROSSING, not a price that has
    # been far beyond the line for days (the VVV chain said «در لحظه» while the
    # price sat 12.88 ATR above the edge). The previous closed candle has to be
    # on the near side, or the price has to be within 2 ATR of the edge.
    try:
        _prev_close = float(live_frame.iloc[-2]["close"])
        if candidate.direction == "LONG":
            _crossed_now = _prev_close < edge <= px
        else:
            _crossed_now = _prev_close > edge >= px
        if not (_crossed_now or abs(px - edge) <= 2.0 * atr):
            return "", ""
    except Exception:
        pass
    # HOT-4 (audit 09-15): the dedup marker is persisted by the CALLER only
    # after the Telegram send succeeded — a failed send must never eat the
    # one-and-only ⚡ alert of this pattern candle.
    rem_min = max(1, int((_ts.timestamp() + secs - now.timestamp()) // 60))
    side = "بالای" if candidate.direction == "LONG" else "زیرِ"
    return ((f"⚡ عبورِ {side}ِ خط/لبه در لحظه — کندلِ {_TF_FA_LIVE.get(tf, tf)} هنوز باز است "
             f"و حدود {rem_min} دقیقه تا کلوزِ آن باقی مانده (قیمت {px:g} در برابر مرجع {edge:.6g}). "
             "با کلوزِ معتبر، قانونِ یک‌کلوز تأیید می‌کند؛ بازگشت تا پیش از کلوز نقض است."), _key)


def _r62_reset_stale(candidate) -> None:
    """R62-ARENA (audit C5): a stale confirmation is DISARMED, not retried.
    The chain stays alive (his 09-21 law) but the old break bar can never
    confirm again: only a later close after a First-Time-Back touch of the
    edge (FTB law, 09-29 §6) or a fresh TOHOM read may confirm it."""
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    bar = md.get("fast_break_bar") or md.get("tohom_confirm_bar")
    # ── 10-15 CONFIRM-TIMING LAW: disarming belongs to a chain that ALREADY
    # published a confirmation (its old bar may not re-fire). A chain that has
    # never published keeps its armed first-close verdict — otherwise a valid
    # close is thrown away and the FTB precondition then silences the chain for
    # hours (UNIUSDT·T698813: 215 min of silence caused exactly by this).
    _consumed = bool(md.get("confirmation_consumed") or md.get("confirmation_sent")
                     or md.get("confirmation_message_sent")
                     or md.get("confirmation_chart_sent"))
    if bar and _consumed:
        md["stale_after_bar"] = str(bar)[:19]
    for k in ("technical_confirmation_complete", "tl_fast_break", "fast_break_bar",
              "fast_break_close", "confirm_level_used", "tohom", "tohom_note_fa",
              "confirm_candle_pattern"):
        md.pop(k, None)
    if str(md.get("viva_state") or "").upper() == "S6_CONFIRMED":
        md["viva_state"] = "S2_BREAKOUT_CLOSED"
    if str(getattr(candidate, "status", "") or "").upper() == "CONFIRMED":
        candidate.status = "APPROACHING"
    # The READY snapshot may have been frozen before the freshness verdict.
    # Disarming only the root timestamp left two contradictory truths in the
    # same durable payload: candidate.confirmed_at="" while the snapshot still
    # claimed a confirmation (ZEC K323505).  Preserve the rejected clock as an
    # audit note, then clear every active confirmation clock atomically.  Levels
    # and geometry remain frozen; only a later fresh close may stamp a new time.
    _snap = md.get("confirmed_snapshot")
    if isinstance(_snap, dict) and _snap.get("confirmed_at"):
        md.setdefault("stale_disarmed_confirmed_at", str(_snap.get("confirmed_at")))
        _snap["confirmed_at"] = ""
    if md.get("confirmed_at"):
        md.setdefault("stale_disarmed_confirmed_at", str(md.get("confirmed_at")))
        md["confirmed_at"] = ""
    candidate.confirmed_at = ""
    candidate.metadata = md


# Process-local TOHOM watermarks.  They are scheduling state, not candidate
# lifecycle evidence: persisting two new timestamps in every 30 KB candidate on
# every 1m/5m sub-candle caused the measured Supabase hot-write storm.  A restart
# may re-read the newest closed sub-bar once; confirmation remains fail-closed and
# no market opportunity is delayed.
_TOHOM_FETCH_BARS: Dict[Tuple[str, str], str] = {}
_TOHOM_CLOSED_BARS: Dict[Tuple[str, str], str] = {}


def _r62_tohom_attempt(candidate, current_price, stats, confirmed=False, reason=""):
    """R62-ARENA — the smart engine (TOHOM) as a continuous listener.

    Audit TH1–TH3: TOHOM used to run once per chain (a stamp set before any
    check), only inside the confirm TF's fetch window, on cached sub-frames.
    Now, for every pre-confirm chain whose live price is at/through its break
    edge, the sub-TF one step below the confirm TF (1h trigger → 5m) is
    fetched FRESH at most once per new sub-candle and judged by the dictated
    evidence (directional sub-closes, rising volume, confirming candle beyond
    the shared sloped edge). Returns (confirmed, candidate, reason).
    """
    if confirmed:
        return confirmed, candidate, reason
    try:
        md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        if md.get("technical_confirmation_complete"):
            return confirmed, candidate, reason
        _setup_code = str(getattr(candidate, "setup_code", "") or "").upper()
        if _setup_code in {"PINVAL", "PINWALL", "PINWALLQ"}:
            from analysis.publication_policy import geometry_publication_decision
            _pin_geometry = geometry_publication_decision(
                candidate, stage="confirmation")
            if not _pin_geometry.allowed:
                md["last_reject_code"] = _pin_geometry.reason
                candidate.metadata = md
                return (False, candidate,
                        "هندسهٔ بومی پین ناقص است؛ TOHOM بدون پترن/ترندلاین معتبر تأیید نمی‌کند.")
        from analysis.tohom import evaluate_tohom_confirmation, tohom_frame_tf
        sub = tohom_frame_tf(candidate)
        if not sub:
            return confirmed, candidate, reason
        px = float(current_price or 0.0)
        if px > 0:
            try:
                from analysis.confirm_r62 import confirm_edge_at as _cea
                _edge = float(_cea(candidate, pd.Timestamp.utcnow()) or 0.0)
            except Exception:
                _edge = 0.0
            _atr = float(md.get("atr") or 0.0) or px * 0.01
            if _edge > 0:
                _near = (px >= _edge - 0.25 * _atr) if candidate.direction == "LONG" \
                    else (px <= _edge + 0.25 * _atr)
                if not _near:
                    return confirmed, candidate, reason     # nothing to confirm; no fetch
        # Once per NEW sub-candle (Railway diet): the bar that is forming now.
        # These are process-local watermarks.  Persisting ``tohom_fetch_bar``
        # and ``tohom_last_sub_bar`` rewrote the full candidate payload for
        # every routine reject even though no lifecycle fact had changed.
        _mins = float(_TF_MINUTES_LIVE.get(sub, 5) or 5)
        _bar = pd.Timestamp.utcnow().tz_localize(None).floor(pd.Timedelta(minutes=_mins))
        _bar_key = str(_bar)[:16]
        _runtime_key = (str(getattr(candidate, "signal_id", "") or ""), str(sub))
        _seen_fetch = _TOHOM_FETCH_BARS.get(
            _runtime_key, str(md.get("tohom_fetch_bar") or ""))
        if _seen_fetch == _bar_key:
            return confirmed, candidate, reason
        _TOHOM_FETCH_BARS[_runtime_key] = _bar_key
        if len(_TOHOM_FETCH_BARS) > 4000:
            _TOHOM_FETCH_BARS.clear()
            _TOHOM_FETCH_BARS[_runtime_key] = _bar_key

        live = get_klines(candidate.symbol, sub, 80, closed_only=False, use_cache=False)
        if live is None or len(live) < 26:
            return confirmed, candidate, reason
        closed_sub = live.iloc[:-1].reset_index(drop=True)   # forming row dropped (TH3)
        try:
            _closed_key = str(pd.Timestamp(closed_sub["timestamp"].iloc[-1]))[:19]
        except Exception:
            _closed_key = ""
        _seen_closed = _TOHOM_CLOSED_BARS.get(
            _runtime_key, str(md.get("tohom_last_sub_bar") or ""))
        if _closed_key and _seen_closed == _closed_key:
            return confirmed, candidate, reason
        if _closed_key:
            _TOHOM_CLOSED_BARS[_runtime_key] = _closed_key
            if len(_TOHOM_CLOSED_BARS) > 4000:
                _TOHOM_CLOSED_BARS.clear()
                _TOHOM_CLOSED_BARS[_runtime_key] = _closed_key

        # ``evaluate_tohom_confirmation`` remains reusable by replay/backtest
        # callers and therefore still stamps its durable checkpoint.  The live
        # listener restores that one volatile key after a routine rejection;
        # reject-code changes and every successful confirmation remain durable.
        _missing = object()
        _prior_sub_bar = md.get("tohom_last_sub_bar", _missing)
        # PINVAL confirmation is routed through its discipline home.  The home
        # preserves the proven pin-extreme TOHOM verdict but stamps explicit
        # ownership; the dormant generic zone-policy fallback is not allowed to
        # become production implicitly. Neighbour setups retain byte-for-byte
        # use of the shared evaluator until their own ordered surgeries.
        _tohom_evaluator = evaluate_tohom_confirmation
        if _setup_code in {"PINVAL", "PINWALL", "PINWALLQ"}:
            from analysis.pinval import pinval_tohom_confirmation
            _tohom_evaluator = pinval_tohom_confirmation
        try:
            ok, candidate, why = _tohom_evaluator(
                candidate, closed_sub, sub_tf=sub)
        except Exception:
            if _prior_sub_bar is _missing:
                md.pop("tohom_last_sub_bar", None)
            else:
                md["tohom_last_sub_bar"] = _prior_sub_bar
            raise
        if not ok:
            if _prior_sub_bar is _missing:
                md.pop("tohom_last_sub_bar", None)
            else:
                md["tohom_last_sub_bar"] = _prior_sub_bar
        if ok:
            # the entry is the sub-close that confirmed (tool anchored there),
            # as long as it sits between the stop and TP1 of this scenario
            try:
                _c = float(candidate.metadata.get("tohom_confirm_close") or 0.0)
                _sl, _t1 = float(candidate.sl or 0.0), float(candidate.tp1 or 0.0)
                _okc = (_sl < _c < _t1) if candidate.direction == "LONG" else (_t1 < _c < _sl)
                if _c > 0 and _sl > 0 and _t1 > 0 and _okc:
                    candidate.planned_entry = _c
                    candidate.metadata["entry_source"] = "TOHOM_SUB_CLOSE"
                    candidate.metadata["fast_break_bar"] = candidate.metadata.get("tohom_confirm_bar")
                    candidate.metadata["fast_break_tf_min"] = _mins
            except Exception:
                pass
            stats["tohom_confirms"] = stats.get("tohom_confirms", 0) + 1
            print(f"⚡ TOHOM {candidate.symbol} {candidate.setup_code}: early confirm on "
                  f"{candidate.metadata.get('tohom_sub_tf')} x{candidate.metadata.get('tohom_subs')} "
                  f"vol x{candidate.metadata.get('tohom_vol_ratio')}")
            return True, candidate, why
        return confirmed, candidate, (reason or why)
    except Exception as exc:
        print(f"TOHOM check skipped {getattr(candidate, 'signal_id', '?')}: {exc}")
        return confirmed, candidate, reason


def _tf_fetch_window(tf: str) -> bool:
    """Railway cost guard (Viva 09-17), WIDENED 09-21 (round 13).

    His report, verbatim: «من هنوز سیگنال روزانه ندیدم که تأیید بشه یا واسش آپدیت
    بیاد .. ۴ ساعته هم زیاد ندیدم .. حالا دقیق بررسی کن اگر کندل‌ها فقط در تایم
    خودشون آپدیت میشن کلا ول معطل هستیم».

    The old windows were 4 minutes once per candle: a 4h chain was looked at ~6% of
    the day and a daily chain ~1% — and ANY restart inside those four minutes ate
    the whole candle (no confirmation, no update, no heartbeat, forever). Windows
    now span several 3-minute monitor cycles, so a candle close can never be missed,
    while the duty cycle stays small and the cost bounded.
    """
    now = datetime.now(timezone.utc)
    m = now.minute
    tf = str(tf or "").lower()
    if tf in {"8h", "12h"}:
        return False              # retired; never a monitor fetch lane
    if tf in ("1m", "3m", "5m"):
        return True
    if tf == "15m":
        return m % 15 < 6
    if tf == "30m":
        return m % 30 < 10
    if tf == "1h":
        return m < 12
    if tf == "2h":
        return m < 12 and now.hour % 2 == 0
    if tf == "4h":
        return m < 20 and now.hour % 4 == 0
    if tf == "1d":
        return now.hour == 0 and m < 45
    # Only Spot's supported macro frames retain a bounded close window;
    # retired 8h/12h have already failed closed above.
    if tf in ("3d", "1w"):
        return now.hour == 0 and m < 45
    return True


_PRICE_MAP: Dict[str, float] = {}
_PRICE_MAP_AT: float = 0.0


def _live_price_map() -> Dict[str, float]:
    """One venue ticker call per cycle: {SYMBOL: live price} for every chain.

    Round 13: a chain's liveness (invalidation, approach watch, «از ناحیه دور شد»)
    must NOT depend on whether a kline window happens to be open — that dependency
    is exactly why 4h/1d chains looked dead. The ticker is cached by the venue
    layer, so this costs nothing per candidate.
    """
    global _PRICE_MAP, _PRICE_MAP_AT
    now = time.monotonic()
    if _PRICE_MAP and now - _PRICE_MAP_AT < 40:
        return _PRICE_MAP
    prices: Dict[str, float] = {}
    try:
        from data.ourbit import get_ourbit_tickers
        for row in get_ourbit_tickers(use_cache=True):
            _px = float(row.get("last_price") or 0)
            if _px > 0:
                prices[str(row.get("symbol") or "").upper()] = _px
    except Exception as exc:
        print(f"live price map (ourbit) warning: {exc}")
    if not prices:
        try:
            from data.fetcher import get_tickers
            for row in get_tickers():
                _px = float(row.get("last_price") or 0)
                if _px > 0:
                    prices[str(row.get("symbol") or "").upper()] = _px
        except Exception as exc:
            print(f"live price map warning: {exc}")
    if prices:
        _PRICE_MAP, _PRICE_MAP_AT = prices, now
    return _PRICE_MAP or prices


def _confirmation_stale_minutes(candidate, closed_df) -> Optional[int]:
    """Minutes between the confirming candle and now (None while it is fresh).

    The confirming bar is the one that satisfied the one-close law
    (`fast_break_bar` when the pattern lane fired), else the newest closed bar of
    the confirm timeframe. Past two candles of that timeframe the entry is a
    market of the past — his 09-21 rule, applied to confirmations too.
    """
    try:
        md = getattr(candidate, "metadata", None) or {}
        tf = str(md.get("confirm_tf") or getattr(candidate, "trigger_timeframe", "") or "15m").lower()
        mins = float(_TF_MINUTES_LIVE.get(tf, 15) or 15)
        # R62-ARENA (audit C5): the stamp is a real bar timestamp now (the old
        # fast lane stored the frame's integer INDEX, so this guard parsed
        # garbage) and age is measured from the bar's CLOSE on its own TF.
        bar_mins = float(md.get("fast_break_tf_min") or 0.0) or mins
        # ── 10-15 CONFIRM-TIMING LAW: the age that matters is the age of the
        # bar the ENTRY comes from — the confirming close (rebase_confirm_entry
        # stamps `confirm_entry_bar`). Measuring the OLD break bar instead
        # condemned a verdict computed seconds earlier on the CURRENT close
        # («⏳ ۱۶۵ دقیقه» and the ladder was thrown away — UNIUSDT·T698813).
        stamp = md.get("confirm_entry_bar") or md.get("fast_break_bar") or md.get("confirm_bar")
        bar_mins = float(md.get("confirm_entry_tf_min") or 0.0) or bar_mins
        if not stamp and closed_df is not None and len(closed_df):
            stamp = closed_df["timestamp"].iloc[-1]
            bar_mins = mins
        if not stamp:
            return None
        ts = pd.Timestamp(stamp)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        ts = ts + pd.Timedelta(minutes=bar_mins)
        age_min = (datetime.now(timezone.utc) - ts.to_pydatetime()).total_seconds() / 60.0
        # ── 10-12 STALE-BAR PACK (F1/F5, VVV·T124937): the old law measured
        # the threshold in BREAK-detection candles (2×max(confirm, break-TF)):
        # a 4H pattern's 30m entry aged 2.5h still scored «0.6 of a candle»
        # and the ladder went out. Staleness now speaks ONLY the confirm
        # timeframe (Railway-tunable), and a PRESENT-but-unreadable stamp
        # fails CLOSED — a leaked/broken stamp must disarm the ladder, never
        # sneak it through (the note below branches on stale_stamp_broken).
        _mult = float(getattr(SETTINGS, "stale_confirm_bars", 2.0) or 2.0)
        if age_min > _mult * mins:
            return int(age_min)
        return None
    except Exception:
        # Fail CLOSED only when a stamp EXISTED (a stamp key, or a newest
        # bar whose timestamp refused to parse). A chain with no stamp and
        # a stamp-less frame (the pinned retry contract) keeps the old
        # None — there is nothing present-but-unreadable to distrust.
        try:
            _stamp_key = bool(md.get("fast_break_bar") or md.get("confirm_bar"))
            _ts_col = bool(closed_df is not None and len(closed_df)
                            and "timestamp" in getattr(closed_df, "columns", ()))
            _had = _stamp_key or _ts_col
        except Exception:
            _had = False
        if _had:
            try:
                md["stale_stamp_broken"] = True
            except Exception:
                pass
            return 10 ** 9
        return None


def _candidate_market_frames(
        candidates, frames=None,
) -> Dict[Tuple[str, str], Tuple[pd.DataFrame, pd.DataFrame, float]]:
    """One Bybit request per active symbol/TF for monitor and confirmation.

    Confirmation now runs on the candidate's finer `confirm_tf` (1m scalp /
    5m swing) when present, so a valid retest is confirmed inside minutes;
    charts keep using the trigger TF (see `_chart_frame`). ``frames`` is a
    pass-local shared map used by bounded candidate batches, never a global.
    """
    if frames is None:
        frames = {}
    for candidate in candidates:
        # R62-ARENA (audit C7): every chain listens ONE step below its TRIGGER
        # TF (1h←15m, 4h←1h …) — old chains re-pointed from pattern-keyed TFs.
        try:
            from analysis.confirm_r62 import normalize_confirm_tf as _r62_norm
            _r62_norm(candidate)
        except Exception:
            pass
        confirm_tf = candidate.metadata.get("confirm_tf") or candidate.trigger_timeframe
        from analysis.setups_v7 import confirm_late_tf as _late_tf
        _late = _late_tf(candidate.trigger_timeframe)
        try:
            from analysis.publication_policy import PUBLICATION_MIN_SCORE
            from analysis.setup_timeframes import techclassic_private_15m_hold
            _tc15_private = techclassic_private_15m_hold(candidate)
            _floor = float(PUBLICATION_MIN_SCORE)
        except Exception:
            _tc15_private, _floor = False, 9.0
        _subfloor_private_hold = (
            str(getattr(candidate, "status", "") or "").upper() == "QUALITY_HOLD"
            and float(getattr(candidate, "score", 0) or 0) < _floor
            and not _tc15_private
            and not bool((candidate.metadata or {}).get("technical_confirmation_complete"))
        )
        # A legacy sub-floor holder has no possible public side effect, so its
        # trigger close is enough for expiry/invalidation.  The dedicated 15m
        # GOLDEN lane is the opposite: it MUST fetch its lower confirmation and
        # TOHOM frames or a valid pre-trigger-close confirmation would be lost.
        _monitor_tfs = ({candidate.trigger_timeframe} if _subfloor_private_hold
                        else {confirm_tf, candidate.trigger_timeframe, _late})
        for tf in _monitor_tfs - {None}:
            if not _tf_fetch_window(tf):
                continue   # Viva 09-17 cost ruling: fetch only near candle close
            key = (candidate.symbol, tf)
            if key in frames:
                # A prior bounded batch fetched this exact frame. Reuse it and
                # stamp this candidate too, otherwise the next 10-second cycle
                # would refetch merely because the candidate lived later in the
                # creation-order stream.
                try:
                    _shared_closed = frames[key][1]
                    _SEEN_CLOSED[(str(candidate.signal_id), str(tf))] = \
                        _bar_key63(_shared_closed["timestamp"].iloc[-1])
                except Exception:
                    pass
                continue
            # R63 RAILWAY DIET (audit W5 + «مصرف Railway خیلی بالا رفته»): the
            # window spans several monitor cycles; once THIS chain has already
            # been evaluated on the newest CLOSED bar of this TF, re-fetching
            # the same closed candles is pure cost. A fetch that has not yet
            # seen the rolled-over bar (venue latency) is retried as before.
            _exp63 = _expected_closed_bar(tf)
            if _exp63 and _SEEN_CLOSED.get((str(candidate.signal_id), str(tf))) == _exp63:
                continue
            live = get_klines(
                candidate.symbol,
                tf,
                140,
                closed_only=False,
                use_cache=False,
            )
            if live is None or len(live) < 20:
                continue
            # Bybit's newest row is forming; only prior rows may confirm.
            closed = live.iloc[:-1].reset_index(drop=True)
            current_price = float(live["close"].iloc[-1])
            # ── 10-12 STALE-BAR PACK (F2, VVV·T124937 — THE core fix): the
            # fetcher CAN hand back a frame whose newest CLOSED bar is hours
            # old (venue lag / fallback / a lying cache) without raising —
            # and entry IS the newest close, so that bar BECOMES the entry
            # (23.551 from ~19:35, sent at 22:00 with live at 24.819). A
            # frame older than mult×TF candles never enters the dict: the
            # chain waits for fresh data, no verdict is computed on the past.
            try:
                from analysis.confirm_r62 import frame_is_fresh as _fr2
                _tfm2 = float(_TF_MINUTES_LIVE.get(str(tf).lower(), 0) or 0)
                _newest2 = closed["timestamp"].iloc[-1] if "timestamp" in closed.columns and len(closed) else None
                if not _fr2(_newest2, _tfm2, getattr(SETTINGS, "frame_max_age_mult", 2.0)):
                    print(f"FRAME_STALE | {candidate.symbol} | {tf} | newest={_newest2}")
                    continue
            except Exception:
                pass
            frames[key] = (live, closed, current_price)
            try:
                _last63 = _bar_key63(closed["timestamp"].iloc[-1])
                for _c63 in candidates:
                    if str(getattr(_c63, "symbol", "")) == str(candidate.symbol):
                        _SEEN_CLOSED[(str(_c63.signal_id), str(tf))] = _last63
                if len(_SEEN_CLOSED) > 4000:
                    _SEEN_CLOSED.clear()
            except Exception:
                pass
    return frames


# R63 (W5): (signal_id, tf) → newest CLOSED bar already evaluated.
_SEEN_CLOSED: Dict[Tuple[str, str], str] = {}

# Legacy score-window rows do not need a ten-second market evaluation. A new
# detector write is checked promptly; otherwise that backlog runs once per newly
# closed 15-minute candle in bounded batches. The namespaced TECHCLASSIC 15m
# GOLDEN lane is selected separately from serialized metadata and stays fast so
# its lower-TF confirmation cannot be missed.
_QUALITY_HOLD_DIRTY_IDS = set()
_QUALITY_HOLD_DIRTY_LOCK = threading.Lock()
_QUALITY_HOLD_SWEEP_BAR = ""


def _mark_quality_hold_dirty(signal_id: str) -> None:
    sid = str(signal_id or "")
    if not sid:
        return
    with _QUALITY_HOLD_DIRTY_LOCK:
        _QUALITY_HOLD_DIRTY_IDS.add(sid)


def _take_quality_hold_dirty_ids() -> set:
    with _QUALITY_HOLD_DIRTY_LOCK:
        pending = set(_QUALITY_HOLD_DIRTY_IDS)
        _QUALITY_HOLD_DIRTY_IDS.clear()
    return pending


def _quality_hold_candle_sweep_due() -> bool:
    """Exactly one private-book sweep for each newly closed 15m bar."""
    global _QUALITY_HOLD_SWEEP_BAR
    key = _expected_closed_bar("15m")
    if not key:
        return False
    if key == _QUALITY_HOLD_SWEEP_BAR:
        return False
    # Observe the key even outside the short fetch window. The next bar gets a
    # fresh chance; this avoids retrying the same private book every ten seconds.
    _QUALITY_HOLD_SWEEP_BAR = key
    return bool(_tf_fetch_window("15m"))


def _bar_key63(ts) -> str:
    t = pd.Timestamp(ts)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return str(t)[:16]


def _expected_closed_bar(tf: str) -> str:
    """Start time (UTC, naive, 'YYYY-MM-DD HH:MM') of the newest CLOSED bar
    of ``tf`` right now; '' for TFs we cannot floor exactly."""
    try:
        mins = int(_TF_MINUTES_LIVE.get(str(tf).lower()) or 0)
        if mins <= 0:
            return ""
        now = pd.Timestamp.utcnow().tz_localize(None) if pd.Timestamp.utcnow().tzinfo is None \
            else pd.Timestamp.utcnow().tz_convert("UTC").tz_localize(None)
        cur = now.floor(pd.Timedelta(minutes=mins))
        return str(cur - pd.Timedelta(minutes=mins))[:16]
    except Exception:
        return ""


def _candidate_persist_fingerprint(candidate) -> str:
    """Digest the canonical lifecycle payload, excluding the SQL CAS token.

    ``update_candidate`` increments ``lifecycle_version`` itself. Treating that
    mechanical token as a business mutation made one legitimate write trigger a
    second write at the end of the same monitor pass. The old fingerprint kept
    a second ~24–50 KB JSON copy for every active candidate (635 in the crash
    incident); a SHA-256 digest preserves exact change detection in 64 bytes.
    """
    try:
        import hashlib
        payload = candidate.to_dict()
        payload.pop("lifecycle_version", None)
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    except Exception:
        return ""


def _persist_candidate_transition(candidate, fingerprints: Dict[str, str]) -> bool:
    """Persist one real monitor transition and refresh its pass-local baseline."""
    signal_id = str(getattr(candidate, "signal_id", "") or "")
    current = _candidate_persist_fingerprint(candidate)
    if current == fingerprints.get(signal_id, ""):
        return False
    changed = bool(update_candidate(candidate))
    if changed:
        fingerprints[signal_id] = _candidate_persist_fingerprint(candidate)
    return changed


def _candidate_lock_fingerprint(candidate) -> tuple:
    """Only these two fields exist in the durable candidate lock."""
    return (str(getattr(candidate, "status", "") or ""),
            str(getattr(candidate, "expires_at", "") or ""))


def _candidate_has_public_chain(candidate) -> bool:
    md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
    if bool(getattr(candidate, "approaching_sent", False)):
        return True
    return any(bool(md.get(key)) for key in (
        "education_message_id", "education_chart_message_id",
        "alerts_short_message_id", "approaching_message_id",
        "stage_a_message_id", "stage_b_text_mid", "stage_b_chart_mid",
        "confirmation_chart_message_id", "confirmation_photo_message_id",
        "confirmation_message_sent", "confirmation_chart_sent",
    ))


def _backfill_quality_hold_expiry(candidate, now: Optional[datetime] = None) -> bool:
    """Give legacy private rows the ordinary trigger/style hygiene deadline.

    Some ALBROX holders were created with an empty expiry and therefore became
    immortal. The deadline is derived from ``created_at``—never from the repair
    time—so deploying this fix cannot grant a stale row a brand-new lifetime.
    """
    if str(getattr(candidate, "status", "") or "").upper() != "QUALITY_HOLD":
        return False
    if str(getattr(candidate, "expires_at", "") or "").strip():
        return False
    clock = now or datetime.now(timezone.utc)
    try:
        created = datetime.fromisoformat(
            str(getattr(candidate, "created_at", "") or "").replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        created = created.astimezone(timezone.utc)
        if created > clock + timedelta(minutes=5):
            created = clock
    except Exception:
        created = clock
    try:
        from analysis.setups_v7 import expiry_hours_for
        hours = max(1, int(expiry_hours_for(
            getattr(candidate, "style", ""),
            getattr(candidate, "trigger_timeframe", ""))))
    except Exception:
        hours = 96
    candidate.expires_at = (created + timedelta(hours=hours)).isoformat(
        timespec="seconds")
    md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
    md["expiry_backfilled_at"] = clock.isoformat(timespec="seconds")
    md["expiry_backfilled_from_created_at"] = True
    md["expiry_backfilled_hours"] = int(hours)
    candidate.metadata = md
    return True


def _retire_terminal_publication(candidate, fingerprints=None) -> bool:
    """Close an operator-owned terminal publication without replaying it."""
    md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
    if not md.get("publication_terminal"):
        return False
    if str(getattr(candidate, "status", "") or "").upper() == "PUBLICATION_FAILED":
        return False
    candidate.status = "PUBLICATION_FAILED"
    md["runtime_retired_reason"] = "PUBLICATION_TERMINAL"
    md.setdefault("runtime_retired_at",
                  datetime.now(timezone.utc).isoformat(timespec="seconds"))
    md["manual_publication_reconciliation_required"] = True
    candidate.metadata = md
    try:
        if fingerprints is None:
            changed = bool(update_candidate(candidate))
        else:
            changed = bool(_persist_candidate_transition(candidate, fingerprints))
    except Exception as exc:
        print(f"PUBLICATION_TERMINAL_RETIRE_ERROR | "
              f"{getattr(candidate, 'signal_id', '?')} | {exc}")
        return False
    if changed:
        try:
            release_symbol_lock(candidate.symbol, candidate.signal_id)
        except Exception as exc:
            print(f"PUBLICATION_TERMINAL_LOCK_RELEASE_ERROR | "
                  f"{getattr(candidate, 'signal_id', '?')} | {exc}")
    return changed


def _retire_private_runtime_backlog() -> Dict[str, int]:
    """One boot pass: terminal publications + immortal/expired private holds.

    Never-public QUALITY_HOLD rows on a surgically retired trigger frame are
    closed here. Existing public EDUCATIONAL/APPROACHING chains are deliberately
    untouched and continue to confirmation on their original evidence.
    """
    stats = {"examined": 0, "publication_terminal": 0,
             "expiry_backfilled": 0, "expired_quality_hold": 0,
             "disabled_tf_quality_hold": 0, "universe_retired": 0,
             "doctrine_retired": 0}
    try:
        candidates = list(get_active_candidates())
    except Exception as exc:
        print(f"runtime backlog hygiene read skipped: {exc}")
        return stats
    fingerprints = {
        str(candidate.signal_id): _candidate_persist_fingerprint(candidate)
        for candidate in candidates
    }
    now = datetime.now(timezone.utc)
    for candidate in candidates:
        stats["examined"] += 1
        md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
        eligible, eligibility_reason = universe_market_eligibility(
            getattr(candidate, "symbol", ""),
            getattr(candidate, "market", {}) or {})
        if not eligible:
            candidate.status = "CANCELLED"
            md["runtime_retired_reason"] = "UNIVERSE_ELIGIBILITY_REJECTED"
            md["universe_eligibility_reason"] = eligibility_reason
            md["runtime_retired_at"] = now.isoformat(timespec="seconds")
            candidate.metadata = md
            if _persist_candidate_transition(candidate, fingerprints):
                stats["universe_retired"] += 1
            try:
                cancel_staged_confirmation(candidate.signal_id)
                release_symbol_lock(candidate.symbol, candidate.signal_id)
            except Exception:
                pass
            continue
        doctrine_ok, doctrine_reason = \
            candidate_pattern_doctrine_eligibility(candidate)
        if not doctrine_ok:
            candidate.status = "CANCELLED"
            md["runtime_retired_reason"] = "PATTERN_DOCTRINE_REJECTED"
            md["pattern_doctrine_reason"] = doctrine_reason
            md["runtime_retired_at"] = now.isoformat(timespec="seconds")
            candidate.metadata = md
            if _persist_candidate_transition(candidate, fingerprints):
                stats["doctrine_retired"] += 1
            if _candidate_has_public_chain(candidate):
                try:
                    purge_candidate_alert_posts(candidate)
                    purge_pro_watch_post(candidate)
                except Exception as exc:
                    print(f"DOCTRINE_RETIRE_PURGE_ERROR | "
                          f"{getattr(candidate, 'signal_id', '?')} | {exc}")
            try:
                cancel_staged_confirmation(candidate.signal_id)
                release_symbol_lock(candidate.symbol, candidate.signal_id)
            except Exception:
                pass
            continue
        if md.get("publication_terminal"):
            if _retire_terminal_publication(candidate, fingerprints):
                stats["publication_terminal"] += 1
            continue
        if str(getattr(candidate, "status", "") or "").upper() != "QUALITY_HOLD":
            continue
        try:
            from analysis.setup_timeframes import (
                setup_trigger_enabled, techclassic_private_15m_hold,
            )
            _setup_tf_live = (
                techclassic_private_15m_hold(candidate)
                or setup_trigger_enabled(
                    str(getattr(candidate, "setup_code", "") or ""),
                    str(getattr(candidate, "trigger_timeframe", "") or ""))
            )
        except Exception:
            _setup_tf_live = True
        if not _setup_tf_live:
            candidate.status = "EXPIRED"
            _retired_md = (candidate.metadata
                           if isinstance(candidate.metadata, dict) else {})
            _retired_md["runtime_retired_reason"] = \
                "QUALITY_HOLD_TRIGGER_TIMEFRAME_RETIRED"
            _retired_md["runtime_retired_at"] = now.isoformat(timespec="seconds")
            candidate.metadata = _retired_md
            if _persist_candidate_transition(candidate, fingerprints):
                stats["disabled_tf_quality_hold"] += 1
            continue
        repaired = _backfill_quality_hold_expiry(candidate, now)
        if repaired:
            stats["expiry_backfilled"] += 1
        if is_expired(candidate):
            candidate.status = "EXPIRED"
            candidate.metadata["runtime_retired_reason"] = "QUALITY_HOLD_EXPIRED"
            candidate.metadata["runtime_retired_at"] = now.isoformat(timespec="seconds")
            if _persist_candidate_transition(candidate, fingerprints):
                stats["expired_quality_hold"] += 1
            continue
        if repaired:
            _persist_candidate_transition(candidate, fingerprints)
    return stats


# Confirmation publication is a durable transaction, but a failed Telegram or
# chart operation must not become a 10-second hot loop.  Keep the original
# evidence frozen and retry with a bounded exponential schedule.  This is not a
# terminal drop policy: due retries continue indefinitely (capped at 30 min)
# until reconciliation/receipts complete the package.
_CONFIRM_PUBLISH_BACKOFF_BASE_SECONDS = max(
    30, int(os.getenv("CONFIRM_PUBLISH_BACKOFF_BASE_SECONDS", "60") or 60))
_CONFIRM_PUBLISH_BACKOFF_MAX_SECONDS = max(
    _CONFIRM_PUBLISH_BACKOFF_BASE_SECONDS,
    int(os.getenv("CONFIRM_PUBLISH_BACKOFF_MAX_SECONDS", "1800") or 1800))


def _publication_retry_due(candidate, now: Optional[datetime] = None) -> bool:
    md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
    raw = str(md.get("publication_retry_after") or "").strip()
    if not raw:
        return True
    try:
        due = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        clock = now or datetime.now(timezone.utc)
        if clock.tzinfo is None:
            clock = clock.replace(tzinfo=timezone.utc)
        return clock >= due.astimezone(timezone.utc)
    except Exception:
        # Malformed old metadata must not strand a genuine publication forever.
        return True


def _defer_confirmation_publication(candidate, error: str = "") -> int:
    md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
    attempts = max(0, int(md.get("publication_retry_attempts") or 0)) + 1
    exponent = min(20, attempts - 1)
    delay = min(_CONFIRM_PUBLISH_BACKOFF_MAX_SECONDS,
                _CONFIRM_PUBLISH_BACKOFF_BASE_SECONDS * (2 ** exponent))
    now = datetime.now(timezone.utc)
    md["publication_retry_attempts"] = attempts
    md["publication_last_attempt_at"] = now.isoformat(timespec="seconds")
    md["publication_retry_after"] = (now + timedelta(seconds=delay)).isoformat(
        timespec="seconds")
    if error:
        md["publication_last_error"] = str(error)[:240]
    candidate.metadata = md
    return int(delay)


def _clear_confirmation_publication_retry(candidate) -> None:
    md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
    for key in ("publication_retry_attempts", "publication_last_attempt_at",
                "publication_retry_after", "publication_last_error"):
        md.pop(key, None)
    candidate.metadata = md


def _release_private_score10_hold(candidate) -> bool:
    """Release legacy clock-held rows at the permanent score-9 floor.

    The dedicated TECHCLASSIC 15m lane is never released here: its only legal
    first public package is a post-confirmation GOLDEN chart.
    """
    if str(getattr(candidate, "status", "") or "").upper() != "QUALITY_HOLD":
        return True
    try:
        from analysis.setup_timeframes import techclassic_private_15m_hold
        if techclassic_private_15m_hold(candidate):
            return False
    except Exception:
        return False
    try:
        from analysis.publication_policy import PUBLICATION_MIN_SCORE
        if float(getattr(candidate, "score", 0) or 0) < PUBLICATION_MIN_SCORE:
            return False
    except Exception:
        return False
    try:
        from analysis.publication_policy import publication_decision
        decision = publication_decision(candidate, stage="alert")
        if not decision.allowed:
            return False
        reserve_public_code(candidate)
        candidate.status = "EDUCATIONAL"
        candidate.metadata["publish_score"] = int(candidate.score or 0)
        candidate.metadata["score10_window_released_at"] = \
            datetime.now(timezone.utc).isoformat(timespec="seconds")
        # Keep score10_window_hold until Confirmed succeeds: READY at 10 must
        # not permit a later score-9 confirmation to leak after noon.
        return True
    except Exception as exc:
        print(f"SCORE10_HOLD_RELEASE_ERROR | "
              f"{getattr(candidate, 'signal_id', '?')} | {exc}")
        return False


def monitor_candidates(candidates=None, *, shared_frames=None) -> Dict[str, int]:
    """Approaching → closed-candle confirmation → confirmed persistence.

    ``candidates``/``shared_frames`` let the production loop expand the durable
    book in bounded batches. Calls without arguments retain the historical API
    used by tests, commands and one-shot maintenance.
    """
    candidates = (get_active_candidates() if candidates is None
                  else list(candidates or []))
    # Supabase egress/transaction guard (2026-10-22): this loop runs every 10s.
    # It used to rewrite every ~30 KB candidate and its lock even when not one
    # byte changed: measured totals were 3,226,798 candidate UPDATEs and
    # 5,396,448 lock UPDATEs.  Capture the durable state before evaluation and
    # write only a real transition. Confirmation cadence remains exactly 10s.
    _persisted_payload = {
        str(candidate.signal_id): _candidate_persist_fingerprint(candidate)
        for candidate in candidates
    }
    _persisted_lock = {
        str(candidate.signal_id): _candidate_lock_fingerprint(candidate)
        for candidate in candidates
    }
    stats = {"active": len(candidates), "approaching": 0, "confirmed": 0, "cancelled": 0}
    if not candidates:
        return stats

    # Settle expiry BEFORE any ticker/candle fetch.  The old candidate-store
    # query filtered ``expires_at<=now`` rows out, so this branch below was
    # unreachable: DB rows vanished later while their Telegram warnings lived
    # forever.  No market price is required to know a deadline has passed.
    monitorable = []
    for candidate in candidates:
        _md_pub = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        _eligible, _eligibility_reason = universe_market_eligibility(
            getattr(candidate, "symbol", ""),
            getattr(candidate, "market", {}) or {})
        if not _eligible:
            # No further candle fetch, TOHOM, READY or Telegram side effect is
            # legal for an invalid underlying. Persist a terminal audit reason
            # and release every staged/portfolio ownership record.
            candidate.status = "CANCELLED"
            _md_pub["runtime_retired_reason"] = "UNIVERSE_ELIGIBILITY_REJECTED"
            _md_pub["universe_eligibility_reason"] = _eligibility_reason
            _md_pub["runtime_retired_at"] = \
                datetime.now(timezone.utc).isoformat(timespec="seconds")
            candidate.metadata = _md_pub
            _persist_candidate_transition(candidate, _persisted_payload)
            try:
                cancel_staged_confirmation(candidate.signal_id)
                release_symbol_lock(candidate.symbol, candidate.signal_id)
            except Exception as exc:
                print(f"UNIVERSE_RETIRE_RELEASE_ERROR | "
                      f"{getattr(candidate, 'signal_id', '?')} | {exc}")
            stats["universe_retired"] = int(stats.get("universe_retired", 0)) + 1
            print(f"RUNTIME_UNIVERSE_RETIRE | "
                  f"{getattr(candidate, 'signal_id', '?')} | "
                  f"{getattr(candidate, 'symbol', '?')} | {_eligibility_reason}")
            continue
        _doctrine_ok, _doctrine_reason = \
            candidate_pattern_doctrine_eligibility(candidate)
        if not _doctrine_ok:
            candidate.status = "CANCELLED"
            _md_pub["runtime_retired_reason"] = "PATTERN_DOCTRINE_REJECTED"
            _md_pub["pattern_doctrine_reason"] = _doctrine_reason
            _md_pub["runtime_retired_at"] = \
                datetime.now(timezone.utc).isoformat(timespec="seconds")
            candidate.metadata = _md_pub
            _persist_candidate_transition(candidate, _persisted_payload)
            if _candidate_has_public_chain(candidate):
                try:
                    purge_candidate_alert_posts(candidate)
                    purge_pro_watch_post(candidate)
                except Exception as exc:
                    print(f"DOCTRINE_RETIRE_PURGE_ERROR | "
                          f"{getattr(candidate, 'signal_id', '?')} | {exc}")
            try:
                cancel_staged_confirmation(candidate.signal_id)
                release_symbol_lock(candidate.symbol, candidate.signal_id)
            except Exception as exc:
                print(f"DOCTRINE_RETIRE_RELEASE_ERROR | "
                      f"{getattr(candidate, 'signal_id', '?')} | {exc}")
            stats["doctrine_retired"] = int(stats.get("doctrine_retired", 0)) + 1
            print(f"RUNTIME_DOCTRINE_RETIRE | "
                  f"{getattr(candidate, 'signal_id', '?')} | "
                  f"{getattr(candidate, 'symbol', '?')} | {_doctrine_reason}")
            continue
        # A terminal Telegram outcome is immutable operator evidence. Retire the
        # runtime row before any price/candle work while preserving its payload
        # for manual reconciliation and audit.
        if _md_pub.get("publication_terminal"):
            if _retire_terminal_publication(candidate, _persisted_payload):
                stats["publish_terminal_retired"] = int(
                    stats.get("publish_terminal_retired", 0)) + 1
            stats["publish_terminal"] = int(stats.get("publish_terminal", 0)) + 1
            continue
        _expiry_repaired = _backfill_quality_hold_expiry(candidate)
        _awaiting_owner = bool(
            _md_pub.get("technical_confirmation_complete")
            and not _md_pub.get("confirmation_sent"))
        # A technically confirmed setup is an unresolved publication
        # transaction, not an expirable pre-entry watch.  HYPE was stranded
        # because status=CONFIRMED fell out of the active query and then expiry
        # could retire it before any owner receipt existed.
        if _awaiting_owner or not is_expired(candidate):
            if _expiry_repaired:
                _persist_candidate_transition(candidate, _persisted_payload)
            monitorable.append(candidate)
            continue
        _had_public_chain = _candidate_has_public_chain(candidate)
        candidate.status = "EXPIRED"
        candidate.metadata["runtime_retired_reason"] = "CANDIDATE_EXPIRED"
        candidate.metadata["runtime_retired_at"] = \
            datetime.now(timezone.utc).isoformat(timespec="seconds")
        _persist_candidate_transition(candidate, _persisted_payload)
        try:
            cancel_staged_confirmation(candidate.signal_id)
            release_symbol_lock(candidate.symbol, candidate.signal_id)
        except Exception as exc:
            print(f"Could not release staged symbol {candidate.signal_id}: {exc}")
        # Private QUALITY_HOLD rows never had Telegram artifacts; retiring one
        # must not manufacture a cancellation package.
        if _had_public_chain:
            send_candidate_cancelled(
                candidate, "زمان اعتبار Setup به پایان رسید و تأیید ورود تشکیل نشد.")
            try:
                from bot.messages_v7 import send_verdict_reply
                send_verdict_reply(candidate, None,
                                   "مهلت ستاپ تمام شد؛ کندل تأییدکننده شکل نگرفت.")
            except Exception:
                pass
        stats["cancelled"] += 1
    candidates = monitorable
    if not candidates:
        return stats

    # A technically completed package owns immutable confirmation evidence.
    # While its publication backoff is not due it needs neither candles nor a
    # Telegram attempt; excluding it here is the key cost/log-storm guard.
    due_candidates = []
    for candidate in candidates:
        md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        waiting = bool(md.get("technical_confirmation_complete")
                       and not md.get("confirmation_sent"))
        if waiting and md.get("publication_terminal"):
            stats["publish_terminal"] = int(stats.get("publish_terminal", 0)) + 1
            continue
        if waiting and not _publication_retry_due(candidate):
            stats["publish_backoff"] = int(stats.get("publish_backoff", 0)) + 1
            continue
        due_candidates.append(candidate)
    candidates = due_candidates
    if not candidates:
        return stats

    frames = (_candidate_market_frames(candidates)
              if shared_frames is None
              else _candidate_market_frames(candidates, shared_frames))
    prices = _live_price_map()
    # ── Viva 09-21/22: every cycle, a confirmed plan is re-frozen/re-applied so
    # no absorb, update or restart can slide its entry/stop/ladder.
    try:
        from analysis.quality_engine import enforce_confirmed_snapshot as _enforce_snap
        for _c in candidates:
            _enforce_snap(_c)
    except Exception as _snap_exc:
        print(f"snapshot enforcement skipped: {_snap_exc}")
    for candidate in candidates:
        key = (candidate.symbol, candidate.metadata.get("confirm_tf") or candidate.trigger_timeframe)
        market_data = frames.get(key)
        if market_data is None:
            # Viva 09-19/20: a missing finer confirm frame must NEVER stall
            # the candidate (the 09-17→09-19 Ourbit 3m gap did exactly that).
            from analysis.setups_v7 import confirm_late_tf as _fb_late
            for _fb in (candidate.trigger_timeframe, _fb_late(candidate.trigger_timeframe)):
                if _fb:
                    market_data = frames.get((candidate.symbol, _fb))
                    if market_data:
                        candidate.metadata["confirm_tf_fallback"] = _fb
                        break
        publication_in_progress = bool(
            candidate.metadata.get("technical_confirmation_complete")
            and not candidate.metadata.get("confirmation_sent")
        )
        # Once one Confirmed component is public, finish the exact same
        # confirmation even if market data is temporarily unavailable.
        live, closed, current_price = market_data if market_data else (None, None, None)
        if (current_price is None or current_price <= 0) and prices:
            # ── round 13: outside a candle window the chain is still ALIVE and
            # still guarded — the venue ticker answers for its price. Only the
            # closed-candle CONFIRMATION waits for the frame (by law it must be a
            # closed candle); everything else runs every cycle for every TF.
            current_price = prices.get(str(candidate.symbol or "").upper())
        have_frames = market_data is not None
        if current_price is None and not publication_in_progress:
            continue
        # ── r51 CONFIRM-TIMING LAW (Viva 09-27, «بلافاصله بعد از شکست تایید
        # بدن — یا اولین کلوز بعد از شکست»): DASH T242271 swept 63→74 while
        # its chain sat silent for 1670 minutes — the duty-cycle fetch window
        # simply had no frame to judge. A structural chain whose LIVE price
        # is beyond its break edge is a break IN PROGRESS: the confirm frame
        # is fetched NOW (throttled to one forced fetch / 10 min / chain) —
        # the cost window never gates a real break.
        if (not have_frames and not publication_in_progress
                and candidate.setup_code in _STRUCTURAL_QUALITY_LANES
                and current_price):
            try:
                _md51 = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                _now51 = time.time()
                if _now51 - float(_md51.get("break_bypass_at") or 0) > 600:
                    _edge51 = _structural_break_edge(candidate)
                    _px51 = float(current_price)
                    _atr51 = float(_md51.get("atr") or 0) or abs(_px51) * 0.01
                    if _edge51 > 0 and _atr51 > 0:
                        _beyond51 = (_px51 > _edge51 + 0.05 * _atr51
                                     if candidate.direction == "LONG"
                                     else _px51 < _edge51 - 0.05 * _atr51)
                        if _beyond51:
                            _tf51 = str(_md51.get("confirm_tf")
                                        or candidate.trigger_timeframe or "15m")
                            _live51 = get_klines(candidate.symbol, _tf51, 140,
                                                 closed_only=False, use_cache=False)
                            if _live51 is not None and len(_live51) >= 20:
                                market_data = (_live51, _live51.iloc[:-1].reset_index(drop=True),
                                               float(_live51["close"].iloc[-1]))
                                live, closed, current_price = market_data
                                have_frames = True
                                _md51["break_bypass_at"] = _now51
                                candidate.metadata = _md51
                                stats["break_bypass"] = stats.get("break_bypass", 0) + 1
            except Exception as _bp51_exc:
                print(f"r51 break-bypass {candidate.symbol}: {_bp51_exc}")
        try:
            # 2026-10-27 terminal TECHCLASSIC identity law.  Run before Stage
            # A/B, ordinary confirmation, TOHOM, and — critically — before the
            # publication-retry shortcut below.  A stored BREAK_SIDE_MISMATCH
            # must never become CONFIRMED merely because a later loop sees
            # ``technical_confirmation_complete`` (ADA T608483 did exactly
            # that).  We preserve the row/evidence and invalidate the chain;
            # nothing is deleted or silently rewritten.
            if str(candidate.setup_code or "").upper() == "TECHCLASSIC":
                from analysis.techclassic import tc_apply_terminal_geometry_veto as _tc_geom_veto
                _tc_geom_ok, _tc_geom_code, _tc_geom_reason = _tc_geom_veto(candidate)
                if not _tc_geom_ok:
                    _persist_candidate_transition(candidate, _persisted_payload)
                    try:
                        cancel_staged_confirmation(candidate.signal_id)
                    except Exception:
                        pass
                    stats["geometry_terminal_veto"] = int(
                        stats.get("geometry_terminal_veto", 0)) + 1
                    print(f"⛔ TC_GEOMETRY_TERMINAL {candidate.signal_id} | "
                          f"{_tc_geom_code} | {_tc_geom_reason}")
                    continue

            if candidate.setup_code == "PINVAL":
                # PINVAL now uses the same lower-timeframe confirmation engine
                # as every executable setup. Its native timeframe only limits
                # how long the alert may wait; it never counts LTF bars here.
                md_pin = candidate.metadata or {}
                pin_tf = str(md_pin.get("pin_tf") or candidate.trigger_timeframe)
                pin_frame = frames.get((candidate.symbol, pin_tf))
                # No arbitrary 3/4-candle verdict timeout: a meaningful new
                # alert supersedes this one; only real invalidation/expiry ends it.
            if not publication_in_progress and is_invalidated(candidate, current_price):
                candidate.status = "CANCELLED"
                _persist_candidate_transition(candidate, _persisted_payload)
                try:
                    cancel_staged_confirmation(candidate.signal_id)
                except Exception as exc:
                    print(f"Could not release staged symbol {candidate.signal_id}: {exc}")
                send_candidate_cancelled(
                    candidate,
                    f"قیمت پیش از تأیید از سطح ابطال {candidate.sl} عبور کرد.",
                )
                try:
                    from bot.messages_v7 import send_verdict_reply
                    send_verdict_reply(candidate, False, f"قیمت از سطح ابطال {candidate.sl:g} گذشت؛ سناریو باطل شد.")
                except Exception:
                    pass
                stats["cancelled"] += 1
                continue

            if SETTINGS.skip_dead_gate_candidates and not candidate.execution_ready:
                # Legacy dead-on-arrival candidate from before the gate fix:
                # cannot ever confirm; expiry/invalidation above will close it.
                continue

            # ── r60.4 THE update law (Viva 09-30, verbatim): «آپدیت فقط برای
            # هشدار نهایی و آماده‌سازی بیاد» — the old live-break chatter
            # (an update + LIVE CHART per bar while price hovered at the edge:
            # his 23:46 initial + 3 «هنوز در همان ناحیه» repeats, ~1000 msgs /
            # 2 h, plus Railway render cost) is DEMOTED to metadata: the note
            # is still computed and stored as evidence, it just never posts.
            # Updates that still send: approaching (final-watch), stale/analysis
            # note, material zone move, confirmation, verdicts.
            if not candidate.metadata.get("technical_confirmation_complete"):
                try:
                    _pat_frames = frames.get((candidate.symbol, str(candidate.trigger_timeframe or "")))
                    _live_note, _lb_key = _live_break_watch(candidate, (_pat_frames or (None, None, None))[0])
                    if _live_note:
                        _md = candidate.metadata or {}
                        if _md.get("live_break_bar") != _lb_key:
                            stats["live_break"] = stats.get("live_break", 0) + 1
                            _md["live_break_bar"] = _lb_key
                            _md["live_break_note"] = str(_live_note)[:220]
                            candidate.metadata = _md
                            try:   # r60.4: ONE metadata write per new bar (Railway diet)
                                _persist_candidate_transition(candidate, _persisted_payload)
                            except Exception:
                                pass
                except Exception as _lb_exc:
                    print(f"live-break watch {candidate.symbol}: {_lb_exc}")

            if not candidate.metadata.get("technical_confirmation_complete"):
                _heal_zone_stop(candidate, current_price)
                _st73, _datr73, _dpct73 = approach_stage(candidate, current_price)
                _public_stage_allowed = _release_private_score10_hold(candidate)
                if (_public_stage_allowed and _st73 == "A"
                        and not candidate.metadata.get("stage_a_sent")):
                    if stage_a_enabled(candidate):
                        if send_stage_a_watch(
                                candidate, current_price, _datr73, _dpct73):
                            candidate.metadata["stage_a_sent"] = True
                            candidate.approaching_sent = True
                            candidate.status = "APPROACHING"
                            stats["watch_a"] = stats.get("watch_a", 0) + 1
                    elif not candidate.metadata.get("stage_a_internal_seen"):
                        # Active compact policy retains only an internal
                        # diagnostic transition.  No pre-confirmation stage
                        # allocates a frame or contacts Telegram.
                        candidate.metadata["stage_a_internal_seen"] = True
                        candidate.metadata["stage_a_internal_price"] = float(
                            current_price or 0)
                        stats["watch_a_internal"] = \
                            stats.get("watch_a_internal", 0) + 1

            # ── 10-12 STALE-BAR PACK (F3): the F3 live-vs-entry veto judges
            # FRESH confirms only — a retry re-publishes the ORIGINAL candle's
            # entry by design («do not move Entry»), so live-drift must not
            # veto it (the pinned retry contract: test_v7 …never_arms…).
            _retry_pub_1012 = False
            if (
                candidate.metadata.get("technical_confirmation_complete")
                and not candidate.metadata.get("confirmation_sent")
            ):
                # Retry publication of the original confirmed setup. Do not move
                # Entry/confirmed_at to a later candle or inflate its score.
                candidate.status = "CONFIRMED"
                confirmed, reason = True, "تلاش مجدد برای تکمیل انتشار"
                _retry_pub_1012 = True
            elif not have_frames:
                # window closed: no closed candle to judge — never a NO_DATA
                # reject (it used to stamp the chain's last_reject_code and hide
                # the real reason from the log/UI)
                confirmed, reason = False, "پنجرهٔ کندلِ تأیید باز نیست؛ بررسی در کلوزِ بعدی"
                # R62-ARENA (audit TH2): the smart engine is NOT tied to the
                # confirm TF's fetch window — it has its own (finer) clock.
                confirmed, candidate, reason = _r62_tohom_attempt(
                    candidate, current_price, stats, confirmed, reason)
            else:
                _pat_frame = None
                try:
                    _cf = str(candidate.metadata.get("confirm_tf") or "")
                    _trg = str(candidate.trigger_timeframe or "")
                    if _cf and _cf != _trg:
                        # Viva 2026-09-13: a pattern-timeframe close breaking the
                        # line/wedge/triangle side confirms too — hand that frame
                        # to the evaluator instead of watching only the confirm TF.
                        _pat_frame = (frames.get((candidate.symbol, _trg)) or (None, None, None))[1]
                except Exception:
                    _pat_frame = None
                _key_tf = str(candidate.metadata.get("confirm_tf_fallback") or key[1] or "")
                confirmed, candidate, reason = evaluate_confirmation(
                    candidate, closed, htf_closed_df=_pat_frame,
                    frame_tf_minutes=float(_TF_MINUTES_LIVE.get(_key_tf, 0) or 0))
                if not confirmed:
                    # Viva 09-17 late bound: the scan/structure candle confirms
                    # when the finer monitor TF never printed the valid close
                    from analysis.setups_v7 import confirm_late_tf as _ltf
                    _lt = _ltf(candidate.trigger_timeframe)
                    _lf = frames.get((candidate.symbol, _lt)) if _lt else None
                    if _lf and _lt != key[1]:
                        confirmed, candidate, reason = evaluate_confirmation(
                            candidate, _lf[1], htf_closed_df=_pat_frame,
                            frame_tf_minutes=float(_TF_MINUTES_LIVE.get(str(_lt), 0) or 0))
                if not confirmed:
                    # ── r47 TOHOM (Viva 09-27, «انجین هوشمند ورود قبل از کلوز
                    # تایم تریگر»): sub-TF directional closes with rising volume
                    # and a confirming pattern beyond the same break edge may
                    # confirm NOW. R62: re-evaluated on every new sub-candle
                    # (no one-shot), one step below the confirm TF, fresh data.
                    # (evaluate_tohom_confirmation lives in _r62_tohom_attempt)
                    try:
                        confirmed, candidate, reason = _r62_tohom_attempt(
                            candidate, current_price, stats, confirmed, reason)
                    except Exception as exc:
                        print(f"TOHOM check skipped {candidate.signal_id}: {exc}")

            # R99i per-setup own-engine consult (generalizes R99g):
            # every chain whose setup owns a discipline home gets its own
            # entry law consulted. Setup-gated, fail-open, kill-switches:
            # <SETUP>_OWN_ENGINE_ENABLED=0 bypasses that setup, no deploy.
            try:
                _code99 = str(getattr(candidate, 'setup_code', '') or '').upper()
                _r99i_table = {
                    'TECHCLASSIC': ('analysis.techclassic', 'tc_entry_check',
                                    'TC_OWN_ENGINE_ENABLED'),
                    'PINVAL': ('analysis.pinval', 'pinval_entry_check',
                               'PINVAL_OWN_ENGINE_ENABLED'),
                    'ALBROX': ('analysis.albrox', 'albrox_entry_check',
                               'ALBROX_OWN_ENGINE_ENABLED'),
                    'TLBREAK': ('analysis.tlbreak', 'tlbreak_entry_check',
                                'TLBREAK_OWN_ENGINE_ENABLED'),
                }
                _r99i = _r99i_table.get(_code99)
                if (_r99i and not _retry_pub_1012
                        and str(os.getenv(_r99i[2], '1') or '1').strip() != '0'):
                    import importlib as _il99
                    _fn99 = getattr(_il99.import_module(_r99i[0]), _r99i[1])
                    try:
                        from analysis.confirm_r62 import break_established as _brk99
                        _broke99 = bool(_brk99(candidate.metadata or {}))
                    except Exception:
                        _broke99 = False
                    _broke99 = _broke99 or bool(confirmed)
                    _via_tohom99 = bool(confirmed) and not have_frames
                    _md99 = candidate.metadata or {}
                    _fg99 = [str(_k) for _k in _md99 if 'veto' in str(_k).lower()]
                    _lrc99 = str(_md99.get('last_reject_code') or '')
                    if 'VETO' in _lrc99:
                        _fg99.append(_lrc99)
                    # TECHCLASSIC/TLBREAK judge chase against the FIRST break
                    # close, not the plan's post-confirm rebase (which otherwise
                    # made a delayed signal appear fresh). Other setups retain
                    # their existing entry lookup.
                    if _code99 in {'TECHCLASSIC', 'TLBREAK'}:
                        _ent99 = (_md99.get('fast_break_close')
                                  or getattr(candidate, 'planned_entry', None)
                                  or _md99.get('entry')
                                  or _md99.get('activation_price'))
                    else:
                        _ent99 = (_md99.get('entry') or getattr(candidate, 'entry', None)
                                  or _md99.get('activation_price'))
                    _kw99 = dict(broke=_broke99,
                                 closed_after_break=bool(confirmed and have_frames),
                                 tohom_fired=_via_tohom99, foreign_gates=_fg99,
                                 direction=str(getattr(candidate, 'direction', 'LONG')
                                               or 'LONG'),
                                 live=current_price, entry=_ent99,
                                 tp1=(_md99.get('tp1') or getattr(candidate, 'tp1', None)))
                    if _code99 in {'TECHCLASSIC', 'TLBREAK'}:
                        _kw99['break_age_bars'] = _md99.get('fast_break_age_bars')
                        _kw99['candidate'] = candidate
                    if _code99 == 'PINWALL':
                        _kw99['carried_by'] = (_md99.get('pinwall_carried_by')
                                               or _md99.get('carried_by'))
                        _kw99['with_trend'] = bool(_md99.get('pinwall_with_trend', False))
                    elif _code99 == 'PINVAL':
                        _kw99['polarity_ok'] = bool(_md99.get('pinval_polarity_ok', True))
                    elif _code99 == 'TLBREAK':
                        _kw99['side'] = _md99.get('tlbreak_side')
                    _tc99r = _fn99(**_kw99)
                    _pfx99 = _code99.lower() + '_own_'
                    for _a99 in (_tc99r.get('alarms') or []):
                        print(_a99)
                        stats['own_alarm'] = stats.get('own_alarm', 0) + 1
                        stats[_pfx99 + 'alarm'] = stats.get(_pfx99 + 'alarm', 0) + 1
                    if _tc99r.get('decision') == 'CONFIRM':
                        stats['own_confirm'] = stats.get('own_confirm', 0) + 1
                        stats[_pfx99 + 'confirm'] = stats.get(_pfx99 + 'confirm', 0) + 1
                    else:
                        stats['own_defer'] = stats.get('own_defer', 0) + 1
                        stats[_pfx99 + 'defer'] = stats.get(_pfx99 + 'defer', 0) + 1
                        confirmed = False
                        reason = (_code99 + ' own engine: '
                                  + '; '.join(_tc99r.get('reasons') or ['wait']))
            except Exception as _tc99e:
                print(f'own-engine consult skipped: {_tc99e}')
            if confirmed:
                # The private TECHCLASSIC 15m lane has exactly one promotion
                # boundary: its FIRST valid confirmation must already carry the
                # post-confirmation GOLDEN grade.  An ordinary confirmation is
                # terminal and silent; it may not wait for a later candle to
                # relabel the same 15m scenario as GOLDEN.
                try:
                    from analysis.setup_timeframes import techclassic_private_15m_hold
                    _tc15_private_confirm = techclassic_private_15m_hold(candidate)
                except Exception as _tc15_private_check_exc:
                    _tc15_private_confirm = bool(
                        (candidate.metadata or {}).get("techclassic_private_lane"))
                    candidate.metadata["techclassic_private_policy_error"] = \
                        str(_tc15_private_check_exc)[:240]
                if _tc15_private_confirm:
                    _tc15_tier = str(
                        (candidate.metadata or {}).get("signal_tier") or "").upper()
                    if _tc15_tier != "GOLDEN":
                        candidate.status = "CANCELLED"
                        candidate.metadata["techclassic_private_terminal_reason"] = \
                            "FIRST_VALID_CONFIRMATION_NOT_GOLDEN"
                        candidate.metadata["techclassic_private_terminal_at"] = \
                            datetime.now(timezone.utc).isoformat(timespec="seconds")
                        candidate.metadata["confirmation_consumed"] = True
                        _persist_candidate_transition(candidate, _persisted_payload)
                        try:
                            cancel_staged_confirmation(candidate.signal_id)
                        except Exception:
                            pass
                        stats["techclassic_15m_non_golden_suppressed"] = int(
                            stats.get("techclassic_15m_non_golden_suppressed", 0)) + 1
                        print(f"TECHCLASSIC_15M_PRIVATE_SUPPRESS | "
                              f"{candidate.symbol} | tier={_tc15_tier or 'NONE'} | "
                              f"{candidate.signal_id}")
                        continue
                    candidate.metadata["techclassic_private_golden_release_pending"] = True
                    candidate.metadata.setdefault(
                        "techclassic_private_golden_confirmed_at",
                        str(getattr(candidate, "confirmed_at", "") or
                            datetime.now(timezone.utc).isoformat(timespec="seconds")))

                # Permanent score-9 law. Apply it BEFORE freezing/staging so a
                # sub-floor row remains internal and cannot consume portfolio
                # capacity; there is no stricter clock window for score 9.
                _score10_policy_error = ""
                try:
                    from analysis.publication_policy import publication_decision
                    _score10_confirm = publication_decision(
                        candidate, stage="confirmation")
                except Exception as _score10_policy_exc:
                    _score10_policy_error = str(_score10_policy_exc)
                    print(f"SCORE10_CONFIRM_POLICY_ERROR | "
                          f"{candidate.signal_id} | {_score10_policy_error}")
                    _score10_confirm = None
                if _score10_confirm is None:
                    # The score law is a public-side-effect boundary. A policy
                    # failure retries internally; it never fails open to Telegram.
                    candidate.metadata["score10_policy_error"] = \
                        _score10_policy_error[:300]
                    _r62_reset_stale(candidate)
                    candidate.status = ("APPROACHING" if _candidate_has_public_chain(candidate)
                                        else "QUALITY_HOLD")
                    _persist_candidate_transition(candidate, _persisted_payload)
                    stats["score10_policy_error"] = int(
                        stats.get("score10_policy_error", 0)) + 1
                    continue
                if not _score10_confirm.allowed:
                    _md_hold = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                    if _score10_confirm.minimum >= 10:
                        _md_hold["score10_window_hold"] = True
                        _md_hold["score10_window_tz"] = "Asia/Tehran"
                        _md_hold.setdefault(
                            "score10_window_hold_started_at",
                            datetime.now(timezone.utc).isoformat(timespec="seconds"))
                    _md_hold["score10_confirmation_hold_reason"] = \
                        _score10_confirm.reason
                    _md_hold["score10_confirmation_hold_score"] = \
                        _score10_confirm.score
                    _held_snap = _md_hold.get("confirmed_snapshot")
                    if isinstance(_held_snap, dict) and _held_snap.get("confirmed_at"):
                        _md_hold["score10_disarmed_confirmed_at"] = \
                            str(_held_snap.get("confirmed_at"))
                        _held_snap["confirmed_at"] = ""
                    candidate.metadata = _md_hold
                    if candidate.metadata.get("persistence_staged"):
                        try:
                            hold_staged_confirmation(
                                candidate.signal_id, _score10_confirm.reason)
                        except Exception as _hold_stage_exc:
                            print(f"SCORE10_STAGE_HOLD_ERROR | "
                                  f"{candidate.signal_id} | {_hold_stage_exc}")
                    _r62_reset_stale(candidate)
                    candidate.status = ("APPROACHING" if _candidate_has_public_chain(candidate)
                                        else "QUALITY_HOLD")
                    stats["score10_confirmation_hold"] = int(
                        stats.get("score10_confirmation_hold", 0)) + 1
                    _persist_candidate_transition(candidate, _persisted_payload)
                    print(f"SCORE10_CONFIRMATION_HOLD | {candidate.setup_code} | "
                          f"{candidate.symbol} | score={_score10_confirm.score} | "
                          f"{candidate.signal_id}")
                    continue
                # ── Viva 09-21/22: the confirmation moment FROZENS the plan
                # (entry/stop/ladder/lines) so no later update or absorb can
                # slide the tool he photographed as «کش اومده».
                try:
                    _existing_snap = (candidate.metadata or {}).get("confirmed_snapshot")
                    if isinstance(_existing_snap, dict) and candidate.confirmed_at:
                        # READY/held plans keep their levels, but the successful
                        # fresh score-10 close owns the confirmation clock.
                        _existing_snap["confirmed_at"] = str(candidate.confirmed_at)
                    from analysis.quality_engine import freeze_confirmed_snapshot
                    freeze_confirmed_snapshot(candidate, new_position_tool=True)
                except Exception as _snap_exc:
                    print(f"snapshot freeze skipped: {_snap_exc}")
                try:
                    # A publication retry owns the original confirmation close;
                    # rewriting activation_price from every 10-second ticker was
                    # both semantically wrong and a full-payload Supabase write.
                    if current_price and not _retry_pub_1012:
                        candidate.metadata["activation_price"] = float(current_price)
                except Exception:
                    pass

                # Confirmation timing is a publication boundary, not a shortcut
                # around technical evidence.  The closed-candle evaluator has
                # already completed above; now wait until live price is inside
                # the established near band on the PRE-entry side.  If Entry was
                # crossed first, consume/disarm and close the watch rather than
                # emitting a late chart from an already-missed Entry.
                try:
                    from analysis.publication_policy import \
                        confirmation_timing_decision
                    _timing = confirmation_timing_decision(
                        candidate, current_price)
                except Exception as _timing_exc:
                    _timing = None
                    candidate.metadata["confirmation_timing_error"] = \
                        str(_timing_exc)[:240]
                if _timing is None or not _timing.allowed:
                    _timing_reason = (_timing.reason if _timing is not None
                                      else "TIMING_POLICY_ERROR")
                    candidate.metadata["confirmation_timing_hold_reason"] = \
                        _timing_reason
                    if _timing is not None:
                        candidate.metadata["confirmation_timing_live"] = \
                            _timing.live
                        candidate.metadata["confirmation_timing_entry"] = \
                            _timing.entry
                        candidate.metadata["confirmation_timing_gap_pct"] = \
                            _timing.gap_pct
                        candidate.metadata["confirmation_timing_gap_atr"] = \
                            _timing.gap_atr
                    if _timing_reason == "ENTRY_ALREADY_CROSSED":
                        candidate.metadata["confirmation_consumed"] = True
                        candidate.metadata["confirmation_timing_missed_at"] = \
                            datetime.now(timezone.utc).isoformat(timespec="seconds")
                        _r62_reset_stale(candidate)
                        candidate.status = "CANCELLED"
                        candidate.metadata["cancel_reason"] = \
                            "ENTRY_CROSSED_BEFORE_CONFIRMATION_PUBLICATION"
                        _persist_candidate_transition(candidate, _persisted_payload)
                        try:
                            cancel_staged_confirmation(candidate.signal_id)
                        except Exception:
                            pass
                        send_candidate_cancelled(
                            candidate,
                            "قیمت پیش از انتشار از Entry عبور کرد؛ تأییدِ دیرهنگام صادر نشد.")
                        stats["confirmation_timing_missed"] = int(
                            stats.get("confirmation_timing_missed", 0)) + 1
                        stats["cancelled"] = int(stats.get("cancelled", 0)) + 1
                        continue
                    candidate.status = "APPROACHING"
                    stats["confirmation_timing_hold"] = int(
                        stats.get("confirmation_timing_hold", 0)) + 1
                    _persist_candidate_transition(candidate, _persisted_payload)
                    continue
                candidate.metadata.pop("confirmation_timing_hold_reason", None)
                candidate.metadata["confirmation_timing_release"] = {
                    "entry": _timing.entry, "live": _timing.live,
                    "gap_pct": _timing.gap_pct, "gap_atr": _timing.gap_atr,
                    "direction": _timing.direction,
                }
            if (not confirmed and have_frames
                    and str(candidate.metadata.get("last_reject_code") or "") == "BREAK_RECLAIMED"
                    and not candidate.metadata.get("technical_confirmation_complete")):
                # ── R62-ARENA (audit C8 / r61.2 law «ری‌کلیم = مرگِ شکست»): a
                # break the market took back is a FAILED break — the chain is
                # closed with the standard cancel message instead of sitting
                # on a non-terminal reject forever.
                candidate.status = "CANCELLED"
                candidate.metadata["cancel_reason"] = "BREAK_RECLAIMED"
                _persist_candidate_transition(candidate, _persisted_payload)
                try:
                    cancel_staged_confirmation(candidate.signal_id)
                except Exception:
                    pass
                send_candidate_cancelled(
                    candidate,
                    "شکستِ مبنا پس از هشدار پس گرفته شد (کلوز به سمتِ پیش از شکست برگشت)؛ "
                    "شکستِ نامعتبر تأیید نمی‌گیرد و سناریو باطل شد.")
                try:
                    from bot.messages_v7 import send_verdict_reply
                    send_verdict_reply(candidate, False, "شکست پس گرفته شد؛ سناریو باطل شد.")
                except Exception:
                    pass
                stats["cancelled"] = int(stats.get("cancelled", 0)) + 1
                continue
            if not confirmed:
                # ── premise-dead closure (his 09-21 VVV report). Checked before
                # every heartbeat/update so a runaway market can never keep a
                # chain alive for days.
                if not candidate.metadata.get("technical_confirmation_complete") \
                        and _scenario_out_of_reach(candidate, current_price):
                    _zb33 = float(candidate.entry_zone_bottom)
                    _zt33 = float(candidate.entry_zone_top)
                    _edge33 = _zt33 if float(current_price) > _zt33 else _zb33
                    _zone_mid = (_zb33 + _zt33) / 2.0
                    _atr_md = float((candidate.metadata or {}).get("atr") or 0) or 0.0
                    _far = abs(float(current_price) - _edge33) / _atr_md if _atr_md else 0.0
                    candidate.status = "CANCELLED"
                    candidate.metadata["cancel_reason"] = "OUT_OF_REACH"
                    _persist_candidate_transition(candidate, _persisted_payload)
                    _tombstone_write(candidate)
                    try:
                        cancel_staged_confirmation(candidate.signal_id)
                    except Exception:
                        pass
                    send_candidate_cancelled(
                        candidate,
                        f"قیمت {_far:.2f} ATR از ناحیهٔ ورود دور شد و کندلِ تأییدِ معتبر "
                        f"شکل نگرفت؛ سناریو از دست رفت و از پیگیری خارج می‌شود "
                        f"(قیمت {float(current_price):g} در برابر ناحیه {_zone_mid:.6g}).",
                    )
                    try:
                        from bot.messages_v7 import send_verdict_reply
                        send_verdict_reply(candidate, False,
                                           "ناحیه از دست رفت؛ به‌جای انتظار بی‌پایان، سناریو بسته شد.")
                    except Exception:
                        pass
                    stats["cancelled"] = int(stats.get("cancelled", 0)) + 1
                    print(f"⛔ OUT_OF_REACH {candidate.symbol} {candidate.setup_code}: "
                          f"{_far:.2f} ATR from the zone — chain closed")
                    continue
                code = str(candidate.metadata.get("last_reject_code") or "UNKNOWN")
                stats["rejects"] = stats.get("rejects", {})
                stats["rejects"][code] = int(stats["rejects"].get(code, 0)) + 1
                # ── r51 UPDATE-EVENT LAW (Viva 09-27, «فقط زمانی آپدیت بیاد که
                # ورود تایید بشه یا ابطال بشه یا هشدار نهایی و آمادگی ورود
                # باشه»): the old per-pattern-candle heartbeat («زنجیره زنده و
                # زیر نظر است» — DASH T242271's only sign of life in 1670
                # minutes) carried ZERO information and is retired. Updates
                # now speak ONLY on confirmation, invalidation/cancellation,
                # or final readiness (the ⚡ live-break note above).
            if confirmed:
                # Viva 2026-09-11: five identical SOL confirmations on the same
                # trigger were USELESS. A new confirmed signal must bring NEW
                # points; an (almost) identical re-fire is cancelled silently.
                try:
                    from database.repository_v7 import recent_geometry_duplicate
                    if (not _retry_pub_1012
                            and not candidate.metadata.get("persistence_staged")
                            and recent_geometry_duplicate(
                                candidate.symbol, candidate.direction,
                                candidate.planned_entry or candidate.entry_zone_bottom,
                                candidate.sl, candidate.tp1)):
                        stats["suppressed_geo_dup"] = stats.get("suppressed_geo_dup", 0) + 1
                        # HOT-2 (audit 09-15): `_t()` only exists inside
                        # run_discovery_scan; the NameError here killed the
                        # gate silently and the duplicate got published anyway.
                        candidate.status = "CANCELLED"
                        candidate.metadata["geo_dup_cancelled"] = True
                        candidate.metadata["cancel_note_fa"] = (
                            "نقاط این سیگنال با سیگنالِ تأییدشدهِ ۲۴ ساعتِ اخیرِ همین نماد "
                            "تقریباً یکسان بود؛ تا تشکیلِ ناحیه‌ی جدید (نقاطِ تازه) منتشر نمی‌شود")
                        _persist_candidate_transition(candidate, _persisted_payload)
                        continue
                except RuntimeError as exc:
                    print(f"geometry-dup gate skipped {candidate.signal_id}: {exc}")
                # ── round 13, the same law extended to confirmations: the
                # confirmed entry is born on ONE closed candle — if that candle is
                # older than two candles of the confirm timeframe (restart, missed
                # window, a chain frozen since the fetch-gate era), the entry is
                # NOT tradeable any more. The family still speaks: an analysis note
                # goes out, the ladder stays disarmed, the chain stays alive.
                # ── 10-12 STALE-BAR PACK (F3, VVV·T124937): the data-sanity
                # wire. Entry is the confirm bar's close; the forming bar's
                # close is live. If they already disagree by more than a few
                # percent, SOMETHING is lying (stale frame, broken stamp,
                # venue lag) — disarm exactly like a stale confirm, never
                # ladder a price the market left behind. Railway-tunable.
                try:
                    from analysis.confirm_r62 import live_entry_diverged_pct as _div3
                    _pct3 = _div3(current_price, candidate.planned_entry)
                    _max3 = float(getattr(SETTINGS, "liveclose_max_pct", 3.0) or 3.0)
                except Exception:
                    _pct3, _max3 = None, 3.0
                # ── 10-15 CONFIRM-TIMING LAW (Viva, verbatim: «نه اینکه یک خط
                # بنویسی وقتی اینجوری بود وتو بشه و گیت ببنده ارسال به تلگرام
                # رو»): the divergence between the frozen entry and the live
                # market may NEVER gate the send. It is a CAPTION fact: the
                # confirmation goes out with its real numbers, the distance is
                # printed, and the ladder stays alive. The genuine data-sanity
                # wires (FRAME_STALE, broken stamp) keep their own verdicts.
                if _pct3 is not None and _pct3 > _max3 and not _retry_pub_1012:
                    candidate.metadata["live_entry_drift_pct"] = round(_pct3, 2)
                    candidate.metadata["live_entry_note_fa"] = (
                        f"قیمت زنده در لحظهٔ تأیید {float(current_price):.8g} در برابر ورود "
                        f"{float(candidate.planned_entry):.8g} ({_pct3:.2f}٪ فاصله) — "
                        "فاصله فقط گزارش می‌شود؛ تأیید و نردبان سرجای خودشان می‌مانند.")
                # Publication retries own the already-frozen confirmation
                # evidence; elapsed wall time must not reclassify or erase it.
                _stale_conf = (None if _retry_pub_1012
                               else _confirmation_stale_minutes(candidate, closed))
                if _stale_conf is not None and candidate.metadata.get("stale_stamp_broken"):
                    # F5 fail-closed: the stamp existed but was unreadable —
                    # say exactly that (never print the 1e9 sentinel as minutes).
                    try:
                        send_setup_update(
                            candidate, (frames.get((candidate.symbol, candidate.trigger_timeframe)) or (None, closed, None))[1],
                            note_fa=("⚠️ تأییدِ فنی ثبت شد اما مُهرِ زمانیِ کندلِ تأیید خوانا نبود؛ "
                                     "طبق قانونِ احتیاط، ورود صادر نمی‌شود. این مورد فقط گزارش تحلیلی است و "
                                     "زنجیره زیر نظر می‌ماند تا تأییدِ تازه با مُهرِ سالم شکل بگیرد."),
                            critical=True)
                    except Exception as exc:
                        print(f"broken-stamp note failed {candidate.signal_id}: {exc}")
                    candidate.metadata["stale_note_sent"] = True
                    _r62_reset_stale(candidate)
                    stats["stale_confirmation"] = stats.get("stale_confirmation", 0) + 1
                    _persist_candidate_transition(candidate, _persisted_payload)
                    continue
                if _stale_conf is not None and candidate.metadata.get("stale_note_sent"):
                    # R62-ARENA (audit C5): ONE analysis note per chain — the old
                    # loop re-sent «⏳ …» every cycle because the retry lane kept
                    # re-confirming the same stale bar.
                    _r62_reset_stale(candidate)
                    _persist_candidate_transition(candidate, _persisted_payload)
                    continue
                if _stale_conf is not None:
                    try:
                        send_setup_update(
                            candidate, (frames.get((candidate.symbol, candidate.trigger_timeframe)) or (None, closed, None))[1],
                            note_fa=(f"⏳ تأییدِ فنی روی کندلی ثبت شد که {_stale_conf} دقیقه از آن گذشته است "
                                     f"(بیش از دو کندلِ {candidate.metadata.get('confirm_tf') or candidate.trigger_timeframe}). "
                                     "طبق قانون، ورودِ گذشته‌بازار صادر نمی‌شود؛ این مورد به‌جای سیگنال ورود، فقط گزارش تحلیلی است. "
                                     "زنجیره زیر نظر می‌ماند تا ناحیه یا تأییدِ تازه شکل بگیرد."),
                            critical=True)
                    except Exception as exc:
                        print(f"stale-confirmation note failed {candidate.signal_id}: {exc}")
                    candidate.metadata["stale_confirmation_minutes"] = int(_stale_conf)
                    candidate.metadata["stale_note_sent"] = True
                    _r62_reset_stale(candidate)
                    stats["stale_confirmation"] = stats.get("stale_confirmation", 0) + 1
                    _persist_candidate_transition(candidate, _persisted_payload)
                    continue
                # The executable plan is frozen at this point.  Judge reward
                # from its actual Entry/Stop/TP3 prices—never stale rr scalars.
                # New ladders are built to ≥2.5R; an older READY artifact below
                # the law cannot be silently stretched after publication and is
                # therefore closed as a non-executable setup.
                try:
                    from analysis.publication_policy import minimum_reward_decision
                    _reward_decision = minimum_reward_decision(
                        candidate, stage="confirmation")
                except Exception as _reward_exc:
                    _reward_decision = None
                    print(f"REWARD_POLICY_ERROR | {candidate.signal_id} | {_reward_exc}")
                if _reward_decision is None or not _reward_decision.allowed:
                    _reason = (_reward_decision.reason if _reward_decision is not None
                               else "REWARD_POLICY_ERROR")
                    candidate.metadata["publication_reward_block_reason"] = _reason
                    candidate.metadata["publication_reward_r"] = (
                        _reward_decision.reward_r if _reward_decision is not None else None)
                    candidate.metadata["publication_reward_min_r"] = (
                        _reward_decision.minimum_r if _reward_decision is not None else 2.5)
                    try:
                        cancel_staged_confirmation(candidate.signal_id)
                    except Exception as _cancel_reward_exc:
                        print(f"REWARD_STAGE_CANCEL_ERROR | {candidate.signal_id} | "
                              f"{_cancel_reward_exc}")
                    _r62_reset_stale(candidate)
                    candidate.status = "CANCELLED"
                    send_candidate_cancelled(
                        candidate,
                        "پلن فریز‌شده حداقل نسبت سود به زیان ۲.۵ را ندارد؛ "
                        "ورود صادر نشد.")
                    stats["reward_floor_cancelled"] = int(
                        stats.get("reward_floor_cancelled", 0)) + 1
                    stats["cancelled"] += 1
                    _persist_candidate_transition(candidate, _persisted_payload)
                    continue
                # The private GOLDEN candidate acquires its public identity only
                # now: technical grade, score, timing and reward have all passed.
                # A failed reservation stays private and retries with the same
                # bounded publication backoff—no orphan display code or message.
                if candidate.metadata.get(
                        "techclassic_private_golden_release_pending") \
                        and not candidate.metadata.get("public_code"):
                    try:
                        reserve_public_code(candidate)
                        candidate.metadata["publish_score"] = int(
                            candidate.score or 0)
                        candidate.metadata["techclassic_private_golden_released_at"] = \
                            datetime.now(timezone.utc).isoformat(timespec="seconds")
                        candidate.metadata.pop(
                            "techclassic_private_golden_release_pending", None)
                    except Exception as _tc15_reserve_exc:
                        candidate.status = "QUALITY_HOLD"
                        delay = _defer_confirmation_publication(
                            candidate, f"private GOLDEN identity: {_tc15_reserve_exc}")
                        _persist_candidate_transition(candidate, _persisted_payload)
                        stats["techclassic_15m_golden_release_retry"] = int(
                            stats.get("techclassic_15m_golden_release_retry", 0)) + 1
                        print(f"TECHCLASSIC_15M_GOLDEN_RELEASE_RETRY | "
                              f"{candidate.signal_id} | {delay}s | "
                              f"{_tc15_reserve_exc}")
                        continue

                was_staged = bool(candidate.metadata.get("persistence_staged"))
                try:
                    # Ensure candidate is marked CONFIRMED before persistence
                    candidate.status = "CONFIRMED"
                    if not candidate.confirmed_at:
                        from analysis.models import iso_now
                        candidate.confirmed_at = iso_now()
                    # Stage first, but with AWAITING_PUBLICATION and a false gate.
                    # Portfolio rejection therefore cannot publish an untracked trade.
                    save_confirmed_signal(candidate)
                    candidate.metadata["persistence_staged"] = True
                except Exception as exc:
                    if was_staged or publication_in_progress:
                        candidate.status = "APPROACHING"
                        candidate.metadata["publication_pending"] = True
                        print(f"Staged confirmation lookup failed {candidate.signal_id}: {exc}")
                    else:
                        candidate.status = "CANCELLED"
                        send_candidate_cancelled(candidate, f"تأیید تکنیکال ایجاد شد اما کنترل ریسک اجازه اجرا نداد: {exc}")
                        stats["cancelled"] += 1
                else:
                    gate_lookup_ok = True
                    try:
                        already_published = is_confirmation_published(candidate.signal_id)
                    except Exception as exc:
                        gate_lookup_ok = False
                        already_published = False
                        candidate.status = "APPROACHING"
                        candidate.metadata["publication_pending"] = True
                        print(f"Confirmation gate lookup failed {candidate.signal_id}: {exc}")

                    if already_published:
                        candidate.status = "CONFIRMED"
                        candidate.metadata["confirmation_sent"] = True
                        candidate.metadata.pop("publication_pending", None)
                        _clear_confirmation_publication_retry(candidate)
                        try:
                            from analysis.publication_cadence import forget_publication_reservation
                            forget_publication_reservation(candidate, "confirmation")
                        except Exception:
                            pass
                        if any((candidate.metadata.pop("score10_window_hold", None),
                                candidate.metadata.pop("score10_watch_only", None))):
                            candidate.metadata["score10_window_completed_at"] = \
                                datetime.now(timezone.utc).isoformat(timespec="seconds")
                        candidate.metadata.pop("score10_watch_only_reason", None)
                        candidate.metadata.pop("score10_confirmation_hold_reason", None)
                        candidate.metadata.pop("score10_confirmation_hold_score", None)
                        # 10-10 PHOTO-FOLLOWUP: text-first fallback published the
                        # text; post the pending photo as soon as a render works.
                        if candidate.metadata.get("confirmation_photo_pending") \
                                and not candidate.metadata.get("confirmation_chart_sent"):
                            try:
                                from bot.messages_v7 import send_confirmed_photo_followup as _ph72
                                if _ph72(candidate):
                                    _persist_candidate_transition(candidate, _persisted_payload)
                            except Exception as _ph72_exc:
                                print(f"Confirmed photo followup hook skipped {candidate.signal_id}: {_ph72_exc}")
                    elif not gate_lookup_ok:
                        pass  # Fail closed; never republish while DB state is unknown.
                    elif _send_confirmed_with_cadence(
                            candidate,
                            (frames.get((candidate.symbol, candidate.trigger_timeframe))
                             or (None, closed, None))[1]):
                        # send_confirmed sets durable component receipts in metadata;
                        # result monitoring remains disarmed until this DB update commits.
                        candidate.status = "APPROACHING"
                        candidate.metadata["publication_pending"] = True
                        try:
                            _persist_candidate_transition(candidate, _persisted_payload)
                            mark_confirmation_published(candidate.signal_id)
                            if candidate.metadata.get("confirmation_chart_message_id"):
                                confirmed_mid = record_telegram_event(
                                    candidate.signal_id, "CONFIRMED",
                                    str(CHAT_ID_EXECUTION or ""),
                                    int(candidate.metadata["confirmation_chart_message_id"]),
                                )
                                # Keep legacy column as a same-signal fallback;
                                # canonical linking is the immutable receipt above.
                                set_pro_message_id(candidate.signal_id, confirmed_mid or int(candidate.metadata["confirmation_chart_message_id"]))
                            # Confirmed is a reply under the final-watch chart in Pro;
                            # the full educational alert remains reachable through its link.
                        except Exception as exc:
                            print(
                                f"Confirmation was published but DB gate remains pending "
                                f"for {candidate.signal_id}: {exc}"
                            )
                        else:
                            candidate.status = "CONFIRMED"
                            candidate.metadata["confirmation_sent"] = True
                            candidate.metadata.pop("publication_pending", None)
                            _clear_confirmation_publication_retry(candidate)
                            try:
                                from analysis.publication_cadence import forget_publication_reservation
                                forget_publication_reservation(candidate, "confirmation")
                            except Exception:
                                pass
                            if any((candidate.metadata.pop("score10_window_hold", None),
                                    candidate.metadata.pop("score10_watch_only", None))):
                                candidate.metadata["score10_window_completed_at"] = \
                                    datetime.now(timezone.utc).isoformat(timespec="seconds")
                            candidate.metadata.pop("score10_watch_only_reason", None)
                            candidate.metadata.pop("score10_confirmation_hold_reason", None)
                            candidate.metadata.pop("score10_confirmation_hold_score", None)
                            try:
                                from bot.messages_v7 import send_verdict_reply
                                send_verdict_reply(candidate, True, "تأیید ورود با کندل بسته‌شده صادر شد — پیام کانفرمد جداگانه آمد.")
                            except Exception:
                                pass
                            stats["confirmed"] += 1
                    else:
                        candidate.status = "APPROACHING"
                        candidate.metadata["publication_pending"] = True
                        if candidate.metadata.get("publication_terminal"):
                            _clear_confirmation_publication_retry(candidate)
                            stats["publish_terminal"] = int(
                                stats.get("publish_terminal", 0)) + 1
                            print(
                                f"CONFIRM_PUBLISH_TERMINAL | {candidate.symbol} | "
                                f"{candidate.setup_code} | {candidate.signal_id} — "
                                f"{candidate.metadata.get('publication_terminal_state')}: "
                                f"{candidate.metadata.get('publication_terminal_reason')} "
                                "(manual reconciliation required; no blind replay)"
                            )
                        else:
                            _cadence_reason = str(candidate.metadata.get(
                                "publication_cadence_last_reason") or "")
                            _retry_error = ("hourly publication cadence full"
                                            if _cadence_reason == "HOURLY_NORMAL_CAP"
                                            else "confirmation package incomplete")
                            if _cadence_reason == "HOURLY_NORMAL_CAP":
                                stats["hourly_cadence_deferred"] = int(
                                    stats.get("hourly_cadence_deferred", 0)) + 1
                            delay = _defer_confirmation_publication(
                                candidate, _retry_error)
                            stats["publish_retry"] = stats.get("publish_retry", 0) + 1
                            print(
                                f"CONFIRM_PUBLISH_FAILED | {candidate.symbol} | "
                                f"{candidate.setup_code} | {candidate.signal_id} — "
                                f"retry deferred {delay}s (durable, bounded backoff)"
                            )
            _sid42 = str(candidate.signal_id)
            _payload42 = _candidate_persist_fingerprint(candidate)
            if _payload42 != _persisted_payload.get(_sid42, ""):
                _persist_candidate_transition(candidate, _persisted_payload)
            try:
                _lock42 = _candidate_lock_fingerprint(candidate)
                if candidate.status in {"EDUCATIONAL", "APPROACHING", "CONFIRMED"}:
                    if _lock42 != _persisted_lock.get(_sid42):
                        update_symbol_lock(candidate)
                elif candidate.status == "QUALITY_HOLD":
                    # Private score-window rows never acquired a public lock;
                    # avoid a pointless DELETE on every 10-second monitor tick.
                    pass
                else:
                    release_symbol_lock(candidate.symbol, candidate.signal_id)
            except Exception as exc:
                print(f"Could not update symbol lock {candidate.signal_id}: {exc}")
        except Exception as exc:
            print(f"Candidate monitor error {candidate.signal_id}: {exc}")
    return stats


def _merge_monitor_stats(total: Dict, part: Dict) -> Dict:
    """Merge one bounded monitor batch without losing reject diagnostics."""
    for key, value in (part or {}).items():
        if isinstance(value, dict):
            bucket = total.setdefault(key, {})
            for subkey, count in value.items():
                try:
                    bucket[subkey] = int(bucket.get(subkey, 0) or 0) + int(count or 0)
                except Exception:
                    bucket[subkey] = count
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            total[key] = total.get(key, 0) + value
        else:
            total[key] = value
    return total


def _publish_runtime_cost_guard(verdict: dict) -> None:
    """Emit and persist one bounded cost verdict; never break scanning."""
    try:
        state = {key: value for key, value in dict(verdict or {}).items()
                 if key not in {"alert_due", "state_changed", "new_sample"}}
        if verdict.get("alert_due"):
            print(
                "🚨 RUNTIME_COST_GUARD • "
                f"reasons={','.join(state.get('reasons') or [state.get('reason')])} "
                f"kline_15m={state.get('normalized_kline_calls_15m')}"
                f"/{state.get('threshold_kline_calls_15m')} "
                f"cold_15m={state.get('normalized_cold_fetches_15m')}"
                f"/{state.get('threshold_cold_fetches_15m')} "
                f"evict_15m={state.get('normalized_tape_evictions_15m')}"
                f"/{state.get('threshold_tape_evictions_15m')} "
                f"quality_hold={state.get('quality_hold_count')} "
                f"growth_15m={state.get('normalized_quality_hold_growth_15m')} "
                f"tapes={state.get('tape_entries')}/{state.get('tape_cap')} "
                f"owner={state.get('last_owner_thread') or '-'}"
            )
        elif verdict.get("state_changed") and state.get("status") == "ok":
            print(
                "✅ RUNTIME_COST_GUARD recovered • "
                f"kline_15m={state.get('normalized_kline_calls_15m')} "
                f"cold_15m={state.get('normalized_cold_fetches_15m')} "
                f"evict_15m={state.get('normalized_tape_evictions_15m')} "
                f"quality_hold={state.get('quality_hold_count')}"
            )
        if (verdict.get("new_sample") or verdict.get("alert_due")
                or verdict.get("state_changed") or state.get("owner_violations")):
            from database.bot_kv import set_json
            set_json("runtime_cost_guard", state)
    except Exception as exc:
        print(f"runtime cost guard publish warning: {exc}")


def _monitor_candidates_batched() -> Dict[str, int]:
    """Production monitor with fast public/GOLDEN lanes and bounded old holds.

    Public/recovery chains and the explicitly marked TECHCLASSIC 15m private
    GOLDEN lane retain the ten-second cadence.  The latter must hear each lower
    sub-candle before the trigger closes. Other legacy ``QUALITY_HOLD`` rows are
    expanded only once per newly closed 15m candle (or after a detector write).
    Market frames remain shared across every bounded batch in this pass.
    """
    # Runtime circuit lock: even if a future refactor adds another call site,
    # a scheduler/retention thread cannot become a second full-book owner. CI
    # also enforces the single call-site invariant through an AST test.
    from runtime_cost_guard import (candidate_book_owner_allowed,
                                    register_candidate_owner_violation)
    if not candidate_book_owner_allowed():
        verdict = register_candidate_owner_violation()
        _publish_runtime_cost_guard(verdict)
        return {"active": 0, "approaching": 0, "confirmed": 0,
                "cancelled": 0, "cost_guard_blocked": 1}
    try:
        import inspect
        from database.candidate_store import (get_candidate,
                                              iter_active_candidate_batches)
        size = max(16, min(256, int(
            os.getenv("CANDIDATE_MONITOR_BATCH_SIZE", "64") or 64)))
        _batch_parameters = inspect.signature(
            iter_active_candidate_batches).parameters
        supports_filters = "include_statuses" in _batch_parameters
        supports_marker_filters = "include_metadata_markers" in _batch_parameters
    except Exception:
        return monitor_candidates()
    total: Dict = {"active": 0, "approaching": 0,
                   "confirmed": 0, "cancelled": 0,
                   "quality_hold_sweep": 0, "quality_hold_dirty": 0,
                   "private_golden_fast": 0}
    shared_frames: Dict[Tuple[str, str], Tuple[pd.DataFrame, pd.DataFrame, float]] = {}

    def _run_batches(batches) -> None:
        for batch in batches:
            if not batch:
                continue
            _merge_monitor_stats(
                total, monitor_candidates(batch, shared_frames=shared_frames))
            del batch

    if supports_filters:
        public_batches = iter_active_candidate_batches(
            size, exclude_statuses={"QUALITY_HOLD"})
    else:
        # Backward-compatible test/maintenance shim. The historical iterator
        # already returns every lane, so do not run a second private sweep.
        public_batches = iter_active_candidate_batches(size)
    _run_batches(public_batches)

    if supports_filters:
        # Marker filtering happens on the cached JSON before object expansion.
        # This keeps the exceptional private lane responsive without decoding
        # the historical QUALITY_HOLD backlog every ten seconds.
        from analysis.setup_timeframes import TECHCLASSIC_PRIVATE_MARKER
        if supports_marker_filters:
            golden_batches = iter_active_candidate_batches(
                size, include_statuses={"QUALITY_HOLD"},
                include_metadata_markers={TECHCLASSIC_PRIVATE_MARKER})
            for batch in golden_batches:
                total["private_golden_fast"] += len(batch)
                _merge_monitor_stats(
                    total, monitor_candidates(batch, shared_frames=shared_frames))
                del batch

        full_private_sweep = _quality_hold_candle_sweep_due()
        if full_private_sweep:
            _private_kwargs = {"include_statuses": {"QUALITY_HOLD"}}
            if supports_marker_filters:
                _private_kwargs["exclude_metadata_markers"] = {
                    TECHCLASSIC_PRIVATE_MARKER}
            private_batches = iter_active_candidate_batches(
                size, **_private_kwargs)
            for batch in private_batches:
                total["quality_hold_sweep"] += len(batch)
                _merge_monitor_stats(
                    total, monitor_candidates(batch, shared_frames=shared_frames))
                del batch
            # A full sweep necessarily covered every dirty legacy holder. The
            # fast marker lane is independently complete on every pass.
            _take_quality_hold_dirty_ids()
        else:
            dirty_ids = _take_quality_hold_dirty_ids()
            dirty = []
            for signal_id in sorted(dirty_ids):
                try:
                    candidate = get_candidate(signal_id)
                except Exception:
                    candidate = None
                if (candidate is not None
                        and str(getattr(candidate, "status", "") or "").upper()
                            == "QUALITY_HOLD"):
                    try:
                        from analysis.setup_timeframes import \
                            techclassic_private_15m_hold
                        if (supports_marker_filters
                                and techclassic_private_15m_hold(candidate)):
                            continue  # already evaluated in the fast lane
                    except Exception:
                        pass
                    dirty.append(candidate)
            total["quality_hold_dirty"] = len(dirty)
            for start in range(0, len(dirty), size):
                _merge_monitor_stats(
                    total, monitor_candidates(
                        dirty[start:start + size], shared_frames=shared_frames))

    shared_frames.clear()
    _release_if_memory_pressure("candidate-monitor-pressure")
    return total


_EXECUTION_PUBLISH_LOCK = threading.Lock()
_CANDIDATE_MONITOR_LOCK = threading.Lock()
_LATEST_CANDIDATE_MONITOR_STATS: Dict = {
    "active": 0, "approaching": 0, "confirmed": 0, "cancelled": 0,
}


def _telegram_retention_job() -> None:
    """Run the bounded Telegram cleanup outside the scheduler clock lane."""
    try:
        from bot.messages_v7 import purge_stale_unconfirmed_posts
        # Serialize with confirmation publication: a candidate cannot become
        # CONFIRMED between the lifecycle recheck and deletion.
        with _CANDIDATE_MONITOR_LOCK:
            cleaned = purge_stale_unconfirmed_posts(limit=100)
        if cleaned.get("candidates"):
            print(f"Telegram retention: candidates={cleaned['candidates']} "
                  f"messages={cleaned['messages']}")
    except Exception as exc:
        print(f"Telegram retention warning: {exc}")


def _data_retention_job() -> None:
    """Run database retention outside the scheduler clock lane, single-flight."""
    try:
        from database.retention import run_one_shot_cleanup_if_needed, run_retention
        apply = str(os.getenv("RETENTION_APPLY", "1") or "1").lower() \
            in {"1", "true", "on", "yes"}
        if apply:
            try:
                oneshot = run_one_shot_cleanup_if_needed()
                if not oneshot.get("skipped"):
                    print(f"Data retention phase1 cleanup: "
                          f"passes={oneshot.get('passes')} "
                          f"before={oneshot.get('db_bytes_before')} "
                          f"after={oneshot.get('db_bytes_after')} "
                          f"deleted={oneshot.get('deleted')} "
                          f"vacuum={oneshot.get('vacuum')}")
            except Exception as exc:
                print(f"Data retention phase1 cleanup warning: {exc}")
        with _CANDIDATE_MONITOR_LOCK, _EXECUTION_PUBLISH_LOCK:
            result = run_retention(dry_run=not apply, batch_limit=500)
        print(f"Data retention {'apply' if apply else 'dry-run'}: "
              f"eligible={result['eligible_total']} deleted={result['deleted_total']}")
    except Exception as exc:
        print(f"Data retention warning: {exc}")


def _publish_trade_events(events) -> int:
    """Publish lifecycle events with policy-aware required destinations.

    In cost-saver mode TP/stop require one text-only Main receipt and CLOSED
    requires one chart+message in Results.  Legacy/full mode restores the old
    mirrors. Disabled destinations never become retry obligations.
    """
    incoming = list(events or [])
    try:
        from bot.publication_outbox import (acknowledge, enqueue, event_id,
                                            fail, is_durable_event)
        pending = enqueue(incoming)
    except Exception as exc:
        print(f"Lifecycle outbox degraded: {exc}")
        pending = [event for event in incoming
                   if str(event.get("event") or "").startswith("TP")
                   or str(event.get("event") or "") in {"STOP", "TRAIL_STOP", "CLOSED"}]
        acknowledge = lambda _event: None
        fail = lambda _event, _error="": None
        event_id = lambda event: (str(event.get("signal_id") or ""),
                                  str(event.get("event") or ""))
        is_durable_event = lambda event: event in pending

    # Non-durable notes still run once from this cycle; durable events come from
    # the outbox (which already includes the incoming batch).  Group each signal
    # in strict lifecycle order so TP/STOP owners always exist before CLOSED.
    def _lifecycle_rank(event):
        kind = str(event.get("event") or "")
        if kind.startswith("TP"):
            try:
                return int(kind[2:] or 0)
            except Exception:
                return 10
        if kind in {"TRAIL_STOP", "STOP"}:
            return 80
        if kind == "CLOSED":
            return 90
        return 50

    work = sorted(list(pending), key=lambda event: (
        str(event.get("signal_id") or ""), _lifecycle_rank(event),
        str((event.get("_outbox") or {}).get("created_at") or "")))
    durable_ids = {event_id(event) for event in work}
    work.extend(event for event in incoming if event_id(event) not in durable_ids)
    published = 0
    blocked_signals = {}
    for event in work:
        kind = str(event.get("event") or "")
        sid = str(event.get("signal_id") or "")
        durable = bool(is_durable_event(event))
        success = False
        error = ""
        _outbox_meta = event.get("_outbox") if isinstance(event, dict) else None
        if durable and isinstance(_outbox_meta, dict) \
                and not bool(_outbox_meta.get("retry_due", True)):
            # Keep the deferred predecessor visible to ordering, but do not
            # contact Telegram or increment attempts before its backoff expires.
            if sid:
                blocked_signals[sid] = kind or "BACKOFF"
            continue
        if durable and sid in blocked_signals:
            # A successor waiting on TP/STOP is not itself a failed delivery.
            # Incrementing it every scheduler tick caused the 27k-attempt storm.
            continue
        try:
            if kind.startswith("TP"):
                pro_tp_mid = int(send_ladder_event(event) or 0)
                if not pro_tp_mid:
                    raise RuntimeError("main TP stage package incomplete")
                canonical_mid = record_telegram_event(
                    event["signal_id"], kind or "TP",
                    str(CHAT_ID_EXECUTION or ""), pro_tp_mid,
                )
                event["pro_event_message_id"] = canonical_mid or pro_tp_mid
                set_last_tp_message_id(event["signal_id"],
                                       event["pro_event_message_id"])
                if kind == "TP1":
                    set_first_tp_message_id(event["signal_id"],
                                            event["pro_event_message_id"])
                    event["first_tp_message_id"] = event["pro_event_message_id"]
                if intermediate_results_enabled(event):
                    results_mid = int(send_tp1_event(event) or 0)
                    if not results_mid:
                        raise RuntimeError("results TP stage package incomplete")
                    attach_results_link(pro_tp_mid, results_mid)
                success = True
            elif kind in {"TRAIL_STOP", "STOP"}:
                lifecycle_mid = int(send_ladder_event(event) or 0)
                if not lifecycle_mid:
                    raise RuntimeError("main stop stage package incomplete")
                record_telegram_event(
                    event["signal_id"], kind,
                    str(CHAT_ID_EXECUTION or ""), lifecycle_mid,
                )
                if intermediate_results_enabled(event):
                    results_mid = int(send_stop_event_to_results(
                        event, lifecycle_mid) or 0)
                    if not results_mid:
                        raise RuntimeError("results stop stage package incomplete")
                    attach_results_link(lifecycle_mid, results_mid)
                success = True
            elif kind in {"PROFIT_FLOOR", "EXIT_WARNING"}:
                success = bool(send_trailing_note(event))
            elif kind == "REENTRY_SIGNAL":
                success = bool(send_reentry_note(event))
            elif kind == "NO_FILL":
                success = bool(send_no_fill_event(event))
            elif kind == "CLOSED":
                close_mid = 0
                if final_to_main_enabled(event):
                    close_mid = int(send_trade_close_event(event) or 0)
                    if not close_mid:
                        raise RuntimeError("main final stage package incomplete")
                results_mid = int(send_trade_result(event) or 0)
                if not results_mid:
                    raise RuntimeError("results final stage package incomplete")
                if close_mid:
                    attach_results_link(close_mid, results_mid)
                success = True
            else:
                success = True
        except Exception as exc:
            error = str(exc)
            print(f"Lifecycle publication pending {event_id(event)}: {exc}")
            success = False

        if durable:
            try:
                if success:
                    acknowledge(event)
                else:
                    fail(event, error or "required destination incomplete")
            except Exception as exc:
                print(f"Lifecycle outbox receipt warning {event_id(event)}: {exc}")
                success = False
        if durable and not success and sid:
            blocked_signals[sid] = kind or "UNKNOWN"
        if success:
            try:
                _release_terminal_spot_event(event)
            except Exception:
                pass
            published += 1
    return published

def _release_terminal_spot_event(event: dict) -> None:
    """Retire a Spot chart's exact geometry and free its TF after final TP/stop."""
    try:
        if str((event or {}).get("event") or "").upper() not in {
                "CLOSED", "STOP", "TRAIL_STOP"}:
            return
        source = str((event or {}).get("source") or "").upper()
        if source not in {"SPOT", "SPOTBREAK"}:
            return
        code = str((event or {}).get("public_code") or "")
        symbol = str((event or {}).get("symbol") or "").upper()
        tf = str((event or {}).get("trigger_timeframe") or "").upper()
        pos = {}
        if code:
            from analysis.spot_engine import spot_position_close
            pos = spot_position_close(
                code, str(event.get("close_reason") or event.get("reason")
                          or event.get("event") or "CLOSED")) or {}
        owner_lane = _spot_lane((pos or {}).get("spot_lane")
                                or (event or {}).get("spot_lane"))
        fingerprint = str(
            (pos or {}).get("spot_pattern_id")
            or (event or {}).get("spot_pattern_id") or "").strip().lower()
        _spot_tf_position_clear(symbol, tf, owner_lane, fingerprint)
        _spot_symbol_position_clear(symbol, tf, owner_lane, fingerprint)
        _spot_geometry_owner_clear(
            symbol, tf, owner_lane, geometry_id=fingerprint)
        # Terminal cleanup is fingerprint-exact. Legacy public receipts remain
        # immutable audit evidence; a current exact chain is released without
        # touching a valid sibling geometry on the same Symbol+TF.
        try:
            from database.bot_kv import get_json as _g, set_json as _s
            base_chain_key = (f"spot_chain|{symbol}|{tf}"
                              + ("|MACRO" if owner_lane == "MACRO" else ""))
            chain_key = (f"{base_chain_key}|G|{fingerprint}"
                         if fingerprint else base_chain_key)
            chain = dict(_g(chain_key, {}) or {})
            if (fingerprint and code
                    and str(chain.get("code") or "") == code):
                _s(chain_key, {})
                index_key = (f"spot_chain_index|{symbol}|{tf}"
                             + ("|MACRO" if owner_lane == "MACRO" else ""))
                index = dict(_g(index_key, {}) or {})
                if (str(index.get("geometry_id") or "").lower() == fingerprint
                        and str(index.get("code") or "") == code):
                    _s(index_key, {})
            pattern = str((pos or {}).get("pattern") or "").upper()
            lane_suffix = "|MACRO" if owner_lane == "MACRO" else ""
            if pattern:
                alert_key = f"spot_alert_mid|{symbol}|{tf.lower()}|{pattern}"
                if fingerprint:
                    _s(f"{alert_key}|{fingerprint}{lane_suffix}", {})
                else:
                    _s(alert_key + lane_suffix, {})

            def _owns_terminal_geometry(key, value) -> bool:
                row = value if isinstance(value, dict) else {}
                parts = str(key).split("|")
                same_symbol_tf = (len(parts) >= 2
                                  and parts[0].upper() == symbol
                                  and parts[1].lower() == tf.lower())
                if not same_symbol_tf:
                    return False
                if _spot_lane(row.get("spot_lane")) != owner_lane:
                    return False
                return (not fingerprint or
                        str(row.get("geometry_id") or "").lower() == fingerprint)

            watch = dict(_g("spot_urgent_watch", {}) or {})
            watch = {key: value for key, value in watch.items()
                     if not _owns_terminal_geometry(key, value)}
            _s("spot_urgent_watch", watch)
            lw_state = dict(_g("line_watch", {}) or {})
            lw_state = {key: value for key, value in lw_state.items()
                        if not _owns_terminal_geometry(key, value)}
            _s("line_watch", lw_state)
        except Exception:
            pass
    except Exception as exc:
        print(f"spot terminal release skipped: {exc}")


def monitor_confirmed_results() -> int:
    with _EXECUTION_PUBLISH_LOCK:
        events = list(monitor_confirmed_trades())
        # Viva 09-20: one bounded pass for re-entry signals on ladders whose
        # remainder was closed by the protection phase (pullback entries).
        try:
            from database.repository_v7 import reentry_scan_events
            events.extend(reentry_scan_events())
        except Exception as exc:
            print(f"reentry scan skipped: {exc}")
        return _publish_trade_events(events)


def run_realtime_execution_cycle() -> int:
    """Fresh ticker path: TP/SL messages must not wait for trigger candle close.

    R67.2 RAILWAY COST GATE (Viva 10-04: «مصرف ریلوی بالاست، بهینه کن — اما
    نه به قیمت دیلی هشدارها»): the 5s cadence serves LIVE positions only.
    With zero filled PENDING positions there is nothing this lane can detect,
    so the bulk venue-ticker fetch (≈17k calls/day) is skipped; one tiny
    COUNT replaces it. The moment a position fills, the full 5s path is
    back — exit latency untouched."""
    try:
        try:
            from database.realtime_monitor import pending_filled_count as _pfc67
            if _pfc67() == 0:
                return 0
        except Exception:
            pass   # fail-open: never let the cost gate blind the exit lane
        from data.ourbit import get_ourbit_tickers
        from data.fetcher import get_tickers
        from database.realtime_monitor import monitor_realtime_prices
        prices = {}
        price_source = ""
        try:
            for row in get_ourbit_tickers(use_cache=False):
                if float(row.get("last_price") or 0) > 0:
                    prices[str(row.get("symbol") or "").upper()] = float(row["last_price"])
            if prices:
                price_source = "OURBIT_REALTIME_TICKER"
        except Exception as exc:
            print(f"Realtime Ourbit ticker warning: {exc}")
        if not prices:
            for row in get_tickers(use_cache=False):
                if float(row.get("lastPrice") or 0) > 0:
                    prices[str(row.get("symbol") or "").upper()] = float(row["lastPrice"])
            if prices:
                price_source = "FALLBACK_REALTIME_TICKER"
        if not prices:
            return 0
        with _EXECUTION_PUBLISH_LOCK:
            events = monitor_realtime_prices(
                prices, price_source=price_source or "REALTIME_VENUE_TICKER")
            return _publish_trade_events(events)
    except Exception as exc:
        print(f"Realtime execution monitor error: {exc}")
        return 0


def _pin_ttl_sec(tf: str) -> float:
    """R64.4: how long a spot confirm-pin stays awake, per TF — must outlive
    the pattern's approach phase, not the clock of a 15m chart."""
    return {"15m": 2 * 3600.0, "30m": 2 * 3600.0,
            "1h": 8 * 3600.0, "2h": 8 * 3600.0,
            "4h": 36 * 3600.0, "1d": 96 * 3600.0,
            "3d": 216 * 3600.0, "1w": 384 * 3600.0,
            }.get(str(tf or "").lower(), 3600.0)


def _spot_urgent_recheck() -> int:
    """r58 (Viva: «روشی پیدا بکن که هم موقعیت‌های اسپوت از بین نره هم مصرف
    بهینه ریلوی») — symbols whose ladder showed NEAR_BREAK/TOUCH are pinned
    in kv; every monitor cycle (5 min) a MINI-pass re-scans ONLY those few
    symbols, so a confirmation lands within ≤5 min of its close instead of
    waiting up to an hour for the full pass. Railway cost stays flat: 2-6
    symbols × 6 TFs (history store), not 24. Dedup stamps prevent doubles.

    The whole Spot lane is opt-in/off by default, including urgent pins; return
    before even reading the watch registry when disabled.
    """
    if not _spot_enabled():
        return 0
    try:
        from database.bot_kv import (get_json as _g, set_json as _s,
                                     mutate_json as _mut58)
        import time as _t
        # Pins are per Symbol+TF+fingerprint and live for their TF breakout
        # window. Every due geometry is processed oldest-first; there is no
        # six-key cap that can permanently starve the seventh sibling.
        _watch_raw = dict(_g("spot_urgent_watch", {}) or {})
        watch = {k: v for k, v in _watch_raw.items()
                 if _t.time() - float((v or {}).get("ts", 0))
                 < _pin_ttl_sec((str(k).split("|") + [""])[1])}
        if len(watch) != len(_watch_raw):
            _s("spot_urgent_watch", watch)
        if not watch:
            return 0
        from analysis.spot_engine import (
            build_spot_candidate, scan_spot_tohom_confirms,
            scan_spot_urgent_confirms, spot_confirm_tf, spot_fetch_limits,
            spot_signals_for, spot_tohom_tf, SPOT_TRIGGERS)

        def _spot_urgent_due(key, row):
            parts = str(key).split("|")
            trigger_tf = parts[1].lower() if len(parts) > 1 else ""
            receipt_tf = (spot_tohom_tf(trigger_tf)
                          or spot_confirm_tf(trigger_tf) or trigger_tf)
            seconds = {
                "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
                "1h": 3600, "2h": 7200, "4h": 14400,
                "1d": 86400, "3d": 259200, "1w": 604800,
            }.get(str(receipt_tf or "").lower(), 300)
            slot = int(_t.time() // max(60, seconds))
            return int((row or {}).get("last_checked_slot") or -1) != slot, slot

        due_rows = []
        for key58, row58 in watch.items():
            due, slot = _spot_urgent_due(key58, row58)
            if due:
                due_rows.append((float((row58 or {}).get("last_checked_at")
                                       or (row58 or {}).get("ts") or 0.0),
                                 key58, slot))
        due_rows.sort(key=lambda row: (row[0], row[1]))
        syms = [row[1] for row in due_rows]
        if not syms:
            return 0
        _slot_by_key58 = {row[1]: row[2] for row in due_rows}
        from bot.messages_v7 import (CHAT_ID_SPOT, _stage_chart,
                                     tf_channel_publish_confirmed)
        from data.fetcher import get_market_bundle
        published = 0
        for key58 in syms:
            _parts58 = str(key58).split("|")
            symbol = _parts58[0] if _parts58 else ""
            _want_tf = _parts58[1] if len(_parts58) > 1 else ""
            _pin_geometry58 = (_parts58[2] if len(_parts58) > 2 else
                               str((watch.get(key58) or {}).get(
                                   "geometry_id") or ""))
            _pin_lane58 = _spot_lane(
                _parts58[3] if len(_parts58) > 3 else
                (watch.get(key58) or {}).get("spot_lane"))
            if _want_tf and _want_tf not in SPOT_TRIGGERS:
                # Drain persisted 8h/12h pins from older deployments. They may
                # not fetch, confirm, mint an ID, or render after retirement.
                watch.pop(key58, None)
                try:
                    _s("spot_urgent_watch", watch)
                except Exception:
                    pass
                continue
            _tfs58 = (_want_tf,) if _want_tf else tuple(SPOT_TRIGGERS)
            # R65: the pinned SHAPE (snapshot) of this symbol|TF, if any
            _pin_entry58 = watch.get(key58) or {}
            _pin_shape58 = (_pin_entry58.get("shape")
                            if isinstance(_pin_entry58, dict) else None)
            # ── R65 URGENT CONFIRM (Viva 10-02: «ترند سه روزه چرا بعد از بریک
            # تایید سیگنال نکرده و سه روز بعد تایید کرده؟ … باید بعد از بریک،
            # کلوز معتبر خارج از ترندلاین تایید ورود صادر بشه — حتی قبل از کلوز
            # تایم تریگر»): the pinned timeframe's shape is judged against the
            # ONE-STEP-LOWER frame's last closed candle. A valid break close
            # there publishes the confirmation NOW (minutes after that close)
            # instead of waiting for the pattern TF (up to 3 days on 3d).
            # The sub frame is fetched in the same bundle — no extra pass.
            _sub58 = spot_confirm_tf(_want_tf) if _want_tf else ""
            if _sub58 and _sub58 not in _tfs58:
                _tfs58 = tuple(_tfs58) + (_sub58,)
            # R65 SPOT-TOHOM (Viva 10-02: «تایید اسپات با موتور توهم هوشمند
            # میتونه زودتر از کلوز تایم تریگر تایید ورود بده»): the smart engine
            # reads ONE STEP BELOW THE CONFIRM TF, so while the confirm candle is
            # still forming its closed sub-candles may confirm — the same bundle
            # carries the frame, zero extra requests.
            _th58 = spot_tohom_tf(_want_tf) if _want_tf else ""
            if _th58 and _th58 not in _tfs58:
                _tfs58 = tuple(_tfs58) + (_th58,)
            try:
                bundle = get_market_bundle(
                    symbol, _tfs58,
                    ticker=dict(_pin_entry58.get("market_facts") or {}),
                    limits=spot_fetch_limits(), category="spot")

                def _mark_checked_slot58(raw):
                    state = dict(raw or {})
                    current = dict(state.get(key58) or {})
                    # Never let a delayed worker stamp a replacement geometry.
                    if (str(current.get("geometry_id") or "").lower()
                            not in {"", str(_pin_geometry58).lower()}):
                        return state
                    current["last_checked_slot"] = int(
                        _slot_by_key58.get(key58) or 0)
                    current["last_checked_at"] = _t.time()
                    state[key58] = current
                    return state

                _mut58("spot_urgent_watch", _mark_checked_slot58, {})
                _urgent58 = []
                if _want_tf:
                    try:
                        _urgent58 = scan_spot_urgent_confirms(
                            symbol, bundle, _want_tf, shape=_pin_shape58)
                    except Exception as _u58:
                        print(f"spot urgent confirm warning {symbol}: {_u58}")
                    # the SMART lane first: TOHOM may confirm on the forming
                    # confirm candle, i.e. strictly earlier than the urgent lane
                    try:
                        _urgent58 = (scan_spot_tohom_confirms(
                            symbol, bundle, _want_tf, shape=_pin_shape58)
                                     + list(_urgent58))
                    except Exception as _t58:
                        print(f"spot tohom confirm warning {symbol}: {_t58}")
                for _u58item in _urgent58:
                    try:
                        _u58item["market"] = dict(
                            _pin_entry58.get("market_facts")
                            or getattr(bundle, "ticker", None) or {})
                        _uc58 = build_spot_candidate(_u58item)
                    except Exception as _ub58:
                        print(f"spot urgent candidate warning {symbol}: {_ub58}")
                        continue
                    # R65 SNAPSHOT AT DETECTION: freeze the geometry now, so the
                    # first chart and every later update/alert draw ONE picture.
                    try:
                        from analysis.spot_engine import lock_spot_snapshot as _lss65
                        _lss65(_uc58)
                    except Exception:
                        pass
                    if _spot_candidate_pattern_retired(_uc58):
                        continue
                    _uc_lane58 = _spot_candidate_owner_lane(_uc58)
                    _uc_geometry58 = str(
                        (_uc58.metadata or {}).get(
                            "spot_pattern_id") or "").strip().lower()
                    _spot_adopt_current_chain_code(_uc58)
                    if not _spot_geometry_owner_allows(
                            _uc58.symbol, _uc58.trigger_timeframe,
                            str((_uc58.metadata or {}).get("pattern_type") or ""),
                            str((_uc58.metadata or {}).get("spot_pattern_id") or ""),
                            _uc_lane58):
                        continue
                    key = _spot_candidate_stamp_key(_uc58)
                    window = 72.0 if str(_uc58.trigger_timeframe) == "3d" else 36.0
                    if _spot_stamp(key, window, commit=False):
                        continue
                    if _spot_tf_position_open(
                            _uc58.symbol, _uc58.trigger_timeframe, _uc_lane58,
                            _uc_geometry58):
                        continue
                    if _spot_symbol_position_open(
                            _uc58.symbol, _uc58.trigger_timeframe, _uc_lane58,
                            _uc_geometry58):
                        continue
                    try:
                        from bot.messages_v7 import _publication_score_gate
                        if not _publication_score_gate(
                                _uc58, "confirmation_announce"):
                            continue
                    except Exception as _gate58:
                        print(f"spot urgent publication gate warning {symbol}: {_gate58}")
                        continue
                    try:
                        from analysis.spot_engine import spot_chart_budget_available
                        # Urgent confirmation is a required domino stage; it
                        # cannot consume or be blocked by the optional pool.
                        if not spot_chart_budget_available(
                                _uc_lane58, required_lifecycle=True):
                            continue
                    except Exception:
                        continue
                    _frame58 = bundle.get(_uc58.trigger_timeframe)
                    if not _spot_ensure_confirmation_predecessor(_uc58, bundle):
                        continue
                    _confirm_frame58 = _spot_atomic_chart_frame(
                        _uc58, _frame58, event="SPOT_CONFIRM",
                        source="SPOT_CONFIRMATION_SNAPSHOT")
                    chart, file_id = (_stage_chart(
                        _uc58, "confirmation", _confirm_frame58, confirmed=True,
                        live_snapshot=True)
                        if _confirm_frame58 is not None else (None, ""))
                    if not chart and not file_id:
                        continue
                    _alert_kv = _spot_alert_mid_kv(
                        _uc58.symbol, _uc58.trigger_timeframe,
                        str((_uc58.metadata or {}).get("pattern_type") or ""),
                        str((_uc58.metadata or {}).get("spot_pattern_id") or ""),
                        str((_uc58.metadata or {}).get("public_code")
                            or getattr(_uc58, "signal_id", "") or ""),
                        _uc_lane58)
                    mid = tf_channel_publish_confirmed(
                        _uc58, chart=chart, file_id=file_id,
                        chat_override=CHAT_ID_SPOT,
                        reply_to=int(_alert_kv.get("mid") or 0))
                    if mid:
                        _spot_stamp(key, window)
                        _spot_tf_position_commit(
                            _uc58.symbol, _uc58.trigger_timeframe, _uc_lane58,
                            _uc_geometry58)
                        _spot_symbol_position_commit(
                            _uc58.symbol, _uc58.trigger_timeframe, _uc_lane58,
                            _uc_geometry58)
                        _spot_geometry_owner_commit(
                            _uc58.symbol, _uc58.trigger_timeframe,
                            str((_uc58.metadata or {}).get("pattern_type") or ""),
                            str((_uc58.metadata or {}).get("spot_pattern_id") or ""),
                            _uc_lane58)
                        try:
                            from analysis.spot_engine import spot_chart_budget_commit
                            spot_chart_budget_commit(
                                _uc_lane58, required_lifecycle=True)
                        except Exception:
                            pass
                        published += 1
                        print(f"🪙 spot urgent confirm published {_uc58.symbol} "
                              f"{_uc58.trigger_timeframe} (confirm "
                              f"{(_uc58.metadata or {}).get('spot_confirm_tf')})")
                        try:
                            from bot.messages_v7 import (_public_code as _pc,
                                                         _spot_chain_get as _scg,
                                                         _spot_chain_set as _scs)
                            _chain = _scg(_pc(_uc58))
                            _chain.update({"alert": int(_alert_kv.get("mid") or 0),
                                           "confirm": int(mid), "last": int(mid)})
                            _scs(_pc(_uc58), _chain)
                        except Exception:
                            pass
                        _spot_confirm_book(_uc58, mid,
                                           alert_mid=int(_alert_kv.get("mid") or 0))
                # Generic volume/displacement chatter stays disabled.  Even if
                # an operator enables this legacy scanner, send_spot_event now
                # rejects chartless posts and routes only geometry-bound
                # touch/break events into the main Spot domino.
                try:
                    # 10-11: OFF by default (his kill-useless-updates law +
                    # r51 update-event law) -- Railway may opt back in via
                    # SPOT_UPDATE_EVENTS_ENABLED=1, no redeploy needed.
                    if not _spot_update_events_enabled():
                        pass
                    else:
                        from analysis.spot_engine import (
                            scan_spot_update_events as _scan57,
                                commit_spot_update_events as _commit57)
                        from bot.messages_v7 import send_spot_event
                        for _ev57 in _scan57(symbol, bundle):
                            if send_spot_event(_ev57):
                                _commit57([_ev57])
                except Exception as _e57:
                    print(f"spot update events warning {symbol}: {_e57}")
                for cand in spot_signals_for(symbol, bundle):
                    if _spot_candidate_pattern_retired(cand):
                        continue
                    _cand_lane58 = _spot_candidate_owner_lane(cand)
                    _cand_geometry58 = str(
                        (cand.metadata or {}).get(
                            "spot_pattern_id") or "").strip().lower()
                    _spot_adopt_current_chain_code(cand)
                    if not _spot_geometry_owner_allows(
                            cand.symbol, cand.trigger_timeframe,
                            str((cand.metadata or {}).get("pattern_type") or ""),
                            str((cand.metadata or {}).get("spot_pattern_id") or ""),
                            _cand_lane58):
                        continue
                    key = _spot_candidate_stamp_key(cand)
                    window = 72.0 if str(cand.trigger_timeframe) == "3d" else 36.0
                    if _spot_stamp(key, window, commit=False):
                        continue
                    if _spot_tf_position_open(
                            cand.symbol, cand.trigger_timeframe, _cand_lane58,
                            _cand_geometry58):
                        continue
                    if _spot_symbol_position_open(
                            cand.symbol, cand.trigger_timeframe, _cand_lane58,
                            _cand_geometry58):
                        continue
                    try:
                        from bot.messages_v7 import _publication_score_gate
                        if not _publication_score_gate(
                                cand, "confirmation_announce"):
                            continue
                    except Exception as _gate58:
                        print(f"spot urgent publication gate warning {symbol}: {_gate58}")
                        continue
                    try:
                        from analysis.spot_engine import spot_chart_budget_available
                        if not spot_chart_budget_available(
                                _cand_lane58, required_lifecycle=True):
                            continue
                    except Exception:
                        continue
                    frame = bundle.get(cand.trigger_timeframe)
                    if not _spot_ensure_confirmation_predecessor(cand, bundle):
                        continue
                    _confirm_frame58 = _spot_atomic_chart_frame(
                        cand, frame, event="SPOT_CONFIRM",
                        source="SPOT_CONFIRMATION_SNAPSHOT")
                    chart, file_id = (_stage_chart(
                        cand, "confirmation", _confirm_frame58, confirmed=True,
                        live_snapshot=True)
                        if _confirm_frame58 is not None else (None, ""))
                    if not chart and not file_id:
                        continue
                    _alert_kv = _spot_alert_mid_kv(
                        cand.symbol, cand.trigger_timeframe,
                        str((cand.metadata or {}).get("pattern_type") or ""),
                        str((cand.metadata or {}).get("spot_pattern_id") or ""),
                        str((cand.metadata or {}).get("public_code")
                            or getattr(cand, "signal_id", "") or ""),
                        _cand_lane58)
                    mid = tf_channel_publish_confirmed(
                        cand, chart=chart, file_id=file_id,
                        chat_override=CHAT_ID_SPOT,
                        reply_to=int(_alert_kv.get("mid") or 0))
                    if mid:
                        _spot_stamp(key, window)
                        _spot_tf_position_commit(
                            cand.symbol, cand.trigger_timeframe, _cand_lane58,
                            _cand_geometry58)
                        _spot_symbol_position_commit(
                            cand.symbol, cand.trigger_timeframe, _cand_lane58,
                            _cand_geometry58)
                        _spot_geometry_owner_commit(
                            cand.symbol, cand.trigger_timeframe,
                            str((cand.metadata or {}).get("pattern_type") or ""),
                            str((cand.metadata or {}).get("spot_pattern_id") or ""),
                            _cand_lane58)
                        try:
                            from analysis.spot_engine import spot_chart_budget_commit
                            spot_chart_budget_commit(
                                _cand_lane58, required_lifecycle=True)
                        except Exception:
                            pass
                        published += 1
                        try:
                            from bot.messages_v7 import (_public_code as _pc,
                                                         _spot_chain_get as _scg,
                                                         _spot_chain_set as _scs)
                            _chain = _scg(_pc(cand))
                            _chain.update({"alert": int(_alert_kv.get("mid") or 0),
                                           "confirm": int(mid), "last": int(mid)})
                            _scs(_pc(cand), _chain)
                        except Exception:
                            pass
                        _spot_confirm_book(
                            cand, mid, alert_mid=int(_alert_kv.get("mid") or 0))
            except Exception as exc:
                print(f"spot urgent recheck warning {symbol}: {exc}")
        if published:
            print(f"🪙 spot urgent recheck published={published} syms={syms}")
        return published
    except Exception as exc:
        print(f"spot urgent recheck skipped: {exc}")
        return 0


def run_monitor_cycle() -> Dict:
    """Scheduled trade/Spot maintenance; candidate ownership is elsewhere.

    The dedicated ten-second candidate thread is the sole full-book owner.
    Historically this scheduled lane invoked the same 635-row monitor again
    every three minutes, duplicating candle/network/DB work. It now consumes an
    in-process stats snapshot only and cannot call ``_monitor_candidates_batched``.
    """
    try:
        trade_events = monitor_confirmed_results()
    except Exception as exc:
        print(f"Confirmed trade monitor error: {exc}")
        trade_events = 0
    try:   # r58: pinned near-break symbols confirm within the scheduled cycle
        spot_published = int(_spot_urgent_recheck() or 0)
    except Exception:
        spot_published = 0
    stats = dict(_LATEST_CANDIDATE_MONITOR_STATS or {})
    if int(stats.get("active", 0) or 0) or trade_events or spot_published:
        print(
            f"Monitor • candidates={int(stats.get('active', 0) or 0)} "
            f"quality_hold={int(stats.get('quality_hold_count', 0) or 0)} "
            f"book={int(stats.get('active_book_count', 0) or 0)} "
            f"approaching={int(stats.get('approaching', 0) or 0)} "
            f"confirmed={int(stats.get('confirmed', 0) or 0)} "
            f"cancelled={int(stats.get('cancelled', 0) or 0)} "
            f"trade_events={trade_events} spot={spot_published} "
            f"rejects={stats.get('rejects', {})}"
        )
    try:  # Viva 2026-09-14: live proof of the watch/heartbeat machine
        from datetime import timezone as _tz
        from database.bot_kv import set_json as _skv
        _skv("monitor_summary", {
            "when": datetime.now(_tz.utc).isoformat(timespec="seconds"),
            "active": int(stats.get("active", 0) or 0),
            "live_break": int(stats.get("live_break", 0) or 0),
            "heartbeat": int(stats.get("heartbeat", 0) or 0),
            "confirmed": int(stats.get("confirmed", 0) or 0),
            "cancelled": int(stats.get("cancelled", 0) or 0),
            "quality_hold_sweep": int(stats.get("quality_hold_sweep", 0) or 0),
            "quality_hold_dirty": int(stats.get("quality_hold_dirty", 0) or 0),
            "quality_hold_count": int(stats.get("quality_hold_count", 0) or 0),
            "active_book_count": int(stats.get("active_book_count", 0) or 0),
            "rejects": stats.get("rejects", {}),
        })
    except Exception:
        pass
    return {"trade_events": int(trade_events or 0),
            "spot_published": int(spot_published or 0),
            "candidate_snapshot": stats}


def _next_aligned(now: datetime, interval: int, offset: int) -> datetime:
    """Next grid-aligned time `offset` minutes into each `interval` block."""
    interval = max(1, int(interval))
    offset = int(offset) % interval
    base = now.replace(second=0, microsecond=0)
    minute = base.minute
    next_minute = ((minute - offset) // interval + 1) * interval + offset
    if next_minute >= 60:
        return (base.replace(minute=offset) + timedelta(hours=1))
    candidate = base.replace(minute=next_minute)
    return candidate if candidate > now else candidate + timedelta(minutes=interval)


def _effective_monitor_minutes() -> int:
    try:
        from smart_money.eco import effective_monitor_minutes
        from database.bot_kv import get_json
        return effective_monitor_minutes(int(SETTINGS.monitor_minutes), get_json)
    except Exception:
        return int(SETTINGS.monitor_minutes)

def _effective_full_scan_minutes() -> int:
    try:
        from smart_money.eco import effective_full_scan_minutes
        from database.bot_kv import get_json
        return effective_full_scan_minutes(int(SETTINGS.full_scan_minutes), get_json)
    except Exception:
        return int(SETTINGS.full_scan_minutes)

def _next_aligned_scan(now: datetime) -> datetime:
    """Next :01/:16/:31/:46 UTC, shortly after a 15m candle closes."""
    try:
        from analysis.tiered_scan import deep_minutes as _tier_deep_minutes
        interval = max(1, int(_tier_deep_minutes()))
    except Exception:
        interval = max(1, SETTINGS.full_scan_minutes)
    # Eco mode overrides to 1h (Telegram toggle) — Ourbit Innovation stays separate
    try:
        interval = max(interval, _effective_full_scan_minutes())
        # If eco active, force 60m regardless of tier (saves 20×)
        from smart_money.eco import is_eco_enabled
        from database.bot_kv import get_json
        if is_eco_enabled(get_json):
            interval = max(interval, 60)
    except Exception:
        pass
    offset = SETTINGS.scan_offset_minute % interval
    base = now.replace(second=0, microsecond=0)
    minute = base.minute
    next_minute = ((minute - offset) // interval + 1) * interval + offset
    if next_minute >= 60:
        return (base.replace(minute=offset) + timedelta(hours=1))
    candidate = base.replace(minute=next_minute)
    return candidate if candidate > now else candidate + timedelta(minutes=interval)


def _realtime_execution_loop() -> None:
    """Independent daemon so lengthy discovery scans cannot delay exits."""
    # Eco mode (Telegram toggle) stretches 3m → 1h, ~80% Railway saving. Innovation stays ON.
    def _eco_interval(default: int) -> int:
        try:
            from smart_money.eco import effective_realtime_seconds
            from database.bot_kv import get_json
            return effective_realtime_seconds(default, get_json)
        except Exception:
            return int(default)
    while not _SHUTDOWN:
        started = time.monotonic()
        with cost_span("background_loop", lane="realtime_execution",
                       operation="cycle"):
            run_realtime_execution_cycle()
        interval = max(2, _eco_interval(int(SETTINGS.realtime_execution_seconds)))
        time.sleep(max(0.2, interval - (time.monotonic() - started)))


def _candidate_monitor_loop() -> None:
    """Confirmation/final-watch monitor independent of long discovery scans.

    R67.2: with ZERO active chains the full pass is one DB SELECT that can
    do nothing — idle ticks stretch to CANDIDATE_MONITOR_IDLE_SECONDS
    (default 20s). The instant any chain exists the cadence snaps back to
    the full 10s; a confirmation waits for CLOSED candles anyway, and
    discovery (not this loop) mints candidates, so no alert can be delayed.
    Eco mode stretches to 1h (Telegram toggle) — Ourbit Innovation untouched."""
    global _LATEST_CANDIDATE_MONITOR_STATS
    def _eco_intervals():
        try:
            from smart_money.eco import effective_candidate_monitor_seconds
            from database.bot_kv import get_json
            base = max(5, int(SETTINGS.candidate_monitor_seconds))
            eco = effective_candidate_monitor_seconds(base, get_json)
            idle = max(eco, int(os.getenv("CANDIDATE_MONITOR_IDLE_SECONDS", "20") or 20))
            # In eco, idle also goes to 1h
            try:
                from smart_money.eco import is_eco_enabled
                if is_eco_enabled(get_json):
                    idle = max(idle, 60)
            except Exception:
                pass
            return eco, idle
        except Exception:
            base = max(5, int(SETTINGS.candidate_monitor_seconds))
            return base, max(base, int(os.getenv("CANDIDATE_MONITOR_IDLE_SECONDS", "20") or 20))
    _idle_ticks = 0
    while not _SHUTDOWN:
        started = time.monotonic()
        interval, idle_interval = _eco_intervals()
        try:
            with cost_span("background_loop", lane="candidate_monitor",
                           operation="cycle"):
                with _CANDIDATE_MONITOR_LOCK:
                    _stats67 = _monitor_candidates_batched()
            _stats67 = dict(_stats67 or {})
            try:
                from database.candidate_store import active_candidate_status_counts
                _book67 = active_candidate_status_counts()
                _stats67["quality_hold_count"] = int(
                    _book67.get("QUALITY_HOLD", 0) or 0)
                _stats67["active_book_count"] = int(_book67.get("TOTAL", 0) or 0)
            except Exception:
                pass
            _LATEST_CANDIDATE_MONITOR_STATS = dict(_stats67)
            _idle_ticks = 0 if int((_stats67 or {}).get("active") or 0) else _idle_ticks + 1
        except Exception as exc:
            print(f"Realtime candidate monitor error: {exc}")
            _idle_ticks = 0
        # R64.4 LINE-WATCH: ticker-priced edge cross alerts (~1 request/30s
        # per market, ALL watched symbols) — instant 1d/3d/1w break/touch
        # without fetching a single candle early.
        try:
            from analysis.line_watch import run_once as _lw_run
            _lw_run()
        except Exception as exc:
            print(f"Line watch error: {exc}")
        _cur67 = interval if _idle_ticks < 3 else idle_interval
        time.sleep(max(0.5, _cur67 - (time.monotonic() - started)))


def _daily_report() -> None:
    try:
        from database.db import get_dashboard_summary, get_strategy_performance
        summary = get_dashboard_summary()
        strategies = get_strategy_performance()[:5]
        lines = [
            "📊 <b>گزارش روزانه سیگنال‌های Confirmed</b>",
            f"کل: {summary['total_signals']} • Win: {summary['wins']} • Loss: {summary['losses']}",
            f"Win Rate: <b>{summary['winrate']}%</b> • Avg PnL: <b>{summary['avg_pnl']:+.2f}%</b>",
            "",
            "🏆 <b>عملکرد Setupها</b>",
        ]
        for item in strategies:
            lines.append(
                f"• {item['strategy_fa']}: {item['wins']}W/{item['losses']}L • {item['winrate']:.1f}%"
            )
        send_message("\n".join(lines))
        from bot.messages_v7 import purge_resolved_alert_posts
        removed = purge_resolved_alert_posts()
        print(f"Daily alert cleanup: removed {removed} resolved posts")
    except Exception as exc:
        print(f"Daily report error: {exc}")


def main() -> None:
    # Combined Railway service runs the scanner in a background thread while
    # Waitress owns the main thread. Python only permits signal handlers in the
    # process main thread, so register them conditionally.
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _request_shutdown)
        signal.signal(signal.SIGINT, _request_shutdown)
    if not os.getenv("TELEGRAM_TOKEN"):
        print("WARNING: TELEGRAM_TOKEN is not set")
    print("📦 Futures delivery policy: "
          + json.dumps(policy_snapshot(), sort_keys=True))

    # ── Viva 09-21 (round-12 incident): a schema hiccup at boot used to kill the
    # scanner thread → the container restarted in a loop → detections, updates
    # and monitors went silent while the dashboard still looked healthy. Boot
    # steps now retry, and a failure is loud but never fatal.
    for _label, _fn in (("candidate store", init_candidate_store),
                        ("v7 schema", init_v7_schema)):
        for _attempt in range(1, 4):
            try:
                _fn()
                break
            except Exception as _boot_exc:
                print(f"⚠️ Boot step '{_label}' failed (attempt {_attempt}/3): {_boot_exc}")
                if _attempt >= 3:
                    print(f"❌ Boot step '{_label}' gave up — scanner continues, "
                          f"schema problems will be retried next cycle.")
                else:
                    time.sleep(5 * _attempt)
    # Crash reconciliation runs before any Telegram worker starts.  Complete
    # chart+text receipts from the previous process are adopted atomically;
    # partial/zero/UNCERTAIN outcomes are quarantined and never replayed.
    try:
        from database.publication_state import reconcile_orphaned_publications
        _pub_reconcile = reconcile_orphaned_publications()
        print(
            "🔐 Publication boot reconciliation: "
            f"examined={_pub_reconcile['examined']} "
            f"adopted={_pub_reconcile['adopted']} "
            f"quarantined={_pub_reconcile['quarantined']} "
            f"partial={_pub_reconcile['partial']} "
            f"zero={_pub_reconcile['zero']} "
            f"uncertain={_pub_reconcile['uncertain']} "
            f"raced={_pub_reconcile['raced']}"
        )
    except Exception as _pub_reconcile_exc:
        print(f"⚠️ Publication boot reconciliation skipped: {_pub_reconcile_exc}")
    # R99p (Viva 10-15, the #18 silence): retire exempt-era chain-per-scan
    # duplicates (same zone+direction open dupes, keep newest) so fresh
    # scenarios flow again. Loud-but-never-fatal like every boot step.
    try:
        from database.candidate_store import retire_open_duplicate_chains as _rd99p
        _duplicate_retired = int(_rd99p() or 0)
        _runtime_hygiene = _retire_private_runtime_backlog()
        print(
            "🧹 Runtime backlog hygiene: "
            f"duplicates={_duplicate_retired} "
            f"terminal={_runtime_hygiene['publication_terminal']} "
            f"quality_expired={_runtime_hygiene['expired_quality_hold']} "
            f"disabled_tf={_runtime_hygiene['disabled_tf_quality_hold']} "
            f"expiry_backfilled={_runtime_hygiene['expiry_backfilled']}"
        )
    except Exception as _rd99p_exc:
        print(f"⚠️ Boot hygiene skipped: {_rd99p_exc}")
    # Viva 2026-09-11: deploy heartbeat — the DB becomes proof-of-life, so we
    # never have to guess whether the NEW build is actually running.
    try:
        from database.bot_kv import set_json as _boot_set
        # Viva 2026-09-14: no more hand-edited build strings — the truth is the
        # stamped commit (BUILD_INFO, committed one ref behind by design) plus
        # the Railway APP_VERSION env. If either is stale, it is stale visibly.
        _bi = "local"
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "BUILD_INFO")) as _bif:
                _bi = _bif.read().strip()[:40]
        except Exception:
            _bi = os.getenv("COMMIT_SHA", "local")[:12]
        _boot_set("boot_version", {
            "sha": _bi,
            "build": os.getenv("APP_VERSION", "dev"),
            "round": "R67.2",   # bumped per round so the KV proves WHICH code booted
            "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
    except Exception as _boot_exc:
        print(f"boot_version heartbeat skipped: {_boot_exc}")
    try:
        repaired = repair_legacy_tp1_misclassified_results()
        print(f"🔎 Legacy protected-exit audit: repaired={repaired}")
    except Exception as exc:
        print(f"Legacy TP1 repair skipped: {exc}")
    # Building the dynamic universe is a deep network pass.  Do not perform it
    # synchronously merely to count a disabled startup message; discovery owns
    # that work in its independent lane below.
    if SETTINGS.startup_message_enabled:
        def _startup_notice():
            try:
                symbols, _ = UNIVERSE.get()
                send_startup_message(len(symbols))
            except Exception as exc:
                print(f"Startup universe/message skipped: {exc}")
        _start_background_once("viva-startup-notice", _startup_notice)
    try:
        start_command_listener()
        print("🤖 Telegram command listener active")
    except Exception as exc:
        print(f"Command listener error: {exc}")

    _start_background_once("viva-realtime-execution", _realtime_execution_loop)
    _start_background_once("viva-candidate-monitor", _candidate_monitor_loop)
    print(f"⚡ Realtime execution monitor active • every {SETTINGS.realtime_execution_seconds}s")
    print(f"⚡ Candidate monitor active • every {SETTINGS.candidate_monitor_seconds}s")

    now = datetime.now(timezone.utc)
    # The scheduler owns clocks only; every potentially long lane has an
    # independent single-flight worker. Discovery/Spot keep independent due
    # clocks, while their memory-heavy bodies share the 1-GiB safety gate.
    _hb = {"next": 0.0, "loops": 0, "scans": 0, "monitors": 0,
           "spot_runs": 0, "last_scan": None, "last_monitor": None,
           "stats": {}, "mon_stats": {}, "spot_stats": {}}

    def _write_heartbeat(payload: dict) -> None:
        payload = dict(payload)
        payload["when"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload["pid"] = os.getpid()
        payload["discovery_running"] = bool(
            _DISCOVERY_THREAD[0] is not None and _DISCOVERY_THREAD[0].is_alive())
        payload["spot_running"] = bool(
            _SPOT_THREAD[0] is not None and _SPOT_THREAD[0].is_alive())
        try:
            from database.bot_kv import set_json as _hb_set
            _hb_set("scanner_heartbeat", payload)
        except Exception as _hb_exc:
            print(f"heartbeat write skipped: {_hb_exc}")
        print(f"♥ HEARTBEAT • {payload['when']} • {payload.get('stage', 'loop')} • "
              f"scans={payload.get('scans', 0)} monitors={payload.get('monitors', 0)} "
              f"discovery_running={int(payload['discovery_running'])} "
              f"spot_running={int(payload['spot_running'])}")

    def _launch_discovery(trigger: str) -> bool:
        if not _setup_deep_scan_enabled():
            # Hypermany: setup deep scan is off (no discovery pass, no cost).
            _hb["setup_deep_skipped"] = _hb.get("setup_deep_skipped", 0) + 1
            return False
        started_at = datetime.now(timezone.utc)

        def _job():
            try:
                _hb["stats"] = dict(
                    _run_heavy_lane("discovery", run_discovery_scan) or {})
                _hb["last_scan_finished"] = datetime.now(timezone.utc).strftime("%H:%M")
            except Exception as exc:
                _hb["stats"] = {"errors": 1, "last_error": str(exc)[:240]}
                print(f"discovery pass thread failed ({trigger}): {exc}")

        thread = _start_singleflight(
            _DISCOVERY_THREAD, "viva-discovery-pass", _job)
        if thread is None:
            print("discovery pass still running — slot skipped, no stacking")
            return False
        _hb["scans"] += 1
        _hb["last_scan"] = started_at.strftime("%H:%M")
        _hb["discovery_trigger"] = trigger
        return True

    def _launch_scheduled_monitor() -> bool:
        started_at = datetime.now(timezone.utc)

        def _job():
            try:
                _hb["mon_stats"] = dict(run_monitor_cycle() or {})
            except Exception as exc:
                _hb["mon_stats"] = {"errors": 1, "last_error": str(exc)[:240]}
                print(f"scheduled monitor thread failed: {exc}")

        thread = _start_singleflight(
            _SCHEDULED_MONITOR_THREAD, "viva-scheduled-monitor", _job)
        if thread is None:
            print("scheduled monitor still running — slot skipped, no stacking")
            return False
        _hb["monitors"] += 1
        _hb["last_monitor"] = started_at.strftime("%H:%M")
        return True

    def _launch_spot() -> bool:
        def _job():
            try:
                _hb["spot_stats"] = dict(
                    _run_heavy_lane("spot", run_spot_scan) or {})
            except Exception as exc:
                _hb["spot_stats"] = {"errors": 1, "last_error": str(exc)[:240]}
                print(f"spot pass thread failed: {exc}")

        thread = _start_singleflight(_SPOT_THREAD, "viva-spot-pass", _job)
        if thread is None:
            print("spot pass still running — slot skipped, no stacking")
            return False
        _hb["spot_runs"] += 1
        _hb["last_spot"] = datetime.now(timezone.utc).strftime("%H:%M")
        return True

    next_scan = _next_aligned_scan(datetime.now(timezone.utc))
    next_spot = datetime.now(timezone.utc) + timedelta(minutes=2)
    next_monitor = _next_aligned(
        datetime.now(timezone.utc), _effective_monitor_minutes(), SETTINGS.monitor_offset_minute
    )
    if SETTINGS.run_scan_on_start:
        _launch_discovery("startup")
    _write_heartbeat({"stage": "boot", "scans": _hb["scans"],
                      "monitors": _hb["monitors"], "spot_runs": 0})
    last_daily_report = ""
    last_weekly_digest = ""
    # Telegram allows ordinary Bot API deletion for less than 48 hours.  A
    # bounded half-hour sweep retires unresolved warnings at 24h and resolved
    # packages after their short closure grace, while DB monitoring continues.
    _next_tg_retention = time.monotonic() + 60.0
    try:
        _tg_retention_interval = max(
            300.0, float(os.getenv("TELEGRAM_RETENTION_SWEEP_SECONDS", "1800") or 1800))
    except (TypeError, ValueError):
        _tg_retention_interval = 1800.0
    _next_data_retention = time.monotonic() + (
        60.0 if str(os.getenv("RETENTION_APPLY", "1") or "1").lower()
        in {"1", "true", "on", "yes"} else 300.0
    )
    _data_retention_interval = 24.0 * 3600.0
    try:
        from smart_money.eco import is_eco_enabled
        from database.bot_kv import get_json as _eco_kv
        _eco_on = is_eco_enabled(_eco_kv)
    except Exception:
        _eco_on = False
    _spot_schedule_note = ("spot disabled" if not _spot_enabled()
                           else "spot clock in 2m (RAM-serialized)")
    if _eco_on:
        _spot_schedule_note += " • 🌙 Eco 1h"
    print(
        f"Scheduler active • next discovery {next_scan.isoformat(timespec='minutes')} • "
        f"{_spot_schedule_note} • monitor every {_effective_monitor_minutes()} minutes"
        f"{' (Eco 1h)' if _eco_on else ''} • Ourbit Exclusive always ON"
    )

    # Heartbeat is durable proof that the scheduler keeps ticking even while
    # either deep lane is still busy.
    while not _SHUTDOWN:
        now = datetime.now(timezone.utc)
        _hb["loops"] += 1
        if now >= next_monitor:
            with cost_span("scheduler", lane="monitor",
                           operation="dispatch"):
                _launch_scheduled_monitor()
            next_monitor = _next_aligned(
                datetime.now(timezone.utc), _effective_monitor_minutes(), SETTINGS.monitor_offset_minute
            )
        if now >= next_scan:
            _launch_discovery("scheduled")
            next_scan = _next_aligned_scan(datetime.now(timezone.utc))
        # ── Spot keeps its own due clock/single-flight slot. Its heavy body is
        # RAM-serialized with discovery; scheduler/monitor/exits never block.
        # r56 RAILWAY OPTIMISATION (his «بهینه‌سازی ریلوی فراموش نشه»): the
        # pass takes ~8.5 min (24 symbols × 6 TFs) and used to run INLINE in
        # this loop — every monitor/confirm cycle stalled for it («ستاپ‌ها
        # کم‌کار شدند» had a second, mechanical cause). It now runs in its
        # own single-flight thread; a still-running pass skips its slot
        # instead of stacking.
        if now >= next_spot and _spot_enabled():
            _launch_spot()
            try:
                from analysis.tiered_scan import spot_deep_minutes as _tier_spot_deep
                _spot_min99 = _tier_spot_deep()
            except Exception:
                _spot_min99 = max(15, int(os.getenv("SPOT_SCAN_MINUTES", "15") or 15))
            # Eco mode: spot 3m→1h (always ON for Innovation, but this is VSMS spot)
            try:
                from smart_money.eco import is_eco_enabled
                from database.bot_kv import get_json
                if is_eco_enabled(get_json):
                    _spot_min99 = max(int(_spot_min99), 60)
            except Exception:
                pass
            next_spot = now + timedelta(minutes=_spot_min99)
        if time.time() >= _hb["next"]:
            _hb["next"] = time.time() + 300
            _write_heartbeat({
                "stage": "loop",
                "scans": _hb["scans"], "monitors": _hb["monitors"],
                "spot_runs": _hb["spot_runs"],
                "last_scan": _hb["last_scan"], "last_monitor": _hb["last_monitor"],
                "last_spot": _hb.get("last_spot"),
                "scan_stats": _hb["stats"], "monitor_stats": _hb["mon_stats"],
                "spot_stats": _hb["spot_stats"],
            })
            try:
                from data.fetcher import (cost_counters as _cc,
                                          market_cache_stats as _mcs)
                _c = _cc()
                _cache = _mcs()
                print(f"📉 COST · kline calls={_c['kline_calls']} "
                      f"(cache hits={_c['kline_cache_hits']} "
                      f"fresh_coalesced={_c.get('tape_fresh_coalesced', 0)} "
                      f"idle_skip={_c.get('tape_idle_skips', 0)}) • "
                      f"last scan skipped_unchanged={_hb['stats'].get('skipped_unchanged', 0)}"
                      f"/{_hb['stats'].get('symbols', 0)}")
                _qhold = _LATEST_CANDIDATE_MONITOR_STATS.get(
                    "quality_hold_count")
                if _qhold is None:
                    try:
                        from database.candidate_store import active_candidate_status_counts
                        _qhold = active_candidate_status_counts().get("QUALITY_HOLD", 0)
                    except Exception:
                        _qhold = None
                from runtime_cost_guard import observe_runtime_metrics
                _publish_runtime_cost_guard(observe_runtime_metrics(
                    int(_c.get("kline_calls", 0) or 0),
                    tape_cold_fetches=int(_c.get("tape_cold_fetches", 0) or 0),
                    tape_evictions=int(_c.get("tape_evictions", 0) or 0),
                    quality_hold_count=_qhold,
                    tape_entries=int(_cache.get("tapes", 0) or 0),
                    tape_cap=int(_cache.get("tape_cap", 0) or 0),
                ))
            except Exception:
                pass
            print(f"   last discovery={_hb['last_scan']} {_hb['stats']} • "
                  f"last monitor={_hb['last_monitor']}")
        if (time.monotonic() >= _next_tg_retention
                and str(os.getenv("TELEGRAM_RETENTION_ENABLED", "1") or "1").lower()
                    not in {"0", "false", "off", "no"}):
            _next_tg_retention = time.monotonic() + _tg_retention_interval
            if _start_singleflight(
                    _TELEGRAM_RETENTION_THREAD, "viva-telegram-retention",
                    _telegram_retention_job) is None:
                print("Telegram retention still running — slot skipped, no stacking")
        if time.monotonic() >= _next_data_retention:
            _next_data_retention = time.monotonic() + _data_retention_interval
            if _start_singleflight(
                    _DATA_RETENTION_THREAD, "viva-data-retention",
                    _data_retention_job) is None:
                print("Data retention still running — slot skipped, no stacking")
        report_key = now.strftime("%Y-%m-%d")
        if now.hour == 8 and now.minute < 2 and report_key != last_daily_report:
            _daily_report()
            last_daily_report = report_key
        # PROP-3 (Viva 09-16): Friday 19:00 Tehran — one chic per-setup
        # results digest into the results + journal channels.
        teh_now = datetime.now(timezone(timedelta(hours=3, minutes=30)))
        _iso = teh_now.isocalendar()
        week_key = f"{_iso[0]}-W{_iso[1]:02d}"
        if (teh_now.weekday() == 4 and teh_now.hour == 19 and teh_now.minute < 2
                and week_key != last_weekly_digest):
            try:
                from bot.messages_v7 import send_weekly_results_digest
                send_weekly_results_digest()
            except Exception as exc:
                print(f"Weekly digest error: {exc}")
            last_weekly_digest = week_key
        time.sleep(5)
    print("Viva Signal Bot stopped cleanly")


if __name__ == "__main__":
    main()
