#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VIVA Signals Pro - Independent Mathematical Design
11 Active Chart Patterns - Reference Implementation (DESIGN-ONLY, NOT for production push)

This file is a rigorous, implementation-ready mathematical specification in Python.
It respects the MISSION constraints:
 - No repo modified, no deploy, no DB mutated.
 - Single consistent coordinate: ln(price) for ALL geometry.
 - 2 touches = CANDIDATE, 3 touches = CONFIRMED (per boundary).
 - Trendline detectors (ascending/descending/static) included with ATR-normalized thresholds.
 - Priority: PATTERN_FIRST → SINGLE_TRENDLINE_FALLBACK (prevents false naming & responsibility evasion).

Usage:
  python3 VIVA_11_Patterns_Mathematical_Design.py  # runs self-tests
  import as module for inspection.

Author: Independent Mathematical Design Authority
Date: 2026-11-12
Version: 1.0.0-canonical-design
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Tuple, Dict, Literal
from enum import Enum

# ──────────────────────────────────────────────────────────────────────────────
# 0. Constants & Thresholds (Proposed engineering thresholds - Require calibration)
# ──────────────────────────────────────────────────────────────────────────────
EPS_STATIC = 0.00018      # log_price/bar - below => static (horizontal)
EPS_TREND = 0.00035       # log_price/bar - above => trending
PARALLEL_EPS = 0.00030     # |m_u - m_l| for parallel
CONVERGENCE_EPS = 0.00040  # |dW| for converging/diverging
DIVERGENCE_EPS = 0.00040
TOUCH_TOL = 0.25          # * ATR_log
BUFFER_K = 0.20           # * ATR_log for breakout buffer
MIN_PIVOT_DISTANCE_FRAC = 0.08
MIN_PIVOT_DISTANCE_ABS = 5
NOISE_EPS_K = 0.15        # * ATR for price separation of pivots
RMS_NORM_MAX = 0.35
RMS_NORM_MAX_RECT = 0.22
MAX_RESID_NORM = 0.60
BODY_CROSS_PCT_MAX = 0.12

PatternState = Literal["FORMING","CANDIDATE","CONFIRMED","BREAKOUT_PENDING","BREAKOUT_CONFIRMED","INVALIDATED","EXPIRED"]
PatternType = Literal[
    "FALLING_WEDGE","RISING_WEDGE","ASC_TRIANGLE","DESC_TRIANGLE","SYM_TRIANGLE",
    "BULL_RECT","BEAR_RECT","ASC_CHANNEL","DESC_CHANNEL","ASC_BROADENING","DESC_BROADENING",
    "NONE"
]

# ──────────────────────────────────────────────────────────────────────────────
# 0b. Calibration helper - raw vs ATR-normalized thresholds
# Tip: در تایم‌فریم‌های با ATR_log بزرگ (مثل کریپتو پرنوسان 0.03)، آستانه raw کوچکتر
#      ممکن است سختگیرانه‌تر از ATR-normalized شود. برای پایداری، classify_slope
#      هر دو را با OR بررسی می‌کند: اگر هرکدام trending را نشان دهد، trending است.
# ──────────────────────────────────────────────────────────────────────────────
def _slope_is_static_raw_or_norm(m: float, atr_mean: Optional[float]) -> bool:
    raw_static = abs(m) <= EPS_STATIC
    if atr_mean and atr_mean > 0:
        norm_static = abs(m/atr_mean) <= 0.12
        # محافظه‌کارانه: فقط اگر هر دو static باشند، static است
        return raw_static and norm_static
    return raw_static

def _slope_is_ascending_raw_or_norm(m: float, atr_mean: Optional[float]) -> bool:
    raw = m > EPS_TREND
    if atr_mean and atr_mean > 0:
        norm = (m/atr_mean) > 0.22
        return raw or norm
    return raw

def _slope_is_descending_raw_or_norm(m: float, atr_mean: Optional[float]) -> bool:
    raw = m < -EPS_TREND
    if atr_mean and atr_mean > 0:
        norm = (m/atr_mean) < -0.22
        return raw or norm
    return raw

# ──────────────────────────────────────────────────────────────────────────────
# 1. Mathematical Foundation: Log transform, ATR, Pivots
# ──────────────────────────────────────────────────────────────────────────────

def to_log_price(price: float) -> float:
    """log_price = ln(price) - single consistent coordinate"""
    return math.log(price)

def from_log_price(y_log: float) -> float:
    return math.exp(y_log)

def compute_atr_log(h_log: List[float], l_log: List[float], close_log: List[float], period: int = 14) -> List[float]:
    """ATR in log space"""
    n = len(close_log)
    tr = [0.0]*n
    for i in range(n):
        if i == 0:
            tr[i] = h_log[i] - l_log[i]
        else:
            tr[i] = max(
                h_log[i] - l_log[i],
                abs(h_log[i] - close_log[i-1]),
                abs(l_log[i] - close_log[i-1])
            )
    atr = [0.0]*n
    for i in range(n):
        if i < period:
            atr[i] = sum(tr[:i+1])/(i+1)
        else:
            atr[i] = (atr[i-1]*(period-1) + tr[i])/period
    return atr

