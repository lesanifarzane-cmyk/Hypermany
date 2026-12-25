"""Owner 2026-12-25 silence audit regressions.

Both lanes went quiet.  Root causes pinned here:
- VSM purity supplement was Binance-only; from regions where Binance
  futures is geo-blocked no bar ever became pure and (after the
  pure-subset honesty fix) no signal could ever fire.  The chain must
  fall back to Bitget.
- Spot hunter universe was truncated three ways beyond the owner's
  selection law (>= $500k 24h volume, no upper cap): top-100 scan cap,
  hard credibility-map intersection (top-1200 / >= $8M mcap), and a
  hard $15 price ceiling.
"""
from __future__ import annotations

import pytest

import data.venue_fallback as vf
import smart_money.flow_engine as fe
from smart_money.spot_hunter import (
    SpotHunterConfig,
    SpotHunterWorker,
    score_ourbit_candidate,
)


# ── VSM purity: Binance -> Bitget chain ─────────────────────────────────

def _bars(n=4):
    out = []
    for i in range(n):
        ts = 1_800_000_000_000 + i * 300_000
        out.append({"open_time_ms": ts, "close_time_ms": ts + 299_999,
                    "open": 100.0, "high": 100.0, "low": 100.0,
                    "close": 100.0, "volume_base": 10.0,
                    "volume_quote": 1000.0, "taker_buy_quote": 0.0})
    return out


def test_purity_falls_back_to_bitget(monkeypatch):
    monkeypatch.setattr(vf, "_binance_futures_klines",
                        lambda *a, **k: None)
    ts0 = 1_800_000_000_000
    monkeypatch.setattr(vf, "_bitget_spot_klines", lambda *a, **k: [
        {"open_time_ms": ts0 + i * 300_000, "close": 100.0,
         "volume_base": 10.0, "buy_vol_base": 7.0}
        for i in range(4)])
    bars = _bars()
    fe._supplement_bars_with_purity("TESTUSDT", bars)
    assert all(b["taker_buy_quote"] == pytest.approx(700.0) for b in bars)


def test_purity_binance_wins_when_present(monkeypatch):
    ts0 = 1_800_000_000_000
    monkeypatch.setattr(vf, "_binance_futures_klines", lambda *a, **k: [
        [ts0 + i * 300_000, 100, 100, 100, 100, 10, 1000, 1000, 0, 0, 600, 0, 0]
        for i in range(4)])
    def _boom(*a, **k):
        raise AssertionError("bitget must not be consulted when binance works")
    monkeypatch.setattr(vf, "_bitget_spot_klines", _boom)
    bars = _bars()
    fe._supplement_bars_with_purity("TESTUSDT", bars)
    assert all(b["taker_buy_quote"] == pytest.approx(600.0) for b in bars)


# ── spot universe gates ─────────────────────────────────────────────────

def test_spot_config_defaults_no_truncation():
    cfg = SpotHunterConfig()
    assert cfg.ourbit_top_k >= 10**6      # scans the whole eligible pool
    assert cfg.max_price_usd >= 1e6       # no hard price ceiling


def _worker(checked, symbols, cred):
    return SpotHunterWorker(
        cfg=SpotHunterConfig(),
        publisher=None,
        next_code_fn=lambda: "VIVA-HYMY-S0000001",
        credibility_fn=lambda **_k: cred,
        ourbit_symbols_fn=lambda: symbols,
        ourbit_klines_fn=lambda p, **_k: (checked.append(p), [])[1],
        ourbit_deals_fn=lambda _p: [],
        ourbit_depth_fn=lambda _p: {"bids": [], "asks": []},
    )


def test_spot_scan_covers_beyond_cred_and_price():
    checked = []
    symbols = [
        {"base": "AAA", "symbol": "AAA_USDT", "status": 1, "price": 0.5,
         "volume_quote": 6_000_000, "rate_24h": 0.05},
        # $25 coin, NO credibility entry -- previously excluded twice over.
        {"base": "BBB", "symbol": "BBB_USDT", "status": 1, "price": 25.0,
         "volume_quote": 6_000_000, "rate_24h": 0.02},
        # Tiny volume but still >= $500k law -- must be scanned too.
        {"base": "CCC", "symbol": "CCC_USDT", "status": 1, "price": 0.02,
         "volume_quote": 600_000, "rate_24h": 0.0},
        # Below the owner's $500k floor -- stays excluded (the law itself).
        {"base": "DDD", "symbol": "DDD_USDT", "status": 1, "price": 0.02,
         "volume_quote": 100_000, "rate_24h": 0.0},
    ]
    cred = {"AAA": {"rank": 50, "market_cap": 500_000_000.0, "source": "mock"}}
    w = _worker(checked, symbols, cred)
    w.scan_once(now_ms=1_800_000_000_000)
    assert "AAA_USDT" in checked
    assert "BBB_USDT" in checked
    assert "CCC_USDT" in checked
    assert "DDD_USDT" not in checked


