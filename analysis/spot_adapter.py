"""Dedicated Spot engine → immutable render-command adapter.

Spot alerts, confirmations, fingerprints and charts must all describe the same
complete two-edge structure.  This module is the only bridge from
``analysis.engine_spot`` objects to the renderer's serializable command shape;
it never invokes the generic setup pattern detector.
"""
from __future__ import annotations

import copy
import math
from typing import Dict, Optional


_BROAD_NAMES = {
    "CHANNEL_ASCENDING_BROAD", "CHANNEL_DESCENDING_BROAD",
    "BROADENING_CHANNEL", "BROADENING_WEDGE_RISING",
    "BROADENING_WEDGE_FALLING", "BROADENING",
}
_RECT_NAMES = {"RANGE", "RECTANGLE", "RECTANGLE_BULL", "RECTANGLE_BEAR"}


def _canonical_slug(analysis: dict, frame) -> Optional[str]:
    """Resolve one of the exact fourteen canonical geometries."""
    try:
        from analysis.pattern_law import canonical_pattern_slug
        # engine_spot owns this immutable identity.  Reclassifying the pair in
        # the adapter allowed chart and message to name one structure two ways.
        declared = canonical_pattern_slug(
            str(analysis.get("name_slug") or analysis.get("slug") or "")
        )
        if declared:
            return declared
    except Exception:
        pass

    name = str(analysis.get("name_slug") or "").upper()
    raw = str(analysis.get("slug") or "").upper()
    for value in (name, raw):
        if value in _BROAD_NAMES or "BROAD" in value:
            return "BROADENING"
        if value in _RECT_NAMES or value.startswith("RECTANGLE"):
            return "RECTANGLE"
        try:
            from analysis.pattern_law import canonical_pattern_slug
            canonical = canonical_pattern_slug(value)
            if canonical:
                return canonical
        except Exception:
            pass
    return None


def _line_command(line, frame, side: str, x1: int) -> Optional[dict]:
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
        if len(detector_anchors) < 2:
            # No synthetic/projection anchors in Spot: the exact detector pair
            # is part of the public geometry contract.
            return None
        # Only the defining pair receives anchor markers.  Tolerance-near
        # touches stay counted as evidence but are never drawn as if the
        # equation passed through their wick.
        detector_anchors = sorted(detector_anchors, key=lambda pair: pair[0])
        anchors = [detector_anchors[0], detector_anchors[-1]]
        exact_pair = True
        points = []
        for idx, detector_price in anchors:
            ts = frame["timestamp"].iloc[idx] if "timestamp" in frame.columns else frame.index[idx]
            points.append({
                "ts": str(ts), "timestamp": str(ts), "index": int(idx),
                "price": float(detector_price),
                "anchor_role": "DEFINING",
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
            "exact_anchor_pair": bool(exact_pair),
            "spot_dedicated_line": True,
        }
    except Exception:
        return None


def analysis_to_render_pattern(analysis: dict, frame) -> Optional[dict]:
    """Convert one dedicated-engine result into one complete frozen command."""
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
                "TRIANGLE_ASCENDING", "TRIANGLE_DESCENDING",
                "PENNANT_BULL", "PENNANT_BEAR"}:
        shape = "converging"
    elif slug == "BROADENING":
        shape = "diverging"
    else:
        shape = "parallel"
    result = analysis.get("result")
    score = float(getattr(result, "score", 0.0) or 0.0)
    cmd = {
        "type": slug,
        "law_slug": slug,
        "shape": shape,
        "lines": [upper, lower],
        "law_valid": True,
        "spot_complete_structure": True,
        "spot_dedicated_engine": True,
        "geometry_owner": "SPOT_ENGINE",
        "engine_geometry": True,
        "trade_geometry": True,
        "select_state": state,
        "break_state": state,
        "spot_breakout": copy.deepcopy(analysis.get("breakout") or {}),
        "spot_raw_slug": str(analysis.get("slug") or ""),
        "spot_name_slug": str(analysis.get("name_slug") or ""),
        "spot_direction": str(analysis.get("direction") or ""),
        "pattern_tf": str(analysis.get("tf") or "").lower(),
        "x0": x0,
        "x1": x1,
        "score": score,
        "touches": int(upper.get("touch_count", 0)) + int(lower.get("touch_count", 0)),
    }
    target = analysis.get("target")
    try:
        if target is not None and float(target) > 0:
            cmd["target_price"] = float(target)
    except (TypeError, ValueError):
        pass
    return cmd


def detect_spot_principal(frame, tf: str) -> Optional[dict]:
    """Run the dedicated Spot engine once and return its principal command."""
    if frame is None or len(frame) < 60:
        return None
    try:
        from analysis.engine_spot import analyze
        result = analyze(frame, str(tf or "").lower())
        return analysis_to_render_pattern(result, frame) if result else None
    except Exception as exc:
        print(f"Spot dedicated adapter skipped {str(tf).upper()}: {exc}")
        return None


def detect_spot_patterns(frame, tf: str) -> list:
    """List-shaped compatibility view: zero or one principal complete shape."""
    pattern = detect_spot_principal(frame, tf)
    return [pattern] if isinstance(pattern, dict) else []
