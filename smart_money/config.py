"""Independent, fail-closed Smart Money Radar configuration."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Iterable

from smart_money.models import normalize_wallet


_TRUE = {"1", "true", "yes", "on"}


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() in _TRUE


def _int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _float(name: str, default: float, low: float, high: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _wallets(raw: str) -> tuple[str, ...]:
    values = []
    for token in str(raw or "").replace("\n", ",").split(","):
        token = token.strip()
        if token:
            values.append(normalize_wallet(token))
    return tuple(dict.fromkeys(values))


@dataclass(frozen=True)
class SmartMoneyConfig:
    enabled: bool = False
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    # Second channel VIVASMC-Chanel: charts for every position (set via env).
    details_chat_id: str = ""
    wallets: tuple[str, ...] = ()
    registry_limit: int = 100
    core_wallet_limit: int = 30
    live_wallet_limit: int = 10
    # Owner 2026-12-25: the WALLET lane is OFF (websocket + scans stopped)
    # until futures/spot/Ourbit-innovation are calibrated; it returns as a
    # separately built setup.  The top-50 hybrid structure (proposal C) is
    # already wired in config/selection: elite <=10 live over websocket
    # (Hyperliquid allows at most 10 unique users per IP), the next
    # (top_n - elite) wallets REST-polled in staggered cohorts so cohort
    # confirmation (<=3 wallets) stays simultaneous at poll resolution.
    wallets_enabled: bool = False
    wallet_top_n: int = 50
    wallet_poll_cohort_size: int = 10
    wallet_poll_interval_seconds: int = 120
    wallet_poll_stagger_seconds: int = 30
    discovery_enabled: bool = True
    discovery_candidate_limit: int = 60
    # Weekly top-100 discovery once the registry reaches discovery_target_registry;
    # while filling up, bounded bootstrap batches run every 15 minutes.
    discovery_interval_hours: int = 168
    discovery_bootstrap_cohorts: int = 40
    discovery_bootstrap_interval_minutes: int = 15
    allow_viva_mon_signals_destination: bool = False
    minimum_publish_registry: int = 1
    # Target qualified registry size before switching from bootstrap to weekly refresh.
    discovery_target_registry: int = 100
    publication_canary_minutes: int = 0
    queue_size: int = 256
    rest_reconcile_seconds: int = 300
    rest_registry_poll_seconds: int = 120
    ranking_interval_hours: int = 168
    report_hour_iran: int = 9
    request_weight_per_minute: int = 600
    rest_max_pages: int = 10
    reconnect_base_seconds: float = 1.0
    reconnect_max_seconds: float = 60.0
    delivery_max_attempts: int = 8
    retention_event_days: int = 14
    retention_fill_days: int = 14
    dormant_asset_days: int = 21
    minimum_closed_trades: int = 20
    minimum_altcoin_ratio: float = 0.55
    minimum_unique_altcoins: int = 3
    publish_recovered: bool = False
    # Kill switch: when true, Radar never publishes and disarms the gate.
    publication_paused: bool = True
    # Aggregate monitoring has no Telegram side effect; publication still needs
    # both the existing Telegram enable flag and the publication gate.
    aggregate_enabled: bool = True
    aggregate_poll_seconds: int = 60
    # Trailing stop is enabled by default for Smart Money aggregate V3:
    # on TP1 close 50% and move SL to entry ± 0.20%; on TP2 move SL to TP1.
    aggregate_trailing_stop_enabled: bool = True
    # Owner rule: charts are rendered for confirmed aggregate entry, TP1/TP2,
    # and final exit; per-wallet simple charts stay opt-in to bound Railway load.
    aggregate_per_wallet_charts: bool = False
    # Exclude stale/legacy holds (far in time or price from live mark) from both
    # 2-hour average entries and 3-wallet aggregate signals.
    aggregate_max_position_age_hours: int = 48
    aggregate_max_entry_deviation_pct: float = 0.08
    # Bounded chart budgets per 2-hour window (entry + TP1 + TP2 + exit = 4).
    aggregate_charts_per_symbol_window: int = 4
    aggregate_max_charts_per_window: int = 12
    # 4-tier WALLET_EXIT & whale-flip policy (owner-approved):
    #   1. Flip: >=1 selected wallet opens opposite totaling >$5M AND >=1 wallet
    #      >=$1M exits our direction within 30m (member priority) -> exit + flip.
    #   2. Single whale exit: cohort member >$3M exits -> exit even at loss.
    #   3. Consensus exit: >=3 cohort members exit -> exit even at loss.
    #   4. Profitable exit: >=1 cohort member exits & PnL >= +0.35% (>0.18% RT).
    wallet_exit_min_count: int = 3
    wallet_exit_profit_floor_pct: float = 0.0035
    whale_single_exit_usd: float = 3_000_000.0
    whale_flip_opposite_usd: float = 5_000_000.0
    whale_flip_exit_usd: float = 1_000_000.0
    whale_flip_window_minutes: int = 30
    # Silent visual separator (.webp sticker w/ text fallback) between messages.
    channel_separators_enabled: bool = True
    # Dedicated 2-hour cumulative ACTIVITY / GOLD report channel (reuses
    # mid-TF confirmed board CHAT_ID_TF_2H_4H, keeping VIVASMC-Chanel chart-only).
    activity_reports_chat_id: str = ""
    activity_reports_bot_token: str = ""
    # Phase 2: Spot Smart-Money Hunter (reuses retired CHAT_ID_SPOT, text-only).
    spot_hunter_enabled: bool = True
    spot_hunter_chat_id: str = ""
    spot_hunter_bot_token: str = ""
    spot_hunter_interval_seconds: int = 900
    # Owner 2026-12-26: owner bot-DM chat for SPOT result cards (spot
    # results never touch the channel).  Falls back to the bot ADMIN env.
    bot_owner_chat_id: str = ""
    bot_owner_bot_token: str = "" 
    # Futures order-flow engine (owner rule 2026-12-19): reuses the confirmed
    # setups channel CHAT_ID_TF_1D — no new Railway keys in the manifest.
    futures_flow_enabled: bool = True
    futures_flow_chat_id: str = ""
    futures_flow_bot_token: str = ""
    futures_flow_interval_seconds: int = 120
    # Owner 2026-12-26: win-rate (results) channel — TP-hit/final result
    # cards in the ORIGINAL ALBROX format; fired TP numbers on the main
    # confirmation cards link to the exact result messages.  Reuses the
    # long-standing CHAT_ID_RESULTS env (no new Railway key needed).
    winrate_enabled: bool = True
    winrate_chat_id: str = ""
    winrate_bot_token: str = ""
    # Owner 2026-12-29: dedicated VIP channels — futures VIP (VSM) and
    # spot VIP (VSMS).  Empty until the owner announces the two channel
    # ids; while empty, VIP confirmations publish in the normal
    # channels carrying the VIP header label (and never mix once set).
    vip_futures_chat_id: str = ""
    vip_futures_bot_token: str = ""
    vip_spot_chat_id: str = ""
    vip_spot_bot_token: str = ""
    # Owner 2026-12-25: no hard price cap (selection law is
    # volume-based: >= $500k 24h, no upper cap).
    spot_hunter_max_price_usd: float = 1_000_000_000.0
    spot_hunter_min_score: int = 65
    # Phase 3: private Ourbit Innovation Zone monitor (reuses CHAT_ID_TF_15M_1H).
    ourbit_innovation_enabled: bool = True
    ourbit_innovation_chat_id: str = ""
    ourbit_innovation_bot_token: str = ""
    # 120s poll (owner rule 2026-12-19): catches the 5m forming-bar ignition
    # within ~2-3 minutes instead of up to 5 minutes at the old 300s cadence.
    ourbit_innovation_interval_seconds: int = 120
    # Volume-ignition engine (owner 2026-12-24 re-authorization, superseding
    # the 2026-12-18 kill): label >1.5× quiet, confirm ≥1.5× starter 5m,
    # direct volume-only confirm at ≥3× quiet; SPOT + INNOV + VSM lanes.
    # Direction Engine §11 — owner 2027-01-01: activated per explicit
    # authorization; now enforces executed-flow + CVD + depth gates.
    direction_engine_enabled: bool = True
    direction_engine_shadow_mode: bool = False
    volume_ignite_enabled: bool = True
    # VIP futures capital management overlay (owner 2027-01-01): strict
    # per-position caps layered BEHIND the protective floor (floor has
    # priority).  $30 profit ceiling may be exceeded if engines signal
    # continuation, but a $15 giveback from peak closes; $15 hard loss
    # closes even before tool SL.  VIP futures only.
    vip_cap_enabled: bool = True
    vip_cap_profit_usd: float = 30.0
    vip_cap_loss_usd: float = 15.0
    vip_cap_giveback_usd: float = 15.0
    # Daily profit lock (owner 2027-01-01): when realized daily VIP PnL
    # reaches this % of ACCOUNT_USD, no new VIP positions that Tehran day.
    # Zero = disabled until calibration is done.
    vip_daily_profit_lock_pct: float = 0.0
    websocket_url: str = "wss://api.hyperliquid.xyz/ws"
    info_url: str = "https://api.hyperliquid.xyz/info"

    @classmethod
    def from_env(cls):
        registry_limit = _int("SMART_MONEY_REGISTRY_LIMIT", 100, 1, 100)
        return cls(
            enabled=_bool("SMART_MONEY_ENABLED", False),
            telegram_enabled=_bool("SMART_MONEY_TELEGRAM_ENABLED", False),
            telegram_bot_token=os.getenv("SMART_MONEY_TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.getenv("SMART_MONEY_TELEGRAM_CHAT_ID", "").strip(),
            details_chat_id=os.getenv("SMART_MONEY_DETAILS_CHAT_ID", "").strip(),
            wallets=_wallets(os.getenv("SMART_MONEY_WALLETS", "")),
            registry_limit=registry_limit,
            core_wallet_limit=_int("SMART_MONEY_CORE_WALLET_LIMIT", 30, 1, 30),
            # Official Hyperliquid documentation limits one IP to ten unique
            # users across user-specific websocket subscriptions.
            live_wallet_limit=_int("SMART_MONEY_LIVE_WALLET_LIMIT", 10, 1, 10),
            wallets_enabled=_bool("SMART_MONEY_WALLETS_ENABLED", False),
            wallet_top_n=_int("SMART_MONEY_WALLET_TOP_N", 50, 10, 300),
            wallet_poll_cohort_size=_int(
                "SMART_MONEY_WALLET_POLL_COHORT_SIZE", 10, 1, 50),
            wallet_poll_interval_seconds=_int(
                "SMART_MONEY_WALLET_POLL_INTERVAL_SECONDS", 120, 30, 3600),
            wallet_poll_stagger_seconds=_int(
                "SMART_MONEY_WALLET_POLL_STAGGER_SECONDS", 30, 0, 600),
            discovery_enabled=_bool("SMART_MONEY_DISCOVERY_ENABLED", True),
            discovery_candidate_limit=_int(
                "SMART_MONEY_DISCOVERY_CANDIDATE_LIMIT", 60, 10, 120),
            discovery_interval_hours=_int(
                "SMART_MONEY_DISCOVERY_INTERVAL_HOURS", 168, 12, 336),
            discovery_bootstrap_cohorts=_int(
                "SMART_MONEY_DISCOVERY_BOOTSTRAP_COHORTS", 40, 1, 60),
            discovery_bootstrap_interval_minutes=_int(
                "SMART_MONEY_DISCOVERY_BOOTSTRAP_INTERVAL_MINUTES", 15, 15, 360),
            allow_viva_mon_signals_destination=_bool(
                "SMART_MONEY_ALLOW_VIVA_MON_SIGNALS_DESTINATION", False),
            minimum_publish_registry=_int(
                "SMART_MONEY_MIN_PUBLISH_REGISTRY", 1, 1, 50),
            discovery_target_registry=_int(
                "SMART_MONEY_DISCOVERY_TARGET_REGISTRY",
                registry_limit, 1, registry_limit),
            publication_canary_minutes=_int(
                "SMART_MONEY_PUBLICATION_CANARY_MINUTES", 0, 0, 1440),
            queue_size=_int("SMART_MONEY_QUEUE_SIZE", 256, 16, 2048),
            rest_reconcile_seconds=_int(
                "SMART_MONEY_RECONCILE_SECONDS", 300, 60, 3600),
            rest_registry_poll_seconds=_int(
                "SMART_MONEY_REGISTRY_POLL_SECONDS", 120, 120, 21600),
            ranking_interval_hours=_int(
                "SMART_MONEY_RANKING_INTERVAL_HOURS", 168, 6, 336),
            report_hour_iran=_int("SMART_MONEY_REPORT_HOUR_IRAN", 9, 0, 23),
            request_weight_per_minute=_int(
                "SMART_MONEY_REST_WEIGHT_PER_MINUTE", 600, 60, 1000),
            rest_max_pages=_int("SMART_MONEY_REST_MAX_PAGES", 10, 1, 10),
            reconnect_base_seconds=_float(
                "SMART_MONEY_RECONNECT_BASE_SECONDS", 1.0, 0.5, 10.0),
            reconnect_max_seconds=_float(
                "SMART_MONEY_RECONNECT_MAX_SECONDS", 60.0, 5.0, 300.0),
            delivery_max_attempts=_int(
                "SMART_MONEY_DELIVERY_MAX_ATTEMPTS", 8, 1, 20),
            retention_event_days=_int(
                "SMART_MONEY_EVENT_RETENTION_DAYS", 14, 7, 365),
            retention_fill_days=_int(
                "SMART_MONEY_FILL_RETENTION_DAYS", 14, 7, 90),
            dormant_asset_days=_int(
                "SMART_MONEY_DORMANT_ASSET_DAYS", 21, 7, 180),
            minimum_closed_trades=_int(
                "SMART_MONEY_MIN_CLOSED_TRADES", 20, 5, 500),
            minimum_altcoin_ratio=_float(
                "SMART_MONEY_MIN_ALTCOIN_RATIO", 0.55, 0.0, 1.0),
            minimum_unique_altcoins=_int(
                "SMART_MONEY_MIN_UNIQUE_ALTCOINS", 3, 1, 50),
            publish_recovered=_bool("SMART_MONEY_PUBLISH_RECOVERED", False),
            publication_paused=_bool("SMART_MONEY_PUBLICATION_PAUSED", True),
            aggregate_enabled=_bool("SMART_MONEY_AGGREGATE_ENABLED", True),
            aggregate_poll_seconds=_int(
                "SMART_MONEY_AGGREGATE_POLL_SECONDS", 60, 15, 600),
            aggregate_trailing_stop_enabled=_bool(
                "SMART_MONEY_AGGREGATE_TRAILING_STOP", True),
            aggregate_per_wallet_charts=_bool(
                "SMART_MONEY_AGGREGATE_PER_WALLET_CHARTS", False),
            aggregate_max_position_age_hours=_int(
                "SMART_MONEY_AGGREGATE_MAX_POSITION_AGE_HOURS", 48, 1, 720),
            aggregate_max_entry_deviation_pct=_float(
                "SMART_MONEY_AGGREGATE_MAX_ENTRY_DEVIATION_PCT", 0.08, 0.01, 0.50),
            aggregate_charts_per_symbol_window=_int(
                "SMART_MONEY_AGGREGATE_CHARTS_PER_SYMBOL_WINDOW", 4, 0, 20),
            aggregate_max_charts_per_window=_int(
                "SMART_MONEY_AGGREGATE_MAX_CHARTS_PER_WINDOW", 12, 0, 60),
            wallet_exit_min_count=_int(
                "SMART_MONEY_WALLET_EXIT_MIN_COUNT", 3, 1, 20),
            wallet_exit_profit_floor_pct=_float(
                "SMART_MONEY_WALLET_EXIT_PROFIT_FLOOR_PCT", 0.0035, 0.0, 0.10),
            whale_single_exit_usd=_float(
                "SMART_MONEY_WHALE_SINGLE_EXIT_USD", 3_000_000.0, 100_000.0, 1_000_000_000.0),
            whale_flip_opposite_usd=_float(
                "SMART_MONEY_WHALE_FLIP_OPPOSITE_USD", 5_000_000.0, 100_000.0, 1_000_000_000.0),
            whale_flip_exit_usd=_float(
                "SMART_MONEY_WHALE_FLIP_EXIT_USD", 1_000_000.0, 50_000.0, 1_000_000_000.0),
            whale_flip_window_minutes=_int(
                "SMART_MONEY_WHALE_FLIP_WINDOW_MINUTES", 30, 1, 240),
            channel_separators_enabled=_bool(
                "SMART_MONEY_CHANNEL_SEPARATORS", True),
            activity_reports_chat_id=(
                os.getenv("ACTIVITY_REPORTS_CHAT_ID", "").strip()
                or os.getenv("CHAT_ID_TF_2H_4H", "").strip()
                or os.getenv("CHAT_ID_SWING_MID", "").strip()
            ),
            activity_reports_bot_token=(
                os.getenv("ACTIVITY_REPORTS_TELEGRAM_TOKEN", "").strip()
                or os.getenv("TELEGRAM_TOKEN", "").strip()
                or os.getenv("SMART_MONEY_TELEGRAM_BOT_TOKEN", "").strip()
            ),
            spot_hunter_enabled=_bool(
                "SMART_MONEY_SPOT_HUNTER_ENABLED", True),
            spot_hunter_chat_id=(
                os.getenv("SPOT_HUNTER_CHAT_ID", "").strip()
                or os.getenv("CHAT_ID_SPOT", "").strip()
            ),
            spot_hunter_bot_token=(
                os.getenv("SPOT_HUNTER_TELEGRAM_TOKEN", "").strip()
                or os.getenv("TELEGRAM_TOKEN", "").strip()
                or os.getenv("SMART_MONEY_TELEGRAM_BOT_TOKEN", "").strip()
            ),
            spot_hunter_interval_seconds=_int(
                "SPOT_HUNTER_INTERVAL_SECONDS", 900, 120, 7200),
            bot_owner_chat_id=(
                os.getenv("SMART_OWNER_CHAT_ID", "").strip()
                or os.getenv("TELEGRAM_OWNER_ID", "").strip()
                or os.getenv("BOT_OWNER_CHAT_ID", "").strip()
                or os.getenv("OWNER_CHAT_ID", "").strip()
                or os.getenv("CHAT_ID", "").strip()
            ),
            bot_owner_bot_token=(
                os.getenv("TELEGRAM_TOKEN", "").strip()
                or os.getenv("SMART_MONEY_TELEGRAM_BOT_TOKEN", "").strip()
            ),
            spot_hunter_max_price_usd=_float(
                "SPOT_HUNTER_MAX_PRICE_USD", 1_000_000_000.0, 0.01,
                1_000_000_000.0),
            spot_hunter_min_score=_int(
                "SPOT_HUNTER_MIN_SCORE", 65, 30, 95),
            futures_flow_enabled=_bool(
                "FUTURES_FLOW_ENABLED", True),
            futures_flow_chat_id=(
                os.getenv("FUTURES_FLOW_CHAT_ID", "").strip()
                or os.getenv("CHAT_ID_TF_1D", "").strip()
            ),
            futures_flow_bot_token=(
                os.getenv("FUTURES_FLOW_TELEGRAM_TOKEN", "").strip()
                or os.getenv("TELEGRAM_TOKEN", "").strip()
                or os.getenv("SMART_MONEY_TELEGRAM_BOT_TOKEN", "").strip()
            ),
            futures_flow_interval_seconds=_int(
                "FUTURES_FLOW_INTERVAL_SECONDS", 120, 60, 3600),
            winrate_enabled=_bool("WINRATE_ENABLED", True),
            winrate_chat_id=(
                os.getenv("WINRATE_CHAT_ID", "").strip()
                or os.getenv("CHAT_ID_RESULTS", "").strip()
            ),
            winrate_bot_token=(
                os.getenv("WINRATE_TELEGRAM_TOKEN", "").strip()
                or os.getenv("TELEGRAM_TOKEN", "").strip()
                or os.getenv("SMART_MONEY_TELEGRAM_BOT_TOKEN", "").strip()
            ),
            vip_futures_chat_id=(
                os.getenv("VIP_FUTURES_CHAT_ID", "").strip()
                or os.getenv("CHAT_ID_VIP_FUTURES", "").strip()
            ),
            vip_futures_bot_token=(
                os.getenv("VIP_FUTURES_TELEGRAM_TOKEN", "").strip()
                or os.getenv("TELEGRAM_TOKEN_VIP_FUTURES", "").strip()
            ),
            vip_spot_chat_id=(
                os.getenv("VIP_SPOT_CHAT_ID", "").strip()
                or os.getenv("CHAT_ID_VIP_SPOT", "").strip()
            ),
            vip_spot_bot_token=(
                os.getenv("VIP_SPOT_TELEGRAM_TOKEN", "").strip()
                or os.getenv("TELEGRAM_TOKEN_VIP_SPOT", "").strip()
            ),
            ourbit_innovation_enabled=_bool(
                "OURBIT_INNOVATION_ENABLED", True),
            ourbit_innovation_chat_id=(
                os.getenv("OURBIT_INNOVATION_CHAT_ID", "").strip()
                or os.getenv("CHAT_ID_TF_15M_1H", "").strip()
                or os.getenv("CHAT_ID_SWING_SHORT", "").strip()
            ),
            ourbit_innovation_bot_token=(
                os.getenv("OURBIT_INNOVATION_TELEGRAM_TOKEN", "").strip()
                or os.getenv("TELEGRAM_TOKEN", "").strip()
                or os.getenv("SMART_MONEY_TELEGRAM_BOT_TOKEN", "").strip()
            ),
            ourbit_innovation_interval_seconds=_int(
                "OURBIT_INNOVATION_INTERVAL_SECONDS", 120, 60, 3600),
            direction_engine_enabled=_bool("SMART_MONEY_DIRECTION_ENGINE_ENABLED", False),
            direction_engine_shadow_mode=_bool("SMART_MONEY_DIRECTION_ENGINE_SHADOW_MODE", True),
            volume_ignite_enabled=_bool(
                "SMART_MONEY_VOLUME_IGNITE_ENABLED", True),
            vip_cap_enabled=_bool("VIP_CAP_ENABLED", True),
            vip_cap_profit_usd=_float("VIP_CAP_PROFIT_USD", 30.0, 1.0, 1000.0),
            vip_cap_loss_usd=_float("VIP_CAP_LOSS_USD", 15.0, 1.0, 1000.0),
            vip_cap_giveback_usd=_float("VIP_CAP_GIVEBACK_USD", 15.0, 1.0, 1000.0),
            vip_daily_profit_lock_pct=_float("VIP_DAILY_PROFIT_LOCK_PCT", 0.0, 0.0, 1.0),
            websocket_url=os.getenv(
                "SMART_MONEY_HYPERLIQUID_WS_URL",
                "wss://api.hyperliquid.xyz/ws").strip(),
            info_url=os.getenv(
                "SMART_MONEY_HYPERLIQUID_INFO_URL",
                "https://api.hyperliquid.xyz/info").strip(),
        )

    def activation_errors(self, *, existing_channel_ids: Iterable[str] = (),
                          viva_mon_signals_chat_id: str = "",
                          legacy_journal_explicitly_disabled: bool = False,
                          viva_bot_token: str = "") -> list[str]:
        if not self.enabled:
            return []
        errors = []
        if not self.wallets and not self.discovery_enabled:
            errors.append("wallet registry is empty and daily discovery is disabled")
        if len(self.wallets) > self.registry_limit:
            errors.append("wallet registry exceeds configured limit")
        if self.core_wallet_limit > self.registry_limit:
            errors.append("Tier A core limit exceeds registry limit")
        if self.minimum_publish_registry > self.registry_limit:
            errors.append("publication minimum exceeds registry limit")
        if self.discovery_target_registry > self.registry_limit:
            errors.append("discovery target exceeds registry limit")
        if self.live_wallet_limit > 10:
            errors.append("Hyperliquid permits at most 10 unique websocket users per IP")
        if self.wallet_top_n < self.live_wallet_limit:
            errors.append("wallet_top_n must cover the elite live limit")
        if self.wallet_poll_cohort_size < 1:
            errors.append("wallet poll cohort size must be positive")
        if self.websocket_url != "wss://api.hyperliquid.xyz/ws":
            errors.append("only the official Hyperliquid mainnet WebSocket is allowed")
        if self.info_url != "https://api.hyperliquid.xyz/info":
            errors.append("only the official Hyperliquid mainnet info API is allowed")
        if not os.getenv("DATABASE_URL"):
            errors.append("durable DATABASE_URL is required; Telegram is not a state store")
        if self.telegram_enabled:
            if not self.telegram_bot_token or not self.telegram_chat_id:
                errors.append("dedicated Smart Money Telegram credentials are incomplete")
            if not self.details_chat_id:
                errors.append("VIVASMC-Chanel details chat id is required for position charts")
            elif self.details_chat_id == self.telegram_chat_id:
                errors.append("details channel must differ from the VIVA-MON-SIGNALS channel")
            if not viva_bot_token:
                errors.append("the current VIVA bot token is unavailable for same-bot proof")
            elif self.telegram_bot_token != str(viva_bot_token):
                errors.append("Smart Money must use the same current VIVA Telegram bot")
            protected = {str(value).strip() for value in existing_channel_ids if str(value).strip()}
            collision = bool(
                self.telegram_chat_id and self.telegram_chat_id in protected)
            destination = str(viva_mon_signals_chat_id or "").strip()
            destination_opt_in = bool(
                self.allow_viva_mon_signals_destination
                and destination and self.telegram_chat_id == destination
                and legacy_journal_explicitly_disabled)
            if not destination:
                errors.append("VIVA-MON-SIGNALS destination is unavailable")
            elif self.telegram_chat_id != destination:
                errors.append("Smart Money must target the exact VIVA-MON-SIGNALS channel")
            if not self.allow_viva_mon_signals_destination:
                errors.append("VIVA-MON-SIGNALS destination requires explicit opt-in")
            if not legacy_journal_explicitly_disabled:
                errors.append("legacy VIVA-MON-SIGNALS journal is not explicitly disabled")
            if collision and not destination_opt_in:
                errors.append("Smart Money destination matches an active VIVA channel")
        return errors

    @property
    def live_wallets(self) -> tuple[str, ...]:
        return self.wallets[:self.live_wallet_limit]
