"""Isolated Smart Money cohort → ALBROX analysis adapter.

This module never calls VIVA's bundle scanner, candidate store, or Telegram
publisher. It fetches Ourbit futures OHLCV first and uses Hyperliquid's public
candleSnapshot only when Ourbit cannot provide the tape. It invokes only the
ALBROX detector under a task-local timeframe licence and returns a detached
VIVA candidate plus a midpoint-based three-target plan.
"""
from __future__ import annotations

import copy
import logging
import math
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from smart_money.aggregate import OpenCohort

logger = logging.getLogger(__name__)

SMART_MONEY_TIMEFRAMES = ("1h", "4h", "1d")
FRAME_LIMITS = {"1h": 360, "4h": 360, "1d": 400}
STYLE_PROFILES = {
    "1h": ("1d", "4h", "1h"),
    "4h": ("1d", "4h", "4h"),
    # Daily trigger is admitted only by setup_timeframes' ContextVar scope.
    "1d": ("1d", "4h", "1d"),
}


@dataclass(frozen=True)
class AggregateCandidate:
    candidate: object
    bundle: object
    trigger_timeframe: str
    pattern_name: str
    stop_price: float
    targets: tuple[float, float, float]
    ladder: dict
    score_key: tuple


_HL_CANDLE_LOCK = threading.RLock()
_HL_CANDLE_CACHE: dict[tuple[str, str], tuple[float, object]] = {}
_HL_CLIENT = None


def _ourbit_symbol(coin: str, catalogue: Mapping[str, object] | set[str] | None = None) -> str | None:
    """Normalize Hyperliquid coin name to an actually listed Ourbit USDT ticker."""
    try:
        if catalogue is None:
            # ``get_contract_symbols`` returns raw ``BTC_USDT`` symbols matching
            # ``ourbit_symbol_for_hl_coin`` (whereas ``get_contract_details`` is
            # keyed by underscore-stripped ``BTCUSDT``).
            from data.ourbit import get_contract_symbols
            catalogue = get_contract_symbols()
        from smart_money.symbols import ourbit_symbol_for_hl_coin
        raw = ourbit_symbol_for_hl_coin(str(coin or ""), catalogue or {})
        if not raw:
            return None
        # get_ourbit_klines accepts ``BTCUSDT`` and maps it to ``BTC_USDT``.
        return str(raw).replace("_", "").upper()
    except Exception:
        return None


def fetch_ourbit_bundle(asset: str, *, catalogue=None,
                        candle_fetcher: Callable | None = None):
    """Build the smallest direct-Ourbit MarketBundle for 1h/4h/1d analysis.

    No Bybit fallback is permitted in this adapter: an absent Ourbit instrument
    or failed direct feed produces no candidate rather than silently changing
    the execution-market source.
    """
    from data.fetcher import MarketBundle
    from data.ourbit import get_ourbit_klines

    symbol = _ourbit_symbol(asset, catalogue)
    if not symbol:
        return None
    fetch = candle_fetcher or get_ourbit_klines
    frames = {}
    for timeframe in SMART_MONEY_TIMEFRAMES:
        try:
            frame = fetch(symbol, timeframe, limit=FRAME_LIMITS[timeframe],
                          closed_only=True, use_cache=True)
        except TypeError:
            # Small injected test fetchers may omit cache keywords; production
            # always uses the explicit Ourbit callable above.
            frame = fetch(symbol, timeframe, limit=FRAME_LIMITS[timeframe],
                          closed_only=True)
        if (frame is None or getattr(frame, "empty", True)
                or len(frame) < 60):
            # Newly listed instruments may have enough 1h/4h bars before 60 daily
            # candles exist; keep whichever timeframes meet the minimum depth.
            continue
        frames[timeframe] = frame.copy(deep=True)
    if not frames:
        return None
    ticker = {"source": "OURBIT"}
    for tf in SMART_MONEY_TIMEFRAMES:
        if tf in frames:
            try:
                ticker["last_price"] = float(frames[tf]["close"].iloc[-1])
                break
            except Exception:
                continue
    bundle = MarketBundle(symbol=symbol, frames=frames, ticker=ticker)
    return bundle


