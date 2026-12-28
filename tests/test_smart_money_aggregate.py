from __future__ import annotations

from decimal import Decimal

from smart_money.aggregate import (
    activity_summary, closes_direction, format_aggregate_trade_fa,
    format_chart_caption, format_exit_fa, format_global_activity_fa,
    format_symbol_activity_fa, format_tp_hit_fa, open_cohorts,
    reversal_move_reached, symbol_continuation_summary,
)
from smart_money.models import (
    EventOrigin, EventType, PositionEvent, PositionState, TradeStyle,
)
from smart_money.tiers import DIAMOND, GOLD, SILVER


def _position(wallet, entry, opened, *, size="1", position_id="",
              market="PERP", asset="BTC", position_value="0"):
    return PositionState(
        wallet=wallet, asset=asset, market=market,
        signed_size=Decimal(size), entry_price=Decimal(str(entry)),
        mark_price=Decimal("101"), position_value=Decimal(str(position_value)),
        opened_at_ms=opened, position_id=position_id or f"{wallet}-pos")


def _event(event_id, base_type, *, wallet, position_id, when, previous="1", new="1",
           direction="LONG", previous_id="", market="PERP", asset="BTC",
           event_price="101", notional_usd="101"):
    return PositionEvent(
        event_id=event_id, event_type=EventType(base_type),
        base_event_type=EventType(base_type), origin=EventOrigin.LIVE,
        wallet=wallet, asset=asset, market=market, direction=direction,
        style=TradeStyle.SWING, event_time_ms=when, source_fill_id=event_id,
        position_id=position_id, previous_position_id=previous_id,
        parent_event_id="", previous_size=Decimal(previous),
        new_size=Decimal(new), entry_price=Decimal("100"),
        event_price=Decimal(str(event_price)),
        notional_usd=Decimal(str(notional_usd)),
        leverage=Decimal("1"), closed_pnl=Decimal("0"), fee=Decimal("0"),
        recovered=False, details={})


def test_three_distinct_open_wallets_qualify_without_entry_time_window():
    positions = [
        _position("0xA", 100, 1_000, position_id="p1", position_value="1000"),
        _position("0xB", 110, 10_000_000, position_id="p2", position_value="2000"),
        _position("0xC", 120, 99_000_000, position_id="p3", position_value="3000"),
        # Duplicate snapshot for one wallet never creates a fourth member.
        _position("0xA", 100, 1_000, position_id="p1", position_value="1000"),
    ]
    tiers = {"0xa": DIAMOND, "0xb": GOLD, "0xc": SILVER}
    cohorts = open_cohorts(positions, selected_wallets=("0xa", "0xb", "0xc"),
                           wallet_tiers=tiers)
    assert len(cohorts) == 1
    cohort = cohorts[0]
    assert cohort.wallet_count == 3
    assert cohort.wallets == ("0xa", "0xb", "0xc")
    assert cohort.entry_low == Decimal("100")
    assert cohort.entry_high == Decimal("120")
    assert cohort.planned_entry == Decimal("110")
    assert cohort.average_entry == Decimal("110")
    assert cohort.total_notional_usd == Decimal("6000")
    assert cohort.tier_counts_dict() == {DIAMOND: 1, GOLD: 1, SILVER: 1}
    assert cohort.first_entry_anchor == Decimal("100")
    assert cohort.first_entry_ms == 1_000


def test_cohort_requires_open_nonzero_side_and_entry_price():
    positions = [
        _position("0xA", 100, 1),
        _position("0xB", 0, 2),
        _position("0xC", 101, 3),
        PositionState(wallet="0xD", asset="BTC", signed_size=Decimal("0"),
                      entry_price=Decimal("99"), position_id="flat"),
        PositionState(wallet="0xE", asset="BTC", signed_size=Decimal("-1"),
                      entry_price=Decimal("102"), position_id="short"),
    ]
    assert open_cohorts(positions) == []


