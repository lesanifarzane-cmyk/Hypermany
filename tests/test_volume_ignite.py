"""Volume-ignition engine contract tests (owner spec 2026-12-21)."""
from __future__ import annotations

import pytest

from smart_money.volume_ignite import (
    BurstState, IgnitionEngine, VolumeIgnitionRegistry,
    buy_sell_split, quiet_baseline,
)


def _reg(**kw) -> VolumeIgnitionRegistry:
    kw.setdefault("min_window_usd", 0.0)
    kw.setdefault("min_minute_usd", 0.0)
    return VolumeIgnitionRegistry(**kw)


@pytest.fixture(autouse=True)
def _default_unique_id_allocator(monkeypatch):
    # Owner unique-ID law (2026-12-29): registries NEVER invent codes
    # locally -- production wires the store sequence via the engine.
    # Hermetic tests inject the same shape: one shared monotonic
    # new-engine allocator per test (distinct codes across registries,
    # like the DB sequence).  Tests passing an explicit code_fn keep it.
    import itertools

    from smart_money.public_ids import format_public_id
    counter = itertools.count(1)
    orig_init = VolumeIgnitionRegistry.__init__

    def _init(self, *args, **kwargs):
        if kwargs.get("code_fn") is None:
            kwargs["code_fn"] = lambda: format_public_id(next(counter), "F")
        return orig_init(self, *args, **kwargs)

    monkeypatch.setattr(VolumeIgnitionRegistry, "__init__", _init)


def _bars12(px=1.0):
    """Normalized closed 5m bars with a real taker split (full-card input)."""
    out = []
    for i in range(20):
        o = px + i * 0.001
        out.append({
            "open_time_ms": 1_700_000_000_000 + i * 300_000,
            "close_time_ms": 1_700_000_000_000 + i * 300_000 + 299_999,
            "open": o, "high": o * 1.002, "low": o * 0.998,
            "close": o * 1.001,
            "volume_base": 1000.0, "volume_quote": 10_000.0,
            "taker_buy_quote": 7_000.0,
        })
    return out


@pytest.fixture(autouse=True)
def _full_card_evidence(monkeypatch):
    # Owner 2026-12-26: confirmations publish ONLY the full card with REAL
    # volume evidence (net split + readable depth); the legacy compact
    # fallback is dead for VSM/SPOT.  Supply that evidence hermetically.
    import data.ourbit_spot as ob_spot
    import smart_money.card_text as ct
    import smart_money.completed_volume as cv
    import smart_money.flow_engine as fe

    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: {
        "buy_usd": 40_000.0, "sell_usd": 20_000.0, "net_usd": 20_000.0,
        "buy_share": 0.667, "source": "binance_spot_vision"})
    monkeypatch.setattr(cv, "completed_volume_section", lambda *a, **k: "")
    monkeypatch.setattr(cv, "executed_flow_summary", lambda *a, **k: None)
    monkeypatch.setattr(ct, "fetch_live_price",
                        lambda sym, fallback=0.0: float(fallback or 0.0))
    monkeypatch.setattr(ob_spot, "get_ourbit_spot_depth",
                        lambda sym, **k: {
                            "bids": [(2.6, 100_000.0), (2.0, 100_000.0),
                                     (1.23, 100_000.0), (1.0, 100_000.0)],
                            "asks": [(2.7, 100_000.0), (2.1, 100_000.0),
                                     (1.3, 100_000.0), (1.05, 100_000.0)]})
    monkeypatch.setattr(fe, "_depth_bands", lambda depth, price: {
        "bid_5pct": 1_000_000.0, "ask_5pct": 900_000.0, "ratio_5pct": 1.11,
        "bid_10pct": 1_200_000.0, "ask_10pct": 1_000_000.0,
        "ratio_10pct": 1.2, "bid_20pct": 1_500_000.0,
        "ask_20pct": 1_200_000.0, "ratio_20pct": 1.25})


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


def test_label_fires_above_1_5x_and_starts_burst():
    # Owner 2026-12-24: label when the prev closed 5m > 1.5× quiet.
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=100_000.0,
                         ts_ms=ts + 12 * 300_000)
    assert out is not None
    assert out["ratio"] >= 1.5
    assert out["label_code"].startswith("VIVA-VSM-F")
    assert reg.burst_active("AAAUSDT", now_ms=ts + 13 * 300_000)


def test_no_label_below_threshold():
    # Owner 2026-12-24: below 1.5× quiet there is no label (1.4× shown).
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    assert reg.observe_5m("AAAUSDT", base_vol=140.0, usd_vol=50_000.0,
                          ts_ms=ts + 12 * 300_000) is None


def test_usd_floor_blocks_penny_noise():
    reg = VolumeIgnitionRegistry(min_window_usd=30_000.0, min_minute_usd=0.0)
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=5_000.0, ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=500.0, usd_vol=6_000.0,
                         ts_ms=ts + 12 * 300_000)
    assert out is None  # ratio ok but dollar volume nowhere near the floor


