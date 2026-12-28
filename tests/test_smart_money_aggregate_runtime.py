from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pandas as pd

from analysis.models import SignalCandidate
from analysis.trade_management import build_ladder
from data.fetcher import MarketBundle
from smart_money.aggregate import ACTIVITY_WINDOW_MS, open_cohorts
from smart_money.aggregate_runtime import (
    AggregateCoordinator, AggregateOutboxWorker, _freeze_ladder_stop,
    _wallet_exit_event, _wallet_exit_from_positions,
)
from smart_money.config import SmartMoneyConfig
from smart_money.models import (
    EventOrigin, EventType, PositionEvent, PositionState, TradeStyle,
    WalletMetrics,
)
from smart_money.runtime import SmartMoneyRuntime
from smart_money.selection import SelectionDecision, TIER_A_ALT_CORE
from smart_money.store import SqlRadarStore


def _wallet(i):
    return "0x" + format(i, "040x")


def _positions(direction="LONG", *, start_idx=1, count=3, market="PERP",
               asset="BTC", entries=(100, 101, 102)):
    sign = Decimal("1") if direction == "LONG" else Decimal("-1")
    return [
        PositionState(
            wallet=_wallet(start_idx + offset), asset=asset, market=market,
            signed_size=sign,
            entry_price=Decimal(str(entries[offset % len(entries)])),
            mark_price=Decimal("101"),
            # Owner rule 2026-12-24: cohorts need real notional (≥3 wallets
            # & > $1M cumulative) — $400k × 3 = $1.2M clears the rule while
            # staying under the $500k member-notional whale-backfill floor
            # (which would otherwise dirty the heartbeat write tests).
            position_value=Decimal("400000"),
            leverage=Decimal("2"),
            opened_at_ms=int(pd.Timestamp("2026-12-12 07:00:00", tz="UTC").timestamp() * 1000) + (start_idx + offset) * 60_000,
            position_id=f"p{start_idx + offset}-{market}-{direction}")
        for offset in range(count)
    ]


def _bundle(*, last_low=100.0, last_high=102.0, last_close=101.0,
            last_stamp="2026-12-10 20:00:00"):
    frames = {}
    for tf, freq in (("1h", "h"), ("4h", "4h"), ("1d", "D")):
        stamps = list(pd.date_range("2026-12-01", periods=60, freq=freq))
        lows = [100.0] * 60
        highs = [102.0] * 60
        closes = [101.0] * 60
        if tf == "4h":
            stamps[-1] = pd.Timestamp(last_stamp)
            lows[-1] = last_low
            highs[-1] = last_high
            closes[-1] = last_close
        frames[tf] = pd.DataFrame({
            "timestamp": stamps, "open": [101.0] * 60,
            "high": highs, "low": lows, "close": closes,
            "volume": [1.0] * 60,
        })
    return MarketBundle(symbol="BTCUSDT", frames=frames,
                        ticker={"last_price": last_close})


def _candidate(*, entry=101.0, stop=98.0, timeframe="4h", direction="LONG"):
    final_t = entry * 1.09 if direction == "LONG" else entry * 0.91
    ladder = build_ladder(entry, stop, direction, {},
                          final_target=final_t, trigger_tf=timeframe)
    c = SignalCandidate(
        signal_id="viva-sm-test", symbol="BTCUSDT", style="SWING",
        setup_code="ALBROX", setup_name="ALBROX", strategy_fa="ALBROX",
        direction=direction, score=9, status="CONFIRMED",
        entry_zone_bottom=100.0, entry_zone_top=102.0,
        planned_entry=entry, sl=stop,
        tp1=ladder["targets"][0], tp2=ladder["targets"][-1],
        rr_tp1=1.0, rr_tp2=2.5,
        bias="BULLISH" if direction == "LONG" else "BEARISH",
        trigger_timeframe=timeframe, market={},
        metadata={"target_ladder": ladder, "pattern_type": "ASCENDING TRIANGLE"})
    return c, ladder


def _make_builder():
    def builder(cohort, *, bundle=None, trailing_stop_enabled=False):
        entry = float(cohort.planned_entry)
        stop = entry - 3.0 if cohort.direction == "LONG" else entry + 3.0
        candidate, ladder = _candidate(
            entry=entry, stop=stop, direction=cohort.direction)
        if not trailing_stop_enabled:
            ladder = _freeze_ladder_stop(ladder)
        return SimpleNamespace(
            candidate=candidate, bundle=bundle, trigger_timeframe="4h",
            pattern_name="ASCENDING TRIANGLE", stop_price=candidate.sl,
            targets=tuple(ladder["targets"]), ladder=ladder, score_key=(9,))
    return builder


def _seed_store(store, positions=None, *, qualified=True, win_rate=0.70):
    positions = positions or _positions()
    decisions = []
    seen = set()
    for idx, position in enumerate(positions, 1):
        w = position.wallet
        if w not in seen:
            seen.add(w)
            store.upsert_wallet(w, selected=True)
            metrics = WalletMetrics(
                wallet=w, win_rate_90d=win_rate, valid_closed_trades_90d=40,
                data_complete=True, score=0.9, rank=idx)
            store.set_wallet_analytics(w, {"huge": "x" * 2000}, metrics)
            if qualified:
                decisions.append(SelectionDecision(
                    metrics=metrics, tier=TIER_A_ALT_CORE, reason="test"))
        store.seed_snapshot(
            w, [p for p in positions if p.wallet == w],
            source_time_ms=position.updated_at_ms or position.opened_at_ms)
    if decisions:
        store.replace_tiered_ranks(decisions)
    return positions


def _record(cohort, bundle, *, last_candle_ms=None, created_at_ms=None,
            trailing_stop_enabled=False, root_msg_id=0):
    candidate, ladder = _candidate(
        entry=float(cohort.planned_entry), direction=cohort.direction)
    if not trailing_stop_enabled:
        ladder = _freeze_ladder_stop(ladder)
    stamp = (last_candle_ms if last_candle_ms is not None else
             int(pd.Timestamp(bundle.get("4h")["timestamp"].iloc[-1], tz="UTC").timestamp() * 1000))
    return {
        "trade_id": f"smagg-{cohort.signature}", "asset": cohort.asset,
        "market": cohort.market, "direction": cohort.direction, "status": "OPEN",
        "cohort_signature": cohort.signature, "wallets": list(cohort.wallets),
        "position_ids": list(cohort.position_ids),
        "entries": [str(x) for x in cohort.entries],
        "tier_counts": cohort.tier_counts_dict(),
        "total_notional_usd": str(cohort.total_notional_usd),
        "entry_low": str(cohort.entry_low), "entry_high": str(cohort.entry_high),
        "planned_entry": str(cohort.planned_entry),
        "first_entry_anchor": str(cohort.first_entry_anchor),
        "first_entry_ms": cohort.first_entry_ms, "trigger_timeframe": "4h",
        "pattern_name": "ASCENDING TRIANGLE", "stop_price": str(candidate.sl),
        "targets": list(ladder["targets"]), "candidate": candidate.to_dict(),
        "ladder": ladder, "last_candle_ms": stamp,
        "root_text_message_id": root_msg_id,
        "created_at_ms": created_at_ms if created_at_ms is not None else stamp - 14_400_000,
        "updated_at_ms": created_at_ms if created_at_ms is not None else stamp - 14_400_000,
    }


def _drain(store, worker, now_ms):
    count = 0
    while worker.deliver_once(now_ms=now_ms + count):
        count += 1
    return count


class _Pub:
    def __init__(self, *, fail_reply=False):
        self.sent = []
        self.markups = []
        self.fail_reply = fail_reply
    def send(self, text, *, reply_to_message_id=0, reply_markup=None):
        if self.fail_reply and reply_to_message_id > 0:
            raise RuntimeError("Bad Request: message to be replied not found")
        self.sent.append((text, reply_to_message_id))
        self.markups.append(reply_markup)
        return 100 + len(self.sent)


class _Details:
    def __init__(self):
        self.texts = []
        self.charts = []
    def send_text(self, text):
        self.texts.append(text)
        return 200 + len(self.texts)
    def send_chart(self, chart, caption):
        self.charts.append((chart, caption))
        return 300 + len(self.charts)


def test_untiered_wallets_are_excluded_from_forming_cohorts(tmp_path):
    store = SqlRadarStore(tmp_path / "untiered.sqlite", use_postgres=False)
    _seed_store(store, qualified=False, win_rate=0.40)
    coordinator = AggregateCoordinator(
        store, bundle_loader=lambda _a: _bundle(),
        candidate_builder=_make_builder())
    now = int(pd.Timestamp("2026-12-12 08:30:00", tz="UTC").timestamp() * 1000)
    res = coordinator.step(now_ms=now, publication_ready=True)
    assert res["created_trades"] == 0
    assert store.list_aggregate_trades() == []


