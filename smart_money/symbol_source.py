"""Radar market-data source: Ourbit perpetuals first, Hyperliquid spot otherwise.

Scope rules (owner, 2026-12-13):
  * Trading venue is Ourbit only. Bybit is never called from Radar code.
  * A name listed on Ourbit uses Ourbit candles (perp market).
  * A spot holding that is not listed on Ourbit uses Hyperliquid spot candles.
  * Stocks, ETFs and indices are excluded upstream by ``symbols.py``.

Network access is isolated in ``_post_info`` so the resolver and the candle
parser can be tested without the network.
"""
from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional

import pandas as pd

from smart_money.symbols import ourbit_symbol_for_hl_coin

HL_INFO_URL = "https://api.hyperliquid.xyz/info"

# Hyperliquid candleSnapshot intervals we use, mapped to seconds.
HL_INTERVAL_SECONDS = {
    "5m": 300, "15m": 900, "30m": 1800, "1h": 3600,
    "4h": 14400, "1d": 86400, "1w": 604800,
}


@dataclass(frozen=True)
class RadarMarket:
    """Where Radar reads candles and where it would trade."""

    venue: str          # "ourbit" | "hyperliquid_spot"
    market: str         # "perp" | "spot"
    symbol: str         # Ourbit ``BASE_USDT`` or Hyperliquid spot coin (``@N``)
    base: str           # Hyperliquid base name (e.g. ``LICK``)


def _post_info(body: Mapping[str, Any], *, timeout: float = 20.0) -> Any:
    req = urllib.request.Request(
        HL_INFO_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def spot_pairs_by_base(post: Callable[[Mapping[str, Any]], Any] = _post_info
                       ) -> dict[str, str]:
    """Map Hyperliquid spot base name -> spot coin id (``@N``).

    Only the first (canonical or first-listed) pair per base is kept.
    """
    meta = post({"type": "spotMeta"}) or {}
    tokens = {int(t["index"]): str(t["name"]).upper()
              for t in meta.get("tokens", [])}
    pairs: dict[str, str] = {}
    for pair in meta.get("universe", []):
        tok_ids = pair.get("tokens") or []
        if not tok_ids:
            continue
        base = tokens.get(int(tok_ids[0]), "")
        if base:
            pairs.setdefault(base, str(pair["name"]))
    return pairs


def resolve_radar_market(hl_coin: str, *, is_spot: bool,
                         ourbit_raw_symbols: Iterable[str],
                         spot_pairs: Mapping[str, str] | None = None
                         ) -> Optional[RadarMarket]:
    """Return the venue and market for one Radar coin, or None if excluded."""
    name = str(hl_coin or "").strip()
    if is_spot:
        base = name.upper()
        listed = {s.upper() for s in ourbit_raw_symbols}
        ob = f"{base}_USDT"
        if ob in listed:
            return RadarMarket("ourbit", "spot", ob, base)
        pair = (spot_pairs or {}).get(base)
        if not pair:
            return None
        return RadarMarket("hyperliquid_spot", "spot", pair, base)

    contracts = {s.upper(): True for s in ourbit_raw_symbols}
    symbol = ourbit_symbol_for_hl_coin(name, contracts)
    if not symbol:
        return None
    return RadarMarket("ourbit", "perp", symbol, name)


def parse_hl_candles(rows: Iterable[Mapping[str, Any]],
                     now_ms: int | None = None) -> Optional[pd.DataFrame]:
    """Convert Hyperliquid candleSnapshot rows to the scanner frame shape.

    The forming (still open) bar is dropped: a bar is closed when its end
    time ``T`` is at or before ``now_ms``.
    """
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    out = []
    for r in rows or []:
        try:
            end_ms = int(r["T"])
            if end_ms > now_ms:
                continue
            out.append({
                "timestamp": pd.to_datetime(int(r["t"]), unit="ms", utc=True)
                .tz_localize(None),
                "open": float(r["o"]),
                "high": float(r["h"]),
                "low": float(r["l"]),
                "close": float(r["c"]),
                "volume": float(r.get("v", 0) or 0),
            })
        except (KeyError, TypeError, ValueError):
            continue
    if not out:
        return None
    df = pd.DataFrame(out).drop_duplicates("timestamp")
    df = df.sort_values("timestamp").reset_index(drop=True)
    df["turnover"] = df["volume"] * df["close"]
    return df


def fetch_hl_spot_candles(coin: str, interval: str, limit: int = 200, *,
                          post: Callable[[Mapping[str, Any]], Any] = _post_info,
                          now_ms: int | None = None) -> Optional[pd.DataFrame]:
    """Closed spot candles from Hyperliquid for a spot coin id (``@N``)."""
    step = HL_INTERVAL_SECONDS.get(str(interval).lower())
    if not step or not coin:
        return None
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    start = now - int(limit + 2) * step * 1000
    rows = post({
        "type": "candleSnapshot",
        "req": {"coin": coin, "interval": interval,
                "startTime": start, "endTime": now},
    })
    df = parse_hl_candles(rows or [], now_ms=now)
    if df is None:
        return None
    return df.tail(int(limit)).reset_index(drop=True)