@dataclass
class Pivot:
    x: int
    y_log: float
    price: float
    kind: Literal["PH","PL"]
    confirmed: bool = False
    independent: bool = True

def detect_pivots(h_log: List[float], l_log: List[float], W: int = 2) -> Tuple[List[Pivot], List[Pivot]]:
    """Pivot High/Low with confirmation (non-repainting). Returns confirmed pivots only."""
    n = len(h_log)
    ph: List[Pivot] = []
    pl: List[Pivot] = []
    for i in range(W, n-W):
        # Pivot High
        is_ph = all(h_log[i] > h_log[i-k] for k in range(1, W+1)) and all(h_log[i] > h_log[i+k] for k in range(1, W+1))
        if is_ph:
            ph.append(Pivot(x=i, y_log=h_log[i], price=from_log_price(h_log[i]), kind="PH", confirmed=True))
        is_pl = all(l_log[i] < l_log[i-k] for k in range(1, W+1)) and all(l_log[i] < l_log[i+k] for k in range(1, W+1))
        if is_pl:
            pl.append(Pivot(x=i, y_log=l_log[i], price=from_log_price(l_log[i]), kind="PL", confirmed=True))
    return ph, pl

def filter_independent_pivots(pivots: List[Pivot], atr_log: List[float], window_len: int) -> List[Pivot]:
    """Two pivots of same kind are independent if separated in x and y beyond noise."""
    if not pivots:
        return []
    pivots_sorted = sorted(pivots, key=lambda p: p.x)
    min_dist = max(MIN_PIVOT_DISTANCE_ABS, math.ceil(MIN_PIVOT_DISTANCE_FRAC * window_len))
    filtered: List[Pivot] = []
    for p in pivots_sorted:
        if not filtered:
            filtered.append(p)
            continue
        prev = filtered[-1]
        x_sep = abs(p.x - prev.x)
        atr_mid = atr_log[(p.x + prev.x)//2] if 0 <= (p.x+prev.x)//2 < len(atr_log) else atr_log[p.x]
        y_sep = abs(p.y_log - prev.y_log)
        if x_sep < min_dist or y_sep < NOISE_EPS_K * atr_mid:
            # cluster: keep more extreme
            if p.kind == "PH":
                if p.y_log > prev.y_log:
                    filtered[-1] = p
            else:
                if p.y_log < prev.y_log:
                    filtered[-1] = p
            # mark as not independent
            p.independent = False
        else:
            filtered.append(p)
    return filtered

# ──────────────────────────────────────────────────────────────────────────────
# 2. Boundary Construction: line fit, residuals, touches
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class Line:
    m: float  # slope log_price/bar
    b: float  # intercept
    pivots: List[Pivot] = field(default_factory=list)
    rms_norm: float = 0.0
    max_resid_norm: float = 0.0

    def y_at(self, x: int) -> float:
        return self.m * x + self.b

def fit_line(pivots: List[Pivot]) -> Optional[Line]:
    """Fit line in log space: exact for 2, regression for >=3"""
    if len(pivots) < 2:
        return None
    xs = [p.x for p in pivots]
    ys = [p.y_log for p in pivots]
    if len(pivots) == 2:
        x1, y1 = xs[0], ys[0]
        x2, y2 = xs[1], ys[1]
        m = (y2 - y1) / (x2 - x1) if x2 != x1 else 0.0
        b = y1 - m * x1
    else:
        mean_x = sum(xs)/len(xs)
        mean_y = sum(ys)/len(ys)
        cov = sum((x - mean_x)*(y - mean_y) for x,y in zip(xs,ys))
        var = sum((x - mean_x)**2 for x in xs)
        m = cov / var if var != 0 else 0.0
        b = mean_y - m * mean_x
    line = Line(m=m, b=b, pivots=pivots)
    return line

def compute_residuals(line: Line, atr_mean: float) -> Line:
    """Compute RMS_norm and max residual normalized by ATR"""
    if not line.pivots or atr_mean == 0:
        return line
    resids = [p.y_log - line.y_at(p.x) for p in line.pivots]
    rms = math.sqrt(sum(r*r for r in resids)/len(resids))
    line.rms_norm = rms / atr_mean
    line.max_resid_norm = max(abs(r) for r in resids) / atr_mean
    return line

def detect_touches(pivots: List[Pivot], line: Line, atr_log: List[float]) -> int:
    """Count independent touches within TOUCH_TOL"""
    cnt = 0
    for p in pivots:
        resid = abs(p.y_log - line.y_at(p.x))
        atr = atr_log[p.x] if 0 <= p.x < len(atr_log) else atr_log[-1]
        if resid <= TOUCH_TOL * atr:
            cnt += 1
    return cnt

def width_at(line_up: Line, line_low: Line, x: int) -> float:
    return line_up.y_at(x) - line_low.y_at(x)

def width_metrics(line_up: Line, line_low: Line, x_start: int, x_end: int) -> Dict:
    W_start = width_at(line_up, line_low, x_start)
    W_end = width_at(line_up, line_low, x_end)
    W_current = W_end
    C = W_end / W_start if W_start != 0 else 0
    dW = line_up.m - line_low.m
    return {
        "W_start": W_start, "W_end": W_end, "W_current": W_current,
        "C_ratio": C, "dW_per_bar": dW,
        "is_converging": dW < -CONVERGENCE_EPS,
        "is_diverging": dW > DIVERGENCE_EPS,
        "is_parallel": abs(dW) <= PARALLEL_EPS
    }

# ──────────────────────────────────────────────────────────────────────────────
# 3. Trendline Detection Functions (صعودی / نزولی / استاتیک)
# ──────────────────────────────────────────────────────────────────────────────

def is_static(m: float, atr_mean: Optional[float] = None) -> bool:
    """افقی: |m| <= EPS_STATIC . اگر atr_mean داده شود، منطق ترکیبی raw AND norm برای پایداری"""
    return _slope_is_static_raw_or_norm(m, atr_mean)

def is_ascending(m: float, atr_mean: Optional[float] = None) -> bool:
    """صعودی: m > +EPS_TREND (یا ATR-normalized) - OR منطقی برای حساسیت بیشتر"""
    return _slope_is_ascending_raw_or_norm(m, atr_mean)

def is_descending(m: float, atr_mean: Optional[float] = None) -> bool:
    """نزولی: m < -EPS_TREND (یا ATR-normalized)"""
    return _slope_is_descending_raw_or_norm(m, atr_mean)

def classify_slope(m: float, atr_mean: Optional[float] = None) -> str:
    if is_static(m, atr_mean):
        return "STATIC"
    if is_ascending(m, atr_mean):
        return "ASCENDING"
    if is_descending(m, atr_mean):
        return "DESCENDING"
    return "SIDEWAYS_WEAK"

def fit_trendline(pivots: List[Pivot], atr_mean: float) -> Optional[Line]:
    """Fit + residuals for single trendline"""
    line = fit_line(pivots)
    if line is None:
        return None
    line = compute_residuals(line, atr_mean)
    return line

def detect_single_trendline(pivots: List[Pivot], atr_log: List[float], window_len: int) -> Dict:
    """
    تشخیص تک‌خط صعودی/نزولی/استاتیک.
    - حداقل 2 independent pivot
    - RMS_norm <= 0.35
    - body crossing <12% (باید توسط فراخواننده چک شود؛ اینجا فقط هندسی)
    خروجی: {type, line, touches, rms_norm, state}
    """
    if len(pivots) < 2:
        return {"type": "NONE", "line": None, "touches": 0, "rms_norm": None, "state": "FORMING"}
    atr_mean = sum(atr_log)/len(atr_log) if atr_log else 0.01
    line = fit_trendline(pivots, atr_mean)
    assert line is not None
    if line.rms_norm > RMS_NORM_MAX:
        return {"type": "NONE", "line": line, "touches": len(pivots), "rms_norm": line.rms_norm, "state": "INVALIDATED", "reason": "RMS too high"}
    slope_type = classify_slope(line.m, atr_mean)
    state: PatternState = "CONFIRMED" if len(pivots) >= 3 else "CANDIDATE"
    return {"type": slope_type, "line": line, "touches": len(pivots), "rms_norm": line.rms_norm, "state": state}

# ──────────────────────────────────────────────────────────────────────────────
# 4. Body crossing check
# ──────────────────────────────────────────────────────────────────────────────
def body_crossing_ratio(line: Line, o_log: List[float], c_log: List[float], atr_log: List[float], x_start: int, x_end: int) -> float:
    """نسبت کندل‌هایی که بدنه‌شان خط را با فاصله >0.4*ATR قطع می‌کند"""
    cross = 0
    total = 0
    for x in range(x_start, x_end+1):
        if 0 <= x < len(o_log):
            total += 1
            y_line = line.y_at(x)
            body_low = min(o_log[x], c_log[x])
            body_high = max(o_log[x], c_log[x])
            # اگر خط داخل بدنه باشد و بدنه ارتفاع معنادار داشته باشد
            atr = atr_log[x]
            if body_low < y_line < body_high and (body_high - body_low) > 0.4 * atr:
                cross += 1
            # همچنین اگر خط با فاصله کم از بدنه عبور کند ولی بدنه بزرگ باشد، نادیده می‌گیریم - فقط قطع مستقیم
    return cross / total if total else 0.0

# ──────────────────────────────────────────────────────────────────────────────
# 5. Canonical Geometry Object
# ──────────────────────────────────────────────────────────────────────────────
@dataclass
class CanonicalGeometry:
    pattern_type: PatternType
    timeframe: str
    coordinate_scale: str  # LOG_NATURAL only
    upper_line: Optional[Line]
    lower_line: Optional[Line]
    upper_anchor_pivots: List[Pivot]
    lower_anchor_pivots: List[Pivot]
    independent_touch_events: Dict
    residual_metrics: Dict
    width_metrics: Dict
    formation_start: int
    confirmation_index: int
    current_state: PatternState
    breakout_direction: Literal["NONE","LONG","SHORT"]
    invalidation_reason: Optional[str]
    quality_score: float
    prior_trend: Optional[Dict] = None

    def to_dict(self):
        d = asdict(self)
        # Convert Lines to dicts
        if self.upper_line:
            d["upper_line"] = {"m": self.upper_line.m, "b": self.upper_line.b, "rms_norm": self.upper_line.rms_norm, "max_resid_norm": self.upper_line.max_resid_norm, "pivot_count": len(self.upper_line.pivots)}
        if self.lower_line:
            d["lower_line"] = {"m": self.lower_line.m, "b": self.lower_line.b, "rms_norm": self.lower_line.rms_norm, "max_resid_norm": self.lower_line.max_resid_norm, "pivot_count": len(self.lower_line.pivots)}
        return d

def compute_quality_score(upper_touches: int, lower_touches: int, rms_up: float, rms_low: float,
                          duration: int, parallelism_ok: bool, convergence_ok: bool, alternation_score: float = 0.5) -> float:
    """Weighted quality 0-100"""
    touch_score = min(1.0, (upper_touches + lower_touches)/6) * 30  # 6 touches = max
    rms_avg = (rms_up + rms_low)/2
    rms_score = max(0, (1 - rms_avg/0.35)) * 25
    geom_score = (15 if parallelism_ok or convergence_ok else 0) + 5  # base
    duration_score = min(1.0, duration/40) * 15
    alt_score = alternation_score * 10
    return round(touch_score + rms_score + geom_score + duration_score + alt_score, 2)

# ──────────────────────────────────────────────────────────────────────────────
# 6. Pattern Classification - 11 patterns
# ──────────────────────────────────────────────────────────────────────────────

def classify_pattern(upper_pivots: List[Pivot], lower_pivots: List[Pivot],
                     o_log: List[float], h_log: List[float], l_log: List[float], c_log: List[float],
                     atr_log: List[float], timeframe: str = "1h",
                     prior_trend: Optional[Dict] = None) -> CanonicalGeometry:
    """
    Core classifier: tries all 11 patterns, returns best match or NONE.
    Priority: pattern with highest quality_score that passes hard inequalities.
    If none passes with 2+2, caller should fallback to single trendline.
    """
    window_len = len(c_log)
    atr_mean = sum(atr_log)/len(atr_log) if atr_log else 0.01
    x_start = min([p.x for p in upper_pivots + lower_pivots], default=0)
    x_end = max([p.x for p in upper_pivots + lower_pivots], default=window_len-1)

    # Need at least 2 per side for candidate
    if len(upper_pivots) < 2 or len(lower_pivots) < 2:
        return CanonicalGeometry(
            pattern_type="NONE", timeframe=timeframe, coordinate_scale="LOG_NATURAL",
            upper_line=None, lower_line=None,
            upper_anchor_pivots=upper_pivots, lower_anchor_pivots=lower_pivots,
            independent_touch_events={"upper": len(upper_pivots), "lower": len(lower_pivots), "total": len(upper_pivots)+len(lower_pivots)},
            residual_metrics={}, width_metrics={}, formation_start=x_start, confirmation_index=x_end,
            current_state="FORMING", breakout_direction="NONE", invalidation_reason="INSUFFICIENT_TOUCHES", quality_score=0.0,
            prior_trend=prior_trend
        )

    line_u = fit_trendline(upper_pivots, atr_mean)
    line_l = fit_trendline(lower_pivots, atr_mean)
    assert line_u and line_l

    touches_u = detect_touches(upper_pivots, line_u, atr_log)
    touches_l = detect_touches(lower_pivots, line_l, atr_log)
    wm = width_metrics(line_u, line_l, x_start, x_end)
    duration = x_end - x_start

    # Hard gates
    is_candidate = (touches_u >= 2 and touches_l >= 2)
    is_confirmed = (touches_u >= 3 and touches_l >= 3 and line_u.rms_norm <= RMS_NORM_MAX and line_l.rms_norm <= RMS_NORM_MAX
                    and line_u.max_resid_norm <= MAX_RESID_NORM and line_l.max_resid_norm <= MAX_RESID_NORM
                    and duration >= 25)

    # Body crossing check
    body_cross_u = body_crossing_ratio(line_u, o_log, c_log, atr_log, x_start, x_end)
    body_cross_l = body_crossing_ratio(line_l, o_log, c_log, atr_log, x_start, x_end)
    body_ok = (body_cross_u < BODY_CROSS_PCT_MAX and body_cross_l < BODY_CROSS_PCT_MAX)

    # Slope classifications
    up_type = classify_slope(line_u.m, atr_mean)
    low_type = classify_slope(line_l.m, atr_mean)

    candidates: List[Tuple[PatternType, float, str]] = []

    # Helper to add candidate
    def consider(pt: PatternType, score: float, reason: str):
        candidates.append((pt, score, reason))

    # 1. Falling Wedge: both descending, converging, m_u < m_l <0
    if up_type == "DESCENDING" and low_type == "DESCENDING" and wm["is_converging"] and line_u.m < line_l.m:
        # Falling wedge requires Upper steeper (more negative) than Lower
        score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, False, True)
        consider("FALLING_WEDGE", score, "both descending converging, upper steeper")

    # 2. Rising Wedge: both ascending, converging, 0 < m_u < m_l
    if up_type == "ASCENDING" and low_type == "ASCENDING" and wm["is_converging"] and 0 < line_u.m < line_l.m:
        score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, False, True)
        consider("RISING_WEDGE", score, "both ascending converging, lower steeper")

    # 3. Ascending Triangle: Upper static, Lower ascending, converging
    if up_type == "STATIC" and low_type == "ASCENDING" and wm["is_converging"]:
        # tighter RMS for static upper
        if line_u.rms_norm <= 0.25:
            score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, False, True)
            consider("ASC_TRIANGLE", score, "upper static + lower ascending")

    # 4. Descending Triangle: Upper descending, Lower static
    if up_type == "DESCENDING" and low_type == "STATIC" and wm["is_converging"]:
        if line_l.rms_norm <= 0.25:
            score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, False, True)
            consider("DESC_TRIANGLE", score, "upper descending + lower static")

    # 5. Symmetrical Triangle: m_u <0 < m_l, converging, roughly symmetric
    if up_type == "DESCENDING" and low_type == "ASCENDING" and wm["is_converging"]:
        ratio = abs(line_u.m) / abs(line_l.m) if line_l.m != 0 else 999
        symmetric = 0.6 <= ratio <= 1.66 or abs(line_u.m + line_l.m) <= 0.001
        if symmetric:
            score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, False, True)
            consider("SYM_TRIANGLE", score, "opposite slopes symmetric converging")

    # 6 & 7. Rectangle: both static, parallel, C≈1
    if up_type == "STATIC" and low_type == "STATIC" and wm["is_parallel"] and 0.90 <= wm["C_ratio"] <= 1.10:
        if line_u.rms_norm <= RMS_NORM_MAX_RECT and line_l.rms_norm <= RMS_NORM_MAX_RECT:
            score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, True, False)
            # Context decides Bull vs Bear
            if prior_trend and prior_trend.get("direction") == "UP":
                consider("BULL_RECT", score, "both static, prior up")
            elif prior_trend and prior_trend.get("direction") == "DOWN":
                consider("BEAR_RECT", score, "both static, prior down")
            else:
                # Without context, still rectangle but we keep BULL as neutral? Better to prefer BULL_RECT with lower score
                consider("BULL_RECT", score*0.95, "both static neutral (choose Bull as placeholder)")
                consider("BEAR_RECT", score*0.95, "both static neutral")

    # 8. Ascending Parallel Channel: both ascending, parallel, C≈1
    if up_type == "ASCENDING" and low_type == "ASCENDING" and wm["is_parallel"] and 0.85 <= wm["C_ratio"] <= 1.15:
        score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, True, False)
        consider("ASC_CHANNEL", score, "both ascending parallel")

    # 9. Descending Parallel Channel: both descending, parallel
    if up_type == "DESCENDING" and low_type == "DESCENDING" and wm["is_parallel"] and 0.85 <= wm["C_ratio"] <= 1.15:
        score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, True, False)
        consider("DESC_CHANNEL", score, "both descending parallel")

    # 10. Ascending Broadening (Megaphone Bullish): both ascending, diverging, m_u > m_l
    if up_type == "ASCENDING" and low_type == "ASCENDING" and wm["is_diverging"] and line_u.m > line_l.m and wm["C_ratio"] > 1.35:
        score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, False, False)
        consider("ASC_BROADENING", score, "both ascending diverging upper steeper")

    # 11. Descending Broadening (Megaphone Bearish): both descending, diverging, m_l < m_u
    if up_type == "DESCENDING" and low_type == "DESCENDING" and wm["is_diverging"] and line_l.m < line_u.m and wm["C_ratio"] > 1.35:
        score = compute_quality_score(touches_u, touches_l, line_u.rms_norm, line_l.rms_norm, duration, False, False)
        consider("DESC_BROADENING", score, "both descending diverging lower steeper")

    # Choose best
    if not candidates:
        # No pattern passes strict inequalities => return NONE, caller will fallback to single trendline
        state: PatternState = "CANDIDATE" if is_candidate else "FORMING"
        if not body_ok:
            state = "INVALIDATED"
        return CanonicalGeometry(
            pattern_type="NONE", timeframe=timeframe, coordinate_scale="LOG_NATURAL",
            upper_line=line_u, lower_line=line_l,
            upper_anchor_pivots=upper_pivots, lower_anchor_pivots=lower_pivots,
            independent_touch_events={"upper": touches_u, "lower": touches_l, "total": touches_u+touches_l},
            residual_metrics={"upper_rms_norm": line_u.rms_norm, "lower_rms_norm": line_l.rms_norm,
                              "upper_max_norm": line_u.max_resid_norm, "lower_max_norm": line_l.max_resid_norm},
            width_metrics=wm, formation_start=x_start, confirmation_index=x_end,
            current_state=state, breakout_direction="NONE",
            invalidation_reason=None if body_ok else "BODY_CROSSING", quality_score=0.0, prior_trend=prior_trend
        )

    # Pick highest score
    candidates.sort(key=lambda x: x[1], reverse=True)
    best_type, best_score, _ = candidates[0]

    # Determine state
    if not body_ok:
        state = "INVALIDATED"
        reason = "BODY_CROSSING"
    elif is_confirmed and body_ok:
        state = "CONFIRMED"
        reason = None
    elif is_candidate:
        state = "CANDIDATE"
        reason = None
    else:
        state = "FORMING"
        reason = "INSUFFICIENT_TOUCHES"

    return CanonicalGeometry(
        pattern_type=best_type, timeframe=timeframe, coordinate_scale="LOG_NATURAL",
        upper_line=line_u, lower_line=line_l,
        upper_anchor_pivots=upper_pivots, lower_anchor_pivots=lower_pivots,
        independent_touch_events={"upper": touches_u, "lower": touches_l, "total": touches_u+touches_l, "clusters_resolved": 0},
        residual_metrics={"upper_rms_norm": line_u.rms_norm, "lower_rms_norm": line_l.rms_norm,
                          "upper_max_norm": line_u.max_resid_norm, "lower_max_norm": line_l.max_resid_norm,
                          "combined_rms_norm": (line_u.rms_norm+line_l.rms_norm)/2},
        width_metrics=wm, formation_start=x_start, confirmation_index=x_end,
        current_state=state, breakout_direction="NONE", invalidation_reason=reason,
        quality_score=best_score, prior_trend=prior_trend
    )


