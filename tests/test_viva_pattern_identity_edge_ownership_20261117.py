"""Perp pattern identity retains edge ownership and absolute timestamps."""
import pandas as pd
from types import SimpleNamespace
from analysis.pattern_engine import pattern_id_for


def _line(indices, prices):
    return SimpleNamespace(points=[
        {"index": i, "price": p} for i, p in zip(indices, prices)
    ])


def test_edge_ownership_is_part_of_pattern_identity():
    stamps = pd.date_range("2026-01-01", periods=20, freq="4h", tz="UTC")
    frame = pd.DataFrame({"timestamp": stamps})
    upper = _line([2, 8, 14], [110, 112, 111])
    lower = _line([3, 9, 15], [90, 91, 89])
    a = pattern_id_for("CHANNEL_ASCENDING", "4h", upper, lower, 19,
                       symbol="BTCUSDT", frame=frame)
    b = pattern_id_for("CHANNEL_ASCENDING", "4h", lower, upper, 19,
                       symbol="BTCUSDT", frame=frame)
    assert a != b
