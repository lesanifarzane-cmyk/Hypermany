"""Durability acceptance tests: atomic receipts, CAS lifecycle, and deletion guards."""
from __future__ import annotations

import copy
import importlib
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest


def _purge_receipt(signal_id: str, message_id: int = 101,
                   *, closed_at: str | None = None) -> dict:
    return {
        "schema": "telegram-purge-v1",
        "signal_id": signal_id,
        "status": "VERIFIED_ABSENT",
        "attempted": 1,
        "resolved": 1,
        "retryable": 0,
        "terminal_failed": 0,
        "lanes": [{
            "schema": "telegram-delete-v1",
            "operation": "deleteMessage",
            "chat_id": "-1001",
            "requested_ids": [message_id],
            "status": "ALL_RESOLVED",
            "ok": True,
            "resolved_ids": [message_id],
            "retryable_ids": [],
            "terminal_failed_ids": [],
        }],
        "closure_status": "VERIFIED_ABSENT",
        "closed_at": closed_at or datetime.now(timezone.utc).isoformat(),
    }


def _timeout_receipt(signal_id: str, message_id: int = 101,
                     *, closed_at: str | None = None) -> dict:
    receipt = _purge_receipt(signal_id, message_id, closed_at=closed_at)
    receipt.update({
        "status": "FAILED_RETRYABLE", "resolved": 0,
        "retryable": 1, "closure_status": "TELEGRAM_48H_TIMEOUT",
    })
    receipt["lanes"][0].update({
        "status": "FAILED_RETRYABLE", "ok": False,
        "resolved_ids": [], "retryable_ids": [message_id],
    })
    return receipt


@pytest.fixture()
def store(tmp_path, monkeypatch):
    db_path = tmp_path / "candidates.db"
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(db_path))

    # These tests deliberately reload the persistence modules against an
    # isolated SQLite file.  Preserve *both* sys.modules and the attributes on
    # the database package: otherwise the last temporary module leaks into
    # later test files, while their already-collected aliases still point at
    # the original module (two independent KV stores in one process).
    import database as database_package
    names = ("database.candidate_store", "database.bot_kv")
    missing = object()
    saved_modules = {name: sys.modules.get(name, missing) for name in names}
    saved_attrs = {
        name.rsplit(".", 1)[1]: getattr(
            database_package, name.rsplit(".", 1)[1], missing)
        for name in names
    }
    for name in names:
        sys.modules.pop(name, None)
    module = importlib.import_module("database.candidate_store")
    kv = importlib.import_module("database.bot_kv")
    module.init_candidate_store()
    try:
        yield module, kv
    finally:
        for name in names:
            sys.modules.pop(name, None)
            previous = saved_modules[name]
            if previous is not missing:
                sys.modules[name] = previous
        for attr, previous in saved_attrs.items():
            if previous is missing:
                try:
                    delattr(database_package, attr)
                except AttributeError:
                    pass
            else:
                setattr(database_package, attr, previous)


def _add(store_module, signal_id: str, *, status: str = "NEW",
         created_at: str | None = None):
    from analysis.models import SignalCandidate

    c = SignalCandidate(
        signal_id=signal_id, symbol="BTCUSDT", style="SWING",
        setup_code="ALBROX", setup_name="A", strategy_fa="a",
        direction="LONG", score=7, status=status,
        entry_zone_bottom=99.0, entry_zone_top=101.0, planned_entry=100.0,
        sl=95.0, tp1=110.0, tp2=120.0, rr_tp1=2.0, rr_tp2=4.0,
        bias="BULLISH", trigger_timeframe="4h",
        created_at=created_at or datetime.now(timezone.utc).isoformat(),
    )
    assert store_module.add_candidate(c)
    return c


def _purged_at(store_module, signal_id: str) -> str:
    with store_module._connection() as db:
        row = db.execute(
            "SELECT COALESCE(telegram_purged_at,'') AS p FROM signal_candidates WHERE signal_id=?",
            (signal_id,),
        ).fetchone()
    return str((row["p"] if isinstance(row, dict) else row[0]) or "") if row else ""


