"""Central configuration for Viva Signal Bot v7.

All production behaviour can be changed through environment variables without
editing source code. Defaults intentionally favour quality over signal count.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache


_LOGGER = logging.getLogger(__name__)

# Product law: at most two simultaneously confirmed pre-TP1 positions for one
# (symbol, trigger timeframe, setup). Discovery/pre-confirm chains own separate
# seats and must never be counted against this execution boundary.
CONFIRMED_POSITION_CAP = 2


def env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Read a bounded integer without letting one damaged env value crash boot.

    Railway variable exports can contain redaction placeholders.  Never echo the
    raw value here: the variable name is enough to diagnose the configuration,
    and values may be secrets in other call sites.
    """
    try:
        value = int(os.getenv(name, str(default)))
        if minimum is not None and value < minimum:
            raise ValueError("below minimum")
        if maximum is not None and value > maximum:
            raise ValueError("above maximum")
        return value
    except (TypeError, ValueError) as exc:
        # Legacy Railway var was 200, product law is exactly 100 — silence the spam
        # and clamp quietly; all other bad values still log.
        if name == "SPOT_SYMBOL_LIMIT":
            try:
                raw = int(os.getenv(name, str(default)))
                if raw == 200:
                    return int(default)
            except Exception:
                pass
        _LOGGER.error("Invalid integer environment variable %s; using safe default", name)
        return int(default)