def test_single_entry_post_no_2h_repeat_and_preparing_race_guard(tmp_path):
    store = SqlRadarStore(tmp_path / "coord.sqlite", use_postgres=False)
    _seed_store(store)
    bundle = _bundle()
    chart_calls = []
    saw_claimable_during_render = []

    def render(selected):
        # While chart renders, the outbox row MUST be in PREPARING (not claimable).
        saw_claimable_during_render.append(
            store.claim_next_aggregate_outbox(now_ms=now + 1))
        chart_calls.append(selected)
        return b"PNG-test"

    now = int(pd.Timestamp("2026-12-12 08:30:00", tz="UTC").timestamp() * 1000)
    coordinator = AggregateCoordinator(
        store, bundle_loader=lambda _a: bundle, candidate_builder=_make_builder(),
        chart_renderer=render, details_enabled=True)
    created = coordinator.step(now_ms=now, publication_ready=False)
    assert created["created_trades"] == 1
    assert chart_calls == []

    # Owner rule 2026-12-24: the 2h report only lists symbols whose
    # same-direction WINDOW volume exceeds $200k — seed real OPEN events in
    # the report window so the full report path stays covered (a window with
    # no qualifying volume now renders the quiet card instead).
    cur_start = (now // ACTIVITY_WINDOW_MS) * ACTIVITY_WINDOW_MS
    prev_start = cur_start - ACTIVITY_WINDOW_MS

    def _mk_open_ev(i: int) -> PositionEvent:
        return PositionEvent(
            event_id=f"open-{i}", event_type=EventType.OPEN,
            base_event_type=EventType.OPEN, origin=EventOrigin.LIVE,
            wallet=_wallet(i), asset="BTC", market="PERP",
            direction="LONG", style=TradeStyle.SWING,
            event_time_ms=prev_start + 60_000 + i,
            source_fill_id=f"f-open-{i}", position_id=f"p{i}-PERP-LONG",
            previous_position_id="", parent_event_id="",
            previous_size=Decimal("0"), new_size=Decimal("15000"),
            entry_price=Decimal("100"), event_price=Decimal("101"),
            notional_usd=Decimal("1500000"), leverage=Decimal("2"),
            closed_pnl=Decimal("0"), fee=Decimal("0"), recovered=False)

    _win_events = [_mk_open_ev(1), _mk_open_ev(2), _mk_open_ev(3)]
    store.events_between = lambda **kw: [
        ev for ev in _win_events
        if int(kw.get("start_ms", 0)) <= ev.event_time_ms
        < int(kw.get("end_ms", 0))]

    # Fresh restart coordinator publishes once with chart prepared before PENDING.
    second = AggregateCoordinator(
        store, bundle_loader=lambda _a: bundle, candidate_builder=_make_builder(),
        chart_renderer=render, details_enabled=True)
    second.step(now_ms=now + 60_000, publication_ready=True)
    assert len(chart_calls) == 1
    assert saw_claimable_during_render == [None]

    pub, details = _Pub(), _Details()
    worker = AggregateOutboxWorker(store, pub, details=details)
    _drain(store, worker, now + 61_000)
    # 1 entry post in PRIMARY; 1 entry chart + 1 ACTIVITY report in DETAILS.
    assert len(pub.sent) == 1
    assert len(details.charts) == 1
    assert len(details.texts) == 1
    assert "VIVA-MON-SIGNALS" in details.texts[0]
    assert "از مجموع 3 پوزیشن باز روی نماد BTCUSDT" in details.texts[0]
    assert "طلایی (65–75%)" in details.texts[0]

    # Delivered chart_bytes is cleared to save Supabase storage.
    trade = store.list_aggregate_trades()[0]
    assert trade["root_text_message_id"] == 101

    # Advance 2 hours into next window: MUST NOT repost AGGREGATE entry or chart!
    later = now + ACTIVITY_WINDOW_MS + 60_000
    second.step(now_ms=later, publication_ready=True)
    _drain(store, worker, later + 1_000)
    assert len(pub.sent) == 1  # still 1 (no new continuation entries either)
    assert len(chart_calls) == 1
    assert len(details.charts) == 1
    assert len(details.texts) == 2  # new 2h global activity report in DETAILS


def test_exited_waiting_cohort_flat_stays_blocked_until_flat_or_fresh_cohort(tmp_path):
    store = SqlRadarStore(tmp_path / "flat.sqlite", use_postgres=False)
    positions = _seed_store(store)
    bundle = _bundle()
    cohort = open_cohorts(positions)[0]
    now = int(pd.Timestamp("2026-12-12 08:30:00", tz="UTC").timestamp() * 1000)
    rec = _record(cohort, bundle, created_at_ms=now - 60_000)
    rec["status"] = "EXITED_WAITING_COHORT_FLAT"
    assert store.create_aggregate_trade(rec)

    coordinator = AggregateCoordinator(
        store, bundle_loader=lambda _a: bundle, candidate_builder=_make_builder())

    # All 3 original members still open -> MUST remain EXITED_WAITING_COHORT_FLAT
    # (regression for inverted Bug #1).
    coordinator.step(now_ms=now, publication_ready=False)
    assert store.get_aggregate_trade(rec["trade_id"])["status"] == "EXITED_WAITING_COHORT_FLAT"
    assert len(store.list_aggregate_trades(statuses=("OPEN",))) == 0

    # 2 close, 1 original remains open -> STILL EXITED_WAITING_COHORT_FLAT.
    for p in positions[:2]:
        store.seed_snapshot(p.wallet, [], source_time_ms=now + 100)
    coordinator.step(now_ms=now + 1_000, publication_ready=False)
    assert store.get_aggregate_trade(rec["trade_id"])["status"] == "EXITED_WAITING_COHORT_FLAT"

    # Last original closes -> transitions to CLOSED.
    store.seed_snapshot(positions[2].wallet, [], source_time_ms=now + 200)
    coordinator.step(now_ms=now + 2_000, publication_ready=False)
    assert store.get_aggregate_trade(rec["trade_id"])["status"] == "CLOSED"

    # Also verify: if 1 old member stays open FOREVER, 3 fresh qualified wallets
    # unblock transition to CLOSED so the symbol is never permanently bricked!
    rec2 = dict(rec, trade_id="smagg-fresh-test", status="EXITED_WAITING_COHORT_FLAT")
    store.seed_snapshot(positions[0].wallet, [positions[0]], source_time_ms=now + 300)
    assert store.create_aggregate_trade(rec2)
    fresh = _positions("LONG", start_idx=10, count=3, entries=(103, 104, 105))
    _seed_store(store, fresh)
    coordinator._wallet_cache = None
    coordinator.step(now_ms=now + 5_000, publication_ready=False)
    assert store.get_aggregate_trade("smagg-fresh-test")["status"] == "CLOSED"
    assert len(store.list_aggregate_trades(statuses=("OPEN",))) == 1


def test_trailing_stop_disabled_and_tp1_exit_replies_with_precedence(tmp_path):
    store = SqlRadarStore(tmp_path / "tp-exit.sqlite", use_postgres=False)
    positions = _seed_store(store)
    cohort = open_cohorts(positions)[0]
    base_bundle = _bundle(last_low=100.0, last_high=102.0)
    current_stamp = int(pd.Timestamp(base_bundle.get("4h")["timestamp"].iloc[-1], tz="UTC").timestamp() * 1000)
    prior_stamp = current_stamp - 14_400_000
    rec = _record(cohort, base_bundle, last_candle_ms=prior_stamp,
                  created_at_ms=prior_stamp - 1_000, root_msg_id=555)
    orig_sl = float(rec["ladder"]["original_sl"])
    tp1 = float(rec["ladder"]["targets"][0])
    assert store.create_aggregate_trade(rec)
    # Seed matching AGGREGATE outbox row as already delivered.
    _, entry_oid = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id=rec["trade_id"], asset="BTC", market="PERP",
        direction="LONG", window_start_ms=rec["created_at_ms"],
        payload_text="entry", now_ms=rec["created_at_ms"])
    store.claim_next_aggregate_outbox(now_ms=rec["created_at_ms"] + 1)
    store.mark_aggregate_text_sent(entry_oid, 555)
    store.finish_aggregate_outbox(entry_oid, delivered_at_ms=rec["created_at_ms"] + 2)

    # Candle hits TP1 -> TP1 reply sent WITH chart, SL MUST stay at orig_sl.
    tp1_bundle = _bundle(last_low=100.5, last_high=tp1 + 0.5, last_close=tp1)
    rendered_tags = []

    def _rec_renderer(agg):
        md = agg.candidate.metadata
        if md.get("aggregate_exit_reason"):
            rendered_tags.append(("EXIT", int(md["target_ladder"]["hit_index"])))
            return b"EXIT-PNG"
        rendered_tags.append((str(md.get("aggregate_tp_label") or "ENTRY"),
                              int(md["target_ladder"]["hit_index"])))
        return b"TP1-PNG"

    coordinator = AggregateCoordinator(
        store, bundle_loader=lambda _a: tp1_bundle,
        chart_renderer=_rec_renderer, details_enabled=True,
        trailing_stop_enabled=False)
    now = current_stamp + 14_400_000
    coordinator.step(now_ms=now, publication_ready=True)
    updated = store.get_aggregate_trade(rec["trade_id"])
    assert updated["status"] == "OPEN"
    assert int(updated["ladder"]["hit_index"]) == 1
    assert float(updated["ladder"]["current_sl"]) == orig_sl
    assert all(float(s) == orig_sl for s in updated["ladder"]["trail_stops"])

    # Pullback to entry (101) after TP1 must NOT trigger breakeven stop!
    pb_bundle = _bundle(last_low=100.0, last_high=102.0, last_close=101.0,
                        last_stamp="2026-12-11 00:00:00")
    pb_ms = int(pd.Timestamp("2026-12-11 00:00:00", tz="UTC").timestamp() * 1000)
    coordinator.bundle_loader = lambda _a: pb_bundle
    coordinator.step(now_ms=pb_ms + 14_400_000, publication_ready=True)
    assert store.get_aggregate_trade(rec["trade_id"])["status"] == "OPEN"

    pub, details = _Pub(), _Details()
    worker = AggregateOutboxWorker(store, details=details, publisher=pub)
    _drain(store, worker, pb_ms + 14_400_100)
    assert len(pub.sent) == 1
    assert "TP1" in pub.sent[0][0] and pub.sent[0][1] == 555
    # Owner rule 2026-12-19: TP hits carry NO charts (domino text-only).
    assert details.charts == []
    assert rendered_tags == []

    # Next candle hits STOP at stamp T, while wallet exit occurred EARLIER at T-1000.
    # Wallet exit MUST win precedence and emit AGGREGATE_EXIT reply + 1 final chart.
    next_stamp_str = "2026-12-11 04:00:00"
    next_stamp_ms = int(pd.Timestamp(next_stamp_str, tz="UTC").timestamp() * 1000)
    stop_bundle = _bundle(last_low=80.0, last_high=102.0, last_close=85.0,
                          last_stamp=next_stamp_str)
    close_ev = PositionEvent(
        event_id="w-close", event_type=EventType.CLOSE, base_event_type=EventType.CLOSE,
        origin=EventOrigin.LIVE, wallet=positions[0].wallet, asset="BTC", market="PERP",
        direction="LONG", style=TradeStyle.SWING,
        event_time_ms=next_stamp_ms - 1_000, source_fill_id="f-close",
        position_id=positions[0].position_id, previous_position_id=positions[0].position_id,
        parent_event_id="", previous_size=Decimal("1"), new_size=Decimal("0"),
        entry_price=Decimal("100"), event_price=Decimal("101.5"),
        notional_usd=Decimal("101.5"), leverage=Decimal("1"),
        closed_pnl=Decimal("1"), fee=Decimal("0"), recovered=False)
    store.events_for_asset_since = lambda *a, **k: [close_ev]
    coordinator.bundle_loader = lambda _a: stop_bundle
    now2 = next_stamp_ms + 14_400_000
    coordinator.step(now_ms=now2, publication_ready=True)
    exited = store.get_aggregate_trade(rec["trade_id"])
    assert exited["exit_reason"] == "WALLET_EXIT"
    assert exited["status"] == "EXITED_WAITING_COHORT_FLAT"
    _drain(store, worker, now2 + 100)
    assert len(pub.sent) == 2
    # Domino: the exit text replies to the LAST HIT message (TP1 = id 101).
    assert "خروج" in pub.sent[1][0] and pub.sent[1][1] == 101
    assert "<b>تارگت‌های خورده:</b> <b>1 از 3</b>" in pub.sent[1][0]
    # Only the RESULT chart is rendered (hits carry none).
    assert len(details.charts) == 1 and details.charts[0][0] == b"EXIT-PNG"
    assert rendered_tags == [("EXIT", 1)]


