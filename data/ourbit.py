"""Ourbit public futures market-data client (MEXC-style contract API).

Viva trades on Ourbit, so candle data must come from the same venue whose
prices he actually executes. Everything here is public market data — no API
key required. If a symbol is not listed on Ourbit the caller falls back to
the Bybit client, so coverage never regresses.

Base URL: https://futures.ourbit.com
- GET /api/v1/contract/detail                 -> instrument list
- GET /api/v1/contract/kline/{SYMBOL_X_USDT}  -> klines (parallel arrays)
- GET /api/v1/contract/ticker                 -> 24h tickers
"""
from __future__ import annotations

import os
import threading
import time
from typing import Dict, List, Optional, Tuple

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = os.getenv("OURBIT_BASE_URL", "https://futures.ourbit.com").rstrip("/")

TF_MAP = {
    "1m": "Min1",
    "3m": "Min3",   # Viva 09-19/20: «اوربیت ۳ دقیقه داره ها» — venue confirms Min3
    "5m": "Min5",
    "15m": "Min15",
    "30m": "Min30",
    "1h": "Min60",
    # Ourbit rejects every observed native 2h spelling (Hour2/Min120/Min240)
    # with code=600.  ``get_ourbit_klines`` therefore builds 2h only from the
    # venue's valid 1h tape; keeping a fake route here would re-open fallback
    # drift to another venue for direct 2h callers.
    "4h": "Hour4",
    "1d": "Day1",
}
TF_SECONDS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400}

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": "viva-signal-bot/7.6"})
_RETRY = Retry(
    total=3,
    connect=3,
    read=3,
    backoff_factor=0.4,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset(["GET"]),
    respect_retry_after_header=True,
)
_SESSION.mount("https://", HTTPAdapter(max_retries=_RETRY, pool_connections=12, pool_maxsize=12))

_RATE_LOCK = threading.Lock()
_LAST_REQUEST_AT = 0.0
_MIN_INTERVAL = float(os.getenv("OURBIT_MIN_REQUEST_INTERVAL", "0.06"))
_TIMEOUT = float(os.getenv("OURBIT_TIMEOUT_SECONDS", "10"))

_CACHE_LOCK = threading.Lock()
_CACHE: Dict[Tuple, Tuple[float, object]] = {}
_CACHE_MAX_ENTRIES = 2048
_CONTRACT_LOCK = threading.Lock()
_CONTRACT_SYMBOLS: Optional[set] = None
_CONTRACT_DETAILS: Optional[Dict[str, Dict]] = None
_CONTRACT_FETCHED_AT = 0.0


def _throttle() -> None:
    global _LAST_REQUEST_AT
    with _RATE_LOCK:
        wait = _MIN_INTERVAL - (time.monotonic() - _LAST_REQUEST_AT)
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST_AT = time.monotonic()


_TF_SECONDS_LOCAL = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
                     "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400}


def _closed_ttl(interval: str, cap: int = 1800) -> int:
    """A closed candle is immutable until its own timeframe closes (round 15)."""
    try:
        sec = int(_TF_SECONDS_LOCAL.get(str(interval).lower(), 300))
        return int(max(20, min(int(sec - (time.time() % sec)) + 2, cap)))
    except Exception:
        return 45


def _cache_get(key: Tuple):
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if not item or item[0] <= time.monotonic():
            if item:
                _CACHE.pop(key, None)
            return None
        value = item[1]
        return value.copy(deep=True) if isinstance(value, pd.DataFrame) else value


def _cache_set(key: Tuple, value, ttl: int) -> None:
    stored = value.copy(deep=True) if isinstance(value, pd.DataFrame) else value
    with _CACHE_LOCK:
        # Leak guard (owner 2026-12-21: «هیچ نشتی نباید در منابع وجود داشته
        # باشه»): expire stale entries first, then evict oldest-inserted until
        # the cache fits its hard cap.  Reads already drop expired keys.
        if len(_CACHE) >= _CACHE_MAX_ENTRIES:
            now = time.monotonic()
            for stale in [k for k, (exp, _v) in _CACHE.items() if exp <= now]:
                _CACHE.pop(stale, None)
            while len(_CACHE) >= _CACHE_MAX_ENTRIES:
                _CACHE.pop(next(iter(_CACHE)), None)
        _CACHE[key] = (time.monotonic() + ttl, stored)