@contextmanager
def _smart_money_profile(timeframe: str):
    """Thread-local profile override for one detector call, always restored."""
    from analysis.setups_v7 import PROFILE_OVERRIDE
    key = "SWING"
    existed = key in PROFILE_OVERRIDE
    previous = PROFILE_OVERRIDE.get(key)
    PROFILE_OVERRIDE[key] = STYLE_PROFILES[timeframe]
    try:
        yield
    finally:
        if existed:
            PROFILE_OVERRIDE[key] = previous
        else:
            PROFILE_OVERRIDE.pop(key, None)


def fetch_hyperliquid_bundle(asset: str, *, client=None,
                              now_ms: int | None = None):
    """Fetch 1h/4h/1d closed candles from Hyperliquid's public candleSnapshot.

    Only the recent 5,000 candles per interval are available from the official
    public info API. A process cache holds immutable closed tapes until the next
    interval close; the forming candle is never passed into ALBROX or charts.
    """
    global _HL_CLIENT
    from data.fetcher import MarketBundle
    from smart_money.hyperliquid import HyperliquidPublicClient

    coin = str(asset or "").strip()
    if not coin:
        return None
    now = int(now_ms or int(time.time() * 1000))
    if client is None:
        with _HL_CANDLE_LOCK:
            if _HL_CLIENT is None:
                _HL_CLIENT = HyperliquidPublicClient(max_retries=1)
            client = _HL_CLIENT
    frames = {}
    for timeframe in SMART_MONEY_TIMEFRAMES:
        cache_key = (coin, timeframe)
        with _HL_CANDLE_LOCK:
            cached = _HL_CANDLE_CACHE.get(cache_key)
            if cached and cached[0] > time.monotonic():
                try:
                    frames[timeframe] = cached[1].copy(deep=True)
                    continue
                except Exception:
                    _HL_CANDLE_CACHE.pop(cache_key, None)
        duration_ms = _TF_MS_LOCAL[timeframe]
        limit = FRAME_LIMITS[timeframe]
        request = {"type": "candleSnapshot", "req": {
            "coin": coin, "interval": timeframe,
            "startTime": max(0, now - (limit + 2) * duration_ms),
            "endTime": now,
        }}
        try:
            try:
                rows = client.info(
                    request, weight=20 + int(math.ceil(limit / 60.0)))
            except TypeError:
                rows = client.info(request)
        except Exception:
            continue
        if not isinstance(rows, (list, tuple)) or not rows:
            continue
        parsed = []
        try:
            import pandas as pd
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                opened = int(row.get("t") or 0)
                closed = int(row.get("T") or (opened + duration_ms))
                if opened <= 0 or closed > now:
                    continue
                parsed.append({
                    "timestamp": pd.to_datetime(opened, unit="ms", utc=True),
                    "open": float(row.get("o")), "high": float(row.get("h")),
                    "low": float(row.get("l")), "close": float(row.get("c")),
                    "volume": float(row.get("v") or 0),
                    "turnover": float(row.get("v") or 0)
                                * float(row.get("c") or 0),
                })
            frame = (pd.DataFrame(parsed).dropna(
                subset=["open", "high", "low", "close"])
                     .drop_duplicates("timestamp").sort_values("timestamp")
                     .tail(limit).reset_index(drop=True))
        except Exception:
            return None
        if len(frame) < 60:
            continue
        frames[timeframe] = frame
        interval_ms = duration_ms
        remaining_seconds = (interval_ms - now % interval_ms) / 1000.0
        ttl_seconds = max(0.05, min(
            remaining_seconds, interval_ms / 1000.0))
        with _HL_CANDLE_LOCK:
            _HL_CANDLE_CACHE[cache_key] = (
                time.monotonic() + ttl_seconds, frame.copy(deep=True))
            if len(_HL_CANDLE_CACHE) > 256:
                oldest = sorted(_HL_CANDLE_CACHE,
                                key=lambda key: _HL_CANDLE_CACHE[key][0])
                for key in oldest[:len(_HL_CANDLE_CACHE) - 256]:
                    _HL_CANDLE_CACHE.pop(key, None)
    if not frames:
        return None
    ticker = {"source": "HYPERLIQUID"}
    for tf in SMART_MONEY_TIMEFRAMES:
        if tf in frames:
            try:
                ticker["last_price"] = float(frames[tf]["close"].iloc[-1])
                break
            except Exception:
                continue
    symbol = "".join(ch for ch in coin.upper() if ch.isalnum())
    if not symbol.endswith("USDT"):
        symbol += "USDT"
    return MarketBundle(symbol=symbol, frames=frames, ticker=ticker)