def test_burst_confirm_meets_starter_1_5x():
    # Owner 2026-12-24: any 1m ≥1.5× the STARTER 5m candle confirms —
    # measured against the starter's own volume, never the rolling average.
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=300.0, usd_vol=90_000.0, ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=500.0, usd_vol=150_000.0,
                   ts_ms=ts + 12 * 300_000)  # label (1.67× quiet), starter=500
    reg.snapshot_burst_baselines("AAAUSDT", quiet_1m=55.0)
    # 700 < 1.5×500=750 → no confirm.
    assert reg.burst_tick("AAAUSDT", base_1m=700.0, usd_1m=50_000.0,
                          ts_ms=ts + 13 * 300_000) is None
    hit = reg.burst_tick("AAAUSDT", base_1m=800.0, usd_1m=120_000.0,
                         ts_ms=ts + 14 * 300_000, buy_tokens=320.0, sell_tokens=80.0)
    assert hit is not None
    assert hit["starter_5m_vol"] == 500.0
    assert hit["ratio_1m"] >= 1.5
    assert hit["buy_tokens"] == 320.0
    # confirmed once only — the burst is cleared on confirm (owner:
    # «بعد از تایید، برگرد به حالت عادی مانیتورینگ کندل ۵ دقیقه»).
    assert reg.burst_tick("AAAUSDT", base_1m=10_000.0, usd_1m=900_000.0,
                          ts_ms=ts + 15 * 300_000) is None
    assert not reg.burst_active("AAAUSDT", now_ms=ts + 15 * 300_000)


def test_burst_legacy_1m_quiet_baseline_no_longer_confirms():
    # The legacy secondary path (5× the tight 1m snapshot) is retired by
    # the owner's 2026-12-24 answer — ONLY ≥1.5× the starter confirms.
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=300.0, usd_vol=90_000.0, ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=500.0, usd_vol=150_000.0,
                   ts_ms=ts + 12 * 300_000)
    reg.snapshot_burst_baselines("AAAUSDT", quiet_1m=20.0)  # very tight 1m view
    # 100 would beat 5× the 1m snapshot (100) under the old OR-semantics —
    # but it is far below 1.5× the starter (750) → NO confirm.
    assert reg.burst_tick("AAAUSDT", base_1m=100.0, usd_1m=40_000.0,
                          ts_ms=ts + 13 * 300_000) is None
    assert reg.burst_active("AAAUSDT", now_ms=ts + 13 * 300_000)


def test_burst_expires_after_window():
    reg = _reg(burst_minutes=60)
    ts = 1_000_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=300.0, usd_vol=90_000.0, ts_ms=ts + i * 300_000)
    # 500/300 = 1.67× → label + burst (below the 3× direct-confirm law).
    reg.observe_5m("AAAUSDT", base_vol=500.0, usd_vol=150_000.0,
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
    # Pump delta = +2_000 tokens over the quiet +1_000/cycle → 2× quiet:
    # inside the [1.5×, 3×) label band (owner 2026-12-24), NOT the 3×
    # direct-confirm band.
    snap2 = [{"symbol": "HOTUSDT", "volume_24h": 1_013_000.0, "turnover_24h": 2_028_000.0},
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
    # Owner 2026-12-25: the label/watch state is CHANNEL-SILENT -- the
    # burst arms internally (code minted, 1m scans running) but nothing
    # is posted until/unless a confirmation fires the full card.
    assert published == []
    st = reg._states["HOTUSDT"]  # noqa: SLF001
    assert st.burst is not None and st.label_code.startswith("VIVA-VSM-F")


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
    # 200/100 = 2× → label + burst (below the 3× direct-confirm band).
    reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=100_000.0, ts_ms=label_ts)

    published = []

    def spot_klines(sym, interval, limit):
        if str(interval) == "1m":
            return [{
                "open_time_ms": now_ms - 60_000,
                "close_time_ms": now_ms - 1,
                "volume_base": 5_000.0,
                "volume_quote": 40_000.0,
                "close": 2.5,
            }]
        return _bars12(2.5)  # full-card bars (owner 2026-12-26 law)

    def spot_deals(sym):
        return []  # this burst's lane carries no spot buy/sell split

    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: []},
        klines_fn=lambda *_a, **_k: [],
        deals_fn=lambda *_a, **_k: [],
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
        lane_klines={"SPOT": spot_klines},
        lane_deals={"SPOT": spot_deals},
    )
    eng._burst_lane["AAAUSDT"] = "SPOT"
    eng._scan_bursts(now_ms)
    assert published, "SPOT burst confirm must publish on the SPOT lane"
    text, lane = published[0]
    assert lane == "SPOT" and "VSMS · جریان سفارشات اسپات" in text
    # Real net split from the chain (fixture) -- never fabricated, and the
    # compact legacy card (which lacked it) is banned for SPOT.
    assert "خالص خرید/فروش" in text


# ── 2026-12-22: 15×→60-min dedup + tiers + purity gate ──────────────────

def test_burst_code_reused_within_window_new_code_after_expiry():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    first = reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=100_000.0,
                          ts_ms=ts + 12 * 300_000)
    assert first is not None and first["burst_active"] is False
    # Same window: a SECOND 5m bar must NOT re-label (same code, same burst).
    second = reg.observe_5m("AAAUSDT", base_vol=250.0, usd_vol=125_000.0,
                           ts_ms=ts + 13 * 300_000)
    assert second is not None and second["burst_active"] is True
    assert second["label_code"] == first["label_code"]
    # After the window expires, a fresh label mints a new code.
    third = reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0,
                          ts_ms=ts + 12 * 300_000 + 61 * 60_000)
    assert third is not None and third["burst_active"] is False
    assert third["label_code"] != first["label_code"]


