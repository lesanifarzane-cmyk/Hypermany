"""Authoritative futures trigger-timeframe surgery for each setup family.

This table is deliberately *not* a shared grid.  It was selected from the
read-only production audit on 2026-11-27 (30-day realised PnL plus current
QUALITY_HOLD volume), then applied only to NEW detection/pre-break work:

* TECHCLASSIC keeps 15m/1h/4h; noisy 30m and weak 2h are retired.
* PINVAL (PinWall) keeps 15m/1h/4h; recent 30m was negative and 2h weak.
* ALBROX keeps 30m/1h/2h/4h; its high-volume 15m lane was the weakest.
* TLBREAK keeps 30m/1h/4h; 15m and 2h were negative over the 90-day sample.

Existing public EDUCATIONAL/APPROACHING chains are intentionally outside this
module and continue through confirmation.  Only never-public QUALITY_HOLD rows
on retired frames may be retired by boot hygiene.

Spot owns a separate, exact four-frame contract in ``analysis.spot_engine`` and
must never import or derive its frames from this module.
"""
from __future__ import annotations

from typing import Callable, Dict, Tuple

FUTURES_SETUP_TRIGGER_TFS: Dict[str, Tuple[str, ...]] = {
    "TECHCLASSIC": ("15m", "1h", "4h"),
    "PINVAL": ("15m", "1h", "4h"),
    "ALBROX": ("30m", "1h", "2h", "4h"),
    "TLBREAK": ("30m", "1h", "4h"),
}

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


def setup_trigger_tfs(setup_code: str) -> Tuple[str, ...]:
    """Exact trigger frames for a governed futures setup, or an empty tuple."""
    return FUTURES_SETUP_TRIGGER_TFS.get(
        str(setup_code or "").strip().upper(), ())


def setup_trigger_enabled(setup_code: str, timeframe: str) -> bool:
    """Whether this governed setup may do NEW work on ``timeframe``.

    Unknown setup families fail open so this surgical table cannot silently
    disable an unrelated detector.
    """
    code = str(setup_code or "").strip().upper()
    allowed = FUTURES_SETUP_TRIGGER_TFS.get(code)
    if allowed is None:
        return True
    return str(timeframe or "").strip().lower() in allowed


def detector_setup_code(detector: Callable | str) -> str:
    """Resolve an active detector to its governed setup family."""
    name = (detector if isinstance(detector, str)
            else getattr(detector, "__name__", ""))
    return DETECTOR_SETUP_CODE.get(str(name or ""), "")


def detector_trigger_enabled(detector: Callable | str, timeframe: str) -> bool:
    """Fail-open trigger decision for one detector invocation."""
    code = detector_setup_code(detector)
    return True if not code else setup_trigger_enabled(code, timeframe)
