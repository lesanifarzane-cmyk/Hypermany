"""Transient candidate state.

In production this operational state lives in Supabase so an actively monitored
setup survives a Railway redeploy; local development uses SQLite.  It is not
canonical signal history: only genuinely active candidates are retained, while
resolved candidates are removed by the bounded retention policy.

Viva's locking model (v7.6): a pending scenario must NEVER block the whole
symbol. Locks are per (symbol, trigger timeframe) — a pending 1h swing still
allows scalp alerts on the same symbol's 5m/15m triggers.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from analysis.models import SignalCandidate, iso_now
from analysis.setup_identity import (canonicalize_candidate_identity,
                                     identity_contract)

# Supabase egress guard (2026-10-22): an active payload is ~30 KB and the
# 10-second confirmation loop used to download every active payload afresh on
# every pass (plus several more times during discovery).  This process is the
# sole owner of candidate writes, so keep an immutable JSON write-through cache
# and reconcile it with Postgres periodically.  Confirmation still runs every
# 10 seconds; only the redundant network read disappears.
_ACTIVE_CACHE_LOCK = threading.RLock()
_ACTIVE_CACHE_NAMESPACE = None
_ACTIVE_CACHE_LOADED_AT = 0.0
_ACTIVE_CACHE_ROWS = None  # {signal_id: (created_at, payload_json)} once loaded

# QUALITY_HOLD is internally monitored and never-yet-public. Historical rows
# came from the former Tehran score window; the active dedicated use is private
# TECHCLASSIC 15m research, released only when its first valid confirmation is
# GOLDEN. It consumes no public concurrency seat and retains ordinary expiry /
# invalidation hygiene.
_ACTIVE_MONITOR_STATES = frozenset({"EDUCATIONAL", "APPROACHING", "QUALITY_HOLD"})
_PUBLIC_CHAIN_STATES = frozenset({"EDUCATIONAL", "APPROACHING"})


def _db_path() -> str:
    # resolved per call: tests and deploy env may set CANDIDATE_DB_PATH AFTER
    # this module was imported once — freezing it at import caused order-
    # dependent writes to the wrong file.
    return os.getenv("CANDIDATE_DB_PATH", "/tmp/viva_candidates.db")


def _use_pg() -> bool:
    """Durability fix (Viva 2026-09-10): the candidate lifecycle is
    operational state that MUST survive Railway redeploys — /tmp vanishes
    with the container. When Supabase DATABASE_URL is configured, the same
    schema lives in Postgres; local dev/tests keep the SQLite fallback."""
    if os.getenv("CANDIDATE_DB_BACKEND", "").strip().lower() == "sqlite":
        return False   # test/escape-hatch: force the local SQLite file
    try:
        from database import db as _legacy
        return bool(getattr(_legacy, "USE_POSTGRES", False))
    except Exception:
        return False


def _active_cache_namespace():
    """Separate test SQLite files and production Postgres in one interpreter."""
    if _use_pg():
        try:
            from database.db import DATABASE_URL
            return ("postgres", DATABASE_URL)
        except Exception:
            return ("postgres", "")
    return ("sqlite", os.path.abspath(_db_path()))


def _active_cache_seconds() -> float:
    try:
        # One scanner process owns every write and updates the cache instantly;
        # this 15-minute read is reconciliation for manual SQL only.
        return max(10.0, float(os.getenv("CANDIDATE_ACTIVE_CACHE_SECONDS", "900") or 900))
    except (TypeError, ValueError):
        return 900.0


def _reset_active_cache() -> None:
    """Force the next read to reconcile with durable storage (tests/maintenance)."""
    global _ACTIVE_CACHE_NAMESPACE, _ACTIVE_CACHE_LOADED_AT, _ACTIVE_CACHE_ROWS
    with _ACTIVE_CACHE_LOCK:
        _ACTIVE_CACHE_NAMESPACE = None
        _ACTIVE_CACHE_LOADED_AT = 0.0
        _ACTIVE_CACHE_ROWS = None


def _candidate_needs_publication(candidate: SignalCandidate) -> bool:
    """Keep every staged confirmation active until Telegram hand-off ends.

    A failed initial educational package used to mark the candidate UNPOSTED
    even after its confirmation had already been staged in ``signals``.  On
    restart that status fell outside the active query forever (the live INJ
    score-10 orphan).  Durable technical/publication evidence—not the display
    status string—owns recovery. Terminal invalidations remain excluded.
    """
    status = str(getattr(candidate, "status", "") or "").upper()
    if status in {"CANCELLED", "EXPIRED", "SUPERSEDED", "INVALIDATED",
                  "PUBLICATION_FAILED"}:
        return False
    md = dict(getattr(candidate, "metadata", {}) or {})
    # Terminal publication metadata deliberately remains recoverable here until
    # the runtime owner atomically transitions the row to PUBLICATION_FAILED.
    # That pre-market transition is retryable after a CAS race and never sends.
    if not md.get("technical_confirmation_complete"):
        return False
    staged = bool(md.get("persistence_staged") or md.get("publication_pending")
                  or status == "CONFIRMED")
    if not staged:
        return False
    if not md.get("confirmation_sent"):
        return True
    return bool(md.get("confirmation_photo_pending")
                and not md.get("confirmation_chart_sent"))


def _cache_candidate(candidate: SignalCandidate, payload: str) -> None:
    """Write through only when this namespace already has a complete snapshot."""
    global _ACTIVE_CACHE_ROWS
    namespace = _active_cache_namespace()
    with _ACTIVE_CACHE_LOCK:
        if _ACTIVE_CACHE_ROWS is None or _ACTIVE_CACHE_NAMESPACE != namespace:
            return
        active = (str(candidate.status or "").upper() in _ACTIVE_MONITOR_STATES
                  or _candidate_needs_publication(candidate))
        # Keep an expired-but-not-yet-settled row for one monitor tick.  The old
        # expiry filter hid it from monitor_candidates(), making the explicit
        # EXPIRED transition and Telegram cleanup branch unreachable.
        if active:
            _ACTIVE_CACHE_ROWS[str(candidate.signal_id)] = (
                str(candidate.created_at or ""), payload,
            )
        else:
            _ACTIVE_CACHE_ROWS.pop(str(candidate.signal_id), None)


def _pg_sql(sql: str) -> str:
    return sql.replace("?", "%s")


class _PgConn:
    """sqlite-flavoured adapter: conn.execute(sql, params) -> cursor with
    fetchone/fetchall/rowcount; keeps every call site single-path.
    NOTE: psycopg2 exposes execute() on the CURSOR, not the connection."""

    def __init__(self, raw):
        self._raw = raw
        from psycopg2.extras import RealDictCursor
        self._cur = raw.cursor(cursor_factory=RealDictCursor)
        self.total_changes = 0

    def execute(self, sql, params=()):
        self._cur.execute(_pg_sql(sql), tuple(params))
        try:
            self.total_changes += max(0, self._cur.rowcount)
        except Exception:
            pass
        return self._cur


def _pg_connect():
    import psycopg2
    from psycopg2.extras import RealDictCursor
    from database.db import DATABASE_URL
    url = DATABASE_URL
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    # round-12 incident: an idle-in-transaction session is a lock bomb — the
    # database closes it instead of letting it block every later migration.
    options = "-c idle_in_transaction_session_timeout=120000 -c application_name=viva-candidates"
    return psycopg2.connect(url, sslmode="require", options=options,
                            cursor_factory=RealDictCursor)
# Non-confirmed lifecycles are operational, not history.  The normal daily
# retention pass removes them after seven days *with their auxiliary KV state*.
# This eight-day fallback gives that coordinated pass a full-day safety margin
# instead of deleting the only Telegram/message receipts first. Confirmed
# candidates are publication hand-off state, but age alone still cannot erase
# them; a separate explicit hand-off policy must first write the closure mark.
RESOLVED_RETENTION_HOURS = int(os.getenv("CANDIDATE_RESOLVED_RETENTION_HOURS", "192"))
CONFIRMED_RETENTION_HOURS = int(os.getenv("CANDIDATE_CONFIRMED_RETENTION_HOURS", "48"))


@contextmanager
def _connection_raw():
    if _use_pg():
        # Reuse the same bounded client pool as repository/web queries.  The
        # Supabase shared pooler is server-side; without this client pool every
        # KV/candidate operation still paid a fresh TLS handshake on Railway.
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


@contextmanager
def _connection():
    """Profile pooled PostgreSQL/SQLite wall, CPU and wait time."""
    from runtime_cost_guard import cost_span
    lane = "postgres" if _use_pg() else "sqlite"
    with cost_span("db_kv", lane=lane, operation="transaction"):
        with _connection_raw() as conn:
            yield conn


def _pg_column_exists(conn, table: str, column: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 AS ok FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=? AND column_name=?",
            (table, column),
        ).fetchone()
        if row is None:
            return False
        return bool(row["ok"] if isinstance(row, dict) else row[0])
    except Exception:
        return False


def _guarded_ddl(conn, sql: str, label: str, attempts: int = 3) -> bool:
    """Run one migration step; NEVER let it kill the process.

    Round-12 incident: `ALTER TABLE … ADD COLUMN IF NOT EXISTS` still asks for an
    ACCESS EXCLUSIVE lock, queued behind any leaked idle-in-transaction session,
    and the database's statement_timeout then cancelled it — the scanner thread
    died on every boot and the bot went silent. Now: a short lock_timeout (fail
    in seconds, not in two minutes), retries with backoff, and a loud log line
    that is not fatal.
    """
    import time as _time
    for attempt in range(1, attempts + 1):
        try:
            try:
                conn.execute("SET LOCAL lock_timeout = '10000'")
            except Exception:
                pass
            conn.execute(sql)
            return True
        except Exception as exc:
            if attempt >= attempts:
                print(f"⚠️ Migration step failed (non-fatal): {label}: {exc}")
                return False
            _time.sleep(2 * attempt)
    return False


def _ensure_semantic_reservation_table(conn) -> None:
    """One durable owner for one market scenario across all workers."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS candidate_semantic_reservations (
            semantic_key TEXT PRIMARY KEY,
            signal_id TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_candidate_semantic_signal
           ON candidate_semantic_reservations(signal_id)"""
    )


def init_candidate_store() -> None:
    with _connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_candidates (
                signal_id TEXT PRIMARY KEY,
                dedupe_key TEXT NOT NULL,
                symbol TEXT NOT NULL,
                style TEXT NOT NULL,
                setup_code TEXT NOT NULL,
                direction TEXT NOT NULL,
                score INTEGER NOT NULL,
                status TEXT NOT NULL,
                approaching_sent INTEGER DEFAULT 0,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                telegram_purged_at TEXT NOT NULL DEFAULT '',
                lifecycle_version INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        _ensure_semantic_reservation_table(conn)
        # Migration (SQLite only): per-timeframe locking needs trigger TF as a column.
        if not _use_pg():
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(signal_candidates)")}
            if "trigger_tf" not in columns:
                conn.execute("ALTER TABLE signal_candidates ADD COLUMN trigger_tf TEXT NOT NULL DEFAULT ''")
            if "telegram_purged_at" not in columns:
                conn.execute("ALTER TABLE signal_candidates ADD COLUMN "
                             "telegram_purged_at TEXT NOT NULL DEFAULT ''")
            if "lifecycle_version" not in columns:
                conn.execute("ALTER TABLE signal_candidates ADD COLUMN "
                             "lifecycle_version INTEGER NOT NULL DEFAULT 0")
        else:
            # check-first: in steady state the column exists and we never even
            # ask for the ACCESS EXCLUSIVE lock that used to block the boot.
            if not _pg_column_exists(conn, "signal_candidates", "trigger_tf"):
                _guarded_ddl(conn, "ALTER TABLE signal_candidates ADD COLUMN "
                                   "trigger_tf TEXT NOT NULL DEFAULT ''",
                             "signal_candidates.trigger_tf")
            if not _pg_column_exists(conn, "signal_candidates", "telegram_purged_at"):
                _guarded_ddl(conn, "ALTER TABLE signal_candidates ADD COLUMN "
                                   "telegram_purged_at TEXT NOT NULL DEFAULT ''",
                             "signal_candidates.telegram_purged_at")
            if not _pg_column_exists(conn, "signal_candidates", "lifecycle_version"):
                _guarded_ddl(conn, "ALTER TABLE signal_candidates ADD COLUMN "
                                   "lifecycle_version INTEGER NOT NULL DEFAULT 0",
                             "signal_candidates.lifecycle_version")
        _guarded_ddl(conn, "CREATE INDEX IF NOT EXISTS idx_candidates_active "
                           "ON signal_candidates(status, expires_at)",
                     "idx_candidates_active")
        _guarded_ddl(conn, "CREATE INDEX IF NOT EXISTS idx_candidates_dedupe "
                           "ON signal_candidates(dedupe_key, status)",
                     "idx_candidates_dedupe")
        _guarded_ddl(conn, "CREATE INDEX IF NOT EXISTS idx_candidates_tg_cleanup "
                           "ON signal_candidates(telegram_purged_at, status, created_at, updated_at)",
                     "idx_candidates_tg_cleanup")
    _reset_active_cache()


def _trigger_tf(candidate: SignalCandidate) -> str:
    return str(getattr(candidate, "trigger_timeframe", "") or "").lower()


def _dedupe_key(candidate: SignalCandidate) -> str:
    # Viva 2026-09-13 (license doctrine, verbatim law): capacity is counted
    # per (symbol, trigger timeframe, SETUP). A pending TLBREAK chain may
    # NEVER lock PINVAL/ALBROX/TECHCLASSIC on the same symbol+trigger, and a
    # live 15m license never locks the same setup's 1h/4h/1d licenses.
    return f"{candidate.symbol.upper()}:{_trigger_tf(candidate)}:{str(candidate.setup_code or '').upper()}"


def _zone_kind(candidate: SignalCandidate) -> str:
    md = candidate.metadata or {}
    return str(md.get("pin_zone_kind") or md.get("zone_kind") or md.get("viva_pattern") or "").upper()


def _live_candidates_for_symbol_tf(candidate: SignalCandidate) -> List[SignalCandidate]:
    now = iso_now()
    with _connection() as conn:
        rows = conn.execute(
            """
            SELECT payload FROM signal_candidates
            WHERE symbol=? AND trigger_tf=?
              AND status IN ('EDUCATIONAL', 'APPROACHING', 'QUALITY_HOLD')
              AND expires_at>?
            ORDER BY created_at DESC
            """,
            (candidate.symbol.upper(), _trigger_tf(candidate), now),
        ).fetchall()
    return [SignalCandidate.from_json(row["payload"]) for row in rows]


def find_similar(candidate: SignalCandidate) -> Optional[SignalCandidate]:
    """Find only an update of the same scenario — never another BTC setup."""
    for previous in _live_candidates_for_symbol_tf(candidate):
        if same_alert_lineage(previous, candidate):
            return previous
    return None


def supersede_alert_lineage(candidate: SignalCandidate) -> List[SignalCandidate]:
    """Supersede only older posts from this exact alert lineage.

    This is intentionally not a symbol-wide cleanup. Independent alerts on the
    same symbol/trigger remain visible and keep their own Telegram lifecycle.
    """
    previous = [
        item for item in _live_candidates_for_symbol_tf(candidate)
        if item.signal_id != candidate.signal_id and same_alert_lineage(item, candidate)
    ]
    for item in previous:
        item.status = "SUPERSEDED"
        item.metadata["superseded_by"] = candidate.signal_id
        update_candidate(item)
    return previous


def supersede_symbol_alerts(symbol: str, replacement_id: str) -> List[SignalCandidate]:
    """Deprecated safety shim: symbol-only deletion is forbidden.

    Kept only so an accidental old caller cannot erase unrelated alerts.
    """
    print(f"Refused unsafe symbol-wide alert supersede for {symbol} -> {replacement_id}")
    return []


def is_material_update(previous: SignalCandidate, candidate: SignalCandidate) -> bool:
    """Avoid reposting identical scans; replace only when the live scenario
    meaningfully changed (direction/setup/zone/structure)."""
    if previous.setup_code != candidate.setup_code or previous.direction != candidate.direction:
        return True
    # R31.7: a keyed lineage (same broken edge, same pivots) is the SAME
    # scenario while its sloped line merely drifts with time — only a move of
    # a full ATR (the break zone genuinely relocated) replaces the alert.
    # Replacing it on every 0.2-ATR drift restarted the confirmation clock:
    # TECHCLASSIC/TLBREAK alerts died «superseded» before any confirm close.
    _ok = str((previous.metadata or {}).get("alert_lineage_key") or "")
    if _ok and _ok == str((candidate.metadata or {}).get("alert_lineage_key") or ""):
        _atr = max(float(previous.metadata.get("atr", 0) or 0),
                   float(candidate.metadata.get("atr", 0) or 0))
        if _atr > 0:
            return abs(float(previous.zone_mid) - float(candidate.zone_mid)) > 1.0 * _atr
    old_atr = float(previous.metadata.get("atr", 0) or 0)
    threshold = max(old_atr * 0.20, abs(previous.zone_mid) * 0.0005, 1e-12)
    if abs(previous.zone_mid - candidate.zone_mid) > threshold:
        return True
    old_level = float(previous.metadata.get("structure_level", 0) or 0)
    new_level = float(candidate.metadata.get("structure_level", 0) or 0)
    return bool(old_level and new_level and abs(old_level - new_level) > threshold)


def supersede_similar(candidate: SignalCandidate) -> Optional[SignalCandidate]:
    """Keep only the freshest live alert for one symbol/trigger timeframe.
    Confirmed trades are never superseded; only alert-channel clutter is."""
    previous = find_similar(candidate)
    if not previous:
        return None
    previous.status = "SUPERSEDED"
    previous.metadata["superseded_by"] = candidate.signal_id
    update_candidate(previous)
    return previous


def absorb_update_into_chain(holder: SignalCandidate, fresh: SignalCandidate) -> str:
    """Viva 2026-09-11 (نقش نوبتی): while a symbol+setup license is still open,
    a newer detection refreshes THE SAME chain instead of opening a second one.

    The holder keeps its identity (signal id, public code, Telegram message
    slots); everything market-side is re-anchored to the fresh scan. A zone
    move bigger than 0.30 ATR re-arms Approaching and returns a Persian note
    for the update slot («بگو الان در ناحیه جدید، فلان شود تأیید می‌شود»).
    """
    # ── Viva 09-21/22: «استاپی که در زمان Confirmed ذخیره شد نباید با absorb
    # جابه‌جا شود». A confirmed trade keeps its frozen entry/stop/ladder; only
    # the market-side CONTEXT (zones, evidence, notes) may refresh.
    from analysis.quality_engine import apply_confirmed_snapshot as _apply_snap
    _plan_frozen = isinstance((holder.metadata or {}).get("confirmed_snapshot"), dict)
    _ready_frozen = bool((holder.metadata or {}).get("stage_b_sent")) or _plan_frozen
    atr = max(float((fresh.metadata or {}).get("atr", 0) or 0), 1e-9)
    old_mid = float(getattr(holder, "zone_mid", 0) or 0)
    new_mid = float(getattr(fresh, "zone_mid", 0) or 0)
    moved_atr = abs(new_mid - old_mid) / atr if old_mid else 0.0
    note = ""
    # A public alert already has a chart identity, even before CONFIRMED. A
    # later scan for the same symbol must not stretch its tool or overwrite its
    # entry/SL/TP with another candidate's geometry. A different signal_id has
    # its own holder and therefore gets its own snapshot naturally.
    _published = bool(getattr(holder, "approaching_sent", False)) or _plan_frozen or any(
        k in (holder.metadata or {}) for k in (
            "education_message_id", "education_chart_message_id",
            "approaching_message_id", "pro_separator_message_id"))
    if moved_atr > 0.30:
        note = (f"ناحیه با اسکنِ تازه جابه‌جا شد: میانهٔ قبلی {old_mid:g} → جدید {new_mid:g} "
                f"(≈{moved_atr:.2f} ATR)؛ شرط تأیید از این پس روی ناحیهٔ جدید بررسی می‌شود.")
        if holder.approaching_sent and not _ready_frozen:
            holder.approaching_sent = False
            holder.status = "EDUCATIONAL"
            # A pre-READY watch may re-arm on a genuinely relocated zone.  Once
            # READY froze a public plan, however, the same signal id may never
            # discard that plan and silently freeze fresh scan geometry later.
            for _k73 in ("stage_a_sent", "activation_price"):
                try:
                    (holder.metadata or {}).pop(_k73, None)
                except Exception:
                    pass
        elif _ready_frozen:
            note = ("اسکن تازه ناحیهٔ دیگری دید، اما پلن READY همین شناسه "
                    "فریز است؛ ورود، استاپ و نردبان آن جابه‌جا نشد.")
    if not _published:
        holder.entry_zone_bottom = fresh.entry_zone_bottom
        holder.entry_zone_top = fresh.entry_zone_top
        holder.planned_entry = fresh.planned_entry
        holder.sl = fresh.sl
        holder.tp1 = fresh.tp1
        holder.tp2 = fresh.tp2
    holder.score = fresh.score
    holder.evidence = fresh.evidence
    holder.confirmations = fresh.confirmations
    holder.warnings = fresh.warnings
    if getattr(fresh, "mandatory_gates", None):
        holder.mandatory_gates = dict(fresh.mandatory_gates)
    holder.expires_at = max(str(holder.expires_at or ""), str(fresh.expires_at or "")) or fresh.expires_at
    keep = {
        "public_code", "created_at", "confirm_tf",
        "education_message_id", "education_chart_message_id", "alerts_short_message_id",
        "education_separator_attempted", "approaching_message_id", "pro_separator_message_id",
        "stage_a_message_id", "stage_a_text_mid", "stage_a_chart_mid",
        "stage_b_text_mid", "stage_b_chart_mid", "stage_b_file_id", "stage_b_at",
        "chain_opened_at",
    }
    # ── Viva 09-23/24 (snapshot identity, verbatim): «اسنپ‌شات برای همون
    # شناسه یکتا باید بمونه». Once a chain is PUBLIC (approaching/alert sent,
    # message ids exist, or confirmed), its DRAWN structure is its identity —
    # a later scan may refresh market context but may NOT redraw a longer or
    # different trendline under the same signal id (the «خط کش اومده باز»
    # bug: every absorb carried the fresh re-fit's anchor points). Geometry
    # keys keep their ALERT-TIME values for the chain's whole life.
    if _ready_frozen:
        # Stage-B is a public immutable plan even before technical confirmation.
        # Fresh detector metadata is context only and cannot replace its ladder,
        # snapshot, activation or Telegram anchors under the same signal id.
        keep |= {
            "stage_a_sent", "stage_b_sent", "stage_b_at",
            "stage_b_chart_mid", "stage_b_text_mid", "stage_b_file_id",
            "confirmed_snapshot", "confirmed_snapshot_fa", "target_ladder",
            "activation_price", "tool_entry_ts", "tool_anchor_ts",
        }
    if _published:
        keep |= {
            "tl_a_ts", "tl_a_price", "tl_b_ts", "tl_b_price", "tl_anchor_ts",
            "tl_anchor_price", "tl_slope", "tl_touches", "tl_height",
            "tl_fit_error_atr", "tl_line", "tl_bound_now", "tl_base_kind",
            "viva_upper_points", "viva_lower_points", "viva_break_line",
            "viva_breakout_line", "viva_retest_zone", "viva_touch_count",
            "viva_fit_error_atr", "viva_pattern", "tl_pattern", "tl_pattern_fa",
            "tc_base", "tc_projection", "technoclassic", "break_line_geo", "pattern_geo",
            "viva_major_break_line", "viva_major_break_line_tf",
            "viva_watch_line", "viva_watch_points",
        }
        # R63 SNAPSHOT-LOCK (Viva 10-01): the RENDER geometry (zones, pattern
        # commands, bands) is part of the same per-code snapshot — a later
        # scan may not paint new zones or a longer pattern under this code.
        try:
            from analysis.snapshot_lock import SNAPSHOT_KEYS as _snap63
            keep |= set(_snap63) | {"render_geometry_source", "snapshot_locked",
                                     "pivot_pattern"}
        except Exception:
            pass
    for key, value in (fresh.metadata or {}).items():
        if key in keep or str(key).startswith("education_"):
            continue
        holder.metadata[key] = value
    if moved_atr > 0.30:
        holder.metadata["last_absorb_note"] = note
    holder.metadata["absorbed_scans"] = int(holder.metadata.get("absorbed_scans") or 0) + 1
    if _plan_frozen:
        _apply_snap(holder)          # READY/confirmed snapshot wins over fresh scan
        note = note or "نقشهٔ فریز‌شده دست‌نخورده ماند (اسنپ‌شات پلن)."
    update_candidate(holder)
    return note


def recent_lineage_zone(symbol: str, setup_code: str, zone_mid: float, tol: float,
                        hours: int = 24, trigger_tf: str | None = None,
                        candidate: SignalCandidate | None = None) -> Optional[SignalCandidate]:
    """Viva 2026-09-11: «واسه یک ارز در یک ناحیه مشخص هی پیام مفصل و مختصر
    نیاد هر روز مگر ناحیه یا ستاپ متفاوت باشه» — if a chain for this
    (symbol, setup) already watched a zone within `tol` in the last 24h,
    the pair is silent for that zone regardless of how that chain ended."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    since = (_dt.now(_tz.utc) - _td(hours=hours)).isoformat()
    try:
        zone_mid = float(zone_mid)
    except Exception:
        return None
    with _connection() as conn:
        rows = conn.execute(
            """SELECT payload FROM signal_candidates
               WHERE symbol=? AND setup_code=? AND (? = '' OR trigger_tf=?)
                 AND status<>'DEAD_GATE' AND created_at>=?
               ORDER BY created_at DESC""",
            (symbol.upper(), setup_code.upper(), (trigger_tf or "").lower(),
             (trigger_tf or "").lower(), since),
        ).fetchall()
    for row in rows:
        try:
            cand = SignalCandidate.from_json(row["payload"])
        except Exception:
            continue
        try:
            if abs(float(cand.zone_mid) - zone_mid) > tol:
                continue
            # A nearby price is not lineage. If either candidate carries an
            # explicit pivot-derived key, only the shared comparator may call
            # it the same alert. This prevents a later valid structure in the
            # same zone from being quieted for 24 hours.
            if candidate is not None and not same_alert_lineage(cand, candidate):
                continue
            return cand
        except Exception:
            continue
    return None


