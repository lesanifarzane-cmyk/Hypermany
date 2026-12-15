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
from decimal import Decimal
from typing import Iterable, Mapping

from smart_money.models import PositionEvent, PositionState, decimal_value
from smart_money.tiers import DIAMOND, GOLD, SILVER, TIER_LABEL_FA

MIN_COHORT_WALLETS = 3
ACTIVITY_WINDOW_MS = 2 * 60 * 60 * 1000
OPPOSITE_MOVE_THRESHOLD = Decimal("0.03")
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

    @property
    def wallet_count(self) -> int:
        return len(self.wallets)

    @property
    def position_count(self) -> int:
        return len(self.position_ids)

    def tier_counts_dict(self) -> dict[str, int]:
        return {tier: int(count) for tier, count in self.tier_counts if int(count) > 0}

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


def open_cohorts(
    positions: Iterable[PositionState], *,
    selected_wallets: Iterable[str] | None = None,
    wallet_tiers: Mapping[str, str] | None = None,
    minimum_wallets: int = MIN_COHORT_WALLETS,
    market: str = "",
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
    allowed = (None if selected_wallets is None else
               {str(wallet).strip().lower() for wallet in selected_wallets})
    tier_map = {str(w).strip().lower(): str(t).strip().upper()
                for w, t in (wallet_tiers or {}).items() if t}
    market_filter = str(market or "").strip().upper()
    grouped: dict[tuple[str, str, str], dict[str, PositionState]] = defaultdict(dict)
    for position in positions or ():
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
        total_notional = sum((_notional_of(position) for _, position in ordered),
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
            average_entry=average, tier_counts=tier_counts))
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
) -> list[dict]:
    """Summarize distinct position starts and current open counts by symbol/market.

    ``INCREASE`` fills do not create new position counts.  ``REVERSE`` counts as
    a new position on its new side. When ``wallet_tiers`` is provided, each row
    also carries ``gold_long_wallets``, ``gold_short_wallets``, and
    ``total_gold_wallets`` (counting ``GOLD`` and ``DIAMOND`` wallets).
    """
    allowed = (None if allowed_wallets is None else
               {str(w).strip().lower() for w in allowed_wallets})
    tier_map = {str(w).strip().lower(): str(t).strip().upper()
                for w, t in (wallet_tiers or {}).items() if t}
    gold_set = {w for w, t in tier_map.items() if t in (GOLD, DIAMOND)}
    total_gold = len(gold_set)

    grouped: dict[tuple[str, str], dict[str, dict[str, set]]] = defaultdict(
        lambda: {"LONG": {"wallets": set(), "positions": set()},
                 "SHORT": {"wallets": set(), "positions": set()}})
    seen_events: set[str] = set()
    for event in events or ():
        when = int(getattr(event, "event_time_ms", 0) or 0)
        if when < int(start_ms) or when >= int(end_ms) or not entry_event(event):
            continue
        event_id = str(getattr(event, "event_id", "") or "")
        if event_id:
            if event_id in seen_events:
                continue
            seen_events.add(event_id)
        asset = str(getattr(event, "asset", "") or "").strip()
        market = str(getattr(event, "market", "PERP") or "PERP").upper()
        side = direction_of_size(getattr(event, "new_size", 0))
        wallet = str(getattr(event, "wallet", "") or "").strip().lower()
        position_id = str(getattr(event, "position_id", "") or "")
        if not asset or not wallet or side not in {"LONG", "SHORT"}:
            continue
        if allowed is not None and wallet not in allowed:
            continue
        identity = position_id or f"{wallet}:{when}"
        bucket = grouped[(asset, market)][side]
        bucket["wallets"].add(wallet)
        bucket["positions"].add((wallet, identity))

    open_grouped: dict[tuple[str, str], dict[str, dict[str, set]]] = defaultdict(
        lambda: {"LONG": {"wallets": set(), "positions": set(), "gold": set()},
                 "SHORT": {"wallets": set(), "positions": set(), "gold": set()}})
    for position in open_positions or ():
        if not getattr(position, "is_open", False):
            continue
        asset = str(getattr(position, "asset", "") or "").strip()
        market = str(getattr(position, "market", "PERP") or "PERP").upper()
        wallet = str(getattr(position, "wallet", "") or "").strip().lower()
        side = direction_of_size(getattr(position, "signed_size", 0))
        if not asset or not wallet or side not in {"LONG", "SHORT"}:
            continue
        if allowed is not None and wallet not in allowed:
            continue
        identity = str(getattr(position, "position_id", "") or
                       f"{wallet}:{getattr(position, 'opened_at_ms', 0)}")
        bucket = open_grouped[(asset, market)][side]
        bucket["wallets"].add(wallet)
        bucket["positions"].add((wallet, identity))
        if wallet in gold_set:
            bucket["gold"].add(wallet)

    keys = sorted(set(grouped) | set(open_grouped))
    rows = []
    for asset, market in keys:
        sides = grouped[(asset, market)]
        open_sides = open_grouped[(asset, market)]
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
            "gold_long_wallets": len(open_sides["LONG"]["gold"]),
            "gold_short_wallets": len(open_sides["SHORT"]["gold"]),
            "total_gold_wallets": total_gold,
        })
    return rows