# ──────────────────────────────────────────────────────────────────────────────
# 7. Extension & Refit Logic (اکستند و لنگر روی پیوت جدید)
# ──────────────────────────────────────────────────────────────────────────────

def handle_extension(existing: CanonicalGeometry, new_upper_pivots: List[Pivot], new_lower_pivots: List[Pivot],
                     o_log, h_log, l_log, c_log, atr_log, timeframe="1h") -> CanonicalGeometry:
    """
    وقتی بازار اکستند می‌شود و پیوت جدید ایجاد می‌شود:
    - کل مجموعه pivots (قدیم + جدید) را دوباره fit کن
    - اگر پس از refit یک طرف به <2 تماس موثر بیفتد => INVALIDATED و از چرخه خارج
    - اگر به 2 بیفتد => DOWNGRADE به CANDIDATE (از CONFIRMED خارج)
    این همان رفتاری است که درخواست کردید: لنگر روی پیوت جدید می‌تواند برخورد یک طرف را به 2 برساند
      و انجین آن موقعیت را از چرخه CONFIRMED خارج کند.
    """
    updated = classify_pattern(new_upper_pivots, new_lower_pivots, o_log, h_log, l_log, c_log, atr_log, timeframe, existing.prior_trend)
    # اگر قبلاً CONFIRMED بود و حالا CANDIDATE/FORMING شد => downgrade
    if existing.current_state == "CONFIRMED" and updated.current_state in ("CANDIDATE","FORMING","INVALIDATED"):
        updated.invalidation_reason = updated.invalidation_reason or "DOWNGRADED_AFTER_REFIT_INSUFFICIENT_TOUCHES"
    return updated