def add_candidate(candidate: SignalCandidate) -> bool:
    """Atomically reserve semantic scenario identity and insert its owner row.

    The previous SELECT-then-INSERT sequence let two workers observe no similar
    row and publish the same chart under different signal IDs.  The scenario
    key is now a primary-key reservation acquired in the same transaction as
    the candidate insert.  Public/display IDs are deliberately irrelevant.
    """
    from analysis.semantic_identity import reservation_key

    canonicalize_candidate_identity(candidate)
    identity_ok, identity_reason = identity_contract(candidate)
    if not identity_ok:
        candidate.metadata["identity_block_reason"] = identity_reason
        return False
    now = iso_now()
    payload = candidate.to_json()
    scenario = reservation_key(candidate)
    with _connection() as conn:
        _ensure_semantic_reservation_table(conn)
        reserve_sql = (
            """INSERT INTO candidate_semantic_reservations
               (semantic_key, signal_id, created_at) VALUES (?, ?, ?)
               ON CONFLICT (semantic_key) DO NOTHING"""
            if _use_pg() else
            """INSERT OR IGNORE INTO candidate_semantic_reservations
               (semantic_key, signal_id, created_at) VALUES (?, ?, ?)"""
        )
        reserved = conn.execute(
            reserve_sql, (scenario, str(candidate.signal_id), now))
        if int(getattr(reserved, "rowcount", 0) or 0) != 1:
            return False

        insert_sql = """
            INSERT INTO signal_candidates
            (signal_id, dedupe_key, symbol, style, setup_code, direction,
             score, status, approaching_sent, payload, created_at, updated_at,
             expires_at, trigger_tf, lifecycle_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (signal_id) DO NOTHING
            """ if _use_pg() else """
            INSERT OR IGNORE INTO signal_candidates
            (signal_id, dedupe_key, symbol, style, setup_code, direction,
             score, status, approaching_sent, payload, created_at, updated_at,
             expires_at, trigger_tf, lifecycle_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
        inserted_cursor = conn.execute(
            insert_sql,
            (
                candidate.signal_id,
                _dedupe_key(candidate),
                candidate.symbol,
                candidate.style,
                candidate.setup_code,
                candidate.direction,
                candidate.score,
                candidate.status,
                int(candidate.approaching_sent),
                payload,
                candidate.created_at,
                now,
                candidate.expires_at,
                _trigger_tf(candidate),
                max(0, int(getattr(candidate, "lifecycle_version", 0) or 0)),
            ),
        )
        inserted = int(getattr(inserted_cursor, "rowcount", 0) or 0) == 1
        if not inserted:
            # A legacy/pre-reservation signal_id conflict must not strand a
            # semantic owner with no candidate row.
            conn.execute(
                """DELETE FROM candidate_semantic_reservations
                   WHERE semantic_key=? AND signal_id=?""",
                (scenario, str(candidate.signal_id)),
            )
    if inserted:
        _cache_candidate(candidate, payload)
    return inserted


def update_candidate(candidate: SignalCandidate, status: Optional[str] = None) -> bool:
    """Persist one lifecycle mutation with optimistic compare-and-swap.

    Every independently loaded candidate carries ``lifecycle_version`` in its
    payload.  Only the object that still matches the relational version may
    advance it.  This prevents a slow monitor worker from writing an old status
    or old snapshot over a newer confirmation/terminal transition.
    """
    canonicalize_candidate_identity(candidate)
    identity_ok, identity_reason = identity_contract(candidate)
    if not identity_ok:
        candidate.metadata["identity_block_reason"] = identity_reason
        return False
    if status:
        candidate.status = status
    try:
        expected = int(getattr(candidate, "lifecycle_version", 0) or 0)
    except (TypeError, ValueError):
        return False
    if expected < 0:
        return False
    next_version = expected + 1
    candidate.lifecycle_version = next_version
    payload = candidate.to_json()
    try:
        with _connection() as conn:
            cursor = conn.execute(
                """
                UPDATE signal_candidates
                SET score=?, status=?, approaching_sent=?, payload=?, updated_at=?,
                    expires_at=?, trigger_tf=?, lifecycle_version=?
                WHERE signal_id=? AND lifecycle_version=?
                """,
                (
                    candidate.score,
                    candidate.status,
                    int(candidate.approaching_sent),
                    payload,
                    iso_now(),
                    candidate.expires_at,
                    _trigger_tf(candidate),
                    next_version,
                    candidate.signal_id,
                    expected,
                ),
            )
            changed = int(getattr(cursor, "rowcount", 0) or 0) == 1
            if not changed:
                # Do not commit/cache a payload whose compare-and-swap lost.
                candidate.lifecycle_version = expected
                return False
    except Exception:
        candidate.lifecycle_version = expected
        raise
    _cache_candidate(candidate, payload)
    return True


def get_candidate(signal_id: str) -> Optional[SignalCandidate]:
    """Load one exact candidate with its authoritative CAS version."""
    sid = str(signal_id or "")
    if not sid:
        return None
    with _connection() as conn:
        row = conn.execute(
            """SELECT payload, lifecycle_version FROM signal_candidates
               WHERE signal_id=? LIMIT 1""",
            (sid,),
        ).fetchone()
    if not row:
        return None
    try:
        candidate = SignalCandidate.from_json(row["payload"])
        candidate.lifecycle_version = int(row["lifecycle_version"] or 0)
        return candidate
    except Exception:
        return None


def _active_payload_snapshot() -> List[str]:
    """Return an ordered immutable snapshot of cached active/recovery JSON."""
    global _ACTIVE_CACHE_NAMESPACE, _ACTIVE_CACHE_LOADED_AT, _ACTIVE_CACHE_ROWS
    namespace = _active_cache_namespace()
    now_mono = time.monotonic()
    with _ACTIVE_CACHE_LOCK:
        refresh = (
            _ACTIVE_CACHE_ROWS is None
            or _ACTIVE_CACHE_NAMESPACE != namespace
            or now_mono - _ACTIVE_CACHE_LOADED_AT >= _active_cache_seconds()
        )
        if refresh:
            with _connection() as conn:
                recovery_cutoff = (datetime.now(timezone.utc) - timedelta(
                    hours=max(24, CONFIRMED_RETENTION_HOURS))).isoformat(timespec="seconds")
                rows = conn.execute(
                    """
                    SELECT signal_id, created_at, payload FROM signal_candidates
                    WHERE status IN ('EDUCATIONAL', 'APPROACHING', 'QUALITY_HOLD')
                       OR (status IN ('CONFIRMED','UNPOSTED') AND updated_at>=?)
                    ORDER BY created_at
                    """,
                    (recovery_cutoff,),
                ).fetchall()
            _ACTIVE_CACHE_NAMESPACE = namespace
            _ACTIVE_CACHE_LOADED_AT = now_mono
            _ACTIVE_CACHE_ROWS = {
                str(row["signal_id"]): (str(row["created_at"] or ""), row["payload"])
                for row in rows
            }
        return [
            payload for _, payload in sorted(
                _ACTIVE_CACHE_ROWS.values(), key=lambda item: item[0])
        ]


def _monitorable_candidates(payloads) -> List[SignalCandidate]:
    candidates = [SignalCandidate.from_json(payload) for payload in payloads]
    return [
        candidate for candidate in candidates
        if (str(candidate.status or "").upper() in _ACTIVE_MONITOR_STATES
            or _candidate_needs_publication(candidate))
    ]


def _payload_status_hint(payload: str) -> str:
    """Read the top-level status without expanding a 24–50 KB candidate.

    ``SignalCandidate.to_json`` preserves dataclass field order and writes the
    top-level status before metadata.  The conservative fallback is an empty
    hint, which makes the caller decode normally rather than dropping a row.
    """
    try:
        import re
        match = re.search(r'"status"\s*:\s*"([^"\\]+)"', str(payload)[:4096])
        return str(match.group(1) or "").upper() if match else ""
    except Exception:
        return ""


def get_active_candidates() -> List[SignalCandidate]:
    """Return active chains without re-downloading their 30 KB payloads.

    The cache contains serialized JSON, not mutable candidate objects, so a
    caller cannot accidentally alter another thread's state.  All writes in
    this module update it synchronously; the periodic durable reconciliation is
    only a safety net for manual SQL or a future second process.
    """
    return _monitorable_candidates(_active_payload_snapshot())


def get_active_candidate_book() -> List[dict]:
    """Lightweight active-book projection for discovery/slot scheduling.

    Heavy lanes need only symbol/setup/status—not each row's 24–50 KB geometry
    payload. One small projection query per deep pass avoids materializing the
    entire monitor book merely to build a set and four counters.
    """
    with _connection() as conn:
        rows = conn.execute(
            """
            SELECT signal_id, symbol, setup_code, status, trigger_tf, created_at
            FROM signal_candidates
            WHERE status IN ('EDUCATIONAL', 'APPROACHING', 'QUALITY_HOLD')
            ORDER BY created_at
            """
        ).fetchall()
    return [
        {"signal_id": str(row["signal_id"] or ""),
         "symbol": str(row["symbol"] or ""),
         "setup_code": str(row["setup_code"] or ""),
         "status": str(row["status"] or ""),
         "trigger_tf": str(row["trigger_tf"] or ""),
         "created_at": str(row["created_at"] or "")}
        for row in rows
    ]


def active_candidate_status_counts() -> dict:
    """Count cached active rows by status without decoding heavy payloads.

    Runtime cost telemetry calls this every heartbeat. Reading the top-level
    status hint from the immutable active snapshot is bounded and avoids a new
    SQL query or expansion of hundreds of 24–50 KB candidate objects.
    """
    counts: dict = {}
    for payload in _active_payload_snapshot():
        status = _payload_status_hint(payload) or "UNKNOWN"
        counts[status] = int(counts.get(status, 0) or 0) + 1
    counts["TOTAL"] = sum(
        int(value or 0) for key, value in counts.items() if key != "TOTAL")
    return counts


def iter_active_candidate_batches(
    batch_size: int = 64,
    *,
    include_statuses=None,
    exclude_statuses=None,
    include_metadata_markers=None,
    exclude_metadata_markers=None,
):
    """Yield monitorable candidates in bounded-memory, creation-order batches.

    Production accumulated 635 active/private rows averaging ~24 KB serialized;
    materializing all of their nested metadata plus a second fingerprint copy
    during every 10-second monitor pass was a major part of the 1 GiB crash.
    The JSON cache remains immutable and complete, while only one batch is
    expanded into Python objects at a time. Optional status and immutable-marker
    filters inspect the serialized payload *before* object expansion; an
    unreadable status hint fails open. Marker matching is exact ASCII substring
    membership and is used only for namespaced contract stamps.
    """
    size = max(1, int(batch_size or 64))
    wanted = ({str(value or "").upper() for value in include_statuses}
              if include_statuses is not None else None)
    blocked = {str(value or "").upper() for value in (exclude_statuses or ())}
    marker_wanted = tuple(
        str(value or "") for value in (include_metadata_markers or ()) if value)
    marker_blocked = tuple(
        str(value or "") for value in (exclude_metadata_markers or ()) if value)
    batch: List[SignalCandidate] = []
    for payload in _active_payload_snapshot():
        hint = _payload_status_hint(payload)
        if wanted is not None and hint and hint not in wanted:
            continue
        if hint and hint in blocked:
            continue
        raw_payload = str(payload or "")
        if marker_wanted and not any(marker in raw_payload for marker in marker_wanted):
            continue
        if marker_blocked and any(marker in raw_payload for marker in marker_blocked):
            continue
        for candidate in _monitorable_candidates((payload,)):
            status = str(candidate.status or "").upper()
            if wanted is not None and status not in wanted:
                continue
            if status in blocked:
                continue
            batch.append(candidate)
            if len(batch) >= size:
                yield batch
                batch = []
    if batch:
        yield batch


def open_chains_for(symbol: str, setup_code: str, trigger_tf: str | None = None) -> List[SignalCandidate]:
    """Live, unresolved alert-chains for one symbol+setup (Viva's slot gate).

    A chain counts as unresolved while its candidate row still lives in
    EDUCATIONAL/APPROACHING — exactly the state that holds one of the three
    rotating licenses; confirmed/cancelled/expired rows release the slot.
    """
    now = iso_now()
    with _connection() as conn:
        rows = conn.execute(
            """
            SELECT payload FROM signal_candidates
            WHERE symbol=? AND setup_code=?
              AND (? = '' OR trigger_tf=?)
              AND status IN ('EDUCATIONAL', 'APPROACHING') AND expires_at>?
            ORDER BY created_at DESC
            """,
            (symbol.upper(), setup_code.upper(), (trigger_tf or "").lower(),
             (trigger_tf or "").lower(), now),
        ).fetchall()
    return [SignalCandidate.from_json(row["payload"]) for row in rows]


def candidate_status(signal_id: str) -> str:
    """r60.5: current status of ONE stored candidate (empty when unknown).
    The pattern mint-guard uses it to distinguish «a live alert exists» from
    «the previous alert already resolved» — a resolved pattern may re-alert
    immediately, without waiting out the TTL backstop."""
    sid = str(signal_id or "")
    if not sid:
        return ""
    try:
        with _connection() as conn:
            row = conn.execute(
                "SELECT status FROM signal_candidates WHERE signal_id=?",
                (sid,),
            ).fetchone()
        return str(row["status"] or "") if row else ""
    except Exception:
        return ""


def chains_last_24h(symbol: str, setup_code: str, trigger_tf: str | None = None, direction: str | None = None) -> int:
    """How many alert-chains this symbol+setup (+trigger, when given) started
    in the last 24 hours — Viva's rotating-licence capacity is per timeframe.
    R99p: +direction lane (crash-day: stale LONGs must not veto fresh SHORTs)."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    since = (_dt.now(_tz.utc) - _td(hours=24)).isoformat()
    with _connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM signal_candidates WHERE symbol=? AND setup_code=? "
            "AND (? = '' OR trigger_tf=?) AND (? = '' OR direction=?) "
            "AND status<>'DEAD_GATE' AND created_at>=?",
            (symbol.upper(), setup_code.upper(), (trigger_tf or "").lower(),
             (trigger_tf or "").lower(), (direction or "").upper(), (direction or "").upper(), since),
        ).fetchone()
    try:
        return int(row["n"])
    except Exception:
        return int(row[0])


