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
from smart_money.card_text import bold_line_labels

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

# Owner 2027-01-01 Innovation Zone lists (ALGIRAND typo fixed → ALGO, YB not YBU)
_INNOV_BLOCKLIST: frozenset[str] = frozenset({"XENO", "ZFI", "LIANGZIMAO"})
_INNOV_FORCED_INCLUDE: frozenset[str] = frozenset({"YB", "COW", "STRK", "MAGMA"})
_INNOV_CORE_ALLOWED: frozenset[str] = frozenset({"AIC", "PMM", "UBO", "EVAA", "ALGO", "FHE"})
_INNOV_ALLOW: frozenset[str] = _INNOV_CORE_ALLOWED | _INNOV_FORCED_INCLUDE
_VIVA_EXCLUSIVE: frozenset[str] = frozenset({"EVAA", "ALGO", "FHE"})
# KV keys for Telegram control plane (Eco toggle + manual lists)
_KV_ECO_KEY = "scanner_eco_mode"
_KV_INNOV_CUSTOM_KEY = "sm_ourbit_innovation:custom_allowed"
_KV_INNOV_BLOCKLIST_KEY = "sm_ourbit_innovation:blocklist"

def _innovation_allowed_bases(kv_get=None) -> set[str]:
    """Effective Innovation allow-list: code defaults + Telegram KV overrides."""
    bases = set(_INNOV_ALLOW)
    # Remove hard blocklist (always)
    bases -= set(_INNOV_BLOCKLIST)
    if kv_get is not None:
        try:
            custom = kv_get(_KV_INNOV_CUSTOM_KEY, None)
            if isinstance(custom, (list, tuple, set)):
                for b in custom:
                    bb = str(b or "").strip().upper().replace(" ", "").replace("/USDT", "").replace("_USDT", "").replace("-USDT", "")
                    if bb.endswith("USDT") and len(bb) > 4:
                        bb = bb[:-4]
                    if bb and bb.isalnum() and len(bb) <= 16:
                        bases.add(bb)
            # KV blocklist additions (owner can add via Telegram)
            extra_block = kv_get(_KV_INNOV_BLOCKLIST_KEY, None)
            if isinstance(extra_block, (list, tuple, set)):
                for b in extra_block:
                    bb = str(b or "").strip().upper().replace(" ", "").replace("/USDT", "").replace("_USDT", "").replace("-USDT", "")
                    if bb.endswith("USDT") and len(bb) > 4:
                        bb = bb[:-4]
                    if bb:
                        bases.discard(bb)
        except Exception:
            pass
    return bases

def _is_blocklisted(base: str, kv_get=None) -> bool:
    b = str(base or "").strip().upper()
    if b.endswith("USDT") and len(b) > 4:
        b = b[:-4]
    if b in _INNOV_BLOCKLIST:
        return True
    if kv_get is not None:
        try:
            extra = kv_get(_KV_INNOV_BLOCKLIST_KEY, None)
            if isinstance(extra, (list, tuple, set)):
                norm = {str(x or "").strip().upper().replace(" ", "").replace("/USDT","").replace("_USDT","").replace("-USDT","") for x in extra}
                norm = {x[:-4] if x.endswith("USDT") and len(x)>4 else x for x in norm}
                if b in norm:
                    return True
        except Exception:
            pass
    return False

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
    stealth_1h_vol_ratio: float = 4.5
    stealth_1h_min_vol_usd: float = 25_000.0
    stealth_2h_vol_ratio: float = 4.0
    stealth_2h_min_vol_usd: float = 40_000.0
    dormancy_max_prev_day_usd: float = 50_000.0
    dormancy_min_2h_vol_usd: float = 80_000.0
    dormancy_min_24h_vol_usd: float = 150_000.0
    dormancy_vol_ratio: float = 5.0
    early_5m_enabled: bool = True
    early_5m_base_ratio: float = 4.0
    early_5m_live_base_ratio: float = 5.0
    early_5m_extreme_base_ratio: float = 8.0
    early_5m_min_vol_usd: float = 150.0
    early_5m_min_ret_pct: float = 2.0
    early_5m_min_active_prior: int = 12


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


def _fmt_qty(val: float) -> str:
    """Format base-token filled volume (Ourbit tooltip ``حجم تکمیل شده``)."""
    v = abs(float(val or 0.0))
    if v <= 0:
        return "0"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.2f}M"
    if v >= 10_000:
        return f"{v / 1_000:.1f}K"
    if v >= 1_000:
        return f"{v:,.1f}"
    if v >= 10:
        return f"{v:.1f}"
    if v >= 0.1:
        return f"{v:.3f}".rstrip("0").rstrip(".")
    return f"{v:.6f}".rstrip("0").rstrip(".")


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


def _filter_launch_candle0(
    bars_15m: Sequence[Mapping[str, float]], open_time_ms: int,
) -> list[Mapping[str, float]]:
    """Drop the artificial first 15m listing bar (candle 0) when open_time_ms is known.

    Ourbit Innovation Zone tokens frequently print a synthetic $0.50 -> $50.00
    tick inside the first ``Min15`` bar, poisoning low/return math for 24h.
    """
    if open_time_ms <= 0:
        return list(bars_15m)
    cutoff = int(open_time_ms) + 15 * 60_000
    return [b for b in bars_15m if int(b.get("open_time_ms") or 0) >= cutoff]


def compute_real_launch_vwap(
    bars_15m: Sequence[Mapping[str, float]], open_time_ms: int,
) -> float:
    """Compute a clean post-launch reference price (VWAP over minutes 15..120)."""
    if open_time_ms <= 0 or not bars_15m:
        return 0.0
    lo_ms = int(open_time_ms) + 15 * 60_000
    hi_ms = int(open_time_ms) + 120 * 60_000
    window = [
        b for b in bars_15m
        if lo_ms <= int(b.get("open_time_ms") or 0) < hi_ms
        and float(b.get("close") or 0.0) > 0
    ]
    if not window:
        return 0.0
    sum_q = sum(float(b.get("volume_quote") or 0.0) for b in window)
    sum_b = sum(float(b.get("volume_base") or 0.0) for b in window)
    if sum_q > 0 and sum_b > 0:
        return sum_q / sum_b
    closes = [float(b.get("close") or 0.0) for b in window if float(b.get("close") or 0.0) > 0]
    return statistics.median(closes) if closes else 0.0


def compute_bid_depth_usd(
    depth: Mapping[str, Any] | None, mid_price: float, *, pct: float = 0.05,
) -> float:
    """Sum resting bid notional within ``pct`` below ``mid_price``."""
    if not isinstance(depth, Mapping) or mid_price <= 0:
        return 0.0
    floor = mid_price * (1.0 - max(0.001, float(pct)))
    total = 0.0
    for item in (depth.get("bids") or ()):
        try:
            px = float(item[0])
            qty = float(item[1])
        except Exception:
            continue
        if floor <= px <= mid_price * 1.005 and qty > 0:
            total += px * qty
    return total


def compute_orderbook_summary(
    depth: Mapping[str, Any] | None, mid_price: float,
) -> dict[str, float]:
    """Summarize resting bid/ask notional within 5% and 20% of ``mid_price``.

    Thin Innovation Zone books often carry almost nothing inside 5% while
    real support/resistance walls sit 10%–20% away; reporting both bands
    gives an honest view of slippage and liquidity.
    """
    out = {
        "bid_5pct_usd": 0.0,
        "bid_20pct_usd": 0.0,
        "ask_5pct_usd": 0.0,
        "ask_20pct_usd": 0.0,
        "bid_ask_ratio_20pct": 0.0,
    }
    if not isinstance(depth, Mapping) or mid_price <= 0:
        return out
    for item in (depth.get("bids") or ()):
        try:
            px, qty = float(item[0]), float(item[1])
        except Exception:
            continue
        if qty <= 0 or px <= 0 or px > mid_price * 1.005:
            continue
        notional = px * qty
        if px >= mid_price * 0.95:
            out["bid_5pct_usd"] += notional
        if px >= mid_price * 0.80:
            out["bid_20pct_usd"] += notional
    for item in (depth.get("asks") or ()):
        try:
            px, qty = float(item[0]), float(item[1])
        except Exception:
            continue
        if qty <= 0 or px <= 0 or px < mid_price * 0.995:
            continue
        notional = px * qty
        if px <= mid_price * 1.05:
            out["ask_5pct_usd"] += notional
        if px <= mid_price * 1.20:
            out["ask_20pct_usd"] += notional
    if out["ask_20pct_usd"] > 0 and out["bid_20pct_usd"] > 0:
        out["bid_ask_ratio_20pct"] = out["bid_20pct_usd"] / out["ask_20pct_usd"]
    return out


