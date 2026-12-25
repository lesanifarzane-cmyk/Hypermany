"""Owner 2026-12-21 regression contract — «کندل لایو قیمت واقعی رو نشون بده و شکل
کندل لایو طبق کندل واقعی در زمان رندر باشه».

Root causes pinned here (they survived the 2026-12-19 chart-rules fix because
production frames use DATETIME timestamps while the tests only used int-ms):

1. ``_ensure_render_time_live_candle`` mixed ns/ms units → always refit the
   LAST CLOSED candle instead of building the forming one;
2. ``_live_price_for_message`` missed Bybit's camelCase ``lastPrice`` and the
   aggregate's ``aggregate_live_price`` → fell back to the last close (the
   stale "live" candle the user screenshotted);
3. the silent last-close fallback itself.
"""
import time
import types

import pandas as pd
import pytest

import bot.messages_v7 as messages_v7
import smart_money.card_text as card_text


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Unit tests must never touch real venues; the synth path is the
    deterministic subject here."""
    monkeypatch.setattr("data.fetcher.get_klines", lambda *a, **k: None)
    monkeypatch.setattr("data.fetcher.get_tickers", lambda *a, **k: [])
    monkeypatch.setattr("data.ourbit.get_ourbit_tickers", lambda **k: [])
    card_text._LIVE_CACHE.clear()
    card_text._FRESH_RETRY_AT.clear()
    messages_v7._KLINE_PROBE_STATE["misses"] = 0
    messages_v7._KLINE_PROBE_STATE["paused_until"] = 0.0
    yield
    card_text._LIVE_CACHE.clear()
    card_text._FRESH_RETRY_AT.clear()
    messages_v7._KLINE_PROBE_STATE["misses"] = 0
    messages_v7._KLINE_PROBE_STATE["paused_until"] = 0.0


def _closed_frame(dialect: str) -> tuple[pd.DataFrame, list]:
    step = 4 * 3600 * 1000
    now_ms = int(time.time() * 1000)
    slot = (now_ms // step) * step
    slots = [slot - k * step for k in (6, 5, 4, 3, 2, 1)]
    closes = [100.0, 103.0, 101.0, 108.0, 114.0, 120.0]
    if dialect == "datetime":
        ts = [pd.Timestamp(s, unit="ms") for s in slots]
    else:
        ts = slots
    frame = pd.DataFrame({
        "timestamp": ts,
        "open": [99.0, 100.0, 103.0, 101.0, 108.0, 114.0],
        "high": [101.0, 104.0, 104.0, 109.0, 115.0, 121.0],
        "low": [98.0, 99.0, 100.0, 100.0, 107.0, 113.0],
        "close": closes,
        "volume": [1.0, 2.0, 3.0, 2.0, 2.5, 3.0],
    })
    return frame, ts


def _cand(symbol: str = "BTCUSDT", **meta):
    return types.SimpleNamespace(symbol=symbol, metadata=dict(meta))


@pytest.mark.parametrize("dialect", ["datetime", "int_ms"])
def test_forming_candle_is_appended_with_real_price(monkeypatch, dialect):
    """The live candle must be a NEW forming bar at the render-time price —
    the closed tape underneath must stay untouched (the user's complaint:
    «کندل لایو قیمت کلوز کندل قبل رو نشون میده»)."""
    frame, ts = _closed_frame(dialect)
    monkeypatch.setattr(messages_v7, "_live_price_for_message",
                        lambda candidate, chart_df=None: 121.5)
    out = messages_v7._ensure_render_time_live_candle(
        frame.copy(), _cand(), interval="4h", fetched=None)
    assert len(out) == len(frame) + 1                      # forming bar appended
    assert float(out["close"].iloc[-1]) == 121.5           # real live price
    assert float(out["close"].iloc[-2]) == 120.0           # closed bar untouched
    assert float(out["open"].iloc[-1]) == 120.0            # opens at prev close
    assert float(out["high"].iloc[-1]) >= 121.5 - 1e-9     # real candle shape
    assert float(out["low"].iloc[-1]) <= 121.5 + 1e-9


def test_existing_forming_bar_refits_to_real_price(monkeypatch):
    """When the tape already carries the forming bar its close/high/low must
    refit to the render-time price (the VSM chart path)."""
    step = 4 * 3600 * 1000
    now_ms = int(time.time() * 1000)
    slot = (now_ms // step) * step
    frame = pd.DataFrame({
        "timestamp": [pd.Timestamp(slot - k * step, unit="ms")
                      for k in (5, 4, 3, 2, 1, 0)],
        "open": [100.0, 102.0, 104.0, 106.0, 108.0, 110.0],
        "high": [103.0, 105.0, 107.0, 109.0, 111.0, 112.0],
        "low": [99.0, 101.0, 103.0, 105.0, 107.0, 108.0],
        "close": [102.0, 104.0, 106.0, 108.0, 110.0, 111.0],
        "volume": [1.0, 1.0, 1.0, 1.0, 1.0, 1.5],
    })
    monkeypatch.setattr(messages_v7, "_live_price_for_message",
                        lambda candidate, chart_df=None: 90.0)
    out = messages_v7._ensure_render_time_live_candle(
        frame.copy(), _cand(), interval="4h", fetched=None)
    assert len(out) == len(frame)                          # refit, no append
    assert float(out["close"].iloc[-1]) == 90.0
    assert float(out["low"].iloc[-1]) <= 90.0             # wick covers live
    assert float(out["open"].iloc[-1]) == 110.0           # open kept


def test_unknown_live_price_never_fakes_the_last_close(monkeypatch):
    """No silent last-close fallback anymore: unknown price keeps the tape."""
    frame, _ = _closed_frame("datetime")
    monkeypatch.setattr(messages_v7, "_live_price_for_message",
                        lambda candidate, chart_df=None: 0.0)
    out = messages_v7._ensure_render_time_live_candle(
        frame.copy(), _cand(), interval="4h", fetched=None)
    pd.testing.assert_frame_equal(out, frame)             # untouched


def test_live_price_for_message_reads_aggregate_live_price(monkeypatch):
    """The wallet-aggregate fallback key is ``aggregate_live_price`` (the old
    code only read ``live_price`` and missed it)."""
    monkeypatch.setattr(card_text, "fetch_live_price", lambda sym: 0.0)
    cand = _cand("BTCUSDT", aggregate_live_price=7.7)
    assert messages_v7._live_price_for_message(cand, None) == 7.7


def test_fetch_live_price_reads_ourbit_spot_map(monkeypatch):
    """Ourbit Spot rows carry the price under snake/camel keys — the scan must
    read it (the venue used to be Bybit; now it's Ourbit-only)."""
    monkeypatch.setenv("HYPERMANY_LIVE_PRICE_NET", "1")
    card_text._LIVE_CACHE.clear()
    monkeypatch.setattr("data.ourbit.get_ourbit_tickers",
                        lambda **kw: [{"symbol": "BTCUSDT", "last_price": 0}])
    monkeypatch.setattr("data.ourbit_spot.get_ourbit_spot_symbols",
                        lambda **kw: [{"symbol": "BTCUSDT", "base": "BTC", "price": 46242.0}])
    assert card_text.fetch_live_price("BTCUSDT") == 46242.0
    card_text._LIVE_CACHE.clear()


def test_fetch_live_price_ourbit_fresh_retry_on_cache_miss(monkeypatch):
    """A cached miss must trigger one fresh refetch (the live-price outage
    was a stale empty cache)."""
    card_text._LIVE_CACHE.clear()
    card_text._FRESH_RETRY_AT.clear()
    monkeypatch.setenv("HYPERMANY_LIVE_PRICE_NET", "1")
    calls = {"n": 0}

    def fake_tickers(**kw):
        calls["n"] += 1
        return [] if kw.get("use_cache", True) else [
            {"symbol": "ETHUSDT", "last_price": 3000.5}]

    monkeypatch.setattr("data.ourbit.get_ourbit_tickers", fake_tickers)
    monkeypatch.setattr("data.fetcher.get_tickers", lambda **kw: [])
    assert card_text.fetch_live_price("ETHUSDT") == 3000.5
    assert calls["n"] == 2                                # cached + fresh retry
    card_text._LIVE_CACHE.clear()
    card_text._FRESH_RETRY_AT.clear()


def test_spot_card_shows_live_price_under_symbol(monkeypatch):
    monkeypatch.setattr(card_text, "fetch_live_price",
                        lambda sym, **kw: 46242.0)
    from smart_money.spot_hunter import format_spot_hunter_card_fa, SpotHunterSignal
    sig = SpotHunterSignal(
        base="BTC", symbol="BTCUSDT", primary_venue="OURBIT",
        also_on_binance=True, also_on_ourbit=True,
        price=46000.0, entry_low=45900.0, entry_high=46100.0,
        invalidation=44000.0, targets=(47000.0, 48000.0, 49000.0),
        vol_2h_usd=1_000_000.0, base_vol_2h_usd=500_000.0, vol_ratio=2.0,
        taker_buy_2h_usd=600_000.0, base_taker_buy_2h_usd=250_000.0,
        taker_buy_ratio=1.5, buy_share=0.6, buy_share_lift=0.1,
        bar_return_pct=3.0, dist_from_low_pct=5.0, prior_range_pct=4.0,
        upper_wick_ratio=0.2, persistent_bars=2, score=80, grade="A",
        wash_guard_note="سالم", is_live_bar=True,
        detected_at_ms=int(time.time() * 1000),
        public_code="VIVA-HYMY-S0000001", accum_mode="PERSISTENT",
        market_tier="CORE", is_watchlist=False,
    )
    card = format_spot_hunter_card_fa(sig)
    # Owner 2026-12-25: spot card mirrors the VSM format (VSMS brand) --
    # live price sits right after the completed-volume section, under the
    # 🌍 symbol line; the old directly-under-symbol spot contract is retired.
    assert "قیمت لایو" in card and "46242" in card
    lines = card.splitlines()
    sym_idx = next(i for i, l in enumerate(lines) if "🌍" in l and "BTCUSDT" in l)
    px_idx = next(i for i, l in enumerate(lines) if "قیمت لایو" in l)
    assert px_idx > sym_idx
    assert card.startswith("🟢")                          # bullish circle
    assert "VSMS · جریان سفارشات اسپات" in card


def test_gold_report_and_activity_rows_show_live_price(monkeypatch):
    monkeypatch.setattr(card_text, "fetch_live_price",
                        lambda sym, **kw: 46242.0)
    from smart_money.tiers import format_gold_report_fa
    rows = [{"symbol": "BTCUSDT", "long": 3, "short": 1, "total_gold_wallets": 5}]
    report = format_gold_report_fa(rows, window_label="test")
    assert "قیمت لایو" in report

    from smart_money.aggregate import _format_activity_block
    block = _format_activity_block(1, {
        "asset": "BTC", "market": "PERP", "long_open_positions": 2,
        "short_open_positions": 1, "long_open_wallets": 2,
        "short_open_wallets": 1, "long_open_avg_entry": 45000,
        "short_open_avg_entry": 46000, "new_2h_count": 1,
    })
    assert "قیمت لایو" in block
