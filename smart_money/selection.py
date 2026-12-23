"""Fail-closed tiered wallet selection for the Smart Money registry.

Tier A is the altcoin-focused core. Tier B may relax only the two identity
criteria (altcoin share/diversity); it never relaxes data completeness, sample,
freshness, performance, or the synthetic/opaque-exposure exclusion.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

from smart_money.models import WalletMetrics


TIER_A_ALT_CORE = "A_ALT_CORE"
TIER_B_PROVEN_CRYPTO = "B_PROVEN_CRYPTO"
ALT_IDENTITY_REASONS = frozenset({
    "LOW_ALTCOIN_ACTIVITY",
    "LOW_ALTCOIN_DIVERSITY",
})


@dataclass(frozen=True)
class SelectionDecision:
    metrics: WalletMetrics
    tier: str
    reason: str


def confidence_reasons(metrics: WalletMetrics) -> frozenset[str]:
    return frozenset(
        item.strip() for item in str(metrics.low_confidence_reason or "").split(",")
        if item.strip())


def _performance_eligible(metrics: WalletMetrics) -> bool:
    return bool(
        metrics.data_complete
        and metrics.valid_closed_trades_90d > 0
        and metrics.realized_net_30d > 0
        and metrics.realized_net_90d > 0
        and metrics.profit_factor_90d >= 1.0
        and metrics.unsafe_exposure_fill_count_90d == 0
    )


def strict_alt_core_eligible(metrics: WalletMetrics) -> bool:
    return bool(_performance_eligible(metrics) and not confidence_reasons(metrics))


def proven_crypto_eligible(metrics: WalletMetrics) -> bool:
    reasons = confidence_reasons(metrics)
    return bool(
        _performance_eligible(metrics)
        and reasons
        and reasons.issubset(ALT_IDENTITY_REASONS)
    )


def selection_eligible(metrics: WalletMetrics) -> bool:
    return strict_alt_core_eligible(metrics) or proven_crypto_eligible(metrics)


def _sort_key(metrics: WalletMetrics) -> tuple[int, float, float, object, int, str]:
    from smart_money.tiers import DIAMOND, GOLD, SILVER, wallet_tier
    score = float(metrics.score)
    # metrics_from_state deliberately applies a 0.55 confidence penalty when
    # any qualification reason exists. Tier B is allowed only when every reason
    # is alt-identity-only, so remove that presentation penalty for ordering
    # inside Tier B without changing the persisted/auditable score itself.
    if proven_crypto_eligible(metrics):
        score = min(100.0, score / 0.55)
    # Prefer wallets that hold a publishable signal tier (DIAMOND > GOLD > SILVER)
    # so the top-100 weekly registry is not crowded out by <55% win-rate wallets.
    tier_rank = {DIAMOND: 3, GOLD: 2, SILVER: 1}.get(wallet_tier(metrics) or "", 0)
    return (
        tier_rank,
        score,
        float(metrics.consistency_score),
        metrics.realized_net_90d,
        int(metrics.valid_closed_trades_90d),
        metrics.wallet,
    )


def rank_tiered_wallet_metrics(
        metrics: Iterable[WalletMetrics], *, registry_limit: int = 100,
        core_limit: int = 30) -> list[SelectionDecision]:
    """Rank a <=30 strict core and a clearly labelled expansion up to <=50."""
    cap = max(0, min(100, int(registry_limit)))
    core_cap = max(0, min(cap, int(core_limit)))
    if cap <= 0:
        return []
    by_wallet = {item.wallet: item for item in metrics}
    strict = sorted(
        (item for item in by_wallet.values() if strict_alt_core_eligible(item)),
        key=_sort_key, reverse=True)
    expansion = sorted(
        (item for item in by_wallet.values() if proven_crypto_eligible(item)),
        key=_sort_key, reverse=True)

    decisions: list[tuple[WalletMetrics, str, str]] = []
    for item in strict[:core_cap]:
        decisions.append((item, TIER_A_ALT_CORE, "STRICT_ALTCOIN_CORE"))

    # Strict wallets beyond the 30-seat core outrank relaxed Tier-B candidates,
    # but remain visibly outside the core instead of silently enlarging Tier A.
    for item in strict[core_cap:]:
        if len(decisions) >= cap:
            break
        decisions.append((item, TIER_B_PROVEN_CRYPTO, "STRICT_ALTCOIN_RESERVE"))
    for item in expansion:
        if len(decisions) >= cap:
            break
        decisions.append((item, TIER_B_PROVEN_CRYPTO, "COMPLETE_CRYPTO_PERFORMER"))

    return [SelectionDecision(
        metrics=replace(item, rank=index + 1), tier=tier, reason=reason)
        for index, (item, tier, reason) in enumerate(decisions)]
