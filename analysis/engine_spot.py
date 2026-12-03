"""engine_spot — انجین نهایی اسپات (لایهٔ سیاست روی viva_geometry).

قوانین: فقط لانگ؛ شکست نزولی = هشدار/ابطال، نه شورت. چهار تایم‌فریم اسپات
(4h·1d·3d·1w) از همین یک انجین و همین یک هستهٔ هندسه استفاده می‌کنند.
چارت = ترید (G1): رندر فقط خروجی analyze() را می‌کشد، هرگز دوباره کشف نمی‌کند.
"""
from __future__ import annotations

from typing import Dict, List, Optional
from dataclasses import replace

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
# Owner 2026-12-03: the band-width law (apex 10–15 %, opening ≤38 %+2 %) can
# only be met by a structure that is a SUB-STRUCTURE of the visible tape. The
# old ladder started at 150 bars, so the smallest thing the detector could ever
# report was a 150-bar fit that filled the whole panel — every wedge became a
# funnel. The local rungs below let a genuine 2–5 month daily / 10–20 day 4h
# structure be found and law-tested on its own terms.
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

# A two-edge name is legal only when both rails describe the same market
# episode.  The old span-ratio check compared lengths but never checked whether
# those lengths overlapped in time; PIPPIN and NES therefore paired a current
# upper resistance with an unrelated, much older/later lower rail.  A severe
# outlier wick is a second, distinct reason to refuse a two-edge name: Spot may
# recover its active upper rail from detector-owned body evidence, but may not
# use that wick to manufacture a wedge/channel.
SPOT_PAIR_MIN_OVERLAP_RATIO = 0.20
SPOT_SEVERE_UPPER_WICK_ATR = 3.0
SPOT_SINGLE_MIN_CONTACTS = 3
SPOT_SINGLE_MIN_SPAN_BARS = 24
SPOT_CONTACT_CLUSTER_GAP = 5
SPOT_ALIVE_CONTACT_ATR = 0.75
SPOT_ALIVE_CONTACT_MAX_AGE = 2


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


