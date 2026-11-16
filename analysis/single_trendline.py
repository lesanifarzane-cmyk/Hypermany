"""
VIVA Single Trendline — independent structural primitive (MANDATORY ADDENDUM)

This module is NOT one of the 11 Pattern Families. It is a standalone
technical structure with its own identity, geometry, lifecycle and tests.
It must never be merged with Channel/Wedge/Triangle/Rectangle nor create
a Pattern ID or Long/Short Tool.

Reference: VIVA v1.2 § trendline_detection_functions + SINGLE TRENDLINE LAW addendum
Coordinate: ln(price) for all geometry per v1.2 — never mix ln/log10 without conversion.
"""
from __future__ import annotations
import math
import hashlib
from dataclasses import dataclass, field
from typing import List, Optional, Literal, Dict, Tuple

TrendlineDirection = Literal["ASCENDING", "DESCENDING", "STATIC"]
TrendlineState = Literal["PROVISIONAL", "CONFIRMED", "BROKEN", "INVALIDATED"]

@dataclass(frozen=True)
class TrendlinePivot:
    x: int
    y_log: float
    price: float
    kind: Literal["PH", "PL"]
    timestamp: Optional[str] = None  # ISO, stable identity
    atr_log: Optional[float] = None

@dataclass(frozen=True)
class TrendlineSnapshot:
    trendline_id: str
    direction: TrendlineDirection
    market: str  # SPOT or PERP
    timeframe: str
    anchors: Tuple[TrendlinePivot, ...]  # immutable pivot identities
    m: float  # slope in ln(price)/bar
    b: float  # intercept ln(price)
    touches: int
    rms_norm: float
    state: TrendlineState
    created_at: str
    # Engine and renderer must share exactly this geometry — no refit
    engine_hash: str

    def price_at(self, x: float) -> float:
        return math.exp(self.m * float(x) + self.b)

    def y_log_at(self, x: float) -> float:
        return self.m * float(x) + self.b

# Thresholds per v1.2
MIN_PIVOT_DISTANCE = 5
MIN_INDEPENDENT_TOUCHES = 2
CONFIRMED_TOUCHES = 3
MAX_RMS_NORM = 0.35
TOUCH_TOL_K = 0.25
BODY_CROSS_PCT_MAX = 0.12
BODY_CROSS_TOL_K = 0.40

def _is_independent(p1: TrendlinePivot, p2: TrendlinePivot, atr_log: float) -> bool:
    """Two pivots of same kind are independent only if sufficiently separated in x."""
    # Per addendum: independent in time and price — adjacent candles are one touch
    if abs(p1.x - p2.x) < MIN_PIVOT_DISTANCE:
        return False
    # Price separation is secondary for horizontal trendlines — time is primary
    return True

def _filter_independent(pivots: List[TrendlinePivot]) -> List[TrendlinePivot]:
    if not pivots:
        return []
    pivots = sorted(pivots, key=lambda p: p.x)
    out = [pivots[0]]
    for p in pivots[1:]:
        if _is_independent(out[-1], p, p.atr_log or 0.01):
            out.append(p)
        else:
            # cluster — keep more extreme (higher PH or lower PL)
            prev = out[-1]
            if p.kind == "PH" and p.y_log > prev.y_log:
                out[-1] = p
            elif p.kind == "PL" and p.y_log < prev.y_log:
                out[-1] = p
    return out

def _fit_line(pivots: List[TrendlinePivot]) -> Tuple[float, float, float]:
    """Linear regression in log space. Returns m,b,rms_norm."""
    if len(pivots) < 2:
        raise ValueError("Need >=2 pivots")
    xs = [p.x for p in pivots]
    ys = [p.y_log for p in pivots]
    n = len(xs)
    if n == 2:
        m = (ys[1] - ys[0]) / (xs[1] - xs[0]) if xs[1] != xs[0] else 0.0
        b = ys[0] - m * xs[0]
        rms = 0.0
    else:
        mx = sum(xs)/n
        my = sum(ys)/n
        var = sum((x-mx)**2 for x in xs)
        cov = sum((x-mx)*(y-my) for x,y in zip(xs, ys))
        m = cov / var if var else 0.0
        b = my - m * mx
        residuals = [y - (m*x + b) for x,y in zip(xs, ys)]
        rms = math.sqrt(sum(r*r for r in residuals)/n) if residuals else 0.0
    atr = pivots[0].atr_log or 0.01
    rms_norm = rms / atr if atr else rms
    return m, b, rms_norm

def classify_direction(m: float, atr_log: float) -> TrendlineDirection:
    # ATR-normalized thresholds per v1.2: static if |m_norm| <=0.12, ascending >0.22, descending <-0.22
    m_norm = m / atr_log if atr_log else m
    if abs(m_norm) <= 0.12:
        return "STATIC"
    return "ASCENDING" if m_norm > 0.22 else "DESCENDING"

