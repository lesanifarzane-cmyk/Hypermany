"""Post-TP sell warning (owner law S9, 2026-12-24 dump).

Law (verbatim intent): after TP1 or TP2 has been touched, if live sell
flow (for a LONG; buy flow for a SHORT) outweighs the position side, the
engine immediately issues a sell warning and leaves hold-or-exit to the
trader.  The warning NEVER closes the position by itself.

This module is the pure evaluator shared by the tracked-position lanes
(VSM flow worker today; the spot/innovation lanes have no open-position
tracker yet, so there is nothing honest to warn on there until one is
built -- see the 2026-12-25 audit note in the PR description).

Honesty rules:
* No real executed split (buy + sell <= 0) -> ``None``.  Never invent a
  sell-heavy reading from missing taker data.
* Dominance must clear the calibrated threshold for the window size
  (``vsm_calibration.dominance_threshold``) AND the opposing net must be
  at least ``MIN_DOMINANCE_NET_USD`` -- dust flow never warns.
* Only TP1/TP2 count: before TP1 the trailing/emergency machinery owns
  the decision; after TP3 the position is already closed.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from smart_money.vsm_calibration import (
    MIN_DOMINANCE_NET_USD,
    dominance_threshold,
)


def _hit_labels(hits: Iterable[Any]) -> set[str]:
    labels: set[str] = set()
    for h in hits or ():
        try:
            labels.add(str(h[0]).upper())
        except Exception:
            continue
    return labels


def evaluate_sell_warning(
    direction: str,
    hits: Iterable[Any],
    *,
    buy_usd: float,
    sell_usd: float,
) -> Optional[dict[str, Any]]:
    """Return warning evidence or ``None`` (no warning conditions met).

    ``hits`` is the position's TP-hit list, e.g. ``[("TP1", px)]``.
    """
    labels = _hit_labels(hits)
    level = "TP2" if "TP2" in labels else ("TP1" if "TP1" in labels else "")
    if not level:
        return None
    buy = float(buy_usd or 0.0)
    sell = float(sell_usd or 0.0)
    total = buy + sell
    if total <= 0 or buy < 0 or sell < 0:
        return None
    side = str(direction or "LONG").upper()
    if side == "LONG":
        opposing_usd, own_usd = sell, buy
    elif side == "SHORT":
        opposing_usd, own_usd = buy, sell
    else:
        return None
    opposing_share = opposing_usd / total
    threshold = dominance_threshold(total)
    if opposing_share < threshold:
        return None
    if opposing_usd - own_usd < MIN_DOMINANCE_NET_USD:
        return None
    return {
        "level": level,
        "direction": side,
        "buy_usd": buy,
        "sell_usd": sell,
        "net_opposing_usd": opposing_usd - own_usd,
        "opposing_share": opposing_share,
        "threshold": threshold,
        "window_usd": total,
    }


def format_sell_warning_card_fa(
    state: Mapping[str, Any],
    evidence: Mapping[str, Any],
    *,
    price: float,
) -> str:
    """Persian warning card.  Decision stays with the trader (S9 law)."""
    from smart_money.flow_engine import _usd  # local: avoids import cycle

    direction = str(state.get("direction") or "LONG").upper()
    direction_fa = "لانگ" if direction == "LONG" else "شورت"
    opposing_fa = "فروش" if direction == "LONG" else "خرید"
    level = str(evidence.get("level") or "")
    if direction == "LONG":
        title = "هشدار فروش بالاتر از خرید"
    else:
        title = "هشدار خرید بالاتر از فروش"
    lines = [
        f"⚠️ <b>{title} · {state.get('symbol')} ({direction_fa})</b>",
        f"🎯 <b>پس از تاچ {level}</b> · <b>قیمت لایو:</b> <code>{float(price):.6g}</code>",
        f"💰 <b>جریان لایو:</b> خرید <b>{_usd(evidence.get('buy_usd'))}</b> / فروش <b>{_usd(evidence.get('sell_usd'))}</b> "
        f"(غلبه {opposing_fa} <b>{float(evidence.get('opposing_share') or 0.0) * 100.0:.0f}٪</b> · "
        f"خالص مخالف <b>{_usd(evidence.get('net_opposing_usd'))}</b>)",
        "🧭 <b>تصمیم نگه‌داری یا خروج با تریدر است — پوزیشن همچنان باز است و خودکار بسته نشده.</b>",
        f"🛑 <b>حد ضرر فعلی:</b> <code>{float(state.get('sl') or 0.0):.6g}</code>",
        f"🆔 <code>{state.get('code')}</code>",
    ]
    return "\n".join(lines)
