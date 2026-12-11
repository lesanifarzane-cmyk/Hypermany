"""Fail-closed freshness law for a setup's *first* public alert.

Detection-time freshness is necessary but not sufficient: a candidate can wait
in a cycle budget/retry queue while newer candles close.  This module freezes
the detector frame clock once, then recomputes its age immediately before the
first Telegram publication.  Geometry is never refit here.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Dict, Optional, Tuple

import pandas as pd


def _utc(value: Any) -> Optional[pd.Timestamp]:
    try:
        ts = pd.Timestamp(value)
        if pd.isna(ts):
            return None
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        else:
            ts = ts.tz_convert("UTC")
        return ts
    except Exception:
        return None


def _minutes(tf: Any) -> float:
    try:
        from analysis.confirm_r62 import tf_minutes
        return max(1.0, float(tf_minutes(str(tf or "15m").lower(), 15.0)))
    except Exception:
        table = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30,
                 "1h": 60, "2h": 120, "4h": 240, "8h": 480,
                 "12h": 720, "1d": 1440, "3d": 4320, "1w": 10080}
        return float(table.get(str(tf or "15m").lower(), 15))


def stamp_immutable_publication_frame(candidate, frame=None) -> Dict:
    """Freeze the source-frame open/close clock once and return metadata.

    A detector may pre-stamp ``initial_freshness_tf`` and the source clock when
    its geometry timeframe differs from the chart/trigger timeframe.  Existing
    stamps always win; a later retry frame must never move the origin forward.
    """
    md = getattr(candidate, "metadata", None)
    if not isinstance(md, dict):
        md = {}
        try:
            candidate.metadata = md
        except Exception:
            pass
    tf = str(md.get("initial_freshness_tf")
             or getattr(candidate, "trigger_timeframe", "15m") or "15m").lower()
    md.setdefault("initial_freshness_tf", tf)
    close = _utc(md.get("source_candle_close_utc"))
    if close is None and frame is not None and len(frame):
        try:
            opened = _utc(frame["timestamp"].iloc[-1])
            if opened is not None:
                close = opened + pd.Timedelta(minutes=_minutes(tf))
                md["source_candle_open_utc"] = opened.isoformat()
                md["source_candle_close_utc"] = close.isoformat()
                md["immutable_publication_frame_rows"] = int(len(frame))
        except Exception:
            close = None
    if close is None:
        # Backward-compatible evidence for a persisted pre-contract candidate.
        # Detection time is less exact than a frame clock, but unlike "now" it
        # cannot make an old retry look fresh.
        created = _utc(getattr(candidate, "created_at", None))
        if created is not None:
            close = created
            md["source_candle_close_utc"] = close.isoformat()
            md["source_clock_fallback"] = "CANDIDATE_CREATED_AT"
    md["publication_freshness_contract"] = "IMMUTABLE_FRAME_V1"
    return md


def _break_age(md: Dict) -> Optional[int]:
    for key in ("initial_break_age_bars", "bars_since_break",
                "spot_bars_since_break"):
        value = md.get(key)
        if value is None or value == "":
            continue
        try:
            age = int(value)
            return max(0, age)
        except (TypeError, ValueError):
            continue
    return None


def _techclassic_watch_max_late_minutes(candidate, tf: str) -> Optional[float]:
    """One lower-timeframe candle is the maximum age of a new public TC WATCH.

    A 4h frame used to remain numerically ``age=0`` for 239 minutes.  That let
    VIVA-TECE-T709455 publish 159 minutes after its source close, when price had
    already moved far beyond the frozen zone.  TECHCLASSIC confirmations are
    deliberately watched one step lower (1h→15m, 4h→1h), so that same step is
    the honest wall-clock freshness budget for its *first* public alert.
    Private 15m GOLDEN research is excluded: it creates no WATCH publication.
    """
    try:
        from analysis.setup_timeframes import techclassic_private_15m_hold
        if techclassic_private_15m_hold(candidate):
            return None
    except Exception:
        pass
    setup = str(getattr(candidate, "setup_code", "") or "").strip().upper()
    if setup != "TECHCLASSIC" or str(tf or "").lower() not in {"1h", "4h"}:
        return None
    try:
        from analysis.confirm_r62 import confirm_tf_for_trigger
        lower = str(confirm_tf_for_trigger(tf) or "").lower()
    except Exception:
        lower = {"1h": "15m", "4h": "1h"}.get(str(tf or "").lower(), "")
    return _minutes(lower) if lower else None


def initial_publication_freshness(candidate, frame=None, *, now=None) -> Tuple[bool, Dict]:
    """Return ``(allowed, evidence)`` for the first public alert.

    Legal initial window:
      * immutable detector frame is current or only one closed bar old;
      * a closed-break event's detector age plus elapsed bars is at most one;
      * an explicitly stale/invalidated terminal state is never publishable.

    ``now`` exists for deterministic tests and accepts any pandas/datetime
    timestamp.  Unknown source time fails closed.
    """
    md = stamp_immutable_publication_frame(candidate, frame)
    tf = str(md.get("initial_freshness_tf")
             or getattr(candidate, "trigger_timeframe", "15m") or "15m").lower()
    tf_min = _minutes(tf)
    source_close = _utc(md.get("source_candle_close_utc"))
    now_ts = _utc(now if now is not None else datetime.now(timezone.utc))
    checked = now_ts or pd.Timestamp.now(tz="UTC")

    evidence: Dict[str, Any] = {
        "contract": "IMMUTABLE_FRAME_V1",
        "tf": tf,
        "tf_minutes": tf_min,
        "source_close_utc": source_close.isoformat() if source_close is not None else "",
        "checked_at_utc": checked.isoformat(),
    }
    if source_close is None or now_ts is None:
        evidence.update({"allowed": False, "reason": "SOURCE_FRAME_CLOCK_UNKNOWN"})
        md["publication_freshness"] = evidence
        return False, evidence

    late_minutes = max(0.0, float((now_ts - source_close).total_seconds()) / 60.0)
    # A bar counts only after its full close.  Tiny floating-point noise at the
    # boundary must not turn 1.999999 bars into a second completed bar.
    elapsed = int(math.floor((late_minutes + 1e-9) / tf_min))
    detector_age = _break_age(md)
    total_break_age = (detector_age + elapsed) if detector_age is not None else None

    raw_states = [md.get("initial_timing_state"), md.get("select_state"),
                  md.get("break_state"), md.get("law_state"),
                  md.get("lifecycle_state")]
    state_text = "|".join(str(v or "").upper() for v in raw_states)
    terminal_bad = any(token in state_text for token in
                       ("STALE", "INVALIDATED", "EXHAUSTED", "PAST_MARKET"))
    tc_max_late = _techclassic_watch_max_late_minutes(candidate, tf)
    tc_too_late = bool(
        tc_max_late is not None
        and late_minutes > float(tc_max_late) + 1e-9
    )
    allowed = (not terminal_bad and not tc_too_late and elapsed <= 1
               and (total_break_age is None or total_break_age <= 1))
    if terminal_bad:
        reason = "TERMINAL_STATE"
    elif tc_too_late:
        reason = "TECHCLASSIC_WATCH_WALLCLOCK_EXPIRED"
    elif elapsed > 1:
        reason = "IMMUTABLE_FRAME_TOO_OLD"
    elif total_break_age is not None and total_break_age > 1:
        reason = "BREAK_WINDOW_EXPIRED"
    else:
        reason = "CURRENT_INITIAL_WINDOW"

    evidence.update({
        "allowed": bool(allowed),
        "reason": reason,
        "late_minutes": round(late_minutes, 3),
        "immutable_frame_age_bars": elapsed,
        "detector_break_age_bars": detector_age,
        "total_break_age_bars": total_break_age,
        "max_initial_late_minutes": tc_max_late,
        "setup_freshness_policy": (
            "TECHCLASSIC_ONE_LOWER_TF_WALLCLOCK_V1" if tc_max_late is not None
            else "IMMUTABLE_FRAME_V1"),
    })
    md["publication_freshness"] = evidence
    if not allowed:
        md["publication_suppressed"] = reason
    return bool(allowed), evidence