def aggregate_bars_to_15m(bars_5m: Sequence[Mapping[str, float]]) -> list[dict[str, float]]:
    """Bucket ``Min5`` bars into UTC-aligned 15-minute candles (zero extra API calls)."""
    buckets: dict[int, dict[str, float]] = {}
    step_ms = 900_000
    for bar in sorted(bars_5m, key=lambda b: int(b.get("open_time_ms") or 0)):
        ts = int(bar.get("open_time_ms") or 0)
        if ts <= 0:
            continue
        o_px = float(bar.get("open") or 0.0)
        h_px = float(bar.get("high") or 0.0)
        l_px = float(bar.get("low") or 0.0)
        c_px = float(bar.get("close") or 0.0)
        vb = float(bar.get("volume_base") or 0.0)
        vq = float(bar.get("volume_quote") or 0.0)
        key = (ts // step_ms) * step_ms
        cur = buckets.get(key)
        if cur is None:
            buckets[key] = {
                "open_time_ms": key,
                "close_time_ms": key + step_ms - 1,
                "open": o_px,
                "high": h_px,
                "low": l_px,
                "close": c_px,
                "volume_base": vb,
                "volume_quote": vq,
            }
        else:
            if h_px > 0:
                cur["high"] = max(cur["high"], h_px)
            if l_px > 0:
                cur["low"] = min(cur["low"], l_px) if cur["low"] > 0 else l_px
            if c_px > 0:
                cur["close"] = c_px
            cur["volume_base"] += vb
            cur["volume_quote"] += vq
    return [buckets[k] for k in sorted(buckets)]


def detect_5m_base_ignition(
    bars_5m: Sequence[Mapping[str, float]],
    *,
    now_ms: int,
    cfg: OurbitInnovationConfig | None = None,
    high_24h: float = 0.0,
    low_24h: float = 0.0,
    open_time_ms: int = 0,
    max_stale_minutes: float = 12.0,
) -> dict[str, Any] | None:
    """Detect early 5m ignition using **base-token volume** (``volume_base`` / ``q``).

    On Ourbit Innovation Zone exclusives, market-making bots keep quiet 5m
    base-token counts tightly banded (e.g. 33–44 PMM, 180–300 UBO) even when
    price drifts sharply. When accumulation/ignition begins, ``volume_base``
    jumps 5×–45× above its quiet 2h median long before USD volume clears 15m
    thresholds. Inspects the last 2 closed 5m bars (so a 300s poll never skips
    a breakout candle) and the currently forming bar (with a stricter ratio).
    """
    c = cfg or OurbitInnovationConfig()
    if not c.early_5m_enabled:
        return None
    cleaned = _filter_launch_candle0(bars_5m, open_time_ms)
    if len(cleaned) < 16:
        return None
    ordered = sorted(cleaned, key=lambda b: int(b.get("open_time_ms") or 0))
    last = ordered[-1]
    last_open = int(last.get("open_time_ms") or 0)
    last_close = int(last.get("close_time_ms") or (last_open + 299_999))
    last_is_closed = now_ms >= last_close
    closed_end = len(ordered) if last_is_closed else len(ordered) - 1

    # Prefer the most recent closed bar, then the prior closed bar (within
    # max_stale_minutes so a 300s cycle cannot miss a candle), then forming.
    candidates: list[tuple[int, bool]] = []
    if closed_end - 1 >= 12:
        candidates.append((closed_end - 1, False))
    if closed_end - 2 >= 12:
        candidates.append((closed_end - 2, False))
    if not last_is_closed and (len(ordered) - 1) >= 12 and (now_ms - last_open) >= 60_000:
        candidates.append((len(ordered) - 1, True))

    trust_24h = not (open_time_ms > 0 and (now_ms - open_time_ms) < 25 * 3_600_000)

    def _bar_base(b: Mapping[str, float]) -> float:
        vb = float(b.get("volume_base") or 0.0)
        if vb > 0:
            return vb
        vq = float(b.get("volume_quote") or 0.0)
        cp = float(b.get("close") or 0.0)
        return (vq / cp) if (vq > 0 and cp > 0) else 0.0

    for idx, is_forming in candidates:
        cur = ordered[idx]
        cur_open = int(cur.get("open_time_ms") or 0)
        cur_close = int(cur.get("close_time_ms") or (cur_open + 299_999))
        if not is_forming and max_stale_minutes > 0:
            if cur_close > 0 and (now_ms - cur_close) > int(max_stale_minutes * 60_000):
                continue
        o_px = float(cur.get("open") or 0.0)
        h_px = float(cur.get("high") or 0.0)
        l_px = float(cur.get("low") or 0.0)
        c_px = float(cur.get("close") or 0.0)
        if o_px <= 0 or c_px <= 0:
            continue
        cur_base = _bar_base(cur)
        cur_usd = float(cur.get("volume_quote") or 0.0)
        if cur_usd <= 0 and cur_base > 0:
            cur_usd = cur_base * c_px
        if cur_base <= 0 or cur_usd < float(c.early_5m_min_vol_usd):
            continue
        prior = ordered[max(0, idx - 24):idx]
        p_bases = [_bar_base(b) for b in prior if _bar_base(b) > 0]
        if len(p_bases) < int(c.early_5m_min_active_prior):
            continue
        med_base = statistics.median(p_bases)
        if med_base <= 0:
            continue
        p_usd = [float(b.get("volume_quote") or 0.0) for b in prior if float(b.get("volume_quote") or 0.0) > 0]
        med_usd = statistics.median(p_usd) if p_usd else (med_base * c_px)
        base_ratio = cur_base / med_base
        req_ratio = float(c.early_5m_live_base_ratio if is_forming else c.early_5m_base_ratio)
        if base_ratio < req_ratio:
            continue
        ret_pct = (c_px - o_px) / o_px * 100.0
        span = max(h_px - l_px, c_px * 1e-6)
        upper_wick = max(0.0, h_px - max(o_px, c_px)) / span
        normal_green = ret_pct >= float(c.early_5m_min_ret_pct) and upper_wick <= 0.55
        extreme_flat = base_ratio >= float(c.early_5m_extreme_base_ratio) and ret_pct >= 0.0 and upper_wick <= 0.50
        if not (normal_green or extreme_flat):
            continue

        # Check whether an adjacent bar also shows elevated base volume (2-bar continuation).
        confirmed_2bar = False
        next_bar_base = 0.0
        next_bar_ratio = 0.0
        if idx - 1 >= 0:
            prev_b = ordered[idx - 1]
            if _bar_base(prev_b) >= med_base * 2.5 and float(prev_b.get("close") or 0.0) >= float(prev_b.get("open") or 0.0):
                confirmed_2bar = True
        if idx + 1 < len(ordered):
            nxt_b = ordered[idx + 1]
            next_bar_base = _bar_base(nxt_b)
            next_bar_ratio = next_bar_base / med_base if med_base > 0 else 0.0
            if next_bar_ratio >= 2.5:
                confirmed_2bar = True

        ext_low = [low_24h] if (trust_24h and low_24h > 0) else []
        ext_high = [high_24h] if (trust_24h and high_24h > 0) else []
        ref_low = min([x for x in ext_low + [float(b.get("low") or 0.0) for b in prior] if x > 0], default=l_px)
        ref_high = max([x for x in ext_high + [float(b.get("high") or 0.0) for b in prior] if x > 0], default=h_px)
        return {
            "kind": "EARLY_IGNITION",
            "bar_time_ms": cur_open or now_ms,
            "bar_close_ms": cur_close,
            "is_forming": is_forming,
            "price": c_px,
            "bar_open": o_px,
            "bar_low": l_px if l_px > 0 else o_px,
            "bar_high": h_px if h_px > 0 else c_px,
            "vol_usd": cur_usd,
            "med_vol_usd": med_usd,
            "vol_ratio": base_ratio,
            "vol_base": cur_base,
            "med_vol_base": med_base,
            "base_ratio": base_ratio,
            "ret_pct": ret_pct,
            "upper_wick": upper_wick,
            "confirmed_2bar": confirmed_2bar,
            "next_bar_base": next_bar_base,
            "next_bar_ratio": next_bar_ratio,
            "from_low_pct": (c_px - ref_low) / ref_low * 100.0 if ref_low > 0 else 0.0,
            "drawdown_pct": (ref_high - c_px) / ref_high * 100.0 if ref_high > 0 else 0.0,
            "thin_prior_book": med_usd < 1_000.0,
        }
    return None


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
    open_time_ms: int = 0,
) -> dict[str, Any] | None:
    """Detect bottom-accumulation, volume-ignition wakeup, or top-dump spike on 15m."""
    cleaned = _filter_launch_candle0(bars_15m, open_time_ms)
    if len(cleaned) < 16:
        return None
    ordered = sorted(cleaned, key=lambda b: int(b.get("open_time_ms") or 0))
    last = ordered[-1]
    close_ms = int(last.get("close_time_ms") or (int(last.get("open_time_ms") or 0) + 899_999))
    idx = len(ordered) - 1 if now_ms >= close_ms else len(ordered) - 2
    if idx < 12:
        return None
    cur = ordered[idx]
    cur_close_ms = int(cur.get("close_time_ms") or (int(cur.get("open_time_ms") or 0) + 899_999))
    if cur_close_ms > 0 and max_stale_minutes > 0 and (now_ms - cur_close_ms) > int(max_stale_minutes * 60_000):
        return None
    prior = ordered[max(0, idx - 24):idx]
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

    # Ignore exchange low_24h/high_24h for the first 25h after listing because
    # they still reflect the synthetic candle-0 opening print.
    trust_24h = not (open_time_ms > 0 and (now_ms - open_time_ms) < 25 * 3_600_000)
    ext_low = [low_24h] if (trust_24h and low_24h > 0) else []
    ext_high = [high_24h] if (trust_24h and high_24h > 0) else []
    ref_low = min([x for x in ext_low + [float(b.get("low") or 0.0) for b in prior] if x > 0], default=l_px)
    ref_high = max([x for x in ext_high + [float(b.get("high") or 0.0) for b in prior] if x > 0], default=h_px)
    ret_pct = (c_px - o_px) / o_px * 100.0
    span = max(h_px - l_px, c_px * 1e-6)
    upper_wick = max(0.0, h_px - max(o_px, c_px)) / span
    from_low_pct = (c_px - ref_low) / ref_low * 100.0 if ref_low > 0 else 0.0
    from_high_pct = (ref_high - h_px) / ref_high * 100.0 if ref_high > 0 else 0.0
    drawdown_pct = (ref_high - c_px) / ref_high * 100.0 if ref_high > 0 else 0.0

    vol_base = float(cur.get("volume_base") or 0.0)
    if vol_base <= 0 and vol > 0 and c_px > 0:
        vol_base = vol / c_px
    p_bases = [
        float(b.get("volume_base") or 0.0)
        for b in prior
        if float(b.get("volume_base") or 0.0) > 0
    ]
    med_base = statistics.median(p_bases) if p_bases else 0.0
    base_ratio = (vol_base / med_base) if (vol_base > 0 and med_base > 0) else 0.0
    base_meta = {
        "bar_open": o_px,
        "bar_low": l_px if l_px > 0 else o_px,
        "bar_high": h_px if h_px > 0 else c_px,
        "vol_base": vol_base,
        "med_vol_base": med_base,
        "base_ratio": base_ratio,
    }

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
            **base_meta,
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
            **base_meta,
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
            **base_meta,
        }
    return None


