"""Owner 2026-12-25 chart-exactness + net-fill laws.

* Every candle on the chart -- including the live/forming one -- must be
  the exchange's (Ourbit) own candle.  Regression: the loader dropped the
  last closed candle (closed_only + an assumptive second drop) and the
  renderer fabricated a synthetic forming bar, so chart candles were
  shifted one bar vs Ourbit (colours swapped, entries at untraded prices).
* Net buy/sell 5m/1m/1h must print REAL numbers whenever any venue can
  supply them: Ourbit spot-deals window -> Binance/Bitget kline taker
  split (incl. the geo-proof vision mirror) -> executed-trades window.
  Honest dash only when truly unavailable; never fabricated.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pandas as pd
import pytest

import smart_money.completed_volume as cv
from smart_money.vsm_albrox import (
    _bars_to_frame,
    _bars_to_frame_and_forming,
    load_albrox_frames,
)

STEP_1H = 3_600_000


def _slot_ms(step: int) -> int:
    now = int(time.time() * 1000)
    return now - (now % step)


def _raw_bars(step: int, n_closed: int, *, forming: bool) -> list[dict]:
    """Ourbit-shaped bars ending at the current slot (forming) or the
    last closed slot."""
    slot = _slot_ms(step)
    # forming tape ends ON the current slot; closed tape ends one step before
    start = slot - n_closed * step
    bars = []
    for i in range(n_closed + (1 if forming else 0)):
        o = 100.0 + i
        bars.append({
            "open_time_ms": start + i * step,
            "open": o, "high": o + 2.0, "low": o - 2.0, "close": o + 1.0,
            "volume_quote": 10_000.0 + i * 100.0,
        })
    if forming:
        # Distinct open/volume prove the REAL bar (a synthetic append
        # would use open=prev close and volume=0).
        bars[-1].update({"open": 999.0, "high": 1500.0, "low": 900.0,
                         "close": 1234.0, "volume_quote": 777_000.0})
    return bars


# ── candle split ─────────────────────────────────────────────────────────

def test_forming_bar_split_out_of_closed_frame():
    bars = _raw_bars(STEP_1H, 50, forming=True)
    frame, forming = _bars_to_frame_and_forming(bars, "1h")
    assert frame is not None and len(frame) == 50
    assert float(frame["close"].iloc[-1]) == 150.0  # last CLOSED bar kept
    assert forming is not None
    assert float(forming["open"]) == 999.0
    assert float(forming["close"]) == 1234.0
    assert float(forming["turnover"]) == 777_000.0
    # compat wrapper returns the same closed frame
    assert len(_bars_to_frame(bars, "1h")) == 50


def test_closed_only_tape_keeps_every_bar():
    bars = _raw_bars(STEP_1H, 50, forming=False)
    frame, forming = _bars_to_frame_and_forming(bars, "1h")
    assert forming is None
    assert len(frame) == 50


def test_load_albrox_frames_carries_real_forming_and_ourbit_ticker():
    def loader(symbol, *, interval, limit=200):
        step = {"30m": 1_800_000, "1h": STEP_1H,
                "4h": 14_400_000, "1d": 86_400_000}.get(interval, STEP_1H)
        return _raw_bars(step, 60, forming=True)

    bundle = load_albrox_frames("4USDT", klines_loader=loader)
    assert bundle is not None
    assert float(bundle["forming_1h"]["close"]) == 1234.0
    assert bundle["ticker"]["source"] == "OURBIT"
    assert float(bundle["ticker"]["live_price"]) == 1234.0


# ── renderer appends the real candle ─────────────────────────────────────

def test_render_viva_chart_uses_real_forming_candle(monkeypatch):
    from smart_money.albrox import AggregateCandidate, render_viva_chart

    captured = {}

    def fake_generate(frame, cand, **kwargs):
        captured["frame"] = frame
        return b"png"

    monkeypatch.setattr("bot.messages_v7.generate_chart", fake_generate)

    bars = _raw_bars(STEP_1H, 50, forming=True)
    frame, forming = _bars_to_frame_and_forming(bars, "1h")
    cand = SimpleNamespace(
        metadata={"smart_money_skip_pattern_attach": True}, symbol="4USDT")
    agg = AggregateCandidate(
        candidate=cand,
        bundle={"1h": frame, "forming_1h": forming,
                "ticker": {"live_price": 1234.0, "source": "OURBIT"}},
        trigger_timeframe="1h", pattern_name="", stop_price=90.0,
        targets=(160.0, 170.0, 180.0), ladder={}, score_key=())
    assert render_viva_chart(agg) == b"png"
    drawn = captured["frame"]
    assert len(drawn) == len(frame) + 1
    last = drawn.iloc[-1]
    assert float(last["open"]) == 999.0       # real Ourbit open
    assert float(last["close"]) == 1234.0
    assert float(last["turnover"]) == 777_000.0  # real volume, not zeroed


def test_append_real_forming_rejects_stale_row():
    from smart_money.albrox import _append_real_forming

    bars = _raw_bars(STEP_1H, 50, forming=True)
    frame, forming = _bars_to_frame_and_forming(bars, "1h")
    stale = dict(forming)
    stale["timestamp"] = frame["timestamp"].iloc[-1]  # not after last bar
    out = _append_real_forming(frame, stale)
    assert out is frame


# ── net buy/sell: Ourbit deals rung ──────────────────────────────────────

def _deals_for_window(step: int, *, late_start: bool = False) -> list[dict]:
    slot = _slot_ms(step)
    start = slot - step
    t0 = start + (step - 60_000 if late_start else 5_000)
    rows = [
        {"ts_ms": t0, "is_buy": True, "quote_usd": 1000.0},
        {"ts_ms": t0 + 10_000, "is_buy": False, "quote_usd": 400.0},
        {"ts_ms": t0 + 20_000, "is_buy": True, "quote_usd": 2000.0},
    ]
    if not late_start:
        # coverage anchor just before the window
        rows.append({"ts_ms": start - 60_000, "is_buy": True,
                     "quote_usd": 50.0})
    return rows


def test_buy_sell_net_ourbit_deals_window_5m(monkeypatch):
    monkeypatch.setattr(cv, "_fetch_ourbit_spot_deals",
                        lambda sym: _deals_for_window(300_000))
    monkeypatch.setattr(cv, "_fallback_purity",
                        lambda *a, **k: pytest.fail("deals rung must win"))
    out = cv.buy_sell_net("4USDT", interval="5m", futures=True)
    assert out is not None
    assert out["source"] == "ourbit_spot_deals"
    assert out["buy_usd"] == pytest.approx(3000.0)
    assert out["sell_usd"] == pytest.approx(400.0)
    assert out["buy_share"] == pytest.approx(3000.0 / 3400.0)


def test_buy_sell_net_fills_1m_window(monkeypatch):
    monkeypatch.setattr(cv, "_fetch_ourbit_spot_deals",
                        lambda sym: _deals_for_window(60_000))
    out = cv.buy_sell_net("4USDT", interval="1m", futures=False)
    assert out is not None and out["interval"] == "1m"
    assert out["net_usd"] == pytest.approx(2600.0)


def test_buy_sell_net_deals_coverage_reject_is_honest(monkeypatch):
    monkeypatch.setattr(cv, "_fetch_ourbit_spot_deals",
                        lambda sym: _deals_for_window(300_000, late_start=True))
    monkeypatch.setattr(cv, "_fallback_purity", lambda *a, **k: None)
    monkeypatch.setattr(cv, "_recent_trades_net", lambda *a, **k: None)
    assert cv.buy_sell_net("4USDT", interval="5m", futures=True) is None


# ── Bitget short rows carry no fabricated split ──────────────────────────

class _FakeResp:
    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._payload


def test_bitget_short_rows_mark_split_unknown():
    import json

    from data.venue_fallback import _bitget_spot_klines

    ts = 1_800_000_000_000
    payload = json.dumps({"data": [[ts, 1, 1, 1, 1, 10, 1000]]}).encode()
    rows = _bitget_spot_klines("4USDT", "5m", 2,
                               opener=lambda req, timeout=None: _FakeResp(payload))
    assert rows and all(r["split_known"] is False for r in rows)
    assert all(r["buy_vol_base"] is None for r in rows)


def test_purity_skips_unknown_split_rows(monkeypatch):
    import data.venue_fallback as vf

    monkeypatch.setattr(vf, "_binance_futures_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines_vision", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_bitget_spot_klines", lambda *a, **k: [
        {"open_time_ms": 1_800_000_000_000, "volume_base": 10.0,
         "buy_vol_base": None, "close": 100.0, "split_known": False}])
    assert cv._fallback_purity("4USDT", interval="5m", futures=True) is None


# ── purity supplement: vision rung ───────────────────────────────────────

def test_supplement_falls_back_to_vision_mirror(monkeypatch):
    import data.venue_fallback as vf
    from smart_money import flow_engine as fe

    ts0 = 1_800_000_000_000
    monkeypatch.setattr(vf, "_binance_futures_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines_vision", lambda *a, **k: [
        [ts0, 100, 100, 100, 100, 10, 1000, 1000, 0, 0, 650, 0, 0]])

    def _boom(*a, **k):
        raise AssertionError("bitget must not be consulted when vision works")

    monkeypatch.setattr(vf, "_bitget_spot_klines", _boom)
    bars = [{"open_time_ms": ts0, "taker_buy_quote": 0.0,
             "volume_quote": 0.0}]
    fe._supplement_bars_with_purity("TESTUSDT", bars)
    assert bars[0]["taker_buy_quote"] == pytest.approx(650.0)


# ── cards print 5m + 1m + 1h net lines ───────────────────────────────────

def test_vsm_card_net_lines_cover_5m_1m_1h(monkeypatch):
    from smart_money.flow_engine import format_flow_signal_card_fa

    seen: list[str] = []

    def fake_net(sym, interval="5m", futures=True, opener=None):
        seen.append(str(interval))
        return {"buy_usd": 1000.0, "sell_usd": 600.0, "net_usd": 400.0,
                "buy_share": 1000.0 / 1600.0, "source": "unit-test"}

    monkeypatch.setattr(cv, "_ourbit_deals_net", lambda *a, **k: None)
    monkeypatch.setattr(cv, "_recent_trades_net", lambda *a, **k: None)
    monkeypatch.setattr(cv, "buy_sell_net", fake_net)
    monkeypatch.setattr(cv, "completed_volume_section", lambda *a, **k: "")
    sig = {
        "symbol": "4USDT", "direction": "LONG", "lane": "ACCUM_FLOW",
        "price": 1.25, "detected_at_ms": 1_800_000_000_000,
        "executed_buy_15m_usd": 0.0, "executed_sell_15m_usd": 0.0,
        "buy_share_15m": 0.5, "cvd_1h_usd": 0.0,
        "depth_unknown": True, "depth_ratio_5pct": 0.0,
        "bid_5pct_usd": 0.0, "ask_5pct_usd": 0.0,
        "vol_ratio": 1.0, "zone_top": 1.4, "zone_bottom": 1.1,
        "zone_kind": "NEUTRAL", "zone_confidence": 0.0,
        "zone_support": 1.0, "zone_resistance": 1.4,
        "zone_volume_share": 0.5, "range_12_pct": 5.0,
        "low_10h": 1.0, "funding_rate": 0.0, "open_interest_usd": 0.0,
        "mm": {"entry": 1.25, "sl": 1.2, "tp1": 1.3, "tp2": 1.35,
               "entry2": 1.27, "leverage": 20,
               "trailing": "فعال پس از TP1"},
        "albrox": {"style": "SCALP", "tf": "30m"},
        "reasons": ["دلیل آزمایشی"],
    }
    card = format_flow_signal_card_fa(sig, code="VIVA-HYMY-V0000001")
    assert seen == ["5m", "1m", "1h"]
    for iv in ("5m", "1m", "1h"):
        assert f"خالص خرید/فروش {iv}" in card
    assert "—</b>" not in card.split("خالص خرید/فروش 5m")[1].splitlines()[0]
