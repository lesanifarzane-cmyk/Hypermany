from __future__ import annotations

from smart_money.store import SqlRadarStore


def _trade(trade_id="agg-1", *, asset="BTC", direction="LONG", status="OPEN"):
    return {
        "trade_id": trade_id, "asset": asset, "market": "PERP",
        "direction": direction, "status": status,
        "cohort_signature": trade_id, "wallets": ["0xa", "0xb", "0xc"],
        "position_ids": ["p1", "p2", "p3"],
        "entries": ["100", "101", "102"],
        "entry_low": "100", "entry_high": "102", "planned_entry": "101",
        "first_entry_anchor": "100", "first_entry_ms": 1_700_000_000_000,
        "trigger_timeframe": "4h", "pattern_name": "ASCENDING TRIANGLE",
        "stop_price": "98", "targets": ["103", "105", "107"],
        "candidate": {"signal_id": "viva-test", "metadata": {"test": True}},
        "ladder": {"entry": 101, "original_sl": 98,
                   "targets": [103, 105, 107], "weights": [60, 20, 20],
                   "hit_index": 0, "closed": False},
        "last_candle_ms": 1_700_000_000_000,
        "created_at_ms": 1_700_000_000_100,
        "updated_at_ms": 1_700_000_000_100,
    }


def test_aggregate_trade_and_ladder_survive_store_restart(tmp_path):
    path = tmp_path / "aggregate.sqlite"
    store = SqlRadarStore(path, use_postgres=False)
    assert store.create_aggregate_trade(_trade())
    assert not store.create_aggregate_trade(_trade("agg-duplicate"))

    reopened = SqlRadarStore(path, use_postgres=False)
    active = reopened.list_aggregate_trades()
    assert len(active) == 1
    trade = active[0]
    assert trade["trade_id"] == "agg-1"
    assert trade["wallets"] == ["0xa", "0xb", "0xc"]
    assert trade["planned_entry"] == "101"
    assert trade["ladder"]["targets"] == [103, 105, 107]

    reopened.update_aggregate_trade(
        "agg-1", status="EXITED_WAITING_COHORT_FLAT",
        exit_reason="STOP", exit_price="98", exit_time_ms=1_700_000_000_200)
    assert reopened.list_aggregate_trades()[0]["status"] == \
        "EXITED_WAITING_COHORT_FLAT"
    # A stopped aggregate still owns the same-side gate until the cohort is flat.
    assert not reopened.create_aggregate_trade(_trade("agg-2"))
    reopened.update_aggregate_trade("agg-1", status="CLOSED")
    assert reopened.create_aggregate_trade(_trade("agg-2"))


def test_aggregate_outbox_is_idempotent_and_chart_budget_is_two_per_symbol_window(tmp_path):
    store = SqlRadarStore(tmp_path / "aggregate-outbox.sqlite", use_postgres=False)
    window = 1_700_000_000_000
    payload = {"schema": "SM_AGGREGATE_TRADE_V1"}
    created, outbox_id = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="agg-1", asset="BTC", market="PERP",
        direction="LONG", window_start_ms=window,
        payload_text="aggregate message", payload=payload,
        now_ms=window + 10)
    assert created
    duplicate, duplicate_id = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="agg-1", asset="BTC", market="PERP",
        direction="LONG", window_start_ms=window,
        payload_text="duplicate", payload=payload,
        now_ms=window + 20)
    assert not duplicate
    assert duplicate_id == outbox_id

    assert store.reserve_chart_slot("BTC", window)
    assert store.reserve_chart_slot("BTC", window)
    assert not store.reserve_chart_slot("BTC", window)
    assert store.reserve_chart_slot("BTC", window + 7_200_000)

    assert store.prepare_aggregate_chart(outbox_id)
    assert not store.prepare_aggregate_chart(outbox_id)
    assert store.save_aggregate_chart(outbox_id, b"\x89PNG-test")
    claimed = store.claim_next_aggregate_outbox(now_ms=window + 100)
    assert claimed["outbox_id"] == outbox_id
    assert claimed["chart_bytes"] == b"\x89PNG-test"
    assert claimed["payload"] == payload
    store.mark_aggregate_text_sent(outbox_id, 55)
    store.mark_aggregate_chart_sent(outbox_id, 66)
    assert store.finish_aggregate_outbox(outbox_id, delivered_at_ms=window + 200)
    row = store.get_aggregate_outbox(outbox_id)
    assert row["delivery_status"] == "DELIVERED"
    assert row["text_message_id"] == 55
    assert row["chart_message_id"] == 66


def test_activity_outbox_uses_a_single_global_key_per_completed_window(tmp_path):
    store = SqlRadarStore(tmp_path / "activity.sqlite", use_postgres=False)
    start = 1_700_000_000_000
    created, first_id = store.create_aggregate_outbox(
        kind="ACTIVITY", window_start_ms=start, payload_text="global",
        payload={"rows": [{"asset": "BTC"}]}, now_ms=start + 1)
    duplicate, second_id = store.create_aggregate_outbox(
        kind="ACTIVITY", window_start_ms=start, payload_text="duplicate",
        payload={}, now_ms=start + 2)
    assert created and not duplicate and first_id == second_id
    assert store.claim_next_aggregate_outbox(now_ms=start + 3)["kind"] == "ACTIVITY"


def test_publication_disarm_discards_pending_aggregate_outbox(tmp_path):
    store = SqlRadarStore(tmp_path / "disarm.sqlite", use_postgres=False)
    created, outbox_id = store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="agg-1", asset="BTC", market="PERP",
        direction="LONG", window_start_ms=1_700_000_000_000,
        payload_text="no stale replay", now_ms=1_700_000_000_001)
    assert created
    assert store.disarm_publication_backlog() >= 1
    assert store.get_aggregate_outbox(outbox_id)["delivery_status"] == \
        "SKIPPED_PUBLICATION_GATE"
