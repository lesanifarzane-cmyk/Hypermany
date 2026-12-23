"""Durable tiny key/value store for alert-state that must survive redeploys.

Production (Supabase DATABASE_URL) keeps it in Postgres; local/dev falls back
to the same SQLite file as the candidate store. Intentionally minimal: JSON
blobs keyed by name — alert cooldown stamps, funnel counters, cache markers.
Every accessor is fail-soft: a DB hiccup degrades to "no memory" (worst case
one duplicate preview after a restart), never to a crash in the scan loop.

Supabase egress guard (2026-10-22): scanner, spot and web paths used to perform
more than two million one-key SELECTs over the measured statistics window.
The combined service is the writer for these keys, so durable values are kept
as immutable JSON strings in a process-local write-through cache and reconciled
periodically. Decoding on every return prevents callers from mutating the cache;
a bounded LRU retains only the hot working set from the large historical table.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import OrderedDict
from typing import Any

from database.candidate_store import _active_cache_namespace, _connection, _use_pg

_TABLE_READY = {"done": False}
_TABLE_READY_LOCK = threading.Lock()
_KV_CACHE_LOCK = threading.RLock()
_KV_CACHE_NAMESPACE = None
_KV_CACHE = OrderedDict()  # key -> (raw JSON or None, loaded monotonic time)


def _cache_seconds() -> float:
    try:
        return max(10.0, float(os.getenv("BOT_KV_CACHE_SECONDS", "900") or 900))
    except (TypeError, ValueError):
        return 900.0


def _cache_max_entries() -> int:
    try:
        return max(64, int(os.getenv("BOT_KV_CACHE_MAX_ENTRIES", "4096") or 4096))
    except (TypeError, ValueError):
        return 4096


def _cache_namespace_locked():
    """Reset automatically when tests switch SQLite files/backends."""
    global _KV_CACHE_NAMESPACE, _KV_CACHE
    namespace = _active_cache_namespace()
    if namespace != _KV_CACHE_NAMESPACE:
        _KV_CACHE_NAMESPACE = namespace
        _KV_CACHE = OrderedDict()
        _TABLE_READY["done"] = False
    return namespace


def _cache_put_locked(key: str, blob: Any, loaded_at: float) -> None:
    """Update one immutable value and bound memory for long-lived workers."""
    _KV_CACHE[key] = (blob, loaded_at)
    _KV_CACHE.move_to_end(key)
    while len(_KV_CACHE) > _cache_max_entries():
        _KV_CACHE.popitem(last=False)


def _reset_cache() -> None:
    """Force storage/schema reconciliation on the next access."""
    global _KV_CACHE_NAMESPACE, _KV_CACHE
    with _KV_CACHE_LOCK:
        _KV_CACHE_NAMESPACE = None
        _KV_CACHE = OrderedDict()
        _TABLE_READY["done"] = False


def _decode(blob: Any, default: Any) -> Any:
    if blob is None:
        return default
    try:
        return json.loads(blob)
    except Exception:
        return default


def _ensure_table(conn) -> None:
    if _TABLE_READY["done"]:
        return
    with _TABLE_READY_LOCK:
        if _TABLE_READY["done"]:
            return
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        _TABLE_READY["done"] = True


def get_json(key: str, default: Any = None) -> Any:
    key = str(key)
    now = time.monotonic()
    stale = None
    with _KV_CACHE_LOCK:
        _cache_namespace_locked()
        cached = _KV_CACHE.get(key)
        if cached is not None:
            _KV_CACHE.move_to_end(key)
            stale = cached[0]
            if now - cached[1] < _cache_seconds():
                return _decode(stale, default)
    try:
        with _connection() as conn:
            _ensure_table(conn)
            row = conn.execute("SELECT value FROM bot_kv WHERE key=?", (key,)).fetchone()
        blob = str(row["value"]) if row else None
        with _KV_CACHE_LOCK:
            _cache_namespace_locked()
            _cache_put_locked(key, blob, now)
        return _decode(blob, default)
    except Exception as exc:
        print(f"bot_kv get {key} degraded: {exc}")
        # A stale durable value is safer than forgetting alert state and sending
        # duplicates merely because one reconciliation query failed.
        return _decode(stale, default)


def get_json_fresh(key: str, default: Any = None) -> Any:
    """Read one key from storage, bypassing the long-lived process cache.

    Publication terminal markers use this at the final pre-send boundary.  A
    rolling worker must not trust a value cached before another worker committed
    a confirmation marker.
    """
    key = str(key)
    try:
        with _connection() as conn:
            _ensure_table(conn)
            row = conn.execute("SELECT value FROM bot_kv WHERE key=?", (key,)).fetchone()
        blob = str(row["value"]) if row else None
        with _KV_CACHE_LOCK:
            _cache_namespace_locked()
            _cache_put_locked(key, blob, time.monotonic())
        return _decode(blob, default)
    except Exception as exc:
        print(f"bot_kv fresh get {key} degraded: {exc}")
        # Terminal checks fail safe at their caller; do not substitute a stale
        # cache value and pretend it was a fresh cross-worker observation.
        return default


def put_json_if_absent(key: str, value: Any) -> bool:
    """Atomically create an immutable marker; never overwrite its first value.

    ``bot_kv`` JSON blobs are normally read/modify/write documents.  That is not
    safe for a terminal publication fact during a rolling deploy.  The primary
    key plus ``ON CONFLICT DO NOTHING`` makes the marker a one-statement claim on
    both PostgreSQL and SQLite.  An existing row is success (idempotence), while
    its original evidence remains untouched.
    """
    from analysis.models import iso_now

    key = str(key)
    try:
        blob = json.dumps(value, ensure_ascii=False, default=str)
        with _connection() as conn:
            _ensure_table(conn)
            conn.execute(
                """INSERT INTO bot_kv (key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT (key) DO NOTHING""",
                (key, blob, iso_now()),
            )
            row = conn.execute("SELECT value FROM bot_kv WHERE key=?", (key,)).fetchone()
        stored = str(row["value"]) if row else None
        if stored is None:
            return False
        with _KV_CACHE_LOCK:
            _cache_namespace_locked()
            _cache_put_locked(key, stored, time.monotonic())
        return True
    except Exception as exc:
        print(f"bot_kv put-if-absent {key} degraded: {exc}")
        return False


def delete_keys(keys) -> int:
    """Delete exact KV keys in one transaction and invalidate their cache.

    Retention paths use this instead of writing ``{}`` tombstones, which used
    to leave tens of thousands of dead rows and large indexes behind.
    """
    clean = list(dict.fromkeys(str(key) for key in (keys or []) if str(key)))
    if not clean:
        return 0
    removed = 0
    try:
        # Keep batches modest for SQLite's variable limit and PostgreSQL's
        # statement size.  ``_PgConn`` translates the question-mark slots.
        for start in range(0, len(clean), 200):
            batch = clean[start:start + 200]
            slots = ",".join(["?"] * len(batch))
            with _connection() as conn:
                _ensure_table(conn)
                cursor = conn.execute(
                    f"DELETE FROM bot_kv WHERE key IN ({slots})", tuple(batch))
                removed += max(0, int(cursor.rowcount or 0))
        with _KV_CACHE_LOCK:
            _cache_namespace_locked()
            for key in clean:
                _KV_CACHE.pop(key, None)
        return removed
    except Exception as exc:
        print(f"bot_kv delete degraded: {exc}")
        return removed


def mutate_json(key: str, updater, default: Any = None) -> Any:
    """Atomically read/modify/write one JSON document across all workers.

    ``get_json`` + ``set_json`` is intentionally cheap for independent stamps,
    but it is not a transaction: two Railway workers can read the same Spot
    chain head and both reserve the next lifecycle stage.  This helper locks
    the exact row (``FOR UPDATE`` on PostgreSQL; ``BEGIN IMMEDIATE`` on SQLite),
    calls ``updater`` once with the decoded value, and commits its return value
    in the same transaction.  The returned object is the value that was stored.

    Exceptions fail closed and return ``default``.  Callers that reserve an
    external side effect must therefore verify their unique token in the
    returned document before contacting Telegram.
    """
    from analysis.models import iso_now

    key = str(key)
    fallback = default
    try:
        initial_blob = json.dumps(default, ensure_ascii=False, default=str)
        with _KV_CACHE_LOCK:
            _cache_namespace_locked()
        with _connection() as conn:
            _ensure_table(conn)
            if not _use_pg():
                # Acquire SQLite's writer lock before the missing-row insert;
                # otherwise two test/runtime threads could both read the old
                # value and the later UPDATE would silently clobber the first.
                conn.execute("BEGIN IMMEDIATE")
            insert_sql = (
                """INSERT INTO bot_kv (key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT (key) DO NOTHING"""
                if _use_pg() else
                """INSERT OR IGNORE INTO bot_kv (key, value, updated_at)
                   VALUES (?, ?, ?)"""
            )
            conn.execute(insert_sql, (key, initial_blob, iso_now()))
            select_sql = ("SELECT value FROM bot_kv WHERE key=? FOR UPDATE"
                          if _use_pg() else
                          "SELECT value FROM bot_kv WHERE key=?")
            row = conn.execute(select_sql, (key,)).fetchone()
            raw = str(row["value"]) if row else initial_blob
            current = _decode(raw, default)
            updated = updater(current)
            blob = json.dumps(updated, ensure_ascii=False, default=str)
            conn.execute(
                "UPDATE bot_kv SET value=?, updated_at=? WHERE key=?",
                (blob, iso_now(), key),
            )
        with _KV_CACHE_LOCK:
            _cache_namespace_locked()
            _cache_put_locked(key, blob, time.monotonic())
        # Decode a copy: callers cannot mutate the process cache by reference.
        return _decode(blob, default)
    except Exception as exc:
        print(f"bot_kv mutate {key} degraded: {exc}")
        return fallback


def set_json(key: str, value: Any) -> bool:
    from analysis.models import iso_now
    key = str(key)
    try:
        blob = json.dumps(value, ensure_ascii=False, default=str)
        with _KV_CACHE_LOCK:
            _cache_namespace_locked()
            cached = _KV_CACHE.get(key)
            if (cached is not None and cached[0] == blob
                    and time.monotonic() - cached[1] < _cache_seconds()):
                _KV_CACHE.move_to_end(key)
                return True  # unchanged fresh local state needs no Supabase write
        upsert = (
            """INSERT INTO bot_kv (key, value, updated_at) VALUES (?, ?, ?)
               ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at"""
            if _use_pg() else
            """INSERT INTO bot_kv (key, value, updated_at) VALUES (?, ?, ?)
               ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at"""
        )
        with _connection() as conn:
            _ensure_table(conn)
            conn.execute(upsert, (key, blob, iso_now()))
        with _KV_CACHE_LOCK:
            _cache_namespace_locked()
            _cache_put_locked(key, blob, time.monotonic())
        return True
    except Exception as exc:
        print(f"bot_kv set {key} degraded: {exc}")
        return False