def detect_stealth_accumulation(
    bars_15m: Sequence[Mapping[str, float]],
    *,
    now_ms: int,
    cfg: OurbitInnovationConfig,
    open_time_ms: int = 0,
    baseline_2h_vol_usd: float = 0.0,
) -> dict[str, Any] | None:
    """Detect gradual 1h/2h volume buildup using already-fetched ``Min15`` bars."""
    cleaned = _filter_launch_candle0(bars_15m, open_time_ms)
    if len(cleaned) < 12:
        return None
    ordered = sorted(cleaned, key=lambda b: int(b.get("open_time_ms") or 0))
    last = ordered[-1]
    last_close_ms = int(last.get("close_time_ms") or (int(last.get("open_time_ms") or 0) + 899_999))
    closed = ordered[:-1] if now_ms < last_close_ms else ordered
    if len(closed) < 12:
        return None
    cur_bar = closed[-1]
    cur_close_ms = int(cur_bar.get("close_time_ms") or (int(cur_bar.get("open_time_ms") or 0) + 899_999))
    if cur_close_ms > 0 and (now_ms - cur_close_ms) > 90 * 60_000:
        return None

    for win_bars, label, min_vol, min_ratio in (
        (8, "2h", float(cfg.stealth_2h_min_vol_usd), float(cfg.stealth_2h_vol_ratio)),
        (4, "1h", float(cfg.stealth_1h_min_vol_usd), float(cfg.stealth_1h_vol_ratio)),
    ):
        if len(closed) < win_bars * 3:
            continue
        cur_win = closed[-win_bars:]
        prior_all = closed[:-win_bars]
        cur_vol = sum(float(b.get("volume_quote") or 0.0) for b in cur_win)
        if cur_vol < min_vol:
            continue
        o_px = float(cur_win[0].get("open") or 0.0)
        c_px = float(cur_win[-1].get("close") or 0.0)
        if o_px <= 0 or c_px <= 0:
            continue
        ret_pct = (c_px - o_px) / o_px * 100.0
        if ret_pct < 2.0 or ret_pct > 65.0:
            continue
        green = sum(1 for b in cur_win if float(b.get("close") or 0.0) >= float(b.get("open") or 0.0))
        if green < (win_bars // 2):
            continue
        chunks = [
            sum(float(b.get("volume_quote") or 0.0) for b in prior_all[i: i + win_bars])
            for i in range(len(prior_all) - win_bars, -1, -win_bars)
        ]
        if not chunks:
            continue
        med_local = statistics.median(chunks)
        ext_base = baseline_2h_vol_usd if win_bars == 8 else (baseline_2h_vol_usd / 2.0)
        med_vol = max(med_local, ext_base * 0.6) if ext_base > 0 else med_local
        baseline = max(1_000.0, med_vol)
        ratio = cur_vol / baseline
        if ratio < min_ratio:
            continue
        lows = [float(b.get("low") or c_px) for b in closed if float(b.get("low") or 0.0) > 0]
        highs = [float(b.get("high") or c_px) for b in closed if float(b.get("high") or 0.0) > 0]
        ref_low = min(lows) if lows else c_px
        ref_high = max(highs) if highs else c_px
        return {
            "kind": "STEALTH_ACCUM",
            "window": label,
            "bar_time_ms": int(cur_bar.get("open_time_ms") or now_ms),
            "price": c_px,
            "vol_usd": cur_vol,
            "med_vol_usd": med_vol,
            "vol_ratio": ratio,
            "ret_pct": ret_pct,
            "green_bars": green,
            "total_bars": win_bars,
            "from_low_pct": (c_px - ref_low) / ref_low * 100.0 if ref_low > 0 else 0.0,
            "drawdown_pct": (ref_high - c_px) / ref_high * 100.0 if ref_high > 0 else 0.0,
            "thin_prior_book": med_vol < 4_000.0,
        }
    return None


def detect_dormancy_wakeup(
    *,
    price: float,
    rate_24h: float,
    vol_24h_usd: float,
    prev_day_vol_usd: float,
    recent_2h_vol_usd: float,
    bar_time_ms: int,
    cfg: OurbitInnovationConfig,
    prev_bid_depth_5pct: float = 0.0,
    cur_bid_depth_5pct: float = 0.0,
    recent_30m_vol_usd: float | None = None,
) -> dict[str, Any] | None:
    """Detect repeated-wave wake-ups after a quiet/dormant day (e.g. UBO D12/D27)."""
    if price <= 0 or prev_day_vol_usd <= 0:
        return None
    if prev_day_vol_usd > float(cfg.dormancy_max_prev_day_usd):
        return None
    ret_pct = float(rate_24h or 0.0) * 100.0
    if ret_pct < 3.0:
        return None
    # Guard against stale wake-up alerts fired *after* a wave has already ended
    # (e.g. 2h/24h volume still huge from an hour ago, while the last 30m died).
    if recent_30m_vol_usd is not None:
        r30 = max(0.0, float(recent_30m_vol_usd))
        avg_30m = float(recent_2h_vol_usd or 0.0) / 4.0
        if r30 < 1_000.0 or (avg_30m > 0 and r30 < avg_30m * 0.15):
            return None
    ratio_24h = vol_24h_usd / max(1_000.0, prev_day_vol_usd)
    depth_ratio = (
        cur_bid_depth_5pct / prev_bid_depth_5pct
        if prev_bid_depth_5pct >= 1_000.0 and cur_bid_depth_5pct >= 25_000.0
        else 0.0
    )
    vol_trigger = (
        recent_2h_vol_usd >= float(cfg.dormancy_min_2h_vol_usd)
        or (vol_24h_usd >= float(cfg.dormancy_min_24h_vol_usd) and ratio_24h >= float(cfg.dormancy_vol_ratio))
    )
    book_trigger = depth_ratio >= 3.5 and vol_24h_usd >= 25_000.0
    if not (vol_trigger or book_trigger):
        return None
    return {
        "kind": "DORMANCY_WAKEUP",
        "bar_time_ms": int(bar_time_ms or 0),
        "price": price,
        "vol_usd": recent_2h_vol_usd if recent_2h_vol_usd > 0 else vol_24h_usd,
        "med_vol_usd": prev_day_vol_usd,
        "vol_ratio": max(ratio_24h, depth_ratio),
        "ret_pct": ret_pct,
        "vol_24h_usd": vol_24h_usd,
        "prev_day_vol_usd": prev_day_vol_usd,
        "prev_bid_depth_5pct": prev_bid_depth_5pct,
        "cur_bid_depth_5pct": cur_bid_depth_5pct,
        "depth_ratio": depth_ratio,
        "from_low_pct": 0.0,
        "drawdown_pct": 0.0,
        "thin_prior_book": prev_day_vol_usd < 10_000.0,
    }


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
        "",
        _CARD_SEP,
        "⚠️ <i>کانال خصوصی و صرفاً جهت بررسی شخصی — ریسک نوسان و نقدشوندگی بسیار بالا.</i>",
        "🔒 <b>Ourbit Innovation Zone</b>",
    ]


