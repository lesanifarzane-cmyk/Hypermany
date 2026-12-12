-- VIVA Smart Money Radar — isolated durable ledger/outbox/discovery schema.
-- Idempotent and additive: no existing VIVA table, row, trigger, or function is altered.
BEGIN;

CREATE TABLE IF NOT EXISTS public.smart_money_wallets (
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
);

CREATE TABLE IF NOT EXISTS public.smart_money_positions (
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
);

CREATE TABLE IF NOT EXISTS public.smart_money_fills (
    fill_id TEXT PRIMARY KEY,
    wallet TEXT NOT NULL,
    asset TEXT NOT NULL,
    fill_time_ms BIGINT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    processed_at_ms BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.smart_money_events (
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
);

CREATE INDEX IF NOT EXISTS smart_money_events_delivery_idx
    ON public.smart_money_events (delivery_status, next_attempt_ms, event_time_ms);
CREATE INDEX IF NOT EXISTS smart_money_events_asset_idx
    ON public.smart_money_events (asset, event_time_ms);
CREATE INDEX IF NOT EXISTS smart_money_fills_retention_idx
    ON public.smart_money_fills (processed_at_ms);

CREATE TABLE IF NOT EXISTS public.smart_money_assets (
    asset TEXT PRIMARY KEY,
    first_seen_ms BIGINT NOT NULL,
    first_seen_baseline INTEGER NOT NULL DEFAULT 1,
    last_activity_ms BIGINT NOT NULL DEFAULT 0,
    updated_at_ms BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.smart_money_reports (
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
);

CREATE TABLE IF NOT EXISTS public.smart_money_discovery_runs (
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
);

CREATE TABLE IF NOT EXISTS public.smart_money_discovery_candidates (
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
);

-- CREATE TABLE IF NOT EXISTS does not upgrade an earlier Radar draft. These
-- additive clauses make the known legacy deltas explicit and idempotent.
ALTER TABLE public.smart_money_wallets
    ADD COLUMN IF NOT EXISTS analytics_state_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE public.smart_money_discovery_candidates
    ADD COLUMN IF NOT EXISTS analytics_state_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE public.smart_money_wallets
    ADD COLUMN IF NOT EXISTS selection_tier TEXT NOT NULL DEFAULT '';
ALTER TABLE public.smart_money_wallets
    ADD COLUMN IF NOT EXISTS selection_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE public.smart_money_discovery_candidates
    ADD COLUMN IF NOT EXISTS selection_tier TEXT NOT NULL DEFAULT '';
ALTER TABLE public.smart_money_discovery_candidates
    ADD COLUMN IF NOT EXISTS selection_reason TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS smart_money_discovery_completed_idx
    ON public.smart_money_discovery_runs (completed_at_ms);

CREATE TABLE IF NOT EXISTS public.smart_money_leases (
    lease_name TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    expires_at_ms BIGINT NOT NULL,
    updated_at_ms BIGINT NOT NULL
);

-- Supabase grants its API roles privileges on new public tables by default.
-- This ledger is server-owned and intentionally has no PostgREST policies, so
-- RLS denies anon/authenticated access while the database owner and roles with
-- RLS bypass retain the existing direct server path.
ALTER TABLE public.smart_money_wallets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_positions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_fills ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_assets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_discovery_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_discovery_candidates ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_leases ENABLE ROW LEVEL SECURITY;

COMMIT;
