"""Venue-fallback data for VSM/SPOT data Ourbit does not provide (owner 2026-12-24).

Owner directive: «اگر خودش (اوربیت) نیامد، بخش‌های مورد نیاز را از بایننس یا
بیت‌گت یا هرجای دیگه بگیر».  Every data point Ourbit gives is read from
Ourbit; everything else (net buy/sell purity per candle timeframe, order-book
depth, 1h completed volume + USD volume) comes from **Binance first** and
**Bitget as fallback** — most of these symbols trade there.

The venue can never fabricate: any failure returns honestly-empty data and
the caller decides.  All network calls carry short timeouts and no response
is ever assumed.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable, Mapping, Sequence

import urllib.request
import urllib.error

logger = logging.getLogger("smart_money.venue_fallback")

# ── constants ──
BINANCE_SPOT = "https://api.binance.com"
# Public-data mirror of the spot API: same klines (taker split included)
# but NOT geo-blocked -- the api hosts return 451 from many datacenter
# IPs, which silently emptied every purity rung in production.
BINANCE_SPOT_VISION = "https://data-api.binance.vision"
BINANCE_FUTURES = "https://fapi.binance.com"
BITGET_SPOT = "https://api.bitget.com"
_TIMEOUT = 12.0
_CACHE_TTL_S = 20.0   # short micro-cache: one symbol asks once per cycle

_CACHE: dict[str, tuple[float, Any]] = {}
_LOCK = threading.Lock()

_INTERVAL_BINANCE = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1h", "4h": "4h", "1d": "1d"}
_INTERVAL_BITGET = {"1m": "1min", "5m": "5min", "15m": "15min", "1h": "1hour", "4h": "4hour", "1d": "1day"}


def _f(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default or 0.0)


def _hc_get(url: str, *, opener: Callable | None = None) -> Any:
    # Owner 2026-12-26: production fetches go through ``requests`` first
    # (full CA bundle + sane TLS); an injected ``opener`` (tests) still
    # wins.  requests is a hard dependency (requirements).  urllib stays
    # as a last-resort fallback only.
    if opener is None:
        try:
            import requests as _rq
            resp = _rq.get(url, timeout=_TIMEOUT,
                           headers={"User-Agent": "viva-smart-money-radar/1"})
            if resp.status_code == 200:
                return resp.json()
        except Exception as exc:
            logger.debug("venue_fallback_requests_failed url=%s error=%s",
                         url, str(exc)[:140])
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "viva-smart-money-radar/1"})
        with (opener or urllib.request.urlopen)(req, timeout=_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        logger.debug("venue_fallback_get_failed url=%s error=%s", url, str(exc)[:140])
        return None


def _cached(key: str, ttl: float = _CACHE_TTL_S):
    now = time.monotonic()
    with _LOCK:
        item = _CACHE.get(key)
        if item and item[0] > now:
            return item[1]
        return None


def _cache_put(key: str, value: Any, ttl: float = _CACHE_TTL_S) -> None:
    now = time.monotonic()
    with _LOCK:
        _CACHE[key] = (now + ttl, value)
        if len(_CACHE) > 512:
            stale = [k for k, (exp, _v) in _CACHE.items() if exp <= now]
            for k in stale:
                _CACHE.pop(k, None)
            while len(_CACHE) > 512:
                _CACHE.pop(next(iter(_CACHE)), None)


def _is_usdt_symbol(symbol: str) -> str:
    sym = str(symbol or "").strip().upper().replace("_", "")
    if sym and not sym.endswith("USDT"):
        sym += "USDT"
    return sym


# ── Binance ──────────────────────────────────────────────────────────────

def _binance_spot_klines(symbol: str, interval: str, limit: int,
                         opener=None, base: str | None = None) -> list[list[Any]] | None:
    sym = _is_usdt_symbol(symbol)
    iv = _INTERVAL_BINANCE.get(str(interval or "").lower(), "5m")
    url = (f"{base or BINANCE_SPOT}/api/v3/klines?symbol={sym}&interval={iv}"
           f"&limit={int(limit)}")
    data = _hc_get(url, opener=opener)
    if not isinstance(data, list):
        return None
    return [row for row in data if isinstance(row, list) and len(row) >= 8]


def _binance_spot_klines_vision(symbol: str, interval: str, limit: int,
                                opener=None) -> list[list[Any]] | None:
    """Binance spot klines via data-api.binance.vision (geo-proof mirror)."""
    return _binance_spot_klines(symbol, interval, limit, opener=opener,
                                base=BINANCE_SPOT_VISION)


def _binance_futures_klines(symbol: str, interval: str, limit: int,
                            opener=None) -> list[list[Any]] | None:
    sym = _is_usdt_symbol(symbol)
    iv = _INTERVAL_BINANCE.get(str(interval or "").lower(), "5m")
    url = (f"{BINANCE_FUTURES}/fapi/v1/klines?symbol={sym}&interval={iv}"
           f"&limit={int(limit)}")
    data = _hc_get(url, opener=opener)
    if not isinstance(data, list):
        return None
    return [row for row in data if isinstance(row, list) and len(row) >= 8]


def _bitget_spot_klines(symbol: str, interval: str, limit: int,
                        opener=None) -> list[dict[str, Any]] | None:
    sym = _is_usdt_symbol(symbol)
    iv = _INTERVAL_BITGET.get(str(interval or "").lower(), "5min")
    url = (f"{BITGET_SPOT}/api/spot/v1/market/candles?symbol={sym}"
           f"&granularity={iv}&limit={int(limit)}")
    data = _hc_get(url, opener=opener)
    if not isinstance(data, dict):
        return None
    inner = data.get("data") if isinstance(data.get("data"), list) else data
    if not isinstance(inner, list):
        return None
    rows: list[dict[str, Any]] = []
    for row in inner:
        try:
            if isinstance(row, (list, tuple)) and len(row) >= 6:
                # [ts, open, high, low, close, baseVolume, ...].  A taker
                # split exists ONLY on the 8-field spelling ([..., buy_vol,
                # sell_vol]); the common shorter rows end in quoteVolume --
                # reading that field as buy volume fabricated a net.
                # split_known=False rows are skipped by purity consumers.
                _split = len(row) >= 8
                rows.append({
                    "open_time_ms": _f(row[0]) if _f(row[0]) > 1e15 else _f(row[0]) * 1000,
                    "open": _f(row[1]), "high": _f(row[2]), "low": _f(row[3]),
                    "close": _f(row[4]), "volume_base": _f(row[5]),
                    "buy_vol_base": _f(row[6]) if _split else None,
                    "sell_vol_base": _f(row[7]) if _split else None,
                    "split_known": _split,
                })
            elif isinstance(row, dict):
                rows.append({
                    "open_time_ms": _f(row.get("timestamp") or row.get("ts_ms") or 0.0),
                    "open": _f(row.get("open") or 0.0), "high": _f(row.get("high") or 0.0),
                    "low": _f(row.get("low") or 0.0), "close": _f(row.get("close") or 0.0),
                    "volume_base": _f(row.get("volume") or row.get("vol") or 0.0),
                    "buy_vol_base": _f(row.get("buyVol") or row.get("buy_vol_base") or 0.0),
                    "sell_vol_base": _f(row.get("sellVol") or row.get("sell_vol_base") or 0.0),
                    "split_known": ("buyVol" in row or "buy_vol_base" in row),
                })
        except (TypeError, ValueError):
            continue
    return rows


def _binance_depth(symbol: str, limit: int, *, futures: bool,
                   opener=None) -> dict[str, list[tuple[float, float]]] | None:
    sym = _is_usdt_symbol(symbol)
    base = BINANCE_FUTURES if futures else BINANCE_SPOT
    path = "/fapi/v1/depth" if futures else "/api/v3/depth"
    url = f"{base}{path}?symbol={sym}&limit={int(limit)}"
    data = _hc_get(url, opener=opener)
    if not isinstance(data, dict):
        # Next fallback: vision mirror (geo-proof, same shape)
        if not futures:
            # futures depth via spot vision proxy is already in the next rung,
            # but try futures->spot vision directly as well before giving up
            pass
        None
    else:
        bids = _parse_book_side(data.get("bids"))
        asks = _parse_book_side(data.get("asks"))
        if bids or asks:
            return {"bids": bids, "asks": asks, "source": "binance_futures" if futures else "binance_spot"}
    # Geo-proof mirror rung: data-api.binance.vision serves the identical spot
    # tape and depth but is NOT geo-blocked (451) from datacenters.
    try:
        v_url = f"{BINANCE_SPOT_VISION}/api/v3/depth?symbol={sym}&limit={int(limit)}"
        v_data = _hc_get(v_url, opener=opener)
        if isinstance(v_data, dict):
            v_bids = _parse_book_side(v_data.get("bids"))
            v_asks = _parse_book_side(v_data.get("asks"))
            if v_bids or v_asks:
                return {"bids": v_bids, "asks": v_asks, "source": "binance_vision"}
    except Exception:
        pass
    return None


def _parse_book_side(rows) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    if not isinstance(rows, (list, tuple)):
        return out
    for row in rows:
        try:
            if isinstance(row, (list, tuple)):
                px, qty = _f(row[0]), _f(row[1])
            elif isinstance(row, dict):
                px, qty = _f(row.get("price")), _f(row.get("qty") or row.get("quantity"))
            else:
                continue
            if px > 0 and qty > 0:
                out.append((px, qty))
        except (TypeError, ValueError, IndexError):
            continue
    return out[:200]


def _bitget_depth(symbol: str, limit: int,
                  opener=None) -> dict[str, list[tuple[float, float]]] | None:
    sym = _is_usdt_symbol(symbol)
    url = (f"{BITGET_SPOT}/api/spot/v1/market/depth?symbol={sym}"
           f"&type=step&limit={int(limit)}")
    data = _hc_get(url, opener=opener)
    if not isinstance(data, dict):
        return None
    inner = data.get("data") if isinstance(data.get("data"), (dict, list)) else data
    if isinstance(inner, dict):
        bids = _parse_book_side(inner.get("bids") or inner.get("bidsFlat"))
        asks = _parse_book_side(inner.get("asks") or inner.get("asksFlat"))
    elif isinstance(inner, list) and len(inner) >= 2:
        bids = _parse_book_side(inner[0])
        asks = _parse_book_side(inner[1])
    else:
        bids, asks = [], []
    if not bids and not asks:
        return None
    return {"bids": bids, "asks": asks, "source": "bitget_spot"}


def fetch_binance_futures_purity(symbol: str, *, interval: str = "5m",
                                 limit: int = 2,
                                 opener=None) -> dict[str, Any] | None:
    """Net buy/sell purity per closed Binance futures candle (honest zero)."""
    key = ("purity", "binance_futures", _is_usdt_symbol(symbol), str(interval), int(limit))
    cached = _cached(repr(key))
    if cached is not None:
        return dict(cached)
    rows = _binance_futures_klines(symbol, interval, limit, opener=opener)
    if not rows:
        return None
    out: dict[str, Any] = {}
    vol_base = vol_quote = taker_buy_quote = taker_sell_quote = 0.0
    for row in rows:
        try:
            vol_base += _f(row[5])
            vol_quote += _f(row[7]) if len(row) > 7 else _f(row[5]) * _f(row[1])
            taker_buy_quote += _f(row[10]) if len(row) > 10 else 0.0
        except (TypeError, ValueError, IndexError):
            continue
    total_buy = taker_buy_quote
    total_sell = max(0.0, vol_quote - total_buy)
    total = total_buy + total_sell
    out.update({
        "symbol": _is_usdt_symbol(symbol),
        "interval": str(interval),
        "volume_base": float(vol_base),
        "volume_quote": float(vol_quote),
        "taker_buy_quote": float(total_buy),
        "taker_sell_quote": float(total_sell),
        "buy_share": float(total_buy / total) if total > 0 else 0.0,
        "net_buy_usd": float(total_buy - total_sell),
        "source": "binance_futures",
    })
    _cache_put(repr(key), out)
    return dict(out)


def fetch_binance_spot_purity(symbol: str, *, interval: str = "5m",
                               limit: int = 2,
                               opener=None) -> dict[str, Any] | None:
    """Net buy/sell purity per closed Binance spot candle (honest zero)."""
    key = ("purity", "binance_spot", _is_usdt_symbol(symbol), str(interval), int(limit))
    cached = _cached(repr(key))
    if cached is not None:
        return dict(cached)
    rows = _binance_spot_klines(symbol, interval, limit, opener=opener)
    if not rows:
        return None
    vol_base = vol_quote = taker_buy_quote = 0.0
    for row in rows:
        try:
            vol_base += _f(row[5])
            vol_quote += _f(row[7]) if len(row) > 7 else _f(row[5]) * _f(row[1])
            taker_buy_quote += _f(row[10]) if len(row) > 10 else 0.0
        except (TypeError, ValueError, IndexError):
            continue
    total_buy = taker_buy_quote
    total_sell = max(0.0, vol_quote - total_buy)
    total = total_buy + total_sell
    out = {
        "symbol": _is_usdt_symbol(symbol),
        "interval": str(interval),
        "volume_base": float(vol_base),
        "volume_quote": float(vol_quote),
        "taker_buy_quote": float(total_buy),
        "taker_sell_quote": float(total_sell),
        "buy_share": float(total_buy / total) if total > 0 else 0.0,
        "net_buy_usd": float(total_buy - total_sell),
        "source": "binance_spot",
    }
    _cache_put(repr(key), out)
    return dict(out)


def fetch_bitget_purity(symbol: str, *, interval: str = "5m",
                        limit: int = 2,
                        opener=None) -> dict[str, Any] | None:
    """Net buy/sell purity per closed Bitget spot candle (honest zero)."""
    key = ("purity", "bitget", _is_usdt_symbol(symbol), str(interval), int(limit))
    cached = _cached(repr(key))
    if cached is not None:
        return dict(cached)
    rows = _bitget_spot_klines(symbol, interval, limit, opener=opener)
    if not rows:
        return None
    vol_base = vol_quote = buy_vol = sell_vol = 0.0
    for row in rows:
        try:
            vol_base += _f(row.get("volume_base") or 0.0)
            buy_vol += _f(row.get("buy_vol_base") or 0.0)
            sell_vol += _f(row.get("sell_vol_base") or 0.0)
            px = _f(row.get("close") or 0.0)
            vol_quote += _f(row.get("volume_base") or 0.0) * px
        except Exception:
            continue
    total = buy_vol + sell_vol
    out = {
        "symbol": _is_usdt_symbol(symbol),
        "interval": str(interval),
        "volume_base": float(vol_base),
        "volume_quote": float(vol_quote),
        "taker_buy_quote": float(buy_vol * (vol_quote / vol_base if vol_base else 1.0)),
        "taker_sell_quote": float(sell_vol * (vol_quote / vol_base if vol_base else 1.0)),
        "buy_share": float(buy_vol / total) if total > 0 else 0.0,
        "net_buy_usd": float((buy_vol - sell_vol) * (vol_quote / vol_base if vol_base else 1.0)),
        "source": "bitget_spot",
    }
    _cache_put(repr(key), out)
    return dict(out)


def fetch_purity(symbol: str, *, futures: bool = True, interval: str = "5m",
                 limit: int = 2, opener=None) -> dict[str, Any] | None:
    """Purity with the owner's fallback chain: Binance → Bitget."""
    if futures:
        out = fetch_binance_futures_purity(symbol, interval=interval, limit=limit, opener=opener)
        if out is not None:
            return out
        out = fetch_bitget_purity(symbol, interval=interval, limit=limit, opener=opener)
        if out is not None:
            return out
        return None
    out = fetch_binance_spot_purity(symbol, interval=interval, limit=limit, opener=opener)
    if out is not None:
        return out
    out = fetch_bitget_purity(symbol, interval=interval, limit=limit, opener=opener)
    if out is not None:
        return out
    return None


