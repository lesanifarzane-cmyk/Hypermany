"""Volume-ignition engine contract tests (owner spec 2026-12-21)."""
from __future__ import annotations

from smart_money.volume_ignite import (
    BurstState, IgnitionEngine, VolumeIgnitionRegistry,
    buy_sell_split, quiet_baseline,
)


def _reg(**kw) -> VolumeIgnitionRegistry:
    kw.setdefault("min_window_usd", 0.0)
    kw.setdefault("min_minute_usd", 0.0)
    return VolumeIgnitionRegistry(**kw)


def test_quiet_baseline_immune_to_pump_pollution():
    # 20 quiet bars at ~100 tokens + 4 pump bars at 100k: the quiet level
    # must stay ~100 (owner: «مبادله نکند توی دل پامپ و دامپ قبلی»).
    vals = [100.0] * 20 + [100_000.0] * 4
    quiet, mad = quiet_baseline(vals)
    assert abs(quiet - 100.0) < 1e-6, quiet
    assert mad > 0


def test_quiet_baseline_empty():
    assert quiet_baseline([]) == (0.0, 0.0)
    assert quiet_baseline([0, 0]) == (0.0, 0.0)


def test_label_fires_at_3x_and_starts_burst():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0,
                         ts_ms=ts + 12 * 300_000)
    assert out is not None
    assert out["ratio"] >= 3.0
    assert out["label_code"].startswith("VIVA-HYMY-I")
    assert reg.burst_active("AAAUSDT", now_ms=ts + 13 * 300_000)


def test_no_label_below_threshold():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    assert reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=50_000.0,
                          ts_ms=ts + 12 * 300_000) is None


def test_usd_floor_blocks_penny_noise():
    reg = VolumeIgnitionRegistry(min_window_usd=30_000.0, min_minute_usd=0.0)
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=5_000.0, ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=500.0, usd_vol=6_000.0,
                         ts_ms=ts + 12 * 300_000)
    assert out is None  # ratio ok but dollar volume nowhere near the floor


def test_burst_confirm_dual_baseline():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=300.0, usd_vol=90_000.0, ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=1_000.0, usd_vol=300_000.0,
                   ts_ms=ts + 12 * 300_000)  # label + burst (300 quiet → 60/min rate)
    reg.snapshot_burst_baselines("AAAUSDT", quiet_1m=55.0)
    # quiet_5m_rate = 300/5 = 60 tokens/min → 3× = 180; 1m 3× = 165.
    # 140 beats neither → no confirm (OR semantics: either may confirm).
    assert reg.burst_tick("AAAUSDT", base_1m=140.0, usd_1m=50_000.0,
                          ts_ms=ts + 13 * 300_000) is None
    hit = reg.burst_tick("AAAUSDT", base_1m=400.0, usd_1m=120_000.0,
                         ts_ms=ts + 14 * 300_000, buy_tokens=320.0, sell_tokens=80.0)
    assert hit is not None
    assert hit["ratio_5m"] >= 3.0 and hit["ratio_1m"] >= 3.0
    assert hit["buy_tokens"] == 320.0
    # confirmed once only
    assert reg.burst_tick("AAAUSDT", base_1m=10_000.0, usd_1m=900_000.0,
                          ts_ms=ts + 15 * 300_000) is None
    assert not reg.burst_active("AAAUSDT", now_ms=ts + 15 * 300_000)


def test_burst_secondary_1m_baseline_alone_can_confirm():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=300.0, usd_vol=90_000.0, ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=1_000.0, usd_vol=300_000.0,
                   ts_ms=ts + 12 * 300_000)
    reg.snapshot_burst_baselines("AAAUSDT", quiet_1m=20.0)  # tighter 1m view
    # 100 tokens/min: below 3× the 5m rate (180) but above 3× the 1m (60).
    hit = reg.burst_tick("AAAUSDT", base_1m=100.0, usd_1m=40_000.0,
                         ts_ms=ts + 13 * 300_000)
    assert hit is not None
    assert hit["ratio_1m"] >= 3.0