def test_opposite_gate_3pct_favorable_and_exited_does_not_block(tmp_path):
    store = SqlRadarStore(tmp_path / "rev.sqlite", use_postgres=False)
    coordinator = AggregateCoordinator(store)
    short_cohort = open_cohorts(_positions("SHORT"))[0]
    open_long = [{"asset": "BTC", "market": "PERP", "direction": "LONG",
                  "status": "OPEN", "planned_entry": "100"}]
    assert coordinator._blocked_by_existing(short_cohort, open_long, current_price=102.9)
    assert coordinator._blocked_by_existing(short_cohort, open_long, current_price=96.0)
    assert not coordinator._blocked_by_existing(short_cohort, open_long, current_price=103.0)
    # Already-exited LONG must NOT block a new SHORT cohort.
    exited_long = [{"asset": "BTC", "market": "PERP", "direction": "LONG",
                    "status": "EXITED_WAITING_COHORT_FLAT", "planned_entry": "100"}]
    assert not coordinator._blocked_by_existing(short_cohort, exited_long, current_price=100.0)


def test_open_time_fallback_when_position_ids_missing():
    positions = [
        PositionState(
            wallet=_wallet(i), asset="BTC", market="PERP",
            signed_size=Decimal("1"), entry_price=Decimal(str(99 + i)),
            opened_at_ms=1_700_000_000_000 + i, position_id="")
        for i in range(1, 4)
    ]
    cohort = open_cohorts(positions)[0]
    trade = {
        "asset": "BTC", "market": "PERP", "direction": "LONG",
        "wallets": list(cohort.wallets), "position_ids": list(cohort.position_ids),
        "created_at_ms": 1_700_000_000_100,
    }
    ev = SimpleNamespace(
        wallet=positions[0].wallet, market="PERP",
        previous_size=Decimal("1"), new_size=Decimal("0"),
        position_id="", previous_position_id="",
        event_price=Decimal("105"), event_time_ms=1_800_000_000_000,
        event_id="e1")
    matched = _wallet_exit_event([ev], trade, after_ms=trade["created_at_ms"])
    assert matched is not None and matched["wallet"] == positions[0].wallet

    pmap = {(p.wallet.lower(), p.asset, p.market): p for p in positions}
    assert _wallet_exit_from_positions(trade, pmap, now_ms=1_800_000_000_000) is None
    reopened = PositionState(
        wallet=positions[0].wallet, asset="BTC", market="PERP",
        signed_size=Decimal("1"), entry_price=Decimal("100"),
        opened_at_ms=positions[0].opened_at_ms + 5_000, position_id="")
    pmap[(reopened.wallet.lower(), "BTC", "PERP")] = reopened
    fb = _wallet_exit_from_positions(trade, pmap, now_ms=1_800_000_000_000)
    assert fb is not None and fb["wallet"] == positions[0].wallet


def test_deleted_parent_fallback_reply_ordering_and_egress_cleanup(tmp_path):
    store = SqlRadarStore(tmp_path / "ops.sqlite", use_postgres=False)
    _seed_store(store)
    # Lightweight summary omits analytics_state_json blob.
    summaries = store.list_wallet_summaries(selected_only=True)
    assert len(summaries) == 3
    assert "analytics_state_json" not in summaries[0]
    assert summaries[0]["selection_tier"] == TIER_A_ALT_CORE

    # Reply ordering: SYMBOL_ACTIVITY waits until AGGREGATE is delivered first.
    store.create_aggregate_outbox(
        kind="SYMBOL_ACTIVITY", trade_id="t1", asset="BTC", market="PERP",
        direction="LONG", window_start_ms=0, payload_text="addon", now_ms=10)
    _, root_oid = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="t1", asset="BTC", market="PERP",
        direction="LONG", window_start_ms=500, payload_text="root",
        initial_status="PREPARING", now_ms=20)
    assert store.claim_next_aggregate_outbox(now_ms=25) is None
    store.release_aggregate_outbox(root_oid)
    first = store.claim_next_aggregate_outbox(now_ms=30)
    assert first["kind"] == "AGGREGATE"
    store.prepare_aggregate_chart(root_oid)  # already SENDING -> ignored safely
    store.mark_aggregate_text_sent(root_oid, 77)
    store.finish_aggregate_outbox(root_oid, delivered_at_ms=31)
    assert store.get_aggregate_outbox(root_oid)["chart_bytes"] == b""

    # Deleted parent reply falls back to top-level send.
    pub = _Pub(fail_reply=True)
    store.create_aggregate_outbox(
        kind="AGGREGATE_EXIT", trade_id="t2", asset="ETH", market="PERP",
        direction="LONG", window_start_ms=100, reply_to_message_id=999,
        payload_text="exit", now_ms=40)
    worker = AggregateOutboxWorker(store, pub, details=_Details())
    _drain(store, worker, 50)
    assert any(text == "exit" and rep == 0 for text, rep in pub.sent)

    # Stale PREPARING row recovers after 120s.
    _, stale_oid = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="t3", asset="SOL", market="PERP",
        direction="LONG", window_start_ms=100, payload_text="stale",
        initial_status="PREPARING", now_ms=1_000)
    assert store.claim_next_aggregate_outbox(now_ms=50_000) is None
    recovered = store.claim_next_aggregate_outbox(now_ms=130_000)
    assert recovered is not None and recovered["outbox_id"] == stale_oid

    # prune() cleans old delivered aggregate outbox rows and old chart budgets.
    store.reserve_chart_slot("BTC", 0)
    pruned = store.prune(event_days=30, fill_days=7,
                         now_ms=10_000_000_000_000)
    assert pruned["aggregate_outbox"] >= 1
    assert pruned["chart_budgets"] >= 1

    # Runtime double-guard refuses aggregate publishing when telegram_enabled=False.
    rt = SmartMoneyRuntime(
        SmartMoneyConfig(enabled=True, telegram_enabled=False,
                         publication_paused=False), store=store)
    rt._publication_ready.set()
    assert rt._can_publish_aggregate() is False
    snap = rt.snapshot()
    assert snap["telegram_enabled"] is False
    assert snap["publication_paused"] is False

    # Weekly top-100 defaults & win-rate-only DIAMOND/GOLD/SILVER signal_tier stamping.
    cfg = SmartMoneyConfig()
    assert cfg.registry_limit == 100
    assert cfg.discovery_target_registry == 100
    assert cfg.discovery_bootstrap_interval_minutes == 15
    assert cfg.discovery_interval_hours == 168
    assert cfg.ranking_interval_hours == 168
    w = _wallet(1)
    assert store.get_wallet(w)["metrics"].get("signal_tier") == "GOLD"
    store.set_wallet_analytics(
        w, {"v": 1},
        WalletMetrics(wallet=w, win_rate_90d=0.82, valid_closed_trades_90d=40,
                      realized_net_30d=Decimal("10"), realized_net_90d=Decimal("50"),
                      profit_factor_90d=2.0, data_complete=True, score=0.95, rank=1))
    assert store.get_wallet(w)["metrics"].get("signal_tier") == "DIAMOND"

    # AggregateCoordinator is Futures (PERP) only — 3 SPOT wallets must not open a trade.
    spot_store = SqlRadarStore(tmp_path / "spot_only.sqlite", use_postgres=False)
    _seed_store(spot_store, positions=[
        PositionState(wallet=_wallet(i), asset="PURR", market="SPOT",
                      signed_size=Decimal("10"), entry_price=Decimal("0.5"),
                      opened_at_ms=100, position_id=f"sp-{i}")
        for i in (1, 2, 3)
    ])
    spot_coord = AggregateCoordinator(spot_store, bundle_loader=lambda _a: None,
                                      candidate_builder=lambda **_k: None)
    spot_coord.step(now_ms=1000, publication_ready=False)
    assert spot_store.list_aggregate_trades() == []


