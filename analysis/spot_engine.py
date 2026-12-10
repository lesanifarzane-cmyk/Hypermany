"""SPOT engine — phase 1 (Viva 09-22: «هیچی از اسپات نگفتی، آماده است؟»).

Rules he fixed for spot, verbatim:

* two families only: **TLBREAK** + **TECHCLASSIC** («تی‌ال‌بریک و تکنیکال کلاسیک»);
* **LONG only**; only **bullish** patterns (falling wedge · descending trendline
  break · ascending/continuation triangle · bullish rectangle) «دقیقا دقیق همین»
  CryptoCove shapes;
* Spot trigger timeframes are **4h · 1d · 3d · 1w**; legacy 8h/12h views are retired from every public Spot path;
* **LOG scale** chart; pivots extended; supply/demand boxes; a green vertical
  measured-move box (upward, with value + % label) — the box he wants on SPOT
  only (futures charts carry none);
* no lower-timeframe re-watch after the scan; **touch = final warning**,
  **close above the area = confirmation**;
* stop strictly behind the latest causal LocalBase; TP3 at least 2.5R from
  that stop and Entry→TP3 split into three equal price segments; volume /
  smart-money / on-chain may only ADVANCE confidence, never gate.

This module produces fully-formed, already-confirmed spot signals: the entry is
the closed candle that broke the shape's upper side, so there is no waiting
state on the spot channel.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

import os
import hashlib
import json
import math
import pandas as pd

# Spot-only quality contract: synthetic 8h/12h trigger views are retired.
SPOT_SHORT_TFS = ("4h",)
SPOT_MID_TFS = ("1d",)
SPOT_LONG_TFS = ("3d", "1w")
SPOT_TRIGGERS = SPOT_SHORT_TFS + SPOT_MID_TFS + SPOT_LONG_TFS
SPOT_SETUPS = ("TLBREAK", "TECHCLASSIC")

# Quality beats quantity, but LIVE (4h/1d) and MACRO (1d/3d/1w) are two
# independent products.  Each owns its own hard daily optional-artwork budget;
# spending one lane can never consume, reserve, lend, or borrow the other lane's
# seats.  Required Domino lifecycle charts bypass both optional budgets below.
def _spot_optional_chart_cap(env_name: str, fallback: int = 10) -> int:
    try:
        return max(1, min(10, int(os.getenv(env_name, str(fallback)) or fallback)))
    except Exception:
        return int(fallback)


# Backward-compatible name: it now means the LIVE lane ceiling only.
SPOT_NEW_CHART_DAILY_CAP = _spot_optional_chart_cap(
    "SPOT_LIVE_CHART_DAILY_CAP",
    _spot_optional_chart_cap("SPOT_NEW_CHART_DAILY_CAP", 10),
)
SPOT_LIVE_CHART_DAILY_CAP = SPOT_NEW_CHART_DAILY_CAP
SPOT_MACRO_CHART_DAILY_CAP = _spot_optional_chart_cap(
    "SPOT_MACRO_CHART_DAILY_CAP", 10)
# Compatibility export for old imports; there is no shared pool/reservation.
SPOT_MACRO_CHART_DAILY_RESERVE = SPOT_MACRO_CHART_DAILY_CAP

# ── ROUND 16 DECOUPLING (Viva 09-22, verbatim: «هیچ ارتباطی بین ستاپ‌های
# فیوچرز و اسپات نباید وجود داشته باشه»): the spot engine must never share a
# setup identity with the futures five — the previous phase wrongly stamped
# spot rows as TLBREAK/TECHCLASSIC, which collides with the futures licence
# keys on the same (symbol, tf). SPOTBREAK is spot's OWN setup code: its
# licence, chains, dedupe and statistics live in their own namespace. The
# engine only borrows the pattern-LIBRARY helpers (a shared vocabulary, not a
# shared setup).
SPOT_SETUP_CODE = "SPOTBREAK"

# Spot horizon law: 4h = short, 1d = medium, 3d/1w = long.
# The retired synthetic 8h/12h views remain available to non-Spot consumers in
# shared fetcher maps, but cannot enter this detector, ID, chart, or alert lane.

# his band law for these timeframes (round 15): the ladder never sits closer
# than this to the entry, whatever the structure says
# r57 (Viva: «ترند ۳ روزه شکسته واسش ۳ تا تی پی یک سنی اعلام شده؟؟ تناسب
# کجاست؟»): the path must be PROPORTIONAL to the timeframe — a 3d break
# cannot promise a one-hour move. Bigger candle → bigger honest path.
MIN_PATH_PCT_BY_TF = {"4h": 6.0, "1d": 14.0, "3d": 20.0, "1w": 28.0}
# Same canonical contract as futures: three equal price steps, 60/20/20 exits.
SPOT_WEIGHTS = (60.0, 20.0, 20.0)

# his stop law for spot (09-22): «استاپ هم ۱۰ درصد خوبه» — the structural stop
# never stretches beyond 10% even on the daily/3-day tape
SPOT_STOP_CAP_PCT = 10.0

_SPOT_STYLE_BY_TF = {"4h": "SWING", "1d": "GRAND",
                     "3d": "GRAND", "1w": "GRAND"}


def _atr(df: pd.DataFrame, k: int = 14) -> float:
    try:
        return float((df["high"] - df["low"]).tail(k).mean() or 0.0)
    except Exception:
        return 0.0


def _spot_principal_patterns(df: pd.DataFrame, tf: str) -> list:
    """One complete structure from Spot's dedicated engine, or nothing.

    Generic setup-pattern detection is intentionally not a fallback: flattening
    a complete wedge/channel/triangle into an unrelated single trendline is the
    production regression this boundary prevents.
    """
    try:
        from analysis.spot_adapter import detect_spot_patterns
        try:
            return detect_spot_patterns(
                df, str(tf or "").lower(), include_macro=False)
        except TypeError as exc:
            # Rolling-test/rolling-deploy compatibility for old two-argument
            # adapter shims. Real adapter defects are not hidden.
            if "include_macro" not in str(exc):
                raise
            return detect_spot_patterns(df, str(tf or "").lower())
    except Exception as exc:
        print(f"Spot principal geometry skipped {str(tf).upper()}: {exc}")
        return []


def _minor_swing_low(df: pd.DataFrame, lookback: int = 12) -> float:
    """The last swing low the bullish premise would be invalidated behind."""
    try:
        lows = df["low"].astype(float).to_numpy()
        n = len(lows)
        best = float(lows[-lookback:].min())
        for i in range(n - 3, max(2, n - 40), -1):
            if lows[i] <= lows[i - 1] and lows[i] <= lows[i + 1] and \
                    lows[i] <= lows[i - 2] and lows[i] <= lows[i + 2]:
                return float(lows[i]) if float(lows[i]) < best else best
        return best
    except Exception:
        return float(df["low"].tail(lookback).min())


def _upper_edge(pattern: dict, n: int) -> Optional[float]:
    """The pattern's upper side, projected to the newest bar."""
    try:
        lines = pattern.get("lines") or []
        from analysis.render_kit import line_y as _ly     # calibrated (log) geometry
        vals = [float(_ly(l, n)) for l in lines]
        if not vals:
            return None
        if pattern.get("shape") == "box":
            return float(max(vals))
        return float(max(vals))          # wedges/channels: the upper boundary
    except Exception:
        return None


def bullish_pattern_ok(pattern: dict, close: float, upper: Optional[float]) -> bool:
    """LONG-only filter: the shape must lean bullish, or be neutral and already
    broken to the upside (his «شکست صعودی = تأیید»)."""
    kind = str(pattern.get("type") or "NONE").upper()
    # CryptoCove Law (Viva 10-03): Breaking ABOVE a descending channel or
    # falling wedge is the classic bullish reversal breakout.
    if kind in ("CHANNEL_DESCENDING", "WEDGE_FALLING", "FALLING_WEDGE") and upper is not None:
        return close > float(upper)
    bias = str(pattern.get("bias") or "NEUTRAL").upper()
    if bias == "BULL":
        return True
    if bias == "BEAR":
        return False
    return upper is not None and close > float(upper)


def _fresh(d: pd.DataFrame, tf: str) -> bool:
    """The freshness law of round 15 (extracted so the alert ladder obeys the
    same rule): 4h/1d act on the just-closed candle, 3d/1w only at their own
    close — otherwise the «entry» would be a days-old price."""
    try:
        _now = pd.Timestamp(datetime.now(timezone.utc)).tz_localize(None)
        _last = pd.Timestamp(d["timestamp"].iloc[-1])
        if _last.tzinfo is not None:
            _last = _last.tz_convert("UTC").tz_localize(None)
        _tf_hours = {"4h": 4, "1d": 24, "3d": 72, "1w": 168}.get(tf, 24)
        _bucket_end = _last + pd.Timedelta(hours=_tf_hours)
        _age_h = (_now - _bucket_end).total_seconds() / 3600.0
        # R62-ARENA (audit S3): «just-closed» = until the NEXT close of the
        # same TF (4h → 4h, 1d → 24h); 3d/1w keep 30h.
        _limit_h = float(_tf_hours) if tf in ("4h", "1d") else 30.0
        return _age_h <= _limit_h
    except Exception:
        return True


def spot_risk_levels(close: float, upper: float, lower_vals: list,
                     atr: float, path_abs: float, swing_low: float,
                     df_highs=None, base_frame: Optional[pd.DataFrame] = None,
                     source_tf: str = "") -> dict:
    """Canonical Spot stop + three-target geometry.

    Production callers provide ``base_frame``.  The stop then sits strictly
    behind that frame's latest causal LocalBase plus the standard structural
    buffer; failure to identify a base is fail-closed.  ``swing_low`` remains
    only as a compatibility fallback for direct/legacy callers that have no
    frame.  TP3 is at least 2.5R from the *final buffered stop*, and the route
    is split into three equal price segments with 60/20/20 exit weights.
    """
    close = float(close)
    path = float(path_abs)
    atr = float(atr) if atr and atr > 0 else path / 4.0
    base_stop = None
    if base_frame is not None:
        from analysis.execution_integrity_r29 import local_base_stop
        base_stop = local_base_stop(
            base_frame, "LONG", close, source_tf=str(source_tf or ""))
        if not base_stop.get("valid"):
            return {"valid": False,
                    "reason": str(base_stop.get("reason") or "LOCAL_BASE_MISSING"),
                    "local_base_stop": base_stop, "sl": 0.0, "targets": []}
        sl = float(base_stop["stop"])
    else:
        # Legacy/direct-call compatibility. Every live scan path passes a frame.
        sl = float(swing_low)
        if not (sl > 0 and sl < close):
            sl = close * (1.0 - 0.02)

    try:
        _hs = sorted({float(v) for v in (df_highs or [])
                      if close * 1.002 < float(v) <= close + 1.15 * path})
    except Exception:
        _hs = []
    raw_final = max(_hs) if _hs else close + path
    cap_final = close + 1.10 * path
    floor_final = close + max(1.8 * atr, 0.55 * path, 0.015 * close)
    structural_tp3 = min(max(raw_final, floor_final), cap_final)
    if structural_tp3 <= close:
        structural_tp3 = close + max(path, 1.8 * atr, 0.015 * close)

    from analysis.trade_management import MIN_FINAL_REWARD_R
    risk = max(close - sl, 0.0)
    if risk <= 0:
        return {"valid": False, "reason": "RISK_INVALID",
                "local_base_stop": base_stop or {}, "sl": float(sl), "targets": []}
    minimum_tp3 = close + MIN_FINAL_REWARD_R * risk
    tp3 = max(structural_tp3, minimum_tp3)
    step = (tp3 - close) / 3.0
    tp1 = close + step
    tp2 = close + 2.0 * step
    return {
        "valid": True,
        "sl": float(sl),
        "targets": [float(tp1), float(tp2), float(tp3)],
        "weights": list(SPOT_WEIGHTS),
        "local_base_stop": dict(base_stop or {}),
        "minimum_final_reward_r": float(MIN_FINAL_REWARD_R),
        "minimum_reward_applied": bool(structural_tp3 + 1e-12 < minimum_tp3),
        "target_cap_overridden_for_min_r": bool(structural_tp3 + 1e-12 < minimum_tp3),
        "final_reward_r": float((tp3 - close) / risk),
        "structural_final_target": float(structural_tp3),
        "plan_schema": "CANONICAL_3X_60_20_20_MIN_2_5R_V2",
    }


def _structural_weight(pat: dict) -> float:
    """r58 SUPERIORITY LAW (Viva: «اگر از دورتر و با کندل‌های بیشتری ببینیم یک
    ترند دیگر بالای قیمت است یا ضلع یک الگو بالای قیمت است، آن معتبرتر است و
    باید ملاک قرار بگیره»): the reference structure is the WIDER-SPAN, MORE-
    TOUCH one — span of the drawn edges × their validated touch count."""
    try:
        x0 = min(float(l.get("x0", 0)) for l in (pat.get("lines") or []))
        x1 = max(float(l.get("x1", 0)) for l in (pat.get("lines") or []))
        touches = sum(max(len(l.get("points") or []),
                          int(l.get("touch_count") or 0))
                      for l in (pat.get("lines") or []))
        span = max(1.0, x1 - x0)
        return span * max(1.0, float(touches))
    except Exception:
        return 0.0


def spot_fetch_limits() -> dict:
    """Spot-only deep history budget; futures candle depths stay untouched."""
    from analysis.candle_counts import fetch_limits
    limits = fetch_limits(SPOT_TRIGGERS)
    # Eight hundred daily bars preserve the requested October-2024 context at
    # the frozen November-2026 edge.  Derived 3d/1w frames ride the one-time
    # durable daily store, so this does not paginate on every scan.
    limits.update({"4h": 420, "1d": 800, "3d": 420, "1w": 420})
    return limits


def _item_pattern(item) -> dict:
    try:
        if isinstance(item, dict):
            return dict((item.get("pattern_commands") or [{}])[0] or {})
        md = getattr(item, "metadata", None) or {}
        return dict((md.get("render_patterns") or md.get("pattern_commands")
                     or [{}])[0] or {})
    except Exception:
        return {}


def spot_geometry_quality(item) -> float:
    """Comparable strength of public geometry; target distance is irrelevant."""
    pattern = _item_pattern(item)
    try:
        precomputed = float(pattern.get("spot_geometry_quality") or 0.0)
        if precomputed > 0:
            return precomputed
        lines = list(pattern.get("lines") or [])
        if not lines:
            return 0.0
        counts, spans, last = [], [], []
        for line in lines:
            touches = sorted({int(x) for x in (line.get("touch_indices") or [])})
            count = int(line.get("touch_count") or len(touches))
            counts.append(count)
            spans.append((max(touches) - min(touches)) if len(touches) >= 2 else 0)
            last.append(max(touches) if touches else 0)
        weak = min(counts)
        total = sum(counts)
        span = min(spans)
        balance = min(spans) / max(spans) if max(spans) > 0 else 0.0
        recency = min(last)
        return float(100.0 * weak + 18.0 * total + 0.35 * min(span, 420)
                     + 35.0 * balance + 0.05 * recency)
    except Exception:
        return 0.0


def _item_geometry_id(item) -> str:
    """Return the detector-owned fingerprint used to isolate one Spot chain."""
    if isinstance(item, dict):
        fingerprint = str(item.get("spot_pattern_id")
                          or item.get("geometry_id") or "").strip().lower()
    else:
        metadata = getattr(item, "metadata", None) or {}
        fingerprint = str(metadata.get("spot_pattern_id")
                          or metadata.get("geometry_id") or "").strip().lower()
    if fingerprint:
        return fingerprint
    pattern = _item_pattern(item)
    fingerprint = str(pattern.get("spot_pattern_id")
                      or pattern.get("geometry_id") or "").strip().lower()
    if fingerprint:
        return fingerprint
    try:
        return str(spot_pattern_fingerprint(pattern) or "").strip().lower()
    except Exception:
        return ""


def select_best_spot_timeframe(items: List) -> List:
    """Keep the strongest observed stage of every exact Spot geometry.

    A seat is ``Symbol+TF+fingerprint``. Distinct valid geometries therefore
    each retain an independent Initial and lifecycle chain; only duplicate
    observations of the *same* geometry compete. Retired MACRO rows remain
    excluded, and target distance never participates in ranking.
    """
    best: Dict[str, tuple] = {}
    for item in list(items or []):
        if isinstance(item, dict):
            symbol = str(item.get("symbol") or "").upper()
            stage = str(item.get("stage") or "")
            tf = str(item.get("tf") or "").lower()
            pattern = _item_pattern(item)
            is_macro = bool(item.get("spot_macro") or pattern.get("spot_macro"))
        else:
            symbol = str(getattr(item, "symbol", "") or "").upper()
            metadata = getattr(item, "metadata", None) or {}
            stage = str(metadata.get("spot_alert_stage")
                        or getattr(item, "status", "") or "")
            tf = str(getattr(item, "trigger_timeframe", "") or "").lower()
            is_macro = bool(metadata.get("spot_macro"))
        if not symbol or is_macro:
            continue
        geometry_id = _item_geometry_id(item)
        # Fingerprint-less rows cannot prove chain identity. Keep a deterministic
        # legacy bucket for read compatibility, but current detector rows always
        # carry a detector-owned fingerprint before publication.
        owner = f"{symbol}|LIVE|{tf}|{geometry_id or 'legacy'}"
        quality = spot_geometry_quality(item)
        rank = int(STAGE_RANK.get(stage.upper(), 0)) if "STAGE_RANK" in globals() else 0
        current = best.get(owner)
        if current is None or (rank, quality) > (current[0], current[1]):
            best[owner] = (rank, quality, item)
    return [entry[2] for entry in sorted(
        best.values(), key=lambda entry: (entry[0], entry[1]), reverse=True)]


def select_strongest_spot_scan_items(warnings: List,
                                      confirmations: List) -> tuple[List, List]:
    """Arbitrate each exact geometry before any render or side effect.

    Warning and confirmation observations of one fingerprint compete, while
    separate Symbol+TF+fingerprint chains never suppress one another.
    """
    warning_ids = {id(item) for item in list(warnings or [])}
    confirmation_ids = {id(item) for item in list(confirmations or [])}
    selected = select_best_spot_timeframe(
        list(warnings or []) + list(confirmations or []))
    selected_warnings = [item for item in selected if id(item) in warning_ids]
    selected_confirmations = [
        item for item in selected if id(item) in confirmation_ids]
    return selected_warnings, selected_confirmations


def spot_symbol_owner_key(symbol: str, tf: str = "", window: str = "") -> str:
    """Owner key: live stays cross-TF; an explicit macro TF is independent."""
    sym = str(symbol or "").upper()
    if str(window or "").upper() == "MACRO":
        return f"SPOT_SYMBOL_OWNER|{sym}|MACRO|{str(tf or '').upper()}"
    return f"SPOT_SYMBOL_OWNER|{sym}"


def _spot_budget_day() -> str:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Tehran")).date().isoformat()
    except Exception:
        return datetime.now(timezone.utc).date().isoformat()