def fetch_smart_money_bundle(asset: str, *, ourbit_loader: Callable | None = None,
                             hyperliquid_loader: Callable | None = None,
                             **kwargs):
    """Prefer the execution venue Ourbit; fall back only to Hyperliquid OHLCV."""
    ourbit_loader = ourbit_loader or fetch_ourbit_bundle
    hyperliquid_loader = hyperliquid_loader or fetch_hyperliquid_bundle
    try:
        try:
            bundle = ourbit_loader(asset, **kwargs)
        except TypeError:
            bundle = ourbit_loader(asset)
    except Exception:
        bundle = None
    if bundle is not None:
        return bundle
    try:
        return hyperliquid_loader(asset)
    except Exception:
        return None


_TF_MS_LOCAL = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
_PATTERN_META_KEYS = (
    "owned_pattern", "render_patterns", "render_patterns_trade",
    "pattern_law_all", "pattern_geo", "tlbreak_display_pattern",
    "pivot_pattern", "selected_pattern_slug", "law_slug", "tl_pattern",
    "pattern_name", "albrox_pattern", "pattern",
    "principal_geometry_locked", "selected_pattern_pid", "pattern_pid",
    "chart_pattern_source", "render_geometry_source",
)


def _json_safe(value: Any) -> Any:
    """Recursively coerce numpy/pandas scalars into plain JSON primitives."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _json_safe(item())
        except Exception:
            pass
    return str(value)


def _has_paintable_pattern(metadata: Mapping[str, Any] | None) -> bool:
    """Return True when metadata already holds line geometry for generate_chart."""
    if not isinstance(metadata, Mapping):
        return False
    owned = metadata.get("owned_pattern")
    if isinstance(owned, Mapping) and (owned.get("lines") or owned.get("hi") is not None):
        return True
    for key in ("render_patterns", "render_patterns_trade"):
        items = metadata.get(key)
        if isinstance(items, (list, tuple)) and any(
            isinstance(p, Mapping) and bool(p.get("lines")) for p in items
        ):
            return True
    pgeo = metadata.get("pattern_geo")
    if isinstance(pgeo, Mapping) and (pgeo.get("upper") or pgeo.get("lower")):
        return True
    if isinstance(metadata.get("tlbreak_display_pattern"), Mapping):
        return True
    return False


def _pick_pattern_from_list(patterns: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the strongest paintable pattern or single trendline."""
    if not patterns:
        return None
    from analysis.principal_geometry import pattern_strength, select_principal_pattern

    def _with_lines(items):
        return [p for p in items if isinstance(p, dict) and bool(p.get("lines"))]

    try:
        from analysis.pattern_law import gate_patterns
        gated = _with_lines(gate_patterns(list(patterns), tag="sm-agg"))
    except Exception:
        gated = []
    if gated:
        sel = select_principal_pattern({"render_patterns": gated}, gated)
        if isinstance(sel, dict) and sel.get("lines"):
            return sel
        non_child = [p for p in gated if not p.get("child")] or gated
        return max(non_child, key=pattern_strength)

    def _rank(p: dict[str, Any]) -> tuple:
        return (
            not bool(p.get("child")),
            p.get("near_break") is not False,
            str(p.get("break_state") or "").upper() != "STALE",
            pattern_strength(p),
        )

    valid = [p for p in _with_lines(patterns) if p.get("law_valid") is not False]
    if valid:
        return max(valid, key=_rank)

    any_lines = _with_lines(patterns)
    if any_lines:
        return max(any_lines, key=_rank)
    return None


def _detect_frame_pattern(frame, direction: str, *, timeframe: str,
                          candidate=None) -> dict[str, Any] | None:
    """Run VIVA's canonical pattern/single-trendline detector on a closed frame."""
    from analysis.render_kit import _chart_will_be_log, detect_patterns

    try:
        from analysis.candle_counts import render_count
        window = int(render_count(str(timeframe or "").lower(), 300))
    except Exception:
        window = 300
    tail = frame.tail(max(30, window))
    try:
        log_axis = bool(_chart_will_be_log(candidate, tail)) if candidate is not None else False
    except Exception:
        log_axis = False
    for sub in ((tail, tail.tail(120)) if len(tail) > 130 else (tail,)):
        try:
            pats = detect_patterns(sub, str(direction or "").upper(),
                                   log_axis=log_axis, include_past_market=True)
        except Exception:
            continue
        chosen = _pick_pattern_from_list(list(pats or ()))
        if chosen is not None:
            return chosen
    return None


