"""Lightweight public Spot market-data client (Ourbit Spot).

Ourbit is the single venue for the Spot/Innovation/Volume-Ignite setups
(owner 2026-12-22).  Read-only, unauthenticated endpoints verified live:
- Ourbit Spot (``https://www.ourbit.com``):
  - ``GET /api/platform/spot/market/symbols`` (``data.USDT[]``, cached 20m)
  - ``GET /api/platform/spot/market/symbol?symbol=<PAIR>``
  - ``GET /api/platform/spot/market/kline?symbol=<PAIR>&interval=Min15|Min60|Hour4|Day1&start=<ms>&end=<ms>``
    (NOTE: query ``start``/``end`` are milliseconds; response ``t`` is unix seconds!)
  - ``GET /api/platform/spot/market/deals?symbol=<PAIR>`` (``T=1`` buy, ``T=2`` sell)
  - ``GET /api/platform/spot/market/depth?symbol=<PAIR>``
  - ``GET /api/platform/site_info/notice`` (20 latest announcements)
  - ``GET /en-US/support/articles/<id>`` (SSR announcement HTML)

Also hosts ``is_pure_crypto_spot_asset`` to strictly exclude stablecoins,
tokenized stocks/RWAs, Ondo/bStocks/xStocks, leveraged ETFs, commodities
(gold/silver/oil), prediction markets, and fiat-pegged tokens.
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

OURBIT_WEB_BASE = os.getenv("OURBIT_WEB_BASE_URL", "https://www.ourbit.com").rstrip("/")
MEXC_API_BASE = os.getenv("MEXC_API_BASE_URL", "https://api.mexc.com").rstrip("/")
# Kept for the Ourbit Innovation Zone's strict-exclusivity check (a token "strictly
# Ourbit-only" must not also be listed on either peer venue).  These are bases
# sets for EXCLUSION, never trading data.
BINANCE_DATA_BASE = os.getenv("BINANCE_DATA_BASE_URL", "https://data-api.binance.vision").rstrip("/")
_TIMEOUT = float(os.getenv("SPOT_HTTP_TIMEOUT_SECONDS", "12"))
_OURBIT_MIN_INTERVAL = float(os.getenv("OURBIT_SPOT_MIN_INTERVAL", "0.14"))

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
})
_RETRY = Retry(
    total=2,
    connect=2,
    read=2,
    backoff_factor=0.5,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset(["GET"]),
    respect_retry_after_header=True,
)
_SESSION.mount("https://", HTTPAdapter(max_retries=_RETRY, pool_connections=6, pool_maxsize=6))

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, Any]] = {}
_OURBIT_RATE_LOCK = threading.Lock()
_OURBIT_LAST_AT = 0.0

_STABLECOINS = frozenset({
    "USDT", "USDC", "USDE", "USD1", "FDUSD", "TUSD", "BUSD", "DAI", "USDP",
    "PYUSD", "FRAX", "USDD", "GUSD", "LUSD", "SUSD", "EURC", "EURI", "AEUR",
    "EURT", "EURS", "CRVUSD", "GHO", "USDS", "RLUSD", "USDY", "USDG", "USD0",
    "AUSD", "UUSD", "MIM", "CUSD", "TRYB", "IDRT", "BIDR", "TGBP", "TAUD",
    "TCAD", "BRLA", "ZUSD", "OUSD", "DOLA", "MKUSD", "USTC", "USX", "USDJ",
    "USDB", "USDM", "USDN", "USDR", "CADC", "XSGD", "VAI", "FEI", "YUSD",
    "HUSD", "MUSD", "USDL", "USDZ", "SDAI", "SUSDE", "SUSDS", "OUSG", "BUIDL",
    "USCC", "BENJI", "USDX", "EUSD", "HYUSD", "BFUSD", "RWUSD", "LDUSDT",
    "EUTBL", "TBILL", "STBT", "USYC", "USDA", "USDK", "USDV", "XUSD", "EURR",
    "USDRW", "PAX", "NUSD", "CEUR", "JEUR", "GBPT", "CHF", "EUR", "GBP", "JPY",
    "AUD", "CAD", "TRY", "BRL", "ARS", "UAH", "PLN", "RON", "ZAR", "NGN", "MXN",
    "USDF", "AVUSD", "APYUSD", "JPYSC", "USDQ", "USDAT", "USDS", "FRXUSD",
    "USD3", "YIELDUSD", "SAVUSD", "USR", "RLP",
    # Owner 2026-12-29: stables kept reappearing -- new tickers (USDT0,
    # USDH, USD₼-style variants) slip any fixed list.  The pattern law
    # in is_stable_base() below is the real gate; this list stays as
    # the explicit fast path.
    "USDT0", "USDH", "USDF0", "USDGO", "USDV0", "EUSD0",
})

_STABLE_LEGIT_BASES = frozenset({
    # Non-stable tokens whose tickers merely resemble stable patterns
    # (USD-prefixed protocols / unrelated names) -- never pattern-block.
    "USUAL", "USDN1", "USDAI",
})


def is_stable_base(base: str) -> bool:
    """Pattern law for stablecoins / fiat pegs (owner 2026-12-29).

    A fixed ticker list always lags new listings (USDT0, USDH, wrapped
    wUSDC, yield variants...), so stability is judged by SHAPE too:
    * explicit list (incl. numeric-prefix variants like 1000USDX),
    * ``USD`` + up to 2 alphanumerics (USD, USD0, USD1, USDH, USDT0 by
      suffix rule below, USDZ...) -- minus the legit whitelist,
    * ``<something>USD`` short tickers (CRVUSD-shape) -- minus bases
      that are known non-stables,
    * wrapped/staked forms (``w``/``s`` prefix over a stable base).
    """
    sym = str(base or "").strip().upper()
    if not sym or sym in _STABLE_LEGIT_BASES:
        return False
    variants = {sym}
    for _pfx in ("10000", "1000", "100", "1M", "10M"):
        if sym.startswith(_pfx) and len(sym) > len(_pfx):
            variants.add(sym[len(_pfx):])
    if any(v in _STABLECOINS for v in variants):
        return True
    for v in tuple(variants):
        # wrapped / staked: wUSDC, sUSDE, xUSD-style prefixes
        if len(v) > 4 and v[0] in "WSX" and v[1:] in _STABLECOINS:
            return True
        # USD + up to two alphanumerics (USD, USD0, USD1, USDH, USDQ...)
        if re.fullmatch(r"USD[0-9A-Z]{0,2}", v):
            return True
        # <head>USD short pegged tickers (CRVUSD, FRAXUSD, XYZUSD...)
        if v.endswith("USD") and 4 <= len(v) <= 9 and v[:-3] not in (
                "KAS", "BCH"):
            return True
    return False

_NON_CRYPTO_TICKERS = frozenset({
    # Metals, oil, commodities
    "XAU", "XAG", "XPT", "XPD", "PAXG", "XAUT", "KAG", "KAU", "WTI", "USOIL",
    "UKOIL", "BRENT", "NGAS", "OIL", "GOLD", "SILVER", "COPPER", "PLATINUM",
    "PALLADIUM", "CRUDE", "CORN", "WHEAT", "SOY", "COFFEE", "SUGAR", "SLVON",
    "GLDON", "IAUON", "XAUTUSDT", "PAXGUSDT", "DGX", "PMGT", "CACHE", "CGLD",
    # Equities / ETFs / Tokenized stocks (Ondo, xStocks, bStocks)
    "AAPL", "MSFT", "GOOG", "GOOGL", "AMZN", "NVDA", "TSLA", "META", "NFLX",
    "AMD", "INTC", "COIN", "MSTR", "PLTR", "MCD", "MCDON", "SPY", "QQQ", "IWM",
    "DIA", "VOO", "TLT", "GLD", "SLV", "BABA", "DIS", "NKE", "KO", "PEP",
    "JPM", "BAC", "UNH", "JNJ", "PFE", "XOM", "CVX", "WMT", "ORCL", "CRM",
    "AVGO", "ARM", "UBER", "ABNB", "HOOD", "PYPL", "SHOP", "SNAP", "RBLX",
    "CRWD", "SNOW", "SMCI", "QCOM", "TSM", "ASML", "LLY", "BRK", "BRKB", "NVO",
    "IBM", "CSCO", "COST", "CRCL", "BILI", "SPOT", "GME", "AMC", "RIVN",
    "LCID", "NIO", "XPEV", "PDD", "JD", "BIDU", "SONY", "SAP", "ACN", "ADBE",
    "TXN", "INTU", "NOW", "PANW", "LMT", "RTX", "CAT", "DE", "GS", "MS",
    "BLK", "SCHW", "AXP", "VTI", "QQQM", "SGOV", "SHV", "HYG", "EEM", "VIX",
    "DXY", "SPX500", "NAS100", "US30", "US500", "US100", "NDX", "DJIA",
    "FIG", "SBET", "BMNR", "MARA", "RIOT", "CLSK", "HIMS", "OKLO", "RDDT",
    "APP", "MP", "VST", "CEG", "GEV", "UNHON", "AAON",
    # Common xStocks / Ondo suffixes
    "AAPLX", "MSFTX", "GOOGLX", "AMZNX", "NVDAX", "TSLAX", "METAX", "NFLXX",
    "AMDX", "COINX", "MSTRX", "PLTRX", "MCDX", "SPYX", "QQQX", "IWMX", "TLTX",
    "GLDX", "SLVX", "HOODX", "CRCLX", "BABAX", "ORCLX", "INTCX", "IBMX",
    "CSCOX", "GSX", "JPMX", "KOX", "PEPX", "WMTX", "XOMX", "PFEX", "LLYX",
    "NVOX", "UNHX", "JNJX", "CRWDX", "DFDVX", "TONX", "VIXON",
    # 2026-12-21 leak fix: venue tokenized listings that data/universe.py's
    # TOKENIZED_NONCRYPTO_BASES knew but this gate missed (SNXX/SOLX/NVDA
    # variants reached published cards).
    "BA", "KORU", "SAMSUNG", "SKHYNIX", "SNDK", "SNXX", "SPCX", "MU",
    "SOLX", "SOLAX", "TSLA1", "NVDA1", "SPY500X",
    "AAPLON", "MSFTON", "GOOGLON", "AMZNON", "NVDAON", "TSLAON", "METAON",
    "NFLXON", "AMDON", "COINON", "MSTRON", "PLTRON", "SPYON", "QQQON", "IWM",
    "TLTON", "HOODON", "CRCLON", "BABAON", "ORCLON", "INTCON", "IBMON",
    "SPY500", "SPYX", "CSPX", "ACWI", "SCHD", "SGOVON",
})

# Fan tokens (football/club tokens) — owner 2026-12-21: never crypto signals.
_FAN_TOKENS = frozenset({
    "JUV", "PSG", "ATM", "ACM", "BAR", "CITY", "SANTOS", "LAZIO", "PORTO",
    "ALPINE", "MENGO", "NAVI", "TRA", "FTC", "SPAIN", "POR", "ARG", "BRA",
    "GER", "ITA", "FRA", "ENG", "TUR", "CHZ", "ASR", "CITY1", "AFTV",
})

_NON_CRYPTO_PLATES = (
    "stock", "ondo", "rwa", "xstock", "bstock", "backed", "etf", "commodity",
    "commodit", "forex", "fx", "index", "indices", "metal", "gold", "silver",
    "oil", "energy", "premarket", "pre_market", "prediction", "equity",
    "equities", "treasury", "bond", "fiat", "stable",
)

_NON_CRYPTO_NAME_RE = re.compile(
    r"\b(?:ondo\s+(?:tokenized|global|markets|us)|tokenized|xstock|xstocks|"
    r"bstock|bstocks|backed\s+fi|stock\s+token|equity|equities|etf|"
    r"trust\s+token|s&p\s*500|nasdaq|dow\s+jones|treasury|t-bill|t\.bill|"
    r"u\.s\.\s*dollar|us\s+dollar|euro\s+coin|stablecoin|crude\s+oil|wti|"
    r"brent|gold\s+token|pax\s+gold|tether\s+gold|silver\s+token|"
    r"kinesis\s+gold|kinesis\s+silver|commodity|shares|mcdonald|nvidia|"
    r"apple\s+inc|microsoft|alphabet|tesla\s+inc|amazon\.com|meta\s+platforms|"
    r"microstrategy|palantir|robinhood|coinbase\s+global|circle\s+internet|"
    r"ishares|vanguard|spdr|invesco|berkshire|broadcom|"
    r"taiwan\s+semiconductor|eli\s+lilly|netflix|jpmorgan|goldman\s+sachs|"
    r"walmart|exxon|chevron|coca-cola|pepsico|pfizer|novo\s+nordisk|"
    r"alibaba|disney|nike|shopify|uber|airbnb|salesforce|oracle\s+corp|"
    r"crowdstrike|snowflake|gamestop|fan\s+token|football\s+token|"
    r"chiliz|soccer)\b",
    re.IGNORECASE,
)

_LEVERAGED_SUFFIX_RE = re.compile(r"(?:[2345][LS]|DOWN|BULL|BEAR)$")
_LEVERAGED_UP_BASES = frozenset({
    "BTC", "ETH", "BNB", "SOL", "ADA", "XRP", "DOT", "LINK", "LTC", "TRX",
    "EOS", "AAVE", "UNI", "SUSHI", "XLM", "BCH", "FIL", "SXP", "XTZ", "YFI",
    "1INCH", "DOGE", "AVAX", "MATIC", "ATOM", "NEAR", "ARB", "OP", "SUI",
    "PEPE", "SHIB", "TON", "APT", "WIF", "FTT", "BUSD", "XMR",
})

# Top-4 megacaps and wrapped/liquid-staked derivatives excluded from Spot Hunter.
# Credible mid/large alts (SUI, ADA, XRP, DOT, AVAX, LINK, HBAR, XLM, TON, TRX)
# remain eligible so Spot Hunter is not starved of real liquid assets.
_MEGACAP_OR_WRAPPED = frozenset({
    "BTC", "ETH", "BNB", "SOL", "WBTC", "WETH", "STETH", "WSTETH", "BETH",
    "WBETH", "CBETH", "BNSOL", "JITOSOL", "MSOL", "CBBTC", "BTCB", "RENBTC",
    "TBTC", "EZETH", "EETH", "RSETH", "WEETH", "RETH", "FRXETH", "SFRXETH",
    "WBNB", "ASBNB", "SLISBNB", "WSOL", "WSUI",
})

# Low-credibility assets (tap-to-earn/airdrop tokens, pure memes, collapsed
# projects, fan tokens) excluded from public Spot Hunter recommendations.
# Kept separate from ``is_pure_crypto_spot_asset`` so the private Ourbit
# Innovation Zone monitor can still inspect meme listings there.
_LOW_CREDIBILITY_SPOT_BASES = frozenset({
    # Tap-to-earn / Telegram mini-app airdrop tokens
    "HMSTR", "DOGS", "NOT", "CATI", "MAJOR", "MEMEFI", "TOMA", "BLUM", "PAWS",
    "PIXFI", "X", "HOLDCOIN", "WAT", "RBTC", "NC", "GOATS",
    # Pure memes / celebrity / micro-unit meme tokens
    "DOGE", "SHIB", "PEPE", "BONK", "FLOKI", "WIF", "BOME", "NEIRO", "TURBO",
    "BABYDOGE", "1MBABYDOGE", "1000SATS", "1000CAT", "1000CHEEMS", "1000PEPPER",
    "1000WHY", "MEME", "TRUMP", "MELANIA", "YZY", "PNUT", "ACT", "FARTCOIN",
    "SPX", "BRETT", "POPCAT", "MOG", "MEW", "GOAT", "MOODENG", "PENGU",
    "CHILLGUY", "PEOPLE", "SUNDOG", "MUBARAK", "TST", "BROCCOLI714", "TUT",
    "SLERF", "MYRO", "COQ", "TOSHI", "BAN", "HIPPO", "ANIME", "PUMP", "USELESS",
    "GIGACHAD", "DEGEN", "PONKE", "BTTC", "XEC", "VINE", "AI16Z",
    # Collapsed / bankruptcy / delisting-prone / legacy low-conviction
    "LUNC", "USTC", "FTT", "VGX", "REEF", "WIN", "DENT", "MBL", "SLP", "LEVER",
    "TROY", "KEY", "EPX", "CREAM", "PROS", "ALPACA", "LINA", "BNX",
    "VIDT", "BURGER", "COMBO", "BETA", "HARD", "NULS", "FIRO", "KP3R", "OOKI",
    "GFT", "WRX", "AKRO", "UNFI", "BLZ", "UFT", "VOXEL", "BSW", "BAKE", "HIFI",
    # Fan tokens
    "ACM", "LAZIO", "SANTOS", "PORTO", "ALPINE", "BAR", "PSG", "CITY", "JUV",
    "ASR", "ATM", "OG", "INTER", "NAP", "ARG", "POR", "AFC", "TRA", "GAL",
})

# Owner 2026-12-26: "assessment" REMOVED -- the Ourbit assessment-zone
# plate/tag was silently choking the spot universe (most newly listed
# pure-crypto pairs carry it).  Assessment status never blocks spot.
_DISALLOWED_SPOT_TAGS = frozenset({
    "monitoring", "meme", "memes", "fan_token", "fan-token", "fantoken",
    "fan_tokens", "innovation_zone",
})


def _f(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _i(val: Any, default: int = 0) -> int:
    try:
        if val is None or val == "":
            return default
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _parse_ts_ms(val: Any) -> int:
    """Parse unix seconds/ms or ISO-8601 timestamps into UTC epoch milliseconds."""
    if val is None or val == "":
        return 0
    num = _i(val, 0)
    if num > 0:
        return num * 1000 if num < 10_000_000_000 else num
    text = str(val).strip()
    if not text:
        return 0
    try:
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int(dt.timestamp() * 1000))
    except (ValueError, TypeError, OverflowError):
        return 0


def _cache_get(key: str, ttl: float) -> tuple[bool, Any]:
    if ttl <= 0:
        return False, None
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is not None and (now - entry[0]) < ttl:
            return True, entry[1]
    return False, None


def _cache_set(key: str, value: Any) -> Any:
    with _CACHE_LOCK:
        if len(_CACHE) > 256:
            oldest = sorted(_CACHE.items(), key=lambda kv: kv[1][0])[:64]
            for k, _ in oldest:
                _CACHE.pop(k, None)
        _CACHE[key] = (time.monotonic(), value)
    return value


def clear_spot_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _throttle_ourbit() -> None:
    global _OURBIT_LAST_AT
    if _OURBIT_MIN_INTERVAL <= 0:
        return
    with _OURBIT_RATE_LOCK:
        wait = _OURBIT_MIN_INTERVAL - (time.monotonic() - _OURBIT_LAST_AT)
        if wait > 0:
            time.sleep(wait)
        _OURBIT_LAST_AT = time.monotonic()


def _http_get_json(url: str, *, params: Mapping[str, Any] | None = None,
                   ourbit: bool = False,
                   getter: Callable | None = None) -> Any:
    if ourbit:
        _throttle_ourbit()
    fn = getter or _SESSION.get
    resp = fn(url, params=params, timeout=_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def is_pure_crypto_spot_asset(
    base: str,
    *,
    full_name: str = "",
    concept_plate: Iterable[str] = (),
    etf: bool = False,
    buy_fee_rate: float = 0.0,
    exclude_megacaps: bool = False,
) -> bool:
    """Return True iff ``base`` is a genuine spot cryptocurrency (no RWA/stocks/stables)."""
    raw = str(base or "").strip()
    if not raw or raw.startswith("~~"):
        return False
    sym = raw.upper()
    if not re.fullmatch(r"[A-Z0-9]{1,16}", sym):
        return False
    if etf:
        return False
    if _f(buy_fee_rate) >= 0.005:
        # Ourbit flags prediction/special markets with >=0.5%-1% taker fees.
        return False
    # Bybit-style numeric multipliers ("1000NVDA") name the SAME non-crypto
    # underlying — strip every known prefix before the set checks.
    sym_variants = {sym}
    for _pfx in ("10000", "1000", "100", "1M", "10M"):
        if sym.startswith(_pfx) and len(sym) > len(_pfx):
            sym_variants.add(sym[len(_pfx):])
    if is_stable_base(sym) or any(
            v in _STABLECOINS or v in _NON_CRYPTO_TICKERS
            or v in _FAN_TOKENS for v in sym_variants):
        return False
    if sym in _FAN_TOKENS:
        return False
    if exclude_megacaps and sym in _MEGACAP_OR_WRAPPED:
        return False
    if len(sym) >= 4:
        if _LEVERAGED_SUFFIX_RE.search(sym):
            return False
        if sym.endswith("UP") and sym[:-2] in _LEVERAGED_UP_BASES:
            return False
    for plate in (concept_plate or ()):
        pl = str(plate or "").strip().lower()
        for tok in _NON_CRYPTO_PLATES:
            if tok in pl:
                # Ondo Finance's native governance token (ONDO) is crypto, not a tokenized stock.
                if sym == "ONDO" and tok == "rwa":
                    continue
                return False
    name = str(full_name or "").strip()
    if name:
        if _NON_CRYPTO_NAME_RE.search(name):
            return False
        if "(ondo)" in name.lower() or "(bstocks)" in name.lower() or "(xstocks)" in name.lower():
            return False
    return True


def is_credible_spot_asset(
    base: str,
    *,
    tags: Iterable[str] = (),
    concept_plate: Iterable[str] = (),
    st_label: bool = False,
    full_name: str = "",
    mcap_rank: int = 0,
    max_seed_rank: int = 200,
) -> bool:
    """Return True iff ``base`` is suitable for public Spot Hunter (no memes/ST/tap-to-earn)."""
    sym = str(base or "").strip().upper()
    if not sym or st_label:
        return False
    if sym in _LOW_CREDIBILITY_SPOT_BASES:
        return False
    if sym.startswith(("1000", "1M")) and sym not in {"1INCH"}:
        return False
    name_low = str(full_name or "").strip().lower()
    if "fan token" in name_low or "memecoin" in name_low or "meme coin" in name_low:
        return False
    for plate in (concept_plate or ()):
        pl = str(plate or "").strip().lower()
        # Owner 2026-12-26: "assess" plate token removed (spot choke).
        if any(tok in pl for tok in ("meme", "fan_token", "fan-token", "fantoken")):
            return False
    for tag in (tags or ()):
        tl = str(tag or "").strip().lower()
        if tl in _DISALLOWED_SPOT_TAGS:
            return False
        if tl == "seed" and (mcap_rank <= 0 or mcap_rank > max_seed_rank):
            return False
    return True


def normalize_ourbit_symbol_row(row: Mapping[str, Any]) -> dict[str, Any]:
    base = str(row.get("currency") or row.get("base") or "").strip().upper()
    market = str(row.get("market") or "USDT").strip().upper()
    symbol = str(row.get("symbol") or (f"{base}_{market}" if base else "")).strip().upper()
    plates_raw = row.get("conceptPlate") or row.get("conceptPlates") or ()
    plates = [str(p).strip().lower() for p in plates_raw if str(p).strip()] if isinstance(plates_raw, (list, tuple)) else []
    open_ms = _parse_ts_ms(row.get("openTime"))
    first_ms = _parse_ts_ms(row.get("firstOpenTime")) or open_ms
    # Ourbit returns ``percentChangeVolume24h`` as a decimal ratio (e.g. 0.0635 == +6.35%).
    vchg_raw = _f(row.get("percentChangeVolume24h"))
    return {
        "symbol": symbol,
        "base": base,
        "market": market,
        "full_name": str(row.get("fullName") or row.get("name") or "").strip(),
        "status": _i(row.get("status"), 1),
        "pair_type": str(row.get("type") or "").strip().upper(),
        "open_time_ms": open_ms,
        "first_open_time_ms": first_ms,
        "price": _f(row.get("c")),
        "open_24h": _f(row.get("o")),
        "high_24h": _f(row.get("h")),
        "low_24h": _f(row.get("l")),
        "volume_base": _f(row.get("q")),
        "volume_quote": _f(row.get("a")),
        "rate_24h": _f(row.get("rate")),
        "rate_12h": _f(row.get("rate12h")),
        "vol_change_24h_pct": vchg_raw * 100.0,
        "etf": bool(row.get("etf")),
        "concept_plate": plates,
        "countdown_mark": _i(row.get("countDownMark")),
        "buy_fee_rate": _f(row.get("buyFeeRate")),
        "sell_fee_rate": _f(row.get("sellFeeRate")),
        "st_label": bool(row.get("stLabelSwitch")),
        "assess_end_time_ms": _parse_ts_ms(row.get("assessEndTime")),
        "maintain_reason": str(row.get("maintainReason") or "").strip(),
        "market_order_enabled": bool(row.get("marketOrderEnabled", True)),
        "sort_rank": _i(row.get("sort"), 9999),
    }


def get_ourbit_spot_symbols(*, ttl_seconds: float = 1200.0,
                            getter: Callable | None = None) -> list[dict[str, Any]]:
    hit, val = _cache_get("ourbit_spot_symbols", ttl_seconds)
    if hit:
        return val
    payload = _http_get_json(
        f"{OURBIT_WEB_BASE}/api/platform/spot/market/symbols",
        ourbit=True, getter=getter,
    )
    data = payload.get("data") if isinstance(payload, Mapping) else {}
    raw_rows = data.get("USDT") if isinstance(data, Mapping) else []
    out = [
        normalize_ourbit_symbol_row(r)
        for r in (raw_rows or ())
        if isinstance(r, Mapping) and str(r.get("currency") or "").strip()
    ]
    return _cache_set("ourbit_spot_symbols", out)


def get_ourbit_spot_symbol(symbol: str, *, getter: Callable | None = None) -> dict[str, Any]:
    pair = _spot_pair(symbol)
    payload = _http_get_json(
        f"{OURBIT_WEB_BASE}/api/platform/spot/market/symbol",
        params={"symbol": pair}, ourbit=True, getter=getter,
    )
    data = payload.get("data") if isinstance(payload, Mapping) else {}
    return normalize_ourbit_symbol_row(data) if isinstance(data, Mapping) and data else {}


def _spot_pair(symbol: Any) -> str:
    """Canonical Ourbit spot pair ``BASE_USDT`` from any caller shape.

    Owner 2026-12-26 bug: ignite/runtime pass ``TRXUSDT``; the getters
    blindly appended ``_USDT`` → ``TRXUSDT_USDT`` (venue returns empty)
    → spot lane bars/deals/depth all empty → full VSMS card builder got
    no bars and the legacy compact fallback leaked onto the channel.
    Accept ``TRX``, ``TRXUSDT`` and ``TRX_USDT`` alike.
    """
    pair = str(symbol or "").strip().upper()
    if "_" not in pair:
        if pair.endswith("USDT") and len(pair) > 4:
            pair = f"{pair[:-4]}_USDT"
        elif pair:
            pair = f"{pair}_USDT"
    return pair


def get_ourbit_spot_klines(
    symbol: str,
    *,
    interval: str = "Min60",
    limit: int = 50,
    now_ms: int | None = None,
    getter: Callable | None = None,
) -> list[dict[str, float]]:
    """Fetch Ourbit spot klines (``start``/``end`` in ms; returned ``t`` in sec)."""
    pair = _spot_pair(symbol)
    step_sec = {
        "Min1": 60, "Min5": 300,
        "Min15": 900, "Min30": 1800, "Min60": 3600,
        "Hour4": 14400, "Day1": 86400, "Week1": 604800,
    }.get(interval, 3600)
    end_ms = int(now_ms or time.time() * 1000)
    start_ms = max(0, end_ms - int(max(2, limit) + 2) * step_sec * 1000)
    payload = _http_get_json(
        f"{OURBIT_WEB_BASE}/api/platform/spot/market/kline",
        params={"symbol": pair, "interval": interval, "start": start_ms, "end": end_ms},
        ourbit=True, getter=getter,
    )
    data = payload.get("data") if isinstance(payload, Mapping) else {}
    if not isinstance(data, Mapping):
        return []
    ts_list = data.get("t") or ()
    os_ = data.get("o") or ()
    hs_ = data.get("h") or ()
    ls_ = data.get("l") or ()
    cs_ = data.get("c") or ()
    qs_ = data.get("q") or ()
    vs_ = data.get("v") or ()
    n = min(len(ts_list), len(os_), len(hs_), len(ls_), len(cs_))
    bars: list[dict[str, float]] = []
    for i in range(n):
        t_raw = _i(ts_list[i])
        t_ms = t_raw * 1000 if 0 < t_raw < 10_000_000_000 else t_raw
        c_px = _f(cs_[i])
        q_vol = _f(qs_[i]) if i < len(qs_) else 0.0
        v_quote = _f(vs_[i]) if i < len(vs_) else (q_vol * c_px)
        # Owner 2026-12-25 audit: the q/v orientation of this feed cannot
        # be trusted blindly.  Decide by price arithmetic -- base x close
        # must reproduce the quote volume.  Swap labels ONLY when the
        # current reading is impossible and the swapped one is consistent.
        if c_px > 0 and q_vol > 0 and v_quote > 0:
            _cur = abs(q_vol * c_px - v_quote) <= 0.5 * max(q_vol * c_px, v_quote)
            _swp = abs(v_quote * c_px - q_vol) <= 0.5 * max(v_quote * c_px, q_vol)
            if not _cur and _swp:
                q_vol, v_quote = v_quote, q_vol
        bars.append({
            "open_time_ms": t_ms,
            "close_time_ms": t_ms + step_sec * 1000 - 1,
            "open": _f(os_[i]),
            "high": _f(hs_[i]),
            "low": _f(ls_[i]),
            "close": c_px,
            "volume_base": q_vol,
            "volume_quote": v_quote,
        })
    bars.sort(key=lambda b: b["open_time_ms"])
    return bars[-limit:]


def aggregate_bars_to_2h(hourly_bars: Iterable[Mapping[str, float]]) -> list[dict[str, float]]:
    """Bucket ``Min60`` bars into UTC-aligned 2-hour candles."""
    buckets: dict[int, dict[str, float]] = {}
    two_h = 7_200_000
    for bar in sorted(hourly_bars, key=lambda b: int(b.get("open_time_ms") or 0)):
        ts = int(bar.get("open_time_ms") or 0)
        if ts <= 0:
            continue
        key = (ts // two_h) * two_h
        cur = buckets.get(key)
        if cur is None:
            buckets[key] = {
                "open_time_ms": key,
                "close_time_ms": key + two_h - 1,
                "open": _f(bar.get("open")),
                "high": _f(bar.get("high")),
                "low": _f(bar.get("low")),
                "close": _f(bar.get("close")),
                "volume_base": _f(bar.get("volume_base")),
                "volume_quote": _f(bar.get("volume_quote")),
                "sub_count": 1,
            }
        else:
            cur["high"] = max(cur["high"], _f(bar.get("high")))
            cur["low"] = min(cur["low"], _f(bar.get("low")))
            cur["close"] = _f(bar.get("close"))
            cur["volume_base"] += _f(bar.get("volume_base"))
            cur["volume_quote"] += _f(bar.get("volume_quote"))
            cur["sub_count"] = int(cur["sub_count"]) + 1
    return [buckets[k] for k in sorted(buckets)]


def get_ourbit_spot_deals(symbol: str, *, getter: Callable | None = None) -> list[dict[str, Any]]:
    pair = _spot_pair(symbol)
    payload = _http_get_json(
        f"{OURBIT_WEB_BASE}/api/platform/spot/market/deals",
        params={"symbol": pair}, ourbit=True, getter=getter,
    )
    data = payload.get("data") if isinstance(payload, Mapping) else {}
    rows = data.get("data") if isinstance(data, Mapping) else (data if isinstance(data, list) else [])
    out: list[dict[str, Any]] = []
    for r in (rows or ()):
        if not isinstance(r, Mapping):
            continue
        px = _f(r.get("p"))
        qty = _f(r.get("q"))
        if px <= 0 or qty <= 0:
            continue
        out.append({
            "price": px,
            "qty": qty,
            "quote_usd": px * qty,
            "is_buy": _i(r.get("T"), 1) == 1,
            "time_ms": _i(r.get("t")),
        })
    return out


def get_ourbit_spot_depth(
    symbol: str, *, limit: int = 0, getter: Callable | None = None,
) -> dict[str, list[tuple[float, float]]]:
    pair = _spot_pair(symbol)
    payload = _http_get_json(
        f"{OURBIT_WEB_BASE}/api/platform/spot/market/depth",
        params={"symbol": pair}, ourbit=True, getter=getter,
    )
    outer = payload.get("data") if isinstance(payload, Mapping) else {}
    data = outer.get("data") if isinstance(outer, Mapping) and isinstance(outer.get("data"), Mapping) else outer
    if not isinstance(data, Mapping):
        return {"asks": [], "bids": []}
    def _side(items) -> list[tuple[float, float]]:
        res = []
        for it in (items or ()):
            if isinstance(it, Mapping):
                p, q = _f(it.get("p")), _f(it.get("q"))
            elif isinstance(it, (list, tuple)) and len(it) >= 2:
                p, q = _f(it[0]), _f(it[1])
            else:
                continue
            if p > 0 and q > 0:
                res.append((p, q))
        return res[:limit] if limit and limit > 0 else res
    return {"asks": _side(data.get("asks")), "bids": _side(data.get("bids"))}


def get_ourbit_notices(*, ttl_seconds: float = 240.0,
                       getter: Callable | None = None) -> list[dict[str, Any]]:
    hit, val = _cache_get("ourbit_notices", ttl_seconds)
    if hit:
        return val
    payload = _http_get_json(
        f"{OURBIT_WEB_BASE}/api/platform/site_info/notice",
        ourbit=True, getter=getter,
    )
    outer = payload.get("data") if isinstance(payload, Mapping) else {}
    rows = outer.get("data") if isinstance(outer, Mapping) else (outer if isinstance(outer, list) else [])
    out: list[dict[str, Any]] = []
    for r in (rows or ()):
        if not isinstance(r, Mapping):
            continue
        nid = str(r.get("id") or "").strip()
        title = str(r.get("title") or "").strip()
        url = str(r.get("htmlUrl") or "").strip()
        if not url and nid:
            url = f"{OURBIT_WEB_BASE}/en-US/support/articles/{nid}"
        elif url.startswith("/"):
            url = f"{OURBIT_WEB_BASE}{url}"
        out.append({
            "id": nid or url,
            "title": title,
            "url": url,
            "create_time_ms": _i(r.get("createTime")),
        })
    return _cache_set("ourbit_notices", out)


def get_ourbit_article_html(url: str, *, getter: Callable | None = None) -> str:
    target = str(url or "").strip()
    if not target:
        return ""
    if target.isdigit():
        target = f"{OURBIT_WEB_BASE}/en-US/support/articles/{target}"
    elif target.startswith("/"):
        target = f"{OURBIT_WEB_BASE}{target}"
    hit, val = _cache_get(f"ourbit_art:{target}", 3600.0)
    if hit:
        return val
    _throttle_ourbit()
    fn = getter or _SESSION.get
    resp = fn(target, timeout=_TIMEOUT, headers={"Accept": "text/html,application/xhtml+xml"})
    resp.raise_for_status()
    return _cache_set(f"ourbit_art:{target}", str(resp.text or ""))


def get_mexc_spot_base_set(*, ttl_seconds: float = 900.0,
                           getter: Callable | None = None) -> set[str]:
    hit, val = _cache_get("mexc_spot_bases", ttl_seconds)
    if hit:
        return val
    rows = _http_get_json(f"{MEXC_API_BASE}/api/v3/ticker/price", getter=getter)
    bases = {
        str(r.get("symbol") or "").upper()[:-4]
        for r in (rows or ())
        if isinstance(r, Mapping) and str(r.get("symbol") or "").upper().endswith("USDT")
        and len(str(r.get("symbol") or "")) > 4
    }
    return _cache_set("mexc_spot_bases", bases)


def get_binance_spot_base_set(*, ttl_seconds: float = 900.0,
                              getter: Callable | None = None) -> set[str]:
    hit, val = _cache_get("binance_spot_bases", ttl_seconds)
    if hit:
        return val
    rows = _http_get_json(f"{BINANCE_DATA_BASE}/api/v3/ticker/price", getter=getter)
    bases = {
        str(r.get("symbol") or "").upper()[:-4]
        for r in (rows or ())
        if isinstance(r, Mapping) and str(r.get("symbol") or "").upper().endswith("USDT")
        and len(str(r.get("symbol") or "")) > 4
    }
    return _cache_set("binance_spot_bases", bases)


def get_ourbit_spot_credibility(
    *,
    max_rank: int = 1200,
    min_mcap_usd: float = 8_000_000.0,
    ttl_seconds: float = 21_600.0,
    getter: Callable | None = None,
) -> dict[str, dict[str, Any]]:
    """Ourbit-native credibility map (the Ourbit-only venue replacement).

    Returns the same ``{BASE: {rank, market_cap, volume_24h, name, tags,
    trading_status, source}}`` shape the Spot Hunter / VSM flow funnels expect
    — every value is derived from Ourbit Spot rows, nothing from other venues.
    Rank is intentionally 0 (Ourbit publishes no mcap rank): hard gates skip
    the rank check and only use the 24h USD-volume floor.
    """
    cache_key = "ourbit_spot_credibility"
    hit, val = _cache_get(cache_key, ttl_seconds)
    if hit:
        return val
    try:
        rows = get_ourbit_spot_symbols(ttl_seconds=ttl_seconds, getter=getter) or ()
    except Exception:
        rows = ()
    meta: dict[str, dict[str, Any]] = {}
    for row in rows:
        base = str(row.get("base") or "").strip().upper()
        if not base:
            continue
        if int(row.get("status") or 0) not in {1, 2}:
            continue
        if row.get("maintain_reason"):
            continue
        if row.get("market_order_enabled") is False:
            continue
        if not is_pure_crypto_spot_asset(
            base,
            full_name=str(row.get("full_name") or ""),
            concept_plate=row.get("concept_plate") or (),
            etf=bool(row.get("etf")),
            buy_fee_rate=float(row.get("buy_fee_rate") or 0.0),
            exclude_megacaps=True,
        ):
            continue
        vq = float(row.get("volume_quote") or 0.0)
        if vq <= 0:
            continue
        meta[base] = {
            "rank": 0,
            "market_cap": 0.0,
            "volume_24h": vq,
            "name": str(row.get("full_name") or base),
            "tags": list(row.get("concept_plate") or ()),
            "trading_status": "TRADING",
            "source": "ourbit",
        }
    return _cache_set(cache_key, meta)
