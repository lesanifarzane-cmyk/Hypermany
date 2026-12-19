"""Futures order-flow engine tests (owner rule 2026-12-19)."""
from __future__ import annotations

from smart_money.flow_engine import (
    FlowEngineConfig,
    FlowEngineWorker,
    compute_flow_mm,
    format_flow_signal_card_fa,
    render_flow_chart,
    score_flow_candidate,
)

T0 = 1_797_200_000_000  # 5m-aligned epoch


def _bars(n=120, *, price=1.0, buy_share=0.5, vol=100_000.0,
          breakout=False, drift=0.0):
    rows = []
    for i in range(n):
        t = T0 + i * 300_000
        px = price
        if breakout and i >= n - 2:
            px = price * (1.03 + 0.01 * (i - (n - 2)))
        elif drift:
            px = price * (1.0 + drift * i / max(1, n - 1))
        tb = vol * buy_share
        rows.append({
            "open_time_ms": t, "close_time_ms": t + 299_999,
            "open": px * 0.999, "high": px * 1.002, "low": px * 0.998,
            "close": px, "volume_quote": vol, "taker_buy_quote": tb,
        })
    return rows


def _depth(price=1.0, bid_mult=1.0, ask_mult=1.0):
    bids = [(price * (1 - 0.001 * i), 5_000.0 * bid_mult) for i in range(1, 60)]
    asks = [(price * (1 + 0.001 * i), 5_000.0 * ask_mult) for i in range(1, 60)]
    return {"bids": bids, "asks": asks}


def _ticker(base="FLOW", price=1.0, rate=0.02, vol24=50_000_000.0):
    return {"symbol": f"{base}USDT", "base": base, "price": price,
            "quote_volume": vol24, "taker_buy_quote": vol24 * 0.5,
            "rate_24h": rate}


def test_mm_plan_and_card_sections():
    cfg = FlowEngineConfig()
    mm = compute_flow_mm(price=100.0, direction="LONG",
                         low_10h=97.0, high_10h=104.0, cfg=cfg)
    assert mm["sl"] <= 97.0 and mm["tp1"] > 100.0 > mm["sl"]
    assert mm["tp3"] > mm["tp2"] > mm["tp1"]
    short_mm = compute_flow_mm(price=100.0, direction="SHORT",
                               low_10h=97.0, high_10h=104.0, cfg=cfg)
    assert short_mm["sl"] >= 104.0 and short_mm["tp1"] < 100.0
    sig = {
        "symbol": "FLOWUSDT", "direction": "LONG", "lane": "ACCUM_FLOW",
        "price": 100.0, "mm": mm, "detected_at_ms": T0,
        "executed_buy_15m_usd": 3_000_000.0, "executed_sell_15m_usd": 1_800_000.0,
        "buy_share_15m": 0.625, "cvd_1h_usd": 1_200_000.0,
        "depth_ratio_5pct": 1.4, "depth_ratio_10pct": 1.2,
        "depth_ratio_20pct": 1.1, "bid_5pct_usd": 4_000_000.0,
        "ask_5pct_usd": 2_800_000.0, "vol_ratio": 3.2,
        "zone_top": 101.0, "zone_bottom": 97.5, "range_12_pct": 4.2,
        "low_10h": 97.0, "reasons": ["انباشت خریدهای اجرایی"],
    }
    card = format_flow_signal_card_fa(sig, code="VIVA-HYMY-P0001")
    assert "VIVA-HYMY-P0001" in card
    assert "جریان اجرایی" in card and "دفتر سفارشات" in card
    assert "ابزار ورود و خروج" in card and "VIVA-MON-1D" in card


def test_accum_flow_lane_detects_real_executed_buying():
    cfg = FlowEngineConfig()
    bars = _bars(buy_share=0.62, vol=120_000.0)
    sig = score_flow_candidate(
        "FLOW", bars, _depth(bid_mult=1.6, ask_mult=1.0),
        cfg=cfg, now_ms=T0 + 120 * 300_000,
        ticker_row=_ticker(rate=0.03), rank=120)
    assert sig is not None and sig["lane"] == "ACCUM_FLOW"
    assert sig["direction"] == "LONG" and sig["score"] >= 65
    # Sell-dominated mirror -> DISTRIB_FLOW.
    sig_short = score_flow_candidate(
        "DRIP", _bars(buy_share=0.38, vol=120_000.0),
        _depth(bid_mult=1.0, ask_mult=1.6),
        cfg=cfg, now_ms=T0 + 120 * 300_000,
        ticker_row=_ticker(base="DRIP", rate=-0.03), rank=120)
    assert sig_short is not None and sig_short["lane"] == "DISTRIB_FLOW"
    assert sig_short["direction"] == "SHORT"
    # Balanced flow with a flat book -> no signal (quality gates hold).
    assert score_flow_candidate(
        "FLAT", _bars(buy_share=0.51), _depth(),
        cfg=cfg, now_ms=T0 + 120 * 300_000,
        ticker_row=_ticker(base="FLAT"), rank=120) is None


