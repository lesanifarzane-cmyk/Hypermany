"""Pure aggregation rules for Smart Money → ALBROX trade lifecycles.

A cohort is formed from currently-open, distinct wallet positions.  The entry
band is the minimum-to-maximum wallet entry and the deterministic risk reference
is the midpoint of that band.  Cumulative notional USD is aggregated solely for
display in Telegram summaries; wallet size, leverage, and account information
are never used as ALBROX stop/target inputs.
"""
from __future__ import annotations

import hashlib
import html
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from smart_money.models import PositionEvent, PositionState, decimal_value
from smart_money.tiers import DIAMOND, GOLD, SILVER
from smart_money.card_text import bold_line_labels

MIN_COHORT_WALLETS = 3
ACTIVITY_WINDOW_MS = 2 * 60 * 60 * 1000

# Owner rules (2026-12-24, "قوانین جدید" — value gates):
#   • a "valuable position" needs a real notional: BTC ≥ $1M, ETH ≥ $500k,
#     XRP/SOL/DOGE and every other alt ≥ $300k — a $4 position is never
#     worth an alert ("۴ دلار اسمارت مانی است؟");
#   • a cohort alert needs ≥3 same-direction wallets with cumulative
#     > $1,000,000, OR — for already-valuable positions — ≥2 wallets with
#     cumulative ≥ the asset floor;
#   • a symbol may appear in a 2h report only when its same-direction
#     window volume exceeds $200,000.
COHORT_MIN_TOTAL_USD = 1_000_000.0
REPORT_MIN_SYMBOL_USD = 200_000.0


def position_value_floor_usd(asset: str) -> float:
    """Minimum notional that makes a single position on ``asset`` valuable."""
    sym = str(asset or "").strip().upper()
    root = sym[:-4] if sym.endswith("USDT") else sym
    if root == "BTC":
        return 1_000_000.0
    if root == "ETH":
        return 500_000.0
    return 300_000.0  # XRP/SOL/DOGE and every other alt


def cohort_value_qualifies(asset: str, wallet_count: int,
                           total_notional_usd) -> bool:
    """Owner rule (2026-12-24): does this cohort clear the value bar?"""
    try:
        total = float(total_notional_usd or 0.0)
    except (TypeError, ValueError):
        total = 0.0
    wallets = int(wallet_count or 0)
    if wallets >= 3 and total > COHORT_MIN_TOTAL_USD:
        return True
    if wallets >= 2 and total >= position_value_floor_usd(asset):
        return True
    return False
FRESH_POSITION_MAX_AGE_MS = 48 * 60 * 60 * 1000
FRESH_ENTRY_MAX_DEVIATION = Decimal("0.08")
OPPOSITE_MOVE_THRESHOLD = Decimal("0.03")
REPORT_SEP = "__________________________"
CARD_SEP = "━━━━━━━━━━━━━━━━━━━━"
DEFAULT_MM_ACCOUNT_USD = 1000.0
DEFAULT_MM_POSITION_MARGIN_USD = 50.0
DEFAULT_MM_MARGIN_MODE = "CROSS"
MM_PLAN_VERSION = "SM_MM_CROSS_50_V2"
_MM_TIER_RISK_PCT = {
    "DIAMOND": 2.0,
    "PLATINUM": 1.5,
    "GOLD": 1.25,
    "SILVER": 1.0,
}
_MM_TF_MAX_LEVERAGE = {"1h": 10, "4h": 7, "1d": 5}
_MM_MAX_MARGIN_PCT = 10.0
_IRAN = ZoneInfo("Asia/Tehran")
_TIER_ORDER = (DIAMOND, GOLD, SILVER)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def direction_of_size(value) -> str:
    size = decimal_value(value)
    return "LONG" if size > 0 else ("SHORT" if size < 0 else "")


def _entry_of(position: PositionState) -> Decimal:
    return decimal_value(getattr(position, "entry_price", 0))


def _notional_of(position: PositionState) -> Decimal:
    value = abs(decimal_value(getattr(position, "position_value", 0)))
    if value > 0:
        return value
    size = abs(decimal_value(getattr(position, "signed_size", 0)))
    entry = _entry_of(position)
    return size * entry if size > 0 and entry > 0 else Decimal("0")


def _esc(value) -> str:
    return html.escape(str("" if value is None else value), quote=False)


def _fmt_price(value) -> str:
    number = decimal_value(value)
    if number == 0:
        return "0"
    mag = abs(number)
    places = 2 if mag >= 1000 else (4 if mag >= 1 else 6)
    text = f"{number:,.{places}f}".rstrip("0").rstrip(".")
    return text or "0"


def _fmt_usd(value) -> str:
    number = abs(decimal_value(value))
    if number >= 1000:
        return f"${number:,.0f}"
    if number >= 1:
        return f"${number:,.2f}".rstrip("0").rstrip(".")
    return f"${number:,.4f}".rstrip("0").rstrip(".")


def _fmt_compact_usd(value) -> str:
    """Format USD notional in compact suffix notation (e.g. ``12.3m$``, ``950k$``)."""
    number = abs(decimal_value(value))
    if number == 0:
        return "0$"
    for divisor, suffix, decimals in (
            (Decimal("1000000000"), "b", 2),
            (Decimal("1000000"), "m", 2),
            (Decimal("1000"), "k", 1)):
        if number >= divisor:
            scaled = number / divisor
            if scaled >= 100:
                text = f"{scaled:.0f}"
            else:
                text = f"{scaled:.{decimals}f}".rstrip("0").rstrip(".")
            return f"{text}{suffix}$"
    if number >= 1:
        return f"{number:.2f}".rstrip("0").rstrip(".") + "$"
    return f"{number:.4f}".rstrip("0").rstrip(".") + "$"


@dataclass(frozen=True)
class OpenCohort:
    asset: str
    market: str
    direction: str
    wallets: tuple[str, ...]
    position_ids: tuple[str, ...]
    entries: tuple[Decimal, ...]
    entry_low: Decimal
    entry_high: Decimal
    planned_entry: Decimal
    first_entry_anchor: Decimal
    first_entry_ms: int
    signature: str
    total_notional_usd: Decimal = Decimal("0")
    average_entry: Decimal = Decimal("0")
    tier_counts: tuple[tuple[str, int], ...] = ()
    member_notionals: tuple[tuple[str, Decimal], ...] = ()

    @property
    def wallet_count(self) -> int:
        return len(self.wallets)

    @property
    def position_count(self) -> int:
        return len(self.position_ids)

    def tier_counts_dict(self) -> dict[str, int]:
        return {tier: int(count) for tier, count in self.tier_counts if int(count) > 0}

    def member_notionals_dict(self) -> dict[str, str]:
        return {
            str(wallet).strip().lower(): f"{decimal_value(val):f}"
            for wallet, val in self.member_notionals
            if str(wallet).strip() and decimal_value(val) > 0
        }

    def as_record(self) -> dict:
        return {
            "asset": self.asset,
            "market": self.market,
            "direction": self.direction,
            "wallets": list(self.wallets),
            "position_ids": list(self.position_ids),
            "entries": [format(value, "f") for value in self.entries],
            "entry_low": format(self.entry_low, "f"),
            "entry_high": format(self.entry_high, "f"),
            "planned_entry": format(self.planned_entry, "f"),
            "average_entry": format(self.average_entry or self.planned_entry, "f"),
            "total_notional_usd": format(self.total_notional_usd, "f"),
            "tier_counts": self.tier_counts_dict(),
            "first_entry_anchor": format(self.first_entry_anchor, "f"),
            "first_entry_ms": int(self.first_entry_ms),
            "signature": self.signature,
        }


def _implied_mark_price(position) -> Decimal:
    """Return the best live mark-price estimate for an open position.

    On ``REST_SNAPSHOT`` rows, ``mark_price`` was copied from ``entry_price``
    at snapshot time, while ``abs(position_value / signed_size)`` reflects the
    exchange's actual mark price.
    """
    src = str(getattr(position, "source_fill_id", "") or "").upper()
    mark = decimal_value(getattr(position, "mark_price", 0))
    size = abs(decimal_value(getattr(position, "signed_size", 0)))
    pval = abs(decimal_value(getattr(position, "position_value", 0)))
    if size > 0 and pval > 0 and (src.startswith("REST_") or mark <= 0):
        return pval / size
    if mark > 0:
        return mark
    if size > 0 and pval > 0:
        return pval / size
    return Decimal("0")


def reference_prices(
    positions: Iterable[PositionState], *,
    recent_ms: int = ACTIVITY_WINDOW_MS,
) -> dict[tuple[str, str], Decimal]:
    """Compute a robust median mark price per ``(asset, market)``."""
    samples: dict[tuple[str, str], list[tuple[int, Decimal]]] = defaultdict(list)
    for pos in positions or ():
        if not getattr(pos, "is_open", False):
            continue
        asset = str(getattr(pos, "asset", "") or "").strip()
        market = str(getattr(pos, "market", "PERP") or "PERP").upper()
        if not asset:
            continue
        px = _implied_mark_price(pos)
        if px <= 0:
            continue
        updated = int(getattr(pos, "updated_at_ms", 0) or 0)
        samples[(asset, market)].append((updated, px))
    result: dict[tuple[str, str], Decimal] = {}
    for key, items in samples.items():
        newest = max(ts for ts, _ in items)
        if newest > 0 and recent_ms > 0:
            fresh_vals = sorted(px for ts, px in items if ts >= newest - recent_ms)
        else:
            fresh_vals = []
        vals = fresh_vals or sorted(px for _, px in items)
        mid = len(vals) // 2
        if len(vals) % 2 == 1:
            result[key] = vals[mid]
        else:
            result[key] = (vals[mid - 1] + vals[mid]) / Decimal(2)
    return result


def is_fresh_position(
    position: PositionState, *,
    ref_price: Decimal = Decimal("0"),
    now_ms: int = 0,
    max_age_ms: int | None = None,
    max_deviation: Decimal | None = None,
) -> bool:
    """Return True when a position is recent and near the current market price.

    Filters out inherited legacy holds (e.g. months-old whale shorts captured
    at baseline) so both 2-hour average entries and 3-wallet cohort entries
    reflect current market positioning.
    """
    if max_age_ms is not None and int(max_age_ms) > 0 and int(now_ms) > 0:
        opened = int(getattr(position, "opened_at_ms", 0) or 0)
        if opened > 0 and (int(now_ms) - opened) > int(max_age_ms):
            return False
    if max_deviation is not None and decimal_value(max_deviation) > 0:
        ref = decimal_value(ref_price)
        entry = _entry_of(position)
        if ref > 0 and entry > 0:
            if abs(entry - ref) / ref > decimal_value(max_deviation):
                return False
    return True