def attach_chart_geometry(candidate, frame, *, timeframe: str = "",
                          replace_structural_label: bool = False) -> str:
    """Attach canonical pattern or single-trendline geometry to ``candidate``.

    ``bot.messages_v7.generate_chart`` intentionally refuses to refit patterns
    at paint time (``allow_refit=False``), so without locked geometry in
    ``metadata`` no trendlines or classic patterns are rendered. Returns the
    locked canonical pattern slug (e.g. ``CHANNEL_DESCENDING``, ``TRENDLINE``)
    or ``""`` when none was detected.
    """
    if candidate is None or frame is None or len(frame) < 30:
        return ""
    cols = set(getattr(frame, "columns", ()))
    if not {"open", "high", "low", "close", "timestamp"}.issubset(cols):
        return ""
    metadata = getattr(candidate, "metadata", None)
    if not isinstance(metadata, dict):
        metadata = {}
        candidate.metadata = metadata
    if _has_paintable_pattern(metadata):
        return str(metadata.get("selected_pattern_slug")
                   or metadata.get("pattern_type") or "").upper()
    tf = str(timeframe or getattr(candidate, "trigger_timeframe", "") or "").lower()
    direction = str(getattr(candidate, "direction", "") or "").upper()
    try:
        chosen = _detect_frame_pattern(frame, direction, timeframe=tf, candidate=candidate)
        if chosen is None:
            return ""
        from analysis.principal_geometry import lock_principal_geometry
        if not metadata.get("tool_anchor_ts"):
            metadata["tool_anchor_ts"] = str(
                frame["timestamp"].iloc[max(0, len(frame) - 55)])
        locked = lock_principal_geometry(
            metadata, preferred=chosen, owner="SMART_MONEY_RENDER_KIT")
        if not isinstance(locked, dict):
            return ""
        for key in ("owned_pattern", "render_patterns", "pattern_law_all",
                    "render_patterns_trade"):
            if key in metadata:
                metadata[key] = _json_safe(metadata[key])
        slug = str(locked.get("law_slug") or locked.get("type") or "").upper()
        if slug:
            metadata["chart_pattern_source"] = "RENDER_KIT"
            if replace_structural_label:
                metadata["pattern_type"] = slug
                metadata["selected_pattern_slug"] = slug
        return slug
    except Exception:
        logger.debug("smart_money_attach_geometry_failed tf=%s", tf, exc_info=True)
        return ""


def _candidate_pattern(candidate) -> str:
    metadata = getattr(candidate, "metadata", None) or {}
    for key in ("selected_pattern_slug", "pattern_type", "pattern_name",
                "albrox_pattern", "pattern"):
        value = metadata.get(key) if isinstance(metadata, Mapping) else None
        if value:
            return str(value).replace("_", " ").strip()
    return str(getattr(candidate, "setup_name", "ALBROX") or "ALBROX")


def _score_candidate(candidate, timeframe: str, planned_entry: float,
                     stop: float) -> tuple:
    metadata = getattr(candidate, "metadata", None) or {}
    gates = getattr(candidate, "mandatory_gates", {}) or {}
    gate_count = sum(bool(value) for value in gates.values())
    geometry = 0.0
    if isinstance(metadata, Mapping):
        for key in ("geometry_quality", "pattern_quality", "viva_final_score",
                    "selected_pattern_quality"):
            try:
                geometry = max(geometry, float(metadata.get(key) or 0.0))
            except (TypeError, ValueError):
                continue
    risk_pct = abs(planned_entry - stop) / planned_entry if planned_entry > 0 else 1.0
    tf_preference = {"1h": 1, "4h": 2, "1d": 3}.get(timeframe, 0)
    return (int(getattr(candidate, "score", 0) or 0), gate_count,
            geometry, -risk_pct, tf_preference)


