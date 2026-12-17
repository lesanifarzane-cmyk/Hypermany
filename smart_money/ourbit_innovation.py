"""Private ``Ourbit Innovation Zone`` exclusive-listing & volatility monitor.

ULTRA-HIGH-RISK / STRICTLY PRIVATE (owner-only), routed to the retired legacy
short-TF Pinwall confirmation channel (``CHAT_ID_TF_15M_1H``).

Capabilities:
1. Pre-listing & launch timers via Ourbit ``site_info/notice`` + SSR article
   HTML parsing (Deposit / Trading / Withdrawal UTC & Tehran times, chain &
   contract address) plus cached ``spot/market/symbols`` fallback.
2. Strict **Ourbit-only exclusivity** check combining Binance Vision, MEXC Spot,
   and ``listedon.org/en/ticker/<sym>`` + ``listedon.org/en/exchange/ourbit``.
   Multi-exchange tokens (e.g. also on LBank/MEXC/BingX) are rejected or, if
   listed elsewhere later, immediately flagged and removed from tracking.
3. Delisting / ST notice alerts for tracked tokens.
4. Post-listing ``Min15`` bottom-accumulation & top-dump volume spike alerts
   (verified with ``deals`` buy/sell dominance) and ``Min60`` Tehran-time
   pump/dump hour-of-day pattern statistics.

State is stored in RAM + one compact ``bot_kv`` entry
``sm_ourbit_innovation:state_v1`` (written only when state changes).
"""
from __future__ import annotations

import html
import logging
import re
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from data.ourbit_spot import (
    get_binance_spot_base_set,
    get_mexc_spot_base_set,
    get_ourbit_article_html,
    get_ourbit_notices,
    get_ourbit_spot_deals,
    get_ourbit_spot_klines,
    get_ourbit_spot_symbols,
    is_pure_crypto_spot_asset,
)

logger = logging.getLogger("smart_money.ourbit_innovation")
_CARD_SEP = "━━━━━━━━━━━━━━━━━━"
_KV_STATE_KEY = "sm_ourbit_innovation:state_v1"
_TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))
_LISTEDON_BASE = "https://listedon.org"

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
})
_SESSION.mount(
    "https://",
    HTTPAdapter(
        max_retries=Retry(total=1, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504)),
        pool_connections=4,
        pool_maxsize=4,
    ),
)

_HTML_CACHE: dict[str, tuple[float, tuple[int, str]]] = {}


@dataclass(frozen=True)
class OurbitInnovationConfig:
    enabled: bool = True
    interval_seconds: int = 300
    initial_delay_seconds: int = 180
    max_tracked_tokens: int = 25
    max_token_age_days: int = 45
    active_volume_keep_usd: float = 100_000.0
    recheck_exclusivity_minutes: int = 60
    catalog_probe_per_step: int = 3
    catalog_wakeup_min_24h_usd: float = 150_000.0
    catalog_wakeup_min_vol_chg_pct: float = 300.0
    catalog_wakeup_min_rate_24h: float = 0.25
    spike_vol_ratio: float = 3.5
    spike_min_vol_usd: float = 8_000.0
    ignition_vol_ratio: float = 10.0
    ignition_min_vol_usd: float = 25_000.0
    ignition_big_vol_usd: float = 100_000.0
    ignition_big_vol_ratio: float = 6.0
    spike_cooldown_hours: float = 3.0
    hour_stats_min_bars: int = 24