def open_cohorts(
    positions: Iterable[PositionState], *,
    selected_wallets: Iterable[str] | None = None,
    wallet_tiers: Mapping[str, str] | None = None,
    minimum_wallets: int = MIN_COHORT_WALLETS,
    market: str = "",
    now_ms: int = 0,
    max_position_age_ms: int | None = None,
    max_entry_deviation: Decimal | None = None,
    ref_prices: Mapping[tuple[str, str], Decimal] | None = None,
) -> list[OpenCohort]:
    """Return qualifying simultaneous-open cohorts, one row per asset/market/side.

    A wallet contributes at most one position to an asset/market/direction
    cohort. Positions with unknown/zero entry prices are excluded rather than
    silently inventing an entry. When ``market`` is empty, both PERP and SPOT
    cohorts are returned separately (never mixed).

    Cohorts are ordered strongest-first (highest distinct wallet count, then
    earliest entry timestamp) so a larger opposing side is not shadowed merely
    by alphabetical ordering of ``LONG`` before ``SHORT``.
    """
    pos_list = list(positions or ())
    ref_map = (dict(ref_prices) if ref_prices is not None
               else (reference_prices(pos_list)
                     if max_entry_deviation is not None else {}))
    allowed = (None if selected_wallets is None else
               {str(wallet).strip().lower() for wallet in selected_wallets})
    tier_map = {str(w).strip().lower(): str(t).strip().upper()
                for w, t in (wallet_tiers or {}).items() if t}
    market_filter = str(market or "").strip().upper()
    grouped: dict[tuple[str, str, str], dict[str, PositionState]] = defaultdict(dict)
    for position in pos_list:
        if not getattr(position, "is_open", False):
            continue
        wallet = str(getattr(position, "wallet", "") or "").strip().lower()
        asset = str(getattr(position, "asset", "") or "").strip()
        pos_market = str(getattr(position, "market", "PERP") or "PERP").upper()
        side = direction_of_size(getattr(position, "signed_size", 0))
        entry = _entry_of(position)
        if not wallet or not asset or not side or entry <= 0:
            continue
        if allowed is not None and wallet not in allowed:
            continue
        if market_filter and pos_market != market_filter:
            continue
        if not is_fresh_position(
            position,
            ref_price=ref_map.get((asset, pos_market), Decimal("0")),
            now_ms=now_ms,
            max_age_ms=max_position_age_ms,
            max_deviation=max_entry_deviation,
        ):
            continue
        grouped[(asset, pos_market, side)][wallet] = position

    result: list[OpenCohort] = []
    required = max(1, int(minimum_wallets))
    for (asset, pos_market, side), by_wallet in grouped.items():
        if len(by_wallet) < required:
            continue
        ordered = sorted(
            by_wallet.items(),
            key=lambda item: (int(getattr(item[1], "opened_at_ms", 0) or 0),
                              item[0],
                              str(getattr(item[1], "position_id", "") or "")))
        wallets = tuple(wallet for wallet, _ in ordered)
        position_ids = tuple(
            str(getattr(position, "position_id", "") or
                f"{wallet}:{getattr(position, 'opened_at_ms', 0)}")
            for wallet, position in ordered)
        entries = tuple(_entry_of(position) for _, position in ordered)
        member_notionals = tuple(
            (wallet, _notional_of(position)) for wallet, position in ordered
        )
        total_notional = sum((val for _, val in member_notionals),
                             Decimal("0"))
        low, high = min(entries), max(entries)
        midpoint = (low + high) / Decimal(2)
        average = sum(entries, Decimal("0")) / Decimal(len(entries))
        anchor_position = ordered[0][1]
        anchor = _entry_of(anchor_position)
        first_ms = min(int(getattr(position, "opened_at_ms", 0) or 0)
                       for _, position in ordered)
        counts: dict[str, int] = defaultdict(int)
        for wallet in wallets:
            tier = tier_map.get(wallet, "")
            if tier in _TIER_ORDER:
                counts[tier] += 1
        tier_counts = tuple((tier, counts[tier]) for tier in _TIER_ORDER
                            if counts.get(tier, 0) > 0)
        identity = "|".join((asset.upper(), pos_market, side,
                             *[f"{w}:{pid}:{entry}" for w, pid, entry
                               in zip(wallets, position_ids, entries)]))
        signature = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
        result.append(OpenCohort(
            asset=asset, market=pos_market, direction=side,
            wallets=wallets, position_ids=position_ids, entries=entries,
            entry_low=low, entry_high=high, planned_entry=midpoint,
            first_entry_anchor=anchor, first_entry_ms=first_ms,
            signature=signature, total_notional_usd=total_notional,
            average_entry=average, tier_counts=tier_counts,
            member_notionals=member_notionals))
    result.sort(key=lambda item: (-item.wallet_count, item.first_entry_ms,
                                  item.asset, item.market, item.direction))
    return result


def cohort_entry_band(positions: Iterable[PositionState], *,
                      direction: str | None = None) -> tuple[Decimal, Decimal, Decimal] | None:
    """Convenience helper returning (low, high, midpoint) for open entries."""
    wanted = str(direction or "").upper()
    entries = [
        _entry_of(pos) for pos in (positions or ())
        if getattr(pos, "is_open", False)
        and _entry_of(pos) > 0
        and (not wanted or direction_of_size(getattr(pos, "signed_size", 0)) == wanted)
    ]
    if not entries:
        return None
    low, high = min(entries), max(entries)
    return low, high, (low + high) / Decimal(2)


def closes_direction(event: PositionEvent, direction: str) -> bool:
    """Whether this fill removes a wallet from ``direction`` (flat or reverse)."""
    old_side = direction_of_size(getattr(event, "previous_size", 0))
    new_side = direction_of_size(getattr(event, "new_size", 0))
    return old_side == str(direction or "").upper() and new_side != old_side


def entry_event(event: PositionEvent) -> bool:
    """A new wallet position, not an add-on fill to an existing position."""
    event_type = str(getattr(getattr(event, "base_event_type", ""), "value",
                             getattr(event, "base_event_type", ""))).upper()
    return event_type in {"OPEN", "REVERSE"} and direction_of_size(
        getattr(event, "new_size", 0)) in {"LONG", "SHORT"}


def same_direction_entry_or_add(event: PositionEvent, direction: str) -> bool:
    """New entry or add-on fill in ``direction`` (OPEN, REVERSE, or INCREASE)."""
    wanted = str(direction or "").upper()
    event_type = str(getattr(getattr(event, "base_event_type", ""), "value",
                             getattr(event, "base_event_type", ""))).upper()
    return (event_type in {"OPEN", "REVERSE", "INCREASE"}
            and direction_of_size(getattr(event, "new_size", 0)) == wanted)


def reversal_move_reached(previous_direction: str, anchor_price,
                          current_price,
                          threshold=OPPOSITE_MOVE_THRESHOLD) -> bool:
    """True after price moves >= ``threshold`` (default 3%) IN ``previous_direction``.

    Owner rule: once a LONG is confirmed and price advances +3% in the LONG
    direction (or a SHORT advances -3% in the SHORT direction), a simultaneous
    3-wallet cohort on the opposite side may also be announced/confirmed.
    """
    side = str(previous_direction or "").upper()
    anchor = decimal_value(anchor_price)
    price = decimal_value(current_price)
    fraction = decimal_value(threshold)
    if anchor <= 0 or price <= 0 or fraction <= 0:
        return False
    if side == "LONG":
        return price >= anchor * (Decimal("1") + fraction)
    if side == "SHORT":
        return price <= anchor * (Decimal("1") - fraction)
    return False


def symbol_continuation_summary(
    events: Iterable[PositionEvent], *,
    asset: str, market: str, direction: str,
    start_ms: int, end_ms: int,
    allowed_wallets: Iterable[str] | None = None,
    after_ms: int = 0,
) -> dict | None:
    """Summarize same-direction entries/adds during a completed 2-hour window.

    Returns ``None`` when no matching event occurred so no empty reply is sent.
    """
    allowed = (None if allowed_wallets is None else
               {str(w).strip().lower() for w in allowed_wallets})
    target_asset = str(asset or "").strip()
    target_market = str(market or "PERP").upper()
    target_side = str(direction or "").upper()
    lower = max(int(start_ms), int(after_ms))
    upper = int(end_ms)
    if upper <= lower:
        return None

    seen_events: set[str] = set()
    wallets: set[str] = set()
    entry_count = 0
    total_notional = Decimal("0")
    weighted_sum = Decimal("0")
    prices: list[Decimal] = []

    for event in events or ():
        when = int(getattr(event, "event_time_ms", 0) or 0)
        if when < lower or when >= upper:
            continue
        if str(getattr(event, "asset", "") or "").strip() != target_asset:
            continue
        if str(getattr(event, "market", "PERP") or "PERP").upper() != target_market:
            continue
        if not same_direction_entry_or_add(event, target_side):
            continue
        wallet = str(getattr(event, "wallet", "") or "").strip().lower()
        if not wallet or (allowed is not None and wallet not in allowed):
            continue
        event_id = str(getattr(event, "event_id", "") or "")
        if event_id:
            if event_id in seen_events:
                continue
            seen_events.add(event_id)
        price = decimal_value(getattr(event, "event_price", 0))
        if price <= 0:
            price = decimal_value(getattr(event, "entry_price", 0))
        notional = abs(decimal_value(getattr(event, "notional_usd", 0)))
        if notional <= 0 and price > 0:
            prev_s = abs(decimal_value(getattr(event, "previous_size", 0)))
            new_s = abs(decimal_value(getattr(event, "new_size", 0)))
            ev_type = str(getattr(getattr(event, "base_event_type", ""), "value",
                                  getattr(event, "base_event_type", ""))).upper()
            delta = new_s if ev_type == "REVERSE" else max(Decimal("0"), new_s - prev_s)
            notional = delta * price
        wallets.add(wallet)
        entry_count += 1
        total_notional += notional
        if price > 0:
            prices.append(price)
            if notional > 0:
                weighted_sum += price * notional

    if not wallets:
        return None
    if total_notional > 0 and weighted_sum > 0:
        avg_price = weighted_sum / total_notional
    elif prices:
        avg_price = sum(prices, Decimal("0")) / Decimal(len(prices))
    else:
        avg_price = Decimal("0")
    return {
        "asset": target_asset,
        "market": target_market,
        "direction": target_side,
        "wallet_count": len(wallets),
        "entry_count": entry_count,
        "wallets": sorted(wallets),
        "total_notional_usd": format(total_notional, "f"),
        "average_entry": format(avg_price, "f"),
        "entry_low": format(min(prices), "f") if prices else "0",
        "entry_high": format(max(prices), "f") if prices else "0",
    }


