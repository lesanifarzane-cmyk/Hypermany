"""Bounded, dry-run-first retention for operational Viva state.

Canonical, publicly confirmed rows in ``signals`` are deliberately outside this
module.  The sweeper only removes execution mirrors, expired locks, old
unconfirmed staging/candidates, orphan receipts, and replaceable KV artifacts.
No deletion happens unless the caller explicitly passes ``dry_run=False``.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from database.candidate_store import _connection, _reset_active_cache, _use_pg

_TERMINAL_RESULTS = ("WIN", "LOSS", "CANCELLED", "BREAKEVEN", "NO_FILL")
_ACTIVE_CANDIDATE_STATES = ("EDUCATIONAL", "APPROACHING", "QUALITY_HOLD", "CONFIRMED")


def _hours(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default)) or default))
    except (TypeError, ValueError):
        return default


def _stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")


def _cell(row: Any, name: str, index: int = 0) -> Any:
    if isinstance(row, dict):
        return row.get(name)
    try:
        return row[name]
    except Exception:
        return row[index]


def _placeholders(count: int) -> str:
    return ",".join("?" for _ in range(max(1, count)))


def _count(conn, select_sql: str, params: Sequence[Any]) -> int:
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM ({select_sql}) AS retention_rows", tuple(params)
    ).fetchone()
    return int(_cell(row, "n") or 0)


def _ids(conn, select_sql: str, params: Sequence[Any], limit: int,
         name: str) -> List[str]:
    rows = conn.execute(select_sql + " LIMIT ?", tuple(params) + (int(limit),)).fetchall()
    return [str(_cell(row, name) or "") for row in rows if _cell(row, name)]


def _delete_ids(conn, table: str, column: str, ids: Sequence[str]) -> int:
    if not ids:
        return 0
    cur = conn.execute(
        f"DELETE FROM {table} WHERE {column} IN ({_placeholders(len(ids))})", tuple(ids)
    )
    return max(0, int(getattr(cur, "rowcount", 0) or 0))


def _operation(conn, report: Dict[str, Any], *, name: str, select_sql: str,
               params: Sequence[Any], table: str, column: str,
               dry_run: bool, limit: int) -> List[str]:
    eligible = _count(conn, select_sql, params)
    item = {"eligible": eligible, "deleted": 0}
    report["operations"][name] = item
    if dry_run or not eligible:
        return []
    chosen = _ids(conn, select_sql, params, limit, column)
    item["deleted"] = _delete_ids(conn, table, column, chosen)
    return chosen


def run_retention(*, dry_run: bool = True, batch_limit: int = 500,
                  now: datetime | None = None) -> Dict[str, Any]:
    """Inventory or apply one bounded retention batch.

    ``dry_run`` defaults to true by design.  Even apply mode deletes at most
    ``batch_limit`` rows per family per pass, preventing a large lock/WAL spike.
    Public confirmed signal history is never selected.
    """
    now = now or datetime.now(timezone.utc)
    limit = max(1, min(int(batch_limit or 500), 5000))
    pg = _use_pg()
    truth = "TRUE" if pg else "1"
    falsehood = "FALSE" if pg else "0"
    terminal = ",".join("?" for _ in _TERMINAL_RESULTS)
    active = ",".join("?" for _ in _ACTIVE_CANDIDATE_STATES)

    candidate_cutoff = _stamp(now - timedelta(hours=_hours("RETENTION_CANDIDATE_HOURS", 192)))
    confirmed_candidate_cutoff = _stamp(
        now - timedelta(hours=_hours("RETENTION_CONFIRMED_CANDIDATE_HOURS", 48))
    )
    staging_cutoff = _stamp(now - timedelta(hours=_hours("RETENTION_STAGING_HOURS", 192)))
    registry_cutoff = _stamp(now - timedelta(hours=_hours("RETENTION_REGISTRY_HOURS", 168)))
    orphan_cutoff = _stamp(now - timedelta(hours=_hours("RETENTION_ORPHAN_KV_HOURS", 720)))
    app_cutoff = _stamp(now - timedelta(hours=_hours("RETENTION_APP_RECEIPT_HOURS", 720)))
    cache_cutoff = _stamp(now - timedelta(hours=_hours("RETENTION_EPHEMERAL_CACHE_HOURS", 720)))
    counter_cutoff = _stamp(now - timedelta(hours=_hours("RETENTION_COUNTER_HOURS", 336)))
    event_cutoff = _stamp(now - timedelta(hours=_hours("RETENTION_ORPHAN_EVENT_HOURS", 2160)))
    now_text = _stamp(now)

    report: Dict[str, Any] = {
        "dry_run": bool(dry_run),
        "started_at": now_text,
        "batch_limit": limit,
        "operations": {},
    }

    with _connection() as conn:
        # Mirrors are an execution queue, not historical storage.  A missing or
        # terminal canonical row must not remain in active_signals.
        _operation(
            conn, report, name="terminal_execution_mirrors",
            select_sql=(
                "SELECT a.signal_id FROM active_signals a "
                "LEFT JOIN signals s ON s.signal_id=a.signal_id "
                f"WHERE s.signal_id IS NULL OR s.closed_at IS NOT NULL "
                f"OR s.result IN ({terminal}) OR s.status IN ('CANCELLED','CLOSED')"
            ),
            params=_TERMINAL_RESULTS, table="active_signals", column="signal_id",
            dry_run=dry_run, limit=limit,
        )
        _operation(
            conn, report, name="expired_symbol_locks",
            select_sql="SELECT symbol FROM signal_symbol_locks WHERE expires_at < ?",
            params=(now_text,), table="signal_symbol_locks", column="symbol",
            dry_run=dry_run, limit=limit,
        )
        _operation(
            conn, report, name="resolved_candidates",
            select_sql=(
                f"SELECT signal_id FROM signal_candidates WHERE "
                "COALESCE(telegram_purged_at, '')<>'' AND ("
                f"(status NOT IN ({active}) AND COALESCE(updated_at, created_at, '') < ?) "
                "OR (status='CONFIRMED' AND COALESCE(updated_at, created_at, '') < ?))"
            ),
            params=(tuple(_ACTIVE_CANDIDATE_STATES)
                    + (candidate_cutoff, confirmed_candidate_cutoff)),
            table="signal_candidates", column="signal_id",
            dry_run=dry_run, limit=limit,
        )

        # Detector/staging rows that were never publicly confirmed are not
        # canonical history.  Remove dependent mirrors/events in the same
        # transaction before deleting the selected signal batch.
        unpublished_sql = (
            "SELECT signal_id FROM signals WHERE created_at < ? AND "
            f"(confirmed={falsehood} OR confirmation_sent={falsehood} "
            "OR confirmed_at IS NULL)"
        )
        unpublished_count = _count(conn, unpublished_sql, (staging_cutoff,))
        unpublished_item = {"eligible": unpublished_count, "deleted": 0}
        report["operations"]["unpublished_signal_staging"] = unpublished_item
        if not dry_run and unpublished_count:
            signal_ids = _ids(conn, unpublished_sql, (staging_cutoff,), limit, "signal_id")
            if signal_ids:
                marks = _placeholders(len(signal_ids))
                conn.execute(f"DELETE FROM active_signals WHERE signal_id IN ({marks})", tuple(signal_ids))
                conn.execute(f"DELETE FROM signal_telegram_events WHERE signal_id IN ({marks})", tuple(signal_ids))
                unpublished_item["deleted"] = _delete_ids(
                    conn, "signals", "signal_id", signal_ids
                )

        _operation(
            conn, report, name="orphan_public_codes",
            select_sql=(
                "SELECT r.public_code FROM signal_public_code_registry r "
                "LEFT JOIN signals s ON s.signal_id=r.signal_id "
                "LEFT JOIN signal_candidates c ON c.signal_id=r.signal_id "
                "WHERE r.created_at < ? AND s.signal_id IS NULL AND c.signal_id IS NULL"
            ),
            params=(registry_cutoff,), table="signal_public_code_registry",
            column="public_code", dry_run=dry_run, limit=limit,
        )
        _operation(
            conn, report, name="orphan_telegram_events",
            select_sql=(
                "SELECT (e.signal_id || '|' || e.event_key) AS receipt_id "
                "FROM signal_telegram_events e LEFT JOIN signals s ON s.signal_id=e.signal_id "
                "LEFT JOIN signal_candidates c ON c.signal_id=e.signal_id "
                "WHERE e.created_at < ? AND s.signal_id IS NULL AND c.signal_id IS NULL"
            ),
            params=(event_cutoff,), table="signal_telegram_events",
            column="receipt_id", dry_run=True, limit=limit,
        )
        # Composite receipt keys require a two-column delete in apply mode.
        event_item = report["operations"]["orphan_telegram_events"]
        if not dry_run and event_item["eligible"]:
            rows = conn.execute(
                "SELECT e.signal_id, e.event_key FROM signal_telegram_events e "
                "LEFT JOIN signals s ON s.signal_id=e.signal_id "
                "LEFT JOIN signal_candidates c ON c.signal_id=e.signal_id "
                "WHERE e.created_at < ? AND s.signal_id IS NULL AND c.signal_id IS NULL LIMIT ?",
                (event_cutoff, limit),
            ).fetchall()
            deleted = 0
            for row in rows:
                cur = conn.execute(
                    "DELETE FROM signal_telegram_events WHERE signal_id=? AND event_key=?",
                    (_cell(row, "signal_id", 0), _cell(row, "event_key", 1)),
                )
                deleted += max(0, int(getattr(cur, "rowcount", 0) or 0))
            event_item["deleted"] = deleted

        # Replaceable high-volume caches/counters get straightforward age
        # bounds.  deephist and render_identity are excluded: the former is a
        # bounded API-saving symbol cache, the latter canonical chart geometry.
        kv_age_policies: List[Tuple[str, str, str]] = [
            ("ephemeral_zrefine", "zrefine:%", cache_cutoff),
            ("ephemeral_tc_mints", "TCMINT|%", cache_cutoff),
            ("old_tier_hour_counters", "tier_hour_setup:%", counter_cutoff),
            ("old_publication_hour_counters", "publication_hour_v1:%", counter_cutoff),
            ("old_tier_day_counters", "tier_day_%", app_cutoff),
            ("old_session_counters", "tier_session_count:%", app_cutoff),
        ]
        kv_deleted_any = False
        for op_name, pattern, cutoff in kv_age_policies:
            keys = _operation(
                conn, report, name=op_name,
                select_sql="SELECT key FROM bot_kv WHERE key LIKE ? AND updated_at < ?",
                params=(pattern, cutoff), table="bot_kv", column="key",
                dry_run=dry_run, limit=limit,
            )
            kv_deleted_any = kv_deleted_any or bool(keys)

        # App receipts are needed only while their candidate/position is live.
        # Parse ``app_msg|<signal_id>|<kind>`` in SQL without transferring the
        # large JSON values to the worker.
        if pg:
            app_sid = "split_part(substr(k.key, 9), '|', 1)"
        else:
            app_sid = ("substr(substr(k.key, 9), 1, "
                       "instr(substr(k.key, 9), '|') - 1)")
        keys = _operation(
            conn, report, name="settled_app_message_receipts",
            select_sql=(
                "SELECT k.key FROM bot_kv k "
                f"LEFT JOIN signals s ON s.signal_id={app_sid} "
                f"LEFT JOIN signal_candidates c ON c.signal_id={app_sid} "
                "WHERE k.key LIKE 'app_msg|%' AND k.updated_at < ? "
                "AND c.signal_id IS NULL AND (s.signal_id IS NULL OR s.closed_at IS NOT NULL "
                f"OR s.result IN ({terminal}))"
            ),
            params=(app_cutoff,) + _TERMINAL_RESULTS,
            table="bot_kv", column="key", dry_run=dry_run, limit=limit,
        )
        kv_deleted_any = kv_deleted_any or bool(keys)

        # Signal-id keyed render/chart rows are retained for canonical signals,
        # but never forever for detector rows that vanished without publication.
        exact_prefixes = (
            "render_identity:", "zoom_freeze:", "zoom_freeze_x:", "app_chart|",
        )
        for prefix in exact_prefixes:
            suffix_expr = f"substr(k.key, {len(prefix) + 1})"
            op_name = "orphan_" + prefix.rstrip(":|").replace("|", "_")
            keys = _operation(
                conn, report, name=op_name,
                select_sql=(
                    "SELECT k.key FROM bot_kv k "
                    f"LEFT JOIN signals s ON s.signal_id={suffix_expr} "
                    f"LEFT JOIN signal_candidates c ON c.signal_id={suffix_expr} "
                    "WHERE k.key LIKE ? AND k.updated_at < ? "
                    "AND s.signal_id IS NULL AND c.signal_id IS NULL"
                ),
                params=(prefix + "%", orphan_cutoff), table="bot_kv", column="key",
                dry_run=dry_run, limit=limit,
            )
            kv_deleted_any = kv_deleted_any or bool(keys)

        app_chart_sid = f"substr(k.key, {len('app_chart|') + 1})"
        keys = _operation(
            conn, report, name="settled_app_chart_receipts",
            select_sql=(
                "SELECT k.key FROM bot_kv k "
                f"JOIN signals s ON s.signal_id={app_chart_sid} "
                f"LEFT JOIN signal_candidates c ON c.signal_id={app_chart_sid} "
                "WHERE k.key LIKE 'app_chart|%' AND k.updated_at < ? "
                "AND c.signal_id IS NULL AND (s.closed_at IS NOT NULL "
                f"OR s.result IN ({terminal}))"
            ),
            params=(app_cutoff,) + _TERMINAL_RESULTS,
            table="bot_kv", column="key", dry_run=dry_run, limit=limit,
        )
        kv_deleted_any = kv_deleted_any or bool(keys)

        setup_code = f"substr(k.key, {len('setup_chain|') + 1})"
        keys = _operation(
            conn, report, name="settled_setup_chains",
            select_sql=(
                "SELECT k.key FROM bot_kv k "
                f"LEFT JOIN signal_public_code_registry r ON r.public_code={setup_code} "
                "LEFT JOIN signals s ON s.signal_id=r.signal_id "
                "LEFT JOIN signal_candidates c ON c.signal_id=r.signal_id "
                "WHERE k.key LIKE 'setup_chain|%' AND k.updated_at < ? "
                "AND c.signal_id IS NULL AND (r.public_code IS NULL OR s.signal_id IS NULL "
                f"OR s.closed_at IS NOT NULL OR s.result IN ({terminal}))"
            ),
            params=(app_cutoff,) + _TERMINAL_RESULTS,
            table="bot_kv", column="key", dry_run=dry_run, limit=limit,
        )
        kv_deleted_any = kv_deleted_any or bool(keys)

        ladder_prefix = "ladder_exit_sent:"
        ladder_sid = f"substr(k.key, {len(ladder_prefix) + 1})"
        keys = _operation(
            conn, report, name="settled_ladder_receipts",
            select_sql=(
                "SELECT k.key FROM bot_kv k JOIN signals s ON "
                f"s.signal_id={ladder_sid} WHERE k.key LIKE ? AND k.updated_at < ? "
                f"AND (s.closed_at IS NOT NULL OR s.result IN ({terminal}))"
            ),
            params=(ladder_prefix + "%", app_cutoff) + _TERMINAL_RESULTS,
            table="bot_kv", column="key", dry_run=dry_run, limit=limit,
        )
        kv_deleted_any = kv_deleted_any or bool(keys)

    if not dry_run:
        _reset_active_cache()
        try:
            from database.bot_kv import _reset_cache
            _reset_cache()
        except Exception:
            pass

    report["eligible_total"] = sum(
        int(item.get("eligible") or 0) for item in report["operations"].values()
    )
    report["deleted_total"] = sum(
        int(item.get("deleted") or 0) for item in report["operations"].values()
    )
    return report


__all__ = ["run_retention"]