def _spot_budget_counts(raw) -> dict:
    """Normalize legacy receipts into two independent lane counters.

    A pre-isolation integer had no lane identity, so it is conservatively
    attributed to LIVE only.  It must never make MACRO look spent.
    """
    try:
        if isinstance(raw, dict):
            live = max(0, min(int(raw.get("live") or 0),
                              SPOT_LIVE_CHART_DAILY_CAP))
            macro = max(0, min(int(raw.get("macro") or 0),
                               SPOT_MACRO_CHART_DAILY_CAP))
            legacy_total = max(0, int(raw.get("total") or 0))
            if legacy_total > live + macro:
                live = min(SPOT_LIVE_CHART_DAILY_CAP,
                           live + legacy_total - live - macro)
            return {"total": live + macro, "live": live, "macro": macro}
        live = max(0, min(int(raw or 0), SPOT_LIVE_CHART_DAILY_CAP))
        return {"total": live, "live": live, "macro": 0}
    except Exception:
        # Corrupt accounting fails closed within each lane, never across lanes.
        return {"total": (SPOT_LIVE_CHART_DAILY_CAP
                          + SPOT_MACRO_CHART_DAILY_CAP),
                "live": SPOT_LIVE_CHART_DAILY_CAP,
                "macro": SPOT_MACRO_CHART_DAILY_CAP}


def _spot_budget_lane(value: str) -> str:
    return "MACRO" if str(value or "").upper() == "MACRO" else "LIVE"


def _spot_budget_lane_cap(value: str) -> int:
    return (SPOT_MACRO_CHART_DAILY_CAP
            if _spot_budget_lane(value) == "MACRO"
            else SPOT_LIVE_CHART_DAILY_CAP)


def spot_chart_budget_available(lane: str = "LIVE", *,
                                allow_reserved_live: bool = False,
                                required_lifecycle: bool = False) -> bool:
    """Admission for optional art, isolated by LIVE/MACRO owner.

    ``allow_reserved_live`` remains only for call compatibility and has no
    effect: there is no shared pool to borrow from.  Required Domino lifecycle
    nodes are integrity obligations and always bypass optional-art ceilings.
    """
    del allow_reserved_live
    if _spot_budget_lane(lane) == "MACRO":
        return False
    if required_lifecycle:
        return True
    try:
        from database.bot_kv import get_json
        state = dict(get_json("spot_quality_chart_budget", {}) or {})
        counts = _spot_budget_counts(state.get(_spot_budget_day()))
        owner = _spot_budget_lane(lane).lower()
        return int(counts[owner]) < _spot_budget_lane_cap(lane)
    except Exception:
        return False


def spot_chart_budget_commit(lane: str = "LIVE", *,
                             required_lifecycle: bool = False) -> int:
    """Record one local chart; retired MACRO accounting is immutable."""
    if _spot_budget_lane(lane) == "MACRO":
        return 0
    try:
        from database.bot_kv import get_json, set_json
        day = _spot_budget_day()
        owner = _spot_budget_lane(lane).lower()
        if required_lifecycle:
            state = dict(get_json("spot_required_chart_receipts", {}) or {})
            state = {str(k): v for k, v in state.items() if str(k) >= day}
            counts = dict(state.get(day) or {})
            counts[owner] = int(counts.get(owner) or 0) + 1
            counts["total"] = int(counts.get("live") or 0) + int(
                counts.get("macro") or 0)
            counts["schema"] = "REQUIRED_LIFECYCLE_UNCAPPED_V2"
            state[day] = counts
            set_json("spot_required_chart_receipts", state)
            return int(counts["total"])
        state = dict(get_json("spot_quality_chart_budget", {}) or {})
        state = {str(k): v for k, v in state.items() if str(k) >= day}
        counts = _spot_budget_counts(state.get(day))
        if int(counts[owner]) < _spot_budget_lane_cap(lane):
            counts[owner] = int(counts[owner]) + 1
        counts["total"] = int(counts["live"]) + int(counts["macro"])
        counts["schema"] = "LANE_ISOLATED_V2"
        state[day] = counts
        set_json("spot_quality_chart_budget", state)
        return int(counts["total"])
    except Exception:
        return 0 if required_lifecycle else _spot_budget_lane_cap(lane)


def spot_chart_budget_slots_left(lane: str = "") -> int:
    """Remaining optional slots; no lane can reduce the other's result."""
    try:
        from database.bot_kv import get_json
        state = dict(get_json("spot_quality_chart_budget", {}) or {})
        counts = _spot_budget_counts(state.get(_spot_budget_day()))
        if str(lane or "").strip():
            if _spot_budget_lane(lane) == "MACRO":
                return 0
            return max(0, SPOT_LIVE_CHART_DAILY_CAP - int(counts["live"]))
        return max(0, SPOT_LIVE_CHART_DAILY_CAP - int(counts["live"]))
    except Exception:
        return 0


def _spot_item_is_macro(item) -> bool:
    if isinstance(item, dict):
        pattern = _item_pattern(item)
        return bool(item.get("spot_macro")
                    or str(item.get("spot_lane") or "").upper() == "MACRO"
                    or pattern.get("spot_macro")
                    or str(pattern.get("spot_lane") or "").upper() == "MACRO")
    md = getattr(item, "metadata", None) or {}
    return bool(md.get("spot_macro")
                or str(md.get("spot_lane") or "").upper() == "MACRO")


def prioritize_spot_macro_items(items: List) -> List:
    """Compatibility name: rank local rows and discard every retired MACRO row."""
    live = [item for item in list(items or []) if not _spot_item_is_macro(item)]
    return sorted(live, key=spot_geometry_quality, reverse=True)


def prioritize_spot_chart_items(confirmations: List, warnings: List,
                                slots: Optional[int] = None) -> List:
    """Confirmation-first scheduler with independent LIVE/MACRO allowances.

    A scalar ``slots`` is interpreted per lane for backward-compatible tests;
    production reads each lane's own remaining count.  Thus a full LIVE wallet
    can never trim a MACRO item (and vice versa).
    """
    confirmations_ranked = prioritize_spot_macro_items(
        select_best_spot_timeframe(list(confirmations or [])))
    warnings_ranked = prioritize_spot_macro_items(
        select_best_spot_timeframe(list(warnings or [])))
    ordered = confirmations_ranked + warnings_ranked
    if slots is None:
        rooms = {"LIVE": spot_chart_budget_slots_left("LIVE"),
                 "MACRO": spot_chart_budget_slots_left("MACRO")}
    else:
        try:
            room = max(0, int(slots))
        except Exception:
            room = 0
        rooms = {"LIVE": min(SPOT_LIVE_CHART_DAILY_CAP, room),
                 "MACRO": min(SPOT_MACRO_CHART_DAILY_CAP, room)}
    selected_ids = set()
    for owner in ("LIVE", "MACRO"):
        owned = [item for item in ordered
                 if ("MACRO" if _spot_item_is_macro(item) else "LIVE") == owner]
        selected_ids.update(id(item) for item in owned[:rooms[owner]])
    return [item for item in ordered if id(item) in selected_ids]


def _frac_index_at(d: pd.DataFrame, when) -> Optional[float]:
    """Fractional bar index of time ``when`` in frame ``d`` (buckets may skip
    gaps, so this interpolates between consecutive timestamps)."""
    try:
        ts = pd.to_datetime(d["timestamp"]).dt.tz_localize(None) \
            if getattr(pd.to_datetime(d["timestamp"]).dt, "tz", None) is not None \
            else pd.to_datetime(d["timestamp"])
        w = pd.Timestamp(when)
        if w.tzinfo is not None:
            w = w.tz_convert("UTC").tz_localize(None)
        if w <= ts.iloc[0]:
            return 0.0
        if w >= ts.iloc[-1]:
            step = (ts.iloc[-1] - ts.iloc[-2]).total_seconds() if len(ts) > 1 else 0.0
            return float(len(ts) - 1 + ((w - ts.iloc[-1]).total_seconds() / step if step else 0.0))
        i = int(ts.searchsorted(w) - 1)
        step = (ts.iloc[i + 1] - ts.iloc[i]).total_seconds() or 1.0
        return float(i + (w - ts.iloc[i]).total_seconds() / step)
    except Exception:
        return None


def _confirm_fresh(cf: Optional[pd.DataFrame], tf_min: float = None) -> bool:
    """The newest CLOSED bar of the confirm frame is at most one bar old."""
    try:
        if cf is None or not len(cf):
            return False
        _ts = pd.Timestamp(cf["timestamp"].iloc[-1])
        if _ts.tzinfo is not None:
            _ts = _ts.tz_convert("UTC").tz_localize(None)
        _step = (pd.Timestamp(cf["timestamp"].iloc[-1]) - pd.Timestamp(cf["timestamp"].iloc[-2]))
        _now = pd.Timestamp(datetime.now(timezone.utc)).tz_localize(None)
        return (_now - (_ts + _step)).total_seconds() <= _step.total_seconds() * 1.05
    except Exception:
        return False


def confirm_frame_break(d: pd.DataFrame, cf: Optional[pd.DataFrame], pat: dict,
                        tf: str, direction: str = "LONG") -> Optional[dict]:
    """R99q38c — the CONFIRM-frame break of a higher-TF shape.

    His 10-21: «ببین چرا اسپات روزانه و ۳ روزه و هفتگی و ۱۲ ساعته هیچ هشداری
    نمیده؟ اگر جلوش بسته است یا محدودیت وجود داره درستش کن».

    3d/1w frames only carry COMPLETE buckets (data.fetcher._aggregate_daily), so
    their newest bar appears at the bucket boundary and the old gate («the
    break bar must be the newest pattern bar, at most one bar old, closed in
    the last 30 h») could only fire in a narrow window and only when the break
    landed exactly on the boundary bar — the practical result was NO 3d/1w
    alerts at all.

    The law is unchanged — a confirmation is still the FIRST valid CLOSE beyond
    the broken edge — but the close that confirms a 3d/1w shape is the
    CONFIRM-TF close (1d), exactly as SPOT_CONFIRM_TF says. This helper returns
    that first close (entry), the edge projected to it, and the age in confirm
    bars. The pattern-TF close lane keeps running untouched.
    """
    if cf is None or len(cf) < 5 or not pat:
        return None
    try:
        lines = list(pat.get("lines") or [])
        if not lines:
            return None
        from analysis.render_kit import line_y as _ly
        c = cf.reset_index(drop=True)
        last = c.iloc[-1]
        prev = c.iloc[-2]
        edge = 0.0
        for _l in lines:
            _side = str(_l.get("side") or "").upper()
            if direction == "LONG" and _side not in ("HIGH", "UPPER", ""):
                continue
            if direction == "SHORT" and _side not in ("LOW", "LOWER", ""):
                continue
            x_now = _frac_index_at(d, last["timestamp"])
            if x_now is None:
                continue
            try:
                _v = float(_ly(_l, x_now))
            except Exception:
                continue
            edge = max(edge, _v) if direction == "LONG" else (min(edge, _v) if edge else _v)
        if edge <= 0:
            return None
        atr_cf = _atr(c)
        if atr_cf <= 0:
            return None
        eps = 0.02 * atr_cf
        x_prev = _frac_index_at(d, prev["timestamp"])
        edge_prev = edge
        if x_prev is not None:
            try:
                _wanted = (("HIGH", "UPPER", "") if direction == "LONG"
                           else ("LOW", "LOWER", ""))
                vals = [float(_ly(_l, x_prev)) for _l in lines
                        if str(_l.get("side") or "").upper() in _wanted]
                if vals:
                    edge_prev = max(vals) if direction == "LONG" else min(vals)
            except Exception:
                edge_prev = edge
        if direction == "LONG":
            fresh = float(last["close"]) > edge + eps
            first = float(prev["close"]) <= edge_prev + eps
        else:
            fresh = float(last["close"]) < edge - eps
            first = float(prev["close"]) >= edge_prev - eps
        if not (fresh and first):
            return None
        # the confirm candle itself must be the newest CLOSED one of its frame
        return {"edge": float(edge), "entry": float(last["close"]),
                "bar_ts": str(last["timestamp"]), "cf": cf, "atr": float(atr_cf)}
    except Exception:
        return None


def _spot_count(tf: str) -> int:
    """Maximum sane history supplied to the adaptive Spot detector.

    Daily structures need 800 bars to preserve October-2024 context at the
    frozen November-2026 edge.  Intraday, 3-day and weekly paths stay capped at
    420; the renderer crops from winning geometry rather than this ceiling.
    """
    return {"4h": 420, "1d": 800, "3d": 420, "1w": 420}.get(
        str(tf or "").lower(), 420)