def fetch_depth(symbol: str, *, futures: bool = True, limit: int = 100,
                opener=None) -> dict[str, list[tuple[float, float]]] | None:
    """Order book with the fallback chain: Binance → Bitget (honest empty)."""
    key = ("depth", "binance_futures" if futures else "binance_spot", _is_usdt_symbol(symbol), int(limit))
    cached = _cached(repr(key))
    if cached is not None:
        return {k: list(v) for k, v in cached.items()}
    data = _binance_depth(symbol, limit, futures=futures, opener=opener)
    if data is not None:
        _cache_put(repr(key), data)
        return {k: list(v) for k, v in data.items()}
    data = _bitget_depth(symbol, limit, opener=opener)
    if data is not None:
        _cache_put(repr(key), data)
        return {k: list(v) for k, v in data.items()}
    return None


def depth_bands(depth: Mapping[str, list[tuple[float, float]]] | None,
                price: float) -> dict[str, float]:
    """Cumulative bid/ask notional within the ±5/10/20% bands and their ratios."""
    out: dict[str, float] = {}
    if not depth:
        return out
    bids = list(depth.get("bids") or ())
    asks = list(depth.get("asks") or ())
    for label, band in (("5pct", 0.05), ("10pct", 0.10), ("20pct", 0.20)):
        lo = price * (1.0 - band)
        hi = price * (1.0 + band)
        bid_n = sum(px * qty for px, qty in bids if lo <= px <= hi)
        ask_n = sum(px * qty for px, qty in asks if lo <= px <= hi)
        out[f"bid_{label}"] = bid_n
        out[f"ask_{label}"] = ask_n
        out[f"ratio_{label}"] = (bid_n / ask_n) if ask_n > 0 else 0.0
    return out


