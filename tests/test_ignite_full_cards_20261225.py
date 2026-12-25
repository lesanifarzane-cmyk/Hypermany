"""Owner 2026-12-25: ignite LABEL/WATCH and REVIEW cards are retired.

Only a CONFIRMATION publishes -- and it publishes the owner's FULL card
(VSM reference format for the futures lane, the VSMS mirror for spot),
built from real lane data.  Hermetic: every venue/network seam the
formatters touch is monkeypatched to honest-empty.
"""
from __future__ import annotations

import pytest

from smart_money.volume_ignite import IgnitionEngine, VolumeIgnitionRegistry

NOW_MS = 1_800_000_000_000


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    import data.ourbit as ob
    import data.ourbit_spot as ob_spot
    import data.venue_fallback as vf
    import smart_money.card_text as ct
    import smart_money.completed_volume as cv

    monkeypatch.setattr(vf, "_binance_futures_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines_vision", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_bitget_spot_klines", lambda *a, **k: None)
    monkeypatch.setattr(ob, "get_ourbit_tickers", lambda use_cache=True: [])
    # Owner 2026-12-26: REAL volume evidence must exist for a confirm to
    # publish -- fixtures now supply a siding net split + readable books
    # (spot book around the 4.48 test price; futures book around 0.0455).
    monkeypatch.setattr(ob_spot, "get_ourbit_spot_depth",
                        lambda sym, **k: {
                            "bids": [(4.45, 1000.0), (4.42, 1000.0)],
                            "asks": [(4.52, 1000.0), (4.55, 1000.0)]})
    monkeypatch.setattr(ct, "fetch_live_price",
                        lambda sym, fallback=0.0: float(fallback or 0.0))
    monkeypatch.setattr(cv, "completed_volume_section", lambda *a, **k: "")
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: {
        "buy_usd": 70_000.0, "sell_usd": 30_000.0, "net_usd": 40_000.0,
        "buy_share": 0.7, "source": "binance_spot_vision"})
    import smart_money.flow_engine as _fe
    monkeypatch.setattr(_fe, "fetch_flow_depth", lambda s, **k: {
        "bids": [(0.045, 1_000_000.0), (0.044, 1_000_000.0)],
        "asks": [(0.046, 1_000_000.0), (0.047, 1_000_000.0)]})
    monkeypatch.setattr(cv, "executed_flow_summary", lambda *a, **k: None)


def _bars(px0=100.0, step_px=0.1, vol_q=10_000.0, taker_frac=0.75):
    bars = []
    slot = NOW_MS - (NOW_MS % 300_000)
    for i in range(60):
        ts = slot - (59 - i) * 300_000
        o = px0 + i * step_px
        c = o + step_px * 0.5
        spike = i >= 57
        bars.append({
            "open_time_ms": ts, "close_time_ms": ts + 299_999,
            "open": o, "high": c + step_px * 0.4, "low": o - step_px * 0.4,
            "close": c,
            "volume_base": (vol_q * 6 if spike else vol_q) / c,
            "volume_quote": vol_q * 6 if spike else vol_q,
            "taker_buy_quote": (vol_q * 6 * taker_frac if spike
                                else vol_q * taker_frac),
        })
    return bars


def _engine(klines_bars):
    sent, charts = [], []

    def kl(sym, interval, limit):
        return list(klines_bars[-int(limit):])

    def publish(text, lane):
        sent.append((text, lane))
        return 777

    def chart_publish(png, title, text, lane):
        charts.append((png, title, text, lane))
        return 880, 881

    eng = IgnitionEngine(
        ticker_fns={"VSM": lambda: [], "SPOT": lambda: []},
        lane_klines={"VSM": kl, "SPOT": kl},
        lane_deals={"VSM": lambda s: [], "SPOT": lambda s: []},
        publish=publish, chart_publish=chart_publish,
        registry=VolumeIgnitionRegistry(min_window_usd=0.0,
                                        min_minute_usd=0.0),
        now_fn=lambda: NOW_MS / 1000.0,
    )
    return eng, sent, charts


def _one_message(sent, charts):
    texts = [t for t, _l in sent] + [c[2] for c in charts]
    assert len(texts) == 1, f"expected exactly one card, got {len(texts)}"
    return texts[0]


def test_vsm_ignite_confirm_is_full_owner_card():
    eng, sent, charts = _engine(_bars(px0=0.045, step_px=0.0002,
                                      vol_q=5_000.0))
    eng._burst_lane["POWRUSDT"] = "VSM"
    eng._confirm("POWRUSDT", {
        "kind": "1m", "label_code": "VIVA-HYMY-IPOW001", "price": 0.0455,
        "ratio": 4.0, "ratio_5m": 4.0, "ratio_1m": 2.0,
        "vol_base": 714_718.0, "vol_usd": 32_569.0,
        "base_1m": 200_000.0, "usd_1m": 9_100.0,
        "buy_tokens": 150_000.0, "sell_tokens": 50_000.0,
        "bar_ms": NOW_MS - 60_000,
    }, lane="VSM")
    text = _one_message(sent, charts)
    # the owner's exact card skeleton
    assert "VSM · جریان سفارشات فیوچرز" in text
    assert "جریان اجرایی (انجام‌شده)" in text
    assert "دفتر سفارشات" in text
    assert "کیفیت بازار" in text
    assert "ساختار البروکس" in text
    assert "ابزار ورود و خروج" in text
    assert "دلایل" in text
    assert "مدیریت سرمایه (کراس)" in text
    assert "VIVA-HYMY-IPOW001" in text
    assert "VIVA-MON-1D" in text
    # retired surfaces must be gone
    assert "هشدار حجم تکمیل‌شده" not in text
    assert "مرور ۶۰ دقیقه" not in text
    assert "حالت بررسی دقیقه‌ای" not in text


