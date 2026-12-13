"""Map Hyperliquid wallet-position coins to tradeable Ourbit USDT contracts.

Radar is the symbol source for the replacement of the market-wide deep scan.
Only instruments that the owner's execution venue (Ourbit) actually lists may
enter analysis. Matching is exact: a loose substring match (AI -> AIN,
TRUMP -> TRUMPSOL) would send charts and levels for the wrong instrument.

Rules, in order:
  * Crypto perps: exact base match (BTC -> BTC_USDT).
  * k-prefixed multiplier coins: kX -> 1000X_USDT only when 1000X is listed.
    kSHIB is deliberately NOT mapped (no 1000SHIB on Ourbit; SHIB_USDT has a
    different price scale).
  * Commodities: only the explicit allowlist below, and only when the mapped
    Ourbit contract exists. Stocks, ETFs, indices and other HIP-3 equities are
    excluded.
  * Spot pairs (``@123`` or ``X/Y``) and anything unmapped return None.
"""
from __future__ import annotations

from typing import Mapping, Optional

# HIP-3 commodity coin -> Ourbit tokenized equivalent. Each entry is still
# verified against the live Ourbit catalogue before use.
COMMODITY_ALLOWLIST = {
    "GOLD": "XAU_USDT",
    "XAU": "XAU_USDT",
    "SILVER": "SILVER_USDT",
    "XAG": "SILVER_USDT",
    "BRENTOIL": "BRENTOIL_USDT",
}

_MULTIPLIER_PREFIX = "k"


def ourbit_symbol_for_hl_coin(
        coin: str, ourbit_contracts: Mapping[str, object]) -> Optional[str]:
    """Return the Ourbit ``BASE_USDT`` symbol for a Hyperliquid coin, or None.

    ``ourbit_contracts`` is the enabled Ourbit contract catalogue keyed by raw
    symbol (e.g. ``BTC_USDT``), as returned by ``get_contract_details``.
    """
    name = str(coin or "").strip()
    if not name or name.startswith("@") or "/" in name:
        return None
    if ":" in name:
        # HIP-3 builder dexes (equities, indices, commodities). Only the
        # commodity allowlist survives; the dex prefix is stripped first.
        base = name.split(":", 1)[1].strip().upper()
        target = COMMODITY_ALLOWLIST.get(base)
        return target if target and target in ourbit_contracts else None
    upper = name.upper()
    if name.startswith(_MULTIPLIER_PREFIX) and name[1:].isalnum():
        multiplied = f"1000{name[1:].upper()}_USDT"
        if multiplied in ourbit_contracts:
            return multiplied
        # Fall through: a genuine coin whose name starts with lowercase k is
        # still checked by exact match below.
    exact = f"{upper}_USDT"
    if exact in ourbit_contracts:
        return exact
    commodity = COMMODITY_ALLOWLIST.get(upper)
    if commodity and commodity in ourbit_contracts:
        return commodity
    return None