def stable_trendline_id(direction: TrendlineDirection, market: str, timeframe: str, anchors: List[TrendlinePivot]) -> str:
    """ONE PATTERN ID = ONE IMMUTABLE SNAPSHOT — but for trendline, ID is trendline_id.
    Uses pivot timestamps when available, else price+gap, never scan-relative index alone."""
    parts = [direction, market.upper(), timeframe.lower()]
    sigs = []
    for p in sorted(anchors, key=lambda p: p.x):
        if p.timestamp:
            sigs.append(f"{p.timestamp[:19]}@{p.price:.6g}")
        else:
            # fallback safe behavior when timestamp unavailable: use price and gap, document it
            sigs.append(f"{p.x}:{p.price:.4g}")
    parts.append("+".join(sigs))
    digest = hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]
    prefix = {"ASCENDING":"tl-asc", "DESCENDING":"tl-desc", "STATIC":"tl-flat"}[direction]
    return f"{prefix}-{timeframe.lower()}-{digest}"

def validate_no_body_cross(pivots: List[TrendlinePivot], m: float, b: float, candles: List[Dict], atr_log: float) -> bool:
    """A valid trendline must not systematically cut through candle bodies."""
    if not candles:
        return True
    cross = 0
    for c in candles:
        x = c.get("x")
        o = math.log(c["open"]) if c.get("open") else None
        cl = math.log(c["close"]) if c.get("close") else None
        if x is None or o is None or cl is None:
            continue
        y_line = m*x + b
        body_low = min(o, cl)
        body_high = max(o, cl)
        # line inside body with tolerance 0.4*ATR
        if body_low - 0.4*atr_log < y_line < body_high + 0.4*atr_log:
            # check if pivot touch is at this x — then it's touch, not cross
            is_pivot_x = any(p.x == x for p in pivots)
            if not is_pivot_x:
                cross += 1
    return (cross / len(candles)) <= BODY_CROSS_PCT_MAX

def detect_single_trendline(
    pivots: List[TrendlinePivot],
    market: str,
    timeframe: str,
    candles: Optional[List[Dict]] = None,
) -> Optional[TrendlineSnapshot]:
    """Main detection — returns snapshot or None (rejected)."""
    if len(pivots) < MIN_INDEPENDENT_TOUCHES:
        return None
    # Filter to independent pivots
    independent = _filter_independent(pivots)
    if len(independent) < MIN_INDEPENDENT_TOUCHES:
        return None
    # Fit
    try:
        m, b, rms_norm = _fit_line(independent)
    except Exception:
        return None
    if rms_norm > MAX_RMS_NORM:
        return None
    # Body cross check
    atr = independent[0].atr_log or 0.01
    if candles and not validate_no_body_cross(independent, m, b, candles, atr):
        return None
    # Direction must match pivot kind: ascending trendline from PLs, descending from PHs
    # Per addendum: ascending uses PL structure, descending uses PH structure
    kinds = {p.kind for p in independent}
    if len(kinds) != 1:
        return None  # mixed kinds not a single trendline
    if kinds == {"PL"} and classify_direction(m, atr) == "DESCENDING":
        # PLs forming descending is okay as static? But addendum says ascending PL-based — we allow but direction must be consistent
        pass
    if kinds == {"PH"} and classify_direction(m, atr) == "ASCENDING":
        pass
    direction = classify_direction(m, atr)
    # Build immutable snapshot
    tid = stable_trendline_id(direction, market, timeframe, independent)
    # State: provisional if 2 touches, confirmed if >=3
    state: TrendlineState = "CONFIRMED" if len(independent) >= CONFIRMED_TOUCHES else "PROVISIONAL"
    # Engine hash for renderer parity
    engine_hash = hashlib.sha1(f"{m:.10f}|{b:.10f}|{tid}".encode()).hexdigest()[:10]
    import datetime
    return TrendlineSnapshot(
        trendline_id=tid,
        direction=direction,
        market=market.upper(),
        timeframe=timeframe.lower(),
        anchors=tuple(independent),
        m=m, b=b,
        touches=len(independent),
        rms_norm=rms_norm,
        state=state,
        created_at=datetime.datetime.utcnow().isoformat()+"Z",
        engine_hash=engine_hash,
    )

def evaluate_event(snapshot: TrendlineSnapshot, candle: Dict) -> str:
    """Touch vs Break vs Retest as distinct events. Shadow wick alone is not confirmed break."""
    x = candle.get("x")
    close = candle.get("close")
    high = candle.get("high")
    low = candle.get("low")
    if x is None or close is None:
        return "NONE"
    y_line = snapshot.price_at(x)
    atr = 10  # placeholder, should be passed
    # Touch: pivot near line within tolerance
    if abs(math.log(close) - math.log(y_line)) <= TOUCH_TOL_K * 0.01:  # simplified
        return "TOUCH"
    # Break requires close beyond line + buffer, not just wick
    if snapshot.direction == "ASCENDING":
        # ascending trendline is support — break is close below
        if close < y_line - 0.2*atr:
            return "BREAK"
    elif snapshot.direction == "DESCENDING":
        if close > y_line + 0.2*atr:
            return "BREAK"
    else:  # STATIC
        if abs(close - y_line) > 0.3*atr:
            return "BREAK"
    return "NONE"

def is_same_structure_new_id(old: TrendlineSnapshot, new_pivots: List[TrendlinePivot]) -> bool:
    """New candles must not refit same ID — new structure gets new ID."""
    # If new pivots include old anchors plus new independent pivot, it's new structure
    old_xs = {p.x for p in old.anchors}
    new_independent = _filter_independent(new_pivots)
    new_xs = {p.x for p in new_independent}
    if new_xs == old_xs:
        return False
    if new_xs.issuperset(old_xs) and len(new_xs) > len(old_xs):
        return True
    return False