def _get_candidate(store_module, signal_id: str):
    from analysis.models import SignalCandidate

    with store_module._connection() as db:
        row = db.execute(
            "SELECT payload, lifecycle_version FROM signal_candidates WHERE signal_id=?",
            (signal_id,),
        ).fetchone()
    if not row:
        return None
    candidate = SignalCandidate.from_json(row["payload"])
    candidate.lifecycle_version = int(row["lifecycle_version"] or 0)
    return candidate


def _set_updated_at(store_module, signal_id: str, stamp: str) -> None:
    with store_module._connection() as db:
        db.execute("UPDATE signal_candidates SET updated_at=? WHERE signal_id=?",
                   (stamp, signal_id))


def test_receipt_required_validated_and_semantically_idempotent(store):
    candidate_store, kv = store
    _add(candidate_store, "R1")
    receipt = _purge_receipt("R1")

    assert candidate_store.mark_candidate_telegram_purged("R1") is False
    assert candidate_store.mark_candidate_telegram_purged("R1", receipt=receipt) is True
    assert candidate_store.mark_candidate_telegram_purged(
        "R1", receipt=dict(reversed(list(receipt.items())))) is True
    assert candidate_store.mark_candidate_telegram_purged(
        "R1", receipt=_purge_receipt("R1", 999)) is False
    kv._reset_cache()
    assert kv.get_json("telegram_delete_receipt:R1") == receipt


def test_invalid_partition_duplicate_or_counter_is_rejected(store):
    candidate_store, _ = store
    _add(candidate_store, "BAD")
    bad = _purge_receipt("BAD")
    bad["lanes"][0]["retryable_ids"] = [101]
    bad["lanes"][0]["status"] = "PARTIAL"
    bad["lanes"][0]["ok"] = False
    bad["retryable"] = 1
    assert candidate_store.mark_candidate_telegram_purged("BAD", receipt=bad) is False

    bad2 = _purge_receipt("BAD")
    bad2["resolved"] = 2
    assert candidate_store.mark_candidate_telegram_purged("BAD", receipt=bad2) is False

    bad3 = _purge_receipt("BAD")
    bad3["lanes"][0]["status"] = "FAILED_RETRYABLE"
    bad3["lanes"][0]["ok"] = False
    assert candidate_store.mark_candidate_telegram_purged("BAD", receipt=bad3) is False
    assert _purged_at(candidate_store, "BAD") == ""


def test_receipt_and_lifecycle_mark_commit_atomically_under_failure(store):
    candidate_store, kv = store
    _add(candidate_store, "F1")
    with candidate_store._connection() as db:
        db.execute("""
            CREATE TRIGGER fail_purge BEFORE UPDATE OF telegram_purged_at
            ON signal_candidates WHEN NEW.signal_id='F1'
            BEGIN SELECT RAISE(ABORT,'injected failure'); END
        """)

    assert candidate_store.mark_candidate_telegram_purged(
        "F1", receipt=_purge_receipt("F1")) is False
    kv._reset_cache()
    assert kv.get_json("telegram_delete_receipt:F1") is None
    assert _purged_at(candidate_store, "F1") == ""


def test_concurrent_identical_closure_is_idempotent(store):
    candidate_store, _ = store
    _add(candidate_store, "C1")
    receipt = _purge_receipt("C1")
    barrier = threading.Barrier(3)
    output: list[bool] = []

    def worker():
        barrier.wait()
        output.append(candidate_store.mark_candidate_telegram_purged(
            "C1", receipt=copy.deepcopy(receipt)))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(timeout=10)
    assert output == [True, True]


