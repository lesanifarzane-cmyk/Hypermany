"""engine_spot — انجین نهایی اسپات (لایهٔ سیاست روی viva_geometry).

قوانین: فقط لانگ؛ شکست نزولی = هشدار/ابطال، نه شورت. چهار تایم‌فریم اسپات
(4h·1d·3d·1w) از همین یک انجین و همین یک هستهٔ هندسه استفاده می‌کنند.
چارت = ترید (G1): رندر فقط خروجی analyze() را می‌کشد، هرگز دوباره کشف نمی‌کند.
"""
from __future__ import annotations

from typing import Dict, List, Optional

import math
import pandas as pd

from analysis import viva_geometry as vg

# Spot-only 2026-11 quality contract.  8h/12h were synthetic trigger views and
# produced repeated low-quality identities; they are not legal publication
# timeframes anymore.  Keep this list independent from every futures profile.
SPOT_TFS = ["4h", "1d", "3d", "1w"]

# Adaptive analysis depths.  The detector compares current structure at
# multiple scales instead of forcing every market into one short window.  A
# frame shorter than 150 bars is unknown and therefore fails closed; when the
# venue/history store has it, 420 bars supplies the required >350 view.
SPOT_ANALYSIS_WINDOWS = (150, 210, 280, 350, 420)


def spot_analysis_windows(frame_length: int) -> tuple[int, ...]:
    """Available Spot windows, including the exact tail when it is between bins."""
    try:
        n = int(frame_length)
    except (TypeError, ValueError):
        return ()
    if n < SPOT_ANALYSIS_WINDOWS[0]:
        return ()
    out = [w for w in SPOT_ANALYSIS_WINDOWS if w <= n]
    capped = min(n, SPOT_ANALYSIS_WINDOWS[-1])
    if capped not in out:
        out.append(capped)
    return tuple(sorted(set(out)))


# Compatibility name for read-only diagnostics.  Runtime selection is adaptive
# through ``spot_analysis_windows``; no fixed per-timeframe short lookback is
# permitted by the public geometry contract.
SPOT_LOOKBACK = {tf: SPOT_ANALYSIS_WINDOWS[-1] for tf in SPOT_TFS}

_FA = {"CHANNEL_FLAT": "کانال افقی", "BROADENING": "گوهٔ پهن‌شونده",
       "BROADENING_WEDGE_ASC": "کانال پهن‌شوندهٔ صعودی",
       "BROADENING_WEDGE_DESC": "کانال پهن‌شوندهٔ نزولی",
       "CHANNEL_ASCENDING_BROAD": "کانال صعودی باز",
       "CHANNEL_DESCENDING_BROAD": "کانال نزولی باز",
       "DOUBLE_TOP": "سقف دوقلو", "DOUBLE_BOTTOM": "کف دوقلو",
       "HEAD_SHOULDERS": "سر و شانه", "INV_HEAD_SHOULDERS": "سر و شانهٔ معکوس",
       "CUP_HANDLE": "فنجان و دسته", "INV_CUP_HANDLE": "فنجان و دستهٔ معکوس"}


def _fa(slug: str) -> str:
    try:
        from analysis.patterns16 import PATTERN16_LIBRARY
        if slug in PATTERN16_LIBRARY:
            return PATTERN16_LIBRARY[slug]["fa"]
    except Exception:
        pass
    return _FA.get(slug, slug.replace("_", " ").title())



PIVOT_ENTRY_EDGE = {"DOUBLE_TOP": "LOWER", "HEAD_SHOULDERS": "LOWER",
                    "INV_CUP_HANDLE": "LOWER", "DOUBLE_BOTTOM": "UPPER",
                    "INV_HEAD_SHOULDERS": "UPPER", "CUP_HANDLE": "UPPER"}


def _pivot_gate(res, brk):
    """دکترین الگوهای پیوتی: ورود فقط از شکست خط گردن؛ شکست سمت مقابل = ابطال."""
    if res.kind != "pivot_pattern":
        return brk
    allowed = PIVOT_ENTRY_EDGE.get(res.slug)
    if allowed and brk["edge"] and brk["edge"] != allowed:
        return dict(brk, status="INVALIDATED", gate_note=f"شکست {brk['edge']} = ابطال الگو")
    return brk