def test_cohorts_include_spot_separately_and_sort_strongest_first():
    positions = [
        # 3 LONGs on BTC PERP
        _position("0x1", 100, 1, size="1"),
        _position("0x2", 101, 2, size="1"),
        _position("0x3", 102, 3, size="1"),
        # 5 SHORTs on BTC PERP (must rank BEFORE 3 LONGs, not alphabetically after)
        _position("0x4", 105, 4, size="-1"),
        _position("0x5", 105, 5, size="-1"),
        _position("0x6", 105, 6, size="-1"),
        _position("0x7", 105, 7, size="-1"),
        _position("0x8", 105, 8, size="-1"),
        # 3 LONGs on PURR SPOT (kept separate from PERP)
        _position("0x1", 0.5, 9, size="100", market="SPOT", asset="PURR"),
        _position("0x2", 0.5, 10, size="100", market="SPOT", asset="PURR"),
        _position("0x3", 0.5, 11, size="100", market="SPOT", asset="PURR"),
    ]
    cohorts = open_cohorts(positions)
    assert [(c.asset, c.market, c.direction, c.wallet_count) for c in cohorts] == [
        ("BTC", "PERP", "SHORT", 5),
        ("BTC", "PERP", "LONG", 3),
        ("PURR", "SPOT", "LONG", 3),
    ]


def test_opposite_entry_gate_is_three_percent_in_confirmed_direction():
    # LONG confirmed at 100 -> must advance +3% (to >=103) in LONG direction.
    assert reversal_move_reached("LONG", "100", "103")
    assert reversal_move_reached("LONG", "100", "105")
    assert not reversal_move_reached("LONG", "100", "102.99")
    assert not reversal_move_reached("LONG", "100", "96")  # adverse move does NOT unlock
    # SHORT confirmed at 100 -> must advance -3% (to <=97) in SHORT direction.
    assert reversal_move_reached("SHORT", "100", "97")
    assert reversal_move_reached("SHORT", "100", "95")
    assert not reversal_move_reached("SHORT", "100", "97.01")
    assert not reversal_move_reached("SHORT", "100", "104")  # adverse move does NOT unlock


def test_activity_report_dedupes_events_and_includes_gold_and_spot():
    opened = _event("open-1", "OPEN", wallet="0xa", position_id="p1", when=100)
    increased = _event("add-1", "INCREASE", wallet="0xa", position_id="p1",
                       when=110, previous="1", new="2")
    reversed_event = _event("reverse-1", "REVERSE", wallet="0xb", position_id="p2",
                            previous_id="old", when=120, previous="-1", new="1",
                            direction="LONG")
    positions = [
        _position("0xa", 100, 100, position_id="p1"),
        _position("0xb", 101, 120, position_id="p2"),
        _position("0xc", 105, 130, size="-1", position_id="p3"),
        _position("0xa", 0.5, 140, size="10", market="SPOT", asset="PURR", position_id="s1"),
    ]
    tiers = {"0xa": GOLD, "0xb": SILVER, "0xc": DIAMOND, "0xd": GOLD}
    rows = activity_summary(
        [opened, opened, increased, reversed_event], start_ms=0, end_ms=1_000,
        open_positions=positions, wallet_tiers=tiers)
    assert len(rows) == 2
    btc = next(r for r in rows if r["asset"] == "BTC")
    assert btc["long_positions"] == 2
    assert btc["long_wallets"] == 2
    assert btc["short_positions"] == 0
    assert btc["long_open_positions"] == 2
    assert btc["short_open_positions"] == 1
    assert btc["gold_long_wallets"] == 1
    assert btc["gold_short_wallets"] == 1
    assert btc["total_gold_wallets"] == 3  # 2 GOLD + 1 DIAMOND
    text = format_global_activity_fa(
        rows, window_label="۰۸ تا ۱۰",
        active_wallet_count=2, open_wallet_count=3, tracked_wallet_count=100,
        generated_at_ms=1_797_379_200_000)
    assert "VIVA-HYPERMONEY-SIGNALS · 2H REPORT" in text
    assert "VIVA-MON-SIGNALS" in text
    assert "هشدار معاملات فیوچرز اسمارت مانی" in text
    assert "Tehran time:" in text
    assert "تعداد 2 والت از مجموع 100 والت تحت نظر" in text
    assert "BTCUSDT" in text
    assert "[SPOT] PURR" in text
    assert "━━━━━━━━━━━━━━━━━━━━" in text
    assert "1 - 📈" in text
    assert "از مجموع 3 پوزیشن باز روی نماد BTCUSDT، 2 تریدر پوزیشن لانگ گرفته اند و 1 تریدر پوزیشن شورت گرفته اند" in text
    assert "➕ ورود 2" in text
    assert "⬆️ افزایش 1" in text
    assert "قیمت میانگین ورود لانگ ها" in text
    assert "حجم تجمعی لانگها" in text
    assert "قیمت میانگین ورود شورت ها" in text
    assert "حجم تجمعی شورت ها" in text
    assert "💎 <b>الماس (&gt;75%):</b> لانگ 0 از 1 / شورت 1 از 1" in text or \
        "💎 <b>الماس (>75%):</b> لانگ 0 از 1 / شورت 1 از 1" in text
    assert "🥇 <b>طلایی (65–75%):</b> لانگ 1 از 2 / شورت 0 از 2" in text

    # market="PERP" excludes SPOT rows (Futures-only mode).
    perp_only = activity_summary(
        [opened, increased], start_ms=0, end_ms=1_000,
        open_positions=positions, wallet_tiers=tiers, market="PERP")
    assert [r["asset"] for r in perp_only] == ["BTC"]


