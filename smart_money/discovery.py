"""Bounded daily candidate discovery and official-API wallet verification.

The two ``stats-data`` documents are deliberately treated as untrusted candidate
indexes only.  No PnL, ROI, volume, rank, position, or lifecycle fact from those
files is published or stored as a final metric.  Every selected wallet is
recomputed from documented Hyperliquid info endpoints and rejected when the
bounded 95-day history or funding evidence is incomplete.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Iterable, Mapping

from smart_money.analytics import (
    ANALYTICS_STATE_VERSION, altcoin_asset_key, apply_fill_to_analytics,
    known_crypto_asset_key,
    apply_funding_to_analytics, mark_analytics_incomplete, metrics_from_state,
    new_analytics_state, trim_analytics_state,
)
from smart_money.hyperliquid import (
    HyperliquidPublicClient, order_fill_rows, parse_fill,
)
from smart_money.models import PositionState, WalletMetrics, normalize_wallet
from smart_money.selection import (
    TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO, rank_tiered_wallet_metrics,
    selection_eligible, strict_alt_core_eligible,
)


LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
VAULTS_URL = "https://stats-data.hyperliquid.xyz/Mainnet/vaults"
_MAX_SOURCE_BYTES = 64 * 1024 * 1024
_RECENT_FILL_CAP = 2_000
_SCREEN_SCHEMA = 5


@dataclass(frozen=True)
class CandidateHint:
    wallet: str
    source_score: float
    source_fields: Mapping[str, float] = field(default_factory=dict)


@dataclass
class VerifiedWallet:
    wallet: str
    metrics: WalletMetrics
    analytics_state: dict[str, Any]
    evidence: dict[str, Any]
    source_hint: CandidateHint
    selection_tier: str = ""
    selection_reason: str = ""

    @property
    def eligible(self) -> bool:
        return selection_eligible(self.metrics)

    @property
    def strict_eligible(self) -> bool:
        return strict_alt_core_eligible(self.metrics)


@dataclass
class DiscoveryRun:
    run_id: str
    started_at_ms: int
    completed_at_ms: int = 0
    leaderboard_sha256: str = ""
    vaults_sha256: str = ""
    source_candidate_count: int = 0
    cohort_index: int = 0
    screen_pool_count: int = 0
    candidate_count: int = 0
    screened: list[dict[str, Any]] = field(default_factory=list)
    verified: list[VerifiedWallet] = field(default_factory=list)
    selected: list[VerifiedWallet] = field(default_factory=list)
    failures: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at_ms": self.started_at_ms,
            "completed_at_ms": self.completed_at_ms,
            "leaderboard_sha256": self.leaderboard_sha256,
            "vaults_sha256": self.vaults_sha256,
            "source_candidate_count": self.source_candidate_count,
            "cohort_index": self.cohort_index,
            "screen_pool_count": self.screen_pool_count,
            "screen_pass_count": sum(
                bool(item.get("passed")) for item in self.screened),
            "candidate_count": self.candidate_count,
            "verified_count": len(self.verified),
            "complete_count": sum(item.metrics.data_complete for item in self.verified),
            "eligible_count": sum(item.eligible for item in self.verified),
            "strict_eligible_count": sum(item.strict_eligible for item in self.verified),
            "selected_count": len(self.selected),
            "tier_a_selected_count": sum(
                item.selection_tier == TIER_A_ALT_CORE for item in self.selected),
            "tier_b_selected_count": sum(
                item.selection_tier == TIER_B_PROVEN_CRYPTO for item in self.selected),
            "failure_count": len(self.failures),
            "failures": list(self.failures[:20]),
            "errors": list(self.errors[:20]),
        }


class CandidateSourceClient:
    """Read the exact public candidate files with size and URL constraints."""

    def __init__(self, *, timeout_seconds: float = 20.0, opener=None,
                 max_retries: int = 2):
        self.timeout_seconds = float(timeout_seconds)
        self.max_retries = max(0, min(4, int(max_retries)))
        self._opener = opener or urllib.request.urlopen

    def fetch(self, url: str) -> tuple[Any, str]:
        if url not in {LEADERBOARD_URL, VAULTS_URL}:
            raise ValueError("only the fixed Hyperliquid candidate-source URLs are allowed")
        request = urllib.request.Request(
            url, headers={"User-Agent": "VIVA-Smart-Money-Discovery/1"})
        raw = b""
        for attempt in range(self.max_retries + 1):
            try:
                with self._opener(request, timeout=self.timeout_seconds) as response:
                    declared = int(response.headers.get("Content-Length") or 0)
                    if declared > _MAX_SOURCE_BYTES:
                        raise ValueError("candidate source exceeds size limit")
                    raw = response.read(_MAX_SOURCE_BYTES + 1)
                break
            except (urllib.error.URLError, urllib.error.HTTPError,
                    TimeoutError, OSError) as exc:
                if attempt >= self.max_retries:
                    raise RuntimeError(
                        f"candidate source unavailable: {type(exc).__name__}") from exc
                time.sleep(min(10.0, 2.0 ** attempt)
                           + random.uniform(0.0, 0.5))
        if len(raw) > _MAX_SOURCE_BYTES:
            raise ValueError("candidate source exceeds size limit")
        try:
            value = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError("candidate source returned invalid JSON") from exc
        return value, hashlib.sha256(raw).hexdigest()


def _window(row: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    try:
        return dict(dict(row.get("windowPerformances") or []).get(name) or {})
    except Exception:
        return {}


def _number(value: Any) -> float:
    try:
        result = float(value)
        return result if math.isfinite(result) else 0.0
    except (TypeError, ValueError):
        return 0.0


def vault_identity_set(payload: Any) -> set[str]:
    """Exclude vault addresses and their advertised leaders conservatively."""
    output: set[str] = set()
    for item in payload if isinstance(payload, list) else ():
        if not isinstance(item, Mapping):
            continue
        summary = item.get("summary") or {}
        if not isinstance(summary, Mapping):
            continue
        for key in ("vaultAddress", "leader"):
            try:
                output.add(normalize_wallet(str(summary.get(key) or "")))
            except ValueError:
                pass
    return output


def prefilter_candidates(leaderboard: Any, vaults: Any, *, limit: int = 60,
                         cohort_index: int = 0) \
        -> tuple[list[CandidateHint], int]:
    """Deterministic, broad prefilter; source numbers never become final facts."""
    rows = ((leaderboard or {}).get("leaderboardRows")
            if isinstance(leaderboard, Mapping) else None)
    rows = rows if isinstance(rows, list) else []
    blocked = vault_identity_set(vaults)
    candidates: list[CandidateHint] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        try:
            wallet = normalize_wallet(str(row.get("ethAddress") or ""))
        except ValueError:
            continue
        if wallet in blocked:
            continue
        month, week, all_time = (_window(row, name)
                                 for name in ("month", "week", "allTime"))
        account_value = _number(row.get("accountValue"))
        month_pnl = _number(month.get("pnl"))
        month_roi = _number(month.get("roi"))
        month_volume = _number(month.get("vlm"))
        week_pnl = _number(week.get("pnl"))
        all_pnl = _number(all_time.get("pnl"))
        all_roi = _number(all_time.get("roi"))
        # Candidate-only hygiene: positive medium-term evidence, non-dust account,
        # and bounded activity.  Official fills decide every final threshold.
        if not (
            account_value >= 5_000
            and month_pnl > 0 and month_roi > 0 and month_volume > 0
            and all_pnl > 0 and all_roi > 0
            and week_pnl > -max(25_000.0, abs(month_pnl) * 0.50)
        ):
            continue
        efficiency = month_pnl / max(month_volume, 1.0)
        volume_penalty = max(0.0, math.log10(max(month_volume, 1.0)) - 8.0)
        score = (
            2.0 * math.log10(max(month_pnl, 1.0))
            + math.log10(max(all_pnl, 1.0))
            + 0.35 * math.log10(max(account_value, 1.0))
            + 1.5 * min(month_roi, 1.5)
            + min(1.5, efficiency * 1_000.0)
            - 1.25 * volume_penalty
        )
        candidates.append(CandidateHint(
            wallet=wallet, source_score=round(score, 8),
            source_fields={
                "account_value": account_value,
                "month_pnl": month_pnl,
                "month_roi": month_roi,
                "month_volume": month_volume,
                "all_time_pnl": all_pnl,
                "all_time_roi": all_roi,
            }))
    candidates.sort(key=lambda item: (-item.source_score, item.wallet))
    bounded_limit = max(1, min(int(limit), 120))
    # A fixed global-PnL head repeatedly inspects the same high-turnover users.
    # Retain a small elite anchor, then walk a deterministic circular cohort
    # through the complete source-only candidate list. Source numbers remain
    # hints: every selected wallet is still rebuilt from official endpoints.
    elite_count = min(len(candidates), max(1, bounded_limit // 8))
    anchors = candidates[:elite_count]
    focused = [item for item in candidates if (
        50_000.0 <= item.source_fields.get("month_volume", 0.0) <= 30_000_000.0
        and 50_000.0 <= item.source_fields.get("month_pnl", 0.0) <= 5_000_000.0
        and 0.0 < item.source_fields.get("month_roi", 0.0) <= 5.0)]
    anchor_wallets = {item.wallet for item in anchors}
    exploration: list[CandidateHint] = []
    seen = set(anchor_wallets)
    for pool in (focused, candidates):
        for item in pool:
            if item.wallet in seen:
                continue
            exploration.append(item)
            seen.add(item.wallet)
    slots = max(0, bounded_limit - len(anchors))
    if not exploration or slots <= 0:
        return anchors[:bounded_limit], len(candidates)
    offset = (max(0, int(cohort_index)) * slots) % len(exploration)
    rotated = exploration[offset:] + exploration[:offset]
    return (anchors + rotated[:slots])[:bounded_limit], len(candidates)


def _funding_identity(row: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        dict(row), sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _screen_candidate(hint: CandidateHint, client: HyperliquidPublicClient, *,
                      now_ms: int, minimum_closed_trades: int,
                      minimum_altcoin_ratio: float,
                      minimum_unique_altcoins: int) -> dict[str, Any]:
    """One documented recent-fill call before expensive 95-day verification."""
    rows = client.user_fills(hint.wallet, aggregate_by_time=True)
    cutoff = int(now_ms) - 95 * 86_400_000
    fills = [row for row in rows if int(row.get("time") or 0) >= cutoff]
    alt_fills = 0
    known_crypto_fills = 0
    unsafe_exposure_fills = 0
    exit_samples = 0
    parse_errors = 0
    chain_mismatches = 0
    alt_assets: set[str] = set()
    newest = 0
    vol30_usd = 0.0
    vol30_first_ms = 0
    vol30_last_ms = 0
    expected_by_asset: dict[str, Decimal] = {}
    for row in order_fill_rows(fills):
        try:
            asset = str(row.get("coin") or "").upper()
            crypto_key = known_crypto_asset_key(asset)
            altcoin_key = altcoin_asset_key(asset)
            if crypto_key:
                known_crypto_fills += 1
            else:
                unsafe_exposure_fills += 1
            if altcoin_key:
                alt_fills += 1
                alt_assets.add(altcoin_key)
            start = Decimal(str(row.get("startPosition")))
            size = abs(Decimal(str(row.get("sz"))))
            side = str(row.get("side") or "").upper()
            if not asset or not start.is_finite() or not size.is_finite() \
                    or size <= 0 or side not in {"A", "B"}:
                raise ValueError("invalid fill transition")
            end = start + (size if side == "B" else -size)
            expected = expected_by_asset.get(asset)
            # The first retained fill per asset may begin inside a position
            # because userFills is bounded. Every later transition must chain.
            if expected is not None and start != expected:
                chain_mismatches += 1
            expected_by_asset[asset] = end
            old_sign = 1 if start > 0 else -1 if start < 0 else 0
            new_sign = 1 if end > 0 else -1 if end < 0 else 0
            if old_sign and (not new_sign or old_sign != new_sign
                             or abs(end) < abs(start)):
                exit_samples += 1
            newest = max(newest, int(row.get("time") or 0))
            # Owner rule (2026-12-24): trailing-30d traded notional — the
            # $100k/day wallet floor is computed from these same official
            # fills (px × sz), never from leaderboard hints.
            px = Decimal(str(row.get("px") or 0))
            fill_ms = int(row.get("time") or 0)
            if (fill_ms >= int(now_ms) - 30 * 86_400_000
                    and px.is_finite() and px > 0):
                vol30_usd += float(px * size)
                if not vol30_first_ms or fill_ms < vol30_first_ms:
                    vol30_first_ms = fill_ms
                if fill_ms > vol30_last_ms:
                    vol30_last_ms = fill_ms
        except Exception:
            parse_errors += 1
    alt_ratio = alt_fills / len(fills) if fills else 0.0
    freshness_days = ((int(now_ms) - newest) / 86_400_000.0
                      if newest else float("inf"))
    loose_alt_floor = max(0.25, float(minimum_altcoin_ratio) * 0.75)
    capped = len(rows) >= _RECENT_FILL_CAP
    sample_reasons = []
    if exit_samples < minimum_closed_trades:
        sample_reasons.append("SCREEN_INSUFFICIENT_EXIT_SAMPLES")
    alt_identity_reasons = []
    if alt_ratio < loose_alt_floor:
        alt_identity_reasons.append("SCREEN_LOW_ALTCOIN_ACTIVITY")
    if len(alt_assets) < minimum_unique_altcoins:
        alt_identity_reasons.append("SCREEN_LOW_ALTCOIN_DIVERSITY")
    # Alt focus chooses the Tier-A discovery lane; it is never a hard gate for
    # Tier B. Sample/freshness/integrity and provable crypto exposure remain
    # hard for both tiers.
    advisory_reasons = list(alt_identity_reasons)
    capped_uncertainty_reasons = []
    reasons = []
    if capped:
        advisory_reasons.extend(sample_reasons)
        capped_uncertainty_reasons.extend(sample_reasons)
    else:
        reasons.extend(sample_reasons)
    if unsafe_exposure_fills:
        reasons.append("SCREEN_UNSAFE_OR_OPAQUE_EXPOSURE")
    if freshness_days > 21.0:
        reasons.append("SCREEN_STALE_ACTIVITY")
    # Owner rule (2026-12-24): a tracked wallet must trade ≥ $100k per day
    # on average (trailing-30d official-fill notional ÷ days actually covered)
    # — screens out high-win-rate but tiny accounts before 95-day
    # verification.  The rate uses the SPAN the fills cover: a capped
    # 2,000-row sample may span far less than 30 days, and dividing by a
    # fixed 30 would undercount an active wallet's real daily rate.
    span_days = 30.0
    if vol30_usd > 0 and vol30_last_ms > vol30_first_ms:
        span_days = (vol30_last_ms - vol30_first_ms) / 86_400_000.0
    avg_daily_vol_usd = vol30_usd / min(max(span_days, 1.0), 30.0)
    if avg_daily_vol_usd < 100_000.0:
        reasons.append(
            f"SCREEN_LOW_DAILY_VOLUME (${avg_daily_vol_usd:,.0f}/day)")
    if chain_mismatches:
        if capped:
            # Ordering inside the right-censored 2,000-row aggregate can be
            # ambiguous. Full ordered history remains the hard authority.
            advisory_reasons.append("SCREEN_POSITION_CHAIN_MISMATCH")
            capped_uncertainty_reasons.append(
                "SCREEN_POSITION_CHAIN_MISMATCH")
        else:
            reasons.append("SCREEN_POSITION_CHAIN_MISMATCH")
    if parse_errors > max(2, len(fills) // 20):
        reasons.append("SCREEN_PARSE_ERRORS")
    alt_focus_hint = bool(not alt_identity_reasons
                          and unsafe_exposure_fills == 0)
    evidence = {
        "screen_schema": _SCREEN_SCHEMA,
        "metrics_source": "DOCUMENTED_HYPERLIQUID_INFO_API",
        "operation": "userFills",
        "aggregate_by_time": True,
        "recent_fill_cap_reached": capped,
        "capped_uncertain": bool(capped_uncertainty_reasons),
        "advisory_reasons": advisory_reasons,
        "screened_at_ms": int(now_ms),
        "fill_count": len(fills),
        "known_crypto_fill_count": known_crypto_fills,
        "unsafe_exposure_fill_count": unsafe_exposure_fills,
        "exit_samples": exit_samples,
        "altcoin_fill_ratio": alt_ratio,
        "unique_altcoins": len(alt_assets),
        "alt_focus_hint": alt_focus_hint,
        "discovery_lane_hint": (
            TIER_A_ALT_CORE if alt_focus_hint else TIER_B_PROVEN_CRYPTO),
        "newest_fill_ms": newest,
        "avg_daily_volume_30d_usd": round(avg_daily_vol_usd, 2),
        "position_chain_mismatches": chain_mismatches,
        "parse_errors": parse_errors,
        "passed": not reasons,
        "reasons": reasons,
    }
    return {
        "wallet": hint.wallet,
        "source_score": str(hint.source_score),
        "passed": not reasons,
        "evidence": evidence,
    }


def verify_candidate(hint: CandidateHint, client: HyperliquidPublicClient, *,
                     now_ms: int, max_pages: int,
                     minimum_closed_trades: int,
                     minimum_altcoin_ratio: float,
                     minimum_unique_altcoins: int,
                     prior_state: Mapping[str, Any] | None = None) -> VerifiedWallet:
    """Verify from official endpoints, incrementally after a complete prior run."""
    start_ms = int(now_ms) - 95 * 86_400_000
    prior_compatible = bool(
        prior_state and int(prior_state.get("version") or 0)
        == ANALYTICS_STATE_VERSION)
    state = dict(prior_state) if prior_compatible else new_analytics_state()
    prior_fill_through = int(state.get("fills_verified_through_ms") or 0)
    incremental = bool(
        prior_compatible and start_ms <= prior_fill_through <= int(now_ms)
        and bool(state.get("data_complete", True))
        and not bool(state.get("permanent_incomplete", False)))
    fill_start_ms = max(start_ms, prior_fill_through) if incremental else start_ms
    rows, fills_complete = client.historical_fills(
        hint.wallet, start_time_ms=fill_start_ms, end_time_ms=now_ms,
        max_pages=max_pages)
    parse_errors = 0
    asset_counts: dict[str, int] = {}
    latest_fill_ms = int(state.get("last_fill_time_ms") or 0)
    fill_tail_ids = set(str(item) for item in
                        (state.get("fill_tail_ids") or []))
    for payload in order_fill_rows(rows):
        try:
            normalized, market = client.normalize_fill_payload(payload)
            fill = parse_fill(hint.wallet, normalized, market=market)
            if (fill.time_ms < latest_fill_ms
                    or (fill.time_ms == latest_fill_ms
                        and fill.fill_id in fill_tail_ids)):
                continue
            if fill.time_ms > latest_fill_ms:
                latest_fill_ms = fill.time_ms
                fill_tail_ids = set()
            state = apply_fill_to_analytics(state, fill)
            fill_tail_ids.add(fill.fill_id)
            if market == "SPOT":
                state["observed_spot_fill"] = True
            asset_counts[fill.asset] = asset_counts.get(fill.asset, 0) + 1
        except Exception:
            parse_errors += 1
            state = mark_analytics_incomplete(state, "INVALID_HISTORICAL_FILL")
    fill_tail_overflow = len(fill_tail_ids) > 256
    state["fill_tail_ids"] = sorted(fill_tail_ids)[:256]
    if fills_complete and parse_errors == 0 and not fill_tail_overflow:
        state["fills_verified_through_ms"] = int(now_ms)
    else:
        reason = ("REST_HISTORY_PAGE_CAP_REACHED" if not fills_complete
                  else "INVALID_HISTORICAL_FILL" if parse_errors
                  else "FILL_TAIL_ID_CAP_REACHED")
        state = mark_analytics_incomplete(state, reason)

    prior_funding_through = int(
        state.get("funding_verified_through_ms") or 0)
    funding_incremental = bool(
        incremental and start_ms <= prior_funding_through <= int(now_ms))
    funding_start_ms = (
        max(start_ms, prior_funding_through)
        if funding_incremental else start_ms)
    funding_rows, funding_complete = client.historical_funding(
        hint.wallet, start_time_ms=funding_start_ms, end_time_ms=now_ms,
        max_pages=max_pages)
    seen_funding: set[str] = set()
    latest_funding_ms = int(state.get("funding_last_time_ms") or 0)
    funding_tail_ids = set(str(item) for item in
                           (state.get("funding_tail_ids") or []))
    for row in sorted(funding_rows, key=lambda item: (
            int(item.get("time") or 0), _funding_identity(item))):
        identity = _funding_identity(row)
        short_identity = identity[:24]
        if identity in seen_funding:
            continue
        seen_funding.add(identity)
        delta = row.get("delta") or {}
        amount = (delta.get("usdc") if isinstance(delta, Mapping)
                  else row.get("usdc"))
        stamp = int(row.get("time") or 0)
        if (stamp < latest_funding_ms
                or (stamp == latest_funding_ms
                    and short_identity in funding_tail_ids)):
            continue
        if stamp > 0 and amount not in (None, ""):
            state = apply_funding_to_analytics(
                state, time_ms=stamp, amount=amount)
            if stamp > latest_funding_ms:
                latest_funding_ms = stamp
                funding_tail_ids = set()
            if stamp == latest_funding_ms:
                funding_tail_ids.add(short_identity)
    funding_tail_overflow = len(funding_tail_ids) > 256
    state["funding_last_time_ms"] = latest_funding_ms
    state["funding_tail_ids"] = sorted(funding_tail_ids)[:256]
    if funding_complete and not funding_tail_overflow:
        state["funding_verified_through_ms"] = int(now_ms)
    else:
        state = mark_analytics_incomplete(
            state, ("FUNDING_HISTORY_PAGE_CAP_REACHED"
                    if not funding_complete else "FUNDING_TAIL_ID_CAP_REACHED"))

    positions: list[PositionState] = []
    # Snapshot calls affect unrealized/risk only and can never create an event.
    try:
        positions.extend(client.positions_from_state(
            hint.wallet, client.clearinghouse_state(hint.wallet),
            observed_at_ms=now_ms))
    except Exception:
        state = mark_analytics_incomplete(
            state, "PERP_SNAPSHOT_UNAVAILABLE", permanent=False)
    try:
        positions.extend(client.positions_from_spot_state(
            hint.wallet, client.spot_clearinghouse_state(hint.wallet),
            observed_at_ms=now_ms))
    except Exception:
        # Spot snapshot is strictly advisory; Futures (PERP) wallet ranking is
        # never rejected on a spot clearinghouse fetch hiccup (Spot/Rent Wallets
        # are tracked separately).
        pass

    state = trim_analytics_state(state, now_ms=now_ms)
    metrics = metrics_from_state(
        hint.wallet, state, now_ms=now_ms, positions=positions,
        minimum_closed_trades=minimum_closed_trades,
        minimum_altcoin_ratio=minimum_altcoin_ratio,
        minimum_unique_altcoins=minimum_unique_altcoins)
    evidence = {
        "metrics_source": "DOCUMENTED_HYPERLIQUID_INFO_API",
        "candidate_source_only": True,
        "vault_filtered": True,
        "window_start_ms": start_ms,
        "window_end_ms": int(now_ms),
        "verification_mode": "INCREMENTAL" if incremental else "FULL",
        "fills_request_start_ms": fill_start_ms,
        "funding_request_start_ms": funding_start_ms,
        "fills_complete": bool(fills_complete),
        "funding_complete": bool(funding_complete),
        "fill_count": len(rows),
        "funding_count": len(funding_rows),
        "parse_errors": parse_errors,
        "oldest_fill_ms": min(
            (int(row.get("time") or 0) for row in rows), default=0),
        "newest_fill_ms": max(
            (int(row.get("time") or 0) for row in rows), default=0),
        "asset_count": len(asset_counts),
        "top_assets": dict(sorted(
            asset_counts.items(), key=lambda item: (-item[1], item[0]))[:20]),
    }
    return VerifiedWallet(
        wallet=hint.wallet, metrics=metrics, analytics_state=state,
        evidence=evidence, source_hint=hint)


def select_verified(rows: Iterable[VerifiedWallet], *, limit: int = 100,
                    core_limit: int = 30) -> list[VerifiedWallet]:
    by_wallet = {row.wallet: row for row in rows}
    for row in by_wallet.values():
        row.selection_tier = ""
        row.selection_reason = ""
    decisions = rank_tiered_wallet_metrics(
        (row.metrics for row in by_wallet.values()),
        registry_limit=limit, core_limit=core_limit)
    output = []
    for decision in decisions:
        row = by_wallet[decision.metrics.wallet]
        row.metrics = decision.metrics
        row.selection_tier = decision.tier
        row.selection_reason = decision.reason
        output.append(row)
    return output


def _screen_shortlist(pool_hints: Iterable[CandidateHint],
                      screens: Mapping[str, Mapping[str, Any]], *,
                      limit: int) -> list[CandidateHint]:
    """Reserve bounded Tier-A, Tier-B and right-censored verification lanes."""
    ordered = [hint for hint in pool_hints
               if bool((screens.get(hint.wallet) or {}).get("passed"))]

    def evidence(hint):
        return ((screens.get(hint.wallet) or {}).get("evidence") or {})

    uncertain = [hint for hint in ordered
                 if bool(evidence(hint).get("capped_uncertain"))]
    confident = [hint for hint in ordered
                 if not bool(evidence(hint).get("capped_uncertain"))]
    # Old/mocked evidence defaults to the core lane. Schema-v5 production
    # screens always provide the explicit hint.
    alt_focused = [hint for hint in confident
                   if bool(evidence(hint).get("alt_focus_hint", True))]
    proven_crypto = [hint for hint in confident
                     if not bool(evidence(hint).get("alt_focus_hint", True))]
    cap = max(1, min(int(limit), 120))
    uncertain_quota = min(
        len(uncertain), max(1, cap // 4),
        max(0, cap - 1) if confident else cap)
    room = cap - uncertain_quota
    crypto_quota = min(
        len(proven_crypto), max(1, cap // 4),
        max(0, room - 1) if alt_focused else room)
    alt_quota = min(len(alt_focused), room - crypto_quota)
    chosen = (alt_focused[:alt_quota]
              + proven_crypto[:crypto_quota]
              + uncertain[:uncertain_quota])
    chosen_wallets = {hint.wallet for hint in chosen}
    # Empty lanes donate unused seats in deterministic source order.
    for hint in ordered:
        if len(chosen_wallets) >= cap:
            break
        if hint.wallet not in chosen_wallets:
            chosen_wallets.add(hint.wallet)
    # Verification follows source order so runs remain resumable/auditable.
    return [hint for hint in ordered if hint.wallet in chosen_wallets][:cap]


def run_discovery(*, client: HyperliquidPublicClient,
                  source_client: CandidateSourceClient | None = None,
                  now_ms: int | None = None, candidate_limit: int = 60,
                  registry_limit: int = 100, core_limit: int = 30,
                  max_pages: int = 10,
                  minimum_closed_trades: int = 20,
                  minimum_altcoin_ratio: float = 0.55,
                  minimum_unique_altcoins: int = 3,
                  cohort_index: int = 0,
                  prefer_unverified: bool = False,
                  prior_records: Mapping[str, Mapping[str, Any]] | None = None,
                  prior_loader: Callable[[Iterable[str]],
                                         Mapping[str, Mapping[str, Any]]] | None = None,
                  incomplete_retry_days: int = 30) -> DiscoveryRun:
    """Run one bounded discovery pass; callers persist before changing registry."""
    now = int(now_ms or int(time.time() * 1000))
    run = DiscoveryRun(
        run_id=f"SMDR-{now}-{hashlib.sha256(str(now).encode()).hexdigest()[:8]}",
        started_at_ms=now, cohort_index=max(0, int(cohort_index)))
    source = source_client or CandidateSourceClient()
    leaderboard, run.leaderboard_sha256 = source.fetch(LEADERBOARD_URL)
    vaults, run.vaults_sha256 = source.fetch(VAULTS_URL)
    pool_limit = min(120, max(int(candidate_limit), int(candidate_limit) * 2))
    pool_hints, run.source_candidate_count = prefilter_candidates(
        leaderboard, vaults, limit=pool_limit,
        cohort_index=run.cohort_index)
    run.screen_pool_count = len(pool_hints)
    loaded_priors = (prior_loader([hint.wallet for hint in pool_hints])
                     if prior_loader is not None else {})
    merged_priors = dict(loaded_priors or {})
    merged_priors.update(dict(prior_records or {}))
    priors = {str(key).lower(): dict(value) for key, value in
              merged_priors.items()}

    # One cheap documented recent-fill call screens the full broad source pool
    # before any 95-day/funding work. Screen evidence is cached for seven days;
    # final eligibility never uses these approximate/right-censored counts.
    screen_cache_ms = 7 * 86_400_000
    screens: dict[str, dict[str, Any]] = {}
    loose_alt_floor = max(0.25, float(minimum_altcoin_ratio) * 0.75)
    for hint in pool_hints:
        prior = priors.get(hint.wallet) or {}
        prior_metrics = (WalletMetrics.from_dict(prior.get("metrics") or {})
                         if prior.get("metrics") else None)
        prior_evidence = dict(prior.get("evidence") or {})
        cached_screen = dict(prior_evidence.get("candidate_screen") or {})
        screened_at = int(cached_screen.get("screened_at_ms") or 0)
        if (cached_screen
                and int(cached_screen.get("screen_schema") or 0) == _SCREEN_SCHEMA
                and 0 <= now - screened_at < screen_cache_ms):
            screen = {
                "wallet": hint.wallet,
                "source_score": str(hint.source_score),
                "passed": bool(cached_screen.get("passed")),
                "evidence": {**cached_screen, "cache_reused_at_ms": now},
            }
        elif prior_metrics is not None:
            freshness_days = ((now - prior_metrics.data_freshness_ms)
                              / 86_400_000.0
                              if prior_metrics.data_freshness_ms else float("inf"))
            reasons = []
            if prior_metrics.valid_closed_trades_90d < minimum_closed_trades:
                reasons.append("SCREEN_INSUFFICIENT_EXIT_SAMPLES")
            if prior_metrics.unsafe_exposure_fill_count_90d > 0:
                reasons.append("SCREEN_UNSAFE_OR_OPAQUE_EXPOSURE")
            if freshness_days > 21.0:
                reasons.append("SCREEN_STALE_ACTIVITY")
            alt_reasons = []
            if prior_metrics.altcoin_trade_ratio < loose_alt_floor:
                alt_reasons.append("SCREEN_LOW_ALTCOIN_ACTIVITY")
            if prior_metrics.unique_altcoins_90d < minimum_unique_altcoins:
                alt_reasons.append("SCREEN_LOW_ALTCOIN_DIVERSITY")
            alt_focus_hint = not alt_reasons
            screen = {
                "wallet": hint.wallet,
                "source_score": str(hint.source_score),
                "passed": not reasons,
                "evidence": {
                    "screen_schema": _SCREEN_SCHEMA,
                    "metrics_source": "DOCUMENTED_HYPERLIQUID_INFO_API",
                    "operation": "PERSISTED_FULL_VERIFICATION",
                    "recent_fill_cap_reached": False,
                    "capped_uncertain": False,
                    "advisory_reasons": alt_reasons,
                    "alt_focus_hint": alt_focus_hint,
                    "discovery_lane_hint": (
                        TIER_A_ALT_CORE if alt_focus_hint
                        else TIER_B_PROVEN_CRYPTO),
                    "screened_at_ms": now,
                    "passed": not reasons,
                    "reasons": reasons,
                },
            }
        else:
            try:
                screen = _screen_candidate(
                    hint, client, now_ms=now,
                    minimum_closed_trades=minimum_closed_trades,
                    minimum_altcoin_ratio=minimum_altcoin_ratio,
                    minimum_unique_altcoins=minimum_unique_altcoins)
            except Exception as exc:
                failure = {
                    "wallet": hint.wallet,
                    "status": "SCREEN_API_ERROR",
                    "source_score": str(hint.source_score),
                    "error": f"{type(exc).__name__}:{str(exc)[:240]}",
                }
                run.failures.append(failure)
                run.errors.append(f"{hint.wallet}:{failure['error']}")
                continue
        run.screened.append(screen)
        screens[hint.wallet] = screen

    shortlist_pool = list(pool_hints)
    if prefer_unverified:
        original_order = {hint.wallet: index
                          for index, hint in enumerate(shortlist_pool)}
        shortlist_pool.sort(key=lambda hint: (
            hint.wallet in priors, original_order[hint.wallet]))
    hints = _screen_shortlist(
        shortlist_pool, screens, limit=candidate_limit)
    run.candidate_count = len(hints)
    retry_ms = max(1, int(incomplete_retry_days)) * 86_400_000
    for hint in hints:
        try:
            prior = priors.get(hint.wallet) or {}
            prior_metrics = (WalletMetrics.from_dict(prior.get("metrics") or {})
                             if prior.get("metrics") else None)
            prior_state = dict(prior.get("analytics_state") or {})
            verified_at = int(prior.get("verified_at_ms") or 0)
            reusable_incomplete = bool(
                prior_metrics is not None
                and not prior_metrics.data_complete
                and int(prior_state.get("version") or 0)
                    == ANALYTICS_STATE_VERSION
                and verified_at > 0
                and 0 <= now - verified_at < retry_ms)
            if reusable_incomplete:
                evidence = dict(prior.get("evidence") or {})
                evidence.update({
                    "candidate_screen": screens[hint.wallet]["evidence"],
                    "verification_mode": "CACHED_INCOMPLETE_COOLDOWN",
                    "reused_at_ms": now,
                    "next_full_retry_after_ms": verified_at + retry_ms,
                })
                run.verified.append(VerifiedWallet(
                    wallet=hint.wallet, metrics=prior_metrics,
                    analytics_state=prior_state, evidence=evidence,
                    source_hint=hint))
                continue
            can_increment = bool(
                prior_metrics is not None and prior_metrics.data_complete
                and int(prior_state.get("version") or 0)
                    == ANALYTICS_STATE_VERSION
                and prior_state.get("fills_verified_through_ms"))
            verified = verify_candidate(
                hint, client, now_ms=now, max_pages=max_pages,
                minimum_closed_trades=minimum_closed_trades,
                minimum_altcoin_ratio=minimum_altcoin_ratio,
                minimum_unique_altcoins=minimum_unique_altcoins,
                prior_state=(prior_state if can_increment else None))
            verified.evidence["candidate_screen"] = \
                screens[hint.wallet]["evidence"]
            run.verified.append(verified)
        except Exception as exc:
            failure = {
                "wallet": hint.wallet,
                "status": "API_ERROR",
                "source_score": str(hint.source_score),
                "error": f"{type(exc).__name__}:{str(exc)[:240]}",
            }
            run.failures.append(failure)
            run.errors.append(
                f"{hint.wallet}:{failure['error']}")
    run.selected = select_verified(
        run.verified, limit=registry_limit, core_limit=core_limit)
    run.completed_at_ms = int(time.time() * 1000)
    return run