def _canonical_spot_slug(res) -> str:
    """Map detector-internal names to the exact public eleven-family law.

    This mapping is Spot-owned.  No alias is written back to the shared
    pattern libraries and no futures detector sees it.
    """
    try:
        from analysis.geometry_contract import canonical_family
        raw = str(getattr(res, "slug", "") or "").upper()
        direct = canonical_family(raw)
        if direct:
            return direct
        aliases = {
            "RECTANGLE_BULL": "RECTANGLE_BULLISH",
            "RECTANGLE_BEAR": "RECTANGLE_BEARISH",
            "CHANNEL_ASCENDING_BROAD": "BROADENING_ASCENDING",
            "BROADENING_WEDGE_ASC": "BROADENING_ASCENDING",
            "CHANNEL_DESCENDING_BROAD": "BROADENING_DESCENDING",
            "BROADENING_WEDGE_DESC": "BROADENING_DESCENDING",
        }
        if raw in aliases:
            return aliases[raw]
        if raw == "CHANNEL_FLAT":
            direction = str(getattr(getattr(res, "leg", None), "direction", "") or "").upper()
            if direction == vg.UP:
                return "RECTANGLE_BULLISH"
            if direction == vg.DOWN:
                return "RECTANGLE_BEARISH"
            return ""
        if raw == "BROADENING":
            centre = (float(res.upper.slope) + float(res.lower.slope)) / 2.0
            if centre > 1e-8:
                return "BROADENING_ASCENDING"
            if centre < -1e-8:
                return "BROADENING_DESCENDING"
        return ""
    except Exception:
        return ""


def _standard_wick_anchor(line, frame: pd.DataFrame) -> bool:
    """Every defining anchor must equal that candle's standard wick tip.

    ``viva_geometry`` may demote a demonstrably abnormal spike to its body for
    generic consumers.  Spot is stricter: such a point is not a public anchor;
    the candidate is skipped rather than drawing a body-anchored/floating line.
    """
    try:
        anchors = tuple(getattr(line, "anchor_points", ()) or ())
        if len(anchors) < 2:
            return False
        high_side = str(getattr(line, "side", "") or "").lower() == "upper"
        col = "high" if high_side else "low"
        n = len(frame)
        for idx, price in anchors:
            i = int(idx)
            if not 0 <= i < n:
                return False
            wick = float(frame[col].iloc[i])
            if not math.isclose(float(price), wick, rel_tol=1e-8,
                                abs_tol=max(1e-10, abs(wick) * 1e-10)):
                return False
        return True
    except Exception:
        return False


def _spot_pattern_contract(res, frame: pd.DataFrame) -> tuple[bool, str, float]:
    """Detector-side 11-family, 3+2, wick and edge-balance contract."""
    slug = _canonical_spot_slug(res)
    if not slug:
        return False, "NON_CANONICAL_SPOT_FAMILY", 0.0
    try:
        upper, lower = res.upper, res.lower
        if upper is None or lower is None:
            return False, "PATTERN_REQUIRES_TWO_COMPLETE_EDGES", 0.0
        tu = sorted({int(x) for x in (upper.touches or ())})
        tl = sorted({int(x) for x in (lower.touches or ())})
        if min(len(tu), len(tl)) < 2 or max(len(tu), len(tl)) < 3:
            return False, "PATTERN_TOUCH_LAW_3_PLUS_2", 0.0
        if not (_standard_wick_anchor(upper, frame)
                and _standard_wick_anchor(lower, frame)):
            return False, "ANCHOR_NOT_STANDARD_WICK_TIP", 0.0
        spans = (max(tu) - min(tu), max(tl) - min(tl))
        if min(spans) <= 0 or min(spans) / max(spans) < 0.50:
            return False, "EDGE_EVIDENCE_SPAN_IMBALANCE", 0.0
        union = max(max(tu), max(tl)) - min(min(tu), min(tl))
        weak = min(len(tu), len(tl))
        total = len(tu) + len(tl)
        balance = min(spans) / max(spans)
        recency = min(max(tu), max(tl)) / max(1, len(frame) - 1)
        quality = (100.0 * weak + 18.0 * total + 0.35 * min(union, 420)
                   + 35.0 * balance + 25.0 * recency
                   + float(getattr(res, "score", 0.0) or 0.0))
        return True, slug, float(quality)
    except Exception:
        return False, "SPOT_GEOMETRY_MALFORMED", 0.0


