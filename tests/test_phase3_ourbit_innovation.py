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

