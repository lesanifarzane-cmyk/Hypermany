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


def duration_fa(ms: float) -> str:
    """Human Persian position age (owner 2026-12-26: duration on every
    hit/final card)."""
    total_min = int(max(0.0, float(ms or 0.0)) // 60_000)
    if total_min < 1:
        return "کمتر از یک دقیقه"
    if total_min < 60:
        return f"{total_min} دقیقه"
    hours, mins = divmod(total_min, 60)
    if hours < 24:
        return f"{hours} ساعت" + (f" و {mins} دقیقه" if mins else "")
    days, hours = divmod(hours, 24)
    return f"{days} روز" + (f" و {hours} ساعت" if hours else "")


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
    # 2) Ourbit Spot map (same price family, used by the Spot/Innovation cards).
    if price <= 0:
        try:
            from data.ourbit_spot import get_ourbit_spot_symbols
            rows = get_ourbit_spot_symbols() or ()
            hit = next((r for r in rows
                        if str(r.get("symbol") or "").upper() in variants
                        or str(r.get("base") or "").upper() in variants), None)
            if hit is not None:
                price = _row_price(hit)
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
        shown = float(price or 0.0)
    except (TypeError, ValueError):
        shown = 0.0
    text = format_price_exact(shown)
    return f"💰 <b>قیمت لایو:</b> <code>{text}</code>"


# ── symbol emojis (owner rule 2026-12-22: every card carries a coin glyph) ──
_SYMBOL_EMOJI = {
    "BTC": "₿", "ETH": "Ξ", "USDT": "₮", "USDC": "💵", "BNB": "🟨", "SOL": "◎",
    "DOGE": "🐶", "SHIB": "🐕", "XRP": "💎", "ADA": "₳", "TRX": "🟧", "LTC": "Ł",
    "DOT": "🟣", "LINK": "⬡", "ATOM": "⚛️", "UNI": "🦄", "ICP": "🌐", "SUI": "◈",
    "APT": "🔷", "ARB": "🟦", "OP": "🟠", "INJ": "💉", "NEAR": "✨", "FIL": "📀",
    "AVAX": "🔺", "GALA": "\U0001f48e", "TON": "💎", "RENDER": "\U0001f3a5",
    "FET": "\U0001f916", "PEPE": "\U0001f436", "BONK": "\U0001f435", "FLOKI": "\U0001f436",
    "AAVE": "\U0001f48e", "ALGO": "🔑", "VET": "🔺", "XLM": "\U0001f3f7\ufe0f",
    "HBAR": "💎", "IMX": "⚙️", "GRT": "\U0001f3b2", "STX": "\U0001f310",
    "AAVE": "\U0001f48e", "SUSHI": "\U0001f345", "WLD": "\U0001f30d",
    "JUP": "\U0001fa7f", "KAS": "📦", "ENS": "\U0001f193", "SEI": "\U0001f6e2",
    "TIA": "\U0001fa87", "RUNE": "\U0001f314", "MKR": "\U0001f504", "LDO": "🌿",
    "DYDX": "\U0001f4c8", "PENDLE": "\U0001fa99", "ONDO": "\U0001f4f8",
}


def symbol_coin_emoji(symbol: str) -> str:
    """Coin glyph for a symbol (default 🪙). Never raises."""
    raw = str(symbol or "").strip().upper().replace("_", "")
    base = raw[:-4] if raw.endswith("USDT") and len(raw) > 4 else raw
    return _SYMBOL_EMOJI.get(base, "🪙")


def symbol_emoji_label(symbol: str) -> str:
    """Emoji-bearing symbol for card headers (``₿ BTC``)."""
    return f"{symbol_coin_emoji(symbol)} {str(symbol or '').strip().upper().replace('_', '')}"


def format_price_exact(value: Any) -> str:
    """Exact mantissa price: no silent 2dp rounding, no noisy zeros.

    0.0000032 -> ``0.0000032`` · 0.0537 -> ``0.0537`` · 12_345.67 ->
    ``12,345.67``. Zero stays ``0``.
    """
    try:
        v = abs(float(value or 0.0))
    except (TypeError, ValueError):
        return "—"
    if v <= 0:
        return "0"
    text = f"{v:,.10f}".rstrip("0").rstrip(".")
    return text or "0"


def live_price_line_exact(symbol: str, price: float) -> str:
    return f"💰 <b>قیمت لایو:</b> <code>{format_price_exact(price)}</code>"
