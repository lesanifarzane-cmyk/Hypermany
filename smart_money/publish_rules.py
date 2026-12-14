"""Duplicate and aggregation rules for Radar publication (Hypermany).

Owner rules (2026-12-13):
  * One signal per symbol per timeframe per active position.
  * Additional wallets joining the same position never create a new signal.
    They produce one short reply under the existing signal (aggregate update).
  * Same-direction repeat: allowed only when at least 3 hours have passed since
    the previous signal AND price moved more than 3% from that signal's price.
  * Opposite-direction signal: allowed once, only when price moved at least 3%
    from the previous signal's price (owner chose the 3%-only rule).
  * Different timeframes follow the same rules, independently.

Pure logic: no I/O, no clock reads. The caller passes ``now_ms``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

REPEAT_MIN_MS = 3 * 3600 * 1000
MOVE_PCT = 3.0

NEW = "NEW_SIGNAL"
REPLY = "AGGREGATE_REPLY"
SUPPRESS = "SUPPRESS"


@dataclass
class ActiveSignal:
    signal_id: str
    direction: str            # "LONG" | "SHORT"
    price: float
    at_ms: int
    wallets: set = field(default_factory=set)


def price_move_pct(from_price: float, to_price: float) -> float:
    if not from_price or from_price <= 0:
        return 0.0
    return abs(to_price - from_price) / from_price * 100.0


class PublishBook:
    """Tracks the last signal per (symbol, timeframe)."""

    def __init__(self) -> None:
        self._last: Dict[Tuple[str, str], ActiveSignal] = {}

    def last(self, symbol: str, timeframe: str) -> Optional[ActiveSignal]:
        return self._last.get((symbol.upper(), timeframe.lower()))

    def decide(self, *, symbol: str, timeframe: str, direction: str,
               price: float, now_ms: int, wallet: str,
               new_signal_id: str) -> Tuple[str, Optional[ActiveSignal]]:
        """Return (action, signal) for one wallet entry.

        ``NEW`` registers ``new_signal_id`` as the new active signal.
        ``REPLY`` adds the wallet to the active signal (caller sends one
        short reply under it). ``SUPPRESS`` means nothing is sent.
        """
        key = (symbol.upper(), timeframe.lower())
        direction = direction.upper()
        last = self._last.get(key)

        if last is None:
            sig = ActiveSignal(new_signal_id, direction, float(price),
                               int(now_ms), {wallet})
            self._last[key] = sig
            return NEW, sig

        if direction == last.direction:
            # Same position: wallets join the existing signal as one reply.
            if wallet in last.wallets:
                return SUPPRESS, last
            moved = price_move_pct(last.price, price)
            if (now_ms - last.at_ms) >= REPEAT_MIN_MS and moved > MOVE_PCT:
                sig = ActiveSignal(new_signal_id, direction, float(price),
                                   int(now_ms), {wallet})
                self._last[key] = sig
                return NEW, sig
            last.wallets.add(wallet)
            return REPLY, last

        # Opposite direction: allowed once, only after a 3% move.
        if price_move_pct(last.price, price) >= MOVE_PCT:
            sig = ActiveSignal(new_signal_id, direction, float(price),
                               int(now_ms), {wallet})
            self._last[key] = sig
            return NEW, sig
        return SUPPRESS, last
