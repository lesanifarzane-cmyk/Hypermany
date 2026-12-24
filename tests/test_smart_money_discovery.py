from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import json
import sqlite3
import urllib.error

import pytest

import smart_money.discovery as discovery
import smart_money.runtime as runtime_module
from smart_money.analytics import new_analytics_state
from smart_money.config import SmartMoneyConfig
from smart_money.discovery import (
    CandidateHint, DiscoveryRun, LEADERBOARD_URL, VAULTS_URL, VerifiedWallet,
    prefilter_candidates, run_discovery, select_verified, verify_candidate,
)
from smart_money.hyperliquid import (
    HyperliquidError, HyperliquidPublicClient, order_fill_rows,
)
from smart_money.models import WalletMetrics
from smart_money.selection import TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO
from smart_money.store import SqlRadarStore
from smart_money.telegram import DedicatedTelegramPublisher, TelegramDeliveryError


WALLET_A = "0x" + "a" * 40
WALLET_B = "0x" + "b" * 40
WALLET_C = "0x" + "c" * 40


def _leaderboard_row(wallet: str, *, pnl: str = "10000") -> dict:
    return {
        "ethAddress": wallet,
        "accountValue": "50000",
        "windowPerformances": [
            ["week", {"pnl": "100", "roi": "0.02", "vlm": "10000"}],
            ["month", {"pnl": pnl, "roi": "0.20", "vlm": "1000000"}],
            ["allTime", {"pnl": "20000", "roi": "0.40", "vlm": "5000000"}],
        ],
    }


def _exit_rows(now_ms: int, count: int = 20) -> list[dict]:
    # The bounded window starts inside a still-open position. Each official
    # reduction has audited closedPnl/fee and is a valid realized exit sample.
    return [{
        "coin": "SOL",
        "side": "A",
        "px": "100",
        "sz": "1",
        "startPosition": str(21 - index),
        "time": now_ms - (count - index) * 1_000,
        "tid": index + 1,
        "closedPnl": "10",
        "fee": "0.1",
    } for index in range(count)]


class OfficialClient:
    def __init__(self, rows, *, complete=True):
        self.rows = list(rows)
        self.complete = complete

    def historical_fills(self, *args, **kwargs):
        return list(self.rows), self.complete

    def normalize_fill_payload(self, payload):
        return dict(payload), "PERP"

    def historical_funding(self, *args, **kwargs):
        return [], True

    def clearinghouse_state(self, *args, **kwargs):
        return {"assetPositions": []}

    def spot_clearinghouse_state(self, *args, **kwargs):
        return {"balances": []}

    def positions_from_state(self, *args, **kwargs):
        return []

    def positions_from_spot_state(self, *args, **kwargs):
        return []


def _verify(client, now_ms=2_000_000_000_000):
    return verify_candidate(
        CandidateHint(WALLET_C, 999999.0), client, now_ms=now_ms,
        max_pages=5, minimum_closed_trades=20,
        minimum_altcoin_ratio=0.50, minimum_unique_altcoins=1,
    )


def test_candidate_source_filters_vault_address_and_leader_deterministically():
    leaderboard = {"leaderboardRows": [
        _leaderboard_row(WALLET_C, pnl="9000"),
        _leaderboard_row(WALLET_A, pnl="50000"),
        _leaderboard_row(WALLET_B, pnl="40000"),
    ]}
    vaults = [{"summary": {
        "vaultAddress": WALLET_A,
        "leader": WALLET_B,
    }}]
    first, total = prefilter_candidates(leaderboard, vaults, limit=60)
    second, _ = prefilter_candidates(leaderboard, vaults, limit=60)
    assert total == 1
    assert [item.wallet for item in first] == [WALLET_C]
    assert first == second


def test_candidate_prefilter_keeps_anchor_and_rotates_source_cohorts():
    wallets = [f"0x{index:040x}" for index in range(1, 21)]
    leaderboard = {"leaderboardRows": [
        _leaderboard_row(wallet, pnl=str(10_000 + index))
        for index, wallet in enumerate(wallets)
    ]}
    first, total = prefilter_candidates(
        leaderboard, [], limit=8, cohort_index=0)
    second, total_again = prefilter_candidates(
        leaderboard, [], limit=8, cohort_index=1)
    assert total == total_again == 20
    assert len(first) == len(second) == 8
    assert first[0].wallet == second[0].wallet
    assert {item.wallet for item in first[1:]} != {
        item.wallet for item in second[1:]}