def set_status(signal_id: str, status: str) -> bool:
    """CAS-protected convenience transition for callers holding only an ID."""
    with _connection() as conn:
        row = conn.execute(
            "SELECT payload, lifecycle_version FROM signal_candidates WHERE signal_id=?",
            (signal_id,),
        ).fetchone()
    if not row:
        return False
    try:
        candidate = SignalCandidate.from_json(row["payload"])
        candidate.lifecycle_version = int(row["lifecycle_version"] or 0)
    except Exception:
        return False
    return update_candidate(candidate, status=status)


def cleanup_candidates(retention_days: int = 7) -> int:
    """Fallback pruning for transient candidate rows.

    The normal daily retention job removes resolved rows after ``retention_days``
    together with their KV/registry state. This local fallback requires a
    durable closure/policy mark for *every* row; age alone can never erase the
    payload or its retry evidence. Confirmed rows therefore remain until a
    separate explicit hand-off policy marks them. The unconfirmed scheduler may
    create a 48-hour Telegram timeout receipt and atomically set the mark.
    """
    now_dt = datetime.now(timezone.utc)
    resolved_hours = max(int(RESOLVED_RETENTION_HOURS), int(retention_days) * 24)
    resolved_cutoff = (now_dt - timedelta(hours=resolved_hours)).isoformat(timespec="seconds")
    confirmed_cutoff = (now_dt - timedelta(hours=CONFIRMED_RETENTION_HOURS)).isoformat(timespec="seconds")
    with _connection() as conn:
        cursor = conn.execute(
            """
            DELETE FROM signal_candidates
            WHERE COALESCE(telegram_purged_at,'')<>''
              AND (
                    (status='CONFIRMED' AND updated_at<?)
                 OR (status NOT IN ('EDUCATIONAL','APPROACHING','QUALITY_HOLD','CONFIRMED') AND updated_at<?)
                  )
            """,
            (confirmed_cutoff, resolved_cutoff),
        )
        removed = cursor.rowcount
    _reset_active_cache()
    return removed