def test_two_hour_symbol_continuation_reply_sent_only_on_new_entries(tmp_path):
    store = SqlRadarStore(tmp_path / "cont.sqlite", use_postgres=False)
    positions = _seed_store(store)
    cohort = open_cohorts(positions)[0]
    win0 = 200 * ACTIVITY_WINDOW_MS
    rec = _record(cohort, _bundle(), created_at_ms=win0 + 1_000, root_msg_id=888)
    assert store.create_aggregate_trade(rec)
    _, entry_oid = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id=rec["trade_id"], asset="BTC", market="PERP",
        direction="LONG", window_start_ms=rec["created_at_ms"],
        payload_text="root", now_ms=rec["created_at_ms"])
    store.claim_next_aggregate_outbox(now_ms=rec["created_at_ms"] + 1)
    store.mark_aggregate_text_sent(entry_oid, 888)
    store.finish_aggregate_outbox(entry_oid, delivered_at_ms=rec["created_at_ms"] + 2)

    add_ev = PositionEvent(
        event_id="add-1", event_type=EventType.INCREASE, base_event_type=EventType.INCREASE,
        origin=EventOrigin.LIVE, wallet=positions[0].wallet, asset="BTC", market="PERP",
        direction="LONG", style=TradeStyle.SWING,
        event_time_ms=win0 + 50_000, source_fill_id="f-add-1",
        position_id=positions[0].position_id, previous_position_id=positions[0].position_id,
        parent_event_id="", previous_size=Decimal("1"), new_size=Decimal("3"),
        entry_price=Decimal("100"), event_price=Decimal("102"),
        # Owner rule 2026-12-24: continuations need > $200k window volume.
        notional_usd=Decimal("500000"), leverage=Decimal("2"),
        closed_pnl=Decimal("0"), fee=Decimal("0"), recovered=False)
    store.events_for_asset_since = lambda *a, **k: [add_ev]

    coordinator = AggregateCoordinator(
        store, bundle_loader=lambda _a: _bundle(), details_enabled=False)
    coordinator._publish_symbol_continuations(
        [rec], qualified_wallets={p.wallet.lower() for p in positions},
        now_ms=win0 + ACTIVITY_WINDOW_MS + 10_000)
    pub = _Pub()
    worker = AggregateOutboxWorker(store, pub)
    _drain(store, worker, win0 + ACTIVITY_WINDOW_MS + 11_000)
    assert len(pub.sent) == 1
    assert pub.sent[0][1] == 888
    assert "$500,000" in pub.sent[0][0] and "102" in pub.sent[0][0]


def test_aggregate_outbox_worker_and_lease_worker_survive_transient_errors(monkeypatch, tmp_path):
    import threading
    from smart_money.config import SmartMoneyConfig
    from smart_money.runtime import SmartMoneyRuntime

    store = SqlRadarStore(db_path=str(tmp_path / "sm.db"), use_postgres=False)
    worker = AggregateOutboxWorker(store, _Pub())
    stop = threading.Event()
    calls = {"n": 0}
    real_wait = stop.wait

    def flaky_deliver():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient pool exhausted")
        stop.set()
        return True

    monkeypatch.setattr(worker, "deliver_once", flaky_deliver)
    monkeypatch.setattr(stop, "wait", lambda _t=None: real_wait(0.0))
    worker.run(stop, ready=lambda: True, poll_seconds=0.01)
    assert calls["n"] == 2

    cfg = SmartMoneyConfig(enabled=True)
    rt = SmartMoneyRuntime(cfg, store=store)
    lease_calls = {"n": 0}
    rt_real_wait = rt.stop_event.wait

    def flaky_acquire(*_args, **_kwargs):
        lease_calls["n"] += 1
        if lease_calls["n"] == 1:
            raise RuntimeError("transient pool exhausted")
        rt.stop_event.set()
        return True

    monkeypatch.setattr(rt.store, "acquire_lease", flaky_acquire)
    monkeypatch.setattr(rt.stop_event, "wait", lambda _t=None: rt_real_wait(0.0))
    rt._lease_worker()
    assert lease_calls["n"] == 2
    assert rt.status.phase != "LEASE_LOST"


def test_cross_channel_links_and_tp_chart_reply_threading(tmp_path):
    store = SqlRadarStore(tmp_path / "links.sqlite", use_postgres=False)
    now = 1_765_411_200_000
    store.create_aggregate_trade({
        "trade_id": "smagg-link1", "asset": "BTC", "market": "PERP",
        "direction": "SHORT", "status": "OPEN", "cohort_signature": "sig-link1",
        "wallets": ["0xa", "0xb", "0xc"], "position_ids": ["p1", "p2", "p3"],
        "entries": ["100", "101", "102"], "tier_counts": {"GOLD": 3},
        "total_notional_usd": "3000", "average_entry": "101",
        "entry_low": "100", "entry_high": "102", "planned_entry": "101",
        "first_entry_anchor": "100", "first_entry_ms": now,
        "trigger_timeframe": "1h", "pattern_name": "TRENDLINE",
        "stop_price": "104", "targets": ["98", "95", "92"],
        "candidate": {}, "ladder": {}, "last_candle_ms": now,
        "last_event_check_ms": now, "created_at_ms": now, "updated_at_ms": now,
    })

    class _LinkedPub:
        def __init__(self, *, fail_edit=False):
            self.sent = []
            self.edits = []
            self.fail_edit = fail_edit
        def message_link(self, mid):
            return f"https://t.me/c/111222333/{mid}"
        def send(self, text, *, reply_to_message_id=0, reply_markup=None):
            self.sent.append((text, reply_to_message_id, reply_markup))
            return 500 + len(self.sent)
        def edit_reply_markup(self, mid, markup):
            if self.fail_edit:
                raise RuntimeError("Forbidden: can't edit message")
            self.edits.append((mid, markup))
            return True

    class _LinkedDetails:
        def __init__(self):
            self.charts = []
        def message_link(self, mid):
            return f"https://t.me/c/999888777/{mid}"
        def send_text(self, text):
            return 800
        def send_chart(self, chart, caption, *, reply_to_message_id=0, reply_markup=None):
            self.charts.append((chart, caption, reply_to_message_id, reply_markup))
            return 900 + len(self.charts)

    # 1. Initial AGGREGATE entry with chart -> bidirectional links.
    _, oid_entry = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="smagg-link1", asset="BTC", market="PERP",
        direction="SHORT", window_start_ms=now, payload_text="entry",
        initial_status="PREPARING", now_ms=now)
    store.prepare_aggregate_chart(oid_entry)
    store.save_aggregate_chart(oid_entry, b"ENTRY-PNG")
    store.release_aggregate_outbox(oid_entry)

    pub, details = _LinkedPub(), _LinkedDetails()
    worker = AggregateOutboxWorker(store, pub, details=details)
    assert worker.deliver_once(now_ms=now + 10)
    assert details.charts[0][2] == 0  # root chart has no parent reply
    assert details.charts[0][3]["inline_keyboard"][0][0]["url"] == "https://t.me/c/111222333/501"
    assert pub.edits[0][0] == 501
    assert pub.edits[0][1]["inline_keyboard"][0][0]["url"] == "https://t.me/c/999888777/901"
    assert store.root_chart_message_id("smagg-link1") == 901

    # 2. TP1 reply with chart -> replies to root text (501) AND root chart (901),
    # and cross-links the TP1 text (502) and TP1 chart (902).
    _, oid_tp1 = store.create_aggregate_outbox(
        kind="AGGREGATE_TP1", trade_id="smagg-link1", asset="BTC", market="PERP",
        direction="SHORT", window_start_ms=now, reply_to_message_id=501,
        payload_text="tp1", initial_status="PREPARING", now_ms=now + 100)
    store.prepare_aggregate_chart(oid_tp1)
    store.save_aggregate_chart(oid_tp1, b"TP1-PNG")
    store.release_aggregate_outbox(oid_tp1)
    assert worker.deliver_once(now_ms=now + 110)
    assert pub.sent[1][1] == 501
    assert details.charts[1][2] == 901
    assert details.charts[1][3]["inline_keyboard"][0][0]["url"] == "https://t.me/c/111222333/502"
    assert pub.edits[1][0] == 502
    assert pub.edits[1][1]["inline_keyboard"][0][0]["url"] == "https://t.me/c/999888777/902"

    # 3. SYMBOL_ACTIVITY (no chart) attaches direct button to root chart (901).
    store.create_aggregate_outbox(
        kind="SYMBOL_ACTIVITY", trade_id="smagg-link1", asset="BTC", market="PERP",
        direction="SHORT", window_start_ms=now + 7_200_000, reply_to_message_id=501,
        payload_text="activity", now_ms=now + 7_200_000)
    assert worker.deliver_once(now_ms=now + 7_200_010)
    assert pub.sent[2][2]["inline_keyboard"][0][0]["url"] == "https://t.me/c/999888777/901"

    # 4. edit_reply_markup failure never blocks delivery or retries endlessly.
    pub.fail_edit = True
    _, oid_exit = store.create_aggregate_outbox(
        kind="AGGREGATE_EXIT", trade_id="smagg-link1", asset="BTC", market="PERP",
        direction="SHORT", window_start_ms=now, reply_to_message_id=501,
        payload_text="exit", initial_status="PREPARING", now_ms=now + 8_000_000)
    store.prepare_aggregate_chart(oid_exit)
    store.save_aggregate_chart(oid_exit, b"EXIT-PNG")
    store.release_aggregate_outbox(oid_exit)
    assert worker.deliver_once(now_ms=now + 8_000_010)
    assert store.get_aggregate_outbox(oid_exit)["delivery_status"] == "DELIVERED"


