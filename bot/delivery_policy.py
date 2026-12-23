"""Reversible, setup-scoped public-delivery policy for Railway cost control.

The message builders and legacy publication paths intentionally remain in the
codebase. Production defaults to ``COST_SAVER_V1`` *only* for the four futures
families owned by this service: PINVAL, ALBROX, TLBREAK and TECHCLASSIC. Their
first compact WATCH always carries its chart, Stage A/B are silent, and the
evidence-bound Confirmed package carries the next setup chart. Spot and any
unrelated/unknown setup keep legacy behaviour.

Setting ``VIVA_DELIVERY_PROFILE=LEGACY_FULL`` restores every former destination
and chart stage without rebuilding message formats. Individual ``VIVA_SEND_*``
switches may override one feature. Environment values are read at call time so
tests can exercise both profiles and a Railway restart can flip the policy.
"""
from __future__ import annotations

import os
from typing import Any


COST_SAVER_PROFILE = "COST_SAVER_V1"
LEGACY_FULL_PROFILE = "LEGACY_FULL"

# Historical names are deliberately accepted because durable lifecycle rows can
# outlive a detector rename. Prefix matching is restricted to these explicit
# families; SPOT/SPOTBREAK is rejected before this list is consulted.
_TARGET_PREFIXES = (
    "PINVAL", "PINWALL", "ALBROX", "TLBREAK", "TECHCLASSIC",
)
_SPOT_PREFIXES = ("SPOT", "SPOTBREAK")


def delivery_profile() -> str:
    value = str(os.getenv("VIVA_DELIVERY_PROFILE", COST_SAVER_PROFILE) or "")
    return value.strip().upper() or COST_SAVER_PROFILE


def _profile_default(cost_saver_value: bool) -> bool:
    return (bool(cost_saver_value) if delivery_profile() != LEGACY_FULL_PROFILE
            else not bool(cost_saver_value))


