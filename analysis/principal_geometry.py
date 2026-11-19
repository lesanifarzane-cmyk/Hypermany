"""One-alert / one-principal-geometry ownership.

Detection decides geometry once.  This module only selects and freezes that
command; painters consume detached copies and are never allowed to refit,
append context lines, or write normalized points back into candidate metadata.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Iterable, Optional

from analysis.pattern_law import CANONICAL_PATTERN_SLUGS, canonical_pattern_slug


_CANONICAL = frozenset(CANONICAL_PATTERN_SLUGS)


def _slug(pattern: dict) -> str:
    return str(pattern.get("law_slug") or pattern.get("type") or "").upper()


def _lines(pattern: dict) -> list[dict]:
    return [line for line in (pattern.get("lines") or []) if isinstance(line, dict)]


def _line_is_owned_geometry(line: dict) -> bool:
    points = [p for p in (line.get("points") or []) if isinstance(p, dict)]
    if len(points) >= 2:
        try:
            return all(float(p.get("price")) > 0 for p in points[:2])
        except Exception:
            return False
    try:
        float(line.get("slope"))
        float(line.get("intercept"))
        return True
    except (TypeError, ValueError):
        return False


def _is_complete_canonical(pattern: dict) -> bool:
    canonical = canonical_pattern_slug(_slug(pattern))
    lines = _lines(pattern)
    return bool(canonical in _CANONICAL and len(lines) >= 2
                and all(_line_is_owned_geometry(line) for line in lines[:2]))


def _line_is_exact_owned_geometry(line: dict) -> bool:
    """True only for an unambiguous detector equation and defining pair.

    Legacy TLBREAK payloads sometimes stored three or four tolerance touches
    in ``points`` without saying which pair defined the equation.  A painter
    cannot choose that identity honestly.  New downstream serializers carry
    two defining points, calibrated coefficients and explicit ownership flags;
    those are independently checkable without refitting.
    """
    try:
        points = [p for p in (line.get("points") or []) if isinstance(p, dict)]
        if len(points) != 2 or not line.get("exact_anchor_pair") \
                or not line.get("validated_edge"):
            return False
        if any(p.get("index") is None or p.get("price") is None for p in points):
            return False
        # ``line_y`` handles both linear and calibrated log equations.
        from analysis.render_kit import line_y
        for point in points:
            actual = float(point["price"])
            projected = float(line_y(line, int(point["index"])))
            if abs(actual - projected) > max(1e-12, abs(actual) * 1e-8):
                return False
        return True
    except Exception:
        return False


def _is_exact_complete_canonical(pattern: dict) -> bool:
    canonical = canonical_pattern_slug(_slug(pattern))
    lines = _lines(pattern)
    return bool(canonical in _CANONICAL and len(lines) >= 2
                and all(_line_is_exact_owned_geometry(line)
                        for line in lines[:2]))


def _touch_count(line: dict) -> int:
    try:
        return max(int(line.get("touch_count") or 0), len(line.get("points") or []))
    except Exception:
        return 0


def _line_span(line: dict) -> float:
    xs = []
    for point in line.get("points") or []:
        try:
            xs.append(float(point.get("index")))
        except (TypeError, ValueError):
            continue
    if len(xs) >= 2:
        return max(xs) - min(xs)
    try:
        return max(0.0, float(line.get("x1")) - float(line.get("x0")))
    except (TypeError, ValueError):
        return 0.0


def pattern_strength(pattern: dict) -> float:
    """Render-only structural rank; it never affects trade eligibility."""
    if not isinstance(pattern, dict):
        return float("-inf")
    lines = _lines(pattern)
    if not lines:
        return float("-inf")
    complete = _is_complete_canonical(pattern)
    score = 10_000.0 if complete else 0.0
    score += min(len(lines), 2) * 500.0
    score += sum(_touch_count(line) for line in lines[:2]) * 120.0
    score += sum(min(_line_span(line), 500.0) for line in lines[:2])
    if pattern.get("law_valid") is False:
        score -= 20_000.0
    if pattern.get("near_break") is False:
        score -= 4_000.0
    if pattern.get("child"):
        score -= 2_000.0
    if pattern.get("far_major") or pattern.get("far_faint99p"):
        score -= 1_000.0
    return score


def _stable_pid(pattern: dict) -> str:
    existing = str(pattern.get("pid") or pattern.get("pattern_id") or "")
    if existing:
        return existing
    payload = {
        "type": _slug(pattern),
        "lines": [
            {
                "side": str(line.get("side") or ""),
                "points": [
                    {"ts": str(p.get("ts") or p.get("timestamp") or ""),
                     "price": p.get("price")}
                    for p in (line.get("points") or [])
                ],
                "slope": line.get("slope"), "intercept": line.get("intercept"),
            }
            for line in _lines(pattern)[:2]
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return "geo-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def select_principal_pattern(metadata: dict, patterns: Optional[Iterable[dict]] = None) -> Optional[dict]:
    """Select one command, with detector ownership and explicit PID first."""
    md = metadata if isinstance(metadata, dict) else {}
    owned = md.get("owned_pattern")
    if isinstance(owned, dict) and _lines(owned):
        return copy.deepcopy(owned)

    candidates = [copy.deepcopy(p) for p in (
        patterns if patterns is not None
        else (md.get("pattern_law_all") or md.get("render_patterns") or []))
        if isinstance(p, dict) and _lines(p)
    ]
    if not candidates:
        return None

    selected_pid = str(md.get("selected_pattern_pid") or md.get("pattern_lineage_key") or "")
    if selected_pid:
        exact = [p for p in candidates
                 if str(p.get("pid") or p.get("pattern_id") or "") == selected_pid]
        if exact:
            return max(exact, key=pattern_strength)

    cited = canonical_pattern_slug(md.get("law_slug") or md.get("pattern_type")
                                   or md.get("viva_pattern") or md.get("tl_pattern"))
    if cited:
        exact = [p for p in candidates if canonical_pattern_slug(_slug(p)) == cited]
        if exact:
            return max(exact, key=pattern_strength)

    complete = [p for p in candidates if _is_complete_canonical(p)]
    if complete:
        return max(complete, key=pattern_strength)
    return max(candidates, key=pattern_strength)


def choose_tlbreak_render_pattern(patterns: Iterable[dict],
                                  baseline: Optional[dict] = None) -> Optional[dict]:
    """Non-invasive TLBREAK chart adapter.

    The TLBREAK detector and trade line are untouched.  For presentation only,
    a complete, live, canonical two-edge structure outranks a local two-pivot
    half-line.  If no such complete structure exists, the detector baseline is
    returned verbatim.
    """
    candidates = [copy.deepcopy(p) for p in (patterns or [])
                  if isinstance(p, dict) and _is_exact_complete_canonical(p)
                  and p.get("law_valid") is not False and p.get("near_break") is not False]
    if candidates:
        return max(candidates, key=pattern_strength)
    return copy.deepcopy(baseline) if isinstance(baseline, dict) else None


def lock_principal_geometry(metadata: dict, preferred: Optional[dict] = None,
                            *, owner: str = "DETECTOR") -> Optional[dict]:
    """Freeze one detached command in all render-facing slots."""
    if not isinstance(metadata, dict):
        return None
    selected = (copy.deepcopy(preferred) if isinstance(preferred, dict)
                else select_principal_pattern(metadata))
    if not isinstance(selected, dict) or not _lines(selected):
        metadata["render_patterns"] = []
        metadata["pattern_law_all"] = []
        metadata["principal_geometry_locked"] = True
        metadata["geometry_owner"] = str(owner or "DETECTOR")
        return None

    # Preserve the detector's exact render payload for backward compatibility.
    # Ownership/PID annotations belong to the detached immutable owner command;
    # they must not rewrite a detector contract merely because it is rendered.
    render_selected = copy.deepcopy(selected)
    canonical = canonical_pattern_slug(_slug(selected))
    if canonical:
        selected["type"] = canonical
        selected["law_slug"] = canonical
        render_selected["type"] = canonical
        render_selected["law_slug"] = canonical
    selected["geometry_owner"] = str(owner or selected.get("geometry_owner") or "DETECTOR")
    selected["principal_geometry"] = True
    selected["pid"] = _stable_pid(selected)
    selected.setdefault("pattern_id", selected["pid"])

    # Every slot gets its own clone. The painter consumes ``owned_pattern``;
    # legacy validators may still compare ``render_patterns`` byte-for-byte
    # with the detector payload and therefore receive the unannotated clone.
    metadata["owned_pattern"] = copy.deepcopy(selected)
    metadata["render_patterns"] = [copy.deepcopy(render_selected)]
    metadata["pattern_law_all"] = [copy.deepcopy(render_selected)]
    metadata["render_patterns_trade"] = [copy.deepcopy(render_selected)]
    metadata["selected_pattern_pid"] = selected["pid"]
    metadata["pattern_pid"] = selected["pid"]
    metadata["principal_geometry_locked"] = True
    metadata["geometry_owner"] = str(owner or "DETECTOR")
    metadata["render_geometry_source"] = "PRINCIPAL_OWNER_V1"
    return copy.deepcopy(selected)


def detached_principal_patterns(metadata: dict) -> list[dict]:
    """Painter-facing pure read: always returns fresh objects."""
    if not isinstance(metadata, dict):
        return []
    if metadata.get("principal_geometry_locked"):
        owned = metadata.get("owned_pattern")
        return [copy.deepcopy(owned)] if isinstance(owned, dict) and _lines(owned) else []
    selected = select_principal_pattern(metadata)
    return [selected] if selected else []
