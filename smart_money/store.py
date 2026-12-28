"""Durable, isolated Smart Money state on the existing database connection.

Production reuses VIVA's already-provisioned PostgreSQL pool but owns only
``smart_money_*`` tables. Local tests use a dedicated SQLite file. Telegram is
never treated as state: delivery happens only after an event and its new
position have committed in one transaction.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Mapping

from smart_money.models import (
    FillRecord, PositionEvent, PositionState, WalletMetrics, normalize_wallet,
)
from smart_money.selection import SelectionDecision, selection_eligible


_RADAR_TABLES = (
    "smart_money_wallets",
    "smart_money_positions",
    "smart_money_fills",
    "smart_money_events",
    "smart_money_assets",
    "smart_money_reports",
    "smart_money_discovery_runs",
    "smart_money_discovery_candidates",
    "smart_money_leases",
    "smart_money_aggregate_trades",
    "smart_money_aggregate_outbox",
    "smart_money_chart_budgets",
)
_POSTGRES_SERVER_POLICY = "smart_money_viva_app_server"
_POSTGRES_REQUIRED_COLUMNS = {
    "smart_money_wallets": {
        "wallet", "analytics_state_json", "selection_tier", "selection_reason"},
    "smart_money_positions": {"wallet", "asset", "position_id"},
    "smart_money_fills": {"fill_id", "wallet", "processed_at_ms"},
    "smart_money_events": {
        "event_id", "delivery_status", "delivery_claimed_at_ms"},
    "smart_money_assets": {"asset", "first_seen_baseline"},
    "smart_money_reports": {"report_id", "delivery_status"},
    "smart_money_discovery_runs": {"run_id", "completed_at_ms"},
    "smart_money_discovery_candidates": {
        "run_id", "wallet", "analytics_state_json", "selection_tier",
        "selection_reason"},
    "smart_money_leases": {"lease_name", "owner_id", "expires_at_ms"},
    "smart_money_aggregate_trades": {
        "trade_id", "asset", "market", "direction", "status",
        "cohort_signature", "tier_counts_json", "total_notional_usd",
        "average_entry", "planned_entry", "first_entry_anchor",
        "candidate_json", "ladder_json", "last_candle_ms",
        "last_event_check_ms", "root_text_message_id"},
    "smart_money_aggregate_outbox": {
        "outbox_id", "kind", "destination", "window_start_ms",
        "reply_to_message_id", "payload_text",
        "chart_bytes", "text_sent", "chart_sent", "delivery_status"},
    "smart_money_chart_budgets": {
        "asset", "window_start_ms", "chart_count"},
}


class SqlRadarStore:
    def __init__(self, db_path: str | Path | None = None, *, use_postgres: bool | None = None):
        self.db_path = str(db_path or os.getenv(
            "SMART_MONEY_DB_PATH", "/tmp/viva_smart_money.db"))
        if use_postgres is None:
            try:
                from database import db as shared_db
                use_postgres = bool(shared_db.USE_POSTGRES and not db_path)
            except Exception:
                use_postgres = False
        self.use_postgres = bool(use_postgres)
        if os.getenv("DATABASE_URL") and not db_path and not self.use_postgres:
            raise RuntimeError(
                "DATABASE_URL is set but the durable PostgreSQL backend is unavailable")
        self._schema_lock = threading.Lock()
        self._schema_ready = False

    @contextmanager
    def _connection(self):
        if self.use_postgres:
            from database.db import _borrow_pg_connection, _return_pg_connection
            from psycopg2.extras import RealDictCursor
            raw = _borrow_pg_connection()
            cursor = None
            broken = False
            try:
                cursor = raw.cursor(cursor_factory=RealDictCursor)
                # Every Radar query is intentionally confined to its reviewed
                # public.smart_money_* namespace for this transaction.
                cursor.execute("SET LOCAL search_path TO public")
                yield _PgSession(cursor)
                raw.commit()
            except Exception:
                try:
                    raw.rollback()
                except Exception:
                    broken = True
                raise
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except Exception:
                        broken = True
                _return_pg_connection(raw, broken=broken)
            return
        conn = sqlite3.connect(self.db_path, timeout=20, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield _SqliteSession(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _validate_postgres_schema(self, db) -> None:
        """Validate the owner-managed production schema without issuing DDL."""
        contract_rows = db.execute(
            """SELECT c.relname AS table_name,
                      c.relrowsecurity AS rls_enabled,
                      has_table_privilege(
                          current_user, c.oid, 'SELECT') AS can_select,
                      has_table_privilege(
                          current_user, c.oid, 'INSERT') AS can_insert,
                      has_table_privilege(
                          current_user, c.oid, 'UPDATE') AS can_update,
                      has_table_privilege(
                          current_user, c.oid, 'DELETE') AS can_delete
                 FROM pg_class c
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                  AND c.relname LIKE 'smart_money_%'
                ORDER BY c.relname""").fetchall()
        rows = {_row_dict(row).get("table_name"): _row_dict(row)
                for row in contract_rows}
        expected = set(_RADAR_TABLES)
        if set(rows) != expected:
            missing = sorted(expected - set(rows))
            extra = sorted(set(rows) - expected)
            raise RuntimeError(
                "Smart Money PostgreSQL table contract mismatch: "
                f"missing={missing} extra={extra}")
        for table, row in rows.items():
            if row.get("rls_enabled") is not True:
                raise RuntimeError(
                    f"Smart Money PostgreSQL RLS is disabled for {table}")
            if not all(row.get(key) is True for key in (
                    "can_select", "can_insert", "can_update", "can_delete")):
                raise RuntimeError(
                    f"Smart Money PostgreSQL CRUD grant is incomplete for {table}")

        column_rows = db.execute(
            """SELECT table_name, column_name
                 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name LIKE 'smart_money_%'""").fetchall()
        available: dict[str, set[str]] = {}
        for raw in column_rows:
            row = _row_dict(raw)
            available.setdefault(str(row.get("table_name") or ""), set()).add(
                str(row.get("column_name") or ""))
        for table, required in _POSTGRES_REQUIRED_COLUMNS.items():
            missing = sorted(required - available.get(table, set()))
            if missing:
                raise RuntimeError(
                    f"Smart Money PostgreSQL columns missing for {table}: {missing}")

        policy_rows = db.execute(
            """SELECT tablename
                 FROM pg_policies
                WHERE schemaname = 'public'
                  AND policyname = 'smart_money_viva_app_server'
                  AND current_user::name = ANY(roles)
                  AND cmd = 'ALL'""").fetchall()
        policy_tables = {
            str(_row_dict(row).get("tablename") or "") for row in policy_rows}
        if policy_tables != expected:
            missing = sorted(expected - policy_tables)
            raise RuntimeError(
                "Smart Money PostgreSQL server RLS policy is incomplete: "
                f"missing={missing}")

    def init_schema(self) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            with self._connection() as db:
                if self.use_postgres:
                    # Production DDL is migration-owned. The restricted app
                    # login validates its exact contract and performs CRUD only.
                    self._validate_postgres_schema(db)
                    self._schema_ready = True
                    return
                statements = [
                    """CREATE TABLE IF NOT EXISTS smart_money_wallets (
                        wallet TEXT PRIMARY KEY,
                        selected INTEGER NOT NULL DEFAULT 0,
                        live_enabled INTEGER NOT NULL DEFAULT 0,
                        rank_value INTEGER NOT NULL DEFAULT 0,
                        score_value TEXT NOT NULL DEFAULT '0',
                        metrics_json TEXT NOT NULL DEFAULT '{}',
                        analytics_state_json TEXT NOT NULL DEFAULT '{}',
                        selection_tier TEXT NOT NULL DEFAULT '',
                        selection_reason TEXT NOT NULL DEFAULT '',
                        baseline_complete INTEGER NOT NULL DEFAULT 0,
                        data_status TEXT NOT NULL DEFAULT 'NEW',
                        last_fill_time_ms BIGINT NOT NULL DEFAULT 0,
                        last_fill_id TEXT NOT NULL DEFAULT '',
                        last_reconcile_ms BIGINT NOT NULL DEFAULT 0,
                        last_funding_time_ms BIGINT NOT NULL DEFAULT 0,
                        created_at_ms BIGINT NOT NULL,
                        updated_at_ms BIGINT NOT NULL
                    )""",
                    """CREATE TABLE IF NOT EXISTS smart_money_positions (
                        wallet TEXT NOT NULL,
                        asset TEXT NOT NULL,
                        market TEXT NOT NULL,
                        signed_size TEXT NOT NULL,
                        entry_price TEXT NOT NULL,
                        mark_price TEXT NOT NULL,
                        leverage TEXT NOT NULL,
                        position_value TEXT NOT NULL,
                        unrealized_pnl TEXT NOT NULL,
                        opened_at_ms BIGINT NOT NULL,
                        updated_at_ms BIGINT NOT NULL,
                        source_fill_id TEXT NOT NULL,
                        position_id TEXT NOT NULL,
                        last_event_id TEXT NOT NULL,
                        root_message_id BIGINT NOT NULL DEFAULT 0,
                        last_message_id BIGINT NOT NULL DEFAULT 0,
                        PRIMARY KEY (wallet, asset)
                    )""",
                    """CREATE TABLE IF NOT EXISTS smart_money_fills (
                        fill_id TEXT PRIMARY KEY,
                        wallet TEXT NOT NULL,
                        asset TEXT NOT NULL,
                        fill_time_ms BIGINT NOT NULL,
                        status TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        processed_at_ms BIGINT NOT NULL
                    )""",
                    """CREATE TABLE IF NOT EXISTS smart_money_events (
                        event_id TEXT PRIMARY KEY,
                        event_type TEXT NOT NULL,
                        base_event_type TEXT NOT NULL,
                        origin TEXT NOT NULL,
                        wallet TEXT NOT NULL,
                        asset TEXT NOT NULL,
                        position_id TEXT NOT NULL,
                        previous_position_id TEXT NOT NULL,
                        parent_event_id TEXT NOT NULL,
                        event_time_ms BIGINT NOT NULL,
                        source_fill_id TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        delivery_status TEXT NOT NULL,
                        delivery_attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_ms BIGINT NOT NULL DEFAULT 0,
                        telegram_message_id BIGINT NOT NULL DEFAULT 0,
                        delivery_error TEXT NOT NULL DEFAULT '',
                        delivery_claimed_at_ms BIGINT NOT NULL DEFAULT 0,
                        created_at_ms BIGINT NOT NULL,
                        delivered_at_ms BIGINT NOT NULL DEFAULT 0
                    )""",
                    """CREATE INDEX IF NOT EXISTS smart_money_events_delivery_idx
                       ON smart_money_events (delivery_status, next_attempt_ms, event_time_ms)""",
                    """CREATE INDEX IF NOT EXISTS smart_money_events_asset_idx
                       ON smart_money_events (asset, event_time_ms)""",
                    """CREATE INDEX IF NOT EXISTS smart_money_fills_retention_idx
                       ON smart_money_fills (processed_at_ms)""",
                    """CREATE TABLE IF NOT EXISTS smart_money_assets (
                        asset TEXT PRIMARY KEY,
                        first_seen_ms BIGINT NOT NULL,
                        first_seen_baseline INTEGER NOT NULL DEFAULT 1,
                        last_activity_ms BIGINT NOT NULL DEFAULT 0,
                        updated_at_ms BIGINT NOT NULL
                    )""",
                    """CREATE TABLE IF NOT EXISTS smart_money_reports (
                        report_id TEXT PRIMARY KEY,
                        report_day TEXT NOT NULL,
                        payload_text TEXT NOT NULL,
                        delivery_status TEXT NOT NULL,
                        delivery_attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_ms BIGINT NOT NULL DEFAULT 0,
                        telegram_message_id BIGINT NOT NULL DEFAULT 0,
                        delivery_error TEXT NOT NULL DEFAULT '',
                        delivery_claimed_at_ms BIGINT NOT NULL DEFAULT 0,
                        created_at_ms BIGINT NOT NULL,
                        delivered_at_ms BIGINT NOT NULL DEFAULT 0
                    )""",
                    """CREATE TABLE IF NOT EXISTS smart_money_discovery_runs (
                        run_id TEXT PRIMARY KEY,
                        started_at_ms BIGINT NOT NULL,
                        completed_at_ms BIGINT NOT NULL DEFAULT 0,
                        status TEXT NOT NULL,
                        leaderboard_sha256 TEXT NOT NULL DEFAULT '',
                        vaults_sha256 TEXT NOT NULL DEFAULT '',
                        source_candidate_count INTEGER NOT NULL DEFAULT 0,
                        candidate_count INTEGER NOT NULL DEFAULT 0,
                        verified_count INTEGER NOT NULL DEFAULT 0,
                        eligible_count INTEGER NOT NULL DEFAULT 0,
                        selected_count INTEGER NOT NULL DEFAULT 0,
                        summary_json TEXT NOT NULL DEFAULT '{}',
                        created_at_ms BIGINT NOT NULL
                    )""",
                    """CREATE TABLE IF NOT EXISTS smart_money_discovery_candidates (
                        run_id TEXT NOT NULL,
                        wallet TEXT NOT NULL,
                        source_score TEXT NOT NULL DEFAULT '0',
                        verification_status TEXT NOT NULL,
                        selected INTEGER NOT NULL DEFAULT 0,
                        selection_tier TEXT NOT NULL DEFAULT '',
                        selection_reason TEXT NOT NULL DEFAULT '',
                        metrics_json TEXT NOT NULL DEFAULT '{}',
                        analytics_state_json TEXT NOT NULL DEFAULT '{}',
                        evidence_json TEXT NOT NULL DEFAULT '{}',
                        created_at_ms BIGINT NOT NULL,
                        PRIMARY KEY (run_id, wallet)
                    )""",
                    """CREATE INDEX IF NOT EXISTS smart_money_discovery_completed_idx
                       ON smart_money_discovery_runs (completed_at_ms)""",
                    """CREATE TABLE IF NOT EXISTS smart_money_leases (
                        lease_name TEXT PRIMARY KEY,
                        owner_id TEXT NOT NULL,
                        expires_at_ms BIGINT NOT NULL,
                        updated_at_ms BIGINT NOT NULL
                    )""",
                    """CREATE TABLE IF NOT EXISTS smart_money_aggregate_trades (
                        trade_id TEXT PRIMARY KEY,
                        asset TEXT NOT NULL,
                        market TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        status TEXT NOT NULL,
                        cohort_signature TEXT NOT NULL,
                        wallets_json TEXT NOT NULL,
                        position_ids_json TEXT NOT NULL,
                        entries_json TEXT NOT NULL,
                        tier_counts_json TEXT NOT NULL DEFAULT '{}',
                        total_notional_usd TEXT NOT NULL DEFAULT '0',
                        average_entry TEXT NOT NULL DEFAULT '0',
                        entry_low TEXT NOT NULL,
                        entry_high TEXT NOT NULL,
                        planned_entry TEXT NOT NULL,
                        first_entry_anchor TEXT NOT NULL,
                        first_entry_ms BIGINT NOT NULL,
                        trigger_timeframe TEXT NOT NULL,
                        pattern_name TEXT NOT NULL,
                        stop_price TEXT NOT NULL,
                        targets_json TEXT NOT NULL,
                        candidate_json TEXT NOT NULL,
                        ladder_json TEXT NOT NULL,
                        last_candle_ms BIGINT NOT NULL DEFAULT 0,
                        last_event_check_ms BIGINT NOT NULL DEFAULT 0,
                        root_text_message_id BIGINT NOT NULL DEFAULT 0,
                        exit_reason TEXT NOT NULL DEFAULT '',
                        exit_price TEXT NOT NULL DEFAULT '',
                        exit_time_ms BIGINT NOT NULL DEFAULT 0,
                        created_at_ms BIGINT NOT NULL,
                        updated_at_ms BIGINT NOT NULL
                    )""",
                    """CREATE INDEX IF NOT EXISTS smart_money_aggregate_trades_state_idx
                       ON smart_money_aggregate_trades (asset, market, direction, status)""",
                    """CREATE UNIQUE INDEX IF NOT EXISTS smart_money_aggregate_active_idx
                       ON smart_money_aggregate_trades (asset, market, direction)
                       WHERE status IN ('OPEN','EXITED_WAITING_COHORT_FLAT')""",
                    """CREATE TABLE IF NOT EXISTS smart_money_aggregate_outbox (
                        outbox_id TEXT PRIMARY KEY,
                        kind TEXT NOT NULL,
                        destination TEXT NOT NULL DEFAULT 'PRIMARY',
                        trade_id TEXT NOT NULL DEFAULT '',
                        asset TEXT NOT NULL DEFAULT '',
                        market TEXT NOT NULL DEFAULT '',
                        direction TEXT NOT NULL DEFAULT '',
                        window_start_ms BIGINT NOT NULL,
                        reply_to_message_id BIGINT NOT NULL DEFAULT 0,
                        payload_text TEXT NOT NULL,
                        payload_json TEXT NOT NULL DEFAULT '{}',
                        chart_bytes BLOB,
                        chart_required INTEGER NOT NULL DEFAULT 0,
                        chart_generated INTEGER NOT NULL DEFAULT 0,
                        text_sent INTEGER NOT NULL DEFAULT 0,
                        text_message_id BIGINT NOT NULL DEFAULT 0,
                        chart_sent INTEGER NOT NULL DEFAULT 1,
                        chart_message_id BIGINT NOT NULL DEFAULT 0,
                        delivery_status TEXT NOT NULL DEFAULT 'PENDING',
                        delivery_attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_ms BIGINT NOT NULL DEFAULT 0,
                        delivery_claimed_at_ms BIGINT NOT NULL DEFAULT 0,
                        delivery_error TEXT NOT NULL DEFAULT '',
                        created_at_ms BIGINT NOT NULL,
                        delivered_at_ms BIGINT NOT NULL DEFAULT 0,
                        UNIQUE(kind, asset, market, direction, window_start_ms)
                    )""",
                    """CREATE INDEX IF NOT EXISTS smart_money_aggregate_outbox_delivery_idx
                       ON smart_money_aggregate_outbox
                       (delivery_status, next_attempt_ms, window_start_ms)""",
                    """CREATE INDEX IF NOT EXISTS smart_money_aggregate_outbox_trade_idx
                       ON smart_money_aggregate_outbox (trade_id, kind)""",
                    """CREATE INDEX IF NOT EXISTS smart_money_aggregate_outbox_retention_idx
                       ON smart_money_aggregate_outbox (delivery_status, created_at_ms)""",
                    """CREATE TABLE IF NOT EXISTS smart_money_chart_budgets (
                        asset TEXT NOT NULL,
                        window_start_ms BIGINT NOT NULL,
                        chart_count INTEGER NOT NULL DEFAULT 0,
                        updated_at_ms BIGINT NOT NULL,
                        PRIMARY KEY (asset, window_start_ms)
                    )""",
                ]
                for statement in statements:
                    db.execute(statement)
                # CREATE TABLE IF NOT EXISTS cannot upgrade an earlier Radar
                # draft. Keep every known additive delta explicit for both
                # production PostgreSQL and local SQLite recovery stores.
                additive_columns = {
                    "analytics_state_json": "TEXT NOT NULL DEFAULT '{}'",
                    "selection_tier": "TEXT NOT NULL DEFAULT ''",
                    "selection_reason": "TEXT NOT NULL DEFAULT ''",
                }
                for table in (
                        "smart_money_wallets",
                        "smart_money_discovery_candidates"):
                    columns = {
                        str(row["name"]) for row in
                        db.execute(f"PRAGMA table_info({table})").fetchall()
                    }
                    for column, definition in additive_columns.items():
                        if column not in columns:
                            db.execute(
                                f"ALTER TABLE {table} ADD COLUMN "
                                f"{column} {definition}")
            self._schema_ready = True

    def upsert_wallet(self, wallet: str, *, selected: bool = True,
                      live_enabled: bool = False, rank: int = 0,
                      metrics: WalletMetrics | None = None,
                      analytics_state: Mapping[str, Any] | None = None,
                      selection_tier: str = "", selection_reason: str = "",
                      data_status: str | None = None) -> None:
        self.init_schema()
        address = normalize_wallet(wallet)
        now = _now_ms()
        metrics_blob = json.dumps(
            metrics.to_dict() if metrics else {}, ensure_ascii=False, sort_keys=True)
        analytics_blob = json.dumps(
            dict(analytics_state or {}), ensure_ascii=False, sort_keys=True)
        with self._connection() as db:
            db.execute(
                """INSERT INTO smart_money_wallets
                   (wallet, selected, live_enabled, rank_value, score_value,
                    metrics_json, analytics_state_json, selection_tier,
                    selection_reason, data_status, created_at_ms, updated_at_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (wallet) DO UPDATE SET
                     selected=excluded.selected,
                     live_enabled=excluded.live_enabled,
                     rank_value=CASE WHEN excluded.rank_value > 0
                                     THEN excluded.rank_value ELSE smart_money_wallets.rank_value END,
                     score_value=CASE WHEN excluded.metrics_json <> '{}'
                                      THEN excluded.score_value ELSE smart_money_wallets.score_value END,
                     metrics_json=CASE WHEN excluded.metrics_json <> '{}'
                                       THEN excluded.metrics_json ELSE smart_money_wallets.metrics_json END,
                     analytics_state_json=CASE WHEN excluded.analytics_state_json <> '{}'
                              THEN excluded.analytics_state_json ELSE smart_money_wallets.analytics_state_json END,
                     selection_tier=CASE WHEN excluded.selection_tier <> ''
                              THEN excluded.selection_tier ELSE smart_money_wallets.selection_tier END,
                     selection_reason=CASE WHEN excluded.selection_reason <> ''
                              THEN excluded.selection_reason ELSE smart_money_wallets.selection_reason END,
                     data_status=CASE WHEN excluded.data_status <> ''
                                      THEN excluded.data_status ELSE smart_money_wallets.data_status END,
                     updated_at_ms=excluded.updated_at_ms""",
                (address, int(selected), int(live_enabled), int(rank),
                 str(metrics.score if metrics else 0.0), metrics_blob,
                 analytics_blob, str(selection_tier), str(selection_reason),
                 str(data_status or ""), now, now),
            )

    def list_wallets(self, *, selected_only: bool = True) -> list[dict[str, Any]]:
        self.init_schema()
        sql = "SELECT * FROM smart_money_wallets"
        params: tuple[Any, ...] = ()
        if selected_only:
            sql += " WHERE selected=1"
        sql += " ORDER BY CASE WHEN rank_value=0 THEN 999999 ELSE rank_value END, wallet"
        with self._connection() as db:
            rows = db.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = _row_dict(row)
            item["metrics"] = _loads(item.get("metrics_json"), {})
            item["analytics_state"] = _loads(item.get("analytics_state_json"), {})
            result.append(item)
        return result

    def get_wallet(self, wallet: str) -> dict[str, Any] | None:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM smart_money_wallets WHERE wallet=?",
                (normalize_wallet(wallet),)).fetchone()
        if row is None:
            return None
        item = _row_dict(row)
        item["metrics"] = _loads(item.get("metrics_json"), {})
        item["analytics_state"] = _loads(item.get("analytics_state_json"), {})
        return item

    def set_wallet_analytics(self, wallet: str, state: Mapping[str, Any],
                             metrics: WalletMetrics) -> None:
        self.init_schema()
        now = _now_ms()
        address = normalize_wallet(wallet)
        with self._connection() as db:
            current = db.execute(
                """SELECT rank_value, selection_tier, metrics_json
                   FROM smart_money_wallets WHERE wallet=?""",
                (address,)).fetchone()
            current_row = _row_dict(current) if current else {}
            current_rank = int(current_row.get("rank_value") or 0)
            current_tier = str(current_row.get("selection_tier") or "")
            existing_metrics = _loads(current_row.get("metrics_json"), {})
            # A point-in-time metrics refresh must not erase the last atomic
            # registry rank merely because metrics_from_state returns rank=0.
            # Incomplete/sample/freshness/performance/unsafe evidence fails
            # closed immediately. Tier B may retain only alt-identity reasons.
            # Other ranking changes remain the job of atomic tier replacement.
            eligible = selection_eligible(metrics)
            rank = (int(metrics.rank or current_rank) if eligible else 0)
            persisted = replace(metrics, rank=rank)
            db.execute(
                """UPDATE smart_money_wallets SET analytics_state_json=?,
                   metrics_json=?, score_value=?, rank_value=?,
                   data_status=?, updated_at_ms=? WHERE wallet=?""",
                (json.dumps(dict(state), ensure_ascii=False, sort_keys=True),
                 _pack_metrics_json(persisted, existing_metrics),
                 str(persisted.score), rank,
                 (("READY_" + current_tier) if eligible and current_tier
                  else "READY" if eligible else "LOW_CONFIDENCE"),
                 now, address),
            )

    def mark_baseline(self, wallet: str, *, complete: bool = True,
                      status: str = "READY", reconcile_ms: int | None = None) -> None:
        self.init_schema()
        now = _now_ms()
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_wallets SET baseline_complete=?,
                   data_status=?, last_reconcile_ms=?, updated_at_ms=? WHERE wallet=?""",
                (int(complete), str(status), int(reconcile_ms or now), now,
                 normalize_wallet(wallet)),
            )

    def get_wallet_cursor(self, wallet: str) -> tuple[int, bool]:
        """Lightweight read of fill cursor + baseline flag (skips analytics JSON)."""
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                """SELECT last_fill_time_ms, baseline_complete
                   FROM smart_money_wallets WHERE wallet=?""",
                (normalize_wallet(wallet),),
            ).fetchone()
        if row is None:
            return 0, False
        return int(row["last_fill_time_ms"] or 0), bool(row["baseline_complete"])

    def update_wallet_cursor(self, wallet: str, *, fill_time_ms: int,
                             fill_id: str, reconcile_ms: int | None = None) -> None:
        self.init_schema()
        now = _now_ms()
        rec_ms = int(reconcile_ms or 0)
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_wallets SET
                   last_fill_time_ms=CASE WHEN last_fill_time_ms < ? THEN ? ELSE last_fill_time_ms END,
                   last_fill_id=CASE WHEN last_fill_time_ms <= ? THEN ? ELSE last_fill_id END,
                   last_reconcile_ms=CASE WHEN ? > 0 THEN ? ELSE last_reconcile_ms END,
                   updated_at_ms=? WHERE wallet=?
                   AND (last_fill_time_ms < ?
                        OR (last_fill_time_ms = ? AND COALESCE(last_fill_id, '') != ?)
                        OR (? > 0 AND last_reconcile_ms != ?))""",
                (fill_time_ms, fill_time_ms, fill_time_ms, fill_id,
                 rec_ms, rec_ms, now, normalize_wallet(wallet),
                 fill_time_ms, fill_time_ms, fill_id, rec_ms, rec_ms),
            )

    def update_funding_cursor(self, wallet: str, time_ms: int) -> None:
        self.init_schema()
        t_ms = int(time_ms)
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_wallets SET
                   last_funding_time_ms=CASE WHEN last_funding_time_ms < ?
                       THEN ? ELSE last_funding_time_ms END,
                   updated_at_ms=? WHERE wallet=? AND last_funding_time_ms < ?""",
                (t_ms, t_ms, _now_ms(), normalize_wallet(wallet), t_ms),
            )

    def replace_ranks(self, ranked: Iterable[WalletMetrics]) -> None:
        self.init_schema()
        now = _now_ms()
        rows = list(ranked)
        with self._connection() as db:
            db.execute(
                "UPDATE smart_money_wallets SET rank_value=0, updated_at_ms=?",
                (now,))
            for item in rows:
                db.execute(
                    """UPDATE smart_money_wallets SET rank_value=?, score_value=?,
                       metrics_json=?, data_status='READY', updated_at_ms=? WHERE wallet=?""",
                    (int(item.rank), str(item.score),
                     json.dumps(item.to_dict(), ensure_ascii=False, sort_keys=True),
                     now, item.wallet),
                )

    def replace_tiered_ranks(self,
                             decisions: Iterable[SelectionDecision]) -> None:
        self.init_schema()
        now = _now_ms()
        rows = list(decisions)
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_wallets SET rank_value=0,
                   selection_tier='', selection_reason='', updated_at_ms=?""",
                (now,))
            for decision in rows:
                item = decision.metrics
                prev_row = db.execute(
                    "SELECT metrics_json FROM smart_money_wallets WHERE wallet=?",
                    (item.wallet,)).fetchone()
                prev_metrics = _loads(
                    (_row_dict(prev_row) if prev_row else {}).get("metrics_json"), {})
                db.execute(
                    """UPDATE smart_money_wallets SET rank_value=?, score_value=?,
                       metrics_json=?, selection_tier=?, selection_reason=?,
                       data_status=?, updated_at_ms=? WHERE wallet=?""",
                    (int(item.rank), str(item.score),
                     _pack_metrics_json(item, prev_metrics),
                     str(decision.tier), str(decision.reason),
                     "READY_" + str(decision.tier), now, item.wallet),
                )

    def set_live_wallets(self, wallets: Iterable[str]) -> None:
        self.init_schema()
        addresses = [normalize_wallet(item) for item in wallets]
        now = _now_ms()
        with self._connection() as db:
            db.execute("UPDATE smart_money_wallets SET live_enabled=0, updated_at_ms=?",
                       (now,))
            for address in addresses:
                db.execute(
                    "UPDATE smart_money_wallets SET live_enabled=1, updated_at_ms=? WHERE wallet=?",
                    (now, address))

    def discovery_priors(self, wallets: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Latest persisted official verification state for incremental refresh."""
        self.init_schema()
        output: dict[str, dict[str, Any]] = {}
        with self._connection() as db:
            for raw in dict.fromkeys(wallets):
                address = normalize_wallet(raw)
                row = db.execute(
                    """SELECT c.metrics_json, c.analytics_state_json,
                              c.evidence_json, c.created_at_ms,
                              r.completed_at_ms
                       FROM smart_money_discovery_candidates c
                       JOIN smart_money_discovery_runs r ON r.run_id=c.run_id
                       WHERE c.wallet=?
                         AND c.verification_status <> 'API_ERROR'
                         AND r.status IN ('COMPLETE','COMPLETE_NO_SELECTION')
                       ORDER BY r.completed_at_ms DESC LIMIT 1""",
                    (address,)).fetchone()
                if row is None:
                    continue
                item = _row_dict(row)
                output[address] = {
                    "metrics": _loads(item.get("metrics_json"), {}),
                    "analytics_state": _loads(
                        item.get("analytics_state_json"), {}),
                    "evidence": _loads(item.get("evidence_json"), {}),
                    "verified_at_ms": int(
                        item.get("completed_at_ms")
                        or item.get("created_at_ms") or 0),
                }
        return output

    def recent_verified_candidates(self, *, now_ms: int | None = None,
                                   max_age_days: int = 7) -> list[Any]:
        """Latest fresh verification per wallet for cross-cohort ranking."""
        from smart_money.discovery import CandidateHint, VerifiedWallet

        self.init_schema()
        cutoff = int(now_ms or _now_ms()) - max(1, int(max_age_days)) * 86_400_000
        with self._connection() as db:
            rows = db.execute(
                """SELECT c.wallet, c.source_score, c.metrics_json,
                          c.analytics_state_json, c.evidence_json,
                          r.completed_at_ms
                   FROM smart_money_discovery_candidates c
                   JOIN smart_money_discovery_runs r ON r.run_id=c.run_id
                   WHERE r.status IN ('COMPLETE','COMPLETE_NO_SELECTION')
                     AND r.completed_at_ms >= ?
                     AND c.metrics_json <> '{}'
                     AND c.verification_status <> 'API_ERROR'
                   ORDER BY r.completed_at_ms DESC, c.wallet""",
                (cutoff,)).fetchall()
        output = []
        seen: set[str] = set()
        for raw in rows:
            row = _row_dict(raw)
            wallet = normalize_wallet(str(row.get("wallet") or ""))
            if wallet in seen:
                continue
            seen.add(wallet)
            metrics_data = _loads(row.get("metrics_json"), {})
            if not metrics_data:
                continue
            output.append(VerifiedWallet(
                wallet=wallet,
                metrics=WalletMetrics.from_dict(metrics_data),
                analytics_state=_loads(row.get("analytics_state_json"), {}),
                evidence=_loads(row.get("evidence_json"), {}),
                source_hint=CandidateHint(
                    wallet, float(row.get("source_score") or 0.0)),
            ))
        return output

    def completed_discovery_count(self) -> int:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                """SELECT COUNT(*) AS total FROM smart_money_discovery_runs
                   WHERE status IN ('COMPLETE','COMPLETE_NO_SELECTION')""").fetchone()
        return int((_row_dict(row) if row else {}).get("total") or 0)

    def commit_discovery_run(self, run, *, pinned_wallets: Iterable[str] = ()) -> bool:
        """Persist all evidence, then atomically replace a non-empty registry."""
        self.init_schema()
        summary = dict(run.summary())
        now = _now_ms()
        pinned = [normalize_wallet(item) for item in pinned_wallets]
        selected_rows = list(getattr(run, "selected", ()) or ())
        selected_addresses = list(dict.fromkeys(
            pinned + [normalize_wallet(item.wallet) for item in selected_rows]))
        selected_set = set(selected_addresses)
        verified = list(getattr(run, "verified", ()) or ())
        with self._connection() as db:
            db.execute(
                """INSERT INTO smart_money_discovery_runs
                   (run_id, started_at_ms, completed_at_ms, status,
                    leaderboard_sha256, vaults_sha256, source_candidate_count,
                    candidate_count, verified_count, eligible_count,
                    selected_count, summary_json, created_at_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (run_id) DO NOTHING""",
                (str(run.run_id), int(run.started_at_ms),
                 int(run.completed_at_ms or now),
                 "COMPLETE" if selected_rows else "COMPLETE_NO_SELECTION",
                 str(run.leaderboard_sha256), str(run.vaults_sha256),
                 int(run.source_candidate_count), int(run.candidate_count),
                 len(verified), sum(bool(item.eligible) for item in verified),
                 len(selected_addresses),
                 json.dumps(summary, ensure_ascii=False, sort_keys=True), now),
            )
            for item in verified:
                db.execute(
                    """INSERT INTO smart_money_discovery_candidates
                       (run_id, wallet, source_score, verification_status,
                        selected, selection_tier, selection_reason,
                        metrics_json, analytics_state_json,
                        evidence_json, created_at_ms)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (run_id, wallet) DO NOTHING""",
                    (str(run.run_id), normalize_wallet(item.wallet),
                     str(item.source_hint.source_score),
                     (("ELIGIBLE_" + item.selection_tier)
                      if item.selection_tier else
                      "ELIGIBLE_NOT_SELECTED" if item.eligible else
                      (item.metrics.low_confidence_reason or "PERFORMANCE_FILTERED")),
                     int(normalize_wallet(item.wallet) in selected_set),
                     str(item.selection_tier), str(item.selection_reason),
                     json.dumps(item.metrics.to_dict(), ensure_ascii=False,
                                sort_keys=True),
                     json.dumps(dict(item.analytics_state), ensure_ascii=False,
                                sort_keys=True),
                     json.dumps(dict(item.evidence), ensure_ascii=False,
                                sort_keys=True), now),
                )
            verified_wallets = {
                normalize_wallet(item.wallet) for item in verified}
            for screen in list(getattr(run, "screened", ()) or ()):
                if bool(screen.get("passed")):
                    continue
                try:
                    address = normalize_wallet(str(screen.get("wallet") or ""))
                except ValueError:
                    continue
                if address in verified_wallets:
                    continue
                db.execute(
                    """INSERT INTO smart_money_discovery_candidates
                       (run_id, wallet, source_score, verification_status,
                        selected, metrics_json, analytics_state_json,
                        evidence_json, created_at_ms)
                       VALUES (?, ?, ?, 'SCREEN_REJECTED', 0, '{}', '{}', ?, ?)
                       ON CONFLICT (run_id, wallet) DO NOTHING""",
                    (str(run.run_id), address,
                     str(screen.get("source_score") or "0"),
                     json.dumps({
                         "candidate_screen": dict(screen.get("evidence") or {}),
                         "candidate_source_only": True,
                     }, ensure_ascii=False, sort_keys=True), now),
                )
            for failure in list(getattr(run, "failures", ()) or ()):
                try:
                    address = normalize_wallet(str(failure.get("wallet") or ""))
                except ValueError:
                    continue
                db.execute(
                    """INSERT INTO smart_money_discovery_candidates
                       (run_id, wallet, source_score, verification_status,
                        selected, metrics_json, analytics_state_json,
                        evidence_json, created_at_ms)
                       VALUES (?, ?, ?, 'API_ERROR', 0, '{}', '{}', ?, ?)
                       ON CONFLICT (run_id, wallet) DO NOTHING""",
                    (str(run.run_id), address,
                     str(failure.get("source_score") or "0"),
                     json.dumps({
                         "metrics_source": "DOCUMENTED_HYPERLIQUID_INFO_API",
                         "failure_stage": str(
                             failure.get("status") or "API_ERROR")[:80],
                         "error": str(failure.get("error") or "")[:300],
                     }, ensure_ascii=False, sort_keys=True), now),
                )
            # A source/API outage can record an audit run but may never empty a
            # healthy prior registry.  Replacement occurs only after at least
            # one wallet passed complete official verification.
            if selected_rows:
                db.execute(
                    """UPDATE smart_money_wallets SET selected=0,
                       live_enabled=0, rank_value=0, selection_tier='',
                       selection_reason='', updated_at_ms=?""", (now,))
                for item in selected_rows:
                    metrics = item.metrics
                    address = normalize_wallet(item.wallet)
                    incoming_state = dict(item.analytics_state)
                    current = db.execute(
                        """SELECT analytics_state_json, metrics_json
                           FROM smart_money_wallets WHERE wallet=?""",
                        (address,)).fetchone()
                    current_row = _row_dict(current) if current else {}
                    current_state = _loads(
                        current_row.get("analytics_state_json"), {})
                    # Discovery is computed outside this short transaction. If
                    # live processing advanced farther in the meantime, retain
                    # that newer aggregate; otherwise complete official
                    # discovery may repair an older fail-closed state.
                    preserve_newer = bool(
                        int(current_state.get("last_fill_time_ms") or 0)
                        > int(incoming_state.get("last_fill_time_ms") or 0))
                    persisted_state = current_state if preserve_newer else incoming_state
                    persisted_metrics = metrics
                    if preserve_newer and (
                            not bool(current_state.get("data_complete", True))
                            or bool(current_state.get("permanent_incomplete", False))):
                        current_metrics = _loads(current_row.get("metrics_json"), {})
                        if current_metrics:
                            persisted_metrics = replace(
                                WalletMetrics.from_dict(current_metrics), rank=0)
                    db.execute(
                        """INSERT INTO smart_money_wallets
                           (wallet, selected, live_enabled, rank_value,
                            score_value, metrics_json, analytics_state_json,
                            selection_tier, selection_reason,
                            baseline_complete, data_status, last_fill_time_ms,
                            last_funding_time_ms, created_at_ms, updated_at_ms)
                           VALUES (?, 1, 0, ?, ?, ?, ?, ?, ?, 0,
                                   ?, ?, ?, ?, ?)
                           ON CONFLICT (wallet) DO UPDATE SET
                             selected=1, rank_value=excluded.rank_value,
                             score_value=excluded.score_value,
                             metrics_json=excluded.metrics_json,
                             analytics_state_json=excluded.analytics_state_json,
                             selection_tier=excluded.selection_tier,
                             selection_reason=excluded.selection_reason,
                             data_status=excluded.data_status,
                             updated_at_ms=excluded.updated_at_ms""",
                        (address, int(persisted_metrics.rank),
                         str(persisted_metrics.score),
                         _pack_metrics_json(
                             persisted_metrics,
                             _loads(current_row.get("metrics_json"), {})),
                         json.dumps(persisted_state, ensure_ascii=False,
                                    sort_keys=True),
                         str(item.selection_tier), str(item.selection_reason),
                         "DISCOVERY_VERIFIED_" + str(item.selection_tier),
                         int(item.analytics_state.get("last_fill_time_ms") or 0),
                         int(item.analytics_state.get("funding_last_time_ms") or 0),
                         now, now),
                    )
                for address in pinned:
                    db.execute(
                        """INSERT INTO smart_money_wallets
                           (wallet, selected, created_at_ms, updated_at_ms)
                           VALUES (?, 1, ?, ?)
                           ON CONFLICT (wallet) DO UPDATE SET
                             selected=1, updated_at_ms=excluded.updated_at_ms""",
                        (address, now, now),
                    )
        return bool(selected_rows)

    def record_discovery_failure(self, *, run_id: str, started_at_ms: int,
                                 error: str) -> None:
        self.init_schema()
        completed = _now_ms()
        summary = {
            "run_id": str(run_id),
            "started_at_ms": int(started_at_ms),
            "completed_at_ms": completed,
            "error": str(error)[:500],
        }
        with self._connection() as db:
            db.execute(
                """INSERT INTO smart_money_discovery_runs
                   (run_id, started_at_ms, completed_at_ms, status,
                    leaderboard_sha256, vaults_sha256, source_candidate_count,
                    candidate_count, verified_count, eligible_count,
                    selected_count, summary_json, created_at_ms)
                   VALUES (?, ?, ?, 'FAILED', '', '', 0, 0, 0, 0, 0, ?, ?)
                   ON CONFLICT (run_id) DO NOTHING""",
                (str(run_id), int(started_at_ms), completed,
                 json.dumps(summary, ensure_ascii=False, sort_keys=True),
                 completed),
            )

    def last_discovery_completed_ms(self) -> int:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                """SELECT MAX(completed_at_ms) AS stamp
                   FROM smart_money_discovery_runs
                   WHERE status IN ('COMPLETE','COMPLETE_NO_SELECTION')"""
            ).fetchone()
        return int((_row_dict(row) if row else {}).get("stamp") or 0)

    def upsert_asset_history(self, asset: str, *, first_seen_ms: int,
                             last_activity_ms: int,
                             baseline: bool = True) -> None:
        self.init_schema()
        now = _now_ms()
        with self._connection() as db:
            db.execute(
                """INSERT INTO smart_money_assets
                   (asset, first_seen_ms, first_seen_baseline, last_activity_ms, updated_at_ms)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (asset) DO UPDATE SET
                     first_seen_ms=CASE WHEN smart_money_assets.first_seen_ms=0
                         OR smart_money_assets.first_seen_ms > excluded.first_seen_ms
                         THEN excluded.first_seen_ms ELSE smart_money_assets.first_seen_ms END,
                     last_activity_ms=CASE WHEN smart_money_assets.last_activity_ms < excluded.last_activity_ms
                         THEN excluded.last_activity_ms ELSE smart_money_assets.last_activity_ms END,
                     updated_at_ms=excluded.updated_at_ms""",
                (str(asset), int(first_seen_ms), int(bool(baseline)),
                 int(last_activity_ms), now),
            )

    def list_wallet_summaries(self, *, selected_only: bool = True
                              ) -> list[dict[str, Any]]:
        """Lightweight wallet query omitting large ``analytics_state_json`` blobs."""
        self.init_schema()
        sql = (
            "SELECT wallet, selected, live_enabled, rank_value, "
            "selection_tier, baseline_complete, last_fill_time_ms, metrics_json "
            "FROM smart_money_wallets"
        )
        if selected_only:
            sql += " WHERE selected=1"
        sql += " ORDER BY CASE WHEN rank_value>0 THEN 0 ELSE 1 END, rank_value, wallet"
        with self._connection() as db:
            rows = db.execute(sql).fetchall()
        output: list[dict[str, Any]] = []
        for raw in rows:
            row = _row_dict(raw)
            row["metrics"] = _loads(row.get("metrics_json"), {})
            output.append(row)
        return output

    def create_aggregate_trade(self, trade: Mapping[str, Any]) -> bool:
        """Insert one immutable cohort snapshot; active side is unique per market."""
        self.init_schema()
        row = dict(trade or {})
        now = int(row.get("created_at_ms") or _now_ms())
        def pack(key, default):
            value = row.get(key, default)
            if isinstance(value, str):
                return value
            return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        values = (
            str(row.get("trade_id") or ""), str(row.get("asset") or ""),
            str(row.get("market") or "PERP").upper(),
            str(row.get("direction") or "").upper(),
            str(row.get("status") or "OPEN").upper(),
            str(row.get("cohort_signature") or ""),
            pack("wallets_json", row.get("wallets") or []),
            pack("position_ids_json", row.get("position_ids") or []),
            pack("entries_json", row.get("entries") or []),
            pack("tier_counts_json", row.get("tier_counts") or {}),
            str(row.get("total_notional_usd") or "0"),
            str(row.get("average_entry") or row.get("planned_entry") or "0"),
            str(row.get("entry_low") or "0"), str(row.get("entry_high") or "0"),
            str(row.get("planned_entry") or "0"),
            str(row.get("first_entry_anchor") or "0"),
            int(row.get("first_entry_ms") or 0),
            str(row.get("trigger_timeframe") or ""),
            str(row.get("pattern_name") or "ALBROX"),
            str(row.get("stop_price") or "0"),
            pack("targets_json", row.get("targets") or []),
            pack("candidate_json", row.get("candidate") or {}),
            pack("ladder_json", row.get("ladder") or {}),
            int(row.get("last_candle_ms") or 0),
            int(row.get("last_event_check_ms") or 0),
            int(row.get("root_text_message_id") or 0),
            str(row.get("exit_reason") or ""), str(row.get("exit_price") or ""),
            int(row.get("exit_time_ms") or 0), now,
            int(row.get("updated_at_ms") or now),
        )
        with self._connection() as db:
            cursor = db.execute(
                """INSERT INTO smart_money_aggregate_trades (
                    trade_id,asset,market,direction,status,cohort_signature,
                    wallets_json,position_ids_json,entries_json,tier_counts_json,
                    total_notional_usd,average_entry,entry_low,entry_high,
                    planned_entry,first_entry_anchor,first_entry_ms,trigger_timeframe,
                    pattern_name,stop_price,targets_json,candidate_json,ladder_json,
                    last_candle_ms,last_event_check_ms,root_text_message_id,
                    exit_reason,exit_price,exit_time_ms,created_at_ms,updated_at_ms
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT DO NOTHING""", values)
            return _rowcount(cursor) > 0

    def get_aggregate_trade(self, trade_id: str) -> dict[str, Any] | None:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM smart_money_aggregate_trades WHERE trade_id=?",
                (str(trade_id),)).fetchone()
        return _aggregate_trade_dict(_row_dict(row)) if row is not None else None

    def list_aggregate_trades(self, *, statuses: Iterable[str] = (
            "OPEN", "EXITED_WAITING_COHORT_FLAT"), asset: str = "",
            market: str = "") -> list[dict[str, Any]]:
        self.init_schema()
        allowed = [str(value).upper() for value in statuses]
        if not allowed:
            return []
        clauses = ["status IN (" + ",".join("?" for _ in allowed) + ")"]
        params: list[Any] = list(allowed)
        if asset:
            clauses.append("asset=?")
            params.append(str(asset))
        if market:
            clauses.append("market=?")
            params.append(str(market).upper())
        with self._connection() as db:
            rows = db.execute(
                "SELECT * FROM smart_money_aggregate_trades WHERE "
                + " AND ".join(clauses) + " ORDER BY created_at_ms,trade_id",
                tuple(params)).fetchall()
        return [_aggregate_trade_dict(_row_dict(row)) for row in rows]

    def update_aggregate_trade(self, trade_id: str, **changes) -> bool:
        """Persist one lifecycle transition using an explicit field allowlist."""
        self.init_schema()
        mapping = {
            "status": "status", "ladder": "ladder_json",
            "direction": "direction",
            "planned_entry": "planned_entry",
            "stop_price": "stop_price",
            "targets": "targets_json",
            "candidate": "candidate_json",
            "last_candle_ms": "last_candle_ms",
            "last_event_check_ms": "last_event_check_ms",
            "root_text_message_id": "root_text_message_id",
            "exit_reason": "exit_reason",
            "exit_price": "exit_price", "exit_time_ms": "exit_time_ms",
        }
        values = []
        assignments = []
        for key, value in changes.items():
            column = mapping.get(key)
            if not column:
                raise ValueError(f"unsupported aggregate-trade field: {key}")
            if key in {"ladder", "candidate"}:
                value = json.dumps(value or {}, ensure_ascii=False,
                                   sort_keys=True, default=str)
            elif key == "targets":
                value = json.dumps(list(value or ()), ensure_ascii=False,
                                   default=str)
            elif key in {"status", "direction", "exit_reason"}:
                value = str(value or "").upper() if key in {"status", "direction"} else str(value or "")
            elif key in {"exit_price", "planned_entry", "stop_price"}:
                value = "" if value is None else str(value)
            else:
                value = int(value or 0)
            assignments.append(f"{column}=?")
            values.append(value)
        if not assignments:
            return False
        assignments.append("updated_at_ms=?")
        values.extend((_now_ms(), str(trade_id)))
        with self._connection() as db:
            cursor = db.execute(
                "UPDATE smart_money_aggregate_trades SET " + ",".join(assignments)
                + " WHERE trade_id=?", tuple(values))
            return _rowcount(cursor) > 0

    def create_aggregate_outbox(self, *, kind: str, trade_id: str = "",
                                asset: str = "", market: str = "",
                                direction: str = "", window_start_ms: int,
                                payload_text: str, payload: Mapping[str, Any] | None = None,
                                destination: str = "PRIMARY",
                                reply_to_message_id: int = 0,
                                initial_status: str = "PENDING",
                                now_ms: int | None = None) -> tuple[bool, str]:
        """Idempotently reserve a single aggregate/activity message per key."""
        self.init_schema()
        k = str(kind or "AGGREGATE").upper()
        dest = str(destination or "PRIMARY").upper()
        status = str(initial_status or "PENDING").upper()
        if status not in {"PENDING", "PREPARING"}:
            status = "PENDING"
        a = str(asset or "").strip()
        m = str(market or "").upper()
        d = str(direction or "").upper()
        window = int(window_start_ms)
        identity = "|".join((k, a, m, d, str(window)))
        outbox_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
        now = int(now_ms or _now_ms())
        payload_text = str(payload_text or "")[:4096]
        payload_json = json.dumps(dict(payload or {}), ensure_ascii=False,
                                  sort_keys=True, default=str)
        with self._connection() as db:
            cursor = db.execute(
                """INSERT INTO smart_money_aggregate_outbox
                   (outbox_id,kind,destination,trade_id,asset,market,direction,
                    window_start_ms,reply_to_message_id,payload_text,payload_json,
                    delivery_status,created_at_ms)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                (outbox_id, k, dest, str(trade_id or ""), a, m, d, window,
                 int(reply_to_message_id or 0), payload_text, payload_json,
                 status, now))
            return _rowcount(cursor) > 0, outbox_id

    def has_aggregate_outbox(self, *, kind: str, asset: str = "",
                             market: str = "", direction: str = "",
                             window_start_ms: int) -> bool:
        """Fast existence check avoiding unnecessary event-table scans."""
        self.init_schema()
        identity = "|".join((
            str(kind or "AGGREGATE").upper(),
            str(asset or "").strip(),
            str(market or "").upper(),
            str(direction or "").upper(),
            str(int(window_start_ms)),
        ))
        outbox_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
        with self._connection() as db:
            row = db.execute(
                "SELECT 1 AS ok FROM smart_money_aggregate_outbox WHERE outbox_id=?",
                (outbox_id,)).fetchone()
        return row is not None

    def release_aggregate_outbox(self, outbox_id: str) -> bool:
        """Move a row from ``PREPARING`` to ``PENDING`` once chart prep finishes."""
        self.init_schema()
        with self._connection() as db:
            cursor = db.execute(
                """UPDATE smart_money_aggregate_outbox
                   SET delivery_status='PENDING'
                   WHERE outbox_id=? AND delivery_status='PREPARING'""",
                (str(outbox_id),))
            return _rowcount(cursor) > 0

    def reserve_chart_slot(self, asset: str, window_start_ms: int,
                           *, maximum: int = 2) -> bool:
        """Atomic persistent per-symbol/per-two-hour chart creation budget."""
        self.init_schema()
        now = _now_ms()
        with self._connection() as db:
            cursor = db.execute(
                """INSERT INTO smart_money_chart_budgets
                   (asset,window_start_ms,chart_count,updated_at_ms)
                   VALUES (?,?,1,?)
                   ON CONFLICT(asset,window_start_ms) DO UPDATE SET
                     chart_count=smart_money_chart_budgets.chart_count+1,
                     updated_at_ms=excluded.updated_at_ms
                   WHERE smart_money_chart_budgets.chart_count < ?""",
                (str(asset), int(window_start_ms), now, max(0, int(maximum))))
            return _rowcount(cursor) > 0

    def prepare_aggregate_chart(self, outbox_id: str) -> bool:
        """Claim the one allowed render attempt before touching VIVA renderer."""
        self.init_schema()
        with self._connection() as db:
            cursor = db.execute(
                """UPDATE smart_money_aggregate_outbox
                   SET chart_required=1,chart_generated=1,chart_sent=0,chart_bytes=NULL
                   WHERE outbox_id=? AND chart_generated=0
                     AND delivery_status IN ('PREPARING','PENDING','RETRY')""",
                (str(outbox_id),))
            return _rowcount(cursor) > 0

    def save_aggregate_chart(self, outbox_id: str, chart_bytes: bytes) -> bool:
        self.init_schema()
        data = bytes(chart_bytes or b"")
        if not data:
            return False
        with self._connection() as db:
            cursor = db.execute(
                """UPDATE smart_money_aggregate_outbox SET chart_bytes=?
                   WHERE outbox_id=? AND chart_required=1 AND chart_generated=1
                     AND chart_sent=0""", (data, str(outbox_id)))
            return _rowcount(cursor) > 0

    def disable_aggregate_chart(self, outbox_id: str, *, error: str = "") -> None:
        self.init_schema()
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_aggregate_outbox
                   SET chart_required=0,chart_sent=1,chart_bytes=NULL,
                       delivery_error=? WHERE outbox_id=?""",
                (str(error or "")[:300], str(outbox_id)))

    def get_aggregate_outbox(self, outbox_id: str) -> dict[str, Any] | None:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM smart_money_aggregate_outbox WHERE outbox_id=?",
                (str(outbox_id),)).fetchone()
        return _aggregate_outbox_dict(_row_dict(row)) if row is not None else None

    def claim_next_aggregate_outbox(self, *, now_ms: int | None = None
                                    ) -> dict[str, Any] | None:
        self.init_schema()
        now = int(now_ms or _now_ms())
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_aggregate_outbox
                   SET delivery_status='PENDING',chart_required=0,chart_sent=1,
                       chart_bytes=NULL,delivery_error='STALE_CHART_PREP'
                   WHERE delivery_status='PREPARING' AND created_at_ms < ?""",
                (now - 120_000,))
            db.execute(
                """UPDATE smart_money_aggregate_outbox
                   SET delivery_status='RETRY',next_attempt_ms=?,
                       delivery_error='STALE_DELIVERY_CLAIM',delivery_claimed_at_ms=0
                   WHERE delivery_status='SENDING' AND delivery_claimed_at_ms < ?""",
                (now, now - 120_000))
            row = db.execute(
                """SELECT o.* FROM smart_money_aggregate_outbox o
                   WHERE o.delivery_status IN ('PENDING','RETRY')
                     AND o.next_attempt_ms<=?
                     AND NOT (
                         o.kind IN ('SYMBOL_ACTIVITY','AGGREGATE_TP1','AGGREGATE_TP2','AGGREGATE_EXIT')
                         AND o.trade_id <> ''
                         AND EXISTS (
                             SELECT 1 FROM smart_money_aggregate_outbox r
                             WHERE r.trade_id=o.trade_id AND r.kind='AGGREGATE'
                               AND r.delivery_status IN ('PREPARING','PENDING','RETRY','SENDING')
                         )
                     )
                   ORDER BY CASE WHEN o.kind='AGGREGATE' THEN 0 ELSE 1 END,
                            o.created_at_ms, o.window_start_ms
                   LIMIT 1""",
                (now,)).fetchone()
            if row is None:
                return None
            item = _row_dict(row)
            cursor = db.execute(
                """UPDATE smart_money_aggregate_outbox SET
                       delivery_status='SENDING',delivery_attempts=delivery_attempts+1,
                       delivery_claimed_at_ms=?
                   WHERE outbox_id=? AND delivery_status IN ('PENDING','RETRY')""",
                (now, item.get("outbox_id")))
            if _rowcount(cursor) <= 0:
                return None
            item["delivery_attempts"] = int(item.get("delivery_attempts") or 0) + 1
            item["delivery_status"] = "SENDING"
        return _aggregate_outbox_dict(item)

    def mark_aggregate_text_sent(self, outbox_id: str, message_id: int) -> None:
        self.init_schema()
        msg_id = int(message_id)
        with self._connection() as db:
            row = db.execute(
                "SELECT kind, trade_id FROM smart_money_aggregate_outbox WHERE outbox_id=?",
                (str(outbox_id),)).fetchone()
            db.execute(
                """UPDATE smart_money_aggregate_outbox SET text_sent=1,
                       text_message_id=?,delivery_error='',delivery_claimed_at_ms=?
                   WHERE outbox_id=? AND delivery_status='SENDING'""",
                (msg_id, _now_ms(), str(outbox_id)))
            info = _row_dict(row) if row is not None else {}
            if (msg_id > 0 and str(info.get("kind") or "").upper() == "AGGREGATE"
                    and str(info.get("trade_id") or "")):
                db.execute(
                    """UPDATE smart_money_aggregate_trades
                       SET root_text_message_id=?
                       WHERE trade_id=? AND root_text_message_id=0""",
                    (msg_id, str(info["trade_id"])))

    def root_chart_message_id(self, trade_id: str) -> int:
        """Return the initial entry chart message_id for an aggregate trade."""
        tid = str(trade_id or "").strip()
        if not tid:
            return 0
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                """SELECT chart_message_id FROM smart_money_aggregate_outbox
                   WHERE trade_id=? AND kind='AGGREGATE' AND chart_message_id > 0
                   ORDER BY created_at_ms ASC LIMIT 1""",
                (tid,)).fetchone()
            return int(_row_dict(row).get("chart_message_id") or 0) if row is not None else 0

    def mark_aggregate_chart_sent(self, outbox_id: str, message_id: int = 0) -> None:
        self.init_schema()
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_aggregate_outbox SET chart_sent=1,
                       chart_message_id=?,delivery_error='',delivery_claimed_at_ms=?
                   WHERE outbox_id=? AND delivery_status='SENDING'""",
                (int(message_id), _now_ms(), str(outbox_id)))

    def finish_aggregate_outbox(self, outbox_id: str, *, delivered_at_ms: int | None = None) -> bool:
        self.init_schema()
        now = int(delivered_at_ms or _now_ms())
        with self._connection() as db:
            cursor = db.execute(
                """UPDATE smart_money_aggregate_outbox SET delivery_status='DELIVERED',
                       delivered_at_ms=?,delivery_claimed_at_ms=0,delivery_error='',
                       chart_bytes=NULL
                   WHERE outbox_id=? AND delivery_status='SENDING' AND text_sent=1
                     AND (chart_required=0 OR chart_sent=1)""",
                (now, str(outbox_id)))
            return _rowcount(cursor) > 0

    def mark_aggregate_outbox_retry(self, outbox_id: str, *, error: str,
                                    next_attempt_ms: int, terminal: bool = False) -> None:
        self.init_schema()
        with self._connection() as db:
            if terminal:
                db.execute(
                    """UPDATE smart_money_aggregate_outbox SET delivery_status='FAILED',
                           delivery_error=?,next_attempt_ms=?,delivery_claimed_at_ms=0,
                           chart_bytes=NULL
                       WHERE outbox_id=? AND delivery_status='SENDING'""",
                    (str(error)[:300], int(next_attempt_ms), str(outbox_id)))
            else:
                db.execute(
                    """UPDATE smart_money_aggregate_outbox SET delivery_status='RETRY',
                           delivery_error=?,next_attempt_ms=?,delivery_claimed_at_ms=0
                       WHERE outbox_id=? AND delivery_status='SENDING'""",
                    (str(error)[:300], int(next_attempt_ms), str(outbox_id)))

    def mark_aggregate_only_event(self, event_id: str, *, detail: str = "") -> None:
        """Complete a wallet-position event without a per-wallet main-channel post."""
        self.init_schema()
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_events SET delivery_status='SKIPPED_AGGREGATE_ONLY',
                       delivery_error=?,telegram_message_id=0,delivered_at_ms=?,
                       delivery_claimed_at_ms=0,next_attempt_ms=0
                   WHERE event_id=? AND delivery_status='SENDING'""",
                (str(detail or "")[:300], _now_ms(), str(event_id)))

    def get_position(self, wallet: str, asset: str) -> PositionState | None:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM smart_money_positions WHERE wallet=? AND asset=?",
                (normalize_wallet(wallet), str(asset))).fetchone()
        return PositionState.from_record(_row_dict(row)) if row is not None else None

    def list_positions(self, wallet: str | None = None, *, open_only: bool = False) \
            -> list[PositionState]:
        self.init_schema()
        clauses, params = [], []
        if wallet:
            clauses.append("wallet=?")
            params.append(normalize_wallet(wallet))
        sql = "SELECT * FROM smart_money_positions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY wallet, asset"
        with self._connection() as db:
            rows = db.execute(sql, tuple(params)).fetchall()
        positions = [PositionState.from_record(_row_dict(row)) for row in rows]
        return [item for item in positions if item.is_open] if open_only else positions

    def seed_snapshot(self, wallet: str, positions: Iterable[PositionState], *,
                      source_time_ms: int, status: str = "READY") -> None:
        """Persist a baseline/reconciliation snapshot without creating events."""
        self.init_schema()
        address = normalize_wallet(wallet)
        supplied = {position.asset: position for position in positions}
        now = _now_ms()
        with self._connection() as db:
            existing = db.execute(
                "SELECT * FROM smart_money_positions WHERE wallet=?", (address,)).fetchall()
            for row in existing:
                current = PositionState.from_record(_row_dict(row))
                if current.asset not in supplied and current.is_open:
                    current.signed_size = current.signed_size * 0
                    current.position_value = current.position_value * 0
                    current.unrealized_pnl = current.unrealized_pnl * 0
                    current.updated_at_ms = int(source_time_ms)
                    self._upsert_position_db(db, current)
            for position in supplied.values():
                self._upsert_position_db(db, position)
            db.execute(
                """UPDATE smart_money_wallets SET baseline_complete=1,
                   data_status=?, last_reconcile_ms=?, updated_at_ms=? WHERE wallet=?""",
                (str(status), int(source_time_ms), now, address),
            )

    def fill_seen(self, fill_id: str) -> bool:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                "SELECT 1 AS ok FROM smart_money_fills WHERE fill_id=?",
                (str(fill_id),)).fetchone()
        return row is not None

    def record_fill_without_event(self, fill: FillRecord, status: str,
                                  detail: Mapping[str, Any] | None = None,
                                  analytics_state: Mapping[str, Any] | None = None) -> bool:
        self.init_schema()
        payload = dict(fill.raw)
        payload["radar_detail"] = dict(detail or {})
        with self._connection() as db:
            cursor = db.execute(
                """INSERT INTO smart_money_fills
                   (fill_id, wallet, asset, fill_time_ms, status, payload_json, processed_at_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (fill_id) DO NOTHING""",
                (fill.fill_id, fill.wallet, fill.asset, fill.time_ms, str(status),
                 json.dumps(payload, ensure_ascii=False, sort_keys=True), _now_ms()),
            )
            inserted = _rowcount(cursor) > 0
            if inserted and analytics_state is not None:
                db.execute(
                    """UPDATE smart_money_wallets SET analytics_state_json=?,
                       updated_at_ms=? WHERE wallet=?""",
                    (json.dumps(dict(analytics_state), ensure_ascii=False,
                                sort_keys=True), _now_ms(), fill.wallet),
                )
            return inserted

    def commit_fill_event(self, fill: FillRecord, event: PositionEvent,
                          new_state: PositionState, *,
                          delivery_status: str = "PENDING",
                          analytics_state: Mapping[str, Any] | None = None) -> bool:
        """Atomically deduplicate fill/event and persist new state before send."""
        self.init_schema()
        now = _now_ms()
        with self._connection() as db:
            fill_cursor = db.execute(
                """INSERT INTO smart_money_fills
                   (fill_id, wallet, asset, fill_time_ms, status, payload_json, processed_at_ms)
                   VALUES (?, ?, ?, ?, 'CONFIRMED_EVENT', ?, ?)
                   ON CONFLICT (fill_id) DO NOTHING""",
                (fill.fill_id, fill.wallet, fill.asset, fill.time_ms,
                 json.dumps(dict(fill.raw), ensure_ascii=False, sort_keys=True), now),
            )
            if _rowcount(fill_cursor) <= 0:
                return False
            event_record = event.to_record()
            if str(delivery_status) != "SKIPPED_LOW_CONFIDENCE":
                # Only publishable (high-confidence) events are stored. Low-
                # confidence transitions still advance the position, fill and
                # cursor state below, but never create an event row.
                event_cursor = db.execute(
                    """INSERT INTO smart_money_events
                       (event_id, event_type, base_event_type, origin, wallet, asset,
                        position_id, previous_position_id, parent_event_id,
                        event_time_ms, source_fill_id, payload_json, delivery_status,
                        created_at_ms)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (event_id) DO NOTHING""",
                    (event.event_id, event.event_type.value, event.base_event_type.value,
                     event.origin.value, event.wallet, event.asset, event.position_id,
                     event.previous_position_id, event.parent_event_id,
                     event.event_time_ms, event.source_fill_id,
                     json.dumps(event_record, ensure_ascii=False, sort_keys=True),
                     str(delivery_status), now),
                )
                if _rowcount(event_cursor) <= 0:
                    raise RuntimeError("event identity collision after new fill claim")
            self._upsert_position_db(db, new_state)
            db.execute(
                """UPDATE smart_money_wallets SET
                   last_fill_time_ms=CASE WHEN last_fill_time_ms < ? THEN ? ELSE last_fill_time_ms END,
                   last_fill_id=CASE WHEN last_fill_time_ms <= ? THEN ? ELSE last_fill_id END,
                   analytics_state_json=CASE WHEN ? <> '' THEN ? ELSE analytics_state_json END,
                   updated_at_ms=? WHERE wallet=?""",
                (fill.time_ms, fill.time_ms, fill.time_ms, fill.fill_id,
                 "1" if analytics_state is not None else "",
                 (json.dumps(dict(analytics_state), ensure_ascii=False,
                             sort_keys=True) if analytics_state is not None else ""),
                 now, fill.wallet),
            )
            db.execute(
                """INSERT INTO smart_money_assets
                   (asset, first_seen_ms, first_seen_baseline, last_activity_ms, updated_at_ms)
                   VALUES (?, ?, 0, ?, ?)
                   ON CONFLICT (asset) DO UPDATE SET
                     last_activity_ms=CASE
                       WHEN smart_money_assets.last_activity_ms < excluded.last_activity_ms
                       THEN excluded.last_activity_ms
                       ELSE smart_money_assets.last_activity_ms END,
                     updated_at_ms=excluded.updated_at_ms""",
                (fill.asset, fill.time_ms, fill.time_ms, now),
            )
        return True

    @staticmethod
    def _upsert_position_db(db, position: PositionState) -> None:
        row = position.to_record()
        db.execute(
            """INSERT INTO smart_money_positions
               (wallet, asset, market, signed_size, entry_price, mark_price,
                leverage, position_value, unrealized_pnl, opened_at_ms,
                updated_at_ms, source_fill_id, position_id, last_event_id,
                root_message_id, last_message_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (wallet, asset) DO UPDATE SET
                 market=excluded.market, signed_size=excluded.signed_size,
                 entry_price=excluded.entry_price, mark_price=excluded.mark_price,
                 leverage=excluded.leverage, position_value=excluded.position_value,
                 unrealized_pnl=excluded.unrealized_pnl,
                 opened_at_ms=excluded.opened_at_ms,
                 updated_at_ms=excluded.updated_at_ms,
                 source_fill_id=excluded.source_fill_id,
                 position_id=excluded.position_id,
                 last_event_id=excluded.last_event_id,
                 root_message_id=excluded.root_message_id,
                 last_message_id=excluded.last_message_id""",
            tuple(row[key] for key in (
                "wallet", "asset", "market", "signed_size", "entry_price",
                "mark_price", "leverage", "position_value", "unrealized_pnl",
                "opened_at_ms", "updated_at_ms", "source_fill_id", "position_id",
                "last_event_id", "root_message_id", "last_message_id")),
        )

    def get_event(self, event_id: str) -> PositionEvent | None:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                "SELECT payload_json FROM smart_money_events WHERE event_id=?",
                (str(event_id),)).fetchone()
        if row is None:
            return None
        payload = _loads(_row_dict(row).get("payload_json"), {})
        return PositionEvent.from_record(payload)

    def event_delivery_row(self, event_id: str) -> dict[str, Any] | None:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM smart_money_events WHERE event_id=?",
                (str(event_id),)).fetchone()
        return _row_dict(row) if row is not None else None

    def claim_next_delivery(self, *, now_ms: int | None = None) \
            -> tuple[PositionEvent, dict[str, Any]] | None:
        self.init_schema()
        now = int(now_ms or _now_ms())
        with self._connection() as db:
            # A process can die after claiming but before sending. The durable
            # event becomes retryable after two minutes; Telegram dedupe remains
            # at-least-once with stable event identity, never an exactly-once claim.
            db.execute(
                """UPDATE smart_money_events SET delivery_status='RETRY',
                   next_attempt_ms=?, delivery_error='STALE_DELIVERY_CLAIM'
                   WHERE delivery_status='SENDING' AND delivery_claimed_at_ms < ?""",
                (now, now - 120_000),
            )
            row = db.execute(
                """SELECT e.* FROM smart_money_events e
                   LEFT JOIN smart_money_events p ON p.event_id=e.parent_event_id
                   WHERE e.delivery_status IN ('PENDING','RETRY')
                     AND e.next_attempt_ms <= ?
                     AND (e.parent_event_id='' OR p.event_id IS NULL
                       OR p.delivery_status IN (
                         'DELIVERED','FAILED','SKIPPED_RECOVERED',
                         'SKIPPED_TELEGRAM_DISABLED','SKIPPED_PUBLICATION_GATE',
                         'SKIPPED_AGGREGATE_ONLY'))
                   ORDER BY e.event_time_ms, e.created_at_ms LIMIT 1""",
                (now,)).fetchone()
            if row is None:
                return None
            item = _row_dict(row)
            cursor = db.execute(
                """UPDATE smart_money_events SET delivery_status='SENDING',
                   delivery_attempts=delivery_attempts+1,
                   delivery_claimed_at_ms=?
                   WHERE event_id=? AND delivery_status IN ('PENDING','RETRY')""",
                (now, item["event_id"]),
            )
            if _rowcount(cursor) <= 0:
                return None
            item["delivery_attempts"] = int(item.get("delivery_attempts") or 0) + 1
        payload = _loads(item.get("payload_json"), {})
        return PositionEvent.from_record(payload), item

    def mark_delivery_retry(self, event_id: str, *, error: str,
                            next_attempt_ms: int, terminal: bool = False) -> None:
        self.init_schema()
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_events SET delivery_status=?,
                   delivery_error=?, next_attempt_ms=?, delivery_claimed_at_ms=0
                   WHERE event_id=? AND delivery_status='SENDING'""",
                ("FAILED" if terminal else "RETRY", str(error)[:300],
                 int(next_attempt_ms), str(event_id)),
            )

    def mark_delivered(self, event: PositionEvent, message_id: int,
                       *, delivered_at_ms: int | None = None) -> None:
        self.init_schema()
        now = int(delivered_at_ms or _now_ms())
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_events SET delivery_status='DELIVERED',
                   telegram_message_id=?, delivered_at_ms=?, delivery_error='',
                   delivery_claimed_at_ms=0 WHERE event_id=?""",
                (int(message_id), now, event.event_id),
            )
            # The new/reversed position begins its own reply chain at this
            # message. Other transitions append domino-style to the same chain.
            if event.base_event_type.value in {"OPEN", "REVERSE"}:
                db.execute(
                    """UPDATE smart_money_positions SET root_message_id=?,
                       last_message_id=? WHERE wallet=? AND asset=?
                       AND position_id=?""",
                    (int(message_id), int(message_id), event.wallet, event.asset,
                     event.position_id),
                )
            else:
                db.execute(
                    """UPDATE smart_money_positions SET
                       root_message_id=CASE WHEN root_message_id=0 THEN ? ELSE root_message_id END,
                       last_message_id=? WHERE wallet=? AND asset=?
                       AND position_id=?""",
                    (int(message_id), int(message_id), event.wallet, event.asset,
                     event.position_id),
                )

    def parent_message_id(self, event: PositionEvent) -> int:
        """Find the nearest delivered ancestor across skipped recovery legs."""
        parent_id = event.parent_event_id
        seen = set()
        for _depth in range(64):
            if not parent_id or parent_id in seen:
                return 0
            seen.add(parent_id)
            row = self.event_delivery_row(parent_id) or {}
            message_id = int(row.get("telegram_message_id") or 0)
            if str(row.get("delivery_status") or "") == "DELIVERED" and message_id > 0:
                return message_id
            payload = _loads(row.get("payload_json"), {})
            if str(payload.get("base_event_type") or "") in {"OPEN", "REVERSE"}:
                return 0
            parent_id = str(payload.get("parent_event_id") or "")
        return 0

    def promote_held_deliveries(self, *, capacity: int) -> int:
        self.init_schema()
        slots = max(0, int(capacity) - self.pending_delivery_count())
        if slots <= 0:
            return 0
        promoted = 0
        with self._connection() as db:
            rows = db.execute(
                """SELECT event_id FROM smart_money_events
                   WHERE delivery_status='HELD_QUEUE_FULL'
                   ORDER BY event_time_ms, created_at_ms LIMIT ?""",
                (slots,)).fetchall()
            for row in rows:
                event_id = _row_dict(row).get("event_id")
                cursor = db.execute(
                    """UPDATE smart_money_events SET delivery_status='PENDING',
                       next_attempt_ms=0 WHERE event_id=?
                       AND delivery_status='HELD_QUEUE_FULL'""",
                    (event_id,))
                promoted += int(_rowcount(cursor) > 0)
        return promoted

    def disarm_publication_backlog(self) -> int:
        """Fail closed without replaying stale pending Telegram work later."""
        self.init_schema()
        with self._connection() as db:
            events = db.execute(
                """UPDATE smart_money_events
                   SET delivery_status='SKIPPED_PUBLICATION_GATE',
                       delivery_error='PUBLICATION_GATE_DISARMED',
                       next_attempt_ms=0
                   WHERE delivery_status IN
                         ('PENDING','RETRY','SENDING','HELD_QUEUE_FULL')""")
            reports = db.execute(
                """UPDATE smart_money_reports
                   SET delivery_status='SKIPPED_PUBLICATION_GATE',
                       delivery_error='PUBLICATION_GATE_DISARMED',
                       next_attempt_ms=0
                   WHERE delivery_status IN ('PENDING','RETRY','SENDING')""")
            aggregate = db.execute(
                """UPDATE smart_money_aggregate_outbox
                   SET delivery_status='SKIPPED_PUBLICATION_GATE',
                       delivery_error='PUBLICATION_GATE_DISARMED',
                       next_attempt_ms=0,delivery_claimed_at_ms=0,
                       chart_bytes=NULL
                   WHERE delivery_status IN ('PREPARING','PENDING','RETRY','SENDING')""")
        return (max(0, _rowcount(events)) + max(0, _rowcount(reports))
                + max(0, _rowcount(aggregate)))

    def pending_delivery_count(self) -> int:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                """SELECT COUNT(*) AS n FROM smart_money_events
                   WHERE delivery_status IN ('PENDING','RETRY','SENDING')"""
            ).fetchone()
        return int(_row_dict(row).get("n") or 0)

    def events_for_asset_since(self, asset: str, *, since_ms: int,
                               end_ms: int | None = None, limit: int = 5000
                               ) -> list[PositionEvent]:
        """Indexed aggregate-lifecycle replay for one symbol and time range."""
        self.init_schema()
        clauses = ["asset=?", "event_time_ms>=?"]
        params: list[Any] = [str(asset), int(since_ms)]
        if end_ms is not None:
            clauses.append("event_time_ms<=?")
            params.append(int(end_ms))
        params.append(max(1, min(int(limit), 20_000)))
        with self._connection() as db:
            rows = db.execute(
                "SELECT payload_json FROM smart_money_events WHERE "
                + " AND ".join(clauses)
                + " ORDER BY event_time_ms,created_at_ms LIMIT ?", tuple(params)
            ).fetchall()
        return [PositionEvent.from_record(
            _loads(_row_dict(row).get("payload_json"), {})) for row in rows]

    def events_between(self, *, start_ms: int, end_ms: int,
                       limit: int = 5000) -> list[PositionEvent]:
        self.init_schema()
        with self._connection() as db:
            rows = db.execute(
                """SELECT payload_json FROM smart_money_events
                   WHERE event_time_ms>=? AND event_time_ms<?
                   ORDER BY event_time_ms,created_at_ms LIMIT ?""",
                (int(start_ms), int(end_ms), max(1, min(int(limit), 20_000))),
            ).fetchall()
        return [PositionEvent.from_record(
            _loads(_row_dict(row).get("payload_json"), {})) for row in rows]

    def recent_events(self, *, since_ms: int, limit: int = 200) -> list[PositionEvent]:
        self.init_schema()
        with self._connection() as db:
            rows = db.execute(
                """SELECT payload_json FROM smart_money_events
                   WHERE event_time_ms >= ? ORDER BY event_time_ms DESC LIMIT ?""",
                (int(since_ms), max(1, min(int(limit), 1000))),
            ).fetchall()
        return [PositionEvent.from_record(
            _loads(_row_dict(row).get("payload_json"), {})) for row in rows]

    def last_asset_activity_ms(self, asset: str) -> int:
        self.init_schema()
        with self._connection() as db:
            row = db.execute(
                "SELECT last_activity_ms FROM smart_money_assets WHERE asset=?",
                (str(asset),)).fetchone()
        return int((_row_dict(row) if row else {}).get("last_activity_ms") or 0)

    def create_report(self, report_id: str, day: str, text: str,
                      *, delivery_status: str = "PENDING") -> bool:
        self.init_schema()
        with self._connection() as db:
            cursor = db.execute(
                """INSERT INTO smart_money_reports
                   (report_id, report_day, payload_text, delivery_status, created_at_ms)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (report_id) DO NOTHING""",
                (str(report_id), str(day), str(text), str(delivery_status), _now_ms()),
            )
            return _rowcount(cursor) > 0

    def claim_next_report(self, *, now_ms: int | None = None) -> dict[str, Any] | None:
        self.init_schema()
        now = int(now_ms or _now_ms())
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_reports SET delivery_status='RETRY',
                   next_attempt_ms=?, delivery_error='STALE_DELIVERY_CLAIM',
                   delivery_claimed_at_ms=0
                   WHERE delivery_status='SENDING' AND delivery_claimed_at_ms < ?""",
                (now, now - 120_000),
            )
            row = db.execute(
                """SELECT * FROM smart_money_reports
                   WHERE delivery_status IN ('PENDING','RETRY')
                     AND next_attempt_ms <= ?
                   ORDER BY created_at_ms LIMIT 1""",
                (now,)).fetchone()
            if row is None:
                return None
            item = _row_dict(row)
            cursor = db.execute(
                """UPDATE smart_money_reports SET delivery_status='SENDING',
                   delivery_attempts=delivery_attempts+1,
                   delivery_claimed_at_ms=?
                   WHERE report_id=? AND delivery_status IN ('PENDING','RETRY')""",
                (now, item["report_id"]))
            if _rowcount(cursor) <= 0:
                return None
            item["delivery_attempts"] = int(item.get("delivery_attempts") or 0) + 1
            return item

    def mark_report_delivered(self, report_id: str, message_id: int,
                              *, delivered_at_ms: int | None = None) -> None:
        self.init_schema()
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_reports SET delivery_status='DELIVERED',
                   telegram_message_id=?, delivery_error='', delivered_at_ms=?,
                   delivery_claimed_at_ms=0 WHERE report_id=?""",
                (int(message_id), int(delivered_at_ms or _now_ms()), str(report_id)),
            )

    def mark_report_retry(self, report_id: str, *, error: str,
                          next_attempt_ms: int, terminal: bool = False) -> None:
        self.init_schema()
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_reports SET delivery_status=?,
                   delivery_error=?, next_attempt_ms=?, delivery_claimed_at_ms=0
                   WHERE report_id=? AND delivery_status='SENDING'""",
                ("FAILED" if terminal else "RETRY", str(error)[:300],
                 int(next_attempt_ms), str(report_id)),
            )

    def acquire_lease(self, lease_name: str, owner_id: str, *,
                      ttl_ms: int = 60_000, now_ms: int | None = None) -> bool:
        self.init_schema()
        now = int(now_ms or _now_ms())
        with self._connection() as db:
            db.execute(
                """INSERT INTO smart_money_leases
                   (lease_name, owner_id, expires_at_ms, updated_at_ms)
                   VALUES (?, '', 0, ?)
                   ON CONFLICT (lease_name) DO NOTHING""",
                (str(lease_name), now),
            )
            cursor = db.execute(
                """UPDATE smart_money_leases SET owner_id=?, expires_at_ms=?,
                   updated_at_ms=? WHERE lease_name=?
                   AND (expires_at_ms < ? OR owner_id=?)""",
                (str(owner_id), now + max(5_000, int(ttl_ms)), now,
                 str(lease_name), now, str(owner_id)),
            )
            return _rowcount(cursor) > 0

    def release_lease(self, lease_name: str, owner_id: str) -> None:
        self.init_schema()
        with self._connection() as db:
            db.execute(
                """UPDATE smart_money_leases SET expires_at_ms=0,
                   updated_at_ms=? WHERE lease_name=? AND owner_id=?""",
                (_now_ms(), str(lease_name), str(owner_id)),
            )

    def next_public_code(self, market: str = "PERP") -> str:
        """Atomically allocate the next unique Smart Money public ID.

        Owner unique-ID law (2026-12-29): dedicated ID engine
        (``smart_money.public_ids``) over a monotonic DB sequence --
        futures ``VIVA-VSM-F######``, spot ``VIVA-VSMS-P######`` (six
        digits 1-9, no adjacent repeats, bijective in the sequence so
        a code can NEVER be minted twice).  Uses a dedicated sentinel
        row inside ``smart_money_chart_budgets`` (which already carries
        PostgreSQL RLS grants for ``viva_app`` and is excluded from
        ``prune()`` via the ``__SEQ_%`` pattern) so no extra schema
        migration is required.  Legacy ``VIVA-HYMY-...`` sequences are
        dormant; already-open positions keep their old codes.
        """
        from smart_money.public_ids import format_public_id, series_for_market

        self.init_schema()
        series = series_for_market(market)
        key = f"__SEQ_PID_{series}__"
        now = _now_ms()
        with self._connection() as db:
            row = db.execute(
                """INSERT INTO smart_money_chart_budgets
                   (asset, window_start_ms, chart_count, updated_at_ms)
                   VALUES (?, 0, 1, ?)
                   ON CONFLICT (asset, window_start_ms) DO UPDATE SET
                     chart_count = smart_money_chart_budgets.chart_count + 1,
                     updated_at_ms = excluded.updated_at_ms
                   RETURNING chart_count""",
                (key, now),
            ).fetchone()
        seq = int(row["chart_count"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[0])
        # format_public_id raises past the series capacity -- a loud
        # failure (card withheld) instead of ever reusing an ID.
        return format_public_id(seq, series)

    def prune(self, *, event_days: int, fill_days: int,
              now_ms: int | None = None) -> dict[str, int]:
        self.init_schema()
        now = int(now_ms or _now_ms())
        keep_event_days = max(7, int(event_days))
        event_cutoff = now - keep_event_days * 86_400_000
        skipped_cutoff = now - 3 * 86_400_000
        fill_cutoff = now - max(7, int(fill_days)) * 86_400_000
        trade_cutoff = now - max(30, keep_event_days) * 86_400_000
        discovery_cutoff = now - max(14, keep_event_days) * 86_400_000
        budget_cutoff = now - 7 * 86_400_000
        with self._connection() as db:
            fills = db.execute(
                "DELETE FROM smart_money_fills WHERE processed_at_ms < ?",
                (fill_cutoff,))
            # Prune ALL skipped events (including SKIPPED_PAUSED and
            # SKIPPED_LOW_CONFIDENCE) after 3-7 days using a bound LIKE param
            # so psycopg2 never interprets '%' as a placeholder.
            events_skipped = db.execute(
                """DELETE FROM smart_money_events WHERE created_at_ms < ?
                   AND delivery_status LIKE ?""",
                (skipped_cutoff, "SKIPPED_%"))
            events_done = db.execute(
                """DELETE FROM smart_money_events WHERE created_at_ms < ?
                   AND delivery_status IN ('DELIVERED','FAILED')""",
                (event_cutoff,))
            outbox = db.execute(
                """DELETE FROM smart_money_aggregate_outbox WHERE created_at_ms < ?
                   AND delivery_status IN (
                     'DELIVERED','FAILED','SKIPPED_TELEGRAM_DISABLED',
                     'SKIPPED_PUBLICATION_GATE')""",
                (event_cutoff,))
            trades = db.execute(
                """DELETE FROM smart_money_aggregate_trades WHERE updated_at_ms < ?
                   AND status='CLOSED'""",
                (trade_cutoff,))
            budgets = db.execute(
                """DELETE FROM smart_money_chart_budgets WHERE updated_at_ms < ?
                   AND asset NOT LIKE ?""",
                (budget_cutoff, "__SEQ_%"))
            disc_cands = db.execute(
                "DELETE FROM smart_money_discovery_candidates WHERE created_at_ms < ?",
                (discovery_cutoff,))
            disc_runs = db.execute(
                """DELETE FROM smart_money_discovery_runs WHERE created_at_ms < ?
                   AND status IN ('COMPLETED','FAILED','PARTIAL')""",
                (discovery_cutoff,))
        return {"fills": max(0, _rowcount(fills)),
                "events": max(0, _rowcount(events_skipped)) + max(0, _rowcount(events_done)),
                "aggregate_outbox": max(0, _rowcount(outbox)),
                "aggregate_trades": max(0, _rowcount(trades)),
                "chart_budgets": max(0, _rowcount(budgets)),
                "discovery_candidates": max(0, _rowcount(disc_cands)),
                "discovery_runs": max(0, _rowcount(disc_runs))}


class _PgSession:
    def __init__(self, cursor):
        self.cursor = cursor

    def execute(self, sql: str, params: tuple[Any, ...] = ()):
        if params:
            self.cursor.execute(sql.replace("?", "%s"), tuple(params))
        else:
            # Passing an empty tuple still enables psycopg2's %-interpolation;
            # literal LIKE wildcards then raise IndexError before PostgreSQL sees
            # the read-only query. Parameterless SQL must use the one-arg form.
            self.cursor.execute(sql)
        return self.cursor


class _SqliteSession:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def execute(self, sql: str, params: tuple[Any, ...] = ()):
        return self.connection.execute(sql, tuple(params))


def _pack_metrics_json(metrics: WalletMetrics,
                       existing_metrics: Mapping[str, Any] | None = None) -> str:
    """Serialize WalletMetrics and stamp ``signal_tier`` (DIAMOND/GOLD/SILVER)."""
    del existing_metrics
    from smart_money.tiers import wallet_tier
    payload = metrics.to_dict()
    payload["signal_tier"] = wallet_tier(payload) or ""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _aggregate_trade_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(row or {})
    if not data:
        return {}
    for raw_key, key, default in (
            ("wallets_json", "wallets", []),
            ("position_ids_json", "position_ids", []),
            ("entries_json", "entries", []),
            ("tier_counts_json", "tier_counts", {}),
            ("targets_json", "targets", []),
            ("candidate_json", "candidate", {}),
            ("ladder_json", "ladder", {})):
        data[key] = _loads(data.get(raw_key), default)
    for key in ("first_entry_ms", "last_candle_ms", "last_event_check_ms",
                "root_text_message_id", "exit_time_ms",
                "created_at_ms", "updated_at_ms"):
        data[key] = int(data.get(key) or 0)
    data["wallets"] = list(data.get("wallets") or ())
    data["position_ids"] = list(data.get("position_ids") or ())
    data["entries"] = list(data.get("entries") or ())
    data["tier_counts"] = dict(data.get("tier_counts") or {})
    data["targets"] = list(data.get("targets") or ())
    data["candidate"] = dict(data.get("candidate") or {})
    data["ladder"] = dict(data.get("ladder") or {})
    return data


def _aggregate_outbox_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(row or {})
    if not data:
        return {}
    data["payload"] = _loads(data.get("payload_json"), {})
    raw_chart = data.get("chart_bytes")
    try:
        data["chart_bytes"] = bytes(raw_chart) if raw_chart is not None else b""
    except Exception:
        data["chart_bytes"] = b""
    data["destination"] = str(data.get("destination") or "PRIMARY").upper()
    for key in ("chart_required", "chart_generated", "text_sent", "text_message_id",
                "chart_sent", "chart_message_id", "reply_to_message_id",
                "delivery_attempts", "next_attempt_ms", "delivery_claimed_at_ms",
                "created_at_ms", "delivered_at_ms"):
        data[key] = int(data.get(key) or 0)
    return data


def _row_dict(row) -> dict[str, Any]:
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    try:
        return dict(row)
    except Exception:
        return {}


def _rowcount(cursor) -> int:
    try:
        return max(0, int(cursor.rowcount))
    except Exception:
        return 0


def _loads(raw: Any, default: Any):
    try:
        return json.loads(str(raw)) if raw not in (None, "") else default
    except Exception:
        return default


def _now_ms() -> int:
    return int(time.time() * 1000)