# ──────────────────────────────────────────────────────────────────────────────
# 8. Breakout Detection
# ──────────────────────────────────────────────────────────────────────────────
def detect_breakout(geom: CanonicalGeometry, c_log: List[float], atr_log: List[float],
                    confirmation_bars: int = 2, spot_only_long: bool = False) -> CanonicalGeometry:
    """Universal directional rule: close above Upper => LONG, below Lower => SHORT. With buffer + confirmation."""
    if geom.current_state not in ("CONFIRMED","BREAKOUT_PENDING"):
        return geom
    if geom.upper_line is None or geom.lower_line is None:
        return geom
    # Use last 5 candles to check breakout
    for idx in range(max(geom.confirmation_index+1, len(c_log)-5), len(c_log)):
        if idx >= len(c_log) or idx >= len(atr_log):
            continue
        x = idx
        y_up = geom.upper_line.y_at(x)
        y_low = geom.lower_line.y_at(x)
        buffer = BUFFER_K * atr_log[idx]
        close = c_log[idx]
        direction = "NONE"
        if close > y_up + buffer:
            direction = "LONG"
        elif close < y_low - buffer:
            direction = "SHORT"

        if direction != "NONE":
            # need confirmation bars
            confirmed = True
            for k in range(1, confirmation_bars+1):
                if idx+k >= len(c_log):
                    confirmed = False
                    break
                if direction == "LONG" and c_log[idx+k] <= y_up + buffer*0.5:
                    confirmed = False
                    break
                if direction == "SHORT" and c_log[idx+k] >= y_low - buffer*0.5:
                    confirmed = False
                    break
            if confirmed:
                if spot_only_long and direction == "SHORT":
                    # Spot LONG-only: analytical only, no executable
                    geom.breakout_direction = "NONE"
                    geom.invalidation_reason = "SPOT_SHORT_SUPPRESSED_ANALYTICAL_ONLY"
                    continue
                geom.breakout_direction = direction  # type: ignore
                geom.current_state = "BREAKOUT_CONFIRMED"
                return geom
            else:
                geom.current_state = "BREAKOUT_PENDING"
    return geom