def test_boundary_position_uses_official_exit_samples_without_false_low_confidence():
    now = 2_000_000_000_000
    verified = _verify(OfficialClient(_exit_rows(now)), now)
    assert verified.metrics.valid_closed_trades_90d == 20
    assert verified.metrics.realized_net_90d == Decimal("198.0")
    assert verified.metrics.win_rate_90d == 1.0
    assert verified.metrics.data_complete is True
    assert verified.metrics.low_confidence_reason == ""
    assert verified.eligible
    assert "HISTORY_STARTS_INSIDE_OPEN_TRADE" in \
        verified.analytics_state["incomplete_reasons"]
    assert select_verified([verified], limit=30)[0].metrics.rank == 1


def test_complete_prior_verification_refreshes_incrementally_without_double_count():
    now = 2_000_000_000_000
    client = OfficialClient(_exit_rows(now))
    first = _verify(client, now)
    second = verify_candidate(
        CandidateHint(WALLET_C, 1.0), client,
        now_ms=now + 86_400_000, max_pages=5,
        minimum_closed_trades=20, minimum_altcoin_ratio=0.50,
        minimum_unique_altcoins=1, prior_state=first.analytics_state)
    assert second.evidence["verification_mode"] == "INCREMENTAL"
    assert second.evidence["fills_request_start_ms"] == now
    assert second.metrics.realized_net_90d == first.metrics.realized_net_90d
    assert second.metrics.valid_closed_trades_90d == 20
    assert second.analytics_state["fills_verified_through_ms"] == \
        now + 86_400_000


def test_legacy_analytics_semantics_force_clean_full_rebuild():
    now = 2_000_000_000_000
    client = OfficialClient(_exit_rows(now))
    first = _verify(client, now)
    legacy = dict(first.analytics_state)
    legacy["version"] = 2
    rebuilt = verify_candidate(
        CandidateHint(WALLET_C, 1.0), client,
        now_ms=now + 86_400_000, max_pages=5,
        minimum_closed_trades=20, minimum_altcoin_ratio=0.50,
        minimum_unique_altcoins=1, prior_state=legacy)
    assert rebuilt.evidence["verification_mode"] == "FULL"
    assert rebuilt.evidence["fills_request_start_ms"] == \
        now + 86_400_000 - 95 * 86_400_000
    assert rebuilt.analytics_state["version"] == 4
    assert rebuilt.metrics.valid_closed_trades_90d == 20


def test_page_cap_remains_blocking_and_cannot_be_selected():
    now = 2_000_000_000_000
    verified = _verify(OfficialClient(_exit_rows(now), complete=False), now)
    assert verified.metrics.data_complete is False
    assert "REST_HISTORY_PAGE_CAP_REACHED" in \
        verified.metrics.low_confidence_reason
    assert not verified.eligible
    assert select_verified([verified], limit=30) == []


def test_incomplete_candidate_uses_cooldown_instead_of_repeating_full_history():
    now = 2_000_000_000_000
    incomplete = _verify(OfficialClient(_exit_rows(now), complete=False), now)

    class Source:
        def fetch(self, url):
            if url == LEADERBOARD_URL:
                return {"leaderboardRows": [_leaderboard_row(WALLET_C)]}, "leader"
            assert url == VAULTS_URL
            return [], "vaults"

    class NoOfficialCalls:
        def __getattr__(self, name):
            raise AssertionError(f"cooldown must not call official API: {name}")

    run = run_discovery(
        client=NoOfficialCalls(), source_client=Source(), now_ms=now + 1_000,
        candidate_limit=60, registry_limit=30, max_pages=5,
        minimum_closed_trades=20, minimum_altcoin_ratio=.5,
        minimum_unique_altcoins=1,
        prior_records={WALLET_C: {
            "metrics": incomplete.metrics.to_dict(),
            "analytics_state": incomplete.analytics_state,
            "evidence": incomplete.evidence,
            "verified_at_ms": now,
        }})
    assert len(run.verified) == 1
    assert run.verified[0].evidence["verification_mode"] == \
        "CACHED_INCOMPLETE_COOLDOWN"
    assert run.selected == []