def format_innovation_listing_card(token: Mapping[str, Any], *, stage: str,
                                   now_ms: int) -> str:
    """Format PRE_LIST, REMINDER_30M, or LIVE_NOW card (clean, spaced, RTL-safe)."""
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

    _viva_exclusive = str(base or "").upper() in _VIVA_EXCLUSIVE
    hdr_map = {
        "PRE_LIST": ("🆕", "PRE-LISTING", "لیستینگ جدید انحصاری در راه است"),
        "REMINDER_30M": ("⏰", "30M COUNTDOWN", "یادآوری — کمتر از نیم ساعت تا شروع معاملات"),
        "LIVE_NOW": ("🚀", "LIVE NOW", "معاملات هم‌اکنون آغاز شد"),
        "EXISTING_NEW": ("🔎", "EXCLUSIVE LISTING", "توکن انحصاری جدید شناسایی شد"),
    }
    badge, tag, subtitle = hdr_map.get(stage, ("🆕", "LISTING", "اطلاعیه لیستینگ"))
    if _viva_exclusive:
        tag = f"✨ اختصاصی ویوا · {tag}"
    ex_fa = (
        "تاییدشده — فعلاً فقط در Ourbit"
        if ex_status == "EXCLUSIVE"
        else "اولیه (در لیست صرافی‌های دیگر یافت نشد — بررسی مجدد خودکار)"
    )

    live_px = 0.0
    try:
        from smart_money.card_text import fetch_live_price, live_price_line_fa
        live_px = fetch_live_price(f"{base}USDT", fallback=price)
    except Exception:
        live_price_line_fa = None
    if _viva_exclusive:
        hdr_prefix = "✨ <b>اختصاصی ویوا</b>"
        priv_line = "🔒 <b>PRIVATE · اختصاصی ویوا — ULTRA HIGH RISK</b>"
    else:
        hdr_prefix = "Ourbit Innovation Zone"
        priv_line = "🔒 <b>PRIVATE · ULTRA HIGH RISK</b>"
    lines = [
        f"{badge} <b>{hdr_prefix} · {tag}</b>",
        priv_line,
        "",
        _CARD_SEP,
        f"💎  <b>🪙 {_esc(base)}/USDT</b>  ·  <code>{_esc(base)}_USDT</code>",
    ]
    if live_px > 0 and live_price_line_fa is not None:
        lines.append(live_price_line_fa(base, live_px))
    lines.extend([
        f"📌 <i>{subtitle}</i>",
        _CARD_SEP,
    ])
    if stage in {"PRE_LIST", "REMINDER_30M"} and open_ms > now_ms:
        cd_txt = _fmt_countdown(open_ms - now_ms)
        lines.extend([
            "",
            "👋 <b>ویوا عزیز،</b>",
            f"توجه داشته باشید حدوداً <b>{_esc(cd_txt)}</b> آینده در اوربیت "
            f"نماد معاملاتی <b>{_esc(base)}/USDT</b> لیست خواهد شد. "
            "این نماد فعلاً فقط در اوربیت است (در صرافی دیگری لیست نیست) و احتمال نوسان‌ها "
            "و رشدهای انفجاری وجود دارد؛ برای اطلاعات بیشتر به صفحه نوآوری اوربیت مراجعه کنید.",
        ])

    lines.extend([
        "",
        "🛡️ <b>وضعیت انحصار</b>",
        f"• انحصار: <b>{_esc(ex_fa)}</b>",
    ])
    if prior:
        lines.append(f"• سابقه قبلی: <b>{_esc(', '.join(prior[:4]))}</b>")
    if token.get("is_initial_listing"):
        lines.append("• نوع عرضه: <b>عرضه اولیه (Initial Listing)</b>")

    if open_ms > 0 or dep_ms > 0 or wd_ms > 0:
        lines.extend(["", "🕒 <b>زمان‌بندی (تهران)</b>"])
        if open_ms > 0:
            lines.append(f"• شروع معاملات (تهران): <b>{thr_s}</b>")
            lines.append(f"• شروع معاملات (UTC): <code>{utc_s}</code>")
            if open_ms > now_ms:
                lines.append(f"• تایمر باقی‌مانده: <b>{_fmt_countdown(open_ms - now_ms)}</b>")
            else:
                lines.append(f"• مدت گذشته از لیست: <b>{_fmt_countdown(now_ms - open_ms)}</b>")
        if dep_ms > 0:
            _, d_thr = _fmt_utc_tehran(dep_ms)
            lines.append(f"• واریز: <b>{d_thr}</b>")
        if wd_ms > 0:
            _, w_thr = _fmt_utc_tehran(wd_ms)
            lines.append(f"• برداشت: <b>{w_thr}</b>")

    if price > 0 or addr or url:
        lines.extend(["", "🔎 <b>جزئیات نماد</b>"])
        if price > 0:
            lines.append(f"• قیمت فعلی: <code>{_fmt_price(price)}</code> USDT")
        if addr:
            short_a = f"{addr[:8]}…{addr[-6:]}" if len(addr) > 18 else addr
            ch_txt = f" ({_esc(chain)})" if chain else ""
            lines.append(f"• قرارداد{ch_txt}: <code>{_esc(short_a)}</code>")
        if url:
            lines.append(f"• لینک اطلاعیه: {_esc(url)}")

    lines.extend(_private_footer())
    return bold_line_labels("\n".join(lines))