def adapt_candidate(candidate, cohort: OpenCohort, *, bundle=None,
                    trailing_stop_enabled: bool = False) -> AggregateCandidate | None:
    """Replace detector entry scalars with aggregate midpoint, retain geometry."""
    if candidate is None:
        return None
    direction = str(getattr(candidate, "direction", "") or "").upper()
    timeframe = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
    if direction != cohort.direction or timeframe not in SMART_MONEY_TIMEFRAMES:
        return None
    if str(getattr(candidate, "setup_code", "") or "").upper() != "ALBROX":
        return None
    entry = float(cohort.planned_entry)
    stop = float(getattr(candidate, "sl", 0) or 0)
    side_ok = stop < entry if direction == "LONG" else 0 < entry < stop
    if entry <= 0 or stop <= 0 or not side_ok:
        return None

    # A detector stop may be structurally valid for its own POI but too wide
    # after the user-mandated aggregate midpoint rebasing. Do not stretch a
    # timeframe target past its VIVA horizon merely to make the math fit.
    from analysis.trade_management import build_ladder, trade_geometry_horizon
    horizon = trade_geometry_horizon(entry, stop, timeframe)
    if not bool(horizon.get("allowed")):
        return None
    market = getattr(candidate, "market", {}) or {}
    try:
        ladder = build_ladder(
            entry, stop, direction, market,
            final_target=float(getattr(candidate, "tp2", 0) or 0),
            structural_tp1=float(getattr(candidate, "tp1", 0) or 0),
            trigger_tf=timeframe)
    except Exception:
        return None
    targets = tuple(float(value) for value in ladder.get("targets") or ())
    if len(targets) != 3:
        return None
    if direction == "LONG":
        side_targets = all(entry < targets[i] < targets[i + 1]
                           for i in range(len(targets) - 1)) and targets[-1] > entry
    else:
        side_targets = all(entry > targets[i] > targets[i + 1]
                           for i in range(len(targets) - 1)) and targets[-1] < entry
    if not side_targets:
        return None
    if not trailing_stop_enabled:
        # Owner rule: keep initial structural stop fixed; no trailing stop.
        ladder = copy.deepcopy(ladder)
        ladder["current_sl"] = stop
        ladder["original_sl"] = stop
        ladder["trail_stops"] = [stop for _ in (ladder.get("trail_stops") or targets)]

    # Only mutate a detached candidate; the Smart Money call site must not
    # change a VIVA discovery candidate or its renderer cache state.
    try:
        candidate = copy.deepcopy(candidate)
    except Exception:
        return None
    candidate.entry_zone_bottom = float(cohort.entry_low)
    candidate.entry_zone_top = float(cohort.entry_high)
    candidate.planned_entry = entry
    candidate.sl = stop
    candidate.tp1 = targets[0]
    candidate.tp2 = targets[-1]
    risk = abs(entry - stop)
    candidate.rr_tp1 = abs(targets[0] - entry) / risk
    candidate.rr_tp2 = abs(targets[-1] - entry) / risk
    candidate.status = "CONFIRMED"
    metadata = getattr(candidate, "metadata", None)
    if not isinstance(metadata, dict):
        metadata = {}
    metadata.update({
        "smart_money_aggregate": True,
        "smart_money_aggregate_schema": "SM_ALBROX_AGGREGATE_V1",
        "smart_money_ohlcv_source": str(
            ((getattr(bundle, "ticker", {}) or {}).get("source") or "OURBIT")).upper(),
        "aggregate_entry_low": float(cohort.entry_low),
        "aggregate_entry_high": float(cohort.entry_high),
        "aggregate_planned_entry": entry,
        "aggregate_first_entry_anchor": float(cohort.first_entry_anchor),
        "aggregate_wallet_count": int(cohort.wallet_count),
        "aggregate_wallets": list(cohort.wallets),
        "aggregate_position_ids": list(cohort.position_ids),
        "aggregate_total_notional_usd": float(cohort.total_notional_usd),
        "aggregate_tier_counts": cohort.tier_counts_dict(),
        "aggregate_trailing_stop_enabled": bool(trailing_stop_enabled),
        "aggregate_entry_band_policy": "INITIAL_COHORT_SNAPSHOT_IMMUTABLE",
        "trigger_timeframe": timeframe,
        "target_ladder": copy.deepcopy(ladder),
        "initial_sl": stop,
        "original_sl": stop,
        "aggregate_horizon_check": dict(horizon),
    })
    candidate.metadata = metadata
    return AggregateCandidate(
        candidate=candidate, bundle=bundle, trigger_timeframe=timeframe,
        pattern_name=_candidate_pattern(candidate), stop_price=stop,
        targets=(targets[0], targets[1], targets[2]),
        ladder=copy.deepcopy(ladder),
        score_key=_score_candidate(candidate, timeframe, entry, stop))


