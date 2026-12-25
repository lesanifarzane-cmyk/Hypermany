"""Owner 2026-12-25 card-data audit regressions.

Live cards printed impossible numbers (BTC: 2,404,408 tokens next to
$11.9M at a $49k price) and the futures flow engine fired ~all SHORT
because the executed buy share diluted real taker-buy bars with impure
Ourbit bars (missing purity read as 100% sell).  These tests pin the
fixes: unit-safe token counts, pure-subset executed share/CVD, honest
None for unknown side, real LONG/SHORT firing from pure tapes, real
closed-candle verification, and Binance/Bitget executed-trade sourcing.
"""
from __future__ import annotations

import pytest

from smart_money.flow_engine import (
    FlowEngineConfig,
    FlowEngineWorker,
    _cvd_usd,
    _executed_share,
    score_flow_candidate,
)
from smart_money.volume_ignite import IgnitionEngine


# ── unit-safe token counts (the BTC card) ───────────────────────────────

def test_unit_safe_tokens_fixes_lot_scaled_btc():
    # Owner's live BTC card: 2,404,408 'tokens' but only $11.9M at $49.5k.
    out = IgnitionEngine._unit_safe_tokens(2_404_408, 11_896_357, 49_455.9)
    assert out == pytest.approx(11_896_357 / 49_455.9)
    assert out * 49_455.9 == pytest.approx(11_896_357)


def test_unit_safe_tokens_keeps_consistent_sui():
    # Owner's SUI card was internally consistent -- must stay untouched.
    out = IgnitionEngine._unit_safe_tokens(202_601, 118_558, 0.5837)
    assert out == 202_601


def test_unit_safe_split_rescales_and_preserves_ratio():
    buy, sell = IgnitionEngine._unit_safe_split(2_000_000, 1_000_000, 300.0, 1.0)
    assert buy == pytest.approx(200.0)
    assert sell == pytest.approx(100.0)


def test_unit_safe_split_keeps_plausible_subset():
    buy, sell = IgnitionEngine._unit_safe_split(40.0, 30.0, 100.0, 1.0)
    assert (buy, sell) == (40.0, 30.0)


# ── pure-subset executed share / CVD (the all-SHORT bias) ───────────────

def _bar(vol, tb):
    return {"volume_quote": float(vol), "taker_buy_quote": float(tb)}


def test_executed_share_ignores_impure_bars():
    bars = [_bar(1000, 700), _bar(5000, 0), _bar(5000, 0)]
    share, buy, sell = _executed_share(bars, 3)
    assert share == pytest.approx(0.70)
    assert buy == pytest.approx(700.0)
    assert sell == pytest.approx(300.0)


def test_executed_share_all_impure_is_neutral_not_sell():
    share, buy, sell = _executed_share([_bar(5000, 0)] * 3, 3)
    assert share == 0.5
    assert buy == 0.0 and sell == 0.0


def test_cvd_ignores_impure_bars():
    bars = [_bar(1000, 700), _bar(9000, 0)]
    assert _cvd_usd(bars, 2) == pytest.approx(400.0)


# ── score_flow_candidate: LONG fires on buy-heavy pure tape ─────────────

def _tape(buy_frac: float, *, pure: bool = True, n: int = 30):
    bars = []
    px = 100.0
    for i in range(n):
        vol = 2_000_000.0
        o = px
        c = px * (1.001 if buy_frac >= 0.5 else 0.999)
        bars.append({
            "open": o, "high": max(o, c) * 1.001, "low": min(o, c) * 0.999,
            "close": c,
            "volume_quote": vol,
            "taker_buy_quote": vol * buy_frac if pure else 0.0,
        })
        px = c
    return bars


def _score(bars, monkeypatch):
    # The final completed-volume law gate reads real venue klines; pin it
    # hot so the test exercises the SIDE gates (this file's subject).
    monkeypatch.setattr(
        "smart_money.completed_volume.completed_volume_ratios",
        lambda sym, futures=True, **kw: {"ratio_5m": 2.0, "ratio_1m": 0.0})
    return score_flow_candidate(
        "TEST", bars, {}, cfg=FlowEngineConfig(), now_ms=1_800_000_000_000,
        ticker_row={"price": bars[-1]["close"], "rate_24h": 0.0,
                    "quote_volume": 50_000_000.0, "funding_rate": 0.0,
                    "open_interest_usd": 10_000_000.0})


def test_score_fires_long_on_buy_heavy_pure_tape(monkeypatch):
    sig = _score(_tape(0.72), monkeypatch)
    assert sig is not None
    assert sig["direction"] == "LONG"


def test_score_fires_short_on_sell_heavy_pure_tape(monkeypatch):
    sig = _score(_tape(0.28), monkeypatch)
    assert sig is not None
    assert sig["direction"] == "SHORT"


def test_score_never_fires_short_on_impure_tape(monkeypatch):
    # Owner's core complaint: missing purity must NOT mint a SHORT.
    assert _score(_tape(0.72, pure=False), monkeypatch) is None


# ── _flow_fade_snapshot: honest None / pure-subset ──────────────────────

def _worker_with_bars(monkeypatch, bars, supplement=None):
    w = FlowEngineWorker.__new__(FlowEngineWorker)
    w.klines_fn = lambda sym: list(bars)
    if supplement is not None:
        monkeypatch.setattr(
            "smart_money.flow_engine._supplement_bars_with_purity", supplement)
    return w