_LISTING_TITLE_RE = re.compile(
    r"(?:will\s+list|lists?|initial\s+listing|new\s+listing|list\s+.*\bin\s+(?:the\s+)?innovation\s+zone)",
    re.IGNORECASE,
)
_DELIST_TITLE_RE = re.compile(
    r"\b(?:delist|delisting|remove|removal|suspend|suspension|special\s+treatment|st\s+warning)\b",
    re.IGNORECASE,
)
_NON_SPOT_TITLE_RE = re.compile(
    r"\b(?:futures|perpetual|usdt-m|coin-m|contract|copy\s+trad|leverage|margin|"
    r"stock|ondo|xstock|bstock|etf|maintenance|upgrade|airdrop\s+winner|trading\s+competition)\b",
    re.IGNORECASE,
)
_PAREN_TICKER_RE = re.compile(r"\(([A-Z0-9]{2,14})\)")
_PAIR_TICKER_RE = re.compile(r"\b([A-Z0-9]{2,14})\s*[/_\-]\s*USDT\b")
_IGNORE_TICKERS = frozenset({
    "USDT", "USDC", "USD", "UTC", "SPOT", "NEW", "HOT", "APP", "API", "VIP",
    "KYC", "FAQ", "ST", "ETF", "RWA", "ONDO", "AI", "DEFI", "MEME", "NFT",
    "BSC", "ETH", "SOL", "BASE", "ARB", "OP", "ERC20", "BEP20", "SPL", "TRC20",
    "TON", "SUI", "AVAX", "POL", "OURBIT", "GMT", "EST",
})


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=False)


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<script\b[^>]*>.*?</script>", " ", raw or "", flags=re.IGNORECASE | re.DOTALL)
    txt = re.sub(r"<style\b[^>]*>.*?</style>", " ", txt, flags=re.IGNORECASE | re.DOTALL)
    txt = re.sub(r"<(?:br|p|div|li|tr|h[1-6]|td|th)\b[^>]*>", "\n", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    txt = re.sub(r"[ \t\r\f\v]+", " ", txt)
    txt = re.sub(r"\n\s*\n+", "\n", txt)
    return txt.strip()


def _fmt_price(px: float) -> str:
    v = abs(float(px or 0.0))
    if v <= 0:
        return "0"
    if v >= 100:
        return f"{v:,.2f}"
    if v >= 1:
        return f"{v:.4f}".rstrip("0").rstrip(".")
    if v >= 0.01:
        return f"{v:.5f}".rstrip("0").rstrip(".")
    if v >= 0.0001:
        return f"{v:.7f}".rstrip("0").rstrip(".")
    return f"{v:.10f}".rstrip("0").rstrip(".")


def _fmt_usd(val: float) -> str:
    v = abs(float(val or 0.0))
    if v >= 1_000_000:
        return f"${v / 1_000_000:.2f}M"
    if v >= 1_000:
        return f"${v / 1_000:.1f}K"
    return f"${v:.0f}"


def _fmt_utc_tehran(ts_ms: int) -> tuple[str, str]:
    if ts_ms <= 0:
        return "نامشخص", "نامشخص"
    dt_utc = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
    dt_thr = dt_utc.astimezone(_TEHRAN_TZ)
    return dt_utc.strftime("%Y-%m-%d %H:%M UTC"), dt_thr.strftime("%Y-%m-%d %H:%M")


def _fmt_countdown(delta_ms: int) -> str:
    sec = max(0, int(delta_ms // 1000))
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts = []
    if days:
        parts.append(f"{days} روز")
    if hours:
        parts.append(f"{hours} ساعت")
    if mins or not parts:
        parts.append(f"{mins} دقیقه")
    return " و ".join(parts)


def _parse_utc_timestamp_ms(text: str) -> int:
    """Parse common UTC datetime strings from Ourbit SSR announcement HTML."""
    s = str(text or "").strip()
    if not s:
        return 0
    # 2026-12-16 13:40 (UTC) or 2026-12-16 13:40:00 UTC or 2026/12/16 13:40
    m = re.search(
        r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})[,\sT]+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*\(?UTC\)?",
        s, re.IGNORECASE,
    )
    if m:
        y, mo, d, hh, mm, ss = (int(m.group(i) or 0) for i in range(1, 7))
        try:
            return int(datetime(y, mo, d, hh, mm, ss, tzinfo=timezone.utc).timestamp() * 1000)
        except ValueError:
            pass
    # December 16, 2026, 13:40 (UTC) or Dec 16, 2026 13:40 UTC
    m2 = re.search(
        r"([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})[,\s]+(\d{1,2}):(\d{2})\s*\(?UTC\)?",
        s, re.IGNORECASE,
    )
    if m2:
        mon_raw, d, y, hh, mm = m2.group(1), int(m2.group(2)), int(m2.group(3)), int(m2.group(4)), int(m2.group(5))
        for fmt in ("%B", "%b"):
            try:
                mo = datetime.strptime(mon_raw[:3] if fmt == "%b" else mon_raw, fmt).month
                return int(datetime(y, mo, d, hh, mm, tzinfo=timezone.utc).timestamp() * 1000)
            except ValueError:
                continue
    return 0


def classify_notice(title: str) -> tuple[str, list[str]]:
    """Classify an Ourbit announcement title into ``('LISTING'|'DELIST'|'OTHER', [bases])``."""
    t = str(title or "").strip()
    if not t:
        return "OTHER", []
    kind = "OTHER"
    if _DELIST_TITLE_RE.search(t):
        kind = "DELIST"
    elif _LISTING_TITLE_RE.search(t) and not _NON_SPOT_TITLE_RE.search(t):
        kind = "LISTING"
    if kind == "OTHER":
        return "OTHER", []
    # For listings, require either Spot/USDT/Innovation/Initial or explicit paren ticker.
    if kind == "LISTING" and not re.search(
        r"\b(?:spot|usdt|innovation|initial|assessment)\b", t, re.IGNORECASE
    ) and not _PAREN_TICKER_RE.search(t):
        return "OTHER", []
    found: list[str] = []
    for rx in (_PAIR_TICKER_RE, _PAREN_TICKER_RE):
        for m in rx.finditer(t):
            sym = m.group(1).strip().upper()
            if sym and sym not in _IGNORE_TICKERS and sym not in found:
                if is_pure_crypto_spot_asset(sym, full_name=t):
                    found.append(sym)
    return kind, found


def parse_ourbit_listing_article(html_text: str, base: str = "") -> dict[str, Any]:
    """Extract trading/deposit/withdrawal timestamps, pairs & contract from SSR HTML."""
    plain = _strip_html(html_text)
    sym = str(base or "").strip().upper()
    info: dict[str, Any] = {
        "trading_time_ms": 0,
        "deposit_time_ms": 0,
        "withdrawal_time_ms": 0,
        "trading_pair": f"{sym}/USDT" if sym else "",
        "contract_chain": "",
        "contract_address": "",
        "is_innovation_zone": bool(re.search(r"innovation\s+zone", plain, re.IGNORECASE)),
        "is_initial_listing": bool(re.search(r"initial\s+listing|world\s+premiere", plain, re.IGNORECASE)),
    }
    for line in plain.splitlines():
        ll = line.strip()
        if not ll:
            continue
        if info["trading_time_ms"] <= 0 and re.search(
            r"(?:trading\s+for|spot\s+trading|trading\s*:|trading\s+starts?)", ll, re.IGNORECASE
        ):
            ts = _parse_utc_timestamp_ms(ll)
            if ts > 0:
                info["trading_time_ms"] = ts
        if info["deposit_time_ms"] <= 0 and re.search(r"\bdeposits?\b", ll, re.IGNORECASE):
            ts = _parse_utc_timestamp_ms(ll)
            if ts > 0:
                info["deposit_time_ms"] = ts
        if info["withdrawal_time_ms"] <= 0 and re.search(r"\bwithdrawals?\b", ll, re.IGNORECASE):
            ts = _parse_utc_timestamp_ms(ll)
            if ts > 0:
                info["withdrawal_time_ms"] = ts
        if not info["contract_address"]:
            mc = re.search(
                r"contract\s+address(?:\s*\(([^)]{1,24})\))?\s*[:：]?\s*([A-Za-z0-9]{20,80})",
                ll, re.IGNORECASE,
            )
            if mc:
                info["contract_chain"] = str(mc.group(1) or "").strip()
                info["contract_address"] = str(mc.group(2) or "").strip()
    if info["trading_time_ms"] <= 0:
        # Fallback: check whole text near "Trading" within 120 chars.
        mt = re.search(r"trading[^.\n]{0,120}", plain, re.IGNORECASE)
        if mt:
            info["trading_time_ms"] = _parse_utc_timestamp_ms(mt.group(0))
    return info


_KNOWN_EXCHANGE_RE = re.compile(
    r"\b(Binance(?:\s+Futures)?|OKX(?:\s+Futures)?|Bybit(?:\s+Futures)?|Bitget(?:\s+Futures)?|"
    r"KuCoin(?:\s+Futures)?|Gate(?:\.io)?(?:\s+Futures)?|MEXC(?:\s+Futures)?|"
    r"HTX(?:\s+Futures)?|Huobi|Kraken|Coinbase|BingX(?:\s+Futures)?|"
    r"LBank|BitMart|Bitfinex|Poloniex|Crypto\.com|Upbit|Bithumb|Coinone|"
    r"Korbit|CoinW|XT(?:\.com)?|CoinEx|Phemex|AscendEX|Bitrue|DigiFinex|"
    r"Pionex|ProBit|WhiteBIT|Biconomy|Toobit|BloFin|WEEX|KCEX|Hotcoin|"
    r"Tapbit|Deepcoin|BTCC|BTSE|BiKing|P2B|Azbit|BigONE|Indodax|Bitkub|"
    r"Bitstamp|Gemini|WOO\s*X|HashKey|OSL|backpack|Hyperliquid|dYdX|"
    r"Ourbit(?:\s+Futures)?)\b",
    re.IGNORECASE,
)


def parse_listedon_ticker_html(html_text: str) -> dict[str, Any]:
    """Parse ``listedon.org/en/ticker/<sym>`` into active vs prior exchanges."""
    plain = _strip_html(html_text)
    if not plain:
        return {"found": False, "active_exchanges": [], "prior_exchanges": []}

    # Locate "Where to Trade ... Now" section before "Traded Before" / "Listing History".
    m_start = re.search(r"where\s+to\s+trade[^\n]{0,60}now", plain, re.IGNORECASE)
    m_before = re.search(r"traded\s+before|delisted\s+from|previously\s+traded", plain, re.IGNORECASE)
    active_chunk = ""
    prior_chunk = ""
    if m_start:
        end_idx = m_before.start() if (m_before and m_before.start() > m_start.end()) else (m_start.end() + 2500)
        # Also stop at common subsequent headings.
        sub = plain[m_start.end():end_idx]
        m_stop = re.search(r"\b(?:listing\s+history|price\s+chart|about\s+|similar\s+tokens)\b", sub, re.IGNORECASE)
        active_chunk = sub[:m_stop.start()] if m_stop else sub
    if m_before:
        sub_b = plain[m_before.end():m_before.end() + 1200]
        m_stop_b = re.search(r"\b(?:listing\s+history|price\s+chart|about\s+|disclaimer|©)\b", sub_b, re.IGNORECASE)
        prior_chunk = sub_b[:m_stop_b.start()] if m_stop_b else sub_b

    def _extract(chunk: str) -> list[str]:
        seen: list[str] = []
        for m in _KNOWN_EXCHANGE_RE.finditer(chunk):
            name = re.sub(r"\s+", " ", m.group(1).strip())
            key = name.lower()
            if key not in {s.lower() for s in seen}:
                seen.append(name)
        return seen

    active = _extract(active_chunk)
    prior = [e for e in _extract(prior_chunk) if e.lower() not in {a.lower() for a in active}]
    # Fallback: if header says "not traded" / 404.
    found = bool(m_start or active or prior or re.search(r"\b\d+\s+exchange", plain, re.IGNORECASE))
    return {"found": found, "active_exchanges": active, "prior_exchanges": prior}


def fetch_listedon_ticker_html(base: str, *, ttl_seconds: float = 3600.0,
                               getter: Callable | None = None) -> tuple[int, str]:
    slug = str(base or "").strip().lower()
    if not slug:
        return 0, ""
    url = f"{_LISTEDON_BASE}/en/ticker/{slug}"
    now = time.monotonic()
    cached = _HTML_CACHE.get(url)
    if cached is not None and (now - cached[0]) < ttl_seconds:
        return cached[1]
    fn = getter or _SESSION.get
    try:
        resp = fn(url, timeout=10)
        res = (int(resp.status_code), str(resp.text or "") if resp.status_code == 200 else "")
    except Exception:
        return 0, ""
    if len(_HTML_CACHE) > 200:
        for k in list(_HTML_CACHE)[:50]:
            _HTML_CACHE.pop(k, None)
    _HTML_CACHE[url] = (now, res)
    return res


_LISTEDON_DAY_RE = re.compile(
    r"\b(Today|Yesterday|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2})\b",
    re.IGNORECASE,
)


def _parse_listedon_rel_date_ms(label: str, hhmm: str, now_ms: int) -> int:
    ref = datetime.fromtimestamp(max(0, int(now_ms)) / 1000.0, tz=timezone.utc)
    lbl = str(label or "").strip()
    hh, mm = 0, 0
    if hhmm and ":" in hhmm:
        try:
            hh, mm = (int(x) for x in hhmm.split(":", 1))
        except ValueError:
            hh, mm = 0, 0
    low = lbl.lower()
    if low == "today":
        dt = ref.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return int(dt.timestamp() * 1000)
    if low == "yesterday":
        dt = (ref - timedelta(days=1)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        return int(dt.timestamp() * 1000)
    parts = lbl.split()
    if len(parts) == 2:
        try:
            mon = datetime.strptime(parts[0][:3], "%b").month
            day = int(parts[1])
            year = ref.year
            cand = datetime(year, mon, day, hh, mm, tzinfo=timezone.utc)
            if cand > ref + timedelta(days=3):
                cand = datetime(year - 1, mon, day, hh, mm, tzinfo=timezone.utc)
            return int(cand.timestamp() * 1000)
        except ValueError:
            pass
    return 0


def parse_listedon_ourbit_listings(
    html_text: str, *, now_ms: int | None = None,
) -> list[dict[str, Any]]:
    """Parse ``listedon.org/en/exchange/ourbit`` recent listings table.

    Extracts USDT pairs from the ``Listings on Ourbit`` section with whether
    ListedOn currently marks them ``only here`` (strictly exclusive to Ourbit)
    and ``first anywhere``.
    """
    plain = _strip_html(html_text)
    if not plain:
        return []
    m_start = re.search(r"listings\s+on\s+ourbit", plain, re.IGNORECASE)
    if not m_start:
        return []
    sub = plain[m_start.end():]
    m_stop = re.search(r"cryptocurrencies\s+trading\s+on\s+ourbit", sub, re.IGNORECASE)
    section = sub[:m_stop.start()] if m_stop else sub[:20_000]
    ref_ms = int(now_ms or time.time() * 1000)

    pair_matches = list(re.finditer(r"\b([A-Z0-9]{2,14})/USDT\b", section))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, pm in enumerate(pair_matches):
        base = pm.group(1).strip().upper()
        if not base or base in seen or base in _IGNORE_TICKERS:
            continue
        if not is_pure_crypto_spot_asset(base):
            continue
        prev_end = pair_matches[idx - 1].end() if idx > 0 else 0
        next_start = pair_matches[idx + 1].start() if idx + 1 < len(pair_matches) else len(section)
        before = section[prev_end:pm.start()]
        after = section[pm.end():min(next_start, pm.end() + 220)]
        after_low = after.lower()
        only_here = ("only here" in after_low) and ("already on" not in after_low) and ("then:" not in after_low)
        first_any = "first anywhere" in before.lower()
        day_hits = list(_LISTEDON_DAY_RE.finditer(section[:pm.start()]))
        time_hits = list(re.finditer(r"\b([01]\d|2[0-3]):([0-5]\d)\b", before))
        listed_ms = 0
        if day_hits:
            hhmm = f"{time_hits[-1].group(1)}:{time_hits[-1].group(2)}" if time_hits else "00:00"
            listed_ms = _parse_listedon_rel_date_ms(day_hits[-1].group(1), hhmm, ref_ms)
        seen.add(base)
        out.append({
            "base": base,
            "only_here": only_here,
            "first_anywhere": first_any,
            "listed_at_ms": listed_ms,
        })
    return out


def fetch_listedon_ourbit_listings(
    *, ttl_seconds: float = 3600.0, now_ms: int | None = None,
    getter: Callable | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """Fetch and parse ``listedon.org/en/exchange/ourbit`` (cached 1h)."""
    url = f"{_LISTEDON_BASE}/en/exchange/ourbit"
    now = time.monotonic()
    cached = _HTML_CACHE.get(url)
    if cached is not None and (now - cached[0]) < ttl_seconds:
        code, body = cached[1]
        if code == 200 and body:
            return True, parse_listedon_ourbit_listings(body, now_ms=now_ms)
        return False, []
    fn = getter or _SESSION.get
    try:
        resp = fn(url, timeout=12)
        code = int(resp.status_code)
        body = str(resp.text or "") if code == 200 else ""
    except Exception:
        return False, []
    _HTML_CACHE[url] = (now, (code, body))
    if code == 200 and body:
        return True, parse_listedon_ourbit_listings(body, now_ms=now_ms)
    return False, []


def check_ourbit_exclusivity(
    base: str,
    *,
    binance_bases: set[str],
    mexc_bases: set[str],
    listedon_fetcher: Callable[[str], tuple[int, str]] = fetch_listedon_ticker_html,
) -> dict[str, Any]:
    """Determine if ``base`` is strictly Ourbit-only.

    Returns ``{"status": "EXCLUSIVE"|"MULTI_EXCHANGE"|"PENDING_VERIFY",
               "other_exchanges": [...], "prior_exchanges": [...]}``.
    """
    sym = str(base or "").strip().upper()
    others: list[str] = []
    if sym in binance_bases:
        others.append("Binance")
    if sym in mexc_bases:
        others.append("MEXC")
    prior: list[str] = []
    code, body = listedon_fetcher(sym)
    parsed = parse_listedon_ticker_html(body) if code == 200 and body else {
        "found": False, "active_exchanges": [], "prior_exchanges": []
    }
    for ex in parsed["active_exchanges"]:
        el = ex.lower()
        if el.startswith("ourbit"):
            continue
        if el not in {o.lower() for o in others}:
            others.append(ex)
    prior = [e for e in parsed["prior_exchanges"] if not e.lower().startswith("ourbit")]

    if others:
        return {"status": "MULTI_EXCHANGE", "other_exchanges": others, "prior_exchanges": prior}
    if code == 200 and parsed["found"]:
        return {"status": "EXCLUSIVE", "other_exchanges": [], "prior_exchanges": prior}
    # 404 or temporary network miss on a brand-new pre-listing: keep pending and re-check.
    return {"status": "PENDING_VERIFY", "other_exchanges": [], "prior_exchanges": prior}


def detect_15m_volume_spike(
    bars_15m: Sequence[Mapping[str, float]],
    *,
    now_ms: int,
    high_24h: float = 0.0,
    low_24h: float = 0.0,
    min_vol_ratio: float = 3.5,
    min_vol_usd: float = 8_000.0,
    ignition_vol_ratio: float = 10.0,
    ignition_min_vol_usd: float = 25_000.0,
    ignition_big_vol_usd: float = 100_000.0,
    ignition_big_vol_ratio: float = 6.0,
    max_stale_minutes: float = 90.0,
) -> dict[str, Any] | None:
    """Detect bottom-accumulation, volume-ignition wakeup, or top-dump spike on 15m."""
    if len(bars_15m) < 16:
        return None
    last = bars_15m[-1]
    close_ms = int(last.get("close_time_ms") or (int(last.get("open_time_ms") or 0) + 899_999))
    idx = len(bars_15m) - 1 if now_ms >= close_ms else len(bars_15m) - 2
    if idx < 12:
        return None
    cur = bars_15m[idx]
    cur_close_ms = int(cur.get("close_time_ms") or (int(cur.get("open_time_ms") or 0) + 899_999))
    if cur_close_ms > 0 and max_stale_minutes > 0 and (now_ms - cur_close_ms) > int(max_stale_minutes * 60_000):
        return None
    prior = bars_15m[max(0, idx - 24):idx]
    o_px = float(cur.get("open") or 0.0)
    h_px = float(cur.get("high") or 0.0)
    l_px = float(cur.get("low") or 0.0)
    c_px = float(cur.get("close") or 0.0)
    vol = float(cur.get("volume_quote") or 0.0)
    if c_px <= 0 or o_px <= 0 or vol < min_vol_usd:
        return None
    p_vols = [float(b.get("volume_quote") or 0.0) for b in prior if float(b.get("volume_quote") or 0.0) > 0]
    if len(p_vols) < 10:
        return None
    raw_med_vol = statistics.median(p_vols)
    med_vol = max(200.0, raw_med_vol)
    vol_ratio = vol / med_vol
    if vol_ratio < min_vol_ratio:
        return None
    thin_prior_book = raw_med_vol < 2_000.0

    ref_low = min([x for x in [low_24h] + [float(b.get("low") or 0.0) for b in prior] if x > 0], default=l_px)
    ref_high = max([x for x in [high_24h] + [float(b.get("high") or 0.0) for b in prior] if x > 0], default=h_px)
    ret_pct = (c_px - o_px) / o_px * 100.0
    span = max(h_px - l_px, c_px * 1e-6)
    upper_wick = max(0.0, h_px - max(o_px, c_px)) / span
    from_low_pct = (c_px - ref_low) / ref_low * 100.0 if ref_low > 0 else 0.0
    from_high_pct = (ref_high - h_px) / ref_high * 100.0 if ref_high > 0 else 0.0
    drawdown_pct = (ref_high - c_px) / ref_high * 100.0 if ref_high > 0 else 0.0

    # Bottom accumulation: green bar, low upper wick, near low & well below high.
    if ret_pct >= 1.2 and upper_wick <= 0.42 and from_low_pct <= 35.0 and drawdown_pct >= 12.0:
        return {
            "kind": "BOTTOM_ACCUM",
            "bar_time_ms": int(cur.get("open_time_ms") or now_ms),
            "price": c_px,
            "vol_usd": vol,
            "med_vol_usd": raw_med_vol,
            "vol_ratio": vol_ratio,
            "ret_pct": ret_pct,
            "from_low_pct": from_low_pct,
            "drawdown_pct": drawdown_pct,
            "thin_prior_book": thin_prior_book,
        }

    # Volume ignition (wakeup from dormancy / breakout, e.g. PMM $19->$33 on $1.2M):
    # fires without requiring proximity to 24h low, carrying a thin-book warning.
    if (
        ret_pct >= 1.5
        and upper_wick <= 0.45
        and vol >= ignition_min_vol_usd
        and (
            vol_ratio >= ignition_vol_ratio
            or (vol >= ignition_big_vol_usd and vol_ratio >= ignition_big_vol_ratio)
        )
    ):
        return {
            "kind": "VOLUME_IGNITION",
            "bar_time_ms": int(cur.get("open_time_ms") or now_ms),
            "price": c_px,
            "vol_usd": vol,
            "med_vol_usd": raw_med_vol,
            "vol_ratio": vol_ratio,
            "ret_pct": ret_pct,
            "from_low_pct": from_low_pct,
            "drawdown_pct": drawdown_pct,
            "thin_prior_book": thin_prior_book,
        }

    # Top dump / rejection: near 24h high + sharp red bar or massive upper wick.
    if from_high_pct <= 16.0 and (ret_pct <= -3.0 or (upper_wick >= 0.55 and vol_ratio >= 4.5)):
        return {
            "kind": "TOP_DUMP",
            "bar_time_ms": int(cur.get("open_time_ms") or now_ms),
            "price": c_px,
            "vol_usd": vol,
            "med_vol_usd": raw_med_vol,
            "vol_ratio": vol_ratio,
            "ret_pct": ret_pct,
            "from_high_pct": from_high_pct,
            "upper_wick": upper_wick,
            "thin_prior_book": thin_prior_book,
        }
    return None


def compute_tehran_hour_stats(hourly_bars: Sequence[Mapping[str, float]],
                              min_bars: int = 24) -> dict[str, Any]:
    """Summarize active pump & dump hours in Tehran time (UTC+3:30)."""
    if len(hourly_bars) < min_bars:
        return {}
    buckets: dict[int, list[float]] = defaultdict(list)
    for b in hourly_bars:
        o = float(b.get("open") or 0.0)
        c = float(b.get("close") or 0.0)
        ts = int(b.get("open_time_ms") or 0)
        if o <= 0 or ts <= 0:
            continue
        hr = datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc).astimezone(_TEHRAN_TZ).hour
        buckets[hr].append((c - o) / o * 100.0)
    if not buckets:
        return {}
    avgs = [(hr, sum(vals) / len(vals), len(vals)) for hr, vals in buckets.items()]
    pump_hours = [hr for hr, avg, _ in sorted(avgs, key=lambda x: -x[1]) if avg > 0.5][:2]
    dump_hours = [hr for hr, avg, _ in sorted(avgs, key=lambda x: x[1]) if avg < -0.5][:2]
    return {"pump_hours": pump_hours, "dump_hours": dump_hours}


def _fmt_hours_list(hours: Sequence[int]) -> str:
    if not hours:
        return "داده کافی نیست"
    return "، ".join(f"{int(h):02d}:00" for h in hours)


def _private_footer() -> list[str]:
    return [
        _CARD_SEP,
        "هشدار: کانال خصوصی و صرفاً جهت بررسی شخصی است — ریسک نوسان و نقدشوندگی بسیار بالا.",
        "<b>Ourbit Innovation Zone</b> 🔒",
    ]


def format_innovation_listing_card(token: Mapping[str, Any], *, stage: str,
                                   now_ms: int) -> str:
    """Format PRE_LIST, REMINDER_30M, or LIVE_NOW card (strict RTL-safe)."""
    base = str(token.get("base") or "").upper()
    open_ms = int(token.get("open_time_ms") or 0)
    dep_ms = int(token.get("deposit_time_ms") or 0)
    wd_ms = int(token.get("withdrawal_time_ms") or 0)
    utc_s, thr_s = _fmt_utc_tehran(open_ms)
    ex_status = str(token.get("exclusivity") or "PENDING_VERIFY")
    prior = list(token.get("prior_exchanges") or ())
    chain = str(token.get("contract_chain") or "")
    addr = str(token.get("contract_address") or "")
    price = float(token.get("price") or 0.0)
    url = str(token.get("notice_url") or "")

    hdr_map = {
        "PRE_LIST": "🆕 <b>Ourbit Innovation Zone · PRE-LISTING</b>",
        "REMINDER_30M": "⏰ <b>Ourbit Innovation Zone · 30M COUNTDOWN</b>",
        "LIVE_NOW": "🚀 <b>Ourbit Innovation Zone · LIVE NOW</b>",
        "EXISTING_NEW": "🔎 <b>Ourbit Innovation Zone · EXCLUSIVE LISTING</b>",
    }
    ex_fa = (
        "تاییدشده — فعلاً فقط در Ourbit"
        if ex_status == "EXCLUSIVE"
        else "اولیه (در لیست صرافی‌های دیگر یافت نشد — بررسی مجدد خودکار)"
    )

    lines = [
        hdr_map.get(stage, "🆕 <b>Ourbit Innovation Zone</b>"),
        "<b>PRIVATE · ULTRA HIGH RISK</b> ⚠️",
        _CARD_SEP,
        f"🪙 <b>{_esc(base)}/USDT</b>",
        f"وضعیت انحصار: <b>{_esc(ex_fa)}</b>",
    ]
    if prior:
        lines.append(f"سابقه قبلی در صرافی‌های دیگر: <b>{_esc(', '.join(prior[:4]))}</b>")
    if open_ms > 0:
        lines.append(f"زمان شروع معاملات (تهران): <b>{thr_s}</b>")
        lines.append(f"زمان شروع معاملات (UTC): <code>{utc_s}</code>")
        if open_ms > now_ms:
            lines.append(f"تایمر باقی‌مانده: <b>{_fmt_countdown(open_ms - now_ms)}</b>")
        else:
            lines.append(f"مدت گذشته از لیست: <b>{_fmt_countdown(now_ms - open_ms)}</b>")
    if dep_ms > 0:
        _, d_thr = _fmt_utc_tehran(dep_ms)
        lines.append(f"زمان واریز (تهران): <b>{d_thr}</b>")
    if wd_ms > 0:
        _, w_thr = _fmt_utc_tehran(wd_ms)
        lines.append(f"زمان برداشت (تهران): <b>{w_thr}</b>")
    if price > 0:
        lines.append(f"قیمت فعلی: <code>{_fmt_price(price)}</code>")
    if addr:
        short_a = f"{addr[:8]}…{addr[-6:]}" if len(addr) > 18 else addr
        ch_txt = f" ({_esc(chain)})" if chain else ""
        lines.append(f"آدرس قرارداد{ch_txt}: <code>{_esc(short_a)}</code>")
    if token.get("is_initial_listing"):
        lines.append("نوع عرضه: <b>عرضه اولیه (Initial Listing)</b>")
    if url:
        lines.append(f"لینک اطلاعیه: {_esc(url)}")
    lines.extend(_private_footer())
    return "\n".join(lines)


def format_innovation_spike_card(token: Mapping[str, Any], spike: Mapping[str, Any],
                                 *, buy_share: float = 0.0,
                                 hour_stats: Mapping[str, Any] | None = None) -> str:
    base = str(token.get("base") or "").upper()
    kind = str(spike.get("kind") or "")
    _, thr_s = _fmt_utc_tehran(int(spike.get("bar_time_ms") or 0))
    px = float(spike.get("price") or 0.0)
    vol = float(spike.get("vol_usd") or 0.0)
    vr = float(spike.get("vol_ratio") or 0.0)
    ret = float(spike.get("ret_pct") or 0.0)

    if kind == "BOTTOM_ACCUM":
        hdr = "🟢 <b>Ourbit Innovation Zone · BOTTOM ACCUMULATION</b>"
        desc = "جهش حجم خرید در محدوده کف ۱۵ دقیقه‌ای"
    elif kind == "VOLUME_IGNITION":
        hdr = "🔥 <b>Ourbit Innovation Zone · VOLUME IGNITION</b>"
        desc = "بیدار شدن ناگهانی حجم (جهش انفجاری ۱۵ دقیقه‌ای)"
    else:
        hdr = "🔴 <b>Ourbit Innovation Zone · TOP DUMP WARNING</b>"
        desc = "جهش حجم فروش / ریجکشن در محدوده سقف ۱۵ دقیقه‌ای"

    lines = [
        hdr,
        "<b>PRIVATE · ULTRA HIGH RISK</b> ⚠️",
        _CARD_SEP,
        f"🪙 <b>{_esc(base)}/USDT</b>",
        f"• نوع هشدار: <b>{desc}</b>",
        f"• زمان کندل (تهران): <b>{thr_s}</b>",
        f"• قیمت فعلی: <code>{_fmt_price(px)}</code> (<b>{ret:+.1f}٪</b> در ۱۵ دقیقه)",
        f"• حجم ۱۵ دقیقه‌ای: <b>{_fmt_usd(vol)}</b> (<b>{vr:.1f}×</b> میانگین)",
    ]
    med_v = float(spike.get("med_vol_usd") or 0.0)
    if med_v > 0:
        lines.append(f"• میانه حجم قبلی (۱۵م): <b>{_fmt_usd(med_v)}</b>")
    if buy_share > 0:
        lines.append(f"• سهم خرید معاملات اخیر: <b>{buy_share * 100:.1f}٪</b>")
    if kind in {"BOTTOM_ACCUM", "VOLUME_IGNITION"}:
        lines.append(f"• فاصله از کف: <b>+{float(spike.get('from_low_pct') or 0):.1f}٪</b>  ·  افت از سقف: <b>-{float(spike.get('drawdown_pct') or 0):.1f}٪</b>")
    else:
        lines.append(f"• فاصله تا سقف: <b>{float(spike.get('from_high_pct') or 0):.1f}٪</b>")
    if spike.get("thin_prior_book"):
        lines.append("⚠️ <b>هشدار نقدشوندگی:</b> حجم قبلی بسیار ناچیز بوده — احتمال واش‌ترید، بوک نازک و اسلیپیج شدید بسیار بالاست.")
    if hour_stats and (hour_stats.get("pump_hours") or hour_stats.get("dump_hours")):
        lines.append(_CARD_SEP)
        lines.append("<b>الگوی ساعتی (تهران)</b> 🕒")
        lines.append(f"ساعات پرپامپ اخیر: <b>{_fmt_hours_list(hour_stats.get('pump_hours') or ())}</b>")
        lines.append(f"ساعات پردامپ اخیر: <b>{_fmt_hours_list(hour_stats.get('dump_hours') or ())}</b>")
    lines.extend(_private_footer())
    return "\n".join(lines)


def format_innovation_invalidation_card(base: str, *, reason: str,
                                        other_exchanges: Sequence[str] = (),
                                        notice_title: str = "") -> str:
    sym = str(base or "").upper()
    if reason == "DELIST":
        hdr = "🚨 <b>Ourbit Innovation Zone · DELIST / ST ALERT</b>"
        body = f"اطلاعیه دیلیست یا ریسک منتشر شد: <b>{_esc(notice_title[:160])}</b>"
    else:
        hdr = "❌ <b>Ourbit Innovation Zone · NO LONGER EXCLUSIVE</b>"
        exs = ", ".join(other_exchanges[:5]) or "صرافی دیگر"
        body = f"این توکن در صرافی دیگر نیز فعال است: <b>{_esc(exs)}</b>"
    lines = [
        hdr,
        "<b>PRIVATE · ULTRA HIGH RISK</b> ⚠️",
        _CARD_SEP,
        f"🪙 <b>{_esc(sym)}/USDT</b>",
        body,
        "وضعیت پایش: <b>از لیست انحصاری خارج و متوقف شد.</b>",
        *_private_footer(),
    ]
    return "\n".join(lines)


class OurbitInnovationWorker:
    """Stateful monitor for strictly Ourbit-only Innovation Zone tokens."""

    def __init__(
        self,
        *,
        cfg: OurbitInnovationConfig,
        publisher: Any,
        separator: Any = None,
        kv_get: Callable[[str, Any], Any] | None = None,
        kv_set: Callable[[str, Any], Any] | None = None,
        notices_fn=get_ourbit_notices,
        article_fn=get_ourbit_article_html,
        symbols_fn=get_ourbit_spot_symbols,
        klines_fn=get_ourbit_spot_klines,
        deals_fn=get_ourbit_spot_deals,
        binance_bases_fn=get_binance_spot_base_set,
        mexc_bases_fn=get_mexc_spot_base_set,
        listedon_fn=fetch_listedon_ticker_html,
        listedon_exchange_fn=fetch_listedon_ourbit_listings,
    ):
        self.cfg = cfg
        self.publisher = publisher
        self.separator = separator
        self._kv_get = kv_get
        self._kv_set = kv_set
        self._notices = notices_fn
        self._article = article_fn
        self._symbols = symbols_fn
        self._klines = klines_fn
        self._deals = deals_fn
        self._binance_bases = binance_bases_fn
        self._mexc_bases = mexc_bases_fn
        self._listedon = listedon_fn
        self._listedon_exchange = listedon_exchange_fn
        self._state = self._load_state()
        self.last_error = ""
        self.last_diag: dict[str, Any] = {}

    def _load_state(self) -> dict[str, Any]:
        if self._kv_get is not None:
            try:
                raw = self._kv_get(_KV_STATE_KEY, None)
                if isinstance(raw, Mapping):
                    return {
                        "seen_notices": list(raw.get("seen_notices") or []),
                        "tokens": dict(raw.get("tokens") or {}),
                        "rejected": dict(raw.get("rejected") or {}),
                    }
            except Exception:
                pass
        return {"seen_notices": [], "tokens": {}, "rejected": {}}

    def _save_state(self) -> None:
        if self._kv_set is not None:
            try:
                self._state["seen_notices"] = list(self._state.get("seen_notices") or [])[-120:]
                self._kv_set(_KV_STATE_KEY, self._state)
            except Exception as exc:
                logger.warning("ourbit_innovation_state_save_failed error=%s", str(exc)[:160])

    def _send(self, text: str, group_key: str, *, publish: bool) -> bool:
        if not publish or self.publisher is None:
            return False
        try:
            if self.separator is not None:
                self.separator.maybe_send_before(
                    self.publisher,
                    chat_id=str(getattr(self.publisher, "chat_id", "") or ""),
                    group_key=group_key,
                )
            self.publisher.send(text)
            if self.separator is not None:
                self.separator.mark_posted(
                    str(getattr(self.publisher, "chat_id", "") or ""),
                    group_key=group_key,
                )
            return True
        except Exception as exc:
            self.last_error = f"send:{group_key}:{exc}"[:300]
            logger.warning("ourbit_innovation_send_failed key=%s error=%s", group_key, str(exc)[:160])
            return False

    def step(self, *, now_ms: int | None = None, publish: bool = True) -> int:
        now = int(now_ms or time.time() * 1000)
        sent = 0
        dirty = False

        try:
            bn_bases = set(self._binance_bases() or ())
        except Exception:
            bn_bases = set()
        try:
            mx_bases = set(self._mexc_bases() or ())
        except Exception:
            mx_bases = set()
        try:
            sym_rows = list(self._symbols() or ())
        except Exception:
            sym_rows = []
        sym_by_base = {str(r.get("base") or "").upper(): r for r in sym_rows if r.get("base")}

        tokens: dict[str, dict[str, Any]] = self._state.setdefault("tokens", {})
        rejected: dict[str, int] = self._state.setdefault("rejected", {})
        seen_notices: list[str] = self._state.setdefault("seen_notices", [])
        seen_set = set(seen_notices)

        # Prune old rejected entries (>14d) & expired tokens (>max_token_age_days,
        # unless the token still carries heavy active volume).
        reject_ttl_ms = 14 * 86_400_000
        max_age_ms = int(self.cfg.max_token_age_days) * 86_400_000
        for b in [b for b, ts in rejected.items() if now - int(ts or 0) > reject_ttl_ms]:
            rejected.pop(b, None)
            dirty = True
        for b in list(tokens):
            tinfo = tokens[b]
            ref_ts = int(tinfo.get("open_time_ms") or tinfo.get("discovered_ms") or now)
            row_vol = float((sym_by_base.get(b) or {}).get("volume_quote") or 0.0)
            keep_active = row_vol >= float(self.cfg.active_volume_keep_usd)
            if tinfo.get("status") in {"ARCHIVED", "MULTI_EXCHANGE", "DELISTED"}:
                tokens.pop(b, None)
                dirty = True
            elif ref_ts < now and (now - ref_ts) > max_age_ms and not keep_active:
                tokens.pop(b, None)
                dirty = True

        # 1. Inspect announcements (listings + delistings).
        try:
            notices = list(self._notices() or ())
        except Exception as exc:
            logger.warning("ourbit_innovation_notices_failed error=%s", str(exc)[:160])
            notices = []

        for n in notices:
            nid = str(n.get("id") or "")
            title = str(n.get("title") or "")
            if not nid or nid in seen_set:
                continue
            kind, bases = classify_notice(title)
            if kind == "DELIST":
                for b in bases:
                    if b in tokens and tokens[b].get("status") == "ACTIVE":
                        card = format_innovation_invalidation_card(b, reason="DELIST", notice_title=title)
                        if self._send(card, f"INNOV:DELIST:{b}", publish=publish):
                            sent += 1
                        tokens[b]["status"] = "DELISTED"
                        dirty = True
                seen_notices.append(nid)
                seen_set.add(nid)
                dirty = True
                continue
            if kind == "LISTING":
                art_html = ""
                try:
                    art_html = self._article(str(n.get("url") or nid)) or ""
                except Exception:
                    art_html = ""
                for b in bases:
                    if b in tokens or b in rejected:
                        continue
                    row = sym_by_base.get(b)
                    if row and not is_pure_crypto_spot_asset(
                        b, full_name=str(row.get("full_name") or title),
                        concept_plate=row.get("concept_plate") or (),
                        etf=bool(row.get("etf")),
                        buy_fee_rate=float(row.get("buy_fee_rate") or 0.0),
                    ):
                        rejected[b] = now
                        dirty = True
                        continue
                    ex = check_ourbit_exclusivity(
                        b, binance_bases=bn_bases, mexc_bases=mx_bases,
                        listedon_fetcher=self._listedon,
                    )
                    if ex["status"] == "MULTI_EXCHANGE":
                        rejected[b] = now
                        dirty = True
                        continue
                    parsed = parse_ourbit_listing_article(art_html, base=b) if art_html else {}
                    open_ms = int(parsed.get("trading_time_ms") or (row or {}).get("open_time_ms") or 0)
                    tok = {
                        "base": b,
                        "status": "ACTIVE",
                        "exclusivity": ex["status"],
                        "prior_exchanges": ex["prior_exchanges"],
                        "discovered_ms": now,
                        "last_ex_check_ms": now,
                        "open_time_ms": open_ms,
                        "deposit_time_ms": int(parsed.get("deposit_time_ms") or 0),
                        "withdrawal_time_ms": int(parsed.get("withdrawal_time_ms") or 0),
                        "contract_chain": str(parsed.get("contract_chain") or ""),
                        "contract_address": str(parsed.get("contract_address") or ""),
                        "is_initial_listing": bool(parsed.get("is_initial_listing")),
                        "notice_url": str(n.get("url") or ""),
                        "price": float((row or {}).get("price") or 0.0),
                        "sent_stages": [],
                        "last_spike_ms": {},
                        "last_hour_stats_ms": 0,
                        "hour_stats": {},
                    }
                    tokens[b] = tok
                    stage = "PRE_LIST" if (open_ms > now) else "EXISTING_NEW"
                    is_fresh_enough = (
                        open_ms > now
                        or open_ms <= 0
                        or (now - open_ms) <= 48 * 3_600_000
                    )
                    if is_fresh_enough:
                        card = format_innovation_listing_card(tok, stage=stage, now_ms=now)
                        if self._send(card, f"INNOV:{stage}:{b}", publish=publish):
                            sent += 1
                    tok["sent_stages"].append(stage)
                    dirty = True
            seen_notices.append(nid)
            seen_set.add(nid)
            dirty = True

        # 1b. Layer 2: listedon.org/en/exchange/ourbit ("only here" listings)
        # catches exclusive tokens that fell off Ourbit's 20-item notice feed
        # (e.g. PMM listed Dec 7, MQX, BDM, etc.) without spamming old cards.
        listedon_ok = False
        listedon_added = 0
        try:
            lo_res = self._listedon_exchange()
            if isinstance(lo_res, tuple) and len(lo_res) == 2:
                listedon_ok, lo_rows = bool(lo_res[0]), list(lo_res[1] or ())
            else:
                lo_rows = list(lo_res or ())
                listedon_ok = bool(lo_rows)
        except Exception as exc:
            logger.warning("ourbit_innovation_listedon_failed error=%s", str(exc)[:160])
            lo_rows = []
            listedon_ok = False

        for item in lo_rows:
            if not item.get("only_here"):
                continue
            b = str(item.get("base") or "").strip().upper()
            if not b or b in tokens or b in rejected:
                continue
            if b in bn_bases or b in mx_bases:
                rejected[b] = now
                dirty = True
                continue
            row = sym_by_base.get(b)
            if not row:
                continue
            if not is_pure_crypto_spot_asset(
                b, full_name=str(row.get("full_name") or ""),
                concept_plate=row.get("concept_plate") or (),
                etf=bool(row.get("etf")),
                buy_fee_rate=float(row.get("buy_fee_rate") or 0.0),
            ):
                rejected[b] = now
                dirty = True
                continue
            open_ms = int(row.get("open_time_ms") or item.get("listed_at_ms") or 0)
            row_vol = float(row.get("volume_quote") or 0.0)
            if open_ms > 0 and (now - open_ms) > max_age_ms and row_vol < float(self.cfg.active_volume_keep_usd):
                continue
            ex = check_ourbit_exclusivity(
                b, binance_bases=bn_bases, mexc_bases=mx_bases,
                listedon_fetcher=self._listedon,
            )
            if ex["status"] == "MULTI_EXCHANGE":
                rejected[b] = now
                dirty = True
                continue
            tok = {
                "base": b,
                "status": "ACTIVE",
                "exclusivity": "EXCLUSIVE" if ex["status"] == "EXCLUSIVE" else "PENDING_VERIFY",
                "prior_exchanges": ex["prior_exchanges"],
                "source": "listedon_exchange",
                "discovered_ms": now,
                "last_ex_check_ms": now,
                "open_time_ms": open_ms,
                "deposit_time_ms": 0,
                "withdrawal_time_ms": 0,
                "contract_chain": "",
                "contract_address": "",
                "is_initial_listing": bool(item.get("first_anywhere")),
                "notice_url": f"{_LISTEDON_BASE}/en/ticker/{b.lower()}",
                "price": float(row.get("price") or 0.0),
                "sent_stages": [],
                "last_spike_ms": {},
                "last_hour_stats_ms": 0,
                "hour_stats": {},
            }
            tokens[b] = tok
            listedon_added += 1
            is_fresh = open_ms > 0 and (now - open_ms) <= 48 * 3_600_000
            if is_fresh:
                card = format_innovation_listing_card(tok, stage="EXISTING_NEW", now_ms=now)
                if self._send(card, f"INNOV:EXISTING_NEW:{b}", publish=publish):
                    sent += 1
            tok["sent_stages"].append("EXISTING_NEW")
            dirty = True

        # 1c. Layer 3: catalog probe for non-Binance/non-MEXC symbols that are
        # either newly listed (<=30d) or suddenly waking up with heavy 24h volume.
        catalog_probed = 0
        catalog_added = 0
        probe_budget = max(0, int(self.cfg.catalog_probe_per_step))
        if probe_budget > 0 and sym_by_base:
            probe_cands: list[tuple[float, str, dict[str, Any]]] = []
            for b, row in sym_by_base.items():
                if b in tokens or b in rejected or b in bn_bases or b in mx_bases:
                    continue
                if not is_pure_crypto_spot_asset(
                    b, full_name=str(row.get("full_name") or ""),
                    concept_plate=row.get("concept_plate") or (),
                    etf=bool(row.get("etf")),
                    buy_fee_rate=float(row.get("buy_fee_rate") or 0.0),
                ):
                    continue
                open_ms = int(row.get("open_time_ms") or 0)
                age_d = (now - open_ms) / 86_400_000.0 if (open_ms > 0 and now >= open_ms) else 9999.0
                vol_24h = float(row.get("volume_quote") or 0.0)
                vol_chg = float(row.get("vol_change_24h_pct") or 0.0)
                rate_24h = float(row.get("rate_24h") or 0.0)
                is_wakeup = (
                    vol_24h >= float(self.cfg.catalog_wakeup_min_24h_usd)
                    and (
                        vol_chg >= float(self.cfg.catalog_wakeup_min_vol_chg_pct)
                        or rate_24h >= float(self.cfg.catalog_wakeup_min_rate_24h)
                    )
                )
                is_recent = age_d <= 30.0
                if not (is_wakeup or is_recent):
                    continue
                priority = (1_000_000_000.0 if is_wakeup else 0.0) + vol_24h - age_d * 100.0
                probe_cands.append((priority, b, row))
            probe_cands.sort(key=lambda x: x[0], reverse=True)
            for _prio, b, row in probe_cands[:probe_budget]:
                catalog_probed += 1
                ex = check_ourbit_exclusivity(
                    b, binance_bases=bn_bases, mexc_bases=mx_bases,
                    listedon_fetcher=self._listedon,
                )
                if ex["status"] == "MULTI_EXCHANGE":
                    rejected[b] = now
                    dirty = True
                    continue
                if ex["status"] != "EXCLUSIVE":
                    continue
                open_ms = int(row.get("open_time_ms") or 0)
                tokens[b] = {
                    "base": b,
                    "status": "ACTIVE",
                    "exclusivity": "EXCLUSIVE",
                    "prior_exchanges": ex["prior_exchanges"],
                    "source": "catalog_probe",
                    "discovered_ms": now,
                    "last_ex_check_ms": now,
                    "open_time_ms": open_ms,
                    "deposit_time_ms": 0,
                    "withdrawal_time_ms": 0,
                    "contract_chain": "",
                    "contract_address": "",
                    "is_initial_listing": False,
                    "notice_url": f"{_LISTEDON_BASE}/en/ticker/{b.lower()}",
                    "price": float(row.get("price") or 0.0),
                    "sent_stages": ["EXISTING_NEW"],
                    "last_spike_ms": {},
                    "last_hour_stats_ms": 0,
                    "hour_stats": {},
                }
                catalog_added += 1
                dirty = True

        # 2. Enforce cap on actively tracked tokens (keep newest by open_time/discovered).
        active_items = [
            (b, t) for b, t in tokens.items() if t.get("status") == "ACTIVE"
        ]
        active_items.sort(
            key=lambda kv: int(kv[1].get("open_time_ms") or kv[1].get("discovered_ms") or 0),
            reverse=True,
        )
        for b, t in active_items[int(self.cfg.max_tracked_tokens):]:
            t["status"] = "ARCHIVED"
            dirty = True
        active_items = active_items[: int(self.cfg.max_tracked_tokens)]

        # 3. For each active tracked token: exclusivity recheck, timers, 15m spikes.
        recheck_ms = int(self.cfg.recheck_exclusivity_minutes) * 60_000
        spike_cd_ms = int(self.cfg.spike_cooldown_hours * 3_600_000)

        for b, tok in active_items:
            row = sym_by_base.get(b)
            if row and float(row.get("price") or 0.0) > 0:
                tok["price"] = float(row["price"])
            if row and int(row.get("open_time_ms") or 0) > 0 and not tok.get("open_time_ms"):
                tok["open_time_ms"] = int(row["open_time_ms"])
                dirty = True

            # Periodic exclusivity re-verification.
            if now - int(tok.get("last_ex_check_ms") or 0) >= recheck_ms:
                ex = check_ourbit_exclusivity(
                    b, binance_bases=bn_bases, mexc_bases=mx_bases,
                    listedon_fetcher=self._listedon,
                )
                tok["last_ex_check_ms"] = now
                tok["prior_exchanges"] = ex["prior_exchanges"]
                dirty = True
                if ex["status"] == "MULTI_EXCHANGE":
                    card = format_innovation_invalidation_card(
                        b, reason="MULTI_EXCHANGE", other_exchanges=ex["other_exchanges"],
                    )
                    if self._send(card, f"INNOV:MULTI:{b}", publish=publish):
                        sent += 1
                    tok["status"] = "MULTI_EXCHANGE"
                    rejected[b] = now
                    continue
                if ex["status"] == "EXCLUSIVE" and tok.get("exclusivity") != "EXCLUSIVE":
                    tok["exclusivity"] = "EXCLUSIVE"

            open_ms = int(tok.get("open_time_ms") or 0)
            sent_stages = set(tok.get("sent_stages") or ())
            if open_ms > 0:
                delta = open_ms - now
                if 5 * 60_000 < delta <= 35 * 60_000 and "REMINDER_30M" not in sent_stages:
                    card = format_innovation_listing_card(tok, stage="REMINDER_30M", now_ms=now)
                    if self._send(card, f"INNOV:REM30:{b}", publish=publish):
                        sent += 1
                    tok.setdefault("sent_stages", []).append("REMINDER_30M")
                    dirty = True
                elif -25 * 60_000 <= delta <= 0 and "LIVE_NOW" not in sent_stages and "PRE_LIST" in sent_stages:
                    card = format_innovation_listing_card(tok, stage="LIVE_NOW", now_ms=now)
                    if self._send(card, f"INNOV:LIVE:{b}", publish=publish):
                        sent += 1
                    tok.setdefault("sent_stages", []).append("LIVE_NOW")
                    dirty = True

            # Skip kline scan until token has traded for at least 4 hours.
            if open_ms <= 0 or now - open_ms < 4 * 3_600_000:
                continue

            pair = f"{b}_USDT"
            # Hourly pump/dump stats refreshed once per hour.
            if now - int(tok.get("last_hour_stats_ms") or 0) >= 3_600_000:
                try:
                    h_bars = self._klines(pair, interval="Min60", limit=72, now_ms=now)
                    tok["hour_stats"] = compute_tehran_hour_stats(
                        h_bars, min_bars=int(self.cfg.hour_stats_min_bars),
                    )
                    tok["last_hour_stats_ms"] = now
                    dirty = True
                except Exception:
                    pass

            try:
                m15 = self._klines(pair, interval="Min15", limit=32, now_ms=now)
            except Exception:
                continue
            spike = detect_15m_volume_spike(
                m15, now_ms=now,
                high_24h=float((row or {}).get("high_24h") or 0.0),
                low_24h=float((row or {}).get("low_24h") or 0.0),
                min_vol_ratio=float(self.cfg.spike_vol_ratio),
                min_vol_usd=float(self.cfg.spike_min_vol_usd),
                ignition_vol_ratio=float(self.cfg.ignition_vol_ratio),
                ignition_min_vol_usd=float(self.cfg.ignition_min_vol_usd),
                ignition_big_vol_usd=float(self.cfg.ignition_big_vol_usd),
                ignition_big_vol_ratio=float(self.cfg.ignition_big_vol_ratio),
            )
            if spike is None:
                continue
            skind = str(spike["kind"])
            last_map = tok.setdefault("last_spike_ms", {})
            if now - int(last_map.get(skind) or 0) < spike_cd_ms:
                continue

            buy_share = 0.0
            try:
                deals = list(self._deals(pair) or ())
                b_usd = sum(float(d.get("quote_usd") or 0.0) for d in deals if d.get("is_buy"))
                t_usd = sum(float(d.get("quote_usd") or 0.0) for d in deals)
                if t_usd > 0:
                    buy_share = b_usd / t_usd
            except Exception:
                pass
            if skind == "BOTTOM_ACCUM" and 0 < buy_share < 0.56:
                continue
            if skind == "VOLUME_IGNITION" and 0 < buy_share < 0.50:
                continue

            card = format_innovation_spike_card(
                tok, spike, buy_share=buy_share, hour_stats=tok.get("hour_stats"),
            )
            if self._send(card, f"INNOV:{skind}:{b}:{spike['bar_time_ms']}", publish=publish):
                sent += 1
            last_map[skind] = now
            dirty = True

        self.last_diag = {
            "notices": len(notices),
            "listedon_ok": listedon_ok,
            "listedon_added": listedon_added,
            "catalog_probed": catalog_probed,
            "catalog_added": catalog_added,
            "tracked": len(active_items),
            "tracked_bases": [b for b, _ in active_items],
            "rejected": len(rejected),
            "sent": sent,
        }
        logger.info(
            "ourbit_innovation_scan notices=%d listedon_ok=%s listedon_added=%d "
            "catalog_probed=%d catalog_added=%d tracked=%d sent=%d bases=%s",
            len(notices), listedon_ok, listedon_added, catalog_probed,
            catalog_added, len(active_items), sent, ",".join(b for b, _ in active_items),
        )

        if dirty:
            self._save_state()
        return sent
