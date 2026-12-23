from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import threading
import time

import pytest

from smart_money.analytics import (
    altcoin_asset_key, apply_fill_to_analytics, metrics_from_state,
    new_analytics_state, rank_wallet_metrics,
)
from smart_money.classifier import classify_fill
from smart_money.config import SmartMoneyConfig
from smart_money.formatting import format_event
from smart_money.models import (
    EventOrigin, EventType, FillRecord, PositionState, WalletMetrics,
)
from smart_money.runtime import SmartMoneyRuntime
from smart_money.selection import TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO
from smart_money.store import SqlRadarStore
from smart_money.telegram import OutboxWorker


WALLET = "0x" + "1" * 40
WALLET_2 = "0x" + "2" * 40


def qualified_metrics(wallet: str, *, alt_core: bool) -> WalletMetrics:
    return WalletMetrics(
        wallet=wallet, realized_net_30d=Decimal("100"),
        realized_net_90d=Decimal("200"), profit_factor_30d=2.0,
        profit_factor_90d=2.0, valid_closed_trades_30d=20,
        valid_closed_trades_90d=30,
        altcoin_trade_ratio=0.8 if alt_core else 0.0,
        unique_altcoins_90d=4 if alt_core else 0,
        known_crypto_trade_ratio=1.0, data_freshness_ms=1,
        data_complete=True,
        low_confidence_reason=(
            "" if alt_core
            else "LOW_ALTCOIN_ACTIVITY,LOW_ALTCOIN_DIVERSITY"),
        score=90.0)


def fill(*, fill_id: str, start: str, size: str, side: str,
         time_ms: int, asset: str = "SOL", price: str = "100",
         pnl: str = "0", fee: str = "0.1", market: str = "PERP",
         liquidation: bool = False) -> FillRecord:
    return FillRecord(
        fill_id=fill_id, wallet=WALLET, asset=asset, market=market,
        side=side, price=Decimal(price), size=Decimal(size),
        start_position=Decimal(start), time_ms=time_ms,
        closed_pnl=Decimal(pnl), fee=Decimal(fee),
        liquidation=liquidation,
    )


def test_classifier_covers_full_lifecycle_and_stable_chain_identity():
    opened = classify_fill(fill(
        fill_id="f-open", start="0", size="2", side="B", time_ms=1), None)
    assert opened.confirmed
    assert opened.event.base_event_type is EventType.OPEN
    code = opened.event.position_id
    assert code.startswith("VSM-SOL-")
    assert opened.event.parent_event_id == ""

    increased = classify_fill(fill(
        fill_id="f-inc", start="2", size="1", side="B", time_ms=2),
        opened.next_state)
    assert increased.event.base_event_type is EventType.INCREASE
    assert increased.event.position_id == code
    assert increased.event.parent_event_id == opened.event.event_id

    reduced = classify_fill(fill(
        fill_id="f-red", start="3", size="1", side="A", time_ms=3,
        pnl="3"), increased.next_state)
    assert reduced.event.base_event_type is EventType.REDUCE
    assert reduced.event.position_id == code

    closed = classify_fill(fill(
        fill_id="f-close", start="2", size="2", side="A", time_ms=4,
        pnl="7"), reduced.next_state)
    assert closed.event.base_event_type is EventType.CLOSE
    assert closed.event.position_id == code
    assert closed.next_state.signed_size == 0

    short_open = classify_fill(fill(
        fill_id="f-short", start="0", size="1", side="A", time_ms=5),
        closed.next_state)
    assert short_open.event.base_event_type is EventType.OPEN
    assert short_open.event.position_id != code
    assert short_open.event.parent_event_id == ""

    reversed_position = classify_fill(fill(
        fill_id="f-reverse", start="-1", size="3", side="B", time_ms=6),
        short_open.next_state, origin=EventOrigin.RECOVERY)
    assert reversed_position.event.base_event_type is EventType.REVERSE
    assert reversed_position.event.recovered is True
    assert reversed_position.event.position_id != short_open.event.position_id
    assert [leg["type"] for leg in reversed_position.event.details["legs"]] == [
        "CLOSE", "OPEN"]


def test_bounded_registry_poll_is_publishable_lifecycle_not_recovery(tmp_path):
    outcome = classify_fill(
        fill(fill_id="poll-open", start="0", size="1", side="B", time_ms=7),
        None, origin=EventOrigin.POLL)
    assert outcome.confirmed
    assert outcome.event.origin is EventOrigin.POLL
    assert outcome.event.recovered is False
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, telegram_enabled=True,
            telegram_bot_token="token", telegram_chat_id="-1001",
            publication_paused=False),
        store=SqlRadarStore(tmp_path / "poll.db", use_postgres=False))
    assert runtime._delivery_status(EventOrigin.POLL, high_confidence=True) == "SKIPPED_PUBLICATION_GATE"
    runtime._publication_ready.set()
    assert runtime._delivery_status(EventOrigin.POLL, high_confidence=True) == "PENDING"
    assert runtime._delivery_status(EventOrigin.RECOVERY, high_confidence=True) == "SKIPPED_RECOVERED"
    assert "پایش دوره‌ای API رسمی" in format_event(
        outcome.event, outcome.next_state, metrics={})