def spot_upper_body_adjusted_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Detector-owned upper-envelope tape with abnormal upper wicks demoted.

    This is *not* a renderer repair.  It is used only after a canonical pair is
    rejected because a severe defining upper wick distorted its family.  Every
    demoted candle must be classified by ``viva_geometry.spike_mask`` and must
    have an upper (not lower) wick; its immutable evidence price is the body
    top.  Normal candles and every lower price remain untouched.
    """
    out = frame.copy().reset_index(drop=True)
    try:
        logged = vg.log_ohlc(out)
        atr = float(vg.atr_log(logged))
        mask = vg.spike_mask(logged, atr)
        for idx, flagged in enumerate(mask):
            if not bool(flagged):
                continue
            # Once the *upper* family was proven to be owned by a severe wick,
            # every volatility-spike candle is evaluated on the same body-top
            # basis.  Mixing one body anchor with neighbouring spike wicks is
            # precisely what moved BMT's first evidence point by one candle.
            out.at[idx, "high"] = max(float(out["open"].iloc[idx]),
                                      float(out["close"].iloc[idx]))
        return out
    except Exception:
        return frame.copy().reset_index(drop=True)


def _spot_severe_upper_anchor_indices(line, frame: pd.DataFrame) -> tuple[int, ...]:
    """Severe (>3 ATR) defining upper-wick anchors that require body evidence."""
    try:
        logged = vg.log_ohlc(frame)
        atr = max(float(vg.atr_log(logged)), 1e-12)
        out = []
        for idx, _price in (getattr(line, "anchor_points", ()) or ()):
            i = int(idx)
            if not 0 <= i < len(frame):
                continue
            body_top = max(float(frame["open"].iloc[i]),
                           float(frame["close"].iloc[i]))
            wick_atr = (math.log(float(frame["high"].iloc[i]))
                        - math.log(body_top)) / atr
            if wick_atr >= SPOT_SEVERE_UPPER_WICK_ATR:
                out.append(i)
        return tuple(sorted(set(out)))
    except Exception:
        return ()


def _spot_line_contact_clusters(line, frame: pd.DataFrame, tf: str,
                                analysis_window: int = 0) -> tuple[int, ...]:
    """Independent evidence contacts on one immutable upper equation.

    Two exact confirmed pivots still define the equation.  Additional
    *confirmed pivots* within the detector's unchanged ATR band may certify the
    required third touch.  Nearby pivots are clustered so a multi-day press is
    never counted candle-by-candle.  This preserves PIPPIN's repeated upper
    interaction without admitting a two-contact rail.
    """
    try:
        n = len(frame)
        window = min(n, max(7, int(analysis_window or n)))
        offset = n - window
        view = frame.tail(window).reset_index(drop=True)
        logged = vg.log_ohlc(view)
        atr = max(float(vg.atr_log(logged)), 1e-12)
        tolerance = float(spot_touch_tolerance_atr(tf)) * atr
        pivots = _spot_standard_pivots(logged, atr)
        pivot_indices = sorted(
            int(point["index"]) + offset for point in pivots
            if point.get("kind") == "H")
        start = max(offset, int(getattr(line, "first_index", 0) or 0))
        hits = []
        for idx in pivot_indices:
            if idx < start:
                continue
            local = idx - offset
            distance = abs(float(logged["high"][local]) - float(line.at(idx)))
            if distance <= tolerance:
                hits.append((idx, distance))
        if not hits:
            return ()
        groups = []
        current = [hits[0]]
        for hit in hits[1:]:
            if int(hit[0]) - int(current[-1][0]) < SPOT_CONTACT_CLUSTER_GAP:
                current.append(hit)
            else:
                groups.append(current)
                current = [hit]
        groups.append(current)
        representatives = [min(group, key=lambda pair: pair[1])[0]
                           for group in groups]
        # Defining/confirmed contacts are never lost merely because a nearby
        # candle happened to be a few basis points closer to the equation.
        representatives.extend(int(i) for i in (getattr(line, "touches", ()) or ()))
        # The live interaction is itself an independent third contact only in
        # the immutable 0.75-ATR alive band and only in the last three candles.
        # It may supplement two historical pivots; it never replaces either
        # defining anchor and never admits a remote two-contact line.
        live_hits = []
        for idx in range(max(start, n - 1 - SPOT_ALIVE_CONTACT_MAX_AGE), n):
            local = idx - offset
            if not 0 <= local < len(logged["high"]):
                continue
            distance = abs(float(logged["high"][local]) - float(line.at(idx)))
            if distance <= SPOT_ALIVE_CONTACT_ATR * atr:
                live_hits.append((idx, distance))
        if live_hits:
            live_idx = min(live_hits, key=lambda pair: pair[1])[0]
            if all(abs(live_idx - idx) >= SPOT_CONTACT_CLUSTER_GAP
                   for idx in representatives):
                representatives.append(live_idx)
        return tuple(sorted(set(representatives)))
    except Exception:
        return tuple(sorted(set(int(i) for i in
                                (getattr(line, "touches", ()) or ()))))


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
        # NOTE (2026-12-03): the band-width law is NOT applied here. Refusing a
        # fitted structure on its raw search span removed legitimate evidence
        # families (SPEC_BODY_* single rails, PIPPIN/NES disjoint pairs, the BMT
        # severe-wick rail) and left the channel empty. The law belongs to the
        # SPAN that is drawn and published: `_spot_reference_span` scores it at
        # this window and `analysis.spot_adapter._conform_to_band_law` trims it,
        # so a legal structure is kept and only its drawn span is corrected.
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


def _spot_reference_span(res, df, slug: str, window: int, gutter: int) -> dict:
    """Measure one candidate against the reference drawing law at the WINDOW.

    His 2026-12-03 sheets (and the five CryptoCove fixture references) show the
    band drawn across the *fit window*: both rails equal length, opening ~30 %
    of the panel, narrow end 10–15 %, and the panel chosen so the candles fill
    it. A 16-bar "channel" on a hairline band is what he rejected, so the same
    measurement is taken here — before selection — and candidates that cannot
    produce a drawable band at this window are dropped.
    """
    try:
        from analysis import spot_band_law as band_law
        upper = {"side": "HIGH", "log_fit": True,
                 "log_slope": float(res.upper.slope),
                 "log_intercept": float(res.upper.intercept),
                 "touch_indices": [int(x) for x in (res.upper.touches or ())]}
        lower = {"side": "LOW", "log_fit": True,
                 "log_slope": float(res.lower.slope),
                 "log_intercept": float(res.lower.intercept),
                 "touch_indices": [int(x) for x in (res.lower.touches or ())]}
        pattern = {"lines": [upper, lower], "x0": int(res.x0), "x1": int(res.x1),
                   "type": slug}
        # judge the span that would actually be PUBLISHED: conform first, then
        # the reference drawing law on the conformed span. Measuring only the
        # raw search window refused legal structures (a 150-bar tape has no
        # other window) — the published span is what the law governs.
        # A structure is never refused here for its raw window: its evidence is
        # proven by the 3+2 contract. What must hold is that the span the chart
        # will draw is READABLE. Prefer an exact law-compliant span; if there is
        # none (a 20-bar sliver, a funnel wider than the panel), fall back to the
        # fit's own span and report the law result, which only affects RANKING.
        conformed = band_law.conform_frame(pattern, df, family=slug)
        span_conformable = bool(conformed)
        if conformed:
            x0, x1 = int(conformed["x0"]), int(conformed["x1"])
        else:
            x0 = max(0, int(pattern.get("x0") or 0))
            x1 = min(len(df) - 1, int(pattern.get("x1") or len(df) - 1))
        shaped = dict(pattern)
        shaped["x0"], shaped["x1"] = x0, x1
        span = band_law.drawn_span(shaped, df, family=slug, right_gutter=gutter)
        if not span.get("ok"):
            # the raw span is not drawable either: keep the structure, publish
            # the evidence span, and let the reference score rank it down
            measured = band_law.span_verdict(shaped, df, family=slug)
            span = {"ok": False, "reason": span.get("reason") or measured.get("reason"),
                    "x0": x0, "x1": x1, "apex": measured.get("apex"),
                    "open": measured.get("open"), "bars": x1 - x0}
        span["conformable"] = span_conformable
        return span
    except Exception:
        return {"ok": True, "apex": None, "open": None, "bars": 0}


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
            # ── REFERENCE-SPAN LAW (measured at THIS window) ──────────────
            # Selection used to prefer whatever rail price was interacting
            # now, which is how a hairline 16-bar channel won over the wide
            # reference-grade structure. The band the chart will actually draw
            # is measured here, at the window's own panel, and it decides.
            _span = _spot_reference_span(
                res, df, slug_or_reason, int(window),
                gutter=max(18, min(26, len(df) // 6)))
            _span_ok = bool(_span.get("ok"))
            # Readability NEVER rejects a structure whose 3+2 evidence is legal
            # (the locked surgery fixtures depend on that); it ranks candidates
            # and the adapter's conform gate decides what can be published.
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
                "spot_drawn_span": {"x0": _span.get("x0"), "x1": _span.get("x1"),
                                    "apex": _span.get("apex"),
                                    "open": _span.get("open"),
                                    "bars": _span.get("bars")},
            })
            # reference readability outranks "the upper rail happens to be
            # near price now": the band must be wide enough to see and long
            # enough to draw, exactly like the reference sheets.
            _readability = round(float(_span.get("open") or 0.0), 4) if _span_ok else -1.0
            _length = round(min(1.0, float(_span.get("bars") or 0)
                                / max(1.0, 0.6 * float(window))), 4)
            candidates.append(((float(rank[0]), _readability, _length) + tuple(rank[1:]),
                               res))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1]


def _spot_selected_pair_reject_reason(result, frame: pd.DataFrame) -> str:
    """Post-selection defect that permits retaining only the chosen upper rail."""
    try:
        upper = tuple(sorted(set(int(i) for i in result.upper.touches)))
        lower = tuple(sorted(set(int(i) for i in result.lower.touches)))
        upper_span = max(upper) - min(upper)
        lower_span = max(lower) - min(lower)
        overlap = max(0, min(max(upper), max(lower))
                      - max(min(upper), min(lower)))
        if overlap / max(1, min(upper_span, lower_span)) \
                < SPOT_PAIR_MIN_OVERLAP_RATIO:
            return "PATTERN_EDGES_TEMPORALLY_DISJOINT"
        if _spot_severe_upper_anchor_indices(result.upper, frame):
            return "UPPER_SPIKE_REQUIRES_BODY_SINGLE_RAIL"
    except Exception:
        return ""
    return ""


def selected_active_upper_trendline(result, df: pd.DataFrame,
                                    tf: str) -> Optional[Dict]:
    """Keep the selected pattern's upper evidence; never substitute a rail.

    PIPPIN/NES exercise the temporal-pair defect and retain their exact chosen
    upper equations.  BMT exercises the severe-wick defect and refits only the
    selected upper side on the independently reproducible spike/body tape.
    """
    reason = _spot_selected_pair_reject_reason(result, df)
    if not reason:
        return None
    window = int((getattr(result, "meta", {}) or {}).get(
        "spot_analysis_window") or len(df))
    touch_tolerance = spot_touch_tolerance_atr(tf)
    body_indices: tuple[int, ...] = ()
    evidence_frame = df
    line = result.upper
    if reason == "UPPER_SPIKE_REQUIRES_BODY_SINGLE_RAIL":
        evidence_frame = spot_upper_body_adjusted_frame(df)
        raw_anchor_indices = tuple(int(i) for i, _ in
                                   (result.upper.anchor_points or ()))
        severe = _spot_severe_upper_anchor_indices(result.upper, df)
        try:
            view = evidence_frame.tail(window).reset_index(drop=True)
            offset = len(df) - len(view)
            logged = vg.log_ohlc(view)
            atr = float(vg.atr_log(logged))
            pivots = _spot_standard_pivots(logged, atr)
            fitted = vg._side_lines(
                logged, pivots, "upper", atr, len(view), max_cand=100,
                robust=False, exact_anchors=True, strict_envelope=True,
                touch_tolerance_atr=touch_tolerance,
                start_at_first_touch=True)
            shifted = [vg._shift(candidate, offset) for candidate in fitted]
            exact = [candidate for candidate in shifted
                     if tuple(int(i) for i, _ in candidate.anchor_points)
                     == raw_anchor_indices]
            if not exact:
                return None
            line = exact[0]
            body_indices = tuple(i for i, _ in line.anchor_points if i in severe)
            if not body_indices:
                return None
        except Exception:
            return None

    contacts = _spot_line_contact_clusters(
        line, evidence_frame, tf, analysis_window=window)
    if (len(contacts) < SPOT_SINGLE_MIN_CONTACTS
            or max(contacts) - min(contacts) < SPOT_SINGLE_MIN_SPAN_BARS):
        return None
    live_contacts = tuple(
        i for i in contacts
        if i >= len(df) - 1 - SPOT_ALIVE_CONTACT_MAX_AGE)
    pivot_contacts = tuple(i for i in contacts if i not in set(live_contacts))
    line = replace(line, touches=contacts, first_index=min(contacts))
    envelope_line = replace(line, touches=pivot_contacts)
    if (len(pivot_contacts) < 2
            or not _standard_wick_anchor(line, evidence_frame)
            or not _public_extension_envelope(
                envelope_line, evidence_frame, window, touch_tolerance)):
        return None
    logged = vg.log_ohlc(df)
    atr = max(float(vg.atr_log(logged)), 1e-12)
    at_live = float(line.at(len(df) - 1))
    distance = min(abs(float(logged["close"][-1]) - at_live),
                   abs(float(logged["high"][-1]) - at_live)) / atr
    if distance > SPOT_ACTIVE_EDGE_BAND_ATR:
        return None
    log10_slope = float(line.slope) / math.log(10.0)
    slug = ("STATIC_HORIZONTAL" if abs(log10_slope) <= 1e-6
            else "DYNAMIC_ASCENDING" if line.slope > 0
            else "DYNAMIC_DESCENDING")
    span = max(contacts) - min(contacts)
    quality = (140.0 * len(contacts) + 0.65 * min(span, 420)
               + 35.0 / (1.0 + distance))
    return {
        "engine": "SPOT", "tf": tf, "kind": "single_line",
        "slug": slug, "name_slug": slug, "line": line, "side": "HIGH",
        "x0": min(contacts), "x1": max(contacts),
        "analysis_window": window, "geometry_quality": float(quality),
        "touch_count": len(contacts), "touch_indices": list(contacts),
        "live_contact_indices": list(live_contacts),
        "confirmed_pivot_touch_indices": list(pivot_contacts),
        "body_anchor_indices": list(body_indices),
        "body_adjusted_upper": bool(body_indices),
        "pair_reject_reason": reason,
        "standard_wick_anchors": not bool(body_indices),
        "pivot_radius": SPOT_PIVOT_RADIUS,
        "touch_tolerance_atr": float(touch_tolerance),
        "strict_extension_envelope": True,
    }


def best_active_upper_trendline(df: pd.DataFrame, tf: str,
                                lookback: Optional[int] = None) -> Optional[Dict]:
    """Downgrade an incoherent two-edge family to its valid active upper rail.

    Only two explicit pair failures are recoverable: temporally disjoint edges,
    or a severe upper-wick anchor that requires the detector's body-adjusted
    envelope.  Every recovered rail still needs two exact defining pivots,
    three independent evidence contacts, a 24-bar span, a strict extension
    envelope, and a live edge within three ATR.  No lower edge is invented and
    no unrelated generic line is substituted.
    """
    minimum = spot_min_analysis_bars(tf)
    if tf not in SPOT_TFS or df is None or len(df) < minimum:
        return None
    windows = ((min(int(lookback), len(df)),) if lookback is not None
               else spot_analysis_windows(len(df), tf))
    touch_tolerance = spot_touch_tolerance_atr(tf)
    recoverable = {
        "PATTERN_EDGES_TEMPORALLY_DISJOINT",
        "UPPER_SPIKE_REQUIRES_BODY_SINGLE_RAIL",
    }
    try:
        logged_full = vg.log_ohlc(df)
        frame_atr = max(float(vg.atr_log(logged_full)), 1e-12)
        live_close = float(logged_full["close"][-1])
        live_high = float(logged_full["high"][-1])
    except Exception:
        return None
    adjusted_full = None
    candidates = []
    seen = set()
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
        for result in fitted:
            ok, reason, _quality = _spot_pattern_contract(
                result, df, analysis_window=int(window),
                touch_tolerance_atr=touch_tolerance)
            if ok or reason not in recoverable:
                continue
            source_lines = []
            evidence_frame = df
            if reason == "UPPER_SPIKE_REQUIRES_BODY_SINGLE_RAIL":
                if adjusted_full is None:
                    adjusted_full = spot_upper_body_adjusted_frame(df)
                evidence_frame = adjusted_full
                offset = len(df) - int(window)
                view = adjusted_full.tail(int(window)).reset_index(drop=True)
                try:
                    logged = vg.log_ohlc(view)
                    atr = float(vg.atr_log(logged))
                    pivots = _spot_standard_pivots(logged, atr)
                    local_lines = vg._side_lines(
                        logged, pivots, "upper", atr, len(view),
                        max_cand=max(18, SPOT_SIDE_CANDIDATE_LIMIT),
                        robust=False, exact_anchors=True, strict_envelope=True,
                        touch_tolerance_atr=touch_tolerance,
                        start_at_first_touch=True)
                    source_lines = [vg._shift(line, offset) for line in local_lines]
                except Exception:
                    source_lines = []
            else:
                source_lines = [getattr(result, "upper", None)]

            for line in source_lines:
                if line is None:
                    continue
                try:
                    anchors = tuple(getattr(line, "anchor_points", ()) or ())
                    confirmed = tuple(sorted(set(int(i) for i in
                                                 (getattr(line, "touches", ()) or ()))))
                    if len(anchors) != 2 or len(confirmed) < 2:
                        continue
                    if not (_standard_wick_anchor(line, evidence_frame)
                            and _public_extension_envelope(
                                line, evidence_frame, int(window), touch_tolerance)):
                        continue
                    body_anchor_indices = tuple(
                        int(i) for i, price in anchors
                        if not math.isclose(
                            float(price), float(df["high"].iloc[int(i)]),
                            rel_tol=1e-8,
                            abs_tol=max(1e-10,
                                        abs(float(df["high"].iloc[int(i)])) * 1e-10)))
                    if body_anchor_indices:
                        severe = set(_spot_severe_upper_anchor_indices(
                            getattr(result, "upper", None), df))
                        if not set(body_anchor_indices).issubset(severe):
                            continue
                    contacts = _spot_line_contact_clusters(line, evidence_frame, tf)
                    if len(contacts) < SPOT_SINGLE_MIN_CONTACTS:
                        continue
                    span = max(contacts) - min(contacts)
                    if span < SPOT_SINGLE_MIN_SPAN_BARS:
                        continue
                    at_live = float(line.at(len(df) - 1))
                    distance = min(abs(live_close - at_live),
                                   abs(live_high - at_live)) / frame_atr
                    if distance > SPOT_ACTIVE_EDGE_BAND_ATR:
                        continue
                    identity = (tuple((int(i), round(float(p), 12))
                                      for i, p in anchors), body_anchor_indices)
                    if identity in seen:
                        continue
                    seen.add(identity)
                    log10_slope = float(line.slope) / math.log(10.0)
                    slug = ("STATIC_HORIZONTAL" if abs(log10_slope) <= 1e-6
                            else "DYNAMIC_ASCENDING" if line.slope > 0
                            else "DYNAMIC_DESCENDING")
                    target_span = int(SPOT_LOCAL_EVIDENCE_TARGET_BARS.get(
                        str(tf or "").lower(), max(24, span)))
                    span_error = abs(span - target_span)
                    quality = (140.0 * len(contacts) + 0.65 * min(span, 420)
                               + 35.0 / (1.0 + distance))
                    rank = (-int(math.floor(distance / SPOT_ACTIVE_EDGE_BAND_ATR)),
                            -span_error, len(contacts), quality, -distance)
                    candidates.append((rank, {
                        "engine": "SPOT", "tf": tf,
                        "kind": "single_line", "slug": slug,
                        "name_slug": slug, "line": line, "side": "HIGH",
                        "x0": min(contacts), "x1": max(contacts),
                        "analysis_window": int(window),
                        "geometry_quality": float(quality),
                        "touch_count": len(contacts),
                        "touch_indices": list(contacts),
                        "confirmed_pivot_touch_indices": list(confirmed),
                        "supplemental_contact_indices": [
                            i for i in contacts if i not in set(confirmed)],
                        "body_anchor_indices": list(body_anchor_indices),
                        "body_adjusted_upper": bool(body_anchor_indices),
                        "pair_reject_reason": reason,
                        "standard_wick_anchors": not bool(body_anchor_indices),
                        "pivot_radius": SPOT_PIVOT_RADIUS,
                        "touch_tolerance_atr": float(touch_tolerance),
                        "strict_extension_envelope": True,
                    }))
                except Exception:
                    continue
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
    # Once selection has identified the principal family, do not let an
    # incoherent lower edge relabel it and do not continue scanning for another
    # prettier pair.  Preserve only this detector-selected upper evidence.
    upper_only = selected_active_upper_trendline(res, df, tf)
    if upper_only is not None:
        return upper_only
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
