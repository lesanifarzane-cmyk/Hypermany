"""Authoritative futures trigger-timeframe surgery for each setup family.

This table is deliberately *not* a shared grid. It was selected from the
read-only production audit on 2026-11-27 (30-day realised PnL plus current
QUALITY_HOLD volume), then applied only to NEW detection/pre-break work:

* TECHCLASSIC publishes ordinary signals only on 1h/4h. Its 15m detector stays
  alive in a private lane so a post-confirmation GOLDEN signal can still pass.
* PINVAL (PinWall) keeps 15m/1h/4h; recent 30m was negative and 2h weak.
* ALBROX keeps 30m/1h/2h/4h; its high-volume 15m lane was the weakest.
* TLBREAK keeps 30m/1h/4h; 15m and 2h were negative over the 90-day sample.

Daily 1d may remain a higher-timeframe CONTEXT input where a profile requires
it, but it is not a futures Setup trigger; 3d/1w belong to Spot's independent
contract, not the futures Setup grid.

Existing public EDUCATIONAL/APPROACHING chains are intentionally outside this
module and continue through confirmation. Only never-public QUALITY_HOLD rows
on retired frames may be retired by boot hygiene.

``VIVA_TECHCLASSIC_15M_GOLDEN_ONLY=0`` is the deliberate, restart-only rollback:
it restores ordinary TECHCLASSIC 15m publication without changing the shared
scanner grid or rebuilding a detector.

Spot owns a separate, exact four-frame contract in ``analysis.spot_engine`` and
must never import or derive its frames from this module.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Tuple


# Smart Money may request a daily ALBROX analysis candidate without reopening
# the retired daily setup lane for the main VIVA scanner. ContextVar keeps this
# opt-in thread/task-local and is reset even when detection raises.
_SMART_MONEY_ALBROX_ANALYSIS: ContextVar[bool] = ContextVar(
    "smart_money_albrox_analysis", default=False)


@contextmanager
def smart_money_albrox_analysis_context():
    token = _SMART_MONEY_ALBROX_ANALYSIS.set(True)
    try:
        yield
    finally:
        _SMART_MONEY_ALBROX_ANALYSIS.reset(token)


def smart_money_albrox_analysis_enabled() -> bool:
    return bool(_SMART_MONEY_ALBROX_ANALYSIS.get())


# Public trigger licences.  TECHCLASSIC 15m is intentionally absent: it is a
# detector-only lane until confirmation proves GOLDEN. Daily is context only.
FUTURES_SETUP_TRIGGER_TFS: Dict[str, Tuple[str, ...]] = {
    "TECHCLASSIC": ("1h", "4h"),
    "PINVAL": ("15m", "1h", "4h"),
    "ALBROX": ("30m", "1h", "2h", "4h"),
    "TLBREAK": ("30m", "1h", "4h"),
}

TECHCLASSIC_PRIVATE_TRIGGER_TFS: Tuple[str, ...] = ("15m",)
TECHCLASSIC_PRIVATE_MARKER = "TECHCLASSIC_15M_GOLDEN_ONLY_V1"

# Active detector function -> the family whose trigger licence it consumes.
# A detector may internally hand a counter-trend rejection to PINVAL, but its
# scan cost and originating geometry still belong to the named owner here.
DETECTOR_SETUP_CODE: Dict[str, str] = {
    "detect_technoclassic": "TECHCLASSIC",
    "detect_pinbar_zone": "PINVAL",
    "detect_pinwall_quality": "PINVAL",  # historical compatibility only
    "detect_albrox": "ALBROX",
    "detect_trendline_breakout": "TLBREAK",
    "detect_viva_tlbreak": "TLBREAK",
}


def _enabled(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default
    return str(value or "").strip().lower() not in {"0", "false", "off", "no"}


def techclassic_15m_golden_only_enabled() -> bool:
    """Whether ordinary 15m TECHCLASSIC publication is currently disabled."""
    return _enabled(os.getenv("VIVA_TECHCLASSIC_15M_GOLDEN_ONLY"), True)


def _field(subject: Any, name: str, default=None):
    if isinstance(subject, dict):
        return subject.get(name, default)
    return getattr(subject, name, default)


def _metadata(subject: Any) -> dict:
    value = _field(subject, "metadata", {})
    return value if isinstance(value, dict) else {}


def is_techclassic_15m(subject: Any) -> bool:
    """True for one TECHCLASSIC object on the 15m trigger frame."""
    return bool(
        str(_field(subject, "setup_code", "") or "").strip().upper()
        == "TECHCLASSIC"
        and str(_field(subject, "trigger_timeframe", "") or "").strip().lower()
        == "15m"
    )


def techclassic_private_15m_candidate(subject: Any) -> bool:
    """True when this object belongs to the active private-GOLDEN lane."""
    return techclassic_15m_golden_only_enabled() and is_techclassic_15m(subject)


def techclassic_private_15m_hold(subject: Any) -> bool:
    """True only for a row explicitly admitted into the private lane."""
    return bool(
        techclassic_private_15m_candidate(subject)
        and _metadata(subject).get("techclassic_private_lane")
        == TECHCLASSIC_PRIVATE_MARKER
    )


def mark_techclassic_private_15m(subject: Any) -> bool:
    """Stamp a detector candidate for private monitoring; never mint identity."""
    if not techclassic_private_15m_candidate(subject):
        return False
    md = _metadata(subject)
    md["techclassic_private_lane"] = TECHCLASSIC_PRIVATE_MARKER
    md["techclassic_public_timeframe_policy"] = "ORDINARY_1H_4H_GOLDEN_15M_V1"
    try:
        if not isinstance(subject, dict):
            subject.metadata = md
        else:
            subject["metadata"] = md
    except Exception:
        return False
    return True


def setup_trigger_tfs(setup_code: str) -> Tuple[str, ...]:
    """Public trigger frames for a governed futures setup.

    Turning the 15m GOLDEN-only switch off restores the former TECHCLASSIC
    tuple immediately after restart; all other setup contracts remain exact.
    """
    code = str(setup_code or "").strip().upper()
    allowed = FUTURES_SETUP_TRIGGER_TFS.get(code, ())
    if (code == "ALBROX" and smart_money_albrox_analysis_enabled()):
        # Local opt-in only; the public futures trigger table remains 30m/1h/2h/4h.
        return tuple(allowed) + ("1d",)
    if code == "TECHCLASSIC" and not techclassic_15m_golden_only_enabled():
        return TECHCLASSIC_PRIVATE_TRIGGER_TFS + tuple(allowed)
    return tuple(allowed)


def setup_detection_tfs(setup_code: str) -> Tuple[str, ...]:
    """Frames on which a detector may work, including private GOLDEN research."""
    code = str(setup_code or "").strip().upper()
    public = setup_trigger_tfs(code)
    if code == "TECHCLASSIC" and techclassic_15m_golden_only_enabled():
        return TECHCLASSIC_PRIVATE_TRIGGER_TFS + tuple(public)
    return tuple(public)


def setup_trigger_enabled(setup_code: str, timeframe: str) -> bool:
    """Whether this governed setup may do NEW *public* work on ``timeframe``.

    GRAND is a retired legacy daily style and never owns new futures Setup
    work. Other unknown setup families fail open so this surgical table cannot
    silently disable an unrelated detector.
    """
    code = str(setup_code or "").strip().upper()
    if code == "GRAND":
        return False
    if code not in FUTURES_SETUP_TRIGGER_TFS:
        return True
    return str(timeframe or "").strip().lower() in setup_trigger_tfs(code)


def setup_detection_enabled(setup_code: str, timeframe: str) -> bool:
    """Whether detector/pre-break work may run, including private 15m TC."""
    code = str(setup_code or "").strip().upper()
    if code == "GRAND":
        return False
    if code not in FUTURES_SETUP_TRIGGER_TFS:
        return True
    return str(timeframe or "").strip().lower() in setup_detection_tfs(code)


def detector_setup_code(detector: Callable | str) -> str:
    """Resolve an active detector to its governed setup family."""
    name = (detector if isinstance(detector, str)
            else getattr(detector, "__name__", ""))
    return DETECTOR_SETUP_CODE.get(str(name or ""), "")


def detector_trigger_enabled(detector: Callable | str, timeframe: str) -> bool:
    """Fail-open detector decision; private TECHCLASSIC 15m remains scanned."""
    code = detector_setup_code(detector)
    return True if not code else setup_detection_enabled(code, timeframe)