def _atr_and_swing(frame, *, direction: str, lookback: int = 20
                   ) -> tuple[float, float]:
    """Return ``(atr, recent_swing_stop_anchor)`` from closed OHLCV bars."""
    tail = frame.tail(max(20, int(lookback) + 2))
    highs = tail["high"].astype(float).tolist()
    lows = tail["low"].astype(float).tolist()
    closes = tail["close"].astype(float).tolist()
    trs: list[float] = []
    for idx in range(1, len(closes)):
        hi, lo, prev_c = highs[idx], lows[idx], closes[idx - 1]
        if math.isfinite(hi) and math.isfinite(lo) and math.isfinite(prev_c):
            trs.append(max(hi - lo, abs(hi - prev_c), abs(lo - prev_c)))
    recent_trs = trs[-14:] or trs
    atr = (sum(recent_trs) / len(recent_trs)) if recent_trs else 0.0
    window_hi = highs[-lookback:]
    window_lo = lows[-lookback:]
    if str(direction).upper() == "LONG":
        anchor = min(v for v in window_lo if math.isfinite(v))
    else:
        anchor = max(v for v in window_hi if math.isfinite(v))
    return max(0.0, float(atr)), float(anchor)


def _build_structural_candidate(
    cohort: OpenCohort, bundle, *, trailing_stop_enabled: bool = False,
) -> AggregateCandidate | None:
    """Build a wallet-confirmed structural plan (SL + 3 TPs) without ALBROX veto.

    Owner rule: >=3 same-direction qualified wallets confirm the signal and MUST
    emit a chart. ALBROX/own engines are used for analysis and SL/TP levels —
    when ALBROX does not detect a named pattern on 1h/4h/1d, compute a clean
    swing+ATR initial stop bounded by VIVA's timeframe target horizon so the
    canonical 3-target ladder (60/20/20) and VIVA chart still render.
    """
    from analysis.models import SignalCandidate
    from analysis.trade_management import MIN_FINAL_REWARD_R, target_distance_cap_pct

    entry = float(cohort.planned_entry)
    entry_low = float(cohort.entry_low)
    entry_high = float(cohort.entry_high)
    direction = str(cohort.direction or "").upper()
    if entry <= 0 or direction not in {"LONG", "SHORT"}:
        return None
    symbol = str(getattr(bundle, "symbol", "") or f"{cohort.asset.upper()}USDT")
    reward_floor = max(2.55, float(MIN_FINAL_REWARD_R) + 0.05)

    tf_order = ("4h", "1h", "1d")
    available: list[tuple[str, float, float, float, float]] = []
    for tf in tf_order:
        frame = bundle.get(tf) if hasattr(bundle, "get") else None
        if frame is None or len(frame) < 20:
            continue
        try:
            atr, swing = _atr_and_swing(frame, direction=direction, lookback=20)
        except Exception:
            continue
        if direction == "LONG":
            raw_stop = min(swing, entry_low) - 0.5 * atr
            raw_risk = max(0.0, entry - raw_stop)
        else:
            raw_stop = max(swing, entry_high) + 0.5 * atr
            raw_risk = max(0.0, raw_stop - entry)
        cap_pct = target_distance_cap_pct(tf)
        max_risk = entry * (cap_pct / 100.0) / reward_floor
        min_risk = max(entry * 0.005, 0.8 * atr)
        if min_risk > max_risk:
            min_risk = max_risk * 0.5
        available.append((tf, atr, raw_risk, min_risk, max_risk))
    if not available:
        return None

    # Pass 1: collect timeframes where the natural swing stop already fits horizon.
    fitting = [
        (tf, raw_risk)
        for tf, _atr, raw_risk, min_risk, max_risk in available
        if min_risk <= raw_risk <= max_risk
    ]
    # Pass 2: fall back to the timeframe whose max_risk is closest to the swing.
    if not fitting:
        by_tf = {item[0]: item for item in available}
        ordered_fallback = [by_tf[t] for t in ("4h", "1d", "1h") if t in by_tf]
        best = min(
            ordered_fallback,
            key=lambda it: (abs(it[2] - min(it[4], max(it[3], it[2]))),
                            0 if it[0] == "4h" else (1 if it[0] == "1d" else 2)))
        tf_fb, _atr, raw_risk, min_risk, max_risk = best
        fitting = [(tf_fb, min(max_risk, max(min_risk, raw_risk or max_risk * 0.6)))]

    def _make_adapted(tf_name: str, risk_val: float) -> AggregateCandidate | None:
        if risk_val <= 0:
            return None
        stop_val = entry - risk_val if direction == "LONG" else entry + risk_val
        if stop_val <= 0:
            return None
        tp1_val = entry + risk_val if direction == "LONG" else entry - risk_val
        tp2_val = (entry + risk_val * float(MIN_FINAL_REWARD_R)
                   if direction == "LONG"
                   else entry - risk_val * float(MIN_FINAL_REWARD_R))
        cand = SignalCandidate(
            signal_id=f"smagg-{cohort.signature[:12]}-{tf_name}",
            symbol=symbol, style="SWING",
            setup_code="ALBROX", setup_name="Smart Money Cohort",
            strategy_fa="هم‌جهتی والت‌های هوشمند",
            direction=direction, score=70, status="CONFIRMED",
            entry_zone_bottom=entry_low, entry_zone_top=entry_high,
            planned_entry=entry, sl=stop_val, tp1=tp1_val, tp2=tp2_val,
            rr_tp1=1.0, rr_tp2=float(MIN_FINAL_REWARD_R),
            bias="BULLISH" if direction == "LONG" else "BEARISH",
            trigger_timeframe=tf_name,
            mandatory_gates={"wallet_cohort": True, "structure": True},
            market={},
            metadata={
                "pattern_type": "SMART_MONEY_STRUCTURAL",
                "albrox_pattern_detected": False,
                "analysis_mode": "STRUCTURAL_SWING_ATR",
            },
        )
        return adapt_candidate(
            cand, cohort, bundle=bundle,
            trailing_stop_enabled=trailing_stop_enabled)

    # Prefer the first fitting timeframe that also yields a paintable pattern
    # or single trendline; stop as soon as one is found to keep CPU minimal.
    first_adapted: AggregateCandidate | None = None
    adapted: AggregateCandidate | None = None
    for tf_name, risk_val in fitting:
        built = _make_adapted(tf_name, risk_val)
        if built is None:
            continue
        if first_adapted is None:
            first_adapted = built
        frame = bundle.get(tf_name) if hasattr(bundle, "get") else None
        slug = attach_chart_geometry(
            built.candidate, frame, timeframe=tf_name,
            replace_structural_label=True)
        if slug:
            adapted = AggregateCandidate(
                candidate=built.candidate, bundle=built.bundle,
                trigger_timeframe=built.trigger_timeframe,
                pattern_name=_candidate_pattern(built.candidate),
                stop_price=built.stop_price, targets=built.targets,
                ladder=built.ladder, score_key=built.score_key)
            break
    if adapted is None:
        adapted = first_adapted
    if adapted is None:
        return None
    adapted.candidate.metadata["aggregate_selected_trigger_tf"] = adapted.trigger_timeframe
    adapted.candidate.metadata["aggregate_selection_policy"] = (
        "WALLET_CONFIRMED_STRUCTURAL_FALLBACK")
    adapted.candidate.metadata["albrox_pattern_detected"] = False
    return adapted