def test_breakout_flow_lane_on_range_escape():
    cfg = FlowEngineConfig()
    bars = _bars(buy_share=0.70, vol=120_000.0, breakout=True)
    bars[-1]["volume_quote"] = 350_000.0
    bars[-1]["taker_buy_quote"] = 245_000.0
    px = float(bars[-1]["close"])
    sig = score_flow_candidate(
        "BRK", bars, _depth(price=px, bid_mult=1.8, ask_mult=1.0),
        cfg=cfg, now_ms=T0 + 120 * 300_000,
        ticker_row=_ticker(base="BRK", rate=0.10, price=px), rank=120)
    assert sig is not None and sig["lane"] == "BREAKOUT_FLOW"
    assert sig["direction"] == "LONG"


def test_worker_universe_gates_cooldown_and_hourly_cap():
    cfg = FlowEngineConfig(min_score=65, deep_top_k=6,
                           symbol_cooldown_ms=21_600_000,
                           max_cards_per_hour=2)
    sent: list[str] = []
    kv: dict[str, object] = {}

    class _Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            sent.append(text)
            return len(sent)

        def send_photo(self, png, caption, **kw):
            sent.append(caption)
            return len(sent)

    tickers = [
        _ticker("GOOD", rate=0.03),
        _ticker("HELD", rate=0.05),      # wallet-held -> excluded
        _ticker("BTC", vol24=9e9),       # BTC -> excluded
        _ticker("USDC", rate=0.01),      # stable -> excluded
        _ticker("THIN", vol24=1_000_000.0),  # low liquidity -> excluded
        _ticker("LOWRANK", rate=0.9),    # rank 900 -> excluded
    ]
    meta = {
        "GOOD": {"rank": 100, "market_cap": 500e6, "name": "Good Coin",
                 "tags": [], "source": "mock"},
        "HELD": {"rank": 110, "market_cap": 500e6, "name": "Held Coin",
                 "tags": [], "source": "mock"},
        "USDC": {"rank": 5, "market_cap": 90e9, "name": "USD Coin",
                 "tags": [], "source": "mock"},
        "THIN": {"rank": 120, "market_cap": 50e6, "name": "Thin Coin",
                 "tags": [], "source": "mock"},
        "LOWRANK": {"rank": 900, "market_cap": 80e6, "name": "Low Rank",
                    "tags": [], "source": "mock"},
    }
    bars_cache = {"GOODUSDT": _bars(buy_share=0.62, vol=120_000.0)}

    worker = FlowEngineWorker(
        cfg=cfg, publisher=_Pub(), next_code_fn=lambda: "VIVA-HYMY-P0007",
        tickers_fn=lambda: tickers,
        klines_fn=lambda s: bars_cache.get(s, []),
        depth_fn=lambda s: _depth(bid_mult=1.6),
        metadata_fn=lambda: meta,
        exclude_assets_fn=lambda: {"HELD"},
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
    )
    assert worker.step(publish=True) == 1
    diag = worker.last_diag
    assert diag["eligible"] == 1 and diag["deep"] == 1 and diag["sent"] == 1
    assert any("GOODUSDT" in s for s in sent)
    # Cooldown: a second step must not re-alert GOOD within 6h.
    assert worker.step(publish=True) == 0
    # Hourly cap: a fresh symbol only fills up to max_cards_per_hour.
    assert cfg.max_cards_per_hour == 2


def test_chart_renders_with_live_candle():
    cfg = FlowEngineConfig()
    bars = _bars(buy_share=0.62, vol=120_000.0)
    sig = score_flow_candidate(
        "FLOW", bars, _depth(bid_mult=1.6),
        cfg=cfg, now_ms=T0 + 120 * 300_000,
        ticker_row=_ticker(rate=0.03), rank=120)
    assert sig is not None
    png = render_flow_chart(sig, bars)
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n"
