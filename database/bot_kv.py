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
import sqlite3
import threading
import time
from contextlib import contextmanager
from collections import OrderedDict
from typing import Any

from database.candidate_store import _db_path, _PgConn

def _use_pg() -> bool:
    """Keep durable alert KV on Postgres even when candidate rows use SQLite."""
    if os.getenv("BOT_KV_DB_BACKEND", "").strip().lower() == "sqlite":
        return False
    try:
        from database import db as _legacy
        return bool(getattr(_legacy, "USE_POSTGRES", False))
    except Exception:
        return False


def _cache_namespace():
    if _use_pg():
        try:
            from database.db import DATABASE_URL
            return ("postgres", DATABASE_URL)
        except Exception:
            return ("postgres", "")
    return ("sqlite", os.path.abspath(_db_path()))


@contextmanager
def _connection():
    if _use_pg():
        from database.db import _borrow_pg_connection, _return_pg_connection
        raw = _borrow_pg_connection()
        adapter = None
        broken = False
        try:
            adapter = _PgConn(raw)
            yield adapter
            raw.commit()
        except Exception:
            try:
                raw.rollback()
            except Exception:
                broken = True
            raise
        finally:
            if adapter is not None:
                try:
                    adapter._cur.close()
                except Exception:
                    broken = True
            _return_pg_connection(raw, broken=broken)
        return
    conn = sqlite3.connect(_db_path(), timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_TABLE_READY = {"done": False}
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
    namespace = _cache_namespace()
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
    """Force storage reconciliation on the next read (tests/maintenance)."""
    global _KV_CACHE_NAMESPACE, _KV_CACHE
    with _KV_CACHE_LOCK:
        _KV_CACHE_NAMESPACE = None
        _KV_CACHE = OrderedDict()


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