def test_global_activity_compact_usd_deltas_and_pagination():
    from smart_money.aggregate import _fmt_compact_usd, format_global_activity_pages_fa

    assert _fmt_compact_usd("12300000") == "12.3m$"
    assert _fmt_compact_usd("950000") == "950k$"
    assert _fmt_compact_usd("1250000000") == "1.25b$"
    assert _fmt_compact_usd("450") == "450$"

    rows = [
        {
            "asset": f"COIN{i}", "market": "PERP",
            "long_open_positions": 17, "short_open_positions": 13,
            "long_open_wallets": 17, "short_open_wallets": 13,
            "long_open_notional_usd": "12300000", "long_open_avg_entry": "45600",
            "short_open_notional_usd": "950000", "short_open_avg_entry": "45640",
            "new_2h_count": 3, "increase_2h_count": 1,
            "reduce_2h_count": 2, "close_2h_count": 1,
        }
        for i in range(1, 20)
    ]
    pages = format_global_activity_pages_fa(
        rows, window_label="10:00–12:00 IRST",
        active_wallet_count=21, open_wallet_count=49, tracked_wallet_count=100,
        limit=1800)
    assert len(pages) >= 2
    assert all(len(p) <= 1900 for p in pages)
    assert "صفحه 1 از" in pages[0]
    assert "ادامه گزارش (صفحه 2 از" in pages[1]
    assert "12.3m$" in pages[0] and "950k$" in pages[0]
    assert "⬇️ کاهش 2" in pages[0] and "✖️ بسته 1" in pages[0]

    # Default limit keeps even 80 symbols strictly under Telegram's 4096-char cap.
    many = [dict(rows[0], asset=f"S{i}") for i in range(80)]
    default_pages = format_global_activity_pages_fa(
        many, window_label="10:00–12:00 IRST",
        active_wallet_count=21, open_wallet_count=49, tracked_wallet_count=100,
        generated_at_ms=1_797_379_200_000)
    assert all(len(p) <= 4096 for p in default_pages)

    # Fully closed symbol in the 2h window still appears with close count.
    from types import SimpleNamespace
    closed_ev = SimpleNamespace(
        event_id="cls-1", wallet="0x" + "1" * 40, asset="DOGE", market="PERP",
        base_event_type="CLOSE", event_time_ms=1000,
        previous_size=Decimal("10"), new_size=Decimal("0"), position_id="p-doge")
    closed_rows = activity_summary([closed_ev], start_ms=0, end_ms=2000, open_positions=[])
    assert len(closed_rows) == 1 and closed_rows[0]["close_2h_count"] == 1
    assert "✖️ بسته 1" in format_global_activity_fa(closed_rows, window_label="10:00–12:00 IRST")