def test_publication_gate_requires_30_baselines_tier_a_and_continuous_canary(
        tmp_path):
    store = SqlRadarStore(tmp_path / "publication-gate.db", use_postgres=False)
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, telegram_enabled=True,
            telegram_bot_token="token", telegram_chat_id="-1001",
            publication_paused=False,
            minimum_publish_registry=30, publication_canary_minutes=15),
        store=store)
    for index in range(30):
        wallet = f"0x{index + 100:040x}"
        tier = TIER_A_ALT_CORE if index == 0 else TIER_B_PROVEN_CRYPTO
        store.upsert_wallet(
            wallet, rank=index + 1,
            metrics=qualified_metrics(wallet, alt_core=index == 0),
            selection_tier=tier, selection_reason="TEST_VERIFIED")
        store.mark_baseline(wallet)
    runtime.status.telegram_destination_verified = True
    runtime.status.last_reconcile_ms = 900

    assert runtime._evaluate_publication_gate(now_ms=1_000) is False
    assert runtime.status.publication_canary_started_ms == 1_000
    assert runtime._evaluate_publication_gate(
        now_ms=1_000 + 15 * 60_000 - 1) is False
    assert runtime._evaluate_publication_gate(
        now_ms=1_000 + 15 * 60_000) is True
    assert runtime.status.telegram_publication_ready is True

    extra = f"0x{999:040x}"
    store.upsert_wallet(
        extra, rank=31, selection_tier=TIER_B_PROVEN_CRYPTO,
        selection_reason="NOT_BASELINED")
    assert runtime._evaluate_publication_gate(
        now_ms=1_000 + 16 * 60_000) is False
    assert runtime.status.telegram_publication_ready is False


def test_publication_gate_uses_live_metrics_and_discards_disarmed_backlog(
        tmp_path):
    store = SqlRadarStore(tmp_path / "live-publication-gate.db", use_postgres=False)
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, telegram_enabled=True,
            telegram_bot_token="token", telegram_chat_id="-1001",
            publication_paused=False,
            minimum_publish_registry=1, publication_canary_minutes=15),
        store=store)
    metrics = qualified_metrics(WALLET, alt_core=True)
    store.upsert_wallet(
        WALLET, rank=1, metrics=metrics, selection_tier=TIER_A_ALT_CORE,
        selection_reason="TEST_VERIFIED")
    store.mark_baseline(WALLET)
    runtime.status.telegram_destination_verified = True
    runtime.status.last_reconcile_ms = 1
    assert runtime._evaluate_publication_gate(now_ms=1_000) is False
    assert runtime._evaluate_publication_gate(
        now_ms=1_000 + 15 * 60_000) is True

    pending_fill = fill(
        fill_id="pending-open", start="0", size="1", side="B",
        time_ms=2_000)
    outcome = classify_fill(pending_fill, None)
    assert outcome.confirmed and outcome.event and outcome.next_state
    assert store.commit_fill_event(
        pending_fill, outcome.event, outcome.next_state,
        delivery_status="PENDING")
    assert store.create_report(
        "pending-report", "2026-01-01", "report", delivery_status="PENDING")
    assert store.claim_next_delivery(now_ms=3_000) is not None
    assert store.claim_next_report(now_ms=3_000) is not None

    store.set_wallet_analytics(
        WALLET, new_analytics_state(), replace(metrics, data_complete=False,
                                               low_confidence_reason="MISMATCH"))
    assert runtime._evaluate_publication_gate(
        now_ms=1_000 + 16 * 60_000) is False
    assert runtime.status.telegram_publication_ready is False
    assert runtime.status.publication_canary_started_ms == 0
    assert store.event_delivery_row(outcome.event.event_id)[
        "delivery_status"] == "SKIPPED_PUBLICATION_GATE"
    # A transport failure racing with disarm may not revive stale work.
    store.mark_delivery_retry(
        outcome.event.event_id, error="late failure", next_attempt_ms=9_999)
    store.mark_report_retry(
        "pending-report", error="late failure", next_attempt_ms=9_999)
    assert store.event_delivery_row(outcome.event.event_id)[
        "delivery_status"] == "SKIPPED_PUBLICATION_GATE"
    with store._connection() as db:
        report = db.execute(
            "SELECT delivery_status FROM smart_money_reports WHERE report_id=?",
            ("pending-report",)).fetchone()
    assert report["delivery_status"] == "SKIPPED_PUBLICATION_GATE"


def test_outbox_cannot_claim_before_publication_readiness(tmp_path):
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(enabled=True),
        store=SqlRadarStore(tmp_path / "outbox-readiness.db", use_postgres=False))

    class FakeOutbox:
        calls = 0

        def deliver_once(self):
            self.calls += 1
            runtime.stop_event.set()
            return False

        def deliver_report_once(self):
            raise AssertionError("readiness changed after the event attempt")

    outbox = FakeOutbox()
    worker = threading.Thread(target=runtime._outbox_worker, args=(outbox,))
    worker.start()
    time.sleep(0.05)
    assert outbox.calls == 0
    runtime._publication_ready.set()
    worker.join(1.0)
    assert not worker.is_alive()
    assert outbox.calls == 1


def test_underfilled_registry_keeps_bootstrap_rotation_after_nominal_cohorts(
        tmp_path):
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, registry_limit=50, discovery_target_registry=30,
            discovery_bootstrap_cohorts=2),
        store=SqlRadarStore(tmp_path / "bootstrap-cadence.db", use_postgres=False))
    runtime.status.qualified_registry_count = 5
    assert runtime._bootstrap_discovery_active(20) is True
    runtime.status.qualified_registry_count = 30
    assert runtime._bootstrap_discovery_active(20) is False
    assert runtime._bootstrap_discovery_active(1) is True