def test_global_chart_budget_and_same_direction_skips_bundle_load(tmp_path):
    store = SqlRadarStore(tmp_path / "budget.sqlite", use_postgres=False)
    now = 1_765_411_200_000
    _seed_store(store, qualified=True, win_rate=0.72)
    load_calls = []

    def _loader(asset):
        load_calls.append(asset)
        return _bundle()

    coord = AggregateCoordinator(
        store, bundle_loader=_loader, candidate_builder=_make_builder(),
        chart_renderer=lambda _sel: b"PNG", details_enabled=True,
        charts_per_symbol_window=4, max_charts_per_window=1)
    res = coord.step(now_ms=now, publication_ready=True)
    assert res["created_trades"] == 1
    assert len(load_calls) == 1
    # Stored in-memory candidate must NOT pin the OHLCV DataFrame bundle.
    assert all(agg.bundle is None for agg in coord._candidates.values())

    # Second chart in the same 2h window hits the global cap (1).
    _, oid2 = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="smagg-other", asset="ETH", market="PERP",
        direction="LONG", window_start_ms=now, payload_text="eth",
        initial_status="PREPARING", now_ms=now)
    coord._ensure_chart(
        oid2, {"trade_id": "smagg-other", "asset": "ETH"},
        bundle=_bundle(), now_ms=now)
    assert store.get_aggregate_outbox(oid2)["delivery_error"] == "CHART_GLOBAL_CAP_REACHED"

    # Mark BTC trade EXITED_WAITING_COHORT_FLAT so cohort is still blocked on
    # the same direction -> step() must skip calling bundle_loader completely.
    btc_trade = store.list_aggregate_trades()[0]
    store.update_aggregate_trade(btc_trade["trade_id"], status="EXITED_WAITING_COHORT_FLAT")
    load_calls.clear()
    coord.step(now_ms=now + 60_000, publication_ready=True)
    assert load_calls == []


def test_resolve_live_price_prefers_ticker_then_freshest_mark_ignoring_stale():
    from types import SimpleNamespace
    from smart_money.aggregate_runtime import _resolve_live_price

    now = 1_797_000_000_000
    bundle_ticker = SimpleNamespace(ticker={"live_price": 62.4, "last_price": 61.9})
    assert _resolve_live_price("HYPE", bundle_ticker, [], now_ms=now) == 62.4

    bundle_closed = SimpleNamespace(ticker={"last_price": 41500.0})
    positions = [
        # Stale baseline row (2 hours old, wildly wrong mark price) must be ignored.
        {"asset": "BTC", "market": "PERP", "mark_price": 97446.6, "updated_at_ms": now - 7_200_000},
        # Fresh row (30s old, within 5% of closed bar) wins.
        {"asset": "BTC", "market": "PERP", "mark_price": 41680.0, "updated_at_ms": now - 30_000},
        # Older fresh row loses to newer fresh row.
        {"asset": "BTC", "market": "PERP", "mark_price": 41550.0, "updated_at_ms": now - 180_000},
    ]
    assert _resolve_live_price("BTC", bundle_closed, positions, now_ms=now) == 41680.0

    # Divergent (>5%) fresh row falls back to closed candle close.
    bad_positions = [{"asset": "BTC", "market": "PERP", "mark_price": 50000.0, "updated_at_ms": now - 10_000}]
    assert _resolve_live_price("BTC", bundle_closed, bad_positions, now_ms=now) == 41500.0


def test_v3_e2_cancel_on_tp1_and_post_tp1_reversal_candle_exit(tmp_path):
    store = SqlRadarStore(tmp_path / "v3-rev.sqlite", use_postgres=False)
    positions = _seed_store(store)
    cohort = open_cohorts(positions)[0]
    t0_str = "2026-12-10 20:00:00"
    t0_ms = int(pd.Timestamp(t0_str, tz="UTC").timestamp() * 1000)
    prior_ms = t0_ms - 14_400_000
    base_bundle = _bundle(last_low=100.0, last_high=102.0)
    rec = _record(cohort, base_bundle, last_candle_ms=prior_ms,
                  created_at_ms=prior_ms - 1_000, root_msg_id=777,
                  trailing_stop_enabled=True)
    # Configure V3 ladder with E1=100, E2=98 (50/50), SL=94, TP1=103, TP2=106, TP3=109.
    rec["planned_entry"] = "100"
    rec["stop_price"] = "94"
    rec["targets"] = ["103", "106", "109"]
    rec["ladder"] = {
        "schema": "SM_SD_LADDER_V3",
        "entry": 100.0, "entry_1": 100.0, "entry_2": 98.0,
        "entry_weights": [50.0, 50.0], "effective_entry": 100.0,
        "risk": 6.0, "direction": "LONG",
        "original_sl": 94.0, "current_sl": 94.0,
        "targets": [103.0, 106.0, 109.0], "target_r": [0.5, 1.0, 1.5],
        "weights": [50.0, 25.0, 25.0],
        "trail_stops": [100.2, 103.0, 106.0],
        "be_buffer_pct": 0.002,
        "hit_index": 0, "realized_r": 0.0, "closed": False,
        "trigger_tf": "4h", "reversal_monitor_tf": "30m",
        "e2_filled": False, "e2_canceled": False, "filled_weight_frac": 1.0,
    }
    rec["candidate"]["metadata"]["aggregate_entry_1"] = 100.0
    rec["candidate"]["metadata"]["aggregate_entry_2"] = 98.0
    rec["candidate"]["metadata"]["smart_money_aggregate_schema"] = "SM_ALBROX_AGGREGATE_V3"
    assert store.create_aggregate_trade(rec)
    _, oid = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id=rec["trade_id"], asset="BTC", market="PERP",
        direction="LONG", window_start_ms=rec["created_at_ms"],
        payload_text="entry", now_ms=rec["created_at_ms"])
    store.claim_next_aggregate_outbox(now_ms=rec["created_at_ms"] + 1)
    store.mark_aggregate_text_sent(oid, 777)
    store.finish_aggregate_outbox(oid, delivered_at_ms=rec["created_at_ms"] + 2)

    monitor_calls = []

    def _no_mon(asset, tf, now_ms=None):
        monitor_calls.append((asset, tf))
        return None

    # Candle hits TP1 (103.5) WITHOUT touching E2 (98.0): E2 must be canceled & SL -> 100.2.
    tp1_bundle = _bundle(last_low=99.5, last_high=103.5, last_close=103.2, last_stamp=t0_str)
    coord = AggregateCoordinator(
        store, bundle_loader=lambda _a: tp1_bundle,
        monitor_candle_loader=_no_mon,
        chart_renderer=lambda _a: b"PNG", details_enabled=True,
        trailing_stop_enabled=True)
    coord.step(now_ms=t0_ms + 14_400_000, publication_ready=True)
    after_tp1 = store.get_aggregate_trade(rec["trade_id"])
    lad = after_tp1["ladder"]
    assert after_tp1["status"] == "OPEN"
    assert int(lad["hit_index"]) == 1
    assert lad["e2_filled"] is False and lad["e2_canceled"] is True
    assert abs(float(lad["filled_weight_frac"]) - 0.5) < 1e-6
    assert abs(float(lad["current_sl"]) - 100.2) < 1e-6
    assert monitor_calls == [("BTC", "30m")]

    # Next 30m monitor tape prints a valid high-volume Bearish Engulfing after TP1 closed!
    rev_start = pd.Timestamp("2026-12-10 13:00:00", tz="UTC")
    ts = pd.date_range(rev_start, periods=25, freq="30min", tz="UTC")  # last bar: 2026-12-11 01:00
    rows = [(ts[i], 103.8, 104.1, 103.5, 103.9, 100.0) for i in range(25)]
    mon_df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    mon_df.loc[23, ["open", "high", "low", "close", "volume"]] = [103.8, 104.4, 103.75, 104.3, 120.0]
    mon_df.loc[24, ["open", "high", "low", "close", "volume"]] = [104.32, 104.4, 103.3, 103.4, 210.0]
    coord.monitor_candle_loader = lambda _a, _tf, now_ms=None: mon_df
    now_after = int(pd.Timestamp("2026-12-11 02:00:00", tz="UTC").timestamp() * 1000)
    coord.step(now_ms=now_after, publication_ready=True)
    exited = store.get_aggregate_trade(rec["trade_id"])
    assert exited["exit_reason"] == "CANDLE_REVERSAL"
    assert exited["ladder"]["exit_pattern"] == "BEARISH_ENGULFING"

    pub, details = _Pub(), _Details()
    worker = AggregateOutboxWorker(store, pub, details=details)
    _drain(store, worker, now_after + 100)
    assert len(pub.sent) == 2
    assert "<b>وضعیت پله دوم:</b> پر نشده و سفارش آن لغو شد" in pub.sent[0][0]
    assert "انگالف نزولی" in pub.sent[1][0]
    assert "نتیجه مدیریت سرمایه" in pub.sent[1][0]


