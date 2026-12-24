"""Dynamic Bybit watchlist based on tradability, turnover, spread and relative volume."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from config import get_settings
from data.fetcher import get_instruments, get_klines, get_tickers

SETTINGS = get_settings()

FALLBACK_SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT",
    "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT",
    "LTCUSDT", "BCHUSDT", "TRXUSDT", "TONUSDT", "SUIUSDT",
    "APTUSDT", "ARBUSDT", "OPUSDT", "INJUSDT", "NEARUSDT",
    "ATOMUSDT", "AAVEUSDT", "UNIUSDT", "RENDERUSDT", "FETUSDT",
]

FIAT_CODES = {
    "USD", "EUR", "JPY", "GBP", "AUD", "CAD", "CHF", "NZD",
    "SEK", "NOK", "SGD", "HKD", "MXN", "ZAR", "TRY", "CNH",
}
STABLECOINS = {"USDT", "USDC", "USDE", "DAI", "FDUSD", "TUSD", "USD1"}
METAL_CODES = {"XAU", "XAG", "GOLD", "SILVER", "PAXG", "XAUT", "AGX", "XAGU"}
COMMODITY_MARKERS = {"OIL", "WTI", "BRENT", "XBR", "XTI", "NATGAS", "COPPER"}
FOREX_PAIR_CODES = {
    "EURUSD", "GBPUSD", "USDJPY", "USDCAD", "AUDUSD", "NZDUSD",
    "USDCHF", "EURJPY", "EURGBP", "GBPJPY", "AUDJPY", "EURCHF",
}
MAJOR_EQUITY_CODES = {
    "AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "META", "GOOGL", "GOOG",
    "AMD", "NFLX", "COIN", "MSTR", "PLTR", "AVGO", "JPM", "V", "MA",
    "SPY", "QQQ", "DIA", "IWM",
}

# Tokenized stocks/ETFs and synthetic RWA contracts must never enter the
# crypto scanner even if a venue reports them with a USDT suffix.
TOKENIZED_NONCRYPTO_BASES = {
    "AAPL", "AMZN", "AMD", "AVGO", "BA", "COIN", "GOOG", "GOOGL", "HOOD", "INTC", "KORU", "META", "MSFT", "MSTR", "MU", "NFLX", "NVDA", "NVDAX", "PLTR", "QQQ", "SAMSUNG", "SKHYNIX", "SNDK", "SNXX", "SPCX", "SPY", "TSLA",
}

# The production scanner has a fixed 100-seat composition chosen by the owner:
# 97 native-crypto contracts in official Ourbit Hot/Trending order, plus these
# three exact macro contracts.  Gold aliases (XAUT/PAXG), alternate silver/oil
# wrappers, equities, ETFs and RWA contracts are not substitutes and may not
# create parallel positions for the same underlying market.
OURBIT_CRYPTO_SEATS = 97
OURBIT_MACRO_SEATS = {
    "GOLD": ("XAUUSDT",),
    "SILVER": ("SILVERUSDT",),
    "OIL": ("BRENTOILUSDT",),
}
# Aliases formerly accepted as fallback seats.  They remain valid venue
# contracts, but they are not distinct portfolio underlyings and therefore may
# not cross a READY/confirmation/publication boundary in this scanner.
OURBIT_EXCLUDED_MACRO_ALIASES = {
    "GOLDUSDT": "XAUUSDT", "PAXGUSDT": "XAUUSDT", "XAUTUSDT": "XAUUSDT",
    "XAGUSDT": "SILVERUSDT",
    "OILUSDT": "BRENTOILUSDT", "WTIUSDT": "BRENTOILUSDT",
    "XBRUSDT": "BRENTOILUSDT", "XTIUSDT": "BRENTOILUSDT",
}
OURBIT_MACRO_ROLE_BY_SYMBOL = {
    symbol: role
    for role, symbols in OURBIT_MACRO_SEATS.items()
    for symbol in symbols
}

# Venue suffixes are not taxonomy. Explicit catalogue plates always outrank a
# coincidentally crypto-looking base code and also outrank an independent
# symbol collision (for example a future crypto token named XAL).
_METAL_CONCEPT_MARKERS = ("TRADE_ZONE_METAL", "TRADE_ZONE_METALS")
_COMMODITY_CONCEPT_MARKERS = (
    "TRADE_ZONE_COMMODIT", "TRADE_ZONE_ENERGY",
)
_FOREX_CONCEPT_MARKERS = ("TRADE_ZONE_FOREX",)
_EQUITY_CONCEPT_MARKERS = (
    "TRADE_ZONE_STOCK", "TRADE_ZONE_HK_STOCK", "TRADE_ZONE_TW_STOCK",
    "TRADE_ZONE_INDIAN_STOCK", "TRADE_ZONE_SEMICONDUCTOR",
)
_TRADFI_CONCEPT_MARKERS = (
    "TRADE_ZONE_ETF", "TRADE_ZONE_PREIPO", "TRADE_ZONE_PRIVATE_TECHNOLOGY",
    "TRADE_ZONE_STOCK_INDICES",
)
# A direct crypto venue in Ourbit's index composition is independent evidence
# of the underlying, unlike a USDT suffix or Ourbit turnover rank. ``*CIP``
# synthetic/index labels are intentionally not in this exact-match set.
_DIRECT_CRYPTO_INDEX_ORIGINS = frozenset({
    "BINANCE", "BYBIT", "OKX", "GATEIO", "MEXC", "BITGET", "KUCOIN",
    "COINBASE", "KRAKEN", "HUOBI", "BINGX", "HYPERLIQUID", "WEEX",
    "LIGHTER",
})
CRYPTO_ELIGIBILITY_PROOFS = frozenset({
    "INDEPENDENT_CRYPTO_WHITELIST",
    "EXTERNAL_CRYPTO_EXCHANGE_INDEX",
    # A validated Trading instrument in Bybit's category=spot catalogue is
    # independent proof of an actual Spot market (after explicit stablecoin,
    # tokenized-equity, macro and leveraged-token exclusions below).
    "BYBIT_SPOT_MARKET",
})
UNIVERSE_ELIGIBILITY_SCHEMA = "OURBIT_NATIVE_ROLE_V1"
SPOT_UNIVERSE_SIZE = 100


def excluded_macro_alias(symbol: str) -> str:
    """Return the selected canonical contract for a forbidden macro alias."""
    normalized = str(symbol or "").replace("_", "").upper()
    return str(OURBIT_EXCLUDED_MACRO_ALIASES.get(normalized) or "")


def _asset_class(instrument: Dict) -> str:
    symbol = str(instrument.get("symbol", "")).upper().replace("+", "")
    base = str(instrument.get("baseCoin", "")).upper()
    quote = str(instrument.get("quoteCoin", "")).upper()
    descriptor = " ".join(
        (" ".join(str(x) for x in instrument.get(key, []))
         if isinstance(instrument.get(key), (list, tuple, set))
         else str(instrument.get(key, "")))
        for key in ("symbolType", "displayName", "displayNameEn",
                    "contractType", "conceptPlate")
    ).upper()
    if (
        (base in FIAT_CODES and quote in FIAT_CODES and base not in STABLECOINS)
        or any(symbol.startswith(pair) for pair in FOREX_PAIR_CODES)
        or any(marker in descriptor for marker in _FOREX_CONCEPT_MARKERS)
    ):
        return "FOREX"
    if (base in METAL_CODES or any(marker in symbol for marker in METAL_CODES)
            or any(marker in descriptor for marker in _METAL_CONCEPT_MARKERS)):
        return "METAL"
    if (any(marker in symbol or marker in descriptor for marker in COMMODITY_MARKERS)
            or any(marker in descriptor for marker in _COMMODITY_CONCEPT_MARKERS)):
        return "COMMODITY"
    if (
        "STOCK" in descriptor
        or "EQUITY" in descriptor
        or "XSTOCK" in descriptor
        or any(marker in descriptor for marker in _EQUITY_CONCEPT_MARKERS)
        or base in MAJOR_EQUITY_CODES
        or any(symbol.startswith(code + "USDT") for code in MAJOR_EQUITY_CODES)
    ):
        return "EQUITY"
    if ("TRADFI" in descriptor or "RWA" in descriptor
            or any(marker in descriptor for marker in _TRADFI_CONCEPT_MARKERS)
            or " ETF" in f" {descriptor}"):
        return "TRADFI"
    return "CRYPTO"


def _float(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalized_symbol(symbol: str) -> str:
    return str(symbol or "").replace("_", "").replace("-", "").upper()


def _base_for_symbol(symbol: str, market: Optional[Dict] = None) -> str:
    facts = market if isinstance(market, dict) else {}
    explicit = str(facts.get("baseCoin") or facts.get("base_coin") or "").upper()
    if explicit:
        return explicit
    normalized = _normalized_symbol(symbol)
    for quote in ("USDT", "USDC", "USD"):
        if normalized.endswith(quote):
            return normalized[:-len(quote)]
    return normalized


def _whitelist_identity(base: str, whitelist) -> str:
    """Map a venue multiplier contract (1000PEPE) to its native asset proof."""
    value = str(base or "").upper()
    allowed = {str(item or "").upper() for item in (whitelist or set()) if item}
    if value in allowed:
        return value
    for prefix in ("1000000", "100000", "10000", "1000"):
        if value.startswith(prefix) and value[len(prefix):] in allowed:
            return value[len(prefix):]
    return ""


def _native_crypto_contract_proof(symbol: str, detail: Optional[Dict],
                                  whitelist=None) -> Tuple[str, str]:
    """Return ``(native_base, proof_method)`` for a catalogue contract.

    CoinGecko market-cap membership remains one proof, but it is no longer a
    completeness gate: newly listed native coins can prove themselves through
    a direct external crypto exchange in Ourbit's index composition. Explicit
    metal/commodity/equity/ETF/forex taxonomy is evaluated first and always
    wins, so XAL cannot pass even if a colliding crypto symbol exists elsewhere.
    """
    if not isinstance(detail, dict) or not detail:
        return "", ""
    base = _base_for_symbol(symbol, detail)
    if (not base or base in STABLECOINS or base in TOKENIZED_NONCRYPTO_BASES
            or _asset_class(detail) != "CRYPTO"):
        return "", ""
    identity = _whitelist_identity(base, whitelist)
    if identity:
        return identity, "INDEPENDENT_CRYPTO_WHITELIST"
    origins = {
        str(origin or "").strip().upper()
        for origin in (detail.get("indexOrigin") or [])
        if str(origin or "").strip()
    }
    if origins & _DIRECT_CRYPTO_INDEX_ORIGINS:
        return base, "EXTERNAL_CRYPTO_EXCHANGE_INDEX"
    return "", ""


# Symbols nominated by Radar from selected wallets' open positions (Hypermany).
# Only the Radar feed fills this set; it is already limited to Ourbit-listed
# crypto perps (stocks/ETFs/indices excluded by smart_money.symbols).
RADAR_NOMINATED_SYMBOLS: set = set()


def universe_market_eligibility(symbol: str, market: Optional[Dict] = None) \
        -> Tuple[bool, str]:
    """Pure final role/native-underlying gate for candidates and publication.

    New rows carry ``native_crypto=True`` from an independent market-cap or
    external-exchange proof and an exact ``universe_role``. Legacy rows may use
    the static independent fallback whitelist, but an explicit false/non-crypto
    fact always wins. The only non-crypto exceptions are the three canonical
    macro symbols.
    """
    normalized = _normalized_symbol(symbol)
    facts = market if isinstance(market, dict) else {}
    if not normalized:
        return False, "SYMBOL_MISSING"
    if normalized in RADAR_NOMINATED_SYMBOLS:
        return True, "RADAR_WALLET_POSITION"
    alias = excluded_macro_alias(normalized)
    if alias:
        return False, f"EXCLUDED_MACRO_ALIAS:{alias}"

    role = str(facts.get("universe_role") or "").upper()
    asset = str(facts.get("asset_class") or "").upper()
    expected_macro = OURBIT_MACRO_ROLE_BY_SYMBOL.get(normalized)
    if expected_macro:
        if role and role != expected_macro:
            return False, f"MACRO_ROLE_MISMATCH:{role}!={expected_macro}"
        expected_asset = "COMMODITY" if expected_macro == "OIL" else "METAL"
        if asset and asset != expected_asset:
            return False, f"MACRO_ASSET_MISMATCH:{asset}!={expected_asset}"
        return True, f"EXPLICIT_MACRO_SEAT:{expected_macro}"

    if role and role != "CRYPTO":
        return False, f"NONCRYPTO_ROLE:{role}"
    if asset and asset != "CRYPTO":
        return False, f"NONCRYPTO_ASSET_CLASS:{asset}"
    native_value = facts.get("native_crypto")
    native_false = (native_value is False or
                    str(native_value).strip().lower() in {"false", "0", "no"})
    native_true = (native_value is True or
                   str(native_value).strip().lower() in {"true", "1", "yes"})
    if native_false:
        return False, "NATIVE_CRYPTO_FALSE"
    if native_true:
        schema = str(facts.get("eligibility_schema") or "")
        proof = str(facts.get("eligibility_proof") or "")
        if (schema == UNIVERSE_ELIGIBILITY_SCHEMA
                and proof in CRYPTO_ELIGIBILITY_PROOFS):
            return True, "STAMPED_NATIVE_CRYPTO"

    # Persisted pre-schema rows can still prove an established crypto without a
    # network request. Unknown symbols fail closed; a USDT suffix or an
    # unowned ``native_crypto=true`` field is no proof.
    try:
        from data.marketcap import fallback_crypto_bases
        base = _base_for_symbol(normalized, facts)
        if _whitelist_identity(base, fallback_crypto_bases()):
            return True, "STATIC_NATIVE_CRYPTO_WHITELIST"
    except Exception:
        pass
    if native_true:
        return False, "NATIVE_CRYPTO_STAMP_UNVERIFIED"
    return False, "NATIVE_CRYPTO_PROOF_MISSING"


def eligible_crypto_symbols(symbols: List[str], metrics: Dict[str, Dict]) -> List[str]:
    """Return only strict crypto-role seats; used by both futures and Spot."""
    out: List[str] = []
    for raw in symbols or []:
        symbol = _normalized_symbol(raw)
        facts = dict((metrics or {}).get(symbol) or {})
        allowed, _reason = universe_market_eligibility(symbol, facts)
        if (allowed and str(facts.get("universe_role") or "").upper() == "CRYPTO"
                and str(facts.get("asset_class") or "").upper() == "CRYPTO"
                and facts.get("native_crypto") is True):
            out.append(symbol)
    return out


def compose_ourbit_priority(rows: List[Dict], contract_details: Dict[str, Dict],
                             max_symbols: int = 100,
                             hot_rows: Optional[List[Dict]] = None,
                             native_crypto_bases=None) -> List[Dict]:
    """Choose official Hot/Trending crypto first, then the three exact macros.

    ``rows`` is the complete venue-turnover order; ``hot_rows`` is the official
    ``hotContracts`` order.  Every eligible native-crypto Hot row keeps venue
    order.  Because Ourbit exposes at most 100 raw Hot rows and that feed also
    contains metals, energy, equities and ETFs, any shortfall below 97 is filled
    deterministically from the native-crypto turnover list.  Turnover is thus a
    continuity fallback, never a lane interleaved with the owner's chosen trend
    report.

    Taxonomy and independent native-crypto proof are applied *before* a row
    gets a seat. A tokenized stock, ETF, forex/RWA/commodity wrapper, unknown
    underlying, stablecoin or alternate macro alias can never consume a crypto
    seat or create a duplicate position on the same underlying market.
    """
    limit = max(0, int(max_symbols or 0))
    if not limit:
        return []
    details = {str(key).replace("_", "").upper(): dict(value or {})
               for key, value in (contract_details or {}).items()}
    normalized: List[Dict] = []
    by_symbol: Dict[str, Dict] = {}
    for turnover_rank, raw in enumerate(rows or [], start=1):
        if not isinstance(raw, dict):
            continue
        symbol = str(raw.get("symbol") or "").replace("_", "").upper()
        if not symbol or symbol in by_symbol:
            continue
        item = dict(raw)
        item["symbol"] = symbol
        item["turnover_rank"] = int(item.get("ourbit_rank") or turnover_rank)
        by_symbol[symbol] = item
        normalized.append(item)

    hot_normalized: List[Dict] = []
    hot_by_symbol: Dict[str, Dict] = {}
    for venue_rank, raw in enumerate(hot_rows or [], start=1):
        if not isinstance(raw, dict):
            continue
        symbol = str(raw.get("symbol") or "").replace("_", "").upper()
        if not symbol or symbol in hot_by_symbol:
            continue
        hot_rank = int(raw.get("trending_rank") or raw.get("hot_rank")
                       or venue_rank)
        # Ticker facts (turnover/spread/OI) remain authoritative; Hot contributes
        # rank/flags and can refresh price/movement only when the ticker is absent.
        item = dict(by_symbol.get(symbol) or {})
        for key, value in dict(raw).items():
            if key not in item or item.get(key) in (None, "", 0, 0.0):
                item[key] = value
        item.update({
            "symbol": symbol,
            "trending_rank": hot_rank,
            "hot_rank": hot_rank,
            "hot_is_new": bool(raw.get("is_new", raw.get("isNew", False))),
            "hot_is_featured": bool(raw.get("is_hot", raw.get("isHot", False))),
        })
        hot_by_symbol[symbol] = item
        hot_normalized.append(item)
        if symbol in by_symbol:
            by_symbol[symbol].update({
                "trending_rank": hot_rank,
                "hot_rank": hot_rank,
                "hot_is_new": item["hot_is_new"],
                "hot_is_featured": item["hot_is_featured"],
            })

    whitelist = {str(base or "").upper() for base in (native_crypto_bases or set())
                 if base}

    def _native_crypto(item: Dict) -> bool:
        symbol = str(item.get("symbol") or "").upper()
        identity, proof = _native_crypto_contract_proof(
            symbol, details.get(symbol), whitelist)
        return bool(identity and proof)

    turnover_crypto = [dict(item) for item in normalized if _native_crypto(item)]
    trending_crypto = [dict(item) for item in hot_normalized if _native_crypto(item)]

    # Owner-selected priority: consume every eligible official Hot/Trending row
    # first, in venue order.  Turnover only fills the unavoidable shortfall left
    # by non-crypto rows inside Ourbit's capped 100-row Hot response.
    crypto: List[Dict] = []
    chosen_crypto = set()
    for lane_name, lane in (("HOT", trending_crypto),
                            ("TURNOVER_FALLBACK", turnover_crypto)):
        for raw in lane:
            item = dict(raw)
            symbol = item["symbol"]
            if symbol in chosen_crypto:
                continue
            if lane_name == "HOT" and symbol in by_symbol:
                merged = dict(by_symbol[symbol])
                merged.update({key: value for key, value in item.items()
                               if key.startswith("hot_") or key == "trending_rank"})
                item = merged
            detail = details[symbol]
            identity, proof = _native_crypto_contract_proof(
                symbol, detail, whitelist)
            item["universe_role"] = "CRYPTO"
            item["asset_class"] = "CRYPTO"
            item["native_crypto"] = True
            item["native_crypto_base"] = identity
            item["eligibility_schema"] = UNIVERSE_ELIGIBILITY_SCHEMA
            item["eligibility_proof"] = proof
            item["selection_lane"] = lane_name
            item["selection_source"] = (
                "OURBIT_HOT_TRENDING" if lane_name == "HOT"
                else "OURBIT_TURNOVER_FALLBACK"
            )
            crypto.append(item)
            chosen_crypto.add(symbol)

    reserve_count = min(len(OURBIT_MACRO_SEATS), limit)
    crypto_goal = min(OURBIT_CRYPTO_SEATS, max(0, limit - reserve_count))
    macros: List[Dict] = []
    used = set()
    for role, preferred in OURBIT_MACRO_SEATS.items():
        for symbol in preferred:
            item = by_symbol.get(symbol) or hot_by_symbol.get(symbol)
            if item is None or symbol in used:
                continue
            detail = details.get(symbol)
            expected_asset = "COMMODITY" if role == "OIL" else "METAL"
            if not isinstance(detail, dict) or _asset_class(detail) != expected_asset:
                continue
            selected = dict(item)
            selected["universe_role"] = role
            selected["asset_class"] = expected_asset
            selected["native_crypto"] = False
            selected["eligibility_schema"] = UNIVERSE_ELIGIBILITY_SCHEMA
            selected["eligibility_proof"] = "EXPLICIT_MACRO_SEAT"
            selected["selection_source"] = "OURBIT_EXPLICIT_MACRO"
            macros.append(selected)
            used.add(symbol)
            break
        if len(macros) >= reserve_count:
            break

    # Never replace an unavailable requested macro with XAUT/PAXG/XAG/WTI or
    # an extra crypto seat.  A visibly short list is safer than silently
    # violating the exact market selection and duplicating an underlying.
    out = crypto[:crypto_goal] + macros
    for seat, item in enumerate(out, start=1):
        item["universe_seat"] = seat
    return out[:limit]


def _spot_priority_symbol(raw_symbol: str, listed: set) -> str:
    """Map one Ourbit Hot contract to its real Bybit Spot market, if any.

    Futures venues commonly prefix meme contracts (``1000PEPE``), while Spot
    lists the native coin (``PEPE``). Priority follows the underlying coin, but
    admission still requires the resulting exact symbol in the Spot catalogue.
    """
    symbol = _normalized_symbol(raw_symbol)
    if symbol in listed:
        return symbol
    base = _base_for_symbol(symbol)
    for prefix in ("1000000", "100000", "10000", "1000"):
        if base.startswith(prefix):
            candidate = base[len(prefix):] + "USDT"
            if candidate in listed:
                return candidate
    return ""


def _spot_base_allowed(base: str) -> bool:
    value = str(base or "").upper()
    if (not value or value in STABLECOINS or value in FIAT_CODES
            or value in TOKENIZED_NONCRYPTO_BASES or value in METAL_CODES
            or any(marker in value for marker in COMMODITY_MARKERS)):
        return False
    # Leveraged wrappers are products, not independent currencies.
    return not value.endswith(("3L", "3S", "5L", "5S", "BULL", "BEAR",
                               "UP", "DOWN"))


def compose_spot_priority(hot_rows: List[Dict], spot_instruments: List[Dict],
                          spot_tickers: List[Dict],
                          max_symbols: int = SPOT_UNIVERSE_SIZE) -> List[Dict]:
    """Build real Spot seats: Ourbit Hot/Trending first, Bybit Spot fills.

    Ourbit supplies ranking only. Every seat must independently exist as a
    live ``category=spot`` USDT instrument on Bybit; metrics and candle route
    are stamped accordingly. Macros, stablecoins, tokenized equities/RWA and
    leveraged wrappers never consume one of the currency seats.
    """
    limit = max(0, int(max_symbols or 0))
    if not limit:
        return []
    instruments: Dict[str, Dict] = {}
    for raw in spot_instruments or []:
        if not isinstance(raw, dict):
            continue
        symbol = _normalized_symbol(raw.get("symbol"))
        base = str(raw.get("baseCoin") or _base_for_symbol(symbol, raw)).upper()
        quote = str(raw.get("quoteCoin") or "").upper()
        if (not symbol or quote != "USDT"
                or str(raw.get("status") or "").upper() != "TRADING"
                or _asset_class(raw) != "CRYPTO"
                or not _spot_base_allowed(base)):
            continue
        instruments[symbol] = dict(raw)
    ticker_by_symbol: Dict[str, Dict] = {}
    for raw in spot_tickers or []:
        if not isinstance(raw, dict):
            continue
        symbol = _normalized_symbol(raw.get("symbol"))
        if symbol not in instruments:
            continue
        last = _float(raw.get("lastPrice") or raw.get("last_price"), 0.0)
        if last <= 0:
            continue
        ticker_by_symbol[symbol] = dict(raw)
    listed = set(ticker_by_symbol)

    hot_order: List[str] = []
    hot_facts: Dict[str, Dict] = {}
    for rank, raw in enumerate(hot_rows or [], start=1):
        if not isinstance(raw, dict):
            continue
        symbol = _spot_priority_symbol(raw.get("symbol"), listed)
        if not symbol or symbol in hot_facts:
            continue
        hot_order.append(symbol)
        facts = dict(raw)
        facts["ourbit_hot_rank"] = int(
            raw.get("trending_rank") or raw.get("hot_rank") or rank)
        hot_facts[symbol] = facts

    fill_order = sorted(
        listed,
        key=lambda symbol: (
            _float(ticker_by_symbol[symbol].get("turnover24h"), 0.0),
            _float(ticker_by_symbol[symbol].get("volume24h"), 0.0),
            symbol,
        ),
        reverse=True,
    )
    ordered = hot_order + [symbol for symbol in fill_order
                           if symbol not in hot_facts]
    selected: List[Dict] = []
    seen = set()
    for symbol in ordered:
        if symbol in seen:
            continue
        instrument = instruments[symbol]
        ticker = ticker_by_symbol[symbol]
        hot = hot_facts.get(symbol) or {}
        bid = _float(ticker.get("bid1Price"), 0.0)
        ask = _float(ticker.get("ask1Price"), 0.0)
        spread = (((ask - bid) / ((ask + bid) / 2.0)) * 100.0
                  if bid > 0 and ask > bid else 0.0)
        item = {
            "symbol": symbol,
            "venue": "BYBIT_SPOT",
            "market_category": "spot",
            "spot_candle_source": "BYBIT_SPOT",
            "priority_source": ("OURBIT_HOT_TRENDING"
                                if symbol in hot_facts
                                else "BYBIT_SPOT_TURNOVER_FILL"),
            "selection_source": ("OURBIT_HOT_TRENDING"
                                 if symbol in hot_facts
                                 else "BYBIT_SPOT_TURNOVER_FILL"),
            "selection_lane": "HOT" if symbol in hot_facts else "SPOT_FILL",
            "trending_rank": int(hot.get("ourbit_hot_rank") or 0),
            "hot_rank": int(hot.get("ourbit_hot_rank") or 0),
            "hot_is_new": bool(hot.get("is_new", hot.get("isNew", False))),
            "hot_is_featured": bool(hot.get("is_hot", hot.get("isHot", False))),
            "last_price": _float(ticker.get("lastPrice"), 0.0),
            "turnover24h": _float(ticker.get("turnover24h"), 0.0),
            "volume24h": _float(ticker.get("volume24h"), 0.0),
            "price_change_24h": _float(ticker.get("price24hPcnt"), 0.0) * 100.0,
            "spread_pct": spread,
            "baseCoin": str(instrument.get("baseCoin") or "").upper(),
            "quoteCoin": "USDT",
            "asset_class": "CRYPTO",
            "universe_role": "CRYPTO",
            "native_crypto": True,
            "native_crypto_base": str(instrument.get("baseCoin") or "").upper(),
            "eligibility_schema": UNIVERSE_ELIGIBILITY_SCHEMA,
            "eligibility_proof": "BYBIT_SPOT_MARKET",
        }
        selected.append(item)
        seen.add(symbol)
        if len(selected) >= limit:
            break
    for seat, item in enumerate(selected, start=1):
        item["universe_seat"] = seat
    return selected


def current_spot_composition(
        max_symbols: int = SPOT_UNIVERSE_SIZE) -> Tuple[List[str], Dict[str, Dict]]:
    """Return exactly ``max_symbols`` real Spot currencies, never futures.

    The function is deliberately independent of ``DynamicUniverse._lock`` and
    downloads no candles. A short catalogue is a hard, visible failure rather
    than silently filling seats with macros or linear contracts.
    """
    from data.ourbit import get_ourbit_hot_contracts

    try:
        hot_rows = list(get_ourbit_hot_contracts(100) or [])
    except Exception as exc:
        print(f"⚠️ Ourbit Hot/Trending priority unavailable: {exc}")
        hot_rows = []
    instruments = list(get_instruments(category="spot") or [])
    tickers = list(get_tickers(category="spot") or [])
    try:
        import os
        excluded = {item.strip().upper() for item in
                    str(os.getenv("SPOT_EXCLUDE", "") or "").split(",")
                    if item.strip()}
    except Exception:
        excluded = set()
    required = max(0, int(max_symbols or 0))
    selected = compose_spot_priority(
        hot_rows, instruments, tickers,
        max_symbols=required + len(excluded))
    selected = [item for item in selected
                if str(item.get("symbol") or "").upper() not in excluded][
                    :required]
    for seat, item in enumerate(selected, start=1):
        item["universe_seat"] = seat
    if len(selected) != required:
        raise RuntimeError(
            f"Spot universe contract requires exactly {required} currencies; "
            f"validated {len(selected)}")
    metrics = {str(item["symbol"]): dict(item) for item in selected}
    symbols = [str(item["symbol"]) for item in selected]
    return symbols, metrics


def current_ourbit_composition(max_symbols: int = 100) -> Tuple[List[str], Dict[str, Dict]]:
    """Lightweight production composition without the deep-universe lock.

    Spot starts two minutes after boot while discovery may spend many minutes on
    daily-volume enrichment under ``DynamicUniverse._lock``.  Reading the same
    two Ourbit catalogue endpoints directly keeps Spot independent and still
    enforces the exact taxonomy/seat contract.  This helper performs no candle
    downloads and normally returns from the shared venue caches.
    """
    from data.marketcap import top_crypto_bases
    from data.ourbit import (get_contract_details, get_ourbit_hot_contracts,
                            get_ourbit_tickers, rank_ourbit_futures)

    ticker_rows = list(get_ourbit_tickers() or [])
    details = dict(get_contract_details() or {})
    native_bases = top_crypto_bases(250)
    try:
        hot_rows = list(get_ourbit_hot_contracts(100) or [])
    except Exception as exc:
        print(f"⚠️ Ourbit Hot/Trending catalogue unavailable: {exc}")
        hot_rows = []
    if not ticker_rows:
        raise RuntimeError("Ourbit ticker catalogue is unavailable")
    ranked = rank_ourbit_futures(ticker_rows, limit=max(300, len(ticker_rows)))
    selected = compose_ourbit_priority(
        ranked, details, max_symbols=max_symbols, hot_rows=hot_rows,
        native_crypto_bases=native_bases)
    if not selected:
        raise RuntimeError("Ourbit production composition is empty")
    metrics: Dict[str, Dict] = {}
    symbols: List[str] = []
    for raw in selected:
        item = dict(raw)
        symbol = str(item.get("symbol") or "").upper()
        if not symbol:
            continue
        detail = details.get(symbol) or {
            "symbol": symbol, "baseCoin": symbol.removesuffix("USDT"),
            "quoteCoin": "USDT",
        }
        item["asset_class"] = _asset_class(detail)
        item["venue"] = "OURBIT"
        eligible, reason = universe_market_eligibility(symbol, item)
        if not eligible:
            print(f"UNIVERSE_FINAL_BLOCK | {symbol} | {reason}")
            continue
        metrics[symbol] = item
        symbols.append(symbol)
    return symbols, metrics


class DynamicUniverse:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._symbols: List[str] = []
        self._metrics: Dict[str, Dict] = {}
        self._updated_monotonic = 0.0

    def _is_fresh(self) -> bool:
        return bool(self._symbols) and (
            time.monotonic() - self._updated_monotonic
            < SETTINGS.watchlist_refresh_minutes * 60
        )

    def get(self, force: bool = False) -> Tuple[List[str], Dict[str, Dict]]:
        with self._lock:
            if not force and self._is_fresh():
                return list(self._symbols), {k: dict(v) for k, v in self._metrics.items()}
            symbols, metrics = self._build()
            self._symbols = symbols or list(FALLBACK_SYMBOLS)
            self._metrics = metrics
            self._updated_monotonic = time.monotonic()
            return list(self._symbols), {k: dict(v) for k, v in self._metrics.items()}

    def peek(self) -> Tuple[List[str], Dict[str, Dict]]:
        """Return the current cache immediately; never wait for a deep build."""
        acquired = self._lock.acquire(blocking=False)
        try:
            # List/dict reference assignment is atomic in CPython. Even when a
            # builder owns the lock, copying the last completed snapshot is
            # safer than blocking another scheduler lane for many minutes.
            symbols = list(self._symbols)
            metrics = {key: dict(value) for key, value in self._metrics.items()}
        finally:
            if acquired:
                self._lock.release()
        if not symbols:
            symbols = list(FALLBACK_SYMBOLS)
            metrics = {symbol: {"asset_class": "CRYPTO", "universe_role": "CRYPTO"}
                       for symbol in symbols}
        return symbols, metrics

    def _build(self) -> Tuple[List[str], Dict[str, Dict]]:
        """Multi-source universe:
        - global ranking from an INDEPENDENT venue (data.ranking, OKX first)
        - execution-venue metrics from Ourbit (preferred; Viva trades there)
          or Bybit for symbols Ourbit does not list
        - metals (PAXG/XAUT …) injected from Ourbit/Bybit even if missing
          from crypto-only rankings.
        """
        from data.ourbit import (get_contract_details, get_ourbit_hot_contracts,
                                get_ourbit_tickers, ourbit_listed,
                                rank_ourbit_futures)
        from data.ranking import get_global_ranking, get_ranked_symbols

        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        minimum_age_ms = SETTINGS.watchlist_min_listing_days * 86_400_000

        ranking = get_global_ranking()
        ranked = get_ranked_symbols()
        # Native-crypto whitelist is independent of execution venue volume.
        # It removes tokenized equities/RWA wrappers even when they look liquid.
        from data.marketcap import top_crypto_bases
        crypto_whitelist = top_crypto_bases(250)
        instruments = {str(i.get("symbol", "")).upper(): i for i in get_instruments() or [] if i.get("symbol")}
        bybit_tickers = {str(t.get("symbol", "")): t for t in (get_tickers(use_cache=False) or [])}
        ourbit_rows = {}
        ourbit_details: Dict[str, Dict] = {}
        ourbit_hot_rows: List[Dict] = []
        try:
            ourbit_rows = {row["symbol"]: row for row in (get_ourbit_tickers() or [])}
            ourbit_details = get_contract_details()
        except Exception as exc:
            print(f"⚠️ Ourbit market catalogue unavailable: {exc}")
        try:
            ourbit_hot_rows = list(get_ourbit_hot_contracts(100) or [])
        except Exception as exc:
            print(f"⚠️ Ourbit Hot/Trending catalogue unavailable: {exc}")

        def _bybit_row(symbol: str) -> Optional[Dict]:
            instrument = instruments.get(symbol)
            ticker = bybit_tickers.get(symbol)
            if not instrument or not ticker:
                return None
            launch_time = int(_float(instrument.get("launchTime"), 0))
            old_enough = not launch_time or now_ms - launch_time >= minimum_age_ms
            usdt_settled = (
                str(instrument.get("settleCoin", "")).upper() == "USDT"
                or str(instrument.get("quoteCoin", "")).upper() == "USDT"
            )
            if not (
                usdt_settled
                and instrument.get("status") == "Trading"
                and "Perpetual" in str(instrument.get("contractType", ""))
                and old_enough
            ):
                return None
            bid = _float(ticker.get("bid1Price"))
            ask = _float(ticker.get("ask1Price"))
            last = _float(ticker.get("lastPrice"))
            if last <= 0:
                return None
            spread_pct = ((ask - bid) / ((ask + bid) / 2) * 100) if bid > 0 and ask > bid else 999
            leverage_filter = instrument.get("leverageFilter") or {}
            asset = _asset_class(instrument)
            base = _base_for_symbol(symbol, instrument)
            identity = _whitelist_identity(base, crypto_whitelist)
            native = bool(asset == "CRYPTO" and identity)
            return {
                "venue": "BYBIT",
                "last_price": last,
                "spread_pct": spread_pct,
                "venue_turnover": _float(ticker.get("turnover24h")),
                "funding_rate": _float(ticker.get("fundingRate")),
                "open_interest": _float(ticker.get("openInterestValue")),
                "max_leverage": _float(leverage_filter.get("maxLeverage"), 20.0),
                "asset_class": asset,
                "universe_role": "CRYPTO" if native else "",
                "native_crypto": native,
                "native_crypto_base": identity,
                "eligibility_schema": UNIVERSE_ELIGIBILITY_SCHEMA,
                "eligibility_proof": ("INDEPENDENT_CRYPTO_WHITELIST"
                                      if native else ""),
            }

        rows: List[Dict] = []
        seen = set()

        def _append(symbol: str, global_turnover: float, venue_row: Dict,
                    rank_source: str, *, ourbit_rank: int = 0) -> None:
            if symbol in seen:
                return
            base = symbol.upper().removesuffix("USDT").removesuffix("USDC")
            # The venue top-100 lane is an explicit scanner requirement and is
            # therefore ranked before the legacy market-cap whitelist.  The
            # old exclusion remains intact for every fallback/global lane.
            if not ourbit_rank and base in TOKENIZED_NONCRYPTO_BASES:
                return
            spread = venue_row.get("spread_pct")
            last = float(venue_row.get("last_price") or 0)
            # Missing bid/ask must not silently remove a volume-ranked futures
            # contract from analysis.  It is retained with an unknown (0)
            # spread; execution guards still judge live tradability later.
            if last <= 0 or (not ourbit_rank and
                             (spread is None or spread > SETTINGS.watchlist_max_spread_percent)):
                return
            spread_value = float(spread or 0.0)
            movement = float(venue_row.get("price_change_24h") or 0.0)
            asset = str(venue_row.get("asset_class") or "").upper()
            identity = _whitelist_identity(base, crypto_whitelist)
            role = str(venue_row.get("universe_role") or
                       OURBIT_MACRO_ROLE_BY_SYMBOL.get(symbol) or
                       ("CRYPTO" if asset == "CRYPTO" and identity else "")).upper()
            native = (venue_row.get("native_crypto") is True
                      if "native_crypto" in venue_row
                      else bool(role == "CRYPTO" and asset == "CRYPTO" and identity))
            row = {
                "symbol": symbol,
                "venue": venue_row["venue"],
                "asset_class": asset,
                "display_name": symbol,
                "turnover24h": float(global_turnover),
                "trading_day_turnover": 0.0,
                "projected_day_turnover": 0.0,
                "volume24h": float(venue_row.get("volume24h") or 0.0),
                "spread_pct": spread_value,
                "last_price": last,
                "price_change_24h": movement,
                "market_movement": ("UP" if movement > 0 else
                                    "DOWN" if movement < 0 else "FLAT"),
                "funding_rate": float(venue_row.get("funding_rate") or 0),
                "open_interest": float(venue_row.get("open_interest") or 0),
                "max_leverage": float(venue_row.get("max_leverage", 20.0)),
                "relative_volume": 1.0,
                "rank_source": rank_source,
                "ourbit_rank": int(ourbit_rank or 0),
                "turnover_rank": int(venue_row.get("turnover_rank") or
                                     ourbit_rank or 0),
                "trending_rank": int(venue_row.get("trending_rank") or
                                     venue_row.get("hot_rank") or 0),
                "hot_rank": int(venue_row.get("hot_rank") or
                                venue_row.get("trending_rank") or 0),
                "hot_is_new": bool(venue_row.get("hot_is_new")),
                "hot_is_featured": bool(venue_row.get("hot_is_featured")),
                "selection_lane": str(venue_row.get("selection_lane") or ""),
                "selection_source": str(venue_row.get("selection_source") or ""),
                "universe_role": role,
                "universe_seat": int(venue_row.get("universe_seat") or 0),
                "eligibility_schema": str(venue_row.get("eligibility_schema")
                                          or UNIVERSE_ELIGIBILITY_SCHEMA),
                "eligibility_proof": str(venue_row.get("eligibility_proof") or
                                         ("INDEPENDENT_CRYPTO_WHITELIST"
                                          if native else "EXPLICIT_MACRO_SEAT"
                                          if role in {"GOLD", "SILVER", "OIL"}
                                          else "")),
                "eligibility_source": str(
                    venue_row.get("selection_source") or
                    ("NATIVE_MARKETCAP" if native else "EXPLICIT_MACRO")),
                "native_crypto": bool(native),
                "native_crypto_base": str(venue_row.get("native_crypto_base")
                                          or identity or ""),
            }
            eligible, reason = universe_market_eligibility(symbol, row)
            if not eligible:
                print(f"UNIVERSE_SEAT_BLOCK | {symbol} | {reason}")
                return
            rows.append(row)
            seen.add(symbol)

        # 1) Ourbit production composition: 97 native crypto seats selected by
        # venue liquidity plus exactly one gold, one silver and one oil seat.
        # Rank the full catalogue first; filtering a raw top-100 would let
        # tokenized NVDA/ETFs consume crypto seats before they were identified.
        _ranked_all = rank_ourbit_futures(
            list(ourbit_rows.values()), limit=max(300, len(ourbit_rows)))
        ourbit_priority = compose_ourbit_priority(
            _ranked_all, ourbit_details,
            max_symbols=int(SETTINGS.watchlist_max_symbols or 100),
            hot_rows=ourbit_hot_rows,
            native_crypto_bases=crypto_whitelist)
        for ob in ourbit_priority:
            symbol = str(ob.get("symbol") or "").upper()
            if not symbol:
                continue
            _detail = ourbit_details.get(symbol) or {
                "symbol": symbol, "baseCoin": symbol[:-4], "quoteCoin": "USDT"}
            asset = _asset_class(_detail)
            venue_row = {
                "venue": "OURBIT",
                "last_price": float(ob.get("last_price") or 0),
                "spread_pct": ob.get("spread_pct"),
                "venue_turnover": float(ob.get("turnover24h") or 0),
                "volume24h": float(ob.get("volume24h") or 0),
                "price_change_24h": float(ob.get("price_change_24h") or 0),
                "funding_rate": float(ob.get("funding_rate") or 0),
                "open_interest": float(ob.get("open_interest") or 0),
                "max_leverage": 20.0,
                "asset_class": asset,
                "turnover_rank": int(ob.get("turnover_rank") or
                                     ob.get("ourbit_rank") or 0),
                "trending_rank": int(ob.get("trending_rank") or
                                     ob.get("hot_rank") or 0),
                "hot_rank": int(ob.get("hot_rank") or
                                ob.get("trending_rank") or 0),
                "hot_is_new": bool(ob.get("hot_is_new")),
                "hot_is_featured": bool(ob.get("hot_is_featured")),
                "selection_lane": str(ob.get("selection_lane") or ""),
                "selection_source": str(ob.get("selection_source") or
                                        "OURBIT_TURNOVER"),
                "universe_role": str(ob.get("universe_role") or ""),
                "universe_seat": int(ob.get("universe_seat") or 0),
                "native_crypto": ob.get("native_crypto") is True,
                "native_crypto_base": str(ob.get("native_crypto_base") or ""),
                "eligibility_schema": str(ob.get("eligibility_schema") or ""),
                "eligibility_proof": str(ob.get("eligibility_proof") or ""),
            }
            _append(
                symbol, float(ob.get("turnover24h") or 0), venue_row,
                str(ob.get("selection_source") or "OURBIT_FUTURES_24H"),
                ourbit_rank=int(ob.get("ourbit_rank") or 0),
            )

        # 2) Global ranking order (independent venue): fallback candidates only.
        for index, symbol in enumerate(ranked):
            if len(rows) >= SETTINGS.watchlist_prefilter_symbols:
                break
            if index >= SETTINGS.watchlist_prefilter_symbols * 2:
                break
            base = symbol.upper().removesuffix("USDT").removesuffix("USDC")
            if base not in crypto_whitelist:
                continue
            rank_row = ranking.get(symbol) or {}
            global_turnover = float(rank_row.get("global_turnover24h", 0))
            if global_turnover < SETTINGS.watchlist_min_turnover_usd * 0.5:
                continue
            venue_row = None
            ob = ourbit_rows.get(symbol)
            if ob and ob.get("last_price"):
                detail = ourbit_details.get(symbol) or {}
                asset = _asset_class(detail) if detail else "UNKNOWN"
                identity, proof = _native_crypto_contract_proof(
                    symbol, detail, crypto_whitelist)
                native = bool(identity and proof)
                venue_row = {
                    "venue": "OURBIT",
                    "last_price": float(ob["last_price"]),
                    "spread_pct": ob.get("spread_pct"),
                    "venue_turnover": float(ob.get("turnover24h") or 0),
                    "volume24h": float(ob.get("volume24h") or 0),
                    "price_change_24h": float(ob.get("price_change_24h") or 0),
                    "funding_rate": float(ob.get("funding_rate") or 0),
                    "open_interest": float(ob.get("open_interest") or 0),
                    "max_leverage": 20.0,
                    "asset_class": asset,
                    "universe_role": "CRYPTO" if native else "",
                    "native_crypto": native,
                    "native_crypto_base": identity,
                    "eligibility_schema": UNIVERSE_ELIGIBILITY_SCHEMA,
                    "eligibility_proof": proof if native else "",
                }
            if venue_row is None:
                venue_row = _bybit_row(symbol)
            if venue_row is None:
                continue
            _append(symbol, global_turnover, venue_row, str(rank_row.get("source", "")))

        # 2) Bybit-venue fallback pool: any tradable instrument the global
        # ranking did not cover (offline mode, FX pairs, or ranking outage)
        # still joins in venue-turnover order.
        bybit_sorted = sorted(
            bybit_tickers.items(),
            key=lambda kv: _float(kv[1].get("turnover24h")),
            reverse=True,
        )
        for symbol, ticker in bybit_sorted:
            if len(rows) >= SETTINGS.watchlist_prefilter_symbols:
                break
            if symbol in seen or not symbol.endswith("USDT") and not any(
                symbol.startswith(pair) for pair in FOREX_PAIR_CODES
            ):
                continue
            base = symbol.upper().removesuffix("USDT").removesuffix("USDC")
            if base not in crypto_whitelist:
                continue
            turnover = _float(ticker.get("turnover24h"))
            if turnover < SETTINGS.watchlist_min_turnover_usd * 0.5:
                continue
            venue_row = _bybit_row(symbol)
            if venue_row is None:
                continue
            _append(symbol, turnover, venue_row, "BYBIT")

        # 3) Metals injection — gold/silver tokens are not on crypto rankings.
        for symbol, ob in ourbit_rows.items():
            asset = _asset_class({"symbol": symbol, "baseCoin": symbol[:-4], "quoteCoin": "USDT"})
            if asset not in {"METAL", "COMMODITY"} or symbol in seen:
                continue
            if float(ob.get("turnover24h") or 0) < SETTINGS.watchlist_min_turnover_usd * 0.3:
                continue
            venue_row = {
                "venue": "OURBIT",
                "last_price": float(ob.get("last_price") or 0),
                "spread_pct": ob.get("spread_pct"),
                "venue_turnover": float(ob.get("turnover24h") or 0),
                "funding_rate": float(ob.get("funding_rate") or 0),
                "open_interest": float(ob.get("open_interest") or 0),
                "max_leverage": 20.0,
                "asset_class": asset,
            }
            _append(symbol, float(ob.get("turnover24h") or 0), venue_row, "OURBIT")
        # Same for Bybit-only metals (e.g. if Ourbit drops one).
        for symbol, _ticker in bybit_tickers.items():
            if not symbol.endswith("USDT") or symbol in seen:
                continue
            asset = _asset_class({"symbol": symbol, "baseCoin": symbol[:-4], "quoteCoin": "USDT"})
            if asset not in {"METAL", "COMMODITY"}:
                continue
            venue_row = _bybit_row(symbol)
            if venue_row and _float(_ticker.get("turnover24h")) >= SETTINGS.watchlist_min_turnover_usd * 0.3:
                _append(symbol, _float(_ticker.get("turnover24h")), venue_row, "BYBIT")

        # 4) Rank on the current UTC trading day's actual turnover. Projecting the
        # day's pace avoids excluding every market shortly after 00:00 UTC.
        now = datetime.now(timezone.utc)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        elapsed_fraction = max((now - day_start).total_seconds() / 86_400, 0.10)
        liquid_today: List[Dict] = []
        allowed_assets = {x.strip().upper() for x in str(SETTINGS.watchlist_allowed_asset_classes).split(",") if x.strip()}
        for row in rows:
            is_ourbit_top = int(row.get("ourbit_rank") or 0) > 0
            if (not is_ourbit_top and allowed_assets
                    and str(row.get("asset_class", "CRYPTO")).upper() not in allowed_assets):
                continue
            daily = get_klines(row["symbol"], "1d", 10, closed_only=False)
            if daily is None or len(daily) < 4 or "turnover" not in daily:
                if is_ourbit_top:
                    # Venue ticker turnover is already a complete 24-hour
                    # liquidity fact. A delayed/missing daily candle may not
                    # evict an exact leaderboard seat from the scan cycle.
                    row["trading_day_turnover"] = float(row.get("turnover24h") or 0.0)
                    row["projected_day_turnover"] = float(row.get("turnover24h") or 0.0)
                    liquid_today.append(row)
                continue
            timestamps = daily["timestamp"]
            current_mask = timestamps >= day_start.replace(tzinfo=None)
            if not bool(current_mask.any()):
                if is_ourbit_top:
                    row["trading_day_turnover"] = float(row.get("turnover24h") or 0.0)
                    row["projected_day_turnover"] = float(row.get("turnover24h") or 0.0)
                    liquid_today.append(row)
                continue
            current_turnover = float(daily.loc[current_mask, "turnover"].iloc[-1])
            projected = current_turnover / elapsed_fraction
            completed = daily.loc[~current_mask, "turnover"].tail(7)
            baseline = float(completed.median()) if not completed.empty else 0.0
            row["trading_day_turnover"] = current_turnover
            row["projected_day_turnover"] = projected
            row["relative_volume"] = projected / baseline if baseline > 0 else 1.0
            # Metals/commodities run structurally thinner books on crypto
            # venues; gold token spreads are tight, so a lower floor is fair.
            asset_class = row.get("asset_class", "CRYPTO")
            floor = (
                SETTINGS.watchlist_min_turnover_usd * 0.25
                if asset_class in {"METAL", "COMMODITY"}
                else SETTINGS.watchlist_min_turnover_usd
            )
            if is_ourbit_top or projected >= floor:
                liquid_today.append(row)

        # At UTC rollover, current-day candles/provider delay can temporarily
        # shrink the universe to a handful of symbols. Keep scanning eligible
        # global market-cap/ranking rows instead of going blind for hours.
        min_operational = min(40, SETTINGS.watchlist_max_symbols)
        if len(liquid_today) < min_operational:
            existing = {row["symbol"] for row in liquid_today}
            fallback_rows = sorted(rows, key=lambda row: float(row.get("turnover24h") or 0), reverse=True)
            for row in fallback_rows:
                if row["symbol"] in existing:
                    continue
                if allowed_assets and str(row.get("asset_class", "CRYPTO")).upper() not in allowed_assets:
                    continue
                liquid_today.append(row)
                existing.add(row["symbol"])
                if len(liquid_today) >= min_operational:
                    break
            if len(liquid_today) >= min_operational:
                print(f"📈 Universe rollover fallback filled to {len(liquid_today)} eligible global symbols")
        liquid_today.sort(key=lambda row: row["trading_day_turnover"], reverse=True)
        top_turnover = liquid_today[: SETTINGS.watchlist_top_turnover]
        top_relative = sorted(
            liquid_today,
            key=lambda row: (row["relative_volume"], row["trading_day_turnover"]),
            reverse=True,
        )[: SETTINGS.watchlist_top_relative_volume]
        top_forex = [row for row in liquid_today if row["asset_class"] == "FOREX"][
            : SETTINGS.watchlist_max_forex_symbols
        ]
        top_tradfi = [
            row for row in liquid_today
            if row["asset_class"] not in {"CRYPTO", "FOREX"}
        ][: SETTINGS.watchlist_max_tradfi_symbols]

        selected: List[Dict] = []
        chosen = set()
        forex_selected = 0
        # Exact Ourbit rank owns the first 100 scanner seats. Other venue and
        # asset-class lanes fill only when Ourbit returns fewer valid futures.
        top_ourbit = sorted(
            [row for row in liquid_today if int(row.get("ourbit_rank") or 0) > 0],
            key=lambda row: int(row.get("ourbit_rank") or 10**9),
        )
        for row in top_ourbit + top_forex + top_tradfi + top_turnover + top_relative:
            if row["symbol"] in chosen:
                continue
            if (
                row["asset_class"] == "FOREX"
                and forex_selected >= SETTINGS.watchlist_max_forex_symbols
            ):
                continue
            selected.append(row)
            chosen.add(row["symbol"])
            if row["asset_class"] == "FOREX":
                forex_selected += 1
            if len(selected) >= SETTINGS.watchlist_max_symbols:
                break

        metrics = {row["symbol"]: dict(row) for row in selected}
        symbols = [row["symbol"] for row in selected]
        if symbols:
            rv_count = sum(1 for row in selected if row["relative_volume"] >= 1.5)
            forex_count = sum(1 for row in selected if row["asset_class"] == "FOREX")
            tradfi_count = sum(1 for row in selected if row["asset_class"] != "CRYPTO")
            ourbit_count = sum(1 for row in selected if row["venue"] == "OURBIT")
            trending_count = sum(1 for row in selected
                                 if int(row.get("trending_rank") or 0) > 0)
            hot_lane_count = sum(1 for row in selected
                                 if row.get("selection_lane") == "HOT")
            role_counts = {role: sum(1 for row in selected
                                     if str(row.get("universe_role") or "") == role)
                           for role in ("CRYPTO", "GOLD", "SILVER", "OIL")}
            print(
                f"📈 Dynamic watchlist: {len(symbols)} symbols by current-day liquidity "
                f"({rv_count} relative-volume ≥ 1.5x • {forex_count} FX • {tradfi_count} TradFi • {ourbit_count} Ourbit • "
                f"hot-members={trending_count}/hot-lane={hot_lane_count} • "
                f"composition={role_counts['CRYPTO']}+{role_counts['GOLD']}+"
                f"{role_counts['SILVER']}+{role_counts['OIL']})"
            )
        return symbols, metrics


UNIVERSE = DynamicUniverse()