def test_classifier_fails_closed_on_state_mismatch_and_negative_spot():
    prior = PositionState(wallet=WALLET, asset="SOL", signed_size=Decimal("2"))
    mismatch = classify_fill(fill(
        fill_id="bad", start="1", size="1", side="A", time_ms=10), prior)
    assert not mismatch.confirmed
    assert mismatch.reason == "POSITION_START_MISMATCH"
    assert mismatch.reconciliation_required

    spot = PositionState(
        wallet=WALLET, asset="PURR/USDC", market="SPOT",
        signed_size=Decimal("1"))
    negative = classify_fill(fill(
        fill_id="spot-bad", start="1", size="2", side="A", time_ms=11,
        asset="PURR/USDC", market="SPOT"), spot)
    assert not negative.confirmed
    assert negative.reason == "NEGATIVE_SPOT_POSITION"


def test_liquidation_requires_explicit_source_evidence():
    plain_payload = {
        "coin": "SOL", "side": "A", "px": "100", "sz": "1",
        "startPosition": "1", "time": 1000, "tid": 1,
        "liquidation": "false",
    }
    plain = FillRecord.from_hyperliquid(WALLET, plain_payload)
    assert plain.liquidation is False
    explicit = FillRecord.from_hyperliquid(
        WALLET, {**plain_payload, "tid": 2, "dir": "Liquidated Cross Long"})
    outcome = classify_fill(
        explicit,
        PositionState(wallet=WALLET, asset="SOL", signed_size=Decimal("1")))
    assert outcome.event.event_type is EventType.LIQUIDATION
    assert outcome.event.base_event_type is EventType.CLOSE
    with pytest.raises(ValueError, match="startPosition"):
        FillRecord.from_hyperliquid(WALLET, {
            "coin": "SOL", "side": "B", "px": "1", "sz": "1",
            "time": 1000})


def test_analytics_counts_partial_realized_cashflow_and_ranks_only_complete_samples():
    now = 2_000_000_000_000
    state = new_analytics_state()
    assets = ["SOL", "ARB", "TIA"]
    for index in range(20):
        opened_at = now - (20 - index) * 86_400_000
        asset = assets[index % len(assets)]
        state = apply_fill_to_analytics(state, fill(
            fill_id=f"o-{index}", start="0", size="1", side="B",
            time_ms=opened_at, asset=asset, fee="0.1"))
        state = apply_fill_to_analytics(state, fill(
            fill_id=f"c-{index}", start="1", size="1", side="A",
            time_ms=opened_at + 3_600_000, asset=asset,
            pnl="10", fee="0.1"))
    metrics = metrics_from_state(
        WALLET, state, now_ms=now, minimum_closed_trades=20,
        minimum_altcoin_ratio=0.5, minimum_unique_altcoins=3)
    assert metrics.valid_closed_trades_90d == 20
    assert metrics.realized_net_30d == Decimal("196.0")
    assert metrics.win_rate_90d == 1.0
    assert metrics.data_complete is True
    assert metrics.low_confidence_reason == ""
    ranked = rank_wallet_metrics([metrics])
    assert ranked[0].rank == 1

    low_sample = replace(metrics, wallet=WALLET_2,
                         low_confidence_reason="INSUFFICIENT_CLOSED_TRADES")
    assert rank_wallet_metrics([low_sample]) == []


def test_builder_markets_cannot_masquerade_as_altcoins():
    assert altcoin_asset_key("SOL") == "SOL"
    assert altcoin_asset_key("PURR/USDC") == "PURR"
    assert altcoin_asset_key("BTC") == ""
    assert altcoin_asset_key("xyz:GOLD") == ""
    assert altcoin_asset_key("xyz:SP500") == ""
    assert altcoin_asset_key("io:ANTH") == ""
    assert altcoin_asset_key("@107") == ""

    now = 2_000_000_000_000
    state = new_analytics_state()
    state = apply_fill_to_analytics(state, fill(
        fill_id="synthetic-open", start="0", size="1", side="B",
        time_ms=now - 2_000, asset="xyz:GOLD", fee="0.1"))
    state = apply_fill_to_analytics(state, fill(
        fill_id="synthetic-close", start="1", size="1", side="A",
        time_ms=now - 1_000, asset="xyz:GOLD", pnl="10", fee="0.1"))
    metrics = metrics_from_state(
        WALLET, state, now_ms=now, minimum_closed_trades=1,
        minimum_altcoin_ratio=0.0, minimum_unique_altcoins=1)
    assert metrics.unsafe_exposure_fill_count_90d == 2
    assert "UNSAFE_OR_OPAQUE_EXPOSURE" in metrics.low_confidence_reason
    assert rank_wallet_metrics([metrics]) == []


def test_store_is_durable_deduplicates_and_preserves_reply_chain(tmp_path):
    path = tmp_path / "radar.db"
    store = SqlRadarStore(path, use_postgres=False)
    store.init_schema()
    store.upsert_wallet(WALLET)
    first_fill = fill(
        fill_id="persist-open", start="0", size="1", side="B", time_ms=100)
    first = classify_fill(first_fill, None)
    assert store.commit_fill_event(
        first_fill, first.event, first.next_state,
        delivery_status="PENDING", analytics_state=new_analytics_state())
    assert not store.commit_fill_event(
        first_fill, first.event, first.next_state,
        delivery_status="PENDING", analytics_state=new_analytics_state())

    claimed_event, _delivery = store.claim_next_delivery(now_ms=200)
    assert claimed_event.event_id == first.event.event_id
    store.mark_delivered(claimed_event, 9001, delivered_at_ms=201)

    second_fill = fill(
        fill_id="persist-inc", start="1", size="1", side="B", time_ms=300)
    second = classify_fill(second_fill, first.next_state)
    assert store.commit_fill_event(
        second_fill, second.event, second.next_state,
        delivery_status="PENDING", analytics_state=new_analytics_state())
    assert store.parent_message_id(second.event) == 9001

    reopened = SqlRadarStore(path, use_postgres=False)
    assert reopened.fill_seen(first_fill.fill_id)
    assert reopened.get_position(WALLET, "SOL").signed_size == 2
    assert reopened.pending_delivery_count() == 1