def test_per_symbol_unique_label_codes():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
        reg.observe_5m("BBBUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    a = reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0, ts_ms=ts + 12 * 300_000)
    b = reg.observe_5m("BBBUSDT", base_vol=400.0, usd_vol=200_000.0, ts_ms=ts + 12 * 300_000)
    assert a is not None and b is not None
    assert a["label_code"] != b["label_code"]  # one-burst-per-symbol unique


def test_confirm_5m_path_deletes_label_and_reuses_code():
    from smart_money.volume_ignite import IgnitionEngine, VolumeIgnitionRegistry
    reg = VolumeIgnitionRegistry(min_window_usd=0.0, min_minute_usd=0.0)
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    published: list[tuple[str, str]] = []
    deleted: list[int] = []

    def publish(text, lane):
        published.append((text, lane))
        return 100 + len(published)

    def delete(msg_id, lane):
        deleted.append(msg_id)
        return True

    def tickers():
        # The registry is warmed directly (quiet = 100 tokens).  The label
        # candle jumps +250 (2.5× quiet → label band, NOT the 3× bypass);
        # the refresh candle adds +400 (4× quiet → ≥3× → 5m-level confirm
        # under owner 2026-12-24).  Warm cycles stay flat (zero delta).
        n = arm["n"]
        if n == 13:
            vol = 1_100_000.0 + 250.0
            to = 2_200_000.0 + 500.0
        elif n == 14:
            vol = 1_100_000.0 + 650.0
            to = 2_200_000.0 + 1_300.0
        else:
            vol = 1_100_000.0
            to = 2_200_000.0
        return [{"symbol": "AAAUSDT", "price": 1.23,
                 "volume_24h": vol, "turnover_24h": to}]

    arm = {"n": 0}
    eng = IgnitionEngine(
        ticker_fns={"SPOT": tickers},
        publish=publish,
        delete=delete,
        registry=reg,
        lane_klines={"SPOT": lambda sym, interval, limit: _bars12(1.23)},
        now_fn=lambda: (ts + 23 * 300_000) / 1000,
        sleep_fn=lambda s: None,
    )
    # warm-up 12 calls with 100.0-ish deltas → baseline registers
    for i in range(12):
        eng._scan_5m(ts + i * 300_000)
    # Fresh label: burst arms SILENTLY (owner 2026-12-25) -- code minted
    # in the registry, nothing posted to the channel yet.
    arm["n"] = 13
    eng._scan_5m(ts + 12 * 300_000)
    assert published == []
    label_code = reg._states["AAAUSDT"].label_code  # noqa: SLF001
    assert label_code.startswith("VIVA-VSM-F")
    # New 5m bar in the same window — activity confirms at the 5m level.
    # No label message exists to delete; the confirmation is the first
    # and only card, carrying the SAME minted code.
    arm["n"] = 14
    eng._scan_5m(ts + 13 * 300_000)
    assert deleted == []
    assert len(published) == 1 and published[0][1] == "SPOT"
    confirm_text = published[-1][0]
    assert "VSMS" in confirm_text
    assert "تایید ورود فوری" not in confirm_text  # compact legacy banned
    import re
    m = re.search(r"VIVA-(?:VSM-F|VSMS-P)[1-9]{6}", confirm_text)
    assert m and m.group(0).startswith(("VIVA-VSM-F", "VIVA-VSMS-P"))
    assert label_code in confirm_text


def test_1m_confirm_deletes_label_and_publishes_targets():
    from smart_money.volume_ignite import IgnitionEngine, VolumeIgnitionRegistry
    reg = VolumeIgnitionRegistry(min_window_usd=0.0, min_minute_usd=0.0)
    ts = 1_000_000
    now_ms = 1_700_000

    ticks = {"n": 0}

    def tickers():
        ticks["n"] += 1
        n = ticks["n"]
        if n <= 12:
            vol = 1_000_000.0 + 5_000.0 * n
        else:
            # Label candle: +10k over the quiet +5k → 2× quiet (label band).
            vol = 1_000_000.0 + 5_000.0 * 12 + 10_000.0
        return [{"symbol": "AAAUSDT", "price": 1.23,
                 "volume_24h": vol,
                 "turnover_24h": 2_000_000.0 + 10_000.0 * n}]

    published: list[tuple[str, str]] = []
    deleted: list[int] = []

    def publish(text, lane):
        published.append((text, lane))
        return 100 + len(published)

    def delete(msg_id, lane):
        deleted.append(msg_id)
        return True

    eng = IgnitionEngine(
        ticker_fns={"SPOT": tickers},
        publish=publish,
        delete=delete,
        registry=reg,
        lane_klines={"SPOT": lambda sym, interval, limit: (
            _bars12(1.23) if str(interval) != "1m" else [{
                "open_time_ms": now_ms - 120_000,
                "close_time_ms": now_ms - 61_000,
                "volume_base": 20.0,
                "volume_quote": 100.0,
                "close": 2.5,
            }, {"open_time_ms": now_ms - 60_000,
                 "close_time_ms": now_ms - 1,
                 # ≥1.5× the starter 5m candle (10_000) → owner 2026-12-24
                 # 1m confirm law.
                 "volume_base": 20_000.0,
                 "volume_quote": 80_000.0,
                 "close": 2.5}])},
        lane_deals={"SPOT": lambda sym: []},
        now_fn=lambda: now_ms / 1000,
        sleep_fn=lambda s: None,
    )
    # 12 quiet warm-up cycles → label, then the pump delta
    for i in range(12):
        eng._scan_5m(ts + i * 300_000)
    # 13th cycle registers the fresh 5m delta → label arms silently
    # (owner 2026-12-25: no watch card reaches the channel).
    eng._scan_5m(now_ms)
    assert published == []
    # 1m confirm flow: publishes the confirmation directly (with targets);
    # there is no label message to delete.
    eng._scan_bursts(now_ms)
    confirms = [p for p in published if "تایید" in p[0] or "VSMS" in p[0]]
    assert confirms, "expected 1m confirm"
    assert deleted == []
    last = confirms[-1][0]
    # Full VSMS card: targets ladder (اهداف) instead of compact TP% lines.
    assert "VSMS" in last and "اهداف" in last


def test_golden_badge_and_high_tier():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    # golden tier: 5m ratio 400/100 = 4.0 (base) at label time is NOT golden
    out = reg.observe_5m("AAAUSDT", base_vol=1_000.0, usd_vol=500_000.0,
                        ts_ms=ts + 12 * 300_000)
    assert out is not None and out["ratio"] >= 7.0  # 10× → high tier
    assert reg._tier_for(out["ratio"])[0] == "HIGH"
    p_ratio = reg._tier_for(out["ratio"])[1]
    assert abs(p_ratio - 0.60) < 1e-9


def test_label_codes_prefix_kept():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0, ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0,
                        ts_ms=ts + 12 * 300_000)
    assert out["label_code"].startswith("VIVA-VSM-F")