def activity_summary(
    events: Iterable[PositionEvent], *, start_ms: int, end_ms: int,
    open_positions: Iterable[PositionState] = (),
    wallet_tiers: Mapping[str, str] | None = None,
    allowed_wallets: Iterable[str] | None = None,
    market: str = "",
    max_position_age_ms: int | None = None,
    max_entry_deviation: Decimal | None = None,
    ref_prices: Mapping[tuple[str, str], Decimal] | None = None,
) -> list[dict]:
    """Summarize 2-hour position changes and current open counts/notional by symbol.

    ``INCREASE`` fills do not create new position counts, while ``new_2h_count``,
    ``increase_2h_count``, ``reduce_2h_count``, and ``close_2h_count`` report
    exact deduplicated activity in ``[start_ms, end_ms)``.  ``REVERSE`` counts
    as a new position on its new side.  When ``market`` is set (e.g. ``"PERP"``),
    only events and open positions in that market are included.
    """
    target_market = str(market or "").strip().upper()
    allowed = (None if allowed_wallets is None else
               {str(w).strip().lower() for w in allowed_wallets})
    tier_map = {str(w).strip().lower(): str(t).strip().upper()
                for w, t in (wallet_tiers or {}).items() if t}
    diamond_set = {w for w, t in tier_map.items() if t == DIAMOND}
    pure_gold_set = {w for w, t in tier_map.items() if t == GOLD}
    gold_set = diamond_set | pure_gold_set
    total_diamond = len(diamond_set)
    total_pure_gold = len(pure_gold_set)
    total_gold = len(gold_set)

    grouped: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "LONG": {"wallets": set(), "positions": set()},
            "SHORT": {"wallets": set(), "positions": set()},
            "active_wallets": set(),
            "new": 0, "increase": 0, "reduce": 0, "close": 0,
            "long_2h": 0, "short_2h": 0,
            # Owner rule (2026-12-24): same-direction TRADED volume in this
            # window — the $200k 2h-report gate reads these two.
            "long_window_usd": 0.0, "short_window_usd": 0.0,
        })
    seen_events: set[str] = set()
    for event in events or ():
        when = int(getattr(event, "event_time_ms", 0) or 0)
        if when < int(start_ms) or when >= int(end_ms):
            continue
        event_id = str(getattr(event, "event_id", "") or "")
        if event_id:
            if event_id in seen_events:
                continue
            seen_events.add(event_id)
        asset = str(getattr(event, "asset", "") or "").strip()
        ev_market = str(getattr(event, "market", "PERP") or "PERP").upper()
        if target_market and ev_market != target_market:
            continue
        wallet = str(getattr(event, "wallet", "") or "").strip().lower()
        if not asset or not wallet:
            continue
        if allowed is not None and wallet not in allowed:
            continue
        ev_type = str(getattr(getattr(event, "base_event_type", ""), "value",
                              getattr(event, "base_event_type", ""))).upper()
        if ev_type not in {"OPEN", "REVERSE", "INCREASE", "REDUCE", "CLOSE", "LIQUIDATION"}:
            continue
        sym_bucket = grouped[(asset, ev_market)]
        sym_bucket["active_wallets"].add(wallet)
        side = direction_of_size(getattr(event, "new_size", 0))
        prev_side = direction_of_size(getattr(event, "previous_size", 0))
        effective_side = side or prev_side or str(getattr(event, "direction", "") or "").upper()
        # Owner rule (2026-12-24): money that ENTERED this window, per side.
        ev_notional = abs(decimal_value(getattr(event, "notional_usd", 0)))
        if ev_type in {"OPEN", "REVERSE"}:
            sym_bucket["new"] += 1
            if side in {"LONG", "SHORT"}:
                identity = str(getattr(event, "position_id", "") or "") or f"{wallet}:{when}"
                sym_bucket[side]["wallets"].add(wallet)
                sym_bucket[side]["positions"].add((wallet, identity))
                sym_bucket["long_2h" if side == "LONG" else "short_2h"] += 1
                if ev_notional > 0:
                    sym_bucket["long_window_usd" if side == "LONG"
                               else "short_window_usd"] += float(ev_notional)
        elif ev_type == "INCREASE":
            sym_bucket["increase"] += 1
            if effective_side in {"LONG", "SHORT"}:
                sym_bucket["long_2h" if effective_side == "LONG" else "short_2h"] += 1
                if ev_notional > 0:
                    sym_bucket["long_window_usd" if effective_side == "LONG"
                               else "short_window_usd"] += float(ev_notional)
        elif ev_type == "REDUCE":
            sym_bucket["reduce"] += 1
        elif ev_type in {"CLOSE", "LIQUIDATION"}:
            sym_bucket["close"] += 1

    def _empty_open_side() -> dict[str, Any]:
        return {
            "wallets": set(), "positions": set(),
            "diamond": set(), "pure_gold": set(), "gold": set(),
            "notional": Decimal("0"), "weighted_entry": Decimal("0"),
            "entries": [],
        }

    open_pos_list = list(open_positions or ())
    ref_map = (dict(ref_prices) if ref_prices is not None
               else (reference_prices(open_pos_list)
                     if max_entry_deviation is not None else {}))
    open_grouped: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(
        lambda: {"LONG": _empty_open_side(), "SHORT": _empty_open_side()})
    legacy_counts: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"LONG": 0, "SHORT": 0})
    for position in open_pos_list:
        if not getattr(position, "is_open", False):
            continue
        asset = str(getattr(position, "asset", "") or "").strip()
        pos_market = str(getattr(position, "market", "PERP") or "PERP").upper()
        if target_market and pos_market != target_market:
            continue
        wallet = str(getattr(position, "wallet", "") or "").strip().lower()
        side = direction_of_size(getattr(position, "signed_size", 0))
        if not asset or not wallet or side not in {"LONG", "SHORT"}:
            continue
        if allowed is not None and wallet not in allowed:
            continue
        if not is_fresh_position(
            position,
            ref_price=ref_map.get((asset, pos_market), Decimal("0")),
            now_ms=int(end_ms),
            max_age_ms=max_position_age_ms,
            max_deviation=max_entry_deviation,
        ):
            legacy_counts[(asset, pos_market)][side] += 1
            continue
        identity = str(getattr(position, "position_id", "") or
                       f"{wallet}:{getattr(position, 'opened_at_ms', 0)}")
        bucket = open_grouped[(asset, pos_market)][side]
        bucket["wallets"].add(wallet)
        bucket["positions"].add((wallet, identity))
        if wallet in diamond_set:
            bucket["diamond"].add(wallet)
        elif wallet in pure_gold_set:
            bucket["pure_gold"].add(wallet)
        if wallet in gold_set:
            bucket["gold"].add(wallet)
        entry = _entry_of(position)
        notional = _notional_of(position)
        bucket["notional"] += notional
        if entry > 0:
            bucket["entries"].append(entry)
            if notional > 0:
                bucket["weighted_entry"] += entry * notional

    def _avg_entry(bucket: Mapping[str, Any]) -> Decimal:
        notional = bucket["notional"]
        if notional > 0 and bucket["weighted_entry"] > 0:
            return bucket["weighted_entry"] / notional
        entries = bucket["entries"]
        if entries:
            return sum(entries, Decimal("0")) / Decimal(len(entries))
        return Decimal("0")

    rows = []
    for asset, market in set(grouped) | set(open_grouped):
        sides = grouped[(asset, market)]
        open_sides = open_grouped[(asset, market)]
        total_2h = (sides["new"] + sides["increase"]
                    + sides["reduce"] + sides["close"])
        l_notional = open_sides["LONG"]["notional"]
        s_notional = open_sides["SHORT"]["notional"]
        rows.append({
            "asset": asset, "market": market,
            "long_wallets": len(sides["LONG"]["wallets"]),
            "long_positions": len(sides["LONG"]["positions"]),
            "short_wallets": len(sides["SHORT"]["wallets"]),
            "short_positions": len(sides["SHORT"]["positions"]),
            "long_open_wallets": len(open_sides["LONG"]["wallets"]),
            "long_open_positions": len(open_sides["LONG"]["positions"]),
            "short_open_wallets": len(open_sides["SHORT"]["wallets"]),
            "short_open_positions": len(open_sides["SHORT"]["positions"]),
            "long_open_notional_usd": format(l_notional, "f"),
            "long_open_avg_entry": format(_avg_entry(open_sides["LONG"]), "f"),
            "short_open_notional_usd": format(s_notional, "f"),
            "short_open_avg_entry": format(_avg_entry(open_sides["SHORT"]), "f"),
            "new_2h_count": sides["new"],
            "increase_2h_count": sides["increase"],
            "reduce_2h_count": sides["reduce"],
            "close_2h_count": sides["close"],
            "total_2h_events": total_2h,
            "active_2h_wallets": len(sides["active_wallets"]),
            "long_2h_count": sides["long_2h"],
            "short_2h_count": sides["short_2h"],
            "long_window_usd": sides["long_window_usd"],
            "short_window_usd": sides["short_window_usd"],
            "legacy_long_open_positions": legacy_counts[(asset, market)]["LONG"],
            "legacy_short_open_positions": legacy_counts[(asset, market)]["SHORT"],
            "diamond_long_wallets": len(open_sides["LONG"]["diamond"]),
            "diamond_short_wallets": len(open_sides["SHORT"]["diamond"]),
            "total_diamond_wallets": total_diamond,
            "pure_gold_long_wallets": len(open_sides["LONG"]["pure_gold"]),
            "pure_gold_short_wallets": len(open_sides["SHORT"]["pure_gold"]),
            "total_pure_gold_wallets": total_pure_gold,
            "gold_long_wallets": len(open_sides["LONG"]["gold"]),
            "gold_short_wallets": len(open_sides["SHORT"]["gold"]),
            "total_gold_wallets": total_gold,
        })
    rows.sort(key=lambda r: (
        -(1 if int(r["total_2h_events"]) > 0 else 0),
        -int(r["total_2h_events"]),
        -(int(r["long_open_positions"]) + int(r["short_open_positions"])),
        -(decimal_value(r["long_open_notional_usd"])
          + decimal_value(r["short_open_notional_usd"])),
        r["asset"], r["market"],
    ))
    return rows


def public_symbol(asset: str, market: str = "PERP") -> str:
    name = str(asset or "").strip().replace("_", "").upper()
    if str(market or "PERP").upper() == "SPOT":
        return f"[SPOT] {name}"
    return name if name.endswith("USDT") else f"{name}USDT"


_TIER_BADGE_EMOJI = {
    "DIAMOND": "💎",
    "GOLD": "🥇",
    "SILVER": "🥈",
    "PLATINUM": "🏆",
}
_TP_MEDAL = {1: "🥇", 2: "🥈", 3: "🥉"}
_PERSIAN_CHAR_RE = re.compile(r"[\u0600-\u06FF]")


def _symbol_icon(symbol: str) -> str:
    sym = str(symbol or "").upper().replace("[SPOT]", "").strip()
    if sym.startswith("BTC"):
        return "₿"
    if sym.startswith("ETH"):
        return "⟠"
    return "🪙"


def format_public_code_from_id(trade_id: str, market: str = "PERP") -> str:
    """Return the stored public ID for a trade, or "" when none exists.

    Already-formatted codes are returned verbatim: legacy
    ``VIVA-HYMY-...`` and new-engine ``VIVA-VSM-F######`` /
    ``VIVA-VSMS-P######`` (callers still HTML-escape before sending).

    Owner unique-ID law (2026-12-29): legacy internal ids (e.g.
    ``smagg-...``) are NO LONGER hash-mapped into a synthetic
    ``9000000+`` range -- a ~1e6 space guarantees collisions (birthday
    bound) and was a cross-link source.  Live trades always carry a
    store-minted code (aggregate runtime); "" here means a legacy
    replay with no stored code, and callers render honestly without
    inventing an ID.
    """
    raw = str(trade_id or "").strip()
    if not raw:
        return ""
    up = raw.upper()
    if up.startswith(("VIVA-HYMY-", "VIVA-VSM-F", "VIVA-VSMS-P")):
        return raw
    return ""


def trade_public_code(trade: Mapping) -> str:
    """Extract the stored ``VIVA-HYMY-`` public code for a trade (or fallback)."""
    if not isinstance(trade, Mapping):
        return ""
    cand = trade.get("candidate") if isinstance(trade.get("candidate"), Mapping) else {}
    meta = cand.get("metadata") if isinstance(cand.get("metadata"), Mapping) else {}
    ladder = trade.get("ladder") if isinstance(trade.get("ladder"), Mapping) else {}
    for candidate_val in (
        trade.get("public_code"),
        cand.get("public_code"),
        meta.get("public_code"),
        ladder.get("public_code"),
        meta.get("artifact_signal_id"),
    ):
        txt = str(candidate_val or "").strip()
        if txt:
            return txt
    return format_public_code_from_id(
        str(trade.get("trade_id") or ""),
        str(trade.get("market") or "PERP"),
    )