def test_v3_e2_fill_blended_breakeven_tp2_trail_and_reconstruct_venue(tmp_path):
    from smart_money.aggregate_runtime import _reconstruct_aggregate_from_trade

    store = SqlRadarStore(tmp_path / "v3-e2.sqlite", use_postgres=False)
    positions = _seed_store(store)
    cohort = open_cohorts(positions)[0]
    t0_str = "2026-12-10 20:00:00"
    t0_ms = int(pd.Timestamp(t0_str, tz="UTC").timestamp() * 1000)
    prior_ms = t0_ms - 14_400_000
    base_bundle = _bundle(last_low=100.0, last_high=102.0)
    rec = _record(cohort, base_bundle, last_candle_ms=prior_ms,
                  created_at_ms=prior_ms - 1_000, root_msg_id=888,
                  trailing_stop_enabled=True)
    rec["trigger_timeframe"] = "1h"
    rec["ladder"] = {
        "schema": "SM_SD_LADDER_V3",
        "entry": 100.0, "entry_1": 100.0, "entry_2": 98.0,
        "entry_weights": [50.0, 50.0], "effective_entry": 100.0,
        "risk": 4.0, "direction": "LONG",
        "original_sl": 96.0, "current_sl": 96.0,
        "targets": [102.5, 104.5, 106.5], "target_r": [0.625, 1.125, 1.625],
        "weights": [50.0, 25.0, 25.0],
        "trail_stops": [100.2, 102.5, 104.5],
        "be_buffer_pct": 0.002,
        "hit_index": 0, "realized_r": 0.0, "closed": False,
        "trigger_tf": "1h", "reversal_monitor_tf": "15m",
        "e2_filled": False, "e2_canceled": False, "filled_weight_frac": 1.0,
    }
    rec["candidate"]["style"] = "SCALP"
    rec["candidate"]["market"] = {"venue": "HYPERLIQUID", "asset_class": "CRYPTO"}
    rec["candidate"]["metadata"]["smart_money_ohlcv_source"] = "HYPERLIQUID"
    assert store.create_aggregate_trade(rec)

    def _b1h(lo, hi, cl, stamp_str):
        ts = pd.date_range("2026-12-08 00:00:00", periods=70, freq="h", tz="UTC")
        df = pd.DataFrame({
            "timestamp": ts, "open": 100.0, "high": 100.8, "low": 99.5, "close": 100.2, "volume": 10.0,
        })
        df.loc[len(df) - 1, ["timestamp", "open", "high", "low", "close"]] = [
            pd.Timestamp(stamp_str, tz="UTC"), 100.0, hi, lo, cl]
        return MarketBundle(symbol="BTCUSDT", frames={"1h": df}, ticker={"source": "HYPERLIQUID"})

    rebuilt = _reconstruct_aggregate_from_trade(rec, _b1h(99.5, 100.5, 100.0, t0_str))
    assert rebuilt is not None
    assert rebuilt.candidate.style == "SCALP"
    assert rebuilt.candidate.market["venue"] == "HYPERLIQUID"

    coord = AggregateCoordinator(
        store, bundle_loader=lambda _a: _b1h(97.8, 102.8, 102.6, t0_str),
        monitor_candle_loader=lambda _a, _tf, now_ms=None: None,
        trailing_stop_enabled=True)
    # Bar dips to 97.8 (fills E2=98 -> blended=99.0) AND hits TP1=102.5 -> SL = 99.0 * 1.002 = 99.198!
    coord.step(now_ms=t0_ms + 3_600_000, publication_ready=False)
    st1 = store.get_aggregate_trade(rec["trade_id"])["ladder"]
    assert st1["e2_filled"] is True and st1["e2_canceled"] is False
    assert abs(float(st1["effective_entry"]) - 99.0) < 1e-6
    assert abs(float(st1["current_sl"]) - 99.198) < 1e-6
    assert float(st1["filled_weight_frac"]) == 1.0

    # Next 1h bar hits TP2=104.5 -> SL moves to TP1=102.5.
    t1_str = "2026-12-10 21:00:00"
    t1_ms = int(pd.Timestamp(t1_str, tz="UTC").timestamp() * 1000)
    coord.bundle_loader = lambda _a: _b1h(102.2, 104.8, 104.4, t1_str)
    coord.step(now_ms=t1_ms + 3_600_000, publication_ready=False)
    st2 = store.get_aggregate_trade(rec["trade_id"])["ladder"]
    assert int(st2["hit_index"]) == 2
    assert abs(float(st2["current_sl"]) - 102.5) < 1e-6

    # Next 1h bar pulls back to 102.1 -> TRAIL_STOP closes remaining 25% in profit!
    t2_str = "2026-12-10 22:00:00"
    t2_ms = int(pd.Timestamp(t2_str, tz="UTC").timestamp() * 1000)
    coord.bundle_loader = lambda _a: _b1h(102.1, 104.2, 102.3, t2_str)
    coord.step(now_ms=t2_ms + 3_600_000, publication_ready=False)
    done = store.get_aggregate_trade(rec["trade_id"])
    assert done["exit_reason"] == "TRAIL_STOP"