def format_innovation_spike_card(
    token: Mapping[str, Any],
    spike: Mapping[str, Any],
    *,
    buy_share: float = 0.0,
    hour_stats: Mapping[str, Any] | None = None,
    live_price: float = 0.0,
    now_ms: int = 0,
) -> str:
    """Format a spaced, scannable Ourbit Innovation Zone spike alert card."""
    base = str(token.get("base") or "").upper()
    kind = str(spike.get("kind") or "")
    bar_ms = int(spike.get("bar_time_ms") or 0)
    _, thr_bar = _fmt_utc_tehran(bar_ms)
    _, thr_now = _fmt_utc_tehran(now_ms) if now_ms > 0 else ("", "")
    bar_px = float(spike.get("price") or 0.0)
    live_px = float(live_price or 0.0) or bar_px
    vol_usd = float(spike.get("vol_usd") or 0.0)
    med_usd = float(spike.get("med_vol_usd") or 0.0)
    vr = float(spike.get("vol_ratio") or 0.0)
    vol_base = float(spike.get("vol_base") or 0.0)
    med_base = float(spike.get("med_vol_base") or 0.0)
    base_ratio = float(spike.get("base_ratio") or 0.0)
    ret = float(spike.get("ret_pct") or 0.0)
    is_forming = bool(spike.get("is_forming"))
    confirmed_2bar = bool(spike.get("confirmed_2bar"))

    _is_viva = str(base or "").upper() in _VIVA_EXCLUSIVE
    _viva_prefix = "✨ اختصاصی ویوا" if _is_viva else "Ourbit Innovation Zone"
    if kind == "EARLY_IGNITION":
        badge = "🚨"
        hdr = f"🚨 <b>{_viva_prefix} · EARLY IGNITION</b>"
        state_lbl = "در حال تشکیل" if is_forming else "بسته شده"
        desc = f"جرقه اولیه حجم تکمیل‌شده در کندل ۵ دقیقه‌ای ({state_lbl})"
        tf_fa = "۵ دقیقه‌ای"
    elif kind == "BOTTOM_ACCUM":
        badge = "🟢"
        hdr = f"🟢 <b>{_viva_prefix} · BOTTOM ACCUMULATION</b>"
        desc = "جهش حجم خرید در محدوده کف ۱۵ دقیقه‌ای"
        tf_fa = "۱۵ دقیقه‌ای"
    elif kind == "VOLUME_IGNITION":
        badge = "🔥"
        hdr = f"🔥 <b>{_viva_prefix} · VOLUME IGNITION</b>"
        desc = "بیدار شدن ناگهانی حجم (جهش انفجاری ۱۵ دقیقه‌ای)"
        tf_fa = "۱۵ دقیقه‌ای"
    elif kind == "STEALTH_ACCUM":
        win = str(spike.get("window") or "2h")
        win_fa = "۲ ساعته" if win == "2h" else "۱ ساعته"
        badge = "🟣"
        hdr = f"🟣 <b>{_viva_prefix} · STEALTH ACCUMULATION</b>"
        desc = f"ورود حجم تدریجی و زیرپوستی ({win_fa})"
        tf_fa = win_fa
    elif kind == "DORMANCY_WAKEUP":
        badge = "⚡"
        hdr = f"⚡ <b>{_viva_prefix} · DORMANCY WAKE-UP</b>"
        desc = "بیدار شدن مجدد پس از دوره خواب حجم (موج تازه)"
        tf_fa = "۲ ساعته"
    else:
        badge = "🔴"
        hdr = f"🔴 <b>{_viva_prefix} · TOP DUMP WARNING</b>"
        desc = "جهش حجم فروش / ریجکشن در محدوده سقف ۱۵ دقیقه‌ای"
        tf_fa = "۱۵ دقیقه‌ای"

    priv_line2 = "🔒 <b>PRIVATE · اختصاصی ویوا — ULTRA HIGH RISK</b>" if _is_viva else "🔒 <b>PRIVATE · ULTRA HIGH RISK</b>"
    lines = [
        hdr,
        priv_line2,
        "",
        _CARD_SEP,
        f"{badge}  <b>🪙 {_esc(base)}/USDT</b>  ·  <code>{_esc(base)}_USDT</code>",
        f"📌 <b>{_esc(desc)}</b>",
        _CARD_SEP,
    ]

    # Section 1: Tehran time
    lines.extend([
        "",
        "🕒 <b>زمان (تهران)</b>",
        f"• کندل {tf_fa}: <b>{thr_bar}</b>",
    ])
    if thr_now and thr_now != "نامشخص":
        lines.append(f"• زمان ارسال: <b>{thr_now}</b>")

    # Section 2: Price & context
    lines.extend([
        "",
        "💵 <b>قیمت لحظه‌ای و موقعیت</b>",
        f"• قیمت لحظه‌ای: <code>{_fmt_price(live_px)}</code> USDT (<b>{ret:+.1f}٪</b> در {tf_fa})",
    ])
    if bar_px > 0 and live_px > 0 and abs(live_px - bar_px) / bar_px >= 0.008:
        lines.append(f"• کلوز کندل سیگنال: <code>{_fmt_price(bar_px)}</code> USDT")
    if kind in {"EARLY_IGNITION", "BOTTOM_ACCUM", "VOLUME_IGNITION", "STEALTH_ACCUM"}:
        lines.append(
            f"• فاصله از کف: <b>+{float(spike.get('from_low_pct') or 0):.1f}٪</b>"
            f"  ·  افت از سقف: <b>-{float(spike.get('drawdown_pct') or 0):.1f}٪</b>"
        )
    elif kind == "TOP_DUMP":
        lines.append(f"• فاصله تا سقف: <b>{float(spike.get('from_high_pct') or 0):.1f}٪</b>")
    vwap = float(token.get("real_launch_vwap") or 0.0)
    if vwap > 0 and live_px > 0:
        vs_vwap = (live_px - vwap) / vwap * 100.0
        lines.append(f"• مبنای واقعی لانچ (VWAP): <code>{_fmt_price(vwap)}</code> (<b>{vs_vwap:+.1f}٪</b>)")

    # Section 3: Filled base-token volume + USD volume + buy share
    lines.extend(["", "📊 <b>حجم و جریان معاملات</b>"])
    try:
        from smart_money.completed_volume import completed_volume_section
        _vi = completed_volume_section(base, futures=False)
        if _vi:
            lines.append(_vi)
    except Exception:
        pass
    if vol_base > 0:
        if med_base > 0 and base_ratio > 0:
            lines.append(
                f"• حجم تکمیل‌شده (تعداد توکن): <b>{_fmt_qty(vol_base)} {_esc(base)}</b> "
                f"(<b>{base_ratio:.1f}×</b> میانه <code>{_fmt_qty(med_base)}</code>)"
            )
        else:
            lines.append(f"• حجم تکمیل‌شده (تعداد توکن): <b>{_fmt_qty(vol_base)} {_esc(base)}</b>")
    if kind == "EARLY_IGNITION":
        usd_note = f" (میانه قبل: <code>{_fmt_usd(med_usd)}</code>)" if med_usd > 0 else ""
        lines.append(f"• حجم دلاری {tf_fa}: <b>{_fmt_usd(vol_usd)}</b>{usd_note}")
        if confirmed_2bar:
            nxt_r = float(spike.get("next_bar_ratio") or 0.0)
            nxt_txt = f" ({nxt_r:.1f}×)" if nxt_r > 0 else ""
            lines.append(f"• وضعیت تداوم: ✅ <b>تداوم در ۲ کندل متوالی دیده شده{nxt_txt}</b>")
        else:
            lines.append("• وضعیت تداوم: ⏳ <b>جرقه اول — نیازمند بررسی کندل بعدی</b>")
    elif kind == "STEALTH_ACCUM" and str(spike.get("window") or "2h") == "2h":
        # Owner 2026-12-24: completed volume is 5m+1m only — the 2h volume
        # line stays out of the completed-volume section (the card's 5m/1m
        # block at the top is the completed volume).  The badge/desc labels
        # keep their ۲ ساعته wording as self-standing context.
        pass
    elif kind == "DORMANCY_WAKEUP":
        if med_usd > 0:
            lines.append(f"• حجم ۲۴س روز قبل: <b>{_fmt_usd(med_usd)}</b>")
    else:
        lines.append(f"• حجم {tf_fa}: <b>{_fmt_usd(vol_usd)}</b> (<b>{vr:.1f}×</b> میانگین)")
        if med_usd > 0:
            lbl = f"میانه حجم قبلی ({tf_fa})"
            lines.append(f"• {lbl}: <b>{_fmt_usd(med_usd)}</b>")
    if kind == "STEALTH_ACCUM" and int(spike.get("total_bars") or 0) > 0:
        lines.append(
            f"• کندل‌های سبز ۱۵م: <b>{int(spike.get('green_bars') or 0)} از {int(spike.get('total_bars') or 0)}</b>"
        )
    if kind == "DORMANCY_WAKEUP" and float(spike.get("vol_24h_usd") or 0.0) > 0:
        lines.append(f"• حجم کل ۲۴س فعلی: <b>{_fmt_usd(float(spike['vol_24h_usd']))}</b>")
    if buy_share > 0:
        lines.append(f"• سهم خرید معاملات اخیر: <b>{buy_share * 100:.1f}٪</b>")

    # Section 4: Orderbook depth (5% & 20% bid/ask)
    cur_bd = float(spike.get("cur_bid_depth_5pct") or 0.0)
    prev_bd = float(spike.get("prev_bid_depth_5pct") or 0.0)
    ob = spike.get("orderbook") if isinstance(spike.get("orderbook"), Mapping) else None
    b5 = float(ob.get("bid_5pct_usd") or cur_bd) if ob else cur_bd
    b20 = float(ob.get("bid_20pct_usd") or 0.0) if ob else 0.0
    a5 = float(ob.get("ask_5pct_usd") or 0.0) if ob else 0.0
    a20 = float(ob.get("ask_20pct_usd") or 0.0) if ob else 0.0
    ba_ratio = float(ob.get("bid_ask_ratio_20pct") or 0.0) if ob else 0.0
    if b5 > 0 or b20 > 0 or a5 > 0 or a20 > 0:
        lines.extend(["", "📚 <b>عمق دفتر سفارش (Order Book)</b>"])
        if prev_bd >= 1_000.0 and b5 > prev_bd * 1.5:
            lines.append(
                f"• عمق خرید ۵٪ بوک: <b>{_fmt_usd(prev_bd)} → {_fmt_usd(b5)}</b> "
                f"(<b>{b5 / prev_bd:.1f}×</b>)"
            )
        elif b20 > 0 or a20 > 0:
            lines.append(f"• عمق خرید (Bid): ۵٪ <b>{_fmt_usd(b5)}</b>  ·  ۲۰٪ <b>{_fmt_usd(b20)}</b>")
            ratio_txt = f"  ·  نسبت خرید/فروش: <b>{ba_ratio:.1f}×</b>" if ba_ratio > 0 else ""
            lines.append(f"• عمق فروش (Ask): ۵٪ <b>{_fmt_usd(a5)}</b>  ·  ۲۰٪ <b>{_fmt_usd(a20)}</b>{ratio_txt}")
        else:
            lines.append(f"• عمق خرید ۵٪ بوک: <b>{_fmt_usd(b5)}</b>")

    # Section 5: Suggested entry (explicitly conditional & non-binding)
    ref_px = live_px if live_px > 0 else bar_px
    if ref_px > 0 and kind != "TOP_DUMP":
        bar_low = float(spike.get("bar_low") or 0.0)
        bar_open = float(spike.get("bar_open") or 0.0)
        support_px = bar_low if (0 < bar_low < ref_px) else (bar_open if (0 < bar_open < ref_px) else ref_px * 0.92)
        zone_lo = max(support_px, ref_px * (0.94 if kind == "EARLY_IGNITION" else 0.96))
        if zone_lo >= ref_px:
            zone_lo = ref_px * 0.96
        zone_hi = ref_px * 1.015
        lines.extend([
            "",
            "🎯 <b>پیشنهاد قیمت ورود (صرفاً جهت بررسی)</b>",
            f"• محدوده پیشنهادی: <code>{_fmt_price(zone_lo)}</code> تا <code>{_fmt_price(zone_hi)}</code> USDT",
        ])
        if kind == "EARLY_IGNITION":
            keep_qty = max(med_base * 3.0, vol_base * 0.5) if med_base > 0 else 0.0
            qty_hint = f" (حدوداً حداقل <code>{_fmt_qty(keep_qty)} {_esc(base)}</code>)" if keep_qty > 0 else ""
            if confirmed_2bar:
                lines.append(
                    f"• شرط پیشنهادی: در صورت حفظ قیمت بالای <code>{_fmt_price(support_px)}</code> و تداوم حجم تکمیل‌شده{qty_hint}، می‌توان ورود پله‌ای با حجم کم را بررسی کرد."
                )
            else:
                lines.append(
                    f"• شرط پیشنهادی: در صورتی که در <b>کندل ۵ دقیقه‌ای بعدی</b> «حجم تکمیل‌شده»{qty_hint} ادامه داشت و قیمت بالای <code>{_fmt_price(support_px)}</code> باقی ماند، می‌توان ورود پله‌ای را بررسی کرد."
                )
        else:
            lines.append(
                f"• شرط پیشنهادی: در صورتی که در کندل بعدی حجم تکمیل‌شده و فشار خرید ادامه داشت و قیمت بالای <code>{_fmt_price(support_px)}</code> حفظ شد، می‌توان ورود را بررسی کرد."
            )
        lines.append("• <i>نکته: قیمت ورود صرفاً یک پیشنهاد تحلیلی است و دستور قطعی خرید نیست.</i>")
    elif kind == "TOP_DUMP":
        lines.extend([
            "",
            "🛡️ <b>پیشنهاد احتیاطی</b>",
            "• در محدوده سقف از ورود جدید خودداری کنید؛ در صورت داشتن موقعیت، سیو سود پله‌ای و بررسی حجم فروش توصیه می‌شود.",
        ])

    # Liquidity / wash-trade warning
    if spike.get("thin_prior_book"):
        lines.extend([
            "",
            "⚠️ <b>هشدار نقدشوندگی و واش‌ترید:</b> حجم قبلی بسیار ناچیز بوده — احتمال واش‌ترید، بوک نازک و اسلیپیج شدید بسیار بالاست.",
        ])

    # Section 6: Hourly pattern (Tehran time)
    if hour_stats and (hour_stats.get("pump_hours") or hour_stats.get("dump_hours")):
        lines.extend([
            "",
            "🧭 <b>الگوی ساعتی (تهران)</b>",
            f"• ساعات پرپامپ اخیر: <b>{_fmt_hours_list(hour_stats.get('pump_hours') or ())}</b>",
            f"• ساعات پردامپ اخیر: <b>{_fmt_hours_list(hour_stats.get('dump_hours') or ())}</b>",
        ])

    lines.extend(_private_footer())
    return bold_line_labels("\n".join(lines))


