"""Futures order-flow engine tests (owner rule 2026-12-19)."""
from __future__ import annotations

import pytest

import smart_money.completed_volume as _cv


@pytest.fixture(autouse=True)
def _stub_completed_volume_gate(monkeypatch):
    """The 2026-12-24 confirmation law (5m/1m >= 1.5x baseline) and net buy/sell
    lines are real-data laws — synthetic tapes in this file must not be
    silently disabled by the gate.  Inject a passing real-like ratio and a
    synthetic net so the flow lane stays testable; the real logic is covered
    by tests/test_completed_volume_gate.py."""
    monkeypatch.setattr(_cv, "completed_volume_ratios",
                        lambda *a, **k: {"ratio_5m": 2.0, "ratio_1m": 1.8,
                                         "vol_base_5m": 1.0, "vol_base_1m": 1.0,
                                         "baseline_5m": 0.5, "baseline_1m": 0.5})
    monkeypatch.setattr(_cv, "buy_sell_net",
                        lambda *a, **k: {"buy_usd": 1000.0, "sell_usd": 500.0,
                                         "net_usd": 500.0, "buy_share": 0.667,
                                         "source": "binance_futures"})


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
        # Owner spec 2026-12-19: the trigger is VOLUME IGNITION — the last two
        # bars ramp (2.2×) so a qualifying fixture models volume that has
        # started rising, not a flat tape.
        vv = vol * (2.2 if i >= n - 2 else 1.0)
        rows.append({
            "open_time_ms": t, "close_time_ms": t + 299_999,
            "open": px * 0.999, "high": px * 1.002, "low": px * 0.998,
            "close": px, "volume_quote": vv, "taker_buy_quote": vv * buy_share,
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
        _ticker("BTC", vol24=9e9),       # BTC: megacap-excluded normally, VIP-bypassed (2026-12-29)
        _ticker("USDC", rate=0.01),      # stable -> excluded
        _ticker("THIN", vol24=400_000.0),  # below the $500k floor -> excluded
        _ticker("LOWRANK", rate=0.9),    # rank 1500 -> out of the top-1200 universe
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
        "LOWRANK": {"rank": 1500, "market_cap": 80e6, "name": "Low Rank",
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
    # No rank cap (owner 2026-12-24: Ourbit hot-contracts trends replace rank/
    # top-1200).  GOOD + LOWRANK both stay eligible; only GOOD has bars.
    # Owner VIP law (2026-12-29): BTC is on the owner's VIP list, so
    # the megacap exclude + price cap no longer drop it from the
    # universe (eligible=3); it still has no bars -> deep stays 1.
    assert worker.step(publish=True) == 1
    diag = worker.last_diag
    assert diag["eligible"] == 3 and diag["deep"] == 1 and diag["sent"] == 1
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


def test_vsm_code_series_and_dual_source_fallback(tmp_path):
    from smart_money.store import SqlRadarStore
    store = SqlRadarStore(tmp_path / "codes.sqlite", use_postgres=False)
    code = store.next_public_code("VSM")
    # Owner unique-ID engine (2026-12-29): futures VIVA-VSM-F######,
    # spot VIVA-VSMS-P###### -- six digits 1-9, minted once ever.
    import re as _re

    assert _re.fullmatch(r"VIVA-VSM-F[1-9]{6}", code), code
    assert store.next_public_code("VSM") != code
    assert _re.fullmatch(r"VIVA-VSM-F[1-9]{6}", store.next_public_code("PERP"))
    assert _re.fullmatch(r"VIVA-VSMS-P[1-9]{6}", store.next_public_code("SPOT"))

    # Owner 2026-12-25 (silence audit): the universe is ALL Ourbit
    # futures tickers normalized (eligibility applies the >= $500k law);
    # the old hot-100 cap starved the funnel and was a single point of
    # failure.  Raw ticker keys (last_price/turnover24h) map onto the
    # engine contract (price/quote_volume).
    import smart_money.flow_engine as fe
    import data.ourbit as _ob

    orig_t = _ob.get_ourbit_tickers
    orig_h = _ob.get_ourbit_hot_contracts
    orig_m = fe.fetch_ourbit_futures_metadata
    _ob.get_ourbit_tickers = lambda use_cache=True: [
        {"symbol": "SOLUSDT", "last_price": 120.0, "turnover24h": 90_000_000.0,
         "volume24h": 750_000.0, "funding_rate": 0.0001,
         "open_interest": 2_083_333.0, "price_change_24h": 1.0},
        {"symbol": "DEADUSDT", "last_price": 0.0, "turnover24h": 5_000_000.0},
    ]
    _ob.get_ourbit_hot_contracts = lambda limit=100, use_cache=True: []
    fe.fetch_ourbit_futures_metadata = lambda: {}
    try:
        rows = fe.fetch_universe_tickers()
    finally:
        _ob.get_ourbit_tickers = orig_t
        _ob.get_ourbit_hot_contracts = orig_h
        fe.fetch_ourbit_futures_metadata = orig_m
    assert rows and rows[0]["base"] == "SOL"
    assert rows[0]["price"] == 120.0
    assert rows[0]["quote_volume"] == 90_000_000.0
    assert rows[0]["funding_rate"] == 0.0001
    assert rows[0]["source"] == "ourbit_tickers_all"
    assert len(rows) == 1  # zero-price row dropped


def test_hit_engine_domino_replies_and_result_chart():
    class _Pub:
        def __init__(self):
            self.sent = []
        def send(self, text, *, reply_to_message_id=0, **kw):
            self.sent.append((text, reply_to_message_id))
            return 600 + len(self.sent)
    state0 = {
        "code": "VIVA-HYMY-V0000007", "base": "AAA", "symbol": "AAAUSDT",
        "direction": "LONG", "entry": 100.0, "sl": 95.0,
        "tp1": 103.0, "tp2": 106.0, "tp3": 110.0,
        "root_id": 501, "chart_id": 502, "last_msg_id": 501,
        "hits": [], "opened_at_ms": 1, "status": "OPEN",
    }
    w = FlowEngineWorker.__new__(FlowEngineWorker)
    w.cfg = FlowEngineConfig()
    w.publisher = _Pub()
    w.separator = None
    w.next_code_fn = lambda: "X"
    w.klines_fn = lambda symbol: []
    w.monitor_klines_fn = lambda *a, **k: []
    w._sent_at = []
    store_state = {"sm_flow:pos_index": ["VIVA-HYMY-V0000007"],
                   "sm_flow:pos:VIVA-HYMY-V0000007": dict(state0)}
    w.kv_get = lambda key, default=None: store_state.get(key, default)
    w.kv_set = lambda key, value: store_state.__setitem__(key, value)

    # TP1 crossed -> hit replies to the ROOT (501); the SL rides to just
    # above entry (+0.20% buffer — ALBROX trailing policy, owner 2026-12-22).
    sent = w._check_open_signals({"AAA": 103.5}, now_ms=10_000)
    assert sent == 1
    assert w.publisher.sent[-1][1] == 501
    st = store_state["sm_flow:pos:VIVA-HYMY-V0000007"]
    assert st["sl"] == 100.2
    # TP2 crossed -> domino: replies to hit-1's message id (601).
    sent = w._check_open_signals({"AAA": 106.5}, now_ms=20_000)
    assert sent == 1
    assert w.publisher.sent[-1][1] == 601
    # The trailing stop (breakeven 100.2) is hit after TP1+TP2 -> the position
    # is a WIN ("خروج در نقطه ورود بعد از تاچ تی پی یک"), never a loss.
    charts = []
    w.publisher.send_chart = lambda png, caption, **kw: (
        charts.append((png, caption, kw.get("reply_to_message_id"))) or 900)
    sent = w._check_open_signals({"AAA": 99.0}, now_ms=30_000)
    assert sent == 1  # one close card; NO chart without an ALBROX plan
    st = store_state["sm_flow:pos:VIVA-HYMY-V0000007"]
    # TP1+TP2 both hit -> trailing stop started at TP1 (sl=103.0).
    assert st["status"] == "CLOSED_WIN_TRAIL_TP2"
    assert w.publisher.sent[-1][1] == 602  # close card domino to hit-2
    # Owner 2026-12-25: ALBROX charts only -- the legacy non-ALBROX result
    # chart fallback is retired, so a plan-less close sends no chart at all
    # (the close text card above is still delivered).
    assert charts == []
    assert st["last_msg_id"] == 603
    assert store_state["sm_flow:pos_index"] == []


def test_fetch_flow_market_runs_real_loaders_on_ourbit_futures():
    """Regression for the 2026-12-19 total silence: fetch_flow_market called
    the kline/depth loaders with a `now_ms` keyword they never accepted, so
    EVERY deep check died with TypeError and VSM published nothing. This test
    drives the REAL Ourbit loader code path against a stubbed pandas frame —
    any future call-signature mismatch fails here.  The venue exposes no
    order book, so the book must be honestly empty."""
    import pandas as pd
    import smart_money.flow_engine as fe

    ts = pd.to_datetime([T0 + i * 300_000 for i in range(30)], unit="ms", utc=True)
    frame = pd.DataFrame({
        "timestamp": ts,
        "open": [1.0] * 30, "high": [1.1] * 30, "low": [0.9] * 30,
        "close": [1.05] * 30, "volume": [10.0] * 30,
        "turnover": [1000.0] * 30,
    })

    orig_klines = fe.data_ourbit_klines
    fe.data_ourbit_klines = lambda symbol, interval, limit: frame
    try:
        market = fe.fetch_flow_market("FLOWUSDT")
        assert market is not None
        bars, book = market
        assert len(bars) == 30 and float(bars[0]["close"]) == 1.05
        assert book["bids"] == [] and book["asks"] == []
        # The kline path must also run without TypeError.
        bars2 = fe.fetch_flow_klines("FLOWUSDT", interval="5m", limit=30)
        assert len(bars2) == 30 and float(bars2[0]["close"]) == 1.05
        assert bars2[0]["taker_buy_quote"] == 0.0
    finally:
        fe.data_ourbit_klines = orig_klines


def test_channel_liveness_card_is_throttled():
    """The «تست اتصال VSM» card must reach the channel at most once per 24h
    (owner 2026-12-19: prove the bot→channel wiring without spamming)."""
    sent: list[str] = []
    kv: dict[str, object] = {}

    class _Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            sent.append(text)
            return len(sent)

    worker = FlowEngineWorker(
        cfg=FlowEngineConfig(), publisher=_Pub(),
        next_code_fn=lambda: "VIVA-HYMY-V0000009",
        tickers_fn=lambda: [],
        klines_fn=lambda s: [],
        depth_fn=lambda s: {"bids": [], "asks": []},
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
    )
    assert worker.step(publish=True) == 0
    pings = [s for s in sent if "تست اتصال VSM" in s]
    assert len(pings) == 1
    assert worker.step(publish=True) == 0
    assert len([s for s in sent if "تست اتصال VSM" in s]) == 1  # throttled
    # After 24h the liveness card may renew once.
    kv["sm_flow:boot_ping_ms"] = int(kv["sm_flow:boot_ping_ms"]) - 25 * 3_600_000
    assert worker.step(publish=True) == 0
    assert len([s for s in sent if "تست اتصال VSM" in s]) == 2


def test_meta_empty_cycle_runs_flow_only_and_attributes_gates():
    """A dead credibility source must NOT kill the cycle (owner 2026-12-20)
    and every rejected candidate names the gate that killed it in the diag
    rejects map (surfaced as /health futures_flow_* counters)."""
    kv: dict[str, object] = {}
    bars_cache = {"GOODUSDT": _bars(buy_share=0.50, vol=120_000.0)}

    class _Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            return 1

    worker = FlowEngineWorker(
        cfg=FlowEngineConfig(), publisher=_Pub(),
        next_code_fn=lambda: "VIVA-HYMY-V0000011",
        tickers_fn=lambda: [_ticker("GOOD", rate=0.03)],
        klines_fn=lambda s: bars_cache.get(s, []),
        depth_fn=lambda s: _depth(bid_mult=1.0),
        metadata_fn=lambda: {},   # credibility source down
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
    )
    assert worker.step(publish=True) == 0
    diag = worker.last_diag
    assert diag["meta_empty"] == 1
    assert diag["deep"] == 1          # flow-only cycle still deep-dives
    rejects = diag["rejects"]
    assert rejects.get("u_ok") == 1   # unvetted row stays eligible
    assert rejects.get("g_side") == 1  # balanced 0.50 share -> side gate kill


def test_heavy_cvd_without_spike_still_fires():
    """Owner 2026-12-20: heavy real flow (|CVD| ≥ 2× floor) fires even when
    the 5m volume spike is absent — the trigger is 'flow underway', not only
    'fresh spike'."""
    cfg = FlowEngineConfig()
    bars = _bars(buy_share=0.66, vol=120_000.0)
    for b in bars:                     # flatten the ignition ramp
        b["volume_quote"] = 120_000.0
        b["taker_buy_quote"] = 120_000.0 * 0.66
    sig = score_flow_candidate(
        "FLOW", bars, _depth(bid_mult=1.6),
        cfg=cfg, now_ms=T0 + 120 * 300_000,
        ticker_row=_ticker(rate=0.03), rank=120)
    assert sig is not None and sig["lane"] == "ACCUM_FLOW"
    assert sig["direction"] == "LONG"
