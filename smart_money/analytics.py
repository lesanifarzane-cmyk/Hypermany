"""Bounded realized-performance accounting and multi-factor wallet ranking."""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Iterable, Mapping

from smart_money.models import FillRecord, PositionState, WalletMetrics, ZERO, decimal_value


MAJOR_ASSETS = frozenset({"BTC", "ETH", "UBTC", "UETH"})
ANALYTICS_STATE_VERSION = 4

# A bounded API window may begin while a position is already open.  That makes
# cycle duration unknown, but does not make Hyperliquid's official closedPnl,
# fee, asset, or exit-fill cashflows inside the requested window incomplete.
# Keep those reasons auditable without disqualifying otherwise complete 90-day
# realized metrics.  Transport/page-cap/order contradictions remain blocking.
_CYCLE_ONLY_INCOMPLETE_REASONS = frozenset({
    "HISTORY_STARTS_INSIDE_OPEN_TRADE",
    "TRADE_OPEN_PRECEDES_AVAILABLE_HISTORY",
})


def _blocking_reasons(state: Mapping[str, Any]) -> list[str]:
    return [str(reason) for reason in (state.get("incomplete_reasons") or [])
            if str(reason) not in _CYCLE_ONLY_INCOMPLETE_REASONS]


def _day(time_ms: int) -> str:
    return datetime.fromtimestamp(time_ms / 1000.0, timezone.utc).date().isoformat()


def known_crypto_asset_key(asset: str) -> str:
    """Return a provable native/resolved crypto base, else fail closed."""
    raw = str(asset or "").strip().upper()
    # Colon-prefixed HIP-3/builder markets include equities, indices,
    # commodities and other synthetic exposures. Opaque spot @indices must be
    # resolved by spotMeta before analytics can treat them as crypto.
    if not raw or ":" in raw or raw.startswith("@"):
        return ""
    return raw.split("/", 1)[0]


def altcoin_asset_key(asset: str) -> str:
    """Return a crypto-only non-major base-asset key, or empty if unprovable."""
    clean = known_crypto_asset_key(asset)
    return "" if not clean or clean in MAJOR_ASSETS else clean


def new_analytics_state() -> dict[str, Any]:
    return {
        "version": ANALYTICS_STATE_VERSION,
        "buckets": {},
        "cycles": {},
        "last_fill_time_ms": 0,
        "data_complete": True,
        "permanent_incomplete": False,
        "incomplete_until_ms": 0,
        "incomplete_reasons": [],
    }


def _bucket(state: dict, day: str) -> dict:
    row = state.setdefault("buckets", {}).setdefault(day, {
        "realized_net": "0", "gross_profit": "0", "gross_loss": "0",
        "funding": "0", "closed_trades": 0, "wins": 0,
        "duration_hours_sum": 0.0, "largest_profit_abs": "0",
        "fill_count": 0, "known_crypto_fill_count": 0,
        "unsafe_exposure_fill_count": 0,
        "alt_fill_count": 0, "alt_assets": [],
        "exit_samples": 0, "exit_wins": 0,
        "exit_duration_hours_sum": 0.0,
    })
    # Additive upgrade for durable v1 aggregate rows.
    row.setdefault("known_crypto_fill_count", 0)
    row.setdefault("unsafe_exposure_fill_count", 0)
    row.setdefault("exit_samples", 0)
    row.setdefault("exit_wins", 0)
    row.setdefault("exit_duration_hours_sum", 0.0)
    return row


def _money_add(row: dict, key: str, value: Decimal) -> None:
    row[key] = format(decimal_value(row.get(key)) + value, "f")


def mark_analytics_incomplete(state: Mapping[str, Any] | None, reason: str,
                              *, permanent: bool = True) -> dict[str, Any]:
    out = dict(state or new_analytics_state())
    out["buckets"] = {key: dict(value) for key, value in
                      dict(out.get("buckets") or {}).items()}
    out["cycles"] = {key: dict(value) for key, value in
                     dict(out.get("cycles") or {}).items()}
    out["incomplete_reasons"] = list(out.get("incomplete_reasons") or [])
    _mark_incomplete(out, reason, permanent=permanent)
    return out


