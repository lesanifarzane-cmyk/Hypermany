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

# Adaptive analysis depths.  Local/3-day structures still need at least 150
# candles.  Weekly is different: the durable daily store currently gives most
# established altcoins about 114–143 complete Monday weeks, and the former
# universal 150-bar floor silently disabled their entire 1w path.  Ninety
# weekly candles is still roughly 21 months and remains behind the exact-wick,
# 3+2-touch, balanced-span and strict-extension public gates below.
SPOT_ANALYSIS_WINDOWS = (150, 210, 280, 350, 420, 560, 700, 800)
SPOT_WEEKLY_ANALYSIS_WINDOWS = (90, 120, 150, 210, 280, 350, 420)


def spot_min_analysis_bars(tf: str = "") -> int:
    """Smallest honest detector tape for one Spot timeframe."""
    return (SPOT_WEEKLY_ANALYSIS_WINDOWS[0]
            if str(tf or "").lower() == "1w"
            else SPOT_ANALYSIS_WINDOWS[0])

# A public Spot rail is defined by standard wick tips at radius two.  Radius
# three erased the clean INJ weekly/live high and made the detector structurally
# unable to recover the supplied reference.  The 0.60-ATR local / 0.80-ATR
# aggregated-macro contact bands only count independent standard pivots around
# an immutable exact-pair equation; defining anchors remain zero-tolerance.
SPOT_PIVOT_RADIUS = 2
SPOT_TOUCH_TOLERANCE_ATR = 0.60
SPOT_MACRO_TOUCH_TOLERANCE_ATR = 0.80
SPOT_SIDE_CANDIDATE_LIMIT = 10


def spot_touch_tolerance_atr(tf: str) -> float:
    """Aggregation-aware contact band; defining wick anchors remain exact."""
    return (SPOT_MACRO_TOUCH_TOLERANCE_ATR
            if str(tf or "").lower() in {"3d", "1w"}
            else SPOT_TOUCH_TOLERANCE_ATR)

# Selection is live-edge first, then structure.  Distance is bucketed rather
# than minimized candle-by-candle so a tiny late stub cannot beat a broader
# 3+2 rail for being a few tenths of ATR nearer.  On 4h/1d, an enormous stale
# opposite edge is also placed in a lower compactness band; 3d/1w intentionally
# retain their wide macro envelopes.
SPOT_ACTIVE_EDGE_BAND_ATR = 3.0
SPOT_COMPACT_WIDTH_BAND_ATR = 8.0
# Local horizons have a reference-sized evidence span: roughly eighteen days
# on 4h and seven weeks on daily.  Prefer proximity to that span rather than
# blindly rewarding the oldest rail; macro 3d/1w continues to reward breadth.
SPOT_LOCAL_EVIDENCE_TARGET_BARS = {"4h": 110, "1d": 50}


def spot_analysis_windows(frame_length: int, tf: str = "") -> tuple[int, ...]:
    """Available Spot windows, including the exact tail between named bins.

    The optional timeframe keeps the historical one-argument contract intact:
    callers that do not identify a timeframe retain the conservative 150-bar
    floor; only the explicit weekly lane receives the 90/120-bar macro views.
    """
    try:
        n = int(frame_length)
    except (TypeError, ValueError):
        return ()
    windows = (SPOT_WEEKLY_ANALYSIS_WINDOWS
               if str(tf or "").lower() == "1w"
               else SPOT_ANALYSIS_WINDOWS)
    if n < windows[0]:
        return ()
    out = [w for w in windows if w <= n]
    capped = min(n, windows[-1])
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


def _spot_standard_pivots(logged, atr: float):
    """Spot-owned, standard-wick pivot census used by fit and both gates."""
    return vg.zigzag_pivots(
        logged, atr, k=SPOT_PIVOT_RADIUS,
        spikes=vg.spike_mask(logged, atr), confirmed_only=True,
        standard_wick_tips_only=True)