def _spot_analysis_frame(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Keep every available sane candle up to the Spot history budget.

    ``engine_spot`` compares adaptive tails and returns the window chosen by
    pivot geometry.  This function only enforces a memory/venue ceiling; it
    does not impose a detector lookback or a render crop.
    """
    d = _sane_ohlcv(df.reset_index(drop=True))
    cap = max(_spot_count(tf), 1)
    return d.tail(cap).reset_index(drop=True) if len(d) > cap else d.reset_index(drop=True)


def _sane_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Drop corrupt Spot candles before detection *and* rendering.

    Checking only ``close`` let a real incident through: an otherwise normal
    INJ candle carried ``low=0.1`` and collapsed the logarithmic chart axis.
    All four prices must therefore be finite, positive and inside the same
    conservative median band.  Ordinary exchange rounding is retained with a
    0.1% OHLC-order tolerance; values are never clipped or rewritten.
    """
    try:
        d = df.copy()
        cols = ("open", "high", "low", "close")
        px = d.loc[:, cols].apply(pd.to_numeric, errors="coerce")
        med = float(px["close"].median() or 0.0)
        if not math.isfinite(med) or med <= 0:
            return d.iloc[0:0].copy()
        finite = px.apply(lambda col: col.map(math.isfinite)).all(axis=1)
        band = ((px > 0.02 * med) & (px < 50.0 * med)).all(axis=1)
        # Some venues round OHLC fields independently.  A one-tick mismatch is
        # harmless; a placeholder tail many orders away is not.
        tol = 0.001
        high_ok = px["high"] * (1.0 + tol) >= px[["open", "close", "low"]].max(axis=1)
        low_ok = px["low"] * (1.0 - tol) <= px[["open", "close", "high"]].min(axis=1)
        good = finite & band & high_ok & low_ok
        return d.loc[good].copy()
    except Exception:
        return df.iloc[0:0].copy()


def _mtf_bias_fa(frames: Dict[str, pd.DataFrame]) -> List[str]:
    """r57 (his «در اسپات هم تحلیل مولتی تایم فریم فعاله؟ اگر نیست باید بشه»):
    the swing-structure verdict of 4h and 1d, as Persian lines for the spot
    card — data-only, never a gate."""
    out: List[str] = []
    try:
        from analysis.indicators import structure_bias
        _FA = {"BULLISH": "صعودی 🟢", "BEARISH": "نزولی 🔴", "NEUTRAL": "خنثی ⚪️"}
        for tf, name in (("4h", "۴ساعته"), ("1d", "روزانه")):
            f = frames.get(tf)
            if f is None or len(f) < 60:
                continue
            b = structure_bias(f.reset_index(drop=True))
            bias = str(b.get("bias") or "NEUTRAL").upper()
            out.append(f"ساختار تایم‌فریم {name}: {_FA.get(bias, bias)}")
    except Exception:
        pass
    return out


def spot_pattern_fingerprint(pattern: dict) -> str:
    """Stable identity for one drawn Spot shape (not merely its family name).

    Pivot timestamps/prices survive sliding scan windows, so a genuinely new
    structure of the same type can start a fresh chain without reusing the old
    pattern's identity.
    """
    try:
        p = pattern if isinstance(pattern, dict) else {}
        lines = []
        for line in p.get("lines") or []:
            if not isinstance(line, dict):
                continue
            pts = []
            for q in line.get("points") or []:
                if not isinstance(q, dict):
                    continue
                ts = str(q.get("ts") or q.get("timestamp") or "")
                price = q.get("price")
                if ts or price is not None:
                    pts.append((ts, round(float(price), 10) if price is not None else None))
            pts.sort(key=lambda z: z[0])
            if pts:
                anchor = [pts[0], pts[-1]]
            else:
                anchor = [
                    round(float(line.get("x0") or 0), 3),
                    round(float(line.get("x1") or 0), 3),
                    round(float(line.get("slope") or 0), 12),
                    round(float(line.get("intercept") or 0), 10),
                ]
            lines.append((str(line.get("side") or "").upper(), anchor))
        payload = json.dumps({"type": str(p.get("type") or "").upper(),
                              "shape": str(p.get("shape") or "single").lower(),
                              "lines": sorted(lines, key=lambda x: x[0])},
                             sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]
    except Exception:
        return ""


def spot_chain_bind_geometry(chain_meta: dict, geometry_id: str,
                             incoming_stage: str = ""):
    """Bind one public journey to one immutable detector geometry.

    Geometry may rotate only when the incoming detector state can own the
    *initial* node of a new public journey.  Later stages (touch/live break/
    closed break) are never allowed to erase a healthy predecessor merely
    because the rolling detector window produced a slightly different shape
    fingerprint.  They stay bound to the current chain until a fresh initial
    warning starts the replacement journey.

    The physical KV key remains ``spot_chain|SYMBOL|TF`` to preserve the
    one-position/one-timeframe spam guard.  Legacy callers that omit a stage
    retain the strict historical rotation rule for rolling-deploy safety.

    Returns ``(metadata, rotated)`` and never mutates the caller's mapping.
    """
    meta = dict(chain_meta or {})
    incoming = str(geometry_id or "").strip().lower()
    if not incoming:
        return meta, False
    stored = str(meta.get("geometry_id") or "").strip().lower()
    occupied = any(meta.get(key) for key in (
        "code", "mid", "first", "head", "last", "last_text", "alert",
        "confirm", "charts", "chart_stages", "n", "nodes", "pending",
        "stage_sequence", "domino_schema",
        "initial", "touch", "break_watch", "break_close",
        "s1", "s2", "s3", "s4", "h1", "h2", "h3",
        "initialp", "touchp", "break_watchp", "break_closep", "confirmp",
        "s1p", "s2p", "s3p", "s4p", "h1p", "h2p", "h3p",
    ))
    mismatch = ((stored and stored != incoming) or
                (not stored and occupied))
    stage = str(incoming_stage or "").strip().upper()
    starts_new_journey = stage in {"NEAR", "NEAR_BREAK", "INITIAL", "S1"}
    if mismatch and (not stage or starts_new_journey):
        replacement = {"geometry_id": incoming}
        # Calendar receipts are owner-level anti-spam evidence, not geometry
        # artwork.  Preserve them across a legitimate journey rotation so a
        # rolling fingerprint cannot remint the same stage on the same day.
        if isinstance(meta.get("publication_days"), dict):
            replacement["publication_days"] = dict(meta["publication_days"])
        return replacement, True
    if mismatch:
        # Preserve predecessor and public identity for an in-flight journey.
        # The caller's item is rebound to this stored fingerprint below.
        meta["incoming_geometry_id"] = incoming
        meta["geometry_rebind_stage"] = stage
        return meta, False
    meta["geometry_id"] = incoming
    return meta, False


def spot_pattern_is_retired(symbol: str, tf: str, fingerprint: str) -> bool:
    """True after a Spot position on this exact geometry has terminally closed."""
    try:
        from database.bot_kv import get_json as _g
        key = f"{str(symbol or '').upper()}|{str(tf or '').upper()}"
        state = (_g("spot_retired_patterns", {}) or {}).get(key) or {}
        return bool(fingerprint and fingerprint in (state.get("fingerprints") or []))
    except Exception:
        return False


def scan_spot_symbol(symbol: str, frames: Dict[str, pd.DataFrame],
                     buffer_pct: float = 0.10) -> List[dict]:
    """Confirmed Spot setups for one symbol across 4h/1d/3d/1w.

    Returns plain dicts (the caller turns them into SignalCandidate rows), each
    already past the «first valid close above the shape» law.
    """
    from analysis.patterns import pattern_info, state_label
    out: List[dict] = []
    if not frames:
        return out
    for tf in SPOT_TRIGGERS:
        df = frames.get(tf)
        if df is None or len(df) < 45:
            continue
        try:
            d = _spot_analysis_frame(df, tf)
            atr = _atr(d)
            if atr <= 0:
                continue
            # ── FRESHNESS (spot is a swing engine, not an archive reader): a
            # 4h/1d break must be from the candle that has just closed, and a
            # 3d/1w break is only published at ITS OWN close — otherwise the
            # «entry» would be a days-old price. Everything else stays context.
            if not _fresh(d, tf):
                continue
            close = float(d["close"].iloc[-1])
            n = len(d) - 1
            pats = _spot_principal_patterns(d, tf)
            for pat in pats:
                if pat.get("child"):
                    continue
                _lns = list(pat.get("lines") or [])
                _shape = str(pat.get("shape") or "single")
                if not _lns:
                    continue
                if _shape in ("converging", "parallel") and len(_lns) < 2:
                    continue                      # half a shape is not a shape
                if _shape == "single":
                    # his list names «شکست خط روند نزولی» explicitly: a single
                    # line only qualifies when it is the RESISTANCE side (a
                    # descending trendline) that price closed above. A broken
                    # support under the price is not a bullish break.
                    if str(_lns[0].get("side") or "").upper() != "HIGH":
                        continue
                upper = _upper_edge(pat, n)
                # R62-ARENA (audit S1): the bias is the LIBRARY's bias of the
                # named shape when the item carries none (pivot patterns) — a
                # double top / H&S / rising wedge is never a spot LONG.
                _kind62 = str(pat.get("type") or "NONE").upper()
                _pat62 = pat if pat.get("bias") else {**pat, "bias": pattern_info(_kind62).get("bias")}
                if _kind62 in ("DOUBLE_TOP", "HEAD_SHOULDERS", "WEDGE_RISING", "FLAG_BEAR"):
                    continue
                if not bullish_pattern_ok(_pat62, close, upper):
                    continue
                eps = 0.02 * atr
                if upper is None or close <= upper + eps:
                    continue                      # no valid close above the area yet
                kind = str(pat.get("type") or "NONE").upper()
                _rect_fa = None
                if kind == "RANGE" and str(pat.get("break_direction") or "") != "DOWN":
                    _rect_fa = "مستطیل صعودی (شکست سقف رنج)"
                lower_vals = []
                for _l in (pat.get("lines") or []):
                    from analysis.render_kit import line_y as _ly2
                    lower_vals.append(float(_ly2(_l, n)))
                # Stop/targets are constructed together from the latest local
                # base; the minor swing remains only a legacy fallback argument.
                sl_struct = _minor_swing_low(d)
                measured = close + (upper - min(lower_vals)) if lower_vals else close * 1.06
                floor_path = close * MIN_PATH_PCT_BY_TF.get(tf, 5.0) / 100.0
                path = max(measured - close, floor_path)
                _risk = spot_risk_levels(
                    close, upper, lower_vals, atr, path, sl_struct,
                    df_highs=list(d["high"].tail(120)),
                    base_frame=d, source_tf=tf)
                if not _risk.get("valid"):
                    continue
                sl = float(_risk["sl"])
                targets = list(_risk["targets"])
                # ── R65 A1 BREAK-BAR TRUTH: the entry/`tool_entry_ts` is the
                # candle that PRINTED the break, not merely «the newest close».
                # When the break is up to one bar old (the legal freshness
                # window) the picture now carries the real break bar and the
                # bars-since-break number, so nothing downstream can dress a
                # second-day price as «the break close».
                try:
                    _beps = 0.02 * atr
                    _bbar = find_break_bar(d, float(upper), _beps, lookback=6)
                    _bts = (str(d["timestamp"].iloc[_bbar]) if _bbar is not None
                            else str(d["timestamp"].iloc[-1]))
                    _bsb = (len(d) - 1 - int(_bbar)) if _bbar is not None else None
                except Exception:
                    _bts, _bsb = str(d["timestamp"].iloc[-1]), None
                # ── R65 BREAK MARKER TRUTH (found on the probe chart): the spot
                # painter draws the SCAN's own line dicts (chart ≡ trade), but
                # their bar indices live in the detection window while the
                # picture may be shorter — so the broken edge ran SOLID to the
                # live candle with no break marker (a descending trendline that
                # had already broken looked live). The exact break bar (time +
                # index, both of THIS frame) is stamped on the broken side, and
                # the painter's timestamp path takes over from there.
                try:
                    _bbar_i = find_break_bar(d, float(upper), 0.02 * atr, lookback=6) \
                        if upper is not None else None
                    if _bbar_i is not None:
                        for _cmd in (_pat62, pat):
                            for _ln2 in (_cmd.get("lines") or []):
                                if str(_ln2.get("side") or "").upper() == "HIGH":
                                    _ln2["break_ts"] = str(d["timestamp"].iloc[_bbar_i])
                                    _ln2["break_x"] = int(_bbar_i)
                except Exception:
                    pass
                # ── R65 BREAK RECENCY (his 3-day-late confirmation): the
                # publish must belong to the break bar (or the very next close)
                # and must not chase — anything older/أبعد belongs to the
                # retest lanes, not to a fresh-break confirmation.
                _chase = (close - float(upper)) / atr if atr > 0 else 99.0
                if not spot_break_recency_ok(_bsb, _chase):
                    if len(SPOT_BREAK_BLOCKS) < 200:
                        SPOT_BREAK_BLOCKS.append(
                            f"{symbol}|{tf}|age={_bsb}|chase={_chase:.1f}atr")
                    continue
                out.append({
                    "symbol": symbol.upper(), "tf": tf, "pattern": kind,
                    "horizon": ("SHORT" if tf in SPOT_SHORT_TFS else "MID" if tf in SPOT_MID_TFS else "LONG"),
                    "pattern_fa": (_rect_fa or pattern_info(kind)["fa"]),
                    "label": state_label(kind, str(pat.get("break_direction") or "")),
                    "rule_fa": pattern_info(kind)["rule_fa"],
                    "entry": close, "sl": float(sl), "targets": targets,
                    "weights": list(SPOT_WEIGHTS),
                    "path_pct": round((targets[-1] - close) / close * 100.0, 3),
                    "local_base_stop": dict(_risk.get("local_base_stop") or {}),
                    "minimum_reward_applied": bool(_risk.get("minimum_reward_applied")),
                    "target_cap_overridden_for_min_r": bool(
                        _risk.get("target_cap_overridden_for_min_r")),
                    "final_reward_r": float(_risk.get("final_reward_r") or 0.0),
                    "plan_schema": str(_risk.get("plan_schema") or ""),
                    "broken_level": float(upper),
                    "break_bar_ts": _bts,
                    "break_close": close,
                    "bars_since_break": _bsb,
                    "pattern_commands": [pat],
                    "spot_pattern_id": spot_pattern_fingerprint(pat),
                    "atr": float(atr),
                    "mtf_fa": _mtf_bias_fa(frames),
                    "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                })
        except Exception as exc:
            print(f"spot scan warning {symbol} {tf}: {exc}")
            continue
    # One best geometry per symbol across every legal Spot timeframe.  Target
    # path is deliberately absent from the ranking contract.
    return select_best_spot_timeframe(out)


# ── R65 SPOT URGENCY (Viva 10-02, verbatim): «ترند سه روزه چرا بعد از بریک
# تایید سیگنال نکرده و سه روز بعد تایید کرده؟ … باید بعد از بریک ناحیه و کلوز
# تایم تریگر خارج از ترندلاین یا ترند الگو که بریک شد تایید ورود صادر بشه …
# حتی اگر شرایط مهیا بود حتی قبل از کلوز تایم تریگر، بشرط اینکه قیمت بالای ناحیه
# بریک شده باشه، تایید پوزیشن داده».
# ONE step below every spot timeframe — the frame whose close is allowed to
# confirm the break without waiting for the pattern TF's own close:
#   4h←1h · 1d←4h · 3d←1d · 1w←1d
SPOT_CONFIRM_TF = {"4h": "1h", "1d": "4h", "3d": "1d", "1w": "1d"}


# R65 BREAK-RECENCY LEDGER: spot breaks refused because the break was old
# (the «سه روز بعد تایید کرده» case) or the price had already run too far past
# the broken edge. Visible bookkeeping — a refusal is a decision, not a drop.
SPOT_BREAK_BLOCKS: List[str] = []
SPOT_BREAK_MAX_AGE_BARS = 1      # the break bar itself, or its immediate next
SPOT_BREAK_MAX_CHASE_ATR = 1.6   # entry never more than this many ATR past
                                 # the edge (≈ his own config's swing cap)


def drain_spot_break_blocks() -> List[str]:
    out = list(SPOT_BREAK_BLOCKS)
    SPOT_BREAK_BLOCKS.clear()
    return out


def spot_break_recency_ok(bars_since_break, chase_atr: float) -> bool:
    """Viva 10-02: a confirmation is the BREAK's own close — an entry quoted
    N bars (or days) later at a price already gone is the «سه روز بعد تایید
    کرده» bug. Fresh break (0-1 bars) and no chase (≤1 ATR past the edge) are
    the two conditions; the retest lanes keep ownership of everything older."""
    try:
        if bars_since_break is None:
            return False
        if int(bars_since_break) > int(SPOT_BREAK_MAX_AGE_BARS):
            return False
        return abs(float(chase_atr)) <= float(SPOT_BREAK_MAX_CHASE_ATR)
    except Exception:
        return False


def spot_confirm_tf(tf: str) -> Optional[str]:
    return SPOT_CONFIRM_TF.get(str(tf or "").lower())


# ── R65 SPOT TOHOM (Viva 10-02, verbatim: «تایید اسپات با موتور توهم هوشمند
# میتونه زودتر از کلوز تایم تریگر تایید ورود بده»): the smart engine reads the
# frame ONE STEP BELOW THE CONFIRM TF, so while the confirm candle is still
# forming, its closed sub-candles may confirm the entry — hours (1d/3d/1w) or
# minutes (4h) before the confirm candle itself closes.
SPOT_TOHOM_SUB = {"1h": "15m", "4h": "1h", "1d": "4h"}


def spot_tohom_tf(want_tf: str) -> Optional[str]:
    """The sub frame the smart (TOHOM) engine reads for a spot trigger TF."""
    ctf = SPOT_CONFIRM_TF.get(str(want_tf or "").lower())
    return SPOT_TOHOM_SUB.get(str(ctf or "").lower()) if ctf else None


def find_break_bar(d: pd.DataFrame, edge: float, eps: float,
                   lookback: int = 6) -> Optional[int]:
    """Index of the FIRST closed bar whose close cleared ``edge`` by ``eps``,
    searched inside the last ``lookback`` bars (the break bar — the candle the
    entry belongs to). None when no bar in the window broke the edge."""
    try:
        closes = d["close"].astype(float).to_numpy()
        n = len(closes)
        for i in range(max(0, n - lookback), n):
            if closes[i] > edge + eps:
                return int(i)
        return None
    except Exception:
        return None


def _edge_at_frac_index(pat: dict, x: float) -> Optional[float]:
    """The shape's UPPER side projected to a FRACTIONAL bar index ``x`` of the
    pattern frame (so a 1h close can be judged against a 4h-fitted edge)."""
    lines = list(pat.get("lines") or [])
    if not lines:
        return None
    try:
        from analysis.render_kit import line_y as _ly
        vals = [float(_ly(l, float(x))) for l in lines]
        return float(max(vals))
    except Exception:
        return None


SPOT_TF_MIN = {"4h": 240.0, "1d": 1440.0,
               "3d": 4320.0, "1w": 10080.0}


def lock_spot_snapshot(cand) -> str:
    """R65 SPOT DETECTION SNAPSHOT (Viva 10-02, verbatim: «در اسپات وقتی یک ترند
    یا الگو شناسایی میشه باید اسنپ‌شات بشه تا تکلیفش یا با شکست و بریک شدن
    تایید بشه یا اینکه ریجکت بشه و هشدار و پیامش بیاد»).

    The chain's drawn geometry is stamped into the per-code snapshot the MOMENT
    the chain is born (detection/publish), not at its first render: every later
    chart — the confirmation, the updates, the rejection alert — restores
    exactly this geometry, so the fate is judged and shown on ONE unchanged
    picture. Fail-open (KV down = the r63 stamp at first render still covers
    it). Returns "STAMPED" / "RESTORED" / "".
    """
    try:
        from analysis.snapshot_lock import lock_render_geometry
        return str(lock_render_geometry(cand) or "")
    except Exception:
        return ""


def _spot_bull_shapes(pats: list, price: float, x_index: float,
                      eps: float = 0.0):
    """The ONE shape-filter ladder of the spot lane: yields (pattern, upper)
    for every BULLISH shape whose upper edge at ``x_index`` price has cleared
    (single lines only when they are the resistance side; bearish families are
    refused — a rising wedge / double top is never a spot LONG)."""
    from analysis.patterns import pattern_info
    for pat in pats:
        if pat.get("child"):
            continue
        _shape = str(pat.get("shape") or "single")
        _lns = list(pat.get("lines") or [])
        if not _lns:
            continue
        if _shape in ("converging", "parallel") and len(_lns) < 2:
            continue
        if _shape == "single" and str(_lns[0].get("side") or "").upper() != "HIGH":
            continue
        _kind = str(pat.get("type") or "NONE").upper()
        if _kind in ("DOUBLE_TOP", "HEAD_SHOULDERS", "WEDGE_RISING", "FLAG_BEAR"):
            continue
        upper = _edge_at_frac_index(pat, x_index)
        if upper is None or price <= upper + eps:
            continue
        _biased = pat if pat.get("bias") else {**pat,
                                               "bias": pattern_info(_kind).get("bias")}
        if not bullish_pattern_ok(_biased, price, upper):
            continue
        yield pat, float(upper)


def _spot_sub_frame(sub_df: pd.DataFrame):
    """Sanitized sub frame + its closed-bar freshness in minutes."""
    from analysis.confirm_r62 import frame_minutes
    sub = _sane_ohlcv(sub_df.reset_index(drop=True)).reset_index(drop=True)
    bar_min = frame_minutes(sub) or 15.0
    return sub, float(bar_min)


def scan_spot_tohom_confirms(symbol: str, frames: Dict[str, pd.DataFrame],
                             want_tf: str, shape: Optional[dict] = None) -> List[dict]:
    """SMART (TOHOM) confirmation for a spot chain — Viva 10-02.

    The shape lives on ``want_tf``; its confirm TF is one step below; the smart
    engine reads ONE STEP BELOW THE CONFIRM TF, so the entry can confirm while
    the confirm candle is STILL FORMING (its closed sub-candles carry the
    evidence: directional closes beyond the broken edge, a noticeable volume
    jump and a supportive candle pattern). This is strictly EARLIER than
    ``scan_spot_urgent_confirms`` (which waits for the confirm candle itself)
    and far earlier than the trigger-TF close — the «سه روز بعد» delay dies
    here. Fail-closed: the engine may only ADD a confirmation the close law
    would grant later, never invent one.
    """
    from analysis.patterns import pattern_info, state_label
    from analysis.tohom import evaluate_tohom_confirmation
    out: List[dict] = []
    sub_tf = spot_tohom_tf(want_tf)
    if not sub_tf:
        return out
    pat_df = frames.get(want_tf)
    sub_df = frames.get(sub_tf)
    if pat_df is None or sub_df is None or len(pat_df) < 45 or len(sub_df) < 25:
        return out
    d = _spot_analysis_frame(pat_df, want_tf)
    atr = _atr(d)
    if atr <= 0 or len(d) < 45:
        return out
    sub, bar_min = _spot_sub_frame(sub_df)
    # the last closed sub candle must belong to NOW (≤2.5 of its own bars)
    try:
        _last = pd.Timestamp(sub["timestamp"].iloc[-1])
        _now = pd.Timestamp(datetime.now(timezone.utc)).tz_localize(None)
        if _last.tzinfo is not None:
            _last = _last.tz_convert("UTC").tz_localize(None)
        if (_now - (_last + pd.Timedelta(minutes=bar_min))).total_seconds() / 60.0 \
                > 2.5 * bar_min:
            return out
    except Exception:
        pass
    # SNAPSHOT LAW: a shape stored by the ladder is judged AS DETECTED — the
    # live detector may pick different pivots on a shifted window, and a spot
    # chain's fate must belong to the drawing it was born with.
    pats = [shape] if shape else _spot_principal_patterns(d, want_tf)
    if not pats:
        return out
    n_pat = len(d) - 1
    tf_min = SPOT_TF_MIN.get(want_tf, 1440.0)
    c_sub = float(sub["close"].iloc[-1])
    eps = 0.02 * atr
    _open_now = pd.Timestamp(datetime.now(timezone.utc)).tz_localize(None)
    trigger_open = _open_now.floor(pd.Timedelta(minutes=tf_min))
    for pat, upper in _spot_bull_shapes(pats, c_sub, float(n_pat), eps):
        _kind = str(pat.get("type") or "NONE").upper()
        _lns = list(pat.get("lines") or [])
        _lower = []
        for _l in _lns:
            from analysis.render_kit import line_y as _ly3
            _lower.append(float(_ly3(_l, n_pat)))
        _sl_struct = _minor_swing_low(d)
        _measured = (c_sub + (float(upper) - min(_lower))) if _lower else c_sub * 1.06
        _floor = c_sub * MIN_PATH_PCT_BY_TF.get(want_tf, 5.0) / 100.0
        _path = max(_measured - c_sub, _floor)
        base_item = {
            "symbol": symbol.upper(), "tf": want_tf, "pattern": _kind,
            "horizon": ("SHORT" if want_tf in SPOT_SHORT_TFS
                        else "MID" if want_tf in SPOT_MID_TFS else "LONG"),
            "pattern_fa": pattern_info(_kind)["fa"],
            "label": state_label(_kind, "UP"),
            "rule_fa": pattern_info(_kind)["rule_fa"],
            "entry": c_sub, "sl": c_sub * 0.98,
            "targets": [c_sub * 1.05, c_sub * 1.10, c_sub * 1.15],
            "weights": list(SPOT_WEIGHTS), "path_pct": round(_path / c_sub * 100.0, 3),
            "broken_level": float(upper), "pattern_commands": [pat],
            "atr": float(atr), "mtf_fa": _mtf_bias_fa(frames),
            "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        try:
            cand = build_spot_candidate(base_item)
        except Exception:
            continue
        # the smart engine judges the SAME edge the trade uses
        cand.entry_zone_top = float(upper)
        cand.entry_zone_bottom = float(min(_lower) if _lower else c_sub * 0.98)
        cand.metadata["atr"] = float(atr)
        try:
            ok, cand2, why = evaluate_tohom_confirmation(
                cand, sub, trigger_open=trigger_open, sub_tf=sub_tf)
        except Exception:
            continue
        if not ok:
            continue
        md2 = cand2.metadata or {}
        entry = float(md2.get("tohom_confirm_close") or c_sub)
        if not spot_break_recency_ok(0, (entry - float(upper)) / atr if atr else 99.0):
            continue
        _risk = spot_risk_levels(
            entry, float(upper), _lower, atr, _path, _sl_struct,
            df_highs=list(d["high"].tail(120)),
            base_frame=sub, source_tf=sub_tf)
        if not _risk.get("valid"):
            continue
        sl = float(_risk["sl"])
        item = dict(base_item)
        item.update({
            "entry": entry, "sl": float(sl),
            "targets": list(_risk["targets"]),
            "path_pct": round((float(_risk["targets"][-1]) - entry) / entry * 100.0, 3),
            "local_base_stop": dict(_risk.get("local_base_stop") or {}),
            "minimum_reward_applied": bool(_risk.get("minimum_reward_applied")),
            "target_cap_overridden_for_min_r": bool(
                _risk.get("target_cap_overridden_for_min_r")),
            "final_reward_r": float(_risk.get("final_reward_r") or 0.0),
            "plan_schema": str(_risk.get("plan_schema") or ""),
            "break_bar_ts": str(sub["timestamp"].iloc[-1]),
            "confirm_bar_ts": str(md2.get("tohom_confirm_bar")
                                  or sub["timestamp"].iloc[-1]),
            "urgent_confirm": True, "tohom_confirm": True,
            "confirm_tf": sub_tf,
            "confirm_candle_fa": f"تأیید زودهنگام توهم ({md2.get('tohom_pattern') or 'الگوی موافق'})",
            "tohom_note_fa": str(md2.get("tohom_note_fa") or why),
        })
        out.append(item)
    best: Dict[str, dict] = {}
    for item in out:
        key = (item["symbol"], item["tf"])
        _w = _structural_weight((item.get("pattern_commands") or [{}])[0])
        if key not in best or _w > best[key]["_w"]:
            item["_w"] = _w
            best[key] = item
    return list(best.values())


def scan_spot_urgent_confirms(symbol: str, frames: Dict[str, pd.DataFrame],
                              want_tf: str,
                              shape: Optional[dict] = None) -> List[dict]:
    """A spot CONFIRM that does not wait for the pattern TF to close.

    For the alerting timeframe ``want_tf`` (pinned by the ladder) the pattern is
    detected on its own tape, then the ONE-STEP-LOWER frame decides: if the last
    CLOSED sub-candle closed beyond the shape's upper edge with a valid break
    candle (confirm_r62 vocabulary — marubozu / engulfing / pin / strong close,
    shooting-star fake-outs refused), the confirmation is published NOW with the
    sub-close as entry. The pattern-TF close still confirms as before; this lane
    only makes it EARLY — it can never invent a break the tape did not print.
    """
    from analysis.patterns import pattern_info, state_label
    out: List[dict] = []
    sub_tf = spot_confirm_tf(want_tf)
    if not sub_tf:
        return out
    pat_df = frames.get(want_tf)
    sub_df = frames.get(sub_tf)
    if pat_df is None or sub_df is None or len(pat_df) < 45 or len(sub_df) < 20:
        return out
    try:
        from analysis.confirm_r62 import valid_break_candle, frame_minutes
    except Exception:
        return out
    d = _spot_analysis_frame(pat_df, want_tf)
    atr = _atr(d)
    if atr <= 0 or len(d) < 45:
        return out
    sub = _sane_ohlcv(sub_df.reset_index(drop=True)).reset_index(drop=True)
    # the sub-candle must be FRESH (closed within ~2 of its own bars) — a
    # days-old sub close is not "now"
    sub_bar_min = frame_minutes(sub) or 60.0
    try:
        last_ts = pd.Timestamp(sub["timestamp"].iloc[-1])
        now_ts = pd.Timestamp(datetime.now(timezone.utc)).tz_localize(None)
        if last_ts.tzinfo is not None:
            last_ts = last_ts.tz_convert("UTC").tz_localize(None)
        age_min = (now_ts - (last_ts + pd.Timedelta(minutes=sub_bar_min))).total_seconds() / 60.0
        if age_min > 2.5 * sub_bar_min:
            return out
    except Exception:
        pass
    pats = [shape] if shape else _spot_principal_patterns(d, want_tf)
    if not pats:
        return out
    n_pat = len(d) - 1
    tf_min = SPOT_TF_MIN.get(want_tf, 1440.0)
    # fractional bar index of the LAST CLOSED sub candle on the pattern's axis
    try:
        t_pat_last = pd.Timestamp(d["timestamp"].iloc[-1])
        t_sub_last = pd.Timestamp(sub["timestamp"].iloc[-1])
        if t_pat_last.tzinfo is not None:
            t_pat_last = t_pat_last.tz_convert("UTC").tz_localize(None)
        if t_sub_last.tzinfo is not None:
            t_sub_last = t_sub_last.tz_convert("UTC").tz_localize(None)
        bars_ago = (t_pat_last - t_sub_last).total_seconds() / 60.0 / tf_min
        x_sub = float(n_pat) - float(bars_ago)
    except Exception:
        return out
    c_sub = float(sub["close"].iloc[-1])
    eps = 0.02 * atr
    for pat, upper in _spot_bull_shapes(pats, c_sub, x_sub, eps):
        _lns = list(pat.get("lines") or [])
        _kind = str(pat.get("type") or "NONE").upper()
        _sub_atr = float((sub["high"] - sub["low"]).tail(14).mean() or 0.0) or atr
        ok, candle_fa = valid_break_candle(sub.iloc[-1],
                                          sub.iloc[-2] if len(sub) > 1 else None,
                                          "LONG", float(upper), float(_sub_atr))
        if not ok:
            continue
        # ── A1: the break bar ON THE SUB FRAME is the entry's candle ──
        _bi = find_break_bar(sub, float(upper), eps, lookback=4)
        if _bi is None:
            continue
        # the urgent lane is EARLY, never late: the break bar must be the last
        # closed sub candle (or its immediate predecessor) and not a chase
        if not spot_break_recency_ok(len(sub) - 1 - int(_bi),
                                     (c_sub - float(upper)) / float(_sub_atr)):
            continue
        close = c_sub
        sl_struct = _minor_swing_low(d)
        lower_vals = []
        for _l in _lns:
            from analysis.render_kit import line_y as _ly2
            lower_vals.append(float(_ly2(_l, n_pat)))
        measured = close + (float(upper) - min(lower_vals)) if lower_vals else close * 1.06
        floor_path = close * MIN_PATH_PCT_BY_TF.get(want_tf, 5.0) / 100.0
        path = max(measured - close, floor_path)
        _risk = spot_risk_levels(
            close, float(upper), lower_vals, atr, path, sl_struct,
            df_highs=list(d["high"].tail(120)),
            base_frame=sub, source_tf=sub_tf)
        if not _risk.get("valid"):
            continue
        sl = float(_risk["sl"])
        out.append({
            "symbol": symbol.upper(), "tf": want_tf, "pattern": _kind,
            "horizon": ("SHORT" if want_tf in SPOT_SHORT_TFS
                        else "MID" if want_tf in SPOT_MID_TFS else "LONG"),
            "pattern_fa": pattern_info(_kind)["fa"],
            "label": state_label(_kind, "UP"),
            "rule_fa": pattern_info(_kind)["rule_fa"],
            "entry": close, "sl": float(sl), "targets": list(_risk["targets"]),
            "weights": list(SPOT_WEIGHTS),
            "path_pct": round((float(_risk["targets"][-1]) - close) / close * 100.0, 3),
            "local_base_stop": dict(_risk.get("local_base_stop") or {}),
            "minimum_reward_applied": bool(_risk.get("minimum_reward_applied")),
            "target_cap_overridden_for_min_r": bool(
                _risk.get("target_cap_overridden_for_min_r")),
            "final_reward_r": float(_risk.get("final_reward_r") or 0.0),
            "plan_schema": str(_risk.get("plan_schema") or ""),
            "broken_level": float(upper),
            "break_bar_ts": str(sub["timestamp"].iloc[_bi]),
            "pattern_commands": [pat],
            "atr": float(atr),
            "mtf_fa": _mtf_bias_fa(frames),
            "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "urgent_confirm": True, "confirm_tf": sub_tf,
            "confirm_candle_fa": candle_fa,
            "confirm_bar_ts": str(sub["timestamp"].iloc[-1]),
        })
    best: Dict[str, dict] = {}
    for item in out:
        key = (item["symbol"], item["tf"])
        _w = _structural_weight((item.get("pattern_commands") or [{}])[0])
        if key not in best or _w > best[key]["_w"]:
            item["_w"] = _w
            best[key] = item
    return list(best.values())


def _next_spot_public_code() -> str:
    """His ID format (R64.2 dictation 10-03): VIVA-SPOT-Y###### — minted by
    the SAME engine every other family uses. The old E-counter died here: the
    ladder carried Y-codes while detection candidates still printed E-codes,
    which read as «کد یکتا هنوز نیست». Uniqueness is reserved atomically at
    publication by reserve_public_code; the timestamp fallback keeps IDs
    unique even if the code engine hiccups."""
    try:
        from analysis.models import generate_viva_public_code
        code = generate_viva_public_code("SPOT")
        if str(code or "").startswith("VIVA-SPOT-"):
            return str(code)
    except Exception:
        pass
    return ("VIVA-SPOT-Y"
            + datetime.now(timezone.utc).strftime("%H%M%S"))


def build_spot_candidate(item: dict):
    """Turn a scan_spot_symbol row into a CONFIRMED SignalCandidate (SPOT).

    The candidate is born confirmed (the break close already happened) and
    carries market=SPOT + log_scale, which is what switches on the LOG axis and
    the green measured-move box — and nothing of that appears on futures.
    Round 16: the setup identity is SPOTBREAK (never the futures TLBREAK/
    TECHCLASSIC codes) so licences, chains and stats stay fully decoupled, the
    trade tool anchors at the confirming candle. A latest-LocalBase stop is
    never pulled inside structure by the legacy 10% compatibility ceiling.
    """
    if (not isinstance(item, dict)
            or item.get("spot_macro")
            or str(item.get("spot_lane") or "").upper() == "MACRO"
            or any(bool(command.get("spot_macro"))
                   or str(command.get("spot_lane") or "").upper() == "MACRO"
                   for command in (item.get("pattern_commands") or [])
                   if isinstance(command, dict))):
        return None
    from analysis.models import SignalCandidate
    tf = str(item.get("tf") or "4h").lower()
    entry = float(item["entry"])
    sl = float(item["sl"])
    local_base = (dict(item.get("local_base_stop") or {})
                  if isinstance(item.get("local_base_stop"), dict) else {})
    # LocalBase supersedes Spot's legacy 10% ceiling: moving the stop back to
    # exactly −10% can place it inside the base.  Direct legacy items without a
    # base packet retain the old compatibility cap.
    cap = float(SPOT_STOP_CAP_PCT) / 100.0
    stop_cap_overridden = False
    if local_base.get("valid"):
        try:
            base_stop = float(local_base.get("stop") or sl)
            boundary = float(local_base.get("boundary") or 0.0)
            if 0 < base_stop < boundary < entry:
                sl = base_stop
                stop_cap_overridden = (entry - sl) / entry > cap + 1e-12
        except Exception:
            pass
    elif entry > 0 and sl > 0 and (entry - sl) / entry > cap:
        sl = entry * (1.0 - cap)
    targets = [float(x) for x in (item.get("targets") or [])]
    # r53 result-integrity: a LONG spot target AT/BELOW the entry can only
    # produce an instant fictitious win (the SHIB phantom family) — drop it
    # and rebuild the ladder from the default path when none survives.
    targets = [t for t in targets if entry > 0 and t > entry]
    if not targets:
        targets = [entry * 1.05, entry * 1.10, entry * 1.15]
    # One canonical ladder even for legacy/direct-call items: preserve a farther
    # structural destination, but never less than 2.5R from the final stop.
    from analysis.trade_management import MIN_FINAL_REWARD_R
    structural_final = max(targets)
    risk = max(entry - sl, 0.0)
    final_target = max(structural_final, entry + MIN_FINAL_REWARD_R * risk)
    step = (final_target - entry) / 3.0
    targets = [entry + step, entry + 2.0 * step, final_target]
    weights = list(SPOT_WEIGHTS)
    final_reward_r = ((final_target - entry) / risk) if risk > 0 else 0.0
    # ── R99q15 ONE-ID LAW (his 10-16, verbatim: «دیگه آپدیت‌ها بدون چارت فقط
    # متن شماره‌گذاری میشن به آخرین چارت اون شناسه یکتا .. و چارت چهارم همراه
    # پیام تایید ورود به پوزیشن میاد»). The confirmation is CHART #4 of the same
    # unique id the three pre-break charts carried — the old builder minted a
    # FRESH VIVA-SPOT-Y code for it, so the confirm read as a different signal
    # and its numbered replies never attached to the alert's chart.
    _pattern15 = (item.get("pattern_commands") or [{}])[0]
    _item_pid15 = str(item.get("spot_pattern_id") or spot_pattern_fingerprint(
        _pattern15)).strip().lower()
    _macro15 = False
    _lane15 = "LIVE"
    _macro_window15 = 0
    _one_id15 = ""
    try:
        from database.bot_kv import get_json as _g15
        _chain_key15 = (f"spot_chain|{str(item.get('symbol') or '').upper()}"
                        f"|{str(tf or '').upper()}"
                        + ("|MACRO" if _macro15 else ""))
        _m15 = _g15(_chain_key15, {}) or {}
        _bound15, _rotated15 = spot_chain_bind_geometry(_m15, _item_pid15)
        if not _rotated15 and str(_bound15.get("geometry_id") or "") == _item_pid15:
            _one_id15 = str(_bound15.get("code") or "").strip()
    except Exception:
        _one_id15 = ""
    meta = {
        "market": "SPOT", "engine": "SPOT", "log_scale": True,
        "spot_measured_box": True,
        "public_code": _one_id15 or _next_spot_public_code(),
        "spot_chain_one_id": bool(_one_id15),
        "atr": float(item.get("atr") or 0.0),
        "pattern_type": str(item.get("pattern") or ""),
        # Confirmed Spot trades are born only from the valid close above the
        # detector's upper edge. Persist that doctrine fact so the final
        # publication boundary can distinguish a legal LONG from an unscoped
        # historical row.
        "observed_break_edge": "HIGH",
        "break_edge": "HIGH",
        "spot_pattern_id": _item_pid15,
        "spot_alert_stage": "CLOSED_BREAK",
        "spot_public_chart_state": "CLOSED_BREAK",
        "spot_local_geometry_contract": "SPOT_LOCAL_TECHCLASSIC_V1",
        "spot_macro": _macro15,
        "spot_lane": _lane15,
        "spot_macro_window": _macro_window15,
        "spot_horizon": str(item.get("horizon") or ""),
        "pattern_state_label": str(item.get("label") or ""),
        "pattern_rule_fa": str(item.get("rule_fa") or ""),
        "render_patterns": list(item.get("pattern_commands") or []),
        "spot_analysis_window": int((item.get("pattern_commands") or [{}])[0].get(
            "spot_analysis_window") or 0),
        "spot_geometry_quality": float((item.get("pattern_commands") or [{}])[0].get(
            "spot_geometry_quality") or 0.0),
        "spot_break_bar": str(item.get("break_bar_ts") or ""),
        "spot_break_close": float(item.get("break_close") or item.get("entry") or 0.0),
        "spot_bars_since_break": item.get("bars_since_break"),
        "spot_urgent_confirm": bool(item.get("urgent_confirm")),
        "spot_confirm_tf": str(item.get("confirm_tf") or ""),
        "spot_confirm_candle_fa": str(item.get("confirm_candle_fa") or ""),
        "tool_entry_ts": str(item.get("confirm_bar_ts") or item.get("break_bar_ts") or ""),
        "spot_broken_level": float(item.get("broken_level") or 0.0),
        "local_base": dict(local_base),
        "local_base_stop": dict(local_base),
        "stop_policy": ("LATEST_LOCAL_BASE" if local_base.get("valid") else "SPOT_LEGACY_CAP"),
        "stop_cap_overridden_for_local_base": bool(stop_cap_overridden),
        "target_ladder": {
            "version": 3,
            "plan_schema": "CANONICAL_3X_60_20_20_MIN_2_5R_V2",
            "direction": "LONG", "entry": entry, "original_sl": sl,
            "initial_sl": sl, "current_sl": sl,
            "risk": risk, "targets": targets, "weights": weights,
            "path_distance": final_target - entry,
            "path_pct": (final_target - entry) / entry * 100.0 if entry > 0 else 0.0,
            "minimum_final_reward_r": float(MIN_FINAL_REWARD_R),
            "minimum_reward_applied": bool(structural_final + 1e-12 < final_target),
            "target_cap_overridden_for_min_r": bool(
                item.get("target_cap_overridden_for_min_r")
                or structural_final + 1e-12 < final_target),
            "final_reward_r": float(final_reward_r),
        },
        "viva_state": "S6_CONFIRMED",
        "technical_confirmation_complete": True,
        "confirmed_snapshot_fa": "سیگنال اسپات روی کلوز معتبر بالای سقف الگو صادر شد.",
        "mtf_fa": list(item.get("mtf_fa") or []),
    }
    cand = SignalCandidate(
        # One public identifier owns alert → confirmation → TP artifacts.
        # The old timestamp id split chart #4 away from the s1…s3/h1…h3 chain.
        signal_id=str(meta["public_code"]),
        symbol=str(item.get("symbol") or "").upper(),
        style=_SPOT_STYLE_BY_TF.get(tf, "SWING"),
        setup_code=SPOT_SETUP_CODE,
        setup_name=f"Spot {item.get('pattern_fa') or ''}".strip(),
        strategy_fa=str(item.get("rule_fa") or ""),
        direction="LONG", score=8, status="CONFIRMED",
        entry_zone_bottom=float(item.get("broken_level") or entry),
        entry_zone_top=entry,
        planned_entry=entry, sl=float(sl),
        tp1=targets[0] if targets else entry * 1.05,
        tp2=targets[-1] if targets else entry * 1.10,
        rr_tp1=0.0, rr_tp2=0.0, bias="BULL",
        trigger_timeframe=tf, mandatory_gates={"zone": True},
        created_at=str(item.get("detected_at") or ""),
        confirmed_at=str(item.get("detected_at") or ""),
        market=dict(item.get("market") or {}),
        metadata=meta,
    )
    return cand


def scan_spot_long_frame_confirms(symbol: str, frames: Dict[str, pd.DataFrame]) -> List[dict]:
    """R99q38c — the 3d/1w CONFIRM lane (no pin required).

    His 10-21: «ببین چرا اسپات روزانه و ۳ روزه و هفتگی و ۱۲ ساعته هیچ هشداری
    نمیده؟». 3d/1w buckets only exist once COMPLETE, so their newest bar is up
    to 3 (7) days old and the same-TF lane (own close, ≤30 h old, break on that
    very bar) could practically never fire. The urgent/TOHOM lanes that DO read
    the confirm frame only run for symbols that already carry a watch pin — and
    the ladder that mints those pins is itself fed by the same stale frame.

    This lane closes the loop without touching either existing law: for each
    3d/1w shape it asks the CONFIRM frame (SPOT_CONFIRM_TF: 1d) for the FIRST
    close beyond the projected edge, and publishes it as a normal spot item.
    Same bullish filters, same risk engine, same freshness rule (the confirm
    frame's newest closed bar is the one that just printed).
    """
    from analysis.patterns import pattern_info, state_label
    out: List[dict] = []
    if not frames:
        return out
    # ── R99q38c-2: `frames` may be the per-pass _TfSubset (only the TFs that
    # were DUE). The pattern frame is due only at its own bucket boundary, so
    # a view without it must borrow it from the full bundle instead of skipping.
    _full = getattr(frames, "_b", None) or frames
    _market_facts = dict(getattr(_full, "ticker", None) or {})

    def _get(tf):
        try:
            v = frames.get(tf)
            if v is not None and len(v):
                return v
        except Exception:
            pass
        try:
            return _full.get(tf)
        except Exception:
            return None

    for tf in SPOT_LONG_TFS:
        d = _get(tf)
        cf = _get(SPOT_CONFIRM_TF.get(tf, "1d"))
        if d is None or cf is None or len(d) < 45 or len(cf) < 20:
            continue
        if not _confirm_fresh(cf):
            continue
        try:
            d = _spot_analysis_frame(d, tf)
            atr = _atr(d)
            if atr <= 0:
                continue
            pats = _spot_principal_patterns(d, tf)
            for pat in pats:
                if pat.get("child") or not pat.get("lines"):
                    continue
                _shape = str(pat.get("shape") or "single")
                if _shape in ("converging", "parallel") and len(pat["lines"]) < 2:
                    continue
                if _shape == "single" and str(pat["lines"][0].get("side") or "").upper() != "HIGH":
                    continue
                kind = str(pat.get("type") or "NONE").upper()
                if kind in ("DOUBLE_TOP", "HEAD_SHOULDERS", "WEDGE_RISING", "FLAG_BEAR"):
                    continue
                _hit = confirm_frame_break(d, cf, pat, tf, "LONG")
                if not _hit:
                    continue
                upper, entry = float(_hit["edge"]), float(_hit["entry"])
                _pat62 = pat if pat.get("bias") else {
                    **pat, "bias": pattern_info(kind).get("bias")}
                if not bullish_pattern_ok(_pat62, entry, upper):
                    continue
                _lower = []
                for _l in pat["lines"]:
                    try:
                        from analysis.render_kit import line_y as _ly3
                        _lower.append(float(_ly3(_l, len(d) - 1)))
                    except Exception:
                        pass
                sl_struct = _minor_swing_low(d)
                path = max(entry + (upper - min(_lower)) - entry if _lower else entry * 0.06,
                           entry * MIN_PATH_PCT_BY_TF.get(tf, 20.0) / 100.0)
                _risk = spot_risk_levels(
                    entry, upper, _lower, atr, path, sl_struct,
                    df_highs=list(d["high"].tail(120)),
                    base_frame=cf, source_tf=SPOT_CONFIRM_TF.get(tf, "1d"))
                if not _risk.get("valid"):
                    continue
                sl = float(_risk["sl"])
                out.append({
                    "symbol": symbol.upper(), "tf": tf, "pattern": kind,
                    "horizon": "LONG",
                    "pattern_fa": pattern_info(kind)["fa"],
                    "label": state_label(kind, str(pat.get("break_direction") or "")),
                    "rule_fa": pattern_info(kind)["rule_fa"],
                    "entry": entry, "sl": float(sl), "targets": list(_risk["targets"]),
                    "weights": list(SPOT_WEIGHTS),
                    "path_pct": round((float(_risk["targets"][-1]) - entry) / entry * 100.0, 3),
                    "local_base_stop": dict(_risk.get("local_base_stop") or {}),
                    "minimum_reward_applied": bool(_risk.get("minimum_reward_applied")),
                    "target_cap_overridden_for_min_r": bool(
                        _risk.get("target_cap_overridden_for_min_r")),
                    "final_reward_r": float(_risk.get("final_reward_r") or 0.0),
                    "plan_schema": str(_risk.get("plan_schema") or ""),
                    "broken_level": upper,
                    "break_bar_ts": str(_hit["bar_ts"]),
                    "break_close": entry,
                    "bars_since_break": 0,
                    "confirm_tf": SPOT_CONFIRM_TF.get(tf, "1d"),
                    "confirm_bar_ts": str(_hit["bar_ts"]),
                    "long_frame_confirm": True,
                    "pattern_commands": [pat],
                    "spot_pattern_id": spot_pattern_fingerprint(pat),
                    "market": dict(_market_facts),
                    "atr": float(atr),
                    "mtf_fa": _mtf_bias_fa(frames),
                    "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                })
                break            # one setup per (symbol, tf)
        except Exception as exc:
            print(f"spot long-frame confirm warning {symbol} {tf}: {exc}")
            continue
    return out


def spot_signals_for(symbol: str, bundle) -> List:
    """Convenience: frames → confirmed spot candidates (LONG, bullish only).

    The universe seat already carries an independently verified Ourbit-native
    market contract.  Preserve it through detection instead of rebuilding a
    candidate with an empty ``market`` mapping that fails the final publication
    boundary for every newly listed (non-static-whitelist) coin.
    """
    frames = {tf: bundle.get(tf) for tf in SPOT_TRIGGERS}
    market = dict(getattr(bundle, "ticker", None) or {})
    items = list(scan_spot_symbol(symbol, frames))
    for item in items:
        item["market"] = dict(market)
    candidates = [build_spot_candidate(item) for item in items]
    return [candidate for candidate in candidates if candidate is not None]


# ═══════════════════════════════════════════════════════════════════════════
# ROUND 16 — the spot ALERT LADDER (Viva 09-22, verbatim):
#   «هشدار نزدیک شدن به شکست یا بریک شدن رو میخوام .. هشدار برخورد اولیه به هر
#    سمتی از ترندهای بالا و پایین هر الگویی رو میخوام .. هشدار شکست هر دو جهت
#    رو میخوام اما چون اسپات هست فقط کلوز بعد از بریک در جهت لانگ تایید
#    سیگنال صعودی است و فقط همین تایید رو میخوام . بقیه فقط هشدار ها و
#    تحلیل های مختصر بشه»
# So: TOUCH (first contact with either side) → NEAR_BREAK (close hugging the
# edge) → BREAK_DOWN (valid bearish close below the shape) are WARNINGS ONLY;
# the upward valid close stays the ONE confirmation (scan_spot_symbol).
# ═══════════════════════════════════════════════════════════════════════════

# R99q22: RETEST (his conditions 3/4 — price back at the broken edge for the
# break-even pullback) sits between «نزدیک شدن به شکست» and the break itself:
# it is a real entry the lanes may take, ranked above a plain near-break.
SPOT_PUBLIC_CHART_STATES = {
    "INSIDE", "FIRST_TOUCH", "BREAKING", "CLOSED_BREAK",
}


def spot_public_chart_state(item: dict, *, source: str = "") -> str:
    """Canonical public state for the geometry's one physical chart."""
    raw = str((item or {}).get("stage") or "INSIDE").strip().upper()
    origin = str(source or (item or {}).get("_event_source") or "closed").lower()
    if raw in {"INSIDE", "INITIAL", "MACRO_INSIDE"}:
        return "INSIDE"
    if raw in {"TOUCH", "FIRST_TOUCH"}:
        return "FIRST_TOUCH"
    if raw in {"NEAR_BREAK", "BREAKING", "RETEST"}:
        return "BREAKING"
    if raw in {"BREAK_UP", "BREAK_DOWN"}:
        return ("BREAKING" if origin in {"ticker", "live", "intrabar"}
                else "CLOSED_BREAK")
    if raw in {"CONFIRM", "CONFIRMATION", "CLOSED_BREAK"}:
        return "CLOSED_BREAK"
    return ""


STAGE_RANK = {"INSIDE": 0, "INITIAL": 0, "MACRO_INSIDE": 0,
              "TOUCH": 1, "NEAR_BREAK": 2, "RETEST": 2,
              "BREAK_DOWN": 3, "BREAK_UP": 4, "CONFIRM": 5}
_ALERT_TTL_H = 24 * 10                      # ladder state lives ten days
# 10-10: DOWN refires max 1/day per sig (genuine re-breaks warn again — DOWN
# has no confirm lane). UP stays never-refire: the confirm lane owns every UP
# event, the ladder must not echo it.
_STAGE_COOLDOWN_H = {"MACRO_INSIDE": 24.0 * 7, "TOUCH": 24.0,
                     "NEAR_BREAK": 12.0, "RETEST": 6.0,
                     "BREAK_DOWN": 24.0, "BREAK_UP": 0.0}


def _edges_at(pat: dict, n: int) -> tuple:
    """(upper, lower) side values of the shape at bar n. A single-line shape
    only owns the side its line sits on (resistance OR support)."""
    lines = list(pat.get("lines") or [])
    if not lines:
        return None, None
    from analysis.render_kit import line_y as _ly3    # calibrated (log) geometry
    vals = [float(_ly3(l, n)) for l in lines]
    if str(pat.get("shape") or "single") == "single":
        side = str(lines[0].get("side") or "").upper()
        return (vals[0], None) if side != "LOW" else (None, vals[0])
    return max(vals), min(vals)


def _stage_for_pattern(pat: dict, d: pd.DataFrame, atr: float, n: int) -> Optional[dict]:
    """One CLOSED candle vs one shape → the strongest alert stage it earns.

    BREAK_DOWN  valid bearish close ≥0.10·ATR beyond the lower side (body ≥0.25·ATR)
    RETEST      price is back AT the edge it (or the story) broke — his 10-17
                conditions 3/4: «ریتست روی ضلع بالای پترن» / «پولبک به محل
                شکست» — the break-even pullback, a first-class entry
    NEAR_BREAK  close within 0.60·ATR of an edge — a calibrated pre-break approach
    TOUCH       wick reached an edge (≤0.25·ATR) while the close stayed >0.60·ATR inside
    """
    if atr <= 0:
        return None
    upper, lower = _edges_at(pat, n)
    if upper is None and lower is None:
        return None
    o = float(d["open"].iloc[-1])
    c = float(d["close"].iloc[-1])
    h = float(d["high"].iloc[-1])
    l = float(d["low"].iloc[-1])
    eps_break = 0.10 * atr
    eps_wick = 0.25 * atr
    near = 0.60 * atr
    # 1) valid break UP or DOWN — strictly the FIRST closed candle beyond the
    # projected edge. Subsequent closes belong to lifecycle/retest updates and
    # must not remint another BREAK alert (the old bearish-repeat bug).
    prev_upper, prev_lower = _edges_at(pat, max(0, n - 1))
    prev_close = float(d["close"].iloc[-2]) if len(d) >= 2 else c
    first_up = prev_upper is None or prev_close <= prev_upper + eps_break
    first_down = prev_lower is None or prev_close >= prev_lower - eps_break
    if (upper is not None and first_up and c > upper + eps_break
            and (c - o) >= 0.20 * atr):
        return {"stage": "BREAK_UP", "side": "HIGH", "edge": float(upper),
                "gap": float(c - upper)}
    if (lower is not None and first_down and c < lower - eps_break
            and (o - c) >= 0.25 * atr):
        return {"stage": "BREAK_DOWN", "side": "LOW", "edge": float(lower),
                "gap": float(lower - c)}
    # 1b) R99q22 RETEST (his conditions 3/4): the pattern's own selection law
    # says price is back at the BROKEN edge (break-even pullback) and THIS
    # candle actually interacted with it (wick or close within 0.25 ATR).
    _sel_state = str(pat.get("select_state") or pat.get("break_state") or "").upper()
    if _sel_state in ("RETEST_UPPER", "RETEST_LOWER"):
        _side = "HIGH" if _sel_state.endswith("UPPER") else "LOW"
        _edge = upper if _side == "HIGH" else lower
        if _edge is not None:
            _touch = abs(h - _edge) if _side == "HIGH" else abs(l - _edge)
            if _touch <= eps_wick or (_side == "HIGH" and c >= _edge) \
                    or (_side == "LOW" and c <= _edge):
                return {"stage": "RETEST", "side": _side, "edge": float(_edge),
                        "gap": float(abs(c - _edge))}
        # the retest is live even if this exact candle did not wick it
        if _edge is not None and abs(c - _edge) <= 0.75 * atr:
            return {"stage": "RETEST", "side": _side, "edge": float(_edge),
                    "gap": float(abs(c - _edge))}
    # 2) break watch — close hugging either edge (the closer side wins)
    near_hits = []
    if upper is not None and c <= upper and (upper - c) <= near:
        near_hits.append({"stage": "NEAR_BREAK", "side": "HIGH",
                          "edge": float(upper), "gap": float(upper - c)})
    if lower is not None and c >= lower and (c - lower) <= near:
        near_hits.append({"stage": "NEAR_BREAK", "side": "LOW",
                          "edge": float(lower), "gap": float(c - lower)})
    if near_hits:
        return min(near_hits, key=lambda x: x["gap"])
    # 3) first contact — the wick kissed a side, the close stayed inside
    if upper is not None and abs(h - upper) <= eps_wick and (upper - c) > near:
        return {"stage": "TOUCH", "side": "HIGH", "edge": float(upper),
                "gap": float(upper - c)}
    if lower is not None and abs(l - lower) <= eps_wick and (c - lower) > near:
        return {"stage": "TOUCH", "side": "LOW", "edge": float(lower),
                "gap": float(c - lower)}
    # A complete local geometry may speak truthfully while still INSIDE.  This
    # is never a MACRO backfill and never pretends to be a touch.
    inside_upper = upper is None or c <= upper
    inside_lower = lower is None or c >= lower
    if inside_upper and inside_lower:
        choices = []
        if upper is not None:
            choices.append((abs(upper - c), "HIGH", upper))
        if lower is not None:
            choices.append((abs(c - lower), "LOW", lower))
        if choices:
            gap, side, edge = min(choices, key=lambda row: row[0])
            return {"stage": "INSIDE", "side": side,
                    "edge": float(edge), "gap": float(gap)}
    return None


def _spot_pattern_formation_index(pattern: dict, last_index: int) -> Optional[int]:
    """Return the last detector evidence contact that completed the geometry.

    Foundational pivots define a pattern; they are not lifecycle TOUCH alerts.
    Only market interaction *after* the latest defining contact can invalidate a
    later INITIAL or TOUCH.  Legacy commands without x1/touch evidence are
    unprovable and therefore left to the durable publication ledger.
    """
    evidence = []
    lines = list((pattern or {}).get("lines") or [])
    has_contact_evidence = False
    for line in lines:
        touches = []
        live_contacts = set()
        for raw in list(line.get("touch_indices") or []):
            try:
                touches.append(int(raw))
            except (TypeError, ValueError):
                continue
        for raw in list(line.get("live_contact_indices") or []):
            try:
                live_contacts.add(int(raw))
            except (TypeError, ValueError):
                continue
        if touches:
            has_contact_evidence = True
            # Detector-declared live contacts are lifecycle evidence, not
            # foundational pivots.  Excluding them keeps the formation clock at
            # the last confirmed pivot so a later real touch remains visible.
            evidence.extend(index for index in touches
                            if index not in live_contacts)
        else:
            try:
                if line.get("x1") is not None:
                    evidence.append(int(line.get("x1")))
            except (TypeError, ValueError):
                pass
    if not has_contact_evidence:
        try:
            if (pattern or {}).get("x1") is not None:
                evidence.append(int((pattern or {}).get("x1")))
        except (TypeError, ValueError):
            pass
    evidence = [index for index in evidence
                if 0 <= int(index) < int(last_index)]
    return max(evidence) if evidence else None


def spot_stage_history_eligibility(pattern: dict, frame: pd.DataFrame,
                                   atr: float, current_stage: str) -> dict:
    """Prove that INITIAL/TOUCH/NEAR is not a retrospective backfill.

    The equations are the detector's immutable rails.  We inspect only closed
    candles after the geometry's last defining contact and before the current
    candle.  A previous stronger market fact is never converted into a weaker
    alert merely because that older alert was not published at the time.
    """
    result = {
        "allowed": True, "reason": "OK", "history_proven": False,
        "formation_index": None, "prior_touch": False,
        "prior_near_break": False, "prior_break": False,
    }
    try:
        if frame is None or len(frame) < 3 or float(atr) <= 0:
            return result
        d = frame.reset_index(drop=True)
        current_index = len(d) - 1
        formed = _spot_pattern_formation_index(pattern or {}, current_index)
        result["formation_index"] = formed
        if formed is None:
            return result
        result["history_proven"] = True
        eps_break = 0.10 * float(atr)
        eps_wick = 0.25 * float(atr)
        near = 0.60 * float(atr)
        for index in range(int(formed) + 1, current_index):
            upper, lower = _edges_at(pattern or {}, index)
            if upper is None and lower is None:
                continue
            row = d.iloc[index]
            close = float(row["close"])
            high = float(row["high"])
            low = float(row["low"])
            broke = bool(
                (upper is not None and close > float(upper) + eps_break)
                or (lower is not None and close < float(lower) - eps_break))
            if broke:
                result["prior_break"] = True
                result["prior_near_break"] = True
                result["prior_touch"] = True
                continue
            near_edge = bool(
                (upper is not None and abs(close - float(upper)) <= near)
                or (lower is not None and abs(close - float(lower)) <= near))
            if near_edge:
                result["prior_near_break"] = True
                result["prior_touch"] = True
                continue
            touched = bool(
                (upper is not None and high >= float(upper) - eps_wick)
                or (lower is not None and low <= float(lower) + eps_wick))
            if touched:
                result["prior_touch"] = True

        stage = str(current_stage or "").upper()
        if stage in {"INSIDE", "INITIAL", "MACRO_INSIDE"} and result["prior_touch"]:
            result.update({"allowed": False,
                           "reason": "INITIAL_AFTER_REAL_TOUCH"})
        elif stage == "TOUCH":
            if result["prior_break"] or result["prior_near_break"]:
                result.update({"allowed": False,
                               "reason": "TOUCH_AFTER_NEAR_OR_BREAK"})
            elif result["prior_touch"]:
                result.update({"allowed": False,
                               "reason": "TOUCH_NOT_FIRST_REAL_TOUCH"})
        elif stage == "NEAR_BREAK" and result["prior_break"]:
            result.update({"allowed": False,
                           "reason": "NEAR_AFTER_REAL_BREAK"})
        return result
    except Exception as exc:
        # Uncertain history must never fabricate a veto.  The atomic chain and
        # day ledger remain the final fail-closed publication boundaries.
        result["reason"] = f"HISTORY_UNPROVEN:{type(exc).__name__}"
        result["history_proven"] = False
        return result


def _structural_high_above(d: pd.DataFrame, close: float,
                           lookback: int = 90,
                           floor_idx: int = 0) -> Optional[float]:
    """The most recent MAJOR swing high above the price — the CryptoCove box's
    «سقف بعدی ساختاری». None when no such pivot exists in the window.
    10-12 (his GEO law): floor_idx bounds the search to the pattern's own
    window (pattern start minus 14 context bars, exactly the chart's window)
    — a months-old high from a dead regime is NOT this TF's ceiling."""
    try:
        highs = d["high"].astype(float).to_numpy()
        n = len(highs)
        try:
            _flr = max(0, int(floor_idx or 0))
        except Exception:
            _flr = 0
        start = max(3, n - lookback, _flr)
        for i in range(n - 3, start - 1, -1):
            if (highs[i] >= highs[i - 1] and highs[i] >= highs[i + 1]
                    and highs[i] >= highs[i - 2] and highs[i] >= highs[i + 2]
                    and float(highs[i]) > close * 1.01):
                return float(highs[i])
        return None
    except Exception:
        return None


def _structural_low_below(d: pd.DataFrame, close: float,
                          lookback: int = 90,
                          floor_idx: int = 0) -> Optional[float]:
    """Mirror target for a bearish Spot warning: nearest major swing below."""
    try:
        lows = d["low"].astype(float).to_numpy()
        n = len(lows)
        try:
            floor = max(0, int(floor_idx or 0))
        except Exception:
            floor = 0
        start = max(3, n - lookback, floor)
        for i in range(n - 3, start - 1, -1):
            if (lows[i] <= lows[i - 1] and lows[i] <= lows[i + 1]
                    and lows[i] <= lows[i - 2] and lows[i] <= lows[i + 2]
                    and float(lows[i]) < close * 0.99):
                return float(lows[i])
        return None
    except Exception:
        return None


def scan_spot_alerts(symbol: str, frames: Dict[str, pd.DataFrame]) -> List[dict]:
    """Pre-confirmation ladder items for one symbol across 4h/1d/3d/1w.

    Returns plain dicts (stage TOUCH / NEAR_BREAK / BREAK_DOWN); publication
    gating lives in the caller (spot_alert_check → send → spot_alert_commit).
    """
    from analysis.patterns import pattern_info
    out: List[dict] = []
    if not frames:
        return out
    # r61.1 (Viva 09-30): parent/child multi-TF nesting REMOVED by his order —
    # «والد و بچه و اینام ولش کن کلا حذف کن؛ مولتی تایم فقط در بند توضیحات
    # تحلیل بشه». Multi-TF lives in the TEXT bias lines only.
    for tf in SPOT_TRIGGERS:
        df = frames.get(tf)
        if df is None or len(df) < 45:
            continue
        try:
            d = _spot_analysis_frame(df, tf)
            atr = _atr(d)
            if atr <= 0 or not _fresh(d, tf):
                continue
            n = len(d) - 1
            close = float(d["close"].iloc[-1])
            for pat in _spot_principal_patterns(d, tf):
                if pat.get("child"):
                    continue                  # half a shape is not a shape
                _lns = list(pat.get("lines") or [])
                if not _lns:
                    continue
                if str(pat.get("shape") or "single") in ("converging", "parallel") \
                        and len(_lns) < 2:
                    continue
                # ── R99q21 NEAR-BREAK LAW (Viva 10-16, verbatim: «حتما یادت باشه
                # ما پترنی نیاز داریم که نزدیک به شکست باشه یا ابتدای شکست باشه ..
                # پترن‌ها در ستاپ‌ها و اسپات هنوز هم گاهی گذشته مارکت هستند که
                # هیچ فایده‌ای نداره»). A pattern whose breakout is long gone —
                # price many ATR away, or a break older than the fresh window —
                # is HISTORY: it may paint as context on a chart, but it may
                # never become a spot alert. The state comes from the one
                # reference law (pattern_law.near_break), not from a name list.
                # Locality is already a hard detector/adapter contract.  A
                # nearby complete geometry may publish truthfully while INSIDE.
                hit = _stage_for_pattern(pat, d, atr, n)
                if not hit:
                    continue
                _history = spot_stage_history_eligibility(
                    pat, d, atr, str(hit.get("stage") or ""))
                if not _history.get("allowed"):
                    try:
                        from analysis.decision_trace import trace_gate as _trace_history
                        _trace_history(
                            "spot_stage_history", decision="REJECT",
                            reason_code=str(_history.get("reason") or
                                            "SPOT_HISTORY_REJECTED"),
                            setup_code="SPOT", symbol=str(symbol or "").upper(),
                            trigger_tf=str(tf or ""), input_values={
                                "formation_index": _history.get("formation_index"),
                                "prior_touch": _history.get("prior_touch"),
                                "prior_near_break": _history.get("prior_near_break"),
                                "prior_break": _history.get("prior_break"),
                            })
                    except Exception:
                        pass
                    continue
                kind = str(pat.get("type") or "NONE").upper()
                # 10-12: the ceiling lives in the pattern's own window —
                # pattern start minus 14 context bars (the chart's window).
                try:
                    _px0 = min(int(ln.get("x0", 0)) for ln in _lns)
                except Exception:
                    _px0 = 0
                _floor = max(0, _px0 - 14)
                if str(hit.get("side") or "").upper() == "LOW":
                    box_target = _structural_low_below(d, close, floor_idx=_floor)
                    if box_target:
                        box_target = box_target * 0.99  # کمی پایین‌تر از کف ساختاری
                else:
                    box_target = _structural_high_above(d, close, floor_idx=_floor)
                    if box_target:
                        box_target = box_target * 1.01  # «کمی بالاترش»
                try:
                    _v20 = float(d["volume"].tail(20).mean() or 0.0)
                    vol_ratio = (float(d["volume"].iloc[-1]) / _v20) if _v20 > 0 else 0.0
                except Exception:
                    vol_ratio = 0.0
                _spot_pid = spot_pattern_fingerprint(pat)
                if spot_pattern_is_retired(symbol, tf, _spot_pid):
                    continue
                sig = (_spot_sig(symbol, tf, kind, hit.get("side"),
                                 _lns[0].get("x0", 0), _lns[-1].get("x0", 0))
                       + (f"|{_spot_pid}" if _spot_pid else ""))
                out.append({
                    "stage": hit["stage"], "side": hit["side"],
                    "symbol": symbol.upper(), "tf": tf, "pattern": kind,
                    "pattern_fa": pattern_info(kind)["fa"],
                    "rule_fa": pattern_info(kind)["rule_fa"],
                    "close": close, "edge": float(hit["edge"]),
                    "distance_pct": round((float(hit["edge"]) - close)
                                          / close * 100.0, 3),
                    "atr": float(atr), "vol_ratio": round(vol_ratio, 2),
                    "box_target": float(box_target) if box_target else 0.0,
                    # Compatibility keys for old senders/read-only history.
                    "box_top": (float(box_target) if box_target and box_target > close else 0.0),
                    "box_bottom": (float(box_target) if box_target and box_target < close else 0.0),
                    "pattern_commands": [pat], "sig": sig,
                    "spot_pattern_id": _spot_pid,
                    "spot_macro": False,
                    "spot_lane": "LIVE",
                    "spot_macro_window": 0,
                    "stage_history": dict(_history),
                    "bar_ts": str(d["timestamp"].iloc[-1]),
                    "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                })
        except Exception as exc:
            print(f"spot ladder warning {symbol} {tf}: {exc}")
            continue
    # strongest stage per shape-signature; never two items for one shape
    best: Dict[str, dict] = {}
    for item in out:
        cur = best.get(item["sig"])
        if cur is None or STAGE_RANK[item["stage"]] > STAGE_RANK[cur["stage"]]:
            best[item["sig"]] = item
    items = list(best.values())
    # Every detector-owned Symbol+TF+fingerprint is an independent public
    # journey. Duplicate observations of that exact shape still collapse to
    # their strongest currently observed stage.
    return select_best_spot_timeframe(items)


def _best_break_per_tf(items: List[dict]) -> List[dict]:
    """Keep the strongest BREAK observation for each TF+geometry chain."""
    breaks: Dict[str, dict] = {}
    rest: List[dict] = []
    for it in items or []:
        if str(it.get("stage") or "") not in ("BREAK_UP", "BREAK_DOWN"):
            rest.append(it)
            continue
        tf = str(it.get("tf") or "")
        owner = f"{tf}|{_item_geometry_id(it) or 'legacy'}"
        _w = _structural_weight((it.get("pattern_commands") or [{}])[0])
        _r = STAGE_RANK.get(str(it.get("stage") or ""), 0)
        cur = breaks.get(owner)
        if cur is None or (_w, _r) > (cur["_w73"], cur["_r73"]):
            breaks[owner] = {"it": it, "_w73": _w, "_r73": _r}
    return rest + [v["it"] for v in breaks.values()]


def scan_spot_update_events(symbol: str, frames: Dict[str, pd.DataFrame],
                            cooldown_h: float = 12.0) -> List[dict]:
    """r57 (Viva: «الکی آپدیت نده» — only MAJOR events become spot updates):
      • حجم: the last candle's volume ≥ 1.8× its 20-candle average;
      • دیس‌پلیس‌منت: a body ≥ 1.5×ATR (either direction, with its side);
      • برخورد: price touching EITHER structural extreme of the pattern
        window (last-120-bar high or low) within 0.3×ATR.
    Deduped per (symbol, tf, kind) via bot_kv stamps (12h default) — reads
    only, markers are written by commit_spot_update_events AFTER a send."""
    from database.bot_kv import get_json as _g
    import time as _t
    now = _t.time()
    state = _g("spot_update_events", {}) or {}
    out: List[dict] = []
    for tf in SPOT_TRIGGERS:
        df = frames.get(tf)
        if df is None or len(df) < 45:
            continue
        try:
            d = _sane_ohlcv(df.reset_index(drop=True))
            atr = _atr(d)
            if atr <= 0 or not _fresh(d, tf):
                continue
            close = float(d["close"].iloc[-1])
            v20 = float(d["volume"].tail(20).mean() or 0.0)
            vlast = float(d["volume"].iloc[-1] or 0.0)
            vr = (vlast / v20) if v20 > 0 else 0.0
            body = abs(float(d["close"].iloc[-1]) - float(d["open"].iloc[-1]))
            hi120 = float(d["high"].tail(120).max())
            lo120 = float(d["low"].tail(120).min())
            cands = []
            if vr >= 1.8:
                side_fa = "خرید" if close >= float(d["open"].iloc[-1]) else "فروش"
                cands.append(("vol", f"جهش حجم ≈ {vr:.1f}× میانگین ۲۰کندله — سمتِ {side_fa}"))
            if body >= 1.5 * atr:
                dir_fa = "صعودی" if close >= float(d["open"].iloc[-1]) else "نزولی"
                cands.append(("disp", f"کندلِ دیس‌پلیس‌منت {dir_fa} (بدنه ≥ ۱٫۵×ATR)"))
            if hi120 - 0.3 * atr <= close <= hi120 + 0.3 * atr:
                cands.append(("touch_high", "برخورد به سقفِ ساختاری الگو/ترند"))
            elif lo120 + 0.3 * atr >= close >= lo120 - 0.3 * atr:
                cands.append(("touch_low", "برخورد به کفِ ساختاری الگو/ترند"))
            for kind, text_fa in cands:
                key = f"{symbol}|{tf}|{kind}"
                if now - float((state.get(key) or {}).get("ts", 0)) < cooldown_h * 3600.0:
                    continue
                out.append({"symbol": symbol.upper(), "tf": tf, "kind": kind,
                            "text_fa": text_fa, "event_key": key,
                            "close": close, "vol_ratio": vr,
                            "ts": str(d["timestamp"].iloc[-1])})
        except Exception as exc:
            print(f"spot update-event warning {symbol} {tf}: {exc}")
            continue
    return out


def commit_spot_update_events(events) -> None:
    """Stamp the sent events (handoff law: marker AFTER success)."""
    from database.bot_kv import get_json as _g, set_json as _s
    import time as _t
    now = _t.time()
    state = {k: v for k, v in (_g("spot_update_events", {}) or {}).items()
             if now - float((v or {}).get("ts", 0)) < 7 * 24 * 3600.0}
    for e in events or []:
        state[str(e.get("event_key") or "")] = {"ts": now}
    _s("spot_update_events", state)


def _spot_sig(symbol, tf, kind, side, x0a, x0b) -> str:
    """Viva 10-10 (his «3 updates, 3 claims»): the ladder key must survive
    refits — bucket the pattern centre by 10 bars instead of exact anchor
    indices (a few-bar refit keeps the ladder; a genuinely new location,
    shape or side opens a new one)."""
    try:
        mid = (float(x0a or 0) + float(x0b or 0)) / 2.0
        bucket = int(mid // 10)
    except (TypeError, ValueError):
        bucket = 0
    return (f"{str(symbol or '').upper()}|{tf}|{str(kind or '').upper()}|"
            f"{str(side or '').upper()}|{bucket}")


def spot_alert_check(item: dict) -> bool:
    """May this ladder item speak? Stage-advance always may; the same stage
    again only after its cooldown AND only on a NEW candle. Reads only — the
    marker is written by spot_alert_commit AFTER a successful send (handoff
    law: never store a dedup marker before the send succeeded)."""
    try:
        from database.bot_kv import get_json as _g
        import time as _t
        now = _t.time()
        state = {k: v for k, v in (_g("spot_alerts", {}) or {}).items()
                 if now - float((v or {}).get("ts", 0)) < _ALERT_TTL_H * 3600.0}
        prev = state.get(str(item.get("sig") or "")) or {}
        rank = STAGE_RANK.get(str(item.get("stage") or ""), 0)
        prev_rank = STAGE_RANK.get(str(prev.get("stage") or ""), 0)
        event_day = _spot_event_day(
            item.get("detected_at") or item.get("bar_ts"), now)
        if not prev:
            return True
        if rank > prev_rank:
            return True
        if rank < prev_rank:
            return False                       # the ladder never walks backward
        previous_day = str(prev.get("day") or
                           _spot_event_day(None, float(prev.get("ts") or now)))
        if previous_day == event_day:
            return False                       # same-day repeat is not progression
        cd = float(_STAGE_COOLDOWN_H.get(str(item.get("stage") or ""), 24.0)) * 3600.0
        return (cd > 0.0
                and (now - float(prev.get("ts", 0))) >= cd
                and str(prev.get("bar") or "") != str(item.get("bar_ts") or ""))
    except Exception as _exc67:
        # 10-09: NEVER die silently — a dedup-read failure used to mute the
        # whole ladder with zero trace. Still fail-closed (no spam), but LOUD
        # so the Railway log names the cause.
        print(f"spot_alert_check KV/read failed ({type(_exc67).__name__}): {_exc67}")
        return False


def spot_alert_commit(item: dict) -> None:
    """Mark the stage as spoken (call only after a successful send)."""
    try:
        from database.bot_kv import get_json as _g, set_json as _s
        import time as _t
        now = _t.time()
        state = {
            k: v for k, v in (_g("spot_alerts", {}) or {}).items()
            if now - float((v or {}).get("ts", 0)) < _ALERT_TTL_H * 3600.0
        }
        state[str(item.get("sig") or "")] = {
            "stage": str(item.get("stage") or ""),
            "rank": STAGE_RANK.get(str(item.get("stage") or ""), 0),
            "ts": now,
            "day": _spot_event_day(
                item.get("detected_at") or item.get("bar_ts"), now),
            "bar": str(item.get("bar_ts") or "")}
        _s("spot_alerts", state)
    except Exception:
        pass


def spot_alert_mark_confirmed(sig: str) -> None:
    """A published spot signal closes the ladder for its shape — the ladder
    never walks backward (CONFIRM outranks every warning)."""
    try:
        from database.bot_kv import get_json as _g, set_json as _s
        import time as _t
        now = _t.time()
        state = {
            k: v for k, v in (_g("spot_alerts", {}) or {}).items()
            if now - float((v or {}).get("ts", 0)) < _ALERT_TTL_H * 3600.0
        }
        state[str(sig or "")] = {"stage": "CONFIRM",
                                 "rank": STAGE_RANK["CONFIRM"],
                                 "ts": now, "bar": ""}
        _s("spot_alerts", state)
    except Exception:
        pass


_SPOT_BREAK_LOCK_H = {"4h": 4.0, "1d": 24.0,
                      "3d": 72.0, "1w": 168.0}


def _spot_break_lock_key(item: dict) -> str:
    sym = str(item.get("symbol") or "").upper()
    tf = str(item.get("tf") or "")
    side = "UP" if str(item.get("stage") or "") == "BREAK_UP" else "DOWN"
    lane = "|MACRO" if (item.get("spot_macro")
                              or str(item.get("spot_lane") or "").upper() == "MACRO") else ""
    geometry = str(item.get("spot_pattern_id") or "").strip().lower()
    return (f"spot_break_lock|{sym}|{tf}|{side}"
            + (f"|{geometry}" if geometry else "") + lane)


def spot_break_lock_check(item: dict) -> bool:
    """KINDLESS BREAK gate inside one exact geometry chain.

    One BREAK warning per (symbol, tf, fingerprint, side) per 1xTF (min 4h),
    without suppressing a distinct valid geometry. Non-BREAK stages pass
    through untouched. Fail-open (a KV outage must not mute warnings)."""
    try:
        if str(item.get("stage") or "") not in ("BREAK_UP", "BREAK_DOWN"):
            return True
        from database.bot_kv import get_json as _g
        import time as _t
        key = _spot_break_lock_key(item)
        mark = (_g(key, {}) or {})
        win_h = max(4.0, float(_SPOT_BREAK_LOCK_H.get(
            str(item.get("tf") or ""), 4.0)))
        if mark and (_t.time() - float(mark.get("ts", 0))) < win_h * 3600.0:
            print(f"SPOT BREAK-LOCK suppress "
                  f"{item.get('symbol')}|{item.get('tf')}|{item.get('stage')} "
                  f"kind={item.get('pattern')} "
                  f"(locked by {mark.get('kind')} "
                  f"{(_t.time() - float(mark.get('ts', 0))) / 3600.0:.1f}h ago)")
            return False
        return True
    except Exception as _exc73:
        print(f"spot_break_lock_check failed open ({_exc73})")
        return True


def spot_break_lock_commit(item: dict) -> None:
    """Stamp the kindless BREAK lock — call ONLY after a successful send."""
    try:
        if str(item.get("stage") or "") not in ("BREAK_UP", "BREAK_DOWN"):
            return
        from database.bot_kv import set_json as _s
        import time as _t
        _s(_spot_break_lock_key(item),
           {"ts": _t.time(), "kind": str(item.get("pattern") or "")})
    except Exception:
        pass


# ═══════════════════════════════════════════════════════════════════════════
# SPOT STRONGEST-ONLY V3.  A later observed state supersedes weaker UNSENT
# states; it never backfills them as multiple charts in one scan.  Already sent
# stages remain immutable receipts and a later stage may reply to the strongest
# available earlier receipt.  This preserves one public id without forcing an
# artificial initial→touch→watch burst when the first observation is already a
# break.  Legacy V2/s1…s4 rows remain readable during rolling deployment.
# ═══════════════════════════════════════════════════════════════════════════
SPOT_DOMINO_SCHEMA = "SPOT_STRONGEST_ONLY_V3"
SPOT_JOURNEY_SLOTS = (
    "initial", "touch", "break_watch", "break_close", "confirm",
    "h1", "h2", "h3",
)
_SPOT_STAGE_ALIASES = {
    "initial": ("initial", "s1"),
    "touch": ("touch", "s2"),
    "break_watch": ("break_watch",),
    "break_close": ("break_close", "s3"),
    "confirm": ("confirm", "s4"),
    "h1": ("h1",), "h2": ("h2",), "h3": ("h3",),
}
_SPOT_STAGE_LEGACY = {
    "initial": "s1", "touch": "s2", "break_close": "s3",
    "confirm": "s4", "h1": "h1", "h2": "h2", "h3": "h3",
}
_SPOT_WARNING_STAGES = (
    "initial", "touch", "break_watch", "break_close", "confirm",
)
_SPOT_STAGE_STRENGTH = {
    stage: index for index, stage in enumerate(_SPOT_WARNING_STAGES)
}
_SPOT_PUBLIC_STAGE_ORDER = {
    stage: index for index, stage in enumerate(SPOT_JOURNEY_SLOTS)
}
_SPOT_STAGE_PARENTS = {
    "initial": (),
    "touch": ("initial",),
    "break_watch": ("touch", "initial"),
    "break_close": ("break_watch", "touch", "initial"),
    "confirm": ("break_close", "break_watch", "touch", "initial"),
    "h1": ("confirm", "break_close", "break_watch", "touch", "initial"),
    "h2": ("h1",), "h3": ("h2",),
}
_SPOT_GEOMETRY_VISUAL_STAGES = {
    "initial", "touch", "break_watch", "break_close", "confirm",
}
_SPOT_CHART_REUSE_STAGES = set(SPOT_JOURNEY_SLOTS)
# TP1/TP2/TP3 are sequential ledger replies only.  Their claim may reuse the
# existing geometry photo as thread ownership, but can never request new bytes.
_SPOT_TEXT_ONLY_STAGES = {"h1", "h2", "h3"}
_SPOT_VISUAL_STATE_BY_STAGE = {
    "initial": "INSIDE", "touch": "FIRST_TOUCH",
    "break_watch": "BREAKING", "break_close": "CLOSED_BREAK",
    "confirm": "CLOSED_BREAK",
}


def _spot_chain_visual(chain_meta: dict) -> dict:
    """First immutable physical chart owned by one geometry, if any."""
    meta = chain_meta or {}
    visual = dict(meta.get("visual") or {})
    if int(visual.get("photo") or 0) > 0:
        return visual
    nodes = dict(meta.get("nodes") or {})
    for stage in ("initial", "touch", "break_watch", "break_close", "confirm"):
        node = dict(nodes.get(stage) or {})
        photo = int(node.get("photo") or 0)
        if photo:
            return {"photo": photo, "text": int(node.get("text") or 0),
                    "stage": stage, "state": _SPOT_VISUAL_STATE_BY_STAGE[stage],
                    "at": float(node.get("at") or 0.0)}
    return {}


def spot_chain_chart_cap() -> int:
    """One geometry may own exactly one immutable physical chart."""
    return 1


def _spot_chain_kv_key(symbol: str, tf: str, lane: str = "LIVE",
                       geometry_id: str = "") -> str:
    """Durable chain key; current chains may be isolated by geometry.

    The three-argument form remains the legacy owner key for read compatibility.
    New production claims append the stable detector fingerprint so two valid
    geometries on one Symbol+TF can each own an Initial and continue only their
    own Touch/Break/Confirm journey.
    """
    base = (f"spot_chain|{str(symbol or '').upper()}|{str(tf or '').upper()}"
            + ("|MACRO" if str(lane or "").upper() == "MACRO" else ""))
    geometry = str(geometry_id or "").strip().lower()
    return f"{base}|G|{geometry}" if geometry else base


def _spot_chain_index_key(symbol: str, tf: str, lane: str = "LIVE") -> str:
    return (f"spot_chain_index|{str(symbol or '').upper()}|"
            f"{str(tf or '').upper()}"
            + ("|MACRO" if str(lane or "").upper() == "MACRO" else ""))


def _spot_chain_set_index(symbol: str, tf: str, lane: str,
                          geometry_id: str, key: str, code: str = "") -> None:
    geometry = str(geometry_id or "").strip().lower()
    if not geometry:
        return
    try:
        from database.bot_kv import mutate_json
        value = {
            "geometry_id": geometry, "key": str(key or ""),
            "code": _ascii_public_code(code or ""),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        mutate_json(_spot_chain_index_key(symbol, tf, lane),
                    lambda _current: value, {})
    except Exception:
        pass


def _ascii_public_code(value: str) -> str:
    """Normalize every Unicode decimal digit in a public id to ASCII."""
    import unicodedata as _ud
    out = []
    for char in str(value or ""):
        try:
            out.append(str(_ud.decimal(char)))
        except (TypeError, ValueError):
            out.append(char)
    return "".join(out)


def spot_domino_stage(item: dict, *, source: str = "") -> str:
    """Map one detector/ticker event to its semantic domino stage."""
    raw = str((item or {}).get("stage") or "INITIAL").strip().upper()
    origin = str(source or (item or {}).get("_event_source") or "closed").lower()
    if raw in {"INSIDE", "INITIAL", "MACRO_INSIDE"}:
        return "initial"
    if raw == "TOUCH":
        return "touch"
    # RETEST is proof that a break already happened.  Publishing it through the
    # TOUCH slot would violate the no-touch-after-break contract, so it owns the
    # stronger in-progress-break slot while retaining its truthful public label.
    if raw in {"NEAR_BREAK", "RETEST"}:
        return "break_watch"
    if raw in {"BREAK_UP", "BREAK_DOWN"}:
        return "break_watch" if origin in {"ticker", "live", "intrabar"} else "break_close"
    if raw in {"CONFIRM", "CONFIRMATION"}:
        return "confirm"
    if raw in {"TP1", "H1"}:
        return "h1"
    if raw in {"TP2", "H2"}:
        return "h2"
    if raw in {"TP3", "H3"}:
        return "h3"
    return "initial"


def spot_chain_stage_mid(chain_meta: dict, stage: str) -> int:
    """Read one committed stage text id from V2 or its legacy alias."""
    try:
        meta = chain_meta or {}
        node = (meta.get("nodes") or {}).get(str(stage)) or {}
        mid = int((node or {}).get("text") or 0)
        if mid:
            return mid
        for key in _SPOT_STAGE_ALIASES.get(str(stage), (str(stage),)):
            mid = int(meta.get(key) or 0)
            if mid:
                return mid
        if stage == "initial" and not (meta.get("nodes") or {}):
            # Legacy rows used ``head`` as their implicit first alert.  In the
            # strongest-only schema a chain may legitimately begin at TOUCH or
            # BREAK_WATCH, so its head must never fabricate an INITIAL receipt.
            return int(meta.get("first") or meta.get("head") or 0)
    except Exception:
        pass
    return 0


def spot_chain_predecessor(chain_meta: dict, stage: str) -> int:
    """Return the strongest real earlier receipt; never invent a missing node."""
    for parent in _SPOT_STAGE_PARENTS.get(str(stage), ()):
        mid = spot_chain_stage_mid(chain_meta, parent)
        if mid:
            return mid
    return 0


def spot_chain_snapshot(symbol: str, tf: str, lane: str = "LIVE",
                        geometry_id: str = "") -> dict:
    """Read one exact geometry chain; no-geometry calls return the latest.

    Legacy owner-level rows remain readable. They seed the new key only when
    their stored fingerprint matches, so migration cannot lend one geometry's
    public code/chart to another.
    """
    try:
        from database.bot_kv import get_json_fresh
        geometry = str(geometry_id or "").strip().lower()
        if geometry:
            exact = dict(get_json_fresh(
                _spot_chain_kv_key(symbol, tf, lane, geometry), {}) or {})
            if exact:
                return exact
            legacy = dict(get_json_fresh(
                _spot_chain_kv_key(symbol, tf, lane), {}) or {})
            return legacy if str(legacy.get("geometry_id") or "").lower() == geometry else {}
        index = dict(get_json_fresh(
            _spot_chain_index_key(symbol, tf, lane), {}) or {})
        indexed_geometry = str(index.get("geometry_id") or "").lower()
        if indexed_geometry:
            exact = dict(get_json_fresh(
                _spot_chain_kv_key(symbol, tf, lane, indexed_geometry), {}) or {})
            if exact:
                return exact
        return dict(get_json_fresh(_spot_chain_kv_key(symbol, tf, lane), {}) or {})
    except Exception:
        return {}


def _spot_event_day(value=None, stamp: float = None) -> str:
    """Canonical Tehran calendar day for one observed lifecycle event."""
    try:
        from zoneinfo import ZoneInfo
        if value not in (None, ""):
            moment = pd.Timestamp(value)
            if moment.tzinfo is None:
                moment = moment.tz_localize("UTC")
            else:
                moment = moment.tz_convert("UTC")
            return moment.tz_convert("Asia/Tehran").date().isoformat()
        moment = datetime.fromtimestamp(
            float(stamp if stamp is not None else datetime.now().timestamp()),
            tz=timezone.utc)
        return moment.astimezone(ZoneInfo("Asia/Tehran")).date().isoformat()
    except Exception:
        return datetime.now(timezone.utc).date().isoformat()


def _spot_day_high_water(meta: dict, day: str) -> int:
    """Highest committed or pending public stage for one owner/day."""
    rank = -1
    try:
        receipt = dict(((meta or {}).get("publication_days") or {}).get(day) or {})
        rank = max(rank, int(receipt.get("rank", -1)))
    except Exception:
        pass
    for name, claim in dict((meta or {}).get("pending") or {}).items():
        try:
            if str((claim or {}).get("day") or "") != str(day):
                continue
            rank = max(rank, int((claim or {}).get(
                "rank", _SPOT_PUBLIC_STAGE_ORDER.get(str(name), -1))))
        except Exception:
            continue
    return rank


def spot_chain_claim_stage(symbol: str, tf: str, lane: str,
                           geometry_id: str, stage: str, *,
                           public_code: str = "", now: float = None,
                           event_at=None,
                           independent_geometry: bool = False) -> dict:
    """Atomically reserve the strongest observed Spot stage.

    A stronger warning supersedes weaker unsent reservations; weaker stages can
    never walk backward over it.  The unique token is rechecked immediately
    before Telegram.  Only sequential hit stages retain a mandatory parent.
    """
    import time as _time
    import uuid as _uuid
    from database.bot_kv import mutate_json

    stage = str(stage or "").lower()
    if stage not in SPOT_JOURNEY_SLOTS:
        return {"acquired": False, "reason": "INVALID_STAGE", "stage": stage}
    if str(lane or "").upper() == "MACRO":
        return {"acquired": False, "committed": False,
                "reason": "SPOT_MACRO_RETIRED", "stage": stage,
                "chart_required": False, "reuse_photo_mid": 0,
                "reuse_text_mid": 0}
    stamp = float(now if now is not None else _time.time())
    event_day = _spot_event_day(event_at, stamp)
    event_rank = int(_SPOT_PUBLIC_STAGE_ORDER.get(stage, -1))
    token = _uuid.uuid4().hex
    geometry = str(geometry_id or "").strip().lower()
    if independent_geometry and not geometry:
        return {"acquired": False, "committed": False,
                "reason": "MISSING_GEOMETRY", "stage": stage,
                "chart_required": False, "reuse_photo_mid": 0,
                "reuse_text_mid": 0}
    proposed = _ascii_public_code(public_code or _next_spot_public_code())
    key = _spot_chain_kv_key(
        symbol, tf, lane, geometry if independent_geometry else "")
    seed = {}
    if independent_geometry and geometry:
        try:
            from database.bot_kv import get_json
            legacy = dict(get_json(_spot_chain_kv_key(symbol, tf, lane), {}) or {})
            if str(legacy.get("geometry_id") or "").lower() == geometry:
                seed = legacy
        except Exception:
            seed = {}

    def _claim(raw):
        before = dict(raw or {})
        day_high_water = _spot_day_high_water(before, event_day)
        meta, _rotated = spot_chain_bind_geometry(before, geometry, stage)
        existing_code = _ascii_public_code(meta.get("code") or "")
        if existing_code and public_code and existing_code != _ascii_public_code(public_code):
            meta["claim_conflict"] = "PUBLIC_CODE_MISMATCH"
            return meta
        if not existing_code:
            existing_code = proposed
        meta["code"] = existing_code
        # A later-stage item can be rebound to the current journey when its
        # rolling detector fingerprint drifted.  Never overwrite the geometry
        # that owns the already-published predecessor nodes.
        if not meta.get("geometry_id"):
            meta["geometry_id"] = geometry
        meta["domino_schema"] = SPOT_DOMINO_SCHEMA
        if spot_chain_stage_mid(meta, stage):
            return meta
        pending = dict(meta.get("pending") or {})

        if stage in _SPOT_STAGE_STRENGTH:
            strength = _SPOT_STAGE_STRENGTH[stage]
            # A weaker observation can never speak after a stronger warning or
            # confirmation has already committed or is currently being sent.
            for stronger, stronger_rank in _SPOT_STAGE_STRENGTH.items():
                if stronger_rank <= strength:
                    continue
                if (spot_chain_stage_mid(meta, stronger)
                        or (pending.get(stronger) or {}).get("token")):
                    meta["claim_conflict"] = "SUPERSEDED_BY_STRONGER_STAGE"
                    return meta
            # Conversely, the stronger state atomically invalidates every
            # weaker UNSENT reservation.  The sender rechecks its token just
            # before Telegram, so a stale renderer cannot leak an old alert.
            superseded = dict(meta.get("superseded") or {})
            for weaker, weaker_rank in _SPOT_STAGE_STRENGTH.items():
                if weaker_rank >= strength or weaker not in pending:
                    continue
                pending.pop(weaker, None)
                superseded[weaker] = {"by": stage, "at": stamp}
            if superseded:
                meta["superseded"] = superseded

        # One owner/day may speak again only for real forward progression.
        # Stronger-stage conflicts above retain their more precise reason.  On
        # a same-rank refit rejection, return the pre-rotation chain so its
        # public receipt cannot be erased.
        if day_high_water >= event_rank:
            blocked = dict(before)
            blocked["claim_conflict"] = "NO_DAILY_PROGRESSION"
            return blocked

        prior = dict(pending.get(stage) or {})
        if prior and stamp - float(prior.get("at") or 0.0) <= 600.0:
            return meta
        visual = (_spot_chain_visual(meta)
                  if stage in _SPOT_CHART_REUSE_STAGES else {})
        chart_required = (False if stage in _SPOT_TEXT_ONLY_STAGES
                          else not bool(int(visual.get("photo") or 0)))
        if chart_required and int(meta.get("charts") or 0) >= spot_chain_chart_cap():
            meta["claim_conflict"] = "CHART_CAP_REACHED"
            return meta
        parent = spot_chain_predecessor(meta, stage)
        # Warning/confirmation stages may be the first real observation and do
        # not require fabricated predecessors.  Sequential hit stages remain
        # fail-closed because TP2/TP3 cannot exist without their actual hit.
        if stage in {"h1", "h2", "h3"} and not parent:
            meta["claim_conflict"] = "HIT_PREDECESSOR_MISSING"
            return meta
        if stage in {"h1", "h2", "h3"} and not visual:
            meta["claim_conflict"] = "GEOMETRY_VISUAL_MISSING"
            return meta
        pending[stage] = {
            "token": token, "at": stamp, "day": event_day,
            "rank": event_rank, "event_at": str(event_at or ""),
            "chart_required": bool(chart_required),
            "visual_reused": not bool(chart_required),
            "reuse_photo_mid": int(visual.get("photo") or 0),
            "reuse_text_mid": int(visual.get("text") or 0),
        }
        meta["pending"] = pending
        meta.pop("claim_conflict", None)
        return meta

    stored = mutate_json(key, _claim, seed) or {}
    code = _ascii_public_code(stored.get("code") or "")
    # The compatibility latest-index is advanced only by a durable Telegram
    # commit, never by a pending/blocked claim (one fewer KV write per attempt).
    committed_mid = spot_chain_stage_mid(stored, stage)
    pending = (stored.get("pending") or {}).get(stage) or {}
    acquired = bool(str(pending.get("token") or "") == token and not committed_mid)
    conflict = str(stored.get("claim_conflict") or "")
    conflict_blocks_receipt = conflict in {
        "NO_DAILY_PROGRESSION", "PUBLIC_CODE_MISMATCH",
        "SUPERSEDED_BY_STRONGER_STAGE", "CHART_CAP_REACHED",
    }
    effective_committed = bool(committed_mid and not conflict_blocks_receipt)
    return {
        "acquired": acquired,
        "committed": effective_committed,
        "message_id": int(committed_mid or 0) if effective_committed else 0,
        "reason": ("ACQUIRED" if acquired else
                   "COMMITTED" if effective_committed else
                   conflict or "BUSY"),
        "key": key, "stage": stage, "token": token if acquired else "",
        "code": code, "geometry_id": str(stored.get("geometry_id") or ""),
        "reply_to": int(spot_chain_predecessor(stored, stage) or 0),
        "chart_required": bool(pending.get("chart_required", True)),
        "reuse_photo_mid": int(pending.get("reuse_photo_mid") or 0),
        "reuse_text_mid": int(pending.get("reuse_text_mid") or 0),
        "visual_state": str((_spot_chain_visual(stored) or {}).get("state") or ""),
        "meta": dict(stored),
    }


def _spot_chain_storage_key(symbol: str, tf: str, lane: str,
                            geometry_id: str) -> str:
    """Choose an existing geometry key, else the rolling-deploy legacy key."""
    geometry = str(geometry_id or "").strip().lower()
    if geometry:
        exact = _spot_chain_kv_key(symbol, tf, lane, geometry)
        try:
            from database.bot_kv import get_json_fresh
            if dict(get_json_fresh(exact, {}) or {}):
                return exact
        except Exception:
            pass
    return _spot_chain_kv_key(symbol, tf, lane)


def spot_chain_claim_is_active(symbol: str, tf: str, lane: str,
                               geometry_id: str, stage: str,
                               token: str) -> bool:
    """Final pre-Telegram ownership check for a reserved stage token."""
    try:
        stage = str(stage or "").lower()
        if stage not in SPOT_JOURNEY_SLOTS or not str(token or ""):
            return False
        meta = spot_chain_snapshot(symbol, tf, lane, geometry_id)
        stored_geometry = str(meta.get("geometry_id") or "").lower()
        geometry = str(geometry_id or "").lower()
        if geometry and stored_geometry and geometry != stored_geometry:
            return False
        if spot_chain_stage_mid(meta, stage):
            return False
        pending = dict(meta.get("pending") or {})
        claim = dict(pending.get(stage) or {})
        if str(claim.get("token") or "") != str(token):
            return False
        if stage in _SPOT_STAGE_STRENGTH:
            strength = _SPOT_STAGE_STRENGTH[stage]
            for stronger, stronger_rank in _SPOT_STAGE_STRENGTH.items():
                if stronger_rank <= strength:
                    continue
                if (spot_chain_stage_mid(meta, stronger)
                        or (pending.get(stronger) or {}).get("token")):
                    return False
        return True
    except Exception:
        return False


def spot_chain_commit_stage(symbol: str, tf: str, lane: str,
                            geometry_id: str, stage: str, public_code: str,
                            *, token: str = "", photo_mid: int = 0,
                            text_mid: int = 0) -> dict:
    """Commit one delivered chart/text pair without clobbering sibling stages."""
    import time as _time
    from database.bot_kv import mutate_json

    stage = str(stage or "").lower()
    if (stage not in SPOT_JOURNEY_SLOTS
            or str(lane or "").upper() == "MACRO"
            or int(photo_mid or 0) <= 0 or int(text_mid or 0) <= 0):
        return {}
    geometry = str(geometry_id or "").strip().lower()
    code = _ascii_public_code(public_code)
    key = _spot_chain_storage_key(symbol, tf, lane, geometry)

    def _commit(raw):
        committed_photo_mid = int(photo_mid)
        meta, rotated = spot_chain_bind_geometry(
            dict(raw or {}), geometry, stage)
        if rotated or _ascii_public_code(meta.get("code") or "") != code:
            meta["commit_conflict"] = "CHAIN_IDENTITY_CHANGED"
            return meta
        pending = dict(meta.get("pending") or {})
        claim = dict(pending.get(stage) or {})
        existing = spot_chain_stage_mid(meta, stage)
        if existing:
            return meta
        if token and str(claim.get("token") or "") != str(token):
            meta["commit_conflict"] = "CLAIM_TOKEN_CHANGED"
            return meta
        if stage in _SPOT_STAGE_STRENGTH:
            strength = _SPOT_STAGE_STRENGTH[stage]
            for stronger, stronger_rank in _SPOT_STAGE_STRENGTH.items():
                if stronger_rank > strength and spot_chain_stage_mid(meta, stronger):
                    meta["commit_conflict"] = "SUPERSEDED_BY_STRONGER_STAGE"
                    return meta
            for weaker, weaker_rank in _SPOT_STAGE_STRENGTH.items():
                if weaker_rank < strength:
                    pending.pop(weaker, None)
        old_charts = int(meta.get("charts") or 0)
        committed_at = _time.time()
        committed_day = str(claim.get("day") or
                            _spot_event_day(None, committed_at))
        committed_rank = int(claim.get(
            "rank", _SPOT_PUBLIC_STAGE_ORDER.get(stage, -1)))
        visual = (_spot_chain_visual(meta)
                  if stage in _SPOT_CHART_REUSE_STAGES else {})
        visual_reused = bool(claim.get("visual_reused"))
        if visual_reused:
            owner_photo = int(visual.get("photo") or 0)
            if not owner_photo:
                meta["commit_conflict"] = "GEOMETRY_VISUAL_MISSING"
                return meta
            committed_photo_mid = owner_photo
        nodes = dict(meta.get("nodes") or {})
        nodes[stage] = {"photo": int(committed_photo_mid), "text": int(text_mid),
                        "at": committed_at, "day": committed_day,
                        "rank": committed_rank,
                        "visual_reused": bool(visual_reused)}
        meta["nodes"] = nodes
        if stage in _SPOT_GEOMETRY_VISUAL_STAGES and not visual:
            meta["visual"] = {
                "photo": int(committed_photo_mid), "text": int(text_mid),
                "stage": stage, "state": _SPOT_VISUAL_STATE_BY_STAGE[stage],
                "at": committed_at,
            }
        publication_days = dict(meta.get("publication_days") or {})
        prior_day = dict(publication_days.get(committed_day) or {})
        if committed_rank > int(prior_day.get("rank", -1)):
            publication_days[committed_day] = {
                "rank": committed_rank, "stage": stage,
                "at": committed_at, "message_id": int(text_mid),
            }
        # ISO date keys sort chronologically; retain two weeks of proof.
        publication_days = dict(sorted(publication_days.items())[-14:])
        meta["publication_days"] = publication_days
        meta[stage] = int(text_mid)
        legacy = _SPOT_STAGE_LEGACY.get(stage)
        if legacy:
            meta[legacy] = int(text_mid)
        pending.pop(stage, None)
        meta["pending"] = pending
        sequence = [str(x) for x in (meta.get("stage_sequence") or [])]
        if stage not in sequence:
            sequence.append(stage)
        meta["stage_sequence"] = sequence
        physical_photos = {
            int((nodes.get(name) or {}).get("photo") or 0)
            for name in SPOT_JOURNEY_SLOTS
            if int((nodes.get(name) or {}).get("photo") or 0) > 0
        }
        added_physical_chart = not bool(visual_reused)
        meta["charts"] = min(
            spot_chain_chart_cap(),
            max(len(physical_photos),
                old_charts + (1 if added_physical_chart else 0)))
        meta["code"] = code
        meta["geometry_id"] = geometry or str(meta.get("geometry_id") or "")
        meta["domino_schema"] = SPOT_DOMINO_SCHEMA
        meta["mid"] = int(text_mid)
        meta["last"] = int(text_mid)
        meta["head"] = int(meta.get("head") or 0) or int(text_mid)
        meta["first"] = (spot_chain_stage_mid(meta, "initial")
                         or int(meta.get("first") or 0))
        meta["n"] = int(meta.get("n") or 0) + 1
        meta["ts"] = _time.time()
        if stage == "confirm":
            meta["confirm"] = int(text_mid)
        if stage == "initial":
            meta["alert"] = int(text_mid)
        meta.pop("commit_conflict", None)
        return meta

    stored = mutate_json(key, _commit, {}) or {}
    if (geometry and stored
            and spot_chain_stage_mid(stored, stage) == int(text_mid)):
        _spot_chain_set_index(symbol, tf, lane, geometry, key, code)
    return dict(stored) if spot_chain_stage_mid(stored, stage) == int(text_mid) else {}


def spot_chain_abort_stage(symbol: str, tf: str, lane: str,
                           geometry_id: str, stage: str, token: str) -> bool:
    """Release a reservation only when no Telegram request was attempted."""
    from database.bot_kv import mutate_json
    geometry = str(geometry_id or "").strip().lower()
    key = _spot_chain_storage_key(symbol, tf, lane, geometry)

    def _abort(raw):
        meta = dict(raw or {})
        if geometry and str(meta.get("geometry_id") or "").lower() != geometry:
            return meta
        pending = dict(meta.get("pending") or {})
        claim = dict(pending.get(str(stage)) or {})
        if str(claim.get("token") or "") == str(token or ""):
            pending.pop(str(stage), None)
            meta["pending"] = pending
        return meta

    stored = mutate_json(key, _abort, {}) or {}
    return str((((stored.get("pending") or {}).get(str(stage)) or {}).get("token") or "")) != str(token or "")


def _spot_journey_slot(chain_meta: dict, slot: str, now: float):
    """Pure compatibility claim check for V2 stages and legacy s1…s4 names."""
    legacy_to_v2 = {"s1": "initial", "s2": "touch", "s3": "break_close",
                    "s4": "confirm"}
    stage = legacy_to_v2.get(str(slot), str(slot))
    try:
        if stage not in SPOT_JOURNEY_SLOTS:
            return None
        meta = chain_meta or {}
        if spot_chain_stage_mid(meta, stage):
            return None
        pending = (meta.get("pending") or {}).get(stage) or {}
        pending_at = float(pending.get("at") or meta.get(f"{slot}p") or 0.0)
        if pending_at and float(now) - pending_at <= 600.0:
            return None
        if int(meta.get("charts") or 0) >= spot_chain_chart_cap():
            return None
        return slot
    except Exception:
        return None


def build_spot_alert_candidate(item: dict):
    """A render-only candidate for a ladder warning (NEVER a trade signal):
    the same SPOT chart language from the FIRST warning — log axis, the green
    box riding to the next structural high, the shape's own lines — but no
    long/short tool (that belongs to confirmed charts only)."""
    from analysis.models import SignalCandidate
    stage = str(item.get("stage") or "TOUCH")
    tf = str(item.get("tf") or "4h").lower()
    close = float(item.get("close") or 0.0)
    edge = float(item.get("edge") or 0.0)
    atr = float(item.get("atr") or 0.0)
    target = float(item.get("box_target") or item.get("box_top")
                   or item.get("box_bottom") or 0.0)
    bearish = stage == "BREAK_DOWN" or str(item.get("side") or "").upper() == "LOW"
    # Trade permission is always LONG; bearish WATCH cards use SHORT only as
    # non-trade display semantics for protection/exit guidance.
    trade_direction="LONG"
    kind = str(item.get("pattern") or "")
    _alert_pattern = (item.get("pattern_commands") or [{}])[0]
    _alert_macro = False
    public_state = spot_public_chart_state(item)
    meta = {
        "market": "SPOT", "engine": "SPOT", "log_scale": True,
        "spot_trade_direction": trade_direction,
        "spot_measured_box": True,
        "spot_box_target": target,
        "spot_box_top": target if target > close else 0.0,
        "spot_box_bottom": target if 0 < target < close else 0.0,
        "spot_alert_stage": stage,
        "spot_public_chart_state": public_state,
        "spot_alert_side": str(item.get("side") or ""),
        "spot_local_geometry_contract": "SPOT_LOCAL_TECHCLASSIC_V1",
        "spot_macro": _alert_macro,
        "spot_lane": "LIVE",
        "spot_macro_window": 0,
        "atr": atr, "pattern_type": kind,
        "observed_break_edge": str(item.get("side") or ""),
        "break_edge": str(item.get("side") or ""),
        "spot_watch_only": True,
        "spot_pattern_id": str(item.get("spot_pattern_id") or spot_pattern_fingerprint(
            (item.get("pattern_commands") or [{}])[0])),
        "pattern_state_label": str(item.get("pattern_fa") or ""),
        "pattern_rule_fa": str(item.get("rule_fa") or ""),
        "render_patterns": list(item.get("pattern_commands") or []),
        # R99q24 (the audit's REF-002): a SPOT alert used to print a pattern
        # name and rule with NO engine reference and no selection state. The
        # same law stamp every setup uses is applied here, on the exact shape
        # this alert is about, so the reference and the state travel with the
        # message.
        "viva_state": "ALERT",
    }
    try:
        from analysis.pattern_law import engine_stamp as _es24s
        _es24s(meta, None, SPOT_SETUP_CODE)
        _pats24 = meta.get("pattern_law_all") or meta.get("render_patterns") or []
        if _pats24:
            _first24 = _pats24[0]
            if isinstance(_first24, dict):
                meta["selected_pattern_pid"] = str(_first24.get("pid") or "")
                meta["pattern_selection"] = "spot_alert_shape"
                meta["law_state"] = str(_first24.get("select_state")
                                        or _first24.get("break_state") or "")
                from analysis.pattern_law import (STATE_FA as _SFA24,
                                                  pattern_ref_fa as _rfa24,
                                                  label_fa as _lfa24)
                meta["law_state_fa"] = _SFA24.get(meta["law_state"], meta["law_state"])
                _slug24 = str(_first24.get("law_slug") or _first24.get("type") or "").upper()
                meta["law_slug"] = _slug24
                meta["pattern_ref"] = _rfa24(_slug24)
                meta["pattern_label_fa"] = _lfa24(_slug24)
    except Exception as _e24s:
        print(f"spot law stamp warning: {_e24s}")
    return SignalCandidate(
        signal_id=(f"viva-spotalert-{str(item.get('symbol') or '').upper()}-"
                   f"{tf}-{stage}-{str(item.get('bar_ts') or '')[:13].replace(' ', 'T')}"),
        symbol=str(item.get("symbol") or "").upper(),
        style=_SPOT_STYLE_BY_TF.get(tf, "SWING"),
        setup_code=SPOT_SETUP_CODE,
        setup_name=f"Spot {item.get('pattern_fa') or ''}".strip(),
        strategy_fa=str(item.get("rule_fa") or ""),
        # SHORT here is presentation semantics on a render-only WATCH card.
        # spot_trade_direction remains LONG and no trade signal is emitted.
        # A public WATCH is a qualified publication object, not an unscored
        # bookkeeping row.  The global boundary rejects anything below 8.
        direction=("SHORT" if bearish else "LONG"), score=8, status="WATCH",
        entry_zone_bottom=min(close, edge) - 0.25 * atr,
        entry_zone_top=max(close, edge) + 0.25 * atr,
        planned_entry=close,
        sl=close * (1.0 + 0.12 if bearish else 1.0 - 0.12),
        tp1=0.0, tp2=0.0,
        rr_tp1=0.0, rr_tp2=0.0, bias=("BEAR" if bearish else "BULL"),
        trigger_timeframe=tf, mandatory_gates={},
        created_at=str(item.get("detected_at") or ""), confirmed_at="",
        market=dict(item.get("market") or {}),
        metadata=meta,
    )


def spot_chain_chart_commit(chain_meta: dict) -> dict:
    """Compatibility counter for the geometry's one immutable physical chart."""
    m = dict(chain_meta or {})
    try:
        m["charts"] = min(spot_chain_chart_cap(),
                          int(m.get("charts") or 0) + 1)
    except Exception:
        m["charts"] = 1
    return m

# ═══════════════════════════════════════════════════════════════════════════
# SPOT HIT LANE. Confirmation opens a Spot position; TP1…TP3 then claim the
# required h1→h2→h3 text-only nodes of the same immutable public id. Nothing
# here changes detection: it records the confirmed ladder and evaluates live
# prices; the sender enforces the explicit sequential reply branch without
# allocating target charts.
# ═══════════════════════════════════════════════════════════════════════════
SPOT_POSITIONS_KEY = "spot_positions"


def spot_positions_open() -> dict:
    try:
        from database.bot_kv import get_json
        return dict(get_json(SPOT_POSITIONS_KEY, {}) or {})
    except Exception:
        return {}


def spot_position_open(candidate, targets, confirm_mid: int = 0) -> dict:
    """Record the spot position chart #4 opened (keyed by the unique id)."""
    try:
        md = dict(getattr(candidate, "metadata", None) or {})
        code = str(md.get("public_code") or getattr(candidate, "signal_id", "") or "")
        if not code:
            return {}
        _entry = float(getattr(candidate, "planned_entry", 0)
                        or getattr(candidate, "entry", 0)
                        or md.get("entry") or md.get("spot_break_close") or 0.0)
        _stop = float(getattr(candidate, "sl", 0)
                      or getattr(candidate, "stop_loss", 0)
                      or md.get("stop_loss") or md.get("spot_stop") or 0.0)
        _tg = [float(x) for x in (targets or []) if float(x) > _entry]
        if _entry <= 0 or not _tg:
            return {}
        _final = max(_tg)
        _step = (_final - _entry) / 3.0
        _tg = [_entry + _step, _entry + 2.0 * _step, _final]
        from database.bot_kv import get_json, set_json
        store = dict(get_json(SPOT_POSITIONS_KEY, {}) or {})
        import time as _t
        store[code] = {
            "code": code, "symbol": str(getattr(candidate, "symbol", "") or ""),
            "tf": str(getattr(candidate, "trigger_timeframe", "") or "").lower(),
            "entry": _entry, "stop": _stop, "targets": _tg[:3],
            "weights": list(SPOT_WEIGHTS),
            "hits": [], "opened": _t.time(), "confirm": int(confirm_mid or 0),
            "alert": int(md.get("spot_alert_mid") or 0),
            "pattern": str(md.get("pattern_type") or ""),
            "spot_pattern_id": str(md.get("spot_pattern_id") or ""),
            "spot_macro": bool(md.get("spot_macro")),
            "spot_lane": ("MACRO" if md.get("spot_macro")
                          or str(md.get("spot_lane") or "").upper() == "MACRO"
                          else "LIVE"),
            "spot_macro_window": int(md.get("spot_macro_window") or 0),
            "render_patterns": list(md.get("render_patterns") or []),
            "render_zones": list(md.get("render_zones") or []),
            "tool_entry_ts": str(md.get("tool_entry_ts") or
                                 getattr(candidate, "confirmed_at", "") or ""),
        }
        set_json(SPOT_POSITIONS_KEY, store)
        return store[code]
    except Exception:
        return {}


def spot_position_close(code: str, reason: str = "CLOSED") -> dict:
    """Close the chart-4 position and retire only its exact traded geometry."""
    try:
        from database.bot_kv import get_json as _g, set_json as _s
        import time as _t
        store = dict(_g(SPOT_POSITIONS_KEY, {}) or {})
        pos = dict(store.get(str(code or "")) or {})
        if not pos:
            return {}
        pos["closed"] = str(reason or "CLOSED").upper()
        pos["closed_at"] = _t.time()
        store[str(code)] = pos
        _s(SPOT_POSITIONS_KEY, store)
        fingerprint = str(pos.get("spot_pattern_id") or "")
        if fingerprint:
            key = f"{str(pos.get('symbol') or '').upper()}|{str(pos.get('tf') or '').upper()}"
            retired = dict(_g("spot_retired_patterns", {}) or {})
            state = dict(retired.get(key) or {})
            ids = list(state.get("fingerprints") or [])
            if fingerprint not in ids:
                ids.append(fingerprint)
            state.update({"fingerprints": ids[-256:], "ts": _t.time()})
            retired[key] = state
            _s("spot_retired_patterns", retired)
        return pos
    except Exception:
        return {}


def spot_hit_scan(pos: dict, price: float):
    """The next unhit rung of one open spot position, or None.

    Pure: `price` is the live/close price the caller already has in hand — the
    lane never spends an extra request of its own.
    """
    try:
        p = float(price or 0.0)
        entry = float(pos.get("entry") or 0.0)
        if p <= 0 or entry <= 0:
            return None
        hits = set(str(x) for x in (pos.get("hits") or []))
        for i, tgt in enumerate(list(pos.get("targets") or [])[:3], start=1):
            key = f"tp{i}"
            if key in hits:
                continue
            if p >= float(tgt):
                return {"kind": key, "level": float(tgt), "price": p,
                        "gain_pct": ((p - entry) / entry) * 100.0,
                        "index": i}
            return None              # rungs are hit in order
        return None
    except Exception:
        return None


def spot_position_commit(code: str, kind: str, mid: int = 0) -> dict:
    """Mark one rung hit (call ONLY after the message really posted)."""
    try:
        from database.bot_kv import get_json, set_json
        store = dict(get_json(SPOT_POSITIONS_KEY, {}) or {})
        pos = dict(store.get(str(code)) or {})
        if not pos:
            return {}
        hits = list(pos.get("hits") or [])
        if str(kind) not in hits:
            hits.append(str(kind))
        pos["hits"] = hits
        if mid:
            pos["last"] = int(mid)
        import time as _t
        pos["updated"] = _t.time()
        if len([h for h in hits if str(h).startswith("tp")]) >= len(list(pos.get("targets") or [])):
            pos["closed"] = "ALL_TARGETS"
        store[str(code)] = pos
        set_json(SPOT_POSITIONS_KEY, store)
        return pos
    except Exception:
        return {}


def spot_hit_candidate(pos: dict):
    """A CONFIRMED render-only candidate for one hit chart (same unique id)."""
    try:
        from analysis.models import SignalCandidate
        md = {"market": "SPOT", "engine": "SPOT", "log_scale": True,
              "spot_measured_box": True, "public_code": str(pos.get("code") or ""),
              "pattern_type": str(pos.get("pattern") or ""),
              "spot_macro": bool(pos.get("spot_macro")),
              "spot_lane": str(pos.get("spot_lane") or "LIVE").upper(),
              "spot_macro_window": int(pos.get("spot_macro_window") or 0),
              "render_patterns": list(pos.get("render_patterns") or []),
              "render_zones": list(pos.get("render_zones") or []),
              "tool_entry_ts": str(pos.get("tool_entry_ts") or "")}
        _entry = float(pos.get("entry") or 0.0)
        _tg = [float(x) for x in (pos.get("targets") or []) if float(x) > 0]
        _sl = float(pos.get("stop") or 0.0) or _entry * 0.9
        md["target_ladder"] = {
            "targets": _tg[:3],
            "weights": list(SPOT_WEIGHTS),
            "hit_index": len(list(pos.get("hits") or [])),
        }
        from datetime import datetime, timezone
        _now = datetime.now(timezone.utc).isoformat()
        _rr = lambda _t: (((_t - _entry) / (_entry - _sl)) if _entry > _sl > 0 else 0.0)
        return SignalCandidate(
            signal_id=str(pos.get("code") or "SPOT-HIT"), symbol=str(pos.get("symbol") or ""),
            style="SPOT", setup_name="SPOTBREAK", strategy_fa="اسپات",
            direction="LONG", setup_code=SPOT_SETUP_CODE,
            trigger_timeframe=str(pos.get("tf") or "4h"),
            score=10.0, status="CONFIRMED",
            entry_zone_bottom=_entry, entry_zone_top=_entry, planned_entry=_entry,
            sl=_sl, tp1=(_tg[0] if _tg else _entry * 1.05),
            tp2=(_tg[-1] if _tg else _entry * 1.15),
            rr_tp1=_rr(_tg[0] if _tg else _entry * 1.05),
            rr_tp2=_rr(_tg[-1] if _tg else _entry * 1.15),
            bias="LONG", evidence=[], confirmations=[], warnings=[],
            mandatory_gates=[], market="SPOT", metadata=md,
            created_at=_now, confirmed_at=_now)
    except Exception:
        return None