def _shape_name(res, frame: Optional[pd.DataFrame] = None) -> str:
    """One public name: exactly the canonical Spot family selected above."""
    _ = frame
    return _canonical_spot_slug(res)


def best_pattern(df: pd.DataFrame, tf: str, lookback: Optional[int] = None):
    """Best valid member of the eleven-family law across adaptive windows.

    Every fit keeps the exact defining wick pair and the strict same-side pivot
    envelope.  Invalid 2+2/half/imbalanced geometries never participate in
    ranking, so a high legacy score cannot force a public shape.
    """
    if df is None or len(df) < SPOT_ANALYSIS_WINDOWS[0]:
        return None
    windows = ((min(int(lookback), len(df)),) if lookback is not None
               else spot_analysis_windows(len(df)))
    candidates = []
    seen = set()
    for window in windows:
        if int(window) < SPOT_ANALYSIS_WINDOWS[0]:
            continue
        try:
            fitted = vg.fit_patterns(
                df, lookback=int(window), max_results=18, robust=False,
                exact_anchors=True, strict_envelope=True,
                principal_strength_ranking=True)
        except Exception:
            continue
        for res in fitted:
            ok, slug_or_reason, quality = _spot_pattern_contract(res, df)
            if not ok:
                continue
            try:
                identity = (slug_or_reason,
                            tuple(res.upper.anchor_points or ()),
                            tuple(res.lower.anchor_points or ()))
            except Exception:
                identity = (slug_or_reason, id(res))
            if identity in seen:
                continue
            seen.add(identity)
            res.slug = slug_or_reason
            res.meta = dict(res.meta or {})
            res.meta.update({
                "spot_analysis_window": int(window),
                "spot_geometry_quality": float(quality),
                "spot_touch_law": "3_PLUS_2",
                "spot_edge_span_ratio_min": 0.50,
                "spot_standard_wick_anchors": True,
                "spot_strict_extension_envelope": True,
            })
            candidates.append((float(quality), res))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1]


def best_single_trendline(df: pd.DataFrame, tf: str,
                          lookback: Optional[int] = None) -> Optional[Dict]:
    """Real 3-touch single-line fallback after all eleven patterns fail.

    It reuses Spot's exact-pair/strict-envelope fitter but never creates an
    opposite edge.  Standard wick-tip anchors are mandatory; a body-demoted
    outlier is skipped rather than painted as a public line.
    """
    if tf not in SPOT_TFS or df is None or len(df) < SPOT_ANALYSIS_WINDOWS[0]:
        return None
    windows = ((min(int(lookback), len(df)),) if lookback is not None
               else spot_analysis_windows(len(df)))
    best = None
    seen = set()
    for window in windows:
        if int(window) < SPOT_ANALYSIS_WINDOWS[0]:
            continue
        offset = len(df) - int(window)
        view = df.tail(int(window)).reset_index(drop=True)
        try:
            logged = vg.log_ohlc(view)
            atr = vg.atr_log(logged)
            pivots = vg.zigzag_pivots(
                logged, atr, spikes=vg.spike_mask(logged, atr),
                confirmed_only=True)
        except Exception:
            continue
        for side in ("upper", "lower"):
            try:
                lines = vg._side_lines(  # Spot-owned use of the shared fitter
                    logged, pivots, side, atr, len(view), max_cand=18,
                    robust=False, exact_anchors=True, strict_envelope=True)
            except Exception:
                lines = []
            for local_line in lines:
                try:
                    line = vg._shift(local_line, offset)
                    touches = sorted({int(x) for x in (line.touches or ())})
                    if len(touches) < 3:
                        continue
                    span = max(touches) - min(touches)
                    if span < 24 or not _standard_wick_anchor(line, df):
                        continue
                    identity = (side, tuple(line.anchor_points or ()))
                    if identity in seen:
                        continue
                    seen.add(identity)
                    log10_slope = float(line.slope) / math.log(10.0)
                    if abs(log10_slope) <= 1e-6:
                        slug = "STATIC_HORIZONTAL"
                    elif float(line.slope) > 0:
                        slug = "DYNAMIC_ASCENDING"
                    else:
                        slug = "DYNAMIC_DESCENDING"
                    last = max(touches)
                    recency = last / max(1, len(df) - 1)
                    quality = (120.0 * len(touches) + 0.55 * min(span, 420)
                               + 30.0 * recency)
                    item = {
                        "engine": "SPOT", "tf": tf, "kind": "single_line",
                        "slug": slug, "name_slug": slug, "line": line,
                        "side": "HIGH" if side == "upper" else "LOW",
                        "x0": min(touches), "x1": max(touches),
                        "analysis_window": int(window),
                        "geometry_quality": float(quality),
                        "touch_count": len(touches),
                        "standard_wick_anchors": True,
                        "strict_extension_envelope": True,
                    }
                    if best is None or quality > best[0]:
                        best = (quality, item)
                except Exception:
                    continue
    return best[1] if best else None


