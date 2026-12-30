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

from smart_money.aggregate import (
    OpenCohort,
    cohort_tier_label,
    compute_smart_money_mm,
)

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
_FRESH_TICKER_LOCK = threading.Lock()
_FRESH_TICKER_CACHE: tuple[float, dict[str, float]] = (0.0, {})
_FRESH_TICKER_TTL_SECONDS = 8.0


def refresh_ourbit_live_price(asset: str, *, ref_price: float = 0.0) -> float:
    """Return a near-real-time Ourbit contract last_price (8s shared micro-cache).

    Used only when actually creating or dispatching an aggregate signal (~24/day)
    so Entry 1 matches the live chart price instead of a 60s cached ticker.
    """
    global _FRESH_TICKER_CACHE
    try:
        symbol = _ourbit_symbol(asset)
        if not symbol:
            return 0.0
        now_m = time.monotonic()
        with _FRESH_TICKER_LOCK:
            exp, prices = _FRESH_TICKER_CACHE
            if exp <= now_m or not prices:
                from data.ourbit import get_ourbit_tickers
                fresh_map: dict[str, float] = {}
                for row in get_ourbit_tickers(use_cache=False) or ():
                    sym = str(row.get("symbol") or "").upper()
                    try:
                        lp = float(row.get("last_price") or 0.0)
                    except Exception:
                        lp = 0.0
                    if sym and lp > 0:
                        fresh_map[sym] = lp
                if fresh_map:
                    _FRESH_TICKER_CACHE = (now_m + _FRESH_TICKER_TTL_SECONDS, fresh_map)
                    prices = fresh_map
        val = float(prices.get(symbol) or 0.0)
        if val <= 0:
            return 0.0
        if ref_price > 0 and abs(val - float(ref_price)) / float(ref_price) > 0.25:
            return 0.0
        return val
    except Exception:
        return 0.0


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
    if candle_fetcher is None and ticker.get("last_price"):
        try:
            from data.ourbit import get_ourbit_tickers
            ref_close = float(ticker["last_price"])
            for row in get_ourbit_tickers(use_cache=True) or ():
                if str(row.get("symbol") or "").upper() == symbol:
                    lp = float(row.get("last_price") or 0)
                    if lp > 0 and ref_close > 0 and abs(lp - ref_close) / ref_close <= 0.25:
                        ticker["live_price"] = lp
                        ticker["live_price_source"] = "OURBIT_TICKER"
                    break
        except Exception:
            pass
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


_TF_MS_LOCAL = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000,
    "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
    "2h": 7_200_000, "4h": 14_400_000, "8h": 28_800_000,
    "12h": 43_200_000, "1d": 86_400_000, "3d": 259_200_000,
    "1w": 604_800_000,
}
_HTF_MAP = {"1h": "4h", "4h": "1d", "1d": None}
_INVALID_PATTERN_SLUGS = frozenset({"", "NONE", "NULL", "UNKNOWN", "N/A"})
_BULLISH_PATTERN_TOKENS = (
    "FLAG_BULL", "PENNANT_BULL", "TRIANGLE_ASCENDING", "WEDGE_FALLING",
    "DOUBLE_BOTTOM", "TRIPLE_BOTTOM", "INVERSE_HEAD", "CUP_AND_HANDLE", "BULL",
)
_BEARISH_PATTERN_TOKENS = (
    "FLAG_BEAR", "PENNANT_BEAR", "TRIANGLE_DESCENDING", "WEDGE_RISING",
    "DOUBLE_TOP", "TRIPLE_TOP", "HEAD_AND_SHOULDERS", "HEAD_SHOULDERS", "BEAR",
)

# Smart Money isolated risk & reward calibration (never mutates legacy scanner
# constants in ``analysis.trade_management``).
# Exit weights (50% TP1 / 25% TP2 / 25% TP3) and anti-hunt TF-scoped stops.
SM_EXIT_WEIGHTS = (50.0, 25.0, 25.0)
SM_STOP_BANDS_BY_TF: dict[str, tuple[float, float, float, float]] = {
    "30m": (0.022, 0.032, 0.018, 0.040),
    # timeframe -> (core_min, core_max, hard_min, hard_max) as fraction of entry
    "1h": (0.030, 0.045, 0.025, 0.050),
    "4h": (0.045, 0.065, 0.040, 0.075),
    "1d": (0.070, 0.095, 0.065, 0.100),
}
# 1H convenience aliases preserved for callers/tests referencing the legacy names.
SM_STOP_CORE_MIN_PCT = 0.030
SM_STOP_CORE_MAX_PCT = 0.045
SM_STOP_TOL_MIN_PCT = 0.025
SM_STOP_TOL_MAX_PCT = 0.050
SM_STOP_BUFFER_ATR_MULT = 0.50
SM_STOP_BUFFER_MIN_PCT = 0.0070
SM_STOP_BUFFER_MAX_PCT = 0.010
SM_STOP_BUFFER_MAX_PCT_BY_TF = {"30m": 0.008, "1h": 0.010, "4h": 0.012, "1d": 0.015}
SM_STOP_MIN_ATR_MULT = 1.5
# Trailing-stop breakeven buffer (+0.20% LONG / -0.20% SHORT) covers ~0.18% RT cost.
SM_BE_BUFFER_PCT = 0.0020
# Skip signaling if live price already ran >6% past the cohort's average entry.
SM_MAX_CHASE_DRIFT_PCT = 0.060
SM_MIN_ENTRY_SPLIT_PCT = 0.0025