def test_spot_ignite_confirm_is_full_vsms_card():
    eng, sent, charts = _engine(_bars(px0=4.40, step_px=0.01,
                                      vol_q=50_000.0))
    eng._burst_lane["UNIUSDT"] = "SPOT"
    eng._confirm("UNIUSDT", {
        "kind": "5m", "label_code": "VIVA-HYMY-IUNI008", "price": 4.48,
        "ratio": 3.5, "ratio_5m": 3.5, "ratio_1m": 0.0,
        "vol_base": 15_387.0, "vol_usd": 68_973.0,
        "base_1m": 0.0, "usd_1m": 0.0,
        "buy_tokens": 0.0, "sell_tokens": 0.0,
        "bar_ms": NOW_MS - 300_000,
    }, lane="SPOT")
    text = _one_message(sent, charts)
    assert "VSMS · جریان سفارشات اسپات" in text
    assert "جریان اجرایی (انجام‌شده)" in text
    assert "ساختار البروکس" in text
    assert "ابزار ورود و خروج" in text
    assert "مدیریت سرمایه (اسپات)" in text
    assert "VIVA-HYMY-IUNI008" in text
    assert "هشدار حجم تکمیل‌شده" not in text
    assert "مرور ۶۰ دقیقه" not in text


def test_label_and_review_publish_nothing():
    eng, sent, charts = _engine(_bars())
    reg = eng.registry
    ts = NOW_MS - 13 * 300_000
    for i in range(12):
        reg.observe_5m("AAAUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    out = reg.observe_5m("AAAUSDT", base_vol=200.0, usd_vol=100_000.0,
                         ts_ms=ts + 12 * 300_000, price_usd=100.0)
    assert out is not None and not out.get("bypass")
    eng._on_label("AAAUSDT", out, lane="VSM")
    assert sent == [] and charts == []          # watch arming is silent
    burst = reg._states["AAAUSDT"].burst        # noqa: SLF001
    assert burst is not None
    burst.growth_scans = 3
    burst.confirmed = True
    eng._post_review_card("AAAUSDT", burst, lane="VSM")
    assert sent == [] and charts == []          # review re-post retired


def test_build_ignite_signal_metrics_no_gates():
    from smart_money.flow_engine import build_ignite_flow_signal
    bars = _bars(px0=100.0, step_px=0.1, vol_q=10_000.0, taker_frac=0.8)
    sig = build_ignite_flow_signal(
        "TEST", bars, direction="LONG", price=bars[-1]["close"],
        now_ms=NOW_MS,
        payload={"kind": "1m", "ratio_5m": 3.2, "ratio_1m": 1.8,
                 "vol_base": 1_000.0, "vol_usd": 105_000.0,
                 "base_1m": 400.0, "usd_1m": 42_000.0})
    assert sig["direction"] == "LONG" and sig["lane"] == "ACCUM_FLOW"
    assert sig["buy_share_15m"] == pytest.approx(0.8, abs=0.01)
    assert sig["executed_buy_15m_usd"] > 0 and sig["depth_unknown"] is True
    assert sig["mm"]["entry"] == pytest.approx(bars[-1]["close"])
    assert sig["zone_top"] > 0 and sig["low_10h"] > 0
    joined = "\n".join(sig["reasons"])
    assert "حجم تکمیل‌شده ۵ دقیقه" in joined and "×3.2" in joined
    assert "حجم تکمیل‌شده ۱ دقیقه" in joined and "×1.8" in joined


def test_build_ignite_signal_impure_bars_honest_no_side():
    from smart_money.flow_engine import build_ignite_flow_signal
    bars = _bars(px0=100.0, step_px=-0.1, vol_q=10_000.0)
    for b in bars:
        b["taker_buy_quote"] = 0.0
    bars[-1]["close"] = bars[-1]["open"] - 0.5     # down candle
    sig = build_ignite_flow_signal(
        "TEST", bars, price=bars[-1]["close"], now_ms=NOW_MS,
        payload={"kind": "5m", "ratio": 3.4,
                 "vol_base": 500.0, "vol_usd": 50_000.0})
    # no pure split anywhere (venue fns monkeypatched empty): direction
    # falls back to the candle, executed numbers stay zero -- never a
    # fabricated 100% side.
    assert sig["executed_buy_15m_usd"] == 0.0
    assert sig["direction"] == "SHORT" and sig["lane"] == "DISTRIB_FLOW"