def clear_analytics_reason(state: Mapping[str, Any] | None,
                           reason: str) -> dict[str, Any]:
    out = dict(state or new_analytics_state())
    out["buckets"] = {key: dict(value) for key, value in
                      dict(out.get("buckets") or {}).items()}
    out["cycles"] = {key: dict(value) for key, value in
                     dict(out.get("cycles") or {}).items()}
    reasons = [item for item in list(out.get("incomplete_reasons") or [])
               if item != reason]
    out["incomplete_reasons"] = reasons
    blocking = _blocking_reasons(out)
    out["data_complete"] = not blocking
    if not blocking:
        out["permanent_incomplete"] = False
        out["incomplete_until_ms"] = 0
    return out


def _mark_incomplete(state: dict, reason: str, *, permanent: bool = True) -> None:
    state["data_complete"] = False
    if permanent:
        state["permanent_incomplete"] = True
    reasons = state.setdefault("incomplete_reasons", [])
    if reason not in reasons:
        reasons.append(reason)
        del reasons[8:]


def _mark_cycle_only_incomplete(state: dict, reason: str) -> None:
    """Audit unknown cycle duration without invalidating official cashflows."""
    reasons = state.setdefault("incomplete_reasons", [])
    if reason not in reasons:
        reasons.append(reason)
        del reasons[8:]


def _new_cycle(fill: FillRecord, signed_size: Decimal, *, valid: bool,
               opened_at_ms: int | None = None, opening_fee: Decimal = ZERO) -> dict:
    return {
        "signed_size": format(signed_size, "f"),
        "opened_at_ms": int(opened_at_ms if opened_at_ms is not None else fill.time_ms),
        "realized": "0", "fees": format(opening_fee, "f"),
        "valid_open": bool(valid), "market": fill.market,
    }


def _finalize_cycle(state: dict, fill: FillRecord, cycle: dict,
                    close_fee: Decimal, close_pnl: Decimal) -> None:
    if not cycle.get("valid_open"):
        _mark_cycle_only_incomplete(
            state, "TRADE_OPEN_PRECEDES_AVAILABLE_HISTORY")
        state["incomplete_until_ms"] = max(
            int(state.get("incomplete_until_ms") or 0), fill.time_ms)
        return
    net = (decimal_value(cycle.get("realized")) + close_pnl
           - decimal_value(cycle.get("fees")) - close_fee)
    row = _bucket(state, _day(fill.time_ms))
    if net > 0:
        row["wins"] = int(row.get("wins") or 0) + 1
    row["closed_trades"] = int(row.get("closed_trades") or 0) + 1
    opened = int(cycle.get("opened_at_ms") or fill.time_ms)
    row["duration_hours_sum"] = float(row.get("duration_hours_sum") or 0.0) \
        + max(0.0, (fill.time_ms - opened) / 3_600_000.0)
    row["largest_profit_abs"] = format(max(
        decimal_value(row.get("largest_profit_abs")), abs(net)), "f")


