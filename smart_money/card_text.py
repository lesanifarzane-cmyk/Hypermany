"""Shared card-text polish (owner rule 2026-12-19).

Every line header in every card gets bold markup; live-price lines carry a
dedicated emoji in the formatters themselves. This helper bolds the plain
``• label:`` / ``emoji label:`` prefixes so all pipelines (wallets, VSM,
spot hunter, Ourbit innovation) stay consistent without touching the
historical ``bot/messages_v7.py`` card contracts.
"""
from __future__ import annotations

import re

_LINE_LABEL_RE = re.compile(
    r"^([•]\s*|[^\w\s]{1,4}\s+)(?!<b>)([^:<\n]{1,48}:)", re.M)


def bold_line_labels(text: str) -> str:
    """Bold every un-bolded line-header label (``• حد ضرر اولیه:`` etc.)."""
    return _LINE_LABEL_RE.sub(
        lambda m: f"{m.group(1)}<b>{m.group(2)}</b>", text)


# ── live price at SEND/RENDER time (owner 2026-12-21) ───────────────────
# «قیمت لایو روی کارتها باید واقعی باشه … طبق لحظه‌ای که کارت اعلام میشه».
# One shared, thread-safe, multi-venue lookup with a tiny 8s micro-cache so
# every card formatter (spot, wallets, VSM, innovation, 2h reports) and the
# chart live-candle machinery read the SAME real price.

import threading as _threading
import time as _time

_LIVE_LOCK = _threading.Lock()
_LIVE_CACHE: dict[str, tuple[float, float]] = {}   # symbol -> (price, exp)
_LIVE_TTL_S = 8.0
_FRESH_RETRY_AT: dict[str, float] = {}

_PRICE_KEYS = ("last_price", "lastPrice", "price", "close")


def _symbol_variants(symbol: str) -> list[str]:
    sym = str(symbol or "").strip().upper().replace("_", "")
    if not sym:
        return []
    out = [sym]
    if not sym.endswith("USDT"):
        out.append(sym + "USDT")
    if sym.endswith("USDT") and len(sym) > 4:
        out.append(sym[:-4])
    return out


def _row_price(row) -> float:
    for key in _PRICE_KEYS:
        try:
            val = float(row.get(key) or 0.0)
        except (TypeError, ValueError, AttributeError):
            val = 0.0
        if val > 0:
            return val
    return 0.0


def fetch_live_price(symbol: str, *, fallback: float = 0.0) -> float:
    """Real market price for ``symbol`` at CALL time (0.0 only if unknown)."""
    variants = _symbol_variants(symbol)
    if not variants:
        return float(fallback or 0.0)
    now = _time.monotonic()
    with _LIVE_LOCK:
        for sym in variants:
            item = _LIVE_CACHE.get(sym)
            if item and item[1] > now:
                cached = float(item[0])
                return cached if cached > 0 else float(fallback or 0.0)
    # Test/off switch: never touch the network when explicitly disabled.
    import os as _os
    if _os.environ.get("HYPERMANY_LIVE_PRICE_NET", "1") == "0":
        return float(fallback or 0.0)
    price = 0.0
    # 1) Ourbit venue map (cached rows first, then at most one fresh retry
    #    per 10s so an unknown symbol can never hammer the venue).
    try:
        from data.ourbit import get_ourbit_tickers
        rows = []
        try:
            rows = get_ourbit_tickers(use_cache=True) or ()
        except Exception:
            rows = ()
        hit = next((r for r in rows
                    if str(r.get("symbol") or "").upper() in variants), None)
        if hit is None:
            last = _FRESH_RETRY_AT.get("ourbit", 0.0)
            if now - last >= 10.0:
                _FRESH_RETRY_AT["ourbit"] = now
                try:
                    rows = get_ourbit_tickers(use_cache=False) or ()
                except Exception:
                    rows = ()
                hit = next((r for r in rows
                            if str(r.get("symbol") or "").upper() in variants),
                           None)
        if hit is not None:
            price = _row_price(hit)
    except Exception:
        price = 0.0
    # 2) Bybit map (raw v5 rows use camelCase ``lastPrice``); linear + spot.
    if price <= 0:
        try:
            from data.fetcher import get_tickers
            for category in ("linear", "spot"):
                try:
                    rows = get_tickers(category=category) or ()
                except Exception:
                    continue
                hit = next((r for r in rows
                            if str(r.get("symbol") or "").upper() in variants),
                           None)
                if hit is not None:
                    price = _row_price(hit)
                    if price > 0:
                        break
        except Exception:
            price = 0.0
    if price <= 0:
        # Negative cache too: an unknown symbol must NOT hammer the venues
        # once per call (card builders call this on every format).
        with _LIVE_LOCK:
            _LIVE_CACHE[variants[0]] = (0.0, now + _LIVE_TTL_S)
        return float(fallback or 0.0)
    with _LIVE_LOCK:
        if len(_LIVE_CACHE) > 512:
            for stale in [k for k, (_p, exp) in _LIVE_CACHE.items()
                          if exp <= now]:
                _LIVE_CACHE.pop(stale, None)
            while len(_LIVE_CACHE) > 512:
                _LIVE_CACHE.pop(next(iter(_LIVE_CACHE)), None)
        _LIVE_CACHE[variants[0]] = (price, now + _LIVE_TTL_S)
    return price


def live_price_line_fa(symbol: str, price: float) -> str:
    """The bold 💰 live-price line printed directly under the symbol."""
    try:
        shown = f"{float(price):,.2f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        shown = "—"
    return f"💰 <b>قیمت لایو:</b> <code>{shown}</code>"