def get_resolved_candidates(limit: int = 400) -> List[SignalCandidate]:
    """Transient alert records eligible for an explicit admin cleanup."""
    with _connection() as conn:
        rows = conn.execute(
            """
            SELECT payload FROM signal_candidates
            WHERE status NOT IN ('EDUCATIONAL','APPROACHING','QUALITY_HOLD','CONFIRMED')
            ORDER BY updated_at ASC LIMIT ?
            """, (int(limit),)
        ).fetchall()
    return [SignalCandidate.from_json(row["payload"]) for row in rows]


def get_telegram_cleanup_candidates(
    active_retention_hours: int = 24,
    resolved_grace_hours: int = 1,
    limit: int = 100,
) -> List[SignalCandidate]:
    """Rows whose *unconfirmed* Telegram package must be retired.

    Telegram's Bot API cannot delete ordinary messages after 48 hours.  Active
    slow-timeframe candidates therefore remain monitored in the database while
    their unconfirmed channel package is removed after 24 hours.  Resolved rows
    receive a short one-hour visible closure grace.  ``telegram_purged_at``
    makes this query one-shot, so the half-hour scheduler never downloads the
    same ~30 KB payload repeatedly.
    """
    now = datetime.now(timezone.utc)
    active_cutoff = (now - timedelta(hours=max(1, int(active_retention_hours)))).isoformat(
        timespec="seconds")
    resolved_cutoff = (now - timedelta(hours=max(0, int(resolved_grace_hours)))).isoformat(
        timespec="seconds")
    with _connection() as conn:
        rows = conn.execute(
            """
            SELECT payload FROM signal_candidates
            WHERE COALESCE(telegram_purged_at,'')=''
              AND status<>'CONFIRMED'
              AND (
                    (status IN ('EDUCATIONAL','APPROACHING','QUALITY_HOLD') AND created_at<=?)
                 OR (status NOT IN ('EDUCATIONAL','APPROACHING','QUALITY_HOLD','CONFIRMED') AND updated_at<=?)
              )
            ORDER BY created_at ASC LIMIT ?
            """,
            (active_cutoff, resolved_cutoff, max(1, int(limit))),
        ).fetchall()
    out: List[SignalCandidate] = []
    for row in rows:
        try:
            out.append(SignalCandidate.from_json(row["payload"]))
        except Exception:
            continue
    return out