def _switch(name: str, cost_saver_value: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return _profile_default(cost_saver_value)
    return str(raw).strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _value(subject: Any, key: str):
    if isinstance(subject, dict):
        return subject.get(key)
    return getattr(subject, key, None) if subject is not None else None


def _normalise(value: Any) -> str:
    return "".join(ch for ch in str(value or "").upper() if ch.isalnum())


def is_cost_saver_futures(subject: Any) -> bool:
    """True only for the four requested futures setup families.

    ``subject`` may be a SignalCandidate or a durable lifecycle event dict.
    Engine/market metadata is checked first so a Spot row cannot accidentally
    enter the policy merely because a legacy source label contains a setup name.
    """
    if subject is None:
        return False
    metadata = _value(subject, "metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    engine = _normalise(
        metadata.get("engine") or _value(subject, "engine")
        or _value(subject, "market_type"))
    if any(engine.startswith(prefix) for prefix in _SPOT_PREFIXES):
        return False

    keys = (
        _value(subject, "setup_code"), _value(subject, "source"),
        _value(subject, "strategy"), _value(subject, "strategy_code"),
        metadata.get("setup_code"), metadata.get("source"),
    )
    normalised = tuple(filter(None, (_normalise(value) for value in keys)))
    if any(any(value.startswith(prefix) for prefix in _SPOT_PREFIXES)
           for value in normalised):
        return False
    return any(any(value.startswith(prefix) for prefix in _TARGET_PREFIXES)
               for value in normalised)


def _scoped_switch(name: str, cost_saver_value: bool, subject: Any,
                   *, legacy_value: bool) -> bool:
    # ``None`` is reserved for genuinely global routes (for example the old
    # journal digest); profile/override semantics continue to govern those.
    if subject is not None and not is_cost_saver_futures(subject):
        return bool(legacy_value)
    return _switch(name, cost_saver_value)


def detailed_alerts_enabled(subject: Any = None) -> bool:
    """Permanent detailed channel package (chart + long message)."""
    return _scoped_switch("VIVA_SEND_DETAILED_ALERTS", False, subject,
                          legacy_value=True)


def journal_enabled(subject: Any = None) -> bool:
    """VIVA-MON-SIGNALS / Viva Moon Signals mirror.

    An explicit false is a global retirement proof, not merely a cost-saver
    profile preference. Smart Money may reuse that retired destination only
    when every legacy setup family observes the same hard-off switch.
    """
    raw = os.getenv("VIVA_SEND_JOURNAL")
    if (raw is not None and str(raw).strip().lower() in {
            "0", "false", "off", "no", "disabled"}):
        return False
    return _scoped_switch("VIVA_SEND_JOURNAL", False, subject,
                          legacy_value=True)


def initial_alert_chart_enabled(subject: Any = None) -> bool:
    """Chart on the first compact WATCH — a non-optional publication invariant.

    Cost control may remove duplicate destinations and intermediate stages, but
    it may never detach a setup's concise card from its evidence chart.  A stale
    environment override therefore cannot turn this boundary off.
    """
    del subject
    return True


def stage_a_enabled(subject: Any = None) -> bool:
    """Early approaching chart; retired in the active compact profile."""
    return _scoped_switch("VIVA_SEND_STAGE_A", False, subject,
                          legacy_value=True)


def lifecycle_hit_charts_enabled(subject: Any = None) -> bool:
    """TP/stop chart rendering and upload; text receipts remain enabled."""
    return _scoped_switch("VIVA_RENDER_LIFECYCLE_HITS", False, subject,
                          legacy_value=True)


def intermediate_results_enabled(subject: Any = None) -> bool:
    """Duplicate TP/stop packages in the win-rate/results channel."""
    return _scoped_switch("VIVA_SEND_INTERMEDIATE_RESULTS", False, subject,
                          legacy_value=True)


def final_to_main_enabled(subject: Any = None) -> bool:
    """Duplicate final chart/message in the main compact channel."""
    return _scoped_switch("VIVA_SEND_FINAL_TO_MAIN", False, subject,
                          legacy_value=True)


def public_separators_enabled(subject: Any = None) -> bool:
    """Standalone separator messages around public packages."""
    return _scoped_switch("VIVA_SEND_PUBLIC_SEPARATORS", False, subject,
                          legacy_value=True)


def techclassic_preview_enabled(subject: Any = None) -> bool:
    """Standalone non-signal TECHCLASSIC preview publications."""
    return _scoped_switch("VIVA_SEND_TECHCLASSIC_PREVIEWS", False, subject,
                          legacy_value=True)


def setup_confirm_copy_enabled(subject: Any = None) -> bool:
    """Copy the main confirmation photo through Telegram instead of uploading."""
    return _scoped_switch("VIVA_COPY_SETUP_CONFIRM_FROM_MAIN", True, subject,
                          legacy_value=False)


def setup_status_edits_enabled(subject: Any = None) -> bool:
    """Keep setup-confirmed cards linked to TP/stop/final receipts.

    This is an integrity obligation, not an optional delivery destination.
    Cost profiles and stale environment switches may disable charts/mirrors,
    but may never leave a published setup card with dead lifecycle links.
    """
    del subject
    return True


def policy_snapshot(subject: Any = None) -> dict:
    return {
        "profile": delivery_profile(),
        "scope_applies": (True if subject is None
                          else is_cost_saver_futures(subject)),
        "detailed_alerts": detailed_alerts_enabled(subject),
        "journal": journal_enabled(subject),
        "initial_alert_chart": initial_alert_chart_enabled(subject),
        "stage_a": stage_a_enabled(subject),
        "stage_b": False,
        "lifecycle_hit_charts": lifecycle_hit_charts_enabled(subject),
        "intermediate_results": intermediate_results_enabled(subject),
        "final_to_main": final_to_main_enabled(subject),
        "final_to_results": True,
        "public_separators": public_separators_enabled(subject),
        "techclassic_preview": techclassic_preview_enabled(subject),
        "setup_confirm_copy": setup_confirm_copy_enabled(subject),
        "setup_status_edits": setup_status_edits_enabled(subject),
    }