def test_asset_activity_never_regresses_on_late_cross_wallet_fill(tmp_path):
    store = SqlRadarStore(tmp_path / "asset-activity.db", use_postgres=False)
    store.init_schema()
    store.upsert_wallet(WALLET)
    store.upsert_wallet(WALLET_2)

    newer_fill = fill(
        fill_id="newer", start="0", size="1", side="B", time_ms=300)
    newer = classify_fill(newer_fill, None)
    assert store.commit_fill_event(newer_fill, newer.event, newer.next_state)

    older_fill = replace(fill(
        fill_id="older", start="0", size="1", side="B", time_ms=100),
        wallet=WALLET_2)
    older = classify_fill(older_fill, None)
    assert store.commit_fill_event(older_fill, older.event, older.next_state)
    assert store.last_asset_activity_ms("SOL") == 300


def test_outbox_persists_receipt_before_replying_to_next_domino(tmp_path):
    store = SqlRadarStore(tmp_path / "outbox.db", use_postgres=False)
    store.init_schema()
    store.upsert_wallet(WALLET)
    first_fill = fill(
        fill_id="one", start="0", size="1", side="B", time_ms=1000)
    first = classify_fill(first_fill, None)
    store.commit_fill_event(first_fill, first.event, first.next_state)
    second_fill = fill(
        fill_id="two", start="1", size="1", side="B", time_ms=1001)
    second = classify_fill(second_fill, first.next_state)
    store.commit_fill_event(second_fill, second.event, second.next_state)

    class Publisher:
        def __init__(self):
            self.calls = []

        def send(self, text, *, reply_to_message_id=0):
            self.calls.append((text, reply_to_message_id))
            return 7000 + len(self.calls)

    publisher = Publisher()
    worker = OutboxWorker(store, publisher)
    assert worker.deliver_once(now_ms=2000)
    assert worker.deliver_once(now_ms=2001)
    assert publisher.calls[0][1] == 0
    assert publisher.calls[1][1] == 7001
    assert store.event_delivery_row(second.event.event_id)["delivery_status"] == "DELIVERED"


def test_skipped_recovery_leg_still_replies_to_nearest_delivered_ancestor(tmp_path):
    store = SqlRadarStore(tmp_path / "recovery-chain.db", use_postgres=False)
    store.init_schema()
    store.upsert_wallet(WALLET)
    open_fill = fill(
        fill_id="chain-open", start="0", size="1", side="B", time_ms=10)
    opened = classify_fill(open_fill, None)
    store.commit_fill_event(open_fill, opened.event, opened.next_state)
    claimed, _ = store.claim_next_delivery(now_ms=11)
    store.mark_delivered(claimed, 8001, delivered_at_ms=12)

    recovered_fill = fill(
        fill_id="chain-recovered", start="1", size="1", side="B", time_ms=20)
    recovered = classify_fill(
        recovered_fill, opened.next_state, origin=EventOrigin.RECOVERY)
    store.commit_fill_event(
        recovered_fill, recovered.event, recovered.next_state,
        delivery_status="SKIPPED_RECOVERED")
    live_fill = fill(
        fill_id="chain-live", start="2", size="1", side="A", time_ms=30)
    live = classify_fill(live_fill, recovered.next_state)
    store.commit_fill_event(live_fill, live.event, live.next_state)
    claimed_live, _ = store.claim_next_delivery(now_ms=31)
    assert claimed_live.event_id == live.event.event_id
    assert store.parent_message_id(claimed_live) == 8001


def test_formatter_is_standalone_viva_style_and_candid_about_estimate():
    opening = classify_fill(fill(
        fill_id="fmt", start="0", size="1", side="B", time_ms=1_900_000_000_000),
        None)
    text = format_event(
        opening.event, opening.next_state, metrics={},
        selection_tier=TIER_A_ALT_CORE)
    assert "رادار پول هوشمند" in text
    assert opening.event.position_id in text
    assert "━" * 20 in text
    assert "هستهٔ آلت‌کوینی سخت‌گیرانه" in text
    assert "افق تخمینی" in text
    assert "سیگنال، توصیه یا اثبات قصد آینده نیست" in text


def test_websocket_snapshot_is_never_turned_into_event_and_queue_is_bounded(tmp_path):
    config = SmartMoneyConfig(
        enabled=True, wallets=(WALLET,), live_wallet_limit=1, queue_size=1)
    runtime = SmartMoneyRuntime(
        config, store=SqlRadarStore(tmp_path / "runtime.db", use_postgres=False))
    runtime.status.live_wallets = (WALLET,)
    payload = {
        "coin": "SOL", "side": "B", "px": "1", "sz": "1",
        "startPosition": "0", "time": 1000, "tid": 1,
    }
    runtime._on_ws_payload({
        "wallet": WALLET, "is_snapshot": True, "fill": payload})
    assert runtime._queue.qsize() == 0
    runtime._on_ws_payload({
        "wallet": WALLET, "is_snapshot": False, "fill": payload})
    assert runtime._queue.qsize() == 1
    runtime._on_ws_payload({
        "wallet": WALLET, "is_snapshot": False,
        "fill": {**payload, "tid": 2}})
    assert runtime._queue.qsize() == 1
    assert runtime.status.dropped_to_recovery == 1
    assert runtime._needs_reconcile.is_set()