def _public_extension_envelope(
        line, frame: pd.DataFrame, analysis_window: int = 0,
        touch_tolerance_atr: float = SPOT_TOUCH_TOLERANCE_ATR) -> bool:
    """Replay exact-wick pivots and breakout-tail semantics on the fit window.

    This is a real recomputation, not a trusted metadata stamp.  The defining
    line start, adaptive tail and ATR-qualified confirmed pivots are rebuilt
    from OHLC, so ranking can skip a candidate the independent publication
    gate would reject without weakening the envelope contract.
    """
    try:
        side = str(getattr(line, "side", "") or "").lower()
        if side not in {"upper", "lower"}:
            return False
        high_side = side == "upper"
        n = len(frame)
        window = min(n, max(7, int(analysis_window or n)))
        offset = n - window
        view = frame.tail(window).reset_index(drop=True)
        logged = vg.log_ohlc(view)
        atr = float(vg.atr_log(logged))
        pivots = _spot_standard_pivots(logged, atr)
        same_side = [p for p in pivots
                     if p.get("kind") == ("H" if high_side else "L")]
        pivot_indices = {int(p["index"]) + offset for p in same_side}
        anchors = {int(i) for i, _ in (getattr(line, "anchor_points", ()) or ())}
        touches = {int(i) for i in (getattr(line, "touches", ()) or ())}
        if len(anchors) != 2 or not anchors.issubset(pivot_indices):
            return False
        if not touches or not touches.issubset(pivot_indices):
            return False
        # Recount every declared contact from OHLC.  A touch may be within the
        # public 0.60-ATR band, but the two defining anchors were already
        # checked above for exact equality to their standard wick tips.
        wick_key = "high" if high_side else "low"
        for idx in touches:
            local = int(idx) - offset
            if not 0 <= local < len(view):
                return False
            wick_log = float(logged[wick_key][local])
            line_log = float(line.at(idx))
            eps = max(1e-12, 1e-10 * max(abs(wick_log), abs(line_log), 1.0))
            if (abs(wick_log - line_log)
                    > float(touch_tolerance_atr) * atr + eps):
                return False

        start = max(offset, int(getattr(line, "first_index", offset) or offset))
        if start != max(offset, min(touches)):
            return False
        tail_cut = n
        while tail_cut > start + 1:
            idx = tail_cut - 1
            local = idx - offset
            line_log = float(line.at(idx))
            close_log = float(logged["close"][local])
            outside = (close_log > line_log + vg.CLOSE_VIOL_ATR * atr
                       if high_side else
                       close_log < line_log - vg.CLOSE_VIOL_ATR * atr)
            if not outside:
                break
            tail_cut -= 1
        for point in same_side:
            idx = int(point["index"]) + offset
            if idx < start or idx >= tail_cut:
                continue
            pivot_log = float(point["price"])
            line_log = float(line.at(idx))
            eps = max(1e-12, 1e-10 * max(abs(pivot_log), abs(line_log), 1.0))
            if high_side and pivot_log > line_log + eps:
                return False
            if not high_side and pivot_log < line_log - eps:
                return False
        return True
    except Exception:
        return False


def _spot_pattern_contract(
        res, frame: pd.DataFrame, analysis_window: int = 0,
        touch_tolerance_atr: float = SPOT_TOUCH_TOLERANCE_ATR
) -> tuple[bool, str, float]:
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
        if not (_public_extension_envelope(
                    upper, frame, analysis_window, touch_tolerance_atr)
                and _public_extension_envelope(
                    lower, frame, analysis_window, touch_tolerance_atr)):
            return False, "EXTENSION_PIVOT_IGNORED", 0.0
        spans = (max(tu) - min(tu), max(tl) - min(tl))
        if min(spans) <= 0 or min(spans) / max(spans) < 0.50:
            return False, "EDGE_EVIDENCE_SPAN_IMBALANCE", 0.0
        union = max(max(tu), max(tl)) - min(min(tu), min(tl))
        weak = min(len(tu), len(tl))
        total = len(tu) + len(tl)
        balance = min(spans) / max(spans)
        recency = min(max(tu), max(tl)) / max(1, len(frame) - 1)
        # Deep 560/700-bar candidates must receive credit for their complete
        # evidence span; retaining the former 420 cap made a short rectangle
        # outrank the source-faithful INJ/1d macro triangle by 5.5 points.
        quality = (100.0 * weak + 18.0 * total + 0.35 * union
                   + 35.0 * balance + 25.0 * recency
                   + float(getattr(res, "score", 0.0) or 0.0))
        return True, slug, float(quality)
    except Exception:
        return False, "SPOT_GEOMETRY_MALFORMED", 0.0


def _shape_name(res, frame: Optional[pd.DataFrame] = None) -> str:
    """One public name: exactly the canonical Spot family selected above."""
    _ = frame
    return _canonical_spot_slug(res)