def cohort_tier_label(tier_counts: Mapping | None) -> str:
    """Single English tier badge for a position card.

    - Homogeneous cohort (all wallets in one tier): ``DIAMOND``, ``GOLD``, or ``SILVER``.
    - Mixed cohort (wallets span multiple distinct tiers): ``PLATINUM``.
    """
    if not isinstance(tier_counts, Mapping):
        return ""
    present = [tier for tier in _TIER_ORDER if int(tier_counts.get(tier) or 0) > 0]
    if not present:
        return ""
    if len(present) == 1:
        return str(present[0]).upper()
    return "PLATINUM"


def _tier_summary_fa(tier_counts: Mapping | None) -> str:
    return cohort_tier_label(tier_counts)


def format_symbol_activity_fa(row: Mapping, *, window_label: str,
                              trade_id: str = "",
                              public_code: str = "") -> str:
    """Two-hour cumulative continuation reply for an already-confirmed symbol."""
    market = str(row.get("market") or "PERP")
    symbol = public_symbol(str(row.get("asset") or ""), market)
    direction = str(row.get("direction") or "").upper()
    dir_icon = "📈" if direction == "LONG" else ("📉" if direction == "SHORT" else "📊")
    wallet_count = int(row.get("wallet_count") or row.get("long_wallets")
                       or row.get("short_wallets") or 0)
    notional = decimal_value(row.get("total_notional_usd"))
    avg_entry = decimal_value(row.get("average_entry"))
    lines = [
        "➕ <b>VIVA-HYPERMONEY-SIGNALS · 2H UPDATE</b>",
        CARD_SEP,
        f"{_symbol_icon(symbol)} <b>{_esc(symbol)}</b>",
    ]
    if direction in {"LONG", "SHORT"}:
        lines.append(f"{dir_icon} <b>DIRECTION: {direction}</b>")
    if window_label:
        lines.append(f"🕒 Window: {_esc(window_label)}")
    lines.extend([
        CARD_SEP,
        "📍 <b>ورود تجمعی ۲ ساعته</b>",
        f"• والت‌های هم‌جهت جدید: <b>{wallet_count}</b>",
    ])
    if notional > 0:
        lines.append(f"• حجم معاملات جدید: <b>{_esc(_fmt_usd(notional))}</b>")
    if avg_entry > 0:
        lines.append(f"• میانگین قیمت ورود: <code>{_esc(_fmt_price(avg_entry))}</code>")
    code = str(public_code or "").strip() or format_public_code_from_id(trade_id, market)
    lines.append(CARD_SEP)
    if code:
        lines.append(f"🆔 <code>{_esc(code)}</code>")
    lines.append("⚡ <b>VIVA-MON-SIGNALS</b>")
    return bold_line_labels("\n".join(lines))


def _tehran_stamp(time_ms: int) -> str:
    if not time_ms or int(time_ms) <= 0:
        return ""
    try:
        dt = datetime.fromtimestamp(int(time_ms) / 1000.0, timezone.utc).astimezone(_IRAN)
        return dt.strftime("%Y-%m-%d • ساعت %H:%M تهران")
    except Exception:
        return ""


def _tehran_clock(time_ms: int) -> str:
    """Pure-ASCII Tehran timestamp for LTR header lines."""
    if not time_ms or int(time_ms) <= 0:
        return ""
    try:
        dt = datetime.fromtimestamp(int(time_ms) / 1000.0, timezone.utc).astimezone(_IRAN)
        return dt.strftime("%Y-%m-%d | %H:%M")
    except Exception:
        return ""


def _live_price_line(symbol: str) -> str:
    """💰 real live price at SEND time (owner 2026-12-21); "" when unknown."""
    try:
        from smart_money.card_text import fetch_live_price, live_price_line_fa
        px = fetch_live_price(str(symbol or ""))
        return live_price_line_fa(symbol, px) if px > 0 else ""
    except Exception:
        return ""


def _format_activity_block(index: int, row: Mapping, *,
                           total_gold_wallets: int = 0) -> str:
    symbol = public_symbol(str(row.get("asset") or ""),
                           str(row.get("market") or "PERP"))
    l_open = int(row.get("long_open_positions", row.get("long_positions", 0)) or 0)
    s_open = int(row.get("short_open_positions", row.get("short_positions", 0)) or 0)
    l_traders = int(row.get("long_open_wallets", l_open) or 0)
    s_traders = int(row.get("short_open_wallets", s_open) or 0)
    total_open = l_open + s_open
    l_notional = decimal_value(row.get("long_open_notional_usd"))
    s_notional = decimal_value(row.get("short_open_notional_usd"))
    l_avg = decimal_value(row.get("long_open_avg_entry"))
    s_avg = decimal_value(row.get("short_open_avg_entry"))

    new_c = int(row.get("new_2h_count") or 0)
    inc_c = int(row.get("increase_2h_count") or 0)
    red_c = int(row.get("reduce_2h_count") or 0)
    cls_c = int(row.get("close_2h_count") or 0)
    if (new_c + inc_c + red_c + cls_c) == 0:
        l_new = int(row.get("long_positions") or 0)
        s_new = int(row.get("short_positions") or 0)
        new_c = l_new + s_new

    if total_open > 0:
        icon = "📈" if (l_open > s_open or (l_open == s_open and l_notional >= s_notional)) else "📉"
        headline = (
            f"🔰 از مجموع {total_open} پوزیشن باز روی نماد {symbol}، "
            f"{l_traders} تریدر پوزیشن لانگ گرفته اند و "
            f"{s_traders} تریدر پوزیشن شورت گرفته اند"
        )
    else:
        icon = "⚪"
        headline = f"🔰 روی نماد {symbol} در ۲ ساعت اخیر پوزیشن‌ها بسته شدند (باز فعلی: 0)"

    lines = [CARD_SEP, f"ردیف {index} - {icon} <b>{_esc(symbol)}</b>"]
    _live_row = _live_price_line(symbol)
    if _live_row:
        lines.append(_live_row)
    lines.append(headline)
    delta_parts = []
    if new_c > 0:
        delta_parts.append(f"➕ ورود {new_c}")
    if inc_c > 0:
        delta_parts.append(f"⬆️ افزایش {inc_c}")
    if red_c > 0:
        delta_parts.append(f"⬇️ کاهش {red_c}")
    if cls_c > 0:
        delta_parts.append(f"✖️ بسته {cls_c}")
    if delta_parts:
        lines.append("🔄 ۲ ساعت اخیر: " + " | ".join(delta_parts))

    if total_open > 0:
        l_avg_txt = f"{_fmt_price(l_avg)}$" if l_open > 0 and l_avg > 0 else "—"
        s_avg_txt = f"{_fmt_price(s_avg)}$" if s_open > 0 and s_avg > 0 else "—"
        lines.extend([
            "",
            f"🚩 قیمت میانگین ورود لانگ ها : {l_avg_txt}",
            f"🟢 حجم تجمعی لانگها : {_fmt_compact_usd(l_notional) if l_open > 0 else '0$'}",
            "",
            f"🚩 قیمت میانگین ورود شورت ها : {s_avg_txt}",
            f"🔴 حجم تجمعی شورت ها : {_fmt_compact_usd(s_notional) if s_open > 0 else '0$'}",
        ])

    has_split = ("total_diamond_wallets" in row or "total_pure_gold_wallets" in row)
    tier_lines = []
    if has_split:
        d_total = int(row.get("total_diamond_wallets") or 0)
        d_long = int(row.get("diamond_long_wallets") or 0)
        d_short = int(row.get("diamond_short_wallets") or 0)
        if d_total > 0 and (d_long > 0 or d_short > 0):
            tier_lines.append(
                f"💎 الماس (>75%): لانگ {d_long} از {d_total} "
                f"/ شورت {d_short} از {d_total}")
        pg_total = int(row.get("total_pure_gold_wallets") or 0)
        pg_long = int(row.get("pure_gold_long_wallets") or 0)
        pg_short = int(row.get("pure_gold_short_wallets") or 0)
        if pg_total > 0 and (pg_long > 0 or pg_short > 0):
            tier_lines.append(
                f"🥇 طلایی (65–75%): لانگ {pg_long} از {pg_total} "
                f"/ شورت {pg_short} از {pg_total}")
    else:
        row_gold_total = int(row.get("total_gold_wallets") or total_gold_wallets or 0)
        if row_gold_total > 0:
            g_long = int(row.get("gold_long_wallets") or 0)
            g_short = int(row.get("gold_short_wallets") or 0)
            if g_long > 0 or g_short > 0:
                tier_lines.append(
                    f"🥇 طلایی‌ها: لانگ {g_long} از {row_gold_total} "
                    f"/ شورت {g_short} از {row_gold_total}")
    if tier_lines:
        lines.append("")
        lines.extend(tier_lines)
    leg_l = int(row.get("legacy_long_open_positions") or 0)
    leg_s = int(row.get("legacy_short_open_positions") or 0)
    if leg_l > 0 or leg_s > 0:
        lines.append(f"🕰 قدیمی (خارج از میانگین): {leg_l} لانگ / {leg_s} شورت")
    return bold_line_labels("\n".join(lines))


def format_activity_quiet_fa(window_label: str, *,
                             period: str = "در ۲ ساعت اخیر") -> str:
    """Owner rule (2026-12-24): a quiet 2h window gets ONE short card —
    "no significant long/short volume" — instead of a dust report.
    The UTC general report (Q4 answer) passes its own daily period."""
    return (
        "📉 <b>VIVA-HYPERMONEY-SIGNALS · 2H REPORT</b>\n"
        "__________________________\n"
        f"🕒 {_esc(str(window_label or ''))}\n"
        f"{_esc(str(period or 'در ۲ ساعت اخیر'))} حجم بالایی در جهت لانگ و شورت نمادها وارد نشده است.\n"
        "__________________________\n"
        "⚡ <b>VIVA-MON-SIGNALS</b>"
    )


