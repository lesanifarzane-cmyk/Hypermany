"""DB-backed at-most-once state machine for Telegram stage deliveries.

A process-local lock and a JSON receipt cannot coordinate Railway workers.  One
row here owns (semantic scenario, lifecycle stage, role, destination).  The row
is RESERVED before work and SENDING before the first Telegram request.  A
SENDING row with a missing receipt is never lease-retried automatically: after
a crash its external side effect is unknowable, so retrying could create the
exact duplicate this state machine exists to prevent.  A SENDING row with both
Telegram message ids is different: the complete external receipt is durable and
may be atomically adopted as COMMITTED during a rolling-deploy handover.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import threading
import uuid
from typing import Any

from database.candidate_store import _active_cache_namespace, _connection, _use_pg


@dataclass(frozen=True)
class PublicationClaim:
    outcome: str
    semantic_key: str
    stage: str
    role: str
    destination: str
    signal_id: str
    owner_signal_id: str
    token: str = ""
    state: str = ""
    photo_message_id: int = 0
    text_message_id: int = 0

    @property
    def acquired(self) -> bool:
        return self.outcome == "ACQUIRED" and bool(self.token)

    @property
    def committed(self) -> bool:
        return self.outcome == "COMMITTED"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY = set()


def _create_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS publication_state (
            semantic_key TEXT NOT NULL,
            stage TEXT NOT NULL,
            role TEXT NOT NULL,
            destination TEXT NOT NULL,
            signal_id TEXT NOT NULL,
            state TEXT NOT NULL,
            owner_token TEXT NOT NULL DEFAULT '',
            photo_message_id INTEGER NOT NULL DEFAULT 0,
            text_message_id INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            committed_at TEXT,
            PRIMARY KEY (semantic_key, stage, role, destination),
            UNIQUE (signal_id, stage, role, destination)
        )
        """
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_publication_state_status
           ON publication_state(state, updated_at)"""
    )


def _ensure_table() -> None:
    """Initialize once per database, never run DDL inside delivery mutations.

    The former hot path executed two ``CREATE ... IF NOT EXISTS`` statements in
    every claim/receipt transaction.  Concurrent publisher threads then held a
    row lock while asking PostgreSQL for a relation lock in opposite order,
    producing real deadlocks and stranded lifecycle packages.  Probe the table
    under one process lock; production's existing table needs only SELECT, while
    a fresh SQLite/test database performs DDL in its own committed transaction.
    """
    namespace = _active_cache_namespace()
    if namespace in _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if namespace in _SCHEMA_READY:
            return
        missing = False
        try:
            with _connection() as conn:
                conn.execute("SELECT 1 FROM publication_state LIMIT 1").fetchone()
        except Exception as exc:
            # DDL is justified only by a proven missing table.  A network,
            # timeout or deadlock error must propagate; treating every probe
            # failure as "missing" would reintroduce relation locks exactly
            # when PostgreSQL is already under contention.
            code = str(getattr(exc, "pgcode", "") or "")
            text = str(exc).lower()
            missing = code == "42P01" or "no such table" in text
            if not missing:
                raise
        if missing:
            with _connection() as conn:
                _create_table(conn)
        _SCHEMA_READY.add(namespace)


def _canonical_stage(stage: str) -> str:
    try:
        from bot.stage_artifacts import canonical_stage
        return canonical_stage(stage)
    except Exception:
        return str(stage or "unknown").strip().lower().replace("-", "_")


def _identity(subject: Any) -> tuple[str, str]:
    if isinstance(subject, str):
        sid = str(subject)
        digest = hashlib.sha256(("signal:" + sid).encode("utf-8")).hexdigest()
        return "signal:" + digest, sid
    sid = str(subject.get("signal_id") if isinstance(subject, dict)
              else getattr(subject, "signal_id", "") or "")
    from analysis.semantic_identity import reservation_key
    return reservation_key(subject), sid


def _row_value(row, key: str, index: int):
    if row is None:
        return None
    return row[key] if isinstance(row, dict) else row[index]


def _select_owner(conn, key: str, stage: str, role: str,
                  destination: str, signal_id: str):
    return conn.execute(
        """SELECT semantic_key,stage,role,destination,signal_id,state,owner_token,
                  photo_message_id,text_message_id,updated_at
           FROM publication_state
           WHERE (semantic_key=? AND stage=? AND role=? AND destination=?)
              OR (signal_id=? AND stage=? AND role=? AND destination=?)
           ORDER BY CASE WHEN semantic_key=? THEN 0 ELSE 1 END
           LIMIT 1""",
        (key, stage, role, destination, signal_id, stage, role, destination, key),
    ).fetchone()


def _claim_from_row(row, outcome: str, requested_sid: str, token: str = "") -> PublicationClaim:
    return PublicationClaim(
        outcome=outcome,
        semantic_key=str(_row_value(row, "semantic_key", 0) or ""),
        stage=str(_row_value(row, "stage", 1) or ""),
        role=str(_row_value(row, "role", 2) or ""),
        destination=str(_row_value(row, "destination", 3) or ""),
        signal_id=requested_sid,
        owner_signal_id=str(_row_value(row, "signal_id", 4) or ""),
        token=token,
        state=str(_row_value(row, "state", 5) or ""),
        photo_message_id=int(_row_value(row, "photo_message_id", 7) or 0),
        text_message_id=int(_row_value(row, "text_message_id", 8) or 0),
    )


def claim_publication(subject: Any, stage: str, role: str, destination: str,
                      *, lease_seconds: int = 300) -> PublicationClaim:
    key, sid = _identity(subject)
    stage_name = _canonical_stage(stage)
    role_name = str(role or "channel").strip().lower()
    chat = str(destination or "")
    if not key or not sid or not chat:
        return PublicationClaim(
            "INVALID", key, stage_name, role_name, chat, sid, "", state="INVALID")
    token = uuid.uuid4().hex
    now = _now()
    insert_sql = (
        """INSERT INTO publication_state
           (semantic_key,stage,role,destination,signal_id,state,owner_token,
            photo_message_id,text_message_id,attempts,last_error,created_at,updated_at)
           VALUES (?,?,?,?,?,'RESERVED',?,0,0,1,'',?,?)
           ON CONFLICT DO NOTHING"""
        if _use_pg() else
        """INSERT OR IGNORE INTO publication_state
           (semantic_key,stage,role,destination,signal_id,state,owner_token,
            photo_message_id,text_message_id,attempts,last_error,created_at,updated_at)
           VALUES (?,?,?,?,?,'RESERVED',?,0,0,1,'',?,?)"""
    )
    _ensure_table()
    with _connection() as conn:
        cursor = conn.execute(
            insert_sql, (key, stage_name, role_name, chat, sid, token, now, now))
        if int(getattr(cursor, "rowcount", 0) or 0) == 1:
            row = _select_owner(conn, key, stage_name, role_name, chat, sid)
            return _claim_from_row(row, "ACQUIRED", sid, token)

        row = _select_owner(conn, key, stage_name, role_name, chat, sid)
        if row is None:
            return PublicationClaim(
                "CONFLICT", key, stage_name, role_name, chat, sid, "", state="CONFLICT")
        state = str(_row_value(row, "state", 5) or "").upper()
        if state == "COMMITTED":
            return _claim_from_row(row, "COMMITTED", sid)
        if state == "SENDING":
            # A rolling deploy can terminate the old worker in the tiny window
            # after both Telegram ids were persisted but before its COMMITTED
            # CAS.  Those two ids are complete proof of the external package;
            # adopt that exact receipt instead of leaving a successfully sent
            # confirmation blocked forever.  The id predicates make this safe
            # against a concurrent partial-write transition.
            photo = int(_row_value(row, "photo_message_id", 7) or 0)
            text = int(_row_value(row, "text_message_id", 8) or 0)
            if photo > 0 and text > 0:
                adopted_at = _now()
                adopted = conn.execute(
                    """UPDATE publication_state
                       SET state='COMMITTED',owner_token='',updated_at=?,
                           committed_at=?,last_error=''
                       WHERE semantic_key=? AND stage=? AND role=? AND destination=?
                         AND state='SENDING' AND photo_message_id=?
                         AND text_message_id=?""",
                    (adopted_at, adopted_at,
                     str(_row_value(row, "semantic_key", 0)), stage_name,
                     role_name, chat, photo, text),
                )
                if int(getattr(adopted, "rowcount", 0) or 0) == 1:
                    fresh = _select_owner(conn, key, stage_name, role_name, chat, sid)
                    return _claim_from_row(fresh, "COMMITTED", sid)
                latest = _select_owner(conn, key, stage_name, role_name, chat, sid)
                latest_state = str(_row_value(latest, "state", 5) or "").upper() \
                    if latest else ""
                if latest_state == "COMMITTED":
                    return _claim_from_row(latest, "COMMITTED", sid)
            return _claim_from_row(row, "UNCERTAIN", sid)
        if state == "UNCERTAIN":
            return _claim_from_row(row, "UNCERTAIN", sid)
        if state == "QUARANTINED":
            return _claim_from_row(row, "QUARANTINED", sid)

        reclaim = state == "RETRYABLE"
        if state == "RESERVED":
            try:
                updated = datetime.fromisoformat(
                    str(_row_value(row, "updated_at", 9) or "").replace("Z", "+00:00"))
                if updated.tzinfo is None:
                    updated = updated.replace(tzinfo=timezone.utc)
                reclaim = updated <= datetime.now(timezone.utc) - timedelta(
                    seconds=max(30, int(lease_seconds)))
            except Exception:
                reclaim = False
        if not reclaim:
            return _claim_from_row(row, "BUSY", sid)

        old_token = str(_row_value(row, "owner_token", 6) or "")
        changed = conn.execute(
            """UPDATE publication_state
               SET state='RESERVED',owner_token=?,signal_id=?,attempts=attempts+1,
                   last_error='',photo_message_id=0,text_message_id=0,updated_at=?
               WHERE semantic_key=? AND stage=? AND role=? AND destination=?
                 AND state=? AND owner_token=?""",
            (token, sid, now, str(_row_value(row, "semantic_key", 0)), stage_name,
             role_name, chat, state, old_token),
        )
        if int(getattr(changed, "rowcount", 0) or 0) == 1:
            fresh = _select_owner(conn, key, stage_name, role_name, chat, sid)
            return _claim_from_row(fresh, "ACQUIRED", sid, token)
        latest = _select_owner(conn, key, stage_name, role_name, chat, sid)
        latest_state = str(_row_value(latest, "state", 5) or "").upper() if latest else ""
        return _claim_from_row(
            latest, "COMMITTED" if latest_state == "COMMITTED" else "BUSY", sid)


def mark_sending(claim: PublicationClaim) -> bool:
    if not claim.acquired:
        return False
    _ensure_table()
    with _connection() as conn:
        cursor = conn.execute(
            """UPDATE publication_state SET state='SENDING',updated_at=?
               WHERE semantic_key=? AND stage=? AND role=? AND destination=?
                 AND state='RESERVED' AND owner_token=?""",
            (_now(), claim.semantic_key, claim.stage, claim.role,
             claim.destination, claim.token),
        )
        return int(getattr(cursor, "rowcount", 0) or 0) == 1


def record_partial(claim: PublicationClaim, *, photo_message_id: int = 0,
                   text_message_id: int = 0) -> bool:
    if not claim.token:
        return False
    fields = []
    values = []
    if photo_message_id:
        fields.append("photo_message_id=?")
        values.append(int(photo_message_id))
    if text_message_id:
        fields.append("text_message_id=?")
        values.append(int(text_message_id))
    if not fields:
        return False
    values.extend([_now(), claim.semantic_key, claim.stage, claim.role,
                   claim.destination, claim.token])
    _ensure_table()
    with _connection() as conn:
        cursor = conn.execute(
            "UPDATE publication_state SET " + ",".join(fields)
            + ",updated_at=? WHERE semantic_key=? AND stage=? AND role=? "
              "AND destination=? AND state='SENDING' AND owner_token=?",
            tuple(values),
        )
        return int(getattr(cursor, "rowcount", 0) or 0) == 1


def commit_publication(claim: PublicationClaim, *, photo_message_id: int,
                       text_message_id: int) -> bool:
    photo, text = int(photo_message_id or 0), int(text_message_id or 0)
    if not claim.token or not photo or not text:
        return False
    now = _now()
    _ensure_table()
    with _connection() as conn:
        cursor = conn.execute(
            """UPDATE publication_state
               SET state='COMMITTED',photo_message_id=?,text_message_id=?,
                   updated_at=?,committed_at=?,last_error=''
               WHERE semantic_key=? AND stage=? AND role=? AND destination=?
                 AND state='SENDING' AND owner_token=?""",
            (photo, text, now, now, claim.semantic_key, claim.stage, claim.role,
             claim.destination, claim.token),
        )
        return int(getattr(cursor, "rowcount", 0) or 0) == 1


def _mark_failure(claim: PublicationClaim, state: str, error: str,
                  *, photo_message_id: int = 0, text_message_id: int = 0) -> bool:
    if not claim.token:
        return False
    _ensure_table()
    with _connection() as conn:
        cursor = conn.execute(
            """UPDATE publication_state
               SET state=?,last_error=?,photo_message_id=?,text_message_id=?,updated_at=?
               WHERE semantic_key=? AND stage=? AND role=? AND destination=?
                 AND state IN ('RESERVED','SENDING') AND owner_token=?""",
            (state, str(error or "")[:1000], int(photo_message_id or 0),
             int(text_message_id or 0), _now(), claim.semantic_key, claim.stage,
             claim.role, claim.destination, claim.token),
        )
        return int(getattr(cursor, "rowcount", 0) or 0) == 1


def mark_retryable(claim: PublicationClaim, error: str = "") -> bool:
    return _mark_failure(claim, "RETRYABLE", error)


def mark_uncertain(claim: PublicationClaim, error: str = "", *,
                   photo_message_id: int = 0, text_message_id: int = 0) -> bool:
    return _mark_failure(
        claim, "UNCERTAIN", error,
        photo_message_id=photo_message_id, text_message_id=text_message_id)


def reconcile_orphaned_publications() -> dict:
    """Resolve rows left by the previous process, without any Telegram replay.

    This function is intentionally boot-only and must run before publication
    workers start.  The only safe adoption is a ``SENDING`` row whose two
    Telegram identities were already durably recorded.  Partial/zero receipts
    and every ``UNCERTAIN`` row are moved to an explicit terminal quarantine;
    they can be inspected manually but can never be lease-reclaimed or blindly
    replayed.  Every transition uses compare-and-swap predicates in one DB
    transaction, so a changed row is never adopted from stale evidence.
    """
    report = {
        "examined": 0, "adopted": 0, "quarantined": 0,
        "partial": 0, "zero": 0, "uncertain": 0, "raced": 0,
    }
    now = _now()
    _ensure_table()
    with _connection() as conn:
        rows = conn.execute(
            """SELECT semantic_key,stage,role,destination,signal_id,state,
                      photo_message_id,text_message_id,last_error,updated_at
               FROM publication_state
               WHERE state IN ('SENDING','UNCERTAIN')
               ORDER BY created_at,semantic_key,stage,role,destination"""
        ).fetchall()
        report["examined"] = len(rows)
        for row in rows:
            key = str(_row_value(row, "semantic_key", 0) or "")
            stage = str(_row_value(row, "stage", 1) or "")
            role = str(_row_value(row, "role", 2) or "")
            destination = str(_row_value(row, "destination", 3) or "")
            state = str(_row_value(row, "state", 5) or "").upper()
            photo = int(_row_value(row, "photo_message_id", 6) or 0)
            text = int(_row_value(row, "text_message_id", 7) or 0)
            previous_error = str(_row_value(row, "last_error", 8) or "")

            if state == "SENDING" and photo > 0 and text > 0:
                cursor = conn.execute(
                    """UPDATE publication_state
                       SET state='COMMITTED',owner_token='',updated_at=?,
                           committed_at=?,last_error=''
                       WHERE semantic_key=? AND stage=? AND role=? AND destination=?
                         AND state='SENDING' AND photo_message_id=?
                         AND text_message_id=?""",
                    (now, now, key, stage, role, destination, photo, text),
                )
                if int(getattr(cursor, "rowcount", 0) or 0) == 1:
                    report["adopted"] += 1
                else:
                    report["raced"] += 1
                continue

            if state == "UNCERTAIN":
                reason = "boot reconciliation: uncertain external outcome"
                report["uncertain"] += 1
            elif photo > 0 or text > 0:
                reason = "boot reconciliation: partial Telegram receipt"
                report["partial"] += 1
            else:
                reason = "boot reconciliation: no Telegram receipts"
                report["zero"] += 1
            if previous_error:
                reason = (previous_error[:700] + " | " + reason)[:1000]
            cursor = conn.execute(
                """UPDATE publication_state
                   SET state='QUARANTINED',owner_token='',last_error=?,updated_at=?
                   WHERE semantic_key=? AND stage=? AND role=? AND destination=?
                     AND state=? AND photo_message_id=? AND text_message_id=?""",
                (reason, now, key, stage, role, destination, state, photo, text),
            )
            if int(getattr(cursor, "rowcount", 0) or 0) == 1:
                report["quarantined"] += 1
            else:
                report["raced"] += 1
    return report


def clear_for_tests() -> None:
    _ensure_table()
    with _connection() as conn:
        conn.execute("DELETE FROM publication_state")
