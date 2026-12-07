"""Canonical geometry evidence and immutable pattern identity.

This module intentionally contains no fitter.  It validates and identifies the
geometry produced by the authoritative fitter; it never repairs, refits or
manufactures missing pivots.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Tuple

import pandas as pd

IDENTITY_VERSION = "v2"

# Owner v1.3: exactly 11 pattern families.  The internal slugs remain stable so
# existing messages and stored rows do not need to be re-keyed.
CANONICAL_PATTERN_FAMILIES: Tuple[str, ...] = (
    "WEDGE_FALLING",
    "WEDGE_RISING",
    "TRIANGLE_ASCENDING",
    "TRIANGLE_DESCENDING",
    "TRIANGLE_SYMMETRICAL",
    "RECTANGLE_BULLISH",
    "RECTANGLE_BEARISH",
    "CHANNEL_ASCENDING",
    "CHANNEL_DESCENDING",
    "BROADENING_ASCENDING",
    "BROADENING_DESCENDING",
)

CANONICAL_SINGLE_LINE_TYPES: Tuple[str, ...] = (
    "TRENDLINE",
    # Historical direction-specific identities remain readable. New Spot and
    # setup publications use TRENDLINE plus an explicit direction attribute.
    "DYNAMIC_ASCENDING",
    "DYNAMIC_DESCENDING",
    "STATIC_HORIZONTAL",
)

_FAMILY_ALIASES = {
    "FALLING_WEDGE": "WEDGE_FALLING",
    "RISING_WEDGE": "WEDGE_RISING",
    "ASCENDING_TRIANGLE": "TRIANGLE_ASCENDING",
    "DESCENDING_TRIANGLE": "TRIANGLE_DESCENDING",
    "SYMMETRICAL_TRIANGLE": "TRIANGLE_SYMMETRICAL",
    "BULLISH_RECTANGLE": "RECTANGLE_BULLISH",
    "BEARISH_RECTANGLE": "RECTANGLE_BEARISH",
    "BULL_RECT": "RECTANGLE_BULLISH",
    "BEAR_RECT": "RECTANGLE_BEARISH",
    "ASCENDING_PARALLEL_CHANNEL": "CHANNEL_ASCENDING",
    "DESCENDING_PARALLEL_CHANNEL": "CHANNEL_DESCENDING",
    "ASC_CHANNEL": "CHANNEL_ASCENDING",
    "DESC_CHANNEL": "CHANNEL_DESCENDING",
    "ASCENDING_BROADENING_CHANNEL_BULLISH_MEGAPHONE": "BROADENING_ASCENDING",
    "DESCENDING_BROADENING_CHANNEL_BEARISH_MEGAPHONE": "BROADENING_DESCENDING",
    "ASC_BROADENING": "BROADENING_ASCENDING",
    "DESC_BROADENING": "BROADENING_DESCENDING",
}


def canonical_family(value: str) -> str:
    slug = str(value or "").strip().upper()
    slug = _FAMILY_ALIASES.get(slug, slug)
    return slug if slug in CANONICAL_PATTERN_FAMILIES else ""


def canonical_market(value: str) -> str:
    market = str(value or "").strip().upper()
    if market in {"FUTURES", "FUTURE", "PERP", "PERPS", "PERPETUALS"}:
        return "PERPETUAL"
    return market if market in {"SPOT", "PERPETUAL"} else ""


def _timestamp_ns(value: Any) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return None
    try:
        stamp = pd.Timestamp(value)
        if pd.isna(stamp):
            return None
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        else:
            stamp = stamp.tz_convert("UTC")
        return int(stamp.value)
    except Exception:
        return None


def _point_value(point: dict, *names: str):
    for name in names:
        if name in point and point.get(name) is not None:
            return point.get(name)
    return None


@dataclass(frozen=True)
class EvidenceValidation:
    ok: bool
    reason_code: str
    pivots: Tuple[Dict[str, Any], ...] = ()
    touch_count: int = 0


@dataclass(frozen=True)
class IdentityResult:
    ok: bool
    pattern_id: str = ""
    reason_code: str = ""
    version: str = IDENTITY_VERSION
    payload: Optional[Dict[str, Any]] = None


def normalize_pivot_evidence(
    points: Optional[Iterable[dict]], *, expected_type: str = "",
    timeframe: str = "", require_absolute_timestamp: bool = True,
    require_explicit_timeframe: bool = False,
    require_explicit_source_id: bool = False,
    minimum: int = 2, window_length: int = 0,
) -> EvidenceValidation:
    """Validate and copy source pivots without fitting or synthesising them.

    ``expected_type`` is PH for an upper boundary and PL for a lower boundary.
    A missing type is accepted only when the source point explicitly carries a
    side/kind that resolves to the expected type.  New fitter pivots already
    carry the full fields; incomplete legacy records fail closed.
    """
    if points is None:
        return EvidenceValidation(False, "PIVOT_EVIDENCE_MISSING")
    try:
        raw = list(points)
    except Exception:
        return EvidenceValidation(False, "PIVOT_EVIDENCE_MALFORMED")
    if len(raw) < int(minimum):
        return EvidenceValidation(False, "INSUFFICIENT_INDEPENDENT_PIVOTS",
                                  touch_count=len(raw))

    want = str(expected_type or "").upper()
    if want in {"HIGH", "UPPER", "H"}:
        want = "PH"
    elif want in {"LOW", "LOWER", "L"}:
        want = "PL"
    out = []
    seen = set()
    prior_order = None
    for pos, point in enumerate(raw):
        if not isinstance(point, dict):
            return EvidenceValidation(False, "PIVOT_EVIDENCE_MALFORMED")
        try:
            price = float(_point_value(point, "price", "y", "value"))
        except Exception:
            return EvidenceValidation(False, "PIVOT_PRICE_MISSING")
        if not math.isfinite(price) or price <= 0:
            return EvidenceValidation(False, "PIVOT_PRICE_INVALID")

        ts_raw = _point_value(point, "timestamp", "ts", "time")
        ts_ns = _timestamp_ns(ts_raw)
        if require_absolute_timestamp and ts_ns is None:
            return EvidenceValidation(False, "ABSOLUTE_PIVOT_TIMESTAMP_MISSING")

        idx_raw = _point_value(point, "index", "x", "source_index")
        try:
            idx = int(idx_raw) if idx_raw is not None else None
        except Exception:
            return EvidenceValidation(False, "PIVOT_INDEX_INVALID")

        kind = str(_point_value(point, "pivot_type", "type", "kind", "side") or "").upper()
        kind = {"HIGH": "PH", "UPPER": "PH", "H": "PH",
                "LOW": "PL", "LOWER": "PL", "L": "PL"}.get(kind, kind)
        if want and kind != want:
            return EvidenceValidation(False, "WRONG_PIVOT_TYPE")
        if kind not in {"PH", "PL"}:
            return EvidenceValidation(False, "PIVOT_TYPE_MISSING")

        confirmed = point.get("confirmed")
        if confirmed is not True:
            return EvidenceValidation(False, "PIVOT_NOT_CONFIRMED")

        explicit_tf = str(_point_value(point, "timeframe", "tf") or "").lower()
        if require_explicit_timeframe and not explicit_tf:
            return EvidenceValidation(False, "PIVOT_TIMEFRAME_MISSING")
        tf = explicit_tf or str(timeframe or "").lower()
        if timeframe and tf and tf != str(timeframe).lower():
            return EvidenceValidation(False, "PIVOT_TIMEFRAME_MISMATCH")

        source_id = str(point.get("source_id") or "")
        if require_explicit_source_id and not source_id:
            return EvidenceValidation(False, "PIVOT_SOURCE_ID_MISSING")
        if not source_id:
            source_id = f"{kind}:{ts_ns if ts_ns is not None else idx}:{price:.15g}"
        identity = (kind, ts_ns if ts_ns is not None else idx)
        if identity in seen:
            return EvidenceValidation(False, "DUPLICATE_PIVOT_EVIDENCE")
        seen.add(identity)

        order = ts_ns if ts_ns is not None else idx
        if order is None:
            return EvidenceValidation(False, "PIVOT_SOURCE_ORDER_MISSING")
        if prior_order is not None and order <= prior_order:
            return EvidenceValidation(False, "PIVOT_ORDER_INVALID")
        prior_order = order

        copied = dict(point)
        copied.update({
            "price": price,
            "pivot_type": kind,
            "confirmed": True,
            "timeframe": tf,
            "source_id": source_id,
        })
        if ts_raw is not None:
            copied["timestamp"] = str(ts_raw)
            copied.setdefault("ts", str(ts_raw))
        if idx is not None:
            copied["index"] = idx
        out.append(copied)

    # Owner formula: independent same-side pivots are separated by at least
    # max(5, ceil(0.08 * window_length)) bars. When a caller does not supply
    # the fitted window, the evidence's own index span is the causal fallback.
    indices = [int(p["index"]) for p in out if p.get("index") is not None]
    if len(indices) == len(out) and len(indices) >= 2:
        span = max(1, int(window_length or (max(indices) - min(indices) + 1)))
        min_gap = max(5, int(math.ceil(0.08 * span)))
        if any((b - a) < min_gap for a, b in zip(indices, indices[1:])):
            return EvidenceValidation(False, "NON_INDEPENDENT_PIVOT_CLUSTER",
                                      tuple(out), len(out))
    return EvidenceValidation(True, "OK", tuple(out), len(out))


def line_points(line: Any) -> Optional[Iterable[dict]]:
    if line is None:
        return None
    if isinstance(line, dict):
        return line.get("points")
    return getattr(line, "points", None)


def line_side(line: Any, fallback: str = "") -> str:
    if line is None:
        return str(fallback or "").upper()
    value = line.get("side") if isinstance(line, dict) else getattr(line, "side", "")
    return str(value or fallback or "").upper()


def single_line_type(line: Any) -> str:
    """Classify direction without an unapproved numeric slope threshold."""
    try:
        if isinstance(line, dict):
            slope = float(line.get("log_slope") if line.get("log_fit")
                          and line.get("log_slope") is not None else line.get("slope"))
        else:
            slope = float(getattr(line, "log_slope")) if getattr(line, "log_fit", False) \
                else float(getattr(line, "slope"))
    except Exception:
        return ""
    if math.isclose(slope, 0.0, rel_tol=0.0, abs_tol=1e-15):
        return "STATIC_HORIZONTAL"
    return "DYNAMIC_ASCENDING" if slope > 0 else "DYNAMIC_DESCENDING"


def stable_pattern_identity(
    *, symbol: str, market: str, timeframe: str, family: str,
    upper: Any = None, lower: Any = None,
) -> IdentityResult:
    """Create a versioned identity from absolute source anchors.

    Window length, relative offsets, fitted slope and fitted intercept are
    deliberately excluded.  The function returns a structured rejection when
    required context or anchor evidence is missing; it never falls back to a
    slope-based identity.
    """
    symbol_n = str(symbol or "").strip().upper()
    market_n = canonical_market(market)
    tf_n = str(timeframe or "").strip().lower()
    family_n = canonical_family(family)

    present = [line for line in (upper, lower) if line is not None]
    if not family_n and len(present) == 1:
        family_n = single_line_type(present[0])
    if not symbol_n:
        return IdentityResult(False, reason_code="SYMBOL_MISSING")
    if not market_n:
        return IdentityResult(False, reason_code="MARKET_MISSING")
    if not tf_n:
        return IdentityResult(False, reason_code="TIMEFRAME_MISSING")
    if family_n not in CANONICAL_PATTERN_FAMILIES + CANONICAL_SINGLE_LINE_TYPES:
        return IdentityResult(False, reason_code="UNSUPPORTED_PATTERN_FAMILY")

    is_pattern = family_n in CANONICAL_PATTERN_FAMILIES
    if is_pattern and (upper is None or lower is None):
        return IdentityResult(False, reason_code="PATTERN_REQUIRES_TWO_EDGES")
    if not is_pattern and len(present) != 1:
        return IdentityResult(False, reason_code="SINGLE_LINE_REQUIRES_ONE_EDGE")

    edges: Dict[str, Any] = {}
    for role, line, expected in (("upper", upper, "PH"), ("lower", lower, "PL")):
        if line is None:
            continue
        try:
            if isinstance(line, dict):
                x0 = int(line.get("x0", 0))
                x1 = int(line.get("x1", x0))
                declared_window = int(line.get("fit_window_length") or 0)
            else:
                x0 = int(getattr(line, "first_index", 0))
                x1 = int(getattr(line, "last_index", x0))
                declared_window = int(getattr(line, "fit_window_length", 0) or 0)
            window_length = max(1, declared_window or (x1 - x0 + 1))
        except Exception:
            window_length = 0
        result = normalize_pivot_evidence(
            line_points(line), expected_type=expected,
            timeframe=tf_n, require_absolute_timestamp=True,
            require_explicit_timeframe=True,
            require_explicit_source_id=True,
            minimum=2, window_length=window_length,
        )
        if not result.ok:
            return IdentityResult(False, reason_code=f"{role.upper()}_{result.reason_code}")
        # Identity uses the two defining independent anchors only. Additional
        # confirmed touches advance CANDIDATE → CONFIRMED without minting a new
        # pattern instance; a different anchor pair still produces a new PID.
        edges[role] = [
            {
                "timestamp_ns": _timestamp_ns(p.get("timestamp") or p.get("ts")),
                "price": format(float(p["price"]), ".15g"),
                "pivot_type": p["pivot_type"],
                "source_id": p["source_id"],
            }
            for p in result.pivots[:2]
        ]

    payload = {
        "version": IDENTITY_VERSION,
        "symbol": symbol_n,
        "market": market_n,
        "timeframe": tf_n,
        "family": family_n,
        "edges": edges,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()[:20]
    return IdentityResult(True, f"pat-{IDENTITY_VERSION}-{family_n.lower()}-{digest}",
                          "OK", payload=payload)


def identity_matches(requested: str, *, stable_id: str = "",
                     legacy_ids: Iterable[str] = ()) -> bool:
    """Backward-compatible lookup without rewriting a published legacy ID."""
    value = str(requested or "")
    return bool(value and (value == str(stable_id or "")
                           or value in {str(x) for x in legacy_ids if str(x)}))