def format_global_activity_pages_fa(
    rows: Iterable[Mapping], *, window_label: str,
    report_title: str | None = None,
    total_gold_wallets: int = 0,
    active_wallet_count: int | None = None,
    open_wallet_count: int | None = None,
    tracked_wallet_count: int = 0,
    generated_at_ms: int = 0,
    fresh_window_hours: int = 0,
    fresh_deviation_pct: int = 0,
    limit: int = 3800,
) -> list[str]:
    """Build Telegram-safe (<=4096 char) branded 2-hour cumulative report pages."""
    row_list = list(rows or ())
    clock = _tehran_clock(generated_at_ms)
    time_line = (f"🕒 Tehran time: {clock}" if clock
                 else f"🕒 Window: {_esc(window_label)}")
    header_lines = [
        str(report_title) if report_title
        else "📊 <b>VIVA-HYPERMONEY-SIGNALS · 2H REPORT</b>",
        CARD_SEP,
        "⚡ <b>هشدار معاملات فیوچرز اسمارت مانی</b>",
        time_line,
    ]
    if clock and window_label:
        header_lines.append(f"📅 بازه گزارش: {_esc(window_label)}")
    if tracked_wallet_count > 0:
        shown_wallets = (int(active_wallet_count)
                         if active_wallet_count is not None
                         else int(open_wallet_count or 0))
        header_lines.append(
            f"در دو ساعت قبل، پوزیشن‌های تعداد {shown_wallets} والت از مجموع "
            f"{int(tracked_wallet_count)} والت تحت نظر به‌روز شد:")
        if open_wallet_count is not None and int(open_wallet_count) != shown_wallets:
            header_lines.append(
                f"مجموعاً {int(open_wallet_count)} والت هم‌اکنون پوزیشن جدید باز دارند.")
    else:
        header_lines.append(
            f"📊 گزارش تجمعی فعالیت والت‌های تحت‌نظر ({_esc(window_label)}):")
    if fresh_window_hours > 0 or fresh_deviation_pct > 0:
        parts = []
        if fresh_window_hours > 0:
            parts.append(f"{int(fresh_window_hours)} ساعت اخیر")
        if fresh_deviation_pct > 0:
            parts.append(f"تا ±{int(fresh_deviation_pct)}٪ قیمت بازار")
        header_lines.append("📌 معیار: پوزیشن‌های جدید " + " • ".join(parts))
    header = "\n".join(header_lines)
    footer = f"\n{CARD_SEP}\n⚡ <b>VIVA-MON-SIGNALS</b>"

    if not row_list:
        return [header + f"\n{CARD_SEP}\nدر این بازه فعالیتی ثبت نشد." + footer]

    blocks = [
        _format_activity_block(idx, row, total_gold_wallets=total_gold_wallets)
        for idx, row in enumerate(row_list, start=1)
    ]
    cap = max(800, int(limit))
    pages: list[list[str]] = []
    current: list[str] = []
    current_len = len(header) + 32 + len(footer)
    for block in blocks:
        added = len(block) + 1
        if current and current_len + added > cap:
            pages.append(current)
            current = [block]
            current_len = 160 + len(footer) + added
        else:
            current.append(block)
            current_len += added
    if current:
        pages.append(current)

    total_pages = len(pages)
    rendered: list[str] = []
    for page_idx, page_blocks in enumerate(pages, start=1):
        if total_pages == 1:
            prefix = header
        elif page_idx == 1:
            prefix = f"{header}\n📄 صفحه 1 از {total_pages}"
        else:
            prefix = (
                "📊 <b>VIVA-HYPERMONEY-SIGNALS · 2H REPORT</b>\n"
                f"📄 ادامه گزارش (صفحه {page_idx} از {total_pages})\n{time_line}"
            )
        rendered.append(prefix + "\n" + "\n".join(page_blocks) + footer)
    return rendered


def format_global_activity_fa(
    rows: Iterable[Mapping], *, window_label: str,
    total_gold_wallets: int = 0,
    active_wallet_count: int | None = None,
    open_wallet_count: int | None = None,
    tracked_wallet_count: int = 0,
    generated_at_ms: int = 0,
) -> str:
    """Two-hour unified activity + gold-tier summary for VIVASMC-Chanel."""
    return format_global_activity_pages_fa(
        rows, window_label=window_label,
        total_gold_wallets=total_gold_wallets,
        active_wallet_count=active_wallet_count,
        open_wallet_count=open_wallet_count,
        tracked_wallet_count=tracked_wallet_count,
        generated_at_ms=generated_at_ms,
        limit=10**9,
    )[0]


_ENTRY_STATUS_FA = {
    "BETTER_THAN_WALLETS": "🟢 ورود فوری مناسب (قیمت بهتر از میانگین والت‌ها)",
    "NEAR_LIVE": "🟢 ورود فوری روی قیمت لایو",
    "SPLIT_ENTRY": "🟡 ورود پله‌ای (بخشی لایو + سفارش روی پله دوم)",
    "EXTENDED_PULLBACK": "🟠 قیمت کشیده شده — ترجیحاً منتظر پولبک به پله دوم",
}


def compute_smart_money_mm(
    *,
    entry: float,
    stop: float,
    direction: str,
    targets: Iterable[float] = (),
    exit_weights: Iterable[float] = (50.0, 25.0, 25.0),
    entry_weights: Iterable[float] = (),
    has_entry_2: bool = False,
    entry_2: float | None = None,
    tier_label: str = "",
    timeframe: str = "4h",
    account: float = DEFAULT_MM_ACCOUNT_USD,
    position_margin: float | None = None,
    margin_mode: str = DEFAULT_MM_MARGIN_MODE,
    fee_rate_pct: float = 0.06,
    slippage_pct: float = 0.03,
) -> dict[str, Any]:
    """Compute fixed-margin Cross $1,000 capital-management numbers for Smart Money.

    Baseline: $1,000 account, CROSS margin mode, fixed $50 margin per position
    (5% of account; split across tranches by ``entry_weights`` when 2-tranche,
    e.g. $25 + $25). Leverage stays scaled by ``0.45 / sl_fraction`` and capped
    per timeframe (1h <= 10x, 4h <= 7x, 1d <= 5x). Notional = ``margin * lev``,
    coin quantity = ``notional / entry``, and all PnL figures derive directly
    from that quantity.
    """
    try:
        e = float(entry)
        s = float(stop)
        acct = float(account) if account and float(account) > 0 else DEFAULT_MM_ACCOUNT_USD
        if e <= 0 or s <= 0:
            return {}
        sl_dist = abs(e - s)
        sl_frac = sl_dist / e
        if sl_frac <= 0:
            return {}
        tf = str(timeframe or "4h").lower()
        tier = str(tier_label or "").upper()
        mode = str(margin_mode or DEFAULT_MM_MARGIN_MODE).strip().upper()
        if mode not in {"CROSS", "ISOLATED"}:
            mode = DEFAULT_MM_MARGIN_MODE
        rt_cost_frac = 2.0 * (float(fee_rate_pct) + float(slippage_pct)) / 100.0

        tf_cap = int(_MM_TF_MAX_LEVERAGE.get(tf, 7))
        safe_lev = max(1, min(tf_cap, int(0.45 / sl_frac)))
        if position_margin is not None and float(position_margin) > 0:
            margin = float(position_margin)
        else:
            margin = acct * (DEFAULT_MM_POSITION_MARGIN_USD / DEFAULT_MM_ACCOUNT_USD)
        notional = margin * safe_lev
        quantity = notional / e
        margin_pct = (margin / acct) * 100.0
        actual_risk = quantity * sl_dist
        est_cost = notional * rt_cost_frac
        # In Cross mode the full account backs the position; keep isolated
        # formula only if explicitly requested.
        liq_pct = (100.0 * acct / notional) if (mode == "CROSS" and notional > 0) else (100.0 / safe_lev)

        tgt_list = [float(t) for t in (targets or ()) if float(t) > 0]
        w_list = [float(w) for w in (exit_weights or ())]
        if len(w_list) != len(tgt_list) or sum(w_list) <= 0:
            w_list = [50.0, 25.0, 25.0][:len(tgt_list)]
            if len(w_list) < len(tgt_list):
                rem = max(0.0, 100.0 - sum(w_list))
                w_list.extend([rem / max(1, len(tgt_list) - len(w_list))] * (len(tgt_list) - len(w_list)))
        d = str(direction or "").upper()
        leg_profits: list[float] = []
        for tgt, w in zip(tgt_list, w_list):
            diff = (tgt - e) if d == "LONG" else (e - tgt)
            leg_profits.append(quantity * diff * (w / 100.0))
        gross_total = sum(leg_profits)
        net_total = gross_total - est_cost

        ew = [float(x) for x in (entry_weights or ())]
        if has_entry_2 and len(ew) >= 2 and sum(ew[:2]) > 0:
            s_ew = ew[0] + ew[1]
            e1_share = ew[0] / s_ew
            e2_share = ew[1] / s_ew
        else:
            e1_share = 1.0
            e2_share = 0.0
        notional_e1 = notional * e1_share
        notional_e2 = notional * e2_share
        e2_px = float(entry_2) if (has_entry_2 and entry_2 and float(entry_2) > 0) else 0.0
        qty_e1 = notional_e1 / e
        qty_e2 = (notional_e2 / e2_px) if (e2_px > 0 and notional_e2 > 0) else (notional_e2 / e if notional_e2 > 0 else 0.0)

        return {
            "version": MM_PLAN_VERSION,
            "margin_mode": mode,
            "account": round(acct, 2),
            "tier": tier,
            "entry": round(e, 8),
            "risk_pct": round((actual_risk + est_cost) / acct * 100.0, 2),
            "risk_amount": round(actual_risk, 2),
            "max_loss_with_cost": round(actual_risk + est_cost, 2),
            "sl_pct": round(sl_frac * 100.0, 2),
            "leverage": int(safe_lev),
            "liq_distance_pct": round(liq_pct, 1),
            "margin": round(margin, 2),
            "margin_pct": round(margin_pct, 1),
            "margin_e1": round(margin * e1_share, 2),
            "margin_e2": round(margin * e2_share, 2),
            "e1_share": round(e1_share, 4),
            "e2_share": round(e2_share, 4),
            "position_size": round(notional, 2),
            "quantity": round(quantity, 8),
            "quantity_e1": round(qty_e1, 8),
            "quantity_e2": round(qty_e2, 8),
            "estimated_roundtrip_cost": round(est_cost, 2),
            "rt_cost_frac": round(rt_cost_frac, 6),
            "exit_weights": [round(w, 1) for w in w_list],
            "leg_profits_gross": [round(p, 2) for p in leg_profits],
            "tp1_profit_gross": round(leg_profits[0], 2) if leg_profits else 0.0,
            "total_profit_net": round(net_total, 2),
        }
    except Exception:
        return {}


def _resolve_trade_mm(trade: Mapping) -> dict[str, Any]:
    """Return frozen v2 ``smart_money_mm`` from metadata, or compute on the fly."""
    cand_snap = trade.get("candidate") if isinstance(trade.get("candidate"), Mapping) else {}
    meta = cand_snap.get("metadata") if isinstance(cand_snap.get("metadata"), Mapping) else {}
    stored = meta.get("smart_money_mm")
    if (isinstance(stored, Mapping)
            and str(stored.get("version") or "") == MM_PLAN_VERSION
            and float(stored.get("position_size") or 0) > 0):
        return dict(stored)
    ladder = trade.get("ladder") if isinstance(trade.get("ladder"), Mapping) else {}
    entry = float(decimal_value(meta.get("aggregate_entry_1") or trade.get("planned_entry")))
    stop = float(decimal_value(ladder.get("original_sl") or trade.get("stop_price")))
    targets = [float(decimal_value(t)) for t in (ladder.get("targets") or trade.get("targets") or ())]
    weights = [float(w) for w in (ladder.get("weights") or (50.0, 25.0, 25.0))]
    ew = [float(w) for w in (meta.get("aggregate_entry_weights") or ())]
    e2 = float(decimal_value(meta.get("aggregate_entry_2") or 0))
    return compute_smart_money_mm(
        entry=entry,
        stop=stop,
        direction=str(trade.get("direction") or "LONG"),
        targets=targets,
        exit_weights=weights,
        entry_weights=ew,
        has_entry_2=e2 > 0,
        entry_2=(e2 if e2 > 0 else None),
        tier_label=cohort_tier_label(trade.get("tier_counts")),
        timeframe=str(trade.get("trigger_timeframe") or "4h"),
    )