def build_best_candidate(cohort: OpenCohort, *, bundle=None,
                         bundle_loader: Callable = fetch_smart_money_bundle,
                         detector: Callable | None = None,
                         trailing_stop_enabled: bool = False,
                         require_albrox_pattern: bool = False) -> AggregateCandidate | None:
    """Analyze a wallet-confirmed cohort on 1h/4h/1d via ALBROX (no veto by default).

    Runs ALBROX on 1h/4h/1d and picks the strongest matching geometry when found.
    When ``require_albrox_pattern`` is False (default) and ALBROX emits no named
    pattern, falls back to ``_build_structural_candidate`` so 3+ same-direction
    qualified wallets always produce SL + 3 TPs and a chart.
    """
    if bundle is None:
        try:
            bundle = bundle_loader(cohort.asset)
        except Exception:
            return None
    if bundle is None:
        return None
    if detector is None:
        from analysis.setups_experimental import detect_albrox
        detector = detect_albrox
    try:
        from analysis.setup_timeframes import smart_money_albrox_analysis_context
    except Exception:
        smart_money_albrox_analysis_context = None

    candidates: list[AggregateCandidate] = []
    if smart_money_albrox_analysis_context is not None:
        for timeframe in SMART_MONEY_TIMEFRAMES:
            frame = bundle.get(timeframe) if hasattr(bundle, "get") else None
            if frame is None or len(frame) < 60:
                continue
            try:
                with smart_money_albrox_analysis_context():
                    with _smart_money_profile(timeframe):
                        candidate = detector(bundle, "SWING")
                if candidate is None:
                    continue
                adapted = adapt_candidate(
                    candidate, cohort, bundle=bundle,
                    trailing_stop_enabled=trailing_stop_enabled)
                if adapted is not None:
                    adapted.candidate.metadata["aggregate_selected_trigger_tf"] = timeframe
                    adapted.candidate.metadata["albrox_pattern_detected"] = True
                    candidates.append(adapted)
            except Exception:
                continue
    if not candidates:
        if require_albrox_pattern:
            return None
        return _build_structural_candidate(
            cohort, bundle, trailing_stop_enabled=trailing_stop_enabled)
    candidates.sort(key=lambda item: (item.score_key, item.trigger_timeframe,
                                      item.pattern_name), reverse=True)
    selected = candidates[0]
    selected.candidate.metadata["aggregate_timeframe_candidates"] = [
        {"timeframe": item.trigger_timeframe,
         "pattern": item.pattern_name,
         "score": int(getattr(item.candidate, "score", 0) or 0),
         "entry": float(cohort.planned_entry),
         "stop": item.stop_price,
         "targets": list(item.targets)}
        for item in candidates]
    selected.candidate.metadata["aggregate_selection_policy"] = (
        "VIVA_SCORE_THEN_GATES_THEN_GEOMETRY_THEN_RISK_THEN_TF")
    sel_frame = (bundle.get(selected.trigger_timeframe)
                 if hasattr(bundle, "get") else None)
    attach_chart_geometry(
        selected.candidate, sel_frame, timeframe=selected.trigger_timeframe,
        replace_structural_label=False)
    return selected


