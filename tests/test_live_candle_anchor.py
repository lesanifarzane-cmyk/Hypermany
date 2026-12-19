"""LIVE-CANDLE-TOOL-ANCHOR-1H: the rendered chart must append the forming
candle so tools anchor to the bar visible at send time (2026-12-19 design)."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from smart_money.albrox import _append_live_candle  # noqa: E402


def _frame(n=10):
    rows = []
    ts0 = 1_700_000_000_000
    for i in range(n):
        rows.append({
            "timestamp": ts0 + i * 3_600_000,
            "open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i,
            "close": 100.5 + i, "volume": 1_234.0, "turnover": 123_456.0,
        })
    return pd.DataFrame(rows)


def test_live_candle_appended_with_live_bracket():
    frame = _frame()
    last_close = float(frame["close"].iloc[-1])
    out = _append_live_candle(frame, live_price=last_close * 1.02, timeframe="1h")
    assert len(out) == len(frame) + 1
    row = out.iloc[-1]
    assert float(row["open"]) == last_close
    assert float(row["high"]) == max(last_close, last_close * 1.02)
    assert float(row["low"]) == min(last_close, last_close * 1.02)
    assert float(row["close"]) == last_close * 1.02
    assert float(row["volume"]) == 0.0
    # forming-bar timestamp = last closed bar + timeframe step
    assert int(row["timestamp"]) == int(frame["timestamp"].iloc[-1]) + 3_600_000
    # original tape untouched (geometry stays on closed candles)
    assert len(frame) == 10


def test_live_candle_skips_missing_or_implausible_price():
    frame = _frame()
    assert _append_live_candle(frame, 0.0, "1h") is frame
    # +80% jump from the last close is implausible for one bar -> closed tape
    assert len(_append_live_candle(frame, float(frame["close"].iloc[-1]) * 1.8,
                                   "1h")) == len(frame)
    # 4h step respects the timeframe mapping
    out = _append_live_candle(frame, float(frame["close"].iloc[-1]), "4h")
    assert int(out["timestamp"].iloc[-1]) == int(frame["timestamp"].iloc[-1]) + 14_400_000
