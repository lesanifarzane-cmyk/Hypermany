"""Shared, renderer-neutral chart projection contracts.

Both the Spot renderer and every setup renderer import this module.  Keeping the
boundary here prevents either canvas from drifting to an all-dashed projection.
"""
from __future__ import annotations

import os


# A projected pattern/trend edge is solid from the live candle through the
# sixth forward candle.  Only x values strictly beyond this boundary may use a
# dashed continuation.
PROJECTION_SOLID_FORWARD_BARS = 6

# One visual weight for every detector-owned trendline and pattern edge on
# every public canvas (all futures setup families and Spot).  Distance,
# hierarchy and projected continuations may be expressed with alpha/dashes,
# never by making one rail thicker than its twin or one setup heavier than
# another.
STRUCTURE_LINE_WIDTH = 2.20


# Railway production has a 1 GB cgroup limit. A measured 16×9 canvas at 240
# DPI peaked around 756 MB RSS in an otherwise 101 MB process; the live service
# already sits around 450 MB, so an ordinary chart could be OOM-killed without
# a Python traceback. At 144 DPI the same render peaked around 395 MB total
# (about 293 MB incremental) while still producing a 2304×1296 source image.
SAFE_RENDER_DPI_MAX = 144
SAFE_RENDER_DPI_MIN = 72


def chart_render_dpi(env_name: str = "CHART_DPI") -> int:
    """Read a render DPI but enforce the empirically safe production ceiling."""
    try:
        requested = int(os.getenv(env_name, str(SAFE_RENDER_DPI_MAX)) or
                        SAFE_RENDER_DPI_MAX)
    except (TypeError, ValueError):
        requested = SAFE_RENDER_DPI_MAX
    return max(SAFE_RENDER_DPI_MIN, min(requested, SAFE_RENDER_DPI_MAX))


def projection_solid_end(live_x: float, terminal_x: float) -> float:
    """Return the last solid x coordinate, capped by the line's true terminal.

    ``live_x`` is the actual live-candle coordinate (normally ``len(frame)-1``),
    not the candle count.  This explicit convention prevents the common
    off-by-one error where ``count + 6`` accidentally reaches LIVE+7.
    """
    live = float(live_x)
    terminal = float(terminal_x)
    return min(terminal, live + float(PROJECTION_SOLID_FORWARD_BARS))