def _telegram_purge_receipt_valid(signal_id: str, receipt: dict) -> bool:
    """Accept only a self-consistent per-ID closure record for this candidate."""
    if not isinstance(receipt, dict):
        return False
    if str(receipt.get("schema") or "") != "telegram-purge-v1":
        return False
    if str(receipt.get("signal_id") or "") != str(signal_id or ""):
        return False
    closure = str(receipt.get("closure_status") or "")
    if closure not in {"VERIFIED_ABSENT", "TELEGRAM_48H_TIMEOUT"}:
        return False
    try:
        closed_at = datetime.fromisoformat(
            str(receipt.get("closed_at") or "").replace("Z", "+00:00"))
        if closed_at.tzinfo is None:
            return False
        attempted = int(receipt.get("attempted") or 0)
        resolved = int(receipt.get("resolved") or 0)
        retryable = int(receipt.get("retryable") or 0)
        terminal = int(receipt.get("terminal_failed") or 0)
    except (TypeError, ValueError):
        return False
    if min(attempted, resolved, retryable, terminal) < 0:
        return False
    if resolved + retryable + terminal != attempted:
        return False

    lanes = receipt.get("lanes")
    if not isinstance(lanes, list):
        return False
    lane_attempted = lane_resolved = lane_retryable = lane_terminal = 0

    def _ids(value):
        if not isinstance(value, list):
            raise ValueError("message id list missing")
        out = []
        for raw in value:
            mid = int(raw)
            if mid <= 0 or mid in out:
                raise ValueError("invalid or duplicate message id")
            out.append(mid)
        return out

    try:
        for lane in lanes:
            if not isinstance(lane, dict) \
                    or str(lane.get("schema") or "") != "telegram-delete-v1":
                return False
            requested = _ids(lane.get("requested_ids"))
            done = _ids(lane.get("resolved_ids"))
            again = _ids(lane.get("retryable_ids"))
            failed = _ids(lane.get("terminal_failed_ids"))
            requested_set = set(requested)
            groups = (set(done), set(again), set(failed))
            if any(not group.issubset(requested_set) for group in groups):
                return False
            if groups[0] & groups[1] or groups[0] & groups[2] or groups[1] & groups[2]:
                return False
            if set().union(*groups) != requested_set:
                return False
            all_resolved = len(done) == len(requested)
            if not requested:
                expected_statuses = {"NOOP_RESOLVED", "ALL_RESOLVED"}
            elif all_resolved:
                expected_statuses = {"ALL_RESOLVED"}
            elif done:
                expected_statuses = {"PARTIAL"}
            elif again:
                expected_statuses = {"FAILED_RETRYABLE"}
            else:
                expected_statuses = {"FAILED_TERMINAL"}
            if str(lane.get("status") or "") not in expected_statuses:
                return False
            if lane.get("ok") is not all_resolved:
                return False
            lane_attempted += len(requested)
            lane_resolved += len(done)
            lane_retryable += len(again)
            lane_terminal += len(failed)
    except (TypeError, ValueError):
        return False
    if (lane_attempted, lane_resolved, lane_retryable, lane_terminal) != (
            attempted, resolved, retryable, terminal):
        return False
    package_status = str(receipt.get("status") or "")
    if closure == "VERIFIED_ABSENT":
        return (package_status == "VERIFIED_ABSENT"
                and resolved == attempted and retryable == 0 and terminal == 0)
    # Timeout is an explicit terminal policy, not a fabricated API success:
    # it must preserve evidence of at least one unresolved API outcome.
    return (package_status in {"PARTIAL", "FAILED_RETRYABLE", "FAILED_TERMINAL"}
            and retryable + terminal > 0)


