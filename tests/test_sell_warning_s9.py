"""S9 (post-TP1/TP2 sell warning) + S10 (VSM side calibration) -- owner
law 2026-12-24: after TP1/TP2, real opposing dominance issues a warning
and leaves hold-or-exit to the trader; side thresholds scale with the
executed window size.  Synthetic data only."""
from __future__ import annotations

import pytest

from smart_money import position_money
from smart_money.flow_engine import FlowEngineConfig, FlowEngineWorker
from smart_money.sell_warning import evaluate_sell_warning
from smart_money.vsm_calibration import (
    dominance_threshold,
    side_threshold,
)

CODE = "VIVA-HYMY-V0000007"


# ── S10 calibration ──────────────────────────────────────────────────────

def test_calibration_tiers_monotone_and_clamped():
    windows = [1_000.0, 20_000.0, 100_000.0, 500_000.0, 5_000_000.0]
    doms = [dominance_threshold(w) for w in windows]
    assert doms == sorted(doms, reverse=True)  # bigger window, lower bar
    thr = [side_threshold(w, 0.56) for w in windows]
    assert thr == sorted(thr, reverse=True)
    assert side_threshold(1_000.0, 0.56) == pytest.approx(0.62)
    assert side_threshold(5_000_000.0, 0.56) == pytest.approx(0.54)
    assert side_threshold(1_000.0, 0.90) <= 0.68  # hard clamp
    assert side_threshold(5_000_000.0, 0.10) >= 0.53


# ── S9 pure evaluator ────────────────────────────────────────────────────

def test_warning_requires_tp1_or_tp2():
    assert evaluate_sell_warning("LONG", (), buy_usd=10.0, sell_usd=90.0) is None
    ev = evaluate_sell_warning("LONG", [("TP1", 103.0)],
                               buy_usd=40_000.0, sell_usd=60_000.0)
    assert ev is not None and ev["level"] == "TP1"


def test_warning_tp2_level_takes_precedence():
    ev = evaluate_sell_warning(
        "LONG", [("TP1", 103.0), ("TP2", 106.0)],
        buy_usd=40_000.0, sell_usd=60_000.0)
    assert ev is not None and ev["level"] == "TP2"


def test_warning_honest_none_on_dust_or_balanced_flow():
    # Balanced: opposing share below the calibrated dominance bar.
    assert evaluate_sell_warning("LONG", [("TP1", 1.0)],
                                 buy_usd=48_000.0, sell_usd=52_000.0) is None
    # Dust net: share dominates but opposing net < $1,000 floor.
    assert evaluate_sell_warning("LONG", [("TP1", 1.0)],
                                 buy_usd=10.0, sell_usd=90.0) is None
    # No executed flow at all.
    assert evaluate_sell_warning("LONG", [("TP1", 1.0)],
                                 buy_usd=0.0, sell_usd=0.0) is None


def test_warning_short_mirror():
    ev = evaluate_sell_warning("SHORT", [("TP1", 97.0)],
                               buy_usd=60_000.0, sell_usd=40_000.0)
    assert ev is not None and ev["direction"] == "SHORT"


# ── worker integration (two-stage law) ───────────────────────────────────

def _worker(state0, klines):
    class _Pub:
        def __init__(self):
            self.sent = []

        def send(self, text, *, reply_to_message_id=0, **kw):
            self.sent.append(text)
            return 900 + len(self.sent)

    w = FlowEngineWorker.__new__(FlowEngineWorker)
    w.cfg = FlowEngineConfig()
    w.publisher = _Pub()
    w.separator = None
    w.next_code_fn = lambda: "X"
    w.klines_fn = klines
    w.monitor_klines_fn = lambda *a, **kw: []
    w._sent_at = []
    store = {f"sm_flow:pos_index": [CODE], f"sm_flow:pos:{CODE}": dict(state0)}
    w.kv_get = lambda key, default=None: store.get(key, default)
    w.kv_set = lambda key, value: store.__setitem__(key, value)
    return w, store


def _state(**over):
    st = {
        "code": CODE, "base": "AAA", "symbol": "AAAUSDT",
        "direction": "LONG", "entry": 100.0, "sl": 95.0,
        "tp1": 103.0, "tp2": 106.0, "tp3": 110.0,
        "root_id": 501, "chart_id": 502, "last_msg_id": 501,
        "hits": [], "opened_at_ms": 1, "status": "OPEN",
    }
    st.update(over)
    return st


def _bars(taker_buy: float, volume: float = 100_000.0):
    def klines(symbol, **kw):
        return [{"open_time_ms": 1_800_000_000_000 + i * 300_000,
                 "open": 100.5, "high": 101.0, "low": 99.0, "close": 100.0,
                 "volume_quote": volume, "taker_buy_quote": taker_buy}
                for i in range(4)]
    return klines