def apply_fill_to_analytics(state: Mapping[str, Any] | None,
                            fill: FillRecord) -> dict[str, Any]:
    """Increment bounded aggregate state without retaining full fill history."""
    out = dict(state or new_analytics_state())
    out["buckets"] = {key: dict(value) for key, value in
                      dict(out.get("buckets") or {}).items()}
    out["cycles"] = {key: dict(value) for key, value in
                     dict(out.get("cycles") or {}).items()}
    out["incomplete_reasons"] = list(out.get("incomplete_reasons") or [])
    if int(fill.time_ms) < int(out.get("last_fill_time_ms") or 0):
        _mark_incomplete(out, "OUT_OF_ORDER_ANALYTICS_FILL")
        return out

    day_row = _bucket(out, _day(fill.time_ms))
    day_row["fill_count"] = int(day_row.get("fill_count") or 0) + 1
    # Fees and closed PnL are realized at each fill, including partial
    # reductions. Trade-cycle statistics are finalized separately on close.
    fill_cashflow = fill.closed_pnl - fill.fee
    _money_add(day_row, "realized_net", fill_cashflow)
    if fill_cashflow > 0:
        _money_add(day_row, "gross_profit", fill_cashflow)
    elif fill_cashflow < 0:
        _money_add(day_row, "gross_loss", abs(fill_cashflow))
    crypto_key = known_crypto_asset_key(fill.asset)
    if crypto_key:
        day_row["known_crypto_fill_count"] = int(
            day_row.get("known_crypto_fill_count") or 0) + 1
    else:
        day_row["unsafe_exposure_fill_count"] = int(
            day_row.get("unsafe_exposure_fill_count") or 0) + 1
    altcoin_key = altcoin_asset_key(fill.asset)
    if altcoin_key:
        day_row["alt_fill_count"] = int(day_row.get("alt_fill_count") or 0) + 1
        assets = list(day_row.get("alt_assets") or [])
        if altcoin_key not in assets:
            assets.append(altcoin_key)
        day_row["alt_assets"] = assets[:64]

    cycle = out["cycles"].get(fill.asset)
    if cycle is None and fill.start_position != 0:
        cycle = _new_cycle(fill, fill.start_position, valid=False,
                           opened_at_ms=fill.time_ms)
        out["cycles"][fill.asset] = cycle
        _mark_cycle_only_incomplete(
            out, "HISTORY_STARTS_INSIDE_OPEN_TRADE")
    expected = decimal_value((cycle or {}).get("signed_size"))
    if expected != fill.start_position:
        _mark_incomplete(out, "ANALYTICS_START_POSITION_MISMATCH")
        # Preserve accounting safety by realigning as an unknown historical
        # cycle. It may collect state, but cannot count as a valid closed trade.
        cycle = (_new_cycle(fill, fill.start_position, valid=False)
                 if fill.start_position != 0 else None)
        if cycle is None:
            out["cycles"].pop(fill.asset, None)
        else:
            out["cycles"][fill.asset] = cycle

    old, new = fill.start_position, fill.new_position
    old_sign = 1 if old > 0 else -1 if old < 0 else 0
    new_sign = 1 if new > 0 else -1 if new < 0 else 0
    is_realized_exit = bool(
        old_sign != 0
        and (new_sign == 0 or new_sign != old_sign or abs(new) < abs(old)))
    if is_realized_exit:
        # Hyperliquid exposes closedPnl and fee on each reduction.  A wallet
        # need not flatten between trades, so realized exit legs are the
        # auditable sample unit for win rate/sample sufficiency.  Full-cycle
        # counters remain below for duration evidence and legacy compatibility.
        day_row["exit_samples"] = int(day_row.get("exit_samples") or 0) + 1
        if fill_cashflow > 0:
            day_row["exit_wins"] = int(day_row.get("exit_wins") or 0) + 1
        day_row["largest_profit_abs"] = format(max(
            decimal_value(day_row.get("largest_profit_abs")),
            abs(fill_cashflow)), "f")
        cycle_for_duration = out["cycles"].get(fill.asset) or cycle
        if cycle_for_duration and cycle_for_duration.get("valid_open"):
            opened_at = int(cycle_for_duration.get("opened_at_ms") or fill.time_ms)
            day_row["exit_duration_hours_sum"] = float(
                day_row.get("exit_duration_hours_sum") or 0.0) + max(
                    0.0, (fill.time_ms - opened_at) / 3_600_000.0)
    if old_sign == 0 and new_sign != 0:
        out["cycles"][fill.asset] = _new_cycle(
            fill, new, valid=True, opening_fee=fill.fee)
    elif old_sign != 0 and new_sign == 0:
        cycle = out["cycles"].get(fill.asset) or _new_cycle(
            fill, old, valid=False)
        _finalize_cycle(out, fill, cycle, fill.fee, fill.closed_pnl)
        out["cycles"].pop(fill.asset, None)
    elif old_sign != 0 and old_sign != new_sign:
        cycle = out["cycles"].get(fill.asset) or _new_cycle(
            fill, old, valid=False)
        closed_fraction = min(Decimal("1"), abs(old) / max(fill.size, Decimal("1e-18")))
        close_fee = fill.fee * closed_fraction
        _finalize_cycle(out, fill, cycle, close_fee, fill.closed_pnl)
        out["cycles"][fill.asset] = _new_cycle(
            fill, new, valid=True, opening_fee=fill.fee - close_fee)
    elif old_sign == new_sign and abs(new) > abs(old):
        cycle = out["cycles"].get(fill.asset) or _new_cycle(
            fill, old, valid=False)
        cycle["signed_size"] = format(new, "f")
        cycle["fees"] = format(decimal_value(cycle.get("fees")) + fill.fee, "f")
        out["cycles"][fill.asset] = cycle
    elif old_sign == new_sign and abs(new) < abs(old):
        cycle = out["cycles"].get(fill.asset) or _new_cycle(
            fill, old, valid=False)
        cycle["signed_size"] = format(new, "f")
        cycle["realized"] = format(
            decimal_value(cycle.get("realized")) + fill.closed_pnl, "f")
        cycle["fees"] = format(decimal_value(cycle.get("fees")) + fill.fee, "f")
        out["cycles"][fill.asset] = cycle
    out["last_fill_time_ms"] = max(
        int(out.get("last_fill_time_ms") or 0), fill.time_ms)
    return out


