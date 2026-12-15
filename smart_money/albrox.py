"""Isolated Smart Money cohort → ALBROX analysis adapter.

This module never calls VIVA's bundle scanner, candidate store, or Telegram
publisher. It fetches Ourbit futures OHLCV first and uses Hyperliquid's public
candleSnapshot only when Ourbit cannot provide the tape. It invokes only the
ALBROX detector under a task-local timeframe licence and returns a detached
VIVA candidate plus a midpoint-based three-target plan.
"""
from __future__ import annotations

import copy
import math
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Mapping

from smart_money.aggregate import OpenCohort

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


def build_best_candidate(cohort: OpenCohort, *, bundle=None,
                         bundle_loader: Callable = fetch_smart_money_bundle,
                         detector: Callable | None = None,
                         trailing_stop_enabled: bool = False) -> AggregateCandidate | None:
    """Run only ALBROX on 1h/4h/1d and choose the strongest valid geometry."""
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
        return None

    candidates: list[AggregateCandidate] = []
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
                # The detector is asked once for each isolated trigger profile;
                # discard any stale profile assumption carried into metadata.
                adapted.candidate.metadata["aggregate_selected_trigger_tf"] = timeframe
                candidates.append(adapted)
        except Exception:
            continue
    if not candidates:
        return None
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
    return selected


def render_viva_chart(aggregate: AggregateCandidate) -> bytes | None:
    """Use the canonical VIVA renderer with the chosen timeframe's closed tape."""
    frame = (aggregate.bundle.get(aggregate.trigger_timeframe)
             if aggregate.bundle is not None else None)
    if frame is None:
        return None
    try:
        from bot.messages_v7 import generate_chart
        chart = generate_chart(frame.copy(deep=True),
                               copy.deepcopy(aggregate.candidate),
                               confirmed=True, immutable_frame=True)
        return bytes(chart) if chart else None
    except Exception:
        return None