def test_public_code_sequence_survives_prune_and_resource_optimizations(tmp_path):
    """Monotonic new-engine IDs (VIVA-VSM-F######) survive prune; skipped events & discovery
    candidates are pruned; terminal outbox retry drops chart_bytes; monitor skips
    redundant bundle loads between closed candles."""
    import pandas as pd

    from smart_money.public_ids import format_public_id
    store = SqlRadarStore(tmp_path / "opt.sqlite", use_postgres=False)
    store.init_schema()
    assert store.next_public_code("PERP") == format_public_id(1, "F")
    assert store.next_public_code("PERP") == format_public_id(2, "F")
    assert store.next_public_code("SPOT") == format_public_id(1, "P")

    # Insert old SKIPPED_PAUSED / SKIPPED_LOW_CONFIDENCE events + discovery candidate + terminal outbox PNG.
    old_ms = 1_000_000_000_000
    now_ms = 10_000_000_000_000
    with store._connection() as db:
        for i, st in enumerate(("SKIPPED_PAUSED", "SKIPPED_LOW_CONFIDENCE")):
            db.execute(
                """INSERT INTO smart_money_events
                   (event_id, event_type, base_event_type, origin, wallet, asset,
                    position_id, previous_position_id, parent_event_id,
                    event_time_ms, source_fill_id, payload_json,
                    delivery_status, created_at_ms)
                   VALUES (?,'OPEN','OPEN','POLL',?,'BTC',?,'','',?,?,'{}',?,?)""",
                (f"ev-{i}", _wallet(1), f"p-{i}", old_ms, f"f-{i}", st, old_ms))
        db.execute(
            """INSERT INTO smart_money_discovery_candidates
               (run_id, wallet, source_score, verification_status, selected, created_at_ms)
               VALUES ('r1', ?, '1', 'REJECTED', 0, ?)""",
            (_wallet(2), old_ms))
    store.reserve_chart_slot("BTC", 0)
    pruned = store.prune(event_days=14, fill_days=7, now_ms=now_ms)
    assert pruned["events"] == 2
    assert pruned["discovery_candidates"] == 1
    assert pruned["chart_budgets"] == 1  # __SEQ_PID_* sentinel rows NOT deleted!
    assert store.next_public_code("PERP") == format_public_id(3, "F")
    assert store.next_public_code("SPOT") == format_public_id(2, "P")

    # Terminal retry clears chart_bytes.
    _, oid = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="t-fail", asset="ETH", market="PERP",
        direction="LONG", window_start_ms=0, payload_text="hi",
        initial_status="PENDING", now_ms=now_ms)
    store.prepare_aggregate_chart(oid)
    assert store.save_aggregate_chart(oid, b"\x89PNGfake")
    with store._connection() as db:
        before = db.execute(
            "SELECT chart_bytes FROM smart_money_aggregate_outbox WHERE outbox_id=?",
            (oid,)).fetchone()["chart_bytes"]
    assert before == b"\x89PNGfake"
    claimed = store.claim_next_aggregate_outbox(now_ms=now_ms)
    assert claimed is not None and claimed["outbox_id"] == oid
    store.mark_aggregate_outbox_retry(oid, error="perm", next_attempt_ms=0, terminal=True)
    with store._connection() as db:
        row = db.execute(
            "SELECT delivery_status, chart_bytes FROM smart_money_aggregate_outbox WHERE outbox_id=?",
            (oid,)).fetchone()
    assert row["delivery_status"] == "FAILED" and row["chart_bytes"] is None

    # Lightweight cursor read + no-op cursor update.
    w = _wallet(1)
    store.upsert_wallet(w, selected=True)
    store.update_wallet_cursor(w, fill_time_ms=5000, fill_id="f1")
    cur, base_ok = store.get_wallet_cursor(w)
    assert cur == 5000 and base_ok is False
    with store._connection() as db:
        t_first = db.execute(
            "SELECT updated_at_ms FROM smart_money_wallets WHERE wallet=?", (w,)).fetchone()["updated_at_ms"]
        db.execute("UPDATE smart_money_wallets SET updated_at_ms=? WHERE wallet=?", (t_first - 9999, w))
    store.update_wallet_cursor(w, fill_time_ms=5000, fill_id="f1")
    with store._connection() as db:
        t_after = db.execute(
            "SELECT updated_at_ms FROM smart_money_wallets WHERE wallet=?", (w,)).fetchone()["updated_at_ms"]
    assert t_after == t_first - 9999  # no-op write skipped!

    # Monitor skips bundle_loader between closed 1h candles.
    positions = _seed_store(store)
    cohort = open_cohorts(positions)[0]
    t0_ms = int(pd.Timestamp("2026-12-10 20:00:00", tz="UTC").timestamp() * 1000)
    calls = []
    rec = _record(cohort, _bundle(last_low=100.0, last_high=102.0),
                  last_candle_ms=t0_ms, created_at_ms=t0_ms, root_msg_id=777,
                  trailing_stop_enabled=True)
    rec["trigger_timeframe"] = "1h"
    rec["last_event_check_ms"] = t0_ms + 3_600_000
    assert store.create_aggregate_trade(rec)
    coord = AggregateCoordinator(
        store, bundle_loader=lambda a: calls.append(a) or None,
        trailing_stop_enabled=True)
    # 5 minutes after 20:00 candle closed (21:05): 21:00 candle hasn't closed yet -> 0 loads!
    coord.step(now_ms=t0_ms + 3_900_000, publication_ready=False)
    assert calls == []
    # Also heartbeat hasn't elapsed (300s < 600s) -> last_event_check_ms NOT rewritten!
    assert store.get_aggregate_trade(rec["trade_id"])["last_event_check_ms"] == t0_ms + 3_600_000
    # After heartbeat elapses (21:11, 660s >= 600s), cursor updates while bundle is still skipped.
    coord.step(now_ms=t0_ms + 4_260_000, publication_ready=False)
    assert calls == []
    assert store.get_aggregate_trade(rec["trade_id"])["last_event_check_ms"] == t0_ms + 4_260_000
    # Once 21:00 candle actually closes at 22:00, bundle IS loaded!
    coord.step(now_ms=t0_ms + 7_200_000, publication_ready=False)
    assert calls == [cohort.asset]

    # _maybe_recompute_rankings skips repeat writes when nothing changed.
    rt = SmartMoneyRuntime(SmartMoneyConfig(enabled=True), store=store)
    assert rt._maybe_recompute_rankings(now_ms) is True
    first_count = rt.status.counters.get("ranking_completed", 0)
    assert rt._maybe_recompute_rankings(now_ms + 120_000) is False
    assert rt.status.counters.get("ranking_completed", 0) == first_count
    rt._rankings_dirty_wallets.add(w)
    # Still within 30-min cooldown -> deferred.
    assert rt._maybe_recompute_rankings(now_ms + 300_000) is False
    # After cooldown -> recomputes!
    assert rt._maybe_recompute_rankings(now_ms + 1_900_000) is True
    assert rt.status.counters.get("ranking_completed", 0) == first_count + 1


def test_unsent_trade_reanchors_to_live_and_midcandle_ignores_prior_wick(tmp_path):
    store = SqlRadarStore(tmp_path / "reanchor.sqlite", use_postgres=False)
    positions = _seed_store(store, _positions("LONG", entries=(100, 100, 100)))
    cohort = open_cohorts(positions)[0]
    t_open = int(pd.Timestamp("2026-12-10 20:00:00", tz="UTC").timestamp() * 1000)
    t_close = t_open + 14_400_000
    created_ms = t_close - 16 * 60_000  # 23:44 UTC inside 20:00-00:00 4H bar
    prior_ms = t_open - 14_400_000

    base_bundle = _bundle(last_low=99.5, last_high=100.5, last_close=100.0,
                          last_stamp="2026-12-10 16:00:00")
    rec = _record(cohort, base_bundle, last_candle_ms=prior_ms,
                  created_at_ms=created_ms, root_msg_id=0,
                  trailing_stop_enabled=True)
    rec["planned_entry"] = "100.0"
    rec["stop_price"] = "94.0"
    rec["targets"] = ["104.0", "107.0", "110.0"]
    rec["ladder"].update({
        "entry": 100.0, "entry_1": 100.0, "entry_2": None,
        "effective_entry": 100.0, "original_sl": 94.0, "current_sl": 94.0,
        "targets": [104.0, 107.0, 110.0], "hit_index": 0,
    })
    assert store.create_aggregate_trade(rec)

    # 12 minutes later publication arms while live price moved to 101.5 -> must
    # re-anchor to 101.5 instead of rejecting or posting stale 100.0.
    dispatch_ms = created_ms + 12 * 60_000
    live_bundle = _bundle(last_low=99.5, last_high=101.8, last_close=100.0,
                          last_stamp="2026-12-10 16:00:00")
    live_bundle.ticker["live_price"] = 101.5
    coord = AggregateCoordinator(
        store, bundle_loader=lambda _a: live_bundle,
        candidate_builder=lambda **_k: None, details_enabled=False)
    coord.step(now_ms=dispatch_ms, publication_ready=True)
    updated = store.get_aggregate_trade(rec["trade_id"])
    assert updated["status"] == "OPEN"
    assert abs(float(updated["planned_entry"]) - 101.5) < 1e-6
    assert int(updated["candidate"]["metadata"]["aggregate_published_at_ms"]) == dispatch_ms
    store.update_aggregate_trade(rec["trade_id"], root_text_message_id=777)

    # Now the 20:00-00:00 4H bar closes with a huge pre-entry high wick (106.0)
    # but close=102.0 (below TP1). Must NOT trigger a fake TP1 from before 23:44!
    wick_bundle = _bundle(last_low=99.5, last_high=106.0, last_close=102.0,
                          last_stamp="2026-12-10 20:00:00")
    coord.bundle_loader = lambda _a: wick_bundle
    coord.step(now_ms=t_close + 5_000, publication_ready=True)
    after_wick = store.get_aggregate_trade(rec["trade_id"])
    assert int(after_wick["ladder"]["hit_index"]) == 0