def test_burst_expires_after_window():
    reg = _reg(burst_minutes=60)
    ts = 1_000_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=300.0, usd_vol=90_000.0, ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=1_000.0, usd_vol=300_000.0,
                   ts_ms=ts + 12 * 300_000)
    assert reg.burst_active("AAAUSDT", now_ms=ts + 13 * 300_000)
    assert not reg.burst_active("AAAUSDT", now_ms=ts + 12 * 300_000 + 61 * 60_000)


def test_buy_sell_split_exact():
    deals = [
        {"qty": 10.0, "price": 2.0, "is_buy": True, "ts_ms": 1000},
        {"qty": 4.0, "price": 2.0, "is_buy": False, "ts_ms": 2000},
        {"qty": 7.0, "quote_usd": 14.0, "is_buy": True, "ts_ms": 3000},
        {"qty": 99.0, "is_buy": True, "ts_ms": 99_999},  # outside window
    ]
    out = buy_sell_split(deals, since_ms=0, until_ms=5000)
    assert out["buy_tokens"] == 17.0
    assert out["sell_tokens"] == 4.0
    assert abs(out["net_side"] - (17 - 4) / 21.0) < 1e-9
    assert out["buy_usd"] == 20.0 + 14.0


def test_transparency_line():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0, ts_ms=ts + 12 * 300_000)
    line = reg.transparency_line("AAAUSDT")
    assert "حجم تکمیل‌شده" in line and "میانهٔ آرام" in line
    assert reg.transparency_line("ZZZUSDT") == ""


def test_engine_prescreen_uses_bulk_deltas_and_labels():
    # Two bulk snapshots: 24h amount grows by +120k for HOTUSDT between
    # snapshots → the delta feeds observe_5m and the label fires.
    reg = _reg()
    snap1 = [{"symbol": "HOTUSDT", "volume_24h": 1_000_000.0, "turnover_24h": 2_000_000.0},
             {"symbol": "CALMUSDT", "volume_24h": 500_000.0, "turnover_24h": 900_000.0}]
    snap2 = [{"symbol": "HOTUSDT", "volume_24h": 1_120_000.0, "turnover_24h": 2_240_000.0},
             {"symbol": "CALMUSDT", "volume_24h": 500_100.0, "turnover_24h": 900_180.0}]
    snaps = {"n": 0}
    warm = [[{"symbol": "HOTUSDT", "volume_24h": 1_000_000.0 + 1000.0 * i,
              "turnover_24h": 2_000_000.0 + 2000.0 * i},
             {"symbol": "CALMUSDT", "volume_24h": 500_000.0 + 50.0 * i,
              "turnover_24h": 900_000.0 + 100.0 * i}] for i in range(12)]
    seq = iter(warm)

    def tickers():
        snaps["n"] += 1
        return next(seq) if snaps["n"] <= 12 else snap2

    published = []
    eng = IgnitionEngine(
        ticker_fns={"SPOT": tickers},
        klines_fn=lambda _s, _i, _n: [{"ts_ms": 1_000_000, "close_time_ms": 1_059_000,
                                       "vol_base": 20.0, "vol_usd": 40.0}] * 40,
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
    )
    # 12 quiet warm-up cycles (zero deltas keep the window calm), then the
    # pump snapshot: +120k tokens between snapshots → label.
    ts = 1_000_000
    for i in range(13):
        eng._scan_5m(ts + i * 300_000)
    assert len(published) == 1
    text, lane = published[0]
    assert "هشدار حجم تکمیل‌شده" in text and "HOTUSDT" in text
    assert lane == "SPOT"
    # CALM's +100 tokens delta must not label.
    assert "CALMUSDT" not in text


def test_last_closed_1m_rejects_forming_bar():
    rows = [{"ts_ms": 60_000, "close_time_ms": 119_999, "vol_base": 5.0},
            {"ts_ms": 1_000, "close_time_ms": 59_999, "vol_base": 9.0}]
    # bar 1_000 is closed at now=100_000; bar 60_000 is still forming.
    out = IgnitionEngine._last_closed_1m(rows, now_ms=100_000)
    assert out is not None and out[0] == 9.0
    assert IgnitionEngine._last_closed_1m(rows, now_ms=10_000) is None