def test_purity_gate_rejects_non_crypto_rows():
    from smart_money.volume_ignite import IgnitionEngine, VolumeIgnitionRegistry

    reg = VolumeIgnitionRegistry(min_window_usd=0.0, min_minute_usd=0.0)
    published: list[tuple[str, str]] = []
    ts = 1_000_000

    def tickers():
        # warm-up slowly (+5k per cycle) until AAA has 12 quiet bars, then a
        # pump delta (+120k) — NVDA only grows too, but is rejected up front.
        n = len(published) + 1
        return [{"symbol": "NVDAUSDT", "price": 100.0,
                 "volume_24h": 9_000_000.0 + 5_000.0 * n,
                 "turnover_24h": 9_000_000.0 + 5_000.0 * n},
                {"symbol": "AAAUSDT", "price": 1.0,
                 "volume_24h": 1_000_000.0 + 1_000.0 * n,
                 "turnover_24h": 2_000_000.0 + 2_000.0 * n}]

    # publish returns the marker; the actual label count is derived from _prev
    ticks = {"n": 0}

    def ticker_fn():
        ticks["n"] += 1
        if ticks["n"] > 12:
            return [{"symbol": "NVDAUSDT", "price": 100.0,
                     "volume_24h": 9_060_000.0,
                     "turnover_24h": 9_060_000.0},
                    {"symbol": "AAAUSDT", "price": 1.0,
                     "volume_24h": 1_120_000.0,
                     "turnover_24h": 2_240_000.0}]
        return [{"symbol": "NVDAUSDT", "price": 100.0,
                 "volume_24h": 9_000_000.0 + 5_000.0 * ticks["n"],
                 "turnover_24h": 9_000_000.0 + 5_000.0 * ticks["n"]},
                {"symbol": "AAAUSDT", "price": 1.0,
                 "volume_24h": 1_000_000.0 + 1_000.0 * ticks["n"],
                 "turnover_24h": 2_000_000.0 + 2_000.0 * ticks["n"]}]

    eng = IgnitionEngine(
        ticker_fns={"SPOT": ticker_fn},
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
        lane_klines={"SPOT": lambda sym, interval, limit: _bars12(1.0)},
        now_fn=lambda: 1_700_000 / 1000,
        sleep_fn=lambda s: None,
    )
    for i in range(14):
        eng._scan_5m(ts + i * 300_000)
    texts = [t for t, _l in published]
    assert not any("NVDAUSDT" in t for t in texts)
    assert any("AAAUSDT" in t for t in texts)


# ── 2026-12-23: live price + status + completed-count + 60-minute review card ──

def test_label_card_carries_live_price_warning_status_and_completed_count():
    from smart_money.volume_ignite import IgnitionEngine
    text = IgnitionEngine._format_label("AAAUSDT", {
        "price": 1.23, "vol_base": 400.0, "vol_usd": 200_000.0,
        "quiet_base": 100.0, "quiet_usd": 50_000.0, "ratio": 4.0,
        "label_code": "VIVA-HYMY-I0000123", "burst_active": False,
    }, lane="SPOT")
    assert "قیمت لایو" in text and "1.23" in text
    assert "هشدار" in text and "وضعیت:" in text  # confirmed vs warning announcement
    assert "حجم تکمیل‌شده" in text and "4.0" in text


