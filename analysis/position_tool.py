"""Immutable time geometry for the futures Long/Short position tool.

The tool is born with two timestamps: the entry-side left edge and a fixed
right edge.  Renderers may project those timestamps onto another display
frame, but may never rebuild either edge from the newest candle count.
"""
from __future__ import annotations

from typing import Optional, Tuple

import pandas as pd

# Preserve the width of the accepted confirmation tool: it historically opened
# 4.5 trigger candles into the future.  The defect was not this width; it was
# rebuilding the same 4.5 bars in front of *every new last candle*.
TOOL_FORWARD_BARS = 4.5
TOOL_GEOMETRY_SCHEMA = "IMMUTABLE_TIME_ANCHORS_V1"

_TF_MINUTES = {
    "1m": 1.0,
    "3m": 3.0,
    "5m": 5.0,
    "15m": 15.0,
    "30m": 30.0,
    "1h": 60.0,
    "2h": 120.0,
    "4h": 240.0,
    "8h": 480.0,
    "12h": 720.0,
    "1d": 1440.0,
    "3d": 4320.0,
    "1w": 10080.0,
}


def tool_timestamp(value) -> Optional[pd.Timestamp]:
    """Parse a stored time as naive UTC, returning ``None`` when unknowable."""
    if value in (None, ""):
        return None
    try:
        stamp = pd.Timestamp(str(value))
        if pd.isna(stamp):
            return None
        if stamp.tzinfo is not None:
            stamp = stamp.tz_convert("UTC").tz_localize(None)
        return stamp
    except Exception:
        return None


def timeframe_minutes(value: str) -> float:
    return float(_TF_MINUTES.get(str(value or "15m").strip().lower(), 15.0))


def derived_tool_right(entry: pd.Timestamp, trigger_tf: str) -> pd.Timestamp:
    """The original right edge, derived once from the trigger-timeframe width."""
    return entry + pd.Timedelta(
        minutes=timeframe_minutes(trigger_tf) * TOOL_FORWARD_BARS
    )


def tool_time_anchors(candidate, *, persist: bool = False) -> Tuple[
        Optional[pd.Timestamp], Optional[pd.Timestamp]]:
    """Return the immutable ``(left, right)`` tool timestamps.

    A stored right edge always wins.  Legacy rows that predate the second
    anchor get one deterministic edge from their frozen entry timestamp and
    trigger timeframe; crucially, neither edge depends on the latest candle or
    wall clock.  ``persist=True`` is used only before READY/CONFIRMED snapshot
    freeze so all new rows carry both anchors durably.
    """
    md = getattr(candidate, "metadata", None)
    if not isinstance(md, dict):
        md = {}
        try:
            candidate.metadata = md
        except Exception:
            pass

    left = tool_timestamp(md.get("tool_entry_ts"))
    if left is None:
        left = (tool_timestamp(getattr(candidate, "confirmed_at", ""))
                or tool_timestamp(getattr(candidate, "created_at", "")))

    right = tool_timestamp(md.get("tool_right_ts"))
    if left is not None and (right is None or right <= left):
        right = derived_tool_right(
            left, str(getattr(candidate, "trigger_timeframe", "15m") or "15m")
        )

    if persist and left is not None and right is not None:
        md.setdefault("tool_entry_ts", left.isoformat())
        # A missing/invalid legacy edge may be repaired, but an existing valid
        # timestamp is never moved.
        if tool_timestamp(md.get("tool_right_ts")) is None \
                or tool_timestamp(md.get("tool_right_ts")) <= left:
            md["tool_right_ts"] = right.isoformat()
        md["tool_geometry_schema"] = TOOL_GEOMETRY_SCHEMA
        candidate.metadata = md

    return left, right


def ensure_tool_time_anchors(candidate) -> Tuple[
        Optional[pd.Timestamp], Optional[pd.Timestamp]]:
    """Persist both anchors before an immutable snapshot is minted."""
    return tool_time_anchors(candidate, persist=True)
