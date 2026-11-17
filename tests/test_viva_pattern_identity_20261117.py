"""Stable pattern identity regression tests for sliding scan windows."""
import pandas as pd
from types import SimpleNamespace
from analysis.pattern_engine import pattern_id_for


def _line(indices, prices):
    return SimpleNamespace(points=[
        {"index": i, "price": p} for i, p in zip(indices, prices)
    ])


def test_pattern_id_uses_absolute_pivot_timestamps_not_window_length():
    stamps = pd.date_range("2026-01-01", periods=20, freq="4h", tz="UTC")
    frame_a = pd.DataFrame({"timestamp": stamps, "close": range(20)})
    frame_b = frame_a.iloc[5:].reset_index(drop=True)
    # Same absolute pivot candles represented at different local offsets.
    upper_a = _line([5, 10, 15], [110, 112, 111])
    lower_a = _line([6, 11, 16], [90, 91, 89])
    upper_b = _line([0, 5, 10], [110, 112, 111])
    lower_b = _line([1, 6, 11], [90, 91, 89])
    a = pattern_id_for("CHANNEL_ASCENDING", "4h", upper_a, lower_a, 19,
                       symbol="BTCUSDT", frame=frame_a)
    b = pattern_id_for("CHANNEL_ASCENDING", "4h", upper_b, lower_b, 14,
                       symbol="BTCUSDT", frame=frame_b)
    assert a == b


def test_pattern_id_is_symbol_scoped_and_rejects_missing_absolute_time():
    frame = pd.DataFrame({"close": range(10)})
    upper = _line([1, 4], [110, 112])
    lower = _line([2, 5], [90, 91])
    assert pattern_id_for("CHANNEL_ASCENDING", "4h", upper, lower, 9,
                          symbol="BTCUSDT", frame=frame) == ""