def test_funding_tail_identity_prevents_restart_double_count(tmp_path):
    class FundingClient:
        def historical_funding(self, *args, **kwargs):
            return ([{
                "time": 1_000,
                "delta": {"coin": "SOL", "usdc": "2.5"},
            }], True)

    store = SqlRadarStore(tmp_path / "funding.db", use_postgres=False)
    store.init_schema()
    store.upsert_wallet(WALLET)
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(enabled=True, wallets=(WALLET,)),
        store=store, client=FundingClient())
    state = runtime._bootstrap_funding(WALLET, new_analytics_state(), 2_000)
    state = runtime._bootstrap_funding(WALLET, state, 3_000)
    bucket = next(iter(state["buckets"].values()))
    assert Decimal(bucket["funding"]) == Decimal("2.5")
    assert Decimal(bucket["realized_net"]) == Decimal("2.5")


def test_runtime_rebuilds_legacy_analytics_without_replaying_lifecycle(tmp_path):
    import time

    class RebuildClient:
        def __init__(self):
            self.fill_start_ms = 0
            self.funding_start_ms = 0

        def historical_fills(self, wallet, *, start_time_ms, **kwargs):
            self.fill_start_ms = start_time_ms
            return [{
                "coin": "SOL", "side": "B", "px": "100", "sz": "1",
                "startPosition": "0", "time": int(time.time() * 1000) - 1_000,
                "tid": 9001, "closedPnl": "0", "fee": "0.1",
            }], True

        def normalize_fill_payload(self, payload):
            return dict(payload), "PERP"

        def historical_funding(self, wallet, *, start_time_ms, **kwargs):
            self.funding_start_ms = start_time_ms
            return [], True

        def clearinghouse_state(self, *args, **kwargs):
            return {"assetPositions": []}

        def spot_clearinghouse_state(self, *args, **kwargs):
            return {"balances": []}

        def positions_from_state(self, *args, **kwargs):
            return []

        def positions_from_spot_state(self, *args, **kwargs):
            return []

    store = SqlRadarStore(tmp_path / "legacy-rebuild.db", use_postgres=False)
    store.init_schema()
    legacy = new_analytics_state()
    legacy["version"] = 2
    store.upsert_wallet(WALLET, analytics_state=legacy)
    store.mark_baseline(WALLET)
    client = RebuildClient()
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(enabled=True, wallets=(WALLET,)),
        store=store, client=client)
    before_ms = int(time.time() * 1000)
    runtime._bootstrap_registry([WALLET])
    after_ms = int(time.time() * 1000)
    row = store.get_wallet(WALLET)
    assert row["analytics_state"]["version"] == 4
    floor_before = before_ms - 95 * 86_400_000
    floor_after = after_ms - 95 * 86_400_000
    assert floor_before <= client.fill_start_ms <= floor_after
    assert floor_before <= client.funding_start_ms <= floor_after
    assert store.recent_events(since_ms=0) == []


def test_runtime_bootstraps_in_isolation_with_public_fake_client(tmp_path):
    import time

    class PublicClient:
        def historical_fills(self, *args, **kwargs):
            return [], True

        def user_funding(self, *args, **kwargs):
            return []

        def clearinghouse_state(self, *args, **kwargs):
            return {"assetPositions": []}

        def spot_clearinghouse_state(self, *args, **kwargs):
            return {"balances": []}

        def positions_from_state(self, *args, **kwargs):
            return []

        def positions_from_spot_state(self, *args, **kwargs):
            return []

        def run_user_fill_stream(self, wallets, *, stop_event, **kwargs):
            stop_event.wait()

    config = SmartMoneyConfig(
        enabled=True, wallets=(WALLET,), live_wallet_limit=1,
        discovery_enabled=False,
        rest_reconcile_seconds=60, ranking_interval_hours=24)
    runtime = SmartMoneyRuntime(
        config, store=SqlRadarStore(tmp_path / "isolated.db", use_postgres=False),
        client=PublicClient())
    assert runtime.start()
    deadline = time.time() + 3
    while runtime.status.phase not in {"RUNNING", "FAILED_ISOLATED"} and time.time() < deadline:
        time.sleep(0.01)
    assert runtime.status.phase == "RUNNING", runtime.snapshot()
    runtime.stop(timeout=3)
    assert runtime.status.phase == "STOPPED"


def test_runtime_lease_waits_for_rolling_deploy_handoff_but_stays_bounded():
    class LeaseStore:
        def __init__(self, succeed_on):
            self.succeed_on = succeed_on
            self.attempts = 0

        def acquire_lease(self, _name, _owner, *, ttl_ms):
            assert ttl_ms == 90_000
            self.attempts += 1
            return self.succeed_on is not None and self.attempts >= self.succeed_on

    acquired_store = LeaseStore(succeed_on=3)
    acquired = SmartMoneyRuntime(
        SmartMoneyConfig(enabled=True), store=acquired_store, client=object())
    assert acquired._acquire_runtime_lease(
        wait_seconds=0.2, retry_seconds=0.001) is True
    assert acquired_store.attempts == 3
    assert acquired.status.lease_owner is True
    assert acquired.status.counters["lease_handoff_contended"] == 1
    assert acquired.status.counters["lease_handoff_acquired"] == 1

    blocked_store = LeaseStore(succeed_on=None)
    blocked = SmartMoneyRuntime(
        SmartMoneyConfig(enabled=True), store=blocked_store, client=object())
    assert blocked._acquire_runtime_lease(wait_seconds=0) is False
    assert blocked_store.attempts == 1
    assert blocked.status.lease_owner is False
    assert blocked.status.running is False
    assert blocked.status.phase == "STANDBY_OTHER_REPLICA"


