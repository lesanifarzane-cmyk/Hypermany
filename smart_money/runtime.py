"""Crash-isolated Smart Money Radar runtime.

The runtime performs no trading and has no signing/private-key path. It starts
only behind ``SMART_MONEY_ENABLED``, returns control to VIVA immediately, and
contains every network/database failure inside its own daemon threads.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from smart_money.analytics import (
    ANALYTICS_STATE_VERSION, apply_fill_to_analytics, apply_funding_to_analytics,
    clear_analytics_reason, mark_analytics_incomplete,
    metrics_from_state, new_analytics_state, trim_analytics_state,
)
from smart_money.classifier import classify_fill
from smart_money.config import SmartMoneyConfig
from smart_money.discovery import run_discovery, select_verified
from smart_money.formatting import format_daily_report
from smart_money.hyperliquid import (
    HyperliquidError, HyperliquidPublicClient, order_fill_rows, parse_fill,
)
from smart_money.ids import daily_report_identity, position_identity
from smart_money.models import (
    EventOrigin, MarketKind, PositionState, WalletMetrics,
)
from smart_money.selection import (
    TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO, rank_tiered_wallet_metrics,
    selection_eligible, strict_alt_core_eligible,
)
from smart_money.store import SqlRadarStore
from smart_money.telegram import (ChannelSeparatorHelper, DedicatedTelegramPublisher,
                                  DetailsChartPublisher, OutboxWorker,
                                  SimpleChannelPublisher)
from smart_money.charts import make_symbol_resolver
from smart_money.tiers import make_signal_gate
from smart_money.aggregate_runtime import AggregateCoordinator, AggregateOutboxWorker

_RESOLVER = None


def _ourbit_resolver():
    global _RESOLVER
    if _RESOLVER is None:
        _RESOLVER = make_symbol_resolver()
    return _RESOLVER


logger = logging.getLogger("smart_money.runtime")
_IRAN = ZoneInfo("Asia/Tehran")
_RUNTIME_LEASE_TTL_MS = 90_000
_RUNTIME_LEASE_HANDOFF_SECONDS = 240.0
_RUNTIME_LEASE_RETRY_SECONDS = 5.0
_PUBLICATION_GATE_INTERVAL_SECONDS = 120.0


@dataclass
class RuntimeStatus:
    enabled: bool = False
    running: bool = False
    lease_owner: bool = False
    phase: str = "DISABLED"
    live_wallets: tuple[str, ...] = ()
    last_error: str = ""
    last_reconcile_ms: int = 0
    last_registry_poll_ms: int = 0
    last_discovery_ms: int = 0
    registry_count: int = 0
    qualified_registry_count: int = 0
    tier_a_count: int = 0
    tier_b_count: int = 0
    diamond_count: int = 0
    gold_count: int = 0
    silver_count: int = 0
    exact_entry_count: int = 0
    telegram_destination_verified: bool = False
    telegram_publication_ready: bool = False
    publication_canary_started_ms: int = 0
    queue_depth: int = 0
    dropped_to_recovery: int = 0
    started_at_ms: int = 0
    counters: dict[str, int] = field(default_factory=dict)

    def snapshot(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled, "running": self.running,
            "lease_owner": self.lease_owner, "phase": self.phase,
            "live_wallets": list(self.live_wallets),
            "last_error": self.last_error,
            "last_reconcile_ms": self.last_reconcile_ms,
            "last_registry_poll_ms": self.last_registry_poll_ms,
            "last_discovery_ms": self.last_discovery_ms,
            "registry_count": self.registry_count,
            "qualified_registry_count": self.qualified_registry_count,
            "tier_a_count": self.tier_a_count,
            "tier_b_count": self.tier_b_count,
            "diamond_count": self.diamond_count,
            "gold_count": self.gold_count,
            "silver_count": self.silver_count,
            "exact_entry_count": self.exact_entry_count,
            "telegram_destination_verified": self.telegram_destination_verified,
            "telegram_publication_ready": self.telegram_publication_ready,
            "publication_canary_started_ms": self.publication_canary_started_ms,
            "queue_depth": self.queue_depth,
            "dropped_to_recovery": self.dropped_to_recovery,
            "started_at_ms": self.started_at_ms,
            "counters": dict(self.counters),
        }


class SmartMoneyRuntime:
    def __init__(self, config: SmartMoneyConfig, *,
                 store: SqlRadarStore | None = None,
                 client: HyperliquidPublicClient | None = None):
        self.config = config
        self.store = store or SqlRadarStore()
        if client is not None:
            self.client = client
            self.discovery_client = client
        else:
            self.client = HyperliquidPublicClient(
                info_url=config.info_url, websocket_url=config.websocket_url,
                weight_per_minute=config.request_weight_per_minute,
                max_retries=1)
            reserve = max(20, min(
                120, config.request_weight_per_minute // 5))
            self.discovery_client = HyperliquidPublicClient(
                info_url=config.info_url, websocket_url=config.websocket_url,
                weight_per_minute=config.request_weight_per_minute,
                limiter=self.client.limiter, background_reserve=reserve,
                max_retries=3)
        self.stop_event = threading.Event()
        self.status = RuntimeStatus(enabled=config.enabled)
        self._owner_id = uuid.uuid4().hex
        self._supervisor: threading.Thread | None = None
        self._workers: list[threading.Thread] = []
        self._queue: queue.Queue[tuple[str, dict[str, Any], EventOrigin]] = \
            queue.Queue(maxsize=config.queue_size)
        self._process_lock = threading.RLock()
        self._maintenance_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._analytics: dict[str, dict[str, Any]] = {}
        self._rankings_dirty_wallets: set[str] = set()
        self._metrics_digests: dict[str, str] = {}
        self._last_rank_signature: tuple[Any, ...] | None = None
        self._last_rankings_recompute_ms: int = 0
        self._needs_reconcile = threading.Event()
        self._stream_rotate = threading.Event()
        self._stream_connected_once = False
        self._discovery_not_before_ms = 0
        self._publication_ready = threading.Event()
        self._publication_disarm_applied = False
        self._aggregate_publisher = None
        self._aggregate_details_publisher = None
        self._aggregate_coordinator = (
            AggregateCoordinator(
                self.store, bundle_loader=self._aggregate_bundle,
                poll_seconds=config.aggregate_poll_seconds,
                details_enabled=bool(config.telegram_enabled and config.details_chat_id),
                trailing_stop_enabled=bool(config.aggregate_trailing_stop_enabled),
                max_position_age_ms=int(config.aggregate_max_position_age_hours) * 3_600_000,
                max_entry_deviation=Decimal(str(config.aggregate_max_entry_deviation_pct)),
                charts_per_symbol_window=int(config.aggregate_charts_per_symbol_window),
                max_charts_per_window=int(config.aggregate_max_charts_per_window),
                wallet_exit_min_count=int(config.wallet_exit_min_count),
                wallet_exit_profit_floor_pct=float(config.wallet_exit_profit_floor_pct),
                whale_single_exit_usd=float(config.whale_single_exit_usd),
                whale_flip_opposite_usd=float(config.whale_flip_opposite_usd),
                whale_flip_exit_usd=float(config.whale_flip_exit_usd),
                whale_flip_window_ms=int(config.whale_flip_window_minutes) * 60_000)
            if config.aggregate_enabled else None)

    def _aggregate_bundle(self, asset: str):
        """Use Ourbit first and share the Radar client's Hyperliquid limiter."""
        from smart_money.albrox import (
            fetch_hyperliquid_bundle, fetch_smart_money_bundle,
        )
        return fetch_smart_money_bundle(
            asset,
            hyperliquid_loader=lambda coin: fetch_hyperliquid_bundle(
                coin, client=self.client))

    def start(self) -> bool:
        if not self.config.enabled:
            self.status.phase = "DISABLED"
            return False
        if self._supervisor and self._supervisor.is_alive():
            return True
        self.status.started_at_ms = _now_ms()
        self.status.running = True
        self.status.phase = "STARTING"
        self._supervisor = threading.Thread(
            target=self._run_supervisor, daemon=True,
            name="smart-money-supervisor")
        self._supervisor.start()
        return True

    def stop(self, timeout: float = 10.0) -> None:
        self.stop_event.set()
        if self._supervisor and self._supervisor.is_alive():
            self._supervisor.join(max(0.1, timeout))
        self.status.running = False
        self.status.phase = "STOPPED"

    def snapshot(self) -> dict[str, Any]:
        self.status.queue_depth = self._queue.qsize()
        data = self.status.snapshot()
        data["telegram_enabled"] = bool(self.config.telegram_enabled)
        data["publication_paused"] = bool(self.config.publication_paused)
        return data

    def _acquire_runtime_lease(
            self, *, wait_seconds: float = _RUNTIME_LEASE_HANDOFF_SECONDS,
            retry_seconds: float = _RUNTIME_LEASE_RETRY_SECONDS) -> bool:
        """Wait through one bounded rolling-deploy lease handoff."""
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        contended = False
        while not self.stop_event.is_set():
            try:
                acquired = self.store.acquire_lease(
                    "smart_money_runtime", self._owner_id,
                    ttl_ms=_RUNTIME_LEASE_TTL_MS)
            except Exception as exc:
                self.status.last_error = f"lease_acquire:{type(exc).__name__}:{exc}"[:500]
                logger.warning("smart_money_lease_acquire_error error=%s", str(exc)[:200])
                acquired = False
            if acquired:
                self.status.lease_owner = True
                if contended:
                    self._inc("lease_handoff_acquired")
                return True
            if not contended:
                contended = True
                self._inc("lease_handoff_contended")
            self.status.phase = "WAITING_FOR_RUNTIME_LEASE"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if self.stop_event.wait(min(
                    max(0.01, float(retry_seconds)), remaining)):
                break
        self.status.phase = "STANDBY_OTHER_REPLICA"
        self.status.last_error = (
            "smart money singleton lease remained owned after bounded handoff")
        self.status.running = False
        return False

    def _run_supervisor(self) -> None:
        telegram_publisher = None
        details_publisher = None
        try:
            self.store.init_schema()
            if not self._acquire_runtime_lease():
                return
            # Discovery/bootstrap can exceed the 90-second lease TTL. Renew
            # immediately in an isolated worker before any remote history work
            # so a second replica cannot activate a duplicate publisher.
            self._start_worker("smart-money-lease", self._lease_worker)
            # Owner 2026-12-25: the WALLET lane (websocket + scans) is OFF
            # until futures/spot/Ourbit-innovation are calibrated.  The
            # spot/flow/innovation lanes below are unaffected.  The top-50
            # hybrid structure (elite live + REST cohorts) is ready in
            # config/selection for the follow-up wallet build.
            wallets_on = bool(self.config.wallets_enabled)
            if not wallets_on:
                logger.info(
                    "smart_money_wallets_disabled reason=owner_calibration_hold "
                    "top_n=%s elite_live=%s",
                    int(getattr(self.config, "wallet_top_n", 50) or 50),
                    int(getattr(self.config, "live_wallet_limit", 10) or 10))
            if self.config.telegram_enabled:
                def _verify_with_retry(fn, label: str) -> None:
                    delays = (2.0, 4.0, 0.0)
                    for attempt, delay in enumerate(delays, start=1):
                        try:
                            fn()
                            return
                        except Exception as exc:
                            is_retryable = bool(getattr(exc, "retryable", False))
                            if not is_retryable or delay <= 0:
                                raise
                            wait_s = max(delay, float(getattr(exc, "retry_after_seconds", 0) or 0))
                            logger.warning(
                                "smart_money_verify_retry label=%s attempt=%d wait=%ss error=%s",
                                label, attempt, round(wait_s, 1), str(exc)[:180],
                            )
                            if self.stop_event.wait(min(wait_s, 15.0)):
                                raise

                telegram_publisher = DedicatedTelegramPublisher(
                    self.config.telegram_bot_token,
                    self.config.telegram_chat_id)
                _verify_with_retry(
                    lambda: telegram_publisher.verify_destination(enforce_title=False),
                    "primary",
                )
                self.status.telegram_destination_verified = True
                details_publisher = DetailsChartPublisher(
                    self.config.telegram_bot_token, self.config.details_chat_id)
                _verify_with_retry(
                    lambda: details_publisher.verify_destination(enforce_title=False),
                    "details",
                )
                self._inc("telegram_destination_verified")
                self._aggregate_publisher = telegram_publisher
                self._aggregate_details_publisher = details_publisher
                if self._aggregate_coordinator is not None:
                    self._aggregate_coordinator.details_enabled = True
            for wallet in self.config.wallets:
                self.store.upsert_wallet(wallet, selected=True)
            if (wallets_on and self.config.discovery_enabled
                    and not self.store.list_wallets(selected_only=True)):
                self.status.phase = "DISCOVERING_INITIAL_REGISTRY"
                try:
                    self._run_discovery_once(activate=False)
                except Exception as exc:
                    self.status.last_error = f"initial-discovery:{exc}"[:500]
                    self._inc("discovery_failed")
                    self._discovery_not_before_ms = _now_ms() + 900_000
                    logger.exception("smart_money_initial_discovery_failed")
            registry_rows = self._refresh_registry_status()
            # A discovery run has already persisted complete official analytics.
            # Only explicit/legacy rows without such state need the expensive
            # one-time history bootstrap.
            bootstrap_targets = [
                str(row.get("wallet") or "") for row in registry_rows
                if (not dict(row.get("analytics_state") or {})
                    or int(dict(row.get("analytics_state") or {}).get(
                        "version") or 0) != ANALYTICS_STATE_VERSION)]
            if not wallets_on:
                bootstrap_targets = []
            if bootstrap_targets:
                self.status.phase = "BOOTSTRAPPING"
                self._bootstrap_registry(bootstrap_targets)
            else:
                for row in registry_rows:
                    wallet = str(row.get("wallet") or "")
                    if wallet:
                        self._analytics[wallet] = dict(
                            row.get("analytics_state") or new_analytics_state())
            # Restore the persisted live set immediately. Wallets that are
            # already baselined in the durable store never wait behind the
            # full registry after a restart or deploy.
            restored_live = self._select_live_wallets()
            self.status.live_wallets = tuple(restored_live)
            self.store.set_live_wallets(restored_live)
            baselined = {str(row.get("wallet") or "") for row in registry_rows
                         if bool(row.get("baseline_complete"))}
            self.status.phase = "BASELINING_REGISTRY"
            for wallet in (self._registry_wallets() if wallets_on else ()):
                if self.stop_event.is_set():
                    break
                if wallet in baselined:
                    continue
                try:
                    self._reconcile_wallet(wallet, initial=True)
                except Exception as exc:
                    self.status.last_error = f"baseline:{wallet}:{exc}"[:500]
                    self._inc("baseline_wallet_failed")
                    logger.warning(
                        "smart_money_wallet_baseline_failed wallet=%s error=%s",
                        wallet, str(exc)[:200])
            # Boot-time ranking refresh (before live selection): stored selection
            # tiers/ranks written under the previous registry cap can disagree
            # with the current decisions, which keeps the publication gate
            # disarmed until the 24h ranking worker runs (observed 2026-12-15).
            # Recompute once from the same stored analytics; the worker is unchanged.
            if wallets_on:
                try:
                    with self._maintenance_lock:
                        self._recompute_rankings(_now_ms())
                    self._inc("boot_ranking_refreshed")
                except Exception as exc:
                    self.status.last_error = f"boot-ranking:{exc}"[:500]
                    logger.exception("smart_money_boot_ranking_failed")
            registry_rows = self._refresh_registry_status()
            live_wallets = self._select_live_wallets()
            self.status.live_wallets = tuple(live_wallets)
            self.store.set_live_wallets(live_wallets)
            self.status.phase = (
                "RUNNING" if registry_rows else "RUNNING_NO_VERIFIED_REGISTRY")
            if wallets_on:
                self._start_worker("smart-money-fill-worker", self._fill_worker)
                self._start_worker("smart-money-reconcile", self._reconcile_worker)
                self._start_worker("smart-money-rest-registry", self._rest_registry_worker)
                self._start_worker("smart-money-ranking", self._ranking_worker)
                if self.config.discovery_enabled:
                    self._start_worker("smart-money-discovery", self._discovery_worker)
                self._start_worker("smart-money-report", self._report_worker)
                if self._aggregate_coordinator is not None:
                    self._start_worker(
                        "smart-money-aggregate", self._aggregate_worker)
            if self.config.telegram_enabled:
                if telegram_publisher is None:
                    raise RuntimeError("Telegram destination proof was not completed")
                if wallets_on:
                    self._start_worker(
                        "smart-money-publication-gate",
                        self._publication_gate_worker)
                    outbox = OutboxWorker(
                        self.store, telegram_publisher,
                        max_attempts=self.config.delivery_max_attempts,
                        details=details_publisher,
                        symbol_resolver=_ourbit_resolver(),
                        signal_gate=make_signal_gate(self.store),
                        aggregate_only=bool(self.config.aggregate_enabled),
                        per_wallet_charts=bool(self.config.aggregate_per_wallet_charts))
                    self._start_worker(
                        "smart-money-outbox",
                        lambda: self._outbox_worker(outbox))
                shared_separator = (
                    ChannelSeparatorHelper()
                    if self.config.channel_separators_enabled else None
                )
                activity_reports_publisher = self._build_activity_reports_publisher()
                if wallets_on and self.config.aggregate_enabled:
                    aggregate_outbox = AggregateOutboxWorker(
                        self.store, telegram_publisher,
                        details=details_publisher,
                        max_attempts=self.config.delivery_max_attempts,
                        separator=shared_separator,
                        activity_reports=activity_reports_publisher)
                    self._start_worker(
                        "smart-money-aggregate-outbox",
                        lambda: aggregate_outbox.run(
                            self.stop_event, ready=self._can_publish_aggregate,
                            poll_seconds=10.0))
                elif wallets_on and (activity_reports_publisher or details_publisher) is not None:
                    # When aggregate mode is disabled, deliver 2-hour GOLD summary
                    # to the dedicated reports board (falling back to VIVASMC-Chanel).
                    gold_target = activity_reports_publisher or details_publisher
                    self._start_worker(
                        "smart-money-gold-report",
                        lambda: self._gold_report_worker(gold_target))
                # Each feature starts independently: one failure must never
                # take the sibling workers down with it (2026-12-22).
                # Owner 2026-12-18: the volume-ignite engine (SPOT + INNOV
                # lanes) is KILLED COMPLETELY — it flooded channels with junk
                # cards (meme/leveraged/collapsed tokens, penny volumes,
                # wrong token/USD units) and burned heavy Railway CPU.  The
                # SPOT channel carries exactly ONE family of cards — Spot
                # Hunter (new format, Ourbit spot) — and the INNOVATION zone
                # carries the separate OurbitInnovationWorker.  Only the new
                # format and rules run.
                for _starter in (
                    lambda: self._maybe_start_spot_hunter(shared_separator),
                    lambda: self._maybe_start_ourbit_innovation(shared_separator),
                    lambda: self._maybe_start_futures_flow(shared_separator),
                    lambda: self._maybe_start_volume_ignite(shared_separator),
                ):
                    try:
                        _starter()
                    except Exception:
                        logger.exception("smart_money_starter_failed")
            if wallets_on:
                self._start_worker(
                    "smart-money-websocket", self._websocket_worker)
            while not self.stop_event.wait(1.0):
                self.status.queue_depth = self._queue.qsize()
        except Exception as exc:
            self.status.last_error = f"{type(exc).__name__}: {exc}"[:500]
            self.status.phase = "FAILED_ISOLATED"
            logger.exception("smart_money_runtime_failed_isolated")
        finally:
            self.stop_event.set()
            if self.status.lease_owner:
                try:
                    self.store.release_lease("smart_money_runtime", self._owner_id)
                except Exception:
                    logger.exception("smart_money_lease_release_failed")
            self.status.lease_owner = False
            self.status.running = False

    def _start_worker(self, name: str, target) -> None:
        def guarded():
            try:
                target()
            except Exception as exc:
                self.status.last_error = f"{name}:{type(exc).__name__}:{exc}"[:500]
                logger.exception("smart_money_worker_failed name=%s", name)
                # A worker failure does not touch the scanner. Reconciliation,
                # lease and websocket failures are serious enough to stop only
                # this feature so another replica/restart can recover safely.
                if name in {"smart-money-lease", "smart-money-websocket"}:
                    self.stop_event.set()
        thread = threading.Thread(target=guarded, daemon=True, name=name)
        thread.start()
        self._workers.append(thread)

    def _quality_decisions(self, rows: list[dict[str, Any]]):
        metrics = []
        for row in rows:
            if (not bool(row.get("baseline_complete"))
                    or int(row.get("rank_value") or 0) <= 0):
                continue
            try:
                item = WalletMetrics.from_dict(row.get("metrics") or {})
            except Exception:
                continue
            if selection_eligible(item):
                metrics.append(item)
        return rank_tiered_wallet_metrics(
            metrics, registry_limit=self.config.registry_limit,
            core_limit=self.config.core_wallet_limit)

    def _refresh_registry_status(self) -> list[dict[str, Any]]:
        from smart_money.tiers import DIAMOND, GOLD, SILVER, wallet_tier
        rows = self.store.list_wallets(selected_only=True)
        decisions = self._quality_decisions(rows)
        self.status.registry_count = len(rows)
        self.status.qualified_registry_count = len(decisions)
        self.status.tier_a_count = sum(
            decision.tier == TIER_A_ALT_CORE for decision in decisions)
        self.status.tier_b_count = sum(
            decision.tier == TIER_B_PROVEN_CRYPTO for decision in decisions)
        diamond = gold = silver = exact = 0
        for row in rows:
            metrics = row.get("metrics") or {}
            if bool(metrics.get("exact_entry")):
                exact += 1
            if str(row.get("selection_tier") or "") not in {
                    TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO}:
                continue
            tier = wallet_tier(metrics)
            if tier == DIAMOND:
                diamond += 1
            elif tier == GOLD:
                gold += 1
            elif tier == SILVER:
                silver += 1
        self.status.diamond_count = diamond
        self.status.gold_count = gold
        self.status.silver_count = silver
        self.status.exact_entry_count = exact
        return rows

    def _ranked_registry_wallets(self) -> list[str]:
        return [str(row.get("wallet") or "")
                for row in self.store.list_wallets(selected_only=True)
                if int(row.get("rank_value") or 0) > 0
                and str(row.get("wallet") or "")]

    def _registry_wallets(self) -> list[str]:
        return [str(row.get("wallet") or "")
                for row in self.store.list_wallets(selected_only=True)
                if str(row.get("wallet") or "")]

    def _disarm_publication(self) -> None:
        was_ready = self._publication_ready.is_set()
        self._publication_ready.clear()
        self.status.telegram_publication_ready = False
        self.status.publication_canary_started_ms = 0
        if was_ready:
            self._inc("telegram_publication_disarmed")
        if not self._publication_disarm_applied:
            skipped = self.store.disarm_publication_backlog()
            if skipped:
                self._inc("publication_backlog_skipped")
            self._publication_disarm_applied = True

    def _evaluate_publication_gate(self, *, now_ms: int | None = None) -> bool:
        if self.config.publication_paused:
            self._disarm_publication()
            return False
        rows = self._refresh_registry_status()
        active_rows = [row for row in rows
                       if int(row.get("rank_value") or 0) > 0]
        decisions = self._quality_decisions(rows)
        decision_tiers = {
            decision.metrics.wallet: decision.tier for decision in decisions}

        def _tier_compatible(row: Mapping[str, Any]) -> bool:
            w = str(row.get("wallet") or "")
            stored_tier = str(row.get("selection_tier") or "")
            decided_tier = decision_tiers.get(w) or ""
            if (stored_tier == decided_tier
                    and stored_tier in {TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO}):
                return True
            # When a Tier A wallet temporarily drops to rank_value=0 on a live
            # analytics mismatch, rank_tiered_wallet_metrics promotes a qualified
            # Tier B reserve wallet into the open core slot. Do not disarm
            # Telegram publication (causing 10-25 min delivery lag) over that
            # strictly upward promotion while every active wallet is eligible.
            if stored_tier == TIER_B_PROVEN_CRYPTO and decided_tier == TIER_A_ALT_CORE:
                return True
            return False

        healthy = bool(
            self.config.telegram_enabled
            and self.status.telegram_destination_verified
            and len(decisions) >= self.config.minimum_publish_registry
            and any(decision.tier == TIER_A_ALT_CORE
                    and strict_alt_core_eligible(decision.metrics)
                    for decision in decisions)
            and self.status.last_reconcile_ms > 0
            and len(decisions) == len(active_rows)
            and all(_tier_compatible(row) for row in active_rows)
        )
        now = int(now_ms or _now_ms())
        if not healthy:
            self._disarm_publication()
            return False
        self._publication_disarm_applied = False
        if self.status.publication_canary_started_ms <= 0:
            self.status.publication_canary_started_ms = now
            self._inc("publication_canary_started")
            if self.config.publication_canary_minutes > 0:
                return False
        canary_ms = self.config.publication_canary_minutes * 60_000
        if now - self.status.publication_canary_started_ms < canary_ms:
            return False
        if not self._publication_ready.is_set():
            self._publication_ready.set()
            self.status.telegram_publication_ready = True
            self._inc("telegram_publication_armed")
        return True

    def _can_publish_aggregate(self) -> bool:
        return bool(
            self.config.telegram_enabled
            and not self.config.publication_paused
            and self._publication_ready.is_set()
        )

    def _send_one_shot_channel_ping(
        self, *, label: str, tag: str, pub, chat_title: str, text: str,
        kv_get, kv_set,
    ) -> bool:
        """Send a one-shot channel verification ping guarded by ``bot_kv``."""
        if self.config.publication_paused:
            return False
        kv_key = f"sm_channel_test_ping_v1:{label}:{tag}"
        try:
            if kv_get(kv_key, None):
                return False
        except Exception as exc:
            logger.warning("smart_money_%s_ping_kv_read_failed error=%s", label, str(exc)[:140])
            return False
        try:
            mid = pub.send(text)
        except Exception as exc:
            self._inc(f"{label}_errors")
            logger.warning("smart_money_%s_ping_failed error=%s", label, str(exc)[:160])
            return False
        try:
            kv_set(kv_key, {
                "ts_ms": int(time.time() * 1000),
                "chat_id": str(getattr(pub, "chat_id", "")),
                "title": str(chat_title or ""),
                "message_id": int(mid or 0),
                "tag": tag,
            })
        except Exception as exc:
            logger.warning("smart_money_%s_ping_kv_write_failed error=%s", label, str(exc)[:140])
        self._inc(f"{label}_test_sent")
        logger.info("smart_money_%s_ping_sent chat=%s title=%s mid=%s", label, pub.chat_id, chat_title, mid)
        return True

    def _build_activity_reports_publisher(self) -> SimpleChannelPublisher | None:
        """Build the dedicated 2-hour cumulative ACTIVITY/GOLD report publisher."""
        chat_id = str(self.config.activity_reports_chat_id or "").strip()
        token = str(self.config.activity_reports_bot_token or "").strip()
        if not chat_id or not token:
            return None
        if chat_id in {
            str(self.config.telegram_chat_id or "").strip(),
            str(self.config.details_chat_id or "").strip(),
            str(self.config.spot_hunter_chat_id or "").strip(),
            str(self.config.ourbit_innovation_chat_id or "").strip(),
        }:
            logger.info("smart_money_activity_reports_fallback reason=chat_collision")
            return None
        try:
            pub = SimpleChannelPublisher(token, chat_id, label="activity-reports")
            chat_info = pub.verify_can_post()
        except Exception as exc:
            logger.warning("smart_money_activity_reports_verify_failed error=%s", str(exc)[:180])
            return None
        chat_title = str((chat_info or {}).get("title") or "") if isinstance(chat_info, dict) else ""
        from database.bot_kv import get_json, set_json
        self._send_one_shot_channel_ping(
            label="activity_reports",
            tag="20261217-pr19",
            pub=pub,
            chat_title=chat_title,
            text=(
                "📊 <b>VIVA-HYPERMONEY-SIGNALS · 2H REPORT</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "✅ <b>تایید مسیر جدید گزارش‌های هر ۲ ساعت</b>\n"
                "از این پس گزارش‌های تجمعی هر ۲ ساعت پوزیشن‌های اسمارت مانی (2H REPORT) در این کانال منتشر می‌شوند.\n"
                "• هشدارهای Spot Hunter به کانال اصلی اسپات بازگردانده شدند.\n"
                "• چارت‌ها و جزئیات هر پوزیشن همچنان در کانال VIVASMC-Chanel ارسال می‌شوند.\n"
                "• پیام‌های قدیمی ALBROX / TL_BREAK در این کانال متوقف هستند.\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "⚡ <b>VIVA-MON-SIGNALS</b>"
            ),
            kv_get=get_json,
            kv_set=set_json,
        )
        logger.info("smart_money_activity_reports_ready chat=%s title=%s", chat_id, chat_title)
        return pub

    def _maybe_start_spot_hunter(self, separator: ChannelSeparatorHelper | None) -> None:
        """Start the isolated Spot Hunter thread when CHAT_ID_SPOT is retired."""
        if not self.config.spot_hunter_enabled or self.config.publication_paused:
            return
        chat_id = str(self.config.spot_hunter_chat_id or "").strip()
        token = str(self.config.spot_hunter_bot_token or "").strip()
        if not chat_id or not token:
            logger.info("smart_money_spot_hunter_skipped reason=missing_chat_or_token")
            return
        legacy_spot_chat = str(os.getenv("CHAT_ID_SPOT", "") or "").strip()
        legacy_spot = str(os.getenv("SPOT_ENGINE_ENABLED", "0") or "0").strip().lower()
        if legacy_spot_chat and chat_id == legacy_spot_chat and legacy_spot in {"1", "true", "on", "yes"}:
            logger.info("smart_money_spot_hunter_skipped reason=legacy_spot_enabled")
            return
        # Never collide with Futures primary, details, 2H reports, or Innovation Zone channels.
        if chat_id in {
            str(self.config.telegram_chat_id or "").strip(),
            str(self.config.details_chat_id or "").strip(),
            str(self.config.activity_reports_chat_id or "").strip(),
            str(self.config.ourbit_innovation_chat_id or "").strip(),
        }:
            logger.warning("smart_money_spot_hunter_skipped reason=chat_collision")
            return
        try:
            pub = SimpleChannelPublisher(token, chat_id, label="spot-hunter")
            chat_info = pub.verify_can_post()
        except Exception as exc:
            logger.warning("smart_money_spot_hunter_verify_failed error=%s", str(exc)[:180])
            return
        chat_title = str((chat_info or {}).get("title") or "") if isinstance(chat_info, dict) else ""
        from database.bot_kv import get_json, set_json
        from smart_money.spot_hunter import (SpotHunterConfig,
                                             SpotHunterWorker,
                                             spot_depth_ourbit_first)
        self._send_one_shot_channel_ping(
            label="spot_hunter",
            tag="20261217-pr19",
            pub=pub,
            chat_title=chat_title,
            text=(
                "🟢 <b>VIVA-HYPERMONEY-SIGNALS · SPOT HUNTER</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "✅ <b>بازگشت مسیر Spot Hunter به کانال اسپات</b>\n"
                "هشدارهای شکار اسپات (Spot Hunter) مجدداً در همین کانال اسپات منتشر می‌شوند.\n"
                "• این یک پیام تست یک‌باره برای تایید مسیر است.\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "⚡ <b>VIVA-MON-SPOT</b>"
            ),
            kv_get=get_json,
            kv_set=set_json,
        )
        from data.ourbit_spot import get_ourbit_spot_credibility, get_ourbit_spot_symbols

        cfg = SpotHunterConfig(
            enabled=True,
            interval_seconds=int(self.config.spot_hunter_interval_seconds),
            max_price_usd=float(self.config.spot_hunter_max_price_usd),
            min_score=int(self.config.spot_hunter_min_score),
            use_default_watchlist=True,
        )
        from data.venue_fallback import fallback_depth_book
        # Owner 2026-12-26: spot RESULT cards go ONLY to the owner bot DM
        # (never the spot channel).  Unconfigured -> suppressed (logged),
        # stats remain available in the bot menus.
        dm_pub = None
        _owner_chat = str(getattr(self.config, "bot_owner_chat_id", "") or "").strip()
        _owner_token = str(getattr(self.config, "bot_owner_bot_token", "") or "").strip()
        if _owner_chat and _owner_token and _owner_chat != str(chat_id or "").strip():
            try:
                dm_pub = SimpleChannelPublisher(
                    _owner_token, _owner_chat, label="bot-dm-results")
                dm_pub.verify_can_post()
            except Exception as exc:
                logger.warning("smart_money_bot_dm_verify_failed error=%s",
                               str(exc)[:180])
                dm_pub = None
        # Owner VIP lane (2026-12-29): dedicated VIP spot channel
        # publisher when configured; None -> transitional routing in
        # the normal spot channel with the VIP header label.
        vip_pub = None
        _vip_chat = str(getattr(self.config, "vip_spot_chat_id", "") or "").strip()
        _vip_token = str(getattr(self.config, "vip_spot_bot_token", "") or "").strip()
        if _vip_chat and _vip_token and _vip_chat != str(chat_id or "").strip():
            try:
                vip_pub = SimpleChannelPublisher(
                    _vip_token, _vip_chat, label="spot-hunter-vip")
                vip_pub.verify_can_post()
            except Exception as exc:
                logger.warning(
                    "smart_money_vip_spot_verify_failed error=%s",
                    str(exc)[:180])
                vip_pub = None
        worker = SpotHunterWorker(
            cfg=cfg,
            publisher=pub,
            vip_publisher=vip_pub,
            results_publisher=dm_pub,
            next_code_fn=lambda: self.store.next_public_code("SPOT"),
            separator=separator,
            kv_get=get_json,
            kv_set=set_json,
            ourbit_symbols_fn=get_ourbit_spot_symbols,
            # Owner 2026-12-25: spot book straight from Ourbit (the card's
            # depth must be THIS market's book); Binance only as fallback.
            ourbit_depth_fn=lambda pair: spot_depth_ourbit_first(
                pair, fallback_fn=lambda p: fallback_depth_book(
                    p, futures=False, limit=100)),
            credibility_fn=get_ourbit_spot_credibility,
        )

        def _loop() -> None:
            if self.stop_event.wait(max(15, int(cfg.initial_delay_seconds))):
                return
            interval = max(120, int(cfg.interval_seconds))
            _next_full = 0.0
            # Owner stop law (2026-12-29): the 15-minute scan cadence
            # checked spot stops only every ~15 min -- guaranteed
            # overshoot.  Slice at 15s: the fresh-price monitor pass
            # (no-op when flat) runs every slice; the full scan keeps
            # its configured interval.  Same thread -- no KV races.
            _SPOT_MONITOR_SLICE_S = 15.0
            while not self.stop_event.is_set():
                _t0 = time.monotonic()
                try:
                    _mhits = worker.monitor_step(
                        publish=not self.config.publication_paused)
                    if _mhits:
                        self._inc("spot_hunter_monitor_hits", int(_mhits))
                except Exception as exc:
                    self._inc("spot_hunter_monitor_errors")
                    logger.warning(
                        "smart_money_spot_hunter_monitor_failed error=%s",
                        str(exc)[:180])
                if _t0 >= _next_full:
                    _next_full = _t0 + interval
                    try:
                        sent = worker.step(publish=not self.config.publication_paused)
                        self._inc("spot_hunter_scans")
                        diag = worker.last_diag or {}
                        src = str(diag.get("cred_source") or "unknown").replace("+", "_")
                        self._inc(f"spot_hunter_cred_{src}")
                        if int(diag.get("watchlist_checked") or 0) > 0:
                            self._inc("spot_hunter_watchlist_ok")
                        for _ in range(int(diag.get("found") or 0)):
                            self._inc("spot_hunter_found")
                        if int(diag.get("ob_checked") or 0) == 0:
                            self._inc("spot_hunter_empty_scans")
                        for _ in range(int(sent or 0)):
                            self._inc("spot_hunter_sent")
                    except Exception as exc:
                        self._inc("spot_hunter_errors")
                        self.status.last_error = f"spot_hunter:{type(exc).__name__}:{exc}"[:500]
                        logger.exception("smart_money_spot_hunter_step_failed")
                if self.stop_event.wait(_SPOT_MONITOR_SLICE_S):
                    return

        self._start_worker("smart-money-spot-hunter", _loop)
        logger.info("smart_money_spot_hunter_started interval=%ss", cfg.interval_seconds)

    def _maybe_start_ourbit_innovation(self, separator: ChannelSeparatorHelper | None) -> None:
        """Start private Ourbit Innovation Zone monitor on CHAT_ID_TF_15M_1H."""
        if not self.config.ourbit_innovation_enabled or self.config.publication_paused:
            return
        chat_id = str(self.config.ourbit_innovation_chat_id or "").strip()
        token = str(self.config.ourbit_innovation_bot_token or "").strip()
        if not chat_id or not token:
            logger.info("smart_money_ourbit_innovation_skipped reason=missing_chat_or_token")
            return
        if chat_id in {
            str(self.config.telegram_chat_id or "").strip(),
            str(self.config.details_chat_id or "").strip(),
            str(self.config.activity_reports_chat_id or "").strip(),
            str(self.config.spot_hunter_chat_id or "").strip(),
        }:
            logger.warning("smart_money_ourbit_innovation_skipped reason=chat_collision")
            return
        try:
            pub = SimpleChannelPublisher(token, chat_id, label="ourbit-innovation")
            chat_info = pub.verify_can_post()
        except Exception as exc:
            logger.warning("smart_money_ourbit_innovation_verify_failed error=%s", str(exc)[:180])
            return
        chat_title = str((chat_info or {}).get("title") or "") if isinstance(chat_info, dict) else ""
        from database.bot_kv import get_json, set_json
        from smart_money.ourbit_innovation import (
            OurbitInnovationConfig,
            OurbitInnovationWorker,
        )
        self._send_one_shot_channel_ping(
            label="ourbit_innovation",
            tag="20261217-pr18",
            pub=pub,
            chat_title=chat_title,
            text=(
                "🧪 <b>Ourbit Innovation Zone · TEST</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "✅ <b>پیام تست اتصال کانال توکن‌های انحصاری اوربیت</b>\n"
                "اگر این پیام را می‌بینید، مسیر کانال به‌درستی انتخاب شده است.\n"
                "• منابع پایش: اطلاعیه‌های Ourbit + صفحه لیستینگ‌های انحصاری ListedOn + کاتالوگ اسپات Ourbit.\n"
                "• هشدارها: پیش‌لیست / شمارش معکوس / انباشت کف / جهش انفجاری حجم ۱۵م / تخلیه سقف.\n"
                "• این یک پیام تست یک‌باره است و پس از ری‌استارت تکرار نمی‌شود.\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "⚡ <b>VIVA-MON · PRIVATE</b>"
            ),
            kv_get=get_json,
            kv_set=set_json,
        )
        # Depth comes from the Binance spot → Bitget fallback chain
        # (Ourbit carries symbols + completed volume only).
        from data.venue_fallback import fallback_depth_book
        cfg = OurbitInnovationConfig(
            enabled=True,
            interval_seconds=int(self.config.ourbit_innovation_interval_seconds),
        )
        worker = OurbitInnovationWorker(
            cfg=cfg, publisher=pub, separator=separator,
            kv_get=get_json, kv_set=set_json,
            depth_fn=lambda pair: fallback_depth_book(pair, futures=False, limit=100),
        )

        def _loop() -> None:
            if self.stop_event.wait(max(30, int(cfg.initial_delay_seconds))):
                return
            interval = max(60, int(cfg.interval_seconds))
            while not self.stop_event.is_set():
                try:
                    sent = worker.step(publish=not self.config.publication_paused)
                    self._inc("ourbit_innovation_scans")
                    diag = worker.last_diag or {}
                    if diag.get("listedon_ok"):
                        self._inc("ourbit_innovation_listedon_ok")
                    else:
                        self._inc("ourbit_innovation_listedon_fail")
                    for _ in range(int(diag.get("listedon_added") or 0) + int(diag.get("catalog_added") or 0)):
                        self._inc("ourbit_innovation_added")
                    for _ in range(int(sent or 0)):
                        self._inc("ourbit_innovation_sent")
                except Exception as exc:
                    self._inc("ourbit_innovation_errors")
                    self.status.last_error = f"ourbit_innovation:{type(exc).__name__}:{exc}"[:500]
                    logger.exception("smart_money_ourbit_innovation_step_failed")
                if self.stop_event.wait(interval):
                    return

        self._start_worker("smart-money-ourbit-innovation", _loop)
        logger.info("smart_money_ourbit_innovation_started interval=%ss", cfg.interval_seconds)

    def _maybe_start_volume_ignite(
            self, separator: ChannelSeparatorHelper | None) -> None:
        """Owner 2026-12-24 — RE-AUTHORIZED volume-ignition engine.

        Supersedes the 2026-12-18 kill guard: the owner's clarified
        2026-12-24 answers re-enable ignition with the new law —
        • LABEL: previous closed 5m completed volume > 1.5× quiet →
          60 minutes of per-minute 1m scans;
        • CONFIRM: any 1m completed volume ≥ 1.5× the STARTER (مبدا) 5m
          candle's completed volume;
        • DIRECT CONFIRM: a closed 5m candle ≥ 3× quiet → confirm
          immediately, volume-only (no net-side/depth condition, no 1m
          scans); after any confirm the symbol returns to normal 5m
          monitoring for the rest of the hour.
        The same law runs on the SPOT and VSM lanes (owner 2026-12-25:
        the Innovation channel is the Zone worker's alone).
        """
        if not self.config.volume_ignite_enabled or self.config.publication_paused:
            return
        from smart_money.volume_ignite import IgnitionEngine

        # Owner 2026-12-25: the ignite engine serves ONLY SPOT + VSM.
        # The Innovation channel belongs solely to the Ourbit Innovation
        # Zone worker and its ULTRA HIGH RISK card format -- ignite
        # compact cards there were never authorized and are removed.
        lane_specs = (
            ("SPOT", self.config.spot_hunter_chat_id,
             self.config.spot_hunter_bot_token, "spot-hunter"),
            ("VSM", self.config.futures_flow_chat_id,
             self.config.futures_flow_bot_token, "futures-flow"),
            # Owner VIP lanes (2026-12-29): dedicated VIP channels when
            # configured; while unconfigured they resolve to the parent
            # lanes in the publish closures (transitional law -- VIP
            # cards carry the header label in the normal channels).
            ("VIP_SPOT", str(getattr(self.config, "vip_spot_chat_id", "") or ""),
             str(getattr(self.config, "vip_spot_bot_token", "") or ""),
             "spot-hunter-vip"),
            ("VIP_VSM", str(getattr(self.config, "vip_futures_chat_id", "") or ""),
             str(getattr(self.config, "vip_futures_bot_token", "") or ""),
             "futures-flow-vip"),
        )
        lanes: dict[str, SimpleChannelPublisher] = {}
        seen_chats: set[str] = set()
        for lane, chat, token, label in lane_specs:
            chat = str(chat or "").strip()
            token = str(token or "").strip()
            if not chat or not token:
                logger.info(
                    "volume_ignite_lane_skipped lane=%s reason=missing_chat_or_token",
                    lane)
                continue
            if chat in seen_chats:
                logger.warning(
                    "volume_ignite_lane_skipped lane=%s reason=chat_collision", lane)
                continue
            try:
                pub = SimpleChannelPublisher(
                    token, chat, label=f"volume-ignite-{label}")
                pub.verify_can_post()
            except Exception as exc:
                logger.warning(
                    "volume_ignite_lane_verify_failed lane=%s error=%s",
                    lane, str(exc)[:160])
                continue
            seen_chats.add(chat)
            lanes[lane] = pub
        if not lanes:
            logger.info("volume_ignite_skipped reason=no_valid_lane")
            return

        # ── venue adapters (engine contract: fn(sym, interval, limit)) ──
        from data.ourbit import get_ourbit_klines, get_ourbit_tickers
        from data.ourbit_spot import (
            get_ourbit_spot_deals, get_ourbit_spot_klines, get_ourbit_spot_symbols)

        _SPOT_IV = {"5m": "Min5", "1m": "Min1", "15m": "Min15",
                    "30m": "Min30", "1h": "Min60", "4h": "Hour4",
                    "1d": "Day1"}

        def _spot_klines(sym: str, interval: str, limit: int):
            return get_ourbit_spot_klines(
                sym,
                interval=_SPOT_IV.get(str(interval), str(interval)),
                limit=int(limit))

        def _vsm_klines(sym: str, interval: str, limit: int):
            # Raw tape INCLUDING the forming bar (owner 2026-12-25):
            # ignite consumers filter closed bars themselves by
            # close_time; the chart frame builder needs the real forming
            # candle for an exchange-exact render.
            frame = get_ourbit_klines(sym, str(interval).lower(), int(limit),
                                      closed_only=False)
            if frame is None or getattr(frame, "empty", True):
                return []
            step_ms = 60_000 if str(interval).lower() == "1m" else 300_000
            rows: list[dict[str, Any]] = []
            for _, r in frame.iterrows():
                try:
                    ts = r["timestamp"]
                    ts_ms = (int(ts.timestamp() * 1000)
                             if hasattr(ts, "timestamp") else int(ts))
                    o, h = float(r["open"]), float(r["high"])
                    low, c = float(r["low"]), float(r["close"])
                    v = float(r["volume"])
                    # Owner 2026-12-25 audit: Ourbit futures ``volume`` is
                    # in scaled contract units (BTC lots), NOT coins --
                    # reading it raw printed '2,404,408 BTC' on cards.
                    # The real USD turnover is authoritative; the token
                    # base is derived from it whenever the raw figure
                    # contradicts turnover/close by >50%.
                    try:
                        turnover = float(r.get("turnover") or 0.0)
                    except Exception:
                        turnover = 0.0
                    usd = turnover if turnover > 0 else v * c
                    base_qty = v
                    if c > 0 and usd > 0:
                        implied = usd / c
                        if base_qty <= 0 or abs(base_qty - implied) > 0.5 * implied:
                            base_qty = implied
                    rows.append({
                        "open_time_ms": ts_ms,
                        "close_time_ms": ts_ms + step_ms - 1,
                        "open": o, "high": h, "low": low, "close": c,
                        "volume_base": base_qty, "volume_quote": usd,
                    })
                except Exception:
                    continue
            return rows

        def _innov_bases() -> set[str]:
            # Innovation universe = the innovation worker's persisted token
            # list (kv state).
            from database.bot_kv import get_json
            from smart_money.ourbit_innovation import _KV_STATE_KEY
            try:
                state = get_json(_KV_STATE_KEY, None)
            except Exception:
                state = None
            tokens = (state or {}).get("tokens") or {}
            if not isinstance(tokens, dict):
                return set()
            return {str(b).strip().upper() for b in tokens if str(b).strip()}

        def _innov_tickers():
            bases = _innov_bases()
            if not bases:
                return []
            return [r for r in (get_ourbit_spot_symbols(ttl_seconds=60) or ())
                    if str(r.get("base") or "").strip().upper() in bases]

        def _spot_tickers():
            # SPOT and INNOV must stay disjoint: an innovation token labels
            # into the INNOVATION channel, never the SPOT channel.
            excluded = _innov_bases()
            # Fresh snapshots per scan: the ignition delta method divides
            # 24h-amount deltas between 5m scans; the shared 1200s catalogue
            # cache lumps 20 minutes of volume into one "5m candle" and the
            # SPOT lane goes silent while futures (60s cache) keeps firing.
            rows = get_ourbit_spot_symbols(ttl_seconds=60) or ()
            # Owner VIP law (2026-12-29 evening): VIP is a routing
            # separation at publish time, NOT a universe restriction
            # (the nonce-90 ignite-universe restriction is removed).
            if not excluded:
                return list(rows)
            return [r for r in rows
                    if str(r.get("base") or "").strip().upper() not in excluded]

        def _vsm_tickers():
            # Whole 24h-volume-ranked futures universe, restricted to the
            # CRYPTO asset class (tokenized stocks/commodities never enter).
            from smart_money.flow_engine import fetch_ourbit_futures_metadata
            try:
                meta = fetch_ourbit_futures_metadata() or {}
            except Exception:
                meta = {}
            out: list[dict[str, Any]] = []
            for r in (get_ourbit_tickers() or ()):
                sym = str(r.get("symbol") or "").strip().upper()
                base = str(r.get("base") or "").strip().upper() or (
                    sym[:-4] if sym.endswith("USDT") else sym)
                cls = str((meta.get(base) or {}).get("class") or "CRYPTO").upper()
                if cls != "CRYPTO":
                    continue
                # Owner VIP law (2026-12-29 evening): full universe
                # scans; VIP separation happens at publish/routing.
                # Owner 2026-12-27 quality round: ignite gets the same
                # 24h-turnover floor as the flow scorer ($750k) — a thin
                # coin's burst is exactly the blow-off this lane must skip.
                try:
                    _t24 = float(r.get("turnover24h")
                                 or r.get("quote_volume") or 0.0)
                except Exception:
                    _t24 = 0.0
                if _t24 < 750_000.0:
                    continue
                out.append(r)
            return out

        ticker_fns: dict[str, Any] = {}
        lane_klines: dict[str, Any] = {}
        lane_deals: dict[str, Any] = {}
        if "SPOT" in lanes:
            ticker_fns["SPOT"] = _spot_tickers
            lane_klines["SPOT"] = _spot_klines
            lane_deals["SPOT"] = get_ourbit_spot_deals
        if "INNOV" in lanes:
            ticker_fns["INNOV"] = _innov_tickers
            lane_klines["INNOV"] = _spot_klines
            lane_deals["INNOV"] = get_ourbit_spot_deals
        if "VSM" in lanes:
            ticker_fns["VSM"] = _vsm_tickers
            lane_klines["VSM"] = _vsm_klines
            # Owner 2026-12-25 audit: the VSM lane had NO deals source, so
            # every buy/sell split read 0/0 ('net buy always zero').  Ourbit
            # prints no trade tape -- executed trades come from Binance
            # futures aggTrades (Bitget fallback), honestly empty on failure.
            def _vsm_deals(sym: str):
                try:
                    from data.venue_fallback import fetch_recent_trades
                    return fetch_recent_trades(sym, futures=True, limit=1000)
                except Exception:
                    return []
            lane_deals["VSM"] = _vsm_deals

        def _lane_pub(lane: str):
            """Lane publisher with the owner VIP transitional fallback:
            an unconfigured VIP lane resolves to its parent lane (the
            confirmation card still carries the VIP header label)."""
            pub = lanes.get(lane)
            if pub is None and str(lane or "").upper().startswith("VIP_"):
                pub = lanes.get(str(lane)[4:])
            return pub

        def _publish(text: str, lane: str):
            if self.config.publication_paused:
                return 0
            pub = _lane_pub(lane)
            if pub is None:
                return 0
            try:
                return int(pub.send(text) or 0)
            except Exception as exc:
                logger.warning(
                    "volume_ignite_publish_failed lane=%s error=%s",
                    lane, str(exc)[:160])
                return 0

        def _delete(msg_id: int, lane: str):
            if self.config.publication_paused:
                return False
            pub = _lane_pub(lane)
            if pub is None:
                return False
            try:
                return bool(pub.delete_message(int(msg_id or 0)))
            except Exception:
                return False

        def _chart_publish(png: bytes, title: str, text: str, lane: str):
            # Chart ROOT + text reply (owner chart-first contract); any
            # failure returns None so the engine falls back to text-only —
            # a chart must never lose a card.
            if self.config.publication_paused or not png:
                return None
            pub = _lane_pub(lane)
            if pub is None:
                return None
            try:
                chart_id = int(pub.send_photo(png, title) or 0)
                text_id = (int(pub.send(text, reply_to_message_id=chart_id) or 0)
                           if chart_id > 0 else int(pub.send(text) or 0))
                if chart_id > 0 or text_id > 0:
                    return (chart_id, text_id)
            except Exception as exc:
                logger.warning(
                    "volume_ignite_chart_failed lane=%s error=%s",
                    lane, str(exc)[:160])
            return None

        import time as _time
        _last_fetch = {"t": 0.0}

        def _fetch_limiter() -> None:
            # ≥0.2s spacing between the engine's venue fetches (bulk tickers
            # are cached by the venue getters; klines/deals are not).
            now = _time.monotonic()
            held = now - _last_fetch["t"]
            if held < 0.2:
                _time.sleep(0.2 - held)
            _last_fetch["t"] = _time.monotonic()

        # ── one-active-signal law (owner 2026-12-25) ──────────────────
        # active_fn: is a position already OPEN on this base/lane?  (VSM:
        # the flow hit-engine index; SPOT: the hunter cooldown state.)
        # track_fn: register a fresh ignite confirmation into the same
        # stores so EVERY lane (scorer, ignite, spot hunter) sees the
        # open position and stays silent on that symbol until it closes.
        def _position_active(base: str, lane: str) -> bool:
            try:
                from database.bot_kv import get_json
                # One-per-symbol-per-Tehran-day law (owner 2026-12-29):
                # opened today (06:00 window, any lane) -> inactive for
                # new confirms until the next window, win or lose.
                try:
                    from smart_money.owner_laws import symbol_opened_today
                    if symbol_opened_today(base, kv_get=get_json):
                        return True
                except Exception:
                    pass
                if str(lane).upper() == "VSM":
                    idx = get_json("sm_flow:pos_index", []) or []
                    for _code in idx:
                        _st = get_json(f"sm_flow:pos:{_code}", None)
                        if (isinstance(_st, Mapping)
                                and str(_st.get("base") or "").upper() == base
                                and str(_st.get("status") or "") == "OPEN"):
                            return True
                    return False
                if str(lane).upper() == "SPOT":
                    _state = get_json("sm_spot_hunter:state_v1", {}) or {}
                    _cd = (_state.get("cooldowns") or {}).get(base) or {}
                    _ts = int(_cd.get("ts") or 0)
                    return bool(_ts and (int(_time.time() * 1000) - _ts)
                                < 8 * 3_600_000)
            except Exception:
                return False
            return False

        def _track_ignite_confirm(meta: dict) -> None:
            try:
                from database.bot_kv import get_json, set_json
                _lane = str(meta.get("lane") or "").upper()
                _base = str(meta.get("base") or "").upper()
                _code = str(meta.get("code") or "")
                if not _code:
                    # Owner unique-ID law (2026-12-29): never track a
                    # position under an ID the published card did not
                    # print, and never invent one here -- the old
                    # re-allocation made the stored binding diverge
                    # from the card (finals linking elsewhere).
                    # Ignite confirmations without a minted ID are
                    # withheld upstream; reaching this means a wiring
                    # bug: drop the track loudly.
                    logger.error(
                        "volume_ignite_track_refused_codeless lane=%s base=%s",
                        _lane, _base)
                    return
                _now = int(meta.get("now_ms") or int(_time.time() * 1000))
                if _lane == "VSM" and _code:
                    from smart_money import position_money as _pm
                    # Calibration 2026-12-27: risk-based margin/leverage from ALBROX plan
                    # (meta carries margin_usd/leverage); fallback to flat $100/20x only for legacy.
                    _marg = float(meta.get("margin_usd") or _pm.POSITION_USD)
                    _lev = int(meta.get("leverage") or 20)
                    _state = {
                        "code": _code, "base": _base,
                        "symbol": str(meta.get("symbol") or f"{_base}USDT"),
                        "direction": str(meta.get("direction") or "LONG"),
                        "entry": float(meta.get("entry") or 0.0),
                        "sl": float(meta.get("sl") or 0.0),
                        "tp1": float(meta.get("tp1") or 0.0),
                        "tp2": float(meta.get("tp2") or 0.0),
                        "tp3": float(meta.get("tp3") or 0.0),
                        "capital": float(_pm.ACCOUNT_USD),
                        "position_usd": float(_marg),
                        # Owner 2026-12-26: leverage money math + win-rate
                        # TP-link editing of the confirmation card.
                        "leverage": int(_lev),
                        "initial_sl": float(meta.get("sl") or 0.0),
                        "text_msg_id": int(meta.get("msg_id") or 0),
                        "confirm_text": str(meta.get("text") or ""),
                        "results_last_mid": 0,
                        # Owner VIP lane (2026-12-29): tagged so
                        # domino/final replies + app stats separate it.
                        "vip": bool(meta.get("vip")),
                        # Owner 2026-12-27: exact chat of THIS
                        # position's confirmation card (win-rate +
                        # bot open-position links).  VIP positions bind
                        # the VIP lane chat when configured.
                        "chat_id": str(getattr(
                            _lane_pub("VIP_VSM" if meta.get("vip") else "VSM"),
                            "chat_id", "")
                            or getattr(lanes.get("VSM"), "chat_id", "")
                            or self.config.futures_flow_chat_id or ""),
                        "e2": float(meta.get("e2") or 0.0),
                        "zone_resistance": float(meta.get("zone_resistance") or 0.0),
                        "zone_support": float(meta.get("zone_support") or 0.0),
                        "zone_top": float(meta.get("zone_top") or 0.0),
                        "zone_bottom": float(meta.get("zone_bottom") or 0.0),
                        "root_id": int(meta.get("msg_id") or 0),
                        "chart_id": int(meta.get("chart_id") or 0),
                        "last_msg_id": int(meta.get("msg_id") or 0),
                        "hits": [], "opened_at_ms": _now, "status": "OPEN",
                        "lane": "ignite_vsm",
                        "albrox": dict(meta.get("albrox") or {}),
                    }
                    # Unique-ID law: never overwrite a still-OPEN
                    # binding stored under this code (final links +
                    # domino replies key on it).  A collision means
                    # the allocator was bypassed somewhere -- keep
                    # the ORIGINAL binding, refuse loudly.
                    _prev_state = get_json(f"sm_flow:pos:{_code}", None)
                    if (isinstance(_prev_state, Mapping)
                            and str(_prev_state.get("status") or "") == "OPEN"):
                        logger.error(
                            "volume_ignite_track_collision_refused code=%s "
                            "prev_symbol=%s new_symbol=%s",
                            _code, _prev_state.get("symbol"),
                            _state.get("symbol"))
                        return
                    _idx = [c for c in (get_json("sm_flow:pos_index", []) or []) if c]
                    if _code not in _idx:
                        _idx.append(_code)
                    set_json("sm_flow:pos_index", _idx)
                    set_json(f"sm_flow:pos:{_code}", _state)
                    # Daily symbol law stamp (owner 2026-12-29).
                    try:
                        from smart_money.owner_laws import mark_symbol_opened
                        mark_symbol_opened(_base, int(_now),
                                           kv_set=set_json, code=_code)
                    except Exception:
                        pass
                    try:
                        from smart_money.outcome_log import (
                            entry_feature_extra, record_outcome)
                        record_outcome(
                            lane="ignite_vsm",
                            symbol=str(meta.get("symbol") or f"{_base}USDT"),
                            direction=str(meta.get("direction") or ""),
                            event="OPEN",
                            entry=float(meta.get("entry") or 0.0),
                            code=_code, ts_ms=int(_now),
                            extra=entry_feature_extra(meta))
                    except Exception:
                        pass
                elif _lane == "SPOT" and _base:
                    _state = get_json("sm_spot_hunter:state_v1", {}) or {}
                    _cds = dict(_state.get("cooldowns") or {})
                    # One-open + unique-ID law: never overwrite a live
                    # spot binding -- its domino thread and final
                    # links key on the stored code + message ids.
                    _prev_rec = _cds.get(_base) or {}
                    if str((_prev_rec or {}).get("status") or "") == "OPEN":
                        logger.error(
                            "volume_ignite_spot_track_collision_refused "
                            "base=%s prev_code=%s new_code=%s",
                            _base, _prev_rec.get("code"), _code)
                        return
                    _px = float(meta.get("price") or meta.get("entry") or 0.0)
                    _cds[_base] = {
                        "ts": _now, "first_ts": _now, "score": 0,
                        "code": _code, "price": _px, "first_price": _px,
                        "seq": 1, "msg_id": int(meta.get("msg_id") or 0),
                        "last_msg_id": int(meta.get("msg_id") or 0),
                        # Owner VIP lane (2026-12-29): tagged + bound
                        # to the VIP spot chat when configured.
                        "vip": bool(meta.get("vip")),
                        # Owner 2026-12-27: exact confirmation chat
                        # for bot open-position links.
                        "chat_id": str(getattr(
                            _lane_pub("VIP_SPOT" if meta.get("vip") else "SPOT"),
                            "chat_id", "")
                            or getattr(lanes.get("SPOT"), "chat_id", "")
                            or self.config.spot_hunter_chat_id or ""),
                        # Owner 2026-12-26: levels for bot-DM result cards.
                        "entry": _px,
                        "sl": float(meta.get("sl") or 0.0),
                        "tp1": float(meta.get("tp1") or 0.0),
                        "tp2": float(meta.get("tp2") or 0.0),
                        "tp3": float(meta.get("tp3") or 0.0),
                        "status": "OPEN", "hits": [],
                        # ALBROX snapshot for the spot final-chart redraw
                        # (owner 2026-12-29 spot-ALBROX law).
                        "albrox_plan": dict(meta.get("albrox") or {}),
                    }
                    _state["cooldowns"] = _cds
                    _recent = [int(x) for x in (_state.get("recent_ms") or [])]
                    _recent.append(_now)
                    _state["recent_ms"] = _recent
                    set_json("sm_spot_hunter:state_v1", _state)
                    # Daily symbol law stamp (owner 2026-12-29).
                    try:
                        from smart_money.owner_laws import mark_symbol_opened
                        mark_symbol_opened(_base, int(_now),
                                           kv_set=set_json, code=_code)
                    except Exception:
                        pass
                    try:
                        from smart_money.outcome_log import record_outcome
                        record_outcome(
                            lane="ignite_spot",
                            symbol=str(meta.get("symbol") or f"{_base}USDT"),
                            direction=str(meta.get("direction") or "LONG"),
                            event="OPEN",
                            entry=float(_px or 0.0),
                            code=_code, ts_ms=int(_now),
                            # Owner VIP lane tag (dashboard separation).
                            extra=({"vip": True} if meta.get("vip") else {}))
                    except Exception:
                        pass
            except Exception as exc:
                logger.warning("volume_ignite_track_failed error=%s",
                               str(exc)[:160])

        # Owner 2026-12-26: ignite depth must be REAL -- Ourbit spot book
        # first (Binance spot fallback) for the spot lane/context reads.
        # The VSM confirm fetches the futures book via fetch_flow_depth.
        from smart_money.spot_hunter import spot_depth_ourbit_first as _sdf
        from data.venue_fallback import fallback_depth_book as _fdb

        # Owner VIP lane (2026-12-29): VIP predicate for ignite routing
        # (10m RAM cache over the shared owner list).
        _vip_ig_cache: dict[str, Any] = {"at": 0, "set": set()}

        def _ignite_is_vip(base: str) -> bool:
            try:
                _now_ms = int(_time.time() * 1000)
                if _now_ms - int(_vip_ig_cache["at"]) > 600_000:
                    from smart_money.owner_laws import load_vip_bases
                    from database.bot_kv import get_json as _gj
                    _vip_ig_cache["set"] = load_vip_bases(_gj)
                    _vip_ig_cache["at"] = _now_ms
                return str(base or "").upper() in _vip_ig_cache["set"]
            except Exception:
                return False

        engine = IgnitionEngine(
            ticker_fns=ticker_fns,
            lane_klines=lane_klines,
            lane_deals=lane_deals,
            publish=_publish,
            delete=_delete,
            chart_publish=_chart_publish,
            fetch_limiter=_fetch_limiter,
            log=lambda m: logger.info("volume_ignite %s", str(m)[:200]),
            active_fn=_position_active,
            track_fn=_track_ignite_confirm,
            # Owner 2026-12-27: ignite label codes come from the
            # store's global IGNITE sequence (unique per burst).
            code_fn=lambda: self.store.next_public_code("IGNITE"),
            # Owner format law: ignite SPOT-lane confirmations mint
            # the P-series (VIVA-VSMS-P######) at confirm time.
            spot_code_fn=lambda: self.store.next_public_code("SPOT"),
            depth_fn=lambda pair: _sdf(
                pair, fallback_fn=lambda p: _fdb(p, futures=False, limit=100)),
            vip_fn=_ignite_is_vip,
        )

        def _loop() -> None:
            # First tick ~30s after start, then every 60s — the engine's own
            # _tick arms only in the first minute of a 5m window and reads
            # the CLOSED candle (owner: «کندل قبلی باید کلی و تکمیل بشه»).
            if self.stop_event.wait(30):
                return
            while not self.stop_event.is_set():
                try:
                    engine._tick()
                    self._inc("volume_ignite_ticks")
                except Exception as exc:
                    self._inc("volume_ignite_errors")
                    self.status.last_error = (
                        f"volume_ignite:{type(exc).__name__}:{exc}")[:500]
                    logger.exception("smart_money_volume_ignite_tick_failed")
                if self.stop_event.wait(60):
                    return

        self._start_worker("smart-money-volume-ignite", _loop)
        logger.info("volume_ignite_started lanes=%s",
                    ",".join(sorted(lanes)))

    def _maybe_start_futures_flow(self, separator: ChannelSeparatorHelper | None) -> None:
        """Start the VSM futures order-flow engine on Ourbit futures.

        Owner 2026-12-23: VSM must run on Ourbit futures (not be dropped).
        The universe is crypto-only (tokenized stocks excluded via the
        contract-catalogue taxonomy) and the engine never fabricates depth.
        """
        if not self.config.futures_flow_enabled or self.config.publication_paused:
            return
        chat_id = str(self.config.futures_flow_chat_id or "").strip()
        token = str(self.config.futures_flow_bot_token or "").strip()
        if not chat_id or not token:
            logger.info("smart_money_futures_flow_skipped reason=missing_chat_or_token")
            return
        # Never collide with the other dedicated channels.
        if chat_id in {
            str(self.config.telegram_chat_id or "").strip(),
            str(self.config.details_chat_id or "").strip(),
            str(self.config.activity_reports_chat_id or "").strip(),
            str(self.config.spot_hunter_chat_id or "").strip(),
            str(self.config.ourbit_innovation_chat_id or "").strip(),
        }:
            logger.warning("smart_money_futures_flow_skipped reason=chat_collision")
            return
        try:
            pub = SimpleChannelPublisher(token, chat_id, label="futures-flow")
            chat_info = pub.verify_can_post()
        except Exception as exc:
            logger.warning("smart_money_futures_flow_verify_failed error=%s", str(exc)[:180])
            return
        chat_title = str((chat_info or {}).get("title") or "") if isinstance(chat_info, dict) else ""
        from database.bot_kv import get_json, set_json
        self._send_one_shot_channel_ping(
            label="futures_flow",
            tag="20261223-vsm-restore",
            pub=pub,
            chat_title=chat_title,
            text=(
                "📈 <b>VIVA-HYPERMONEY-SIGNALS · VSM (جریان سفارشات فیوچرز)</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "✅ <b>بازگشت موتور جریان سفارشات فیوچرز (VSM)</b>\n"
                "• venue فقط اوربیت (اسپات + فیوچرز)؛ Binance/Gate/Bitget/CoinGecko دیگر زنده نیستند.\n"
                "• جهان خالص کریپتو (سهام/ETF/ارز دیجیتال توکنایز‌شده حذف می‌شوند).\n"
                "⚡ <b>VIVA-MON-1D</b>"
            ),
            kv_get=get_json,
            kv_set=set_json,
        )
        from smart_money.flow_engine import (
            FlowEngineConfig,
            FlowEngineWorker,
            fetch_flow_depth,
            fetch_ourbit_futures_metadata,
        )
        cfg = FlowEngineConfig(
            enabled=True,
            interval_seconds=int(self.config.futures_flow_interval_seconds),
        )
        # Owner 2026-12-26: dedicated win-rate (results) publisher —
        # TP-hit/final result cards land in the ORIGINAL ALBROX format
        # there instead of crowding the main VSM channel.
        wr_pub = None
        wr_chat = ""
        if getattr(self.config, "winrate_enabled", True):
            wr_chat = str(getattr(self.config, "winrate_chat_id", "") or "").strip()
            wr_token = str(getattr(self.config, "winrate_bot_token", "") or "").strip()
            if wr_chat and wr_token and wr_chat != str(chat_id or "").strip():
                try:
                    wr_pub = SimpleChannelPublisher(
                        wr_token, wr_chat, label="winrate-results")
                    wr_pub.verify_can_post()
                except Exception as exc:
                    logger.warning(
                        "smart_money_winrate_verify_failed error=%s",
                        str(exc)[:180])
                    wr_pub = None
        # Owner VIP lane (2026-12-29): dedicated VIP futures channel
        # publisher when configured; None -> transitional routing in
        # the normal VSM channel with the VIP header label.
        vip_pub = None
        _vip_chat = str(getattr(self.config, "vip_futures_chat_id", "") or "").strip()
        _vip_token = str(getattr(self.config, "vip_futures_bot_token", "") or "").strip()
        if _vip_chat and _vip_token and _vip_chat != str(chat_id or "").strip():
            try:
                vip_pub = SimpleChannelPublisher(
                    _vip_token, _vip_chat, label="futures-flow-vip")
                vip_pub.verify_can_post()
            except Exception as exc:
                logger.warning(
                    "smart_money_vip_futures_verify_failed error=%s",
                    str(exc)[:180])
                vip_pub = None
        worker = FlowEngineWorker(
            cfg=cfg,
            publisher=pub,
            vip_publisher=vip_pub,
            results_publisher=wr_pub,
            results_chat_id=wr_chat if wr_pub is not None else "",
            next_code_fn=lambda: self.store.next_public_code("VSM"),
            separator=separator,
            kv_get=get_json,
            kv_set=set_json,
            metadata_fn=fetch_ourbit_futures_metadata,
            exclude_assets_fn=lambda: set(),
            # Owner 2026-12-26: REAL futures depth from the credible-
            # exchange fallback (Binance USD-M -> Bitget); Ourbit futures
            # carries no book.
            depth_fn=lambda s: fetch_flow_depth(str(s or "").upper()),
        )

        def _loop() -> None:
            if self.stop_event.wait(max(15, int(cfg.initial_delay_seconds))):
                return
            interval = max(60, int(cfg.interval_seconds))
            _next_full = 0.0
            # Owner stop law (2026-12-29): the 120s scan cycle over a
            # 60s-cached ticker tape recorded stop exits percent/
            # minutes PAST the stated stop.  Slice the loop at 5s:
            # every slice runs the fresh-price hard-level monitor
            # (immediate no-op when flat); the full scan still runs
            # on the configured interval.  Same thread -- monitor and
            # scan can never race the shared position KV state.
            _MONITOR_SLICE_S = 5.0
            while not self.stop_event.is_set():
                _t0 = time.monotonic()
                try:
                    _mhits = worker.monitor_step(
                        publish=not self.config.publication_paused)
                    if _mhits:
                        self._inc("futures_flow_monitor_hits", int(_mhits))
                except Exception as exc:
                    self._inc("futures_flow_monitor_errors")
                    logger.warning(
                        "smart_money_futures_flow_monitor_failed error=%s",
                        str(exc)[:180])
                if _t0 >= _next_full:
                    _next_full = _t0 + interval
                    try:
                        sent = worker.step(publish=not self.config.publication_paused)
                        self._inc("futures_flow_scans")
                        diag = worker.last_diag or {}
                        self._inc("futures_flow_sent", int(diag.get("sent") or 0))
                        self._inc("futures_flow_hits", int(diag.get("hits") or 0))
                        self._inc("futures_flow_albrox_ok", int(diag.get("albrox_ok") or 0))
                        self._inc("futures_flow_albrox_fallback", int(diag.get("albrox_fallback") or 0))
                    except Exception as exc:
                        self._inc("futures_flow_errors")
                        self.status.last_error = f"futures_flow:{type(exc).__name__}:{exc}"[:500]
                        logger.exception("smart_money_futures_flow_step_failed")
                if self.stop_event.wait(_MONITOR_SLICE_S):
                    return

        self._start_worker("smart-money-futures-flow", _loop)
        logger.info("smart_money_futures_flow_started interval=%ss", cfg.interval_seconds)

    def _aggregate_worker(self) -> None:
        """Monitor persisted ALBROX aggregates without enabling publication."""
        coordinator = self._aggregate_coordinator
        if coordinator is None:
            return
        interval = max(15, int(self.config.aggregate_poll_seconds))
        while not self.stop_event.is_set():
            try:
                delta = coordinator.step(
                    publication_ready=self._can_publish_aggregate())
                if delta:
                    with self._status_lock:
                        for key, amount in delta.items():
                            name = f"sm_{key}"
                            if key in {"open_trades", "active_trades", "cohorts"}:
                                self.status.counters[name] = int(amount)
                            else:
                                self.status.counters[name] = (
                                    self.status.counters.get(name, 0) + int(amount))
                if coordinator.last_error:
                    self.status.last_error = f"aggregate:{coordinator.last_error}"[:500]
            except Exception as exc:
                self.status.last_error = f"aggregate:{type(exc).__name__}:{exc}"[:500]
                self._inc("aggregate_step_failed")
                logger.exception("smart_money_aggregate_step_failed")
            self.stop_event.wait(interval)

    def _publication_gate_worker(self) -> None:
        # The gate re-reads the full registry (metrics JSON, ~1.2 MB). Checking
        # every 5 s produced ~20 GB/day of Supabase transfer; the 60-minute
        # canary does not need better than a 2-minute cadence.
        while not self.stop_event.wait(_PUBLICATION_GATE_INTERVAL_SECONDS):
            try:
                self._evaluate_publication_gate()
            except Exception as exc:
                self.status.last_error = f"pub_gate:{type(exc).__name__}:{exc}"[:500]
                logger.exception("smart_money_publication_gate_failed")

    def _outbox_worker(self, outbox: OutboxWorker) -> None:
        while not self.stop_event.is_set():
            if not self._publication_ready.wait(0.5):
                continue
            try:
                worked = outbox.deliver_once()
                if self.stop_event.is_set():
                    return
                if self._publication_ready.is_set() and not worked:
                    worked = outbox.deliver_report_once()
            except Exception as exc:
                self.status.last_error = f"outbox:{type(exc).__name__}:{exc}"[:500]
                logger.exception("smart_money_outbox_deliver_failed")
                worked = False
                self.stop_event.wait(3.0)
                continue
            if not worked:
                self.stop_event.wait(5.0)

    def _bootstrap_registry(self, wallets=None) -> None:
        now = _now_ms()
        history_start = now - 95 * 86_400_000
        registry = list(dict.fromkeys(wallets or self._registry_wallets()))
        for wallet in registry:
            if self.stop_event.is_set():
                return
            row = self.store.get_wallet(wallet) or {}
            stored_state = dict(row.get("analytics_state") or {})
            analytics_rebuild = bool(
                int(stored_state.get("version") or 0)
                != ANALYTICS_STATE_VERSION)
            state = (new_analytics_state() if analytics_rebuild
                     else dict(stored_state or new_analytics_state()))
            self._analytics[wallet] = state
            baseline_exists = bool(row.get("baseline_complete"))
            start_ms = max(history_start,
                           int(state.get("last_fill_time_ms") or 0) + 1)
            try:
                rows, complete = self.client.historical_fills(
                    wallet, start_time_ms=start_ms, end_time_ms=now,
                    max_pages=self.config.rest_max_pages)
                rows = order_fill_rows(rows)
                if baseline_exists and not analytics_rebuild:
                    for payload in rows:
                        self._process_payload(wallet, payload,
                                              EventOrigin.RECOVERY)
                    state = self._analytics.get(wallet, state)
                else:
                    # Initial history, or a versioned analytics rebuild, is
                    # aggregate evidence only. Never replay it as lifecycle.
                    asset_ranges: dict[str, list[int]] = {}
                    for payload in rows:
                        try:
                            normalized, market = self.client.normalize_fill_payload(payload)
                            fill = parse_fill(wallet, normalized, market=market)
                            state = apply_fill_to_analytics(state, fill)
                            bounds = asset_ranges.setdefault(
                                fill.asset, [fill.time_ms, fill.time_ms])
                            bounds[0] = min(bounds[0], fill.time_ms)
                            bounds[1] = max(bounds[1], fill.time_ms)
                        except Exception:
                            state = mark_analytics_incomplete(
                                state, "INVALID_HISTORICAL_FILL")
                    for asset, (first_seen, last_seen) in asset_ranges.items():
                        self.store.upsert_asset_history(
                            asset, first_seen_ms=first_seen,
                            last_activity_ms=last_seen, baseline=True)
                    if rows:
                        latest_payload, latest_market = self.client.normalize_fill_payload(rows[-1])
                        latest = parse_fill(wallet, latest_payload,
                                            market=latest_market)
                        # Reconciliation intentionally overlaps the cursor by
                        # one second. Claim that tail as bootstrap history so a
                        # later overlap can never manufacture a live event.
                        for tail_payload in rows:
                            if int(tail_payload.get("time") or 0) < latest.time_ms - 1_000:
                                continue
                            normalized_tail, tail_market = self.client.normalize_fill_payload(
                                tail_payload)
                            tail_fill = parse_fill(
                                wallet, normalized_tail, market=tail_market)
                            self.store.record_fill_without_event(
                                tail_fill, "BOOTSTRAP_HISTORY")
                        self.store.update_wallet_cursor(
                            wallet, fill_time_ms=latest.time_ms,
                            fill_id=latest.fill_id)
                if not complete:
                    state = mark_analytics_incomplete(
                        state, "REST_HISTORY_PAGE_CAP_REACHED")
                state = self._bootstrap_funding(
                    wallet, state, now, force_full=analytics_rebuild)
                state = trim_analytics_state(state, now_ms=now)
                self._analytics[wallet] = state
                positions = self.store.list_positions(wallet, open_only=True)
                try:
                    observed_positions = self.client.positions_from_state(
                        wallet, self.client.clearinghouse_state(wallet),
                        observed_at_ms=now)
                    spot_positions = self.client.positions_from_spot_state(
                        wallet, self.client.spot_clearinghouse_state(wallet),
                        observed_at_ms=now)
                    positions = observed_positions + spot_positions
                except (HyperliquidError, AttributeError):
                    # Ranking degrades to the durable snapshot; event state is
                    # never changed by this read-only metrics refresh.
                    pass
                metrics = self._metrics(wallet, state, positions, now)
                self.store.set_wallet_analytics(wallet, state, metrics)
                self._inc("bootstrap_wallet_ok")
            except Exception as exc:
                state = mark_analytics_incomplete(
                    state, f"BOOTSTRAP_{type(exc).__name__.upper()}")
                self._analytics[wallet] = state
                metrics = self._metrics(wallet, state, (), now)
                self.store.set_wallet_analytics(wallet, state, metrics)
                self.status.last_error = f"bootstrap:{wallet}:{exc}"[:500]
                self._inc("bootstrap_wallet_failed")
                logger.warning("smart_money_wallet_bootstrap_failed wallet=%s error=%s",
                               wallet, str(exc)[:200])
        self._recompute_rankings(now)

    def _bootstrap_funding(self, wallet: str, state: dict[str, Any],
                           now_ms: int, *, force_full: bool = False
                           ) -> dict[str, Any]:
        row = self.store.get_wallet(wallet) or {}
        latest = (0 if force_full else max(
            int(row.get("last_funding_time_ms") or 0),
            int(state.get("funding_last_time_ms") or 0)))
        start = latest if latest > 0 else now_ms - 95 * 86_400_000
        try:
            history_method = getattr(self.client, "historical_funding", None)
            if callable(history_method):
                records, complete = history_method(
                    wallet, start_time_ms=start, end_time_ms=now_ms,
                    max_pages=self.config.rest_max_pages)
            else:
                records = self.client.user_funding(
                    wallet, start_time_ms=start, end_time_ms=now_ms)
                complete = True
        except HyperliquidError:
            return mark_analytics_incomplete(
                state, "FUNDING_HISTORY_UNAVAILABLE", permanent=False)
        state = clear_analytics_reason(state, "FUNDING_HISTORY_UNAVAILABLE")
        tail_ids = set(str(item) for item in
                       (state.get("funding_tail_ids") or []))
        for record in sorted(records, key=lambda item: (
                int(item.get("time") or 0),
                json.dumps(item, sort_keys=True, separators=(",", ":")))):
            stamp = int(record.get("time") or 0)
            identity = hashlib.sha256(json.dumps(
                record, sort_keys=True, separators=(",", ":")).encode(
                    "utf-8")).hexdigest()[:24]
            if stamp < latest or (stamp == latest and identity in tail_ids):
                continue
            if stamp > latest:
                latest = stamp
                tail_ids = set()
            delta = record.get("delta") or {}
            amount = (delta.get("usdc") if isinstance(delta, Mapping)
                      else record.get("usdc"))
            if stamp <= 0 or amount in (None, ""):
                continue
            state = apply_funding_to_analytics(
                state, time_ms=stamp, amount=amount)
            tail_ids.add(identity)
        state["funding_last_time_ms"] = latest
        state["funding_tail_ids"] = sorted(tail_ids)[:256]
        if not complete:
            state = mark_analytics_incomplete(
                state, "FUNDING_HISTORY_PAGE_CAP_REACHED")
        if latest > 0 and not force_full:
            self.store.update_funding_cursor(wallet, latest)
        return state

    def _ranked_eligible_wallets(self) -> list[str]:
        wallet_rows = self.store.list_wallets(selected_only=True)
        eligible = sorted(
            (row for row in wallet_rows
             if int(row.get("rank_value") or 0) > 0
             and bool(row.get("baseline_complete"))),
            key=lambda row: int(row.get("rank_value") or 999999))
        selected = [str(row["wallet"]) for row in eligible]
        ready = {str(row.get("wallet") or "") for row in wallet_rows
                 if bool(row.get("baseline_complete"))}
        for wallet in self.config.wallets:
            if wallet in ready and wallet not in selected:
                selected.append(wallet)
        return selected

    def _select_live_wallets(self) -> list[str]:
        # Tier A (elite): at most 10 unique websocket users per IP.
        return self._ranked_eligible_wallets()[:self.config.live_wallet_limit]

    def _select_polled_wallets(self) -> list[str]:
        """Tier B (proposal C): ranked wallets beyond the elite live set,
        up to ``wallet_top_n`` -- observed via staggered REST polling so
        cohort confirmation stays simultaneous at poll resolution."""
        elite = max(0, int(self.config.live_wallet_limit or 0))
        top_n = max(elite, int(getattr(self.config, "wallet_top_n", 50) or 50))
        return self._ranked_eligible_wallets()[elite:top_n]

    def _wallet_poll_cohorts(self) -> list[tuple[str, ...]]:
        """Tier-B wallets chunked into staggered poll cohorts."""
        polled = self._select_polled_wallets()
        size = max(1, int(getattr(self.config, "wallet_poll_cohort_size", 10) or 10))
        return [tuple(polled[i:i + size])
                for i in range(0, len(polled), size)]

    def _websocket_worker(self) -> None:
        while not self.stop_event.is_set():
            addresses = tuple(self.status.live_wallets)
            if not addresses:
                self.stop_event.wait(1.0)
                continue
            child_stop = threading.Event()

            def stop_bridge():
                while not child_stop.wait(0.25):
                    if self.stop_event.is_set() or self._stream_rotate.is_set():
                        child_stop.set()
                        return

            threading.Thread(
                target=stop_bridge, daemon=True,
                name="smart-money-stream-stop-bridge").start()
            try:
                self.client.run_user_fill_stream(
                    addresses, on_payload=self._on_ws_payload,
                    on_reconnect=self._on_stream_connected,
                    stop_event=child_stop,
                    reconnect_base_seconds=self.config.reconnect_base_seconds,
                    reconnect_max_seconds=self.config.reconnect_max_seconds)
            except Exception as exc:
                self.status.last_error = f"ws:{type(exc).__name__}:{exc}"[:500]
                logger.exception("smart_money_websocket_worker_error")
                child_stop.set()
                self.stop_event.wait(5.0)
            if self.stop_event.is_set():
                return
            self._stream_rotate.clear()

    def _on_ws_payload(self, envelope: dict[str, Any]) -> None:
        if bool(envelope.get("is_snapshot")):
            # Hyperliquid explicitly marks subscription history snapshots.
            # They are never interpreted as confirmed live transitions.
            self._inc("snapshot_fill_ignored")
            return
        wallet = str(envelope.get("wallet") or "").lower()
        payload = envelope.get("fill")
        if wallet not in self.status.live_wallets or not isinstance(payload, dict):
            return
        try:
            self._queue.put_nowait((wallet, payload, EventOrigin.LIVE))
        except queue.Full:
            # Do not block or reconnect aggressively. REST recovery will fetch
            # the stable fill ids from the durable wallet cursor.
            self.status.dropped_to_recovery += 1
            self._needs_reconcile.set()
            self._inc("queue_overflow_recovery")

    def _fill_worker(self) -> None:
        while not self.stop_event.is_set():
            try:
                wallet, payload, origin = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._process_payload(wallet, payload, origin)
            except Exception as exc:
                self.status.last_error = f"fill:{wallet}:{type(exc).__name__}:{exc}"[:500]
                self._needs_reconcile.set()
                self._inc("fill_payload_rejected")
                logger.warning("smart_money_fill_rejected wallet=%s error=%s",
                               wallet, str(exc)[:200])
            finally:
                self._queue.task_done()

    def _process_payload(self, wallet: str, payload: Mapping[str, Any],
                         origin: EventOrigin) -> bool:
        with self._process_lock:
            normalized, market = self.client.normalize_fill_payload(payload)
            fill = parse_fill(wallet, normalized, market=market)
            if self.store.fill_seen(fill.fill_id):
                # Cursor writes are intentionally idempotent. This heals a
                # crash between a non-event fill claim and its cursor update.
                self.store.update_wallet_cursor(
                    fill.wallet, fill_time_ms=fill.time_ms,
                    fill_id=fill.fill_id)
                self._inc("fill_deduplicated")
                return False
            current = self.store.get_position(fill.wallet, fill.asset)
            wallet_row = self.store.get_wallet(fill.wallet) or {}
            historical_metrics = wallet_row.get("metrics") or {}
            outcome = classify_fill(
                fill, current, origin=origin,
                average_duration_hours=float(
                    historical_metrics.get("average_trade_duration_hours") or 0.0))
            state = self._analytics.get(fill.wallet)
            if state is None:
                state = dict(wallet_row.get("analytics_state") or new_analytics_state())
            if not outcome.confirmed or outcome.event is None:
                status = outcome.reason or "NO_CONFIRMED_EVENT"
                if status == "NO_SIZE_CHANGE":
                    analytics = apply_fill_to_analytics(state, fill)
                elif status in {"POSITION_START_MISMATCH",
                                "NEGATIVE_SPOT_POSITION"}:
                    analytics = mark_analytics_incomplete(
                        state, ("ANALYTICS_START_POSITION_MISMATCH"
                                if status == "POSITION_START_MISMATCH"
                                else "ANALYTICS_NEGATIVE_SPOT_POSITION"))
                else:
                    analytics = None
                inserted = self.store.record_fill_without_event(
                    fill, status, detail={"origin": origin.value},
                    analytics_state=analytics)
                if inserted:
                    self.store.update_wallet_cursor(
                        fill.wallet, fill_time_ms=fill.time_ms,
                        fill_id=fill.fill_id)
                    if analytics is not None:
                        self._analytics[fill.wallet] = analytics
                if status in {"POSITION_START_MISMATCH", "NEGATIVE_SPOT_POSITION"}:
                    self._disarm_publication()
                    self._needs_reconcile.set()
                self._inc("fill_fail_closed")
                return False

            event = outcome.event
            next_state = outcome.next_state
            if next_state is None:
                raise RuntimeError("confirmed transition omitted next state")
            prior_activity = self.store.last_asset_activity_ms(fill.asset)
            if prior_activity <= 0:
                event.details["new_asset_relative_to_ledger"] = True
            else:
                gap_days = max(0, (fill.time_ms - prior_activity) // 86_400_000)
                if gap_days >= self.config.dormant_asset_days:
                    event.details["awakened_after_days"] = int(gap_days)
            analytics = apply_fill_to_analytics(state, fill)
            delivery_status = self._delivery_status(
                origin, high_confidence=self._high_confidence(fill, event))
            committed = self.store.commit_fill_event(
                fill, event, next_state, delivery_status=delivery_status,
                analytics_state=analytics)
            if committed:
                self._analytics[fill.wallet] = analytics
                self._rankings_dirty_wallets.add(fill.wallet)
                self._inc(f"event_{event.base_event_type.value.lower()}")
            return committed

    def _gold_report_worker(self, details, interval_seconds: int = 7200) -> None:
        """Every 2 hours: gold/diamond wallets long vs short per symbol (Persian)."""
        from smart_money.tiers import (WalletPosition, format_gold_report_fa,
                                       gold_report_rows, wallet_tier)
        next_at = _now_ms() + interval_seconds * 1000
        while not self.stop_event.wait(60):
            if _now_ms() < next_at:
                continue
            next_at = _now_ms() + interval_seconds * 1000
            try:
                tracked = {}
                for row in self.store.list_wallets(selected_only=True):
                    tier = wallet_tier(row.get("metrics") or {})
                    if tier:
                        tracked[str(row["wallet"])] = tier
                positions = []
                for pos in self.store.list_positions(open_only=True):
                    if pos.wallet not in tracked or not pos.is_open:
                        continue
                    symbol = (f"[SPOT] {pos.asset}" if str(pos.market).upper() == "SPOT"
                              else pos.asset)
                    positions.append(WalletPosition(
                        pos.wallet, symbol,
                        "LONG" if pos.signed_size > 0 else "SHORT",
                        tracked[pos.wallet], float(pos.entry_price),
                        int(pos.opened_at_ms or 0)))
                text = format_gold_report_fa(
                    gold_report_rows(positions, tracked),
                    window_label="وضعیت باز در لحظهٔ گزارش")
                details.send_text(text)
                self._inc("gold_report_sent")
            except Exception as exc:
                self.status.last_error = f"gold-report:{exc}"[:500]
                logger.exception("smart_money_gold_report_failed")

    def _high_confidence(self, fill: FillRecord, event: PositionEvent) -> bool:
        """Publishable when the wallet holds a final tier (Diamond/Gold/Silver).

        The former 'بالا' confidence band is retired (owner rule 2026-12-15).
        The 3-wallet same-direction gate is applied at delivery time."""
        from smart_money.tiers import wallet_tier
        wallet = self.store.get_wallet(fill.wallet) or {}
        metrics = wallet.get("metrics") or {}
        tier = str(wallet.get("selection_tier") or "")
        if tier not in {TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO}:
            return False
        return wallet_tier(metrics) is not None

    def _delivery_status(self, origin: EventOrigin, *,
                         high_confidence: bool = False) -> str:
        if not self.config.telegram_enabled:
            return "SKIPPED_TELEGRAM_DISABLED"
        if self.config.publication_paused:
            return "SKIPPED_PAUSED"
        if not high_confidence:
            return "SKIPPED_LOW_CONFIDENCE"
        if not self._publication_ready.is_set():
            return "SKIPPED_PUBLICATION_GATE"
        if origin is EventOrigin.RECOVERY and not self.config.publish_recovered:
            return "SKIPPED_RECOVERED"
        if self.store.pending_delivery_count() >= self.config.queue_size:
            return "HELD_QUEUE_FULL"
        return "PENDING"

    def _on_stream_connected(self) -> None:
        if not self._stream_connected_once:
            self._stream_connected_once = True
            # Initial baselines were just read. A one-page fill handoff closes
            # the small subscribe gap without repeating every snapshot/funding
            # call for all ten wallets.
            for wallet in self.status.live_wallets:
                if self.stop_event.is_set():
                    return
                try:
                    self._recover_wallet_fills(wallet, max_pages=1)
                except Exception as exc:
                    logger.warning(
                        "smart_money_initial_handoff_failed wallet=%s error=%s",
                        wallet, str(exc)[:200])
            return
        self._reconcile_all_live()

    def _recover_wallet_fills(self, wallet: str, *, max_pages: int = 2,
                              origin: EventOrigin = EventOrigin.RECOVERY) -> bool:
        cursor, _baseline = self.store.get_wallet_cursor(wallet)
        start = max(0, cursor - 1_000) if cursor else _now_ms() - 86_400_000
        # Network I/O stays outside the mutation lock. Low-rate polling of
        # non-WS wallets therefore cannot hold up the live fill worker.
        rows, complete = self.client.historical_fills(
            wallet, start_time_ms=start, end_time_ms=_now_ms(),
            max_pages=max(1, min(max_pages, self.config.rest_max_pages)))
        if not rows:
            return complete
        rows = order_fill_rows(rows)
        with self._process_lock:
            _cur, baseline_complete = self.store.get_wallet_cursor(wallet)
            if baseline_complete:
                for payload in rows:
                    self._process_payload(wallet, payload, origin)
            else:
                # Initial history is evidence for the baseline, never a live
                # lifecycle event. Persist its tail so the one-second overlap
                # after activation cannot replay an old fill as confirmation.
                latest_fill = None
                for payload in rows:
                    normalized, market = self.client.normalize_fill_payload(payload)
                    candidate = parse_fill(wallet, normalized, market=market)
                    self.store.record_fill_without_event(
                        candidate, "BASELINE_HISTORY")
                    latest_fill = candidate
                if latest_fill is not None:
                    self.store.update_wallet_cursor(
                        wallet, fill_time_ms=latest_fill.time_ms,
                        fill_id=latest_fill.fill_id)
        return complete

    def _reconcile_all_live(self) -> None:
        for wallet in self.status.live_wallets:
            if self.stop_event.is_set():
                return
            try:
                self._reconcile_wallet(wallet)
            except Exception as exc:
                self.status.last_error = f"reconcile:{wallet}:{exc}"[:500]
                logger.warning("smart_money_reconcile_failed wallet=%s error=%s",
                               wallet, str(exc)[:200])
        if not self.stop_event.is_set():
            self._maybe_recompute_rankings(_now_ms())

    def _reconcile_wallet(self, wallet: str, *, initial: bool = False) -> None:
        with self._process_lock:
            complete = self._recover_wallet_fills(wallet, max_pages=2)
            row = self.store.get_wallet(wallet) or {}
            baseline = bool(row.get("baseline_complete"))
            observed = _now_ms()
            perp = self.client.positions_from_state(
                wallet, self.client.clearinghouse_state(wallet),
                observed_at_ms=observed)
            try:
                spot_state = self.client.spot_clearinghouse_state(wallet)
                spot = self.client.positions_from_spot_state(
                    wallet, spot_state, observed_at_ms=observed)
            except HyperliquidError:
                # A partial REST failure must not synthesize spot closes.
                spot = [item for item in self.store.list_positions(
                    wallet, open_only=True)
                        if item.market == MarketKind.SPOT.value]
                self._inc("spot_snapshot_unavailable")
            snapshots = self._merge_snapshot_identity(wallet, perp + spot, observed)
            mismatch = self._snapshot_mismatch(wallet, snapshots)
            if not baseline or mismatch:
                self.store.seed_snapshot(
                    wallet, snapshots, source_time_ms=observed,
                    status=("READY" if not mismatch else "RECONCILED_MISMATCH"))
                if mismatch and baseline and not initial:
                    self._inc("state_reconciled_without_event")
            else:
                # Refresh prices, leverage and unrealized PnL while preserving
                # durable chain identity; this never creates a price-only event.
                self.store.seed_snapshot(
                    wallet, snapshots, source_time_ms=observed, status="READY")
            state = dict(self._analytics.get(wallet) or new_analytics_state())
            if not complete:
                state = mark_analytics_incomplete(
                    state, "RECONCILIATION_PAGE_CAP")
            if not initial:
                state = self._bootstrap_funding(wallet, state, observed)
            state = trim_analytics_state(state, now_ms=observed)
            self._analytics[wallet] = state
            metrics = self._metrics(
                wallet, state,
                self.store.list_positions(wallet, open_only=True), observed)
            self.store.set_wallet_analytics(wallet, state, metrics)
            self.status.last_reconcile_ms = observed
            self._inc("reconcile_wallet_ok")

    def _merge_snapshot_identity(self, wallet: str,
                                 snapshots: list[PositionState],
                                 observed_ms: int) -> list[PositionState]:
        existing = {item.asset: item for item in self.store.list_positions(wallet)}
        output = []
        for item in snapshots:
            previous = existing.get(item.asset)
            same_direction = bool(
                previous and previous.is_open
                and ((previous.signed_size > 0) == (item.signed_size > 0)))
            if same_direction:
                item.position_id = previous.position_id
                item.last_event_id = previous.last_event_id
                item.opened_at_ms = previous.opened_at_ms
                item.root_message_id = previous.root_message_id
                item.last_message_id = previous.last_message_id
            else:
                item.position_id = position_identity(
                    wallet, item.asset, f"REST-BASELINE-{observed_ms}")
            output.append(item)
        return output

    def _snapshot_mismatch(self, wallet: str,
                           snapshots: list[PositionState]) -> bool:
        current = {item.asset: item for item in
                   self.store.list_positions(wallet, open_only=True)}
        remote = {item.asset: item for item in snapshots if item.is_open}
        if set(current) != set(remote):
            return True
        return any(current[asset].signed_size != remote[asset].signed_size
                   for asset in current)

    def _rest_registry_worker(self) -> None:
        interval = max(120, self.config.rest_registry_poll_seconds)
        while not self.stop_event.wait(interval):
            live = set(self.status.live_wallets)
            # Unranked registry rows can never publish; polling them only
            # writes fills to the database.
            for wallet in self._ranked_registry_wallets():
                if self.stop_event.is_set():
                    return
                if wallet in live:
                    continue
                try:
                    complete = self._recover_wallet_fills(
                        wallet, max_pages=1, origin=EventOrigin.POLL)
                    if not complete:
                        self._inc("rest_registry_page_capped")
                except Exception as exc:
                    self.status.last_error = f"rest-poll:{wallet}:{exc}"[:500]
                    self._inc("rest_registry_wallet_failed")
                    logger.warning(
                        "smart_money_rest_registry_poll_failed wallet=%s error=%s",
                        wallet, str(exc)[:200])
            if not self.stop_event.is_set():
                self._maybe_recompute_rankings(_now_ms())
            self.status.last_registry_poll_ms = _now_ms()
            self._inc("rest_registry_poll_completed")

    def _reconcile_worker(self) -> None:
        interval = max(60, self.config.rest_reconcile_seconds)
        while not self.stop_event.is_set():
            if not self._needs_reconcile.is_set():
                elapsed_s = max(0.0, (_now_ms() - self.status.last_reconcile_ms) / 1000.0)
                remaining_s = max(0.0, interval - elapsed_s)
                if remaining_s > 0.0:
                    self._needs_reconcile.wait(timeout=min(2.0, remaining_s))
                    if self.stop_event.is_set():
                        return
                    if (not self._needs_reconcile.is_set()
                            and (_now_ms() - self.status.last_reconcile_ms) < interval * 1000):
                        continue
            self._needs_reconcile.clear()
            try:
                self._reconcile_all_live()
                if self.config.telegram_enabled:
                    self.store.promote_held_deliveries(capacity=self.config.queue_size)
            except Exception as exc:
                self.status.last_error = f"reconcile:{type(exc).__name__}:{exc}"[:500]
                logger.exception("smart_money_reconcile_failed")
                self.stop_event.wait(5.0)

    def _bootstrap_discovery_active(self, completed: int) -> bool:
        if self.status.qualified_registry_count >= self.config.registry_limit:
            return False
        if int(completed) >= self.config.discovery_bootstrap_cohorts:
            # Once bootstrap cohorts have finished and a full registry is at
            # >= 90% of target qualified (e.g. 95/100 due to a few transient
            # unranked wallets), switch to weekly refresh instead of looping
            # discovery every 15 minutes and cycling the registry.
            stable_floor = max(
                1, int(math.ceil(self.config.discovery_target_registry * 0.90)))
            if (self.status.registry_count >= self.config.registry_limit
                    and self.status.qualified_registry_count >= stable_floor):
                return False
        return bool(
            int(completed) < self.config.discovery_bootstrap_cohorts
            or self.status.qualified_registry_count
            < self.config.discovery_target_registry)

    def _run_discovery_once(self, *, activate: bool = True) -> bool:
        with self._maintenance_lock:
            return self._run_discovery_locked(activate=activate)

    def _run_discovery_locked(self, *, activate: bool = True) -> bool:
        started = _now_ms()
        cohort_index = self.store.completed_discovery_count()
        bootstrap_exploration = self._bootstrap_discovery_active(cohort_index)
        try:
            run = run_discovery(
                client=self.discovery_client,
                candidate_limit=self.config.discovery_candidate_limit,
                registry_limit=self.config.registry_limit,
                core_limit=self.config.core_wallet_limit,
                max_pages=self.config.rest_max_pages,
                minimum_closed_trades=self.config.minimum_closed_trades,
                minimum_altcoin_ratio=self.config.minimum_altcoin_ratio,
                minimum_unique_altcoins=self.config.minimum_unique_altcoins,
                cohort_index=cohort_index,
                prefer_unverified=bootstrap_exploration,
                prior_loader=self.store.discovery_priors,
            )
        except Exception as exc:
            try:
                self.store.record_discovery_failure(
                    run_id=f"SMDR-FAIL-{started}-{uuid.uuid4().hex[:8]}",
                    started_at_ms=started,
                    error=f"{type(exc).__name__}:{str(exc)[:400]}")
            except Exception:
                logger.exception("smart_money_discovery_failure_audit_failed")
            raise
        # One bounded cohort must not erase winners from other recent cohorts.
        # Re-rank the latest complete evidence globally; current verification
        # wins on duplicate wallet identity.
        combined = {
            item.wallet: item for item in self.store.recent_verified_candidates(
                now_ms=started, max_age_days=14)
            if int(dict(item.analytics_state).get("version") or 0)
            == ANALYTICS_STATE_VERSION
        }
        combined.update({item.wallet: item for item in run.verified})
        run.selected = select_verified(
            combined.values(), limit=self.config.registry_limit,
            core_limit=self.config.core_wallet_limit)
        with self._process_lock:
            replaced = self.store.commit_discovery_run(
                run, pinned_wallets=self.config.wallets)
        self.status.last_discovery_ms = int(run.completed_at_ms)
        self._discovery_not_before_ms = 0
        self._refresh_registry_status()
        if replaced:
            for row in self.store.list_wallets(selected_only=True):
                wallet = str(row.get("wallet") or "")
                if wallet and row.get("analytics_state"):
                    self._analytics[wallet] = dict(row["analytics_state"])
            if activate:
                for row in self.store.list_wallets(selected_only=True):
                    if bool(row.get("baseline_complete")):
                        continue
                    wallet = str(row.get("wallet") or "")
                    if not wallet or self.stop_event.is_set():
                        break
                    try:
                        self._reconcile_wallet(wallet, initial=True)
                    except Exception as exc:
                        self.status.last_error = (
                            f"discovery-baseline:{wallet}:{exc}")[:500]
                        self._inc("baseline_wallet_failed")
                self._rotate_ranked_live_wallets()
            self._refresh_registry_status()
            self._inc("discovery_registry_replaced")
        else:
            # Persist the audit result, but never erase a healthy registry when
            # upstream sources fail or no candidate clears completeness gates.
            self._inc("discovery_registry_preserved")
        self._inc("discovery_completed")
        return replaced

    def _discovery_worker(self) -> None:
        normal_interval_ms = self.config.discovery_interval_hours * 3_600_000
        bootstrap_interval_ms = (
            self.config.discovery_bootstrap_interval_minutes * 60_000)
        while not self.stop_event.is_set():
            now = _now_ms()
            if now < self._discovery_not_before_ms:
                self.stop_event.wait(min(
                    300.0, max(1.0,
                               (self._discovery_not_before_ms - now) / 1000.0)))
                continue
            try:
                completed = self.store.completed_discovery_count()
                bootstrap = self._bootstrap_discovery_active(completed)
                interval_ms = bootstrap_interval_ms if bootstrap else normal_interval_ms
                last = max(self.status.last_discovery_ms,
                           self.store.last_discovery_completed_ms())
            except Exception as exc:
                self.status.last_error = f"discovery_check:{type(exc).__name__}:{exc}"[:500]
                logger.exception("smart_money_discovery_check_failed")
                self.stop_event.wait(10.0)
                continue
            if last <= 0 or now - last >= interval_ms:
                try:
                    self._run_discovery_once()
                except Exception as exc:
                    self.status.last_error = f"discovery:{exc}"[:500]
                    self._inc("discovery_failed")
                    retry_seconds = min(900, max(
                        60, self.config.discovery_bootstrap_interval_minutes * 60
                        if bootstrap else self.config.discovery_interval_hours * 300))
                    self._discovery_not_before_ms = (
                        _now_ms() + retry_seconds * 1000)
                    logger.exception("smart_money_discovery_failed")
                    # A source/API failure is isolated and retried later; it
                    # never modifies the active registry or scanner lifecycle.
                    if self.stop_event.wait(retry_seconds):
                        return
                    continue
            remaining_ms = max(
                60_000, interval_ms - max(0, _now_ms() - max(
                    self.status.last_discovery_ms, last)))
            self.stop_event.wait(min(300.0, remaining_ms / 1000.0))

    def _ranking_worker(self) -> None:
        rank_interval = max(3600, int(self.config.ranking_interval_hours) * 3600)
        prune_interval = min(rank_interval, 86_400)
        last_rank = time.monotonic()
        # Run the first prune shortly after startup (5 min) so frequent deploys
        # never reset the 24h timer and skip retention cleanup indefinitely.
        next_wait = min(300.0, float(prune_interval))
        while not self.stop_event.wait(next_wait):
            next_wait = float(prune_interval)
            try:
                now_mono = time.monotonic()
                do_rank = (now_mono - last_rank) >= rank_interval
                # Discovery and full-registry refresh share one bounded
                # maintenance lane; they can never multiply REST pressure.
                with self._maintenance_lock:
                    if do_rank:
                        self._last_rank_signature = None
                        self._bootstrap_registry()
                        self._rotate_ranked_live_wallets()
                        last_rank = now_mono
                    self.store.prune(
                        event_days=self.config.retention_event_days,
                        fill_days=self.config.retention_fill_days)
            except Exception as exc:
                self.status.last_error = f"ranking:{exc}"[:500]
                logger.exception("smart_money_ranking_failed")

    def _rotate_ranked_live_wallets(self) -> None:
        selected = tuple(self._select_live_wallets())
        if selected == tuple(self.status.live_wallets):
            return
        current = set(self.status.live_wallets)
        for wallet in selected:
            if wallet in current or self.stop_event.is_set():
                continue
            try:
                self._reconcile_wallet(wallet, initial=True)
            except Exception as exc:
                logger.warning(
                    "smart_money_rotation_baseline_failed wallet=%s error=%s",
                    wallet, str(exc)[:200])
        self.store.set_live_wallets(selected)
        self.status.live_wallets = selected
        self._stream_connected_once = False
        self._stream_rotate.set()
        self._inc("live_registry_rotated")

    def _maybe_recompute_rankings(self, now_ms: int, *,
                                  min_interval_ms: int = 1_800_000) -> bool:
        """Recompute rankings only when wallet state changed and cooldown elapsed.

        Avoids rewriting 134 ``analytics_state_json`` blobs every 2 minutes when
        no new fills arrived (saving ~250k redundant Postgres UPDATEs/day).
        """
        if not self._rankings_dirty_wallets and self._last_rankings_recompute_ms > 0:
            return False
        if (self._last_rankings_recompute_ms > 0
                and (now_ms - self._last_rankings_recompute_ms) < min_interval_ms):
            return False
        self._recompute_rankings(now_ms)
        self._rotate_ranked_live_wallets()
        return True

    def _recompute_rankings(self, now_ms: int) -> list[WalletMetrics]:
        import json as _json
        dirty = set(self._rankings_dirty_wallets)
        self._rankings_dirty_wallets.clear()
        all_metrics = []
        for wallet in self._registry_wallets():
            cached_state = self._analytics.get(wallet)
            if cached_state is None:
                row = self.store.get_wallet(wallet) or {}
                cached_state = row.get("analytics_state") or new_analytics_state()
            state = trim_analytics_state(cached_state, now_ms=now_ms)
            self._analytics[wallet] = state
            metrics = self._metrics(
                wallet, state,
                self.store.list_positions(wallet, open_only=True), now_ms)
            digest = _json.dumps(metrics.to_dict(), sort_keys=True, ensure_ascii=False)
            if wallet in dirty or self._metrics_digests.get(wallet) != digest:
                self.store.set_wallet_analytics(wallet, state, metrics)
                self._metrics_digests[wallet] = digest
            all_metrics.append(metrics)
        decisions = rank_tiered_wallet_metrics(
            all_metrics, registry_limit=self.config.registry_limit,
            core_limit=self.config.core_wallet_limit)
        rank_sig = tuple(
            (idx, d.metrics.wallet, str(d.tier), str(d.reason),
             round(float(d.metrics.score or 0), 6))
            for idx, d in enumerate(decisions, start=1)
        )
        if rank_sig != self._last_rank_signature:
            self.store.replace_tiered_ranks(decisions)
            self._last_rank_signature = rank_sig
        self._last_rankings_recompute_ms = now_ms
        self._refresh_registry_status()
        self._inc("ranking_completed")
        return [decision.metrics for decision in decisions]

    def _metrics(self, wallet: str, state: Mapping[str, Any],
                 positions, now_ms: int) -> WalletMetrics:
        return metrics_from_state(
            wallet, state, now_ms=now_ms, positions=positions,
            minimum_closed_trades=self.config.minimum_closed_trades,
            minimum_altcoin_ratio=self.config.minimum_altcoin_ratio,
            minimum_unique_altcoins=self.config.minimum_unique_altcoins)

    def _report_worker(self) -> None:
        last_day = ""
        while not self.stop_event.wait(30.0):
            local = datetime.now(_IRAN)
            if local.hour < self.config.report_hour_iran or local.date().isoformat() == last_day:
                continue
            day = local.date().isoformat()
            start_local = datetime.combine(
                local.date(), datetime.min.time(), tzinfo=_IRAN)
            since_ms = int(start_local.astimezone(timezone.utc).timestamp() * 1000)
            wallets = self.store.list_wallets(selected_only=True)
            rankings = []
            for row in wallets:
                if int(row.get("rank_value") or 0) <= 0:
                    continue
                try:
                    rankings.append(WalletMetrics.from_dict(row.get("metrics") or {}))
                except Exception:
                    continue
            rankings.sort(key=lambda item: item.rank or 999999)
            events = self.store.recent_events(since_ms=since_ms, limit=1000)
            positions = self.store.list_positions(open_only=True)
            freshness = max((int(row.get("last_fill_time_ms") or 0)
                             for row in wallets), default=0)
            text = format_daily_report(
                day=day, rankings=rankings, open_positions=positions,
                events=events, freshness_ms=freshness,
                lifecycle={
                    "registry": len(wallets),
                    "tier_a": sum(str(row.get("selection_tier") or "")
                                  == TIER_A_ALT_CORE for row in wallets),
                    "tier_b": sum(str(row.get("selection_tier") or "")
                                  == TIER_B_PROVEN_CRYPTO for row in wallets),
                    "live": len(self.status.live_wallets),
                    "low_confidence": sum(
                        bool((row.get("metrics") or {}).get("low_confidence_reason"))
                        for row in wallets),
                })
            status = (
                "PENDING" if self.config.telegram_enabled
                and self._publication_ready.is_set()
                else "SKIPPED_PUBLICATION_GATE" if self.config.telegram_enabled
                else "SKIPPED_TELEGRAM_DISABLED")
            created = self.store.create_report(
                daily_report_identity(day), day, text, delivery_status=status)
            last_day = day
            self._inc("daily_report_created" if created
                      else "daily_report_already_exists")

    def _lease_worker(self) -> None:
        last_ok_ms = _now_ms()
        wait_s = 30.0
        while not self.stop_event.wait(wait_s):
            try:
                renewed = self.store.acquire_lease(
                    "smart_money_runtime", self._owner_id,
                    ttl_ms=_RUNTIME_LEASE_TTL_MS)
            except Exception as exc:
                self.status.last_error = f"lease:{type(exc).__name__}:{exc}"[:500]
                logger.warning("smart_money_lease_renew_error error=%s", str(exc)[:200])
                if (_now_ms() - last_ok_ms) >= (_RUNTIME_LEASE_TTL_MS - 5_000):
                    self.status.phase = "LEASE_LOST"
                    self.stop_event.set()
                    return
                wait_s = 3.0
                continue
            if not renewed:
                self.status.last_error = "smart money singleton lease lost"
                self.status.phase = "LEASE_LOST"
                self.stop_event.set()
                return
            last_ok_ms = _now_ms()
            wait_s = 30.0

    def _inc(self, name: str, amount: int = 1) -> None:
        with self._status_lock:
            self.status.counters[name] = (
                self.status.counters.get(name, 0) + int(amount))


def _now_ms() -> int:
    return int(time.time() * 1000)