# ──────────────────────────────────────────────────────────────────────────────
# 9. Pattern-First Fallback Logic
# ──────────────────────────────────────────────────────────────────────────────
def pattern_or_single_trendline(upper_pivots: List[Pivot], lower_pivots: List[Pivot],
                                o_log, h_log, l_log, c_log, atr_log, timeframe="1h", prior_trend=None):
    """
    اولویت: ابتدا پترن‌یاب 11-تایی
    اگر NONE و حداقل یک طرف 2+ تماس دارد => single trendline detector
    این از دو خطای متضاد جلوگیری می‌کند:
      - به‌زور هر دو ترند را پترن نامیدن (وقتی هندسه پترن نیست)
      - شانه‌خالی‌کردن و پترن واقعی را فقط با یک خط پوشاندن
    """
    geom = classify_pattern(upper_pivots, lower_pivots, o_log, h_log, l_log, c_log, atr_log, timeframe, prior_trend)
    if geom.pattern_type != "NONE":
        return {"kind": "PATTERN", "geometry": geom}

    # Fallback: try single trendlines per side
    results = {}
    if len(upper_pivots) >= 2:
        results["upper_trendline"] = detect_single_trendline(upper_pivots, atr_log, len(c_log))
    if len(lower_pivots) >= 2:
        results["lower_trendline"] = detect_single_trendline(lower_pivots, atr_log, len(c_log))
    return {"kind": "SINGLE_TRENDLINE", "geometry": geom, "fallbacks": results}