def test_aggregate_hyperliquid_fallback_shares_radar_public_client(monkeypatch):
    from smart_money import albrox

    calls = []
    client = object()
    expected = object()

    def ourbit_loader(asset, **kwargs):
        calls.append(("ourbit", asset))
        return None

    def hyperliquid_loader(asset, *, client=None):
        calls.append(("hyperliquid", asset, client))
        return expected

    monkeypatch.setattr(albrox, "fetch_ourbit_bundle", ourbit_loader)
    monkeypatch.setattr(albrox, "fetch_hyperliquid_bundle", hyperliquid_loader)
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(enabled=False, aggregate_enabled=True),
        store=object(), client=client)

    assert runtime._aggregate_coordinator is not None
    assert runtime._aggregate_bundle("XYZ") is expected
    assert calls == [("ourbit", "XYZ"), ("hyperliquid", "XYZ", client)]


def test_config_is_disabled_by_default_and_blocks_durable_or_channel_collisions(monkeypatch):
    for name in list(__import__("os").environ):
        if name.startswith("SMART_MONEY_") or name == "DATABASE_URL":
            monkeypatch.delenv(name, raising=False)
    assert SmartMoneyConfig.from_env().enabled is False
    config = SmartMoneyConfig(
        enabled=True, telegram_enabled=True, telegram_bot_token="token",
        telegram_chat_id="-1001", wallets=(WALLET,))
    errors = config.activation_errors(existing_channel_ids=["-1001"])
    assert any("DATABASE_URL" in error for error in errors)
    assert any("destination matches" in error for error in errors)
    custom_endpoint = replace(config, websocket_url="wss://example.invalid/ws")
    assert any("official Hyperliquid" in error for error in
               custom_endpoint.activation_errors())


def test_malformed_optional_feature_configuration_cannot_crash_combined_service(monkeypatch):
    import combined_service

    monkeypatch.setenv("SMART_MONEY_ENABLED", "1")
    monkeypatch.setenv("SMART_MONEY_WALLETS", "not-a-wallet")
    assert combined_service._start_smart_money_isolated() is None
    assert combined_service.app.config["SMART_MONEY_STARTUP_STATUS"]["phase"] == \
        "STARTUP_FAILED"


def test_retired_legacy_chat_can_be_replaced_by_verified_radar_destination(
        monkeypatch):
    import combined_service
    import smart_money.runtime as runtime_module

    for name in (
            "CHAT_ID", "CHAT_ID_SIGNALS", "CHAT_ID_APPROACHING",
            "CHAT_ID_RESULTS", "CHAT_ID_VIVA_SIGNALS", "CHAT_ID_TF_15M_1H",
            "CHAT_ID_SWING_SHORT", "CHAT_ID_TF_2H_4H", "CHAT_ID_SWING_MID",
            "CHAT_ID_TF_1D", "CHAT_ID_SWING_LONG", "CHAT_ID_SPOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://durable.example/viva")
    monkeypatch.setenv("TELEGRAM_TOKEN", "same-token")
    monkeypatch.setenv("VIVA_SEND_JOURNAL", "0")
    monkeypatch.setenv("SMART_MONEY_ENABLED", "1")
    monkeypatch.setenv("SMART_MONEY_DETAILS_CHAT_ID", "-100-details")
    monkeypatch.setenv("SMART_MONEY_TELEGRAM_ENABLED", "1")
    monkeypatch.setenv("SMART_MONEY_TELEGRAM_BOT_TOKEN", "same-token")
    monkeypatch.setenv("SMART_MONEY_TELEGRAM_CHAT_ID", "-100-retired")
    monkeypatch.setenv(
        "SMART_MONEY_ALLOW_VIVA_MON_SIGNALS_DESTINATION", "1")

    class Runtime:
        def __init__(self, config):
            self.config = config
            self.started = False

        def start(self):
            self.started = True
            return True

    monkeypatch.setattr(runtime_module, "SmartMoneyRuntime", Runtime)
    runtime = combined_service._start_smart_money_isolated()
    assert runtime is not None and runtime.started is True
    assert runtime.config.telegram_chat_id == "-100-retired"
    assert combined_service.app.config[
        "SMART_MONEY_STARTUP_STATUS"]["phase"] == "STARTING"


