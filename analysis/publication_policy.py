"""Non-bypassable quality policy for public signal publications.

A detector may keep lower-scored rows for diagnostics, but no signal/watch/
confirmation carrying a score below 8 may cross a Telegram publication
boundary.  The floor is product law, not a tunable deployment threshold.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


PUBLICATION_MIN_SCORE = 8.0


@dataclass(frozen=True)
class PublicationDecision:
    allowed: bool
    score: float | None
    minimum: float
    reason: str
    stage: str
    signal_id: str


def _field(subject: Any, name: str, default=None):
    if isinstance(subject, dict):
        return subject.get(name, default)
    return getattr(subject, name, default)


def publication_score(subject: Any) -> float | None:
    """Return a finite explicit score; missing/invalid values fail closed."""
    raw = _field(subject, "score", None)
    if raw is None and isinstance(subject, dict):
        raw = subject.get("publication_score")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def publication_decision(subject: Any, *, stage: str = "") -> PublicationDecision:
    score = publication_score(subject)
    sid = str(_field(subject, "signal_id", "") or "")
    stage_name = str(stage or "unknown").strip().lower()
    if score is None:
        return PublicationDecision(
            False, None, PUBLICATION_MIN_SCORE, "SCORE_MISSING", stage_name, sid)
    if score < PUBLICATION_MIN_SCORE:
        return PublicationDecision(
            False, score, PUBLICATION_MIN_SCORE, "SCORE_BELOW_PUBLICATION_FLOOR",
            stage_name, sid)
    return PublicationDecision(
        True, score, PUBLICATION_MIN_SCORE, "", stage_name, sid)


def publication_allowed(subject: Any, *, stage: str = "") -> bool:
    return publication_decision(subject, stage=stage).allowed


@dataclass(frozen=True)
class GeometryPublicationDecision:
    allowed: bool
    reason: str
    stage: str
    signal_id: str
    setup_code: str


# These stages either render a chart or publish/reuse a chart artifact.  Result
# and cancellation receipts remain deliverable so an already-open legacy chain
# can still be closed cleanly.
_GEOMETRY_REQUIRED_STAGES = frozenset({
    "alert", "update", "approach", "approaching", "ready",
    "confirmation", "confirmed", "confirmation_announce",
})
_GEOMETRY_REQUIRED_SETUPS = frozenset({
    "PINVAL", "PINWALL", "PINWALLQ", "ALBROX", "TLBREAK",
})


def _drawable_pattern(pattern: Any) -> bool:
    """True only for a stored, timestamp/index anchored line command."""
    if not isinstance(pattern, dict):
        return False
    lines = [line for line in (pattern.get("lines") or []) if isinstance(line, dict)]
    if not lines:
        return False
    for line in lines:
        points = [point for point in (line.get("points") or [])
                  if isinstance(point, dict)]
        if len(points) < 2:
            return False
        for point in points:
            try:
                price = float(point.get("price"))
            except (TypeError, ValueError):
                return False
            if not math.isfinite(price) or price <= 0:
                return False
            if point.get("index") is None and not (
                    point.get("ts") or point.get("timestamp") or point.get("bar_ts")):
                return False
    return True


def _geometry_contract_declared(metadata: dict, setup_code: str) -> bool:
    """Whether this row belongs to a setup generation with an owned contract.

    Old synthetic/unit fixtures and pre-contract database rows may carry only a
    setup label.  They are not silently reinterpreted here.  Current detectors
    stamp one of the markers below, which makes the strict gate mandatory.
    """
    code = str(setup_code or "").upper()
    md = metadata if isinstance(metadata, dict) else {}
    if md.get("geometry_publication_required"):
        return True
    # A pre-contract row that already carries a geometry payload must still be
    # audited.  In particular, historical PIN rows whose ``owned_pattern`` was
    # stamped by ALBROX are the contamination this boundary is meant to stop;
    # absence of the new marker must never turn that bad owner into a bypass.
    has_geometry_payload = bool(
        isinstance(md.get("owned_pattern"), dict)
        or isinstance(md.get("tlbreak_display_pattern"), dict)
        or isinstance(md.get("render_htf_pattern"), dict)
        or bool(md.get("render_patterns"))
        or bool(md.get("owned_patterns"))
        or md.get("geometry_owner")
    )
    if code == "TLBREAK":
        return bool(has_geometry_payload
                    or md.get("strategy_variant") == "VIVA_TLBREAK"
                    or md.get("tlbreak_owned")
                    or md.get("tlbreak_display_locked")
                    or md.get("geometry_publication_blocked"))
    if code == "ALBROX":
        return bool(has_geometry_payload
                    or "albrox_actionable_geometry" in md
                    or md.get("albrox_origin") or md.get("albrox_lane"))
    if code in {"PINVAL", "PINWALL", "PINWALLQ"}:
        return bool(has_geometry_payload
                    or md.get("pinval_render_contract")
                    or md.get("pin_render_contract_locked")
                    or md.get("pin_routed_from")
                    or md.get("geometry_publication_blocked"))
    return False


def _owned_geometry_ok(metadata: dict, setup_code: str) -> bool:
    """Validate ownership, not merely the presence of a generic chart shape."""
    code = str(setup_code or "").upper()
    md = metadata if isinstance(metadata, dict) else {}

    if code == "TLBREAK":
        pattern = md.get("tlbreak_display_pattern")
        owner = str((pattern or {}).get("geometry_owner")
                    or md.get("tlbreak_display_owner") or "").upper()
        return _drawable_pattern(pattern) and owner.startswith("TLBREAK_")

    if code == "ALBROX":
        pattern = md.get("owned_pattern")
        owner = str((pattern or {}).get("geometry_owner")
                    or md.get("geometry_owner") or "").upper()
        return _drawable_pattern(pattern) and owner.startswith("ALBROX_")

    if code in {"PINVAL", "PINWALL", "PINWALLQ"}:
        pattern = (md.get("owned_pattern")
                   if isinstance(md.get("owned_pattern"), dict)
                   else md.get("pinval_detected_pattern"))
        slug = str((pattern or {}).get("law_slug")
                   or (pattern or {}).get("type") or "").upper()
        # A PINBAR scalar level is candle evidence, not drawable structural
        # pattern geometry.  It cannot satisfy this publication contract.
        if slug in {"", "NONE", "PINBAR", "ZONE_REACTION"}:
            return False
        owner = str((pattern or {}).get("geometry_owner")
                    or md.get("geometry_owner") or "").upper()
        # An explicit foreign owner is terminal even if stale compatibility
        # flags such as pin_association survived on the contaminated row.
        if owner and not owner.startswith("PINVAL_"):
            return False
        pin_owned = bool((pattern or {}).get("pinval_owned")
                         or (pattern or {}).get("pin_association")
                         or owner.startswith("PINVAL_"))
        return _drawable_pattern(pattern) and pin_owned

    return True


def geometry_publication_decision(subject: Any, *, stage: str = "") \
        -> GeometryPublicationDecision:
    """Fail closed for chart-bearing setup publications without owned geometry.

    Detectors may retain zone-only or unpaintable rows for diagnostics.  They
    may not cross a public chart boundary: suppression is safer than asking the
    renderer to invent a replacement pattern.
    """
    stage_name = str(stage or "unknown").strip().lower()
    sid = str(_field(subject, "signal_id", "") or "")
    code = str(_field(subject, "setup_code", "") or "").upper()
    if stage_name not in _GEOMETRY_REQUIRED_STAGES \
            or code not in _GEOMETRY_REQUIRED_SETUPS:
        return GeometryPublicationDecision(True, "", stage_name, sid, code)
    metadata = _field(subject, "metadata", {})
    if not _geometry_contract_declared(metadata, code):
        return GeometryPublicationDecision(True, "", stage_name, sid, code)
    if _owned_geometry_ok(metadata, code):
        return GeometryPublicationDecision(True, "", stage_name, sid, code)
    return GeometryPublicationDecision(
        False, f"{code}_DETECTOR_GEOMETRY_MISSING", stage_name, sid, code)


def geometry_publication_allowed(subject: Any, *, stage: str = "") -> bool:
    return geometry_publication_decision(subject, stage=stage).allowed