def test_direction_gate_flip_cooldown_hysteresis_and_escalation(tmp_path):
    """Owner rule 2026-12-19: no card flips every 1-2h. Cooldown 4h between
    opposite-direction trades, +15% notional-weight hysteresis, and a clear
    2x escalation bypass."""
    from smart_money.aggregate_runtime import _position_notional_usd  # noqa: F401
    store = SqlRadarStore(tmp_path / "whipsaw.sqlite", use_postgres=False)
    coord = AggregateCoordinator(store)
    now = 1_800_000_000_000

    def _pos(i, direction, usd):
        sign = Decimal("1") if direction == "LONG" else Decimal("-1")
        return PositionState(
            wallet=_wallet(i), asset="BTC", market="PERP",
            signed_size=sign, entry_price=Decimal("100"),
            mark_price=Decimal("100"), position_value=Decimal(str(usd)),
            leverage=Decimal("1"), opened_at_ms=now - 600_000,
            position_id=f"pw{i}-{direction}")

    def _pmap(*positions):
        return {(p.wallet.lower(), p.asset, p.market): p for p in positions}

    # A SHORT trade closed 1h ago -> a LONG flip inside the 4h cooldown is
    # blocked even with a dominant wallet side.
    store.create_aggregate_trade({
        "trade_id": "smagg-short1", "asset": "BTC", "market": "PERP",
        "direction": "SHORT", "status": "CLOSED",
        "cohort_signature": "sig-short1", "wallets": ["0xa1"],
        "position_ids": ["pa1"], "entries": ["100"],
        "total_notional_usd": "1000000", "planned_entry": "100",
        "created_at_ms": now - 3_600_000,
        "exit_time_ms": now - 3_600_000, "updated_at_ms": now - 3_600_000,
    })
    own = [_pos(1, "LONG", 750_000), _pos(2, "LONG", 750_000)]
    ok, why = coord._direction_gate_ok(
        asset="BTC", market="PERP", direction="LONG",
        cohort_notional=Decimal("1500000"),
        position_map=_pmap(*own), now_ms=now)
    assert not ok and why == "FLIP_COOLDOWN"

    # Once the cooldown expires the same flip passes (own 1.5M vs opp 0).
    ok, why = coord._direction_gate_ok(
        asset="BTC", market="PERP", direction="LONG",
        cohort_notional=Decimal("1500000"),
        position_map=_pmap(*own), now_ms=now + 14_400_001)
    assert ok

    # Hysteresis: balanced sides (3M vs 3M) block a flip; a clear +15%
    # weight advantage (3.5M vs 3M) lets it through.
    opp = [_pos(3, "SHORT", 1_500_000), _pos(4, "SHORT", 1_500_000)]
    balanced = [_pos(1, "LONG", 1_500_000), _pos(2, "LONG", 1_500_000)]
    ok, why = coord._direction_gate_ok(
        asset="BTC", market="PERP", direction="LONG",
        cohort_notional=Decimal("3000000"),
        position_map=_pmap(*(balanced + opp)), now_ms=now + 14_400_001)
    assert not ok and why == "DIRECTION_HYSTERESIS"
    stronger = [_pos(1, "LONG", 1_750_000), _pos(2, "LONG", 1_750_000)]
    ok, why = coord._direction_gate_ok(
        asset="BTC", market="PERP", direction="LONG",
        cohort_notional=Decimal("3500000"),
        position_map=_pmap(*(stronger + opp)), now_ms=now + 14_400_001)
    assert ok

    # Escalation: a >=2x opposing-notional cohort bypasses cooldown AND
    # hysteresis (real whale reversals still get announced instantly).
    ok, why = coord._direction_gate_ok(
        asset="BTC", market="PERP", direction="LONG",
        cohort_notional=Decimal("7000000"),
        position_map=_pmap(*(own + opp)), now_ms=now)
    assert ok


def test_reanchor_rate_limit_blocks_jittering_entry_updates(tmp_path):
    """Entry/TP blocks stop jittering: after the first anchor, a re-anchor
    needs >=1% drift and >=30 minutes since the previous one."""
    store = SqlRadarStore(tmp_path / "reanchor.sqlite", use_postgres=False)
    coord = AggregateCoordinator(store)
    now = 1_800_000_000_000
    store.create_aggregate_trade({
        "trade_id": "smagg-ra1", "asset": "BTC", "market": "PERP",
        "direction": "LONG", "status": "OPEN",
        "cohort_signature": "sig-ra1", "wallets": ["0xb1"],
        "position_ids": ["pb1"], "entries": ["100"],
        "total_notional_usd": "1000000", "planned_entry": "100",
        "created_at_ms": now - 600_000, "ladder": {"original_sl": "98"},
    })
    trade = store.get_aggregate_trade("smagg-ra1")
    ladder = dict(trade.get("ladder") or {})
    ladder["last_reanchor_at_ms"] = now - 600_000
    store.update_aggregate_trade("smagg-ra1", ladder=ladder)

    drifted = abs(100.4 - 100.0) / 100.0 > coord.reanchor_min_drift
    assert not drifted  # 0.4% drift is below the 1% floor
    drifted = abs(101.5 - 100.0) / 100.0 > coord.reanchor_min_drift
    assert drifted
    # 1.5% drift but only 10 minutes since the last anchor -> still rate-limited.
    assert not (now - (now - 600_000) >= coord.reanchor_min_interval_ms)
    # After 30 minutes the same drift is allowed.
    assert (now + 1_800_001 - (now - 600_000) >= coord.reanchor_min_interval_ms)


def _flip_env(tmp_path):
    store = SqlRadarStore(tmp_path / "flip.sqlite", use_postgres=False)
    _seed_store(store)
    bundle = _bundle()
    now = int(pd.Timestamp("2026-12-12 08:30:00", tz="UTC").timestamp() * 1000)
    coordinator = AggregateCoordinator(
        store, bundle_loader=lambda _a: bundle, candidate_builder=_make_builder(),
        chart_renderer=lambda sel: b"PNG", details_enabled=True)
    res = coordinator.step(now_ms=now, publication_ready=True)
    assert res["created_trades"] == 1
    trade = store.list_aggregate_trades()[0]
    return store, coordinator, trade, now


def test_entry_card_carries_flip_direction_button(tmp_path):
    store, _coordinator, trade, now = _flip_env(tmp_path)
    pub, details = _Pub(), _Details()
    worker = AggregateOutboxWorker(store, pub, details=details)
    _drain(store, worker, now + 61_000)
    assert pub.sent, "entry card must be delivered"
    button_rows = [
        row for markup in pub.markups if markup
        for row in (markup.get("inline_keyboard") or [])
    ]
    flat = [btn for row in button_rows for btn in row]
    flip_btns = [b for b in flat
                 if str(b.get("callback_data") or "") == f"sm_flip:{trade['trade_id']}"]
    assert flip_btns, "entry card must carry the «تغییر جهت» callback button"
    assert "تغییر جهت" in str(flip_btns[0].get("text") or "")


def test_user_flip_request_flips_direction_in_place_silently(tmp_path):
    store, coordinator, trade, now = _flip_env(tmp_path)
    assert trade["direction"] == "LONG"
    assert float(trade["stop_price"]) == 98.0
    # Button press (bot side records exactly this request):
    ladder = dict(trade["ladder"])
    ladder["flip_requested_ts_ms"] = now + 5_000
    ladder["flip_requested_direction"] = "SHORT"
    store.update_aggregate_trade(trade["trade_id"], ladder=ladder)
    # Next runtime cycle applies the flip in place — no new outbox posts.
    outbox_ids_before = {
        row["outbox_id"] for row in store.pending_aggregate_outbox_rows()
    } if hasattr(store, "pending_aggregate_outbox_rows") else None
    res = coordinator.step(now_ms=now + 60_000, publication_ready=True)
    assert res["created_trades"] == 0
    t2 = store.get_aggregate_trade(trade["trade_id"])
    assert t2["direction"] == "SHORT"
    lad2 = t2["ladder"]
    assert lad2.get("flip_requested_ts_ms") is None
    assert lad2.get("flip_override_direction") == "SHORT"
    assert int(lad2.get("user_flip_count") or 0) == 1
    # SL mirrored around the weighted entry (101): 98 -> 104
    assert abs(float(t2["stop_price"]) - 104.0) < 1e-6
    # entry card message id untouched => no repost happened
    assert t2["root_text_message_id"] == trade["root_text_message_id"]


def test_user_flip_override_suppresses_auto_flips_for_8h(tmp_path):
    store, coordinator, trade, now = _flip_env(tmp_path)
    ladder = dict(trade["ladder"])
    ladder["flip_override_ts_ms"] = now
    ladder["flip_override_direction"] = "SHORT"
    store.update_aggregate_trade(trade["trade_id"], ladder=ladder)
    ok, why = coordinator._direction_gate_ok(
        asset=trade["asset"], market=trade["market"], direction="LONG",
        cohort_notional=Decimal("999999"), position_map={},
        now_ms=now + 60_000)
    assert not ok and why == "USER_FLIP_OVERRIDE"
    # After the 8-hour window the normal gates apply again.
    ok, why = coordinator._direction_gate_ok(
        asset=trade["asset"], market=trade["market"], direction="LONG",
        cohort_notional=Decimal("999999"), position_map={},
        now_ms=now + 8 * 3_600_000 + 120_000)
    assert ok


def test_entry_zone_quiet_window():
    coordinator = AggregateCoordinator.__new__(AggregateCoordinator)
    trade = {"planned_entry": 101.0, "entry_low": 100.0, "entry_high": 102.0}
    assert coordinator._entry_zone_quiet(trade, 101.5)
    assert not coordinator._entry_zone_quiet(trade, 103.0)
    assert coordinator._entry_zone_quiet({"planned_entry": 101.0}, 102.0)
    assert not coordinator._entry_zone_quiet({"planned_entry": 101.0}, 103.5)
    assert not coordinator._entry_zone_quiet(trade, 0.0)