def fallback_depth_book(symbol: str, *, futures: bool = False,
                        limit: int = 100, opener=None) -> dict[str, list[tuple[float, float]]]:
    """Depth book from the Binance → Bitget fallback chain.

    Ourbit carries no order book at all; every depth/purity read on ourbit-
    adjacent cards comes from here (Binance futures/spot → Bitget).  Honest
    empty on any failure — never fabricated.
    """
    try:
        data = fetch_depth(symbol, futures=futures, limit=limit, opener=opener)
        if data and (data.get("bids") or data.get("asks")):
            return {"bids": list(data.get("bids") or ()),
                    "asks": list(data.get("asks") or ())}
    except Exception:
        pass
    return {"bids": [], "asks": []}


# ── recent executed trades (net buy/sell source for the VSM lane) ──────

def _binance_futures_trades(symbol: str, limit: int, *,
                            opener=None) -> list[dict[str, Any]] | None:
    """Binance USD-M futures aggregated trades, newest first window.

    Row shape consumed by ``buy_sell_split``: ts_ms / price / qty / is_buy
    (aggTrade ``m`` = buyer is maker, so the taker bought iff not m).
    """
    sym = _is_usdt_symbol(symbol)
    url = (f"{BINANCE_FUTURES}/fapi/v1/aggTrades?symbol={sym}"
           f"&limit={max(1, min(int(limit), 1000))}")
    data = _hc_get(url, opener=opener)
    if not isinstance(data, list):
        return None
    out: list[dict[str, Any]] = []
    for row in data:
        try:
            if not isinstance(row, dict):
                continue
            px = _f(row.get("p"))
            qty = _f(row.get("q"))
            if px <= 0 or qty <= 0:
                continue
            out.append({
                "ts_ms": int(_f(row.get("T"))),
                "price": px, "qty": qty,
                "quote_usd": px * qty,
                "is_buy": not bool(row.get("m")),
            })
        except (TypeError, ValueError):
            continue
    return out or None