def test_symbol_continuation_summary_aggregates_notional_and_weighted_avg():
    events = [
        _event("e1", "OPEN", wallet="0xa", position_id="p1", when=200,
               previous="0", new="1", event_price="100", notional_usd="1000"),
        _event("e1", "OPEN", wallet="0xa", position_id="p1", when=200,
               previous="0", new="1", event_price="100", notional_usd="1000"),  # dup
        _event("e2", "INCREASE", wallet="0xb", position_id="p2", when=300,
               previous="1", new="4", event_price="120", notional_usd="3000"),
        _event("e3", "REDUCE", wallet="0xc", position_id="p3", when=400,
               previous="2", new="1", event_price="130", notional_usd="500"),  # ignored
        _event("e4", "OPEN", wallet="0xd", position_id="p4", when=450,
               previous="0", new="-1", direction="SHORT", event_price="99",
               notional_usd="900"),  # opposite side ignored
    ]
    summary = symbol_continuation_summary(
        events, asset="BTC", market="PERP", direction="LONG",
        start_ms=0, end_ms=1000)
    assert summary is not None
    assert summary["wallet_count"] == 2
    assert summary["entry_count"] == 2
    assert Decimal(summary["total_notional_usd"]) == Decimal("4000")
    assert Decimal(summary["average_entry"]) == Decimal("115")  # (100*1000+120*3000)/4000
    msg = format_symbol_activity_fa(summary, window_label="10:00–12:00 IRST", trade_id="VIVA-HYMY-P0000007")
    assert "2" in msg and "$4,000" in msg and "115" in msg and "VIVA-HYMY-P0000007" in msg
    assert "VIVA-HYPERMONEY-SIGNALS · 2H UPDATE" in msg
    legacy_msg = format_symbol_activity_fa(summary, window_label="10:00–12:00 IRST", trade_id="t-1")
    # Owner unique-ID law: internal ids never hash-mint a synthetic
    # code -- the card simply carries no ID line for legacy replays.
    assert "VIVA-HYMY-P9" not in legacy_msg and "t-1" not in legacy_msg
    assert symbol_continuation_summary(
        [], asset="BTC", market="PERP", direction="LONG", start_ms=0, end_ms=1000) is None


def test_formatters_escape_html_include_trade_id_and_cap_caption():
    trade = {
        "trade_id": "smagg-1",
        "public_code": "VIVA-HYMY-P<1>&x",
        "asset": "BTC", "market": "PERP", "direction": "LONG",
        "wallets": ["0xa", "0xb", "0xc"],
        "tier_counts": {GOLD: 2, SILVER: 1},
        "total_notional_usd": "12500",
        "entry_low": "100", "entry_high": "102", "planned_entry": "101",
        "trigger_timeframe": "4h", "pattern_name": "TRI<ANGLE>&X",
        "stop_price": "98", "targets": ["104", "107", "110"],
        "created_at_ms": 1_797_379_200_000,
    }
    entry_msg = format_aggregate_trade_fa(trade)
    assert "VIVA-HYMY-P&lt;1&gt;&amp;x" in entry_msg
    assert "TRI&lt;ANGLE&gt;&amp;X" in entry_msg
    assert "VIVA-HYPERMONEY-SIGNALS" in entry_msg
    assert "DIRECTION: LONG" in entry_msg
    assert "Tehran time:" in entry_msg
    assert "ENTRY ZONE" in entry_msg and "STOP LOSS" in entry_msg and "TAKE PROFIT" in entry_msg
    assert "PLATINUM" in entry_msg
    assert "GOLD" not in entry_msg and "SILVER" not in entry_msg
    assert "طلایی" not in entry_msg and "نقره‌ای" not in entry_msg
    assert "$12,500" in entry_msg
    assert "اطمینان" not in entry_msg
    assert "VIVA-MON-SIGNALS" in entry_msg

    # Legacy trade without stored public_code: NO hashed synthetic ID
    # is minted any more (owner unique-ID law) -- and the internal
    # trade id never leaks onto the card either.
    legacy = dict(trade)
    legacy.pop("public_code")
    legacy_msg = format_aggregate_trade_fa(legacy)
    assert "VIVA-HYMY-P9" not in legacy_msg
    assert "smagg-1" not in legacy_msg

    tp_msg = format_tp_hit_fa(trade, tp_label="TP1", price="104", trailing_stop_enabled=False,
                              hit_time_ms=1_797_382_800_000)
    assert "TP1 HIT" in tp_msg and "تریلینگ استاپ غیرفعال" in tp_msg

    exit_msg = format_exit_fa(trade, reason="WALLET_EXIT", price="105", wallet_count=3, hit_tps=1,
                              exit_time_ms=1_797_386_400_000)
    assert "خروج والت عضو" in exit_msg and "VIVA-HYMY-P&lt;1&gt;&amp;x" in exit_msg

    long_html = "<b>" + ("الف" * 1500) + "</b>"
    caption = format_chart_caption(long_html)
    assert "<b>" not in caption and len(caption) == 1024 and caption.endswith("…")

    # Card caption over 1024 preserves trailing ID and channel footer.
    huge_card = ("🟢 <b>VIVA-HYPERMONEY-SIGNALS</b>\n"
                 + ("• متن طولانی نمونه برای تست برش کپشن\n" * 40)
                 + "━━━━━━━━━━━━━━━━━━━━\n🆔 <code>VIVA-HYMY-P0000042</code>\n⚡ <b>VIVA-MON-SIGNALS</b>")
    card_cap = format_chart_caption(huge_card)
    assert len(card_cap) <= 1024
    assert "VIVA-HYMY-P0000042" in card_cap and "VIVA-MON-SIGNALS" in card_cap


