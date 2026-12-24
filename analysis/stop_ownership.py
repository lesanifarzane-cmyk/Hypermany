"""Detector-owned initial-stop contract.

The shared execution layer may propose a newer local base, but it must not
silently replace a stop that a setup's own detector has already declared as
part of its trade geometry.  Ownership is explicit for new candidates and can
be inferred from strong legacy markers so rows minted before this contract do
not change behaviour on their next pre-confirmation evaluation.

This module is intentionally dependency-light: detection, confirmation and the
canonical stop policy can all import it without creating an engine cycle.
"""
from __future__ import annotations

from typing import Any, Dict


_OWNED_SETUPS = {
    "LSR", "BOS1", "TLR", "SDR", "IFVG", "P1234",
    "PINVAL", "PINWALL", "PINWALLQ", "TLBREAK",
    "TECHCLASSIC", "ALBROX",
}

_CORE_POLICIES = {
    "LSR": "LSR_RAID_EXTREME",
    "BOS1": "BOS1_ORIGIN_SWING",
    "TLR": "TLR_RETEST_SWING",
    "SDR": "SDR_FLIP_ZONE_FAR_EDGE",
    "IFVG": "IFVG_BREAKER_FAR_EDGE",
    "P1234": "P1234_POINT3_INVALIDATION",
}


def _metadata(subject: Any) -> Dict[str, Any]:
    md = getattr(subject, "metadata", None)
    return md if isinstance(md, dict) else {}


def _side_ok(direction: str, entry: float, stop: float) -> bool:
    try:
        e, s = float(entry), float(stop)
    except (TypeError, ValueError):
        return False
    side = str(direction or "").upper()
    if e <= 0 or s <= 0 or side not in {"LONG", "SHORT"}:
        return False
    return s < e if side == "LONG" else s > e


def _inferred_owner(subject: Any, md: Dict[str, Any]) -> tuple[str, str]:
    """Return a legacy owner only when setup-specific evidence is unambiguous."""
    setup = str(getattr(subject, "setup_code", "") or "").upper()
    if setup not in _OWNED_SETUPS:
        return "", ""

    # Core and P1234 candidates are created only by their named detector.  New
    # rows carry an explicit lock; this branch keeps already-persisted rows on
    # the same setup-owned doctrine during migration.
    if setup in _CORE_POLICIES:
        return f"{setup}_DETECTOR", _CORE_POLICIES[setup]

    if setup in {"PINVAL", "PINWALL", "PINWALLQ"} and (
            md.get("pinv") or md.get("pin_shape")):
        # Legacy percentage-corridor fields are deliberately ignored. Only
        # setup identity/anatomy may infer PIN ownership during migration.
        routed = str(md.get("pin_routed_from") or "").upper()
        if routed == "TLBREAK_REJECTION":
            policy = "PIN_TLBREAK_REJECTION_WICK"
        elif routed == "ALBROX_LANEC":
            policy = "PIN_ALBROX_ZONE_REJECTION_FAR_EDGE"
        else:
            policy = "PIN_EXTREME_SWING"
        return "PINVAL_DETECTOR", policy

    if setup == "TLBREAK" and (
            str(md.get("strategy_variant") or "").upper()
            in {"VIVA_TLBREAK", "TLBREAK_NATIVE"}
            or md.get("tlbreak_owned") or md.get("viva_stop_anchor") is not None):
        if md.get("rejection_scalp"):
            policy = "TLBREAK_REJECTION_WICK"
        elif str(md.get("viva_state") or "").upper().startswith("S0_WATCH"):
            policy = "TLBREAK_WATCH_LAST_SWING"
        else:
            policy = "TLBREAK_PATTERN_SWING"
        return "TLBREAK_DETECTOR", policy

    if setup == "TECHCLASSIC" and (
            md.get("tc_owned") or md.get("tc_clean")
            or isinstance(md.get("technoclassic"), dict)):
        policy = ("TECHCLASSIC_HTF_SWING_LADDER"
                  if isinstance(md.get("stop_ladder"), dict)
                  else "TECHCLASSIC_PATTERN_ENGINE")
        return "TECHCLASSIC_DETECTOR", policy

    if setup == "ALBROX" and (md.get("albrox_owned") or md.get("albrox_lane")):
        lane = str(md.get("albrox_lane") or "").upper()
        policy = {
            "ALBROX_LANEA": "ALBROX_PATTERN_ENGINE",
            "ALBROX_LANEB": "ALBROX_ZONE_FAR_EDGE",
            "ALBROX_LANEC": "ALBROX_ZONE_REJECTION_FAR_EDGE",
        }.get(lane, "ALBROX_ENGINE")
        return "ALBROX_DETECTOR", policy

    return "", ""


