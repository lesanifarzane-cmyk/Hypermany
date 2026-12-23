"""Radar -> VIVA discovery universe (replaces the top-100 list when enabled).

Radar nominates symbols from the open positions of selected wallets. The
existing VIVA routine (engines, charts, updates, hits) then runs on those
symbols unchanged. Symbols are mapped to Ourbit ``BASE_USDT`` by
``symbols.py``; stocks, ETFs and indices never reach this list.

Selection is returned as normalized scanner symbols (``BTCUSDT``) plus the
Ourbit contract facts for each, so ``universe_market_eligibility`` still runs
on every symbol exactly as it does for the top-100 list.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Tuple

from smart_money.symbols import ourbit_symbol_for_hl_coin


def _normalized(raw_ourbit: str) -> str:
    return str(raw_ourbit).replace("_", "").upper()


def radar_symbols(positions: Iterable[Any], ourbit_raw_symbols: Iterable[str],
                  contract_details: Mapping[str, Mapping[str, Any]]
                  ) -> Tuple[list[str], Dict[str, Dict[str, Any]]]:
    """Map open Radar positions to a deduplicated VIVA symbol universe.

    ``positions`` items need ``asset``, ``market`` and ``signed_size``.
    Spot rows are skipped here: the spot lane owns them.
    """
    raw = {str(s).upper() for s in ourbit_raw_symbols}
    symbols: list[str] = []
    metrics: Dict[str, Dict[str, Any]] = {}
    for pos in positions:
        if str(getattr(pos, "market", "")).upper() != "PERP":
            continue
        ob = ourbit_symbol_for_hl_coin(
            str(pos.asset), {s: True for s in raw})
        if not ob:
            continue
        norm = _normalized(ob)
        if norm in metrics:
            continue
        symbols.append(norm)
        metrics[norm] = dict(contract_details.get(norm) or {})
    return symbols, metrics


def load_radar_universe(store) -> Tuple[list[str], Dict[str, Dict[str, Any]]]:
    """Read selected wallets' open positions and map them to symbols."""
    from data.ourbit import get_contract_details, get_contract_symbols
    wallets = store.list_wallets(selected_only=True)
    positions = []
    for wallet in wallets:
        address = str(wallet.get("wallet") or "")
        if address:
            positions.extend(store.list_positions(address, open_only=True))
    return radar_symbols(positions, get_contract_symbols(),
                         get_contract_details())