def test_fade_snapshot_none_when_no_purity_anywhere(monkeypatch):
    bars = [_bar(1000, 0)] * 6
    w = _worker_with_bars(monkeypatch, bars, supplement=lambda s, b: None)
    assert w._flow_fade_snapshot({"symbol": "TESTUSDT"}) is None


def test_fade_snapshot_pure_subset_after_supplement(monkeypatch):
    bars = [_bar(1000, 0)] * 6

    def _supp(sym, blist):
        for b in blist:
            b["taker_buy_quote"] = 700.0

    w = _worker_with_bars(monkeypatch, bars, supplement=_supp)
    snap = w._flow_fade_snapshot({"symbol": "TESTUSDT"})
    assert snap is not None
    assert snap["buy_share"] == pytest.approx(0.70)


# ── real closed-candle verification (ignite cards) ──────────────────────

def _lot_bars(last_lots: float, *, n: int = 30, px: float = 50_000.0):
    """5m rows whose volume is in 1e-4-coin lots; turnover is true USD."""
    rows = []
    base_ms = 1_800_000_000_000
    for i in range(n):
        lots = last_lots if i == n - 1 else 100_000.0  # 10 coins quiet
        rows.append({
            "open_time_ms": base_ms + i * 300_000,
            "close_time_ms": base_ms + (i + 1) * 300_000 - 1,
            "open": px, "high": px, "low": px, "close": px,
            "volume_base": lots,
            "volume_quote": lots * 1e-4 * px,
        })
    return rows, base_ms + n * 300_000


def _engine_with_rows(rows):
    return IgnitionEngine(
        ticker_fns={}, klines_fn=lambda s, iv, lim: list(rows))


def test_real_closed_5m_converts_lots_to_coins():
    rows, now_ms = _lot_bars(240_000.0)  # 24 coins hot vs 10 quiet
    eng = _engine_with_rows(rows)
    real = eng._real_closed_5m("BTCUSDT", now_ms)
    assert real is not None
    assert real["vol_base"] == pytest.approx(24.0)
    assert real["vol_usd"] == pytest.approx(24.0 * 50_000.0)
    assert real["ratio"] == pytest.approx(2.4, abs=0.35)


def test_verify_suppresses_when_real_candle_cold():
    rows, now_ms = _lot_bars(80_000.0)  # 8 coins vs 10 quiet -> cold
    eng = _engine_with_rows(rows)
    payload = {"vol_base": 999_999.0, "vol_usd": 1.0, "ratio": 9.9,
               "price": 50_000.0}
    assert eng._verify_real_candle("BTCUSDT", payload, now_ms,
                                   need_ratio=1.5) is None


def test_verify_rewrites_payload_with_real_numbers():
    rows, now_ms = _lot_bars(240_000.0)
    eng = _engine_with_rows(rows)
    payload = {"vol_base": 240_000.0, "vol_usd": 1_200_000.0,
               "ratio": 99.0, "price": 50_000.0}
    out = eng._verify_real_candle("BTCUSDT", payload, now_ms, need_ratio=1.5)
    assert out is not None
    assert out["vol_base"] == pytest.approx(24.0)
    assert out["ratio"] == pytest.approx(2.4, abs=0.35)


# ── executed trades from Binance/Bitget (venue_fallback) ────────────────

class _Resp:
    def __init__(self, payload: bytes):
        self._p = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._p


def test_fetch_recent_trades_maps_binance_aggtrades():
    import json as _json
    from data.venue_fallback import fetch_recent_trades

    payload = _json.dumps([
        {"p": "50000", "q": "0.5", "T": 111, "m": False},
        {"p": "50001", "q": "0.25", "T": 112, "m": True},
    ]).encode()

    def opener(req, timeout=None):
        return _Resp(payload)

    rows = fetch_recent_trades("BTCUSDT", futures=True, opener=opener)
    assert len(rows) == 2
    assert rows[0]["is_buy"] is True   # m=False -> taker bought
    assert rows[1]["is_buy"] is False
    assert rows[0]["quote_usd"] == pytest.approx(25_000.0)


def test_fetch_recent_trades_honest_empty_on_failure():
    from data.venue_fallback import fetch_recent_trades

    def opener(req, timeout=None):
        raise OSError("down")

    assert fetch_recent_trades("ZZZZUSDT", futures=True, opener=opener) == []


# ── spot kline q/v orientation self-check ───────────────────────────────

class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _spot_bars(q, v, c=100.0):
    from data.ourbit_spot import get_ourbit_spot_klines

    payload = {"data": {"t": [1_800_000_000], "o": [c], "h": [c],
                        "l": [c], "c": [c], "q": [q], "v": [v]}}

    def getter(url, params=None, timeout=None):
        return _FakeResp(payload)

    return get_ourbit_spot_klines("TESTUSDT", interval="Min5", limit=5,
                                  now_ms=1_800_000_000_000, getter=getter)


def test_spot_kline_orientation_swaps_when_impossible():
    # Feed says q=100_000 (quote USD), v=1_000 (base qty) at px=100:
    # current labels impossible (100_000*100 != 1_000) -> swap.
    bars = _spot_bars(q=100_000.0, v=1_000.0)
    assert bars[0]["volume_base"] == pytest.approx(1_000.0)
    assert bars[0]["volume_quote"] == pytest.approx(100_000.0)


def test_spot_kline_orientation_keeps_consistent_labels():
    bars = _spot_bars(q=1_000.0, v=100_000.0)
    assert bars[0]["volume_base"] == pytest.approx(1_000.0)
    assert bars[0]["volume_quote"] == pytest.approx(100_000.0)