def _eligible_verified(wallet: str, *, rank: int = 1) -> VerifiedWallet:
    state = new_analytics_state()
    state["last_fill_time_ms"] = 1_999_999_999_000
    state["funding_last_time_ms"] = 1_999_999_998_000
    metrics = WalletMetrics(
        wallet=wallet,
        realized_net_30d=Decimal("100"),
        realized_net_90d=Decimal("300"),
        profit_factor_30d=2.0,
        profit_factor_90d=2.0,
        valid_closed_trades_30d=20,
        valid_closed_trades_90d=30,
        altcoin_trade_ratio=0.9,
        unique_altcoins_90d=5,
        data_freshness_ms=state["last_fill_time_ms"],
        data_complete=True,
        score=88.0,
        rank=rank,
    )
    return VerifiedWallet(
        wallet=wallet,
        metrics=metrics,
        analytics_state=state,
        evidence={"metrics_source": "DOCUMENTED_HYPERLIQUID_INFO_API"},
        source_hint=CandidateHint(wallet, 1.0),
    )


def test_tiered_selection_relaxes_only_alt_identity_and_never_unsafe_exposure():
    strict = _eligible_verified(WALLET_A)
    tier_b = _eligible_verified(WALLET_B)
    tier_b.metrics = replace(
        tier_b.metrics,
        low_confidence_reason="LOW_ALTCOIN_ACTIVITY,LOW_ALTCOIN_DIVERSITY",
        altcoin_trade_ratio=0.0, unique_altcoins_90d=0, score=75.0)
    unsafe = _eligible_verified(WALLET_C)
    unsafe.metrics = replace(
        unsafe.metrics,
        low_confidence_reason="UNSAFE_OR_OPAQUE_EXPOSURE",
        unsafe_exposure_fill_count_90d=1, score=99.0)

    selected = select_verified(
        [tier_b, unsafe, strict], limit=50, core_limit=30)
    assert [item.wallet for item in selected] == [WALLET_A, WALLET_B]
    assert selected[0].selection_tier == TIER_A_ALT_CORE
    assert selected[1].selection_tier == TIER_B_PROVEN_CRYPTO
    assert selected[1].selection_reason == "COMPLETE_CRYPTO_PERFORMER"
    assert all(item.wallet != WALLET_C for item in selected)


def test_candidate_screen_rejects_internal_position_chain_mismatch():
    now = 2_000_000_000_000
    coherent = [
        # px/sz sized so the wallet clears the owner's $100k/day screen
        # (2026-12-24) — volume is incidental to what this test exercises.
        {"coin": "SOL", "side": "B", "sz": "1", "px": "100000",
         "startPosition": "0", "time": now - 3_000, "tid": 1},
        {"coin": "SOL", "side": "A", "sz": ".5", "px": "100000",
         "startPosition": "1", "time": now - 2_000, "tid": 2},
        {"coin": "SOL", "side": "A", "sz": ".5", "px": "100000",
         "startPosition": ".5", "time": now - 1_000, "tid": 3},
    ]

    class Client:
        def __init__(self, rows):
            self.rows = rows

        def user_fills(self, *args, **kwargs):
            return list(self.rows)

    hint = CandidateHint(WALLET_C, 1.0)
    passed = discovery._screen_candidate(
        hint, Client(coherent), now_ms=now, minimum_closed_trades=2,
        minimum_altcoin_ratio=.55, minimum_unique_altcoins=1)
    assert passed["passed"] is True
    assert passed["evidence"]["position_chain_mismatches"] == 0

    broken = [dict(row) for row in coherent]
    broken[1]["startPosition"] = "2"
    rejected = discovery._screen_candidate(
        hint, Client(broken), now_ms=now, minimum_closed_trades=2,
        minimum_altcoin_ratio=.55, minimum_unique_altcoins=1)
    assert rejected["passed"] is False
    assert "SCREEN_POSITION_CHAIN_MISMATCH" in rejected["evidence"]["reasons"]

    btc = [{**row, "coin": "BTC"} for row in coherent]
    proven_crypto = discovery._screen_candidate(
        hint, Client(btc), now_ms=now, minimum_closed_trades=2,
        minimum_altcoin_ratio=.55, minimum_unique_altcoins=1)
    assert proven_crypto["passed"] is True
    assert proven_crypto["evidence"]["alt_focus_hint"] is False
    assert proven_crypto["evidence"]["discovery_lane_hint"] == \
        TIER_B_PROVEN_CRYPTO
    assert "SCREEN_LOW_ALTCOIN_ACTIVITY" in \
        proven_crypto["evidence"]["advisory_reasons"]

    for asset in ("xyz:GOLD", "@107"):
        synthetic = [{**row, "coin": asset} for row in coherent]
        non_crypto = discovery._screen_candidate(
            hint, Client(synthetic), now_ms=now, minimum_closed_trades=2,
            minimum_altcoin_ratio=.55, minimum_unique_altcoins=1)
        assert non_crypto["passed"] is False
        assert "SCREEN_UNSAFE_OR_OPAQUE_EXPOSURE" in \
            non_crypto["evidence"]["reasons"]
        assert non_crypto["evidence"]["unsafe_exposure_fill_count"] == 3
        assert non_crypto["evidence"]["unique_altcoins"] == 0