def render_viva_chart(aggregate: AggregateCandidate) -> bytes | None:
    """Use the canonical VIVA renderer with the chosen timeframe's closed tape."""
    frame = (aggregate.bundle.get(aggregate.trigger_timeframe)
             if aggregate.bundle is not None else None)
    if frame is None:
        return None
    try:
        from bot.messages_v7 import generate_chart
        frame_copy = frame.copy(deep=True)
        cand_copy = copy.deepcopy(aggregate.candidate)
        md = getattr(cand_copy, "metadata", None)
        if not isinstance(md, dict):
            md = {}
            cand_copy.metadata = md
        if (not _has_paintable_pattern(md)
                and not md.get("principal_geometry_locked")
                and not md.get("smart_money_skip_pattern_attach")):
            attach_chart_geometry(
                cand_copy, frame_copy, timeframe=aggregate.trigger_timeframe,
                replace_structural_label=False)
        chart = generate_chart(frame_copy, cand_copy,
                               confirmed=True, immutable_frame=True)
        if not chart and _has_paintable_pattern(md):
            # If VIVA-HONESTY-VETO dropped a clipped/off-canvas sloped pattern,
            # retry once without pattern citations so the chart is never lost.
            plain_cand = copy.deepcopy(aggregate.candidate)
            plain_md = getattr(plain_cand, "metadata", None)
            if not isinstance(plain_md, dict):
                plain_md = {}
                plain_cand.metadata = plain_md
            for key in _PATTERN_META_KEYS:
                plain_md.pop(key, None)
            plain_md["pattern_type"] = "SMART_MONEY_STRUCTURAL"
            chart = generate_chart(frame.copy(deep=True), plain_cand,
                                   confirmed=True, immutable_frame=True)
        return bytes(chart) if chart else None
    except Exception:
        logger.exception("smart_money_chart_render_failed symbol=%s tf=%s",
                         getattr(aggregate.candidate, "symbol", ""),
                         aggregate.trigger_timeframe)
        return None