def test_confirm_card_text():
    text = IgnitionEngine._format_confirm("AAAUSDT", {
        "base_1m": 400.0, "usd_1m": 120_000.0, "ratio_5m": 6.6, "ratio_1m": 7.2,
        "buy_tokens": 320.0, "sell_tokens": 80.0, "label_code": "VIVA-HYMY-I0000123",
    }, lane="SPOT")
    assert "تایید ورود فوری" in text and "320" in text and "VIVA-HYMY-I0000123" in text


# ── 2026-12-22: widening/no-outage regression suite ─────────────────────

def test_registry_normalizes_symbols():
    from smart_money.volume_ignite import _norm_sym
    assert _norm_sym("aaa_usdt") == "AAAUSDT"
    assert _norm_sym("AaAUSDT") == "AAAUSDT"
    assert _norm_sym("aaa") == "AAAUSDT"
    assert _norm_sym("") == ""

    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("aaa_usdt", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0,
                         ts_ms=ts + 12 * 300_000)
    assert out is not None and out["symbol"] == "AAAUSDT"
    assert reg.transparency_line("aaa_usdt").startswith("🔥")


def test_engine_arm_runs_once_per_window():
    calls = []

    def tickers():
        calls.append(1)
        return []

    def now_fn():
        return 999_910.0  # 10s into the 5m window → inside the arm

    eng = IgnitionEngine(
        ticker_fns={"SPOT": tickers},
        now_fn=now_fn,
        sleep_fn=lambda _s: None,
    )
    eng._tick()
    eng._tick()
    assert len(calls) == 1  # the double-tick must not double-scan


def test_burst_scans_use_per_lane_klines_and_deals():
    from smart_money.volume_ignite import _norm_sym

    reg = _reg()
    snaps = []
    now_ms = 10_000_000  # mid-window; burst started_ms is synthetic

    label_ts = now_ms - 30_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=label_ts - (12 - i) * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0, ts_ms=label_ts)

    published = []

    def vsm_klines(sym, interval, limit):
        return [{
            "open_time_ms": now_ms - 60_000,
            "close_time_ms": now_ms - 1,
            "volume_base": 5_000.0,
            "volume_quote": 40_000.0,
        }]

    def vsm_deals(sym):
        return []  # VSM burst carries no spot buy/sell split

    eng = IgnitionEngine(
        ticker_fns={"VSM": lambda: []},
        klines_fn=lambda *_a, **_k: [],
        deals_fn=lambda *_a, **_k: [],
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
        lane_klines={"VSM": vsm_klines},
        lane_deals={"VSM": vsm_deals},
    )
    eng._burst_lane["AAAUSDT"] = "VSM"
    eng._scan_bursts(now_ms)
    assert published, "VSM burst confirm must publish on the VSM lane"
    text, lane = published[0]
    assert lane == "VSM" and "تایید ورود فوری" in text
    assert "خرید/فروش" not in text  # no fabricated spot split on futures flow


def test_gate_klines_five_minute_step_ms():
    from data.ourbit_spot import get_gate_spot_klines

    class _Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return [[1_000_000, "100", "0.99", "1.02", "0.98", "1.01", "500", "true"]]

    rows = get_gate_spot_klines("AAA_USDT", interval="5m", limit=5, ttl_seconds=0,
                                getter=lambda *a, **k: _Resp())
    assert rows and rows[0]["close_time_ms"] - rows[0]["open_time_ms"] == 300_000 - 1


def test_bitget_klines_granularity_map():
    from data.ourbit_spot import get_bitget_spot_klines

    class _Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"code": "00000", "data": [
            [str(1_000_000), "1.01", "1.02", "0.99", "1.00", "900", "100", "150"],
        ]}

    rows = get_bitget_spot_klines("AAAUSDT", granularity="5min", limit=5, ttl_seconds=0,
                                   getter=lambda *a, **k: _Resp())
    assert rows and rows[0]["close_time_ms"] - rows[0]["open_time_ms"] == 300_000 - 1
