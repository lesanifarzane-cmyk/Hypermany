"""Confirmation must never consume detector/pre-alert candles."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd


def _frame(start="2026-10-19T00:00:00Z", periods=6, freq="5min"):
    ts = pd.date_range(start, periods=periods, freq=freq)
    return pd.DataFrame({
        "timestamp": ts,
        "open": range(periods), "high": range(1, periods + 1),
        "low": range(periods), "close": range(1, periods + 1),
        "volume": [100] * periods,
    })


def _subject(created="2026-10-19T00:08:00+00:00", source_close=None):
    md = {}
    if source_close:
        md["source_candle_close_utc"] = source_close
    return SimpleNamespace(created_at=created, metadata=md)


def test_candle_already_open_at_alert_is_never_confirmation_evidence():
    from analysis.temporal_boundary import closed_after_detection

    # The 00:05 candle was already open at the 00:08 alert and therefore mixes
    # pre-alert information. Only candles opening strictly later are eligible.
    selected = closed_after_detection(_subject(), _frame(periods=4))
    assert list(selected["timestamp"].dt.strftime("%H:%M")) == ["00:10", "00:15"]


def test_detector_candle_close_is_excluded_and_never_backfilled():
    from analysis.temporal_boundary import closed_after_detection

    subject = _subject(created="2026-10-19T00:01:00+00:00",
                       source_close="2026-10-19T00:10:00+00:00")
    selected = closed_after_detection(subject, _frame(periods=5))
    # The candle stamped exactly 00:10 is detector-owned and excluded.
    assert list(selected["timestamp"].dt.strftime("%H:%M")) == ["00:15", "00:20"]


def test_created_at_is_conservative_when_later_than_detector_clock():
    from analysis.temporal_boundary import closed_after_detection, post_detection_boundary

    subject = _subject(created="2026-10-19T00:18:00+00:00",
                       source_close="2026-10-19T00:10:00+00:00")
    assert post_detection_boundary(subject) == pd.Timestamp("2026-10-19 00:18:00")
    selected = closed_after_detection(subject, _frame(periods=6))
    assert list(selected["timestamp"].dt.strftime("%H:%M")) == ["00:20", "00:25"]


def test_main_confirmation_helper_and_tohom_policy_share_boundary(monkeypatch):
    from analysis.quality_engine import _bars_since_candidate
    from analysis.temporal_boundary import closed_after_detection

    subject = _subject(created="2026-10-19T00:08:00+00:00")
    frame = _frame(periods=5)
    assert _bars_since_candidate(subject, frame).index.tolist() == \
        closed_after_detection(subject, frame).index.tolist()


def test_missing_boundary_fails_closed_instead_of_using_history():
    from analysis.temporal_boundary import closed_after_detection

    subject = SimpleNamespace(created_at="", metadata={})
    assert closed_after_detection(subject, _frame()).empty