def _fmt_qty(value: float) -> str:
    """Format a coin/contract quantity cleanly without trailing noise."""
    try:
        q = abs(float(value))
    except Exception:
        return "0"
    if q <= 0:
        return "0"
    if q >= 1000:
        return f"{q:,.0f}"
    if q >= 10:
        return f"{q:,.2f}".rstrip("0").rstrip(".")
    if q >= 1:
        return f"{q:.3f}".rstrip("0").rstrip(".")
    if q >= 0.01:
        return f"{q:.4f}".rstrip("0").rstrip(".")
    return f"{q:.6f}".rstrip("0").rstrip(".")


def _fmt_signed_usd(value: float) -> str:
    sign = "+" if value >= 0 else "-"
    return f"{sign}${abs(value):,.2f}"


def _fmt_signed_pct(value: float) -> str:
    sign = "+" if value >= 0 else ""
    return f"{sign}{value:.2f}٪"


_TP_ORDINAL_FA = {1: "اول", 2: "دوم", 3: "سوم"}
_REV_TF_MAP_FA = {"1h": "15m", "4h": "30m", "1d": "1h"}


def _tp_status_tree(targets: list[Decimal], weights: list[float],
                    hit_count: int, *, closed: bool = False) -> list[str]:
    """Pure-English LTR take-profit medal lines for Telegram hit/exit cards."""
    rows: list[str] = []
    n = min(3, len(targets))
    for i in range(n):
        medal = _TP_MEDAL.get(i + 1, "🎯")
        w = int(round(weights[i])) if i < len(weights) else (50 if i == 0 else 25)
        if i + 1 <= hit_count:
            badge = "✅"
        elif closed:
            badge = "▫️"
        else:
            badge = "⏳"
        rows.append(
            f"{medal} <b>TP{i + 1}:</b> "
            f"<code>{_esc(_fmt_price(targets[i]))}</code> ({w}%) {badge}")
    return rows


def format_aggregate_trade_fa(trade: Mapping) -> str:
    """Initial confirmed aggregate signal posted once to VIVA-MON-SIGNALS."""
    market = str(trade.get("market") or "PERP")
    symbol = public_symbol(str(trade.get("asset") or ""), market)
    direction = str(trade.get("direction") or "").upper()
    is_long = direction == "LONG"
    hdr_dot = "🟢" if is_long else "🔴"
    dir_icon = "📈" if is_long else "📉"
    low = decimal_value(trade.get("entry_low"))
    high = decimal_value(trade.get("entry_high"))
    entry = decimal_value(trade.get("planned_entry"))
    stop = decimal_value(trade.get("stop_price"))
    notional = decimal_value(trade.get("total_notional_usd"))
    targets = [decimal_value(value) for value in trade.get("targets") or ()]
    timeframe = str(trade.get("trigger_timeframe") or "").upper()
    tf_low = timeframe.lower()
    raw_pattern = str(trade.get("pattern_name") or trade.get("setup_name") or "ALBROX").strip()
    if (raw_pattern.upper() in {"", "NONE", "NULL", "UNKNOWN"}
            or raw_pattern.upper().replace("_", " ") == "SMART MONEY STRUCTURAL"):
        pattern_display = "هم‌جهتی ۳+ والت (تحلیل ساختاری)"
    else:
        pattern_display = raw_pattern
    wallets = len({str(w).lower() for w in trade.get("wallets") or ()})
    code = trade_public_code(trade)
    tier_label = cohort_tier_label(trade.get("tier_counts"))
    cand_snap = trade.get("candidate") if isinstance(trade.get("candidate"), Mapping) else {}
    meta = cand_snap.get("metadata") if isinstance(cand_snap.get("metadata"), Mapping) else {}
    ladder = trade.get("ladder") if isinstance(trade.get("ladder"), Mapping) else {}
    exit_weights = [float(w) for w in (ladder.get("weights") or (50.0, 25.0, 25.0))]
    if len(exit_weights) < 3:
        exit_weights = [50.0, 25.0, 25.0]
    style_code = str(meta.get("aggregate_style") or cand_snap.get("style") or (
        "SCALP" if tf_low == "1h" else "SWING")).upper()
    style_fa = "اسکلپ" if style_code == "SCALP" else "سوئینگ"
    e1_raw = meta.get("aggregate_entry_1")
    e2_raw = meta.get("aggregate_entry_2")
    e1 = decimal_value(e1_raw) if e1_raw is not None else entry
    e2 = decimal_value(e2_raw) if e2_raw is not None else Decimal("0")
    weights = list(meta.get("aggregate_entry_weights") or ())
    status_key = str(meta.get("aggregate_entry_status") or "").upper()
    status_fa = _ENTRY_STATUS_FA.get(status_key, "")
    drift_pct = meta.get("aggregate_entry_drift_pct")
    live_anchored = bool(meta.get("aggregate_live_anchored"))
    stop_meta = meta.get("aggregate_stop_meta") if isinstance(meta.get("aggregate_stop_meta"), Mapping) else {}
    tp_sources = list(meta.get("aggregate_tp_sources") or ())
    trailing_on = bool(meta.get("aggregate_trailing_stop_enabled", True))
    is_v3 = str(ladder.get("schema") or "") == "SM_SD_LADDER_V3" or str(
        meta.get("smart_money_aggregate_schema") or "") == "SM_ALBROX_AGGREGATE_V3"
    ts_ms = int(meta.get("aggregate_published_at_ms")
                or trade.get("created_at_ms")
                or trade.get("first_entry_ms") or 0)
    clock = _tehran_clock(ts_ms)

    flip_from = str(meta.get("whale_flip_from") or "").strip()
    flip_opp = decimal_value(meta.get("whale_flip_opposite_usd"))
    hdr_suffix = " · WHALE FLIP" if flip_from else ""
    lines = [f"{hdr_dot} <b>VIVA-HYPERMONEY-SIGNALS{hdr_suffix}</b>"]
    if tier_label:
        lines.append(f"{_TIER_BADGE_EMOJI.get(tier_label, '🏅')} <b>{_esc(tier_label)}</b>")
    if flip_from:
        opp_txt = f" | حجم خلاف‌جهت: <b>{_esc(_fmt_usd(flip_opp))}</b>" if flip_opp > 0 else ""
        lines.append(f"🔄 چرخش نهنگ از سیگنال <code>{_esc(flip_from)}</code>{opp_txt}")
    lines.extend([
        CARD_SEP,
        f"{_symbol_icon(symbol)} <b>{_esc(symbol)}</b>",
        _live_price_line(symbol),
        f"{dir_icon} <b>DIRECTION: {direction}</b>",
    ])
    if clock:
        lines.append(f"🕒 Tehran time: {clock}")
    lines.append(f"👥 والت‌های هم‌جهت: <b>{wallets}</b>")
    if notional > 0:
        lines.append(f"💰 حجم معاملات: <b>{_esc(_fmt_usd(notional))}</b>")

    lines.extend([CARD_SEP, "⚡ <b>ENTRY ZONE</b>"])
    if status_fa:
        drift_note = ""
        try:
            if drift_pct is not None:
                dv = float(drift_pct)
                sign = "+" if dv > 0 else ""
                drift_note = f" ({sign}{dv:.1f}٪)"
        except (TypeError, ValueError):
            drift_note = ""
        lines.append(f"• <b>وضعیت:</b> <b>{_esc(status_fa)}{_esc(drift_note)}</b>")
    if e2 > 0:
        w1 = int(weights[0]) if len(weights) >= 2 else 50
        w2 = int(weights[1]) if len(weights) >= 2 else 50
        e1_tag = f"لایو · {w1}٪" if live_anchored else f"{w1}٪"
        e2_src = str(meta.get("aggregate_entry_2_source") or "").upper()
        if e2_src == "WALLET_EXTREME":
            e2_tag = f"{'کف' if is_long else 'سقف'} والت‌ها · {w2}٪"
        elif e2_src == "WALLET_IN_BAND":
            e2_tag = f"ورود والت داخل محدوده · {w2}٪"
        else:
            e2_tag = f"پولبک امن · {w2}٪"
        live_icon = "⚡️" if live_anchored else "🔹"
        lines.append(f"{live_icon} <b>پله اول ({_esc(e1_tag)}):</b> <code>{_esc(_fmt_price(e1))}</code>")
        lines.append(f"🔹 <b>پله دوم ({_esc(e2_tag)}):</b> <code>{_esc(_fmt_price(e2))}</code>")
        lines.append(
            f"🎯 <b>محدوده والت‌ها:</b> <code>{_esc(_fmt_price(low))}</code> – "
            f"<code>{_esc(_fmt_price(high))}</code>")
    else:
        lines.append(
            f"⚡️ <b>پله اول:</b> <code>{_esc(_fmt_price(entry))}</code>")
        lines.append(
            f"🎯 <b>محدوده والت‌ها:</b> <code>{_esc(_fmt_price(low))}</code> – "
            f"<code>{_esc(_fmt_price(high))}</code>")
    lines.append(f"⏱ <b>تایم‌فریم:</b> <b>{_esc(timeframe or '4H')}</b> ({style_fa})")
    lines.append(f"🧩 <b>الگو:</b> <b>{_esc(pattern_display)}</b>")

    stop_extra = ""
    if e1 > 0 and stop > 0:
        spct = float(abs(e1 - stop) / e1 * Decimal("100"))
        ssrc = str(stop_meta.get("source") or "").upper()
        if ssrc in {"STRUCTURAL_SWING_CORE", "STRUCTURAL_SWING_TOL", "STRUCTURAL_MINOR_SWING"}:
            swing_fa = "کف ساختاری" if is_long else "سقف ساختاری"
            stop_extra = f" ({spct:.2f}٪ · پشت {swing_fa} {timeframe})"
        elif ssrc == "STRUCTURAL_BAND_CLAMPED":
            stop_extra = f" ({spct:.2f}٪ · سقف مجاز ریسک {timeframe})"
        elif ssrc == "DETECTOR_ALBROX":
            stop_extra = f" ({spct:.2f}٪ · ساختار ALBROX {timeframe})"
        else:
            stop_extra = f" ({spct:.2f}٪)"
    lines.extend([
        CARD_SEP,
        "🛑 <b>STOP LOSS</b>",
        f"• <b>حد ضرر اولیه:</b> <code>{_esc(_fmt_price(stop))}</code>{_esc(stop_extra)}",
        CARD_SEP,
        "🎯 <b>TAKE PROFIT</b>",
    ])
    for i, target in enumerate(targets[:3], start=1):
        medal = _TP_MEDAL.get(i, "🎯")
        wt = int(round(exit_weights[i - 1])) if (i - 1) < len(exit_weights) else (50 if i == 1 else 25)
        parts: list[str] = []
        src = tp_sources[i - 1] if (i - 1) < len(tp_sources) and isinstance(tp_sources[i - 1], Mapping) else None
        if src and src.get("pct") is not None:
            parts.append(f"+{float(src['pct']):.1f}%")
            lbl = str(src.get("label") or "").strip()
            if src.get("is_zone") and lbl and not _PERSIAN_CHAR_RE.search(lbl):
                parts.append(lbl)
        elif e1 > 0 and meta.get("smart_money_aggregate"):
            pct_v = float(abs(target - e1) / e1 * Decimal("100"))
            parts.append(f"+{pct_v:.1f}%")
        parts.append(f"{wt}%")
        lines.append(
            f"{medal} <b>TP{i}:</b> <code>{_esc(_fmt_price(target))}</code> "
            f"({_esc(' · '.join(parts))})")

    mm = _resolve_trade_mm(trade)
    if mm:
        acct_txt = f"{int(round(float(mm.get('account') or DEFAULT_MM_ACCOUNT_USD))):,}"
        mode_fa = "کراس" if str(mm.get("margin_mode") or "CROSS").upper() == "CROSS" else "ایزوله"
        base_coin = str(trade.get("asset") or "").strip().upper() or (
            symbol[:-4] if symbol.endswith("USDT") and len(symbol) > 4 else symbol)
        qty_val = float(mm.get("quantity") or 0.0)
        if qty_val <= 0 and float(e1) > 0:
            qty_val = float(mm["position_size"]) / float(e1)
        qty_part = f" | مقدار: <b>{_fmt_qty(qty_val)} {_esc(base_coin)}</b>" if qty_val > 0 else ""
        lines.extend([
            CARD_SEP,
            f"💼 <b>مدیریت سرمایه (مبنای {acct_txt} دلار)</b>",
            f"• حالت: <b>{mode_fa}</b> | مارجین: <b>${mm['margin']:.2f}</b> ({mm['margin_pct']:.1f}٪ حساب)",
        ])
        if e2 > 0 and float(mm.get("margin_e2") or 0) > 0:
            lines.append(
                f"• تقسیم پله‌ها: پله ۱: <b>${mm['margin_e1']:.2f}</b> | "
                f"پله ۲: <b>${mm['margin_e2']:.2f}</b>")
        lines.append(
            f"• اهرم: <b>{mm['leverage']}x</b> | حجم کل: <b>${mm['position_size']:,.0f}</b>{qty_part}")
        lines.append(
            f"• ریسک استاپ: <b>{mm['risk_pct']:.2f}٪ (${mm['max_loss_with_cost']:.2f})</b> | "
            f"کارمزد تخمینی: <b>${mm['estimated_roundtrip_cost']:.2f}</b>")
        if mm.get("tp1_profit_gross") or mm.get("total_profit_net"):
            lines.append(
                f"• سود هدف اول: <b>{_fmt_signed_usd(float(mm['tp1_profit_gross']))}</b> | "
                f"خالص تا هدف سوم: <b>{_fmt_signed_usd(float(mm['total_profit_net']))}</b>")

    if trailing_on and is_v3:
        mon_tf = str(meta.get("aggregate_reversal_monitor_tf") or _REV_TF_MAP_FA.get(tf_low, "15m")).upper()
        lines.extend([
            CARD_SEP,
            "🔒 <b>قانون مدیریت و خروج</b>",
            "• در هدف اول ۵۰٪ بسته و استاپ سربه‌سر (۰٫۲۰٪) می‌شود؛ پله دوم پرنشده لغو می‌شود.",
            f"• پیش از هدف دوم با کندل برگشتی ({mon_tf}) باقی‌مانده خارج می‌شود؛ در هدف دوم استاپ روی هدف اول.",
        ])
    elif not trailing_on:
        lines.extend([
            CARD_SEP,
            "🔒 <b>مدیریت استاپ:</b> استاپ اولیه بدون تغییر (تریلینگ استاپ غیرفعال است).",
        ])
    lines.append(CARD_SEP)
    if code:
        lines.append(f"🆔 <code>{_esc(code)}</code>")
    lines.append("⚡ <b>VIVA-MON-SIGNALS</b>")
    return bold_line_labels("\n".join(lines))


