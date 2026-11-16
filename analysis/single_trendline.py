"""
VIVA Single Trendline — independent structural primitive.

This module is NOT one of the 11 Pattern Families. It is a standalone
technical structure with its own identity, geometry, lifecycle and tests.
It must never be merged with Channel/Wedge/Triangle/Rectangle nor create
a Pattern ID or Long/Short Tool.

Geometry is linear in ln(price): price(x) = exp(m*x + b).
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median
from typing import Dict, List, Literal, Optional, Tuple

TrendlineDirection = Literal["ASCENDING", "DESCENDING", "STATIC"]
TrendlineState = Literal["PROVISIONAL", "CONFIRMED", "BROKEN", "INVALIDATED"]

MIN_PIVOT_DISTANCE = 5
MIN_INDEPENDENT_TOUCHES = 2
CONFIRMED_TOUCHES = 3
MAX_RMS_NORM = 0.35
TOUCH_TOL_ATR = 0.25
BREAK_BUFFER_ATR = 0.20
BODY_CROSS_PCT_MAX = 0.12
BODY_CROSS_TOL_ATR = 0.40
STATIC_SLOPE_NORM = 0.12
DIRECTION_SLOPE_NORM = 0.22


@dataclass(frozen=True)
class TrendlinePivot:
    x: int
    y_log: float
    price: float
    kind: Literal["PH", "PL"]
    timestamp: Optional[str] = None
    atr_log: Optional[float] = None


@dataclass(frozen=True)
class TrendlineSnapshot:
    trendline_id: str
    direction: TrendlineDirection
    market: str
    timeframe: str
    anchors: Tuple[TrendlinePivot, ...]
    m: float
    b: float
    touches: int
    rms_norm: float
    state: TrendlineState
    created_at: str
    engine_hash: str

    def price_at(self, x: float) -> float:
        return math.exp(self.m * float(x) + self.b)

    def y_log_at(self, x: float) -> float:
        return self.m * float(x) + self.b


def _finite_positive(value) -> bool:
    try:
        value = float(value)
        return math.isfinite(value) and value > 0
    except (TypeError, ValueError):
        return False


def _valid_pivot(pivot: TrendlinePivot) -> bool:
    try:
        return (
            pivot.kind in ("PH", "PL")
            and math.isfinite(float(pivot.x))
            and math.isfinite(float(pivot.y_log))
            and _finite_positive(pivot.price)
            and math.isclose(math.log(float(pivot.price)), float(pivot.y_log),
                             rel_tol=1e-7, abs_tol=1e-7)
        )
    except (TypeError, ValueError, OverflowError):
        return False


def _pivot_atr_log(pivots: List[TrendlinePivot]) -> float:
    values = []
    for pivot in pivots:
        try:
            value = float(pivot.atr_log or 0)
            if math.isfinite(value) and value > 0:
                values.append(value)
        except (TypeError, ValueError):
            continue
    return median(values) if values else 0.0


def _is_independent(p1: TrendlinePivot, p2: TrendlinePivot) -> bool:
    return p1.kind == p2.kind and abs(int(p1.x) - int(p2.x)) >= MIN_PIVOT_DISTANCE


def _filter_independent(pivots: List[TrendlinePivot]) -> List[TrendlinePivot]:
    valid = [p for p in (pivots or []) if _valid_pivot(p)]
    if not valid:
        return []
    kinds = {p.kind for p in valid}
    if len(kinds) != 1:
        return []
    ordered = sorted(valid, key=lambda p: int(p.x))
    out = [ordered[0]]
    for pivot in ordered[1:]:
        if _is_independent(out[-1], pivot):
            out.append(pivot)
            continue
        previous = out[-1]
        if pivot.kind == "PH" and pivot.y_log > previous.y_log:
            out[-1] = pivot
        elif pivot.kind == "PL" and pivot.y_log < previous.y_log:
            out[-1] = pivot
    return out


def _fit_line(pivots: List[TrendlinePivot]) -> Tuple[float, float, float]:
    """Fit in ln(price); return slope, intercept and ATR-normalized RMS."""
    if len(pivots) < 2:
        raise ValueError("Need at least two independent pivots")
    xs = [float(p.x) for p in pivots]
    ys = [float(p.y_log) for p in pivots]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    variance_x = sum((x - mean_x) ** 2 for x in xs)
    if variance_x <= 0:
        raise ValueError("Pivot x coordinates must be distinct")
    slope = sum((x - mean_x) * (y - mean_y)
                for x, y in zip(xs, ys)) / variance_x
    intercept = mean_y - slope * mean_x
    residuals = [y - (slope * x + intercept) for x, y in zip(xs, ys)]
    rms = math.sqrt(sum(r * r for r in residuals) / n)
    atr_log = _pivot_atr_log(pivots)
    rms_norm = rms / atr_log if atr_log > 0 else (0.0 if rms <= 1e-12 else math.inf)
    return slope, intercept, rms_norm


def classify_direction(m: float, atr_log: float) -> Optional[TrendlineDirection]:
    """Return None in the intentional dead-band; never mislabel weak rise as fall."""
    try:
        slope = float(m)
        atr_value = float(atr_log)
        if not math.isfinite(slope) or not math.isfinite(atr_value) or atr_value <= 0:
            return None
        slope_norm = slope / atr_value
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if not math.isfinite(slope_norm):
        return None
    if abs(slope_norm) <= STATIC_SLOPE_NORM:
        return "STATIC"
    if slope_norm >= DIRECTION_SLOPE_NORM:
        return "ASCENDING"
    if slope_norm <= -DIRECTION_SLOPE_NORM:
        return "DESCENDING"
    return None


def stable_trendline_id(
    direction: TrendlineDirection,
    market: str,
    timeframe: str,
    anchors: List[TrendlinePivot],
) -> str:
    """Stable identity from market, TF and immutable pivot provenance."""
    parts = [str(direction), str(market).upper(), str(timeframe).lower()]
    signatures = []
    for pivot in sorted(anchors, key=lambda p: p.x):
        if pivot.timestamp:
            signatures.append(f"{pivot.timestamp[:19]}@{pivot.price:.10g}")
        else:
            signatures.append(f"{pivot.x}:{pivot.price:.10g}:{pivot.kind}")
    parts.append("+".join(signatures))
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]
    prefix = {"ASCENDING": "tl-asc", "DESCENDING": "tl-desc", "STATIC": "tl-flat"}[direction]
    return f"{prefix}-{str(timeframe).lower()}-{digest}"


def validate_no_body_cross(
    pivots: List[TrendlinePivot],
    m: float,
    b: float,
    candles: List[Dict],
    atr_log: float,
) -> bool:
    """Reject lines that run through candle bodies across too much of the sample."""
    if not candles:
        return True
    valid_rows = 0
    crossed_rows = 0
    pivot_xs = {int(p.x) for p in (pivots or []) if _valid_pivot(p)}
    tolerance = max(0.0, float(atr_log or 0.0)) * BODY_CROSS_TOL_ATR
    for candle in candles:
        try:
            x = int(candle["x"])
            open_price = float(candle["open"])
            close_price = float(candle["close"])
            if not (_finite_positive(open_price) and _finite_positive(close_price)):
                continue
            valid_rows += 1
            if x in pivot_xs:
                continue
            line_y = float(m) * x + float(b)
            body_low = min(math.log(open_price), math.log(close_price))
            body_high = max(math.log(open_price), math.log(close_price))
            if body_low - tolerance <= line_y <= body_high + tolerance:
                crossed_rows += 1
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if valid_rows == 0:
        return False
    return (crossed_rows / valid_rows) <= BODY_CROSS_PCT_MAX


def detect_single_trendline(
    pivots: List[TrendlinePivot],
    market: str,
    timeframe: str,
    candles: Optional[List[Dict]] = None,
) -> Optional[TrendlineSnapshot]:
    """Create an immutable provisional (2-touch) or confirmed (3-touch) snapshot."""
    market_key = str(market or "").upper()
    timeframe_key = str(timeframe or "").strip().lower()
    if market_key not in {"SPOT", "PERP"} or not timeframe_key:
        return None
    independent = _filter_independent(pivots)
    if len(independent) < MIN_INDEPENDENT_TOUCHES:
        return None
    try:
        m, b, rms_norm = _fit_line(independent)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(rms_norm) or rms_norm > MAX_RMS_NORM:
        return None
    atr_log = _pivot_atr_log(independent)
    # Slope and residual thresholds are ATR-normalized; without a real ATR
    # the engine cannot classify direction or quality in comparable units.
    if not math.isfinite(atr_log) or atr_log <= 0:
        return None
    direction = classify_direction(m, atr_log)
    if direction is None:
        return None
    pivot_kind = independent[0].kind
    if (pivot_kind == "PL" and direction == "DESCENDING") or (
        pivot_kind == "PH" and direction == "ASCENDING"
    ):
        return None
    if candles and not validate_no_body_cross(independent, m, b, candles, atr_log):
        return None

    trendline_id = stable_trendline_id(direction, market_key, timeframe_key, independent)
    state: TrendlineState = (
        "CONFIRMED" if len(independent) >= CONFIRMED_TOUCHES else "PROVISIONAL"
    )
    engine_hash = hashlib.sha1(
        f"{m:.12f}|{b:.12f}|{trendline_id}".encode("utf-8")
    ).hexdigest()[:12]
    created_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return TrendlineSnapshot(
        trendline_id=trendline_id,
        direction=direction,
        market=market_key,
        timeframe=timeframe_key,
        anchors=tuple(independent),
        m=m,
        b=b,
        touches=len(independent),
        rms_norm=rms_norm,
        state=state,
        created_at=created_at,
        engine_hash=engine_hash,
    )


def _event_atr_price(snapshot: TrendlineSnapshot, candle: Dict, line_price: float,
                     atr: Optional[float]) -> float:
    """Resolve ATR in price units; no hard-coded price-unit placeholder."""
    candidates = [atr, candle.get("atr"), candle.get("atr_price")]
    for candidate in candidates:
        if _finite_positive(candidate):
            return float(candidate)
    try:
        atr_log = float(candle.get("atr_log") or 0)
        if math.isfinite(atr_log) and atr_log > 0:
            return line_price * math.expm1(atr_log)
    except (TypeError, ValueError, OverflowError):
        pass
    anchor_atr_log = _pivot_atr_log(list(snapshot.anchors))
    return line_price * math.expm1(anchor_atr_log) if anchor_atr_log > 0 else 0.0


def evaluate_event(
    snapshot: TrendlineSnapshot,
    candle: Dict,
    atr: Optional[float] = None,
) -> str:
    """Close-confirmed touch/break. Wick-only excursions never trigger BREAK.

    ATR may be supplied in price units, read from candle['atr'/'atr_price'], or
    derived from the snapshot's ln-price ATR. If no valid ATR exists, fail closed.
    """
    try:
        x = candle.get("x")
        close = float(candle.get("close") or 0)
        if x is None or not _finite_positive(close):
            return "NONE"
        line_price = snapshot.price_at(float(x))
        if not _finite_positive(line_price):
            return "NONE"
        atr_price = _event_atr_price(snapshot, candle, line_price, atr)
        if not _finite_positive(atr_price):
            return "NONE"
        distance = close - line_price
        if abs(distance) <= TOUCH_TOL_ATR * atr_price:
            return "TOUCH"
        if snapshot.direction == "ASCENDING" and distance < -BREAK_BUFFER_ATR * atr_price:
            return "BREAK"
        if snapshot.direction == "DESCENDING" and distance > BREAK_BUFFER_ATR * atr_price:
            return "BREAK"
        if snapshot.direction == "STATIC" and abs(distance) > 0.30 * atr_price:
            return "BREAK"
        return "NONE"
    except (TypeError, ValueError, OverflowError):
        return "NONE"


def is_same_structure_new_id(
    old: TrendlineSnapshot,
    new_pivots: List[TrendlinePivot],
) -> bool:
    """An appended independent anchor denotes a new structure, never a refit."""
    old_keys = {(p.timestamp, p.x, p.price, p.kind) for p in old.anchors}
    new_independent = _filter_independent(new_pivots)
    new_keys = {(p.timestamp, p.x, p.price, p.kind) for p in new_independent}
    return bool(old_keys and new_keys.issuperset(old_keys) and len(new_keys) > len(old_keys))
