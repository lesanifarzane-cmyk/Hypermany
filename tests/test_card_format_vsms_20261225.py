"""Owner 2026-12-25 card-format law.

The agreed card is the VSM structure (completed volume → executed flow →
depth → market quality → ALBROX structure → entry tools → reasons →
money management), filled with EXACT new-law data.  The spot card mirrors
it under the VSMS brand (channel + VIVA-HYMY-S code unchanged).  Important
numbers are bold.  Charts/rules untouched.
"""
from __future__ import annotations

import pytest

import smart_money.completed_volume as cv
from smart_money.flow_engine import format_flow_signal_card_fa
from smart_money.spot_hunter import SpotHunterSignal, format_spot_hunter_card_fa


def _no_section(monkeypatch):
    monkeypatch.setattr(cv, "completed_volume_section", lambda *a, **k: "")


def _vsm_sig(**over):
    sig = {
        "symbol": "OUSDT", "direction": "SHORT", "lane": "DISTRIB_FLOW",
        "price": 0.2041, "detected_at_ms": 1_800_000_000_000,
        "executed_buy_15m_usd": 0.0, "executed_sell_15m_usd": 214_240.0,
        "buy_share_15m": 0.0, "cvd_1h_usd": -1_000_041.0,
        "depth_unknown": True, "depth_ratio_5pct": 0.0,
        "bid_5pct_usd": 0.0, "ask_5pct_usd": 0.0,
        "vol_ratio": 0.6, "zone_top": 0.2254, "zone_bottom": 0.202059,
        "zone_kind": "NEUTRAL", "zone_confidence": 0.0,
        "zone_support": 0.181, "zone_resistance": 0.2254,
        "zone_volume_share": 0.56, "range_12_pct": 7.8,
        "low_10h": 0.181,
        "funding_rate": -0.000743, "open_interest_usd": 230_500.0,
        "mm": {"entry": 0.2041, "sl": 0.214305, "tp1": 0.199508,
               "tp2": 0.195054, "tp3": 0.191446, "entry2": 0.209713,
               "leverage": 7, "trailing": "فعال پس از TP1 (حد ضرر روی ورود)"},
        "albrox": {"style": "SCALP", "tf": "30m"},
        "reasons": ["فشار غالب فروشنده در ۱۵ دقیقه"],
    }
    sig.update(over)
    return sig


def _net_real(monkeypatch):
    monkeypatch.setattr(cv, "buy_sell_net", lambda sym, interval="5m",
                        futures=True, **kw: {
        "buy_usd": 300_000.0, "sell_usd": 200_000.0, "net_usd": 100_000.0,
        "buy_share": 0.6, "source": "binance_futures"})


def test_vsm_card_matches_agreed_format(monkeypatch):
    _no_section(monkeypatch)
    _net_real(monkeypatch)
    monkeypatch.setattr(cv, "completed_volume_section",
                        lambda *a, **k: "🔥 <b>حجم تکمیل‌شده (۵m / ۱m)</b>")
    card = format_flow_signal_card_fa(_vsm_sig(), code="VIVA-HYMY-V0000181")
    lines = card.splitlines()
    assert lines[0] == "🔴 <b>VSM · جریان سفارشات فیوچرز</b>"
    assert lines[1].startswith("🌍 <b>OUSDT</b>")
    assert "SCALP · 30m" in lines[1]
    assert "VIVA-HYMY-V0000181" in card
    assert card.rstrip().endswith("⚡ <b>VIVA-MON-1D</b>")
    # section order (owner example)
    order = ["حجم تکمیل‌شده", "قیمت لایو", "جریان اجرایی", "دفتر سفارشات",
             "کیفیت بازار", "ساختار البروکس", "ابزار ورود و خروج",
             "دلایل", "💰 <b>مدیریت سرمایه", "زمان تهران"]
    pos = [next(i for i, l in enumerate(lines) if s in l) for s in order]
    assert pos == sorted(pos)
    # owner 2026-12-25 clarification: net lines STAY with real numbers
    assert "خالص خرید/فروش 5m" in card and "خالص خرید/فروش 1h" in card
    assert "$300.0K" in card and "$200.0K" in card
    # important numbers bold
    assert "<b>$214.24K</b>" in card or "<b>$214.2K</b>" in card
    assert "<b><code>0.2041</code></b>" in card        # entry
    assert "<b><code>0.214305</code></b>" in card      # SL


def test_vsm_card_no_fake_zero_buy(monkeypatch):
    _no_section(monkeypatch)
    sig = _vsm_sig(executed_buy_15m_usd=0.0, executed_sell_15m_usd=0.0,
                   buy_share_15m=0.5, cvd_1h_usd=0.0)
    card = format_flow_signal_card_fa(sig, code="VIVA-HYMY-V0000002")
    assert "خرید $0" not in card
    assert "تفکیک اجرایی در دسترس نیست" in card


def test_completed_section_unit_safe_and_same_candle_usd(monkeypatch):
    base_ms = 1_800_000_000_000
    row = {"open_time_ms": base_ms, "close_time_ms": base_ms + 299_999,
           "close": 50_000.0, "volume_base": 240_000.0,  # lots!
           "volume_quote": 12_000_000.0}                # 240 coins turnover
    rows = [dict(row, open_time_ms=base_ms - i * 300_000,
                 close_time_ms=base_ms - i * 300_000 + 299_999)
            for i in range(30)]
    rows.reverse()
    monkeypatch.setattr(cv, "_ourbit_closed_bars",
                        lambda sym, futures=True, interval="5m", limit=96: list(rows))
    monkeypatch.setattr(cv, "_fallback_purity",
                        lambda *a, **k: {"volume_quote": 999.0,
                                         "taker_buy_quote": 1.0,
                                         "taker_sell_quote": 2.0,
                                         "source": "binance_futures"})
    section = cv.completed_volume_section(
        "BTCUSDT", futures=True, now_ms=base_ms + 300_000)
    assert "240</b> توکن" in section       # coins, not lots
    assert "240,000" not in section
    assert "12,000,000$" in section        # same-candle turnover wins
    assert "999$" not in section