def test_post_tp1_warning_once_and_position_stays_open():
    state = _state(hits=[("TP1", 103.2)],
                   sl=position_money.be_gap_sl(100.0, "LONG"))
    w, store = _worker(state, _bars(45_000.0))  # sell share 55% >= 54% bar
    sent = w._check_open_signals({"AAA": 101.0}, now_ms=30_000)
    assert sent == 1
    st = store[f"sm_flow:pos:{CODE}"]
    assert st["status"] == "OPEN"  # warning NEVER closes (S9 law)
    assert float(st.get("sell_warn_tp1_ms") or 0) == 30_000
    assert "هشدار فروش بالاتر از خرید" in w.publisher.sent[-1]
    # Second cycle, same moderate fade: already warned, not severe -> quiet.
    sent2 = w._check_open_signals({"AAA": 101.0}, now_ms=60_000)
    assert sent2 == 0
    assert store[f"sm_flow:pos:{CODE}"]["status"] == "OPEN"


def test_post_tp2_warning_uses_tp2_level():
    state = _state(hits=[("TP1", 103.2), ("TP2", 106.5)], sl=103.0)
    w, store = _worker(state, _bars(45_000.0))
    sent = w._check_open_signals({"AAA": 107.0}, now_ms=30_000)
    assert sent == 1
    st = store[f"sm_flow:pos:{CODE}"]
    assert st["status"] == "OPEN"
    assert float(st.get("sell_warn_tp2_ms") or 0) > 0
    assert "پس از تاچ TP2" in w.publisher.sent[-1]


def test_no_warning_without_real_taker_split():
    state = _state(hits=[("TP1", 103.2)],
                   sl=position_money.be_gap_sl(100.0, "LONG"))
    w, store = _worker(state, _bars(0.0))  # purity unavailable: honest quiet
    sent = w._check_open_signals({"AAA": 101.0}, now_ms=30_000)
    assert sent == 0
    st = store[f"sm_flow:pos:{CODE}"]
    assert st["status"] == "OPEN"
    assert not st.get("sell_warn_tp1_ms")


def test_pre_tp1_moderate_fade_no_longer_exits():
    # Owner 2026-12-26 STRICT exit law: a moderate fade (buy share 45%)
    # NEVER closes -- the old "<50% auto-exit" is abolished.  Only a
    # confirmed structure change at an important zone extreme with
    # ~70% opposing flow + adequate depth exits (next test).
    state = _state(hits=[], sl=95.0)
    w, store = _worker(state, _bars(45_000.0))
    sent = w._check_open_signals({"AAA": 101.0}, now_ms=30_000)
    assert sent == 0
    assert store[f"sm_flow:pos:{CODE}"]["status"] == "OPEN"


def test_strict_emergency_at_zone_with_opposing70_and_depth(monkeypatch):
    import data.venue_fallback as vf
    import smart_money.completed_volume as cv
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: None)
    monkeypatch.setattr(vf, "fallback_depth_book", lambda *a, **k: {
        "bids": [(100.5, 100.0), (100.0, 100.0)],
        "asks": [(101.5, 100.0), (102.0, 100.0)]})
    # Price 101 sits within 1% of the supply edge (101.5); tape is 85%
    # sell-sided (buy 15k / 100k) -- all three strict legs hold.
    state = _state(hits=[], sl=95.0, zone_top=101.5, zone_bottom=90.0)
    w, store = _worker(state, _bars(15_000.0))
    sent = w._check_open_signals({"AAA": 101.0}, now_ms=30_000)
    assert sent == 1
    assert store[f"sm_flow:pos:{CODE}"]["status"] == "CLOSED_EMERGENCY"


def test_strict_emergency_blocked_without_zone_extreme(monkeypatch):
    import data.venue_fallback as vf
    import smart_money.completed_volume as cv
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: None)
    monkeypatch.setattr(vf, "fallback_depth_book", lambda *a, **k: {
        "bids": [(100.5, 100.0), (100.0, 100.0)],
        "asks": [(101.5, 100.0), (102.0, 100.0)]})
    # Same 85% sell tape but price far below supply: NO exit.
    state = _state(hits=[], sl=95.0, zone_top=120.0, zone_bottom=90.0)
    w, store = _worker(state, _bars(15_000.0))
    sent = w._check_open_signals({"AAA": 101.0}, now_ms=30_000)
    assert sent == 0
    assert store[f"sm_flow:pos:{CODE}"]["status"] == "OPEN"


def test_short_post_tp1_buy_dominance_warns():
    state = _state(direction="SHORT", sl=position_money.be_gap_sl(100.0, "SHORT"),
                   tp1=97.0, tp2=94.0, tp3=91.0, hits=[("TP1", 96.8)])
    w, store = _worker(state, _bars(60_000.0))  # buy share 60%
    sent = w._check_open_signals({"AAA": 99.0}, now_ms=30_000)
    assert sent == 1
    st = store[f"sm_flow:pos:{CODE}"]
    assert st["status"] == "OPEN"
    assert "هشدار خرید بالاتر از فروش" in w.publisher.sent[-1]