def format_tp_hit_fa(trade: Mapping, *, tp_label: str, price,
                     trailing_stop_enabled: bool = True,
                     e2_canceled: bool | None = None,
                     e2_filled: bool | None = None,
                     hit_time_ms: int = 0) -> str:
    """Reply when TP1 or TP2 is reached (paired with a chart in details)."""
    market = str(trade.get("market") or "PERP")
    symbol = public_symbol(str(trade.get("asset") or ""), market)
    direction = str(trade.get("direction") or "").upper()
    dir_icon = "📈" if direction == "LONG" else "📉"
    code = trade_public_code(trade)
    timeframe = str(trade.get("trigger_timeframe") or "").upper()
    tier_label = cohort_tier_label(trade.get("tier_counts"))
    ladder = trade.get("ladder") if isinstance(trade.get("ladder"), Mapping) else {}
    cand_snap = trade.get("candidate") if isinstance(trade.get("candidate"), Mapping) else {}
    meta = cand_snap.get("metadata") if isinstance(cand_snap.get("metadata"), Mapping) else {}
    tp_code = str(tp_label or "TP1").upper()
    tp_num = 2 if tp_code.endswith("2") else (3 if tp_code.endswith("3") else 1)

    targets = [decimal_value(t) for t in (ladder.get("targets") or trade.get("targets") or ())]
    weights = [float(w) for w in (ladder.get("weights") or (50.0, 25.0, 25.0))]
    if len(weights) < 3:
        weights = [50.0, 25.0, 25.0]
    leg_weight = float(weights[tp_num - 1]) if tp_num - 1 < len(weights) else 50.0
    rem_weight = max(0.0, 100.0 - sum(weights[:tp_num]))

    p_hit = float(decimal_value(price))
    eff_entry = float(decimal_value(
        ladder.get("effective_entry") or meta.get("aggregate_entry_1")
        or ladder.get("entry") or trade.get("planned_entry")))
    move_pct = 0.0
    if eff_entry > 0 and p_hit > 0:
        move_pct = ((p_hit - eff_entry) / eff_entry * 100.0) if direction == "LONG" else ((eff_entry - p_hit) / eff_entry * 100.0)

    was_e2_filled = bool(ladder.get("e2_filled")) if e2_filled is None else bool(e2_filled)
    was_e2_canceled = bool(ladder.get("e2_canceled")) if e2_canceled is None else bool(e2_canceled)
    has_e2 = float(decimal_value(meta.get("aggregate_entry_2") or ladder.get("entry_2") or 0)) > 0
    fill_frac = float(ladder.get("filled_weight_frac") or 1.0)
    if fill_frac <= 0 or fill_frac > 1.0:
        fill_frac = 1.0

    orig_sl = float(decimal_value(ladder.get("original_sl") or trade.get("stop_price")))
    curr_sl = float(decimal_value(ladder.get("current_sl") or orig_sl))
    trail_stops = [float(decimal_value(x)) for x in (ladder.get("trail_stops") or ())]
    sl_moved = trailing_stop_enabled and curr_sl > 0 and orig_sl > 0 and abs(curr_sl - orig_sl) > max(eff_entry, 1.0) * 1e-6
    clock = _tehran_clock(int(hit_time_ms or 0))

    lines = [f"🎯 <b>VIVA-HYPERMONEY-SIGNALS · {_esc(tp_code)} HIT</b>"]
    if tier_label:
        lines.append(f"{_TIER_BADGE_EMOJI.get(tier_label, '🏅')} <b>{_esc(tier_label)}</b>")
    tf_suffix = f" · {_esc(timeframe)}" if timeframe else ""
    lines.extend([
        CARD_SEP,
        f"{_symbol_icon(symbol)} <b>{_esc(symbol)}</b>",
        f"{dir_icon} <b>DIRECTION: {direction}{tf_suffix}</b>",
    ])
    if clock:
        lines.append(f"🕒 Tehran time: {clock}")

    if targets:
        lines.extend([CARD_SEP, "🎯 <b>TAKE PROFIT</b>"])
        lines.extend(_tp_status_tree(targets, weights, tp_num, closed=False))

    mm = _resolve_trade_mm(trade)
    move_part = f" (<b>{_fmt_signed_pct(move_pct)}</b>)" if move_pct != 0 else ""
    lines.extend([
        CARD_SEP,
        "📊 <b>جزئیات این پله (مبنای 1,000 دلار)</b>",
        f"• قیمت هدف: <code>{_esc(_fmt_price(price))}</code>{move_part}",
        f"• حجم بسته‌شده: <b>{leg_weight:.0f}٪</b> | باقی‌مانده: <b>{rem_weight:.0f}٪</b>",
    ])
    if mm:
        active_notional = float(mm["position_size"]) * fill_frac
        active_margin = float(mm["margin"]) * fill_frac
        lev = int(mm["leverage"])
        mode_fa = "کراس" if str(mm.get("margin_mode") or "CROSS").upper() == "CROSS" else "ایزوله"
        base_coin = str(trade.get("asset") or "").strip().upper() or (
            symbol[:-4] if symbol.endswith("USDT") and len(symbol) > 4 else symbol)
        active_qty = (active_notional / eff_entry) if eff_entry > 0 else 0.0
        closed_qty = active_qty * (leg_weight / 100.0)
        if active_qty > 0 and p_hit > 0:
            px_diff = (p_hit - eff_entry) if direction == "LONG" else (eff_entry - p_hit)
            leg_gross = closed_qty * px_diff
        else:
            leg_gross = active_notional * (move_pct / 100.0) * (leg_weight / 100.0)
        leg_margin_roi = (leg_gross / active_margin * 100.0) if active_margin > 0 else 0.0
        lines.append(
            f"• سود ناخالص این پله: <b>{_fmt_signed_usd(leg_gross)}</b> "
            f"(روی مارجین: <b>{_fmt_signed_pct(leg_margin_roi)}</b>)")
        if active_qty > 0:
            lines.append(
                f"• مقدار بسته‌شده: <b>{_fmt_qty(closed_qty)} {_esc(base_coin)}</b> "
                f"(از {_fmt_qty(active_qty)} {_esc(base_coin)} فعال)")
        lines.append(
            f"• مارجین فعال: <b>${active_margin:.2f}</b> ({mode_fa}) | اهرم: <b>{lev}x</b> | "
            f"حجم: <b>${active_notional:,.0f}</b>")
    else:
        lines.append(f"• ورود موثر: <code>{_esc(_fmt_price(eff_entry))}</code>")

    lines.extend([CARD_SEP, "🔒 <b>مدیریت ریسک و استاپ جدید</b>"])
    if sl_moved:
        sl_desc = ("سربه‌سر مثبت ۰٫۲۰٪ · پوشش کارمزد"
                   if tp_num == 1 else "انتقال روی هدف اول · قفل سود")
        lines.append(f"• استاپ جدید (تریلینگ): <code>{_esc(_fmt_price(curr_sl))}</code> ({sl_desc})")
    elif not trailing_stop_enabled or (trail_stops and abs(trail_stops[0] - orig_sl) <= max(eff_entry, 1.0) * 1e-6):
        lines.append("• استاپ اولیه بدون تغییر (تریلینگ استاپ غیرفعال است).")
    else:
        lines.append(f"• استاپ فعلی: <code>{_esc(_fmt_price(curr_sl))}</code>")
    if has_e2 and tp_num == 1:
        if was_e2_filled:
            lines.append(f"• وضعیت پله دوم: پر شد — میانگین ورود: <code>{_esc(_fmt_price(eff_entry))}</code>")
        elif was_e2_canceled:
            lines.append(f"• وضعیت پله دوم: پر نشده و سفارش آن لغو شد (محاسبه روی {fill_frac * 100:.0f}٪ حجم).")
    if tp_num == 1 and str(ladder.get("schema") or "") == "SM_SD_LADDER_V3":
        mon_tf = str(ladder.get("reversal_monitor_tf") or _REV_TF_MAP_FA.get(timeframe.lower(), "15m")).upper()
        lines.append(f"• پایش کندل برگشتی ({mon_tf}) تا پیش از هدف دوم فعال شد.")

    lines.append(CARD_SEP)
    if code:
        lines.append(f"🆔 <code>{_esc(code)}</code>")
    lines.append("⚡ <b>VIVA-MON-SIGNALS</b>")
    return bold_line_labels("\n".join(lines))