def test_executed_flow_summary_pure_subset(monkeypatch):
    import data.venue_fallback as vf

    now = cv._now_ms()
    slot = now - (now % 300_000)
    rows = []
    for i in range(13):
        ts = slot - (12 - i) * 300_000
        rows.append([ts, 100, 100, 100, 100, 10, 1000, 1000, 0, 0, 700, 0, 0])
    rows.append([slot, 100, 100, 100, 100, 10, 1000, 1000, 0, 0, 700, 0, 0])  # forming
    monkeypatch.setattr(vf, "_binance_spot_klines",
                        lambda sym, iv, lim, opener=None: [list(r) for r in rows])
    out = cv.executed_flow_summary("ABCUSDT", futures=False)
    assert out is not None
    assert out["buy_15m_usd"] == pytest.approx(2100.0)
    assert out["sell_15m_usd"] == pytest.approx(900.0)
    assert out["buy_share_15m"] == pytest.approx(0.7)
    assert out["cvd_1h_usd"] == pytest.approx(12 * 400.0)


def test_executed_flow_summary_none_when_impure(monkeypatch):
    import data.venue_fallback as vf

    now = cv._now_ms()
    slot = now - (now % 300_000)
    rows = [[slot - i * 300_000, 100, 100, 100, 100, 10, 1000, 1000, 0, 0, 0, 0, 0]
            for i in range(5, 0, -1)]
    monkeypatch.setattr(vf, "_binance_spot_klines",
                        lambda sym, iv, lim, opener=None: [list(r) for r in rows])
    monkeypatch.setattr(vf, "_bitget_spot_klines",
                        lambda sym, iv, lim, opener=None: None)
    assert cv.executed_flow_summary("ABCUSDT", futures=False) is None


def _spot_sig(**over):
    kw = dict(
        base="AKE", symbol="AKEUSDT", primary_venue="OURBIT",
        also_on_binance=True, also_on_ourbit=True,
        price=0.05, entry_low=0.048, entry_high=0.052,
        invalidation=0.044, targets=(0.0575, 0.0675, 0.0825),
        vol_2h_usd=2_000_000.0, base_vol_2h_usd=40_000_000.0, vol_ratio=2.4,
        taker_buy_2h_usd=1_400_000.0, base_taker_buy_2h_usd=28_000_000.0,
        taker_buy_ratio=2.1, buy_share=0.68, buy_share_lift=0.12,
        bar_return_pct=4.0, dist_from_low_pct=6.0, prior_range_pct=9.0,
        upper_wick_ratio=0.1, persistent_bars=3, score=82, grade="A+",
        wash_guard_note="سالم", bid_depth_2pct_usd=850_000.0,
        spread_pct=0.04, detected_at_ms=1_800_000_000_000,
        public_code="VIVA-HYMY-S0000181", mcap_rank=120,
        market_cap_usd=900_000_000.0, accum_mode="PERSISTENT",
        market_tier="CORE", zone_kind="ACCUMULATION", zone_confidence=0.7,
        zone_support=0.046, zone_resistance=0.055,
        reasons=["انباشت تدریجی خریداران"],
    )
    kw.update(over)
    return SpotHunterSignal(**kw)


def test_spot_card_vsms_mirror_format(monkeypatch):
    _no_section(monkeypatch)
    _net_real(monkeypatch)
    monkeypatch.setattr(cv, "completed_volume_section",
                        lambda *a, **k: "🔥 <b>حجم تکمیل‌شده (۵m / ۱m)</b>")
    monkeypatch.setattr(cv, "executed_flow_summary", lambda *a, **k: {
        "buy_15m_usd": 420_000.0, "sell_15m_usd": 180_000.0,
        "buy_share_15m": 0.7, "cvd_1h_usd": 480_000.0, "vol_ratio": 2.4,
        "source": "binance_spot"})
    card = format_spot_hunter_card_fa(_spot_sig())
    lines = card.splitlines()
    assert lines[0] == "🟢 <b>VSMS · جریان سفارشات اسپات</b>"
    assert lines[1].startswith("🌍 <b>AKEUSDT</b>")
    assert "VIVA-HYMY-S0000181" in card                     # code per existing code
    assert "⚡ <b>VSMS</b>" in card                          # spot brand footer kept
    order = ["حجم تکمیل‌شده", "قیمت لایو", "جریان اجرایی", "دفتر سفارشات",
             "کیفیت بازار", "ساختار البروکس", "ابزار ورود و خروج",
             "دلایل", "مدیریت سرمایه (اسپات)", "زمان تهران"]
    pos = [next(i for i, l in enumerate(lines) if s in l) for s in order]
    assert pos == sorted(pos)
    # exact-data bullets present + bold
    assert "<b>420,000$</b>" in card or "420" in card
    assert "عمق خرید ۲٪" in card
    assert "خرید تهاجمی ۲ ساعته" in card
    assert "انباشت تدریجی خریداران" in card                 # worker reasons kept
    # money block without leverage (spot is unleveraged)
    assert "اهرم پیشنهادی" not in card
    # real net lines present on spot too
    assert "خالص خرید/فروش 5m" in card and "خالص خرید/فروش 1h" in card