def mark_candidate_telegram_purged(
    signal_id: str, when: str = "", *, receipt: Optional[dict] = None,
) -> bool:
    """Atomically persist a closure receipt and its relational purge mark.

    ``bot_kv`` and ``signal_candidates`` share the same database.  Writing both
    in one transaction removes the former crash window where a row could be
    marked purgeable after receipt persistence had failed.  Calls without a
    valid receipt fail closed.
    """
    sid = str(signal_id or "")
    if not sid or not _telegram_purge_receipt_valid(sid, receipt):
        return False
    closure = str(receipt.get("closure_status") or "")
    stamp = str(when or receipt.get("closed_at") or iso_now())
    key = f"telegram_delete_receipt:{sid}"
    blob = json.dumps(receipt, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)
    try:
        with _connection() as conn:
            row = conn.execute(
                """SELECT status, created_at, COALESCE(telegram_purged_at,'') AS purged
                   FROM signal_candidates WHERE signal_id=?""",
                (sid,),
            ).fetchone()
            if not row:
                return False
            status = str(row["status"] if isinstance(row, dict) else row[0]).upper()
            created_at = row["created_at"] if isinstance(row, dict) else row[1]
            already_value = row["purged"] if isinstance(row, dict) else row[2]
            already = str(already_value or "")
            if status == "CONFIRMED":
                return False
            conn.execute(
                """CREATE TABLE IF NOT EXISTS bot_kv (
                       key TEXT PRIMARY KEY,
                       value TEXT NOT NULL,
                       updated_at TEXT NOT NULL
                   )"""
            )
            if already:
                # Idempotence is allowed only when this exact durable receipt
                # already exists; do not rewrite a closed lifecycle.
                existing = conn.execute(
                    "SELECT value FROM bot_kv WHERE key=?", (key,)
                ).fetchone()
                existing_blob = (existing["value"] if isinstance(existing, dict)
                                 else existing[0]) if existing else ""
                try:
                    return json.loads(str(existing_blob or "")) == receipt
                except Exception:
                    return False
            if closure == "TELEGRAM_48H_TIMEOUT":
                try:
                    made = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
                    if made.tzinfo is None:
                        made = made.replace(tzinfo=timezone.utc)
                    old_enough = (datetime.now(timezone.utc) - made.astimezone(timezone.utc)) \
                        .total_seconds() >= 48 * 3600
                except Exception:
                    old_enough = False
                if not old_enough:
                    return False

            conn.execute(
                """INSERT INTO bot_kv (key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT (key) DO UPDATE SET
                       value=excluded.value, updated_at=excluded.updated_at""",
                (key, blob, stamp),
            )
            cursor = conn.execute(
                """UPDATE signal_candidates SET telegram_purged_at=?
                   WHERE signal_id=? AND status<>'CONFIRMED'
                     AND COALESCE(telegram_purged_at,'')=''""",
                (stamp, sid),
            )
            if cursor.rowcount <= 0:
                raise RuntimeError("telegram purge mark lost lifecycle race")
    except Exception as exc:
        # Another worker may have committed the exact same closure after this
        # transaction read the unmarked row. Reconcile once after rollback;
        # semantic equality makes that race idempotent, while a different
        # receipt remains a conflict and is never overwritten.
        try:
            with _connection() as check:
                row = check.execute(
                    """SELECT COALESCE(telegram_purged_at,'') AS purged
                       FROM signal_candidates WHERE signal_id=?""", (sid,)
                ).fetchone()
                existing = check.execute(
                    "SELECT value FROM bot_kv WHERE key=?", (key,)
                ).fetchone()
            purged = str((row["purged"] if isinstance(row, dict) else row[0]) or "") \
                if row else ""
            existing_blob = (existing["value"] if isinstance(existing, dict)
                             else existing[0]) if existing else ""
            if purged and json.loads(str(existing_blob or "")) == receipt:
                try:
                    from database import bot_kv
                    bot_kv._reset_cache()
                except Exception:
                    pass
                return True
        except Exception:
            pass
        print(f"telegram purge closure {sid} degraded: {exc}")
        return False
    try:
        # The atomic write bypasses bot_kv.set_json, so invalidate its local
        # read-through cache after commit.
        from database import bot_kv
        bot_kv._reset_cache()
    except Exception:
        pass
    return True