def test_wallet_exit_detects_full_close_or_reverse_not_partial_reduce():
    partial = _event("reduce", "REDUCE", wallet="0xa", position_id="p1",
                     when=1, previous="2", new="1")
    closed = _event("close", "CLOSE", wallet="0xa", position_id="p1",
                    when=2, previous="1", new="0")
    reverse = _event("reverse", "REVERSE", wallet="0xa", position_id="p2",
                     previous_id="p1", when=3, previous="1", new="-1",
                     direction="SHORT")
    assert not closes_direction(partial, "LONG")
    assert closes_direction(closed, "LONG")
    assert closes_direction(reverse, "LONG")


def test_fresh_filter_excludes_legacy_shorts_from_entries_and_cohorts():
    from smart_money.aggregate import (
        FRESH_ENTRY_MAX_DEVIATION, FRESH_POSITION_MAX_AGE_MS,
        format_global_activity_pages_fa, reference_prices,
    )
    now = 1_797_000_000_000
    hour = 3_600_000
    positions = [
        # Huge legacy BTC short from 4 days ago (REST_SNAPSHOT copied entry into mark_price!)
        PositionState(wallet="0xold1", asset="BTC", market="PERP",
                      signed_size=Decimal("-1000"), entry_price=Decimal("71628"),
                      mark_price=Decimal("71628"), position_value=Decimal("44550000"),
                      opened_at_ms=now - 96 * hour, updated_at_ms=now - hour,
                      source_fill_id="REST_SNAPSHOT", position_id="old1"),
        # Newly discovered wallet inheriting an old far-away BTC short (+21% from live mark)
        PositionState(wallet="0xold2", asset="BTC", market="PERP",
                      signed_size=Decimal("-10"), entry_price=Decimal("54178"),
                      mark_price=Decimal("54178"), position_value=Decimal("445500"),
                      opened_at_ms=now - hour, updated_at_ms=now - 10_000,
                      source_fill_id="REST_SNAPSHOT", position_id="old2"),
        # Three fresh BTC shorts near live mark (~44,550)
        PositionState(wallet="0xf1", asset="BTC", market="PERP",
                      signed_size=Decimal("-10"), entry_price=Decimal("44265"),
                      mark_price=Decimal("44550"), position_value=Decimal("445500"),
                      opened_at_ms=now - 2 * hour, updated_at_ms=now - 5_000,
                      source_fill_id="HLF-1", position_id="f1"),
        PositionState(wallet="0xf2", asset="BTC", market="PERP",
                      signed_size=Decimal("-10"), entry_price=Decimal("44670"),
                      mark_price=Decimal("44670"), position_value=Decimal("445500"),
                      opened_at_ms=now - hour, updated_at_ms=now - 5_000,
                      source_fill_id="REST_SNAPSHOT", position_id="f2"),
        PositionState(wallet="0xf3", asset="BTC", market="PERP",
                      signed_size=Decimal("-10"), entry_price=Decimal("44910"),
                      mark_price=Decimal("44550"), position_value=Decimal("445500"),
                      opened_at_ms=now - 12 * hour, updated_at_ms=now - 5_000,
                      source_fill_id="HLF-2", position_id="f3"),
    ]
    refs = reference_prices(positions)
    assert Decimal("44500") <= refs[("BTC", "PERP")] <= Decimal("44600")

    rows = activity_summary(
        (), start_ms=now - 2 * hour, end_ms=now, open_positions=positions,
        market="PERP", max_position_age_ms=FRESH_POSITION_MAX_AGE_MS,
        max_entry_deviation=FRESH_ENTRY_MAX_DEVIATION)
    assert len(rows) == 1
    row = rows[0]
    assert row["short_open_positions"] == 3
    assert row["legacy_short_open_positions"] == 2
    assert Decimal("44600") <= Decimal(row["short_open_avg_entry"]) <= Decimal("44650")

    pages = format_global_activity_pages_fa(
        rows, window_label="00:00–02:00 UTC", generated_at_ms=now,
        fresh_window_hours=48, fresh_deviation_pct=8)
    assert "48 ساعت اخیر" in pages[0]
    assert "±8٪" in pages[0]
    assert "🕰 <b>قدیمی (خارج از میانگین):</b> 0 لانگ / 2 شورت" in pages[0]

    cohorts = open_cohorts(
        positions, market="PERP", now_ms=now,
        max_position_age_ms=FRESH_POSITION_MAX_AGE_MS,
        max_entry_deviation=FRESH_ENTRY_MAX_DEVIATION)
    assert len(cohorts) == 1
    assert set(cohorts[0].wallets) == {"0xf1", "0xf2", "0xf3"}
    assert cohorts[0].entry_low == Decimal("44265")
    assert cohorts[0].entry_high == Decimal("44910")