# Decoupled timeframe percentage bands for TP1/TP2/TP3: (min_pct, max_pct, fallback_pct).
# Targets snap to opposing Supply/Demand zones inside each band instead of
# stretching blindly with ``R × SL``.
SM_TP_PCT_BANDS_BY_TF: dict[str, tuple[tuple[float, float, float], ...]] = {
    "30m": ((0.020, 0.028, 0.024), (0.038, 0.050, 0.045), (0.060, 0.080, 0.070)),
    "1h": ((0.020, 0.025, 0.0225), (0.035, 0.045, 0.040), (0.055, 0.070, 0.062)),
    "4h": ((0.025, 0.035, 0.030), (0.050, 0.060, 0.055), (0.075, 0.100, 0.088)),
    "1d": ((0.045, 0.060, 0.052), (0.080, 0.110, 0.095), (0.120, 0.160, 0.140)),
}
SM_TP_MIN_GAP_PCT_BY_TF = {"30m": 0.006, "1h": 0.008, "4h": 0.012, "1d": 0.020}
SM_TP_BANDS_BY_TF = SM_TP_PCT_BANDS_BY_TF
SM_TP_CAP_PCT_BY_TF = {"30m": 0.080, "1h": 0.070, "4h": 0.100, "1d": 0.160}
SM_TP_FLOOR_PCT_BY_TF = {"30m": 0.060, "1h": 0.055, "4h": 0.075, "1d": 0.120}
SM_TOOL_WIDTH_BARS_BY_TF = {"30m": 12.0, "1h": 14.0, "4h": 12.0, "1d": 10.0}
SM_REVERSAL_MONITOR_TF = {"1h": "15m", "4h": "30m", "1d": "1h"}
_MONITOR_TF_MS = {
    "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
    "4h": 14_400_000, "1d": 86_400_000,
}
_MONITOR_CACHE_LOCK = threading.Lock()
_MONITOR_CACHE: dict[tuple[str, str], tuple[float, Any]] = {}
_TIER_SCORE_10 = {"DIAMOND": 9, "PLATINUM": 8, "GOLD": 8, "SILVER": 7}
_REVERSAL_PATTERN_FA = {
    "BEARISH_ENGULFING": "انگالف نزولی",
    "BULLISH_ENGULFING": "انگالف صعودی",
    "SHOOTING_STAR": "شوتینگ استار",
    "HAMMER": "چکش (همر)",
    "EVENING_STAR": "ستاره عصرگاهی",
    "MORNING_STAR": "ستاره صبحگاهی",
    "DARK_CLOUD_COVER": "ابر سیاه",
    "PIERCING_LINE": "نفوذی صعودی",
}
_ZONE_QUALITY = {
    "OB": 5, "SUPPLY": 4, "DEMAND": 4, "FLIP": 4,
    "IFVG": 3, "FVG": 3, "BOS": 2, "SWING_HIGH": 2, "SWING_LOW": 2,
}
_PATTERN_META_KEYS = (
    "owned_pattern", "render_patterns", "render_patterns_trade",
    "pattern_law_all", "pattern_geo", "tlbreak_display_pattern",
    "pivot_pattern", "selected_pattern_slug", "law_slug", "tl_pattern",
    "pattern_name", "albrox_pattern", "pattern",
    "principal_geometry_locked", "selected_pattern_pid", "pattern_pid",
    "chart_pattern_source", "render_geometry_source",
    "smart_money_pattern_span", "smart_money_pattern_first_ts",
    "smart_money_pattern_engine", "smart_money_pattern_meta",
    "albrox_pattern_span",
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
    if isinstance(owned, Mapping) and (
        owned.get("lines") or owned.get("pivots_ts") or owned.get("hi") is not None
    ):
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


def _clean_pattern_slug(*values: Any) -> str:
    for raw in values:
        slug = str(raw or "").strip().upper().replace(" ", "_")
        if slug not in _INVALID_PATTERN_SLUGS:
            return slug
    return ""


def _pattern_bias_alignment(pattern: Mapping[str, Any], direction: str) -> int:
    """Return +1 aligned, 0 neutral, -1 explicitly contradicting ``direction``."""
    d = str(direction or "").upper()
    if d not in {"LONG", "SHORT"}:
        return 0
    slug = _clean_pattern_slug(
        pattern.get("type"), pattern.get("law_slug"), pattern.get("name"))
    break_dir = str(pattern.get("break_direction") or "").upper()
    break_dir = {"UP": "LONG", "DOWN": "SHORT"}.get(break_dir, break_dir)
    if break_dir in {"LONG", "SHORT"}:
        return 1 if break_dir == d else -1
    if any(tok in slug for tok in _BULLISH_PATTERN_TOKENS):
        return 1 if d == "LONG" else -1
    if any(tok in slug for tok in _BEARISH_PATTERN_TOKENS):
        return 1 if d == "SHORT" else -1
    law_bias = str(pattern.get("law_bias") or pattern.get("bias") or "").upper()
    if law_bias in {"BULL", "BULLISH", "LONG", "UP"}:
        return 1 if d == "LONG" else -1
    if law_bias in {"BEAR", "BEARISH", "SHORT", "DOWN"}:
        return 1 if d == "SHORT" else -1
    return 0


def _pattern_bar_span(pattern: Mapping[str, Any]) -> float:
    span = 0.0
    for ln in (pattern.get("lines") or ()):
        if not isinstance(ln, Mapping):
            continue
        x0 = ln.get("x0", ln.get("i0", ln.get("start_idx")))
        x1 = ln.get("x1", ln.get("i1", ln.get("end_idx")))
        try:
            if x0 is not None and x1 is not None:
                span = max(span, abs(float(x1) - float(x0)))
        except (TypeError, ValueError):
            continue
        pts = ln.get("points") or ()
        if len(pts) >= 2:
            try:
                xs = [float(pt.get("x", pt.get("index", 0))) for pt in pts if isinstance(pt, Mapping)]
                if xs:
                    span = max(span, max(xs) - min(xs))
            except (TypeError, ValueError):
                continue
    return span


def _pick_pattern_from_list(patterns: list[dict[str, Any]], *,
                            direction: str = "",
                            min_span: float = 0.0) -> dict[str, Any] | None:
    """Pick the strongest paintable, direction-compatible pattern or trendline."""
    if not patterns:
        return None
    from analysis.principal_geometry import pattern_strength

    def _with_lines(items):
        out = []
        for p in items:
            if not isinstance(p, dict) or not bool(p.get("lines")):
                continue
            slug = _clean_pattern_slug(p.get("type"), p.get("law_slug"), p.get("name"))
            if not slug:
                continue
            out.append(p)
        if min_span > 0 and out:
            wide = [p for p in out if _pattern_bar_span(p) in (0.0,) or _pattern_bar_span(p) >= min_span]
            if wide:
                return wide
        return out

    def _rank(p: dict[str, Any]) -> tuple:
        align = _pattern_bias_alignment(p, direction)
        is_pattern = _clean_pattern_slug(p.get("type"), p.get("law_slug")) != "TRENDLINE"
        return (
            1 if align >= 0 else 0,     # never prefer opposite-bias (e.g. FLAG_BEAR on LONG)
            align,                       # aligned beats neutral
            not bool(p.get("child")),
            p.get("near_break") is not False,
            str(p.get("break_state") or "").upper() != "STALE",
            1 if is_pattern else 0,
            pattern_strength(p),
        )

    try:
        from analysis.pattern_law import gate_patterns
        gated = _with_lines(gate_patterns(list(patterns), tag="sm-agg"))
    except Exception:
        gated = []
    if gated:
        compatible = [p for p in gated if _pattern_bias_alignment(p, direction) >= 0]
        if compatible:
            return max(compatible, key=_rank)

    valid = [p for p in _with_lines(patterns) if p.get("law_valid") is not False]
    if valid:
        compatible = [p for p in valid if _pattern_bias_alignment(p, direction) >= 0]
        if compatible:
            return max(compatible, key=_rank)

    any_lines = _with_lines(patterns)
    compatible_any = [p for p in any_lines if _pattern_bias_alignment(p, direction) >= 0]
    if compatible_any:
        return max(compatible_any, key=_rank)
    if gated:
        return max(gated, key=_rank)
    if any_lines:
        return max(any_lines, key=_rank)
    return None


def _detect_frame_pattern(frame, direction: str, *, timeframe: str,
                          candidate=None) -> dict[str, Any] | None:
    """Run VIVA's canonical pattern/single-trendline detector on a closed frame."""
    from analysis.render_kit import _chart_will_be_log, detect_patterns

    tf = str(timeframe or "").lower()
    try:
        from analysis.candle_counts import render_count
        window = int(render_count(tf, 300))
    except Exception:
        window = 300
    tail = frame.tail(max(30, window))
    # Guard against flat/halted/illiquid frames: ``pivots()`` treats equal
    # bars as local extrema, triggering O(N^4) pair scans in ``detect_patterns``
    # with zero chance of a real chart pattern.
    try:
        closes = tail["close"].astype(float).tail(80).tolist()
        ref = max(abs(closes[-1]), 1e-12) if closes else 1.0
        if len({int(round(c / ref * 1e4)) for c in closes if math.isfinite(c)}) < 6:
            return None
    except Exception:
        return None
    try:
        log_axis = bool(_chart_will_be_log(candidate, tail)) if candidate is not None else False
    except Exception:
        log_axis = False
    min_span = 8.0 if tf in {"4h", "1d"} else 5.0
    for sub in ((tail, tail.tail(120)) if len(tail) > 130 else (tail,)):
        try:
            pats = detect_patterns(sub, str(direction or "").upper(),
                                   log_axis=log_axis, include_past_market=True)
        except Exception:
            continue
        chosen = _pick_pattern_from_list(
            list(pats or ()), direction=direction, min_span=min_span)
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
    if _has_paintable_pattern(metadata) and metadata.get("principal_geometry_locked"):
        return _clean_pattern_slug(
            metadata.get("selected_pattern_slug"),
            metadata.get("pattern_type"),
            (metadata.get("owned_pattern") or {}).get("law_slug")
            if isinstance(metadata.get("owned_pattern"), Mapping) else "",
        )
    tf = str(timeframe or getattr(candidate, "trigger_timeframe", "") or "").lower()
    direction = str(getattr(candidate, "direction", "") or "").upper()
    try:
        from smart_money.patterns import detect_best_smart_money_pattern
        chosen = detect_best_smart_money_pattern(
            frame, direction=direction, timeframe=tf)
        if chosen is None:
            if _has_paintable_pattern(metadata):
                # Preserve pre-existing legacy detector geometry only when it is
                # a substantial structure (>= 20 bars), never a tiny micro-line.
                existing = _pick_pattern_from_list(
                    [metadata["owned_pattern"]]
                    if isinstance(metadata.get("owned_pattern"), Mapping)
                    else list(metadata.get("render_patterns") or ()),
                    direction=direction,
                    min_span=20.0,
                )
                if existing is not None:
                    chosen = existing
            if chosen is None:
                metadata.setdefault("smart_money_pattern_span", 0)
                return ""
        from analysis.principal_geometry import lock_principal_geometry
        if not metadata.get("tool_anchor_ts"):
            metadata["tool_anchor_ts"] = str(
                frame["timestamp"].iloc[max(0, len(frame) - 55)])
        source_tag = (
            "SM_PATTERNS_V2"
            if str(chosen.get("engine") or "").upper() == "SM_PATTERNS_V2"
            else "RENDER_KIT"
        )
        owner_tag = (
            "SMART_MONEY_PATTERNS_V2"
            if source_tag == "SM_PATTERNS_V2"
            else "SMART_MONEY_RENDER_KIT"
        )
        locked = lock_principal_geometry(
            metadata, preferred=chosen, owner=owner_tag)
        if not isinstance(locked, dict):
            return ""
        for key in ("owned_pattern", "render_patterns", "pattern_law_all",
                    "render_patterns_trade"):
            if key in metadata:
                metadata[key] = _json_safe(metadata[key])
        slug = _clean_pattern_slug(
            locked.get("law_slug"), locked.get("type"), chosen.get("type"))
        if slug:
            if isinstance(metadata.get("owned_pattern"), dict):
                if _clean_pattern_slug(metadata["owned_pattern"].get("law_slug")) == "":
                    metadata["owned_pattern"]["law_slug"] = slug
            pat_span = int(chosen.get("pattern_span") or 0)
            if pat_span <= 0:
                try:
                    pat_span = int(round(_pattern_bar_span(chosen)))
                except Exception:
                    pat_span = 0
            metadata["chart_pattern_source"] = source_tag
            metadata["smart_money_pattern_engine"] = source_tag
            metadata["smart_money_pattern_span"] = pat_span
            metadata["albrox_pattern_span"] = pat_span
            if chosen.get("ts0"):
                metadata["smart_money_pattern_first_ts"] = str(chosen["ts0"])
            metadata["smart_money_pattern_meta"] = _json_safe({
                "slug": slug,
                "subtype": str(chosen.get("subtype") or ""),
                "status": str(chosen.get("status") or "ACTIVE"),
                "touches": int(chosen.get("touch_count") or 0),
                "alternations": int(chosen.get("alternations") or 0),
                "height_u": float(chosen.get("height_u") or 0.0),
                "span": pat_span,
                "score": float(chosen.get("quality_score") or 0.0),
            })
            metadata["chart_pattern_alignment"] = _pattern_bias_alignment(chosen, direction)
            metadata["chart_pattern_near_break"] = chosen.get("near_break") is not False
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
        slug = _clean_pattern_slug(value)
        if slug:
            return slug.replace("_", " ").strip()
    owned = metadata.get("owned_pattern") if isinstance(metadata, Mapping) else None
    if isinstance(owned, Mapping):
        slug = _clean_pattern_slug(owned.get("law_slug"), owned.get("type"))
        if slug:
            return slug.replace("_", " ").strip()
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


def _frame_atr(frame, period: int = 14) -> float:
    if frame is None or len(frame) < 2:
        return 0.0
    try:
        tail = frame.tail(max(period + 4, 20))
        hi = tail["high"].astype(float).tolist()
        lo = tail["low"].astype(float).tolist()
        cl = tail["close"].astype(float).tolist()
        trs = []
        for i in range(1, len(cl)):
            if math.isfinite(hi[i]) and math.isfinite(lo[i]) and math.isfinite(cl[i - 1]):
                trs.append(max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1])))
        recent = trs[-period:] or trs
        return max(0.0, sum(recent) / len(recent)) if recent else 0.0
    except Exception:
        return 0.0


def _median(values: list[float]) -> float:
    clean = sorted(float(v) for v in values if math.isfinite(float(v)) and float(v) > 0)
    if not clean:
        return 0.0
    mid = len(clean) // 2
    if len(clean) % 2 == 1:
        return clean[mid]
    return 0.5 * (clean[mid - 1] + clean[mid])