def _spot_live_selection_rank(tf: str, *, upper_distance_atr: float,
                              live_width_atr: float, live_supported: bool,
                              evidence_union: int,
                              evidence_quality: float) -> tuple:
    """Rank a valid geometry by the actionable live edge, then real evidence.

    Spot is LONG-only, so the actionable edge is the upper rail.  Distances are
    grouped into 3-ATR bands.  Short/mid views then prefer a reference-sized
    local span and demote an opposite edge more than eight ATR away; this stops
    an older daily rail from beating the early-October structure merely because
    it is older.  Macro 3d/1w structures retain their honest wide envelopes and
    reward breadth.
    """
    distance = max(0.0, float(upper_distance_atr))
    width = max(0.0, float(live_width_atr))
    proximity_band = int(math.floor(distance / SPOT_ACTIVE_EDGE_BAND_ATR))
    supported = 1 if bool(live_supported) else 0
    local_tf = str(tf or "").lower()
    if local_tf in SPOT_LOCAL_EVIDENCE_TARGET_BARS:
        width_band = int(math.floor(width / SPOT_COMPACT_WIDTH_BAND_ATR))
        target_span = int(SPOT_LOCAL_EVIDENCE_TARGET_BARS[local_tf])
        span_error = abs(int(evidence_union) - target_span)
        return (-proximity_band, supported, -width_band, -span_error,
                float(evidence_quality), -distance)
    return (-proximity_band, supported, float(evidence_quality),
            int(evidence_union), -distance)