def delete_candidate(signal_id: str) -> bool:
    """Delete only a row carrying a durable closure/policy mark."""
    with _connection() as conn:
        cursor = conn.execute(
            """DELETE FROM signal_candidates
               WHERE signal_id=? AND COALESCE(telegram_purged_at,'')<>''""",
            (str(signal_id),),
        )
        changed = cursor.rowcount > 0
    if changed:
        _reset_active_cache()
    return changed


def _cluster_dupe_rows(rows):
    """Same (symbol, setup, tf, direction) + zone-overlap (0.2 ATR / 1e-4 rel
    — the quiet tolerance): keep newest, retire the rest. Pure (testable)."""
    _retire = set()
    _groups = {}
    for _r in rows or []:
        try:
            _groups.setdefault((
                str(_r.get("sym") or "").upper(),
                str(_r.get("setup") or "").upper(),
                str(_r.get("tf") or "").lower(),
                str(_r.get("direction") or "").upper()), []).append(_r)
        except Exception:
            continue
    for _grows in _groups.values():
        try:
            _grows.sort(key=lambda r: str(r.get("created") or ""), reverse=True)
        except Exception:
            pass
        _kept = []
        for _r in _grows:
            try:
                _mid = float(_r.get("mid") or 0)
            except Exception:
                _kept.append(_r)  # never retire on doubt
                continue
            _dup = False
            for _k in _kept:
                try:
                    _kmid = float(_k.get("mid") or 0)
                    _tol = max(0.2 * float(_k.get("atr") or 0), abs(_kmid) * 1e-4)
                    if abs(_mid - _kmid) <= _tol:
                        _dup = True
                        break
                except Exception:
                    continue
            if _dup and _r.get("sid"):
                _retire.add(_r.get("sid"))
            else:
                _kept.append(_r)
    return _retire