def test_hyperliquid_stream_sends_official_application_heartbeat(monkeypatch):
    import json
    import sys
    import threading
    import time
    import types

    from smart_money.hyperliquid import HyperliquidPublicClient

    stop = threading.Event()
    sent = []
    reconnects = []

    class App:
        def __init__(self, _url, *, on_open, on_message, on_error, on_close):
            self.on_open = on_open
            self.on_message = on_message
            self.on_error = on_error
            self.on_close = on_close
            self.closed = False

        def send(self, payload):
            sent.append(json.loads(payload))

        def close(self):
            self.closed = True

        def run_forever(self, *args, **kwargs):
            assert args == () and kwargs == {}
            self.on_open(self)
            deadline = time.monotonic() + 1
            while (not any(item.get("method") == "ping" for item in sent)
                   and time.monotonic() < deadline):
                time.sleep(0.005)
            stop.set()
            self.on_close(self, 1000, "test-complete")

    monkeypatch.setitem(
        sys.modules, "websocket", types.SimpleNamespace(WebSocketApp=App))
    client = HyperliquidPublicClient()
    client.run_user_fill_stream(
        (WALLET, WALLET_2), on_payload=lambda _payload: None,
        on_reconnect=lambda: reconnects.append(True), stop_event=stop,
        heartbeat_seconds=0.01)
    subscriptions = [item for item in sent
                     if item.get("method") == "subscribe"]
    assert len(subscriptions) == 2
    assert {item["subscription"]["user"] for item in subscriptions} == {
        WALLET, WALLET_2}
    assert any(item == {"method": "ping"} for item in sent)
    assert reconnects == [True]


def test_schema_uses_bigint_for_epoch_milliseconds_and_telegram_ids():
    from pathlib import Path

    runtime_schema = Path("smart_money/store.py").read_text(encoding="utf-8")
    migration = Path(
        "database/migrations/20261019_smart_money_radar.sql").read_text(
            encoding="utf-8")
    for column in ("event_time_ms", "updated_at_ms", "telegram_message_id"):
        assert f"{column} BIGINT" in runtime_schema
        assert f"{column} BIGINT" in migration


def test_all_server_owned_radar_tables_are_closed_to_postgrest_roles():
    from pathlib import Path

    from smart_money.store import _RADAR_TABLES

    runtime_schema = Path("smart_money/store.py").read_text(encoding="utf-8")
    migration = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(Path("database/migrations").glob("*.sql")))
    assert "Production DDL is migration-owned" in runtime_schema
    assert "REVOKE ALL PRIVILEGES ON TABLE public.%I FROM anon, authenticated" \
        in migration
    assert "GRANT SELECT, INSERT, UPDATE, DELETE" in migration
    assert "CREATE POLICY smart_money_viva_app_server" in migration
    assert "OWNER TO viva_app" not in migration
    for table in _RADAR_TABLES:
        assert (f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY;"
                in migration)


def test_postgres_runtime_validates_schema_without_ddl(monkeypatch):
    from contextlib import contextmanager

    from smart_money.store import (
        _POSTGRES_REQUIRED_COLUMNS, _RADAR_TABLES,
    )

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return list(self.rows)

    class Session:
        def __init__(self):
            self.statements = []

        def execute(self, sql, params=()):
            del params
            self.statements.append(sql)
            if "FROM pg_class" in sql:
                return Result([{
                    "table_name": table, "rls_enabled": True,
                    "can_select": True, "can_insert": True,
                    "can_update": True, "can_delete": True,
                } for table in _RADAR_TABLES])
            if "information_schema.columns" in sql:
                return Result([
                    {"table_name": table, "column_name": column}
                    for table, columns in _POSTGRES_REQUIRED_COLUMNS.items()
                    for column in columns
                ])
            if "FROM pg_policies" in sql:
                return Result([{"tablename": table}
                               for table in _RADAR_TABLES])
            raise AssertionError(f"unexpected PostgreSQL statement: {sql}")

    session = Session()

    @contextmanager
    def connection():
        yield session

    store = SqlRadarStore(use_postgres=True)
    monkeypatch.setattr(store, "_connection", connection)
    store.init_schema()
    assert store._schema_ready is True
    assert len(session.statements) == 3
    assert all(statement.lstrip().upper().startswith("SELECT")
               for statement in session.statements)


def test_postgres_session_does_not_interpolate_literal_percent_without_params():
    from smart_money.store import _PgSession

    class Cursor:
        def __init__(self):
            self.calls = []

        def execute(self, *args):
            self.calls.append(args)

    cursor = Cursor()
    session = _PgSession(cursor)
    wildcard_sql = "SELECT 1 WHERE 'smart_money_wallets' LIKE 'smart_money_%'"
    assert session.execute(wildcard_sql) is cursor
    session.execute("SELECT 1 WHERE value = ?", ("x",))
    assert cursor.calls == [
        (wildcard_sql,),
        ("SELECT 1 WHERE value = %s", ("x",)),
    ]


def test_publication_arms_from_one_qualified_baselined_wallet_after_canary(
        tmp_path):
    store = SqlRadarStore(tmp_path / "min-one-publication.db", use_postgres=False)
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, telegram_enabled=True,
            telegram_bot_token="token", telegram_chat_id="-1001",
            publication_paused=False,
            publication_canary_minutes=60),
        store=store)
    assert runtime.config.minimum_publish_registry == 1
    store.upsert_wallet(
        WALLET, rank=1, metrics=qualified_metrics(WALLET, alt_core=True),
        selection_tier=TIER_A_ALT_CORE, selection_reason="TEST_VERIFIED")
    store.mark_baseline(WALLET)
    runtime.status.telegram_destination_verified = True
    runtime.status.last_reconcile_ms = 1
    assert runtime._evaluate_publication_gate(now_ms=1_000) is False
    assert runtime._evaluate_publication_gate(
        now_ms=1_000 + 60 * 60_000 - 1) is False
    assert runtime._evaluate_publication_gate(
        now_ms=1_000 + 60 * 60_000) is True
    assert runtime.status.telegram_publication_ready is True


