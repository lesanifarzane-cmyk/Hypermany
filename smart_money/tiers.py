"""Final Futures (PERP) wallet tiers, same-direction gate and 2-hour report (pure logic).

Owner rules (updated 2026-12-15):
  * DIAMOND: win rate > 75%  (based solely on win rate — no 45-day rule).
  * GOLD:    65% <= win rate <= 75%.
  * SILVER:  55% <= win rate < 65%.
  * Below 55%: no tier.
  * These tiers apply strictly to Futures (PERP) scalp/swing positions.
  * A symbol signal needs >= 3 tracked wallets in the SAME direction.
  * Spot / Rent Wallets (RANT WALLET, e.g. 45-day pre-breakout lookback) are a
    completely separate future strategy and must never be mixed with this module.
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
    """Map a Futures win rate (fraction 0..1) to DIAMOND / GOLD / SILVER.

    ``exact_entry`` is kept only as a deprecated no-op parameter for call-site
    compatibility; DIAMOND requires solely ``win_rate > 75%``.
    """
    del exact_entry
    pct = float(win_rate) * 100.0
    if pct > 75.0:
        return DIAMOND
    if 65.0 <= pct <= 75.0:
        return GOLD
    if 55.0 <= pct < 65.0:
        return SILVER
    return None


def is_exact_entry(entry_times_ms: Iterable[int], breakout_ms: int,
                   window_days: int = 45) -> bool:
    """Reserved for the separate future Spot / Rent Wallets module (not used by tiers)."""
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
    import html as _html
    sep = "━━━━━━━━━━━━━━━━━━━━"
    lines = [
        "📊 <b>VIVA-HYPERMONEY-SIGNALS · GOLD 2H</b>",
        "🥇 <b>DIAMOND &amp; GOLD</b>",
        sep,
        f"🕒 Window: {_html.escape(str(window_label or ''), quote=False)}",
        sep,
    ]
    if not rows:
        lines.append("هیچ نمادی با فعالیت کیف‌پول طلایی ثبت نشد.")
    else:
        lines.append("📌 <b>خلاصه فعالیت والت‌های برتر</b>")
        try:
            from smart_money.card_text import fetch_live_price, live_price_line_fa
        except Exception:
            fetch_live_price, live_price_line_fa = None, None
        for r in rows:
            sym = _html.escape(str(r["symbol"]).replace("_", ""), quote=False)
            lines.append(
                f"• نماد <b>{sym}</b>: لانگ {r['long']} از {r['total_gold_wallets']} | "
                f"شورت {r['short']} از {r['total_gold_wallets']}")
            if fetch_live_price is not None:
                try:
                    px = fetch_live_price(sym)
                except Exception:
                    px = 0.0
                if px > 0:
                    lines.append("  " + live_price_line_fa(sym, px))
    lines.extend([sep, "⚡ <b>VIVA-MON-SIGNALS</b>"])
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
    """Final Futures tier of a wallet from its 90-day win rate."""
    return win_rate_tier(_metric(metrics, "win_rate_90d"))


def win_rate_pct_text(metrics) -> str:
    return f"{_metric(metrics, 'win_rate_90d') * 100:.1f}%"


def make_signal_gate(store, minimum: int = SAME_DIRECTION_MIN_WALLETS, *,
                     market: str = "PERP"):
    """Gate for a first (parentless) message: >= ``minimum`` distinct wallets open
    in the same direction on the same asset (defaults to Futures/PERP only)."""
    target_market = str(market or "").strip().upper()

    def gate(event) -> bool:
        if target_market:
            ev_market = str(getattr(event, "market", "PERP") or "PERP").upper()
            if ev_market != target_market:
                return False
        size = float(event.new_size)
        if size == 0:
            return False
        side = "LONG" if size > 0 else "SHORT"
        wallets = set()
        for position in store.list_positions(open_only=True):
            if position.asset != event.asset or not position.is_open:
                continue
            if target_market:
                pos_market = str(getattr(position, "market", "PERP") or "PERP").upper()
                if pos_market != target_market:
                    continue
            pos_side = "LONG" if float(position.signed_size) > 0 else "SHORT"
            if pos_side == side:
                wallets.add(position.wallet)
        return len(wallets) >= minimum

    return gate