def test_capped_recent_screen_is_uncertain_not_a_false_negative():
    now = 2_000_000_000_000
    rows = [{
        "coin": "BTC", "side": "B", "sz": "1", "px": "50000",
        "startPosition": str(index), "time": now - 2_000 + index,
        "tid": index + 1,
    } for index in range(2_000)]

    class Client:
        def user_fills(self, *args, **kwargs):
            return rows

    screen = discovery._screen_candidate(
        CandidateHint(WALLET_C, 1.0), Client(), now_ms=now,
        minimum_closed_trades=20, minimum_altcoin_ratio=.55,
        minimum_unique_altcoins=3)
    assert screen["passed"] is True
    assert screen["evidence"]["recent_fill_cap_reached"] is True
    assert screen["evidence"]["capped_uncertain"] is True
    assert "SCREEN_LOW_ALTCOIN_ACTIVITY" in \
        screen["evidence"]["advisory_reasons"]
    assert screen["evidence"]["reasons"] == []

    rows[100]["startPosition"] = "9999"
    ambiguous = discovery._screen_candidate(
        CandidateHint(WALLET_C, 1.0), Client(), now_ms=now,
        minimum_closed_trades=20, minimum_altcoin_ratio=.55,
        minimum_unique_altcoins=3)
    assert ambiguous["passed"] is True
    assert "SCREEN_POSITION_CHAIN_MISMATCH" in \
        ambiguous["evidence"]["advisory_reasons"]


def test_screen_shortlist_reserves_bounded_capped_exploration():
    hints = [CandidateHint(f"0x{index:040x}", 100 - index)
             for index in range(1, 13)]
    screens = {}
    for index, hint in enumerate(hints):
        uncertain = index >= 8
        screens[hint.wallet] = {
            "passed": True,
            "evidence": {"capped_uncertain": uncertain},
        }
    selected = discovery._screen_shortlist(hints, screens, limit=8)
    selected_wallets = {item.wallet for item in selected}
    assert len(selected) == 8
    assert len(selected_wallets & {item.wallet for item in hints[:8]}) == 6
    assert len(selected_wallets & {item.wallet for item in hints[8:]}) == 2
    assert discovery._screen_shortlist(hints, screens, limit=1) == [hints[0]]


def test_screen_shortlist_reserves_proven_crypto_without_diluting_core_lane():
    hints = [CandidateHint(f"0x{index:040x}", 100 - index)
             for index in range(1, 13)]
    screens = {
        hint.wallet: {
            "passed": True,
            "evidence": {
                "capped_uncertain": False,
                "alt_focus_hint": index < 8,
            },
        }
        for index, hint in enumerate(hints)
    }
    selected = discovery._screen_shortlist(hints, screens, limit=8)
    selected_wallets = {item.wallet for item in selected}
    assert len(selected_wallets & {item.wallet for item in hints[:8]}) == 6
    assert len(selected_wallets & {item.wallet for item in hints[8:]}) == 2


def test_discovery_screens_broad_pool_before_expensive_verification(monkeypatch):
    wallets = [f"0x{index:040x}" for index in range(1, 5)]
    hints = [CandidateHint(wallet, 100.0 - index)
             for index, wallet in enumerate(wallets)]

    class Source:
        def fetch(self, url):
            return ({"leaderboardRows": []}, "leader") if url == LEADERBOARD_URL \
                else ([], "vaults")

    calls = []

    def prefilter(*args, **kwargs):
        assert kwargs["limit"] == 4
        return hints, len(hints)

    def screen(hint, _client, **kwargs):
        calls.append(("screen", hint.wallet))
        passed = hint.wallet in {wallets[0], wallets[2]}
        return {
            "wallet": hint.wallet,
            "source_score": str(hint.source_score),
            "passed": passed,
            "evidence": {
                "screened_at_ms": kwargs["now_ms"],
                "passed": passed,
                "reasons": [] if passed else ["SCREEN_LOW_ALTCOIN_ACTIVITY"],
            },
        }

    def verify(hint, _client, **_kwargs):
        calls.append(("verify", hint.wallet))
        return _eligible_verified(hint.wallet)

    monkeypatch.setattr(discovery, "prefilter_candidates", prefilter)
    monkeypatch.setattr(discovery, "_screen_candidate", screen)
    monkeypatch.setattr(discovery, "verify_candidate", verify)
    run = run_discovery(
        client=object(), source_client=Source(), now_ms=2_000_000_000_000,
        candidate_limit=2, registry_limit=2)

    assert run.screen_pool_count == 4
    assert run.candidate_count == 2
    assert {wallet for kind, wallet in calls if kind == "verify"} == {
        wallets[0], wallets[2]}
    assert run.summary()["screen_pass_count"] == 2
    assert all("candidate_screen" in item.evidence for item in run.verified)