def format_exit_fa(trade: Mapping, *, reason: str, price=None,
                   wallet_count: int = 0, hit_tps: int = 0,
                   pattern_fa: str = "", pattern_code: str = "",
                   monitor_tf: str = "", exit_time_ms: int = 0,
                   exit_detail: str = "") -> str:
    """Final exit reply posted once to VIVA-MON-SIGNALS (with chart in details)."""
    market = str(trade.get("market") or "PERP")
    symbol = public_symbol(str(trade.get("asset") or ""), market)
    direction = str(trade.get("direction") or "").upper()
    dir_icon = "📈" if direction == "LONG" else "📉"
    code = trade_public_code(trade)
    timeframe = str(trade.get("trigger_timeframe") or "").upper()
    tier_label = cohort_tier_label(trade.get("tier_counts"))
    ladder = trade.get("ladder") if isinstance(trade.get("ladder"), Mapping) else {}
    cand_snap = trade.get("candidate") if isinstance(trade.get("candidate"), Mapping) else {}
    meta = cand_snap.get("metadata") if isinstance(cand_snap.get("metadata"), Mapping) else {}
    rc = str(reason or "").upper()

    pat_fa = str(pattern_fa or ladder.get("exit_pattern_fa") or "").strip()
    pat_en = str(pattern_code or ladder.get("exit_pattern") or "").strip()
    mon = str(monitor_tf or ladder.get("exit_monitor_tf") or "").upper()

    headers = {
        "TP3": "🏁 <b>VIVA-HYPERMONEY-SIGNALS · TP3 HIT</b>",
        "LADDER_COMPLETE": "🏁 <b>VIVA-HYPERMONEY-SIGNALS · COMPLETED</b>",
        "TRAIL_STOP": "🔐 <b>VIVA-HYPERMONEY-SIGNALS · TRAIL EXIT</b>",
        "CANDLE_REVERSAL": "🕯 <b>VIVA-HYPERMONEY-SIGNALS · REVERSAL EXIT</b>",
        "WALLET_EXIT": "👥 <b>VIVA-HYPERMONEY-SIGNALS · WALLET EXIT</b>",
        "WHALE_EXIT": "🐋 <b>VIVA-HYPERMONEY-SIGNALS · WHALE EXIT</b>",
        "WHALE_FLIP": "🔄 <b>VIVA-HYPERMONEY-SIGNALS · WHALE FLIP</b>",
        "STOP": "🛑 <b>VIVA-HYPERMONEY-SIGNALS · SL HIT</b>",
    }
    why_map = {
        "WALLET_EXIT": "خروج والت عضو aggregate",
        "WHALE_EXIT": "خروج نهنگ بزرگ (بیش از 3 میلیون دلار)",
        "WHALE_FLIP": "چرخش نهنگ‌ها (ورود سنگین خلاف جهت و خروج هم‌زمان)",
        "STOP": "برخورد به استاپ اولیه",
        "TRAIL_STOP": "برخورد به استاپ متحرک (حفظ سود)",
        "CANDLE_REVERSAL": "الگوی کندلی برگشتی معتبر پس از هدف اول",
        "TP3": "تکمیل هدف سوم (TP3)",
        "LADDER_COMPLETE": "تکمیل نردبان اهداف",
    }
    why = why_map.get(rc, str(reason or "خروج"))
    detail_txt = str(exit_detail or ladder.get("exit_detail") or "").strip()
    if detail_txt and rc in {"WALLET_EXIT", "WHALE_EXIT", "WHALE_FLIP"}:
        why = f"{why} — {detail_txt}"
    if rc == "CANDLE_REVERSAL" and (pat_fa or pat_en):
        pat_txt = f"{pat_fa} ({pat_en})" if (pat_fa and pat_en) else (pat_fa or pat_en)
        why = f"الگوی {pat_txt}" + (f" در تایم {mon}" if mon else "")

    targets = [decimal_value(t) for t in (ladder.get("targets") or trade.get("targets") or ())]
    weights = [float(w) for w in (ladder.get("weights") or (50.0, 25.0, 25.0))]
    if len(weights) < 3:
        weights = [50.0, 25.0, 25.0]
    hits = max(0, min(3, int(hit_tps)))
    clock = _tehran_clock(int(exit_time_ms or trade.get("exit_time_ms") or 0))

    lines = [headers.get(rc, "🔚 <b>VIVA-HYPERMONEY-SIGNALS · CLOSED</b>")]
    if tier_label:
        lines.append(f"{_TIER_BADGE_EMOJI.get(tier_label, '🏅')} <b>{_esc(tier_label)}</b>")
    tf_suffix = f" · {_esc(timeframe)}" if timeframe else ""
    lines.extend([
        CARD_SEP,
        f"{_symbol_icon(symbol)} <b>{_esc(symbol)}</b>",
        f"{dir_icon} <b>DIRECTION: {direction}{tf_suffix}</b>",
    ])
    if clock:
        lines.append(f"🕒 Tehran time: {clock}")

    lines.extend([CARD_SEP, "📋 <b>خلاصه خروج</b>", f"• علت خروج: <b>{_esc(why)}</b>"])
    if rc == "WHALE_FLIP":
        lines.append("• وضعیت جهت جدید: ورود معامله در جهت مخالف در حال ارسال است.")
    p_exit = 0.0
    if price is not None and str(price).strip() != "":
        p_val = decimal_value(price)
        if p_val > 0:
            p_exit = float(p_val)
            lines.append(f"• قیمت بسته‌شدن: <code>{_esc(_fmt_price(p_val))}</code>")
    lines.append(
        f"• تارگت‌های خورده: <b>{hits} از {max(1, min(3, len(targets) or 3))}</b> | "
        f"والت‌های aggregate: <b>{int(wallet_count)}</b>")

    if targets:
        lines.extend([CARD_SEP, "🎯 <b>TAKE PROFIT</b>"])
        lines.extend(_tp_status_tree(targets, weights, hits, closed=True))

    mm = _resolve_trade_mm(trade)
    eff_entry = float(decimal_value(
        ladder.get("effective_entry") or meta.get("aggregate_entry_1")
        or ladder.get("entry") or trade.get("planned_entry")))
    if mm and eff_entry > 0:
        fill_frac = float(ladder.get("filled_weight_frac") or 1.0)
        if fill_frac <= 0 or fill_frac > 1.0:
            fill_frac = 1.0
        active_notional = float(mm["position_size"]) * fill_frac
        active_margin = float(mm["margin"]) * fill_frac
        active_qty = active_notional / eff_entry
        lev = int(mm["leverage"])
        mode_fa = "کراس" if str(mm.get("margin_mode") or "CROSS").upper() == "CROSS" else "ایزوله"
        base_coin = str(trade.get("asset") or "").strip().upper() or (
            symbol[:-4] if symbol.endswith("USDT") and len(symbol) > 4 else symbol)
        rt_cost = float(mm.get("estimated_roundtrip_cost") or 0.0) * fill_frac
        gross_usd = 0.0
        for i in range(hits):
            if i < len(targets) and float(targets[i]) > 0:
                diff = (float(targets[i]) - eff_entry) if direction == "LONG" else (eff_entry - float(targets[i]))
                w = float(weights[i]) if i < len(weights) else 0.0
                gross_usd += active_qty * diff * (w / 100.0)
        rem_w = max(0.0, 100.0 - sum(float(weights[i]) for i in range(hits) if i < len(weights)))
        if rem_w > 1e-6 and p_exit > 0:
            diff_rem = (p_exit - eff_entry) if direction == "LONG" else (eff_entry - p_exit)
            gross_usd += active_qty * diff_rem * (rem_w / 100.0)
        net_usd = gross_usd - rt_cost
        margin_roi = (net_usd / active_margin * 100.0) if active_margin > 0 else 0.0
        acct = float(mm.get("account") or DEFAULT_MM_ACCOUNT_USD)
        acct_roi = (net_usd / acct * 100.0) if acct > 0 else 0.0
        lines.extend([
            CARD_SEP,
            "💼 <b>نتیجه مدیریت سرمایه (مبنای 1,000 دلار)</b>",
            f"• سود/ضرر خالص نهایی: <b>{_fmt_signed_usd(net_usd)}</b> (کارمزد: ${rt_cost:.2f})",
            f"• بازده روی مارجین: <b>{_fmt_signed_pct(margin_roi)}</b> | کل حساب: <b>{_fmt_signed_pct(acct_roi)}</b>",
            f"• مقدار فعال: <b>{_fmt_qty(active_qty)} {_esc(base_coin)}</b> | حالت: <b>{mode_fa}</b>",
            f"• مارجین فعال: <b>${active_margin:.2f}</b> | اهرم: <b>{lev}x</b> | حجم: <b>${active_notional:,.0f}</b>",
        ])

    lines.append(CARD_SEP)
    if code:
        lines.append(f"🆔 <code>{_esc(code)}</code>")
    lines.append("⚡ <b>VIVA-MON-SIGNALS</b>")
    return bold_line_labels("\n".join(lines))


def format_chart_caption(text: str, *, limit: int = 1024) -> str:
    """Convert HTML Telegram message text to a plain sendPhoto caption <= 1024 chars.

    Prefers trimming on a newline boundary and preserves the trailing
    ``🆔 VIVA-HYMY-...`` / ``⚡ VIVA-MON-SIGNALS`` footer when present.
    """
    plain = html.unescape(_HTML_TAG_RE.sub("", str(text or ""))).strip()
    cap = max(1, int(limit))
    if len(plain) <= cap:
        return plain
    footer_lines: list[str] = []
    raw_lines = plain.splitlines()
    if len(raw_lines) >= 2 and raw_lines[-1].strip().startswith("⚡ VIVA-MON-SIGNALS"):
        footer_lines.insert(0, raw_lines.pop().strip())
        if raw_lines and raw_lines[-1].strip().startswith(
                ("🆔 VIVA-HYMY-", "🆔 VIVA-VSM-F", "🆔 VIVA-VSMS-P", "🆔 <code>VIVA-")):
            footer_lines.insert(0, raw_lines.pop().strip())
        if raw_lines and set(raw_lines[-1].strip()) == {"━"}:
            raw_lines.pop()
    footer = ("\n…\n" + CARD_SEP + "\n" + "\n".join(footer_lines)) if footer_lines else ""
    if footer and len(footer) < cap - 80:
        body = "\n".join(raw_lines)
        budget = cap - len(footer)
        cut = body[:budget]
        nl = cut.rfind("\n")
        if nl >= int(budget * 0.5):
            cut = cut[:nl]
        return cut.rstrip() + footer
    cut = plain[:cap - 1]
    nl = cut.rfind("\n")
    if nl >= int(cap * 0.55):
        cut = cut[:nl]
    return cut.rstrip() + "…"