def test_confirm_card_carries_live_price_confirmed_status_and_completed_count():
    from smart_money.volume_ignite import IgnitionEngine
    text = IgnitionEngine._format_confirm("AAAUSDT", {
        "kind": "1m", "base_1m": 48_000.0, "usd_1m": 120_000.0,
        "buy_tokens": 38_400.0, "sell_tokens": 9_600.0, "label_code": "VIVA-HYMY-I0000123",
        "price": 2.5, "ratio": 6.6, "ratio_5m": 6.6, "ratio_1m": 7.2,
    }, lane="SPOT")
    assert "قیمت لایو" in text and "2.5" in text
    assert "تایید" in text and "وضعیت:" in text and "هشدار" not in text
    assert "حجم تکمیل‌شده" in text and "6.6" in text
    assert "38,400" in text and "9,600" in text


def _label_and_growth(reg, ts=1_000_000):
    """Warm a registry into a fresh burst, then return the burst."""
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    # 200/100 = 2× → label + burst (owner 2026-12-24 label band).
    reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=100_000.0,
                   ts_ms=ts + 12 * 300_000)
    return reg._states["AAAUSDT"].burst  # noqa: SLF001


def test_review_card_reposted_when_growth_observed_at_window_end():
    from smart_money.volume_ignite import IgnitionEngine
    reg = _reg()
    ts = 1_000_000
    burst = _label_and_growth(reg, ts)
    # Simulate growth scans directly on the burst (as _scan_bursts would).
    burst.growth_scans = 3
    burst.latest_growth_ratio = 5.2
    burst.last_scan_payload = {
        "kind": "1m", "base_1m": 320.0, "usd_1m": 100_000.0,
        "buy_tokens": 250.0, "sell_tokens": 70.0,
        "ratio": 5.2, "ratio_5m": 5.2, "ratio_1m": 5.2,
        "price": 1.95, "bar_ms": ts + 13 * 300_000,
        "label_code": burst.label_payload["label_code"] if burst.label_payload else "VIVA-HYMY-I0000001",
    }
    burst.confirmed = True
    published = []
    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: []},
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
    )
    eng._burst_lane["AAAUSDT"] = "SPOT"
    eng._post_review_card("AAAUSDT", burst, lane="SPOT")
    # Owner 2026-12-25: the 60-minute review re-post is retired -- the
    # channel sees exactly one card per confirmation and nothing else.
    assert published == []


def test_review_card_never_confirms_when_burst_unconfirmed():
    from smart_money.volume_ignite import IgnitionEngine
    reg = _reg()
    burst = _label_and_growth(reg)
    burst.growth_scans = 2
    burst.latest_growth_ratio = 2.0
    burst.last_scan_payload = {
        "kind": "1m", "base_1m": 200.0, "usd_1m": 40_000.0,
        "buy_tokens": 180.0, "sell_tokens": 20.0,
        "ratio": 2.0, "ratio_5m": 2.0, "ratio_1m": 2.0,
        "price": 1.5, "bar_ms": 0,
        "label_code": burst.label_payload["label_code"] if burst.label_payload else "VIVA-HYMY-I0000001",
    }
    # never confirmed → no confirm card re-posted
    burst.confirmed = False
    published = []
    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: []},
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
    )
    eng._post_review_card("AAAUSDT", burst, lane="SPOT")
    assert published == []  # channel-silent review (owner 2026-12-25)


def test_no_review_card_when_no_growth_at_window_end():
    from smart_money.volume_ignite import IgnitionEngine
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0,
                   ts_ms=ts + 12 * 300_000)
    st = reg._states["AAAUSDT"]  # noqa: SLF001
    burst = st.burst
    st.label_msg_id = 0
    published = []
    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: []},
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
        lane_klines={"SPOT": lambda s, i, n: [{
            "open_time_ms": 60_000, "close_time_ms": 119_999,
            "volume_base": 50.0, "volume_quote": 100.0, "close": 2.0,
        }]},
    )
    # second-minute scan with a QUIET bar (ratio below baseline)
    now_ms = ts + 12 * 300_000 + 61 * 60_000  # window expired
    eng._scan_bursts(now_ms)
    assert published == []  # no growth → no review card
    assert reg.burst_active("AAAUSDT", now_ms=now_ms) is False


def test_review_card_posted_on_expiry_after_growth_scan():
    from smart_money.volume_ignite import IgnitionEngine
    reg = _reg()
    ts = 1_000_000
    burst = _label_and_growth(reg, ts)
    published = []
    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: []},
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
        lane_klines={"SPOT": lambda s, i, n: [{
            "open_time_ms": 60_000, "close_time_ms": 119_999,
            # Growth above the quiet per-minute rate (20) but BELOW 1.5×
            # the starter (300) → growth counts, no confirm (owner 2026-12-24).
            "volume_base": 100.0, "volume_quote": 400.0, "close": 2.5,
        }]},
    )
    # a growth scan runs while the window is still open (5× the quiet rate)
    now_ms = ts + 12 * 300_000 + 30_000
    eng._scan_bursts(now_ms)
    assert burst.growth_scans == 1
    assert burst.latest_growth_ratio > 1.0
    # the scan stayed below 1.5× the starter → no confirm card
    assert not any("تایید" in t for t, _ in published)
    # window expiry -> the review is channel-silent (owner 2026-12-25):
    # no warning re-post, no fabricated confirmation, nothing at all.
    published.clear()
    eng._scan_bursts(ts + 12 * 300_000 + 61 * 60_000)
    assert published == []
    assert reg.burst_active("AAAUSDT", now_ms=ts + 12 * 300_000 + 61 * 60_000) is False