def public_symbol(asset: str, market: str = "PERP") -> str:
    name = str(asset or "").strip().replace("_", "").upper()
    if str(market or "PERP").upper() == "SPOT":
        return f"[SPOT] {name}"
    return name if name.endswith("USDT") else f"{name}USDT"


def _tier_summary_fa(tier_counts: Mapping | None) -> str:
    if not isinstance(tier_counts, Mapping):
        return ""
    parts = []
    for tier in _TIER_ORDER:
        count = int(tier_counts.get(tier) or 0)
        if count > 0:
            label = TIER_LABEL_FA.get(tier, tier)
            parts.append(f"{tier} ({label}) ×{count}")
    return " · ".join(parts)


def format_symbol_activity_fa(row: Mapping, *, window_label: str,
                              trade_id: str = "") -> str:
    """Two-hour cumulative continuation reply for an already-confirmed symbol."""
    symbol = public_symbol(str(row.get("asset") or ""),
                           str(row.get("market") or "PERP"))
    direction = str(row.get("direction") or "").upper()
    side_fa = "لانگ" if direction == "LONG" else ("شورت" if direction == "SHORT" else "")
    wallet_count = int(row.get("wallet_count") or row.get("long_wallets")
                       or row.get("short_wallets") or 0)
    notional = decimal_value(row.get("total_notional_usd"))
    avg_entry = decimal_value(row.get("average_entry"))
    vol_part = f" با حجم تجمعی <b>{_esc(_fmt_usd(notional))}</b>" if notional > 0 else ""
    avg_part = f" و میانگین قیمت <b>{_esc(_fmt_price(avg_entry))}</b>" if avg_entry > 0 else ""
    lines = [
        f"➕ <b>ورود تجمعی ۲ ساعته</b> ({_esc(window_label)})",
        (f"تعداد <b>{wallet_count}</b> والت{vol_part}{avg_part} "
         f"وارد پوزیشن <b>{_esc(side_fa)}</b> در نماد <b>{_esc(symbol)}</b> شدند."),
    ]
    if trade_id:
        lines.append(f"🆔 <code>{_esc(trade_id)}</code>")
    return "\n".join(lines)


def format_global_activity_fa(rows: Iterable[Mapping], *, window_label: str,
                              total_gold_wallets: int = 0) -> str:
    """Two-hour unified activity + gold-tier summary for VIVASMC-Chanel."""
    rows = list(rows or ())
    heading = f"📊 فعالیت والت‌های تحت‌نظر در ۲ ساعت گذشته ({window_label})"
    if not rows:
        return heading + "\nدر این بازه فعالیتی ثبت نشد."
    lines = [heading, ""]
    for row in rows:
        symbol = public_symbol(str(row.get("asset") or ""),
                               str(row.get("market") or "PERP"))
        l_open = int(row.get("long_open_positions", row.get("long_positions", 0)) or 0)
        s_open = int(row.get("short_open_positions", row.get("short_positions", 0)) or 0)
        total_open = l_open + s_open
        l_new = int(row.get("long_positions") or 0)
        s_new = int(row.get("short_positions") or 0)
        line = (f"• نماد {symbol}: از مجموع {total_open} پوزیشن والت‌ها — "
                f"{l_open} لانگ / {s_open} شورت "
                f"| ورود تازه: {l_new} لانگ، {s_new} شورت")
        row_gold_total = int(row.get("total_gold_wallets") or total_gold_wallets or 0)
        if row_gold_total > 0:
            g_long = int(row.get("gold_long_wallets") or 0)
            g_short = int(row.get("gold_short_wallets") or 0)
            if g_long > 0 or g_short > 0:
                line += (f" | طلایی‌ها: لانگ {g_long} از {row_gold_total} "
                         f"/ شورت {g_short} از {row_gold_total}")
        lines.append(line)
    return "\n".join(lines)


