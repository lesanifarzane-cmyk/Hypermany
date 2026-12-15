"""Final wallet tiers, same-direction gate and 2-hour gold report (pure logic).

Final rules (owner, 2026-12-15, supersede earlier drafts):
  * DIAMOND: win rate > 75% AND exact pre-move entries (see ``is_exact_entry``).
  * GOLD:    65% <= win rate <= 75%.
  * SILVER:  55% <= win rate < 65%.
  * Below 55%: no tier.
  * A symbol signal needs >= 3 tracked wallets in the SAME direction.
  * Rent wallets are NOT part of this module and must never be mixed with it.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional

DIAMOND = "DIAMOND"
GOLD = "GOLD"
SILVER = "SILVER"
TIER_LABEL_FA = {DIAMOND: "الماس", GOLD: "طلایی", SILVER: "نقره‌ای"}
SAME_DIRECTION_MIN_WALLETS = 3


def win_rate_tier(win_rate: float, *, exact_entry: bool = False) -> Optional[str]:
    """Map a win rate (fraction 0..1) to a tier. Diamond also needs exact entry."""
    pct = float(win_rate) * 100.0
    if pct > 75.0 and exact_entry:
        return DIAMOND
    if pct > 75.0:  # above Diamond bar but without exact entry: highest non-diamond tier
        return GOLD
    if 65.0 <= pct <= 75.0:
        return GOLD
    if 55.0 <= pct < 65.0:
        return SILVER
    return None


def is_exact_entry(entry_times_ms: Iterable[int], breakout_ms: int,
                   window_days: int = 45) -> bool:
    """Exact pre-move entry: at least one entry inside the 45 days before breakout."""
    lower = int(breakout_ms) - window_days * 86_400_000
    return any(lower <= int(t) < int(breakout_ms) for t in entry_times_ms)


@dataclass(frozen=True)
class WalletPosition:
    wallet: str
    symbol: str
    direction: str  # "LONG" or "SHORT"
    tier: str
    entry_price: float
    time_ms: int


def same_direction_signals(positions: Iterable[WalletPosition],
                           minimum: int = SAME_DIRECTION_MIN_WALLETS) -> list[dict]:
    """Symbols where >= ``minimum`` distinct wallets hold the same direction."""
    grouped: dict[tuple[str, str], set[str]] = defaultdict(set)
    for p in positions:
        grouped[(p.symbol, p.direction)].add(p.wallet)
    out = []
    for (symbol, direction), wallets in sorted(grouped.items()):
        if len(wallets) >= minimum:
            out.append({"symbol": symbol, "direction": direction,
                        "wallets": len(wallets)})
    return out


def gold_report_rows(positions: Iterable[WalletPosition],
                     tracked_gold: Mapping[str, str]) -> list[dict]:
    """Per symbol: gold-wallet count long/short out of total gold wallets.

    ``tracked_gold`` maps wallet -> tier for every tracked wallet; only GOLD
    (65-75%) and DIAMOND wallets are counted in the gold report.
    """
    total_gold = sum(1 for t in tracked_gold.values() if t in (GOLD, DIAMOND))
    per: dict[str, dict[str, set[str]]] = defaultdict(lambda: {"LONG": set(), "SHORT": set()})
    for p in positions:
        if tracked_gold.get(p.wallet) in (GOLD, DIAMOND):
            per[p.symbol][p.direction].add(p.wallet)
    rows = []
    for symbol in sorted(per):
        longs, shorts = len(per[symbol]["LONG"]), len(per[symbol]["SHORT"])
        rows.append({"symbol": symbol, "long": longs, "short": shorts,
                     "total_gold_wallets": total_gold})
    return rows


def format_gold_report_fa(rows: list[dict], *, window_label: str) -> str:
    """Persian 2-hour gold report: count of long/short out of total gold wallets."""
    if not rows:
        return f"📊 گزارش طلایی‌ها ({window_label})\nهیچ نمادی با فعالیت کیف‌پول طلایی ثبت نشد."
    lines = [f"📊 گزارش طلایی‌ها ({window_label})", ""]
    for r in rows:
        lines.append(f"{r['symbol']}: لانگ {r['long']} از {r['total_gold_wallets']} | "
                     f"شورت {r['short']} از {r['total_gold_wallets']}")
    return "\n".join(lines)


def spot_label(symbol: str, *, is_spot: bool) -> str:
    return f"[SPOT] {symbol}" if is_spot else symbol


def _metric(metrics, key, default=0.0):
    if metrics is None:
        return default
    if isinstance(metrics, Mapping):
        value = metrics.get(key, default)
    else:
        value = getattr(metrics, key, default)
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return default


def wallet_tier(metrics) -> Optional[str]:
    """Final tier of a wallet from its 90-day win rate (and exact-entry flag)."""
    return win_rate_tier(_metric(metrics, "win_rate_90d"),
                         exact_entry=bool(_metric(metrics, "exact_entry", 0.0)))


def win_rate_pct_text(metrics) -> str:
    return f"{_metric(metrics, 'win_rate_90d') * 100:.1f}%"


def make_signal_gate(store, minimum: int = SAME_DIRECTION_MIN_WALLETS):
    """Gate for a first (parentless) message: >= ``minimum`` distinct wallets open
    in the same direction on the same asset. Updates to a delivered message
    bypass this gate (the caller checks for a parent first)."""

    def gate(event) -> bool:
        size = float(event.new_size)
        if size == 0:
            return False
        side = "LONG" if size > 0 else "SHORT"
        wallets = set()
        for position in store.list_positions(open_only=True):
            if position.asset != event.asset or not position.is_open:
                continue
            pos_side = "LONG" if float(position.signed_size) > 0 else "SHORT"
            if pos_side == side:
                wallets.add(position.wallet)
        return len(wallets) >= minimum

    return gate