def test_runtime_discovery_uses_configured_rest_page_cap(monkeypatch, tmp_path):
    captured = {}

    def fake_run_discovery(**kwargs):
        captured.update(kwargs)
        return DiscoveryRun(
            run_id="runtime-cap", started_at_ms=10, completed_at_ms=20,
            leaderboard_sha256="l", vaults_sha256="v")

    monkeypatch.setattr(runtime_module, "run_discovery", fake_run_discovery)
    config = SmartMoneyConfig(enabled=True, rest_max_pages=7)
    store = SqlRadarStore(tmp_path / "runtime-cap.db", use_postgres=False)
    runtime = runtime_module.SmartMoneyRuntime(
        config, store=store, client=object())
    assert runtime._run_discovery_locked(activate=False) is False
    assert captured["max_pages"] == 7


def test_schema_init_upgrades_known_legacy_analytics_columns(tmp_path):
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE smart_money_wallets (
            wallet TEXT PRIMARY KEY,
            selected INTEGER NOT NULL DEFAULT 0,
            live_enabled INTEGER NOT NULL DEFAULT 0,
            rank_value INTEGER NOT NULL DEFAULT 0,
            score_value TEXT NOT NULL DEFAULT '0',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            baseline_complete INTEGER NOT NULL DEFAULT 0,
            data_status TEXT NOT NULL DEFAULT 'NEW',
            last_fill_time_ms BIGINT NOT NULL DEFAULT 0,
            last_fill_id TEXT NOT NULL DEFAULT '',
            last_reconcile_ms BIGINT NOT NULL DEFAULT 0,
            last_funding_time_ms BIGINT NOT NULL DEFAULT 0,
            created_at_ms BIGINT NOT NULL,
            updated_at_ms BIGINT NOT NULL
        );
        CREATE TABLE smart_money_discovery_candidates (
            run_id TEXT NOT NULL,
            wallet TEXT NOT NULL,
            source_score TEXT NOT NULL DEFAULT '0',
            verification_status TEXT NOT NULL,
            selected INTEGER NOT NULL DEFAULT 0,
            metrics_json TEXT NOT NULL DEFAULT '{}',
            evidence_json TEXT NOT NULL DEFAULT '{}',
            created_at_ms BIGINT NOT NULL,
            PRIMARY KEY (run_id, wallet)
        );
    """)
    connection.close()

    store = SqlRadarStore(path, use_postgres=False)
    store.init_schema()
    with store._connection() as db:
        wallet_columns = {
            row["name"] for row in
            db.execute("PRAGMA table_info(smart_money_wallets)").fetchall()}
        candidate_columns = {
            row["name"] for row in db.execute(
                "PRAGMA table_info(smart_money_discovery_candidates)").fetchall()}
    assert {"analytics_state_json", "selection_tier", "selection_reason"} \
        <= wallet_columns
    assert {"analytics_state_json", "selection_tier", "selection_reason"} \
        <= candidate_columns


def test_discovery_commit_is_audited_atomic_and_never_empties_healthy_registry(tmp_path):
    store = SqlRadarStore(tmp_path / "discovery.db", use_postgres=False)
    store.init_schema()
    store.upsert_wallet(WALLET_A, selected=True)

    empty = DiscoveryRun(
        run_id="empty", started_at_ms=100, completed_at_ms=200,
        leaderboard_sha256="l", vaults_sha256="v")
    assert store.commit_discovery_run(empty) is False
    assert [row["wallet"] for row in store.list_wallets(selected_only=True)] == [WALLET_A]
    assert store.last_discovery_completed_ms() == 200

    selected = select_verified([_eligible_verified(WALLET_C)])[0]
    complete = DiscoveryRun(
        run_id="complete", started_at_ms=300, completed_at_ms=400,
        leaderboard_sha256="l2", vaults_sha256="v2",
        source_candidate_count=100, screen_pool_count=2, candidate_count=1,
        screened=[{
            "wallet": WALLET_B, "source_score": "9.5", "passed": False,
            "evidence": {
                "screened_at_ms": 300, "passed": False,
                "reasons": ["SCREEN_LOW_ALTCOIN_ACTIVITY"],
            },
        }],
        verified=[selected], selected=[selected])
    assert store.commit_discovery_run(complete) is True
    rows = store.list_wallets(selected_only=True)
    assert [row["wallet"] for row in rows] == [WALLET_C]
    assert rows[0]["rank_value"] == 1
    assert rows[0]["selection_tier"] == TIER_A_ALT_CORE
    assert rows[0]["last_fill_time_ms"] == 1_999_999_999_000
    assert rows[0]["last_funding_time_ms"] == 1_999_999_998_000
    assert rows[0]["baseline_complete"] == 0
    prior = store.discovery_priors([WALLET_C])[WALLET_C]
    assert prior["analytics_state"]["last_fill_time_ms"] == \
        selected.analytics_state["last_fill_time_ms"]
    assert prior["metrics"]["rank"] == 1
    with store._connection() as db:
        screened = db.execute(
            """SELECT verification_status, evidence_json
               FROM smart_money_discovery_candidates
               WHERE run_id = ? AND wallet = ?""",
            ("complete", WALLET_B)).fetchone()
    assert screened["verification_status"] == "SCREEN_REJECTED"
    assert json.loads(screened["evidence_json"])["candidate_source_only"] is True
    assert store.last_discovery_completed_ms() == 400
    store.record_discovery_failure(
        run_id="failed", started_at_ms=500, error="source unavailable")
    # Failed attempts are durable evidence but never postpone/replace the last
    # complete registry run.
    assert store.last_discovery_completed_ms() == 400

    refreshed = WalletMetrics.from_dict({**selected.metrics.to_dict(), "rank": 0})
    store.set_wallet_analytics(WALLET_C, selected.analytics_state, refreshed)
    assert store.get_wallet(WALLET_C)["rank_value"] == 1
    incomplete = WalletMetrics.from_dict({
        **selected.metrics.to_dict(), "rank": 0,
        "low_confidence_reason": "REST_HISTORY_PAGE_CAP_REACHED",
        "data_complete": False,
    })
    store.set_wallet_analytics(WALLET_C, selected.analytics_state, incomplete)
    assert store.get_wallet(WALLET_C)["rank_value"] == 0

    repair = DiscoveryRun(
        run_id="repair", started_at_ms=600, completed_at_ms=700,
        verified=[selected], selected=[selected])
    assert store.commit_discovery_run(repair)
    repaired = store.get_wallet(WALLET_C)
    assert repaired["rank_value"] == 1
    assert repaired["analytics_state"].get("incomplete_reasons") == []

    newer_state = dict(selected.analytics_state)
    newer_state["last_fill_time_ms"] += 1_000
    newer_state["data_complete"] = False
    newer_state["permanent_incomplete"] = True
    newer_state["incomplete_reasons"] = ["ANALYTICS_START_POSITION_MISMATCH"]
    store.set_wallet_analytics(WALLET_C, newer_state, incomplete)
    stale_discovery = DiscoveryRun(
        run_id="stale", started_at_ms=800, completed_at_ms=900,
        verified=[selected], selected=[selected])
    assert store.commit_discovery_run(stale_discovery)
    preserved = store.get_wallet(WALLET_C)
    assert preserved["analytics_state"]["last_fill_time_ms"] == \
        newer_state["last_fill_time_ms"]
    assert preserved["rank_value"] == 0


def test_activation_requires_same_bot_exact_viva_mon_signals_and_old_journal_off(
        monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://durable.example/viva")
    config = SmartMoneyConfig(
        enabled=True,
        telegram_enabled=True,
        telegram_bot_token="same-token",
        telegram_chat_id="-100-retired",
        details_chat_id="-100-details",
        allow_viva_mon_signals_destination=True,
    )
    assert config.activation_errors(
        existing_channel_ids=["-100-retired"],
        viva_mon_signals_chat_id="-100-retired",
        legacy_journal_explicitly_disabled=True,
        viva_bot_token="same-token",
    ) == []
    assert any("same current VIVA" in item for item in config.activation_errors(
        viva_mon_signals_chat_id="-100-retired",
        legacy_journal_explicitly_disabled=True,
        viva_bot_token="different-token",
    ))
    assert any("must target the exact VIVA-MON-SIGNALS" in item for item in
               SmartMoneyConfig(
                   enabled=True, telegram_enabled=True,
                   telegram_bot_token="same-token", telegram_chat_id="-100-wrong",
                   allow_viva_mon_signals_destination=True,
               ).activation_errors(
                   viva_mon_signals_chat_id="-100-retired",
                   legacy_journal_explicitly_disabled=True,
                   viva_bot_token="same-token"))
    assert any("not explicitly disabled" in item for item in
               config.activation_errors(
                   viva_mon_signals_chat_id="-100-retired",
                   legacy_journal_explicitly_disabled=False,
                   viva_bot_token="same-token"))


def test_telegram_permission_preflight_is_read_only_and_exact_destination():
    calls = []

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"ok": True, "result": self.payload}).encode()

    def opener(request, timeout):
        method = request.full_url.rsplit("/", 1)[-1]
        calls.append(method)
        if method == "getMe":
            return Response({"id": 123, "is_bot": True})
        if method == "getChat":
            return Response({"id": -100123, "type": "channel",
                             "title": "VIVA-MON-SIGNALS"})
        if method == "getChatMember":
            return Response({
                "status": "administrator", "can_post_messages": True})
        raise AssertionError("preflight must never send a message")

    publisher = DedicatedTelegramPublisher(
        "same-viva-token", "-100123", opener=opener)
    proof = publisher.verify_destination()
    assert proof["can_post_messages"] is True
    assert proof["chat_title"] == "VIVA-MON-SIGNALS"
    assert calls == ["getMe", "getChat", "getChatMember"]

    def wrong_title(request, timeout):
        method = request.full_url.rsplit("/", 1)[-1]
        if method == "getMe":
            return Response({"id": 123, "is_bot": True})
        return Response({
            "id": -100123, "type": "channel", "title": "Wrong Channel"})

    with pytest.raises(TelegramDeliveryError, match="exact VIVA-MON-SIGNALS"):
        DedicatedTelegramPublisher(
            "same-viva-token", "-100123", opener=wrong_title
        ).verify_destination()

    def renamed_with_perm(request, timeout):
        method = request.full_url.rsplit("/", 1)[-1]
        if method == "getMe":
            return Response({"id": 123, "is_bot": True})
        if method == "getChat":
            return Response({"id": -100123, "type": "channel", "title": "📈 VIVA-HYPE-PERP"})
        return Response({"status": "administrator", "can_post_messages": True})

    renamed_proof = DedicatedTelegramPublisher(
        "same-viva-token", "-100123", opener=renamed_with_perm
    ).verify_destination(enforce_title=False)
    assert renamed_proof["chat_title"] == "📈 VIVA-HYPE-PERP"
    assert renamed_proof["can_post_messages"] is True

    def denied(request, timeout):
        method = request.full_url.rsplit("/", 1)[-1]
        if method == "getMe":
            return Response({"id": 123, "is_bot": True})
        if method == "getChat":
            return Response({"id": -100123, "type": "channel",
                             "title": "VIVA-MON-SIGNALS"})
        return Response({"status": "member", "can_post_messages": False})

    with pytest.raises(TelegramDeliveryError, match="lacks post permission"):
        DedicatedTelegramPublisher(
            "same-viva-token", "-100123", opener=denied).verify_destination()


def test_opaque_spot_asset_requires_stable_official_mapping():
    class MappedClient(HyperliquidPublicClient):
        def __init__(self, mapping):
            self.mapping = mapping

        def _spot_maps(self, **_kwargs):
            return self.mapping, {}

    payload = {"coin": "@107", "time": 1, "tid": 2}
    normalized, market = MappedClient({"@107": "PURR/USDC"}).normalize_fill_payload(
        payload)
    assert market == "SPOT"
    assert normalized["coin"] == "PURR/USDC"
    with pytest.raises(HyperliquidError, match="omitted mapping"):
        MappedClient({}).normalize_fill_payload(payload)
    positions = MappedClient({"@107": "PURR/USDC"})
    positions._spot_maps = lambda: ({"@107": "PURR/USDC"},
                                    {"PURR": "PURR/USDC"})
    assert positions.positions_from_spot_state(
        WALLET_C, {"balances": [{"coin": "PURR", "total": "2"}]},
        observed_at_ms=10)[0].asset == "PURR/USDC"
    with pytest.raises(HyperliquidError, match="pair mapping"):
        MappedClient({}).positions_from_spot_state(
            WALLET_C, {"balances": [{"coin": "PURR", "total": "2"}]},
            observed_at_ms=10)


def test_hyperliquid_429_retry_is_bounded_and_respects_background_reserve(
        monkeypatch):
    attempts = []
    sleeps = []

    class Limiter:
        def acquire(self, weight, *, reserve=0):
            attempts.append((weight, reserve))

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"ok":true}'

    def opener(request, timeout):
        if len(attempts) == 1:
            raise urllib.error.HTTPError(
                request.full_url, 429, "rate", {}, None)
        return Response()

    monkeypatch.setattr("smart_money.hyperliquid.time.sleep", sleeps.append)
    monkeypatch.setattr("smart_money.hyperliquid.random.uniform", lambda a, b: 0.0)
    client = HyperliquidPublicClient(
        opener=opener, limiter=Limiter(), background_reserve=120,
        max_retries=1)
    assert client.info({"type": "test"}, weight=20) == {"ok": True}
    assert attempts == [(20, 120), (20, 120)]
    assert sleeps == [10.0]


def test_same_millisecond_fill_order_uses_position_chain_not_numeric_tid():
    rows = [
        {"time": 1000, "coin": "ALT", "side": "B", "sz": "1.01",
         "startPosition": "-9.27", "tid": 10},
        {"time": 1000, "coin": "ALT", "side": "B", "sz": "0.73",
         "startPosition": "-10", "tid": 999},
        {"time": 1001, "coin": "ALT", "side": "B", "sz": "2",
         "startPosition": "-8.26", "tid": 1},
    ]
    ordered = order_fill_rows(rows)
    assert [row["startPosition"] for row in ordered] == [
        "-10", "-9.27", "-8.26"]


def test_fill_pagination_keeps_capped_boundary_timestamp_inclusive():
    class PagingClient(HyperliquidPublicClient):
        def __init__(self):
            pass

        def user_fills_by_time(self, wallet, *, start_time_ms,
                               end_time_ms=None, aggregate_by_time=True):
            assert aggregate_by_time is True
            base = {
                "coin": "SOL", "side": "A", "px": "1", "sz": "1",
                "startPosition": "1", "closedPnl": "1", "fee": "0",
            }
            if start_time_ms == 0:
                return [{**base, "time": 1_000, "tid": index}
                        for index in range(1, 2_000)] + [
                            {**base, "time": 2_000, "tid": 2_000}]
            if start_time_ms == 2_000:
                return [
                    {**base, "time": 2_000, "tid": 2_000},
                    {**base, "time": 2_000, "tid": 2_001},
                ]
            return []

    rows, complete = PagingClient().historical_fills(
        WALLET_C, start_time_ms=0, end_time_ms=3_000, max_pages=2)
    assert complete is True
    assert len(rows) == 2_001
    assert {int(row["tid"]) for row in rows[-2:]} == {2_000, 2_001}


def test_funding_pagination_keeps_capped_boundary_timestamp_inclusive():
    class PagingClient(HyperliquidPublicClient):
        def __init__(self):
            pass

        def user_funding(self, wallet, *, start_time_ms, end_time_ms=None):
            def row(stamp, coin):
                return {"time": stamp, "delta": {"coin": coin, "usdc": "1"}}
            if start_time_ms == 0:
                return [row(1_000, f"A{index:03d}") for index in range(499)] + [
                    row(2_000, "BOUNDARY-A")]
            if start_time_ms == 2_000:
                return [row(2_000, "BOUNDARY-A"), row(2_000, "BOUNDARY-B")]
            return []

    rows, complete = PagingClient().historical_funding(
        WALLET_C, start_time_ms=0, end_time_ms=3_000, max_pages=2)
    assert complete is True
    assert len(rows) == 501
    assert {row["delta"]["coin"] for row in rows[-2:]} == {
        "BOUNDARY-A", "BOUNDARY-B"}


def test_hyperliquid_client_counts_rest_bytes_and_retries(monkeypatch):
    attempts = []

    class Limiter:
        def acquire(self, weight, *, reserve=0):
            attempts.append((weight, reserve))

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"ok":true}'

    def opener(request, timeout):
        if len(attempts) == 1:
            raise urllib.error.HTTPError(
                request.full_url, 429, "rate", {}, None)
        return Response()

    monkeypatch.setattr("smart_money.hyperliquid.time.sleep", lambda _s: None)
    monkeypatch.setattr("smart_money.hyperliquid.random.uniform", lambda a, b: 0.0)
    client = HyperliquidPublicClient(
        opener=opener, limiter=Limiter(), max_retries=1)
    assert client.info({"type": "test"}, weight=2) == {"ok": True}
    totals = client.resource_snapshot()
    assert totals["rest_attempts"] == 2
    assert totals["rest_successes"] == 1
    assert totals["rest_retries"] == 1
    assert totals["rest_response_bytes"] == len(b'{"ok":true}')
    assert totals["rest_request_bytes"] > 0