def _get_impl(path: str, params: Optional[Dict] = None) -> Optional[Dict]:
    try:
        _throttle()
        response = _SESSION.get(f"{BASE_URL}{path}", params=params or {}, timeout=_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return None
    if not isinstance(payload, dict) or not payload.get("success"):
        return None
    return payload.get("data")


def _get(path: str, params: Optional[Dict] = None) -> Optional[Dict]:
    from runtime_cost_guard import cost_span
    with cost_span("network_fetch", lane="ourbit", operation=str(path or "get")):
        return _get_impl(path, params)


def to_ourbit_symbol(symbol: str) -> Optional[str]:
    """SOLUSDT -> SOL_USDT (USDT-quoted instruments only)."""
    symbol = (symbol or "").upper().strip()
    if symbol.endswith("USDT") and len(symbol) > 4:
        return f"{symbol[:-4]}_USDT"
    return None


def from_ourbit_symbol(symbol: str) -> str:
    return (symbol or "").replace("_", "").upper()


def get_contract_details(force: bool = False) -> Dict[str, Dict]:
    """Tradeable Ourbit contracts keyed by normalized scanner symbol.

    Ticker rows do not carry the venue's asset taxonomy.  Keeping the detail
    payload lets the universe distinguish native crypto from tokenized stocks,
    ETFs, metals and energy contracts before any of them consume a scanner
    seat.  The public endpoint is cached for six hours.
    """
    global _CONTRACT_SYMBOLS, _CONTRACT_DETAILS, _CONTRACT_FETCHED_AT
    with _CONTRACT_LOCK:
        fresh = (
            _CONTRACT_DETAILS is not None
            and time.monotonic() - _CONTRACT_FETCHED_AT < 6 * 3600
        )
        if fresh and not force:
            return {key: dict(value) for key, value in _CONTRACT_DETAILS.items()}
        data = _get("/api/v1/contract/detail")
        details: Dict[str, Dict] = {}
        raw_symbols = set()
        for item in data or []:
            raw = str(item.get("symbol", "")).upper()
            if not raw.endswith("_USDT"):
                continue
            # state 0 = enabled on MEXC-style engines; apiAllowed when present.
            state = item.get("state")
            api_allowed = item.get("apiAllowed", True)
            if state not in (None, 0) or not api_allowed:
                continue
            normalized = from_ourbit_symbol(raw)
            if not normalized:
                continue
            details[normalized] = dict(item)
            raw_symbols.add(raw)
        if details:
            _CONTRACT_DETAILS = details
            _CONTRACT_SYMBOLS = raw_symbols
            _CONTRACT_FETCHED_AT = time.monotonic()
        return {key: dict(value) for key, value in (_CONTRACT_DETAILS or {}).items()}


def get_contract_symbols(force: bool = False) -> set:
    """Cached tradeable raw symbols (e.g. ``BTC_USDT``), returned by value.

    Do not rebuild this set through ``get_contract_details`` on every candle
    request: that historical path copied the full catalogue and every nested
    contract dict hundreds of times per discovery pass.
    """
    with _CONTRACT_LOCK:
        fresh = (_CONTRACT_SYMBOLS is not None
                 and time.monotonic() - _CONTRACT_FETCHED_AT < 6 * 3600)
    if force or not fresh:
        get_contract_details(force=force)
    with _CONTRACT_LOCK:
        return set(_CONTRACT_SYMBOLS or set())


def ourbit_listed(symbol: str) -> bool:
    """O(1) membership check against the six-hour contract snapshot."""
    ob = to_ourbit_symbol(symbol)
    if not ob:
        return False
    with _CONTRACT_LOCK:
        fresh = (_CONTRACT_SYMBOLS is not None
                 and time.monotonic() - _CONTRACT_FETCHED_AT < 6 * 3600)
    if not fresh:
        get_contract_details()
    with _CONTRACT_LOCK:
        return ob in (_CONTRACT_SYMBOLS or set())


def _parse_klines(data: Dict) -> Optional[pd.DataFrame]:
    if not data or not data.get("time"):
        return None
    try:
        df = pd.DataFrame(
            {
                "timestamp": pd.to_datetime(pd.to_numeric(data["time"]), unit="s", utc=True),
                "open": pd.to_numeric(data["open"], errors="coerce"),
                "high": pd.to_numeric(data["high"], errors="coerce"),
                "low": pd.to_numeric(data["low"], errors="coerce"),
                "close": pd.to_numeric(data["close"], errors="coerce"),
                "volume": pd.to_numeric(data.get("vol") or data.get("volume"), errors="coerce"),
                "turnover": pd.to_numeric(data.get("amount"), errors="coerce"),
            }
        )
    except Exception:
        return None
    df["timestamp"] = df["timestamp"].dt.tz_localize(None)
    if df["turnover"].isna().all():
        df["turnover"] = df["volume"] * df["close"]
    return df.dropna(subset=["open", "high", "low", "close"]).drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)


