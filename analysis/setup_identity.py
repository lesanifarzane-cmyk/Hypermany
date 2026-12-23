"""Canonical internal identity and public board names for active setups.

Internal ``setup_code`` values remain stable database/license keys.  Public
board names are presentation only.  ``strategy_variant`` must identify the
actual setup owner; the historical shared ``VIVA_TLBREAK`` value is retained in
``legacy_strategy_variant`` during normalization and can no longer make a
TECHCLASSIC row look like TLBREAK.
"""
from __future__ import annotations

from typing import Any


# Three public boards/channels, four independent setup owners.  ALBROX and
# TLBREAK intentionally share the Alborox-TLB board but never an ID prefix,
# strategy variant, badge, detector owner or persistence identity.
PUBLIC_BOARD_BY_SETUP = {
    "PINVAL": "Pinval",
    "PINWALL": "Pinval",
    "PINWALLQ": "Pinval",
    "ALBROX": "Alborox-TLB",
    "TLBREAK": "Alborox-TLB",
    "TECHCLASSIC": "TECE",
}

PUBLIC_SETUP_NAME_BY_SETUP = {
    "PINVAL": "Pinval",
    "PINWALL": "Pinval",
    "PINWALLQ": "Pinval",
    "ALBROX": "Alborox",
    "TLBREAK": "Alborox-TLB",
    "TECHCLASSIC": "TECE",
}

NATIVE_VARIANT_BY_SETUP = {
    "PINVAL": "PINVAL_NATIVE",
    "PINWALL": "PINVAL_NATIVE",
    "PINWALLQ": "PINVAL_NATIVE",
    "ALBROX": "ALBROX_NATIVE",
    "TLBREAK": "TLBREAK_NATIVE",
    "TECHCLASSIC": "TECHCLASSIC_NATIVE",
}

LEGACY_SHARED_VARIANT = "VIVA_TLBREAK"


def public_board_name(setup_code: str) -> str:
    code = str(setup_code or "").upper()
    return PUBLIC_BOARD_BY_SETUP.get(code, code or "VIVA")


def public_setup_name(setup_code: str) -> str:
    code = str(setup_code or "").upper()
    return PUBLIC_SETUP_NAME_BY_SETUP.get(code, code or "VIVA")


def native_strategy_variant(setup_code: str) -> str:
    code = str(setup_code or "").upper()
    return NATIVE_VARIANT_BY_SETUP.get(code, code or "UNKNOWN")


def _metadata(subject: Any) -> dict:
    if isinstance(subject, dict):
        value = subject.get("metadata")
        if not isinstance(value, dict):
            value = {}
            subject["metadata"] = value
        return value
    value = getattr(subject, "metadata", None)
    if not isinstance(value, dict):
        value = {}
        setattr(subject, "metadata", value)
    return value


def _setup(subject: Any) -> str:
    value = (subject.get("setup_code") if isinstance(subject, dict)
             else getattr(subject, "setup_code", ""))
    return str(value or "").upper()


def canonicalize_candidate_identity(subject: Any) -> Any:
    """Normalize only the obsolete shared variant; never guess a setup code.

    ``setup_code`` is the detector/persistence owner and therefore wins.  This
    converts old in-memory/replayed rows at every boundary while preserving the
    old marker as audit provenance.  Setup-specific variants other than the
    obsolete shared value are left untouched.
    """
    setup = _setup(subject)
    if setup not in NATIVE_VARIANT_BY_SETUP:
        return subject
    md = _metadata(subject)
    md["public_family"] = public_setup_name(setup)
    md["public_board"] = public_board_name(setup)
    variant = str(md.get("strategy_variant") or "").upper()
    if variant == LEGACY_SHARED_VARIANT:
        md.setdefault("legacy_strategy_variant", LEGACY_SHARED_VARIANT)
        md["strategy_variant"] = native_strategy_variant(setup)
        md["identity_normalized"] = "SETUP_OWNER_WINS_V1"
    return subject


def uses_viva_state_machine(subject_or_metadata: Any) -> bool:
    """Behavior marker independent from public/storage setup identity."""
    if isinstance(subject_or_metadata, dict) and "metadata" not in subject_or_metadata:
        md = subject_or_metadata
    else:
        md = _metadata(subject_or_metadata)
    return bool(
        md.get("viva_state_machine_contract")
        or str(md.get("strategy_variant") or "").upper() == LEGACY_SHARED_VARIANT
        or str(md.get("legacy_strategy_variant") or "").upper()
           == LEGACY_SHARED_VARIANT
    )


def identity_contract(subject: Any) -> tuple[bool, str]:
    """Fail closed when a canonical known variant belongs to another setup."""
    setup = _setup(subject)
    if setup not in NATIVE_VARIANT_BY_SETUP:
        return True, ""
    md = _metadata(subject)
    variant = str(md.get("strategy_variant") or "").upper()
    expected = native_strategy_variant(setup)
    known = set(NATIVE_VARIANT_BY_SETUP.values()) | {LEGACY_SHARED_VARIANT}
    if variant in known and variant != expected:
        return False, f"SETUP_VARIANT_MISMATCH:{setup}:{variant}:{expected}"
    family = str(md.get("public_family") or public_setup_name(setup))
    if family != public_setup_name(setup):
        return False, f"SETUP_PUBLIC_FAMILY_MISMATCH:{setup}:{family}"
    board = str(md.get("public_board") or public_board_name(setup))
    if board != public_board_name(setup):
        return False, f"SETUP_PUBLIC_BOARD_MISMATCH:{setup}:{board}"
    return True, ""
