"""Loser profiler (owner 2026-12-27 quality round): FIFO OPEN/CLOSE
pairing by code and the volume/direction/reason breakdowns that tune
the quality rules.  Pure-logic tests on synthetic rows."""
from __future__ import annotations

import importlib.util
import os


def _profiler():
    path = os.path.join(os.path.dirname(__file__), "..", "ops",
                        "analysis", "loser_profile.py")
    spec = importlib.util.spec_from_file_location("loser_profile", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rows():
    def pair(code, sym, direction, vol, share, pnl, reason, lane="scorer",
             t0=1_700_000_000_000):
        return [
            {"ts_ms": t0, "lane": lane, "symbol": sym,
             "direction": direction, "event": "OPEN", "code": code,
             "entry": 100.0, "extra": {"vol_24h_usd": vol,
                                      "buy_share_15m": share}},
            {"ts_ms": t0 + 60_000, "lane": lane, "symbol": sym,
             "direction": direction, "event": "CLOSE", "code": code,
             "entry": 100.0, "exit_price": 101.0, "reason": reason,
             "pnl_pct": 1.0 if pnl > 0 else -1.0,
             "extra": {"pnl_usd": pnl}},
        ]
    rows = []
    rows += pair("C1", "BTCUSDT", "LONG", 5_000_000.0, 0.8, 25.0, "CLOSED_TP3")
    rows += pair("C2", "DOGEUSDT", "LONG", 800_000.0, 0.62, -10.0,
                 "CLOSED_SL", t0=1_700_000_100_000)
    rows += pair("C3", "DOGEUSDT", "SHORT", 800_000.0, 0.3, -12.0,
                 "CLOSED_SL", t0=1_700_000_200_000)
    rows += pair("C4", "PEPEUSDT", "LONG", None, None, -8.0,
                 "CLOSED_TIME_STOP", t0=1_700_000_300_000)
    # None vol/share -> drop from extra (pre-instrumentation row)
    rows[6]["extra"] = {}
    rows[7]["extra"] = {"pnl_usd": -8.0}
    return rows


def test_pairing_and_buckets():
    mod = _profiler()
    pairs = mod.pair_trades(_rows())
    assert len(pairs) == 4
    rep = mod.summarize(pairs)
    assert rep["overall"]["n"] == 4
    assert rep["overall"]["winrate"] == 25.0
    assert rep["overall"]["net_usd"] == -5.0  # 25 -10 -12 -8
    low = rep["by_vol24h"]["750K-1M"]
    assert low["n"] == 2 and low["winrate"] == 0.0 and low["net_usd"] == -22.0
    assert rep["by_vol24h"]["3-7M"]["winrate"] == 100.0
    assert rep["by_vol24h"]["no-data"]["n"] == 1
    assert rep["by_direction"]["LONG"]["n"] == 3
    assert rep["by_direction"]["SHORT"]["n"] == 1
    assert rep["by_reason"]["SL"]["n"] == 2
    assert rep["top_loser_symbols"][0] == ("DOGEUSDT", 2)
    # SHORT C3: aligned share = 1 - 0.3 = 0.7 -> ">65%" bucket
    assert "55-65%" in rep["by_buy_share_15m_aligned"] or \
        ">65%" in rep["by_buy_share_15m_aligned"]