# ──────────────────────────────────────────────────────────────────────────────
# 10. Self-tests & Validation fixtures (illustrative)
# ──────────────────────────────────────────────────────────────────────────────
def _make_synthetic_pattern(pattern: str, n: int = 50, seed: int = 0):
    """Generate synthetic log prices for quick validation"""
    import random
    random.seed(seed)
    c_log = []
    h_log = []
    l_log = []
    o_log = []
    base = 6.0
    # We craft pivots manually per pattern spec
    # For brevity: only a few examples used in __main__ tests
    if pattern == "FALLING_WEDGE":
        for i in range(n):
            trend = -0.005 * i
            noise = random.uniform(-0.01, 0.01)
            c = base + trend + noise
            c_log.append(c)
            h_log.append(c + 0.015)
            l_log.append(c - 0.015)
            o_log.append(c + random.uniform(-0.005, 0.005))
    elif pattern == "ASC_TRIANGLE":
        for i in range(n):
            # upper flat ~6.12, lower rising
            width = max(0.05, 0.15 - 0.002*i)
            mid = 6.0 + 0.002*i
            c = mid + random.uniform(-width/2, width/2)
            c_log.append(c)
            h_log.append(c + 0.01)
            l_log.append(c - 0.01)
            o_log.append(c)
    else:
        for i in range(n):
            c = base + random.uniform(-0.05, 0.05)
            c_log.append(c); h_log.append(c+0.02); l_log.append(c-0.02); o_log.append(c)
    return o_log, h_log, l_log, c_log