def classify_cohort_style(
    cohort: OpenCohort,
    wallet_profiles: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Classify a cohort as ``SCALP`` or ``SWING`` from member hold duration & leverage.

    Reuses ``smart_money.classifier.classify_trade_style`` so thresholds stay
    single-source-of-truth (``avg_dur <= 18h`` or ``avg_leverage >= 10x`` → SCALP).
    Defaults to ``SWING`` when no wallet telemetry is available.
    """
    durations: list[float] = []
    leverages: list[float] = []
    if isinstance(wallet_profiles, Mapping):
        for w in cohort.wallets or ():
            prof = wallet_profiles.get(str(w).strip().lower())
            if not isinstance(prof, Mapping):
                continue
            try:
                dur = float(prof.get("average_trade_duration_hours")
                            or prof.get("avg_duration_hours") or 0.0)
                if dur > 0:
                    durations.append(dur)
            except (TypeError, ValueError):
                pass
            try:
                lev = float(prof.get("average_leverage")
                            or prof.get("avg_leverage") or 0.0)
                if lev > 0:
                    leverages.append(lev)
            except (TypeError, ValueError):
                pass
    med_dur = _median(durations)
    med_lev = _median(leverages)
    style = "SWING"
    if med_dur > 0 or med_lev > 0:
        try:
            from smart_money.classifier import classify_trade_style
            classified = classify_trade_style("PERP", med_dur, med_lev)
            style = "SCALP" if classified.value == "SCALP" else "SWING"
        except Exception:
            style = "SCALP" if ((0 < med_dur <= 18.0) or med_lev >= 10.0) else "SWING"
    return style, {
        "style": style,
        "median_duration_hours": round(med_dur, 2),
        "median_leverage": round(med_lev, 2),
        "sample_wallets": max(len(durations), len(leverages)),
        "is_long_swing": bool(style == "SWING" and med_dur >= 72.0),
    }


def _dodge_round_number(stop_px: float, entry: float, direction: str,
                        max_dist_pct: float) -> tuple[float, bool]:
    """Push a stop just beyond a nearby major psychological round level."""
    e = float(entry)
    s = float(stop_px)
    if e <= 0 or s <= 0:
        return s, False
    mag = 10.0 ** math.floor(math.log10(e))
    step = mag * 0.5 if (e / mag) >= 5.0 else mag * 0.1
    if step <= 0:
        return s, False
    nearest = round(s / step) * step
    if nearest <= 0:
        return s, False
    if abs(s - nearest) / e <= 0.0015:
        sign = -1.0 if str(direction).upper() == "LONG" else 1.0
        nudged = nearest + sign * (0.0018 * e)
        if nudged > 0 and abs(e - nudged) / e <= max_dist_pct:
            return float(nudged), True
    return s, False


def fetch_monitor_candles(asset: str, timeframe: str, *,
                          limit: int = 40, now_ms: int | None = None,
                          ttl_seconds: float = 300.0):
    """Fetch a compact tail of closed lower-TF candles for post-TP1 reversal watch.

    Cached in memory for ``ttl_seconds`` (default 5 min) and called ONLY for
    open trades between TP1 and TP2 so Railway bandwidth stays minimal.
    """
    tf = str(timeframe or "15m").lower()
    if tf not in _MONITOR_TF_MS:
        return None
    coin = str(asset or "").strip().upper()
    if not coin:
        return None
    cache_key = (coin, tf)
    now_mono = time.monotonic()
    with _MONITOR_CACHE_LOCK:
        cached = _MONITOR_CACHE.get(cache_key)
        if cached and cached[0] > now_mono:
            try:
                return cached[1].copy(deep=True)
            except Exception:
                _MONITOR_CACHE.pop(cache_key, None)
    frame = None
    try:
        from data.ourbit import get_ourbit_klines
        from smart_money.symbols import ourbit_futures_symbol
        sym = ourbit_futures_symbol(coin)
        if sym:
            df = get_ourbit_klines(sym, tf, limit=max(30, int(limit) + 2),
                                   closed_only=True, use_cache=True)
            if df is not None and len(df) >= 22:
                frame = df.tail(limit).reset_index(drop=True)
    except Exception:
        frame = None
    if frame is None:
        try:
            global _HL_CLIENT
            import pandas as pd
            from smart_money.hyperliquid import HyperliquidPublicClient
            with _HL_CANDLE_LOCK:
                if _HL_CLIENT is None:
                    _HL_CLIENT = HyperliquidPublicClient(max_retries=1)
                client = _HL_CLIENT
            now = int(now_ms or int(time.time() * 1000))
            dur = _MONITOR_TF_MS[tf]
            req = {"type": "candleSnapshot", "req": {
                "coin": coin, "interval": tf,
                "startTime": max(0, now - (limit + 4) * dur),
                "endTime": now,
            }}
            rows = client.info(req, weight=21)
            parsed = []
            for row in rows or ():
                if not isinstance(row, Mapping):
                    continue
                opened = int(row.get("t") or 0)
                closed = int(row.get("T") or (opened + dur))
                if opened <= 0 or closed > now:
                    continue
                parsed.append({
                    "timestamp": pd.to_datetime(opened, unit="ms", utc=True),
                    "open": float(row.get("o")), "high": float(row.get("h")),
                    "low": float(row.get("l")), "close": float(row.get("c")),
                    "volume": float(row.get("v") or 0),
                })
            if parsed:
                df = (pd.DataFrame(parsed).dropna(subset=["open", "high", "low", "close"])
                      .drop_duplicates("timestamp").sort_values("timestamp")
                      .tail(limit).reset_index(drop=True))
                if len(df) >= 22:
                    frame = df
        except Exception:
            frame = None
    if frame is not None:
        with _MONITOR_CACHE_LOCK:
            if len(_MONITOR_CACHE) > 64:
                _MONITOR_CACHE.clear()
            _MONITOR_CACHE[cache_key] = (now_mono + max(1.0, float(ttl_seconds)), frame.copy(deep=True))
    return frame


def detect_reversal_candle(
    frame, direction: str, *, after_ms: int = 0, now_ms: int | None = None,
    timeframe: str = "15m", tp1: float = 0.0, current_sl: float = 0.0,
) -> dict[str, Any] | None:
    """Detect a valid closed-candle reversal pattern against ``direction``.

    Evaluates 4 classic candlestick reversal patterns (Engulfing, Shooting Star /
    Hammer, Evening / Morning Star, Dark Cloud Cover / Piercing Line) gated by
    ATR(14) candle-size and SMA(20) volume filters. Returns the earliest matching
    closed candle strictly after ``after_ms``, or ``None``.
    """
    if frame is None or len(frame) < 22:
        return None
    if not {"open", "high", "low", "close"}.issubset(set(getattr(frame, "columns", ()))):
        return None
    d = str(direction or "").upper()
    if d not in {"LONG", "SHORT"}:
        return None
    import pandas as pd

    work = frame.reset_index(drop=True)
    opens = work["open"].astype(float).tolist()
    highs = work["high"].astype(float).tolist()
    lows = work["low"].astype(float).tolist()
    closes = work["close"].astype(float).tolist()
    vols = (work["volume"].astype(float).tolist()
            if "volume" in work.columns else [0.0] * len(closes))
    has_ts = "timestamp" in work.columns
    tf_ms = _MONITOR_TF_MS.get(str(timeframe or "15m").lower(), 900_000)
    stamps: list[int] = []
    if has_ts:
        for raw_ts in work["timestamp"].tolist():
            ts = pd.Timestamp(raw_ts)
            if ts.tzinfo is None:
                ts = ts.tz_localize("UTC")
            else:
                ts = ts.tz_convert("UTC")
            stamps.append(int(ts.timestamp() * 1000))
    else:
        stamps = [i * tf_ms for i in range(len(closes))]

    trs = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        trs.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))

    def _hit(code: str, idx: int) -> dict[str, Any]:
        return {
            "pattern": code,
            "pattern_fa": _REVERSAL_PATTERN_FA.get(code, code),
            "timestamp_ms": int(stamps[idx]),
            "close": float(closes[idx]),
            "high": float(highs[idx]),
            "low": float(lows[idx]),
            "timeframe": str(timeframe).lower(),
        }

    for i in range(20, len(closes)):
        st = stamps[i]
        if st <= int(after_ms):
            continue
        if now_ms is not None and (st + tf_ms) > int(now_ms):
            continue
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        rng = h - l
        if rng <= 0 or not all(math.isfinite(x) for x in (o, h, l, c)):
            continue
        # Only exit while still strictly inside the protected post-TP1 zone.
        if current_sl > 0:
            if (d == "LONG" and c <= current_sl) or (d == "SHORT" and c >= current_sl):
                continue
        if tp1 > 0:
            recent_hi = max(highs[max(0, i - 2):i + 1])
            recent_lo = min(lows[max(0, i - 2):i + 1])
            if (d == "LONG" and recent_hi < tp1 * 0.999) or (d == "SHORT" and recent_lo > tp1 * 1.001):
                continue
        atr = sum(trs[i - 14:i]) / 14.0
        if atr <= 0:
            continue
        v_win = [v for v in vols[i - 20:i] if math.isfinite(v) and v > 0]
        v_sma = (sum(v_win) / len(v_win)) if len(v_win) >= 5 else 0.0
        vol_i = vols[i] if math.isfinite(vols[i]) else 0.0
        vol_ok_12 = (v_sma <= 0) or (vol_i >= 1.20 * v_sma)
        vol_ok_115 = (v_sma <= 0) or (vol_i >= 1.15 * v_sma)

        body = abs(c - o)
        upper_wick = h - max(o, c)
        lower_wick = min(o, c) - l
        o1, h1, l1, c1 = opens[i - 1], highs[i - 1], lows[i - 1], closes[i - 1]
        o0, c0 = opens[i - 2], closes[i - 2]

        if d == "LONG":
            # 1. Bearish Engulfing
            if (vol_ok_12 and c1 > o1 and c < o
                    and o >= c1 - 0.05 * atr and c < o1
                    and body >= 0.80 * atr and (body / rng) >= 0.55):
                return _hit("BEARISH_ENGULFING", i)
            # 2. Shooting Star at 6-bar local high
            if (vol_ok_12 and body > 0 and upper_wick >= 2.2 * body
                    and lower_wick <= 0.25 * rng and rng >= 1.0 * atr
                    and ((c - l) / rng) <= 0.30
                    and h >= max(highs[max(0, i - 5):i + 1]) - 1e-12):
                return _hit("SHOOTING_STAR", i)
            # 3. Evening Star (3-bar)
            rng1 = h1 - l1
            if (vol_ok_115 and rng1 > 0 and (c0 - o0) >= 0.80 * atr
                    and (abs(c1 - o1) / rng1) <= 0.35
                    and max(o1, c1) >= c0 - 0.15 * atr
                    and c < o and c < 0.5 * (o0 + c0)):
                return _hit("EVENING_STAR", i)
            # 4. Dark Cloud Cover
            if (vol_ok_12 and (c1 - o1) >= 0.70 * atr
                    and o >= c1 - 0.05 * atr and c < o
                    and o1 < c < 0.5 * (o1 + c1)
                    and body >= 0.70 * atr):
                return _hit("DARK_CLOUD_COVER", i)
        else:
            # 1. Bullish Engulfing
            if (vol_ok_12 and c1 < o1 and c > o
                    and o <= c1 + 0.05 * atr and c > o1
                    and body >= 0.80 * atr and (body / rng) >= 0.55):
                return _hit("BULLISH_ENGULFING", i)
            # 2. Hammer at 6-bar local low
            if (vol_ok_12 and body > 0 and lower_wick >= 2.2 * body
                    and upper_wick <= 0.25 * rng and rng >= 1.0 * atr
                    and ((h - c) / rng) <= 0.30
                    and l <= min(lows[max(0, i - 5):i + 1]) + 1e-12):
                return _hit("HAMMER", i)
            # 3. Morning Star (3-bar)
            rng1 = h1 - l1
            if (vol_ok_115 and rng1 > 0 and (o0 - c0) >= 0.80 * atr
                    and (abs(c1 - o1) / rng1) <= 0.35
                    and min(o1, c1) <= c0 + 0.15 * atr
                    and c > o and c > 0.5 * (o0 + c0)):
                return _hit("MORNING_STAR", i)
            # 4. Piercing Line
            if (vol_ok_12 and (o1 - c1) >= 0.70 * atr
                    and o <= c1 + 0.05 * atr and c > o
                    and 0.5 * (o1 + c1) < c < o1
                    and body >= 0.70 * atr):
                return _hit("PIERCING_LINE", i)
    return None


def find_structural_stop(frame, entry: float, direction: str, *,
                         atr: float = 0.0,
                         timeframe: str = "1h") -> tuple[float, dict[str, Any]]:
    """Place anti-hunt SL behind the last intact structural swing for ``timeframe``.

    Uses ``SM_STOP_BANDS_BY_TF`` (1h: 3.0–4.5% cap 5.0%, 4h: 4.5–6.5% cap 7.5%,
    1d: 7.0–9.5% cap 10.0%), adds a sweep buffer ``max(0.70%, 0.50×ATR)`` capped
    per TF (master anti-hunt: Al Brooks swing + Sam Seiden OB/FVG demand behind
    the last intact swing, ICT liquidity sweep below/above), dodges major
    psychological round numbers, and prefers ``SL >= 1.5×ATR``.
    Spot horizon: spot uses only 4h/1d/1w structure (1h/30m confirmation only);
    volume/depth path still uses 1m ticks separately.
    """
    d = str(direction or "").upper()
    tf = str(timeframe or "1h").lower()
    core_min, core_max, hard_min, hard_max = SM_STOP_BANDS_BY_TF.get(
        tf, SM_STOP_BANDS_BY_TF["1h"])
    e = float(entry)
    atr_v = float(atr) if atr and atr > 0 else _frame_atr(frame)
    max_buf_pct = float(SM_STOP_BUFFER_MAX_PCT_BY_TF.get(tf, SM_STOP_BUFFER_MAX_PCT))
    raw_buf = max(SM_STOP_BUFFER_MIN_PCT * e, SM_STOP_BUFFER_ATR_MULT * atr_v) if atr_v > 0 else SM_STOP_BUFFER_MIN_PCT * e
    buf = min(raw_buf, max_buf_pct * e)
    min_buf = max(e * 0.0005, 1e-12)
    min_atr_dist = (SM_STOP_MIN_ATR_MULT * atr_v / e) if atr_v > 0 else 0.0
    sign = -1.0 if d == "LONG" else 1.0

    def _safe_buffered(pivot_px: float) -> tuple[float, float, bool] | None:
        raw_dist = abs(e - pivot_px) / e
        if raw_dist > hard_max:
            return None
        stop_px = pivot_px + sign * buf
        dist = abs(e - stop_px) / e
        if dist > hard_max:
            max_extra = max(min_buf, e * hard_max - abs(e - pivot_px))
            stop_px = pivot_px + sign * min(buf, max_extra)
            dist = abs(e - stop_px) / e
        if dist < hard_min:
            return None
        stop_px, dodged = _dodge_round_number(stop_px, e, d, hard_max)
        dist = abs(e - stop_px) / e
        if (d == "LONG" and not (0 < stop_px < e)) or (d == "SHORT" and stop_px <= e):
            return None
        return float(stop_px), float(dist), dodged

    def _scan_pivots(left: int, right: int) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        if frame is None or len(frame) < left + right + 5:
            return [], None
        if not {"high", "low", "close"}.issubset(set(getattr(frame, "columns", ()))):
            return [], None
        work = frame.tail(140).reset_index(drop=True)
        if "timestamp" not in work.columns:
            work = work.assign(timestamp=work.index)
        try:
            from analysis.indicators import pivots as _piv
            ph, pl = _piv(work, left, right, wick_policy="outlier")
        except Exception:
            return [], None
        raw_pts = list(pl if d == "LONG" else ph)
        closes = work["close"].to_numpy(dtype=float)
        extrema = work["low" if d == "LONG" else "high"].to_numpy(dtype=float)
        ts_vals = work["timestamp"].tolist()
        valid_rows: list[dict[str, Any]] = []
        nearest_any: dict[str, Any] | None = None
        break_tol = 0.10 * atr_v if atr_v > 0 else 0.001 * e
        for pt in reversed(raw_pts):
            idx = int(pt.get("index", -1))
            px = float(pt.get("price") or 0)
            if px <= 0 or idx < left or idx >= len(closes) - right:
                continue
            bar_ext = float(extrema[idx])
            l_win = extrema[idx - left:idx]
            r_win = extrema[idx + 1:idx + right + 1]
            if d == "LONG":
                if not (float(l_win.max()) > bar_ext and float(r_win.max()) > bar_ext):
                    continue
            else:
                if not (float(l_win.min()) < bar_ext and float(r_win.min()) < bar_ext):
                    continue
            if (d == "LONG" and px >= e) or (d == "SHORT" and px <= e):
                continue
            after = closes[idx + 1:]
            broken = bool(
                (after < px - break_tol).any() if d == "LONG"
                else (after > px + break_tol).any()
            )
            if broken:
                continue
            raw_pct = abs(e - px) / e
            if nearest_any is None or raw_pct < nearest_any["raw_pct"]:
                nearest_any = {"price": px, "raw_pct": raw_pct, "index": idx}
            # Masters anchor (stop-only): if this swing sits on a demand/supply OB/FVG, use its deeper edge
            _anchor_px = px
            try:
                work_slice = work.iloc[max(0, idx-20): idx+1]
                if len(work_slice) >= 10:
                    from analysis.render_kit import detect_zones
                    _bias = "DEMAND" if d == "LONG" else "SUPPLY"
                    _zones = detect_zones(work_slice, d, entry_bottom=e*0.98, entry_top=e*1.02, cap=8) or []
                    for _z in _zones:
                        if str(_z.get("bias") or "").upper() != _bias:
                            continue
                        _zb = float(_z.get("bottom") or 0); _zt = float(_z.get("top") or 0)
                        _cand = _zb if d == "LONG" else _zt
                        if _cand > 0 and abs(_cand - px)/e < 0.015:
                            if (d=="LONG" and _cand < px) or (d=="SHORT" and _cand > px):
                                _anchor_px = _cand
                            break
            except Exception:
                pass
            sb = _safe_buffered(_anchor_px)
            if sb is None:
                continue
            stop_px, dist, dodged = sb
            valid_rows.append({
                "stop": stop_px,
                "dist_pct": dist,
                "pivot_price": px,
                "pivot_raw_pct": raw_pct,
                "anchor_px": _anchor_px,
                "pivot_ts": str(ts_vals[idx]) if idx < len(ts_vals) else "",
                "bars_ago": int(len(closes) - 1 - idx),
                "round_dodged": dodged,
                "timeframe": tf,
                "masters_anchor": _anchor_px != px,
            })
        return valid_rows, nearest_any

    def _prefer_atr_safe(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not rows:
            return None
        if min_atr_dist > 0:
            safe = [r for r in rows if r["dist_pct"] >= min_atr_dist]
            if safe:
                return safe[0]
        return rows[0]

    major, nearest = _scan_pivots(3, 3)
    core = [r for r in major if core_min <= r["dist_pct"] <= core_max]
    pick = _prefer_atr_safe(core)
    if pick is not None:
        return pick["stop"], {**pick, "source": "STRUCTURAL_SWING_CORE"}
    pick = _prefer_atr_safe(major)
    if pick is not None:
        return pick["stop"], {**pick, "source": "STRUCTURAL_SWING_TOL"}

    minor, nearest_minor = _scan_pivots(2, 2)
    nearest = nearest or nearest_minor
    if minor:
        minor_core = [r for r in minor if core_min <= r["dist_pct"] <= core_max]
        pick = _prefer_atr_safe(minor_core) or _prefer_atr_safe(minor)
        if pick is not None:
            return pick["stop"], {**pick, "source": "STRUCTURAL_MINOR_SWING"}

    # Fallback: honor >= 1.5×ATR(14) and nearest swing, clamped into [hard_min, hard_max].
    mid_core = 0.5 * (core_min + core_max)
    ref_pct = max(min_atr_dist, mid_core) if min_atr_dist > 0 else mid_core
    if nearest is not None:
        ref_pct = max(min_atr_dist, float(nearest["raw_pct"]) + (buf / e))
    elif frame is not None and len(frame) >= 20:
        try:
            _a, swing = _atr_and_swing(frame, direction=d, lookback=20)
            if (d == "LONG" and swing < e) or (d == "SHORT" and swing > e):
                ref_pct = max(min_atr_dist, abs(e - swing) / e + (buf / e))
        except Exception:
            pass
    clamped_pct = min(hard_max, max(hard_min, ref_pct))
    stop_px, dodged = _dodge_round_number(e * (1.0 + sign * clamped_pct), e, d, hard_max)
    clamped_pct = abs(e - stop_px) / e
    meta: dict[str, Any] = {
        "stop": float(stop_px),
        "dist_pct": float(clamped_pct),
        "source": "STRUCTURAL_BAND_CLAMPED",
        "round_dodged": dodged,
        "timeframe": tf,
    }
    if nearest is not None:
        meta["nearest_swing_price"] = float(nearest["price"])
        meta["nearest_swing_pct"] = round(float(nearest["raw_pct"]) * 100.0, 2)
    return float(stop_px), meta


def collect_target_zones(
    bundle, trigger_tf: str, entry: float, direction: str, *,
    atr: float = 0.0, entry_low: float = 0.0, entry_high: float = 0.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Gather opposing Supply/Demand & major swing targets across trigger + HTF.

    Returns ``(target_candidates, trigger_render_zones)``.
    """
    d = str(direction or "").upper()
    want_bias = "SUPPLY" if d == "LONG" else "DEMAND"
    tf = str(trigger_tf or "1h").lower()
    htf = _HTF_MAP.get(tf)
    e = float(entry)
    atr_v = float(atr) if atr and atr > 0 else max(e * 0.005, 1e-9)
    front_run = min(0.10 * atr_v, 0.002 * e)
    candidates: list[dict[str, Any]] = []
    trigger_render_zones: list[dict[str, Any]] = []

    if bundle is None or not hasattr(bundle, "get"):
        return candidates, trigger_render_zones

    for scan_tf, is_htf in ((tf, False), (htf, True)):
        if not scan_tf:
            continue
        frame = bundle.get(scan_tf)
        if frame is None or len(frame) < 30:
            continue
        if not {"open", "high", "low", "close"}.issubset(set(getattr(frame, "columns", ()))):
            continue
        work = frame.tail(260).reset_index(drop=True)
        if "timestamp" not in work.columns:
            work = work.assign(timestamp=work.index)
        scan_atr = _frame_atr(work) or atr_v
        try:
            from analysis.render_kit import detect_zones
            zones = detect_zones(
                work, d,
                entry_bottom=float(entry_low or e),
                entry_top=float(entry_high or e),
                cap=18)
        except Exception:
            zones = []
        for z in zones or ():
            if not isinstance(z, Mapping):
                continue
            zb = float(z.get("bottom") or 0)
            zt = float(z.get("top") or 0)
            if zb <= 0 or zt <= zb:
                continue
            z_bias = str(z.get("bias") or "").upper()
            if z_bias not in {"SUPPLY", "DEMAND"}:
                z_bias = "SUPPLY" if zb >= e else "DEMAND"
            kind = str(z.get("kind") or z_bias).upper()
            z_clean = {
                "kind": kind,
                "bottom": zb,
                "top": zt,
                "x0": int(z.get("x0") or 0),
                "bias": z_bias,
                "ts0": str(z.get("ts0") or ""),
                "timeframe": scan_tf,
                "source": "DETECTOR",
            }
            if not is_htf:
                trigger_render_zones.append(z_clean)
            if z_bias != want_bias:
                continue
            if d == "LONG" and zb <= e:
                continue
            if d == "SHORT" and zt >= e:
                continue
            prox = (zb - front_run) if d == "LONG" else (zt + front_run)
            if (d == "LONG" and prox <= e) or (d == "SHORT" and prox >= e):
                prox = zb if d == "LONG" else zt
            quality = _ZONE_QUALITY.get(kind, 2) + (3 if is_htf else 0)
            candidates.append({
                "price": float(prox),
                "kind": kind,
                "timeframe": scan_tf.upper(),
                "is_htf": is_htf,
                "label": f"{kind} {scan_tf.upper()}",
                "quality": quality,
                "zone": [zb, zt],
                "render_zone": None if is_htf else z_clean,
            })

        # Supplement with major structural swing highs/lows for distant TP2/TP3.
        try:
            from analysis.indicators import pivots as _piv
            ph, pl = _piv(work, 4 if not is_htf else 3, 4 if not is_htf else 3,
                          wick_policy="outlier")
        except Exception:
            ph, pl = [], []
        ts_vals = work["timestamp"].tolist()
        ext_col = work["high" if d == "LONG" else "low"].to_numpy(dtype=float)
        p_win = 4 if not is_htf else 3
        for pt in list(ph if d == "LONG" else pl)[-16:]:
            px = float(pt.get("price") or 0)
            idx = int(pt.get("index", 0))
            if px <= 0 or idx < p_win or idx >= len(ext_col) - p_win:
                continue
            bar_e = float(ext_col[idx])
            lw = ext_col[idx - p_win:idx]
            rw = ext_col[idx + 1:idx + p_win + 1]
            if d == "LONG" and not (float(lw.min()) < bar_e and float(rw.min()) < bar_e):
                continue
            if d == "SHORT" and not (float(lw.max()) > bar_e and float(rw.max()) > bar_e):
                continue
            if (d == "LONG" and px <= e + 0.5 * scan_atr) or (d == "SHORT" and px >= e - 0.5 * scan_atr):
                continue
            prox = (px - front_run) if d == "LONG" else (px + front_run)
            kind = "SWING_HIGH" if d == "LONG" else "SWING_LOW"
            quality = _ZONE_QUALITY[kind] + (2 if is_htf else 0)
            rz = None if is_htf else {
                "kind": want_bias,
                "bottom": px - 0.18 * scan_atr,
                "top": px + 0.18 * scan_atr,
                "x0": idx,
                "bias": want_bias,
                "ts0": str(ts_vals[idx]) if 0 <= idx < len(ts_vals) else "",
                "timeframe": scan_tf,
                "source": "SWING",
            }
            candidates.append({
                "price": float(prox),
                "kind": kind,
                "timeframe": scan_tf.upper(),
                "is_htf": is_htf,
                "label": f"SWING {scan_tf.upper()}",
                "quality": quality,
                "zone": [px - 0.18 * scan_atr, px + 0.18 * scan_atr],
                "render_zone": rz,
            })

    # Deduplicate overlapping levels keeping the highest-quality zone.
    dedup_tol = max(0.45 * atr_v, 0.004 * e)
    candidates.sort(key=lambda c: (-int(c["quality"]), abs(c["price"] - e)))
    deduped: list[dict[str, Any]] = []
    for item in candidates:
        if any(abs(item["price"] - kept["price"]) <= dedup_tol for kept in deduped):
            continue
        deduped.append(item)
    deduped.sort(key=lambda c: abs(c["price"] - e))
    return deduped, trigger_render_zones


def build_smart_money_ladder(
    entry: float, stop: float, direction: str, timeframe: str, *,
    target_candidates: list[dict[str, Any]] | None = None,
    atr: float = 0.0,
    trailing_stop_enabled: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Build a 3-target ladder anchored to opposing Supply/Demand inside TF % bands.

    Targets use ``SM_TP_PCT_BANDS_BY_TF`` (decoupled from ``R × SL`` so a wide
    anti-hunt stop never pushes TP3 unrealistically far). Exit weights are
    ``50 / 25 / 25`` and trailing stops move to ``entry ± 0.20%`` on TP1 and
    to ``TP1`` on TP2 when ``trailing_stop_enabled`` is True.
    """
    d = str(direction or "").upper()
    tf = str(timeframe or "1h").lower()
    e = float(entry)
    s = float(stop)
    risk = abs(e - s)
    sign = 1.0 if d == "LONG" else -1.0
    bands = SM_TP_PCT_BANDS_BY_TF.get(tf, SM_TP_PCT_BANDS_BY_TF["1h"])
    cap_dist = e * SM_TP_CAP_PCT_BY_TF.get(tf, 0.070)
    if d == "SHORT":
        cap_dist = min(cap_dist, e * 0.90)
    min_gap = max(e * SM_TP_MIN_GAP_PCT_BY_TF.get(tf, 0.008), 0.20 * float(atr or 0.0))
    if min_gap * 3.0 > cap_dist:
        min_gap = cap_dist / 4.0

    pool = list(target_candidates or ())
    targets: list[float] = []
    sources: list[dict[str, Any]] = []
    matched_rz: list[dict[str, Any]] = []
    prev_dist = 0.0

    for idx, (p_min, p_max, p_fb) in enumerate(bands):
        remaining = 2 - idx
        d_lo = max(e * p_min, prev_dist + min_gap)
        d_hi = min(e * p_max, cap_dist - remaining * min_gap)
        if d_hi < d_lo:
            d_hi = d_lo
        in_band = [
            c for c in pool
            if d_lo <= abs(float(c["price"]) - e) <= d_hi
            and ((d == "LONG" and float(c["price"]) > e)
                 or (d == "SHORT" and float(c["price"]) < e))
        ]
        if in_band:
            mid_dist = e * p_fb
            pick = max(
                in_band,
                key=lambda c: (int(c["quality"]), -abs(abs(float(c["price"]) - e) - mid_dist)))
            dist = abs(float(pick["price"]) - e)
            px = float(pick["price"])
            src = {
                "label": str(pick["label"]),
                "kind": str(pick["kind"]),
                "timeframe": str(pick["timeframe"]),
                "is_zone": True,
                "zone": [float(v) for v in (pick.get("zone") or ())],
            }
            if isinstance(pick.get("render_zone"), dict):
                matched_rz.append(pick["render_zone"])
        else:
            dist = min(d_hi, max(d_lo, e * p_fb))
            px = e + sign * dist
            src = {
                "label": f"{dist / e * 100.0:.1f}% {tf.upper()}",
                "kind": "PCT_BAND_FALLBACK",
                "timeframe": tf.upper(),
                "is_zone": False,
                "zone": [],
            }
        src["r"] = round(dist / risk, 2) if risk > 0 else 0.0
        src["pct"] = round(dist / e * 100.0, 2) if e > 0 else 0.0
        targets.append(float(px))
        sources.append(src)
        prev_dist = dist

    target_r = [abs(t - e) / risk if risk > 0 else 0.0 for t in targets]
    be_sl = e * (1.0 + sign * SM_BE_BUFFER_PCT)
    if trailing_stop_enabled:
        trail_stops = [float(be_sl), float(targets[0]), float(targets[1])]
    else:
        trail_stops = [s, s, s]
    ladder = {
        "schema": "SM_SD_LADDER_V3",
        "entry": e,
        "effective_entry": e,
        "risk": risk,
        "direction": d,
        "original_sl": s,
        "current_sl": s,
        "targets": list(targets),
        "target_r": target_r,
        "weights": list(SM_EXIT_WEIGHTS),
        "trail_stops": trail_stops,
        "be_buffer_pct": SM_BE_BUFFER_PCT,
        "hit_index": 0,
        "realized_r": 0.0,
        "closed": False,
        "trigger_tf": tf,
        "reversal_monitor_tf": SM_REVERSAL_MONITOR_TF.get(tf, "15m"),
        "e2_filled": False,
        "e2_canceled": False,
        "filled_weight_frac": 1.0,
    }
    return ladder, sources, matched_rz


def compute_entry_plan(
    cohort: OpenCohort, direction: str, *, stop: float,
    live_price: float | None = None,
) -> dict[str, Any] | None:
    """Build a live-anchored 2-tranche entry plan with chase protection.

    - ``entry_1`` is anchored to ``live_price`` (so the chart tool & R:R reflect
      actual execution right now; falls back to ``cohort.planned_entry`` when no
      live price is supplied).
    - ``entry_2`` is placed at the best wallet extreme (lowest wallet in LONG,
      highest wallet in SHORT) strictly inside the stop cushion; if that extreme
      lies beyond ``stop``, the next safe wallet entry or a stop-safe pullback
      level is chosen instead.
    - Returns ``None`` when ``live_price`` has already run >6% past wallet avg.
    """
    d = str(direction or "").upper()
    has_live = live_price is not None and math.isfinite(float(live_price)) and float(live_price) > 0
    e1 = float(live_price) if has_live else float(cohort.planned_entry)
    s = float(stop)
    if e1 <= 0 or s <= 0:
        return None
    if (d == "LONG" and s >= e1) or (d == "SHORT" and s <= e1):
        return None
    risk = abs(e1 - s)
    wallet_low = float(cohort.entry_low or e1)
    wallet_high = float(cohort.entry_high or e1)
    wallet_mid = float(cohort.planned_entry or ((wallet_low + wallet_high) / 2.0))
    wallet_avg = float(cohort.average_entry or wallet_mid or e1)
    wallet_entries = [float(x) for x in (cohort.entries or ()) if float(x) > 0]

    drift_pct = ((e1 - wallet_avg) / wallet_avg) if d == "LONG" else ((wallet_avg - e1) / wallet_avg)
    if has_live and drift_pct > SM_MAX_CHASE_DRIFT_PCT:
        return None

    # Safe corridor strictly between E1 and SL with cushion on both sides.
    if d == "LONG":
        lo_safe = s + 0.22 * risk
        hi_safe = e1 - 0.15 * risk
        wallet_best = wallet_low
        beyond_stop = wallet_best < lo_safe
    else:
        lo_safe = e1 + 0.15 * risk
        hi_safe = s - 0.22 * risk
        wallet_best = wallet_high
        beyond_stop = wallet_best > hi_safe

    e2: float | None = None
    e2_source = "NONE"
    e2_clamped = False
    if lo_safe < hi_safe:
        if lo_safe <= wallet_best <= hi_safe:
            e2 = wallet_best
            e2_source = "WALLET_EXTREME"
        else:
            in_band = [p for p in (*wallet_entries, wallet_avg, wallet_mid)
                       if lo_safe <= p <= hi_safe]
            if in_band:
                e2 = min(in_band) if d == "LONG" else max(in_band)
                e2_source = "WALLET_IN_BAND"
            elif beyond_stop:
                e2 = (e1 - 0.55 * risk) if d == "LONG" else (e1 + 0.55 * risk)
                e2_source = "STOP_SAFE_PULLBACK"
                e2_clamped = True
            else:
                # Live price is already better than every cohort wallet.
                e2 = (e1 - 0.50 * risk) if d == "LONG" else (e1 + 0.50 * risk)
                e2_source = "STRUCTURAL_PULLBACK"

    if e2 is not None:
        too_close = abs(e1 - e2) / e1 < SM_MIN_ENTRY_SPLIT_PCT
        side_bad = (not (s < e2 < e1)) if d == "LONG" else (not (e1 < e2 < s))
        if too_close or side_bad:
            e2 = None
            e2_source = "NONE"
            e2_clamped = False

    if drift_pct <= -0.005:
        status = "BETTER_THAN_WALLETS"
        weights = (60, 40) if e2 is not None else (100, 0)
    elif drift_pct <= 0.005:
        status = "NEAR_LIVE"
        weights = (50, 50) if e2 is not None else (100, 0)
    elif drift_pct <= 0.025:
        status = "SPLIT_ENTRY"
        weights = (50, 50) if e2 is not None else (100, 0)
    else:
        status = "EXTENDED_PULLBACK"
        weights = (30, 70) if e2 is not None else (100, 0)

    blended = (weights[0] * e1 + weights[1] * float(e2)) / 100.0 if e2 is not None else e1
    return {
        "entry_1": float(e1),
        "entry_2": float(e2) if e2 is not None else None,
        "entry_2_source": e2_source,
        "entry_2_clamped_from_wallet": float(wallet_best) if e2_clamped else None,
        "weights": list(weights),
        "blended_entry": float(blended),
        "status": status,
        "drift_pct": round(float(drift_pct) * 100.0, 2),
        "live_anchored": bool(has_live),
        "wallet_avg": float(wallet_avg),
        "wallet_mid": float(wallet_mid),
        "wallet_low": float(wallet_low),
        "wallet_high": float(wallet_high),
    }


def _select_chart_render_zones(
    matched: list[dict[str, Any]], all_trigger: list[dict[str, Any]],
    *, direction: str, entry: float, stop: float, tp1: float = 0.0,
) -> list[dict[str, Any]]:
    """Keep up to 3 opposing S/D zones (matched or >=TP1) + 1 supporting zone."""
    d = str(direction or "").upper()
    opp_bias = "SUPPLY" if d == "LONG" else "DEMAND"
    sup_bias = "DEMAND" if d == "LONG" else "SUPPLY"
    seen: set[tuple[str, int, int]] = set()
    opp: list[dict[str, Any]] = []
    sup: list[dict[str, Any]] = []
    scale = max(float(entry), 1e-12)
    matched_ids = {id(z) for z in matched}

    def _key(z: Mapping[str, Any]) -> tuple[str, int, int]:
        return (str(z.get("kind") or ""),
                int(round(float(z.get("bottom") or 0) / scale * 1e4)),
                int(round(float(z.get("top") or 0) / scale * 1e4)))

    for z in (*matched, *all_trigger):
        if not isinstance(z, Mapping):
            continue
        k = _key(z)
        if k in seen:
            continue
        seen.add(k)
        zb = float(z.get("bottom") or 0)
        zt = float(z.get("top") or 0)
        bias = str(z.get("bias") or "").upper()
        if bias == opp_bias and ((d == "LONG" and zb > entry) or (d == "SHORT" and zt < entry)):
            if id(z) not in matched_ids and tp1 > 0:
                if (d == "LONG" and zt < tp1 * 0.995) or (d == "SHORT" and zb > tp1 * 1.005):
                    continue
            opp.append(dict(z))
        elif bias == sup_bias and abs(0.5 * (zb + zt) - stop) <= abs(entry - stop) * 1.6:
            sup.append(dict(z))
    return _json_safe(opp[:3] + sup[:1])


def _stamp_tool_anchors(candidate, frame, timeframe: str) -> None:
    """Lock timeframe-proportional tool width and confirmation bucket timestamp."""
    md = getattr(candidate, "metadata", None)
    if not isinstance(md, dict):
        md = {}
        candidate.metadata = md
    tf = str(timeframe or "1h").lower()
    md.setdefault("tool_width_bars", float(SM_TOOL_WIDTH_BARS_BY_TF.get(tf, 12.0)))
    md.setdefault("tool_geometry_schema", "CONFIRMATION_BUCKET_CANDLE_COUNT_V2")
    if frame is not None and len(frame) > 0 and "timestamp" in getattr(frame, "columns", ()):
        last_ts = str(frame["timestamp"].iloc[-1])
        md.setdefault("confirmed_at", last_ts)
        md.setdefault("tool_confirmation_ts", last_ts)
    try:
        from analysis.position_tool import ensure_tool_time_anchors
        ensure_tool_time_anchors(candidate)
    except Exception:
        pass


def adapt_candidate(candidate, cohort: OpenCohort, *, bundle=None,
                    trailing_stop_enabled: bool = True,
                    live_price: float | None = None,
                    stop_override: float | None = None,
                    stop_meta: Mapping[str, Any] | None = None,
                    precomputed_ladder: tuple | None = None,
                    cohort_style: str = "",
                    cohort_style_meta: Mapping[str, Any] | None = None) -> AggregateCandidate | None:
    """Anchor candidate to live 2-tranche entry, anti-hunt TF swing SL, and S/D TPs."""
    if candidate is None:
        return None
    direction = str(getattr(candidate, "direction", "") or "").upper()
    timeframe = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
    if direction != cohort.direction or timeframe not in SMART_MONEY_TIMEFRAMES:
        return None
    if str(getattr(candidate, "setup_code", "") or "").upper() != "ALBROX":
        return None

    has_live = live_price is not None and math.isfinite(float(live_price)) and float(live_price) > 0
    entry = float(live_price) if has_live else float(cohort.planned_entry)
    if entry <= 0:
        return None
    frame = bundle.get(timeframe) if (bundle is not None and hasattr(bundle, "get")) else None
    atr = _frame_atr(frame)
    _cmin, _cmax, hard_min, hard_max = SM_STOP_BANDS_BY_TF.get(
        timeframe, SM_STOP_BANDS_BY_TF["1h"])

    sl_info: dict[str, Any]
    if stop_override is not None and float(stop_override) > 0:
        stop = float(stop_override)
        sl_info = dict(stop_meta or {"source": "STRUCTURAL_SWING_CORE",
                                     "dist_pct": abs(entry - stop) / entry,
                                     "timeframe": timeframe})
    else:
        raw_stop = float(getattr(candidate, "sl", 0) or 0)
        raw_side_ok = (0 < raw_stop < entry) if direction == "LONG" else (raw_stop > entry)
        raw_pct = (abs(entry - raw_stop) / entry) if raw_side_ok else 0.0
        min_atr_ok = (atr <= 0) or ((abs(entry - raw_stop) / atr) >= SM_STOP_MIN_ATR_MULT)
        if raw_side_ok and min_atr_ok and hard_min <= raw_pct <= hard_max:
            stop = raw_stop
            sl_info = {"source": "DETECTOR_ALBROX", "dist_pct": raw_pct,
                       "stop": stop, "timeframe": timeframe}
        elif frame is not None and len(frame) >= 20:
            stop, sl_info = find_structural_stop(
                frame, entry, direction, atr=atr, timeframe=timeframe)
        elif raw_side_ok:
            clamped = min(hard_max, max(hard_min, raw_pct))
            stop = entry * (1.0 - clamped) if direction == "LONG" else entry * (1.0 + clamped)
            sl_info = {"source": "STRUCTURAL_BAND_CLAMPED", "dist_pct": clamped,
                       "stop": stop, "timeframe": timeframe}
        else:
            return None

    side_ok = (0 < stop < entry) if direction == "LONG" else (0 < entry < stop)
    if not side_ok:
        return None

    entry_plan = compute_entry_plan(
        cohort, direction, stop=stop, live_price=(entry if has_live else None))
    if entry_plan is None:
        return None

    if precomputed_ladder is not None:
        ladder, tp_sources, matched_rz, all_trig_rz = precomputed_ladder
        ladder = copy.deepcopy(ladder)
    else:
        e2_ref = entry_plan["entry_2"] or entry
        target_cands, all_trig_rz = collect_target_zones(
            bundle, timeframe, entry, direction, atr=atr,
            entry_low=min(entry, e2_ref), entry_high=max(entry, e2_ref))
        ladder, tp_sources, matched_rz = build_smart_money_ladder(
            entry, stop, direction, timeframe,
            target_candidates=target_cands, atr=atr,
            trailing_stop_enabled=trailing_stop_enabled)

    targets = tuple(float(value) for value in ladder.get("targets") or ())
    if len(targets) != 3:
        return None
    if direction == "LONG":
        side_targets = (entry < targets[0] < targets[1] < targets[2])
    else:
        side_targets = (entry > targets[0] > targets[1] > targets[2] > 0)
    if not side_targets:
        return None
    e2_val = entry_plan["entry_2"]
    ew_plan = list(entry_plan.get("weights") or ([50, 50] if e2_val is not None else [100]))
    ladder["entry_1"] = float(entry_plan["entry_1"])
    ladder["entry_2"] = float(e2_val) if e2_val is not None else None
    ladder["entry_weights"] = [float(x) for x in ew_plan[:2]]
    ladder["effective_entry"] = float(entry_plan["entry_1"])
    ladder["e2_filled"] = False
    ladder["e2_canceled"] = False
    ladder["filled_weight_frac"] = 1.0
    if not trailing_stop_enabled:
        ladder["current_sl"] = stop
        ladder["original_sl"] = stop
        ladder["trail_stops"] = [stop for _ in targets]

    try:
        candidate = copy.deepcopy(candidate)
    except Exception:
        return None
    ohlcv_source = str(
        ((getattr(bundle, "ticker", {}) or {}).get("source") or "OURBIT")).upper()
    if ohlcv_source not in {"OURBIT", "HYPERLIQUID"}:
        ohlcv_source = "OURBIT"
    req_style = str(cohort_style or "").upper()
    resolved_style = "SCALP" if (timeframe == "1h" and req_style != "SWING") else "SWING"
    if req_style == "SCALP" and timeframe in {"4h", "1d"}:
        resolved_style = "SWING"
    tier_counts = cohort.tier_counts_dict()
    tier_label = cohort_tier_label(tier_counts)
    raw_score = int(getattr(candidate, "score", 0) or 0)
    if raw_score <= 0 or raw_score > 10:
        candidate.score = int(_TIER_SCORE_10.get(tier_label, 8))
    candidate.style = resolved_style
    candidate.market = {"venue": ohlcv_source, "asset_class": "CRYPTO"}
    candidate.entry_zone_bottom = float(min(entry, e2_val) if e2_val is not None else entry)
    candidate.entry_zone_top = float(max(entry, e2_val) if e2_val is not None else entry)
    candidate.planned_entry = entry
    candidate.sl = stop
    candidate.tp1 = targets[0]
    candidate.tp2 = targets[-1]
    risk = abs(entry - stop)
    candidate.rr_tp1 = abs(targets[0] - entry) / risk
    candidate.rr_tp2 = abs(targets[-1] - entry) / risk
    candidate.status = "CONFIRMED"
    stop_atr_ratio = round(risk / atr, 2) if atr > 0 else 0.0
    render_zones = _select_chart_render_zones(
        matched_rz, all_trig_rz, direction=direction, entry=entry, stop=stop,
        tp1=float(targets[0]))
    mm_plan = compute_smart_money_mm(
        entry=entry, stop=stop, direction=direction,
        targets=targets, exit_weights=ladder.get("weights") or SM_EXIT_WEIGHTS,
        entry_weights=ew_plan, has_entry_2=(e2_val is not None),
        entry_2=(float(e2_val) if e2_val is not None else None),
        tier_label=tier_label, timeframe=timeframe,
    )

    metadata = getattr(candidate, "metadata", None)
    if not isinstance(metadata, dict):
        metadata = {}
    metadata.update({
        "smart_money_aggregate": True,
        "smart_money_aggregate_schema": "SM_ALBROX_AGGREGATE_V3",
        "smart_money_ohlcv_source": ohlcv_source,
        "aggregate_tier_label": tier_label,
        "aggregate_style": resolved_style,
        "aggregate_style_meta": _json_safe(dict(cohort_style_meta or {"style": resolved_style})),
        "aggregate_reversal_monitor_tf": SM_REVERSAL_MONITOR_TF.get(timeframe, "15m"),
        "smart_money_mm": _json_safe(mm_plan),
        "aggregate_entry_low": float(cohort.entry_low),
        "aggregate_entry_high": float(cohort.entry_high),
        "aggregate_planned_entry": entry,
        "aggregate_entry_1": float(entry_plan["entry_1"]),
        "aggregate_entry_2": entry_plan["entry_2"],
        "aggregate_entry_2_source": str(entry_plan["entry_2_source"]),
        "aggregate_entry_2_clamped_from_wallet": entry_plan["entry_2_clamped_from_wallet"],
        "aggregate_entry_weights": list(entry_plan["weights"]),
        "aggregate_entry_blended": float(entry_plan["blended_entry"]),
        "aggregate_entry_status": str(entry_plan["status"]),
        "aggregate_entry_drift_pct": float(entry_plan["drift_pct"]),
        "aggregate_live_anchored": bool(entry_plan["live_anchored"]),
        "aggregate_live_price": float(entry) if has_live else None,
        "aggregate_wallet_average_entry": float(entry_plan["wallet_avg"]),
        "aggregate_wallet_midpoint": float(entry_plan["wallet_mid"]),
        "aggregate_first_entry_anchor": float(cohort.first_entry_anchor),
        "aggregate_wallet_count": int(cohort.wallet_count),
        "aggregate_wallets": list(cohort.wallets),
        "aggregate_position_ids": list(cohort.position_ids),
        "aggregate_total_notional_usd": float(cohort.total_notional_usd),
        "aggregate_tier_counts": cohort.tier_counts_dict(),
        "aggregate_trailing_stop_enabled": bool(trailing_stop_enabled),
        "aggregate_entry_band_policy": "LIVE_TWO_TRANCHE_WITH_IMMUTABLE_COHORT_REF",
        "aggregate_stop_meta": _json_safe(sl_info),
        "aggregate_stop_pct": round(risk / entry * 100.0, 2),
        "aggregate_stop_atr_ratio": stop_atr_ratio,
        "aggregate_tp_sources": _json_safe(tp_sources),
        "trigger_timeframe": timeframe,
        "target_ladder": copy.deepcopy(ladder),
        "initial_sl": stop,
        "original_sl": stop,
    })
    metadata["render_zones"] = render_zones
    metadata["smart_money_zones_locked"] = True
    candidate.metadata = metadata
    _stamp_tool_anchors(candidate, frame, timeframe)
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


def _timeframe_structural_score(
    stop_source: str, stop_atr: float, zone_hits: int, timeframe: str, *,
    cohort_style: str = "", is_long_swing: bool = False,
    nearest_swing_pct: float = 0.0,
) -> float:
    """Objective fit score matching timeframe & style to anti-hunt TF stop bands."""
    src = str(stop_source or "")
    score = {
        "STRUCTURAL_SWING_CORE": 40.0,
        "STRUCTURAL_SWING_TOL": 28.0,
        "STRUCTURAL_MINOR_SWING": 16.0,
        "STRUCTURAL_BAND_CLAMPED": 0.0,
    }.get(src, 0.0)
    if stop_atr > 0:
        if 1.5 <= stop_atr <= 4.0:
            score += 25.0
        elif 1.2 <= stop_atr < 1.5 or 4.0 < stop_atr <= 6.0:
            score += 10.0
        elif stop_atr < 1.0:
            score -= 35.0
        elif stop_atr < 1.2:
            score -= 10.0
        else:
            score -= 15.0
    # Auto-promote SCALP 1H -> SWING 4H when nearest intact pivot is > 5.0%.
    if timeframe == "1h" and src == "STRUCTURAL_BAND_CLAMPED" and nearest_swing_pct > 5.0:
        score -= 22.0
    score += 8.0 * int(zone_hits)
    st = str(cohort_style or "").upper()
    if st == "SCALP":
        if timeframe == "1h":
            score += 18.0
        elif timeframe == "4h":
            score += 6.0
        else:
            score -= 12.0
    elif st == "SWING":
        if is_long_swing:
            if timeframe == "1d":
                score += 16.0
            elif timeframe == "4h":
                score += 14.0
        else:
            if timeframe == "4h":
                score += 18.0
            elif timeframe == "1d":
                score += 8.0
    else:
        if timeframe == "4h":
            score += 3.0
        elif timeframe == "1h":
            score += 2.0
    return score


def _build_structural_candidate(
    cohort: OpenCohort, bundle, *, trailing_stop_enabled: bool = True,
    live_price: float | None = None,
    wallet_profiles: Mapping[str, Mapping[str, Any]] | None = None,
) -> AggregateCandidate | None:
    """Build a wallet-confirmed structural plan (SL + 3 TPs) without ALBROX veto.

    Evaluates 1h/4h/1d objectively using TF-scoped anti-hunt stop bands
    (``SM_STOP_BANDS_BY_TF``), cohort ``SCALP``/``SWING`` alignment,
    ``stop/ATR >= 1.5``, decoupled S/D-snapped TP percentage bands, and
    auto-promotion from ``SCALP 1H`` to ``SWING 4H`` when nearest 1H pivot > 5%.
    """
    from analysis.models import SignalCandidate

    has_live = live_price is not None and math.isfinite(float(live_price)) and float(live_price) > 0
    entry = float(live_price) if has_live else float(cohort.planned_entry)
    direction = str(cohort.direction or "").upper()
    if entry <= 0 or direction not in {"LONG", "SHORT"}:
        return None
    if has_live:
        wallet_avg = float(cohort.average_entry or cohort.planned_entry or entry)
        drift = ((entry - wallet_avg) / wallet_avg) if direction == "LONG" else ((wallet_avg - entry) / wallet_avg)
        if drift > SM_MAX_CHASE_DRIFT_PCT:
            return None
    symbol = str(getattr(bundle, "symbol", "") or f"{cohort.asset.upper()}USDT")
    ohlcv_source = str(
        ((getattr(bundle, "ticker", {}) or {}).get("source") or "OURBIT")).upper()
    if ohlcv_source not in {"OURBIT", "HYPERLIQUID"}:
        ohlcv_source = "OURBIT"
    cohort_style, style_meta = classify_cohort_style(cohort, wallet_profiles)
    has_style_telemetry = int(style_meta.get("sample_wallets") or 0) > 0
    pref_style = cohort_style if has_style_telemetry else ""
    tier_label = cohort_tier_label(cohort.tier_counts_dict())
    base_score_10 = int(_TIER_SCORE_10.get(tier_label, 8))

    evaluated: list[dict[str, Any]] = []
    for tf in SMART_MONEY_TIMEFRAMES:
        frame = bundle.get(tf) if hasattr(bundle, "get") else None
        if frame is None or len(frame) < 20:
            continue
        atr = _frame_atr(frame)
        stop_val, sl_info = find_structural_stop(
            frame, entry, direction, atr=atr, timeframe=tf)
        risk = abs(entry - stop_val)
        if risk <= 0 or stop_val <= 0:
            continue
        e2_est = (entry - 0.55 * risk) if direction == "LONG" else (entry + 0.55 * risk)
        target_cands, all_trig_rz = collect_target_zones(
            bundle, tf, entry, direction, atr=atr,
            entry_low=min(entry, e2_est), entry_high=max(entry, e2_est))
        ladder, tp_sources, matched_rz = build_smart_money_ladder(
            entry, stop_val, direction, tf,
            target_candidates=target_cands, atr=atr,
            trailing_stop_enabled=trailing_stop_enabled)
        zone_hits = sum(1 for src in tp_sources if src.get("is_zone"))
        stop_atr = (risk / atr) if atr > 0 else 0.0
        near_pct = float(sl_info.get("nearest_swing_pct") or 0.0)
        base_score = _timeframe_structural_score(
            str(sl_info.get("source") or ""), stop_atr, zone_hits, tf,
            cohort_style=pref_style,
            is_long_swing=bool(style_meta.get("is_long_swing")),
            nearest_swing_pct=near_pct)
        evaluated.append({
            "tf": tf,
            "frame": frame,
            "atr": atr,
            "stop": stop_val,
            "sl_info": sl_info,
            "stop_atr": stop_atr,
            "zone_hits": zone_hits,
            "precomputed_ladder": (ladder, tp_sources, matched_rz, all_trig_rz),
            "base_score": base_score,
            "targets": ladder["targets"],
        })
    if not evaluated:
        return None

    evaluated.sort(key=lambda r: (r["base_score"], r["tf"] == "4h", r["tf"] == "1h"), reverse=True)
    shortlist = evaluated[:2]

    best_adapted: AggregateCandidate | None = None
    best_total = -1e9
    for row in shortlist:
        tf_name = row["tf"]
        stop_val = row["stop"]
        targets = row["targets"]
        risk = abs(entry - stop_val)
        tf_style = "SCALP" if (tf_name == "1h" and cohort_style == "SCALP") else (
            "SCALP" if (tf_name == "1h" and not has_style_telemetry) else "SWING")
        cand = SignalCandidate(
            signal_id=f"smagg-{cohort.signature[:12]}-{tf_name}",
            symbol=symbol, style=tf_style,
            setup_code="ALBROX", setup_name="Smart Money Cohort",
            strategy_fa="هم‌جهتی والت‌های هوشمند",
            direction=direction, score=base_score_10, status="CONFIRMED",
            entry_zone_bottom=float(cohort.entry_low),
            entry_zone_top=float(cohort.entry_high),
            planned_entry=entry, sl=stop_val,
            tp1=float(targets[0]), tp2=float(targets[-1]),
            rr_tp1=abs(float(targets[0]) - entry) / risk,
            rr_tp2=abs(float(targets[-1]) - entry) / risk,
            bias="BULLISH" if direction == "LONG" else "BEARISH",
            trigger_timeframe=tf_name,
            mandatory_gates={"wallet_cohort": True, "structure": True},
            market={"venue": ohlcv_source, "asset_class": "CRYPTO"},
            metadata={
                "pattern_type": "SMART_MONEY_STRUCTURAL",
                "albrox_pattern_detected": False,
                "analysis_mode": "STRUCTURAL_SWING_SD_V3",
            },
        )
        built = adapt_candidate(
            cand, cohort, bundle=bundle,
            trailing_stop_enabled=trailing_stop_enabled,
            live_price=(entry if has_live else None),
            stop_override=stop_val,
            stop_meta=row["sl_info"],
            precomputed_ladder=row["precomputed_ladder"],
            cohort_style=pref_style,
            cohort_style_meta=style_meta)
        if built is None:
            continue
        slug = attach_chart_geometry(
            built.candidate, row["frame"], timeframe=tf_name,
            replace_structural_label=True)
        pat_bonus = 0.0
        if slug:
            align = int(built.candidate.metadata.get("chart_pattern_alignment") or 0)
            pat_bonus = 15.0 if align > 0 else (8.0 if align == 0 else -10.0)
            built = AggregateCandidate(
                candidate=built.candidate, bundle=built.bundle,
                trigger_timeframe=built.trigger_timeframe,
                pattern_name=_candidate_pattern(built.candidate),
                stop_price=built.stop_price, targets=built.targets,
                ladder=built.ladder, score_key=built.score_key)
        total = row["base_score"] + pat_bonus
        row["total_score"] = round(total, 1)
        row["pattern_slug"] = slug or ""
        if total > best_total:
            best_total = total
            best_adapted = built
        # Fast-path: if #1 has a huge lead even before adding pattern bonus, skip #2.
        if (len(shortlist) > 1
                and row is shortlist[0]
                and (row["base_score"] + pat_bonus) >= shortlist[1]["base_score"] + 16.0):
            break

    if best_adapted is None:
        return None
    best_adapted.candidate.metadata["aggregate_selected_trigger_tf"] = best_adapted.trigger_timeframe
    best_adapted.candidate.metadata["aggregate_selection_policy"] = (
        "WALLET_CONFIRMED_STRUCTURAL_FALLBACK")
    best_adapted.candidate.metadata["albrox_pattern_detected"] = False
    best_adapted.candidate.metadata["aggregate_tf_scores"] = [
        {
            "tf": r["tf"],
            "stop_source": str(r["sl_info"].get("source") or ""),
            "stop_pct": round(float(r["sl_info"].get("dist_pct") or 0) * 100.0, 2),
            "stop_atr": round(float(r["stop_atr"]), 2),
            "zone_hits": int(r["zone_hits"]),
            "base_score": round(float(r["base_score"]), 1),
            "total_score": r.get("total_score"),
            "pattern": r.get("pattern_slug"),
        }
        for r in evaluated
    ]
    return best_adapted


def build_best_candidate(cohort: OpenCohort, *, bundle=None,
                         bundle_loader: Callable = fetch_smart_money_bundle,
                         detector: Callable | None = None,
                         trailing_stop_enabled: bool = True,
                         require_albrox_pattern: bool = False,
                         live_price: float | None = None,
                         wallet_profiles: Mapping[str, Mapping[str, Any]] | None = None
                         ) -> AggregateCandidate | None:
    """Analyze a wallet-confirmed cohort on 1h/4h/1d via ALBROX (no veto by default).

    Runs ALBROX on 1h/4h/1d and picks the strongest matching geometry when found.
    When ``require_albrox_pattern`` is False (default) and ALBROX emits no named
    pattern, falls back to ``_build_structural_candidate`` so 3+ same-direction
    qualified wallets produce live-anchored 2-tranche entries, a 1.5–3.5% swing
    SL, Supply/Demand-calibrated TPs, and a VIVA chart.
    """
    if bundle is None:
        try:
            bundle = bundle_loader(cohort.asset)
        except Exception:
            return None
    if bundle is None:
        return None
    if live_price is None:
        raw_lp = (getattr(bundle, "ticker", None) or {}).get("live_price")
        try:
            if raw_lp is not None and float(raw_lp) > 0:
                live_price = float(raw_lp)
        except (TypeError, ValueError):
            live_price = None
    if detector is None:
        from analysis.setups_experimental import detect_albrox
        detector = detect_albrox
    try:
        from analysis.setup_timeframes import smart_money_albrox_analysis_context
    except Exception:
        smart_money_albrox_analysis_context = None

    cohort_style, style_meta = classify_cohort_style(cohort, wallet_profiles)
    pref_style = cohort_style if int(style_meta.get("sample_wallets") or 0) > 0 else ""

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
                    trailing_stop_enabled=trailing_stop_enabled,
                    live_price=live_price,
                    cohort_style=pref_style,
                    cohort_style_meta=style_meta)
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
            cohort, bundle, trailing_stop_enabled=trailing_stop_enabled,
            live_price=live_price, wallet_profiles=wallet_profiles)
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


def _append_live_candle(frame, live_price: float, timeframe: str):
    """Append the forming (live) candle so tools anchor to the bar visible at
    SEND time (LIVE-CANDLE-TOOL-ANCHOR-1H). Pattern detection and geometry stay
    on the closed tape; only the rendered frame gains the live bar.
    Volume/turnover are zeroed — the forming bar's flow is not final yet.
    Implausible jumps (>35% from the last close) keep the closed tape."""
    try:
        import pandas as pd
        if frame is None or getattr(frame, "empty", True) or len(frame) < 2:
            return frame
        px = float(live_price or 0.0)
        if px <= 0:
            return frame
        last = frame.iloc[-1]
        last_close = float(last.get("close") or 0.0)
        if last_close <= 0 or abs(px - last_close) / last_close > 0.35:
            return frame
        step = _TF_MS_LOCAL.get(timeframe or "4h", 14_400_000)
        last_ts = last.get("timestamp")
        if isinstance(last_ts, bool):
            return frame
        if isinstance(last_ts, (int, float)):
            new_ts = int(last_ts) + int(step)
        else:
            new_ts = pd.Timestamp(last_ts) + pd.Timedelta(milliseconds=int(step))
        new_row = last.copy()
        new_row["timestamp"] = new_ts
        new_row["open"] = last_close
        new_row["high"] = max(last_close, px)
        new_row["low"] = min(last_close, px)
        new_row["close"] = px
        for zero_col in ("volume", "turnover", "taker_buy_volume",
                         "taker_buy_turnover", "count"):
            if zero_col in frame.columns:
                new_row[zero_col] = 0.0
        return pd.concat([frame, pd.DataFrame([new_row])], ignore_index=True)
    except Exception:
        return frame


def _ts_to_ms(value) -> int:
    """Epoch-ms for a frame timestamp (int-ms or pd.Timestamp spellings)."""
    try:
        import pandas as pd

        if isinstance(value, bool):
            return 0
        if isinstance(value, (int, float)):
            return int(value)
        return int(pd.Timestamp(value).value // 1_000_000)
    except Exception:
        return 0


def _append_real_forming(frame, row):
    """Append the venue's REAL forming candle (owner 2026-12-25 law).

    VSM/spot bundles carry ``forming_<tf>`` -- the exchange's own live
    candle -- and the chart must draw it verbatim so every candle,
    colour included, matches the exchange exactly.  The synthetic
    ``_append_live_candle`` remains the wallet-path fallback only.
    """
    try:
        import pandas as pd

        if frame is None or getattr(frame, "empty", True) or not row:
            return frame
        if float(row.get("close") or 0.0) <= 0:
            return frame
        row_ms = _ts_to_ms(row.get("timestamp"))
        last_ms = _ts_to_ms(frame["timestamp"].iloc[-1])
        if row_ms <= 0 or row_ms <= last_ms:
            return frame
        new = pd.DataFrame([dict(row)]).reindex(
            columns=list(frame.columns), fill_value=0.0)
        return pd.concat([frame, new], ignore_index=True)
    except Exception:
        return frame


def _render_append_candle(frame_in, live_px, timeframe, bundle):
    """Real forming candle when the bundle has one, else the legacy
    synthetic live candle (wallet path -- unchanged behaviour)."""
    forming = None
    try:
        forming = (bundle or {}).get(f"forming_{timeframe}")
    except Exception:
        forming = None
    if forming:
        out = _append_real_forming(frame_in, forming)
        if out is not frame_in and len(out) > len(frame_in):
            return out
    return _append_live_candle(frame_in, live_px, timeframe)


def render_viva_chart(aggregate: AggregateCandidate) -> bytes | None:
    """Use the canonical VIVA renderer with the chosen timeframe's closed tape."""
    frame = (aggregate.bundle.get(aggregate.trigger_timeframe)
             if aggregate.bundle is not None else None)
    if frame is None:
        return None
    try:
        from bot.messages_v7 import generate_chart
        live_px = 0.0
        try:
            tkr = aggregate.bundle.get("ticker")
            live_px = float((tkr or {}).get("live_price") or 0.0)
        except Exception:
            live_px = 0.0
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
        # LIVE-CANDLE-TOOL-ANCHOR-1H: append the forming bar AFTER geometry so
        # patterns stay on closed data while the drawn chart anchors tools to
        # the candle that is forming at send time.
        render_frame = _render_append_candle(
            frame_copy, live_px, aggregate.trigger_timeframe,
            aggregate.bundle)
        chart = generate_chart(render_frame, cand_copy,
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
            chart = generate_chart(
                _render_append_candle(frame.copy(deep=True), live_px,
                                      aggregate.trigger_timeframe,
                                      aggregate.bundle),
                plain_cand, confirmed=True, immutable_frame=True)
        return bytes(chart) if chart else None
    except Exception:
        logger.exception("smart_money_chart_render_failed symbol=%s tf=%s",
                         getattr(aggregate.candidate, "symbol", ""),
                         aggregate.trigger_timeframe)
        return None
    finally:
        try:
            import gc
            # Do not call plt.close("all"): viva-scanner shares this process
            # and generate_chart already closes its own Figure instance.
            gc.collect()
        except Exception:
            pass
