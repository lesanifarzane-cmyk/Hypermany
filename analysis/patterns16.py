"""patterns16 — the 16 canonical chart patterns as CODE LAW (r61).

Viva 09-30 (verbatim): «اگر ۱۶ الگوی اصلی در انجین به درستی درک نشن در اسپات
و مخصوصاً در ستاپ‌ها دائماً مشکل ادامه دار خواهد بود» + «باید قوانین این عکس
رفرنس رو از سورس بین‌المللی بگیری و کد بکنی» + «حتی مهمه که ببینیم قیمت از
کدام سمت وارد شده».

International source of the rules encoded here: Edwards & Magee "Technical
Analysis of Stock Trends" + Bulkowski "Encyclopedia of Chart Patterns" —
the two references every international chart-pattern table (including his
poster) descends from.

This module owns:
  1. PATTERN16_LIBRARY — the canonical 16 (+ flat variants) with Persian names
     matching his poster, bias, entry-side expectation and the one-line rule.
  2. tail_slopes / classify16 — the honest two-edge classifier: edge roles are
     sanity-checked against price, slopes are measured on the TAIL (the last
     segment the eye sees), not the whole-window OLS compromise, and a WEDGE
     label must match the side price ENTERED from (HYPE 09-30 law: a narrowing
     structure entered from ABOVE after a vertical rally is NOT a rising wedge).
  3. detect_pivot_patterns — the pivot-sequence family the two-line fitter can
     never see: double top/bottom, head & shoulders (+inverse), cup & handle
     (+inverted), with neckline, measured move and entry side.

Nothing here decides a trade; it names and measures what the geometry is.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np

# ───────────────────────── canonical vocabulary ──────────────────────────
# bias = the pattern's MAJORITY breakout direction (E&M/Bulkowski stats);
# the actual break always decides (his doctrine: the close decides).
PATTERN16_LIBRARY: Dict[str, Dict] = {
    "WEDGE_FALLING": {"fa": "وج نزولی", "bias": "BULL", "shape": "converging", "entry": "ANY"},
    "WEDGE_RISING": {"fa": "وج صعودی", "bias": "BEAR", "shape": "converging", "entry": "ANY"},
    "WEDGE_EXPANDING_ASC": {"fa": "وج گسترشی صعودی", "bias": "NEUTRAL", "shape": "diverging", "entry": "ANY"},
    "WEDGE_EXPANDING_DESC": {"fa": "وج گسترشی نزولی", "bias": "NEUTRAL", "shape": "diverging", "entry": "ANY"},
    "TRIANGLE_ASCENDING": {"fa": "مثلث صعودی", "bias": "BULL", "shape": "converging", "entry": "ANY"},
    "TRIANGLE_DESCENDING": {"fa": "مثلث نزولی", "bias": "BEAR", "shape": "converging", "entry": "ANY"},
    "TRIANGLE_SYMMETRICAL": {"fa": "مثلث متقارن", "bias": "NEUTRAL", "shape": "converging", "entry": "ANY"},
    "CHANNEL_ASCENDING": {"fa": "کانال صعودی", "bias": "BULL", "shape": "parallel", "entry": "ANY"},
    "CHANNEL_DESCENDING": {"fa": "کانال نزولی", "bias": "BEAR", "shape": "parallel", "entry": "ANY"},
    "CHANNEL_HORIZONTAL": {"fa": "کانال افقی", "bias": "NEUTRAL", "shape": "parallel", "entry": "ANY"},
    "RECTANGLE": {"fa": "مستطیل", "bias": "NEUTRAL", "shape": "box", "entry": "ANY"},
    "TRENDLINE_ASCENDING": {"fa": "ترندلاین صعودی", "bias": "NEUTRAL", "shape": "single", "entry": "ANY"},
    "TRENDLINE_DESCENDING": {"fa": "ترندلاین نزولی", "bias": "NEUTRAL", "shape": "single", "entry": "ANY"},
    "TRENDLINE_HORIZONTAL": {"fa": "ترندلاین افقی", "bias": "NEUTRAL", "shape": "single", "entry": "ANY"},
    "NONE": {"fa": "—", "bias": "NEUTRAL", "shape": "single", "entry": "ANY"},
}


def info16(kind: str) -> Dict:
    k = str(kind or "").upper()
    lib = PATTERN16_LIBRARY.get(k)
    if lib is None:
        return dict(PATTERN16_LIBRARY["NONE"], key="NONE")
    return dict(lib, key=k)


# ───────────────────── honest two-edge classification ────────────────────
def tail_slope(price_at, n: int, start: int, tail: int = 12) -> float:
    """Per-bar slope of the line's LAST `tail` bars — the segment the eye
    actually reads. Whole-window OLS hides it (the HYPE 09-30 bug: a stale
    rally trendline made a topping structure read «دو ضلع با شیب صعودی»)."""
    try:
        k = max(2, min(int(tail), int(n) - int(start)))
        a = float(price_at(int(n) - k))
        b = float(price_at(int(n)))
        return (b - a) / float(k)
    except Exception:
        return 0.0


def entry_side(df, start: int, upper_at_n: float, lower_at_n: float) -> str:
    """«قیمت از کدام سمت وارد شده» — the side price entered the pattern from.

    E&M: a consolidation entered from BELOW on a rising leg is continuation
    territory; entered from ABOVE after a vertical blow-off it is a TOP being
    carved. Measured at the bar just before the pattern start: a close in the
    upper half of the band (or above it) = entered from ABOVE, else BELOW.
    """
    try:
        i = max(0, int(start) - 1)
        c = float(df["close"].iloc[i])
        mid = (float(upper_at_n) + float(lower_at_n)) / 2.0
        return "ABOVE" if c >= mid else "BELOW"
    except Exception:
        return "ANY"


def classify16(upper, lower, n: int, df=None, tail: int = 12) -> Tuple[str, Dict]:
    """R99q21 — DELEGATES to the single reference law (analysis.pattern_law).

    Returns (slug, meta) exactly as before, but the verdict now comes from
    PATTERN_LAW — the same code the renderer, the spot engine and the setup
    engines call — so one structure can no longer be named three different
    things in three lanes. `meta` carries the measured numbers and the `why`
    trail.

    The pivots-only trio (DOUBLE_TOP / DOUBLE_BOTTOM / HEAD_SHOULDERS and their
    inverses) is RETIRED per Viva 10-16 and is never returned from here.
    """
    try:
        from analysis.pattern_law import pair_metrics, classify_pair
        m = pair_metrics(upper, lower, int(n), df=df)
        meta: Dict = {"entry_side": m.get("entry_side", "ANY")}
        slug = classify_pair(m, meta)
        meta.update({k: m.get(k) for k in ("rel_u", "rel_l", "conv_ratio",
                                           "width_then", "width_now", "span")})
        return slug, meta
    except Exception as exc:            # never silent, never a wrong label
        return "NONE", {"error": str(exc)}

def _flag_pivots(df, i0: int, i1: int, atr_v: float = 0.0,
                 left: int = 2, right: int = 2) -> Tuple[List[Dict], List[Dict]]:
    """F05 — the REAL swing pivots of a consolidation window.

    Returns ([upper pivots], [lower pivots]) ordered oldest-first, each pivot
    carrying its bar index, price and timestamp. These are the anchors the
    flag/pennant edges are fitted on, so the drawn line is justified by the
    pivots and not by a blind OLS over every bar of the window.
    """
    up: List[Dict] = []
    lo: List[Dict] = []
    try:
        h = df["high"].astype(float).to_numpy()
        l = df["low"].astype(float).to_numpy()
        ts = df["timestamp"] if "timestamp" in df.columns else None
        n = len(h)
        for i in range(max(left, i0), min(n - right, i1)):
            if i - left >= i0 and h[i] >= h[i - left:i].max() and \
                    h[i] > h[i + 1:i + 1 + right].max():
                up.append({"index": int(i), "price": float(h[i]),
                           "ts": str(ts.iloc[i]) if ts is not None else ""})
            if i - left >= i0 and l[i] <= l[i - left:i].min() and \
                    l[i] < l[i + 1:i + 1 + right].min():
                lo.append({"index": int(i), "price": float(l[i]),
                           "ts": str(ts.iloc[i]) if ts is not None else ""})
        # The consolidation's LAST bars have no right-hand confirmation yet,
        # so the strict fractal drops the very pivots the edge is drawn from.
        # The two extreme bars of the window's tail are legitimate anchors of
        # the consolidation (they ARE the flag's edge), so they are added.
        _tail_hi = int(i1)
        if _tail_hi > 0 and _tail_hi < n:
            up.append({"index": _tail_hi, "price": float(h[_tail_hi]),
                       "ts": str(ts.iloc[_tail_hi]) if ts is not None else ""})
            lo.append({"index": _tail_hi, "price": float(l[_tail_hi]),
                       "ts": str(ts.iloc[_tail_hi]) if ts is not None else ""})
        # de-duplicate by index (a tail bar may already be a fractal pivot)
        up = list({p["index"]: p for p in up}.values())
        lo = list({p["index"]: p for p in lo}.values())
        # The consolidation's ENVELOPE is the edge: the highest high and the
        # lowest low of the window are the anchors of the flag's upper/lower
        # boundary. They are real pivots of the structure (the extreme bars
        # that define the flag's range), so they carry provenance.
        _seg_h = h[max(0, i0):min(n, i1 + 1)]
        _seg_l = l[max(0, i0):min(n, i1 + 1)]
        if len(_seg_h):
            _ah = int(np.argmax(_seg_h)) + max(0, i0)
            _al = int(np.argmin(_seg_l)) + max(0, i0)
            up.append({"index": _ah, "price": float(h[_ah]),
                       "ts": str(ts.iloc[_ah]) if ts is not None else ""})
            lo.append({"index": _al, "price": float(l[_al]),
                       "ts": str(ts.iloc[_al]) if ts is not None else ""})
        up = list({p["index"]: p for p in up}.values())
        lo = list({p["index"]: p for p in lo}.values())
        # A flag/pennant is a CHANNEL: the upper edge touches the window's
        # highs and the lower edge touches its lows. A strictly monotone
        # consolidation has only ONE strict fractal per side, so the ENVELOPE
        # pivots are added: the bars whose high (low) sits within a quarter
        # ATR of that side's extreme ARE touches of that edge, and each of
        # them is a real anchor of the drawn line.
        try:
            _tol = 0.25 * float(atr_v)
            if len(_seg_h):
                _top = float(_seg_h.max())
                _bot = float(_seg_l.min())
                for _i in range(max(0, i0), min(n, i1 + 1)):
                    if _top - float(h[_i]) <= _tol:
                        up.append({"index": int(_i), "price": float(h[_i]),
                                   "ts": str(ts.iloc[_i]) if ts is not None else ""})
                    if float(l[_i]) - _bot <= _tol:
                        lo.append({"index": int(_i), "price": float(l[_i]),
                                   "ts": str(ts.iloc[_i]) if ts is not None else ""})
        except Exception:
            pass
        up = list({p["index"]: p for p in up}.values())
        lo = list({p["index"]: p for p in lo}.values())
        # keep the strongest pivots when the window is noisy, but NEVER drop
        # the chronological spread — the edge is justified by pivots that sit
        # at DIFFERENT bars, not by several pivots on the same bar.
        up = sorted(up, key=lambda p: (-p["price"], p["index"]))[:6]
        lo = sorted(lo, key=lambda p: (p["price"], p["index"]))[:6]
        up.sort(key=lambda p: p["index"])
        lo.sort(key=lambda p: p["index"])
    except Exception:
        return [], []
    return up, lo


def detect_flag_pennant(df, atr_v: float, pole_bars: int = 12,
                        flag_bars: int = 22) -> list:
    """Retired standalone pattern family; Flag-Limit remains a zone concept."""
    return []


# ─────────────────── pivot-structure pattern detectors ───────────────────
def _swings(df, left: int = 3, right: int = 3, max_pts: int = 8) -> Tuple[List[Dict], List[Dict]]:
    """Fractal swing highs/lows (robust zigzag): a pivot dominates its `left`
    neighbours on both sides. Returns (highs, lows) newest-last."""
    try:
        h = df["high"].astype(float).to_numpy()
        l = df["low"].astype(float).to_numpy()
        n = len(h)
        highs, lows = [], []
        for i in range(left, n - right):
            # R63: STRICT on the right side — a flat top/bottom of equal
            # highs (tick-size plateaus) is ONE pivot (its first bar), never
            # two adjacent «tops» that hide the real double top.
            if h[i] >= h[i - left:i].max() and h[i] > h[i + 1:i + 1 + right].max():
                highs.append({"index": i, "price": float(h[i])})
            if l[i] <= l[i - left:i].min() and l[i] < l[i + 1:i + 1 + right].min():
                lows.append({"index": i, "price": float(l[i])})
        return highs[-max_pts:], lows[-max_pts:]
    except Exception:
        return [], []


def _neckline(lows: List[Dict], i0: int, i1: int) -> float:
    seg = [p["price"] for p in lows if i0 <= int(p["index"]) <= i1]
    return float(sum(seg) / len(seg)) if seg else 0.0


def detect_pivot_patterns(df, atr: float) -> List[Dict]:
    """RETIRED (Viva 10-16, verbatim: «دبل تاپ و دبل باتم و سر و شانه رو از اون ۱۶
    پترن کم بکن»). The pivots-only family is removed from the pattern set: those
    shapes have no reliable near-break geometry on a live scanner, and their
    necklines kept being published long after the move. The set the engines now
    speak is the 13 live patterns in analysis.pattern_law (wedges, triangles,
    channels, flags/pennants, rectangle, broadening) — each an edge-pair with
    an auditable breakout side.

    Kept (old payloads and call sites reference it) and returns an empty list,
    so nothing can resurrect the trio.
    """
    return []


def _detect_pivot_patterns_retired(df, atr: float) -> List[Dict]:
    out: List[Dict] = []
    try:
        if df is None or len(df) < 40 or atr <= 0:
            return out
        n = len(df) - 1
        highs, lows = _swings(df)
        tol = 0.60 * atr          # «هم‌سطح» = within 0.6 ATR (Bulkowski ~tight)
        min_gap = 4               # bars between the two tops/bottoms

        def _line(idx0: int, idx1: int, price: float, side: str = "HIGH") -> Dict:
            # side is the STAGING role (spot lane): a bear-pattern neckline is
            # SUPPORT (LOW — the break DOWN confirms); a bull-pattern neckline
            # is RESISTANCE (HIGH — the close ABOVE confirms).
            return {"side": side, "slope": 0.0, "intercept": float(price),
                    "x0": int(idx0), "x1": int(n), "points": []}

        # double TOP / head & shoulders (3 tops)
        if len(highs) >= 2:
            a, b = highs[-2], highs[-1]
            gap = int(b["index"]) - int(a["index"])
            if gap >= min_gap and abs(a["price"] - b["price"]) <= tol:
                mids = [p for p in lows if int(a["index"]) < int(p["index"]) < int(b["index"])]
                if mids:
                    neck = min(mids, key=lambda p: p["price"])
                    height = float(a["price"]) - float(neck["price"])
                    if height > 0.8 * atr:
                        # R62-ARENA (audit P5): a double TOP's neckline is the
                        # SUPPORT under it (break DOWN confirms) → LOW side.
                        neck_line = _line(int(neck["index"]), n, float(neck["price"]), "LOW")
                        neck_line["points"] = []
                        item = {"type": "DOUBLE_TOP", "shape": "single",
                                "lines": [neck_line],
                                "pivots": [a, neck, b],
                                "entry_side": "ABOVE",
                                "measured": round(height, 8),
                                "neckline": float(neck["price"])}
                        # upgrade to H&S when a MIDDLE top is the head
                        if len(highs) >= 3:
                            x, y, z = highs[-3], highs[-2], highs[-1]
                            shoulder = min(x["price"], z["price"])
                            if (int(z["index"]) - int(x["index"]) >= 2 * min_gap
                                    and y["price"] > shoulder + 0.6 * atr
                                    and abs(x["price"] - z["price"]) <= tol):
                                trs = [p for p in lows
                                       if int(x["index"]) < int(p["index"]) < int(z["index"])]
                                if len(trs) >= 2:
                                    nkl = sum(p["price"] for p in trs) / len(trs)
                                    if y["price"] - nkl > 1.2 * atr:
                                        item = {"type": "HEAD_SHOULDERS", "shape": "single",
                                                "lines": [_line(int(trs[0]["index"]), n, nkl, "LOW")],
                                                "pivots": [x, trs[0], y, trs[-1], z],
                                                "entry_side": "ABOVE",
                                                "measured": round(y["price"] - nkl, 8),
                                                "neckline": float(nkl)}
                        out.append(item)
        # double BOTTOM / inverse H&S (3 lows)
        if len(lows) >= 2:
            a, b = lows[-2], lows[-1]
            gap = int(b["index"]) - int(a["index"])
            if gap >= min_gap and abs(a["price"] - b["price"]) <= tol:
                mids = [p for p in highs if int(a["index"]) < int(p["index"]) < int(b["index"])]
                if mids:
                    neck = max(mids, key=lambda p: p["price"])
                    height = float(neck["price"]) - float(a["price"])
                    if height > 0.8 * atr:
                        item = {"type": "DOUBLE_BOTTOM", "shape": "single",
                                "lines": [_line(int(neck["index"]), n, float(neck["price"]), "HIGH")],
                                "pivots": [a, neck, b],
                                "entry_side": "BELOW",
                                "measured": round(height, 8),
                                "neckline": float(neck["price"])}
                        if len(lows) >= 3:
                            x, y, z = lows[-3], lows[-2], lows[-1]
                            shoulder = max(x["price"], z["price"])
                            if (int(z["index"]) - int(x["index"]) >= 2 * min_gap
                                    and y["price"] < shoulder - 0.6 * atr
                                    and abs(x["price"] - z["price"]) <= tol):
                                trs = [p for p in highs
                                       if int(x["index"]) < int(p["index"]) < int(z["index"])]
                                if len(trs) >= 2:
                                    nkl = sum(p["price"] for p in trs) / len(trs)
                                    if nkl - y["price"] > 1.2 * atr:
                                        item = {"type": "INV_HEAD_SHOULDERS", "shape": "single",
                                                "lines": [_line(int(trs[0]["index"]), n, nkl, "HIGH")],
                                                "pivots": [x, trs[0], y, trs[-1], z],
                                                "entry_side": "BELOW",
                                                "measured": round(nkl - y["price"], 8),
                                                "neckline": float(nkl)}
                        out.append(item)
        # CUP & HANDLE (+inverted): rounded base = far-apart equal extremes with
        # a shallow middle, then a small pullback (handle) near the rim.
        if len(highs) >= 2 and len(df) >= 60:
            a, b = highs[0], highs[-1]
            if int(b["index"]) - int(a["index"]) >= 30 \
                    and abs(a["price"] - b["price"]) <= 1.2 * tol:
                seg_l = [p for p in lows if int(a["index"]) < int(p["index"]) < int(b["index"])]
                if seg_l:
                    base = min(p["price"] for p in seg_l)
                    depth = float(a["price"]) - base
                    rim = min(a["price"], b["price"])
                    if depth > 1.5 * atr:
                        handle = [p for p in lows if int(p["index"]) > int(b["index"])
                                  and p is not b]
                        handle_depth = (float(df["high"].iloc[int(b["index"]):n + 1].max())
                                        - float(df["low"].iloc[int(b["index"]):n + 1].min()))
                        if handle_depth <= 0.5 * depth:   # shallow handle (O'Neil ≤⅓–½)
                            item = {"type": "CUP_HANDLE", "shape": "single",
                                    "lines": [_line(int(b["index"]), n, rim, "HIGH")],
                                    "pivots": [a, {"index": int(seg_l[len(seg_l) // 2]["index"]),
                                                   "price": base}, b],
                                    "entry_side": "BELOW",
                                    "measured": round(depth, 8),
                                    "neckline": float(rim)}
                            out.append(item)
    except Exception:
        return out
    return out
