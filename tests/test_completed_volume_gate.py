"""2026-12-24 owner law — pump-proof baseline ratios + honest net buy/sell.

Synthetic candle data only; no real API is touched.  Covers:
* 5m/1m completed-volume ratios are computed vs the trimmed-mean baseline
  of the SAME venue's prior bars, excluding pump bars (>2x median);
* the gate rejects a position when the ratio is missing (never invented);
* net buy/sell is honest-dash when the venue has no real taker split.
"""
from __future__ import annotations

import pytest

import smart_money.completed_volume as cv


@pytest.fixture(autouse=True)
def _no_live_net_rungs(monkeypatch):
    # The deals/trades rungs are live-only (opener=None) -- keep these
    # hermetic purity tests off the network.
    monkeypatch.setattr(cv, "_ourbit_deals_net", lambda *a, **k: None)
    monkeypatch.setattr(cv, "_recent_trades_net", lambda *a, **k: None)


def _bars(now: int, n: int, vol: float, interval_ms: int):
    # End the series exactly at `now` so every bar is a closed bar.
    base_ts = now - (n - 1) * interval_ms
    return [{"close_time_ms": base_ts + i * interval_ms,
             "volume_base": vol,
             "volume_quote": vol * 100.0} for i in range(n)]


def test_trimmed_baseline_excludes_pump_bars():
    # A baseline of [10,10,10,70] → the 70 pump bar must be excluded, so the
    # trimmed mean stays in the 10-cluster, not the 35 average.
    assert cv._trimmed_baseline_mean([10.0, 10.0, 10.0, 70.0]) == pytest.approx(10.0)


def test_completed_volume_ratios_missing_bars_returns_none(monkeypatch):
    monkeypatch.setattr(cv, "_ourbit_closed_bars", lambda *a, **k: [])
    assert cv.completed_volume_ratios("BTCUSDT", futures=True) is None


def test_completed_volume_ratios_below_threshold_not_confirmed(monkeypatch):
    now = 1_777_000_000_000
    rows = _bars(now, 96, 10.0, 5 * 60_000)
    # Last bar is equal to a normal prior bar -> ratio ~1.0 < 1.5
    monkeypatch.setattr(cv, "_ourbit_closed_bars",
                        lambda *a, **k: list(rows))
    out = cv.completed_volume_ratios("BTCUSDT", futures=True, now_ms=now)
    assert out is not None
    assert out["ratio_5m"] < 1.5


def test_completed_volume_ratios_pump_bar_exceeds_1p5x(monkeypatch):
    now = 1_777_000_000_000
    rows = _bars(now, 96, 10.0, 5 * 60_000)
    rows[-1]["volume_base"] = 25.0  # ~2.5x baseline
    monkeypatch.setattr(cv, "_ourbit_closed_bars",
                        lambda *a, **k: list(rows))
    out = cv.completed_volume_ratios("BTCUSDT", futures=True, now_ms=now)
    assert out is not None
    assert out["ratio_5m"] >= 1.5


def test_buy_sell_net_returns_none_when_purity_unavailable(monkeypatch):
    monkeypatch.setattr(cv, "_fallback_purity", lambda *a, **k: None)
    assert cv.buy_sell_net("BTCUSDT", interval="5m", futures=True) is None


def test_buy_sell_net_honest_when_no_taker_split(monkeypatch):
    monkeypatch.setattr(cv, "_fallback_purity",
                        lambda *a, **k: {"taker_buy_quote": 0.0,
                                          "taker_sell_quote": 0.0,
                                          "source": "binance_futures"})
    assert cv.buy_sell_net("BTCUSDT", interval="5m", futures=True) is None


def test_buy_sell_net_quotes_net_when_real(monkeypatch):
    monkeypatch.setattr(cv, "_fallback_purity",
                        lambda *a, **k: {"taker_buy_quote": 1_000.0,
                                          "taker_sell_quote": 600.0,
                                          "source": "binance_futures"})
    out = cv.buy_sell_net("BTCUSDT", interval="5m", futures=True)
    assert out is not None
    assert out["net_usd"] == pytest.approx(400.0)
    assert out["buy_share"] == pytest.approx(1_000.0 / 1_600.0)


def test_buy_sell_net_never_invents_when_purity_errors(monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("venue down")
    monkeypatch.setattr(cv, "_fallback_purity", _boom)
    assert cv.buy_sell_net("BTCUSDT", interval="1h", futures=True) is None