# ── 2026-12-24: 60-scan bypass — direct 5m confirm, no 60-minute burst ──

def test_registry_bypass_mints_code_without_starting_burst():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0,
                         ts_ms=ts + 12 * 300_000, price_usd=1.5, bypass_ok=True)
    assert out is not None and out.get("bypass") is True
    assert out["burst_active"] is False
    assert out["label_code"].startswith("VIVA-VSM-F")
    assert reg._states["AAAUSDT"].burst is None  # NO 60-minute burst started
    assert reg._states["AAAUSDT"].bypass_confirmed_ms == ts + 12 * 300_000
    # Suppression: a second 5m observation inside the window must not re-fire.
    again = reg.observe_5m("AAAUSDT", base_vol=500.0, usd_vol=300_000.0,
                            ts_ms=ts + 13 * 300_000, bypass_ok=True)
    assert again is None or again.get("burst_active") is False


def test_registry_bypass_armed_by_volume_ratio_alone():
    # Owner 2026-12-24 (clarified): the direct-confirm bypass is
    # VOLUME-ONLY — no alignment/net-side/depth input exists anymore.
    # 2× quiet → normal label path; 3× quiet → direct bypass.
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    # 2× → label + burst (below the bypass band).
    out = reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=100_000.0,
                         ts_ms=ts + 12 * 300_000)
    assert out is not None and not out.get("bypass")
    assert reg._states["AAAUSDT"].burst is not None
    # A fresh symbol at exactly 3× → direct bypass with NO alignment input.
    for i in range(12):
        reg.observe_5m("BBBUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    hit = reg.observe_5m("BBBUSDT", base_vol=300.0, usd_vol=150_000.0,
                         ts_ms=ts + 12 * 300_000)
    assert hit is not None and hit.get("bypass") is True
    assert reg._states["BBBUSDT"].burst is None


def test_engine_bypass_publishes_confirm_without_label_or_burst():
    reg = _reg()
    now_ms = 10_000_000_000
    for i in range(12):
        reg.observe_5m("HOTUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=now_ms - (12 - i) * 300_000)
    published = []
    snaps = [
        [{"symbol": "HOTUSDT", "volume_24h": 1_000_000.0,
          "turnover_24h": 2_000_000.0, "price": 1.8,
          "concept_plate": ["Crypto"]}],
        [{"symbol": "HOTUSDT", "volume_24h": 1_120_000.0,
          "turnover_24h": 2_240_000.0, "price": 2.0,
          "concept_plate": ["Crypto"]}],
    ]
    seq = iter(snaps)

    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: next(seq)},
        klines_fn=lambda _s, _i, _n: _bars12(2.0),
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
    )
    # buy-heavy + depth buy-side → alignment passes for the bypass.
    eng._alignment_of = lambda sym, ts: (0.4, True)
    eng._scan_5m(now_ms)            # seeds the 24h-delta chain
    eng._scan_5m(now_ms + 300_000)  # the pump tick
    texts = [t for t, _ in published]
    assert any("تایید" in t for t in texts), texts
    assert not any("هشدار" in t for t in texts), texts  # no label card
    assert reg._states["HOTUSDT"].burst is None          # no 60-minute burst


def test_engine_bypass_suppresses_follow_up_ticks():
    reg = _reg()
    now_ms = 10_000_000_000
    for i in range(12):
        reg.observe_5m("HOTUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=now_ms - (12 - i) * 300_000)
    published = []
    snaps = [
        [{"symbol": "HOTUSDT", "volume_24h": 1_000_000.0,
          "turnover_24h": 2_000_000.0, "price": 1.8,
          "concept_plate": ["Crypto"]}],
        [{"symbol": "HOTUSDT", "volume_24h": 1_120_000.0,
          "turnover_24h": 2_240_000.0, "price": 2.0,
          "concept_plate": ["Crypto"]}],
        [{"symbol": "HOTUSDT", "volume_24h": 1_240_000.0,
          "turnover_24h": 2_480_000.0, "price": 2.2,
          "concept_plate": ["Crypto"]}],
    ]
    seq = iter(snaps)
    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: next(seq)},
        klines_fn=lambda _s, _i, _n: _bars12(2.0),
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
    )
    eng._alignment_of = lambda sym, ts: (0.4, True)
    eng._scan_5m(now_ms)
    eng._scan_5m(now_ms + 300_000)
    eng._scan_5m(now_ms + 600_000)
    confirms = [t for t, _ in published if "تایید" in t]
    labels = [t for t, _ in published if "هشدار" in t]
    # Exactly ONE direct confirmation; the suppression window blocks the rest.
    assert len(confirms) == 1 and not labels


