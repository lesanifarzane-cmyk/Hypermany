"""Cost guards added for the owner's 2026-12-02 review («مصرف دلاری ریلوی»)."""
from __future__ import annotations

import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).parents[1]
MAIN = (ROOT / "main.py").read_text(encoding="utf-8")


def _bars(n: int = 30, freq: str = "5min") -> pd.DataFrame:
    return pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=n, freq=freq),
        "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0, "volume": 10.0,
    })


def test_the_pass_boundary_context_is_declared_and_cleared():
    from data import fetcher

    fetcher.set_tape_pass(("4h", "1D", "4h"))
    assert fetcher._TAPE_PASS_IVS == ("4h", "1d")
    fetcher.set_tape_pass(())
    fetcher.set_tape_pass(())
    assert fetcher._TAPE_PASS_IVS == ()


def test_the_boundary_wait_only_fires_inside_its_window(monkeypatch):
    from data import fetcher

    slept = []
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: slept.append(round(s, 1)))

    def fake_time(fixed):
        return lambda: fixed

    # 1h bar, 180 s left: inside 100..240 → one short wait
    fetcher.set_tape_pass(("1h",))
    monkeypatch.setattr(fetcher.time, "time", fake_time(3600 - 180))
    fetcher.wait_for_pass_boundary()
    assert slept == [181.0]

    # 30 s left: too late to be worth stalling the pass
    slept.clear()
    fetcher.set_tape_pass(("1h",))
    monkeypatch.setattr(fetcher.time, "time", fake_time(3600 - 30))
    fetcher.wait_for_pass_boundary()
    assert slept == []

    # 900 s left on a 4h bar: far from the boundary, no wait
    fetcher.set_tape_pass(("4h",))
    monkeypatch.setattr(fetcher.time, "time", fake_time(14400 - 900))
    fetcher.wait_for_pass_boundary()
    assert slept == []


def test_an_unchanged_symbol_is_skipped_within_its_fastest_bar(monkeypatch):
    import main as scanner

    scanner._LAST_CLOSED_STAMPS.clear()
    scanner._LAST_FULL_SCAN_AT.clear()
    clock = {"now": 1000.0}
    monkeypatch.setattr(scanner.time, "monotonic", lambda: clock["now"])
    bundle = {"15m": _bars(), "5m": _bars()}

    assert scanner._symbol_may_skip("AAAUSDT", bundle, set()) is False   # first sight
    scanner._LAST_FULL_SCAN_AT["AAAUSDT"] = clock["now"]                  # pass analysed it
    clock["now"] += 120                                                  # same candles
    assert scanner._symbol_may_skip("AAAUSDT", bundle, set()) is True     # duplicate work
    clock["now"] += 600                                                  # past one 5m bar
    assert scanner._symbol_may_skip("AAAUSDT", bundle, set()) is False    # new bar → analyse
    scanner._LAST_FULL_SCAN_AT["AAAUSDT"] = clock["now"]
    assert scanner._symbol_may_skip("AAAUSDT", bundle, set()) is True
    # an open chain is never skipped
    assert scanner._symbol_may_skip("AAAUSDT", bundle, {"AAAUSDT"}) is False
    scanner._LAST_CLOSED_STAMPS.clear()
    scanner._LAST_FULL_SCAN_AT.clear()


def test_both_deep_lanes_report_their_own_cost_delta():
    # The five-minute scheduler line reported the loop, not the pass, so the
    # operator saw calls=0 while a pass bought thousands of candles.
    assert "📉 SPOT COST · kline calls=" in MAIN
    assert "tape-cost pass venue_req=" in MAIN
    assert "idle_skip=" in MAIN
    assert "from data.fetcher import cost_delta as _spot_cost_delta" in MAIN
    assert "set_tape_pass" in MAIN