def test_cohort_tier_label_single_english_and_platinum_for_mixed():
    from smart_money.aggregate import cohort_tier_label

    assert cohort_tier_label({DIAMOND: 3}) == "DIAMOND"
    assert cohort_tier_label({GOLD: 4}) == "GOLD"
    assert cohort_tier_label({SILVER: 3}) == "SILVER"
    assert cohort_tier_label({DIAMOND: 1, GOLD: 1, SILVER: 1}) == "PLATINUM"
    assert cohort_tier_label({GOLD: 2, SILVER: 1}) == "PLATINUM"
    assert cohort_tier_label({}) == ""

    base = {
        "trade_id": "smagg-tier",
        "asset": "BTC", "market": "PERP", "direction": "SHORT",
        "wallets": ["0xa", "0xb", "0xc"],
        "entry_low": "100", "entry_high": "102", "planned_entry": "101",
        "trigger_timeframe": "1h", "pattern_name": "TRENDLINE",
        "stop_price": "104", "targets": ["98", "95", "92"],
    }
    gold_msg = format_aggregate_trade_fa({**base, "tier_counts": {GOLD: 3}})
    assert "🥇 <b>GOLD</b>" in gold_msg
    assert "طلایی" not in gold_msg and "×3" not in gold_msg

    mixed_trade = {**base, "tier_counts": {DIAMOND: 1, GOLD: 1, SILVER: 1}}
    mixed_msg = format_aggregate_trade_fa(mixed_trade)
    assert "🏆 <b>PLATINUM</b>" in mixed_msg
    for forbidden in ("DIAMOND", "GOLD", "SILVER", "الماس", "طلایی", "نقره‌ای"):
        assert forbidden not in mixed_msg

    tp_msg = format_tp_hit_fa(mixed_trade, tp_label="TP1", price="98")
    exit_msg = format_exit_fa(mixed_trade, reason="STOP", price="104", wallet_count=3, hit_tps=0)
    assert "🏆 <b>PLATINUM</b>" in tp_msg
    assert "🏆 <b>PLATINUM</b>" in exit_msg


def test_format_aggregate_trade_fa_two_tier_entry_and_sd_tags():
    trade = {
        "trade_id": "smagg-hype",
        "asset": "HYPE", "market": "PERP", "direction": "LONG",
        "wallets": ["0xa", "0xb", "0xc"],
        "tier_counts": {DIAMOND: 3},
        "total_notional_usd": "193209",
        "entry_low": "60.6", "entry_high": "62.0", "planned_entry": "62.0",
        "trigger_timeframe": "1h", "pattern_name": "NONE",
        "stop_price": "59.52", "targets": ["63.4", "64.48", "65.84"],
        "candidate": {
            "metadata": {
                "smart_money_aggregate": True,
                "smart_money_aggregate_schema": "SM_ALBROX_AGGREGATE_V3",
                "aggregate_entry_1": 62.0,
                "aggregate_entry_2": 60.6,
                "aggregate_entry_2_source": "WALLET_EXTREME",
                "aggregate_entry_weights": [50, 50],
                "aggregate_entry_status": "SPLIT_ENTRY",
                "aggregate_entry_drift_pct": 1.3,
                "aggregate_live_anchored": True,
                "aggregate_stop_meta": {"source": "STRUCTURAL_SWING_CORE"},
                "aggregate_tp_sources": [
                    {"label": "OB 1H", "is_zone": True, "r": 0.56, "pct": 2.26},
                    {"label": "SUPPLY 4H", "is_zone": True, "r": 1.0, "pct": 4.0},
                    {"label": "6.2% 1H", "is_zone": False, "r": 1.55, "pct": 6.19},
                ],
            }
        },
    }
    msg = format_aggregate_trade_fa(trade)
    assert "💎 <b>DIAMOND</b>" in msg
    assert "ورود پله‌ای" in msg and "+1.3٪" in msg
    assert "پله اول (لایو · 50٪)" in msg and "پله دوم (کف والت‌ها · 50٪)" in msg
    assert "60.6" in msg and "62" in msg
    assert "پشت کف ساختاری 1H" in msg
    assert "OB 1H" in msg and "SUPPLY 4H" in msg
    assert "مدیریت سرمایه (مبنای 1,000 دلار)" in msg
    assert "NONE" not in msg
    assert len(msg) < 4096
    cap = format_chart_caption(msg)
    assert len(cap) <= 1024


