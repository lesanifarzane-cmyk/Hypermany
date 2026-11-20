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
import os
import threading
from datetime import datetime, timedelta, timezone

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


def _int_env(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default)) or default))
    except (TypeError, ValueError):
        return default


def _retry_base_seconds() -> int:
    return _int_env("OUTBOX_RETRY_BASE_SECONDS", 30, 0)


def _retry_max_seconds() -> int:
    return _int_env("OUTBOX_RETRY_MAX_SECONDS", 3600, 0)


def _retry_max_attempts() -> int:
    # 32 attempts with the defaults retain roughly one day of bounded retries
    # before manual quarantine; the durable payload is never deleted.
    return _int_env("OUTBOX_RETRY_MAX_ATTEMPTS", 32, 1)


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except Exception:
        return None


def _retry_delay_seconds(event_key: str, attempts: int) -> float:
    if attempts <= 0:
        return 0.0
    base = _retry_base_seconds()
    cap = _retry_max_seconds()
    if base <= 0 or cap <= 0:
        return 0.0
    # Cap the exponent before calculating it; old production rows reached
    # 27,000 attempts and must not construct an enormous integer.
    exponent = min(max(0, int(attempts) - 1), 30)
    delay = min(cap, base * (2 ** exponent))
    # Stable ±15% jitter avoids synchronized retries after a restart while
    # preserving deterministic tests and one retry schedule per event id.
    bucket = int(hashlib.sha256(str(event_key).encode()).hexdigest()[:8], 16)
    jitter = 0.85 + (bucket % 3001) / 10_000.0
    return max(0.0, float(delay) * jitter)


def _retry_due(event_key: str, attempts: int, updated_at: str,
               now: datetime | None = None) -> tuple[bool, str]:
    if attempts <= 0:
        return True, ""
    updated = _parse_time(updated_at)
    if updated is None:
        return True, ""
    due_at = updated + timedelta(seconds=_retry_delay_seconds(event_key, attempts))
    instant = now or datetime.now(timezone.utc)
    return instant >= due_at, due_at.isoformat(timespec="seconds")


def _ensure_table(cursor) -> None:
    """Test/bootstrap fallback only; production schema is created by init_db().

    This function must never run on enqueue/pending/fail/acknowledge hot paths.
    Production statistics showed 283,225 CREATE TABLE and 283,224 CREATE INDEX
    calls even though both objects already existed.
    """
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


def _pending_with_cursor(cursor, *, include_deferred: bool = False) -> list[dict]:
    """Return retry work that is due; preserve but quarantine exhausted rows."""
    from database import db as legacy_db

    cursor.execute("""
        SELECT event_id,payload_json,attempts,last_error,created_at,updated_at
        FROM publication_outbox
        WHERE status='PENDING'
        ORDER BY created_at,event_id
    """)
    rows = cursor.fetchall()
    result = []
    now = datetime.now(timezone.utc)
    maximum = _retry_max_attempts()
    p = legacy_db._ph()
    for event_key, payload, attempts, last_error, created_at, updated_at in rows:
        event_key = str(event_key)
        attempts = int(attempts or 0)
        if attempts >= maximum:
            # One terminal write, never a delete.  The payload and complete
            # error history remain available for repair/manual replay.
            cursor.execute(
                "UPDATE publication_outbox SET status='QUARANTINED',updated_at=" + p
                + ",last_error=" + p
                + " WHERE event_id=" + p + " AND status='PENDING'",
                (_now(), (str(last_error or "")[:420]
                          + f" | quarantined after {attempts} attempts")[:500],
                 event_key),
            )
            print(f"OUTBOX_QUARANTINED | {event_key} | attempts={attempts}")
            continue
        due, due_at = _retry_due(event_key, attempts, str(updated_at or ""), now)
        if not due and not include_deferred:
            continue
        try:
            event = json.loads(payload or "{}")
        except Exception:
            event = {}
        event["_outbox"] = {
            "id": event_key, "attempts": attempts,
            "last_error": str(last_error or ""),
            "created_at": str(created_at or ""), "updated_at": str(updated_at or ""),
            "retry_due": bool(due), "next_retry_at": due_at,
        }
        result.append(event)
    return result


def enqueue(events) -> list[dict]:
    """Persist new events and return new/due retry work only."""
    from database import db as legacy_db
    with _LOCK, legacy_db.db_cursor() as cursor:
        enqueue_with_cursor(cursor, events)
        # The publisher needs deferred predecessors too, solely to preserve
        # TP→STOP→CLOSED ordering. It will not attempt them before retry_due.
        return _pending_with_cursor(cursor, include_deferred=True)


def pending(*, include_deferred: bool = False) -> list[dict]:
    from database import db as legacy_db
    with _LOCK, legacy_db.db_cursor() as cursor:
        return _pending_with_cursor(cursor, include_deferred=include_deferred)


def fail(event: dict, error: str = "") -> None:
    from database import db as legacy_db
    p = legacy_db._ph()
    with _LOCK, legacy_db.db_cursor() as cursor:
        cursor.execute(
            "UPDATE publication_outbox SET attempts=attempts+1,status="
            + "CASE WHEN attempts+1>=" + p
            + " THEN 'QUARANTINED' ELSE status END,last_error=" + p
            + ",updated_at=" + p + " WHERE event_id=" + p + " AND status='PENDING'",
            (_retry_max_attempts(), str(error or "")[:500], _now(), event_id(event)),
        )


def acknowledge(event: dict) -> None:
    """Seal an event after all required destination receipts succeeded."""
    from database import db as legacy_db
    p = legacy_db._ph()
    now = _now()
    with _LOCK, legacy_db.db_cursor() as cursor:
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