def test_engine_bypass_is_volume_only_ignores_sell_side():
    # Owner 2026-12-24 (clarified): ≥3× quiet completed volume confirms
    # DIRECTLY — volume-only.  Sell-side/ask-heavy alignment no longer
    # blocks the bypass (the old alignment condition is retired).
    reg = _reg()
    now_ms = 10_000_000_000
    for i in range(12):
        reg.observe_5m("HOTUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=now_ms - (12 - i) * 300_000)
    published = []
    snaps = [
        [{"symbol": "HOTUSDT", "volume_24h": 1_000_000.0,
          "turnover_24h": 2_000_000.0, "price": 1.8,
          "concept_plate": ["Crypto"]}],
        [{"symbol": "HOTUSDT", "volume_24h": 1_120_000.0,
          "turnover_24h": 2_240_000.0, "price": 2.0,
          "concept_plate": ["Crypto"]}],
    ]
    seq = iter(snaps)

    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: next(seq)},
        klines_fn=lambda _s, _i, _n: _bars12(2.0),
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
    )
    # Even a hostile book (sell-heavy + ask-heavy) cannot block a volume-
    # only bypass — the monkeypatch proves the scan no longer consults it.
    eng._alignment_of = lambda sym, ts: (-0.4, False)
    eng._scan_5m(now_ms)
    eng._scan_5m(now_ms + 300_000)
    texts = [t for t, _ in published]
    assert any("تایید" in t for t in texts), texts  # direct confirm anyway
    assert not any("هشدار" in t for t in texts), texts  # no label card
    assert reg._states["HOTUSDT"].burst is None


# ── 2026-12-24 clarified law: 1.5× label / 1.5× starter confirm /
# 3× direct-confirm / confirm → back to normal 5m monitoring ────────────

def test_law_label_at_exactly_1_5x():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=150.0, usd_vol=75_000.0,
                         ts_ms=ts + 12 * 300_000)
    assert out is not None and out["ratio"] == 1.5
    assert not out.get("bypass")  # exactly 1.5× labels, never bypasses
    assert reg.burst_active("AAAUSDT", now_ms=ts + 13 * 300_000)


def test_law_confirm_at_exactly_1_5x_starter():
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=300.0, usd_vol=90_000.0,
                       ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=500.0, usd_vol=150_000.0,
                   ts_ms=ts + 12 * 300_000)  # starter = 500
    hit = reg.burst_tick("AAAUSDT", base_1m=750.0, usd_1m=60_000.0,
                         ts_ms=ts + 13 * 300_000)
    assert hit is not None and hit["ratio_1m"] == 1.5


def test_law_confirm_returns_to_normal_5m_monitoring():
    # After a confirm the burst is cleared and NO re-label fires for the
    # rest of the hour (owner: «بعد از تایید، برگرد به حالت عادی
    # مانیتورینگ کندل ۵ دقیقه»).
    reg = _reg()
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=100_000.0,
                   ts_ms=ts + 12 * 300_000)
    hit = reg.burst_tick("AAAUSDT", base_1m=400.0, usd_1m=60_000.0,
                         ts_ms=ts + 13 * 300_000)
    assert hit is not None
    assert reg._states["AAAUSDT"].burst is None  # cleared on confirm
    # Within the hour a fresh ≥1.5× 5m candle must NOT re-label.
    blocked = reg.observe_5m("AAAUSDT", base_vol=500.0, usd_vol=250_000.0,
                             ts_ms=ts + 14 * 300_000)
    assert blocked is None
    # After the lockout (61 min past the CONFIRM) a fresh label mints a
    # new code.
    fresh = reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=100_000.0,
                           ts_ms=ts + 13 * 300_000 + 61 * 60_000)
    assert fresh is not None and fresh["burst_active"] is False


# ── 2026-12-24: charts at the START of every card ──

def test_label_is_channel_silent_no_chart_no_text():
    from smart_money.volume_ignite import IgnitionEngine
    reg = _reg()
    now = 10_000_000_000
    sent = []
    charts = []

    def klines(sym, interval, limit):
        # Owner 2026-12-25: cards carry ALBROX charts only.  The ALBROX
        # frame builder needs >=40 closed bars per timeframe, spaced by
        # the requested interval -- serve a clean uptrend for every TF.
        step = {"5m": 300_000, "1m": 60_000, "30m": 1_800_000,
                "1h": 3_600_000, "4h": 14_400_000,
                "1d": 86_400_000}.get(str(interval), 300_000)
        rows = []
        for i in range(60):
            ts = now - (60 - i) * step
            rows.append({
                "open_time_ms": ts, "close_time_ms": ts + step - 1,
                "open": 1.0 + i * 0.02, "high": 1.05 + i * 0.02,
                "low": 0.95 + i * 0.02,
                "close": 1.0 + i * 0.02 + 0.01,
                "volume_base": 50.0, "volume_quote": 100.0,
            })
        return rows

    def publish(text, lane):
        sent.append((text, lane))
        return 50 + len(sent)

    def chart_publish(png, caption, text, lane):
        charts.append((png, caption, lane))
        return 900, 901  # (chart_id, text_id)

    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: []},
        klines_fn=klines,
        publish=publish,
        chart_publish=chart_publish,
        registry=reg,
    )
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=now - (12 - i) * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=400.0, usd_vol=200_000.0,
                        ts_ms=now, price_usd=1.5)
    assert out is not None
    eng._on_label("AAAUSDT", out, lane="SPOT")
    # Owner 2026-12-25: the label publishes NOTHING -- no chart, no text.
    # The ALBROX chart rides the confirmation card only.
    assert charts == [] and sent == []
    assert reg._states["AAAUSDT"].label_chart_id == 0
    assert reg._states["AAAUSDT"].label_msg_id == 0
    # ratio 4.0 >= 3x bypass band: code minted, no burst window needed.
    assert reg._states["AAAUSDT"].label_code.startswith("VIVA-VSM-F")