def test_publication_never_arms_with_zero_qualified_wallets(tmp_path):
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, telegram_enabled=True,
            telegram_bot_token="token", telegram_chat_id="-1001",
            publication_paused=False,
            publication_canary_minutes=15),
        store=SqlRadarStore(tmp_path / "zero-publication.db", use_postgres=False))
    runtime.status.telegram_destination_verified = True
    runtime.status.last_reconcile_ms = 1
    assert runtime._evaluate_publication_gate(now_ms=1_000) is False
    assert runtime._evaluate_publication_gate(
        now_ms=1_000 + 99 * 60_000) is False
    assert runtime.status.telegram_publication_ready is False


def test_radar_publishes_only_high_confidence_and_respects_kill_switch(tmp_path):
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, telegram_enabled=True,
            telegram_bot_token="token", telegram_chat_id="-1001",
            publication_paused=True),
        store=SqlRadarStore(tmp_path / "kill-switch.db", use_postgres=False))
    runtime._publication_ready.set()
    assert runtime._delivery_status(EventOrigin.POLL, high_confidence=True) == "SKIPPED_PAUSED"
    assert runtime._evaluate_publication_gate(now_ms=1_000) is False
    assert runtime.status.telegram_publication_ready is False
    from dataclasses import replace as _replace
    open_runtime = SmartMoneyRuntime(
        _replace(runtime.config, publication_paused=False),
        store=runtime.store)
    open_runtime._publication_ready.set()
    assert open_runtime._delivery_status(
        EventOrigin.POLL, high_confidence=False) == "SKIPPED_LOW_CONFIDENCE"


def test_radar_message_starts_with_separator_and_keeps_same_chain_identity():
    from smart_money.formatting import RADAR_SEP, format_event
    outcome = classify_fill(
        fill(fill_id="sep-open", start="0", size="1", side="B", time_ms=9),
        None)
    text = format_event(outcome.event, outcome.next_state, metrics={})
    assert text.splitlines()[0] == RADAR_SEP
    assert outcome.event.position_id in text


def test_low_confidence_transition_advances_state_without_event_row(tmp_path):
    path = tmp_path / "radar_lowconf.db"
    store = SqlRadarStore(path, use_postgres=False)
    store.init_schema()
    store.upsert_wallet(WALLET)
    f = fill(fill_id="lowconf-open", start="0", size="1", side="B", time_ms=100)
    res = classify_fill(f, None)
    assert store.commit_fill_event(
        f, res.event, res.next_state,
        delivery_status="SKIPPED_LOW_CONFIDENCE",
        analytics_state=new_analytics_state())
    assert store.get_position(WALLET, f.asset) is not None
    with store._connection() as db:
        n = db.execute("SELECT COUNT(*) FROM smart_money_events").fetchone()[0]
    assert n == 0


def test_publication_canary_default_is_zero_minutes():
    from smart_money.config import SmartMoneyConfig
    assert SmartMoneyConfig().publication_canary_minutes == 0


def test_publication_gate_allows_upward_tier_b_promotion_without_disarm(tmp_path):
    """Dropping one Tier A wallet to rank=0 promotes a qualified Tier B reserve
    into the freed core slot; publication must stay armed instead of stalling."""
    store = SqlRadarStore(tmp_path / "tier-promo.db", use_postgres=False)
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, telegram_enabled=True,
            telegram_bot_token="token", telegram_chat_id="-1001",
            publication_paused=False,
            core_wallet_limit=1, minimum_publish_registry=1,
            publication_canary_minutes=0),
        store=store)
    w_a = f"0x{1:040x}"
    w_b = f"0x{2:040x}"
    store.upsert_wallet(
        w_a, rank=0, metrics=qualified_metrics(w_a, alt_core=True),
        selection_tier=TIER_A_ALT_CORE, selection_reason="DROPPED_TEMP")
    store.mark_baseline(w_a)
    store.upsert_wallet(
        w_b, rank=1, metrics=qualified_metrics(w_b, alt_core=True),
        selection_tier=TIER_B_PROVEN_CRYPTO, selection_reason="STRICT_ALTCOIN_RESERVE")
    store.mark_baseline(w_b)
    runtime.status.telegram_destination_verified = True
    runtime.status.last_reconcile_ms = 1
    assert runtime._evaluate_publication_gate(now_ms=1_000) is True
    assert runtime.status.telegram_publication_ready is True

    # Conversely, a wallet stored as Tier A that is no longer eligible as Tier A must fail closed.
    w_bad = f"0x{3:040x}"
    store.upsert_wallet(
        w_bad, rank=2, metrics=qualified_metrics(w_bad, alt_core=False),
        selection_tier=TIER_A_ALT_CORE, selection_reason="STALE_TIER_A")
    store.mark_baseline(w_bad)
    assert runtime._evaluate_publication_gate(now_ms=2_000) is False


def test_bootstrap_discovery_stops_when_full_registry_is_90pct_qualified(tmp_path):
    runtime = SmartMoneyRuntime(
        SmartMoneyConfig(
            enabled=True, registry_limit=100, discovery_target_registry=100,
            discovery_bootstrap_cohorts=40),
        store=SqlRadarStore(tmp_path / "stable-bootstrap.db", use_postgres=False))
    runtime.status.registry_count = 100
    runtime.status.qualified_registry_count = 95
    assert runtime._bootstrap_discovery_active(50) is False
    assert runtime._bootstrap_discovery_active(10) is True
    runtime.status.qualified_registry_count = 85
    assert runtime._bootstrap_discovery_active(50) is True
