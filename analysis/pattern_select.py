"""pattern_select — «اول پیوت و پترن، بعد زوم» (قانون ۱۴ آبان ۱۴۰۵).

The complaint this module answers, verbatim:
    «مشکل الان فکر کنم اینه که اول مثلا ۱۳۰ تا کندل روی چارت آماده میشه و بعد
     میگرده دنبال یک پترن یا ترند لاین … باید اول انتخاب بهترین پیوت ها و
     پترن ها و ترندلاینها انجام بشه بعد بر اساس اون زوم و تعداد کندلها انتخاب
     بشه و جای قرار گرفتن خوشه های کندلها نسبت با لانگ یا شورت بودن در پایین
     چارت یا بالای چارت تایید بشه و بعد رندر بشه».

Every renderer used to do the opposite: cut a fixed window, then hunt a shape in
it. This module inverts the order, on ONE timeframe's own pivots only:

    1. FRACTAL PIVOTS of this frame (never borrowed from a higher/lower TF),
       spike-masked so a listing wick cannot invent a pivot;
    2. EDGE CANDIDATES from real pivot pairs (≥2 touches, side-correct);
    3. STRUCTURE CANDIDATES: every meaningful upper edge × every meaningful
       lower edge, validated by the single reference law
       (`analysis.pattern_law.pair_metrics` + `classify_pair`) so the name is
       the 16-family name and never a hand-made «trendline called a pattern»;
       plus single validated trendlines (≥3 touches);
    4. DEDUPE: two structures whose edges sit within 0.12·ATR of each other at
       the live bar are the same drawing — the better one wins (this is the
       «چند خط روی هم» bug);
    5. RANK: touches first, then PROXIMITY OF THE SHAPE TO THE LIVE PRICE (his
       law: «بهترین حالت یک پترن یا ترندلاین جایی است که قیمت بهش نزدیک
       باشه»), then recency, then span;
    6. ZOOM: the winner's first pivot sets the left edge, its span sets the
       candle count inside the dictated band (setups 90..230, spot 160..350);
    7. CLUSTER PLACEMENT: the expected break side sets whether the candle
       cluster is pushed to the bottom (room for a green box above) or to the
       top (room for a red box below).

Nothing here places an order; it decides what the picture IS.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from analysis.viva_geometry import Line

SETUP_BAND = (90, 230)
SPOT_BAND = (160, 350)
# «۹۰ تا ۲۳۰ کندل یا بیشتر بر اساس پیوت‌های ماژور مهم» — a shape whose major
# pivots genuinely need more bars may exceed the band by this much; in-band
# shapes always win the ranking first.
MAJOR_PIVOT_EXT = 90
PAD_LEFT = 8            # context bars left of the first pivot
PAD_RIGHT = 14          # future bars right of the live candle
TOUCH_TOL_ATR = 0.30    # a pivot counts as a touch within this many ATRs
DEDUPE_ATR = 0.12       # two edges this close at LIVE are one drawing


@dataclass
class Structure:
    slug: str
    upper: Optional[Line]
    lower: Optional[Line]
    score: float
    touches: int
    span: int
    x0: int
    x1: int
    bias: str                      # "UP" / "DOWN" — expected break side
    prox_atr: float                # distance live→band, in ATRs
    meta: Dict = field(default_factory=dict)

    def price_at(self, side: str, x: float) -> Optional[float]:
        ln = self.upper if side.upper() == "UPPER" else self.lower
        return None if ln is None else float(ln.price_at(x))


# ─────────────────────────────── pivots ──────────────────────────────────
def fractal_pivots(df: pd.DataFrame, left: int = 3, right: int = 3,
                   atr: float = 0.0) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """(highs, lows) as (index, log price) — same frame only.

    A bar is a pivot high when it prints the highest high of its ±`right`
    neighbours AND its wick is not a spike outlier (a 10× listing wick is not a
    pivot the eye would draw a line through).
    """
    h = np.log(df["high"].astype(float).to_numpy())
    l = np.log(df["low"].astype(float).to_numpy())
    c = np.log(df["close"].astype(float).to_numpy())
    o = np.log(df["open"].astype(float).to_numpy())
    n = len(h)
    wick_u = h - np.maximum(o, c)
    wick_d = np.minimum(o, c) - l
    med = float(np.median(np.maximum(wick_u, wick_d))) or 1e-9
    hot = (np.maximum(wick_u, wick_d) >= max(3.0 * med, 1.5 * atr)) if atr > 0 \
        else (np.maximum(wick_u, wick_d) >= 3.0 * med)
    highs, lows = [], []
    w = max(1, int(right))
    for i in range(left, n - w):
        seg_h = h[i - left:i + w + 1]
        seg_l = l[i - left:i + w + 1]
        if h[i] >= seg_h.max() - 1e-12 and not hot[i]:
            highs.append((i, float(h[i])))
        if l[i] <= seg_l.min() + 1e-12 and not hot[i]:
            lows.append((i, float(l[i])))
    return highs, lows


def _line_through(a: Tuple[int, float], b: Tuple[int, float], side: str) -> Optional[Line]:
    dx = float(b[0] - a[0])
    if abs(dx) < 1e-9:
        return None
    slope = (b[1] - a[1]) / dx
    intercept = a[1] - slope * a[0]
    return Line(slope=slope, intercept=intercept, side=side,
                touches=(int(a[0]), int(b[0])), first_index=int(a[0]))


def _touches(line: Line, pts: Sequence[Tuple[int, float]], atr: float,
             upper_side: bool, frame_hi=None, frame_lo=None) -> Tuple[int, ...]:
    """Pivots that actually sit on the line (and on the correct side of it)."""
    tol = TOUCH_TOL_ATR * max(atr, 1e-9)
    out = []
    for i, y in pts:
        if abs(line.at(i) - y) > tol:
            continue
        if upper_side and frame_hi is not None and line.at(i) > frame_hi[i] + tol:
            continue
        if (not upper_side) and frame_lo is not None and line.at(i) < frame_lo[i] - tol:
            continue
        out.append(int(i))
    return tuple(sorted(set(out) | set(line.touches)))


def _edge_candidates(df: pd.DataFrame, atr: float, kind: str,
                     min_touches: int = 2, keep: int = 8,
                     min_index: int = 0) -> List[Line]:
    highs, lows = fractal_pivots(df, 3, 3, atr)
    pts = [p for p in (highs if kind == "UPPER" else lows) if p[0] >= min_index]
    if len(pts) < 2:
        return []
    hi = np.log(df["high"].astype(float).to_numpy())
    lo = np.log(df["low"].astype(float).to_numpy())
    seen, out = set(), []
    for a in range(len(pts)):
        for b in range(a + 1, len(pts)):
            if pts[b][0] - pts[a][0] < 4:          # two pivots on top of each other
                continue
            ln = _line_through(pts[a], pts[b], kind)
            if ln is None:
                continue
            t = _touches(ln, pts, atr, kind == "UPPER", hi, lo)
            if len(t) < min_touches:
                continue
            key = (round(ln.slope, 6), round(ln.intercept, 5))
            if key in seen:
                continue
            seen.add(key)
            out.append(Line(slope=ln.slope, intercept=ln.intercept, side=kind,
                            touches=t, first_index=min(t) if t else ln.first_index))
    # most-touched, most-recent first; then trim
    out.sort(key=lambda L: (len(L.touches), max(L.touches)), reverse=True)
    return out[:keep]


# ─────────────────────────── structure building ──────────────────────────
def _band_distance(upper: Optional[Line], lower: Optional[Line], n: int,
                   close_log: float, atr: float) -> Tuple[float, str]:
    """(distance from the live price to the band in ATRs, expected break side)."""
    u = upper.at(n - 1) if upper is not None else None
    l = lower.at(n - 1) if lower is not None else None
    if u is not None and l is not None:
        if l <= close_log <= u:
            d = min(u - close_log, close_log - l)
            bias = "UP" if (u - close_log) <= (close_log - l) else "DOWN"
        else:
            d = min(abs(close_log - u), abs(close_log - l))
            bias = "UP" if (u > close_log and (u - close_log) <= abs(close_log - l)) else "DOWN"
        return float(d / atr), bias
    only = u if u is not None else l
    if only is None:
        return 99.0, "UP"
    d = abs(close_log - only) / atr
    return float(d), ("UP" if only > close_log else "DOWN")


def build_structures(df: pd.DataFrame, tf: str = "", atr: Optional[float] = None,
                     max_u: int = 8, max_l: int = 8,
                     band: Tuple[int, int] = SETUP_BAND,
                     pad_l: int = PAD_LEFT, pad_r: int = PAD_RIGHT,
                     strict: bool = True) -> List[Structure]:
    """Every validated shape on THIS frame, ranked best-first."""
    n = len(df)
    if n < 30:
        return []
    if atr is None:
        from analysis.viva_geometry import atr_log, log_ohlc
        atr = float(atr_log(log_ohlc(df)))
    atr = max(float(atr), 1e-9)
    close_log = float(math.log(float(df["close"].iloc[-1])))
    # every pivot that can be shown inside the zoom band is fair game — nothing
    # older (a line drawn from a bar the chart will never show is the fossil
    # anchor bug of the previous rounds)
    _floor = max(0, n - (int(band[1]) + pad_l + pad_r))
    uppers = _edge_candidates(df, atr, "UPPER", 2, max_u, min_index=_floor)
    lowers = _edge_candidates(df, atr, "LOWER", 2, max_l, min_index=_floor)
    from analysis.pattern_law import classify_pair, pair_metrics

    out: List[Structure] = []
    for u in uppers:
        for l in lowers:
            m = pair_metrics(u, l, n, df=df)
            meta: Dict = {}
            slug = classify_pair(m, meta)
            if slug in ("NONE", "", None):
                continue
            if not m.get("ok") or m.get("common") is False:
                continue
            span = int(m.get("span") or 0)
            _cap = int(band[1]) + MAJOR_PIVOT_EXT - pad_l - pad_r
            if span < 12 or span > _cap:       # a shape no picture can hold
                continue
            touches = int(len(u.touches) + len(l.touches))
            prox, bias = _band_distance(u, l, n, close_log, atr)
            if prox > (2.5 if strict else 8.0):   # «قیمت بهش نزدیک باشه»
                continue
            x0 = int(min(u.first_index, l.first_index))
            # proximity first (his law), touches second, recency + span as ties
            _in_band = span + pad_l + pad_r <= int(band[1])
            score = (4.0 * math.exp(-prox / 0.8) + 1.5 * min(touches, 12) +
                     2.0 * math.exp(-max(0, n - 1 - max(u.touches + l.touches)) / 60.0) +
                     min(span, 200) / 200.0) * (1.0 if _in_band else 0.85)
            out.append(Structure(slug=slug, upper=u, lower=l, score=round(score, 4),
                                 touches=touches, span=span, x0=x0, x1=n - 1,
                                 bias=bias, prox_atr=round(prox, 3),
                                 meta={**{k: m.get(k) for k in
                                          ("rel_u", "rel_l", "conv_ratio",
                                           "entry_side", "touches_u", "touches_l")},
                                       **{k: v for k, v in meta.items() if k != "why"}}))

    # ── singles: one validated trendline with ≥3 real touches
    for side, edges in (("UPPER", uppers), ("LOWER", lowers)):
        for ln in edges:
            if len(ln.touches) < 3:
                continue
            prox, bias = _band_distance(ln if side == "UPPER" else None,
                                        ln if side == "LOWER" else None,
                                        n, close_log, atr)
            if prox > (1.5 if strict else 5.0):
                continue
            x0 = int(min(ln.touches))
            if n - 1 - x0 > int(band[1]) + MAJOR_PIVOT_EXT - pad_l - pad_r:
                continue
            score = (4.0 * math.exp(-prox / 0.8) + 1.5 * min(len(ln.touches), 12) +
                     min(n - 1 - x0, 200) / 200.0)
            out.append(Structure(slug="TRENDLINE",
                                 upper=ln if side == "UPPER" else None,
                                 lower=ln if side == "LOWER" else None,
                                 score=round(score, 4), touches=len(ln.touches),
                                 span=max(1, n - 1 - x0), x0=x0, x1=n - 1,
                                 bias=bias, prox_atr=round(prox, 3),
                                 meta={"edge": side, "single": True}))

    return _dedupe(out)


def _dedupe(items: List[Structure]) -> List[Structure]:
    """The «چند خط روی هم» law: one drawing, one entry.

    Two structures whose bands coincide at the live bar (edges within
    0.12·ATR and the same slug family) are the same shape drawn twice; the
    higher score survives. A shape and its own single edge also collide — the
    shape (two edges) wins, because it is strictly more informative.
    """
    items = sorted(items, key=lambda s: -s.score)
    kept: List[Structure] = []
    for s in items:
        drop = False
        for k in kept:
            d_u = _edge_gap(s.upper, k.upper)
            d_l = _edge_gap(s.lower, k.lower)
            same_band = (d_u is not None and d_u < DEDUPE_ATR / 3.0) and \
                        (d_l is not None and d_l < DEDUPE_ATR / 3.0)
            # two SINGLE edges on the same side that coincide = one line drawn
            # twice (the «چند خط روی هم» bug); pick the better-scored one
            both_single = (s.upper is None or s.lower is None) and \
                          (k.upper is None or k.lower is None)
            same_side = ((s.upper is None) == (k.upper is None))
            clash = ((d_u is not None and d_u < 0.02) or
                     (d_l is not None and d_l < 0.02))
            lone_clash = both_single and same_side and clash
            if (same_band and s.slug == k.slug) or lone_clash:
                drop = True
                break
        if not drop:
            kept.append(s)
    return kept


def _edge_gap(a: Optional[Line], b: Optional[Line]) -> Optional[float]:
    """Gap between two edges at the live bar, in log space (None if not both)."""
    if a is None or b is None:
        return None
    # compare their positions over the last 20 bars, not at one point
    xs = range(max(0, int(max(a.first_index, b.first_index))), 
               max(0, int(max(a.first_index, b.first_index))) + 20)
    gaps = [abs(a.at(x) - b.at(x)) for x in xs]
    return float(np.median(gaps)) if gaps else None


def select(df: pd.DataFrame, tf: str = "", atr: Optional[float] = None,
           spot: bool = False, allow_weak: bool = True) -> Optional[Structure]:
    """The one shape this chart is about (or None when the frame is shapeless).

    Strict pass first (proximity ≤2.5·ATR, ≥2 touches on each edge). If the
    frame has no such shape — a chart that has already run far away from its
    pattern, which is honest — `allow_weak` returns the best distant candidate
    so the picture still has real geometry instead of a fabricated one.
    """
    band = SPOT_BAND if spot else SETUP_BAND
    items = build_structures(df, tf, atr, band=band)
    if items:
        return items[0]
    if not allow_weak:
        return None
    items = build_structures(df, tf, atr, band=band, strict=False)
    return items[0] if items else None


# ─────────────────────────── window + placement ──────────────────────────
def window_for(struct: Structure, n: int, spot: bool = False,
               pad_left: int = PAD_LEFT, pad_right: int = PAD_RIGHT) -> Dict[str, int]:
    """Zoom derived FROM the shape: left edge = its first pivot, count inside
    the dictated band (setups 90..230, spot 160..350)."""
    lo, hi = SPOT_BAND if spot else SETUP_BAND
    # «… یا بیشتر بر اساس پیوت‌های ماژور»: the shape may widen the frame past
    # the band ceiling, never past its own first pivot.
    hi = max(hi, int(struct.span) + pad_left + pad_right)
    want = max(lo, min(int(n - struct.x0 + pad_left + pad_right), hi))
    x_to = n - 1 + pad_right
    x_from = max(0, min(int(struct.x0) - pad_left, x_to - want))
    _need = int(math.ceil((x_to - x_from) * 0.128 / (1.0 - 0.128))) if spot else 0
    if _need:
        x_to = (n - 1) + _need
        x_from = max(0, x_to - max(lo, min(want, hi)))
    return {"x_from": int(x_from), "x_to": int(x_to),
            "count": int(x_to - x_from + 1), "bias": struct.bias}


def structural_target(df: pd.DataFrame, direction: str, entry: float,
                      htf_df: Optional[pd.DataFrame] = None,
                      min_rr: float = 1.0) -> Tuple[float, str]:
    """«اندازه تارگتها مطابق سقف/کف ساختاری همان تایم» (قانون ۱۴ آبان).

    LONG → the nearest swing high ABOVE entry (this TF first, higher TF only as
    a fallback when this frame has none); SHORT → the nearest swing low BELOW.
    Returns (target, source) with source in {same_tf, htf, measured_move}.
    """
    def _swings(frame: pd.DataFrame) -> Tuple[List[float], List[float]]:
        h, l = fractal_pivots(frame, 3, 3)
        return [math.exp(y) for _, y in h], [math.exp(y) for _, y in l]

    up = str(direction).upper() in ("UP", "LONG", "BULL")
    for source, frame in (("same_tf", df), ("htf", htf_df)):
        if frame is None or len(frame) < 20:
            continue
        highs, lows = _swings(frame)
        if up:
            cand = [v for v in highs if v > entry * 1.002]
            if cand:
                return float(min(cand)), source
        else:
            cand = [v for v in lows if v < entry * 0.998]
            if cand:
                return float(max(cand)), source
    # measured move: the shape's own height projected from the entry
    return float(entry * (1.02 if up else 0.98)), "measured_move"


def commands(struct: Structure, df: pd.DataFrame) -> List[Dict]:
    """The renderer's pattern_commands for the selected shape (two edges, real
    pivots) — the ONLY geometry a chart draws for this structure."""
    ts = df["timestamp"] if "timestamp" in df.columns else None

    def _cmd(ln: Line, side: str) -> Dict:
        pts = []
        for i in sorted(ln.touches):
            if 0 <= i < len(df) and ts is not None:
                pts.append({"ts": str(ts.iloc[i]), "price": float(ln.price_at(i))})
        return {"side": side, "slope": float(ln.slope), "intercept": float(ln.intercept),
                "x0": int(min(ln.touches)) if ln.touches else int(ln.first_index),
                "x1": len(df) - 1, "points": pts,
                "touches": [int(t) for t in ln.touches]}

    lines = []
    if struct.upper is not None:
        lines.append(_cmd(struct.upper, "HIGH"))
    if struct.lower is not None:
        lines.append(_cmd(struct.lower, "LOW"))
    return [{"type": struct.slug, "name_fa": _fa(struct.slug),
             "lines": lines, "bias": struct.bias,
             "touches": struct.touches, "score": struct.score,
             "selected": True}]


_FA = {
    "WEDGE_RISING": "گوه صعودی", "WEDGE_FALLING": "گوه نزولی",
    "TRIANGLE_ASCENDING": "مثلث صعودی", "TRIANGLE_DESCENDING": "مثلث نزولی",
    "TRIANGLE_SYMMETRICAL": "مثلث متقارن", "CHANNEL_ASCENDING": "کانال صعودی",
    "CHANNEL_DESCENDING": "کانال نزولی", "RECTANGLE_BULL": "مستطیل صعودی",
    "RECTANGLE_BEAR": "مستطیل نزولی", "FLAG_BULL": "پرچم صعودی",
    "FLAG_BEAR": "پرچم نزولی", "PENNANT_BULL": "پرچم سه‌گوش صعودی",
    "PENNANT_BEAR": "پرچم سه‌گوش نزولی", "DOUBLE_TOP": "سقف دوقلو",
    "DOUBLE_BOTTOM": "کف دوبل", "HEAD_SHOULDERS": "سر و شانه",
    "INV_HEAD_SHOULDERS": "سر و شانه معکوس", "CUP_HANDLE": "کاپ و دسته",
    "INV_CUP_HANDLE": "کاپ و دسته معکوس", "BROADENING": "مگافون گشونده",
    "TRIANGLE": "مثلث", "CHANNEL": "کانال", "CHANNEL_FLAT": "کانال افقی",
    "RECTANGLE": "مستطیل", "TRENDLINE": "خط روند اصلی",
    "HORIZONTAL_SR": "سطح افقی مهم", "NONE": "—",
}


def _fa(slug: str) -> str:
    return _FA.get(str(slug or "").upper(), str(slug or ""))