def _int(name: str, default: int) -> int:
    return env_int(name, default)


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    version: str = "2026.09.30-r61.2"
    strategy_version: str = "smc-core-7.0"
    channel_name: str = "VivaSignals Pro"

    full_scan_minutes: int = 15
    monitor_minutes: int = 3  # Viva 09-17: مانیتور همیشه پایین‌تر از تریگر
    # Viva 2026-09-11 (final chain doctrine): per scan cycle only this many
    # NEW detailed alerts may be published — the rest defer to the next scan.
    education_max_per_scan: int = 16
    # Pre-confirm WATCH capacity (not an execution-position permission): three
    # unfolding analyses may coexist per (symbol, setup, trigger-TF).  The old
    # ``*_24h`` name is retained only as an environment/config compatibility
    # alias; confirmed pre-TP1 execution is independently hard-clamped to two
    # by CONFIRMED_POSITION_CAP at the persistence boundary.
    preconfirm_chains_per_symbol_setup_tf: int = 3
    chains_per_symbol_setup_24h: int = 3  # deprecated alias; never position cap
    # …and the turn-taking («نقش نوبتی») holds per chain: a detection inside
    # the ZONE of a live chain feeds that chain's UPDATE slot; a detection in
    # a new zone takes the next free seat.
    chain_slot_gate_enabled: bool = True
    # Viva 2026-09-13 four-stream ladder: 1D grand swing, 4H mid swing, 1H
    # mid swing and 15m short all run as full alert streams (SCALP re-enabled
    # by his explicit order); each pattern is confirmed by ONE closed candle
    # of the timeframe one step below it (4h/1h/15m/5m respectively).
    live_styles: str = "DAYTRADE,SWING,GRAND"  # Viva 09-16: SCALP/5m خاموش
    # Minute offset inside each monitor interval — aligns cycles to just
    # after candle closes (e.g. 1 => 5m cycles run at :01/:06/:11 UTC).
    monitor_offset_minute: int = 1
    scan_offset_minute: int = 1
    # Execution events use live ticker polling; closed candles remain only for
    # analytical confirmation. This must never wait for a 15m/1h close.
    realtime_execution_seconds: int = 5
    candidate_monitor_seconds: int = 10

    # ── viva setup era: prune low-evidence core detectors by default ──
    # R&D finding (90d/4-symbol): the five core v7 setups had no standalone
    # edge, so only the validated paths run unless explicitly re-enabled.
    core_v7_setups_enabled: bool = False
    # Pinbar-in-zone alerts (5m/15m/1h) — bullish 🔴/🟢 alert + verdict reply
    pinv_enabled: bool = True
    albrox_enabled: bool = False
    albrox_symbols: str = ""
    # ALBROX spike/reclaim detection thresholds (env-tunable). The original
    # 5x-ATR spike bar almost never occurs on liquid crypto, so no candidate
    # was ever produced; defaults are relaxed to tradeable-but-decisive.
    albrox_min_spike_atr: float = 2.5
    # ── 10-12 STALE-BAR PACK (VVV·T124937: entry 23.551 printed from a
    # 2.5h-old bar while live was 24.819) — all four are Railway-tunable.
    stale_confirm_bars: float = 2.0
    frame_max_age_mult: float = 2.0
    liveclose_max_pct: float = 3.0
    confirm_live_tol_pct: float = 0.2
    albrox_min_reclaim_frac: float = 0.40
    albrox_base_max_atr: float = 3.0
    # PINWALL quality is an optional four-component audit on the one PINVAL
    # candidate. It never creates or promotes to a PINWALLQ live identity;
    # that code remains readable only for historical rows/results.
    pinwall_quality_enabled: bool = False
    pinwall_quality_min_score: float = 60.0
    pinv_min_wick_body: float = 2.0      # dominant wick / body
    pinv_max_body_frac: float = 0.35     # body / range
    pinv_min_range_atr: float = 0.6      # candle range / ATR floor
    pinv_symbols: str = ""               # empty = all symbols
    # Viva 2026-09-11: «چرا پینوال کلاً هشدار نمیده» — the LONG-only + FVG-only
    # temporary refinement filters from an old calibration are REMOVED; every
    # direction and every validated zone kind alerts again (env can re-tighten).
    pinv_allowed_directions: str = ""
    pinv_allowed_zone_kinds: str = ""
    # ── Zone Polarity Gate (Viva 2026-09 refinement) ──
    # A pin is only tradable in the direction that agrees with the nearest
    # higher-TF supply/demand polarity: LONG at demand (or after a valid
    # overhead-supply breakout/flip), SHORT at supply (or after a valid
    # demand breakdown/flip). Counter-polarity pins are rejected at DETECTION.
    # Viva standing rule (2026-09): gate is ON — never default-off. The stray
    # Sep-6 "OFF until validated" default from the old workspace is reverted;
    # the env flag PINVAL_POLARITY_GATE_ENABLED can still toggle it explicitly.
    pinv_polarity_gate_enabled: bool = True
    # r61.3-R62: confirm-stage ceiling gate for pin/rejection chains (10-01)
    confirm_ceiling_gate: bool = True
    # r63: initial-stop ladder (his 10-01 law ①) for break/structure lanes
    risk_ladder_enabled: bool = True
    pinv_polarity_near_atr: float = 1.2    # probe within this ATR = "at the zone"
    pinv_polarity_block_atr: float = 1.8   # opposing wall within this ATR blocks
    pinv_polarity_breakout_body_atr: float = 0.5  # moderate valid-breakout body
    # When the polarity gate is enabled, the legacy one-direction/one-zone
    # band-aid filters are bypassed by default (the gate itself decides).
    pinv_polarity_bypass_legacy_filters: bool = True
    # How many trigger candles an alert gets before a verdict reply (❌/✅)
    alert_verdict_candles: int = 3
    # Log-scale rendering for higher-context trendline charts
    chart_log_htf: bool = False
    # Viva 09-23 final ruling: log scale WHEREVER IT CHANGES ANYTHING — spot
    # always, futures whenever the visible span makes log differ (the renderer
    # keeps linear under ~3% span where log ≡ linear). His point: the canvas/
    # candle SIZE was his complaint, not the scale; on long horizons log is
    # simply more truthful for pivots, trendlines and zones.
    chart_log_all: bool = True
    # Public signal law: diagnostics may retain weaker rows, but Telegram
    # publication and execution both start permanently at 9/10. Environment
    # variables may tighten this floor; they may never weaken it.
    educational_min_score: int = 9
    execution_min_score: int = 9
    candidate_expiry_hours_swing: int = 168    # 4H stream: live until resolved (Viva 2026-09-14)
    candidate_expiry_hours_scalp: int = 12
    candidate_expiry_hours_grand: int = 336    # 1D stream: every day until break/invalidation
    candidate_expiry_hours_daytrade: int = 120  # 1H stream: every hour until resolved
    # An alert update must report a price event that happened AFTER the alert
    # (or after the previous update) — never a same-minute echo: Viva 2026-09-13.
    update_min_gap_seconds: int = 300

    # Confirmation engine knobs (defaults reproduce the original strict v7).
    confirm_rr1_floor: float = 1.30
    confirm_rr2_floor: float = 2.0
    # Viva 2026-09-13, licence law verbatim: after a signal CONFIRMS, the next
    # licence on this (symbol, trigger timeframe, setup) opens only at least
    # this fraction of price away from the confirmed price. One number, all setups.
    license_min_sep_pct: float = 0.02
    confirm_body_min_atr: float = 0.35
    confirm_require_zone_mid: bool = True  # PIN-family only since 10-19 (law §6.9)
    # Alternative (multi-candle / higher-TF) trigger engine. The pin bar is a
    # sign of rejection, never a requirement: a 2..N candle base that aggregates
    # into a pin/doji-break/engulf/reclaim at the zone confirms the same way.
    alt_triggers_enabled: bool = True
    alt_cluster_max_base: int = 9
    alt_cluster_min_body_atr: float = 0.30
    alt_mtf_enabled: bool = True
    alt_fibo_confluence: bool = True
    # Invalidation buffer widths beyond the liquidity anchor, in ATR units.
    sl_buffer_atr_swing: float = 0.35
    sl_buffer_atr_scalp: float = 0.25
    # Stop floors are a volatility/price guard, not a fixed stop. The final
    # invalidation remains behind liquidity; a setup without enough structural
    # room is rejected rather than made tradable with a paper-thin stop.
    min_stop_pct_daytrade: float = 0.012
    min_stop_pct_swing: float = 0.020
    min_stop_pct_scalp: float = 0.006
    min_stop_atr_daytrade: float = 1.0
    min_stop_atr_swing: float = 1.4
    min_stop_atr_scalp: float = 0.8
    pinv_rr1_floor: float = 1.30
    pinv_rr2_floor: float = 2.00
    confirm_max_chase_atr: float = 0.80
    # ── Viva 09-21 (round 12, VVV report «۵۱ آپدیت … ربات هنوز منتظر مونده؟»):
    # a fresh single-close break may confirm slightly beyond the zone, but a
    # runaway price must not keep a chain «waiting» for days.
    fast_break_max_chase_atr: float = 1.5      # exemption ceiling for fast breaks
    scenario_out_of_reach_atr: float = 2.0     # beyond this the premise is gone → close
    # r28 (Viva 09-25, «نباید اینقدر آپدیت‌های بی‌خاصیت بیاد»): the per-candle
    # «🕐 این کندل بسته شد» heartbeat spammed every pending chain up to 12
    # times — each with a fresh countdown (content-hash never swallowed it)
    # and a full chart re-render (Railway CPU). Three reports per chain keep
    # the confirm-after-close monitoring without the noise.
    max_chain_heartbeats: int = 3              # per-candle updates per chain
    # Candidates born with a failing mandatory gate can never confirm. When
    # enabled, they are educational-only: they are not tracked for monitoring
    # and therefore never send Approaching messages or lock their symbol.
    skip_dead_gate_candidates: bool = True
    # r47 TOHOM (Viva 09-27): the early-confirmation engine — sub-TF closes may
    # confirm before the trigger candle closes. TOHOM_ENABLED=0 restores the
    # pure one-close law («اگر بد شد نتیجه بگم برگردونی»).
    tohom_enabled: bool = True
    # Experimental P1234 detector: minimum Wilder ADX(14) on the trigger
    # timeframe at detection time. 0.0 disables the regime filter.
    p1234_min_adx: float = 0.0
    # Wire the experimental detectors (P1234) into live scanning. Off by
    # default; enable only behind a paper-trading phase.
    experimental_p1234_enabled: bool = False
    # Comma-separated symbol allowlist for the experimental detectors
    # (e.g. "SOLUSDT,ETHUSDT"); empty string = no symbol restriction.
    experimental_p1234_symbols: str = "SOLUSDT"
    # Experimental TLBREAK (trendline/channel breakout) detector.
    # Owner rule 2026-12-19: «تی البریک خاموش» must mean the whole family is
    # OFF. The legacy experimental lane used to default ON and kept running
    # (and publishing) behind VIVA_TLBREAK_ENABLED=false — hidden background
    # burn. It is now opt-in: set EXPERIMENTAL_TLBREAK_ENABLED=1 explicitly
    # only to run the legacy R&D lane; VIVA_TLBREAK_ENABLED drives the
    # validated product lane.
    experimental_tlbreak_enabled: bool = False
    viva_tlbreak_enabled: bool = True
    # TechnoClassic (stage 5): intraday Setup lifecycle; 1d is context only.
    # Real candidates use the governed futures trigger frames, while the
    # optional legacy pre-break preview must not mint a daily pattern alert.
    technoclassic_enabled: bool = True
    technoclassic_preview_alerts: bool = True
    technoclassic_cooldown_hours: float = 8.0
    technoclassic_symbols: str = ""
    # reality build (Viva bug report 2026-09-10)
    # r30 (Viva 09-26 verdict): «۳۰ دقیقه و ۲ ساعته هم بد نیست، خوبه —
    # کیفیت بهتری داره» → 30m and 2h join the TechnoClassic pattern TFs.
    technoclassic_pattern_tfs: str = "30m,1h,2h,4h"
    technoclassic_reject_rate: float = 0.6
    technoclassic_stale_atr: float = 1.5
    technoclassic_htf_scoring: bool = True
    technoclassic_htf_cache_hours: float = 4.0
    technoclassic_fade_signals: bool = True
    experimental_tlbreak_symbols: str = ""  # empty = no symbol restriction
    tlbreak_min_adx: float = 0.0            # ADX(14) gate on context TF; 0 = off
    # Override the context timeframe for the channel lines (e.g. "1d" for the
    # macro long-term swing tier Viva specified); empty = style default (4h/1h).
    tlbreak_context_tf: str = ""
    tlbreak_tp1_height_frac: float = 0.45   # TP1 = 45% of channel height
    tlbreak_tp2_height_frac: float = 0.70   # TP2 = 70% ("not the top of the path")
    # Viva's range-fraction target policy for the core v7 setups (default off):
    # LONG in DISCOUNT / SHORT in PREMIUM target 40%/70% of the dealing range.
    range_fraction_targets: bool = False
    range_fraction_symbols: str = ""        # empty = all symbols

    # «مدیریت ویوا» (Viva-management spec §8/§14): a SEPARATE management
    # profile — fixed margin by symbol price + flat 20× leverage.
    # Viva 09-20: «مدیریت سرمایه جدید ویوا اعمال بشه» → ON. The standard
    # engine stays intact behind this switch (set VIVA_MANAGEMENT_PROFILE=0
    # to fall back to «مدیریت سرمایه استاندارد»).
    viva_management_profile: bool = True

    account_size: float = 1000.0
    base_risk_percent: float = 1.0
    max_risk_percent: float = 1.25
    # Maximum account equity posted as margin for one position. Quality tiers
    # use 3%-5%; this is margin allocation, not acceptable account loss.
    max_margin_percent: float = 5.0
    # Paper/test mode must never drop a technically-confirmed signal because
    # a portfolio allocation cap is full. Turn on explicitly for live execution.
    portfolio_guard_enabled: bool = False
    # Confirmed-position capacity per (symbol, trigger, setup). This is an
    # execution boundary only; public watches and pre-confirm chains are not
    # consumed by it.
    max_signals_per_symbol_trigger: int = CONFIRMED_POSITION_CAP
    max_open_trades: int = 5
    max_correlated_trades: int = 2
    daily_loss_limit_percent: float = 3.0
    partial_tp1_percent: float = 60.0
    partial_tp2_percent: float = 40.0
    # Journal fairness: at most one closed WIN/LOSS per symbol inside this
    # rolling window feeds strategy_stats (repeated same-move confirmations
    # must not multiply a single outcome into 12 wins or 12 losses). 0 = off.
    stats_dedup_hours: float = 24.0
    # A Confirmed limit scenario is not a trade until price actually touches
    # Entry. These are maximum *trigger-timeframe closed candles* to wait.
    entry_fill_max_bars_daytrade: int = 16
    entry_fill_max_bars_swing: int = 24
    entry_fill_max_bars_scalp: int = 24
    fee_rate_percent: float = 0.06
    slippage_percent: float = 0.03

    watchlist_top_turnover: int = 100
    watchlist_top_relative_volume: int = 20
    watchlist_max_symbols: int = 100
    watchlist_prefilter_symbols: int = 200
    watchlist_refresh_minutes: int = 60
    watchlist_min_turnover_usd: float = 5_000_000.0
    watchlist_max_spread_percent: float = 0.25
    watchlist_min_listing_days: int = 14
    # Current product universe: global liquid crypto plus oil/gold/silver only.
    # Generic scanner lanes are native crypto only. The exact XAU/SILVER/BRENT
    # macro seats are admitted by their explicit universe roles, never by this
    # broad class switch.
    watchlist_allowed_asset_classes: str = "CRYPTO"
    watchlist_max_forex_symbols: int = 0
    watchlist_max_tradfi_symbols: int = 15
    scalp_min_turnover_usd: float = 20_000_000.0
    scalp_max_spread_percent: float = 0.12

    bybit_timeout_seconds: int = 12
    bybit_min_request_interval: float = 0.08
    bybit_cache_seconds: int = 45
    run_scan_on_start: bool = True
    startup_message_enabled: bool = False
    # r61 chart-diet experiment (Viva 09-30 «چارت رو از اپلیکیشن فعلا حذف
    # بکن») measured — r61.1 restores the default ON: the TELEGRAM charts are
    # the product itself (his same-night dictation is all about chart LAWS).
    # The diet stays available for cost experiments: CHART_ENABLED=0.
    chart_enabled: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            version=os.getenv("APP_VERSION", cls.version),
            chart_enabled=_bool("CHART_ENABLED", cls.chart_enabled),
            strategy_version=os.getenv("STRATEGY_VERSION", cls.strategy_version),
            channel_name=os.getenv("CHANNEL_NAME", cls.channel_name),
            full_scan_minutes=_int("FULL_SCAN_MINUTES", cls.full_scan_minutes),
            education_max_per_scan=_int("EDUCATION_MAX_PER_SCAN", cls.education_max_per_scan),
            preconfirm_chains_per_symbol_setup_tf=_int(
                "PRECONFIRM_CHAINS_PER_SYMBOL_SETUP_TF",
                _int("CHAINS_PER_SYMBOL_SETUP_24H",
                     cls.preconfirm_chains_per_symbol_setup_tf)),
            chains_per_symbol_setup_24h=_int(
                "CHAINS_PER_SYMBOL_SETUP_24H",
                cls.chains_per_symbol_setup_24h),
            chain_slot_gate_enabled=_bool("CHAIN_SLOT_GATE_ENABLED", cls.chain_slot_gate_enabled),
            monitor_minutes=_int("MONITOR_MINUTES", cls.monitor_minutes),
            live_styles=os.getenv("LIVE_STYLES", cls.live_styles),
            # Viva 10-10: accept both spellings — Railway Variables show a
            # truncated MONITOR_OFFSET_MI…; singular is canonical, plural falls back.
            monitor_offset_minute=_int("MONITOR_OFFSET_MINUTE", _int("MONITOR_OFFSET_MINUTES", cls.monitor_offset_minute)),
            realtime_execution_seconds=_int("REALTIME_EXECUTION_SECONDS", cls.realtime_execution_seconds),
            candidate_monitor_seconds=_int("CANDIDATE_MONITOR_SECONDS", cls.candidate_monitor_seconds),
            core_v7_setups_enabled=_bool("CORE_V7_SETUPS_ENABLED", cls.core_v7_setups_enabled),
            pinv_enabled=_bool("PINVAL_ENABLED", cls.pinv_enabled),
            albrox_enabled=_bool("ALBROX_ENABLED", cls.albrox_enabled),
            albrox_symbols=os.getenv("ALBROX_SYMBOLS", cls.albrox_symbols),
            albrox_min_spike_atr=_float("ALBROX_MIN_SPIKE_ATR", cls.albrox_min_spike_atr),
            stale_confirm_bars=_float("VIVA_STALE_CONFIRM_BARS", cls.stale_confirm_bars),
            frame_max_age_mult=_float("VIVA_FRAME_MAX_AGE_MULT", cls.frame_max_age_mult),
            liveclose_max_pct=_float("VIVA_LIVECLOSE_MAX_PCT", cls.liveclose_max_pct),
            confirm_live_tol_pct=_float("VIVA_CONFIRM_LIVE_TOL_PCT", cls.confirm_live_tol_pct),
            albrox_min_reclaim_frac=_float("ALBROX_MIN_RECLAIM_FRAC", cls.albrox_min_reclaim_frac),
            albrox_base_max_atr=_float("ALBROX_BASE_MAX_ATR", cls.albrox_base_max_atr),
            pinwall_quality_enabled=_bool(
                "PINWALL_QUALITY_ENABLED", cls.pinwall_quality_enabled),
            pinwall_quality_min_score=_float("PINWALL_QUALITY_MIN_SCORE", cls.pinwall_quality_min_score),
            pinv_min_wick_body=_float("PINVAL_MIN_WICK_BODY", cls.pinv_min_wick_body),
            pinv_max_body_frac=_float("PINVAL_MAX_BODY_FRAC", cls.pinv_max_body_frac),
            pinv_min_range_atr=_float("PINVAL_MIN_RANGE_ATR", cls.pinv_min_range_atr),
            pinv_symbols=os.getenv("PINVAL_SYMBOLS", cls.pinv_symbols),
            pinv_allowed_directions=os.getenv("PINVAL_ALLOWED_DIRECTIONS", cls.pinv_allowed_directions),
            pinv_allowed_zone_kinds=os.getenv("PINVAL_ALLOWED_ZONE_KINDS", cls.pinv_allowed_zone_kinds),
            pinv_polarity_gate_enabled=_bool("PINVAL_POLARITY_GATE_ENABLED", cls.pinv_polarity_gate_enabled),
            confirm_ceiling_gate=_bool("CONFIRM_CEILING_GATE", cls.confirm_ceiling_gate),
            risk_ladder_enabled=_bool("RISK_LADDER_ENABLED", cls.risk_ladder_enabled),
            pinv_polarity_near_atr=_float("PINVAL_POLARITY_NEAR_ATR", cls.pinv_polarity_near_atr),
            pinv_polarity_block_atr=_float("PINVAL_POLARITY_BLOCK_ATR", cls.pinv_polarity_block_atr),
            pinv_polarity_breakout_body_atr=_float("PINVAL_POLARITY_BREAKOUT_BODY_ATR", cls.pinv_polarity_breakout_body_atr),
            pinv_polarity_bypass_legacy_filters=_bool("PINVAL_POLARITY_BYPASS_LEGACY_FILTERS", cls.pinv_polarity_bypass_legacy_filters),
            alert_verdict_candles=_int("ALERT_VERDICT_CANDLES", cls.alert_verdict_candles),
            chart_log_htf=_bool("CHART_LOG_HTF", cls.chart_log_htf),
            chart_log_all=_bool("CHART_LOG_ALL", cls.chart_log_all),
            scan_offset_minute=_int("SCAN_OFFSET_MINUTE", cls.scan_offset_minute),
            educational_min_score=max(
                9, _int("EDUCATIONAL_MIN_SCORE", cls.educational_min_score)),
            execution_min_score=max(
                9, _int("EXECUTION_MIN_SCORE", cls.execution_min_score)),
            candidate_expiry_hours_swing=_int("CANDIDATE_EXPIRY_HOURS_SWING", cls.candidate_expiry_hours_swing),
            candidate_expiry_hours_grand=_int("CANDIDATE_EXPIRY_HOURS_GRAND", cls.candidate_expiry_hours_grand),
            candidate_expiry_hours_daytrade=_int("CANDIDATE_EXPIRY_HOURS_DAYTRADE", cls.candidate_expiry_hours_daytrade),
            update_min_gap_seconds=_int("UPDATE_MIN_GAP_SECONDS", cls.update_min_gap_seconds),
            candidate_expiry_hours_scalp=_int("CANDIDATE_EXPIRY_HOURS_SCALP", cls.candidate_expiry_hours_scalp),
            confirm_rr1_floor=_float("CONFIRM_RR1_FLOOR", cls.confirm_rr1_floor),
            confirm_rr2_floor=_float("CONFIRM_RR2_FLOOR", cls.confirm_rr2_floor),
            confirm_body_min_atr=_float("CONFIRM_BODY_MIN_ATR", cls.confirm_body_min_atr),
            license_min_sep_pct=_float("LICENSE_MIN_SEP_PCT", cls.license_min_sep_pct),
            confirm_require_zone_mid=_bool("CONFIRM_REQUIRE_ZONE_MID", cls.confirm_require_zone_mid),
            alt_triggers_enabled=_bool("ALT_TRIGGERS_ENABLED", cls.alt_triggers_enabled),
            alt_cluster_max_base=_int("ALT_CLUSTER_MAX_BASE", cls.alt_cluster_max_base),
            alt_cluster_min_body_atr=_float("ALT_CLUSTER_MIN_BODY_ATR", cls.alt_cluster_min_body_atr),
            alt_mtf_enabled=_bool("ALT_MTF_ENABLED", cls.alt_mtf_enabled),
            alt_fibo_confluence=_bool("ALT_FIBO_CONFLUENCE", cls.alt_fibo_confluence),
            sl_buffer_atr_swing=_float("SL_BUFFER_ATR_SWING", cls.sl_buffer_atr_swing),
            sl_buffer_atr_scalp=_float("SL_BUFFER_ATR_SCALP", cls.sl_buffer_atr_scalp),
            min_stop_pct_daytrade=_float("MIN_STOP_PCT_DAYTRADE", cls.min_stop_pct_daytrade),
            min_stop_pct_swing=_float("MIN_STOP_PCT_SWING", cls.min_stop_pct_swing),
            min_stop_pct_scalp=_float("MIN_STOP_PCT_SCALP", cls.min_stop_pct_scalp),
            min_stop_atr_daytrade=_float("MIN_STOP_ATR_DAYTRADE", cls.min_stop_atr_daytrade),
            min_stop_atr_swing=_float("MIN_STOP_ATR_SWING", cls.min_stop_atr_swing),
            min_stop_atr_scalp=_float("MIN_STOP_ATR_SCALP", cls.min_stop_atr_scalp),
            pinv_rr1_floor=_float("PINVAL_RR1_FLOOR", cls.pinv_rr1_floor),
            pinv_rr2_floor=_float("PINVAL_RR2_FLOOR", cls.pinv_rr2_floor),
            confirm_max_chase_atr=_float("CONFIRM_MAX_CHASE_ATR", cls.confirm_max_chase_atr),
            fast_break_max_chase_atr=_float("FAST_BREAK_MAX_CHASE_ATR", cls.fast_break_max_chase_atr),
            scenario_out_of_reach_atr=_float("SCENARIO_OUT_OF_REACH_ATR", cls.scenario_out_of_reach_atr),
            max_chain_heartbeats=_int("MAX_CHAIN_HEARTBEATS", cls.max_chain_heartbeats),
            skip_dead_gate_candidates=_bool("SKIP_DEAD_GATE_CANDIDATES", cls.skip_dead_gate_candidates),
            tohom_enabled=_bool("TOHOM_ENABLED", cls.tohom_enabled),
            p1234_min_adx=_float("P1234_MIN_ADX", cls.p1234_min_adx),
            experimental_p1234_enabled=_bool("EXPERIMENTAL_P1234_ENABLED", cls.experimental_p1234_enabled),
            experimental_p1234_symbols=os.getenv("EXPERIMENTAL_P1234_SYMBOLS", cls.experimental_p1234_symbols),
            experimental_tlbreak_enabled=_bool("EXPERIMENTAL_TLBREAK_ENABLED", cls.experimental_tlbreak_enabled),
            viva_tlbreak_enabled=_bool("VIVA_TLBREAK_ENABLED", cls.viva_tlbreak_enabled),
            technoclassic_enabled=_bool("TECHCLASSIC_ENABLED", cls.technoclassic_enabled),
            technoclassic_preview_alerts=_bool("TECHCLASSIC_PREVIEW_ALERTS", cls.technoclassic_preview_alerts),
            technoclassic_cooldown_hours=_float("TECHCLASSIC_COOLDOWN_HOURS", cls.technoclassic_cooldown_hours),
            technoclassic_symbols=os.getenv("TECHCLASSIC_SYMBOLS", cls.technoclassic_symbols),
            technoclassic_pattern_tfs=os.getenv("TECHCLASSIC_PATTERN_TFS", cls.technoclassic_pattern_tfs),
            technoclassic_reject_rate=_float("TECHCLASSIC_REJECT_RATE", cls.technoclassic_reject_rate),
            technoclassic_stale_atr=_float("TECHCLASSIC_STALE_ATR", cls.technoclassic_stale_atr),
            technoclassic_htf_scoring=_bool("TECHCLASSIC_HTF_SCORING", cls.technoclassic_htf_scoring),
            technoclassic_htf_cache_hours=_float("TECHCLASSIC_HTF_CACHE_HOURS", cls.technoclassic_htf_cache_hours),
            technoclassic_fade_signals=_bool("TECHCLASSIC_FADE_SIGNALS", cls.technoclassic_fade_signals),
            experimental_tlbreak_symbols=os.getenv("EXPERIMENTAL_TLBREAK_SYMBOLS", cls.experimental_tlbreak_symbols),
            tlbreak_min_adx=_float("TLBREAK_MIN_ADX", cls.tlbreak_min_adx),
            tlbreak_tp1_height_frac=_float("TLBREAK_TP1_HEIGHT_FRAC", cls.tlbreak_tp1_height_frac),
            tlbreak_tp2_height_frac=_float("TLBREAK_TP2_HEIGHT_FRAC", cls.tlbreak_tp2_height_frac),
            tlbreak_context_tf=os.getenv("TLBREAK_CONTEXT_TF", cls.tlbreak_context_tf),
            range_fraction_targets=_bool("RANGE_FRACTION_TARGETS", cls.range_fraction_targets),
            range_fraction_symbols=os.getenv("RANGE_FRACTION_SYMBOLS", cls.range_fraction_symbols),
            viva_management_profile=_bool("VIVA_MANAGEMENT_PROFILE", cls.viva_management_profile),
            account_size=_float("ACCOUNT_SIZE", cls.account_size),
            base_risk_percent=_float("RISK_PERCENT", cls.base_risk_percent),
            max_risk_percent=_float("MAX_RISK_PERCENT", cls.max_risk_percent),
            max_margin_percent=_float("MAX_MARGIN_PERCENT", cls.max_margin_percent),
            portfolio_guard_enabled=_bool("PORTFOLIO_GUARD_ENABLED", cls.portfolio_guard_enabled),
            max_signals_per_symbol_trigger=max(
                1, min(CONFIRMED_POSITION_CAP,
                       _int("MAX_SIGNALS_PER_SYMBOL_TRIGGER",
                            cls.max_signals_per_symbol_trigger))),
            max_open_trades=_int("MAX_OPEN_TRADES", cls.max_open_trades),
            max_correlated_trades=_int("MAX_CORRELATED_TRADES", cls.max_correlated_trades),
            daily_loss_limit_percent=_float("DAILY_LOSS_LIMIT_PERCENT", cls.daily_loss_limit_percent),
            partial_tp1_percent=_float("PARTIAL_TP1_PERCENT", cls.partial_tp1_percent),
            partial_tp2_percent=_float("PARTIAL_TP2_PERCENT", cls.partial_tp2_percent),
            stats_dedup_hours=_float("STATS_DEDUP_HOURS", cls.stats_dedup_hours),
            entry_fill_max_bars_daytrade=_int("ENTRY_FILL_MAX_BARS_DAYTRADE", cls.entry_fill_max_bars_daytrade),
            entry_fill_max_bars_swing=_int("ENTRY_FILL_MAX_BARS_SWING", cls.entry_fill_max_bars_swing),
            entry_fill_max_bars_scalp=_int("ENTRY_FILL_MAX_BARS_SCALP", cls.entry_fill_max_bars_scalp),
            fee_rate_percent=_float("FEE_RATE_PERCENT", cls.fee_rate_percent),
            slippage_percent=_float("SLIPPAGE_PERCENT", cls.slippage_percent),
            watchlist_top_turnover=_int("WATCHLIST_TOP_TURNOVER", cls.watchlist_top_turnover),
            watchlist_top_relative_volume=_int("WATCHLIST_TOP_RELATIVE_VOLUME", cls.watchlist_top_relative_volume),
            watchlist_max_symbols=_int("WATCHLIST_MAX_SYMBOLS", cls.watchlist_max_symbols),
            watchlist_prefilter_symbols=_int("WATCHLIST_PREFILTER_SYMBOLS", cls.watchlist_prefilter_symbols),
            watchlist_refresh_minutes=_int("WATCHLIST_REFRESH_MINUTES", cls.watchlist_refresh_minutes),
            watchlist_min_turnover_usd=_float("WATCHLIST_MIN_TURNOVER_USD", cls.watchlist_min_turnover_usd),
            watchlist_max_spread_percent=_float("WATCHLIST_MAX_SPREAD_PERCENT", cls.watchlist_max_spread_percent),
            watchlist_min_listing_days=_int("WATCHLIST_MIN_LISTING_DAYS", cls.watchlist_min_listing_days),
            watchlist_allowed_asset_classes=os.getenv("WATCHLIST_ALLOWED_ASSET_CLASSES", cls.watchlist_allowed_asset_classes),
            watchlist_max_forex_symbols=_int("WATCHLIST_MAX_FOREX_SYMBOLS", cls.watchlist_max_forex_symbols),
            watchlist_max_tradfi_symbols=_int("WATCHLIST_MAX_TRADFI_SYMBOLS", cls.watchlist_max_tradfi_symbols),
            scalp_min_turnover_usd=_float("SCALP_MIN_TURNOVER_USD", cls.scalp_min_turnover_usd),
            scalp_max_spread_percent=_float("SCALP_MAX_SPREAD_PERCENT", cls.scalp_max_spread_percent),
            bybit_timeout_seconds=_int("BYBIT_TIMEOUT_SECONDS", cls.bybit_timeout_seconds),
            bybit_min_request_interval=_float("BYBIT_MIN_REQUEST_INTERVAL", cls.bybit_min_request_interval),
            bybit_cache_seconds=_int("BYBIT_CACHE_SECONDS", cls.bybit_cache_seconds),
            run_scan_on_start=_bool("RUN_SCAN_ON_START", cls.run_scan_on_start),
            startup_message_enabled=_bool("STARTUP_MESSAGE_ENABLED", cls.startup_message_enabled),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
