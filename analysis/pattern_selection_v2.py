"""
Candidate ranking and adaptive chart-window helper for VIVA's per-setup pattern engines.

IMPORTANT:
- This module is intentionally additive and is NOT wired into main yet.
- It does not discover pivots or manufacture pattern geometry.
- It only ranks detector-produced candidates, removes near-duplicate lines,
  computes a geometry-driven candle window, and describes future projections.
- If no valid candidate survives, caller MUST render no pattern/line.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import exp, log10, isfinite
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class EngineProfile:
    code: str
    min_window: int
    preferred_window: int
    max_window: int
    hard_max_window: int
    max_live_distance_atr: float
    min_touches_per_edge: int
    proximity_weight: float
    touch_weight: float
    recency_weight: float
    span_weight: float
    lifecycle_weight: float


# Separate policy profiles. Shared maths; independent per-engine thresholds.
ENGINE_PROFILES: Dict[str, EngineProfile] = {
    "TECHCLASSIC": EngineProfile("TECHCLASSIC", 90, 160, 230, 320, 2.8, 3, 1.00, 1.20, 0.75, 0.90, 1.00),
    "TLBREAK":     EngineProfile("TLBREAK",     90, 150, 230, 320, 2.2, 2, 1.20, 1.00, 1.00, 0.75, 1.20),
    "ALBROX":      EngineProfile("ALBROX",     100, 170, 250, 340, 3.0, 2, 0.90, 1.10, 0.90, 1.00, 1.00),
    "PINVAL":      EngineProfile("PINVAL",      90, 140, 220, 300, 1.8, 2, 1.40, 1.00, 1.10, 0.50, 1.20),
    "PINWALLQ":    EngineProfile("PINWALLQ",    90, 150, 230, 300, 1.8, 2, 1.35, 1.05, 1.10, 0.60, 1.20),
    "SPOT":        EngineProfile("SPOT",       160, 240, 350, 400, 3.2, 2, 1.20, 1.15, 0.90, 1.00, 1.10),
}

TWO_EDGE_SHAPES = {"CONVERGING", "PARALLEL", "CHANNEL", "TRIANGLE", "WEDGE", "FLAG", "PENNANT", "BOX"}
INVALID_STATES = {"STALE", "FAR_INSIDE", "INVALIDATED", "EXPIRED", "NO_VALID_GEOMETRY"}
STATE_BONUS = {
    "INSIDE": 1.00, "APPROACH": 1.10, "NEAR_BREAK": 1.25,
    "TOUCH": 1.30, "BREAKING": 1.40, "BREAK_UP": 1.40,
    "BREAK_DOWN": 1.40, "BREAK_CLOSED": 1.45, "RETEST": 1.35,
    "CONFIRMED": 1.45,
}


def profile_for(setup_code: str) -> EngineProfile:
    code = str(setup_code or "").upper()
    if code not in ENGINE_PROFILES:
        raise ValueError(f"Unknown setup profile: {code}")
    return ENGINE_PROFILES[code]


def _float(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
        return v if isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _line_side(line: Dict[str, Any]) -> str:
    side = str(line.get("side") or "").upper()
    return "HIGH" if side in {"HIGH", "UPPER", "TOP"} else (
        "LOW" if side in {"LOW", "LOWER", "BOTTOM"} else side)


def line_value(line: Dict[str, Any], x: float) -> Optional[float]:
    """Project one serialized line at x. Supports linear and base-10 log fits."""
    try:
        if line.get("log_fit") and line.get("log_slope") is not None:
            ylog = _float(line.get("log_slope")) * float(x) + _float(line.get("log_intercept"))
            value = 10.0 ** ylog
        else:
            value = _float(line.get("slope")) * float(x) + _float(line.get("intercept"))
        return value if value > 0 and isfinite(value) else None
    except (OverflowError, ValueError):
        return None


def _touch_count(line: Dict[str, Any]) -> int:
    points = line.get("points") or []
    explicit = int(_float(line.get("touch_count"), 0))
    return max(explicit, len(points), len(line.get("touches") or []))


def _point_indices(line: Dict[str, Any]) -> List[int]:
    out: List[int] = []
    for point in line.get("points") or []:
        idx = point.get("index", point.get("x"))
        if idx is not None:
            out.append(int(_float(idx, -1)))
    for idx in line.get("touches") or []:
        out.append(int(_float(idx, -1)))
    return [x for x in out if x >= 0]


def _shape_requires_two_edges(candidate: Dict[str, Any]) -> bool:
    shape = str(candidate.get("shape") or candidate.get("geometry") or "").upper()
    kind = str(candidate.get("type") or candidate.get("slug") or "").upper()
    return any(token in shape or token in kind for token in TWO_EDGE_SHAPES)


def _candidate_state(candidate: Dict[str, Any]) -> str:
    return str(candidate.get("state") or candidate.get("lifecycle_state")
               or candidate.get("spot_alert_stage") or "UNKNOWN").upper()


def _line_live_distance(line: Dict[str, Any], live_index: int, live_price: float, atr: float) -> Optional[float]:
    y = line_value(line, live_index)
    if y is None or atr <= 0:
        return None
    return abs(y - live_price) / atr


def score_candidate(candidate: Dict[str, Any], *, live_index: int,
                    live_price: float, atr: float,
                    profile: EngineProfile) -> Optional[Dict[str, Any]]:
    """Return scored candidate evidence, or None when geometry is incomplete/stale."""
    if not isinstance(candidate, dict) or atr <= 0 or live_price <= 0:
        return None
    state = _candidate_state(candidate)
    if state in INVALID_STATES:
        return None
    lines = [x for x in (candidate.get("lines") or []) if isinstance(x, dict)]
    required = 2 if _shape_requires_two_edges(candidate) else 1
    if len(lines) < required:
        return None
    lines = lines[:2] if required == 2 else lines[:1]
    if any(_touch_count(line) < profile.min_touches_per_edge for line in lines):
        return None

    distances = [_line_live_distance(line, live_index, live_price, atr) for line in lines]
    distances = [d for d in distances if d is not None]
    if len(distances) < required:
        return None
    nearest = min(distances)
    if nearest > profile.max_live_distance_atr:
        return None

    total_touches = sum(_touch_count(line) for line in lines)
    touch_score = min(1.0, total_touches / float(required * max(profile.min_touches_per_edge + 1, 3)))
    indices = [i for line in lines for i in _point_indices(line)]
    x0 = int(_float(candidate.get("x0"), min(indices) if indices else 0))
    x1 = int(_float(candidate.get("x1"), live_index))
    if indices:
        x0 = min(x0, min(indices))
        x1 = max(x1, max(indices))
    span = max(1, min(live_index, x1) - max(0, x0) + 1)
    last_touch = max(indices) if indices else int(_float(candidate.get("last_touch_index"), x1))
    age = max(0, live_index - last_touch)
    recency_score = 1.0 / (1.0 + age / 24.0)
    proximity_score = max(0.0, 1.0 - nearest / profile.max_live_distance_atr)
    span_score = min(1.0, span / 100.0)
    lifecycle_score = STATE_BONUS.get(state, 0.75)
    detector_score = max(0.0, _float(candidate.get("score"), 0.0)) / 100.0
    total = (
        profile.proximity_weight * proximity_score
        + profile.touch_weight * touch_score
        + profile.recency_weight * recency_score
        + profile.span_weight * span_score
        + profile.lifecycle_weight * lifecycle_score
        + min(detector_score, 1.0) * 0.35
    )
    return {
        "candidate": candidate, "score": total, "state": state,
        "nearest_distance_atr": nearest, "touches": total_touches,
        "age_bars": age, "span_bars": span, "required_edges": required,
        "x0": x0, "x1": x1,
    }


def rank_candidates(candidates: Iterable[Dict[str, Any]], *, setup_code: str,
                    live_index: int, live_price: float, atr: float) -> List[Dict[str, Any]]:
    """Rank detector candidates for one setup only; never mix setup profiles."""
    profile = profile_for(setup_code)
    scored = []
    for candidate in candidates or []:
        row = score_candidate(candidate, live_index=live_index,
                              live_price=live_price, atr=atr, profile=profile)
        if row is not None:
            scored.append(row)
    scored.sort(key=lambda row: (
        -row["score"], row["nearest_distance_atr"], -row["touches"],
        row["age_bars"], -row["span_bars"]))
    return scored


def deduplicate_lines(lines: Sequence[Dict[str, Any]], *, live_index: int,
                      atr: float, price_tolerance_atr: float = 0.15,
                      slope_tolerance_atr_per_bar: float = 0.025) -> List[Dict[str, Any]]:
    """Remove same-side near-identical projections while retaining the stronger evidence."""
    kept: List[Dict[str, Any]] = []
    ordered = sorted(
        [dict(line) for line in lines if isinstance(line, dict)],
        key=lambda ln: (-_float(ln.get("score")), -_touch_count(ln))
    )
    for line in ordered:
        duplicate = False
        y = line_value(line, live_index)
        side = _line_side(line)
        slope = _float(line.get("slope"))
        for prior in kept:
            if _line_side(prior) != side:
                continue
            py = line_value(prior, live_index)
            if y is None or py is None:
                continue
            price_close = abs(y - py) <= price_tolerance_atr * atr
            slope_close = abs(slope - _float(prior.get("slope"))) <= slope_tolerance_atr_per_bar * atr
            if price_close and slope_close:
                duplicate = True
                break
        if not duplicate:
            kept.append(line)
    return kept


def choose_window(candidate: Dict[str, Any], *, available_bars: int,
                  live_index: int, setup_code: str) -> Dict[str, Any]:
    """Select chart bars after geometry selection. Refuses to silently clip anchors."""
    profile = profile_for(setup_code)
    if available_bars <= 0:
        raise ValueError("available_bars must be positive")
    lines = [x for x in (candidate.get("lines") or []) if isinstance(x, dict)]
    anchors = [int(_float(candidate.get("x0"), live_index))]
    anchors += _point_indices_from_lines(lines)
    left_anchor = max(0, min(anchors))
    right_anchor = min(live_index, max([int(_float(candidate.get("x1"), live_index))] + anchors))
    span = max(1, right_anchor - left_anchor + 1)
    left_context = max(12, int(span * 0.18))
    right_context = max(8, int(profile.preferred_window * 0.10))
    desired = max(profile.min_window, span + left_context + right_context)
    desired = min(desired, profile.hard_max_window, available_bars)
    desired = max(1, desired)
    start = max(0, live_index - desired + 1)
    anchor_clipped = left_anchor < start
    return {
        "bars": desired, "start_index": start, "end_index": live_index,
        "anchor_clipped": anchor_clipped,
        "profile_min": profile.min_window, "profile_preferred": profile.preferred_window,
        "profile_max": profile.max_window, "hard_max": profile.hard_max_window,
        "geometry_span": span,
    }


def _point_indices_from_lines(lines: Sequence[Dict[str, Any]]) -> List[int]:
    return [idx for line in lines for idx in _point_indices(line)]


def line_color(line: Dict[str, Any], *, pattern_edge: bool = False) -> str:
    """User visual law: upper edge red, lower edge green; single TL by slope."""
    side = _line_side(line)
    if pattern_edge and side == "HIGH":
        return "#D32F2F"
    if pattern_edge and side == "LOW":
        return "#168A45"
    slope = _float(line.get("slope"))
    return "#D32F2F" if slope < 0 else "#168A45"


def projection_segments(x_start: float, live_index: int,
                        future_bars: int) -> Dict[str, Tuple[float, float]]:
    """Solid history ends at live candle; dashed projection starts immediately after it."""
    return {
        "solid": (float(x_start), float(live_index)),
        "dashed": (float(live_index) + 0.01, float(live_index + max(1, future_bars))),
    }


def build_render_plan(candidates: Iterable[Dict[str, Any]], *, setup_code: str,
                      live_index: int, live_price: float, atr: float,
                      available_bars: int, future_bars: int = 6) -> Optional[Dict[str, Any]]:
    """Select one valid structure and return an explicit render plan. No fallback geometry."""
    ranked = rank_candidates(candidates, setup_code=setup_code,
                             live_index=live_index, live_price=live_price, atr=atr)
    if not ranked:
        return None
    winner = ranked[0]
    candidate = winner["candidate"]
    window = choose_window(candidate, available_bars=available_bars,
                           live_index=live_index, setup_code=setup_code)
    if window["anchor_clipped"]:
        # Do not draw a structure whose actual anchors are outside the visible frame.
        return None
    lines = deduplicate_lines(candidate.get("lines") or [],
                              live_index=live_index, atr=atr)
    if len(lines) < winner["required_edges"]:
        return None
    shape = str(candidate.get("type") or candidate.get("slug") or "UNKNOWN").upper()
    return {
        "setup_code": str(setup_code).upper(),
        "pattern": shape,
        "candidate": candidate,
        "selection": {k: v for k, v in winner.items() if k != "candidate"},
        "window": window,
        "lines": [
            {
                **line,
                "color": line_color(line, pattern_edge=(winner["required_edges"] == 2)),
                "projection": projection_segments(
                    max(0, int(_float(line.get("x0"), 0)) - window["start_index"]),
                    live_index - window["start_index"], future_bars),
            }
            for line in lines
        ],
        "fallback_geometry": False,
    }