def _bitget_futures_trades(symbol: str, limit: int, *,
                           opener=None) -> list[dict[str, Any]] | None:
    """Bitget USDT-futures recent trades (fallback when Binance fails)."""
    sym = _is_usdt_symbol(symbol)
    url = (f"{BITGET_SPOT}/api/v2/mix/market/trades?symbol={sym}"
           f"&productType=USDT-FUTURES&limit={max(1, min(int(limit), 100))}")
    data = _hc_get(url, opener=opener)
    if not isinstance(data, dict):
        return None
    rows = data.get("data")
    if not isinstance(rows, list):
        return None
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            if not isinstance(row, dict):
                continue
            px = _f(row.get("price"))
            qty = _f(row.get("sizeBase") or row.get("size") or row.get("qty"))
            if px <= 0 or qty <= 0:
                continue
            side = str(row.get("side") or "").strip().lower()
            out.append({
                "ts_ms": int(_f(row.get("ts") or row.get("timestamp") or row.get("tsMerge"))),
                "price": px, "qty": qty,
                "quote_usd": px * qty,
                "is_buy": side == "buy",
            })
        except (TypeError, ValueError):
            continue
    return out or None


def fetch_recent_trades(symbol: str, *, futures: bool = True,
                        limit: int = 1000, opener=None) -> list[dict[str, Any]]:
    """Recent EXECUTED trades from Binance → Bitget (owner 2026-12-25).

    Ourbit exposes no public trade tape, so the executed buy/sell split
    on futures cards must come from a venue that prints trades.  Honest
    empty list on any failure — callers treat [] as 'side unknown',
    never as zero net buy.
    """
    key = ("trades", "binance_futures" if futures else "binance_spot",
           _is_usdt_symbol(symbol), int(limit))
    cached = _cached(repr(key))
    if cached is not None:
        return [dict(r) for r in cached]
    if futures:
        rows = _binance_futures_trades(symbol, limit, opener=opener)
        if rows:
            _cache_put(repr(key), rows)
            return [dict(r) for r in rows]
        rows = _bitget_futures_trades(symbol, limit, opener=opener)
        if rows:
            _cache_put(repr(key), rows)
            return [dict(r) for r in rows]
        return []
    rows = _binance_futures_trades(symbol, limit, opener=opener)
    if rows:
        _cache_put(repr(key), rows)
        return [dict(r) for r in rows]
    return []