def retire_open_duplicate_chains() -> int:
    """R99p boot-hygiene (Viva 10-15, the #18 silence): the exempt era minted
    chain-per-scan duplicates (no absorb!) that now clog the per-tuple quota.
    Per (symbol, setup, tf, direction): open rows sharing a ZONE keep the
    NEWEST; the rest retire to EXPIRED. Permanent law: same-tuple+dir+zone+
    open can never be two scenarios. Returns retired count. Fail-open."""
    try:
        from datetime import datetime as _dt, timezone as _tz
        _now = _dt.now(_tz.utc).isoformat()
        with _connection() as conn:
            _rows = conn.execute(
                "SELECT signal_id, symbol, setup_code, trigger_tf, direction,"
                " created_at, payload FROM signal_candidates "
                "WHERE status IN ('EDUCATIONAL','APPROACHING','QUALITY_HOLD') "
                "AND (expires_at>? OR (status='QUALITY_HOLD' "
                "AND COALESCE(expires_at,'')=''))",
                (_now,)).fetchall()
        _dicts = []
        for _r in _rows:
            try:
                _c = SignalCandidate.from_json(_r["payload"])
                _md = _c.metadata or {}
                _mid = (float(_c.entry_zone_bottom or 0)
                        + float(_c.entry_zone_top or 0)) / 2
                _dicts.append({"sid": _r["signal_id"], "sym": _r["symbol"],
                               "setup": _r["setup_code"], "tf": _r["trigger_tf"],
                               "direction": _r["direction"], "mid": _mid,
                               "atr": float(_md.get("atr") or 0),
                               "created": _r["created_at"]})
            except Exception:
                continue
        _retire = _cluster_dupe_rows(_dicts)
        _n = 0
        for _sid in _retire:
            try:
                set_status(str(_sid), "EXPIRED")
                _n += 1
            except Exception:
                continue
        if _n:
            print(f"R99p boot-hygiene: retired {_n} duplicate open chains")
        return _n
    except Exception as _exc:
        print(f"R99p boot-hygiene skipped: {_exc}")
        return 0


def same_alert_lineage(previous: SignalCandidate, candidate: SignalCandidate) -> bool:
    """Conservative shared identity test for a *single alert scenario*.

    A same-symbol or same-trigger match is never enough: Viva allows multiple
    paper scenarios there.  Without an explicit detector lineage key, we only
    consider two alerts one lineage if their setup, direction, zone type and
    actual zone price are almost identical.  False negatives merely leave an
    extra alert visible; false positives could delete a valid setup, so they
    are intentionally avoided.
    """
    if (
        previous.symbol.upper() != candidate.symbol.upper()
        or _trigger_tf(previous) != _trigger_tf(candidate)
        or previous.setup_code.upper() != candidate.setup_code.upper()
        or previous.direction.upper() != candidate.direction.upper()
        or _zone_kind(previous) != _zone_kind(candidate)
    ):
        return False
    old_key = str((previous.metadata or {}).get("alert_lineage_key") or "")
    new_key = str((candidate.metadata or {}).get("alert_lineage_key") or "")
    if old_key or new_key:
        return bool(old_key and old_key == new_key)
    old_atr = float((previous.metadata or {}).get("atr", 0) or 0)
    new_atr = float((candidate.metadata or {}).get("atr", 0) or 0)
    # 0.08 ATR is deliberately tighter than the 0.20-ATR material-update
    # threshold. A moved zone is a new scenario, never a deletion candidate.
    tolerance = max(max(old_atr, new_atr) * 0.08, abs(previous.zone_mid) * 0.0001, 1e-12)
    return abs(float(previous.zone_mid) - float(candidate.zone_mid)) <= tolerance