def best_pattern(df: pd.DataFrame, tf: str, lookback: Optional[int] = None):
    """Best valid member of the eleven-family law across adaptive windows.

    Every fit keeps an exact standard-wick defining pair and independently
    replays the 3+2 envelope.  Selection then asks which actionable upper rail
    price is interacting with now; full width is not misused as a staleness
    proxy for legitimate weekly/3-day macro structures.
    """
    minimum = spot_min_analysis_bars(tf)
    if df is None or len(df) < minimum:
        return None
    windows = ((min(int(lookback), len(df)),) if lookback is not None
               else spot_analysis_windows(len(df), tf))
    candidates = []
    seen = set()
    touch_tolerance = spot_touch_tolerance_atr(tf)
    try:
        logged_frame = vg.log_ohlc(df)
        frame_atr = max(float(vg.atr_log(logged_frame)), 1e-12)
        live_log = float(logged_frame["close"][-1])
    except Exception:
        return None
    last = len(df) - 1
    for window in windows:
        if int(window) < minimum:
            continue
        try:
            fitted = vg.fit_patterns(
                df, lookback=int(window), max_results=100, robust=False,
                exact_anchors=True, strict_envelope=True,
                principal_strength_ranking=True,
                standard_wick_tips_only=True,
                pivot_radius=SPOT_PIVOT_RADIUS,
                touch_tolerance_atr=touch_tolerance,
                side_candidate_limit=SPOT_SIDE_CANDIDATE_LIMIT,
                start_at_first_touch=True)
        except Exception:
            continue
        for res in fitted:
            ok, slug_or_reason, evidence_quality = _spot_pattern_contract(
                res, df, analysis_window=int(window),
                touch_tolerance_atr=touch_tolerance)
            if not ok:
                continue
            try:
                tu = sorted({int(x) for x in (res.upper.touches or ())})
                tl = sorted({int(x) for x in (res.lower.touches or ())})
                weak_latest = min(max(tu), max(tl))
                weak_age = max(0, last - weak_latest)
                active_age = max(0, last - max(tu))
                upper_log = float(res.upper.at(last))
                lower_log = float(res.lower.at(last))
                upper_distance_atr = abs(live_log - upper_log) / frame_atr
                live_width_atr = max(0.0, upper_log - lower_log) / frame_atr
                inside = bool(lower_log <= live_log <= upper_log)
                # A fresh upside break remains eligible; a structure whose
                # lower premise is already materially broken is demoted.
                live_supported = bool(
                    live_log >= lower_log - vg.CLOSE_VIOL_ATR * frame_atr)
                union = max(max(tu), max(tl)) - min(min(tu), min(tl))
                rank = _spot_live_selection_rank(
                    tf, upper_distance_atr=upper_distance_atr,
                    live_width_atr=live_width_atr,
                    live_supported=live_supported,
                    evidence_union=union,
                    evidence_quality=evidence_quality)
                # Comparable reporting/cross-TF score.  Internal selection uses
                # the auditable tuple above, never this lossy scalar.
                quality = (float(evidence_quality)
                           - 50.0 * float(upper_distance_atr))
                identity = (slug_or_reason,
                            tuple(res.upper.anchor_points or ()),
                            tuple(res.lower.anchor_points or ()))
            except Exception:
                continue
            if identity in seen:
                continue
            seen.add(identity)
            res.slug = slug_or_reason
            res.meta = dict(res.meta or {})
            res.meta.update({
                "spot_analysis_window": int(window),
                "spot_geometry_quality": float(quality),
                "spot_evidence_quality": float(evidence_quality),
                "spot_weak_edge_age_bars": int(weak_age),
                "spot_active_edge_age_bars": int(active_age),
                "spot_active_edge_distance_atr": float(upper_distance_atr),
                "spot_live_width_atr": float(live_width_atr),
                "spot_inside_envelope": bool(inside),
                "spot_live_supported": bool(live_supported),
                "spot_evidence_union_bars": int(union),
                "spot_selection_rank": list(rank),
                "spot_selection_law": (
                    "UPPER_LIVE_3ATR_BAND_THEN_SUPPORTED_THEN_"
                    "REFERENCE_SPAN_LOCAL_OR_EVIDENCE_MACRO_V3"),
                "spot_touch_law": "3_PLUS_2",
                "spot_edge_span_ratio_min": 0.50,
                "spot_standard_wick_anchors": True,
                "spot_pivot_radius": SPOT_PIVOT_RADIUS,
                "spot_touch_tolerance_atr": float(touch_tolerance),
                "spot_strict_extension_envelope": True,
            })
            candidates.append((rank, res))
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
    minimum = spot_min_analysis_bars(tf)
    if tf not in SPOT_TFS or df is None or len(df) < minimum:
        return None
    windows = ((min(int(lookback), len(df)),) if lookback is not None
               else spot_analysis_windows(len(df), tf))
    best = None
    seen = set()
    touch_tolerance = spot_touch_tolerance_atr(tf)
    for window in windows:
        if int(window) < minimum:
            continue
        offset = len(df) - int(window)
        view = df.tail(int(window)).reset_index(drop=True)
        try:
            logged = vg.log_ohlc(view)
            atr = vg.atr_log(logged)
            pivots = _spot_standard_pivots(logged, atr)
        except Exception:
            continue
        for side in ("upper", "lower"):
            try:
                lines = vg._side_lines(  # Spot-owned use of the shared fitter
                    logged, pivots, side, atr, len(view),
                    max_cand=max(18, SPOT_SIDE_CANDIDATE_LIMIT),
                    robust=False, exact_anchors=True, strict_envelope=True,
                    touch_tolerance_atr=touch_tolerance,
                    start_at_first_touch=True)
            except Exception:
                lines = []
            for local_line in lines:
                try:
                    line = vg._shift(local_line, offset)
                    touches = sorted({int(x) for x in (line.touches or ())})
                    if len(touches) < 3:
                        continue
                    span = max(touches) - min(touches)
                    if (span < 24 or not _standard_wick_anchor(line, df)
                            or not _public_extension_envelope(
                                line, df, analysis_window=int(window),
                                touch_tolerance_atr=touch_tolerance)):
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
                        "pivot_radius": SPOT_PIVOT_RADIUS,
                        "touch_tolerance_atr": float(touch_tolerance),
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
        "evidence_quality": float((res.meta or {}).get("spot_evidence_quality") or 0.0),
        "weak_edge_age_bars": int((res.meta or {}).get("spot_weak_edge_age_bars") or 0),
        "active_edge_age_bars": int((res.meta or {}).get("spot_active_edge_age_bars") or 0),
        "active_edge_distance_atr": float(
            (res.meta or {}).get("spot_active_edge_distance_atr") or 0.0),
        "live_width_atr": float((res.meta or {}).get("spot_live_width_atr") or 0.0),
        "inside_envelope": bool((res.meta or {}).get("spot_inside_envelope")),
        "live_supported": bool((res.meta or {}).get("spot_live_supported")),
        "evidence_union_bars": int(
            (res.meta or {}).get("spot_evidence_union_bars") or 0),
        "pivot_radius": int(
            (res.meta or {}).get("spot_pivot_radius") or SPOT_PIVOT_RADIUS),
        "touch_tolerance_atr": float(
            (res.meta or {}).get("spot_touch_tolerance_atr")
            or spot_touch_tolerance_atr(tf)),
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
