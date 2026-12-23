-- Smart Money → ALBROX aggregate trade persistence and idempotent outbox.
-- Additive only; runtime must validate these tables before using the feature.
BEGIN;

CREATE TABLE IF NOT EXISTS public.smart_money_aggregate_trades (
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
);
CREATE INDEX IF NOT EXISTS smart_money_aggregate_trades_state_idx
    ON public.smart_money_aggregate_trades (asset, market, direction, status);
CREATE UNIQUE INDEX IF NOT EXISTS smart_money_aggregate_active_idx
    ON public.smart_money_aggregate_trades (asset, market, direction)
    WHERE status IN ('OPEN', 'EXITED_WAITING_COHORT_FLAT');

CREATE TABLE IF NOT EXISTS public.smart_money_aggregate_outbox (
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
    chart_bytes BYTEA,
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
);
CREATE INDEX IF NOT EXISTS smart_money_aggregate_outbox_delivery_idx
    ON public.smart_money_aggregate_outbox
       (delivery_status, next_attempt_ms, window_start_ms);
CREATE INDEX IF NOT EXISTS smart_money_aggregate_outbox_trade_idx
    ON public.smart_money_aggregate_outbox (trade_id, kind);
CREATE INDEX IF NOT EXISTS smart_money_aggregate_outbox_retention_idx
    ON public.smart_money_aggregate_outbox (delivery_status, created_at_ms);

CREATE TABLE IF NOT EXISTS public.smart_money_chart_budgets (
    asset TEXT NOT NULL,
    window_start_ms BIGINT NOT NULL,
    chart_count INTEGER NOT NULL DEFAULT 0,
    updated_at_ms BIGINT NOT NULL,
    PRIMARY KEY (asset, window_start_ms)
);

ALTER TABLE public.smart_money_aggregate_trades ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_aggregate_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.smart_money_chart_budgets ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE radar_table TEXT;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'viva_app') THEN
        RAISE EXCEPTION 'required Setup 4 runtime role viva_app does not exist';
    END IF;
    FOREACH radar_table IN ARRAY ARRAY[
        'smart_money_aggregate_trades',
        'smart_money_aggregate_outbox',
        'smart_money_chart_budgets'
    ] LOOP
        EXECUTE format(
            'REVOKE ALL PRIVILEGES ON TABLE public.%I FROM anon, authenticated',
            radar_table);
        EXECUTE format(
            'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.%I TO viva_app',
            radar_table);
        EXECUTE format(
            'DROP POLICY IF EXISTS smart_money_viva_app_server ON public.%I',
            radar_table);
        EXECUTE format(
            'CREATE POLICY smart_money_viva_app_server ON public.%I '
            'FOR ALL TO viva_app USING (true) WITH CHECK (true)',
            radar_table);
    END LOOP;
END
$$;

COMMIT;