def test_score_accepts_above_old_price_cap(monkeypatch):
    # The 2026-12-24 confirmation law reads REAL venue candles; stub it
    # hot (same as the phase2 suite fixture) so this test isolates the
    # price-cap gate.
    monkeypatch.setattr(
        "smart_money.completed_volume.completed_volume_ratios",
        lambda *a, **k: {"ratio_5m": 2.0, "ratio_1m": 1.8,
                         "vol_base_5m": 1.0, "vol_base_1m": 1.0,
                         "baseline_5m": 0.5, "baseline_1m": 0.5})
    # Same construction as the phase2 suite's HIGH case (proven there):
    # a clean surge tape on a $25 coin scores now that the hard $15
    # ceiling is gone (owner selection law is volume-based).
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "phase2_helpers", "tests/test_phase2_spot_hunter.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    bars, now_ms = m._bars(base_px=25.0, surge_close=26.5, surge_high=26.8)
    sig = score_ourbit_candidate(
        "BBB", bars,
        deals_loader=lambda _s: m._good_deals(),
        depth_loader=lambda _s: m._depth(),
        cfg=SpotHunterConfig(), now_ms=now_ms,
    )
    assert sig is not None
    assert sig.price > 15.0


# ── VSM universe widening + purity middle fallback ──────────────────────

def test_universe_all_tickers_normalized(monkeypatch):
    import data.ourbit as ob
    import smart_money.flow_engine as fe

    monkeypatch.setattr(ob, "get_ourbit_tickers", lambda use_cache=True: [
        {"symbol": "SOLUSDT", "last_price": 120.0, "turnover24h": 90_000_000.0,
         "price_change_24h": 2.5, "funding_rate": 0.0001, "open_interest": 1000.0},
        {"symbol": "XRPUSDT", "last_price": 2.0, "turnover24h": 40_000_000.0,
         "price_change_24h": -1.0, "funding_rate": 0.0, "open_interest": 0.0},
        {"symbol": "NOPRICEUSDT", "last_price": 0.0, "turnover24h": 9_000_000.0},
        {"symbol": "BTCPERP", "last_price": 1.0, "turnover24h": 9_000_000.0},
    ])
    monkeypatch.setattr(ob, "get_ourbit_hot_contracts",
                        lambda limit=100, use_cache=True: [{"symbol": "XRPUSDT"}])
    monkeypatch.setattr(fe, "fetch_ourbit_futures_metadata", lambda: {})
    rows = fe.fetch_universe_tickers()
    bases = [r["base"] for r in rows]
    assert bases == ["SOL", "XRP"]            # zero-price + non-USDT dropped
    sol, xrp = rows
    assert sol["quote_volume"] == 90_000_000.0
    assert sol["rate_24h"] == pytest.approx(0.025)
    assert xrp["hot_rank"] == 1               # hot order kept as hint


def test_purity_binance_spot_middle_fallback(monkeypatch):
    monkeypatch.setattr(vf, "_binance_futures_klines", lambda *a, **k: None)
    ts0 = 1_800_000_000_000
    monkeypatch.setattr(vf, "_binance_spot_klines", lambda *a, **k: [
        [ts0 + i * 300_000, 100, 100, 100, 100, 10, 1000, 1000, 0, 0, 650, 0, 0]
        for i in range(4)])

    def _boom(*a, **k):
        raise AssertionError("bitget must not be consulted when binance spot works")
    monkeypatch.setattr(vf, "_bitget_spot_klines", _boom)
    bars = _bars()
    fe._supplement_bars_with_purity("TESTUSDT", bars)
    assert all(b["taker_buy_quote"] == pytest.approx(650.0) for b in bars)