def owned_stop_contract(subject: Any) -> Dict[str, Any]:
    """Describe a valid setup-owned stop, without mutating ``subject``.

    Explicit ownership wins.  For pre-contract rows, a known generic
    LocalBase overwrite can be reversed from its auditable ``previous_stop``;
    otherwise the current detector stop (or TLBREAK's stored anchor) is used.
    A wrong-side/zero stop never receives ownership and remains repairable by
    the shared safety layer.
    """
    md = _metadata(subject)
    explicit = bool(md.get("stop_owner_locked") and md.get("stop_owner"))
    owner = str(md.get("stop_owner") or "").upper() if explicit else ""
    policy = str(md.get("stop_owner_policy") or "").upper() if explicit else ""
    inferred = False
    if not owner:
        owner, policy = _inferred_owner(subject, md)
        inferred = bool(owner)
    if not owner:
        return {"valid": False, "reason": "STOP_OWNER_UNDECLARED"}

    candidates = []
    if explicit:
        candidates.append(("detector_stop", md.get("detector_stop")))
    else:
        # 6b10b19 stored the overwritten detector value in this packet.  It is
        # the only lossless recovery source for legacy PIN/TLBREAK/TC rows.
        local = md.get("local_base_stop")
        if isinstance(local, dict):
            candidates.append(("local_base_stop.previous_stop",
                               local.get("previous_stop")))
        if str(getattr(subject, "setup_code", "") or "").upper() == "TLBREAK":
            candidates.append(("viva_stop_anchor", md.get("viva_stop_anchor")))
    candidates.append(("candidate.sl", getattr(subject, "sl", 0.0)))

    entry = float(getattr(subject, "planned_entry", 0.0) or 0.0)
    direction = str(getattr(subject, "direction", "") or "").upper()
    for source, raw in candidates:
        try:
            stop = float(raw or 0.0)
        except (TypeError, ValueError):
            continue
        if _side_ok(direction, entry, stop):
            return {
                "valid": True,
                "owner": owner,
                "policy": policy or "DETECTOR_OWNED",
                "stop": stop,
                "entry": entry,
                "direction": direction,
                "source": source,
                "inferred": inferred,
            }
    return {"valid": False, "reason": "STOP_OWNER_VALUE_INVALID",
            "owner": owner, "policy": policy, "entry": entry,
            "direction": direction}


def claim_setup_stop(subject: Any) -> Dict[str, Any]:
    """Freeze the current detector stop when a setup declares its own engine.

    Called at the common detection funnel *before* generic LocalBase analysis.
    Unowned legacy setup families are untouched.
    """
    md = _metadata(subject)
    if md.get("stop_owner_locked") and md.get("stop_owner"):
        return owned_stop_contract(subject)
    owner, policy = _inferred_owner(subject, md)
    if not owner:
        return {"valid": False, "reason": "STOP_OWNER_UNDECLARED"}
    entry = float(getattr(subject, "planned_entry", 0.0) or 0.0)
    stop = float(getattr(subject, "sl", 0.0) or 0.0)
    direction = str(getattr(subject, "direction", "") or "").upper()
    if not _side_ok(direction, entry, stop):
        return {"valid": False, "reason": "STOP_OWNER_VALUE_INVALID",
                "owner": owner, "policy": policy}
    md.update({
        "stop_owner": owner,
        "stop_owner_policy": policy,
        "stop_owner_locked": True,
        "detector_stop": stop,
        "detector_stop_entry": entry,
    })
    subject.metadata = md
    return owned_stop_contract(subject)


def has_owned_stop(subject: Any) -> bool:
    return bool(owned_stop_contract(subject).get("valid"))


__all__ = ["claim_setup_stop", "has_owned_stop", "owned_stop_contract"]