def apply_funding_to_analytics(state: Mapping[str, Any] | None,
                               *, time_ms: int, amount: Any) -> dict[str, Any]:
    out = dict(state or new_analytics_state())
    out["buckets"] = {key: dict(value) for key, value in
                      dict(out.get("buckets") or {}).items()}
    out["cycles"] = {key: dict(value) for key, value in
                     dict(out.get("cycles") or {}).items()}
    out["incomplete_reasons"] = list(out.get("incomplete_reasons") or [])
    row = _bucket(out, _day(int(time_ms)))
    value = decimal_value(amount)
    _money_add(row, "funding", value)
    _money_add(row, "realized_net", value)
    return out


def trim_analytics_state(state: Mapping[str, Any], *, now_ms: int,
                         retention_days: int = 95) -> dict[str, Any]:
    out = dict(state or new_analytics_state())
    cutoff = datetime.fromtimestamp(
        (now_ms - retention_days * 86_400_000) / 1000.0,
        timezone.utc).date().isoformat()
    out["buckets"] = {
        day: dict(row) for day, row in dict(out.get("buckets") or {}).items()
        if day >= cutoff
    }
    out["cycles"] = {key: dict(value) for key, value in
                     dict(out.get("cycles") or {}).items()}
    out["incomplete_reasons"] = list(out.get("incomplete_reasons") or [])[:8]
    return out


def _window_rows(state: Mapping[str, Any], now_ms: int, days: int) -> list[tuple[str, dict]]:
    cutoff = datetime.fromtimestamp(
        (now_ms - days * 86_400_000) / 1000.0,
        timezone.utc).date().isoformat()
    return sorted((day, dict(row)) for day, row in
                  dict(state.get("buckets") or {}).items() if day >= cutoff)


def _sum_decimal(rows: Iterable[tuple[str, dict]], key: str) -> Decimal:
    return sum((decimal_value(row.get(key)) for _day_key, row in rows), ZERO)


def _profit_factor(rows: list[tuple[str, dict]]) -> float:
    profit = _sum_decimal(rows, "gross_profit")
    loss = _sum_decimal(rows, "gross_loss")
    if loss <= 0:
        return 10.0 if profit > 0 else 0.0
    return float(profit / loss)


def _drawdown(rows: list[tuple[str, dict]]) -> Decimal:
    equity = ZERO
    peak = ZERO
    max_drawdown = ZERO
    for _day_key, row in rows:
        equity += decimal_value(row.get("realized_net"))
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
    return max_drawdown


