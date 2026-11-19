"""Transactional retry outbox for lifecycle Telegram publications.

TP/stop/final state is committed before Telegram can be contacted.  Market
writers therefore insert each event into ``publication_outbox`` with the SAME
SQL cursor that advances the trade.  A crash can delay a card, but cannot lose
it.  Rows are acknowledged only after every configured destination has an
immutable stage-artifact delivery receipt.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone

_LOCK = threading.RLock()
_DURABLE = {"STOP", "TRAIL_STOP", "CLOSED"}


def is_durable_event(event: dict) -> bool:
    kind = str((event or {}).get("event") or "").upper()
    return kind.startswith("TP") or kind in _DURABLE


def event_id(event: dict) -> str:
    sid = str((event or {}).get("signal_id") or "")
    kind = str((event or {}).get("event") or "").upper()
    # One position owns one TPn, one stop verdict and one final verdict.
    if sid and kind:
        return f"{sid}:{kind}"
    blob = json.dumps(event or {}, sort_keys=True, default=str).encode("utf-8")
    return "anon:" + hashlib.sha256(blob).hexdigest()[:24]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _ensure_table(cursor) -> None:
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS publication_outbox (
            event_id TEXT PRIMARY KEY,
            signal_id TEXT NOT NULL,
            event_kind TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            acknowledged_at TEXT
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_publication_outbox_pending
        ON publication_outbox(status, created_at)
    """)


def _clean_event(event: dict) -> dict:
    clean = dict(event or {})
    clean.pop("_outbox", None)
    # Normalize numpy/timestamp values now, rather than discovering an
    # unserializable payload after the market transaction has advanced.
    return json.loads(json.dumps(clean, ensure_ascii=False, default=str))


def enqueue_with_cursor(cursor, events) -> int:
    """Insert durable events using an already-open market-state transaction."""
    from database import db as legacy_db
    _ensure_table(cursor)
    p = legacy_db._ph()
    sql = (
        "INSERT INTO publication_outbox "
        "(event_id,signal_id,event_kind,payload_json,status,attempts,last_error,created_at,updated_at) "
        f"VALUES ({p},{p},{p},{p},'PENDING',0,'',{p},{p}) "
        "ON CONFLICT(event_id) DO NOTHING"
    )
    inserted = 0
    for raw in events or ():
        if not is_durable_event(raw):
            continue
        event = _clean_event(raw)
        eid = event_id(event)
        now = _now()
        cursor.execute(sql, (
            eid, str(event.get("signal_id") or ""),
            str(event.get("event") or "").upper(),
            json.dumps(event, ensure_ascii=False, sort_keys=True, default=str),
            now, now,
        ))
        try:
            inserted += max(0, int(cursor.rowcount or 0))
        except Exception:
            pass
    return inserted


def _pending_with_cursor(cursor) -> list[dict]:
    _ensure_table(cursor)
    cursor.execute("""
        SELECT event_id,payload_json,attempts,last_error,created_at,updated_at
        FROM publication_outbox
        WHERE status='PENDING'
        ORDER BY created_at,event_id
    """)
    rows = cursor.fetchall()
    result = []
    for event_key, payload, attempts, last_error, created_at, updated_at in rows:
        try:
            event = json.loads(payload or "{}")
        except Exception:
            event = {}
        event["_outbox"] = {
            "id": str(event_key), "attempts": int(attempts or 0),
            "last_error": str(last_error or ""),
            "created_at": str(created_at or ""), "updated_at": str(updated_at or ""),
        }
        result.append(event)
    return result


def enqueue(events) -> list[dict]:
    """Persist new events and return all pending rows (including older retries)."""
    from database import db as legacy_db
    with _LOCK, legacy_db.db_cursor() as cursor:
        enqueue_with_cursor(cursor, events)
        return _pending_with_cursor(cursor)


def pending() -> list[dict]:
    from database import db as legacy_db
    with _LOCK, legacy_db.db_cursor() as cursor:
        return _pending_with_cursor(cursor)


def fail(event: dict, error: str = "") -> None:
    from database import db as legacy_db
    p = legacy_db._ph()
    with _LOCK, legacy_db.db_cursor() as cursor:
        _ensure_table(cursor)
        cursor.execute(
            "UPDATE publication_outbox SET attempts=attempts+1,last_error=" + p
            + ",updated_at=" + p + " WHERE event_id=" + p + " AND status='PENDING'",
            (str(error or "")[:500], _now(), event_id(event)),
        )


def acknowledge(event: dict) -> None:
    """Seal an event after all required destination receipts succeeded."""
    from database import db as legacy_db
    p = legacy_db._ph()
    now = _now()
    with _LOCK, legacy_db.db_cursor() as cursor:
        _ensure_table(cursor)
        cursor.execute(
            "UPDATE publication_outbox SET status='ACKED',updated_at=" + p
            + ",acknowledged_at=" + p + ",last_error='' "
            + "WHERE event_id=" + p + " AND status='PENDING'",
            (now, now, event_id(event)),
        )


def clear_for_tests() -> None:
    from database import db as legacy_db
    with _LOCK, legacy_db.db_cursor() as cursor:
        _ensure_table(cursor)
        cursor.execute("DELETE FROM publication_outbox")