def _aggregate_ourbit_2h(hourly: Optional[pd.DataFrame], *,
                         include_partial_last: bool = False) -> Optional[pd.DataFrame]:
    """Fold the native 1h Ourbit tape into UTC-aligned 2h candles.

    Candle timestamps are opens.  Every historical bucket must contain the
    exact ``HH:00`` and ``HH+1:00`` pair; a truncated first bucket is always
    discarded.  The final partial bucket is returned only for an explicit
    ``closed_only=False`` caller, matching the live-candle contract of native
    routes without ever presenting it as closed.
    """
    try:
        if hourly is None or hourly.empty:
            return None
        frame = hourly.copy()
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
        frame = (frame.dropna(subset=["timestamp", "open", "high", "low", "close"])
                 .drop_duplicates("timestamp").sort_values("timestamp"))
        if frame.empty:
            return None
        frame["_bucket"] = frame["timestamp"].dt.floor("2h")
        rows: List[Dict] = []
        buckets = list(frame.groupby("_bucket", sort=True))
        for index, (bucket, group) in enumerate(buckets):
            group = group.sort_values("timestamp")
            stamps = list(group["timestamp"])
            complete = (
                len(group) == 2
                and stamps[0] == bucket
                and stamps[1] == bucket + pd.Timedelta(hours=1)
            )
            is_last = index == len(buckets) - 1
            if not complete and not (include_partial_last and is_last and index > 0):
                continue
            row = {
                "timestamp": pd.Timestamp(bucket).tz_localize(None),
                "open": float(group["open"].iloc[0]),
                "high": float(group["high"].max()),
                "low": float(group["low"].min()),
                "close": float(group["close"].iloc[-1]),
                "volume": float(group["volume"].sum()) if "volume" in group else 0.0,
            }
            if "turnover" in group:
                row["turnover"] = float(group["turnover"].sum())
            rows.append(row)
        return pd.DataFrame(rows) if rows else None
    except Exception:
        return None


def get_ourbit_klines(
    symbol: str,
    interval: str,
    limit: int = 200,
    closed_only: bool = True,
    end_s: Optional[int] = None,
    use_cache: bool = True,
) -> Optional[pd.DataFrame]:
    interval = str(interval or "").lower()
    ob_symbol = to_ourbit_symbol(symbol)
    if not ob_symbol or interval not in TF_SECONDS:
        return None
    requested = min(max(int(limit), 1), 2000)

    # The public Ourbit endpoint has no valid 2h interval.  Direct callers must
    # stay on the execution venue just like bundle callers, so use two native
    # 1h candles instead of falling through to Bybit after a predictable 600.
    if interval == "2h":
        key = ("ob_kline", ob_symbol, interval, requested, closed_only, end_s)
        if end_s is None and use_cache:
            cached = _cache_get(key)
            if cached is not None:
                return cached
        hourly_limit = min(2000, requested * 2 + 2)
        hourly = get_ourbit_klines(
            symbol, "1h", limit=hourly_limit, closed_only=closed_only,
            end_s=end_s, use_cache=use_cache,
        )
        frame = _aggregate_ourbit_2h(
            hourly, include_partial_last=not closed_only)
        if frame is None or frame.empty:
            return None
        frame = frame.iloc[-requested:].reset_index(drop=True)
        if end_s is None and use_cache:
            _cache_set(key, frame, _closed_ttl(interval) if closed_only else 45)
        return frame

    if interval not in TF_MAP:
        return None
    fetch = min(requested + (1 if closed_only and end_s is None else 0), 2000)
    params: Dict[str, object] = {"interval": TF_MAP[interval], "limit": fetch}
    if end_s is not None:
        params["end"] = int(end_s)
        params["start"] = int(end_s) - fetch * TF_SECONDS[interval]
    key = ("ob_kline", ob_symbol, interval, requested, closed_only, end_s)
    if end_s is None and use_cache:
        cached = _cache_get(key)
        if cached is not None:
            return cached
    data = _get(f"/api/v1/contract/kline/{ob_symbol}", params)
    df = _parse_klines(data or {})
    if df is None or df.empty:
        return None
    if closed_only and end_s is None and len(df) > 1:
        df = df.iloc[:-1].reset_index(drop=True)
    if len(df) > requested:
        df = df.iloc[-requested:].reset_index(drop=True)
    if end_s is None and use_cache:
        # Round 15: a closed candle is immutable until its own TF closes.
        _cache_set(key, df, _closed_ttl(interval) if closed_only else 45)
    return df