def test_confirm_deletes_chart_and_text_label_messages():
    from smart_money.volume_ignite import IgnitionEngine
    reg = _reg()
    now = 10_000_000_000
    deleted = []
    published = []

    def publish(text, lane):
        published.append(text)
        return 60

    def delete(msg_id, lane):
        deleted.append((msg_id, lane))
        return True

    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: []},
        publish=publish,
        delete=delete,
        registry=reg,
    )
    from smart_money.volume_ignite import _SymbolState
    reg._states["AAAUSDT"] = _SymbolState(label_msg_id=901, label_chart_id=900)
    eng._confirm("AAAUSDT", {"label_code": "VIVA-HYMY-IAAA001", "kind": "5m",
                             "base_1m": 0.0, "usd_1m": 0.0, "buy_tokens": 0.0,
                             "sell_tokens": 0.0, "price": 1.5, "ratio": 4.0},
                 lane="SPOT")
    assert (900, "SPOT") in deleted and (901, "SPOT") in deleted


# ── 2026-12-18: junk-card block ─────────────────────────────────────────

def test_junk_tokens_never_label():
    # Owner 2026-12-18: meme/low-credibility/wrapped tokens must never reach
    # the SPOT channel — the old gate let DOGELONMARS/SOXLG/ETHW/LUNC through.
    reg = _reg()
    snap1 = [{"symbol": "LUNCUSDT", "volume_24h": 40_000.0,
              "turnover_24h": 40_000.0, "concept_plate": ["meme"]},
             {"symbol": "ZECUSDT", "volume_24h": 1_000_000.0,
              "turnover_24h": 1_000_000.0}]
    snap2 = [{"symbol": "LUNCUSDT", "volume_24h": 400_000.0,
              "turnover_24h": 400_000.0, "concept_plate": ["meme"]},
             {"symbol": "ZECUSDT", "volume_24h": 1_200_000.0,
              "turnover_24h": 1_200_000.0}]
    seq = iter([snap1, snap2])

    def tickers():
        return next(seq)

    published = []
    eng = IgnitionEngine(
        ticker_fns={"SPOT": tickers},
        klines_fn=lambda _s, _i, _n: [{"ts_ms": 1_000_000, "close_time_ms": 1_059_000,
                                       "vol_base": 20.0, "vol_usd": 40.0}] * 40,
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
    )
    eng._scan_5m(1_000_000)
    eng._scan_5m(2_000_000)
    assert published == []


def test_unconditional_dollar_floor_blocks_tiny_quiet_baseline():
    # Owner 2026-12-18: a quiet baseline of $15/bar must never let a $1,578
    # card through as "×106" — the floor applies unconditionally.
    reg = VolumeIgnitionRegistry(min_window_usd=30_000.0, min_minute_usd=0.0)
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=0.5, usd_vol=15.0, ts_ms=ts + i * 300_000)
    assert reg.observe_5m("AAAUSDT", base_vol=53.0, usd_vol=1_578.0,
                         ts_ms=ts + 12 * 300_000) is None


def test_junk_plates_never_label():
    # Meme/fan/assess plates must be rejected even if the base name passes.
    reg = _reg()
    snap1 = [{"symbol": "AAAMEMEUSDT", "volume_24h": 100_000.0,
              "turnover_24h": 100_000.0, "concept_plate": ["meme"]}]
    snap2 = [{"symbol": "AAAMEMEUSDT", "volume_24h": 400_000.0,
              "turnover_24h": 400_000.0, "concept_plate": ["meme"]}]
    seq = iter([snap1, snap2])

    def tickers():
        return next(seq)

    published = []
    eng = IgnitionEngine(
        ticker_fns={"SPOT": tickers},
        klines_fn=lambda _s, _i, _n: [{"ts_ms": 1_000_000, "close_time_ms": 1_059_000,
                                       "vol_base": 20.0, "vol_usd": 40.0}] * 40,
        publish=lambda text, lane: published.append((text, lane)),
        registry=reg,
    )
    eng._scan_5m(1_000_000)
    eng._scan_5m(2_000_000)
    assert published == []


def test_token_usd_unit_separation_yec_regression():
    """Owner 2026-12-24 — ZEC: a row carrying base tokens (volume_base) +
    quote USD (quote_volume) must keep its units.  A row missing the token
    keys must NOT report a USD number as base tokens (no cross-unit fallback).
    """
    from smart_money.volume_ignite import _row_token_24h, _row_usd_24h

    ourbit_row = {
        "symbol": "ZECUSDT",
        "volume_base": 651_234.0,   # base tokens
        "volume_quote": 78_000.0,   # USD
    }
    assert _row_token_24h(ourbit_row) == 651_234.0
    assert _row_usd_24h(ourbit_row, 651_234.0) == 78_000.0

    # token-less row: USD-only fields must never leak into the token read
    usd_only_row = {
        "symbol": "ZECUSDT",
        "quote_volume": 78_000.0,
        "turnover_24h": 78_000.0,
    }
    assert _row_token_24h(usd_only_row) == 0.0
    assert _row_usd_24h(usd_only_row, 0.0) == 78_000.0

    # token-only row: USD read must not fall back to the token amount
    token_only_row = {"symbol": "ZECUSDT", "volume_base": 651_234.0}
    assert _row_token_24h(token_only_row) == 651_234.0
    assert _row_usd_24h(token_only_row, 651_234.0) == 0.0