def test_every_line_starts_with_persian_word_and_mm_card_math():
    import re
    from smart_money.aggregate import (
        compute_smart_money_mm,
        format_global_activity_pages_fa,
        format_symbol_activity_fa,
    )

    def _assert_rtl_lines(html_text: str) -> None:
        """Pure-English header/TP/ID lines render LTR; any line containing Persian
        must start with a Persian character so Telegram BiDi never scrambles it."""
        plain = re.sub(r"<[^>]+>", "", html_text)
        for line in plain.splitlines():
            s = line.strip()
            if not s or set(s) <= set("━_-•─= "):
                continue
            if not re.search(r"[\u0600-\u06FF]", s):
                continue
            m = re.search(r"[A-Za-z\u0600-\u06FF]", s)
            if m is not None:
                assert "\u0600" <= m.group(0) <= "\u06FF", f"Persian line starts with Latin: {s!r}"

    mm = compute_smart_money_mm(
        entry=100.0, stop=94.0, direction="LONG",
        targets=[103.0, 105.5, 108.8], exit_weights=[50.0, 25.0, 25.0],
        entry_weights=[50.0, 50.0], has_entry_2=True,
        tier_label="PLATINUM", timeframe="4h", account=1000.0,
    )
    assert mm["account"] == 1000.0
    assert mm["margin_mode"] == "CROSS"
    assert mm["margin"] == 50.0
    assert mm["margin_pct"] == 5.0
    assert mm["margin_e1"] == 25.0 and mm["margin_e2"] == 25.0
    assert 1 <= mm["leverage"] <= 7
    assert mm["position_size"] == round(50.0 * mm["leverage"], 2)
    assert abs(mm["quantity"] - (mm["position_size"] / 100.0)) < 1e-6
    assert mm["liq_distance_pct"] > mm["sl_pct"] * 2.0
    assert abs((mm["margin_e1"] + mm["margin_e2"]) - mm["margin"]) <= 0.02
    assert mm["total_profit_net"] > 0

    trade = {
        "trade_id": "smagg-rtl",
        "asset": "HYPE", "market": "PERP", "direction": "LONG",
        "wallets": ["0xa", "0xb", "0xc"],
        "tier_counts": {DIAMOND: 1, GOLD: 1, SILVER: 1},
        "total_notional_usd": "50000",
        "entry_low": "98", "entry_high": "100", "planned_entry": "100",
        "trigger_timeframe": "4h", "pattern_name": "TRENDLINE",
        "stop_price": "94", "targets": ["103", "105.5", "108.8"],
        "ladder": {
            "schema": "SM_SD_LADDER_V3",
            "entry": 100.0, "entry_1": 100.0, "entry_2": 98.0,
            "entry_weights": [50.0, 50.0], "effective_entry": 100.0,
            "original_sl": 94.0, "current_sl": 100.2,
            "targets": [103.0, 105.5, 108.8], "weights": [50.0, 25.0, 25.0],
            "trail_stops": [100.2, 103.0, 105.5], "hit_index": 1,
            "e2_filled": False, "e2_canceled": True, "filled_weight_frac": 0.5,
            "reversal_monitor_tf": "30m",
        },
        "candidate": {"metadata": {
            "smart_money_aggregate": True,
            "smart_money_aggregate_schema": "SM_ALBROX_AGGREGATE_V3",
            "aggregate_style": "SWING",
            "aggregate_entry_1": 100.0, "aggregate_entry_2": 98.0,
            "aggregate_entry_weights": [50, 50],
            "smart_money_mm": mm,
        }},
    }
    _assert_rtl_lines(format_aggregate_trade_fa(trade))
    tp1_msg = format_tp_hit_fa(trade, tp_label="TP1", price="103", trailing_stop_enabled=True)
    _assert_rtl_lines(tp1_msg)
    assert "مدیریت سرمایه" in format_aggregate_trade_fa(trade)
    assert "جزئیات این پله (مبنای 1,000 دلار)" in tp1_msg
    assert "<b>وضعیت پله دوم:</b> پر نشده و سفارش آن لغو شد" in tp1_msg
    for reason in ("TP3", "TRAIL_STOP", "CANDLE_REVERSAL", "WALLET_EXIT", "STOP"):
        ex_msg = format_exit_fa(
            trade, reason=reason, price="104", wallet_count=3, hit_tps=1,
            pattern_fa="انگالف نزولی", pattern_code="BEARISH_ENGULFING", monitor_tf="30m")
        _assert_rtl_lines(ex_msg)
        assert "نتیجه مدیریت سرمایه (مبنای 1,000 دلار)" in ex_msg
    _assert_rtl_lines(format_symbol_activity_fa(
        {"asset": "BTC", "market": "PERP", "direction": "LONG",
         "wallet_count": 3, "total_notional_usd": "10000", "average_entry": "40000"},
        window_label="08–10", trade_id="smagg-rtl"))
    pages = format_global_activity_pages_fa(
        [{"asset": f"C{i}", "market": "PERP", "long_open_positions": 4,
          "short_open_positions": 1, "long_open_wallets": 4, "short_open_wallets": 1,
          "long_open_notional_usd": "100000", "long_open_avg_entry": "10",
          "short_open_notional_usd": "20000", "short_open_avg_entry": "10.5",
          "new_2h_count": 2} for i in range(12)],
        window_label="08–10", active_wallet_count=5, open_wallet_count=8,
        tracked_wallet_count=100, generated_at_ms=1_797_379_200_000, limit=1200)
    for page in pages:
        _assert_rtl_lines(page)