def analyze(df: pd.DataFrame, tf: str, lookback: Optional[int] = None) -> Optional[Dict]:
    """خروجی کامل برای رندر و کارت اسپات؛ هندسه از هستهٔ واحد، بدون کشف دوم."""
    if tf not in SPOT_TFS:
        raise ValueError(f"TF اسپات نامعتبر: {tf} — مجاز: {SPOT_TFS}")
    res = best_pattern(df, tf, lookback)
    if res is None:
        return None
    L = vg.log_ohlc(df)
    atr = vg.atr_log(L)
    brk = _pivot_gate(res, vg.breakout_lifecycle(df, res, atr))
    edge = brk["edge"] or res.outlook.get("likely_edge")
    direction = vg.UP if edge == "UPPER" else vg.DOWN
    line = res.upper if edge == "UPPER" else res.lower
    ev = brk["event_index"]
    level = line.price_at(ev if ev is not None else len(df) - 1)
    target = vg.measured_target(res.slug, res.meta, level, direction)
    view = vg.choose_view(df, res,
                                target if brk["status"] != "INSIDE" else None, tf=tf)

    actionable = False
    alert = None
    if direction == vg.UP and brk["status"] in ("BREAK_UP_CLOSED", "RETEST_UP") \
            and brk["quality"] in ("STRONG", "OK"):
        actionable = True                      # لانگ اسپات
    elif direction == vg.DOWN and brk["status"] in ("BREAK_DOWN_CLOSED", "RETEST_DOWN"):
        alert = "هشدار نزولی: شکست ضلع پایین — اسپات شورت نمی‌زند؛ محافظت/خروج"
    elif brk["status"] == "INSIDE":
        c = float(L["close"][-1])
        if c > line.price_at(len(df) - 1) * (1 - 0.01) and edge == "UPPER":
            alert = "نزدیک به شکست صعودی — در انتظار کلوز معتبر"

    _name9 = _shape_name(res, df)
    return {
        "engine": "SPOT", "tf": tf, "slug": res.slug, "name_slug": _name9,
        "fa": _fa(_name9),
        "kind": res.kind, "result": res,
        "upper": res.upper, "lower": res.lower, "neckline": res.neckline,
        "x0": res.x0, "x1": res.x1,
        "entry_side": res.leg.direction, "bias": res.outlook.get("bias"),
        "breakout": brk, "direction": direction,
        "level": level, "target": target, "view": view, "atr": atr,
        "actionable_long": actionable, "alert": alert,
        "analysis_window": int((res.meta or {}).get("spot_analysis_window") or 0),
        "geometry_quality": float((res.meta or {}).get("spot_geometry_quality") or 0.0),
        "roles": res.outlook,
    }


def scan(frames: Dict[str, pd.DataFrame]) -> List[Dict]:
    """اسکن چند تایم‌فریم؛ هر TF مستقل (قانون r56: بریک هر TF مستقل منتشر می‌شود)."""
    out = []
    for tf in SPOT_TFS:
        df = frames.get(tf)
        if df is None or len(df) < 60:
            continue
        a = analyze(df, tf)
        if a:
            out.append(a)
    return out
