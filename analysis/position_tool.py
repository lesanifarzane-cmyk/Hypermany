"""Deterministic time geometry for the futures Long/Short position tool.

A futures tool is anchored to the trigger-timeframe candle bucket containing
confirmation.  Its horizontal width is stored as a *number of candles*, not as
an absolute duration to be reused on every display timeframe.  Therefore a
12-candle 1H tool remains 12 candle columns when it is rendered once on 2H.
Price geometry (Entry, initial stop and TP ladder) is deliberately outside this
module and is never changed by temporal projection.
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

import pandas as pd

# Historical tools were accepted with a 4.5-trigger-candle width.  Keep that as
# the deterministic fallback for rows that predate an explicit width.  New
# confirmation packages are initialized at exactly twelve candles; they carry
# the width explicitly, so legacy 4.5/10-candle rows can never be stretched by
# the cutover.
TOOL_FORWARD_BARS = 4.5
NEW_TOOL_FORWARD_BARS = 12.0
TOOL_GEOMETRY_SCHEMA = "CONFIRMATION_BUCKET_CANDLE_COUNT_V2"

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


def timeframe_bucket(value, timeframe: str) -> Optional[pd.Timestamp]:
    """UTC candle-open bucket containing ``value`` for ``timeframe``."""
    stamp = tool_timestamp(value)
    if stamp is None:
        return None
    step_ns = int(round(timeframe_minutes(timeframe) * 60.0 * 1_000_000_000.0))
    if step_ns <= 0:
        return stamp
    # All product buckets used here are UTC/Unix aligned.  Integer arithmetic
    # avoids pandas frequency aliases and works for 2H as well as minute frames.
    return pd.Timestamp((int(stamp.value) // step_ns) * step_ns)


def _candle_span(timeframe: str, width_bars: float) -> pd.Timedelta:
    """Explicit-nanosecond span (stable across pandas 2/3 timedelta parsing)."""
    nanoseconds = int(round(
        timeframe_minutes(timeframe) * float(width_bars) * 60.0 * 1_000_000_000.0
    ))
    return pd.Timedelta(nanoseconds, unit="ns")


def derived_tool_right(entry: pd.Timestamp, trigger_tf: str,
                       width_bars: float = TOOL_FORWARD_BARS) -> pd.Timestamp:
    """Right boundary of ``width_bars`` trigger candles from its start bucket."""
    left = timeframe_bucket(entry, trigger_tf)
    if left is None:
        left = entry
    return left + _candle_span(trigger_tf, width_bars)


def _metadata(candidate) -> dict:
    md = getattr(candidate, "metadata", None)
    if not isinstance(md, dict):
        md = {}
        try:
            candidate.metadata = md
        except Exception:
            pass
    return md


def _confirmation_timestamp(candidate, md: dict) -> Optional[pd.Timestamp]:
    """Authoritative confirmation minute, with deterministic legacy fallbacks."""
    snap = md.get("confirmed_snapshot")
    snap_confirmed = (snap.get("confirmed_at")
                      if isinstance(snap, dict) else None)
    for value in (
        snap_confirmed,
        md.get("tool_confirmation_ts"),
        getattr(candidate, "confirmed_at", ""),
        md.get("tool_entry_ts"),
        getattr(candidate, "created_at", ""),
    ):
        stamp = tool_timestamp(value)
        if stamp is not None:
            return stamp
    return None


def tool_width_bars(candidate, *, persist: bool = False) -> float:
    """Return the accepted horizontal width in trigger-candle units.

    V2 rows carry ``tool_width_bars`` explicitly.  For a V1 row, derive it once
    from its two frozen timestamps and native trigger timeframe.  No newest
    candle, wall clock or display timeframe participates in this calculation.
    """
    md = _metadata(candidate)
    width = 0.0
    try:
        width = float(md.get("tool_width_bars") or 0.0)
    except Exception:
        width = 0.0
    if not math.isfinite(width) or width <= 0:
        raw_left = tool_timestamp(md.get("tool_entry_ts"))
        raw_right = tool_timestamp(md.get("tool_right_ts"))
        if raw_left is not None and raw_right is not None and raw_right > raw_left:
            duration_min = float((raw_right - raw_left).total_seconds()) / 60.0
            width = duration_min / max(
                timeframe_minutes(str(getattr(candidate, "trigger_timeframe", "15m")
                                      or "15m")), 1e-12)
    if not math.isfinite(width) or width <= 0:
        width = float(TOOL_FORWARD_BARS)
    if persist:
        md["tool_width_bars"] = float(width)
        candidate.metadata = md
    return float(width)


def tool_time_anchors(candidate, *, persist: bool = False,
                      display_tf: Optional[str] = None) -> Tuple[
                          Optional[pd.Timestamp], Optional[pd.Timestamp]]:
    """Return bucket-aligned ``(left, right)`` boundaries for a display frame.

    The left boundary is the candle bucket containing the exact confirmation
    minute.  The right boundary is rebuilt from the *stored candle count* for
    the requested display timeframe.  This is intentional: a 12-candle 1H tool
    has twelve 2H columns after the single authorized step, rather than shrinking
    to six columns merely because its native absolute duration was twelve hours.

    ``persist=True`` stores the native trigger-frame anchors plus the exact
    confirmation timestamp and width.  It never touches Entry or any price.
    """
    md = _metadata(candidate)
    base = str(getattr(candidate, "trigger_timeframe", "15m") or "15m").lower()
    view = str(display_tf or base).lower()
    confirmed = _confirmation_timestamp(candidate, md)
    if confirmed is None:
        return None, None
    width = tool_width_bars(candidate, persist=False)
    left = timeframe_bucket(confirmed, view)
    if left is None:
        return None, None
    right = left + _candle_span(view, width)

    if persist:
        base_left = timeframe_bucket(confirmed, base)
        if base_left is not None:
            base_right = base_left + _candle_span(base, width)
            # The exact minute is retained separately for higher-TF bucketing;
            # tool_entry_ts/tool_right_ts are native-frame rectangle boundaries.
            md["tool_confirmation_ts"] = confirmed.isoformat()
            md["tool_entry_ts"] = base_left.isoformat()
            md["tool_right_ts"] = base_right.isoformat()
            md["tool_width_bars"] = float(width)
            md["tool_geometry_schema"] = TOOL_GEOMETRY_SCHEMA
            candidate.metadata = md

    return left, right


def ensure_tool_time_anchors(candidate) -> Tuple[
        Optional[pd.Timestamp], Optional[pd.Timestamp]]:
    """Backfill/persist anchors without changing a legacy tool's width."""
    return tool_time_anchors(candidate, persist=True)


def initialize_new_tool_time_anchors(candidate) -> Tuple[
        Optional[pd.Timestamp], Optional[pd.Timestamp]]:
    """Initialize a newly accepted futures tool at exactly twelve candles.

    Existing explicit widths and complete historical timestamp pairs always
    win.  Only a package that owns neither form of frozen width is initialized
    with the post-cutover twelve-candle law.  Price fields are deliberately never
    read or written here.
    """
    md = _metadata(candidate)
    explicit = 0.0
    try:
        explicit = float(md.get("tool_width_bars") or 0.0)
    except Exception:
        explicit = 0.0
    has_explicit = math.isfinite(explicit) and explicit > 0.0
    left = tool_timestamp(md.get("tool_entry_ts"))
    right = tool_timestamp(md.get("tool_right_ts"))
    has_frozen_pair = left is not None and right is not None and right > left
    if not has_explicit and not has_frozen_pair:
        md["tool_width_bars"] = float(NEW_TOOL_FORWARD_BARS)
        md["tool_width_origin"] = "NEW_POSITION_12_CANDLES"
        candidate.metadata = md
    return tool_time_anchors(candidate, persist=True)