def test_cross_50_margin_qty_pnl_and_legacy_mm_upgrade():
    from smart_money.aggregate import MM_PLAN_VERSION, _resolve_trade_mm, compute_smart_money_mm

    # ETH 1H with SL=4.0% -> lev=10x, margin=$50 -> notional=$500, qty=500/1436.95≈0.348 ETH.
    mm = compute_smart_money_mm(
        entry=1436.95, stop=1379.47, direction="LONG",
        targets=[1483.01, 1515.98, 1546.36], exit_weights=[50.0, 25.0, 25.0],
        entry_weights=[50.0, 50.0], has_entry_2=True, entry_2=1400.0,
        tier_label="PLATINUM", timeframe="1h",
    )
    assert mm["version"] == MM_PLAN_VERSION
    assert mm["margin_mode"] == "CROSS"
    assert mm["margin"] == 50.0
    assert mm["leverage"] == 10
    assert mm["position_size"] == 500.0
    assert 0.34 < mm["quantity"] < 0.35
    expected_tp1 = (500.0 / 1436.95) * (1483.01 - 1436.95) * 0.50
    assert abs(mm["tp1_profit_gross"] - round(expected_tp1, 2)) <= 0.01

    # Legacy isolated mm dict (no version) must automatically recompute to $50 Cross.
    legacy_trade = {
        "asset": "ETH", "market": "PERP", "direction": "LONG",
        "planned_entry": "1436.95", "stop_price": "1329.18",
        "targets": ["1483.01", "1515.98", "1546.36"],
        "trigger_timeframe": "4h",
        "candidate": {"metadata": {"smart_money_mm": {"margin": 32.55, "position_size": 195.0, "leverage": 6}}},
        "ladder": {"original_sl": 1329.18, "targets": [1483.01, 1515.98, 1546.36],
                   "weights": [50.0, 25.0, 25.0], "filled_weight_frac": 0.5,
                   "effective_entry": 1436.95, "entry_1": 1436.95, "entry_2": 1353.58},
    }
    upgraded = _resolve_trade_mm(legacy_trade)
    assert upgraded["version"] == MM_PLAN_VERSION
    assert upgraded["margin"] == 50.0
    assert upgraded["leverage"] == 6
    assert upgraded["position_size"] == 300.0
    entry_card = format_aggregate_trade_fa(legacy_trade)
    assert "کراس" in entry_card and "$50.00" in entry_card and "ETH" in entry_card
    tp1_card = format_tp_hit_fa(legacy_trade, tp_label="TP1", price="1483.01")
    assert "$25.00" in tp1_card and "ETH" in tp1_card