def get_ourbit_tickers(use_cache: bool = True) -> List[Dict]:
    """Venue tickers; execution monitor may explicitly bypass the 60s cache."""
    key = ("ob_tickers",)
    cached = _cache_get(key) if use_cache else None
    if cached is not None:
        return [dict(item) for item in cached]
    data = _get("/api/v1/contract/ticker")
    rows: List[Dict] = []
    for item in data or []:
        last = _f(item.get("lastPrice"))
        bid = _f(item.get("bid1"))
        ask = _f(item.get("ask1"))
        spread_pct = ((ask - bid) / ((ask + bid) / 2) * 100) if bid > 0 and ask > bid else None
        rows.append(
            {
                "symbol": from_ourbit_symbol(str(item.get("symbol", ""))),
                "ourbit_symbol": str(item.get("symbol", "")).upper(),
                "last_price": last,
                "turnover24h": _f(item.get("amount24")),
                "volume24h": _f(item.get("volume24")),
                "spread_pct": spread_pct,
                "funding_rate": _f(item.get("fundingRate")),
                "open_interest": _f(item.get("holdVol")) * last if last else 0.0,
                "price_change_24h": _f(item.get("riseFallRate")) * 100,
            }
        )
    if rows:
        _cache_set(key, rows, 60)
    return rows


def get_ourbit_hot_contracts(limit: int = 100,
                             use_cache: bool = True) -> List[Dict]:
    """Official Ourbit Hot/Trending futures order (not a turnover proxy).

    The endpoint exposes at most 100 contracts and may mix native crypto with
    tokenized equities, ETFs, metals and energy.  This client preserves the raw
    venue rank and flags; the universe taxonomy is solely responsible for
    deciding which rows may consume crypto seats.
    """
    requested = min(100, max(1, int(limit or 100)))
    key = ("ob_hot_contracts", 100)
    cached = _cache_get(key) if use_cache else None
    if cached is not None:
        return [dict(item) for item in cached[:requested]]
    data = _get("/api/v1/contract/hotContracts", {"limit": 100})
    rows: List[Dict] = []
    for venue_rank, raw in enumerate(data or [], start=1):
        if not isinstance(raw, dict):
            continue
        venue_symbol = str(raw.get("symbol") or "").upper()
        symbol = from_ourbit_symbol(venue_symbol)
        if not symbol.endswith("USDT") or len(symbol) <= 4:
            continue
        movement = _f(raw.get("riseFallRate")) * 100.0
        rows.append({
            "symbol": symbol,
            "ourbit_symbol": venue_symbol,
            "base_coin": str(raw.get("baseCoin") or symbol[:-4]).upper(),
            "quote_coin": str(raw.get("quoteCoin") or "USDT").upper(),
            "last_price": _f(raw.get("lastPrice")),
            "price_change_24h": movement,
            "market_movement": ("UP" if movement > 0 else
                                "DOWN" if movement < 0 else "FLAT"),
            "trending_rank": venue_rank,
            "hot_rank": venue_rank,
            "is_hot": bool(raw.get("isHot")),
            "is_new": bool(raw.get("isNew")),
            "rank_source": "OURBIT_HOT_CONTRACTS",
        })
    if rows:
        _cache_set(key, rows, 60)
    return [dict(item) for item in rows[:requested]]


def _f(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def rank_ourbit_futures(rows: List[Dict], limit: int = 100) -> List[Dict]:
    """Return the exact liquid Ourbit USDT-futures leaderboard.

    ``turnover24h`` is the primary venue-volume truth.  Contract volume,
    absolute 24-hour movement and a valid last price are deterministic
    tie-breakers, so the scanner receives price + trend/movement context with
    every ranked symbol instead of substituting a market-cap list from another
    venue.  Invalid/non-USDT ticker rows never consume one of the 100 seats.
    """
    eligible: List[Dict] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        symbol = str(raw.get("symbol") or "").replace("_", "").upper()
        last = _f(raw.get("last_price", raw.get("lastPrice")))
        turnover = _f(raw.get("turnover24h", raw.get("amount24")))
        volume = _f(raw.get("volume24h", raw.get("volume24")))
        movement = _f(raw.get("price_change_24h", raw.get("riseFallRate")))
        if not symbol.endswith("USDT") or len(symbol) <= 4 or last <= 0 or turnover < 0:
            continue
        item = dict(raw)
        item.update({
            "symbol": symbol,
            "last_price": last,
            "turnover24h": turnover,
            "volume24h": volume,
            "price_change_24h": movement,
            "market_movement": ("UP" if movement > 0 else
                                "DOWN" if movement < 0 else "FLAT"),
        })
        eligible.append(item)
    eligible.sort(
        key=lambda item: (
            -float(item["turnover24h"]),
            -float(item["volume24h"]),
            -abs(float(item["price_change_24h"])),
            -float(item["last_price"]),
            str(item["symbol"]),
        )
    )
    ranked = eligible[:max(0, int(limit))]
    for rank, item in enumerate(ranked, start=1):
        item["ourbit_rank"] = rank
        item["rank_source"] = "OURBIT_FUTURES_24H"
    return ranked