def _consistency(rows: list[tuple[str, dict]]) -> float:
    if not rows:
        return 0.0
    weeks: dict[str, Decimal] = {}
    for day, row in rows:
        stamp = datetime.fromisoformat(day).date()
        iso = stamp.isocalendar()
        key = f"{iso.year}-{iso.week:02d}"
        weeks[key] = weeks.get(key, ZERO) + decimal_value(row.get("realized_net"))
    values = [float(value) for value in weeks.values()]
    if not values:
        return 0.0
    positive = sum(value > 0 for value in values) / len(values)
    mean_abs = sum(abs(value) for value in values) / len(values)
    if mean_abs <= 1e-12 or len(values) == 1:
        dispersion_penalty = 0.0
    else:
        mean = sum(values) / len(values)
        variance = sum((value - mean) ** 2 for value in values) / len(values)
        dispersion_penalty = min(0.35, math.sqrt(variance) / mean_abs * 0.15)
    return max(0.0, min(1.0, positive - dispersion_penalty))


def metrics_from_state(wallet: str, state: Mapping[str, Any], *, now_ms: int,
                       positions: Iterable[PositionState] = (),
                       minimum_closed_trades: int = 20,
                       minimum_altcoin_ratio: float = 0.55,
                       minimum_unique_altcoins: int = 3) -> WalletMetrics:
    rows30 = _window_rows(state, now_ms, 30)
    rows90 = _window_rows(state, now_ms, 90)

    def count(rows, key):
        return sum(int(row.get(key) or 0) for _day_key, row in rows)

    def exit_count(rows, primary: str, legacy: str) -> int:
        return sum(int(row.get(primary) if primary in row
                       else row.get(legacy) or 0)
                   for _day_key, row in rows)

    closed30 = exit_count(rows30, "exit_samples", "closed_trades")
    closed90 = exit_count(rows90, "exit_samples", "closed_trades")
    wins30 = exit_count(rows30, "exit_wins", "wins")
    wins90 = exit_count(rows90, "exit_wins", "wins")
    duration = sum(float(
        row.get("exit_duration_hours_sum")
        if "exit_duration_hours_sum" in row
        else row.get("duration_hours_sum") or 0.0)
        for _day_key, row in rows90)
    fills90 = count(rows90, "fill_count")
    known_crypto_fills90 = count(rows90, "known_crypto_fill_count")
    unsafe_exposure_fills90 = count(rows90, "unsafe_exposure_fill_count")
    alt_fills90 = count(rows90, "alt_fill_count")
    alt_assets = set()
    for _day_key, row in rows90:
        alt_assets.update(str(asset) for asset in (row.get("alt_assets") or []))
    gross_profit90 = _sum_decimal(rows90, "gross_profit")
    largest = max((decimal_value(row.get("largest_profit_abs"))
                   for _day_key, row in rows90), default=ZERO)
    open_positions = [position for position in positions if position.is_open]
    unrealized = sum((position.unrealized_pnl for position in open_positions), ZERO)
    leverages = [float(position.leverage) for position in open_positions
                 if position.leverage > 0]
    blocking = _blocking_reasons(state)
    complete = bool(not blocking and not bool(
        state.get("permanent_incomplete", False)))
    alt_ratio = (alt_fills90 / fills90) if fills90 else 0.0
    known_crypto_ratio = (known_crypto_fills90 / fills90) if fills90 else 0.0
    largest_share = (float(largest / gross_profit90)
                     if gross_profit90 > 0 else 0.0)

    low_reasons = []
    if not complete:
        low_reasons.append(blocking[0] if blocking else "INCOMPLETE_HISTORY")
    if closed90 < minimum_closed_trades:
        low_reasons.append("INSUFFICIENT_CLOSED_TRADES")
    if alt_ratio < minimum_altcoin_ratio:
        low_reasons.append("LOW_ALTCOIN_ACTIVITY")
    if len(alt_assets) < minimum_unique_altcoins:
        low_reasons.append("LOW_ALTCOIN_DIVERSITY")
    if unsafe_exposure_fills90 > 0:
        low_reasons.append("UNSAFE_OR_OPAQUE_EXPOSURE")
    last_fill_ms = int(state.get("last_fill_time_ms") or 0)
    freshness_age_days = ((now_ms - last_fill_ms) / 86_400_000.0
                          if last_fill_ms > 0 else float("inf"))
    if freshness_age_days > 14.0:
        low_reasons.append("STALE_ACTIVITY")
    realized30 = _sum_decimal(rows30, "realized_net")
    realized90 = _sum_decimal(rows90, "realized_net")
    pf30, pf90 = _profit_factor(rows30), _profit_factor(rows90)
    consistency = _consistency(rows90)
    drawdown = _drawdown(rows90)

    # No single metric can dominate. Sample confidence, both time windows,
    # profit quality, consistency, drawdown, leverage and one-off concentration
    # all contribute. The altcoin term is deliberately a modest tie-breaker.
    sample_factor = min(1.0, closed90 / max(1.0, float(minimum_closed_trades)))
    pnl_quality = 0.5 * (1.0 if realized30 > 0 else 0.0) \
        + 0.5 * (1.0 if realized90 > 0 else 0.0)
    win_quality = 0.5 * (wins30 / closed30 if closed30 else 0.0) \
        + 0.5 * (wins90 / closed90 if closed90 else 0.0)
    pf_quality = min(1.0, max(0.0, pf90 - 0.8) / 2.2)
    drawdown_base = float(abs(realized90) + drawdown + Decimal("1"))
    drawdown_quality = max(0.0, 1.0 - float(drawdown) / drawdown_base)
    risk_quality = max(0.0, 1.0 - max(leverages or [0.0]) / 50.0)
    concentration_quality = max(0.0, 1.0 - largest_share)
    freshness_quality = (1.0 if freshness_age_days <= 1.0 else
                         max(0.0, 1.0 - (freshness_age_days - 1.0) / 13.0))
    duration_quality = 1.0 if closed90 > 0 and duration > 0 else 0.0
    score = 100.0 * (
        0.14 * sample_factor + 0.12 * pnl_quality + 0.12 * win_quality
        + 0.14 * pf_quality + 0.14 * consistency
        + 0.10 * drawdown_quality + 0.07 * risk_quality
        + 0.05 * concentration_quality
        + 0.04 * min(1.0, alt_ratio / max(minimum_altcoin_ratio, 0.01))
        + 0.05 * freshness_quality + 0.03 * duration_quality
    )
    if low_reasons:
        score *= 0.55

    return WalletMetrics(
        wallet=wallet, realized_net_30d=realized30,
        realized_net_90d=realized90, unrealized_pnl=unrealized,
        win_rate_30d=(wins30 / closed30 if closed30 else 0.0),
        win_rate_90d=(wins90 / closed90 if closed90 else 0.0),
        profit_factor_30d=pf30, profit_factor_90d=pf90,
        max_drawdown_90d=drawdown, consistency_score=consistency,
        average_trade_duration_hours=(duration / closed90 if closed90 else 0.0),
        average_leverage=(sum(leverages) / len(leverages) if leverages else 0.0),
        maximum_leverage=max(leverages or [0.0]),
        valid_closed_trades_30d=closed30,
        valid_closed_trades_90d=closed90,
        altcoin_trade_ratio=alt_ratio, unique_altcoins_90d=len(alt_assets),
        known_crypto_trade_ratio=known_crypto_ratio,
        unsafe_exposure_fill_count_90d=unsafe_exposure_fills90,
        largest_trade_profit_share=largest_share,
        data_freshness_ms=int(state.get("last_fill_time_ms") or 0),
        data_complete=complete, low_confidence_reason=",".join(low_reasons),
        score=round(score, 4),
    )


def rank_wallet_metrics(metrics: Iterable[WalletMetrics], limit: int = 30) \
        -> list[WalletMetrics]:
    # Eligibility requires positive performance in both windows and a sample
    # that passed the independent completeness/alt-focus checks.
    rows = [row for row in metrics
            if not row.low_confidence_reason
            and row.realized_net_30d > 0 and row.realized_net_90d > 0
            and row.profit_factor_90d >= 1.0]
    rows.sort(key=lambda item: (
        item.score, item.consistency_score, item.realized_net_90d,
        item.valid_closed_trades_90d), reverse=True)
    return [replace(row, rank=index + 1)
            for index, row in enumerate(rows[:max(0, int(limit))])]