def format_aggregate_trade_fa(trade: Mapping) -> str:
    """Initial confirmed aggregate signal posted once to VIVA-MON-SIGNALS."""
    symbol = public_symbol(str(trade.get("asset") or ""),
                           str(trade.get("market") or "PERP"))
    direction = str(trade.get("direction") or "").upper()
    side_fa = "لانگ 🟢" if direction == "LONG" else "شورت 🔴"
    low = decimal_value(trade.get("entry_low"))
    high = decimal_value(trade.get("entry_high"))
    entry = decimal_value(trade.get("planned_entry"))
    stop = decimal_value(trade.get("stop_price"))
    notional = decimal_value(trade.get("total_notional_usd"))
    targets = [decimal_value(value) for value in trade.get("targets") or ()]
    timeframe = str(trade.get("trigger_timeframe") or "").upper()
    pattern = str(trade.get("pattern_name") or trade.get("setup_name") or "ALBROX")
    wallets = len({str(w).lower() for w in trade.get("wallets") or ()})
    trade_id = str(trade.get("trade_id") or "")
    tier_text = _tier_summary_fa(trade.get("tier_counts"))

    lines = [
        f"✅ <b>Smart Money · ALBROX | {_esc(symbol)} | {side_fa}</b>",
    ]
    if tier_text:
        lines.append(f"🏅 سطوح: <b>{_esc(tier_text)}</b>")
    vol_part = f" | حجم تجمعی: <b>{_esc(_fmt_usd(notional))}</b>" if notional > 0 else ""
    lines.append(f"👥 والت‌های هم‌جهتِ باز: <b>{wallets}</b>{vol_part}")
    lines.append(
        f"🎯 بازهٔ ورود: <code>{_esc(_fmt_price(low))}</code> – "
        f"<code>{_esc(_fmt_price(high))}</code> | "
        f"میانگین ورود: <b>{_esc(_fmt_price(entry))}</b>")
    lines.append(
        f"📐 تایم‌فریم: <b>{_esc(timeframe)}</b> | الگو: <b>{_esc(pattern)}</b>")
    lines.append(f"🛑 استاپ اولیه: <code>{_esc(_fmt_price(stop))}</code>")
    lines.extend(
        f"🎯 TP{i}: <code>{_esc(_fmt_price(target))}</code>"
        for i, target in enumerate(targets[:3], start=1))
    if trade_id:
        lines.append(f"🆔 <code>{_esc(trade_id)}</code>")
    return "\n".join(lines)


def format_tp_hit_fa(trade: Mapping, *, tp_label: str, price,
                     trailing_stop_enabled: bool = False) -> str:
    """Lightweight text-only reply when TP1 or TP2 is reached."""
    symbol = public_symbol(str(trade.get("asset") or ""),
                           str(trade.get("market") or "PERP"))
    direction = str(trade.get("direction") or "").upper()
    side_fa = "لانگ" if direction == "LONG" else "شورت"
    trade_id = str(trade.get("trade_id") or "")
    stop_note = ("" if trailing_stop_enabled
                 else "\nاستاپ اولیه بدون تغییر (تریلینگ استاپ غیرفعال است).")
    lines = [
        f"🎯 <b>{_esc(tp_label)} فعال شد | {_esc(symbol)} | {_esc(side_fa)}</b>",
        f"قیمت هدف: <code>{_esc(_fmt_price(price))}</code>{stop_note}",
    ]
    if trade_id:
        lines.append(f"🆔 <code>{_esc(trade_id)}</code>")
    return "\n".join(lines)


def format_exit_fa(trade: Mapping, *, reason: str, price=None,
                   wallet_count: int = 0, hit_tps: int = 0) -> str:
    """Final exit reply posted once to VIVA-MON-SIGNALS (with chart in details)."""
    symbol = public_symbol(str(trade.get("asset") or ""),
                           str(trade.get("market") or "PERP"))
    direction = str(trade.get("direction") or "").upper()
    side_fa = "لانگ" if direction == "LONG" else "شورت"
    trade_id = str(trade.get("trade_id") or "")
    why = {
        "WALLET_EXIT": "خروج والت عضو aggregate",
        "STOP": "استاپ اولیه",
        "TRAIL_STOP": "استاپ متحرک",
        "TP3": "تکمیل TP3",
        "LADDER_COMPLETE": "تکمیل نردبان TP",
    }.get(str(reason or "").upper(), str(reason or "خروج"))
    price_text = ""
    if price is not None and str(price).strip() != "":
        p_val = decimal_value(price)
        if p_val > 0:
            price_text = f" | قیمت: <code>{_esc(_fmt_price(p_val))}</code>"
    lines = [
        f"🔚 <b>خروج Smart Money · ALBROX | {_esc(symbol)} | {_esc(side_fa)}</b>",
        f"علت: <b>{_esc(why)}</b>{price_text}",
        f"تارگت‌های خورده: <b>{int(hit_tps)}</b> | والت‌های aggregate: <b>{int(wallet_count)}</b>",
    ]
    if trade_id:
        lines.append(f"🆔 <code>{_esc(trade_id)}</code>")
    return "\n".join(lines)


def format_chart_caption(text: str, *, limit: int = 1024) -> str:
    """Convert HTML Telegram message text to a plain sendPhoto caption <= 1024 chars."""
    plain = html.unescape(_HTML_TAG_RE.sub("", str(text or ""))).strip()
    cap = max(1, int(limit))
    if len(plain) <= cap:
        return plain
    return plain[:cap - 1].rstrip() + "…"
