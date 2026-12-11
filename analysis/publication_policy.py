"""Non-bypassable quality policy for public signal publications.

A detector may keep lower-scored rows for diagnostics. Public quality starts at
score 8, except TLBREAK's initial WATCH where revalidated native two-pivot +
owned-stop evidence replaces (never inflates) that numeric floor. From 22:00
through 12:00 Asia/Tehran, score 8/9 may publish only the initial public WATCH;
every approach/ready/activation/confirmation boundary remains fail-closed at
10. TP/stop/closed lifecycle delivery remains unconditional in time. The floors
are product law, not tunable deployment thresholds.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


PUBLICATION_MIN_SCORE = 8.0
SCORE10_WINDOW_MIN_SCORE = 10.0
SCORE10_WINDOW_TZ = "Asia/Tehran"

# Initial alert/spot-watch is the public WATCH lane and stays on the ordinary
# score-8 floor.  Only stages that can approach, arm or activate a position
# belong to the 22:00–12:00 score-10 law. TP/stop/closed/verdict traffic is
# deliberately absent: an already-public position must always be managed.
_PUBLIC_WATCH_STAGES = frozenset({
    "alert", "spot_watch", "techclassic_preview",
})
_SCORE10_POSITION_STAGES = frozenset({
    "approach", "approaching", "ready", "confirmation", "confirmed",
    "confirmation_announce",
})
_PUBLIC_RECEIPT_KEYS = frozenset({
    "education_message_id", "education_chart_message_id",
    "alerts_short_message_id", "approaching_message_id",
    "stage_a_message_id", "stage_b_text_mid", "stage_b_chart_mid",
    "confirmation_chart_message_id", "confirmation_photo_message_id",
    "confirmation_message_sent", "confirmation_chart_sent",
})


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


def _metadata(subject: Any) -> dict:
    value = _field(subject, "metadata", {})
    return value if isinstance(value, dict) else {}


_TLBREAK_WATCH_EVIDENCE_SCHEMA = "TLBREAK_TWO_PIVOT_PREBREAK_V1"
_TLBREAK_WATCH_ADAPTER_SCHEMA = "TLBREAK_NATIVE_WATCH_PUBLICATION_V1"
_TLBREAK_NATIVE_MIN_SCORE = 6.0
_TLBREAK_NATIVE_MAX_DISTANCE_ATR = 2.40


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _tlbreak_native_watch_chain(subject: Any) -> bool:
    """Identify the namespaced chain; this may only make policy stricter."""
    md = _metadata(subject)
    adapter = md.get("publication_score_adapter")
    return bool(
        str(_field(subject, "setup_code", "") or "").upper() == "TLBREAK"
        and md.get("prebreak") is True
        and isinstance(adapter, dict)
        and adapter.get("schema") == _TLBREAK_WATCH_ADAPTER_SCHEMA
    )


def tlbreak_native_watch_evidence(subject: Any) -> tuple[bool, str]:
    """Revalidate the native evidence that may replace score 8 for a WATCH.

    This is deliberately independent of the provider's approval booleans. The
    exact two anchors, approaching slope, unbroken frozen close and setup-owned
    structural stop must all agree with the candidate's public price fields.
    It never authorizes approach/READY/confirmation, whose floor remains 10.
    """
    md = _metadata(subject)
    if not _tlbreak_native_watch_chain(subject):
        return False, "NOT_TLBREAK_NATIVE_WATCH"
    evidence = md.get("tlbreak_watch_evidence")
    if not isinstance(evidence, dict) \
            or evidence.get("schema") != _TLBREAK_WATCH_EVIDENCE_SCHEMA \
            or evidence.get("owner") != "TLBREAK_DETECTOR":
        return False, "EVIDENCE_SCHEMA_OR_OWNER"
    if str(md.get("alert_stage") or "").upper() != "PREBREAK" \
            or str(md.get("viva_state") or "").upper() != "S0_WATCH":
        return False, "NOT_PREBREAK_S0"

    score = publication_score(subject)
    if score is None or score < _TLBREAK_NATIVE_MIN_SCORE:
        return False, "DETECTOR_SCORE_BELOW_NATIVE_FLOOR"
    atr = _finite_float(evidence.get("atr"))
    edge = _finite_float(evidence.get("edge"))
    close = _finite_float(evidence.get("checked_close"))
    distance = _finite_float(evidence.get("distance_atr"))
    if atr is None or atr <= 0 or edge is None or edge <= 0 or close is None:
        return False, "NONFINITE_EDGE_ATR_CLOSE"
    if distance is None or distance < 0 or distance > _TLBREAK_NATIVE_MAX_DISTANCE_ATR:
        return False, "DISTANCE_OUTSIDE_NATIVE_WATCH_BAND"
    if evidence.get("edge_unbroken") is not True \
            or not str(evidence.get("checked_bar_ts") or ""):
        return False, "UNBROKEN_FRAME_PROOF_MISSING"

    direction = str(_field(subject, "direction", "") or "").upper()
    side = str(md.get("prebreak_side") or "").lower()
    if (direction, side) not in {("LONG", "upper"), ("SHORT", "lower")}:
        return False, "SIDE_DIRECTION_MISMATCH"
    if side == "upper" and close > edge + 0.10 * atr:
        return False, "FROZEN_CLOSE_ALREADY_ABOVE_EDGE"
    if side == "lower" and close < edge - 0.10 * atr:
        return False, "FROZEN_CLOSE_ALREADY_BELOW_EDGE"

    entry = _finite_float(_field(subject, "planned_entry", None))
    edge_md = _finite_float(md.get("prebreak_edge"))
    stop_entry = _finite_float(md.get("detector_stop_entry"))
    if entry is None or edge_md is None or stop_entry is None:
        return False, "ENTRY_EDGE_MISSING"
    price_eps = max(1e-12, abs(edge) * 1e-8)
    if max(abs(entry - edge), abs(edge_md - edge), abs(stop_entry - edge)) > price_eps:
        return False, "ENTRY_EDGE_DIVERGENCE"

    points = md.get("viva_watch_points")
    if not isinstance(points, list) or len(points) != 2 \
            or int(md.get("viva_touch_count") or 0) != 2 \
            or int(evidence.get("defining_pivots") or 0) != 2:
        return False, "NOT_EXACT_TWO_PIVOT_EVIDENCE"
    anchors = []
    for point in points:
        if not isinstance(point, dict):
            return False, "MALFORMED_PIVOT"
        ts = str(point.get("ts") or point.get("timestamp") or "")
        price = _finite_float(point.get("price"))
        try:
            index = int(point.get("index"))
        except (TypeError, ValueError):
            return False, "MALFORMED_PIVOT_INDEX"
        if not ts or price is None or price <= 0 or index < 0:
            return False, "MALFORMED_PIVOT"
        anchors.append((ts, price, index))
    if anchors[0][0] == anchors[1][0] or anchors[0][2] >= anchors[1][2]:
        return False, "DUPLICATE_OR_REVERSED_PIVOTS"

    line_geo = md.get("line_geo") if isinstance(md.get("line_geo"), dict) else {}
    slope = _finite_float(line_geo.get("b"))
    evidence_slope = _finite_float(evidence.get("slope"))
    if slope is None or evidence_slope is None \
            or abs(slope - evidence_slope) > max(1e-12, abs(slope) * 1e-8):
        return False, "SLOPE_EVIDENCE_DIVERGENCE"
    pair_slope = ((anchors[1][1] - anchors[0][1]) /
                  float(anchors[1][2] - anchors[0][2]))
    try:
        checked_index = int(evidence.get("checked_index"))
    except (TypeError, ValueError):
        return False, "CHECKED_INDEX_MISSING"
    projected_edge = anchors[0][1] + pair_slope * (checked_index - anchors[0][2])
    if (checked_index < anchors[1][2]
            or abs(pair_slope - slope) > max(1e-12, abs(slope) * 1e-8)
            or abs(projected_edge - edge) > price_eps):
        return False, "PIVOT_EQUATION_DIVERGENCE"
    if (direction == "LONG" and slope >= 0) or (direction == "SHORT" and slope <= 0):
        return False, "LINE_NOT_APPROACHING_PRICE"

    gates = _field(subject, "mandatory_gates", {})
    if not isinstance(gates, dict) or gates.get("pattern_validated") is not True:
        return False, "PATTERN_GATE_MISSING"
    stop = _finite_float(_field(subject, "sl", None))
    detector_stop = _finite_float(md.get("detector_stop"))
    anchor = _finite_float(md.get("stop_anchor"))
    if stop is None or detector_stop is None or anchor is None:
        return False, "OWNED_STOP_MISSING"
    if md.get("stop_owner_locked") is not True \
            or str(md.get("stop_owner") or "") != "TLBREAK_DETECTOR" \
            or not str(md.get("stop_owner_policy") or "").startswith("TLBREAK_") \
            or str(md.get("stop_contract_version") or "") != "SETUP_OWNED_V1":
        return False, "OWNED_STOP_CONTRACT_INVALID"
    if abs(stop - detector_stop) > max(1e-12, abs(stop) * 1e-8):
        return False, "STOP_FIELD_DIVERGENCE"
    if direction == "LONG" and not (0 < stop < anchor <= edge):
        return False, "LONG_STOP_NOT_BEHIND_STRUCTURE"
    if direction == "SHORT" and not (stop > anchor >= edge > 0):
        return False, "SHORT_STOP_NOT_BEHIND_STRUCTURE"
    return True, "TLBREAK_NATIVE_WATCH_EVIDENCE_VALID"


def _enabled(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default
    return str(value or "").strip().lower() not in {"0", "false", "off", "no"}


def score10_window_timezone() -> ZoneInfo:
    """Configured law timezone; invalid deployment input fails to Tehran.

    The user explicitly selected Tehran for the 22:00–12:00 clock.  Keeping the
    name configurable permits a deliberate future change without editing code,
    while a typo can never silently turn the law off.
    """
    name = str(os.getenv("VIVA_SCORE10_WINDOW_TZ", SCORE10_WINDOW_TZ)
               or SCORE10_WINDOW_TZ).strip()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(SCORE10_WINDOW_TZ)


def _hour_env(name: str, default: int) -> int:
    try:
        return max(0, min(23, int(os.getenv(name, str(default)) or default)))
    except (TypeError, ValueError):
        return default


def score10_window_settings(now: datetime | None = None) -> dict:
    """Return the sanitized effective law settings for audit/admin UX."""
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    zone = score10_window_timezone()
    return {
        "enabled": _enabled(os.getenv("VIVA_SCORE10_WINDOW_ENABLED"), True),
        "timezone": str(getattr(zone, "key", None) or SCORE10_WINDOW_TZ),
        "start_hour": _hour_env("VIVA_SCORE10_WINDOW_START_HOUR", 22),
        "end_hour": _hour_env("VIVA_SCORE10_WINDOW_END_HOUR", 12),
        "local_now": instant.astimezone(zone),
    }


def score10_window_active(now: datetime | None = None) -> bool:
    """True from 22:00 inclusive until 12:00 exclusive in Asia/Tehran."""
    settings = score10_window_settings(now)
    if not settings["enabled"]:
        return False
    local = settings["local_now"]
    start = int(settings["start_hour"])
    end = int(settings["end_hour"])
    minute = local.hour * 60 + local.minute
    start_minute, end_minute = start * 60, end * 60
    if start_minute == end_minute:
        return True
    if start_minute < end_minute:
        return start_minute <= minute < end_minute
    return minute >= start_minute or minute < end_minute


def score10_hold_required(subject: Any, *, stage: str = "",
                          now: datetime | None = None) -> bool:
    """Whether this activation/position boundary currently requires score 10.

    A score-8/9 initial watch may be public during the restricted window, but
    it carries ``score10_watch_only``.  That durable marker prevents noon from
    activating stale quality: only a genuine upgrade to 10 may arm/confirm it.
    ``score10_window_hold`` remains supported for pre-cutover private rows.
    """
    stage_name = str(stage or "unknown").strip().lower()
    if stage_name not in _SCORE10_POSITION_STAGES:
        return False
    md = _metadata(subject)
    # Native two-pivot evidence substitutes only for TLBREAK's WATCH score; it
    # can never substitute for a position. This floor is clock-independent.
    if _tlbreak_native_watch_chain(subject):
        return True
    return bool(md.get("score10_watch_only") or md.get("score10_window_hold")) \
        or score10_window_active(now)


def _has_public_receipt(subject: Any) -> bool:
    md = _metadata(subject)
    if bool(_field(subject, "approaching_sent", False)):
        return True
    return any(bool(md.get(key)) for key in _PUBLIC_RECEIPT_KEYS)


def publication_decision(subject: Any, *, stage: str = "",
                         now: datetime | None = None) -> PublicationDecision:
    score = publication_score(subject)
    sid = str(_field(subject, "signal_id", "") or "")
    stage_name = str(stage or "unknown").strip().lower()
    md = _metadata(subject)

    # An internal score-window hold has no public chain to update or close.
    # Lifecycle messages remain unrestricted for positions that *do* have a
    # public receipt, exactly as the user selected.
    if (md.get("score10_window_hold")
            and stage_name not in _SCORE10_POSITION_STAGES
            and not _has_public_receipt(subject)
            and (score is None or score < SCORE10_WINDOW_MIN_SCORE)):
        return PublicationDecision(
            False, score, SCORE10_WINDOW_MIN_SCORE,
            "PRIVATE_SCORE10_HOLD_HAS_NO_PUBLIC_CHAIN", stage_name, sid)

    minimum = (SCORE10_WINDOW_MIN_SCORE
               if score10_hold_required(subject, stage=stage_name, now=now)
               else PUBLICATION_MIN_SCORE)
    if score is None:
        return PublicationDecision(
            False, None, minimum, "SCORE_MISSING", stage_name, sid)
    if score < minimum:
        if _tlbreak_native_watch_chain(subject) \
                and minimum == PUBLICATION_MIN_SCORE:
            native_ok, native_reason = tlbreak_native_watch_evidence(subject)
            # Before a receipt, only the initial WATCH may use the adapter.
            # Afterwards its non-position updates/verdicts may close the public
            # chain; approach/READY/confirmation never reach this branch at 8.
            if native_ok and (stage_name == "alert" or _has_public_receipt(subject)):
                return PublicationDecision(
                    True, score, minimum,
                    "TLBREAK_NATIVE_WATCH_EVIDENCE_SUBSTITUTION",
                    stage_name, sid)
            if stage_name == "alert":
                return PublicationDecision(
                    False, score, minimum,
                    f"TLBREAK_NATIVE_WATCH_EVIDENCE_INVALID:{native_reason}",
                    stage_name, sid)
        reason = ("SCORE10_WATCH_ONLY_BELOW_REQUIRED"
                  if md.get("score10_watch_only")
                  else "SCORE10_HOLD_BELOW_REQUIRED"
                  if md.get("score10_window_hold")
                  else "SCORE_BELOW_SCORE10_WINDOW"
                  if minimum == SCORE10_WINDOW_MIN_SCORE
                  else "SCORE_BELOW_PUBLICATION_FLOOR")
        return PublicationDecision(False, score, minimum, reason, stage_name, sid)
    return PublicationDecision(True, score, minimum, "", stage_name, sid)


def publication_allowed(subject: Any, *, stage: str = "",
                        now: datetime | None = None) -> bool:
    return publication_decision(subject, stage=stage, now=now).allowed


@dataclass(frozen=True)
class RewardPublicationDecision:
    allowed: bool
    reward_r: float | None
    minimum_r: float
    reason: str
    stage: str
    signal_id: str


_REWARD_REQUIRED_STAGES = frozenset({
    "ready", "confirmation", "confirmed", "confirmation_announce",
    "techclassic_preview",
})


def minimum_reward_decision(subject: Any, *, stage: str = "") -> RewardPublicationDecision:
    """Judge the immutable price plan against the owner's ≥2.5R contract.

    The calculation always uses Entry, structural Stop and TP3 from the frozen
    snapshot/ladder.  Legacy ``rr_tp1``/``rr_tp2`` scalars are deliberately
    ignored because production rows proved they can disagree with the plan that
    charts and lifecycle execution actually use.
    """
    from analysis.trade_management import (MIN_FINAL_REWARD_R,
                                           ladder_final_reward_r,
                                           target_distance_cap_pct,
                                           trade_geometry_horizon)

    sid = str(_field(subject, "signal_id", "") or "")
    stage_name = str(stage or "unknown").strip().lower()
    minimum = float(MIN_FINAL_REWARD_R)
    if stage_name not in _REWARD_REQUIRED_STAGES:
        return RewardPublicationDecision(True, None, minimum, "", stage_name, sid)

    md = _metadata(subject)
    snap = md.get("confirmed_snapshot") if isinstance(md.get("confirmed_snapshot"), dict) else {}
    ladder = dict(md.get("target_ladder") or {})
    if snap.get("targets"):
        ladder["targets"] = list(snap.get("targets") or [])
    entry = snap.get("entry") or _field(subject, "planned_entry", 0.0)
    stop = snap.get("sl") or _field(subject, "sl", 0.0)
    # Current executable plans always declare their trigger timeframe.  Legacy
    # fixtures/rows without one retain the historical reward-only audit; once a
    # TF is declared, both the ≥2.5R floor and the hard TF target ceiling must
    # be simultaneously true.  An owned stop is preserved, never used as a
    # licence to manufacture the LTC/BNB/ADA out-of-horizon charts.
    trigger_tf = str(snap.get("trigger_timeframe")
                     or ladder.get("trigger_tf")
                     or _field(subject, "trigger_timeframe", "") or "").lower()
    if trigger_tf:
        horizon = trade_geometry_horizon(
            float(entry or 0.0), float(stop or 0.0), trigger_tf, minimum)
        if horizon.get("valid") and not horizon.get("allowed"):
            return RewardPublicationDecision(
                False, None, minimum, "STOP_TARGET_HORIZON_CONFLICT",
                stage_name, sid)
        try:
            targets = [float(value) for value in (ladder.get("targets") or [])]
            if targets:
                target_path = abs(targets[-1] - float(entry or 0.0))
                cap_distance = abs(float(entry or 0.0)) * \
                    target_distance_cap_pct(trigger_tf) / 100.0
                if target_path > cap_distance + max(
                        1e-12, abs(float(entry or 0.0)) * 1e-12):
                    return RewardPublicationDecision(
                        False, None, minimum,
                        "TARGET_PATH_EXCEEDS_TIMEFRAME_HORIZON",
                        stage_name, sid)
        except (TypeError, ValueError, OverflowError):
            pass
    reward = ladder_final_reward_r(ladder, entry=float(entry or 0.0),
                                   stop=float(stop or 0.0))
    if reward <= 0:
        return RewardPublicationDecision(
            False, None, minimum, "FROZEN_REWARD_PLAN_MISSING", stage_name, sid)
    if reward + 1e-9 < minimum:
        return RewardPublicationDecision(
            False, float(reward), minimum, "FINAL_REWARD_BELOW_2_5R", stage_name, sid)
    return RewardPublicationDecision(True, float(reward), minimum, "", stage_name, sid)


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
                    or str(md.get("strategy_variant") or "").upper()
                       in {"VIVA_TLBREAK", "TLBREAK_NATIVE"}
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


def _drawable_owned_pin_zone(metadata: dict) -> bool:
    """Validate PINVAL's detector-owned zone as first-class geometry.

    PINVAL is intentionally zone-first: an FVG/flip/order-block/pivot reaction
    can mint the setup without a structural trendline.  That zone is safe to
    publish only when the detector locked it, retained an immutable anchor and
    copied the same zone into the renderer with explicit ownership stamps.  A
    generic bottom/top dict is not enough and remains blocked.
    """
    md = metadata if isinstance(metadata, dict) else {}
    zone = md.get("pin_authorizing_zone")
    if not isinstance(zone, dict):
        return False
    if not (md.get("pin_setup_owned_zones") and md.get("pin_zone_locked")):
        return False
    try:
        bottom, top = float(zone.get("bottom")), float(zone.get("top"))
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(bottom) and math.isfinite(top)
            and top > bottom > 0):
        return False
    bias = str(zone.get("bias") or md.get("pin_zone_bias") or "").upper()
    if bias not in {"SUPPLY", "DEMAND"}:
        return False
    if not str(zone.get("kind") or "").strip() \
            or not str(zone.get("source") or md.get("pin_zone_source") or "").strip():
        return False
    if zone.get("x0") is None and not (zone.get("ts0") or zone.get("ts")):
        return False

    def same_owned_zone(rendered: Any) -> bool:
        if not isinstance(rendered, dict):
            return False
        if not (rendered.get("setup_owned") and rendered.get("pin_authorizing")):
            return False
        try:
            return (math.isclose(float(rendered.get("bottom")), bottom,
                                 rel_tol=1e-10, abs_tol=1e-12)
                    and math.isclose(float(rendered.get("top")), top,
                                     rel_tol=1e-10, abs_tol=1e-12)
                    and str(rendered.get("bias") or "").upper() == bias
                    and str(rendered.get("source") or "")
                    == str(zone.get("source") or md.get("pin_zone_source") or ""))
        except (TypeError, ValueError):
            return False

    return any(same_owned_zone(item) for item in (md.get("render_zones") or []))


def _owned_geometry_ok(metadata: dict, setup_code: str) -> bool:
    """Validate ownership, not merely the presence of generic chart geometry."""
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
        owner = str((pattern or {}).get("geometry_owner")
                    or md.get("geometry_owner") or "").upper()
        # An explicit foreign owner is terminal even if a valid native zone is
        # also present: contaminated ALBROX/TLBREAK lines must never be painted
        # as PINVAL evidence.
        if owner and not owner.startswith("PINVAL_"):
            return False
        slug = str((pattern or {}).get("law_slug")
                   or (pattern or {}).get("type") or "").upper()
        pin_owned = bool((pattern or {}).get("pinval_owned")
                         or (pattern or {}).get("pin_association")
                         or owner.startswith("PINVAL_"))
        if slug not in {"", "NONE", "PINBAR", "ZONE_REACTION"} \
                and _drawable_pattern(pattern) and pin_owned:
            return True
        # A scalar PINBAR is candle evidence, not a line command; however the
        # exact detector-authorising FVG/flip/order-block/pivot zone is itself
        # drawable, setup-owned geometry and is a valid native PINVAL contract.
        return _drawable_owned_pin_zone(md)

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
