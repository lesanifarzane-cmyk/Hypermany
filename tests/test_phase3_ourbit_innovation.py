"""Phase 3 tests: Ourbit Innovation Zone monitor, exclusivity, timers, spikes."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from smart_money.ourbit_innovation import (
    OurbitInnovationConfig,
    OurbitInnovationWorker,
    check_ourbit_exclusivity,
    classify_notice,
    compute_tehran_hour_stats,
    detect_15m_volume_spike,
    format_innovation_invalidation_card,
    format_innovation_listing_card,
    format_innovation_spike_card,
    parse_listedon_ticker_html,
    parse_ourbit_listing_article,
)


def test_classify_notice_and_article_parsing():
    assert classify_notice("Ourbit Will List Agency (AGENC) in Innovation Zone") == ("LISTING", ["AGENC"])
    assert classify_notice("Initial Listing: UBO/USDT Spot Trading") == ("LISTING", ["UBO"])
    assert classify_notice("Ourbit Will Delist OLDX (OLDX) Spot Trading Pair") == ("DELIST", ["OLDX"])
    # Ignore futures & tokenized stocks!
    assert classify_notice("Ourbit Will List BTCUSDT Perpetual Futures") == ("OTHER", [])
    assert classify_notice("Ourbit Will List McDonald's Ondo (MCDON) in Stock Zone") == ("OTHER", [])
    assert classify_notice("Scheduled System Maintenance Notice") == ("OTHER", [])

    html_doc = """
    <article>
      <h1>Ourbit Will List Agency (AGENC) in the Innovation Zone</h1>
      <p>Trading pairs: AGENC/USDT</p>
      <p>Deposit: 2026-12-16 11:00 (UTC)</p>
      <p>Trading for AGENC/USDT: 2026-12-16 13:40 (UTC)</p>
      <p>Withdrawal: 2026-12-17 13:40 (UTC)</p>
      <p>Contract Address (SOL): 9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin</p>
    </article>
    """
    parsed = parse_ourbit_listing_article(html_doc, base="AGENC")
    assert parsed["is_innovation_zone"] is True
    assert parsed["trading_time_ms"] == int(datetime(2026, 12, 16, 13, 40, tzinfo=timezone.utc).timestamp() * 1000)
    assert parsed["deposit_time_ms"] == int(datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc).timestamp() * 1000)
    assert parsed["contract_chain"] == "SOL"
    assert parsed["contract_address"].startswith("9xQeWvG8")


def test_listedon_exclusivity_parsing():
    pmm_html = """
    <h2>Where to Trade PMM Now</h2>
    <div>1 exchange: Ourbit — PMM/USDT</div>
    <h2>Traded Before</h2>
    <div>MEXC (delisted)</div>
    """
    p_pmm = parse_listedon_ticker_html(pmm_html)
    assert p_pmm["found"] is True
    assert p_pmm["active_exchanges"] == ["Ourbit"]
    assert p_pmm["prior_exchanges"] == ["MEXC"]

    ex_pmm = check_ourbit_exclusivity(
        "PMM", binance_bases=set(), mexc_bases=set(),
        listedon_fetcher=lambda _b: (200, pmm_html),
    )
    assert ex_pmm["status"] == "EXCLUSIVE"
    assert ex_pmm["prior_exchanges"] == ["MEXC"]

    agenc_html = """
    <h2>Where to Trade AGENC Now</h2>
    <div>2 exchanges: MEXC, Ourbit, plus BingX Futures, MEXC Futures</div>
    <h2>Traded Before</h2>
    <div>BitMart, LBank</div>
    """
    ex_ag = check_ourbit_exclusivity(
        "AGENC", binance_bases=set(), mexc_bases={"AGENC"},
        listedon_fetcher=lambda _b: (200, agenc_html),
    )
    assert ex_ag["status"] == "MULTI_EXCHANGE"
    assert "MEXC" in ex_ag["other_exchanges"]
    assert any("BingX" in e for e in ex_ag["other_exchanges"])

    # Brand-new pre-listing (404 on listedon, not on Binance/MEXC) -> PENDING_VERIFY.
    ex_new = check_ourbit_exclusivity(
        "BRANDNEW", binance_bases=set(), mexc_bases=set(),
        listedon_fetcher=lambda _b: (404, ""),
    )
    assert ex_new["status"] == "PENDING_VERIFY"


def test_15m_bottom_accum_and_top_dump_and_hour_stats():
    t0 = 1_797_300_000_000
    bars = []
    for i in range(20):
        bars.append({
            "open_time_ms": t0 + i * 900_000,
            "close_time_ms": t0 + (i + 1) * 900_000 - 1,
            "open": 0.010, "high": 0.0105, "low": 0.0098, "close": 0.010,
            "volume_quote": 2_000.0,
        })
    # Bottom accumulation bar (5x vol, green, near low, well below 24h high 0.018).
    bars.append({
        "open_time_ms": t0 + 20 * 900_000,
        "close_time_ms": t0 + 21 * 900_000 - 1,
        "open": 0.010, "high": 0.0109, "low": 0.0099, "close": 0.0108,
        "volume_quote": 12_000.0,
    })
    sp = detect_15m_volume_spike(bars, now_ms=t0 + 21 * 900_000 + 1000, high_24h=0.018, low_24h=0.0095)
    assert sp is not None and sp["kind"] == "BOTTOM_ACCUM" and sp["vol_ratio"] == pytest.approx(6.0)

    # Top dump bar (near 24h high 0.011, sharp red bar + huge volume).
    bars[-1] = {
        "open_time_ms": t0 + 20 * 900_000,
        "close_time_ms": t0 + 21 * 900_000 - 1,
        "open": 0.0108, "high": 0.0110, "low": 0.0100, "close": 0.0101,
        "volume_quote": 15_000.0,
    }
    sp_d = detect_15m_volume_spike(bars, now_ms=t0 + 21 * 900_000 + 1000, high_24h=0.0110, low_24h=0.0080)
    assert sp_d is not None and sp_d["kind"] == "TOP_DUMP"

    # Hour stats
    h_bars = []
    for i in range(48):
        ret = 1.05 if (i % 24 == 10) else (0.95 if (i % 24 == 20) else 1.0)
        h_bars.append({"open_time_ms": t0 + i * 3_600_000, "open": 1.0, "close": ret})
    hs = compute_tehran_hour_stats(h_bars)
    assert len(hs["pump_hours"]) >= 1 and len(hs["dump_hours"]) >= 1


def test_innovation_worker_lifecycle_timer_exclusivity_drop_and_delist():
    now0 = int(datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
    open_ms = int(datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    kv = {}
    sent = []
    listedon_state = {
        "UBO": (404, ""),
        "CORA": (200, "Where to Trade CORA Now: LBank, Ourbit"),
    }
    notices = [
        {"id": "n1", "title": "Ourbit Will List UBO (UBO) in Innovation Zone", "url": "https://www.ourbit.com/en-US/support/articles/1"},
        {"id": "n2", "title": "Ourbit Will List CORA (CORA) in Innovation Zone", "url": "https://www.ourbit.com/en-US/support/articles/2"},
    ]

    class _Pub:
        chat_id = "-100777"
        def send(self, text, **_kw):
            sent.append(text)
            return len(sent)

    w = OurbitInnovationWorker(
        cfg=OurbitInnovationConfig(recheck_exclusivity_minutes=60),
        publisher=_Pub(),
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        notices_fn=lambda: list(notices),
        article_fn=lambda _u: "<p>Trading for UBO/USDT: 2026-12-17 12:00 (UTC)</p><p>Innovation Zone</p>",
        symbols_fn=lambda: [],
        klines_fn=lambda *_a, **_k: [],
        deals_fn=lambda *_a, **_k: [],
        binance_bases_fn=lambda: set(),
        mexc_bases_fn=lambda: set(),
        listedon_fn=lambda b: listedon_state.get(b, (404, "")),
        listedon_exchange_fn=lambda: (True, []),
    )

    # T0 (10:00): UBO emits PRE_LIST; CORA (on LBank) is rejected silently!
    assert w.step(now_ms=now0) == 1
    assert "UBO/USDT" in sent[-1] and "PRE-LISTING" in sent[-1] and "Ourbit Innovation Zone" in sent[-1]
    assert "CORA" in w._state["rejected"]
    assert all(k.startswith("sm_ourbit_innovation:") for k in kv)

    # T+100m (11:40, 20m before open): emits 30M reminder!
    t_rem = open_ms - 20 * 60_000
    assert w.step(now_ms=t_rem) == 1
    assert "30M COUNTDOWN" in sent[-1]

    # T+125m (12:05, 5m after open): emits LIVE_NOW!
    t_live = open_ms + 5 * 60_000
    assert w.step(now_ms=t_live) == 1
    assert "LIVE NOW" in sent[-1]

    # T+190m (13:10): UBO appears on LBank -> invalidation alert & stopped!
    listedon_state["UBO"] = (200, "Where to Trade UBO Now: Ourbit, LBank")
    t_multi = t_rem + 90 * 60_000
    assert w.step(now_ms=t_multi) == 1
    assert "NO LONGER EXCLUSIVE" in sent[-1] and "LBank" in sent[-1]
    assert w._state["tokens"]["UBO"]["status"] == "MULTI_EXCHANGE"

    # Format check for delist & spike cards.
    assert "DELIST" in format_innovation_invalidation_card("PMM", reason="DELIST", notice_title="Delist PMM")
    assert "BOTTOM ACCUMULATION" in format_innovation_spike_card(
        {"base": "PMM"},
        {"kind": "BOTTOM_ACCUM", "bar_time_ms": now0, "price": 140.0, "vol_usd": 50_000, "vol_ratio": 4.2, "ret_pct": 5.5, "from_low_pct": 8.0, "drawdown_pct": 22.0},
        buy_share=0.68,
        hour_stats={"pump_hours": [14, 19], "dump_hours": [3]},
    )


def test_pinval_short_tf_suppressed_only_when_sm_and_innovation_enabled(monkeypatch):
    from analysis.models import SignalCandidate
    import bot.messages_v7 as mv7

    monkeypatch.setattr(mv7, "CHAT_ID_SWING_SHORT", "-100PINVAL")
    monkeypatch.setenv("SMART_MONEY_ENABLED", "1")
    monkeypatch.setenv("OURBIT_INNOVATION_ENABLED", "1")
    cand = SignalCandidate(
        signal_id="p-test", symbol="BTCUSDT", style="SCALP",
        setup_code="PINVAL", setup_name="PINVAL", strategy_fa="PINVAL",
        direction="LONG", score=95, status="CONFIRMED",
        entry_zone_bottom=99.0, entry_zone_top=100.0, planned_entry=100.0,
        sl=97.0, tp1=103.0, tp2=106.0, rr_tp1=1.0, rr_tp2=2.0,
        bias="BULLISH", trigger_timeframe="15m",
        metadata={"public_code": "VIVA-9999"},
    )
    assert mv7.tf_channel_publish_confirmed(cand) == 0


def test_listedon_exchange_page_parsing_and_3layer_discovery():
    from smart_money.ourbit_innovation import parse_listedon_ourbit_listings

    now = int(datetime(2026, 12, 17, 15, 50, tzinfo=timezone.utc).timestamp() * 1000)
    html_page = """
    <h2>Listings on Ourbit</h2>
    <div>Today Dec 17 09:30 GEN/USDT already on 4 exchanges</div>
    <div>Dec 10 08:15 first anywhere MQX/USDT only here</div>
    <div>Dec 7 12:00 PMM/USDT only here +138.8% after 7 d</div>
    <div>Dec 6 10:00 BDM/USDT only here</div>
    <div>Dec 5 05:00 OLD/USDT then: MEXC</div>
    <h2>Cryptocurrencies Trading on Ourbit</h2>
    <div>BTC/USDT only here</div>
    """
    rows = parse_listedon_ourbit_listings(html_page, now_ms=now)
    by_base = {r["base"]: r for r in rows}
    assert "BTC" not in by_base
    assert by_base["PMM"]["only_here"] is True
    assert by_base["MQX"]["only_here"] is True and by_base["MQX"]["first_anywhere"] is True
    assert by_base["BDM"]["only_here"] is True
    assert by_base["GEN"]["only_here"] is False
    assert by_base["OLD"]["only_here"] is False

    # Worker adds PMM silently (age > 48h -> no spam EXISTING_NEW card),
    # and probes wakeup symbol ZWAKE via catalog without rejecting PENDING_VERIFY.
    kv = {}
    sent = []

    class _Pub:
        chat_id = "-100777"
        def send(self, text, **_kw):
            sent.append(text)
            return len(sent)

    symbols = [
        {"base": "PMM", "symbol": "PMM_USDT", "open_time_ms": now - 10 * 86_400_000, "price": 35.0, "volume_quote": 985_000, "concept_plate": []},
        {"base": "ZWAKE", "symbol": "ZWAKE_USDT", "open_time_ms": now - 60 * 86_400_000, "price": 2.0, "volume_quote": 500_000, "vol_change_24h_pct": 800.0, "rate_24h": 0.4, "concept_plate": []},
        {"base": "ZTMP", "symbol": "ZTMP_USDT", "open_time_ms": now - 5 * 86_400_000, "price": 1.0, "volume_quote": 20_000, "concept_plate": []},
        {"base": "ZMULTI", "symbol": "ZMULTI_USDT", "open_time_ms": now - 4 * 86_400_000, "price": 1.0, "volume_quote": 15_000, "concept_plate": []},
    ]
    lo_pages = {
        "PMM": (200, "<h2>Where to Trade PMM Now</h2><div>Ourbit</div><h2>Traded Before</h2><div>MEXC</div>"),
        "ZWAKE": (200, "<h2>Where to Trade ZWAKE Now</h2><div>Ourbit</div>"),
        "ZTMP": (500, ""),  # temporary error -> must NOT be rejected
        "ZMULTI": (200, "<h2>Where to Trade ZMULTI Now</h2><div>Ourbit, Gate</div>"),
    }
    w = OurbitInnovationWorker(
        cfg=OurbitInnovationConfig(catalog_probe_per_step=3),
        publisher=_Pub(),
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        notices_fn=lambda: [],
        article_fn=lambda _u: "",
        symbols_fn=lambda: symbols,
        klines_fn=lambda *_a, **_k: [],
        deals_fn=lambda *_a, **_k: [],
        binance_bases_fn=lambda: set(),
        mexc_bases_fn=lambda: set(),
        listedon_fn=lambda b: lo_pages.get(b, (404, "")),
        listedon_exchange_fn=lambda: (True, rows),
    )
    assert w.step(now_ms=now) == 0
    assert "PMM" in w._state["tokens"]
    assert "ZWAKE" in w._state["tokens"]
    assert "ZTMP" not in w._state["rejected"]
    assert "ZMULTI" in w._state["rejected"]
    assert w.last_diag["listedon_ok"] is True


def test_detect_15m_volume_ignition_pmm_wakeup_and_stale_guard():
    t0 = int(datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
    bars = []
    for i in range(24):
        bars.append({
            "open_time_ms": t0 + i * 900_000,
            "close_time_ms": t0 + (i + 1) * 900_000 - 1,
            "open": 18.8, "high": 19.2, "low": 18.5, "close": 19.0,
            "volume_quote": 36.18 + i * 5.0,
        })
    # PMM 2026-12-15 16:00 UTC bar: $19 -> $33.854, vol $1,213,845
    bars.append({
        "open_time_ms": t0 + 24 * 900_000,
        "close_time_ms": t0 + 25 * 900_000 - 1,
        "open": 19.0, "high": 35.0, "low": 19.0, "close": 33.854,
        "volume_quote": 1_213_845.0,
    })
    now = t0 + 25 * 900_000 + 60_000
    sp = detect_15m_volume_spike(bars, now_ms=now, high_24h=35.0, low_24h=17.62)
    assert sp is not None
    assert sp["kind"] == "VOLUME_IGNITION"
    assert sp["thin_prior_book"] is True
    card = format_innovation_spike_card({"base": "PMM"}, sp, buy_share=0.61)
    assert "VOLUME IGNITION" in card and "واش‌ترید" in card

    # Stale candle (>90 min old) must be rejected.
    stale_now = t0 + 25 * 900_000 + 120 * 60_000
    assert detect_15m_volume_spike(bars, now_ms=stale_now, high_24h=35.0, low_24h=17.62) is None


def test_candle0_trap_fix_real_launch_vwap_and_ignore_24h_extrema():
    from smart_money.ourbit_innovation import compute_real_launch_vwap

    open_ms = int(datetime(2026, 11, 19, 8, 0, tzinfo=timezone.utc).timestamp() * 1000)
    # Candle 0 prints the classic artificial $0.50 -> $50.00 spike (like UBO).
    bars = [{
        "open_time_ms": open_ms,
        "close_time_ms": open_ms + 899_999,
        "open": 0.50, "high": 50.0, "low": 0.50, "close": 45.0,
        "volume_base": 1000.0, "volume_quote": 48_000.0,
    }]
    # Real post-launch trading settles around $50, drops to $42, then bounces at bar 20.
    for i in range(1, 20):
        px = 50.0 - (i * 0.4)
        bars.append({
            "open_time_ms": open_ms + i * 900_000,
            "close_time_ms": open_ms + (i + 1) * 900_000 - 1,
            "open": px + 0.2, "high": px + 0.5, "low": px - 0.3, "close": px,
            "volume_base": 100.0, "volume_quote": px * 100.0,
        })
    bars.append({
        "open_time_ms": open_ms + 20 * 900_000,
        "close_time_ms": open_ms + 21 * 900_000 - 1,
        "open": 42.0, "high": 43.2, "low": 41.9, "close": 43.0,
        "volume_base": 1200.0, "volume_quote": 51_600.0,
    })
    now = open_ms + 21 * 900_000 + 30_000

    # Real launch VWAP uses minutes 15..120 and ignores the $0.50 candle-0 tick.
    vwap = compute_real_launch_vwap(bars, open_ms)
    assert 45.0 <= vwap <= 50.5

    # Without candle-0 fix, low_24h=0.50 hides BOTTOM_ACCUM (from_low_pct ~ +8500%).
    sp_poisoned = detect_15m_volume_spike(bars, now_ms=now, high_24h=50.5, low_24h=0.50)
    assert sp_poisoned is None or sp_poisoned["kind"] != "BOTTOM_ACCUM"

    # With open_time_ms provided, candle 0 and exchange low_24h=0.50 are ignored in first 25h.
    sp_clean = detect_15m_volume_spike(bars, now_ms=now, high_24h=50.5, low_24h=0.50, open_time_ms=open_ms)
    assert sp_clean is not None and sp_clean["kind"] == "BOTTOM_ACCUM"
    assert sp_clean["from_low_pct"] < 10.0

    card = format_innovation_spike_card({"base": "UBO", "real_launch_vwap": vwap}, sp_clean, buy_share=0.65)
    assert "VWAP" in card


def test_stealth_accumulation_dormancy_wakeup_and_friendly_viva_card():
    from smart_money.ourbit_innovation import (
        OurbitInnovationConfig,
        compute_bid_depth_usd,
        detect_dormancy_wakeup,
        detect_stealth_accumulation,
    )

    cfg = OurbitInnovationConfig()
    t0 = int(datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    bars = []
    # 24 quiet 15m bars (~$1,500 each -> ~$12K per 2h).
    for i in range(24):
        bars.append({
            "open_time_ms": t0 + i * 900_000,
            "close_time_ms": t0 + (i + 1) * 900_000 - 1,
            "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
            "volume_quote": 1_500.0,
        })
    # 8 steady stealth-accumulation 15m bars ($9K each -> $72K in 2h = 6x, +8% gradual drift).
    for i in range(8):
        o = 10.0 + i * 0.1
        c = o + 0.1
        bars.append({
            "open_time_ms": t0 + (24 + i) * 900_000,
            "close_time_ms": t0 + (25 + i) * 900_000 - 1,
            "open": o, "high": c + 0.02, "low": o - 0.02, "close": c,
            "volume_quote": 9_000.0,
        })
    now = t0 + 32 * 900_000 + 30_000
    st = detect_stealth_accumulation(bars, now_ms=now, cfg=cfg)
    assert st is not None and st["kind"] == "STEALTH_ACCUM" and st["window"] == "2h"
    st_card = format_innovation_spike_card({"base": "UBO"}, st, buy_share=0.60)
    assert "STEALTH ACCUMULATION" in st_card

    # Dormancy wake-up (e.g. UBO waking from $6.2K/day to $11.5M/day or 4x bid depth surge).
    dw = detect_dormancy_wakeup(
        price=14.0, rate_24h=0.35, vol_24h_usd=500_000.0,
        prev_day_vol_usd=6_200.0, recent_2h_vol_usd=180_000.0,
        bar_time_ms=now, cfg=cfg, prev_bid_depth_5pct=5_000.0, cur_bid_depth_5pct=40_000.0,
    )
    assert dw is not None and dw["kind"] == "DORMANCY_WAKEUP"
    dw_card = format_innovation_spike_card({"base": "UBO"}, dw)
    assert "DORMANCY WAKE-UP" in dw_card and "عمق خرید" in dw_card

    bd = compute_bid_depth_usd({"bids": [[9.9, 1000], [9.6, 500], [8.0, 9999]]}, 10.0, pct=0.05)
    assert bd == pytest.approx(9_900.0 + 4_800.0)

    # Friendly Persian PRE_LIST & REMINDER_30M copy (Ourbit-exclusive).
    pre_card = format_innovation_listing_card(
        {"base": "NEWX", "open_time_ms": now + 2 * 86_400_000 + 3 * 3_600_000, "exclusivity": "EXCLUSIVE"},
        stage="PRE_LIST", now_ms=now,
    )
    assert "ویوا عزیز" in pre_card and "NEWX/USDT" in pre_card and "فقط در اوربیت" in pre_card


def test_5m_base_ignition_pmm_ubo_and_depth_fix():
    from data.ourbit_spot import get_ourbit_spot_depth, get_ourbit_spot_klines
    from smart_money.ourbit_innovation import (
        OurbitInnovationConfig,
        OurbitInnovationWorker,
        aggregate_bars_to_15m,
        compute_orderbook_summary,
        detect_5m_base_ignition,
        detect_dormancy_wakeup,
        format_innovation_spike_card,
    )

    cfg = OurbitInnovationConfig()
    t0 = int(datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc).timestamp() * 1000)

    # 1. PMM-like quiet 5m band (~40 PMM/5m) then 206.9 PMM (+11.6%) ignition at $28.5 ($5.7K).
    pmm_bars = []
    for i in range(24):
        q = 35.0 + (i % 5) * 2.0
        pmm_bars.append({
            "open_time_ms": t0 + i * 300_000,
            "close_time_ms": t0 + (i + 1) * 300_000 - 1,
            "open": 25.0, "high": 25.8, "low": 24.4, "close": 25.2,
            "volume_base": q, "volume_quote": q * 25.1,
        })
    assert detect_5m_base_ignition(pmm_bars, now_ms=t0 + 24 * 300_000 + 10_000, cfg=cfg) is None
    pmm_bars.append({
        "open_time_ms": t0 + 24 * 300_000,
        "close_time_ms": t0 + 25 * 300_000 - 1,
        "open": 25.538, "high": 28.5, "low": 25.538, "close": 28.5,
        "volume_base": 206.882, "volume_quote": 5729.57,
    })
    now_pmm = t0 + 25 * 300_000 + 30_000
    sp = detect_5m_base_ignition(pmm_bars, now_ms=now_pmm, cfg=cfg)
    assert sp is not None and sp["kind"] == "EARLY_IGNITION"
    assert sp["is_forming"] is False and sp["confirmed_2bar"] is False
    assert sp["base_ratio"] > 5.0

    # Forming bar mid-candle (>60s elapsed, >=5x base ratio) triggers early.
    sp_live = detect_5m_base_ignition(pmm_bars, now_ms=t0 + 24 * 300_000 + 120_000, cfg=cfg)
    assert sp_live is not None and sp_live["is_forming"] is True

    # 2. UBO-like red dump (6,699 UBO, -60%) is ignored; green bounce (2,045 UBO, $295) fires!
    ubo_bars = []
    for i in range(24):
        ubo_bars.append({
            "open_time_ms": t0 + i * 300_000,
            "close_time_ms": t0 + (i + 1) * 300_000 - 1,
            "open": 0.28, "high": 0.29, "low": 0.27, "close": 0.28,
            "volume_base": 240.0, "volume_quote": 67.2,
        })
    ubo_bars.append({
        "open_time_ms": t0 + 24 * 300_000,
        "close_time_ms": t0 + 25 * 300_000 - 1,
        "open": 0.279, "high": 0.30, "low": 0.112, "close": 0.112,
        "volume_base": 6699.5, "volume_quote": 1184.5,
    })
    assert detect_5m_base_ignition(ubo_bars, now_ms=t0 + 25 * 300_000 + 10_000, cfg=cfg) is None
    ubo_bars.append({
        "open_time_ms": t0 + 25 * 300_000,
        "close_time_ms": t0 + 26 * 300_000 - 1,
        "open": 0.102, "high": 0.15, "low": 0.102, "close": 0.14,
        "volume_base": 2045.88, "volume_quote": 295.4,
    })
    sp_ubo = detect_5m_base_ignition(ubo_bars, now_ms=t0 + 26 * 300_000 + 20_000, cfg=cfg)
    assert sp_ubo is not None and sp_ubo["kind"] == "EARLY_IGNITION" and sp_ubo["base_ratio"] > 8.0

    # 3. Dead token (MQX-like, only 1 non-zero prior bar) -> no alert.
    dead_bars = [
        {"open_time_ms": t0 + i * 300_000, "close_time_ms": t0 + (i + 1) * 300_000 - 1,
         "open": 4.8, "high": 4.8, "low": 4.8, "close": 4.8,
         "volume_base": 50.0 if i == 10 else 0.0, "volume_quote": 240.0 if i == 10 else 0.0}
        for i in range(25)
    ]
    assert detect_5m_base_ignition(dead_bars, now_ms=t0 + 25 * 300_000 + 10_000, cfg=cfg) is None

    # 4. Dormancy wake-up guard rejects stale alert when last 30m died out.
    assert detect_dormancy_wakeup(
        price=0.13, rate_24h=0.25, vol_24h_usd=729_000.0,
        prev_day_vol_usd=15_700.0, recent_2h_vol_usd=250_000.0,
        bar_time_ms=now_pmm, cfg=cfg, recent_30m_vol_usd=42.0,
    ) is None

    # 5. Min5 -> Min15 aggregation + Min5 step_sec + depth summary & limit param.
    m15 = aggregate_bars_to_15m(pmm_bars)
    assert len(m15) == 9
    assert m15[0]["close_time_ms"] - m15[0]["open_time_ms"] == 899_999

    class _Resp:
        def __init__(self, body):
            self._body = body
        def raise_for_status(self):
            return None
        def json(self):
            return self._body

    fake_kl = lambda _u, **_kw: _Resp({"data": {"t": [1797614700], "o": [25.5], "h": [28.5], "l": [25.5], "c": [28.5], "q": [206.9], "v": [5729.5]}})
    got_m5 = get_ourbit_spot_klines("PMM_USDT", interval="Min5", limit=1, now_ms=now_pmm, getter=fake_kl)
    assert got_m5[0]["close_time_ms"] - got_m5[0]["open_time_ms"] == 299_999

    fake_dp = lambda _u, **_kw: _Resp({"data": {"data": {"bids": [{"p": "28.0", "q": "10"}, {"p": "24.0", "q": "100"}], "asks": [{"p": "29.0", "q": "5"}, {"p": "33.0", "q": "20"}]}}})
    dp_all = get_ourbit_spot_depth("PMM_USDT", getter=fake_dp)
    assert len(dp_all["bids"]) == 2
    assert len(get_ourbit_spot_depth("PMM_USDT", limit=1, getter=fake_dp)["bids"]) == 1
    ob = compute_orderbook_summary(dp_all, 28.5)
    assert ob["bid_5pct_usd"] == pytest.approx(280.0)
    assert ob["bid_20pct_usd"] == pytest.approx(280.0 + 2400.0)
    assert ob["ask_20pct_usd"] == pytest.approx(145.0 + 660.0)
    assert ob["bid_ask_ratio_20pct"] == pytest.approx((280.0 + 2400.0) / (145.0 + 660.0))

    # 6. Worker fetches Min5 once (not Min15), calls depth_fn(pair) without limit=,
    #    uses fresh kline close as live price, and formats the redesigned card.
    kv = {"sm_ourbit_innovation:state_v1": {
        "seen_notices": [], "rejected": {},
        "tokens": {"PMM": {
            "base": "PMM", "status": "ACTIVE", "exclusivity": "EXCLUSIVE",
            "prior_exchanges": ["MEXC"], "discovered_ms": t0 - 86_400_000,
            "last_ex_check_ms": now_pmm, "open_time_ms": t0 - 10 * 86_400_000,
            "price": 23.0, "sent_stages": ["EXISTING_NEW"], "last_spike_ms": {},
            "last_hour_stats_ms": now_pmm, "hour_stats": {"pump_hours": [19], "dump_hours": [14]},
        }},
    }}
    calls = []
    sent = []

    class _Pub:
        chat_id = "-100999"
        def send(self, text, **_kw):
            sent.append(text)
            return len(sent)

    def _kl(pair, *, interval="Min60", limit=50, now_ms=None):
        calls.append(interval)
        return pmm_bars if interval == "Min5" else []

    def _depth_strict(pair):
        return dp_all

    w = OurbitInnovationWorker(
        cfg=cfg, publisher=_Pub(),
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        notices_fn=lambda: [],
        symbols_fn=lambda: [{"base": "PMM", "price": 23.0, "volume_quote": 50_000.0, "high_24h": 35.0, "low_24h": 20.0, "concept_plate": []}],
        klines_fn=_kl,
        deals_fn=lambda _p: [{"quote_usd": 60.0, "is_buy": True}, {"quote_usd": 40.0, "is_buy": False}],
        depth_fn=_depth_strict,
        binance_bases_fn=lambda: set(), mexc_bases_fn=lambda: set(),
        listedon_fn=lambda _b: (200, ""), listedon_exchange_fn=lambda: (True, []),
    )
    assert w.step(now_ms=now_pmm) == 1
    assert calls == ["Min5"]
    assert w._state["tokens"]["PMM"]["last_bid_depth_20pct"] == pytest.approx(2680.0)
    card = sent[0]
    for needle in ("EARLY IGNITION", "PMM/USDT", "زمان (تهران)", "قیمت لحظه‌ای", "28.5", "حجم تکمیل‌شده", "عمق دفتر سفارش", "پیشنهاد قیمت ورود", "صرفاً"):
        assert needle in card
    for tag in ("b", "code", "i"):
        assert card.count(f"<{tag}>") == card.count(f"</{tag}>")
    assert format_innovation_spike_card({"base": "PMM"}, sp, live_price=28.5, now_ms=now_pmm)



