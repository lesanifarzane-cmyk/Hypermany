"""Canonical post-detection information boundaries for confirmation engines."""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd


_BOUNDARY_KEYS = (
    "source_candle_close_utc",
    "detection_candle_close_utc",
    "alert_candle_close_utc",
    "source_candle_ts",
)


def _utc_naive(value: Any) -> Optional[pd.Timestamp]:
    try:
        stamp = pd.Timestamp(value)
        if pd.isna(stamp):
            return None
        if stamp.tzinfo is not None:
            stamp = stamp.tz_convert("UTC").tz_localize(None)
        return stamp
    except Exception:
        return None


def post_detection_boundary(candidate: Any) -> Optional[pd.Timestamp]:
    """Return the immutable detector information boundary.

    Prefer the detector candle's close when present.  The candidate creation
    timestamp is a conservative fallback for older rows.  Picking the later
    valid stamp prevents queue/restart clock skew from admitting pre-alert data.
    """
    md = getattr(candidate, "metadata", None)
    md = md if isinstance(md, dict) else {}
    detector = None
    for key in _BOUNDARY_KEYS:
        detector = _utc_naive(md.get(key))
        if detector is not None:
            break
    created = _utc_naive(getattr(candidate, "created_at", None))
    if detector is not None and created is not None:
        return max(detector, created)
    return detector or created


def closed_after_detection(candidate: Any, frame: pd.DataFrame,
                           *, timestamp_col: str = "timestamp",
                           include_boundary: bool = False) -> pd.DataFrame:
    """Select only candles that *start* after the alert information boundary.

    Frame timestamps in this codebase denote candle opens.  The candle already
    open when detection happened contains pre-alert information and is never a
    confirmation candle, even if it closes later.  Equality is excluded by
    default because the detector/source candle belongs to the alert itself.
    """
    if frame is None or frame.empty:
        return frame
    boundary = post_detection_boundary(candidate)
    if boundary is None:
        return frame.iloc[0:0].copy()
    opens = pd.to_datetime(
        frame[timestamp_col], errors="coerce", utc=True).dt.tz_localize(None)
    mask = opens >= boundary if include_boundary else opens > boundary
    return frame.loc[mask.fillna(False)].copy()