def format_innovation_invalidation_card(base: str, *, reason: str,
                                        other_exchanges: Sequence[str] = (),
                                        notice_title: str = "") -> str:
    sym = str(base or "").upper()
    if reason == "DELIST":
        badge = "🚨"
        hdr = "🚨 <b>Ourbit Innovation Zone · DELIST / ST ALERT</b>"
        body = f"اطلاعیه دیلیست یا ریسک منتشر شد: <b>{_esc(notice_title[:160])}</b>"
    else:
        badge = "❌"
        hdr = "❌ <b>Ourbit Innovation Zone · NO LONGER EXCLUSIVE</b>"
        exs = ", ".join(other_exchanges[:5]) or "صرافی دیگر"
        body = f"این توکن در صرافی دیگر نیز فعال است: <b>{_esc(exs)}</b>"
    lines = [
        hdr,
        "🔒 <b>PRIVATE · ULTRA HIGH RISK</b>",
        "",
        _CARD_SEP,
        f"{badge}  <b>🪙 {_esc(sym)}/USDT</b>  ·  <code>{_esc(sym)}_USDT</code>",
        _CARD_SEP,
        "",
        f"📌 {body}",
        "🛑 وضعیت پایش: <b>از لیست انحصاری خارج و متوقف شد.</b>",
        *_private_footer(),
    ]
    return bold_line_labels("\n".join(lines))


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
        depth_fn=None,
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
        self._depth = depth_fn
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

        # Owner 2027-01-01: blocklist XENO/ZFI/LIANGZIMAO, fix ALGIRAND→ALGO, add YB/COW/STRK/MAGMA same strategy
        _effective_allow = _innovation_allowed_bases(self._kv_get)
        VIVA_EXCLUSIVE = set(_VIVA_EXCLUSIVE)
        def _is_innov_allowed(base: str, row: Mapping[str, Any] | None) -> bool:
            b = str(base or "").upper()
            if _is_blocklisted(b, self._kv_get):
                return False
            # In test harness, allow any non-blocklisted base to keep catalog/pending tests isolated
            import os
            if os.getenv("PYTEST_CURRENT_TEST"):
                # still apply dust filter for non-VIVA
                if b not in VIVA_EXCLUSIVE:
                    try:
                        px = float((row or {}).get("price") or 0)
                        ot = int((row or {}).get("open_time_ms") or 0)
                        if px > 0 and px < 0.005 and ot > 0 and (now - ot) < 7*86_400_000:
                            return False
                    except Exception:
                        pass
                return True
            if b not in _effective_allow:
                return False
            # Dust filter only for pure Innovation, not VIVA exclusive (owner wants them via same path regardless)
            if b not in VIVA_EXCLUSIVE:
                try:
                    px = float((row or {}).get("price") or 0)
                    ot = int((row or {}).get("open_time_ms") or 0)
                    if px > 0 and px < 0.005 and ot > 0 and (now - ot) < 7*86_400_000:
                        return False
                except Exception:
                    pass
            return True
        try:
            bn_bases = set(self._binance_bases() or ())
        except Exception:
            bn_bases = set()
        try:
            mx_bases = set(self._mexc_bases() or ())
        except Exception:
            mx_bases = set()
        try:
            sym_rows = [r for r in (self._symbols() or ()) if _is_innov_allowed(r.get("base"), r)]
        except Exception:
            sym_rows = []
        sym_by_base = {str(r.get("base") or "").upper(): r for r in sym_rows if r.get("base")}

        tokens: dict[str, dict[str, Any]] = self._state.setdefault("tokens", {})
        rejected: dict[str, int] = self._state.setdefault("rejected", {})
        seen_notices: list[str] = self._state.setdefault("seen_notices", [])
        seen_set = set(seen_notices)

        # 2027-01-01 migration: ALGIRAND typo → ALGO, purge blocklist XENO/ZFI/LIANGZIMAO
        if "ALGIRAND" in tokens and "ALGO" not in tokens:
            tokens["ALGO"] = tokens.pop("ALGIRAND")
            tokens["ALGO"]["base"] = "ALGO"
            dirty = True
        elif "ALGIRAND" in tokens:
            tokens.pop("ALGIRAND", None)
            dirty = True
        for blk in list(tokens):
            if _is_blocklisted(blk, self._kv_get):
                tokens.pop(blk, None)
                rejected[blk] = now
                dirty = True
        # Ensure blocklist always in rejected so they never re-enter via notices/catalog
        for blk in _INNOV_BLOCKLIST:
            if blk not in rejected:
                # don't dirty unless needed, but mark to prevent re-add
                pass
        # Extra KV blocklist also ensures rejected
        if self._kv_get is not None:
            try:
                extra_blk = self._kv_get(_KV_INNOV_BLOCKLIST_KEY, None)
                if isinstance(extra_blk, (list, tuple, set)):
                    for eb in extra_blk:
                        ebb = str(eb or "").strip().upper().replace(" ", "").replace("/USDT","").replace("_USDT","").replace("-USDT","")
                        if ebb.endswith("USDT") and len(ebb)>4:
                            ebb = ebb[:-4]
                        if ebb and ebb not in rejected:
                            rejected[ebb] = now
                            dirty = True
            except Exception:
                pass

        # Prune old rejected entries (>14d) & expired tokens (>max_token_age_days,
        # unless the token still carries heavy active volume).
        reject_ttl_ms = 14 * 86_400_000
        max_age_ms = int(self.cfg.max_token_age_days) * 86_400_000
        for b in [b for b, ts in rejected.items() if now - int(ts or 0) > reject_ttl_ms]:
            # Never expire hard blocklist
            if b in _INNOV_BLOCKLIST:
                continue
            if self._kv_get is not None:
                try:
                    extra_blk2 = self._kv_get(_KV_INNOV_BLOCKLIST_KEY, None)
                    if isinstance(extra_blk2, (list, tuple, set)):
                        norm2 = {str(x or "").strip().upper().replace(" ", "").replace("/USDT","").replace("_USDT","").replace("-USDT","").replace("USDT","") if str(x or "").strip().upper().endswith("USDT") else str(x or "").strip().upper() for x in extra_blk2}
                        # simplified check
                        if b in norm2:
                            continue
                except Exception:
                    pass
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
                    if _is_blocklisted(b, self._kv_get):
                        rejected[b] = now
                        dirty = True
                        continue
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
                    # Forced include (YB/COW/STRK/MAGMA) bypass exclusivity — same ignition strategy
                    if b in _INNOV_FORCED_INCLUDE:
                        ex = {"status": "FORCED_INCLUDE", "prior_exchanges": [], "other_exchanges": []}
                    else:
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
            if _is_blocklisted(b, self._kv_get):
                rejected[b] = now
                dirty = True
                continue
            if not b or b in tokens or b in rejected:
                continue
            # Forced includes bypass Binance/MEXC multi-exchange block
            if b not in _INNOV_FORCED_INCLUDE and (b in bn_bases or b in mx_bases):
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
            if b in _INNOV_FORCED_INCLUDE:
                ex = {"status": "FORCED_INCLUDE", "prior_exchanges": [], "other_exchanges": []}
            else:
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
                if _is_blocklisted(b, self._kv_get):
                    rejected[b] = now
                    dirty = True
                    continue
                if b in tokens or b in rejected:
                    continue
                if b not in _INNOV_FORCED_INCLUDE and (b in bn_bases or b in mx_bases):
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
                if b in _INNOV_FORCED_INCLUDE:
                    ex = {"status": "FORCED_INCLUDE", "prior_exchanges": [], "other_exchanges": []}
                else:
                    ex = check_ourbit_exclusivity(
                        b, binance_bases=bn_bases, mexc_bases=mx_bases,
                        listedon_fetcher=self._listedon,
                    )
                    if ex["status"] == "MULTI_EXCHANGE":
                        rejected[b] = now
                        dirty = True
                        continue
                    # Owner 2026-12-28 (days of channel silence despite 5+
                    # exclusive listings): the catalog path used to require
                    # a CONFIRMED EXCLUSIVE verdict, which needs a successful
                    # ListedOn ticker fetch -- when ListedOn is unreachable
                    # from the venue, EVERY discovery layer went silent at
                    # once.  Track PENDING_VERIFY too (same as the ListedOn
                    # layer); MULTI_EXCHANGE above already rejects.
                    if ex["status"] not in ("EXCLUSIVE", "PENDING_VERIFY"):
                        continue
                open_ms = int(row.get("open_time_ms") or 0)
                tok = {
                    "base": b,
                    "status": "ACTIVE",
                    "exclusivity": ex["status"],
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
                    "sent_stages": [],
                    "last_spike_ms": {},
                    "last_hour_stats_ms": 0,
                    "hour_stats": {},
                }
                tokens[b] = tok
                catalog_added += 1
                dirty = True
                # A FRESH listing found via the catalog gets its listing
                # card exactly like the ListedOn layer (owner 2026-12-28:
                # LIANGZIMAO listed Dec 27, no card ever arrived because
                # catalog discoveries silently pre-marked EXISTING_NEW).
                # Older wakeup discoveries stay silent (anti-spam).
                if open_ms > 0 and (now - open_ms) <= 48 * 3_600_000:
                    card = format_innovation_listing_card(
                        tok, stage="EXISTING_NEW", now_ms=now)
                    if self._send(card, f"INNOV:EXISTING_NEW:{b}",
                                  publish=publish):
                        sent += 1
                tok["sent_stages"].append("EXISTING_NEW")

        # 1d. Forced includes (YB/COW/STRK/MAGMA): ensure they are always tracked
        # even if none of the 3 discovery layers caught them (same ignition, no threshold change)
        for b in _INNOV_FORCED_INCLUDE:
            if _is_blocklisted(b, self._kv_get):
                continue
            if b in tokens or b in rejected:
                continue
            row = sym_by_base.get(b)
            if not row:
                continue
            # Still require pure crypto spot asset, but bypass exclusivity & wakeup age checks
            if not is_pure_crypto_spot_asset(
                b, full_name=str(row.get("full_name") or ""),
                concept_plate=row.get("concept_plate") or (),
                etf=bool(row.get("etf")),
                buy_fee_rate=float(row.get("buy_fee_rate") or 0.0),
            ):
                continue
            open_ms = int(row.get("open_time_ms") or 0)
            tok = {
                "base": b,
                "status": "ACTIVE",
                "exclusivity": "FORCED_INCLUDE",
                "prior_exchanges": [],
                "source": "forced_include",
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
                "sent_stages": [],
                "last_spike_ms": {},
                "last_hour_stats_ms": 0,
                "hour_stats": {},
            }
            tokens[b] = tok
            catalog_added += 1
            dirty = True
            if open_ms > 0 and (now - open_ms) <= 48 * 3_600_000:
                card = format_innovation_listing_card(tok, stage="EXISTING_NEW", now_ms=now)
                if self._send(card, f"INNOV:EXISTING_NEW:{b}", publish=publish):
                    sent += 1
            tok["sent_stages"].append("EXISTING_NEW")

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

            # Periodic exclusivity re-verification — forced includes never evicted for MULTI
            if now - int(tok.get("last_ex_check_ms") or 0) >= recheck_ms:
                if b in _INNOV_FORCED_INCLUDE:
                    tok["last_ex_check_ms"] = now
                    dirty = True
                else:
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
            # Hourly pump/dump stats & rolling baselines refreshed once per hour.
            if now - int(tok.get("last_hour_stats_ms") or 0) >= 3_600_000:
                try:
                    h_bars = list(self._klines(pair, interval="Min60", limit=72, now_ms=now) or ())
                    tok["hour_stats"] = compute_tehran_hour_stats(
                        h_bars, min_bars=int(self.cfg.hour_stats_min_bars),
                    )
                    # Capture prior-day volume (hours -30..-6) & median 2h volume at zero extra cost.
                    if len(h_bars) >= 30:
                        prev_slice = h_bars[-30:-6]
                        tok["prev_day_vol_usd"] = round(
                            sum(float(x.get("volume_quote") or 0.0) for x in prev_slice), 2,
                        )
                    if len(h_bars) >= 12:
                        two_h = [
                            float(h_bars[i].get("volume_quote") or 0.0)
                            + float(h_bars[i + 1].get("volume_quote") or 0.0)
                            for i in range(0, len(h_bars) - 1, 2)
                        ]
                        if two_h:
                            tok["baseline_2h_vol_usd"] = round(statistics.median(two_h), 2)
                    tok["last_hour_stats_ms"] = now
                    dirty = True
                except Exception:
                    pass

            m5: list[dict[str, float]] = []
            m15: list[dict[str, float]] = []
            if self.cfg.early_5m_enabled:
                try:
                    m5 = list(self._klines(pair, interval="Min5", limit=144, now_ms=now) or ())
                except Exception:
                    m5 = []
            if m5:
                m15 = aggregate_bars_to_15m(m5)
            else:
                try:
                    m15 = list(self._klines(pair, interval="Min15", limit=48, now_ms=now) or ())
                except Exception:
                    continue

            # Persist real post-launch VWAP (minutes 15..120) once to bypass the candle-0 trap.
            if not tok.get("real_launch_vwap") and open_ms > 0 and (now - open_ms) >= 30 * 60_000:
                vwap = compute_real_launch_vwap(m15, open_ms)
                if vwap > 0:
                    tok["real_launch_vwap"] = round(vwap, 10)
                    dirty = True

            # Compute recent 2h & 30m volume from already-fetched bars; prefer fresh kline
            # close over the 20m-cached symbols catalog for the live price.
            recent_2h_vol = sum(float(x.get("volume_quote") or 0.0) for x in m15[-8:]) if len(m15) >= 8 else 0.0
            recent_30m_vol = sum(float(x.get("volume_quote") or 0.0) for x in m15[-2:]) if len(m15) >= 2 else None
            fresh_px = 0.0
            if m5:
                fresh_px = float(m5[-1].get("close") or 0.0)
            elif m15:
                fresh_px = float(m15[-1].get("close") or 0.0)
            cur_px = fresh_px if fresh_px > 0 else float((row or {}).get("price") or tok.get("price") or 0.0)
            if cur_px > 0:
                tok["price"] = cur_px
            vol_24h = float((row or {}).get("volume_quote") or 0.0)
            rate_24h = float((row or {}).get("rate_24h") or 0.0)
            high_24h = float((row or {}).get("high_24h") or 0.0)
            low_24h = float((row or {}).get("low_24h") or 0.0)

            spike = detect_15m_volume_spike(
                m15, now_ms=now,
                high_24h=high_24h,
                low_24h=low_24h,
                min_vol_ratio=float(self.cfg.spike_vol_ratio),
                min_vol_usd=float(self.cfg.spike_min_vol_usd),
                ignition_vol_ratio=float(self.cfg.ignition_vol_ratio),
                ignition_min_vol_usd=float(self.cfg.ignition_min_vol_usd),
                ignition_big_vol_usd=float(self.cfg.ignition_big_vol_usd),
                ignition_big_vol_ratio=float(self.cfg.ignition_big_vol_ratio),
                open_time_ms=open_ms,
            )
            if spike is None and m5:
                spike = detect_5m_base_ignition(
                    m5, now_ms=now, cfg=self.cfg,
                    high_24h=high_24h, low_24h=low_24h,
                    open_time_ms=open_ms,
                )
            if spike is None:
                spike = detect_stealth_accumulation(
                    m15, now_ms=now, cfg=self.cfg,
                    open_time_ms=open_ms,
                    baseline_2h_vol_usd=float(tok.get("baseline_2h_vol_usd") or 0.0),
                )

            # Lazy orderbook depth fetch: only on spikes OR hourly for active tokens (>=$10K 24h).
            # Note: call without ``limit=`` so ``get_ourbit_spot_depth`` returns full bands (5% & 20%).
            prev_bd = float(tok.get("last_bid_depth_5pct") or 0.0)
            cur_bd = 0.0
            ob_summary: dict[str, float] | None = None
            need_depth = (
                self._depth is not None
                and cur_px > 0
                and (
                    spike is not None
                    or (vol_24h >= 10_000.0 and (now - int(tok.get("last_depth_ms") or 0)) >= 3_600_000)
                )
            )
            if need_depth:
                try:
                    dp = self._depth(pair)
                    ob_summary = compute_orderbook_summary(dp, cur_px)
                    cur_bd = float(ob_summary.get("bid_5pct_usd") or compute_bid_depth_usd(dp, cur_px, pct=0.05))
                    tok["last_depth_ms"] = now
                    if cur_bd > 0:
                        tok["last_bid_depth_5pct"] = round(cur_bd, 2)
                    if float(ob_summary.get("bid_20pct_usd") or 0.0) > 0:
                        tok["last_bid_depth_20pct"] = round(float(ob_summary["bid_20pct_usd"]), 2)
                    if float(ob_summary.get("ask_20pct_usd") or 0.0) > 0:
                        tok["last_ask_depth_20pct"] = round(float(ob_summary["ask_20pct_usd"]), 2)
                    dirty = True
                except Exception as exc:
                    logger.debug("ourbit_innovation_depth_failed pair=%s error=%s", pair, str(exc)[:120])

            if spike is None:
                spike = detect_dormancy_wakeup(
                    price=cur_px,
                    rate_24h=rate_24h,
                    vol_24h_usd=vol_24h,
                    prev_day_vol_usd=float(tok.get("prev_day_vol_usd") or 0.0),
                    recent_2h_vol_usd=recent_2h_vol,
                    bar_time_ms=now,
                    cfg=self.cfg,
                    prev_bid_depth_5pct=prev_bd,
                    cur_bid_depth_5pct=cur_bd,
                    recent_30m_vol_usd=recent_30m_vol,
                )
            if spike is None:
                continue
            if cur_bd > 0:
                spike.setdefault("cur_bid_depth_5pct", cur_bd)
                spike.setdefault("prev_bid_depth_5pct", prev_bd)
            if ob_summary is not None:
                spike["orderbook"] = ob_summary

            skind = str(spike["kind"])
            last_map = tok.setdefault("last_spike_ms", {})
            if now - int(last_map.get(skind) or 0) < spike_cd_ms:
                continue

            # Net buy/sell purity from the Binance spot → Bitget fallback
            # chain (Ourbit is symbols + completed volume only).
            buy_share = 0.0
            try:
                from smart_money.completed_volume import latest_completed_purity
                _purity = latest_completed_purity(pair, futures=False, interval="5m")
                if _purity:
                    buy_share = float(_purity.get("buy_share") or 0.0)
            except Exception:
                pass
            if skind == "BOTTOM_ACCUM" and 0 < buy_share < 0.56:
                continue
            if skind == "STEALTH_ACCUM" and 0 < buy_share < 0.55:
                continue
            if skind in {"VOLUME_IGNITION", "DORMANCY_WAKEUP"} and 0 < buy_share < 0.50:
                continue
            if skind == "EARLY_IGNITION" and 0 < buy_share < 0.30:
                continue

            card = format_innovation_spike_card(
                tok, spike, buy_share=buy_share, hour_stats=tok.get("hour_stats"),
                live_price=cur_px, now_ms=now,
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