def run_self_tests():
    print("="*70)
    print("VIVA 11 Patterns - Self Tests (DESIGN-ONLY)")
    print("="*70)
    # Test trendline classifiers
    print("\n[1] Trendline slope classifiers")
    for m, expected in [(0.00005,"STATIC"), (0.001,"ASCENDING"), (-0.001,"DESCENDING"), (0.0002,"SIDEWAYS_WEAK")]:
        got = classify_slope(m)
        print(f"  m={m:+.5f} => {got} (expected {expected}) {'✓' if got==expected else '✗'}")
    # ATR normalized
    print(f"  ATR-normalized static check: m=0.0003, atr=0.01 => {classify_slope(0.0003, 0.01)} (norm=0.03 => STATIC)")

    # Test pivot detection
    print("\n[2] Pivot detection & independence")
    h = [1,2,5,2,1,1,3,6,3,1]
    l = [1,1,1,1,0,0,0,0,0,0]
    h_log = [math.log(100+v) for v in h]
    l_log = [math.log(100+v) for v in l]
    ph, pl = detect_pivots(h_log, l_log, W=1)
    print(f"  PH detected: {len(ph)} (expected 2 at peaks 5 and 6)")
    print(f"  PL detected: {len(pl)}")

    # Test Falling Wedge synthetic
    print("\n[3] Pattern classification - Falling Wedge (synthetic)")
    # create controlled pivots that satisfy Falling Wedge - collinear for clean test
    # Upper line: m=-0.00707, b=5.8453 (exact)
    upper_pivots = [Pivot(x=5, y_log=5.81, price=from_log_price(5.81), kind="PH", confirmed=True),
                    Pivot(x=18, y_log=5.718, price=from_log_price(5.718), kind="PH", confirmed=True),
                    Pivot(x=29, y_log=5.64, price=from_log_price(5.64), kind="PH", confirmed=True)]
    # Lower line: m=-0.00417, b=5.6497 (exact collinear)
    lower_pivots = [Pivot(x=9, y_log=5.6121, price=from_log_price(5.6121), kind="PL", confirmed=True),
                    Pivot(x=20, y_log=5.5661, price=from_log_price(5.5661), kind="PL", confirmed=True),
                    Pivot(x=33, y_log=5.5118, price=from_log_price(5.5118), kind="PL", confirmed=True)]
    n=40
    c_log = [5.65]*n
    h_log = [5.66]*n
    l_log = [5.50]*n
    o_log = [5.65]*n
    atr_log = [0.012]*n  # calibrated to match ATR-normalized thresholds (0.22*atr)
    geom = classify_pattern(upper_pivots, lower_pivots, o_log, h_log, l_log, c_log, atr_log, "1h")
    print(f"  Result: {geom.pattern_type} state={geom.current_state} score={geom.quality_score}")
    print(f"  Upper m={geom.upper_line.m:.5f} Lower m={geom.lower_line.m:.5f} dW={geom.width_metrics['dW_per_bar']:.5f}")
    print(f"  Upper type={classify_slope(geom.upper_line.m, sum(atr_log)/len(atr_log))} Lower type={classify_slope(geom.lower_line.m, sum(atr_log)/len(atr_log))}")
    print(f"  Expected FALLING_WEDGE CONFIRMED => {'PASS ✓' if geom.pattern_type=='FALLING_WEDGE' and geom.current_state=='CONFIRMED' else 'FAIL ✗'}")

    # Test extension downgrade
    print("\n[4] Extension & anchor shift (لنگر روی پیوت جدید)")
    # Simulate new pivot that invalidates one side
    new_upper = upper_pivots[:1]  # only 1 left effective after refit (simulate far new anchor discards old)
    new_lower = lower_pivots
    updated = handle_extension(geom, new_upper, new_lower, o_log, h_log, l_log, c_log, atr_log)
    print(f"  After refit with 1 upper pivot: state={updated.current_state} type={updated.pattern_type}")
    print(f"  Should be downgraded from CONFIRMED => {'PASS ✓' if updated.current_state!='CONFIRMED' else 'FAIL'}")

    # Test breakout
    print("\n[5] Breakout detection (buffer + confirmation)")
    # create breakout above upper
    c_log2 = c_log.copy()
    # force last candles above upper
    if geom.upper_line:
        for i in range(35, 40):
            c_log2[i] = geom.upper_line.y_at(i) + 0.015  # above buffer 0.20*0.03=0.006
        geom2 = detect_breakout(geom, c_log2, atr_log, confirmation_bars=1)
        print(f"  Breakout direction: {geom2.breakout_direction} state={geom2.current_state}")
        print(f"  Expected LONG => {'PASS ✓' if geom2.breakout_direction=='LONG' else 'FAIL'}")

    # Test pattern-or-single fallback
    print("\n[6] Pattern-first fallback (جلوگیری از نام‌گذاری اجباری و شانه‌خالی‌کردن)")
    weak_upper = [Pivot(x=5,y_log=5.8,price=0,kind="PH",confirmed=True), Pivot(x=10,y_log=5.81,price=0,kind="PH",confirmed=True)]
    weak_lower = [Pivot(x=7,y_log=5.2,price=0,kind="PL",confirmed=True)]  # only 1 => no pattern
    res = pattern_or_single_trendline(weak_upper, weak_lower, o_log, h_log, l_log, c_log, atr_log)
    print(f"  With 2+1 touches => kind={res['kind']} (expected SINGLE_TRENDLINE)")
    print(f"  PASS ✓" if res['kind']=="SINGLE_TRENDLINE" else "FAIL")

    print("\n" + "="*70)
    print("All self-tests done. This is DESIGN-ONLY - requires empirical calibration.")
    print("="*70)

if __name__ == "__main__":
    run_self_tests()
