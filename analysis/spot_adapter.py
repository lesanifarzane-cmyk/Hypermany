"""Dedicated Spot detector → immutable public render-command adapter.

The order is non-negotiable:

1. an exact member of the eleven canonical two-edge families;
2. only when none survives, one real trendline with more than three contacts;
3. otherwise silence.

This module validates detector evidence but never repairs, refits, snaps or
manufactures an opposite edge.  The same accepted command owns alert,
confirmation, fingerprint and chart geometry.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import math
from typing import Dict, Optional

import pandas as pd

from analysis.geometry_contract import (
    CANONICAL_PATTERN_FAMILIES,
    CANONICAL_SINGLE_LINE_TYPES,
    canonical_family,
)

SPOT_CANONICAL_PATTERN_FAMILIES = tuple(CANONICAL_PATTERN_FAMILIES)
SPOT_CANONICAL_SINGLE_LINE_TYPES = tuple(CANONICAL_SINGLE_LINE_TYPES)

# One shared publication allowlist for adapter, renderer and Telegram wiring.
# Keep the detector-owned severe-spike body rail public: it is validated with
# the same fail-closed replay as wick rails and must not disappear downstream.
SPOT_PUBLIC_GEOMETRY_CONTRACTS = frozenset({
    "ELEVEN_3_PLUS_2_WICK_V1",
    "SINGLE_4_TOUCH_WICK_V2",
    "SINGLE_4_TOUCH_BODY_V2",
    # Read-only rolling compatibility; current validation still rejects a
    # command whose evidence has fewer than four contacts.
    "SINGLE_3_TOUCH_WICK_V1",
    "SINGLE_3_TOUCH_BODY_V1",
})


@dataclass(frozen=True)
class SpotGeometryVerdict:
    allowed: bool
    reason: str
    details: Dict[str, object] = field(default_factory=dict)


def _deny(reason: str, **details) -> SpotGeometryVerdict:
    return SpotGeometryVerdict(False, str(reason), dict(details))


def _allow(**details) -> SpotGeometryVerdict:
    return SpotGeometryVerdict(True, "OK", dict(details))


def _canonical_slug(analysis: dict, frame=None) -> Optional[str]:
    """Resolve exactly one public eleven-family slug; no legacy vocabulary."""
    _ = frame
    if not isinstance(analysis, dict):
        return None
    for raw in (analysis.get("name_slug"), analysis.get("slug")):
        canonical = canonical_family(str(raw or ""))
        if canonical:
            return canonical
    return None


def _line_price(line: dict, x: float) -> Optional[float]:
    try:
        if (line.get("log_fit") and line.get("log_slope") is not None
                and line.get("log_intercept") is not None):
            return float(10.0 ** (float(line["log_slope"]) * float(x)
                                  + float(line["log_intercept"])))
        if line.get("slope") is not None and line.get("intercept") is not None:
            value = float(line["slope"]) * float(x) + float(line["intercept"])
            return value if math.isfinite(value) and value > 0 else None
    except Exception:
        return None
    return None


def _point_index(point: dict, frame: pd.DataFrame) -> Optional[int]:
    try:
        if point.get("index") is not None:
            idx = int(point["index"])
            return idx if 0 <= idx < len(frame) else None
        raw = point.get("timestamp") or point.get("ts")
        if raw is None or "timestamp" not in frame.columns:
            return None
        want = pd.Timestamp(raw)
        times = pd.to_datetime(frame["timestamp"], utc=True)
        if want.tzinfo is None:
            want = want.tz_localize("UTC")
        else:
            want = want.tz_convert("UTC")
        hits = times[times == want]
        return int(hits.index[0]) if len(hits) else None
    except Exception:
        return None


def _validated_line(line: dict, frame: pd.DataFrame) -> SpotGeometryVerdict:
    if not isinstance(line, dict):
        return _deny("LINE_EVIDENCE_MALFORMED")
    side = str(line.get("side") or "").upper()
    if side not in {"HIGH", "LOW"}:
        return _deny("LINE_SIDE_UNKNOWN")
    try:
        touches = sorted({int(i) for i in (line.get("touch_indices") or [])
                          if 0 <= int(i) < len(frame)})
        declared = int(line.get("touch_count") or 0)
        points = list(line.get("points") or [])
    except (TypeError, ValueError):
        return _deny("LINE_EVIDENCE_MALFORMED")
    if declared != len(touches):
        return _deny("TOUCH_EVIDENCE_COUNT_MISMATCH")
    if not line.get("exact_anchor_pair") or len(points) != 2:
        return _deny("DEFINING_ANCHOR_PAIR_MISSING")
    try:
        body_indices = {int(i) for i in (line.get("body_anchor_indices") or [])}
        live_indices = {int(i) for i in (line.get("live_contact_indices") or [])}
    except (TypeError, ValueError):
        return _deny("BODY_ANCHOR_EVIDENCE_MALFORMED")
    if not live_indices.issubset(set(touches)):
        return _deny("LIVE_CONTACT_NOT_COUNTED")
    if body_indices and side != "HIGH":
        return _deny("BODY_ANCHOR_ONLY_ALLOWED_ON_UPPER")
    point_indices = {_point_index(point, frame) for point in points
                     if isinstance(point, dict)}
    if None in point_indices or not body_indices.issubset(point_indices):
        return _deny("BODY_ANCHOR_NOT_DEFINING")
    if body_indices or live_indices:
        from analysis import viva_geometry as vg
        from analysis import engine_spot
        logged = vg.log_ohlc(frame)
        frame_atr = max(float(vg.atr_log(logged)), 1e-12)
    wick_col = "high" if side == "HIGH" else "low"
    anchor_indices = []
    for point in points:
        if not isinstance(point, dict):
            return _deny("DEFINING_ANCHOR_MALFORMED")
        idx = _point_index(point, frame)
        if idx is None:
            return _deny("DEFINING_ANCHOR_OUT_OF_FRAME")
        try:
            price = float(point.get("price"))
            evidence_price = float(frame[wick_col].iloc[idx])
            if idx in body_indices:
                body_top = max(float(frame["open"].iloc[idx]),
                               float(frame["close"].iloc[idx]))
                wick_atr = (math.log(float(frame["high"].iloc[idx]))
                            - math.log(body_top)) / frame_atr
                if wick_atr < engine_spot.SPOT_SEVERE_UPPER_WICK_ATR:
                    return _deny("BODY_ANCHOR_WICK_NOT_SEVERE", side=side,
                                 index=idx)
                evidence_price = body_top
        except Exception:
            return _deny("DEFINING_ANCHOR_PRICE_MISSING")
        tolerance = max(1e-10, abs(evidence_price) * 1e-10)
        if not math.isclose(price, evidence_price, rel_tol=1e-8,
                            abs_tol=tolerance):
            return _deny(
                "ANCHOR_NOT_SEVERE_BODY_TOP" if idx in body_indices
                else "ANCHOR_NOT_STANDARD_WICK_TIP",
                side=side, index=idx)
        equation = _line_price(line, idx)
        if equation is None or not math.isclose(
                equation, price, rel_tol=1e-7,
                abs_tol=max(1e-9, abs(price) * 1e-8)):
            return _deny("DEFINING_ANCHOR_OFF_EQUATION", side=side, index=idx)
        anchor_indices.append(idx)
    if len(set(anchor_indices)) != 2:
        return _deny("DEFINING_ANCHORS_NOT_INDEPENDENT")
    if not set(anchor_indices).issubset(set(touches)):
        return _deny("DEFINING_ANCHORS_NOT_COUNTED_AS_TOUCHES")
    for idx in live_indices:
        if idx < len(frame) - 1 - engine_spot.SPOT_ALIVE_CONTACT_MAX_AGE:
            return _deny("LIVE_CONTACT_TOO_OLD", side=side, index=idx)
        level = _line_price(line, idx)
        if level is None or level <= 0:
            return _deny("LIVE_CONTACT_OFF_EQUATION", side=side, index=idx)
        live_wick = float(frame[wick_col].iloc[idx])
        if (abs(math.log(live_wick) - math.log(level))
                > engine_spot.SPOT_ALIVE_CONTACT_ATR * frame_atr):
            return _deny("LIVE_CONTACT_OUTSIDE_075_ATR", side=side, index=idx)
    return _allow(side=side, touches=tuple(touches),
                  evidence_span=max(touches) - min(touches) if touches else 0)


def _confirmed_pivot_indices(values, *, high_side: bool, k: int = 3):
    out = []
    vals = [float(x) for x in values]
    for i in range(k, len(vals) - k):
        peers = vals[i - k:i] + vals[i + 1:i + k + 1]
        if high_side:
            if vals[i] >= max(peers) and any(vals[i] > x for x in peers):
                out.append(i)
        elif vals[i] <= min(peers) and any(vals[i] < x for x in peers):
            out.append(i)
    return out


def _legacy_extension_envelope_ok(line: dict, frame: pd.DataFrame,
                                  touches: tuple[int, ...]) -> bool:
    """Conservative audit for old commands that declare no fit window."""
    try:
        side = str(line.get("side") or "").upper()
        high_side = side == "HIGH"
        values = frame["high" if high_side else "low"].astype(float).tolist()
        closes = frame["close"].astype(float).tolist()
        start = min(touches)
        tail_cut = len(frame)
        while tail_cut > start + 1:
            idx = tail_cut - 1
            level = _line_price(line, idx)
            if level is None:
                return False
            outside = closes[idx] > level if high_side else closes[idx] < level
            if not outside:
                break
            tail_cut -= 1
        for idx in _confirmed_pivot_indices(values, high_side=high_side):
            if idx < start or idx >= tail_cut:
                continue
            level = _line_price(line, idx)
            if level is None:
                return False
            eps = max(1e-10, abs(level) * 1e-9)
            if high_side and values[idx] > level + eps:
                return False
            if not high_side and values[idx] < level - eps:
                return False
        return True
    except Exception:
        return False


def _extension_envelope_ok(line: dict, frame: pd.DataFrame,
                           touches: tuple[int, ...],
                           analysis_window: int = 0,
                           touch_tolerance_atr: float = 0.60) -> bool:
    """Independently replay the declared exact-wick fit window.

    The adapter does not trust ``strict_extension_envelope`` or any other stamp.
    It rebuilds ATR-qualified confirmed pivots from OHLC, verifies every claimed
    touch/defining anchor belongs to that set, then applies the same sustained
    breakout-tail semantics before checking the line envelope.
    """
    try:
        from analysis import viva_geometry as vg
        from analysis import engine_spot as spot_engine

        side = str(line.get("side") or "").upper()
        if side not in {"HIGH", "LOW"}:
            return False
        high_side = side == "HIGH"
        body_indices = {int(i) for i in
                        (line.get("body_anchor_indices") or [])}
        live_indices = {int(i) for i in
                        (line.get("live_contact_indices") or [])}
        if body_indices and not high_side:
            return False
        source_frame = (spot_engine.spot_upper_body_adjusted_frame(frame)
                        if body_indices else frame)
        n = len(source_frame)
        window = min(n, max(7, int(analysis_window or n)))
        offset = n - window
        view = source_frame.tail(window).reset_index(drop=True)
        logged = vg.log_ohlc(view)
        atr = float(vg.atr_log(logged))
        pivots = vg.zigzag_pivots(
            logged, atr, k=spot_engine.SPOT_PIVOT_RADIUS,
            spikes=vg.spike_mask(logged, atr), confirmed_only=True,
            standard_wick_tips_only=True)
        same_side = [p for p in pivots
                     if p.get("kind") == ("H" if high_side else "L")]
        pivot_indices = {int(p["index"]) + offset for p in same_side}
        anchors = {
            int(point.get("index")) for point in (line.get("points") or [])
            if isinstance(point, dict) and point.get("index") is not None
        }
        claimed = {int(i) for i in touches}
        if len(anchors) != 2 or not anchors.issubset(pivot_indices):
            return False
        if (not claimed or not live_indices.issubset(claimed)
                or not (claimed - live_indices).issubset(pivot_indices)):
            return False
        wick_key = "high" if high_side else "low"
        for idx in claimed:
            local = int(idx) - offset
            if not 0 <= local < len(view):
                return False
            wick_log = float(logged[wick_key][local])
            level = _line_price(line, idx)
            if level is None or level <= 0:
                return False
            line_log = math.log(level)
            eps = max(1e-12, 1e-10 * max(abs(wick_log), abs(line_log), 1.0))
            band = (spot_engine.SPOT_ALIVE_CONTACT_ATR if idx in live_indices
                    else float(touch_tolerance_atr))
            if abs(wick_log - line_log) > band * atr + eps:
                return False

        start = max(offset, int(line.get("x0") or offset))
        if start != max(offset, min(claimed)):
            return False
        tail_cut = n
        while tail_cut > start + 1:
            idx = tail_cut - 1
            local = idx - offset
            level = _line_price(line, idx)
            if level is None or level <= 0:
                return False
            line_log = math.log(level)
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
            level = _line_price(line, idx)
            if level is None or level <= 0:
                return False
            pivot_log = float(point["price"])
            line_log = math.log(level)
            eps = max(1e-12, 1e-10 * max(abs(pivot_log), abs(line_log), 1.0))
            if high_side and pivot_log > line_log + eps:
                return False
            if not high_side and pivot_log < line_log - eps:
                return False
        return True
    except Exception:
        return False


def validate_spot_public_geometry(pattern: dict,
                                  frame: pd.DataFrame) -> SpotGeometryVerdict:
    """Non-bypassable public Spot geometry gate.

    Named patterns require two complete opposite edges with 3+2 touches and
    comparable evidence spans.  A single TRENDLINE requires more than three
    contacts and no synthetic opposite side. Both paths require exact anchors
    and a strict extension-pivot envelope.
    """
    if not isinstance(pattern, dict) or frame is None or len(frame) < 2:
        return _deny("SPOT_GEOMETRY_MISSING")
    slug = str(pattern.get("law_slug") or pattern.get("type") or "").upper()
    lines = list(pattern.get("lines") or [])
    is_family = slug in SPOT_CANONICAL_PATTERN_FAMILIES
    is_single = slug in SPOT_CANONICAL_SINGLE_LINE_TYPES
    if not (is_family or is_single):
        return _deny("NON_CANONICAL_SPOT_FAMILY")
    if is_family and len(lines) != 2:
        return _deny("PATTERN_REQUIRES_TWO_COMPLETE_EDGES")
    if is_single and len(lines) != 1:
        return _deny("SINGLE_LINE_MUST_HAVE_ONE_EDGE")

    evidence = []
    for line in lines:
        verdict = _validated_line(line, frame)
        if not verdict.allowed:
            return verdict
        evidence.append(verdict.details)

    if is_family:
        sides = {str(item.get("side") or "") for item in evidence}
        if sides != {"HIGH", "LOW"}:
            return _deny("PATTERN_REQUIRES_OPPOSITE_EDGES")
        counts = [len(item.get("touches") or ()) for item in evidence]
        if min(counts) < 2 or max(counts) < 3:
            return _deny("PATTERN_TOUCH_LAW_3_PLUS_2")
        spans = [int(item.get("evidence_span") or 0) for item in evidence]
        if min(spans) <= 0 or min(spans) / max(spans) < 0.50:
            return _deny("EDGE_EVIDENCE_SPAN_IMBALANCE")
    else:
        touches = tuple(evidence[0].get("touches") or ())
        if len(touches) <= 3:
            return _deny("SINGLE_LINE_REQUIRES_MORE_THAN_3_TOUCHES")
        slope = float(lines[0].get("log_slope")
                      if lines[0].get("log_slope") is not None
                      else lines[0].get("slope") or 0.0)
        if slug == "DYNAMIC_ASCENDING" and slope <= 0:
            return _deny("SINGLE_LINE_DIRECTION_MISMATCH")
        if slug == "DYNAMIC_DESCENDING" and slope >= 0:
            return _deny("SINGLE_LINE_DIRECTION_MISMATCH")
        if slug == "STATIC_HORIZONTAL" and abs(slope) > 1e-6:
            return _deny("SINGLE_LINE_DIRECTION_MISMATCH")
        if slug == "TRENDLINE":
            declared = str(pattern.get("trendline_direction") or "").upper()
            actual = ("HORIZONTAL" if abs(slope) <= 1e-6
                      else "ASCENDING" if slope > 0 else "DESCENDING")
            if declared and declared != actual:
                return _deny("SINGLE_LINE_DIRECTION_MISMATCH")

    try:
        analysis_window = int(pattern.get("spot_analysis_window") or 0)
    except (TypeError, ValueError):
        analysis_window = 0
    try:
        from analysis import engine_spot as spot_engine
        pattern_tf = str(pattern.get("pattern_tf") or "").lower()
        touch_tolerance = float(
            spot_engine.spot_touch_tolerance_atr(pattern_tf))
        declared_tolerance = pattern.get("spot_touch_tolerance_atr")
        if (declared_tolerance is not None
                and not math.isclose(float(declared_tolerance), touch_tolerance,
                                     rel_tol=0.0, abs_tol=1e-12)):
            return _deny("SPOT_TOUCH_TOLERANCE_MISMATCH")
    except Exception:
        return _deny("SPOT_TOUCH_TOLERANCE_UNKNOWN")
    for line, item in zip(lines, evidence):
        touches = tuple(item.get("touches") or ())
        envelope_ok = (
            _extension_envelope_ok(
                line, frame, touches, analysis_window=analysis_window,
                touch_tolerance_atr=touch_tolerance)
            if analysis_window > 0 else
            _legacy_extension_envelope_ok(line, frame, touches)
        )
        if not envelope_ok:
            return _deny("EXTENSION_PIVOT_IGNORED")
    return _allow(slug=slug, kind="PATTERN" if is_family else "SINGLE_LINE")


# Every public Spot timeframe is local-only.  Bar-count ceilings preserve each
# TF cadence while forcing evidence to finish near LIVE; no broad MACRO lane.
SPOT_LOCAL_MAX_EVIDENCE_SPAN = {
    "4h": 180, "1d": 120, "3d": 90, "1w": 60,
}
SPOT_LOCAL_MAX_EDGE_AGE = {
    "4h": 36, "1d": 24, "3d": 16, "1w": 10,
}
SPOT_LOCAL_MIN_EDGE_OVERLAP = 0.50
SPOT_LOCAL_MAX_ACTIVE_DISTANCE_ATR = 3.0
SPOT_LOCAL_MAX_RAIL_DISTANCE_ATR = 8.0
SPOT_LOCAL_MAX_WIDTH_ATR = 8.0
SPOT_LOCAL_GEOMETRY_CONTRACT = "SPOT_LOCAL_TECHCLASSIC_V1"


def spot_local_geometry_contract(pattern: dict, frame: pd.DataFrame,
                                 tf: str) -> SpotGeometryVerdict:
    """Prove complete, recent, same-episode geometry near current price.

    This gate never repairs geometry.  Stale, disjoint, wide, far, incomplete,
    non-canonical, or MACRO commands fail closed before chart allocation.
    """
    if not isinstance(pattern, dict) or frame is None or len(frame) < 2:
        return _deny("SPOT_GEOMETRY_MISSING")
    lane = str(tf or pattern.get("pattern_tf") or "").lower()
    if lane not in SPOT_LOCAL_MAX_EVIDENCE_SPAN:
        return _deny("SPOT_TIMEFRAME_NOT_PUBLIC", tf=lane)
    if (pattern.get("spot_macro")
            or str(pattern.get("spot_lane") or "").upper() == "MACRO"):
        return _deny("SPOT_MACRO_RETIRED")

    slug = str(pattern.get("law_slug") or pattern.get("type") or "").upper()
    lines = [line for line in (pattern.get("lines") or [])
             if isinstance(line, dict)]
    is_family = slug in SPOT_CANONICAL_PATTERN_FAMILIES
    is_single = slug in SPOT_CANONICAL_SINGLE_LINE_TYPES
    if is_family and len(lines) != 2:
        return _deny("PATTERN_REQUIRES_TWO_COMPLETE_EDGES")
    if is_single and len(lines) != 1:
        return _deny("SINGLE_LINE_MUST_HAVE_ONE_EDGE")
    if not (is_family or is_single):
        return _deny("NON_CANONICAL_SPOT_FAMILY")

    n = len(frame)
    touch_sets, spans, latest, sides = [], [], [], []
    for line in lines:
        try:
            touches = sorted({int(index) for index in
                              (line.get("touch_indices") or [])
                              if 0 <= int(index) < n})
        except (TypeError, ValueError):
            return _deny("LINE_EVIDENCE_MALFORMED")
        minimum = 2 if is_family else 4
        if len(touches) < minimum:
            return _deny("PATTERN_TOUCH_LAW_3_PLUS_2" if is_family
                         else "SINGLE_LINE_REQUIRES_MORE_THAN_3_TOUCHES")
        touch_sets.append(touches)
        spans.append(max(touches) - min(touches))
        latest.append(max(touches))
        sides.append(str(line.get("side") or "").upper())

    if is_family:
        if set(sides) != {"HIGH", "LOW"}:
            return _deny("PATTERN_REQUIRES_OPPOSITE_EDGES")
        if min(len(values) for values in touch_sets) < 2 \
                or max(len(values) for values in touch_sets) < 3:
            return _deny("PATTERN_TOUCH_LAW_3_PLUS_2")
        overlap = max(0, min(max(values) for values in touch_sets)
                      - max(min(values) for values in touch_sets))
        overlap_ratio = overlap / max(1, min(spans))
        if overlap_ratio < SPOT_LOCAL_MIN_EDGE_OVERLAP:
            return _deny("EDGES_NOT_SAME_EPISODE",
                         overlap_ratio=float(overlap_ratio))
    else:
        overlap_ratio = 1.0

    union_span = (max(max(values) for values in touch_sets)
                  - min(min(values) for values in touch_sets))
    span_cap = int(SPOT_LOCAL_MAX_EVIDENCE_SPAN[lane])
    if union_span > span_cap:
        return _deny("LOCAL_EVIDENCE_TOO_LONG", span=int(union_span), cap=span_cap)
    ages = [n - 1 - index for index in latest]
    age_cap = int(SPOT_LOCAL_MAX_EDGE_AGE[lane])
    if max(ages) > age_cap:
        return _deny("LOCAL_EDGE_STALE", ages=tuple(ages), cap=age_cap)

    try:
        from analysis import viva_geometry as vg
        logged = vg.log_ohlc(frame.reset_index(drop=True))
        atr = max(float(vg.atr_log(logged)), 1e-12)
        live = float(frame["close"].iloc[-1])
        if not (math.isfinite(live) and live > 0):
            return _deny("LIVE_PRICE_INVALID")
        levels = [_line_price(line, n - 1) for line in lines]
        if not levels or any(level is None or level <= 0 for level in levels):
            return _deny("LIVE_EDGE_INVALID")
        distances = [abs(math.log(float(level)) - math.log(live)) / atr
                     for level in levels]
        if (min(distances) > SPOT_LOCAL_MAX_ACTIVE_DISTANCE_ATR
                or max(distances) > SPOT_LOCAL_MAX_RAIL_DISTANCE_ATR):
            return _deny("GEOMETRY_TOO_FAR_FROM_LIVE",
                         distances_atr=tuple(float(x) for x in distances))
        width_atr = ((max(math.log(float(level)) for level in levels)
                      - min(math.log(float(level)) for level in levels)) / atr
                     if len(levels) > 1 else 0.0)
        if width_atr > SPOT_LOCAL_MAX_WIDTH_ATR:
            return _deny("GEOMETRY_TOO_WIDE_AT_LIVE", width_atr=float(width_atr))
    except Exception:
        return _deny("LOCAL_GEOMETRY_UNMEASURABLE")

    return _allow(
        contract=SPOT_LOCAL_GEOMETRY_CONTRACT,
        tf=lane, evidence_span=int(union_span), edge_ages=tuple(ages),
        overlap_ratio=float(overlap_ratio),
        live_distances_atr=tuple(float(x) for x in distances),
        live_width_atr=float(width_atr),
    )


def _line_command(line, frame, side: str, x1: int, *,
                  body_anchor_indices=(), live_contact_indices=()) -> Optional[dict]:
    if line is None or frame is None or len(frame) < 2:
        return None
    try:
        n = len(frame)
        first = max(0, min(int(getattr(line, "first_index", 0) or 0), n - 2))
        touches = sorted({int(i) for i in (getattr(line, "touches", ()) or ())
                          if 0 <= int(i) < n})
        detector_anchors = [
            (int(i), float(price))
            for i, price in (getattr(line, "anchor_points", ()) or ())
            if 0 <= int(i) < n and float(price) > 0
        ]
        if len(detector_anchors) != 2:
            return None
        detector_anchors = sorted(detector_anchors, key=lambda pair: pair[0])
        points = []
        wick_col = "high" if str(side).upper() == "HIGH" else "low"
        body_indices = {int(i) for i in (body_anchor_indices or ())}
        live_indices = {int(i) for i in (live_contact_indices or ())}
        if not live_indices.issubset(set(touches)):
            return None
        if body_indices and str(side).upper() != "HIGH":
            return None
        if not body_indices.issubset({idx for idx, _ in detector_anchors}):
            return None
        if body_indices:
            from analysis import viva_geometry as vg
            from analysis import engine_spot
            logged = vg.log_ohlc(frame)
            frame_atr = max(float(vg.atr_log(logged)), 1e-12)
        for idx, detector_price in detector_anchors:
            basis = "STANDARD_WICK_TIP"
            evidence_price = float(frame[wick_col].iloc[idx])
            if idx in body_indices:
                body_top = max(float(frame["open"].iloc[idx]),
                               float(frame["close"].iloc[idx]))
                wick_atr = (math.log(float(frame["high"].iloc[idx]))
                            - math.log(body_top)) / frame_atr
                if wick_atr < engine_spot.SPOT_SEVERE_UPPER_WICK_ATR:
                    return None
                evidence_price = body_top
                basis = "SEVERE_SPIKE_BODY_TOP"
            if not math.isclose(detector_price, evidence_price, rel_tol=1e-8,
                                abs_tol=max(1e-10, abs(evidence_price) * 1e-10)):
                return None
            ts = frame["timestamp"].iloc[idx] if "timestamp" in frame.columns else frame.index[idx]
            points.append({
                "ts": str(ts), "timestamp": str(ts), "index": int(idx),
                "price": float(detector_price), "anchor_role": "DEFINING",
                "anchor_basis": basis,
            })
        log_slope = float(line.slope) / math.log(10.0)
        log_intercept = float(line.intercept) / math.log(10.0)
        end = max(0, min(int(x1), n - 1))
        y_end = float(line.price_at(end))
        tangent = float(line.slope) * y_end
        return {
            "side": str(side).upper(),
            "slope": tangent,
            "intercept": y_end - tangent * end,
            "log_fit": True,
            "log_slope": log_slope,
            "log_intercept": log_intercept,
            "x0": first,
            "x1": end,
            "points": points,
            "touch_count": len(touches),
            "touch_indices": touches,
            "exact_anchor_pair": True,
            "spot_dedicated_line": True,
            "body_anchor_indices": sorted(body_indices),
            "body_adjusted_upper": bool(body_indices),
            "live_contact_indices": sorted(live_indices),
            "strict_extension_envelope": True,
        }
    except Exception:
        return None


def analysis_to_render_pattern(analysis: dict, frame) -> Optional[dict]:
    """Convert one dedicated eleven-family result into one frozen command."""
    if not isinstance(analysis, dict) or frame is None or len(frame) < 2:
        return None
    slug = _canonical_slug(analysis, frame)
    if not slug:
        return None
    x0 = max(0, int(analysis.get("x0") or 0))
    x1 = min(len(frame) - 1, int(analysis.get("x1") or (len(frame) - 1)))
    upper = _line_command(analysis.get("upper"), frame, "HIGH", x1)
    lower = _line_command(analysis.get("lower"), frame, "LOW", x1)
    if not (upper and lower):
        return None
    status = str((analysis.get("breakout") or {}).get("status") or "INSIDE").upper()
    if status.startswith("BREAK_"):
        state = "FRESH_BREAK"
    elif status.startswith("RETEST_"):
        state = "RETEST_BE"
    else:
        state = "INSIDE"
    if slug in {"WEDGE_FALLING", "WEDGE_RISING", "TRIANGLE_SYMMETRICAL",
                "TRIANGLE_ASCENDING", "TRIANGLE_DESCENDING"}:
        shape = "converging"
    elif slug.startswith("BROADENING_"):
        shape = "diverging"
    elif slug.startswith("RECTANGLE_"):
        shape = "box"
    else:
        shape = "parallel"
    result = analysis.get("result")
    score = float(getattr(result, "score", 0.0) or 0.0)
    command = {
        "type": slug, "law_slug": slug, "shape": shape,
        "lines": [upper, lower], "law_valid": True,
        "spot_complete_structure": True, "spot_dedicated_engine": True,
        "geometry_owner": "SPOT_ENGINE", "engine_geometry": True,
        "trade_geometry": True, "select_state": state, "break_state": state,
        "spot_breakout": copy.deepcopy(analysis.get("breakout") or {}),
        "spot_raw_slug": str(analysis.get("slug") or ""),
        "spot_name_slug": slug,
        "spot_direction": str(analysis.get("direction") or ""),
        "pattern_tf": str(analysis.get("tf") or "").lower(),
        "x0": x0, "x1": x1, "score": score,
        "touches": int(upper["touch_count"]) + int(lower["touch_count"]),
        "spot_analysis_window": int(analysis.get("analysis_window") or 0),
        "spot_geometry_quality": float(analysis.get("geometry_quality") or 0.0),
        "spot_evidence_quality": float(analysis.get("evidence_quality") or 0.0),
        "spot_weak_edge_age_bars": int(analysis.get("weak_edge_age_bars") or 0),
        "spot_active_edge_age_bars": int(
            analysis.get("active_edge_age_bars") or 0),
        "spot_active_edge_distance_atr": float(
            analysis.get("active_edge_distance_atr") or 0.0),
        "spot_live_width_atr": float(analysis.get("live_width_atr") or 0.0),
        "spot_inside_envelope": bool(analysis.get("inside_envelope")),
        "spot_live_supported": bool(analysis.get("live_supported")),
        "spot_evidence_union_bars": int(
            analysis.get("evidence_union_bars") or 0),
        "spot_pivot_radius": int(analysis.get("pivot_radius") or 2),
        "spot_touch_tolerance_atr": float(
            analysis.get("touch_tolerance_atr") or 0.60),
    }
    target = analysis.get("target")
    try:
        if target is not None and float(target) > 0:
            command["target_price"] = float(target)
    except (TypeError, ValueError):
        pass
    verdict = validate_spot_public_geometry(command, frame)
    if not verdict.allowed:
        return None
    local = spot_local_geometry_contract(
        command, frame, str(command.get("pattern_tf") or ""))
    if not local.allowed:
        return None
    command["spot_geometry_contract"] = "ELEVEN_3_PLUS_2_WICK_V1"
    command["spot_local_geometry_contract"] = SPOT_LOCAL_GEOMETRY_CONTRACT
    command["spot_local_geometry_metrics"] = copy.deepcopy(local.details)
    command["spot_lane"] = "LIVE"
    command["spot_macro"] = False
    return command


def single_line_to_render_pattern(analysis: dict, frame) -> Optional[dict]:
    """Convert a real 4+ contact TRENDLINE without inventing another edge."""
    if not isinstance(analysis, dict) or frame is None or len(frame) < 2:
        return None
    slug = str(analysis.get("slug") or "").upper()
    if slug not in SPOT_CANONICAL_SINGLE_LINE_TYPES:
        return None
    direction = ({"DYNAMIC_ASCENDING": "ASCENDING",
                  "DYNAMIC_DESCENDING": "DESCENDING",
                  "STATIC_HORIZONTAL": "HORIZONTAL"}.get(slug)
                 or str(analysis.get("trendline_direction") or "").upper())
    side = str(analysis.get("side") or "HIGH").upper()
    line = _line_command(
        analysis.get("line"), frame, side,
        int(analysis.get("x1") or (len(frame) - 1)),
        body_anchor_indices=analysis.get("body_anchor_indices") or (),
        live_contact_indices=analysis.get("live_contact_indices") or ())
    if not line:
        return None
    command = {
        "type": "TRENDLINE", "law_slug": "TRENDLINE",
        "trendline_direction": direction, "source_line_slug": slug,
        "shape": "single", "lines": [line],
        "law_valid": True, "spot_complete_structure": True,
        "spot_dedicated_engine": True, "geometry_owner": "SPOT_ENGINE",
        "engine_geometry": True, "trade_geometry": True,
        "select_state": "INSIDE", "break_state": "INSIDE",
        "pattern_tf": str(analysis.get("tf") or "").lower(),
        "x0": int(analysis.get("x0") or 0),
        "x1": int(analysis.get("x1") or (len(frame) - 1)),
        "score": float(analysis.get("geometry_quality") or 0.0),
        "touches": int(line.get("touch_count") or 0),
        "spot_analysis_window": int(analysis.get("analysis_window") or 0),
        "spot_geometry_quality": float(analysis.get("geometry_quality") or 0.0),
        "spot_pivot_radius": int(analysis.get("pivot_radius") or 2),
        "spot_touch_tolerance_atr": float(
            analysis.get("touch_tolerance_atr") or 0.60),
        "spot_pair_reject_reason": str(
            analysis.get("pair_reject_reason") or ""),
        "spot_body_adjusted_upper": bool(
            analysis.get("body_adjusted_upper")),
        "spot_geometry_contract": (
            "SINGLE_4_TOUCH_BODY_V2" if analysis.get("body_adjusted_upper")
            else "SINGLE_4_TOUCH_WICK_V2"),
    }
    verdict = validate_spot_public_geometry(command, frame)
    if not verdict.allowed:
        return None
    local = spot_local_geometry_contract(
        command, frame, str(command.get("pattern_tf") or ""))
    if not local.allowed:
        return None
    command["spot_local_geometry_contract"] = SPOT_LOCAL_GEOMETRY_CONTRACT
    command["spot_local_geometry_metrics"] = copy.deepcopy(local.details)
    command["spot_lane"] = "LIVE"
    command["spot_macro"] = False
    return command


def detect_spot_principal(frame, tf: str) -> Optional[dict]:
    """Eleven patterns first, one real line second, otherwise no geometry."""
    from analysis import engine_spot
    if frame is None or len(frame) < engine_spot.spot_min_analysis_bars(tf):
        return None
    diagnostics = {}
    try:
        try:
            analysis = engine_spot.analyze(
                frame, str(tf or "").lower(), diagnostics=diagnostics)
        except TypeError as exc:
            # Test doubles and rolling workers may still expose the old
            # two-argument signature; the production detector owns diagnostics.
            if "diagnostics" not in str(exc):
                raise
            analysis = engine_spot.analyze(frame, str(tf or "").lower())
    except Exception as exc:
        print(f"Spot eleven-family detector skipped {str(tf).upper()}: {exc}")
        analysis = None
    if diagnostics.get("selected_pair_reject_reason"):
        return None
    if analysis:
        if str(analysis.get("kind") or "") == "single_line":
            return single_line_to_render_pattern(analysis, frame)
        # A selected named pair is indivisible: local/public validation failure
        # is silence, never permission to manufacture a single-rail fallback.
        return analysis_to_render_pattern(analysis, frame)
    try:
        single = engine_spot.best_single_trendline(frame, str(tf or "").lower())
    except Exception as exc:
        print(f"Spot single-line fallback skipped {str(tf).upper()}: {exc}")
        single = None
    return single_line_to_render_pattern(single, frame) if single else None


def _spot_command_is_inside(command: dict, frame) -> bool:
    """Price has not closed beyond any detector-owned side at the live bar."""
    try:
        from analysis.render_kit import line_y
        lines = list(command.get("lines") or [])
        if not lines:
            return False
        n = len(frame) - 1
        close = float(frame["close"].iloc[-1])
        highs = [float(line_y(line, n)) for line in lines
                 if str(line.get("side") or "").upper() != "LOW"]
        lows = [float(line_y(line, n)) for line in lines
                if str(line.get("side") or "").upper() == "LOW"]
        if highs and close > max(highs):
            return False
        if lows and close < min(lows):
            return False
        return True
    except Exception:
        return False


def detect_spot_macro_patterns(frame, tf: str, *, exclude=()) -> list:
    """Retired compatibility endpoint: MACRO Spot publication is forbidden."""
    del frame, tf, exclude
    return []


def detect_spot_patterns(frame, tf: str, *, include_macro: bool = False) -> list:
    """Return at most one local, detector-owned Spot geometry.

    ``include_macro`` remains only for rolling-call compatibility and is ignored.
    """
    del include_macro
    pattern = detect_spot_principal(frame, tf)
    return [pattern] if isinstance(pattern, dict) else []