def test_timeout_is_explicit_and_cannot_be_forged_before_48h(store):
    candidate_store, _ = store
    now = datetime.now(timezone.utc)
    _add(candidate_store, "EARLY", created_at=(now - timedelta(hours=47)).isoformat())
    assert candidate_store.mark_candidate_telegram_purged(
        "EARLY", receipt=_timeout_receipt("EARLY")) is False

    _add(candidate_store, "LATE", created_at=(now - timedelta(hours=49)).isoformat())
    assert candidate_store.mark_candidate_telegram_purged(
        "LATE", receipt=_timeout_receipt("LATE")) is True


def test_cleanup_and_direct_delete_require_durable_closure_even_when_confirmed(store):
    candidate_store, _ = store
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    _add(candidate_store, "NEW-OLD", created_at=old)
    _add(candidate_store, "CONF-OLD", status="CONFIRMED", created_at=old)
    _set_updated_at(candidate_store, "NEW-OLD", old)
    _set_updated_at(candidate_store, "CONF-OLD", old)

    assert candidate_store.cleanup_candidates(retention_days=1) == 0
    assert candidate_store.delete_candidate("NEW-OLD") is False
    assert candidate_store.delete_candidate("CONF-OLD") is False
    assert _get_candidate(candidate_store, "NEW-OLD") is not None
    assert _get_candidate(candidate_store, "CONF-OLD") is not None

    assert candidate_store.mark_candidate_telegram_purged(
        "NEW-OLD", receipt=_purge_receipt("NEW-OLD"))
    # This API retires only the unconfirmed package.  It must never bless a
    # CONFIRMED row for deletion; confirmed hand-off needs its own policy.
    assert candidate_store.mark_candidate_telegram_purged(
        "CONF-OLD", receipt=_purge_receipt("CONF-OLD")) is False
    assert candidate_store.cleanup_candidates(retention_days=1) == 1
    assert _get_candidate(candidate_store, "NEW-OLD") is None
    assert _get_candidate(candidate_store, "CONF-OLD") is not None


def test_update_candidate_uses_version_cas_and_blocks_stale_overwrite(store):
    candidate_store, _ = store
    _add(candidate_store, "CAS")
    first = _get_candidate(candidate_store, "CAS")
    stale = _get_candidate(candidate_store, "CAS")
    assert first is not None and stale is not None

    first.status = "ARMED"
    assert candidate_store.update_candidate(first) is True
    assert first.lifecycle_version == 1

    stale.status = "REJECTED"
    assert candidate_store.update_candidate(stale) is False
    current = _get_candidate(candidate_store, "CAS")
    assert current.status == "ARMED"
    assert current.lifecycle_version == 1


def test_telegram_delete_receipt_is_structured_and_per_id_partitioned(monkeypatch):
    import bot.messages_v7 as messages

    def fake_request(endpoint, chat_id, ids):
        if len(ids) > 1:
            # Force the real batch-decomposition path.
            return messages._delete_receipt(
                endpoint=endpoint, chat_id=chat_id, ids=ids,
                status="FAILED_TERMINAL", attempts=1, error_code=400,
                description="bad member",
            )
        status = {1: "DELETED", 2: "ALREADY_ABSENT",
                  3: "FAILED_RETRYABLE"}[ids[0]]
        return messages._delete_receipt(
            endpoint=endpoint, chat_id=chat_id, ids=ids,
            status=status, attempts=1,
            error_code=0 if status == "DELETED" else (400 if ids[0] == 2 else 500),
        )

    monkeypatch.setattr(messages, "_tg_delete_request", fake_request)
    receipt = messages.delete_messages_outcome("chat", [1, 2, 3])
    assert receipt["requested_ids"] == [1, 2, 3]
    assert receipt["resolved_ids"] == [1, 2]
    assert receipt["retryable_ids"] == [3]
    assert receipt["terminal_failed_ids"] == []
    assert receipt["status"] == "PARTIAL"
    assert receipt["ok"] is False
    assert {item["message_id"] for item in receipt["items"]} == {1, 2, 3}
