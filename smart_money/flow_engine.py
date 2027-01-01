"""Futures order-flow engine (owner rule 2026-12-19, venue Ourbit-Only 2026-12-23).

Scans the top-1200 crypto universe (pure crypto only — no stable/fan/tokenized
coins, no BTC/ETH and no assets held by the tracked wallets) on Ourbit
futures, hunts REAL executed buy/sell flow plus the venue's spread, and hands
the candidate to the ALBROX tool family (zone / pattern / single trendline +
long-short tool with the current MM rules: entry, SL, TP1-3, trailing).
Signals go to the confirmed-setups channel (CHAT_ID_TF_1D).

Ourbit futures has no order-book or taker-buy endpoint, and the engine never
fabricates either — depth/notional gates skip honestly when the book is empty,
and volumes are honest close-to-open movement.
"""
from __future__ import annotations

import logging
import math
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence
from smart_money.card_text import bold_line_labels, duration_fa
from smart_money import position_money

logger = logging.getLogger(__name__)

TEHRAN = timezone(timedelta(hours=3, minutes=30))


# ─────────────────────────── config ───────────────────────────

@dataclass
class FlowEngineConfig:
    enabled: bool = True
    interval_seconds: int = 120
    initial_delay_seconds: int = 60
    min_score: int = 55
    # Universe (owner rule 2026-12-22): top-1200 rank, pure crypto, high
    # liquidity, and never BTC/ETH or the coins permanently held by the
    # wallet pipeline.
    max_rank: int = 10**9  # no rank cap — Ourbit trends only (owner 2026-12-24)
    max_price_usd: float = 5_000.0
    # Owner 2026-12-24: futures/VSM selection ≥$500k 24h volume, NO upper
    # cap.  Owner 2026-12-27 (quality round): floor raised to $750k — thin
    # books make the executed-split/CVD evidence structurally noisy.
    min_24h_quote_volume_usd: float = 750_000.0
    exclude_assets: tuple[str, ...] = ("BTC", "ETH")
    # Ourbit futures sections the engine subscribes to (owner 2026-12-24).
    # The venue exposes no explicit "section" field — sections are split by
    # the contract's conceptPlate tag: a MEME-tagged contract belongs to the
    # Meme section, everything else crypto to the USDT-M section.
    sections: tuple[str, ...] = ("USDT-M", "Meme")
    # Stage-2 deep-dive budget per cycle.
    deep_top_k: int = 8
    deep_symbol_cooldown_ms: int = 600_000
    # Publication gates.
    symbol_cooldown_ms: int = 21_600_000
    # Owner 2026-12-26: delivery cap raised 3 -> 5 cards/hour to observe.
    max_cards_per_hour: int = 5
    # Lane gates (balanced — see module docstring).
    accum_min_buy_share_15m: float = 0.56
    accum_min_depth_ratio: float = 1.05
    accum_max_rate_24h: float = 0.20
    breakout_min_buy_share: float = 0.62
    breakout_min_vol_ratio: float = 2.2
    breakout_min_depth_ratio: float = 1.20
    breakout_max_rate_24h: float = 0.35
    min_cvd_1h_usd: float = 25_000.0
    min_depth_notional_usd: float = 60_000.0
    # Volume ignition (owner rule 2026-12-19: fire as soon as volume
    # starts rising — spike OR two progressive rising bars).
    ignition_min_vol_ratio: float = 1.9
    ignition_progressive_vol_ratio: float = 1.25
    # CVD gate is liquidity-relative so thin venues are never asked
    # for Binance-sized dollars (absolute floor still applies).
    cvd_min_rel_to_volume: float = 0.06
    funding_bonus_max_rate_24h: float = 0.05
    # MM (current rules): fixed risk distance, R-multiple targets, trailing
    # stop activated after TP1.
    sl_buffer_pct: float = 0.004
    tp1_r: float = 1.5
    tp2_r: float = 2.5
    tp3_r: float = 4.0
    max_leverage: int = 10


# ─────────────────────────── data layer ───────────────────────────
# Owner rules 2026-12-22/23 (venue Ourbit-Only): VSM runs on Ourbit futures
# (https://futures.ourbit.com) — no Binance/Vision/Gate/Bitget/CoinGecko
# anywhere, not as a "fallback".  Ourbit futures exposes 24h tickers, klines,
# hot-contract rankings and the contract catalogue (taxonomy); it does NOT
# expose an order book, so an empty book here is HONEST, never fabricated —
# depth gates must skip when the book is empty.


def fetch_ourbit_futures_tickers() -> list[dict[str, Any]]:
    """Ourbit futures 24h tickers (contract API — always reachable).

    Adds the quality extras the mandate asks for: ``funding_rate`` and
    ``open_interest_usd``.  ``taker_buy_quote`` is unknown here (0.0) — the
    executed share comes from the per-candidate klines, and the venue has no
    taker-buy split.
    """
    from data.ourbit import get_ourbit_tickers
    out: list[dict[str, Any]] = []
    for row in get_ourbit_tickers(use_cache=True) or ():
        symbol = str(row.get("symbol") or "").upper()
        if not symbol.endswith("USDT"):
            continue
        base = symbol[:-4]
        price = float(row.get("last_price") or 0.0)
        if price <= 0:
            continue
        out.append({
            "symbol": symbol, "base": base, "price": price,
            "quote_volume": float(row.get("turnover24h") or 0.0),
            "taker_buy_quote": 0.0,
            "rate_24h": float(row.get("price_change_24h") or 0.0) / 100.0,
            "funding_rate": float(row.get("funding_rate") or 0.0),
            "open_interest_usd": float(row.get("open_interest") or 0.0),
            "spread_pct": float(row.get("spread_pct") or 0.0),
            "source": "ourbit",
        })
    return out


# ── section classification (owner 2026-12-24) ───────────────────────────
_MEME_PLATE_TOKENS = ("meme", "memes", "fan_token", "fan-token", "fantoken",
                      "fan_tokens", "innovation_zone", "assess")


def contract_section(tags: Any) -> str:
    """Map a contract's conceptPlate tags to the USDT-M or Meme section.

    The Ourbit futures section has no explicit "section" field — the section
    is inferred from the venue's conceptPlate tags (the same taxonomy the
    universe gate uses).  A contract carrying a MEME-style tag lands in the
    Meme section; everything else is a mainstream USDT-M perpetual.
    """
    plates = tags if isinstance(tags, (list, tuple)) else (tags,) if tags else ()
    for plate in plates:
        pl = str(plate or "").strip().lower()
        if any(tok in pl for tok in _MEME_PLATE_TOKENS):
            return "Meme"
    return "USDT-M"


def fetch_ourbit_futures_metadata() -> dict[str, dict[str, Any]]:
    """{BASE: {rank, name, tags, class}} from the Ourbit contract catalogue.

    The universe purity gate reads this.  Without it, tokenized stocks and
    other non-crypto contracts flow straight into the VSM funnel (the
    2026-12-23 outage: ~90% of symbols unvetted).  ``class`` uses the venue's
    own asset-class taxonomy (CRYPTO vs EQUITY/TRADFI/METAL/FOREX/COMMODITY).
    """
    from data.universe import _asset_class
    from data.ourbit import (get_contract_details, get_ourbit_tickers,
                             rank_ourbit_futures)
    details: dict[str, dict[str, Any]] = {}
    try:
        details = dict(get_contract_details() or {})
    except Exception:
        details = {}
    rank_by_base: dict[str, int] = {}
    try:
        for item in rank_ourbit_futures(
                get_ourbit_tickers(use_cache=True) or [], limit=1500) or ():
            raw = str(item.get("symbol") or "").upper()
            if not raw.endswith("USDT"):
                continue
            rank_by_base[raw[:-4]] = int(item.get("ourbit_rank") or 0)
    except Exception:
        rank_by_base = {}
    out: dict[str, dict[str, Any]] = {}
    for symbol, raw_detail in (details or {}).items():
        raw = str(symbol or "").upper()
        if not raw.endswith("USDT"):
            continue
        base = raw[:-4]
        detail = raw_detail if isinstance(raw_detail, Mapping) else {}
        plates = detail.get("conceptPlate") or detail.get("conceptPlates") or ()
        if isinstance(plates, (list, tuple)):
            plates = [str(p).strip().lower() for p in plates if str(p).strip()]
        elif plates:
            plates = [str(plates).strip().lower()]
        else:
            plates = []
        name = str(detail.get("displayName") or detail.get("displayNameEn")
                   or detail.get("name") or "").strip()
        try:
            asset_class = str(_asset_class(detail) or "CRYPTO").upper()
        except Exception:
            asset_class = "CRYPTO"
        out[base] = {
            "rank": int(rank_by_base.get(base) or 0),
            "name": name,
            "tags": plates,
            "class": asset_class,
            "section": contract_section(plates),
            "source": "ourbit",
        }
    return out


def fetch_universe_tickers(*, opener=None) -> list[dict[str, Any]]:
    """Universe: ALL Ourbit futures contracts, normalized (owner
    2026-12-25 silence audit).

    The old hot-100 cap starved the funnel twice over: the hot endpoint
    is a single point of failure (empty response -> empty universe ->
    zero signals), and 100 trending rows intersected with the >= $500k
    liquidity floor left a handful of candidates.  Selection law is
    applied in ``_eligible_universe`` (>= $500k 24h, no upper cap); the
    hot rank survives only as a priority hint.
    """
    from data.ourbit import get_ourbit_hot_contracts, get_ourbit_tickers
    try:
        meta = fetch_ourbit_futures_metadata() or {}
    except Exception:
        meta = {}
    hot_rank: dict[str, int] = {}
    try:
        for i, item in enumerate(get_ourbit_hot_contracts(limit=100) or ()):
            sym = str(item.get("symbol") or "").upper()
            if sym:
                hot_rank[sym] = i + 1
    except Exception:
        hot_rank = {}
    rows: list[dict[str, Any]] = []
    for item in get_ourbit_tickers(use_cache=True) or ():
        try:
            sym = str(item.get("symbol") or "").upper()
            if not sym.endswith("USDT"):
                continue
            base = sym[:-4]
            price = float(item.get("last_price") or 0.0)
            if price <= 0:
                continue
            m = meta.get(base) or {}
            rows.append({
                "symbol": sym,
                "base": base,
                "price": price,
                "quote_volume": float(item.get("turnover24h") or 0.0),
                "taker_buy_quote": 0.0,
                "rate_24h": float(item.get("price_change_24h") or 0.0) / 100.0,
                "funding_rate": float(item.get("funding_rate") or 0.0),
                "open_interest_usd": float(item.get("open_interest") or 0.0),
                "hot_rank": hot_rank.get(sym, 0),
                "section": str(m.get("section")
                               or contract_section(m.get("tags") or ())).upper(),
                "source": "ourbit_tickers_all",
            })
        except (TypeError, ValueError):
            continue
    return rows


def fetch_ourbit_hot_tickers(*, limit: int = 100,
                              sections: tuple[str, ...] | None = None
                              ) -> list[dict[str, Any]]:
    """VSM universe: Ourbit's OWN hot-contracts trending order (owner 2026-12-24:
    ۱۰۰ ترند اول USDT-M و Meme — no rank, no top-1200).

    The venue's official hot-contracts endpoint already returns the trending
    order; we filter it to the configured sections, drop anything not pure
    crypto, and enrich with the tickers for live price/volume/rate/funding.
    """
    from data.ourbit import get_ourbit_hot_contracts, get_ourbit_tickers
    try:
        hot = get_ourbit_hot_contracts(limit=100) or ()
    except Exception:
        hot = ()
    if not hot:
        return []
    cfg_sections = {str(s).upper() for s in (sections or ("USDT-M", "Meme"))}
    ticker_by_sym: dict[str, Mapping[str, Any]] = {}
    try:
        for row in get_ourbit_tickers(use_cache=True) or ():
            sym = str(row.get("symbol") or "").upper()
            if sym.endswith("USDT"):
                ticker_by_sym[sym] = row
    except Exception:
        pass
    try:
        meta = fetch_ourbit_futures_metadata() or {}
    except Exception:
        meta = {}
    rows: list[dict[str, Any]] = []
    for i, item in enumerate(hot):
        sym = str(item.get("symbol") or "").upper()
        if not sym.endswith("USDT"):
            continue
        base = sym[:-4]
        m = meta.get(base) or {}
        class_ = str(m.get("class") or "CRYPTO").upper()
        if class_ and class_ != "CRYPTO":
            continue
        section = str(m.get("section") or contract_section(m.get("tags") or ())).upper()
        if section not in cfg_sections:
            continue
        ticker = ticker_by_sym.get(sym) or {}
        price = float(item.get("last_price") or ticker.get("last_price") or 0.0)
        if price <= 0:
            continue
        rows.append({
            "symbol": sym,
            "base": base,
            "price": price,
            "quote_volume": float(ticker.get("turnover24h") or 0.0),
            "taker_buy_quote": 0.0,
            "rate_24h": float(item.get("price_change_24h") or 0.0) / 100.0,
            "funding_rate": float(ticker.get("funding_rate") or 0.0),
            "open_interest_usd": float(ticker.get("open_interest") or 0.0),
            "spread_pct": float(ticker.get("spread_pct") or 0.0),
            "hot_rank": i + 1,
            "section": section,
            "source": "ourbit_hot_contracts",
        })
        if len(rows) >= int(limit):
            break
    return rows


def fetch_flow_market(symbol: str, *, now_ms: int | None = None,
                      opener=None,
                      ) -> tuple[list[dict[str, float]],
                                 dict[str, list[tuple[float, float]]]] | None:
    """Candles from the Ourbit futures venue + real taker-buy purity from
    Binance/Bitget (fallback chain) — the venue has no depth/taker-buy split.

    Depth comes from the fallback chain (Binance futures → Bitget); when both
    fail the book stays honestly empty and ``score_flow_candidate`` skips the
    depth gates rather than fabricating levels.
    """
    bars = fetch_flow_klines(symbol, opener=opener)
    if not bars:
        return None
    _supplement_bars_with_purity(symbol, bars, opener=opener)
    depth = fetch_flow_depth(symbol, opener=opener)
    return bars, depth


def data_ourbit_klines(symbol, interval, limit, closed_only=False):
    """Indirection so tests can monkeypatch the venue loader.

    closed_only=False (owner 2026-12-25 chart-exactness law): the raw
    venue tape INCLUDING the forming bar.  The chart frame builder drops
    the forming row itself and the renderer draws the REAL forming
    candle -- a closed-only loader plus the builder's drop deleted one
    real closed candle from every VSM chart (adjacent-candle colour
    swaps vs the exchange).
    """
    from data.ourbit import get_ourbit_klines
    return get_ourbit_klines(symbol, interval, limit,
                             closed_only=closed_only)


def data_ourbit_tickers():
    from data.ourbit import get_ourbit_tickers
    return get_ourbit_tickers(use_cache=True)


def fetch_flow_klines(symbol: str, *, interval: str = "5m", limit: int = 120,
                      opener=None) -> list[dict[str, float]]:
    """Ourbit futures klines → engine dicts (open/high/low/close + volumes).

    The venue carries NO taker-buy split, so ``taker_buy_quote`` is honestly
    0.0 and the engine derives its executed-flow metrics from close-to-open
    volume movement only (same timing as the Binance path it replaces).
    """
    from data.ourbit import TF_SECONDS
    try:
        try:
            frame = data_ourbit_klines(str(symbol or "").upper(),
                                       str(interval or "5m"),
                                       int(limit or 120),
                                       closed_only=False)
        except TypeError:
            # Test doubles implement the legacy 3-arg loader.
            frame = data_ourbit_klines(str(symbol or "").upper(),
                                       str(interval or "5m"),
                                       int(limit or 120))
    except Exception:
        return []
    if frame is None or frame.empty:
        return []
    sec = int(TF_SECONDS.get(str(interval or "5m").lower(), 300) or 300)
    bars: list[dict[str, float]] = []
    try:
        import pandas as pd
        rows = frame.to_dict("records") if hasattr(frame, "to_dict") else ()
        for row in rows:
            try:
                ts = pd.Timestamp(row.get("timestamp"))
                if ts.tzinfo is None:
                    ts = ts.tz_localize("UTC")
                open_ms = int(ts.timestamp() * 1000)
                bars.append({
                    "open_time_ms": open_ms,
                    "close_time_ms": open_ms + sec * 1000 - 1,
                    "open": float(row.get("open") or 0.0),
                    "high": float(row.get("high") or 0.0),
                    "low": float(row.get("low") or 0.0),
                    "close": float(row.get("close") or 0.0),
                    "volume_base": float(row.get("volume") or 0.0),
                    "volume_quote": float(row.get("turnover") or 0.0),
                    "taker_buy_quote": 0.0,
                })
            except (TypeError, ValueError):
                continue
    except Exception:
        return []
    return bars


def fetch_flow_depth(symbol: str, *, limit: int = 1000,
                     opener=None) -> dict[str, list[tuple[float, float]]]:
    """Order book — Ourbit futures has NO depth endpoint, so depth comes
    from the fallback chain (Binance futures first, then Bitget).  When both
    fail the book stays honestly empty — the engine skips the depth gates
    rather than fabricating levels.
    """
    try:
        from data.venue_fallback import fetch_depth as _fb_depth
        book = _fb_depth(str(symbol or "").upper(), futures=True,
                         limit=min(int(limit or 100), 200), opener=opener)
        if book and (book.get("bids") or book.get("asks")):
            return {"bids": list(book.get("bids") or ()),
                    "asks": list(book.get("asks") or ())}
    except Exception:
        pass
    return {"bids": [], "asks": []}


def _supplement_bars_with_purity(symbol: str, bars: list[dict[str, float]],
                                 *, opener=None) -> None:
    """Attach per-bar taker_buy_quote from the fallback venue when available.

    Ourbit futures carries NO taker-buy split; the executed-flow metric and
    the CVD gate need a real buy/sell side, so the fallback chain supplies
    the Binance/Bitget 5m tape.  Bars keep honest 0.0 buy-volume if the
    fallback fails — the engine treats zeros as neutral, never as zero.
    """
    try:
        from data import venue_fallback as _vf
    except Exception:
        return
    try:
        # Owner 2026-12-25 (silence audit): the chain MUST actually fall
        # back -- Binance futures is geo-blocked from many datacenters
        # (HTTP 451), and a Binance-only supplement left the VSM lane
        # with zero pure bars forever (no signal can fire without purity).
        by_ts: dict[int, dict[str, float]] = {}
        raw = _vf._binance_futures_klines(symbol, "5m", 120, opener=opener)
        for row in raw or ():
            try:
                ts = int(float(row[0]))
                taker_buy_quote = float(row[10] if len(row) > 10 else 0.0) or 0.0
                px = float(row[4] if len(row) > 4 else 0.0)
                by_ts[ts] = {"taker_buy_quote": taker_buy_quote,
                             "volume_quote": float(row[7] if len(row) > 7 else 0.0),
                             "close": px}
            except (TypeError, ValueError, IndexError):
                continue
        if not any(float(v.get("taker_buy_quote") or 0.0) > 0
                   for v in by_ts.values()):
            # Middle fallback: Binance SPOT tape (same taker-split shape) --
            # many futures-only symbols trade spot there even when the
            # futures endpoint is geo-blocked.
            sraw = _vf._binance_spot_klines(symbol, "5m", 120, opener=opener)
            for row in sraw or ():
                try:
                    ts = int(float(row[0]))
                    taker_buy_quote = float(row[10] if len(row) > 10 else 0.0) or 0.0
                    px = float(row[4] if len(row) > 4 else 0.0)
                    by_ts[ts] = {"taker_buy_quote": taker_buy_quote,
                                 "volume_quote": float(row[7] if len(row) > 7 else 0.0),
                                 "close": px}
                except (TypeError, ValueError, IndexError):
                    continue
        if not any(float(v.get("taker_buy_quote") or 0.0) > 0
                   for v in by_ts.values()):
            # Geo-proof mirror rung (owner 2026-12-25): api.binance.com
            # 451s from many datacenters; data-api.binance.vision serves
            # the identical spot tape with its taker split.
            vraw = _vf._binance_spot_klines_vision(symbol, "5m", 120, opener=opener)
            for row in vraw or ():
                try:
                    ts = int(float(row[0]))
                    taker_buy_quote = float(row[10] if len(row) > 10 else 0.0) or 0.0
                    px = float(row[4] if len(row) > 4 else 0.0)
                    by_ts[ts] = {"taker_buy_quote": taker_buy_quote,
                                 "volume_quote": float(row[7] if len(row) > 7 else 0.0),
                                 "close": px}
                except (TypeError, ValueError, IndexError):
                    continue
        if not any(float(v.get("taker_buy_quote") or 0.0) > 0
                   for v in by_ts.values()):
            brows = _vf._bitget_spot_klines(symbol, "5m", 120, opener=opener) or []
            for row in brows:
                try:
                    if not isinstance(row, dict):
                        continue
                    ts = int(float(row.get("open_time_ms") or 0))
                    if ts <= 0:
                        continue
                    px = float(row.get("close") or 0.0)
                    by_ts[ts] = {
                        "taker_buy_quote": float(row.get("buy_vol_base") or 0.0) * px,
                        "volume_quote": float(row.get("volume_base") or 0.0) * px,
                        "close": px,
                    }
                except (TypeError, ValueError):
                    continue
        if not by_ts:
            return
        for bar in bars:
            try:
                ts = int(bar.get("open_time_ms") or 0)
                if ts <= 0:
                    continue
                fb = by_ts.get(ts)
                if fb is None:
                    continue
                if float(fb.get("taker_buy_quote") or 0.0) > 0:
                    bar["taker_buy_quote"] = float(fb["taker_buy_quote"])
                if float(fb.get("volume_quote") or 0.0) > 0:
                    bar["volume_quote"] = float(fb["volume_quote"])
            except (TypeError, ValueError):
                continue
    except Exception:
        return


# ─────────────────────────── metrics ───────────────────────────

def _executed_share(bars: Sequence[Mapping[str, float]], lookback: int) -> tuple[float, float, float]:
    """(buy_share, executed_buy_usd, executed_sell_usd) over the last N bars.

    Owner 2026-12-25 audit: the share is computed ONLY over bars that
    carry a real taker split (taker_buy_quote > 0).  Mixing impure
    (Ourbit-only) bars into the denominator read missing purity as
    100% sell -> the all-SHORT bias the owner reported.  Impure bars are
    EXCLUDED entirely; when NO bar in the window is pure the side is
    UNKNOWN -- the neutral 0.5 (never-signed) guard, never a sell read.
    """
    buy = 0.0
    total = 0.0
    for b in list(bars)[-lookback:]:
        vol = float(b.get("volume_quote") or 0.0)
        tb = float(b.get("taker_buy_quote") or 0.0)
        if tb <= 0.0 or vol <= 0.0:
            continue
        buy += tb
        total += vol
    if total <= 0:
        return 0.5, 0.0, 0.0
    return buy / total, buy, total - buy


def _cvd_usd(bars: Sequence[Mapping[str, float]], lookback: int) -> float:
    """Cumulative volume delta (executed buy - sell) over PURE bars only.

    Impure bars (no taker split) are skipped: counting them as pure
    sell fabricated a fake negative CVD (owner 2026-12-25 audit).
    """
    delta = 0.0
    for b in list(bars)[-lookback:]:
        vol = float(b.get("volume_quote") or 0.0)
        tb = float(b.get("taker_buy_quote") or 0.0)
        if tb <= 0.0 or vol <= 0.0:
            continue
        delta += (2.0 * tb) - vol
    return delta


def volume_confirmation_evidence(
        sig: Mapping[str, Any], *, direction: str,
) -> tuple[bool, str]:
    """Owner 2026-12-26 REAL volume-trading confirmation law (VSM lane),
    strengthened 2026-12-27 (owner quality round): the Albrox setup
    direction must be CONFIRMED by traded-volume evidence with real
    magnitude, not a bare majority / sign-only CVD:

    (a) 5m executed net split sides with the direction at >=55% AND the
        gross executed 5m volume is meaningful (``>= max($5k, 0.3% of the
        24h turnover)``) — thin bursts on illiquid names are noise;
    (b) the 15m executed split, when readable, also sides (>=52%) so a
        single burst candle against the hour's flow cannot confirm;
    (c) 1h CVD sides with MAGNITUDE ``|cvd| >= max($2k, 0.5% of 24h
        turnover)`` — a $1 sign-only CVD no longer passes;
    (d) the depth book carries >= $500 within ±5% on BOTH sides (same
        minimum as the strict emergency-exit law).

    Missing or weak evidence WITHHOLDS the confirmation (the symbol is
    re-armed next scan).  Pure helper — unit-testable.  Returns
    ``(ok, reason)``; ``reason`` names the missing/conflicting leg.
    """
    side = str(direction or "").upper()
    vol24 = float(sig.get("vol_24h_usd") or sig.get("vol24_usd") or 0.0)
    buy5 = float(sig.get("buy_usd_5m") or 0.0)
    sell5 = float(sig.get("sell_usd_5m") or 0.0)
    gross5 = buy5 + sell5
    if gross5 <= 0:
        return False, "no real net split (5m)"
    if side == "LONG" and buy5 < 0.55 * gross5:
        return False, "net split weak/opposes direction (5m)"
    if side == "SHORT" and sell5 < 0.55 * gross5:
        return False, "net split weak/opposes direction (5m)"
    if gross5 < max(5_000.0, 0.003 * vol24):
        return False, "executed 5m volume too thin"
    buy15 = float(sig.get("executed_buy_15m_usd")
                  or sig.get("buy_usd_15m") or 0.0)
    sell15 = float(sig.get("executed_sell_15m_usd")
                   or sig.get("sell_usd_15m") or 0.0)
    gross15 = buy15 + sell15
    if gross15 > 0:
        if side == "LONG" and buy15 < 0.52 * gross15:
            return False, "net split opposes direction (15m)"
        if side == "SHORT" and sell15 < 0.52 * gross15:
            return False, "net split opposes direction (15m)"
    cvd = float(sig.get("cvd_1h_usd") or 0.0)
    cvd_floor = max(2_000.0, 0.005 * vol24)
    if side == "LONG" and cvd < cvd_floor:
        return False, "1h CVD weak/opposes direction"
    if side == "SHORT" and cvd > -cvd_floor:
        return False, "1h CVD weak/opposes direction"
    if bool(sig.get("depth_unknown")):
        return False, "no readable depth book"
    if float(sig.get("bid_5pct_usd") or 0.0) < DEPTH_MIN_BID_USD \
            or float(sig.get("ask_5pct_usd") or 0.0) < DEPTH_MIN_ASK_USD:
        return False, "depth book too thin (both sides >= $500 within 5%)"
    return True, ""


DEPTH_MIN_BID_USD = 500.0
DEPTH_MIN_ASK_USD = 500.0


def _depth_bands(depth: Mapping[str, Sequence[tuple[float, float]]],
                 price: float) -> dict[str, float]:
    """Bid/ask notional within ±5/10/20% of mid and their ratios."""
    bids = list(depth.get("bids") or ())
    asks = list(depth.get("asks") or ())
    out: dict[str, float] = {}
    for label, band in (("5pct", 0.05), ("10pct", 0.10), ("20pct", 0.20)):
        lo = price * (1.0 - band)
        hi = price * (1.0 + band)
        bid_notional = sum(p * q for p, q in bids if lo <= p <= hi)
        ask_notional = sum(p * q for p, q in asks if lo <= p <= hi)
        out[f"bid_{label}"] = bid_notional
        out[f"ask_{label}"] = ask_notional
        out[f"ratio_{label}"] = (
            (bid_notional / ask_notional) if ask_notional > 0 else 0.0)
    return out


def _pivot_extremes(bars: Sequence[Mapping[str, float]]) -> tuple[float, float]:
    """(10h low, 10h high) from the 5m tape."""
    lows = [float(b.get("low") or 0.0) for b in bars if float(b.get("low") or 0.0) > 0]
    highs = [float(b.get("high") or 0.0) for b in bars if float(b.get("high") or 0.0) > 0]
    if not lows or not highs:
        return 0.0, 0.0
    return min(lows), max(highs)


def _swing_points(bars: Sequence[Mapping[str, float]], *, window: int = 4):
    """Simple swing highs/lows (local extrema) for zone/trendline geometry."""
    highs: list[tuple[int, float]] = []
    lows: list[tuple[int, float]] = []
    seq = list(bars)
    for i in range(window, len(seq) - window):
        h = float(seq[i].get("high") or 0.0)
        l = float(seq[i].get("low") or 0.0)
        if h <= 0 or l <= 0:
            continue
        neigh_h = [float(seq[j].get("high") or 0.0)
                   for j in range(i - window, i + window + 1)]
        neigh_l = [float(seq[j].get("low") or 0.0)
                   for j in range(i - window, i + window + 1)]
        if h >= max(neigh_h):
            highs.append((i, h))
        if l <= min(neigh_l):
            lows.append((i, l))
    return highs, lows


def compute_flow_mm(*, price: float, direction: str, low_10h: float,
                    high_10h: float, cfg: FlowEngineConfig,
                    vol24_usd: float = 0.0) -> dict[str, Any]:
    """Long/short tool per current MM rules: entry, SL, TP1-3, trailing.

    Owner rule 2026-12-22 («استاپها خیلی کوچک هستن گاهی اوقات»): the legacy
    fallback SL is STRUCTURAL — banded [2.5%, 5.0%] of entry behind the swing —
    never the old 0.4% buffer.  The structural ALBROX stop
    (``find_structural_stop``) remains the primary path; this fallback only
    fires when the ALBROX plan fails, and it must not publish a too-tight stop.
    """
    direction = str(direction or "LONG").upper()
    price = float(price)
    RISK_MIN_PCT = 0.025
    RISK_MAX_PCT = 0.050
    if direction == "LONG":
        swing = float(low_10h or 0.0)
        swing_pct = ((price - swing) / price) if (price > 0 and 0 < swing < price) else 0.0
        risk_pct = min(max(swing_pct, RISK_MIN_PCT), RISK_MAX_PCT)
        sl = price * (1.0 - risk_pct)
        if sl >= price:  # sanity: LONG stop strictly below entry
            sl = price * 0.97
        risk = price - sl
    else:
        swing = float(high_10h or 0.0)
        swing_pct = ((swing - price) / price) if (price > 0 and swing > price > 0) else 0.0
        risk_pct = min(max(swing_pct, RISK_MIN_PCT), RISK_MAX_PCT)
        sl = price * (1.0 + risk_pct)
        if sl <= price:  # sanity: SHORT stop strictly above entry
            sl = price * 1.03
        risk = sl - price
    if risk <= 0:
        risk = price * 0.03
    sign = 1.0 if direction == "LONG" else -1.0
    tp1 = price + sign * risk * float(cfg.tp1_r)
    tp2 = price + sign * risk * float(cfg.tp2_r)
    tp3 = price + sign * risk * float(cfg.tp3_r)
    rr = float(cfg.tp2_r)
    # Calibration 2026-12-27: risk-based margin/leverage (was flat $100/20x)
    try:
        from smart_money.position_money import margin_for_trade as _mft
        _sizing = _mft(float(vol24_usd or 0.0), float(price), float(sl), str(direction))
    except Exception:
        _sizing = {"margin_usd": 100.0, "leverage": 20, "tier_cap_usd": 100.0, "tier_label": "", "stop_frac": risk_pct, "risk_usd": 10.0}
    return {
        "entry": price, "sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "risk_abs": risk, "rr_tp2": rr,
        "trailing": "فعال پس از TP1 (حد ضرر روی ورود)",
        "leverage": int(_sizing.get("leverage") or 20),
        "margin_usd": float(_sizing.get("margin_usd") or 100.0),
        "tier_cap_usd": float(_sizing.get("tier_cap_usd") or 0.0),
        "tier_label": str(_sizing.get("tier_label") or ""),
        "vol24_usd": float(vol24_usd or 0.0),
        "risk_usd": float(_sizing.get("risk_usd") or 0.0),
        "stop_frac": float(_sizing.get("stop_frac") or risk_pct),
    }


def score_flow_candidate(
    base: str,
    bars: Sequence[Mapping[str, float]],
    depth: Mapping[str, Sequence[tuple[float, float]]],
    *, cfg: FlowEngineConfig, now_ms: int,
    ticker_row: Mapping[str, Any] | None = None,
    rank: int = 0,
    rejects: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    """Score one deep-dived symbol and return a flow signal dict or None.

    Two-sided VSM design (owner gate review, 2026-12-19):
    - DIRECTION is symmetric: the heavier executed side over the true 15m
      window (3×5m bars) decides LONG or SHORT — «سهم خرید ۵۶٪» means the
      buy side carries 56% of executed base volume; the sell mirror is the
      same gate with the sides swapped.
    - TRIGGER (owner 2026-12-20: fire while flow is underway): volume
      ignition (spike ≥1.9× median OR two rising bars ≥1.25×) OR heavy real
      flow (|CVD 1h| ≥ 2× the liquidity floor).
    - CVD gate is liquidity-relative: max($45K, 6% of 1h executed volume).
    - Depth: when the venue exposes an order book, the strong side of the 5%
      band must carry ≥1.05× the weak side and BOTH sides clear a $60K
      notional floor — real backing, no spoofs.  Ourbit futures exposes no
      order book, so the depth conditions are skipped honestly (the signal
      card announces that depth is unavailable) and depth contributes nothing
      to the score.
    - Every rejected candidate is attributed to one gate in ``rejects`` so
      /health shows exactly where the funnel leaks or clogs.
    """
    if rejects is None:
        rejects = {}

    def _deny(reason: str) -> None:
        rejects[reason] = rejects.get(reason, 0) + 1

    if len(bars) < 24:
        _deny("g_bars")
        return None
    row = ticker_row or {}
    price = float(row.get("price") or bars[-1].get("close") or 0.0)
    if price <= 0:
        _deny("g_bars")
        return None
    rate_24h = float(row.get("rate_24h") or 0.0)
    vol_24h = float(row.get("quote_volume") or 0.0)
    funding_rate = float(row.get("funding_rate")
                         or row.get("funding_rate_24h") or 0.0)
    oi_usd = float(row.get("open_interest_usd") or 0.0)

    # Aligned windows on 5m bars: 1 bar = 5m, 3 bars = 15m, 12 bars = 1h.
    buy_5m, buy_usd_5m, sell_usd_5m = _executed_share(bars, 1)
    buy_15m, buy_usd_15m, sell_usd_15m = _executed_share(bars, 3)
    buy_1h, buy_usd_1h, sell_usd_1h = _executed_share(bars, 12)
    cvd_1h = _cvd_usd(bars, 12)
    vol_1h = buy_usd_1h + sell_usd_1h
    bands = _depth_bands(depth, price)
    low_10h, high_10h = _pivot_extremes(bars[-120:])

    # Volume ignition: spike OR progressive ramp (owner: fire at ignition).
    prior_vols = [float(b.get("volume_quote") or 0.0)
                  for b in bars[:-1][-24:] if float(b.get("volume_quote") or 0.0) > 0]
    base_vol = max(1.0, statistics.median(prior_vols)) if prior_vols else 1.0
    last_vol = float(bars[-1].get("volume_quote") or 0.0)
    vol_ratio = last_vol / base_vol
    prev_vol_ratio = (float(bars[-2].get("volume_quote") or 0.0) / base_vol
                      if len(bars) >= 2 else 0.0)
    ignition = (
        vol_ratio >= float(cfg.ignition_min_vol_ratio)
        or (prev_vol_ratio >= float(cfg.ignition_progressive_vol_ratio)
            and vol_ratio >= float(cfg.ignition_progressive_vol_ratio)
            and vol_ratio > prev_vol_ratio))

    last_open = float(bars[-1].get("open") or 0.0)
    bar_ret_pct = ((price - last_open) / last_open * 100.0) if last_open > 0 else 0.0
    range_12_pct = 0.0
    recent = list(bars[-12:])
    if recent:
        hi12 = max(float(b.get("high") or 0.0) for b in recent)
        lo12 = min(float(b.get("low") or 0.0) for b in recent)
        if lo12 > 0:
            range_12_pct = (hi12 - lo12) / lo12 * 100.0

    # Depth: the strong side of the 5% band must dominate and BOTH sides must
    # clear the notional floor (10% ratios stay as score context).
    # Ourbit futures exposes NO order book — an empty book must be treated as
    # "unknown", never as zero notional.  Depth gates skip honestly.
    _book_empty = not bool((depth or {}).get("bids") or (depth or {}).get("asks"))
    depth_unknown = bool(_book_empty)
    depth_ratio = float(bands.get("ratio_5pct") or 0.0)
    ratio_10pct = float(bands.get("ratio_10pct") or 0.0)
    strong_long = depth_ratio
    strong_short = 1.0 / max(depth_ratio, 1e-9)
    depth_ok_notional = (
        float(bands.get("bid_5pct") or 0.0) >= float(cfg.min_depth_notional_usd)
        and float(bands.get("ask_5pct") or 0.0) >= float(cfg.min_depth_notional_usd))
    if depth_unknown:
        depth_ok_long = True
        depth_ok_short = True
    else:
        depth_ok_long = (
            strong_long >= float(cfg.accum_min_depth_ratio)
            and depth_ok_notional)
        depth_ok_short = (
            strong_short >= float(cfg.accum_min_depth_ratio)
            and depth_ok_notional)

    # Liquidity-relative CVD floor (absolute floor still applies).
    cvd_floor = max(float(cfg.min_cvd_1h_usd),
                    float(cfg.cvd_min_rel_to_volume) * max(vol_1h, 0.0))
    cvd_ok_long = cvd_1h >= cvd_floor
    cvd_ok_short = (-cvd_1h) >= cvd_floor
    # Trigger: volume ignition OR heavy real flow (owner 2026-12-20: fire
    # while the flow is underway — not only on a fresh 5m spike): a ≥70/30
    # executed-side imbalance over 15m is itself flow-underway evidence.
    trigger = (ignition or abs(cvd_1h) >= 2.0 * cvd_floor
               or max(buy_15m, 1.0 - buy_15m) >= 0.70
               or (vol_ratio >= 1.3
                   and max(buy_15m, 1.0 - buy_15m) >= 0.56))

    # Breakout detection: price leaving the 40-bar range on real flow.
    win = list(bars[-41:-1])
    hi40 = max(float(b.get("high") or 0.0) for b in win) if win else 0.0
    lo40 = min(float(b.get("low") or 0.0) for b in win) if win else 0.0
    breakout_up = hi40 > 0 and price > hi40
    breakout_down = lo40 > 0 and price < lo40

    purity_available = any(
        float(b.get("taker_buy_quote") or 0.0) > 0.0
        for b in list(bars)[-12:])
    if purity_available:
        # S10 calibration (2026-12-24 law): the required buy share scales
        # with the executed 15m window -- thin/noisy windows must show a
        # stronger imbalance, deep windows may run closer to 50/50.
        from smart_money.vsm_calibration import side_threshold
        _side_thr = side_threshold(
            float(buy_usd_15m or 0.0) + float(sell_usd_15m or 0.0),
            float(cfg.accum_min_buy_share_15m))
        side_long = buy_15m >= _side_thr
        side_short = (1.0 - buy_15m) >= _side_thr
    else:
        # Binance/Bitget could not supply a buy/sell split: side is UNKNOWN —
        # the engine must NOT invent 100% sell and fire an automatic SHORT.
        side_long = False
        side_short = False

    lane = ""
    direction = ""
    accum_long = (
        not breakout_down and trigger and side_long
        and cvd_ok_long and depth_ok_long
        and rate_24h <= float(cfg.accum_max_rate_24h))
    accum_short = (
        not breakout_up and trigger and side_short
        and cvd_ok_short and depth_ok_short
        and rate_24h >= -float(cfg.accum_max_rate_24h))
    breakout_long = (
        breakout_up and side_long
        and vol_ratio >= float(cfg.breakout_min_vol_ratio)
        and (depth_unknown or (
            strong_long >= float(cfg.breakout_min_depth_ratio)
            and depth_ok_notional))
        and rate_24h <= float(cfg.breakout_max_rate_24h))
    breakout_short = (
        breakout_down and side_short
        and vol_ratio >= float(cfg.breakout_min_vol_ratio)
        and (depth_unknown or (
            strong_short >= float(cfg.breakout_min_depth_ratio)
            and depth_ok_notional))
        and rate_24h >= -float(cfg.breakout_max_rate_24h))

    if breakout_long or breakout_short:
        lane = "BREAKOUT_FLOW"
        direction = "LONG" if breakout_long else "SHORT"
    elif accum_long:
        lane = "ACCUM_FLOW"
        direction = "LONG"
    elif accum_short:
        lane = "DISTRIB_FLOW"
        direction = "SHORT"
    else:
        # Attribute the dominant side's first failing gate for /health.
        dom_long = buy_15m >= 0.5
        _deny(
            "g_trigger" if not trigger else
            "g_side" if not (side_long if dom_long else side_short) else
            "g_cvd" if not (cvd_ok_long if dom_long else cvd_ok_short) else
            "g_depth" if not (depth_ok_long if dom_long else depth_ok_short) else
            "g_rate" if not (
                rate_24h <= float(cfg.accum_max_rate_24h) if dom_long
                else rate_24h >= -float(cfg.accum_max_rate_24h)) else
            "g_other")
        return None

    # Symmetric score: side dominance, |CVD| vs floor, strong-side depth,
    # compression, funding neutrality, direct ignition weight, breakout +8.
    dom_share = max(buy_15m, 1.0 - buy_15m)
    side_cvd = cvd_1h if direction == "LONG" else -cvd_1h
    side_depth = strong_long if direction == "LONG" else strong_short
    side_score = min(25.0, dom_share * 25.0)
    cvd_score = min(25.0, (abs(side_cvd) / max(cvd_floor, 1.0)) * 20.0)
    depth_score = 0.0 if depth_unknown else min(18.0, (side_depth - 1.0) * 60.0)
    compression_score = (max(0.0, 15.0 - max(0.0, range_12_pct - 8.0) * 1.2)
                         if range_12_pct <= 12.0 else 0.0)
    funding_bonus = (8.0 * (1.0 - min(abs(rate_24h), 0.34) / 0.35)
                     if abs(rate_24h) <= float(cfg.funding_bonus_max_rate_24h)
                     else 0.0)
    ignition_bonus = min(8.0, max(0.0, vol_ratio - 1.0) * 4.0)
    breakout_bonus = 8.0 if lane == "BREAKOUT_FLOW" else 0.0
    score = (side_score + cvd_score + depth_score + compression_score
             + funding_bonus + ignition_bonus + breakout_bonus)
    if score < float(cfg.min_score):
        _deny("g_score")
        return None

    reasons: list[str] = []
    side_word = "خریدار" if direction == "LONG" else "فروشنده"
    reasons.append(
        f"فشار غالب {side_word} در ۱۵ دقیقه: سهم {max(buy_15m, 1.0 - buy_15m) * 100:.0f}٪ "
        f"(خرید ${buy_usd_15m:,.0f} / فروش ${sell_usd_15m:,.0f})")
    reasons.append(
        f"دلتای حجم اجرایی ۱ ساعته: ${side_cvd:,.0f} (کف نسبی ${cvd_floor:,.0f})")
    if depth_unknown:
        reasons.append("عمق دفتر سفارشات در اوربیت فیوچرز در دسترس نیست — بدون سویه‌ی عمق تأیید شد")
    else:
        reasons.append(
            f"عدالت دفتر سفارشات (۵٪): {side_depth:.2f} برابر")
    if ignition:
        reasons.append(f"حجم در حال شعله‌ور شدن: {vol_ratio:.1f}× میانه")
    if range_12_pct <= 12.0:
        reasons.append(f"فشردگی محدوده ۱۲ کندله ({range_12_pct:.1f}٪)")
    if breakout_bonus:
        reasons.append("خروج از محدوده ۴۰ کندله با حجم اجرایی")

    highs, lows = _swing_points(bars[-60:])
    zone_top = max((h for _, h in highs), default=high_10h)
    zone_bottom = min((l for _, l in lows), default=low_10h)
    if direction == "LONG":
        zone_top, zone_bottom = price * 1.01, min(zone_bottom, low_10h)
    else:
        zone_top, zone_bottom = max(zone_top, high_10h), price * 0.99

    # Accumulation/distribution zones (owner 2026-12-24) — pure geometry on the tape.
    try:
        from smart_money.zone_module import detect_zones as _detect_zones
        _zones = _detect_zones(bars, price=price, direction=direction)
    except Exception:
        _zones = {"kind": "NEUTRAL", "zone_top": 0.0, "zone_bottom": 0.0,
                  "confidence": 0.0, "support": 0.0, "resistance": 0.0,
                  "accumulation_zone": 0.0, "distribution_zone": 0.0,
                  "volume_share": 0.0}

    mm = compute_flow_mm(
        price=price, direction=direction,
        low_10h=low_10h, high_10h=high_10h, cfg=cfg,
        vol24_usd=float(vol_24h or 0.0))

    # Owner law (2026-12-24): a position is only CONFIRMED when its
    # 5-minute OR 1-minute completed volume is at least 1.5x the average of
    # that same timeframe (pump-proof trimmed baseline, Ourbit-only).
    # A missing real ratio means the position is NOT confirmed — never
    # invent one.
    try:
        from smart_money.completed_volume import completed_volume_ratios
        _ratios = completed_volume_ratios(f"{base.upper()}USDT", futures=True)
    except Exception:
        _ratios = None
    if not _ratios:
        return None
    if max(float(_ratios.get("ratio_5m") or 0.0),
           float(_ratios.get("ratio_1m") or 0.0)) < 1.5:
        return None

    return {
        "base": base.upper(),
        "symbol": f"{base.upper()}USDT",
        "direction": direction,
        "lane": lane,
        "price": price,
        "rate_24h": rate_24h,
        "funding_rate": funding_rate,
        "open_interest_usd": oi_usd,
        "vol_24h_usd": vol_24h,
        "buy_share_5m": buy_5m,
        "buy_share_15m": buy_15m,
        "buy_share_1h": buy_1h,
        "buy_usd_5m": buy_usd_5m,
        "sell_usd_5m": sell_usd_5m,
        "executed_buy_15m_usd": buy_usd_15m,
        "executed_sell_15m_usd": sell_usd_15m,
        "cvd_1h_usd": cvd_1h,
        "depth_ratio_5pct": depth_ratio,
        "depth_ratio_10pct": ratio_10pct,
        "depth_unknown": bool(depth_unknown),
        "depth_ratio_20pct": float(bands.get("ratio_20pct") or 0.0),
        "bid_5pct_usd": float(bands.get("bid_5pct") or 0.0),
        "ask_5pct_usd": float(bands.get("ask_5pct") or 0.0),
        "vol_ratio": vol_ratio,
        "bar_ret_pct": bar_ret_pct,
        "range_12_pct": range_12_pct,
        "low_10h": low_10h,
        "high_10h": high_10h,
        "zone_top": zone_top,
        "zone_bottom": zone_bottom,
        "zone_kind": str(_zones.get("kind") or "NEUTRAL"),
        "zone_confidence": float(_zones.get("confidence") or 0.0),
        "zone_support": float(_zones.get("support") or 0.0),
        "zone_resistance": float(_zones.get("resistance") or 0.0),
        "zone_volume_share": float(_zones.get("volume_share") or 0.0),
        "accumulation_zone": float(_zones.get("accumulation_zone") or 0.0),
        "distribution_zone": float(_zones.get("distribution_zone") or 0.0),
        "mm": mm,
        "score": score,
        "grade": "A+" if score >= 82 else ("A" if score >= 68 else "B"),
        "reasons": reasons,
        "mcap_rank": int(rank or 0),
        "detected_at_ms": int(now_ms),
    }


def build_ignite_flow_signal(
    base: str,
    bars: Sequence[Mapping[str, float]],
    *,
    direction: str | None = None,
    price: float = 0.0,
    now_ms: int = 0,
    ticker_row: Mapping[str, Any] | None = None,
    payload: Mapping[str, Any] | None = None,
    depth: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Signal dict for a VOLUME-IGNITE confirmation (owner 2026-12-25).

    The ignite lane confirms on completed-volume law alone (closed 5m
    >= 3x direct, or a 1m burst >= 1.5x the starter 5m candle) -- the
    flow scorer's gates (side threshold, CVD floor, min score) must NOT
    veto it, and the label/watch state is never published.  This builder
    computes the SAME metrics the scorer puts on the card (executed 15m
    split + 1h CVD over the pure subset, swing zones, zone-module
    structure, 12-bar range, 10h pivots, MM fallback) with NO gate, so
    the confirmation card is the owner's full VSM card carrying real
    numbers -- honest dashes where a venue has no split, never a
    fabricated side.
    """
    payload = dict(payload or {})
    row = dict(ticker_row or {})
    seq = [dict(b) for b in (bars or ())]
    px = float(price or 0.0)
    if px <= 0 and seq:
        px = float(seq[-1].get("close") or 0.0)
    symbol = f"{str(base).upper()}USDT"
    if seq and not any(float(b.get("taker_buy_quote") or 0.0) > 0 for b in seq):
        try:
            _supplement_bars_with_purity(symbol, seq)  # type: ignore[arg-type]
        except Exception:
            pass
    buy_5m, buy_usd_5m, sell_usd_5m = _executed_share(seq, 1)
    buy_15m, buy_usd_15m, sell_usd_15m = _executed_share(seq, 3)
    buy_1h, buy_usd_1h, sell_usd_1h = _executed_share(seq, 12)
    cvd_1h = _cvd_usd(seq, 12)
    pure = (buy_usd_15m + sell_usd_15m) > 0
    dirn = str(direction or "").upper()
    if dirn not in {"LONG", "SHORT"}:
        if pure:
            dirn = "LONG" if buy_15m >= 0.5 else "SHORT"
        elif seq:
            dirn = ("LONG" if float(seq[-1].get("close") or 0.0)
                    >= float(seq[-1].get("open") or 0.0) else "SHORT")
        else:
            dirn = "LONG"
    # Owner 2026-12-26: real depth book from the credible-exchange
    # fallback (Binance futures -> Bitget) -- never an empty literal.
    bands = _depth_bands(depth or {}, px)
    low_10h, high_10h = _pivot_extremes(seq[-120:]) if seq else (0.0, 0.0)
    range_12_pct = 0.0
    recent = list(seq[-12:])
    if recent:
        hi12 = max(float(b.get("high") or 0.0) for b in recent)
        lo12 = min(float(b.get("low") or 0.0) for b in recent)
        if lo12 > 0:
            range_12_pct = (hi12 - lo12) / lo12 * 100.0
    # Volume ratio: the ignite payload (completed candle vs quiet
    # baseline) wins; fall back to the scorer's last-bar-vs-median.
    vol_ratio = float(payload.get("ratio_5m") or payload.get("ratio") or 0.0)
    if vol_ratio <= 0 and len(seq) >= 2:
        prior = [float(b.get("volume_quote") or 0.0) for b in seq[:-1][-24:]
                 if float(b.get("volume_quote") or 0.0) > 0]
        if prior:
            vol_ratio = (float(seq[-1].get("volume_quote") or 0.0)
                         / max(1.0, statistics.median(prior)))
    bar_ret_pct = 0.0
    if seq and px > 0:
        last_open = float(seq[-1].get("open") or 0.0)
        if last_open > 0:
            bar_ret_pct = (px - last_open) / last_open * 100.0
    highs, lows = _swing_points(seq[-60:])
    zone_top = max((h for _, h in highs), default=high_10h)
    zone_bottom = min((l for _, l in lows), default=low_10h)
    if px > 0:
        if dirn == "LONG":
            zone_top = px * 1.01
            if low_10h > 0:
                zone_bottom = min(zone_bottom, low_10h)
        else:
            if high_10h > 0:
                zone_top = max(zone_top, high_10h)
            zone_bottom = px * 0.99
    try:
        from smart_money.zone_module import detect_zones as _detect_zones
        zones = _detect_zones(seq, price=px, direction=dirn)
    except Exception:
        zones = {"kind": "NEUTRAL", "zone_top": 0.0, "zone_bottom": 0.0,
                 "confidence": 0.0, "support": 0.0, "resistance": 0.0,
                 "accumulation_zone": 0.0, "distribution_zone": 0.0,
                 "volume_share": 0.0}
    try:
        mm = compute_flow_mm(price=px, direction=dirn, low_10h=low_10h,
                             high_10h=high_10h, cfg=FlowEngineConfig())
    except Exception:
        mm = {}

    def _unit_tokens(tok: float, usd: float) -> float:
        if px > 0 and usd > 0:
            implied = usd / px
            if tok <= 0 or abs(tok - implied) > 0.5 * implied:
                return implied
        return tok

    reasons: list[str] = []
    r5 = float(payload.get("ratio_5m") or payload.get("ratio") or 0.0)
    vb = _unit_tokens(float(payload.get("vol_base") or 0.0),
                     float(payload.get("vol_usd") or 0.0))
    vu = float(payload.get("vol_usd") or 0.0)
    if r5 > 0:
        line = f"حجم تکمیل‌شده ۵ دقیقه: ×{r5:.1f} برابر میانهٔ آرام"
        if vb > 0 and vu > 0:
            line += f" — {vb:,.0f} توکن (${vu:,.0f})"
        reasons.append(line)
    r1 = float(payload.get("ratio_1m") or 0.0)
    if r1 > 0 and str(payload.get("kind") or "") == "1m":
        b1 = _unit_tokens(float(payload.get("base_1m") or 0.0),
                          float(payload.get("usd_1m") or 0.0))
        u1 = float(payload.get("usd_1m") or 0.0)
        line = f"حجم تکمیل‌شده ۱ دقیقه: ×{r1:.1f} برابر کندل استارتر ۵ دقیقه‌ای"
        if b1 > 0 and u1 > 0:
            line += f" — {b1:,.0f} توکن (${u1:,.0f})"
        reasons.append(line)
    if pure:
        side_word = "خریدار" if dirn == "LONG" else "فروشنده"
        dom = buy_15m if dirn == "LONG" else 1.0 - buy_15m
        reasons.append(
            f"فشار غالب {side_word} در ۱۵ دقیقه: سهم {dom * 100:.0f}٪ "
            f"(خرید ${buy_usd_15m:,.0f} / فروش ${sell_usd_15m:,.0f})")
        reasons.append(f"دلتای حجم اجرایی ۱ ساعته: ${cvd_1h:,.0f}")
    else:
        reasons.append(
            "تفکیک اجرایی خرید/فروش در venue در دسترس نیست — جهت روی "
            "حجم تکمیل‌شده و حرکت کندل تعیین شد")
    reasons.append(
        "عمق دفتر سفارشات در اوربیت فیوچرز در دسترس نیست — بدون سویه‌ی عمق تأیید شد")
    if max(r5, r1) >= 7.0:
        reasons.append(
            f"رشد انفجاری حجم تکمیل‌شده ×{max(r5, r1):.1f} — سطح GOLDEN")
    if 0 < range_12_pct <= 12.0:
        reasons.append(f"فشردگی محدوده ۱۲ کندله ({range_12_pct:.1f}٪)")
    _zsup = float(zones.get("support") or 0.0)
    _zres = float(zones.get("resistance") or 0.0)
    if px > 0 and dirn == "LONG" and _zsup > 0:
        _d_sup = (px - _zsup) / px * 100.0
        if _d_sup >= 0:
            reasons.append(
                f"فاصله از حمایت ناحیه: {_d_sup:.1f}٪"
                + (" — ورود روی لبه پایینی ناحیه" if _d_sup <= 2.0 else ""))
    if px > 0 and dirn == "SHORT" and _zres > 0:
        _d_res = (_zres - px) / px * 100.0
        if _d_res >= 0:
            reasons.append(
                f"فاصله تا مقاومت ناحیه: {_d_res:.1f}٪"
                + (" — ورود زیر سقف ناحیه" if _d_res <= 2.0 else ""))

    return {
        "base": str(base).upper(),
        "symbol": symbol,
        "direction": dirn,
        "lane": "ACCUM_FLOW" if dirn == "LONG" else "DISTRIB_FLOW",
        "price": px,
        "rate_24h": float(row.get("rate_24h") or 0.0),
        "funding_rate": float(row.get("funding_rate")
                              or row.get("funding_rate_24h") or 0.0),
        "open_interest_usd": float(row.get("open_interest_usd") or 0.0),
        "vol_24h_usd": float(row.get("quote_volume") or 0.0),
        "buy_share_5m": buy_5m,
        "buy_share_15m": buy_15m,
        "buy_share_1h": buy_1h,
        "buy_usd_5m": buy_usd_5m,
        "sell_usd_5m": sell_usd_5m,
        "executed_buy_15m_usd": buy_usd_15m,
        "executed_sell_15m_usd": sell_usd_15m,
        "cvd_1h_usd": cvd_1h,
        "depth_ratio_5pct": float(bands.get("ratio_5pct") or 0.0),
        "depth_ratio_10pct": float(bands.get("ratio_10pct") or 0.0),
        "depth_ratio_20pct": float(bands.get("ratio_20pct") or 0.0),
        # Real book state: unknown ONLY when the book came back empty.
        "depth_unknown": not bool(bands.get("bid_5pct")) and not bool(bands.get("ask_5pct")),
        "bid_5pct_usd": float(bands.get("bid_5pct") or 0.0),
        "ask_5pct_usd": float(bands.get("ask_5pct") or 0.0),
        "vol_ratio": vol_ratio,
        "bar_ret_pct": bar_ret_pct,
        "range_12_pct": range_12_pct,
        "low_10h": low_10h,
        "high_10h": high_10h,
        "zone_top": zone_top,
        "zone_bottom": zone_bottom,
        "zone_kind": str(zones.get("kind") or "NEUTRAL"),
        "zone_confidence": float(zones.get("confidence") or 0.0),
        "zone_support": float(zones.get("support") or 0.0),
        "zone_resistance": float(zones.get("resistance") or 0.0),
        "zone_volume_share": float(zones.get("volume_share") or 0.0),
        "accumulation_zone": float(zones.get("accumulation_zone") or 0.0),
        "distribution_zone": float(zones.get("distribution_zone") or 0.0),
        "mm": mm,
        "score": 0,
        "grade": "",
        "reasons": reasons,
        "detected_at_ms": int(now_ms or time.time() * 1000),
        "ignite": True,
    }


# ─────────────────────────── card ───────────────────────────

def _tehran(ms: int) -> str:
    dt = datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc)
    return dt.astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M")


def _usd(value: float) -> str:
    value = float(value or 0.0)
    if abs(value) >= 1_000_000.0:
        return f"${value / 1_000_000.0:.2f}M"
    if abs(value) >= 1_000.0:
        return f"${value / 1_000.0:.1f}K"
    return f"${value:.0f}"


def _fresh_price(symbol: str, fallback: float) -> float:
    """Real live price at SEND time (owner 2026-12-21)."""
    try:
        from smart_money.card_text import fetch_live_price
        return fetch_live_price(symbol, fallback=fallback)
    except Exception:
        return float(fallback or 0.0)


def _zone_kind_fa(kind: Any) -> str:
    """Persian label for the accumulation/distribution zone kind."""
    k = str(kind or "NEUTRAL").upper()
    return {"ACCUMULATION": "انباشت", "DISTRIBUTION": "توزیع",
            "NEUTRAL": "خنثی"}.get(k, k)


def _executed_lines(sig: Mapping[str, Any]) -> list[str]:
    """Executed-flow bullets -- real pure-subset numbers or honest dashes.

    Owner 2026-12-25: a missing taker split must never print as
    'buy $0' (the live bug that minted fake SHORTs).  When the scored
    bars carry no pure executed USD the line says so plainly.
    """
    buy15 = float(sig.get('executed_buy_15m_usd') or 0.0)
    sell15 = float(sig.get('executed_sell_15m_usd') or 0.0)
    cvd = float(sig.get('cvd_1h_usd') or 0.0)
    out: list[str] = []
    if buy15 + sell15 > 0:
        out.append(
            f"• <b>خرید/فروش ۱۵ دقیقه:</b> خرید <b>{_usd(buy15)}</b> / "
            f"فروش <b>{_usd(sell15)}</b> "
            f"(<b>{float(sig.get('buy_share_15m') or 0.5) * 100.0:.1f}٪ خریدار</b>)")
    else:
        out.append(f"• <b>خرید/فروش ۱۵ دقیقه:</b> — تفکیک اجرایی در دسترس نیست")
    if buy15 + sell15 > 0 or cvd != 0.0:
        out.append(f"• <b>دلتای حجم ۱ ساعته:</b> <b>{_usd(cvd)}</b>")
    else:
        out.append(f"• <b>دلتای حجم ۱ ساعته:</b> —")
    return out


def format_flow_signal_card_fa(sig: Mapping[str, Any], *, code: str) -> str:
    direction_fa = "لانگ" if str(sig.get("direction")) == "LONG" else "شورت"
    direction_en = str(sig.get("direction") or "LONG")
    lane = str(sig.get("lane") or "")
    lane_fa = {
        "ACCUM_FLOW": "انباشت جریان سفارشات",
        "DISTRIB_FLOW": "توزیع جریان سفارشات",
        "BREAKOUT_FLOW": "شکست با جریان سفارشات",
    }.get(lane, lane)
    depth_unknown = bool(sig.get("depth_unknown"))
    mm = dict(sig.get("mm") or {})
    side = "🟢" if direction_en == "LONG" else "🔴"
    # Owner 2026-12-21: after the direction show SCALP/SWING + the analysis
    # timeframe, both in English («بعد از دایرکشن … اسکلپ یا سوئینگ و تایم
    # فریم البته انگلیسی»).
    albrox_meta = sig.get("albrox") if isinstance(sig.get("albrox"), Mapping) else {}
    style_tf = ""
    if albrox_meta:
        style_en = str(albrox_meta.get("style") or "").upper()
        tf_en = str(albrox_meta.get("tf") or "")
        if style_en in {"SCALP", "SWING"} and tf_en:
            style_tf = f" · <b>{style_en} · {tf_en}</b>"
    golden_line = "🥇 <b>GOLDEN SIGNAL</b>" if sig.get("golden") else ""
    # Completed-volume section at the START of the card (owner 2026-12-24:
    # the 5m/1m completed-volume section sits at the top of every card).
    # Real data only: Ourbit carries symbols + completed base volume; the
    # USD split comes from the Binance futures → Bitget fallback.
    try:
        from smart_money.completed_volume import completed_volume_section
        _vi = completed_volume_section(str(sig.get("symbol") or ""), futures=True)
    except Exception:
        _vi = ""
    # Owner 2026-12-25 clarification: net buy/sell lines STAY -- with REAL
    # numbers only (Binance futures → Bitget purity via buy_sell_net;
    # honest dash when the venue has no real split, never fabricated).
    _net_lines: list[str] = []
    try:
        from smart_money.completed_volume import buy_sell_net
        for _iv in ("5m", "1m", "1h"):
            _n = buy_sell_net(str(sig.get("symbol") or ""), interval=_iv,
                              futures=True)
            if _n:
                _net_lines.append(
                    f"💰 <b>خالص خرید/فروش {_iv}:</b> "
                    f"خرید <b>{_usd(_n['buy_usd'])}</b> / فروش <b>{_usd(_n['sell_usd'])}</b> "
                    f"(خالص <b>{'+' if _n['net_usd'] >= 0 else ''}{_usd(_n['net_usd'])}</b> · "
                    f"{_n['buy_share'] * 100.0:.0f}٪ خریدار · {str(_n['source'] or '—')})")
            else:
                _net_lines.append(f"💰 <b>خالص خرید/فروش {_iv}:</b> —")
    except Exception:
        _net_lines = []
    # Owner VIP lane (2026-12-29): the header carries the confirming
    # label while VIP publishes in the normal channel (and stays even
    # in the dedicated VIP channel for instant recognition).
    _hdr_vip = " · <b>پوزیشن VIP VSM</b>" if sig.get("vip") else ""
    lines = [
        f"{side} <b>VSM · جریان سفارشات فیوچرز</b>{_hdr_vip}",
        f"🌍 <b>{sig.get('symbol')}</b> · <b>{direction_fa}</b>{style_tf} (<b>{lane_fa}</b>)",
    ]
    if _vi:
        lines.append(_vi)
    lines.extend(_net_lines)
    if golden_line:
        lines.append(golden_line)
    lines.append(
        f"⚡️ <b>قیمت لایو:</b> <b><code>{_fresh_price(str(sig.get('symbol') or ''), float(sig.get('price') or 0.0)):.6g}</code></b>")
    lines.extend([
        "━" * 20,
        "",
        "📊 <b>جریان اجرایی (انجام‌شده)</b>",
        *(_executed_lines(sig)),
        f"• <b>نسبت حجم آخرین کندل به میانه:</b> {float(sig.get('vol_ratio') or 0.0):.1f}×",
        "",
        "📖 <b>دفتر سفارشات</b>",
        ("• <b>عمق دفتر سفارشات:</b> در venue فیوچرز اوربیت در دسترس نیست — بدون "
         "سویه‌ی عمق منتشر شد" if depth_unknown else
         "• <b>عمق خرید/فروش ۵٪:</b> "
         f"{_usd(float(sig.get('bid_5pct_usd') or 0.0))} / "
         f"{_usd(float(sig.get('ask_5pct_usd') or 0.0))} "
         f"(نسبت {float(sig.get('depth_ratio_5pct') or 0.0):.2f})\n"
         f"• <b>نسبت ۱۰٪:</b> {float(sig.get('depth_ratio_10pct') or 0.0):.2f} · "
         f"<b>۲۰٪:</b> {float(sig.get('depth_ratio_20pct') or 0.0):.2f}"),
        "",
        "📈 <b>کیفیت بازار (فاندینگ و باز)</b>",
        f"• <b>نرخ فاندینگ:</b> {float(sig.get('funding_rate') or 0.0) * 100.0:.4f}٪"
        + (f" · <b>بهره باز:</b> {_usd(float(sig.get('open_interest_usd') or 0.0))}"
           if float(sig.get('open_interest_usd') or 0.0) > 0 else ""),
        "",
        "🧩 <b>ساختار البروکس</b>",
        f"• <b>ناحیه:</b> سقف <code>{float(sig.get('zone_top') or 0.0):.6g}</code> / "
        f"کف <code>{float(sig.get('zone_bottom') or 0.0):.6g}</code>",
        f"• <b>انباشت/توزیع:</b> <code>{_zone_kind_fa(sig.get('zone_kind'))}</code> · "
        f"اطمینان <code>{float(sig.get('zone_confidence') or 0.0) * 100.0:.0f}٪</code> · "
        f"سهم حجم کف <code>{float(sig.get('zone_volume_share') or 0.0) * 100.0:.0f}٪</code>",
        f"• <b>حمایت/مقاومت:</b> <code>{float(sig.get('zone_support') or 0.0):.6g}</code> / "
        f"<code>{float(sig.get('zone_resistance') or 0.0):.6g}</code>",
        f"• <b>محدوده ۱۲ کندله:</b> {float(sig.get('range_12_pct') or 0.0):.1f}٪ · "
        f"<b>فاصله از کف ۱۰ ساعته:</b> "
        f"{((float(sig.get('price') or 0.0) - float(sig.get('low_10h') or 1.0)) / max(float(sig.get('low_10h') or 1.0), 1e-9)) * 100.0:.1f}٪",
        "",
        "🎯 <b>ابزار ورود و خروج (قوانین فعلی مدیریت سرمایه)</b>",
        f"• <b>ورود:</b> <b><code>{float(mm.get('entry') or 0.0):.6g}</code></b>",
        f"• <b>حد ضرر:</b> <b><code>{float(mm.get('sl') or 0.0):.6g}</code></b>",
        f"• <b>اهداف:</b> <b><code>{float(mm.get('tp1') or 0.0):.6g}</code></b> / "
        f"<b><code>{float(mm.get('tp2') or 0.0):.6g}</code></b> / "
        f"<b><code>{float(mm.get('tp3') or 0.0):.6g}</code></b>",
        f"• <b>حد ضرر شناور:</b> {mm.get('trailing') or '—'}",
        "",
        "📋 <b>دلایل</b>",
    ])
    for reason in list(sig.get("reasons") or ()):
        lines.append(f"• {reason}")
    # ── money-management section (owner 2026-12-22) ──
    # $1,000 cross capital · $100 entry (10%) per position · 60% at the live
    # price + 40% at the safe entry (e2) · $/% profit on each target.
    try:
        entry = float(mm.get("entry") or sig.get("price") or 0.0)
        stop = float(mm.get("sl") or 0.0)
        risk_abs = abs(entry - stop)
        targets = [float(mm.get(k) or 0.0) for k in ("tp1", "tp2", "tp3")]
        targets = [t for t in targets if t > 0]
        e2 = float(mm.get("entry2") or 0.0)
        # Owner single-entry law (2026-12-29): NO synthesized second
        # entry.  The old fallback invented a pullback leg at 55% of
        # the entry<->stop corridor whenever mm carried no entry2 --
        # that ghost leg is what printed the obsolete 60%/40% two-step
        # entry on ignite/flow confirmations.  e2 stays 0 -> None ->
        # the money block renders the single-entry plan.
        money = position_money.money_block_lines(
            entry=entry, stop=stop, targets=targets,
            direction=direction_en,
            e2=e2 if e2 > 0 else None,
            leverage=int(mm.get("leverage") or 0) or None)
        lines.extend([""] + money + [""])
    except Exception:
        pass
    lines += [
        "",
        f"⏱ <b>زمان تهران:</b> {_tehran(int(sig.get('detected_at_ms') or 0))}",
        f"🆔 <code>{code}</code>",
        "⚡ <b>VIVA-MON-1D</b>",
    ]
    return bold_line_labels("\n".join(lines))


# ─────────────────────────── chart ───────────────────────────

def render_flow_chart(sig: Mapping[str, Any],
                      bars: Sequence[Mapping[str, float]]) -> bytes | None:
    """Candles + ALBROX tools + MM lines — owner chart rules 2026-12-19.

    Rules enforced here:
    - the REAL live candle at render time is present (the forming bar is
      refit to the live price, or a fresh slot is appended);
    - the live candle is the FIRST candle inside the long/short tool — the
      zone band and the trendline start at the live candle and project
      forward into empty space;
    - no label or text ever lands on candles or tools: MM labels live on the
      right price axis, the LIVE tag sits above the whole price action.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return None
    now_ms = int(time.time() * 1000)
    seq = [dict(b) for b in list(bars)[-60:]]
    if len(seq) < 12:
        return None
    # Real live candle at render time.
    live_price = float(sig.get("price") or 0.0) or float(
        seq[-1].get("close") or 0.0)
    last_close_time = int(seq[-1].get("close_time_ms") or 0)
    forming = last_close_time >= now_ms
    if forming:
        # The last row IS this timeframe's forming candle: refit it to the
        # live price so the chart never shows a future synthetic candle.
        last = seq[-1]
        last["close"] = live_price
        last["high"] = max(float(last.get("high") or 0.0), live_price)
        last["low"] = min(float(last.get("low") or 0.0), live_price)
        last["live"] = True
    else:
        slot = now_ms - (now_ms % 300_000)
        last = seq[-1]
        seq.append({
            "open_time_ms": slot,
            "open": float(last.get("close") or live_price),
            "high": max(float(last.get("close") or live_price), live_price),
            "low": min(float(last.get("close") or live_price), live_price),
            "close": live_price,
            "volume_quote": 0.0,
            "live": True,
        })
    live_idx = len(seq) - 1
    fig, ax = plt.subplots(figsize=(10.6, 5.8), dpi=170)
    hi_all = 0.0
    lo_all = 1e18
    for i, b in enumerate(seq):
        o = float(b.get("open") or 0.0)
        c = float(b.get("close") or 0.0)
        h = max(float(b.get("high") or 0.0), o, c)
        l = min(float(b.get("low") or 0.0), o, c)
        hi_all = max(hi_all, h)
        lo_all = min(lo_all, l) if l > 0 else lo_all
        live = bool(b.get("live"))
        color = "#1b9e4b" if c >= o else "#d62c2c"
        edge = "#111111" if live else color
        width = 1.8 if live else 1.0
        ax.plot([i, i], [l, h], color=edge, linewidth=width,
                zorder=3 if live else 2)
        ax.add_patch(plt.Rectangle(
            (i - 0.32, min(o, c)), 0.64, max(abs(c - o), 1e-12),
            facecolor=("#f2c94c" if live else color),
            edgecolor=edge, linewidth=width, zorder=4 if live else 3))
    fwd = live_idx + 13          # forward room for tools + right-axis tags
    ax.set_xlim(-2.2, fwd + 1.4)
    pad = max((hi_all - lo_all) * 0.12, hi_all * 0.004, 1e-9)
    ax.set_ylim(lo_all - pad * 1.6, hi_all + pad * 3.2)

    # Zone band (ALBROX): STARTS at the live candle (first candle inside the
    # tool) and projects forward — never painted over past candles.
    zt = float(sig.get("zone_top") or 0.0)
    zb = float(sig.get("zone_bottom") or 0.0)
    if zt > 0 and zb > 0 and zt > zb:
        ax.fill_between([live_idx, fwd], zb, zt,
                        color="#2f80ed", alpha=0.10, zorder=1)
        for lvl in (zt, zb):
            ax.plot([live_idx, fwd], [lvl, lvl],
                    color="#2f80ed", linewidth=1.0, linestyle="--", zorder=2)

    # Trendline through the last two swing lows (LONG) / highs (SHORT),
    # projected forward from the live candle into the tool area.
    highs, lows = _swing_points(seq[:-1])
    pts = lows[-2:] if str(sig.get("direction")) == "LONG" else highs[-2:]
    if len(pts) == 2:
        (i0, p0), (i1, p1) = pts
        if i1 > i0:
            slope = (p1 - p0) / (i1 - i0)
            x_end = fwd
            ax.plot([i0, x_end], [p0, p0 + slope * (x_end - i0)],
                    color="#9b51e0", linewidth=1.4, zorder=3)

    # MM lines full width; labels ONLY on the right axis (never on candles
    # or tools).
    mm = dict(sig.get("mm") or {})
    marks: list[tuple[float, str, str]] = []
    for key, color, style in (("entry", "#f2994a", "-"),
                              ("sl", "#eb5757", "--"),
                              ("tp1", "#27ae60", ":"),
                              ("tp2", "#27ae60", ":"),
                              ("tp3", "#27ae60", ":")):
        value = float(mm.get(key) or 0.0)
        if value > 0:
            ax.axhline(value, color=color, linewidth=1.1, linestyle=style,
                       zorder=2)
            marks.append((value, key.upper(), color))
    marks.append((live_price, "LIVE", "#b8860b"))
    seen: set[float] = set()
    ticks: list[float] = []
    labels: list[str] = []
    colors: list[str] = []
    for value, label, color in sorted(marks):
        if value in seen:
            continue
        seen.add(value)
        ticks.append(value)
        labels.append(f"{label} {value:,.6g}".replace(".0 ", " "))
        colors.append(color)
    ax.yaxis.tick_right()
    ax.set_yticks(ticks)
    ax.set_yticklabels(labels, fontsize=7.5)
    for tick_label, color in zip(ax.get_yticklabels(), colors):
        tick_label.set_color(color)
        if tick_label.get_text().startswith("LIVE"):
            tick_label.set_fontweight("bold")

    # LIVE tag above the whole price action (no candle/tool overlap) with a
    # thin pointer down to the live candle.
    ax.annotate(
        "⚡ LIVE", xy=(live_idx, hi_all + pad * 0.4),
        xytext=(live_idx, hi_all + pad * 1.9),
        color="#b8860b", fontsize=8.5, fontweight="bold",
        ha="center", va="bottom",
        arrowprops=dict(arrowstyle="-", color="#b8860b", linewidth=0.8))
    ax.set_title(
        f"{sig.get('symbol')} · {sig.get('direction')} · FLOW "
        f"· {sig.get('lane') or ''}".strip(),
        fontsize=10)
    ax.grid(alpha=0.22)
    fig.tight_layout()
    buf = __import__("io").BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    return buf.read()


def _result_link(chat_id: str, message_id: int) -> str:
    """Member-visible permalink (t.me/c/… internal form) — same builder the
    original messages_v7 win-rate cards used (``_telegram_message_link``)."""
    try:
        from smart_money.telegram import telegram_message_link
        return telegram_message_link(str(chat_id or ""), int(message_id or 0))
    except Exception:
        return ""


def _pfmt(value: float) -> str:
    return f"{float(value or 0.0):.6g}"


def _apply_tp_link(text: str, tp_value: float, url: str, *,
                   avoid: Any = ()) -> str:
    """Wrap the FIRST ``<code>{tp}</code>`` in a confirmation card with a
    link to its win-rate receipt (owner 2026-12-26; messages_v7
    _tf_channel_apply_mark pattern).  Idempotent: an already-linked
    number is never re-wrapped.

    Owner 2026-12-28 link audit: a bare replace() also wrapped the same
    formatted number wherever else it appeared on the card (entry, stop,
    another target) -- members landed on the wrong receipt.  Wrap only
    the first occurrence, and never when the value collides with an
    ``avoid`` number (entry/stop/other targets)."""
    txt = str(text or "")
    v = f"{float(tp_value or 0.0):.6g}"
    if not txt or not url or v in ("0", "0.0"):
        return txt
    for other in avoid or ():
        try:
            if f"{float(other or 0.0):.6g}" == v:
                return txt
        except Exception:
            continue
    needle = f"<code>{v}</code>"
    linked = f'<a href="{url}"><code>{v}</code></a>'
    if needle not in txt or linked in txt:
        return txt
    return txt.replace(needle, linked, 1)


def _apply_result_line(text: str, line: str) -> str:
    """Insert/replace the «🔗 آخرین نتیجه» line (before the VIVA-MON footer)."""
    txt = str(text or "")
    for marker in ("🔗 نتیجه نهایی:", "🔗 آخرین نتیجه:"):
        if marker in txt:
            return txt.split(marker)[0].rstrip() + "\n" + line
    footer = "\n⚡ <b>VIVA-MON-1D</b>"
    if footer in txt:
        return txt.replace(footer, "\n" + line + footer, 1)
    return txt.rstrip() + "\n" + line


# ── profit lock (owner 2026-12-28) ─────────────────────────────────────
# Diagnosis of the 2026-12-28 stop surge (~80% stopped): positions that
# had been in profit round-tripped all the way back to the initial stop
# because BEFORE TP1 there was no peak-based protection -- breakeven
# trailing only arms after TP1, the triple-confirmed 1m flow exit needs
# a rare alignment, and the emergency law is deliberately strict.
# Owner law: if price WAS in profit but TP1 was never reached, exit
# WITH the profit instead of letting price return even to entry.
# The analysis is calibrated per style: SCALP locks earlier/tighter,
# SWING gives the trade more room; a shallow giveback needs one
# deterioration confirmation (against-candle on the monitor TF or
# opposing executed flow), a deep giveback (most of the peak given
# back while still in profit) exits unconditionally.
PROFIT_LOCK_MIN_R = 0.12        # was 0.05 — lock only with meaningful profit (kills tiny 25$ exits)
PROFIT_LOCK_PARAMS = {          # strat -> (arm_base_R, arm_tp1_frac,
    "SCALP": (0.65, 0.70, 0.50),   #          hard_giveback, soft_giveback) — hardened to ~70% reversal
    "SWING": (0.75, 0.80, 0.55),
}


def profit_lock_decision(*, direction: str, entry: float,
                         initial_sl: float, tp1: float, peak_px: float,
                         px: float, strat: str = "",
                         confirmed_against: bool = False):
    """Pure profit-lock math: (decision_dict | None, info_dict).

    R is measured against the INITIAL risk distance.  Fires when the
    peak favorable excursion reached the arm level and price has since
    given back a deep share of it while still in profit.
    """
    info: dict[str, Any] = {"peak_r": 0.0, "cur_r": 0.0, "arm_r": 0.0,
                            "giveback": 0.0, "tp1_r": 0.0, "hard": False}
    try:
        entry_v = float(entry or 0.0)
        risk = abs(entry_v - float(initial_sl or 0.0))
        peak_v = float(peak_px or 0.0)
        px_v = float(px or 0.0)
    except Exception:
        return None, info
    if entry_v <= 0 or risk <= 0 or peak_v <= 0 or px_v <= 0:
        return None, info
    long_side = str(direction or "LONG").upper() == "LONG"

    def _fav(price: float) -> float:
        return ((price - entry_v) if long_side else (entry_v - price)) / risk

    peak_r = _fav(peak_v)
    cur_r = _fav(px_v)
    tp1_r = (abs(float(tp1 or 0.0) - entry_v) / risk) if tp1 else 0.0
    arm_base, hard_gb, soft_gb = PROFIT_LOCK_PARAMS.get(
        str(strat or "").upper(), PROFIT_LOCK_PARAMS["SWING"])
    arm_r = min(arm_base, max(0.30, 0.55 * tp1_r)) if tp1_r > 0 else arm_base
    giveback = (1.0 - (cur_r / peak_r)) if peak_r > 0 else 0.0
    info.update({"peak_r": round(peak_r, 4), "cur_r": round(cur_r, 4),
                 "arm_r": round(arm_r, 4), "giveback": round(giveback, 4),
                 "tp1_r": round(tp1_r, 4)})
    if peak_r < arm_r or cur_r < PROFIT_LOCK_MIN_R:
        return None, info
    hard = giveback >= hard_gb
    if not hard and not (confirmed_against and giveback >= soft_gb):
        return None, info
    info["hard"] = bool(hard)
    detail = ("قفل سود: قیمت پس از اوج سود در حال برگشت است — خروج با "
              "سود باقی‌مانده، قبل از بازگشت به نقطه ورود")
    return {"reason": "PROFIT_LOCK", "reason_code": "CLOSED_PROFIT_LOCK",
            "detail_fa": detail, "hard": bool(hard), **info}, info


# ── Protective floor (owner 2026-12-28: «کف حفاظتی») ──────────────────
# The professional successor of the old illusion engine: once a level
# is banked, the floor trails the peak so the REMAINING volume exits
# on reversal evidence well BEFORE price returns to the last banked
# level (TP1, then TP2) -- profits are never handed back to the
# breakeven line.  Stage 0 (pre-TP1) keeps the nonce-84 profit lock;
# stages 1/2 arm the moment TP1/TP2 is hit.
FLOOR_PARAMS = {  # (strat, stage) -> (hard_giveback, soft_giveback) — raised for 70% reversal proof
    ("SCALP", 1): (0.65, 0.50), ("SCALP", 2): (0.60, 0.45),
    ("SWING", 1): (0.70, 0.55), ("SWING", 2): (0.65, 0.50),
}
FLOOR_APPROACH_FRACTION = 0.65   # was 0.50 — need 65% retrace to last TP before approach exit
PROTECTIVE_REASONS = frozenset({
    "CLOSED_PROFIT_LOCK", "CLOSED_FLOOR_TP1", "CLOSED_FLOOR_TP2"})
FLOOR_REENTRY_LOCK_MS = 3_600_000  # 60m fresh-confirmation pause/symbol
_RECONCILE_SINCE_MS = 1798246800000  # 2026-12-26 04:30 Tehran stats anchor
_RECONCILE_INTERVAL_MS = 3_600_000


def protective_floor_decision(*, direction: str, entry: float,
                              initial_sl: float, peak_px: float, px: float,
                              stage: int, stage_target: float,
                              strat: str = "",
                              confirmed_against: bool = False,
                              strong_confirmed: bool = False):
    """Pure protective-floor math for stages 1/2 (post-TP1 / post-TP2).

    Armed once the peak reached the banked level.  Fires when:
    * hard    -- giveback from peak >= hard share (unconditional), or
    * soft    -- giveback >= soft share + one deterioration signal, or
    * approach-- price retraced >=50% of peak->level with a STRONG
                 reversal signal (exit BEFORE reaching the level).
    Still-profit floor: current R vs entry >= PROFIT_LOCK_MIN_R.
    Returns (decision | None, info).
    """
    info: dict[str, Any] = {"peak_r": 0.0, "cur_r": 0.0, "giveback": 0.0,
                            "target_r": 0.0, "approach": 0.0, "stage": stage,
                            "hard": False}
    try:
        entry_v = float(entry or 0.0)
        risk = abs(entry_v - float(initial_sl or 0.0))
        peak_v = float(peak_px or 0.0)
        px_v = float(px or 0.0)
        target_v = float(stage_target or 0.0)
    except Exception:
        return None, info
    if entry_v <= 0 or risk <= 0 or peak_v <= 0 or px_v <= 0 or target_v <= 0:
        return None, info
    long_side = str(direction or "LONG").upper() == "LONG"

    def _fav(price: float) -> float:
        return ((price - entry_v) if long_side else (entry_v - price)) / risk

    peak_r = _fav(peak_v)
    cur_r = _fav(px_v)
    target_r = _fav(target_v)
    giveback = (1.0 - (cur_r / peak_r)) if peak_r > 0 else 0.0
    approach = 0.0
    if peak_r > target_r > 0:
        approach = (peak_r - cur_r) / (peak_r - target_r)
    info.update({"peak_r": round(peak_r, 4), "cur_r": round(cur_r, 4),
                 "giveback": round(max(giveback, 0.0), 4),
                 "target_r": round(target_r, 4),
                 "approach": round(max(approach, 0.0), 4)})
    if peak_r < target_r or cur_r < PROFIT_LOCK_MIN_R:
        return None, info
    hard_gb, soft_gb = FLOOR_PARAMS.get(
        (str(strat or "").upper(), int(stage)),
        FLOOR_PARAMS[("SWING", int(stage)) if int(stage) in (1, 2)
                     else ("SWING", 1)])
    hard = giveback >= hard_gb
    soft = (not hard and confirmed_against and giveback >= soft_gb)
    appr = (not hard and not soft and strong_confirmed
            and approach >= FLOOR_APPROACH_FRACTION)
    if not (hard or soft or appr):
        return None, info
    info["hard"] = bool(hard)
    info["approach_exit"] = bool(appr)
    reason_code = ("CLOSED_FLOOR_TP2" if int(stage) >= 2
                   else "CLOSED_FLOOR_TP1")
    detail = ("کف حفاظتی: پس از تاچ تی‌پی، نشانه‌های برگشت دیده شد — "
              "خروج حجم مانده با سود، پیش از برگشت کامل به تی‌پی قبلی")
    return {"reason": "PROTECTIVE_FLOOR", "reason_code": reason_code,
            "detail_fa": detail, "hard": bool(hard), **info}, info


@dataclass
class FlowEngineWorker:
    cfg: FlowEngineConfig
    publisher: Any
    next_code_fn: Callable[[], str]
    tickers_fn: Callable[[], list[dict[str, Any]]] = fetch_universe_tickers
    klines_fn: Callable[[str], list[dict[str, float]]] | None = None
    depth_fn: Callable[[str], dict[str, list[tuple[float, float]]]] | None = None
    metadata_fn: Callable[[], Mapping[str, Mapping[str, Any]]] | None = None
    exclude_assets_fn: Callable[[], set[str]] | None = None
    kv_get: Callable[[str, Any], Any] | None = None
    kv_set: Callable[[str, Any], None] | None = None
    separator: Any = None
    # Owner 2026-12-26: TP-hit / final RESULT cards go to the win-rate
    # (results) channel in the ORIGINAL ALBROX format, and the fired TP
    # numbers on the main-channel confirmation card are edited into links
    # to those exact result messages (messages_v7 tf_channel_mark_hit
    # pattern).  None -> legacy main-channel domino replies.
    results_publisher: Any = None
    results_chat_id: str = ""
    # Owner 2026-12-29: dedicated VIP futures channel publisher.  None
    # (owner has not announced the channel yet) -> VIP confirmations
    # publish in the normal VSM channel with the VIP header label.
    vip_publisher: Any = None
    last_diag: dict[str, Any] = field(default_factory=dict)
    _deep_seen: dict[str, int] = field(default_factory=dict)
    _sent_at: list[int] = field(default_factory=list)
    # Owner 2026-12-25: hourly-cap suppression counter (calibration data
    # for a future cap number -- the cap itself is unchanged).
    _cap_suppressed_ts: list[int] = field(default_factory=list)
    # Owner 2026-12-26: publish attempts withheld for missing REAL volume
    # evidence (net split / CVD / depth) -- the new confirmation law.
    _volume_data_missing_n: int = 0

    KV_PREFIX = "sm_flow:"

    # ── state helpers ──
    def _kv(self, key: str, default: Any = None) -> Any:
        if self.kv_get is None:
            return default
        try:
            return self.kv_get(self.KV_PREFIX + key, default)
        except Exception:
            return default

    def _kv_set(self, key: str, value: Any) -> None:
        if self.kv_set is None:
            return
        try:
            self.kv_set(self.KV_PREFIX + key, value)
        except Exception:
            pass

    def _vip_bases(self) -> set[str]:
        """Owner VIP bases (2026-12-29), bot_kv-cached 10m in RAM.

        KV ``sm_vip_symbols`` overrides the owner's code list when
        set (see owner_laws.load_vip_bases).  Fail-open."""
        now = int(time.time() * 1000)
        cached_at, cached = getattr(self, "_vip_cache", (0, set()))
        if cached_at and now - int(cached_at) < 600_000:
            return set(cached)
        result: set[str] = set()
        if self.kv_get is not None:
            try:
                from smart_money.owner_laws import load_vip_bases
                result = load_vip_bases(self.kv_get)
            except Exception:
                result = set()
        self._vip_cache = (now, set(result))
        return set(result)

    def _pub_for_state(self, state: Mapping[str, Any] | None):
        """Channel publisher for a tracked position (owner 2026-12-29
        VIP separation): VIP positions reply in the VIP futures
        channel when configured, else in the normal VSM channel."""
        try:
            if (state or {}).get("vip") and \
                    getattr(self, "vip_publisher", None) is not None:
                return self.vip_publisher
        except Exception:
            pass
        return self.publisher

    def _cooldown_ok(self, base: str, now_ms: int) -> bool:
        last = int(self._kv(f"cd:{base}", 0) or 0)
        return (now_ms - last) >= int(self.cfg.symbol_cooldown_ms)

    def _mark_sent(self, base: str, now_ms: int) -> None:
        self._kv_set(f"cd:{base}", int(now_ms))

    def _hourly_cap_ok(self, now_ms: int) -> bool:
        window = [t for t in self._sent_at if now_ms - t < 3_600_000]
        self._sent_at = window
        ok = len(window) < int(self.cfg.max_cards_per_hour)
        if not ok:
            try:
                self._cap_suppressed_ts.append(int(now_ms))
                if len(self._cap_suppressed_ts) > 5000:
                    self._cap_suppressed_ts = self._cap_suppressed_ts[-5000:]
            except Exception:
                pass
        return ok

    # ── universe ──
    def _eligible_universe(self, rows: Sequence[Mapping[str, Any]],
                           meta: Mapping[str, Mapping[str, Any]],
                           excluded: set[str],
                           ) -> tuple[list[tuple[float, Mapping[str, Any], int]],
                                      dict[str, int]]:
        """Stage-1 funnel. Owner 2026-12-20: the funnel must stay WIDE.

        The credibility metadata is a seed-hunter vetting list (it excludes
        megacaps/memes by design) — demanding membership starved the futures
        universe to ~1 symbol/cycle (production: 179 scans → 22 deeps). A row
        without vetted metadata is now eligible with a priority penalty; the
        hard gates are the owner's real universe rules (pure crypto, rank
        when known, price cap, liquidity floor) and every rejection is
        counted so /health names exactly what kills candidates.
        """
        rejects: dict[str, int] = {}
        out: list[tuple[float, Mapping[str, Any], int]] = []

        def _deny(reason: str) -> None:
            rejects[reason] = rejects.get(reason, 0) + 1

        for row in rows:
            base = str(row.get("base") or "").upper()
            if not base:
                _deny("u_excl")
                continue
            # Owner VIP universe (2026-12-29, list supplied): VIP is a
            # SEPARATE routing lane, not a universe restriction -- the
            # full universe still scans.  VIP bases bypass the megacap
            # exclude list and the price cap (the owner's list includes
            # BTC/ETH explicitly); every other hard gate still applies.
            _is_vip_row = base in self._vip_bases()
            if base in excluded and not _is_vip_row:
                _deny("u_excl")
                continue
            if base in {str(x).upper() for x in self.cfg.exclude_assets} \
                    and not _is_vip_row:
                _deny("u_excl")
                continue
            info = meta.get(base) or {}
            rank = int(info.get("rank") or 0)
            # No rank cap (owner 2026-12-24: Ourbit trends, not rank/top-1200).
            if not info:
                _deny("u_nometa")  # informational: eligible but penalized
            tags = info.get("tags") or ()
            name = str(info.get("name") or "")
            asset_class = str(info.get("class") or "").upper()
            section = str((info or {}).get("section") or contract_section(tags)).upper()
            if section not in {str(s).upper() for s in (self.cfg.sections or ())}:
                _deny("u_section")
                continue
            if asset_class and asset_class != "CRYPTO":
                # Hard taxonomy deny — never a tokenized stock/ETF/commodity.
                _deny("u_purity")
                continue
            try:
                from data.ourbit_spot import is_pure_crypto_spot_asset
                if not is_pure_crypto_spot_asset(base, full_name=name,
                                                 concept_plate=list(tags)):
                    _deny("u_purity")
                    continue
            except Exception:
                logger.warning("flow_purity_check_failed base=%s", base,
                               exc_info=True)
                _deny("u_purity")
                continue
            price = float(row.get("price") or 0.0)
            if price <= 0 or (price > float(self.cfg.max_price_usd)
                              and not _is_vip_row):
                _deny("u_price")
                continue
            vol_24h = float(row.get("quote_volume") or 0.0)
            # Owner 2026-12-24: uniform 24h floor, no cap.  Owner
            # 2026-12-27 quality round: $750k (cfg.min_24h_quote_volume_usd).
            vol_floor = float(self.cfg.min_24h_quote_volume_usd)
            if vol_24h < vol_floor:
                _deny("u_vol")
                continue
            tb = float(row.get("taker_buy_quote") or 0.0)
            buy_share = (tb / vol_24h) if vol_24h > 0 else 0.5
            anomaly = abs(buy_share - 0.5)
            interest = abs(float(row.get("rate_24h") or 0.0))
            stage1 = (anomaly * 120.0) + (min(interest, 0.25) * 80.0) \
                + math.log10(max(1.0, vol_24h)) * 1.5
            if rank <= 0:
                # Unknown/unvetted rank: eligible, but vetted candidates
                # deep-dive first.
                stage1 -= 20.0
            out.append((stage1, row, rank))
        out.sort(key=lambda item: -item[0])
        rejects["u_ok"] = len(out)
        return out, rejects

    # ── publication ──
    def _publish(self, sig: Mapping[str, Any], bars: Sequence[Mapping[str, float]],
                 now_ms: int) -> bool:
        if not self._hourly_cap_ok(now_ms):
            return False
        # Dedup (owner 2026-12-24): one initial card per symbol — a repeat
        # signal on an already-OPEN symbol replies under the FIRST card and
        # updates (never a new standalone card / new code).  After the
        # position closes the code is freed and the NEXT signal uses a new ID.
        base = str(sig.get("base") or "").upper()
        # Owner VIP lane (2026-12-29): VIP symbols publish on the VIP
        # routing (dedicated channel once configured, else the normal
        # channel with the VIP header label) and tag the position so
        # every domino/final reply follows the same channel.
        _is_vip = False
        try:
            _is_vip = base in self._vip_bases()
        except Exception:
            _is_vip = False
        _pub = self._pub_for_state({"vip": _is_vip} if _is_vip else {})
        # Protective-exit fresh-confirmation lock (owner 2026-12-28):
        # after a profit-lock / protective-floor exit this symbol may
        # not re-publish (either direction) until the pause passes and
        # a genuinely fresh signal confirms again.
        if base and self._floor_lock_active(base, int(now_ms)):
            logger.info("flow_withheld_floor_lock base=%s", base)
            return False
        # One-per-symbol-per-Tehran-day law (owner 2026-12-29): a symbol
        # that already opened today (06:00 Tehran window, any futures
        # lane, win or lose) may not open again until the next window.
        # Durable cross-lane bot_kv marker; fail-open on storage errors.
        if base and self.kv_get is not None:
            try:
                from smart_money.owner_laws import symbol_opened_today
                if symbol_opened_today(base, int(now_ms),
                                       kv_get=self.kv_get):
                    logger.info("flow_withheld_daily_symbol_law base=%s",
                                base)
                    return False
            except Exception:
                pass
        # Quality gate (owner 2026-12-27): a symbol on a 3-loss streak
        # is paused for fresh signals for 12h.  Fail-open on any error.
        try:
            from smart_money.quality_gate import pause_active as _q_pause

            if _q_pause(base):
                logger.info("flow_withheld_quality_pause base=%s", base)
                return False
        except Exception:
            pass
        open_pos = self._position_open(base)
        if open_pos is not None:
            # Owner 2026-12-25 one-active-signal law: while a position is
            # OPEN on this symbol, NO second signal may publish -- neither
            # a same-direction repeat nor an opposite-direction flip.
            # The flip path is: zone/flow exit closes the open leg first
            # (hit engine), then a FRESH confirmation may open the other
            # side.  Never LONG+SHORT open at once on one symbol.
            code, state = open_pos
            logger.warning(
                "flow_repeat_blocked_active_position base=%s open_dir=%s "
                "new_dir=%s code=%s",
                base, state.get("direction"), sig.get("direction"), code)
            self._repeat_blocked_n = int(
                getattr(self, "_repeat_blocked_n", 0) or 0) + 1
            return False
        # Owner 2026-12-26 REAL volume-trading confirmation law: real
        # traded-volume evidence (net split + CVD siding + readable book)
        # must actually participate -- a missing key leg WITHHOLDS the
        # card (re-armed next scan) instead of publishing Albrox-only.
        # Checked BEFORE any code is allocated.
        ok_ev, why_ev = volume_confirmation_evidence(
            sig, direction=str(sig.get("direction") or ""))
        if not ok_ev:
            self._volume_data_missing_n = int(
                getattr(self, "_volume_data_missing_n", 0) or 0) + 1
            logger.info(
                "flow_withheld_missing_volume base=%s dir=%s reason=%s",
                base, sig.get("direction"), why_ev)
            return False
        code = str(self.next_code_fn() or "")
        if not code:
            # Owner unique-ID law (2026-12-29): a position must NEVER
            # carry an empty, invented or reused public ID -- stats
            # pairing and every card link key on it.  The time-based
            # emergency fallback is REMOVED (it minted colliding IDs
            # that cross-linked finals): withhold the confirmation.
            logger.warning("flow_withheld_missing_public_id base=%s", base)
            return False
        # (symcard:first-card write happens AFTER the quality gate below,
        # so a withheld signal leaves no stranded repeat-reply state.)
        # ALBROX setup handoff (owner 2026-12-20): VSM chose symbol+entry only;
        # the analytical chart, TP ladder, stop, trailing and money management
        # now come from the ALBROX setup engines — the very wallet-chart
        # pipeline (find_structural_stop / target zones / ladder / smart-money
        # MM / attach_chart_geometry / render_viva_chart).  On ANY failure the
        # legacy flow plan + chart keep the signal alive.
        sig_out: dict[str, Any] = dict(sig)
        if _is_vip:
            sig_out["vip"] = True
        plan = None
        bundle = None
        _q_reason = ""
        try:
            from smart_money.vsm_albrox import (
                AlbroxWithheld, build_albrox_plan, plan_mm)
            built = build_albrox_plan(
                sig_out, klines_loader=(self.klines_fn or fetch_flow_klines))
            if built is not None:
                plan, bundle = built
                sig_out["mm"] = plan_mm(plan)
                _q_reason = str(sig_out["mm"].get("quality_reject") or "")
                sig_out["albrox"] = {
                    k: plan[k] for k in (
                        "base", "symbol", "direction", "entry", "e2", "stop",
                        "sl_info", "ladder", "tp_sources", "render_zones",
                        "tf", "style", "risk",
                        # Owner 2026-12-28: frozen tool anchors + legality
                        # evidence must survive into the position snapshot
                        # (result-chart redraw + OPEN feature profiling).
                        "tool", "trend", "candle", "veto", "zone") if k in plan}
        except AlbroxWithheld:
            # Frames loaded but no legal structure on any timeframe
            # (owner 2026-12-28): WITHHOLD -- the ungated legacy fallback
            # (fixed-band stop, no RR gate) caused the stop-out surge.
            _q_reason = "NO_STRUCTURE"
            plan = None
        except Exception:
            logger.warning("vsm_albrox_plan_failed symbol=%s",
                           sig.get("symbol"), exc_info=True)
            plan = None
        # Direct payout recheck on WHATEVER mm we ended up with (plan or
        # legacy): independent of quality_reject plumbing (owner
        # 2026-12-28 -- RR~0.4 cards reached the channel on the ignite
        # lane; this makes the gate un-bypassable on this lane).
        if not _q_reason:
            try:
                from smart_money.vsm_albrox import mm_payout_reject

                _q_reason = mm_payout_reject(sig_out.get("mm") or {})
            except Exception:
                _q_reason = ""
        # Quality gate (owner 2026-12-27, softened same-day): a plan whose
        # payout structure cannot pay for its stop (rr_tp1 < 0.55 or
        # leg-weighted EV < 0.85R) is WITHHELD entirely -- never published
        # on the legacy fallback.  Checked BEFORE the symcard:first-card
        # write so a withheld signal leaves no stranded repeat-reply state.
        if _q_reason:
            self._quality_withheld_n = int(
                getattr(self, "_quality_withheld_n", 0)) + 1
            logger.info("flow_withheld_quality base=%s dir=%s reason=%s "
                        "rr_tp1=%.3f ev_r=%.3f", base, sig.get("direction"),
                        _q_reason,
                        float(sig_out["mm"].get("rr_tp1") or 0.0),
                        float(sig_out["mm"].get("ev_r") or 0.0))
            return False
        # remember the FIRST card of this symbol so repeats reply under it
        try:
            self._kv_set(f"symcard:{base}", {
                "code": code,
                "first_price": float(sig.get("price") or 0.0),
                "first_ts": int(now_ms),
                "seq": 1,
            })
        except Exception:
            pass
        if plan is not None:
            self._albrox_ok_n = int(getattr(self, "_albrox_ok_n", 0)) + 1
        else:
            self._albrox_fallback_n = int(
                getattr(self, "_albrox_fallback_n", 0)) + 1
        # Golden-signal signature (owner 2026-12-21): SKYAI/STRK/VIRTUAL
        # volume-turnover-impulse pattern earns the 🥇 badge + score boost.
        try:
            from smart_money.golden import golden_from_flow_metrics
            gsig = golden_from_flow_metrics(
                vol_ratio=float(sig_out.get("vol_ratio") or 0.0),
                buy_share=float(sig_out.get("buy_share_15m") or 0.0),
                cvd_1h_usd=float(sig_out.get("cvd_1h_usd") or 0.0),
                vol_24h_usd=float(sig_out.get("vol_24h_usd") or 1.0),
                price_impulse_pct=float(sig_out.get("price_impulse_pct") or 0.0),
            )
            sig_out["golden"] = bool(gsig.get("is_golden"))
            sig_out["golden_score"] = float(gsig.get("score") or 0.0)
        except Exception:
            sig_out["golden"] = False
        text = format_flow_signal_card_fa(sig_out, code=code)
        png = None
        if plan is not None:
            try:
                from smart_money.vsm_albrox import render_albrox_chart
                png = render_albrox_chart(
                    plan, bundle, code=code,
                    live_price=float(sig.get("price") or 0.0))
            except Exception:
                logger.warning("vsm_albrox_render_failed symbol=%s",
                               sig.get("symbol"), exc_info=True)
        if not png and plan is not None:
            # Owner 2026-12-28 (many confirmations arrived chartless):
            # retry once on a FRESHLY loaded bundle -- a stale/malformed
            # frame set from plan time must not sink the chart.  The
            # legacy flow chart remains BANNED (owner 2026-12-21).
            try:
                from smart_money.vsm_albrox import (
                    load_albrox_frames, render_albrox_chart)
                bundle2 = load_albrox_frames(
                    str(sig.get("symbol") or ""),
                    klines_loader=(self.klines_fn or fetch_flow_klines))
                if bundle2 is not None:
                    png = render_albrox_chart(
                        plan, bundle2, code=code,
                        live_price=float(sig.get("price") or 0.0))
            except Exception:
                logger.warning("vsm_albrox_render_reload_failed symbol=%s",
                               sig.get("symbol"), exc_info=True)
        if not png and plan is not None:
            logger.warning("flow_chart_missing symbol=%s tf=%s code=%s",
                           sig.get("symbol"), plan.get("tf"), code)
        if not png and plan is None:
            self._albrox_plan_miss_n = int(
                getattr(self, "_albrox_plan_miss_n", 0)) + 1
            logger.warning("vsm_albrox_plan_none_chartless symbol=%s",
                           sig.get("symbol"))
        chat_id = str(getattr(_pub, "chat_id", "") or "")
        try:
            if self.separator is not None:
                self.separator.maybe_send_before(
                    _pub, chat_id=chat_id,
                    group_key=f"VSM:{code}")
            # Threading design (owner 2026-12-23: chart at the TOP of the
            # card — the chart is the root message, the text card replies
            # under it).
            root_id = 0
            chart_id = 0
            text_id = 0
            if png:
                caption = (
                    f"📈 <b>تایید چارت</b> · <code>{code}</code> · "
                    f"{sig.get('symbol')} · "
                    f"{'لانگ' if str(sig.get('direction')) == 'LONG' else 'شورت'}"
                )
                try:
                    send_chart = getattr(_pub, "send_chart", None)
                    if callable(send_chart):
                        root_id = int(send_chart(png, caption,
                                                 reply_to_message_id=0) or 0)
                    elif hasattr(_pub, "send_photo"):
                        root_id = int(_pub.send_photo(
                            png, caption, reply_to_message_id=0) or 0)
                except Exception:
                    logger.warning("flow_engine_chart_failed symbol=%s",
                                   sig.get("symbol"), exc_info=True)
            if root_id <= 0:
                # Chart unavailable (or failed to send): fall back to text-first.
                text_id = int(_pub.send(text) or 0)
                root_id = text_id
                if png:
                    try:
                        send_chart = getattr(_pub, "send_chart", None)
                        if callable(send_chart):
                            chart_id = int(send_chart(
                                png, caption, reply_to_message_id=root_id) or 0)
                        elif hasattr(_pub, "send_photo"):
                            chart_id = int(_pub.send_photo(
                                png, caption,
                                reply_to_message_id=root_id) or 0)
                    except Exception:
                        logger.warning("flow_engine_chart_failed symbol=%s",
                                      sig.get("symbol"), exc_info=True)
            else:
                # Chart is the root; the text card replies under it.
                text_id = int(_pub.send(
                    text, reply_to_message_id=root_id) or 0)
            if self.separator is not None:
                self.separator.mark_posted(chat_id, group_key=f"VSM:{code}")
        except Exception:
            logger.exception("flow_engine_publish_failed symbol=%s",
                             sig.get("symbol"))
            return False
        self._mark_sent(str(sig.get("base") or ""), now_ms)
        self._sent_at.append(int(now_ms))
        self._track_position(sig_out, code=code, root_id=root_id,
                             chart_id=chart_id, now_ms=now_ms,
                             text_id=text_id, confirm_text=text,
                             publisher_chat_id=chat_id)
        try:
            from smart_money.outcome_log import (entry_feature_extra,
                                                 record_outcome)
            _feat_src = {**sig_out, **(sig_out.get("mm") or {}),
                         **(sig_out.get("albrox") or {})}
            record_outcome(
                lane="scorer", symbol=str(sig.get("symbol") or ""),
                direction=str(sig.get("direction") or ""), event="OPEN",
                entry=float(sig.get("price") or 0.0), code=code,
                ts_ms=int(now_ms), extra=entry_feature_extra(_feat_src))
        except Exception:
            pass
        return True

    # ── dedup: one unique code per symbol (owner 2026-12-24) ──────────
    def _position_open(self, base: str):
        """Return (code, state) for the OPEN position of ``base``, else None."""
        base = str(base or "").upper()
        index = [c for c in (self._kv("pos_index", []) or []) if c]
        for code in index:
            state = self._kv(f"pos:{code}")
            if (isinstance(state, Mapping)
                    and str(state.get("base") or "").upper() == base
                    and str(state.get("status") or "") == "OPEN"):
                return code, state
        return None

    def _publish_update(self, sig: Mapping[str, Any],
                        bars: Sequence[Mapping[str, float]],
                        now_ms: int, *, code: str,
                        state: Mapping[str, Any]) -> bool:
        """Repeat signal on a symbol that already has an OPEN position:
        one initial card per symbol — the repeat replies under it and
        announces growth vs the FIRST alert (never a new standalone card).
        """
        if not self._hourly_cap_ok(now_ms):
            return False
        base = str(sig.get("base") or "").upper()
        price = float(sig.get("price") or state.get("entry") or 0.0)
        entry = float(state.get("entry") or 0.0)
        direction_fa = "لانگ" if str(sig.get("direction")) == "LONG" else "شورت"
        try:
            seq_rec = {}
            try:
                seq_rec = dict(self._kv(f"symcard:{base}", {}) or {})
            except Exception:
                seq_rec = {}
            seq = int(seq_rec.get("seq") or 1) + 1
            first_price = float(seq_rec.get("first_price") or entry or 0.0)
            growth_line = ""
            if first_price > 0 and abs(first_price - price) > 1e-12:
                delta = price - first_price
                pct = delta / first_price * 100.0
                arrow = "📈" if delta >= 0 else "📉"
                word = "رشد" if delta >= 0 else "کاهش"
                growth_line = (f"{arrow} {word} نسبت به هشدار اول: "
                               f"<b>{pct:+.1f}٪</b> ({float(abs(delta)):.6g})")
            self._kv_set(f"symcard:{base}", {
                "code": str(state.get("code") or code),
                "first_price": float(first_price or entry),
                "first_ts": int(seq_rec.get("first_ts") or now_ms),
                "seq": seq,
            })
            _hdr_vip = " · <b>پوزیشن VIP VSM</b>" if state.get("vip") else ""
            body = [
                f"➕ <b>VSM · جریان سفارشات فیوچرز — UPDATE #{seq}</b>{_hdr_vip}",
                f"🏷 <b>{base}</b> ({direction_fa})",
                f"💰 <b>قیمت لایو:</b> <code>{price:.6g}</code>",
                f"🆔 <code>{state.get('code')}</code>",
            ]
            if growth_line:
                body.append(growth_line)
            text = "\n".join(body)
            reply_to = int(state.get("root_id") or 0)
            _pub_u = self._pub_for_state(state)
            try:
                if reply_to > 0:
                    _pub_u.send(text, reply_to_message_id=reply_to)
                else:
                    _pub_u.send(text)
            except Exception:
                logger.warning("flow_update_send_failed base=%s", base,
                               exc_info=True)
                return False
        except Exception:
            logger.warning("flow_update_build_failed base=%s", base,
                           exc_info=True)
            return False
        self._mark_sent(base, now_ms)
        self._sent_at.append(int(now_ms))
        return True

    # ── position tracking (TP/SL domino hits) ──
    def _track_position(self, sig: Mapping[str, Any], *, code: str,
                        root_id: int, chart_id: int, now_ms: int,
                        text_id: int = 0, confirm_text: str = "",
                        publisher_chat_id: str = "") -> None:
        mm = dict(sig.get("mm") or {})
        state = {
            "code": code,
            "base": str(sig.get("base") or ""),
            "symbol": str(sig.get("symbol") or ""),
            "direction": str(sig.get("direction") or ""),
            "entry": float(mm.get("entry") or 0.0),
            "sl": float(mm.get("sl") or 0.0),
            "tp1": float(mm.get("tp1") or 0.0),
            "tp2": float(mm.get("tp2") or 0.0),
            "tp3": float(mm.get("tp3") or 0.0),
            # Money management (owner 2026-12-22): $1,000 cross capital ·
            # $100 entry (10%) · 60% live / 40% safe-entry (e2) split.
            "capital": float(position_money.ACCOUNT_USD),
            # Calibration 2026-12-27: tier margin shrunk by the $10 risk
            # budget (mm carries it; legacy plans keep the flat $100).
            "position_usd": float(mm.get("margin_usd")
                                  or position_money.POSITION_USD),
            "vol24_usd": float(mm.get("vol24_usd") or 0.0),
            "tier_label": str(mm.get("tier_label") or ""),
            "stop_frac": float(mm.get("stop_frac") or 0.0),
            "strat": str((sig.get("albrox") or {}).get("style")
                         or mm.get("style") or sig.get("style") or ""),
            # Owner 2026-12-26: leverage-aware money math + win-rate card
            # linking (exact text/id of the confirmation card to edit).
            "leverage": int(mm.get("leverage") or 20),
            "initial_sl": float(mm.get("sl") or 0.0),
            "text_msg_id": int(text_id or root_id or 0),
            "confirm_text": str(confirm_text or ""),
            "results_last_mid": 0,
            # Owner VIP lane (2026-12-29): tagged so domino/final
            # replies route to the same channel as the confirmation.
            "vip": bool(sig.get("vip")),
            "chat_id": str(publisher_chat_id
                           or getattr(self.publisher, "chat_id", "") or ""),
            "e2": float(mm.get("entry2") or 0.0),
            "zone_resistance": float(sig.get("zone_resistance") or 0.0),
            "zone_support": float(sig.get("zone_support") or 0.0),
            "zone_top": float(sig.get("zone_top") or 0.0),
            "zone_bottom": float(sig.get("zone_bottom") or 0.0),
            "root_id": int(root_id or 0),
            "chart_id": int(chart_id or 0),
            "last_msg_id": int(root_id or 0),
            "hits": [],
            "opened_at_ms": int(now_ms),
            "status": "OPEN",
            # ALBROX plan snapshot: the result chart must redraw the ORIGINAL
            # tools (entry/stop/TP ladder) even days later.
            "albrox": dict(sig.get("albrox") or {}),
        }
        # Owner unique-ID law (2026-12-29): NEVER overwrite a
        # still-open position stored under this code -- every
        # win-rate/final card link and domino reply keys on its
        # text_msg_id/chat_id here, so an overwrite cross-links
        # finals to another symbol's confirmation (the TRUST->FF
        # incident).  The allocator must never reissue; if it somehow
        # does, keep the ORIGINAL binding and refuse this track
        # loudly instead of poisoning every future link under the code.
        if not code:
            logger.error("flow_track_refused_empty_code symbol=%s",
                         state.get("symbol"))
            return
        try:
            _prev = self._kv(f"pos:{code}")
        except Exception:
            _prev = None
        if (isinstance(_prev, Mapping)
                and str(_prev.get("status") or "") == "OPEN"):
            logger.error(
                "flow_code_collision_refused code=%s prev_symbol=%s "
                "new_symbol=%s prev_opened_ms=%s",
                code, _prev.get("symbol"), state.get("symbol"),
                _prev.get("opened_at_ms"))
            return
        index = [c for c in (self._kv("pos_index", []) or []) if c]
        if code not in index:
            index.append(code)
        self._kv_set("pos_index", index)
        self._kv_set(f"pos:{code}", state)
        # One-per-symbol-per-Tehran-day law (owner 2026-12-29): stamp
        # today's open so no lane re-opens this symbol until 06:00.
        try:
            from smart_money.owner_laws import mark_symbol_opened
            mark_symbol_opened(str(state.get("base") or ""), int(now_ms),
                               kv_set=self.kv_set, code=str(code))
        except Exception:
            pass

    # ── emergency-exit helpers (owner 2026-12-22) ─────────────────────
    # While a position is in profit, an immediate emergency exit fires when
    # the alert-side flow fades (sell-heavy in a LONG / buy-heavy in a SHORT)
    # OR a closed-candle reversal pattern appears on the monitor timeframe.
    EMERGENCY_BUY_SHARE_FLOOR = 0.50
    # Owner 2026-12-26 STRICT exit law: emergency exits need ~70%
    # OPPOSING real flow (clearly opposite, not a marginal fade).
    EMERGENCY_OPPOSING_SHARE = 0.70

    def _monitor_bars(self, symbol, mon_tf, limit):
        """Monitor-TF kline rows (15m/30m/...) for the reversal detector.

        Prefers an injected loader (tests), else the flow loader
        (Ourbit futures — the venue rule is Ourbit-only).
        """
        klines = getattr(self, "monitor_klines_fn", None)
        if callable(klines):
            try:
                return list(klines(symbol, interval=mon_tf, limit=int(limit)) or [])
            except Exception:
                return []
        try:
            return fetch_flow_klines(symbol, interval=str(mon_tf or "15m"),
                                     limit=int(limit)) or []
        except Exception:
            return []

    def _monitor_frame(self, symbol, mon_tf, limit):
        bars = self._monitor_bars(symbol, mon_tf, limit)
        if not bars:
            return None
        try:
            import pandas as pd
            rows = []
            for bar in bars:
                try:
                    ts = int(bar.get("open_time_ms") or 0)
                    if ts <= 0:
                        continue
                    o = float(bar.get("open") or 0.0)
                    h = float(bar.get("high") or 0.0)
                    l = float(bar.get("low") or 0.0)
                    c = float(bar.get("close") or 0.0)
                    if min(o, h, l, c) <= 0:
                        continue
                    rows.append({
                        "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                        "open": o, "high": h, "low": l, "close": c,
                        "volume": float(bar.get("volume_quote") or 0.0),
                    })
                except (TypeError, ValueError):
                    continue
            if len(rows) < 22:
                return None
            return (pd.DataFrame(rows).drop_duplicates("timestamp")
                    .sort_values("timestamp").reset_index(drop=True))
        except Exception:
            return None

    SEVERE_BUY_SHARE_FLOOR = 0.40

    def _flow_fade_snapshot(self, state: Mapping[str, Any] | None):
        """Real executed buy/sell over the last 4 bars (honest None)."""
        symbol = str((state or {}).get("symbol") or "")
        try:
            if self.klines_fn is not None:
                bars = list(self.klines_fn(symbol) or [])
            else:
                bars = fetch_flow_klines(symbol, interval="5m", limit=8) or []
        except Exception:
            return None
        if len(bars) < 3:
            return None
        buy = 0.0
        total = 0.0
        any_taker = False
        for b in list(bars)[-4:]:
            vol = float(b.get("volume_quote") or 0.0)
            tb = float(b.get("taker_buy_quote") or 0.0)
            if tb <= 0.0 or vol <= 0.0:
                continue
            buy += tb
            total += vol
            any_taker = True
        if total <= 0 or not any_taker:
            # Owner 2026-12-25: production bars come via the raw Ourbit
            # path (no supplement) -- attach Binance/Bitget taker purity
            # before declaring the side unknown.
            try:
                _supplement_bars_with_purity(symbol, bars)
            except Exception:
                return None
            for b in list(bars)[-4:]:
                vol = float(b.get("volume_quote") or 0.0)
                tb = float(b.get("taker_buy_quote") or 0.0)
                if tb <= 0.0 or vol <= 0.0:
                    continue
                buy += tb
                total += vol
                any_taker = True
        if total <= 0 or not any_taker:
            # No real taker split on any bar: side is UNKNOWN -- never read
            # missing purity as 100% sell (honest-empty law).
            return None
        return {"buy_usd": buy, "sell_usd": total - buy,
                "total_usd": total, "buy_share": buy / total}

    # Calibration 2026-12-27 (owner proposal, professionalised): full close
    # at any positive profit BEFORE TP1 when the completed 1m candle shows
    # the book, the executed taker flow AND the volume all strongly against
    # the position (stop-hunt ahead).  All three legs must agree on the
    # last COMPLETED 1m bar — a single-leg spike never closes (fake-out
    # guard); an empty book keeps the trade open (honest unknown).
    FLOW_EXIT_BOOK_SHARE = 0.60     # opposing share of visible book USD
    FLOW_EXIT_TRADE_SHARE = 0.55    # opposing share of executed 1m volume
    FLOW_EXIT_VOL_RATIO = 1.5       # last 1m volume vs mean of prior 10

    def _flow_exit_check(self, state: Mapping[str, Any] | None, px: float):
        """Triple-confirmed 1m flow exit — dict or None (see constants)."""
        if state is None:
            return None
        direction = str(state.get("direction") or "LONG").upper()
        entry = float(state.get("entry") or 0.0)
        if entry <= 0 or float(px or 0.0) <= 0:
            return None
        in_profit = (float(px) > entry) if direction == "LONG" \
            else (float(px) < entry)
        if not in_profit:
            return None
        symbol = str(state.get("symbol") or "")
        if not symbol:
            return None
        try:
            if self.klines_fn is not None:
                bars = list(self.klines_fn(symbol, interval="1m", limit=30)
                            or [])
            else:
                bars = fetch_flow_klines(symbol, interval="1m", limit=30) or []
        except Exception:
            return None
        if len(bars) < 13:
            return None
        completed = list(bars)[:-1]  # drop the forming candle
        try:
            _supplement_bars_with_purity(symbol, completed)
        except Exception:
            pass
        last = completed[-1]
        vol_last = float(last.get("volume_quote") or 0.0)
        tb_last = float(last.get("taker_buy_quote") or 0.0)
        if vol_last <= 0 or tb_last <= 0:
            return None
        prior_vols = [float(b.get("volume_quote") or 0.0)
                      for b in completed[-11:-1]]
        prior_vols = [v for v in prior_vols if v > 0]
        if len(prior_vols) < 8:
            return None
        mean_prior = sum(prior_vols) / len(prior_vols)
        if mean_prior <= 0 or vol_last < self.FLOW_EXIT_VOL_RATIO * mean_prior:
            return None
        buy_share = tb_last / vol_last
        opposing_trades = (1.0 - buy_share) if direction == "LONG" else buy_share
        if opposing_trades < self.FLOW_EXIT_TRADE_SHARE:
            return None
        try:
            book = fetch_flow_depth(symbol)
        except Exception:
            return None
        def _usd(levels) -> float:
            tot = 0.0
            for row in (levels or ())[:100]:
                try:
                    tot += float(row[0]) * float(row[1])
                except Exception:
                    continue
            return tot
        bid_usd = _usd((book or {}).get("bids"))
        ask_usd = _usd((book or {}).get("asks"))
        if bid_usd <= 0 or ask_usd <= 0:
            return None
        book_opp = (ask_usd / (ask_usd + bid_usd)) if direction == "LONG" \
            else (bid_usd / (ask_usd + bid_usd))
        if book_opp < self.FLOW_EXIT_BOOK_SHARE:
            return None
        detail = ("خروج کامل فلوئی: سفارش‌ها و معاملات ۱دقیقه‌ای علیه پوزیشن "
                  "با حجم غیرعادی (شکار استاپ محتمل)"
                  if direction == "LONG" else
                  "خروج کامل فلوئی: سفارش‌ها و معاملات ۱دقیقه‌ای علیه پوزیشن "
                  "با حجم غیرعادی (شکار استاپ محتمل)")
        return {"reason": "FLOW_EXIT", "buy_share": buy_share,
                "detail_fa": detail}

    # Calibration 2026-12-27: SCALP time-stop — a scalp that after 6 hours
    # has hit no target and moved <0.5% in favour is a dead trade; capital
    # returns instead of bleeding to the initial stop over 15–23h.
    SCALP_TIME_STOP_MS = 6 * 3600 * 1000
    SCALP_TIME_STOP_MIN_MOVE = 0.005   # favourable move fraction required

    def _scalp_time_stop_check(self, state: Mapping[str, Any] | None,
                               px: float, now_ms: int):
        """SCALP aged past the time-stop with no progress — dict or None."""
        if state is None:
            return None
        if str(state.get("strat") or "").upper() != "SCALP":
            return None
        if state.get("hits"):
            return None
        opened = int(state.get("opened_at_ms") or 0)
        if opened <= 0 or int(now_ms or 0) - opened < self.SCALP_TIME_STOP_MS:
            return None
        entry = float(state.get("entry") or 0.0)
        px_v = float(px or 0.0)
        if entry <= 0 or px_v <= 0:
            return None
        direction = str(state.get("direction") or "LONG").upper()
        move = ((px_v - entry) / entry) if direction == "LONG" \
            else ((entry - px_v) / entry)
        if move >= self.SCALP_TIME_STOP_MIN_MOVE:
            return None
        return {"reason": "TIME_STOP",
                "detail_fa": "بستن زمانی معامله‌ی اسکلپ بدون پیشرفت کافی",
                "reason_code": "CLOSED_TIME_STOP"}

    def _lock_confirmation(self, state: Mapping[str, Any] | None,
                           strong: bool = False) -> bool:
        """One deterioration confirmation for the SOFT profit-lock /
        protective-floor paths (owner 2026-12-28): a lower-TF candle
        (15m monitor or 5m) is against the position, or executed flow
        turned opposing.  Normal level: candle body >=40% of range or
        opposing >=55%.  STRONG level (floor approach trigger):
        body >=55% or opposing >=60%.  Failures simply mean 'not
        confirmed' -- the hard-giveback paths need no confirmation."""
        if state is None:
            return False
        direction = str(state.get("direction") or "LONG").upper()
        long_side = direction == "LONG"
        symbol = str(state.get("symbol") or "")
        body_min = 0.55 if strong else 0.40
        opp_min = 0.60 if strong else 0.55
        if symbol:
            for _tf in ("15m", "5m"):
                try:
                    frame = self._monitor_frame(symbol, _tf, 40)
                    if frame is not None and len(frame) >= 2:
                        row = frame.iloc[-1]
                        o = float(row.get("open") or 0.0)
                        c = float(row.get("close") or 0.0)
                        h = float(row.get("high") or 0.0)
                        l = float(row.get("low") or 0.0)
                        rng = h - l
                        body = c - o
                        against = (body < 0) if long_side else (body > 0)
                        if against and rng > 0 and abs(body) >= body_min * rng:
                            return True
                except Exception:
                    pass
        try:
            snap = self._flow_fade_snapshot(state)
            if snap:
                buy_share = float(snap.get("buy_share") or 0.0)
                opposing = (1.0 - buy_share) if long_side else buy_share
                if opposing >= opp_min:
                    return True
        except Exception:
            pass
        return False

    def _profit_lock_check(self, state: Mapping[str, Any] | None,
                           px: float, *, hard_math_only: bool = False):
        """Pre-TP1 profit lock (owner 2026-12-28): peak tracked per tick
        in ``state['peak_px']``; exit WITH profit when the giveback from
        the armed peak is deep (hard) or confirmed (soft). _dict/None.

        ``hard_math_only`` (owner 2026-12-29 fast-monitor fix): evaluate
        ONLY the pure-math hard-giveback path -- no kline/depth fetches --
        so the 5s hard pass can bank a deep giveback the moment it
        happens instead of waiting for the 120s scan cadence (by when
        price was often already back below entry and the lock could
        never fire: the round-trip-to-stop leak)."""
        if state is None:
            return None
        entry = float(state.get("entry") or 0.0)
        if entry <= 0 or float(px or 0.0) <= 0:
            return None
        initial_sl = float(state.get("initial_sl")
                           or state.get("sl") or 0.0)
        if initial_sl <= 0:
            return None
        kwargs = {
            "direction": str(state.get("direction") or "LONG"),
            "entry": entry, "initial_sl": initial_sl,
            "tp1": float(state.get("tp1") or 0.0),
            "peak_px": float(state.get("peak_px") or entry),
            "px": float(px), "strat": str(state.get("strat") or ""),
        }
        decision, info = profit_lock_decision(**kwargs,
                                              confirmed_against=False)
        if decision is not None:
            return decision
        if hard_math_only:
            return None  # fast pass: never fetch confirmation evidence
        # Soft path only when armed + soft giveback reached: ask for one
        # deterioration confirmation (monitor candle / opposing flow).
        _arm_base, _hard_gb, soft_gb = PROFIT_LOCK_PARAMS.get(
            str(state.get("strat") or "").upper(),
            PROFIT_LOCK_PARAMS["SWING"])
        if (info.get("peak_r", 0.0) >= info.get("arm_r", 0.0) > 0
                and info.get("giveback", 0.0) >= soft_gb
                and info.get("cur_r", 0.0) >= PROFIT_LOCK_MIN_R):
            try:
                if self._lock_confirmation(state):
                    decision, _info = profit_lock_decision(
                        **kwargs, confirmed_against=True)
                    return decision
            except Exception:
                return None
        return None

    def _protective_floor_check(self, state: Mapping[str, Any] | None,
                                px: float, *, hard_math_only: bool = False):
        """Protective floor (owner 2026-12-28 «کف حفاظتی»): stage 0 =
        the pre-TP1 profit lock; stage 1/2 = after TP1/TP2 the floor
        trails the peak so the remaining volume exits on reversal
        evidence BEFORE price returns to the last banked level.
        _dict/None.  Re-entry after any protective exit needs a fresh
        confirmation (see _set_floor_lock / _publish gate).

        ``hard_math_only`` (owner 2026-12-29): pure-math hard-giveback
        path only, for the 5s fast monitor pass (see _profit_lock_check)."""
        if state is None:
            return None
        hits = {str(h[0]).upper() for h in (state.get("hits") or ())
                if isinstance(h, (list, tuple)) and h}
        stage = 2 if "TP2" in hits else 1 if "TP1" in hits else 0
        if stage == 0:
            return self._profit_lock_check(state, px,
                                           hard_math_only=hard_math_only)
        entry = float(state.get("entry") or 0.0)
        if entry <= 0 or float(px or 0.0) <= 0:
            return None
        initial_sl = float(state.get("initial_sl")
                           or state.get("sl") or 0.0)
        if initial_sl <= 0:
            return None
        target = float(state.get("tp2") or 0.0) if stage == 2 \
            else float(state.get("tp1") or 0.0)
        if target <= 0:
            return None
        kwargs = {
            "direction": str(state.get("direction") or "LONG"),
            "entry": entry, "initial_sl": initial_sl,
            "peak_px": float(state.get("peak_px") or entry),
            "px": float(px), "stage": stage, "stage_target": target,
            "strat": str(state.get("strat") or ""),
        }
        decision, info = protective_floor_decision(**kwargs)
        if decision is not None:
            return decision
        if hard_math_only:
            return None  # fast pass: never fetch confirmation evidence
        if info.get("peak_r", 0.0) < info.get("target_r", 0.0):
            return None  # peak never reached the banked level: not armed
        hard_gb, soft_gb = FLOOR_PARAMS.get(
            (str(state.get("strat") or "").upper(), stage),
            FLOOR_PARAMS[("SWING", stage)])
        near_soft = info.get("giveback", 0.0) >= soft_gb
        near_approach = info.get("approach", 0.0) >= FLOOR_APPROACH_FRACTION
        if not (near_soft or near_approach):
            return None
        if info.get("cur_r", 0.0) < PROFIT_LOCK_MIN_R:
            return None
        try:
            if near_soft and self._lock_confirmation(state):
                decision, _info = protective_floor_decision(
                    **kwargs, confirmed_against=True)
                if decision is not None:
                    return decision
            if near_approach and self._lock_confirmation(state, True):
                decision, _info = protective_floor_decision(
                    **kwargs, strong_confirmed=True)
                if decision is not None:
                    return decision
        except Exception:
            return None
        return None

    # ── VIP futures capital-management overlay (owner 2027-01-01) ─────
    # Strict per-position $ caps layered BEHIND the protective floor.
    # Only VIP futures (vip==True && not spot lane).  $15 hard loss
    # closes even before tool SL; $30 profit arms a trailing peak, and
    # a $15 giveback from that peak closes.  The floor has priority.
    def _vip_cap_check(self, state: Mapping[str, Any] | None,
                       px: float) -> dict[str, Any] | None:
        try:
            if state is None or not bool(state.get("vip")):
                return None
            # Spot VIP lane has its own money rules — this overlay is
            # futures-VIP only (owner 2027-01-01).
            lane = str(state.get("lane") or "").lower()
            if lane in ("spot", "spot_hunter", "ignite_spot", "vsms"):
                return None
            if not getattr(self.config, "vip_cap_enabled", True):
                return None
            entry = float(state.get("entry") or 0.0)
            if entry <= 0 or float(px or 0.0) <= 0:
                return None
            # Current unrealized PnL in $ on the full notional.
            from smart_money.position_money import total_pnl as _total_pnl
            _tpd = {str(_l).upper(): float(_px or 0.0)
                    for _l, _px in (state.get("hits") or ())}
            _tot = _total_pnl(
                str(state.get("direction") or "LONG"), float(entry),
                tp1_px=(float(state.get("tp1") or 0.0) if "TP1" in _tpd else None),
                tp2_px=(float(state.get("tp2") or 0.0) if "TP2" in _tpd else None),
                tp3_px=(float(state.get("tp3") or 0.0) if "TP3" in _tpd else None),
                exit_px=float(px),
                position=float(state.get("position_usd") or 100.0),
                leverage=int(state.get("leverage") or 12))
            cur_pnl = float(_tot.get("total_usd") or 0.0)
            loss_cap = float(getattr(self.config, "vip_cap_loss_usd", 15.0) or 15.0)
            profit_cap = float(getattr(self.config, "vip_cap_profit_usd", 30.0) or 30.0)
            giveback = float(getattr(self.config, "vip_cap_giveback_usd", 15.0) or 15.0)
            # Hard loss — immediate, no extra confirmation.
            if cur_pnl <= -abs(loss_cap) - 1e-9:
                return {
                    "reason": "مدیریت سرمایه VIP — حد ضرر ۱۵ دلاری فعال شد",
                    "reason_code": "CLOSED_VIP_CAP_LOSS",
                    "detail_fa": f"ضرر شناور {cur_pnl:+.2f}$ به سقف {loss_cap:.0f}$ رسید — خروج قبل از SL ابزار",
                    "pnl_usd": cur_pnl, "cap": loss_cap,
                }
            # Profit cap — arm at +$30, then trail $15 giveback.
            # We keep the peak in state (durable KV) so a single dip
            # does not re-arm from scratch.
            peak = float(state.get("vip_cap_peak_pnl") or 0.0)
            armed = bool(state.get("vip_cap_armed"))
            if cur_pnl >= profit_cap - 1e-9:
                armed = True
                if cur_pnl > peak:
                    peak = cur_pnl
                    # Persist peak for the next poll tick.
                    try:
                        state["vip_cap_peak_pnl"] = peak  # type: ignore[index]
                        state["vip_cap_armed"] = True  # type: ignore[index]
                    except Exception:
                        pass
                # If already armed, check giveback BEFORE we update peak
                # on this same tick would not trigger — we want the
                # *previous* peak's giveback.
                prev_peak = float(state.get("vip_cap_peak_pnl") or peak)
                if prev_peak >= profit_cap - 1e-9 and cur_pnl <= prev_peak - giveback - 0.01:
                    return {
                        "reason": "مدیریت سرمایه VIP — قفل سود ۳۰ دلاری",
                        "reason_code": "CLOSED_VIP_CAP_PROFIT",
                        "detail_fa": f"سود شناور از پیک {prev_peak:+.2f}$ با {giveback:.0f}$ برگشت به {cur_pnl:+.2f}$ رسید — قفل سود",
                        "pnl_usd": cur_pnl, "peak": prev_peak, "cap": profit_cap,
                    }
            # Keep peak tracking even before arm (so first 30$ -> peak correct)
            if armed and cur_pnl > peak:
                try:
                    state["vip_cap_peak_pnl"] = cur_pnl  # type: ignore[index]
                except Exception:
                    pass
            return None
        except Exception:
            return None

    # ── fresh-confirmation lockout after protective exits ────────────
    def _floor_lock_active(self, base: str, now_ms: int):
        """Active protective-exit lock for ``base`` or None (durable kv,
        survives redeploys).  While active, neither lane may publish a
        new confirmation on the symbol -- same direction or flipped --
        until a FRESH signal arrives after the pause."""
        try:
            rec = self._kv(f"floorlock:{str(base or '').upper()}")
            if isinstance(rec, Mapping) and int(now_ms or 0) < int(
                    rec.get("until_ms") or 0):
                return rec
        except Exception:
            pass
        return None

    def _set_floor_lock(self, base: str, code: str, reason: str,
                        now_ms: int) -> None:
        try:
            self._kv_set(f"floorlock:{str(base or '').upper()}", {
                "until_ms": int(now_ms or 0) + FLOOR_REENTRY_LOCK_MS,
                "code": str(code or ""), "reason": str(reason or ""),
                "set_at_ms": int(now_ms or 0)})
        except Exception:
            pass

    def _flow_fade_emergency(self, state: Mapping[str, Any] | None, px: float,
                             *, severe_only: bool = False):
        """Owner 2026-12-26 STRICT exit law (replaces the old 50%/40%
        flow-fade auto-exit -- owner: «با یک کندل قرمز یا خرید کمتر از
        ۵۰٪ خارج نشو»): a flow-only emergency exit now needs ALL of ---

        1. price AT an important supply/demand extreme (zone edge),
        2. a confirmed STRUCTURE change (closed reversal candle in the
           confirmed-structure sense), and
        3. ~70% OPPOSING real flow with adequate depth/volume behind it.

        ``severe_only`` is kept for signature compatibility (post-TP the
        S9 warning stands; emergencies use the same strict law).
        """
        if state is None:
            return None
        direction = str(state.get("direction") or "LONG").upper()
        snap = self._flow_fade_snapshot(state)
        if snap is None:
            return None
        buy_share = snap["buy_share"]
        opposing = (1.0 - buy_share) if direction == "LONG" else buy_share
        if opposing < self.EMERGENCY_OPPOSING_SHARE:
            return None
        # Leg 1+3b on THIS path too: important zone extreme + adequate
        # real depth -- 70% flow alone still never closes.
        dist_ft, _ = self._zone_edge_ft(state, float(px or 0.0))
        if dist_ft > 0.01:
            return None
        if not self._strict_depth_ok(state, float(px or 0.0)):
            return None
        detail = (
            "تغییر ساختار تأییدشده در زون مهم (فروش غالب)"
            if direction == "LONG" else
            "تغییر ساختار تأییدشده در زون مهم (خرید غالب)")
        return {"reason": "FLOW_FADE", "buy_share": buy_share,
                "detail_fa": detail}

    def _zone_edge_ft(self, state: Mapping[str, Any],
                      px: float) -> tuple[float, float]:
        """Distance to the opposing important-zone edge as a fraction of
        price (supply above a LONG / demand below a SHORT); ``(inf, inf)``
        when the state carries no usable zone geometry."""
        direction = str(state.get("direction") or "LONG").upper()
        px = float(px or 0.0)
        if px <= 0:
            return float("inf"), float("inf")
        zt = float(state.get("zone_top") or 0.0)
        zb = float(state.get("zone_bottom") or 0.0)
        albrox = state.get("albrox") if isinstance(state.get("albrox"), Mapping) else {}
        if zt <= 0 and isinstance(albrox, Mapping):
            zt = float(albrox.get("zone_top") or 0.0)
        if zb <= 0 and isinstance(albrox, Mapping):
            zb = float(albrox.get("zone_bottom") or 0.0)
        if direction == "LONG":
            edge = zt
            return ((edge - px) / px if edge > 0 else float("inf")), \
                ((px - zb) / px if zb > 0 else float("inf"))
        edge = zb
        return ((px - edge) / px if edge > 0 else float("inf")), \
            ((zt - px) / px if zt > 0 else float("inf"))

    def _strict_depth_ok(self, state: Mapping[str, Any], px: float) -> bool:
        """Adequate REAL depth behind the opposing side (owner: «عمق کافی
        پشت آن باید باشد»).  Reads the venue fallback book both sides
        must carry real notional within ±5% (>= $500); any unreadable
        book NEVER confirms an exit."""
        symbol = str(state.get("symbol") or "")
        try:
            from data.venue_fallback import fallback_depth_book
            book = fallback_depth_book(symbol, futures=True, limit=100) or {}
        except Exception:
            return False
        bands = _depth_bands(book, float(px or 0.0))
        bid = float(bands.get("bid_5pct") or 0.0)
        ask = float(bands.get("ask_5pct") or 0.0)
        return bid >= DEPTH_MIN_BID_USD and ask >= DEPTH_MIN_ASK_USD

    def _strict_emergency(self, state: Mapping[str, Any], px: float, *,
                          rev: Mapping[str, Any] | None = None):
        """Owner 2026-12-26 STRICT emergency exit law.  ALL legs required:

        1. price at an important supply/demand extreme (within 1% of the
           opposing zone edge);
        2. a CONFIRMED structure change -- either a closed reversal
           candle (``rev``) or a fresh 5m net showing >=70% opposing
           real flow (structure+flow confirmation pair);
        3. ~70% OPPOSING real flow with adequate depth behind it
           (real 5m net split + readable book >= $500 a side).

        Returns the close-detail dict (reason REVERSAL, or FLOW_FADE
        when triggered by flow alone) or None.
        """
        direction = str(state.get("direction") or "LONG").upper()
        entry = float(state.get("entry") or 0.0)
        px = float(px or 0.0)
        if entry <= 0 or px <= 0:
            return None
        in_profit = (px > entry) if direction == "LONG" else (px < entry)
        if not in_profit:
            return None
        # Leg 1: important zone extreme (within 1% of the edge).
        dist_ft, _ = self._zone_edge_ft(state, px)
        at_extreme = dist_ft <= 0.01
        # Leg 3 (flow): real 5m net, >=70% opposing.
        symbol = str(state.get("symbol") or "")
        try:
            from smart_money.completed_volume import buy_sell_net
            net = buy_sell_net(symbol, interval="5m", futures=True) or {}
        except Exception:
            net = {}
        buy_share = float(net.get("buy_share") or 0.0) \
            if net.get("source") else None
        opposing = None
        if buy_share is not None:
            opposing = (1.0 - buy_share) if direction == "LONG" else buy_share
        flow_ok = opposing is not None and opposing >= self.EMERGENCY_OPPOSING_SHARE
        # Leg 2: confirmed structure change.
        structure_ok = rev is not None or flow_ok
        if not (at_extreme and structure_ok and flow_ok):
            return None
        # Leg 3b: adequate real depth behind the opposing book.
        if not self._strict_depth_ok(state, px):
            return None
        kind_fa = ("زون عرضه" if direction == "LONG" else "زون تقاضا")
        opp_fa = ("فروش" if direction == "LONG" else "خرید")
        pct = int(round(opposing * 100.0))
        result = {
            "reason": "REVERSAL" if rev is not None else "FLOW_FADE",
            "buy_share": buy_share,
            "detail_fa": (
                f"تغییر ساختار تأییدشده در {kind_fa} با {pct}٪ {opp_fa} غالب"),
        }
        return result

    def _sell_warning_check(self, state, px: float):
        """S9: post-TP1/TP2 opposing-dominance warning (never closes)."""
        try:
            from smart_money.sell_warning import evaluate_sell_warning
        except Exception:
            return None
        snap = self._flow_fade_snapshot(state)
        if snap is None:
            return None
        direction = str(state.get("direction") or "LONG").upper()
        entry = float(state.get("entry") or 0.0)
        if entry <= 0:
            return None
        in_profit = (float(px) > entry) if direction == "LONG" else (float(px) < entry)
        if not in_profit:
            return None
        return evaluate_sell_warning(
            direction, state.get("hits") or (),
            buy_usd=snap["buy_usd"], sell_usd=snap["sell_usd"])

    def _reversal_emergency(self, state, now_ms: int, px: float):
        """Closed-candle reversal pattern on the monitor timeframe.

        Same engine as the wallet pipeline (``detect_reversal_candle`` on
        the ALBROX-side monitor frames).  Only fires while in profit.
        """
        symbol = str(state.get("symbol") or "")
        direction = str(state.get("direction") or "LONG").upper()
        try:
            from smart_money.albrox import detect_reversal_candle
        except Exception:
            return None
        ladder = (state.get("albrox") if isinstance(state.get("albrox"), Mapping) else {})
        ladder = ladder.get("ladder") if isinstance(ladder, Mapping) else None
        mon_tf = "15m"
        if isinstance(ladder, Mapping):
            mon_tf = str(ladder.get("reversal_monitor_tf") or "15m").lower()
        try:
            frame = self._monitor_frame(symbol, mon_tf, 34)
        except Exception:
            return None
        if frame is None:
            return None
        entry = float(state.get("entry") or 0.0)
        in_profit = (float(px) > entry) if direction == "LONG" else (float(px) < entry)
        if not in_profit:
            return None
        # Owner 2026-12-26 STRICT exit law: a single reversal candle is
        # NOT an exit (owner: «با یک کندل قرمز خارج نشو»).  The candle
        # pattern is only one of three legs; the other two (important
        # zone extreme + ~70% opposing real flow with adequate depth)
        # must confirm BEFORE any emergency exit fires (see
        # ``_strict_emergency``).
        tp1 = float(state.get("tp1") or 0.0)
        sl = float(state.get("sl") or 0.0)
        try:
            opened = int(state.get("opened_at_ms") or 0)
            rev = detect_reversal_candle(
                frame, direction,
                after_ms=max(opened, 0),
                now_ms=now_ms,
                timeframe=mon_tf,
                tp1=tp1,
                current_sl=sl)
        except Exception:
            return None
        if rev is None:
            return None
        strict = self._strict_emergency(state, float(px), rev=rev)
        if strict is None:
            return None
        strict["pattern"] = str(rev.get("pattern") or "")
        strict["pattern_fa"] = str(rev.get("pattern_fa") or "")
        strict["monitor_tf"] = str(rev.get("monitor_tf") or mon_tf)
        return strict

    def _zone_exit_check(self, state, px: float):
        """Owner 2026-12-25 zone exit: a LONG that reaches the major supply
        zone while the just-closed 5m net is sell-dominant exits THERE
        (mirror: SHORT into demand with buy dominance).  After the close
        the flip/product side needs a FRESH confirmation -- the hit
        engine removes the position from the open index, so the scorer
        and ignite lanes may only open again on a new signal.  Returns a
        close-detail dict or None.  Real net only (buy_sell_net pure
        chain); no data -> no exit, never a guessed dominance.
        """
        direction = str(state.get("direction") or "LONG").upper()
        entry = float(state.get("entry") or 0.0)
        px = float(px or 0.0)
        if entry <= 0 or px <= 0:
            return None
        symbol = str(state.get("symbol") or "")
        try:
            from smart_money.completed_volume import buy_sell_net
            net = buy_sell_net(symbol, interval="5m", futures=True)
        except Exception:
            net = None
        if not net or (float(net.get("buy_usd") or 0.0)
                       + float(net.get("sell_usd") or 0.0)) <= 0:
            return None
        buy_share = float(net.get("buy_share") or 0.5)
        # Owner 2026-12-26 STRICT exit law applies here too: at the
        # important zone extreme AND ~70% OPPOSING real flow AND
        # adequate readable depth -- a mere dominance (buy share <=40%)
        # no longer closes the position.
        if direction == "LONG":
            if px <= entry:
                return None
            supply = (float(state.get("zone_resistance") or 0.0)
                      or float(state.get("zone_top") or 0.0))
            if supply <= 0 or px < supply * 0.99:
                return None
            opposing = 1.0 - buy_share
            if opposing < self.EMERGENCY_OPPOSING_SHARE:
                return None
            if not self._strict_depth_ok(state, px):
                return None
            return {
                "reason_code": "CLOSED_ZONE_EXIT",
                "detail_fa": (f"نزدیک زون عرضه {supply:.6g} + خالص فروش "
                              f"غالب ۵ دقیقه (سهم خرید {buy_share * 100:.0f}٪)"),
            }
        if direction == "SHORT":
            if px >= entry:
                return None
            demand = (float(state.get("zone_support") or 0.0)
                      or float(state.get("zone_bottom") or 0.0))
            if demand <= 0 or px > demand * 1.01:
                return None
            opposing = buy_share
            if opposing < self.EMERGENCY_OPPOSING_SHARE:
                return None
            if not self._strict_depth_ok(state, px):
                return None
            return {
                "reason_code": "CLOSED_ZONE_EXIT",
                "detail_fa": (f"نزدیک زون تقاضا {demand:.6g} + خالص خرید "
                              f"غالب ۵ دقیقه (سهم خرید {buy_share * 100:.0f}٪)"),
            }
        return None

    def _emergency_exit_check(self, state, px: float, now_ms: int, *,
                             tp1_hit: bool, severe_flow: bool = False):
        """Whole evaluation — returns a dict or None.

        Owner 2026-12-26 STRICT emergency exit law: EVERY emergency leg
        (flow fade / reversal candle) is validated by the three-leg
        rule -- important zone extreme + confirmed structure change +
        ~70% opposing real flow with adequate depth.  A single red
        candle or a marginal (<70%) flow fade NEVER closes.
        """
        direction = str(state.get("direction") or "LONG").upper()
        entry = float(state.get("entry") or 0.0)
        if entry <= 0:
            return None
        in_profit = (float(px) > entry) if direction == "LONG" else (float(px) < entry)
        if not in_profit:
            return None
        # Calibration 2026-12-27: before TP1, the triple-confirmed 1m flow
        # exit (book + executed trades + volume surge, all against us on
        # the last completed candle) closes the FULL position at whatever
        # positive profit exists — ahead of a likely stop-hunt.
        em = None
        kind = "flow"
        if not tp1_hit:
            try:
                em = self._flow_exit_check(state, float(px))
            except Exception:
                em = None
            if em is not None:
                kind = "flowexit"
        if em is None:
            em = self._flow_fade_emergency(state, float(px),
                                           severe_only=bool(severe_flow))
            kind = "flow"
        if em is None:
            # Reversal-candle leg: fetch the pattern, then let the strict
            # three-leg rule decide (zone + opposing flow + depth).
            symbol = str(state.get("symbol") or "")
            try:
                from smart_money.albrox import detect_reversal_candle
            except Exception:
                detect_reversal_candle = None
            rev = None
            if detect_reversal_candle is not None:
                ladder = (
                    state.get("albrox")
                    if isinstance(state.get("albrox"), Mapping) else {})
                ladder = ladder.get("ladder") if isinstance(ladder, Mapping) else None
                mon_tf = "15m"
                if isinstance(ladder, Mapping):
                    mon_tf = str(ladder.get("reversal_monitor_tf") or "15m").lower()
                try:
                    frame = self._monitor_frame(symbol, mon_tf, 34)
                except Exception:
                    frame = None
                if frame is not None:
                    try:
                        rev = detect_reversal_candle(
                            frame, direction,
                            after_ms=max(int(state.get("opened_at_ms") or 0), 0),
                            now_ms=now_ms, timeframe=mon_tf,
                            tp1=float(state.get("tp1") or 0.0),
                            current_sl=float(state.get("sl") or 0.0))
                    except Exception:
                        rev = None
            em = self._strict_emergency(state, float(px), rev=rev)
            kind = "reversal"
        if em is None:
            return None
        win = bool(tp1_hit)
        return {
            **em, "kind": kind, "win": win,
            "reason_code": ("CLOSED_WIN_EMERGENCY" if win else "CLOSED_EMERGENCY"),
        }

    def _hit_card_fa(self, state: Mapping[str, Any], label: str, price: float,
                     *, final: bool = False,
                     just_hit_count: int | None = None,
                     now_ms: int = 0) -> str:
        direction_fa = "لانگ" if state.get("direction") == "LONG" else "شورت"
        direction = str(state.get("direction") or "LONG")
        hits = list(state.get("hits") or ())
        count = just_hit_count if just_hit_count is not None else len(hits)
        status = str(state.get("status") or "")
        if not final:
            icon = "✅"
        else:
            icon = {
                "CLOSED_TP3": "🏁",
                "CLOSED_WIN_TRAIL": "🏁",
                "CLOSED_WIN_TRAIL_TP2": "🏁",
                "CLOSED_WIN_EMERGENCY": "🚨",
                "CLOSED_EMERGENCY": "🚨",
                "CLOSED_ZONE_EXIT": "🧱",
                "CLOSED_SL": "🛑",
            }.get(status, "🏁")
        lines = [
            f"{icon} <b>{label} · {state.get('symbol')} ({direction_fa})</b>",
            f"⚡️ <b>قیمت لایو:</b> <code>{float(price):.6g}</code>",
            f"🎯 <b>وضعیت:</b> {count} هدف خورده · "
            f"حد ضرر فعلی <code>{float(state.get('sl') or 0.0):.6g}</code>",
        ]
        # Owner 2026-12-26: position age on EVERY hit/final card.
        _opened_ms = int(state.get("opened_at_ms") or 0)
        if _opened_ms > 0:
            lines.append(
                f"⏱ <b>مدت پوزیشن:</b> "
                f"{duration_fa(int(now_ms or time.time() * 1000) - _opened_ms)}")
        # Money-management lines (owner 2026-12-22 + 2026-12-24): $1,000
        # cross · $100 entry (10%) · buy 60% live / 40% safe · exit
        # 60/20/20 across TP1/TP2/TP3 · $/% PnL.
        try:
            entry = float(state.get("entry") or 0.0)
            if not final:
                # Hit card: the leg that closes at the just-hit TP (60% / 20% / 20%).
                tp_idx = 1
                import re as _re
                m = _re.search(r"TP([123])", str(label or ""), _re.IGNORECASE)
                if m:
                    tp_idx = int(m.group(1))
                lines.append(position_money.hit_money_line(
                    direction=direction, entry=entry,
                    price=float(price or 0.0), tp_index=tp_idx,
                    leverage=int(state.get("leverage") or 20)))
            else:
                tp1_px = tp2_px = tp3_px = 0.0
                for lbl, px_ in hits:
                    key = str(lbl or "").upper()
                    if key == "TP1":
                        tp1_px = float(px_ or 0.0)
                    elif key == "TP2":
                        tp2_px = float(px_ or 0.0)
                    elif key == "TP3":
                        tp3_px = float(px_ or 0.0)
                lines.extend(position_money.close_money_lines(
                    direction, entry,
                    tp1_px=tp1_px if tp1_px > 0 else None,
                    tp2_px=tp2_px if tp2_px > 0 else None,
                    tp3_px=tp3_px if tp3_px > 0 else None,
                    tp1_hit=tp1_px > 0,
                    exit_px=float(price or 0.0), reason=status,
                    leverage=int(state.get("leverage") or 20)))
        except Exception:
            pass
        lines.append(f"🆔 <code>{state.get('code')}</code>")
        return bold_line_labels("\n".join(lines))

    # ── win-rate (results) channel cards (owner 2026-12-26) ──────────
    # Original ALBROX format (bot/messages_v7 send_tp1_event / final card):
    # 🎯 TP HIT / نتیجه نهایی with per-leg calculations, margin × leverage.
    def _results_chat(self) -> str:
        return str(self.results_chat_id
                   or getattr(self.results_publisher, "chat_id", "") or "")

    def _setup_label_fa(self, state: Mapping[str, Any]) -> str:
        if str(state.get("lane") or "") == "ignite_vsm":
            _lbl = "Ignite VSM · تایید حجم تکمیل‌شده"
        else:
            _lbl = "VSM · جریان سفارشات فیوچرز"
        if state.get("vip"):
            _lbl += " · پوزیشن VIP VSM"
        return _lbl

    def _main_code_line(self, state: Mapping[str, Any]) -> str:
        code = str(state.get("code") or "")
        main_mid = int(state.get("text_msg_id") or state.get("root_id") or 0)
        # Owner 2026-12-27: the confirmation card lives in the chat
        # stored AT TRACK TIME for THIS position -- never assume the
        # current publisher chat (ignite lanes publish elsewhere).
        main_chat = str(state.get("chat_id")
                        or getattr(self.publisher, "chat_id", "") or "")
        link = _result_link(main_chat, main_mid) if main_mid > 0 else ""
        if link:
            return f'<a href="{link}">🆔 <code>{code}</code></a>'
        return f"🆔 <code>{code}</code>"

    def _winrate_timing_lines(self, state: Mapping[str, Any],
                              now_ms: int) -> list[str]:
        rows = ["⏰️ <b>زمان‌ها — ایران</b>"]
        opened = int(state.get("opened_at_ms") or 0)
        if opened > 0:
            rows.append(f"• تایید سیگنال: <b>{_tehran(opened)}</b>")
            rows.append(
                f"• مدت پوزیشن: <b>{duration_fa(int(now_ms) - opened)}</b>")
        rows.append(f"• این رویداد: <b>{_tehran(int(now_ms))}</b>")
        return rows

    def _winrate_hit_card_fa(self, state: Mapping[str, Any], tp_label: str,
                             price: float, now_ms: int) -> str:
        direction = str(state.get("direction") or "")
        sign = 1.0 if direction == "LONG" else -1.0
        entry = float(state.get("entry") or 0.0)
        lev = int(state.get("leverage") or 20)
        pos = float(state.get("position_usd")
                    or position_money.POSITION_USD)
        idx = {"TP1": 0, "TP2": 1, "TP3": 2}.get(
            str(tp_label or "").upper(), 0)
        targets = [float(state.get(k) or 0.0)
                   for k in ("tp1", "tp2", "tp3")]
        plan = position_money.exit_plan(
            direction, entry, targets, position=pos, leverage=lev)
        row = plan[idx] if idx < len(plan) else {}
        leg_pct = float(row.get("leg_pct")
                        or position_money.exit_leg_pct(idx))
        leg_pnl = float(row.get("pnl_usd") or 0.0)
        _leg_px = targets[idx] if idx < len(targets) and targets[idx] > 0 \
            else float(price or 0.0)
        move_pct = (sign * (_leg_px - entry) / entry * 100.0
                    if entry > 0 else 0.0)
        lines = [
            f"🎯 <b>{tp_label} HIT</b>   {self._main_code_line(state)}",
            "",
            f"🏷 <b>{self._setup_label_fa(state)}</b>",
            "",
            f"🏦 <b>{state.get('symbol')}</b> • {direction}",
            "",
            "━━━━━━━━━━━━━━━━━━",
            *self._winrate_timing_lines(state, now_ms),
            "━━━━━━━━━━━━━━━━━━",
            f"🔰 Entry: <b>{_pfmt(entry)}</b>",
            f"⭕️ First Stop: <b>{_pfmt(state.get('initial_sl') or state.get('sl'))}</b>",
            f"📈 Live Price: <b>{_pfmt(price)}</b>",
            "━━━━━━━━━━━━━━━━━━",
            "📊 <b>جزئیات این پله</b>",
            "",
            f"• حجم بسته‌شده: <b>{leg_pct:.0f}%</b>",
            "",
            f"• حرکت قیمت: <b>{move_pct:+.2f}%</b>",
            "",
            f"• سود پله: <b>${leg_pnl:+.2f}</b>",
            "",
            f"• بازده پله با اهرم: <b>{move_pct * lev:+.2f}%</b>",
            "",
            f"• اثر بر کل مارجین: <b>{(leg_pnl / pos * 100.0 if pos > 0 else 0.0):+.2f}%</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"💼 مارجین: <b>${pos:,.2f}</b>    ⚙️ اهرم: <b>{lev}x</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"🔒 Trailing SL جدید: <b>{_pfmt(state.get('sl'))}</b>",
            "━━━━━━━━━━━━━━━━━━",
            "📌 <b>VIVAMON-Labs-Pro</b>",
        ]
        return bold_line_labels("\n".join(lines))

    def _winrate_final_card_fa(self, state: Mapping[str, Any], reason: str,
                               price: float, now_ms: int) -> str:
        direction = str(state.get("direction") or "")
        sign = 1.0 if direction == "LONG" else -1.0
        entry = float(state.get("entry") or 0.0)
        lev = int(state.get("leverage") or 20)
        pos = float(state.get("position_usd")
                    or position_money.POSITION_USD)
        price = float(price or 0.0)
        hits = [str(h[0]) for h in (state.get("hits") or ()) if h]
        # Legs realize AT their TP levels (original win-rate semantics),
        # not at the live price of the detection cycle.
        tp_pxs: dict[str, float] = {}
        for _lbl, _px in (state.get("hits") or ()):
            _k = str(_lbl).upper()
            _tv = float(state.get(_k.lower()) or 0.0)
            tp_pxs[_k] = _tv if _tv > 0 else float(_px or 0.0)
        total = position_money.total_pnl(
            direction, entry,
            tp1_px=tp_pxs.get("TP1") or None,
            tp2_px=tp_pxs.get("TP2") or None,
            tp3_px=tp_pxs.get("TP3") or None,
            exit_px=price, position=pos, leverage=lev)
        _win_reasons = {"CLOSED_TP3", "CLOSED_WIN_TRAIL",
                        "CLOSED_WIN_TRAIL_TP2", "CLOSED_WIN_EMERGENCY"}
        win = bool(float(total.get("total_usd") or 0.0) > 0
                   or "TP1" in hits
                   or str(reason or "").upper() in _win_reasons)
        emoji = "✅" if win else "❌"
        result_fa = "برد ✅" if win else "باخت ❌"
        if "TP1" in hits:
            stop_line = f"🔒 استاپ تریلینگ: <b>{_pfmt(state.get('sl'))}</b>"
        else:
            stop_line = (f"⭕️ استاپ ابتدایی: "
                         f"<b>{_pfmt(state.get('initial_sl') or state.get('sl'))}</b>")
        price_ret = (sign * (price - entry) / entry * 100.0
                     if entry > 0 else 0.0)
        parts: list[str] = []
        for _leg in total.get("legs") or ():
            parts.append(
                f"TP{int(_leg['index']) + 1} <b>${float(_leg['pnl']):+.2f}</b>")
        if float(total.get("safe_usd") or 0.0) > 0 and total.get("legs"):
            parts.append(
                f"باقی‌مانده <b>${float(total.get('safe_leg_pnl') or 0.0):+.2f}</b>")
        lines = [
            f"{emoji} <b>نتیجه نهایی پوزیشن</b>   {self._main_code_line(state)}",
            "",
            f"🏷 <b>{self._setup_label_fa(state)}</b>",
            "",
            f"🏦 <b>{state.get('symbol')}</b> • {direction}",
            "",
            "━━━━━━━━━━━━━━━━━━",
            *self._winrate_timing_lines(state, now_ms),
            "━━━━━━━━━━━━━━━━━━",
            f"🔰 ورود: <b>{_pfmt(entry)}</b>",
            stop_line,
            f"📈 قیمت زنده/خروج: <b>{_pfmt(price)}</b>",
            f"🏁 TPهای زده‌شده: <b>{len(hits)}/3</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"📌 نوع خروج: <b>{position_money.reason_fa(str(reason or ''))}</b>",
            "",
            f"• سود/ضرر نهایی: <b>${float(total.get('total_usd') or 0.0):+.2f}</b>",
            "",
            f"• بازده قیمت: <b>{price_ret:+.2f}%</b>",
            "",
            f"• اثر نهایی بر کل مارجین: <b>{float(total.get('total_pct') or 0.0):+.2f}%</b>",
        ]
        if parts:
            lines += ["", "▪️ " + " · ".join(parts)]
        lines += [
            "━━━━━━━━━━━━━━━━━━",
            f"📍 نتیجه: <b>{result_fa}</b>",
            "━━━━━━━━━━━━━━━━━━",
            "📌 <b>VIVAMON-Labs-Pro</b>",
        ]
        return bold_line_labels("\n".join(lines))

    def _send_photo_to(self, publisher: Any, png: bytes, caption: str,
                       *, reply_to: int = 0) -> int:
        try:
            send_chart = getattr(publisher, "send_chart", None)
            if callable(send_chart) and int(reply_to or 0) > 0:
                return int(send_chart(
                    png, caption, reply_to_message_id=int(reply_to)) or 0)
            if hasattr(publisher, "send_photo"):
                return int(publisher.send_photo(
                    png, caption,
                    reply_to_message_id=int(reply_to or 0)) or 0)
        except Exception:
            logger.warning("flow_photo_send_failed", exc_info=True)
        return 0

    def _mark_main_confirm(self, state: dict[str, Any], tp_label: str,
                           results_mid: int, *, final: bool = False,
                           photo_mid: int = 0) -> None:
        """Edit the main-channel confirmation card: fired TP numbers become
        links to their win-rate receipts (+ 🔗 result line).  Best-effort —
        a purge/age failure simply leaves the card untouched."""
        try:
            text = str(state.get("confirm_text") or "")
            mid = int(state.get("text_msg_id") or 0)
            if not text or mid <= 0:
                return
            # Owner 2026-12-28 link audit: Telegram message ids are
            # per-chat -- editing through a publisher bound to ANOTHER
            # chat could rewrite an unrelated message that happens to
            # share the id.  Only edit when the publisher provably
            # serves this position's own confirmation chat.
            _state_chat = str(state.get("chat_id") or "")
            _pub_chat = str(getattr(self.publisher, "chat_id", "") or "")
            if _state_chat and _pub_chat and _state_chat != _pub_chat:
                logger.warning(
                    "flow_main_card_mark_skipped_wrong_chat code=%s",
                    state.get("code"))
                return
            edit = getattr(self.publisher, "edit_text", None)
            if not callable(edit):
                return
            chat = self._results_chat()
            url = _result_link(chat, int(results_mid or 0))
            code = str(state.get("code") or "")
            new_text = text
            if final:
                dests: list[str] = []
                plink = _result_link(chat, int(photo_mid or 0)) if photo_mid else ""
                if plink:
                    dests.append(f'<a href="{plink}">چارت نهایی {code}</a>')
                if url:
                    dests.append(f'<a href="{url}">پیام نتیجه {code}</a>')
                line = ("🔗 نتیجه نهایی: " + " • ".join(dests) if dests
                        else f"🔗 نتیجه نهایی: {code}")
                new_text = _apply_result_line(new_text, line)
            else:
                tpv = float(state.get(str(tp_label or "").lower()) or 0.0)
                _label_l = str(tp_label or "").lower()
                _avoid = [state.get("entry"), state.get("sl")]
                for _other_lbl in ("tp1", "tp2", "tp3"):
                    if _other_lbl != _label_l:
                        _avoid.append(state.get(_other_lbl))
                new_text = _apply_tp_link(new_text, tpv, url, avoid=_avoid)
                line = (f'🔗 آخرین نتیجه: <a href="{url}">{tp_label} HIT</a>'
                        if url else f"🔗 آخرین نتیجه: {tp_label} HIT")
                new_text = _apply_result_line(new_text, line)
            if new_text != text and edit(mid, new_text):
                state["confirm_text"] = new_text
        except Exception:
            logger.warning("flow_main_card_mark_failed code=%s",
                           state.get("code"), exc_info=True)

    def _check_open_signals(self, prices: Mapping[str, float],
                            now_ms: int, *, hard_only: bool = False) -> int:
        """Evaluate tracked signals against live prices; emit TP/SL hits as
        domino replies (each hit replies to the previous message) and the
        final result chart replies to the last hit before it.

        Reliability contract (audit finding 2026-12-19): a hit is REMEMBERED
        only after Telegram accepted its domino card. A failed send retries
        next cycle instead of silently losing the alert; every crossed TP in
        a cycle posts its own card (no one-hit-per-cycle stall).

        ``hard_only`` (owner stop law 2026-12-29): the fast monitor pass
        runs TP/SL hard levels ONLY on fresh prices -- the soft evidence
        block (sell-warning / scalp time-stop / protective floor / zone
        exit / flow-fade emergency, all of which fetch klines+depth)
        stays on the 120s scan cadence so the 5s slice stays cheap.
        """
        sent = 0
        index = [c for c in (self._kv("pos_index", []) or []) if c]
        for code in index:
            state = self._kv(f"pos:{code}")
            if not isinstance(state, Mapping):
                continue
            if str(state.get("status") or "") != "OPEN":
                continue
            # Unique-ID quarantine (owner 2026-12-29): the stored
            # state MUST be the position this code was minted for.
            # Any mismatch (a legacy overwritten/poisoned binding)
            # stops ALL sends under this code -- finals and domino
            # replies may never fire into another symbol's thread.
            _scode = str(state.get("code") or "")
            if _scode and _scode != str(code):
                logger.error(
                    "flow_pos_code_mismatch code=%s state_code=%s symbol=%s",
                    code, _scode, state.get("symbol"))
                continue
            _ssym = str(state.get("symbol") or "").upper()
            _sbase = _ssym[:-4] if _ssym.endswith("USDT") else _ssym
            _base_u = str(state.get("base") or "").upper()
            if _sbase and _base_u and _sbase != _base_u:
                logger.error(
                    "flow_pos_symbol_mismatch code=%s symbol=%s base=%s",
                    code, state.get("symbol"), state.get("base"))
                continue
            base = str(state.get("base") or "")
            px = float(prices.get(base) or 0.0)
            if px <= 0:
                continue
            direction = str(state.get("direction") or "")
            long_side = direction == "LONG"
            entry = float(state.get("entry") or 0.0)
            sl = float(state.get("sl") or 0.0)
            levels = [("TP1", float(state.get("tp1") or 0.0)),
                      ("TP2", float(state.get("tp2") or 0.0)),
                      ("TP3", float(state.get("tp3") or 0.0))]
            new_state = dict(state)
            new_state["hits"] = list(state.get("hits") or ())
            known = {h[0] for h in new_state["hits"]}
            # Peak favorable excursion (owner 2026-12-28 profit lock):
            # persisted every cycle so the lock knows the best price the
            # trade ever reached, even across restarts.
            _peak = float(new_state.get("peak_px") or 0.0)
            if _peak <= 0:
                _peak = entry
            if (long_side and px > _peak) or (not long_side and px < _peak):
                _peak = float(px)
            new_state["peak_px"] = _peak
            close_price = 0.0
            close_reason = ""
            for label, level in levels:
                if level <= 0 or label in known:
                    continue
                crossed = (px >= level) if long_side else (px <= level)
                if not crossed:
                    continue
                # trailing per MM rules (ALBROX ladder): after TP1 the stop
                # rides to just above entry (+0.20% buffer), after TP2 it
                # rides to TP1 — visible on the hit card.
                attempt = dict(new_state)
                attempt["hits"] = list(new_state["hits"])
                if label == "TP1" and entry > 0:
                    attempt["sl"] = position_money.be_gap_sl(
                        entry, direction)
                elif label == "TP2":
                    tp1 = float(state.get("tp1") or 0.0)
                    if tp1 > 0:
                        attempt["sl"] = tp1
                final = (label == "TP3")
                card = self._hit_card_fa(
                    attempt, f"🎯 هدف {label}", float(px), final=final,
                    just_hit_count=len(attempt["hits"]) + 1,
                    now_ms=int(now_ms))
                # Owner 2026-12-26: TP receipts go to the win-rate channel
                # (original ALBROX format); the main confirmation card gets
                # its fired TP number linked.  TP3 is delivered by the final
                # block below (no duplicate hit card in the new path).
                skip_hit_send = bool(
                    final and self.results_publisher is not None)
                msg_id = 0
                delivered_main = False
                if skip_hit_send:
                    msg_id = 1
                elif self.results_publisher is not None:
                    try:
                        _res_card = self._winrate_hit_card_fa(
                            attempt, label, float(px), int(now_ms))
                        msg_id = int(self.results_publisher.send(_res_card) or 0)
                    except Exception:
                        logger.warning(
                            "flow_winrate_hit_send_failed code=%s label=%s",
                            code, label, exc_info=True)
                        msg_id = 0
                    if msg_id > 0:
                        attempt["results_last_mid"] = msg_id
                if msg_id <= 0 and not skip_hit_send:
                    try:
                        reply_to = int(attempt.get("last_msg_id") or 0)
                        _pub_st = self._pub_for_state(attempt)
                        if reply_to > 0:
                            msg_id = int(_pub_st.send(
                                card, reply_to_message_id=reply_to) or 0)
                        if msg_id <= 0:
                            msg_id = int(_pub_st.send(card) or 0)
                        delivered_main = msg_id > 0
                    except Exception:
                        logger.warning("flow_hit_send_failed code=%s label=%s",
                                       code, label, exc_info=True)
                        break  # nothing remembered — retry next cycle
                if msg_id <= 0:
                    break
                attempt["hits"].append((label, float(px)))
                if delivered_main:
                    attempt["last_msg_id"] = msg_id
                elif not skip_hit_send:
                    self._mark_main_confirm(attempt, label, int(msg_id))
                new_state = attempt
                known.add(label)
                sent += 1
                if final:
                    close_price = float(px)
                    close_reason = "CLOSED_TP3"
            if not close_reason and sl > 0:
                stopped = (px <= sl) if long_side else (px >= sl)
                if stopped:
                    # Owner 2026-12-31: exit at the *level* (real stop/
                    # trailing), not the delayed tick beyond it — pnL
                    # must reflect the stop price, not the slippage bar.
                    close_price = float(sl)
                    if "TP1" in known:
                        if "TP2" in known:
                            close_reason = "CLOSED_WIN_TRAIL_TP2"
                        else:
                            close_reason = "CLOSED_WIN_TRAIL"
                    else:
                        close_reason = "CLOSED_SL"
                        # Initial stop-out must use the frozen initial
                        # level (before trailing overwrote sl)
                        try:
                            init_sl = float(state.get("initial_sl") or sl)
                            if init_sl > 0:
                                close_price = float(init_sl)
                        except Exception:
                            pass
            # Emergency exit only fires on a clean cycle (no TP hit this
            # cycle) — the TP hit card carries its own money line and the
            # domino chain must not double up.  The fast hard-level
            # monitor pass (hard_only) skips the FETCHING soft block
            # below, but (owner 2026-12-29 audit) the pure-math exits --
            # scalp time-stop + hard profit-lock/floor giveback -- now
            # run there too: they need no klines/depth, and waiting up
            # to 120s for the scan meant deep givebacks completed back
            # below entry before the lock ever saw them (round-trip
            # losses despite a profitable peak).
            close_detail = None
            position_hits = len(new_state["hits"]) - len(state.get("hits") or ())
            if not close_reason and position_hits == 0 and hard_only:
                try:
                    close_detail = self._scalp_time_stop_check(
                        new_state, float(px), int(now_ms))
                except Exception:
                    close_detail = None
                if close_detail is None:
                    try:
                        close_detail = self._protective_floor_check(
                            new_state, float(px), hard_math_only=True)
                    except Exception:
                        close_detail = None
                if close_detail is not None:
                    # For protective-floor / time-stop exits the engine
                    # already computed the theoretical exit level; keep
                    # px for now but cap slippage for stop-like closes
                    # to the actual floor/trigger level when available.
                    _theo = close_detail.get("exit_px") or close_detail.get("sl") or close_detail.get("floor_px")
                    close_price = float(_theo) if _theo else float(px)
                    close_reason = close_detail.get("reason_code") \
                        or "CLOSED_EMERGENCY"
                # VIP futures $ overlay — behind the floor (owner 2027-01-01).
                # Floor has priority; only when it did not fire, the $ caps
                # run (both in hard_only fast pass and normal pass).
                if close_reason is None:
                    try:
                        _vip_det = self._vip_cap_check(new_state, float(px))
                        if _vip_det is not None:
                            close_detail = _vip_det
                            close_price = float(px)
                            close_reason = str(_vip_det.get("reason_code") or "CLOSED_VIP_CAP_LOSS")
                    except Exception:
                        pass
            if not close_reason and position_hits == 0 and not hard_only:
                # ── S9 sell warning (owner 2026-12-24) ──
                # After TP1/TP2, real opposing dominance issues a WARNING
                # and leaves hold-or-exit to the trader; once per TP level.
                _warn_level = ("TP2" if "TP2" in known
                               else "TP1" if "TP1" in known else "")
                _warn_key = f"sell_warn_{_warn_level.lower()}_ms" if _warn_level else ""
                _already_warned = bool(
                    _warn_key and float(new_state.get(_warn_key) or 0.0) > 0.0)
                if _warn_level and not _already_warned:
                    try:
                        _warn_ev = self._sell_warning_check(new_state, float(px))
                    except Exception:
                        _warn_ev = None
                    if _warn_ev:
                        try:
                            from smart_money.sell_warning import (
                                format_sell_warning_card_fa)
                            _warn_card = format_sell_warning_card_fa(
                                new_state, _warn_ev, price=float(px))
                        except Exception:
                            _warn_card = ""
                        _warn_msg = 0
                        if _warn_card:
                            try:
                                _reply = int(new_state.get("last_msg_id") or 0)
                                _pub_w = self._pub_for_state(new_state)
                                if _reply > 0:
                                    _warn_msg = int(_pub_w.send(
                                        _warn_card,
                                        reply_to_message_id=_reply) or 0)
                                if _warn_msg <= 0:
                                    _warn_msg = int(_pub_w.send(
                                        _warn_card) or 0)
                            except Exception:
                                _warn_msg = 0
                        if _warn_msg > 0:
                            new_state[_warn_key] = int(now_ms)
                            new_state["last_msg_id"] = _warn_msg
                            self._kv_set(f"pos:{code}", new_state)
                            sent += 1
                        # Trader decides this cycle either way: never fall
                        # through to an automatic flow-fade exit right after
                        # a (successful or retry-pending) warning.
                        continue
                # ── emergency exit (owner 2026-12-22) ──
                # While in profit, an alert-side flow fade or a closed-candle
                # reversal pattern on the monitor timeframe triggers an
                # immediate exit (same engines as the wallet pipeline).
                # Post-TP1/TP2 (S9 two-stage law) the flow-fade leg only
                # auto-exits on a SEVERE fade; reversal stays immediate.
                # Zone exit first (owner 2026-12-25): reaching the major
                # supply/demand zone with opposing net dominance closes
                # the leg right there; the flip needs a fresh signal.
                # SCALP time-stop first (calibration 2026-12-27): a scalp
                # older than 6h with no TP hit and <0.5% progress closes
                # here instead of bleeding into the initial stop.
                close_detail = None
                try:
                    close_detail = self._scalp_time_stop_check(
                        new_state, float(px), int(now_ms))
                except Exception:
                    close_detail = None
                # Protective floor (owner 2026-12-28 «کف حفاظتی»):
                # pre-TP1 profit lock + post-TP1/TP2 floor trailing the
                # peak -- exit the remaining volume WITH profit on
                # reversal evidence before price returns even to the
                # last banked level (never back to entry / TP1 / TP2).
                if close_detail is None:
                    try:
                        close_detail = self._protective_floor_check(
                            new_state, float(px))
                    except Exception:
                        close_detail = None
                if close_detail is None:
                    try:
                        close_detail = self._zone_exit_check(new_state,
                                                             float(px))
                    except Exception:
                        close_detail = None
                if close_detail is None:
                    try:
                        close_detail = self._emergency_exit_check(
                            new_state, px=float(px), now_ms=int(now_ms),
                            tp1_hit=("TP1" in known),
                            severe_flow=bool(_warn_level))
                    except Exception:
                        close_detail = None
                # VIP $ caps — same priority rule: after floor/zone/emergency.
                if close_detail is None:
                    try:
                        _vip_det2 = self._vip_cap_check(new_state, float(px))
                        if _vip_det2 is not None:
                            close_detail = _vip_det2
                            close_price = float(px)
                            close_reason = str(_vip_det2.get("reason_code") or "CLOSED_VIP_CAP_LOSS")
                            # Jump to close block above — we already set price/reason.
                            # Keep a marker so the close block does not re-enter.
                    except Exception:
                        pass
                if close_detail is not None and not close_reason:
                    close_price = float(px)
                    close_reason = close_detail.get("reason_code") or "CLOSED_EMERGENCY"
            if close_reason:
                new_state["status"] = close_reason
                new_state["closed_exit_px"] = float(close_price or 0.0)
                new_state["closed_at_ms"] = int(now_ms)
                if not new_state.get("outcome_logged"):
                    try:
                        from smart_money.outcome_log import record_outcome
                        # Owner 2026-12-26: exact leg-weighted $ PnL in the
                        # log so bot stats never approximate partial closes.
                        _extra: dict = {}
                        try:
                            _tpd = {str(_l).upper(): float(_px or 0.0)
                                    for _l, _px in (new_state.get("hits") or ())}
                            _tot = position_money.total_pnl(
                                str(new_state.get("direction") or "LONG"),
                                float(new_state.get("entry") or 0.0),
                                tp1_px=(float(new_state.get("tp1") or 0.0)
                                        if "TP1" in _tpd else None),
                                tp2_px=(float(new_state.get("tp2") or 0.0)
                                        if "TP2" in _tpd else None),
                                tp3_px=(float(new_state.get("tp3") or 0.0)
                                        if "TP3" in _tpd else None),
                                exit_px=float(close_price or 0.0),
                                position=float(new_state.get("position_usd") or 100.0),
                                leverage=int(new_state.get("leverage") or 20))
                            _extra = {
                                "pnl_usd": round(float(_tot.get("total_usd") or 0.0), 2),
                                "pnl_pct": round(float(_tot.get("total_pct") or 0.0), 2),
                                "hits": sorted(_tpd),
                            }
                        except Exception:
                            _extra = {}
                        _logged = bool(record_outcome(
                            lane=str(new_state.get("lane") or "scorer"),
                            symbol=str(new_state.get("symbol") or ""),
                            direction=str(new_state.get("direction") or ""),
                            event="CLOSE",
                            entry=float(new_state.get("entry") or 0.0),
                            exit_price=float(close_price or 0.0),
                            reason=str(close_reason), code=str(code),
                            ts_ms=int(now_ms), extra=_extra))
                    except Exception:
                        _logged = False
                    # Only a CONFIRMED write earns the flag -- a failed
                    # record stays repairable by hourly reconciliation
                    # instead of being marked done forever.
                    if _logged:
                        new_state["outcome_logged"] = True
                # Durable close index (owner 2026-12-28): reconciliation
                # finds every closed position from closed_recent even
                # if the process dies between outcome and persist.
                try:
                    _recent = [c for c in (self._kv("closed_recent", []) or [])
                               if c]
                    if code not in _recent:
                        _recent.append(code)
                        self._kv_set("closed_recent", _recent[-800:])
                except Exception:
                    pass
                if close_reason in PROTECTIVE_REASONS:
                    self._set_floor_lock(
                        str(new_state.get("base") or ""), str(code),
                        str(close_reason), int(now_ms))
                if close_reason == "CLOSED_TP3":
                    close_label = "🏁 بستن معامله با هدف سوم"
                elif close_reason == "CLOSED_SL":
                    close_label = "🛑 حد ضرر فعال شد"
                elif close_reason == "CLOSED_WIN_TRAIL":
                    close_label = "🏁 خروج در نقطه ورود بعد از تاچ تی پی یک"
                elif close_reason == "CLOSED_WIN_TRAIL_TP2":
                    close_label = "🏁 خروج با استاپ تریلینگ بعد از تی پی یک"
                elif close_reason == "CLOSED_WIN_EMERGENCY":
                    detail = str(close_detail.get("detail_fa") or "") if close_detail else ""
                    close_label = f"🚨 خروج اضطراری بعد از تی پی یک" + (f" — {detail}" if detail else "")
                elif close_reason == "CLOSED_EMERGENCY":
                    detail = str(close_detail.get("detail_fa") or "") if close_detail else ""
                    close_label = f"🚨 خروج اضطراری" + (f" — {detail}" if detail else "")
                elif close_reason == "CLOSED_ZONE_EXIT":
                    detail = str(close_detail.get("detail_fa") or "") if close_detail else ""
                    close_label = f"🧱 خروج در زون عرضه/تقاضا" + (f" — {detail}" if detail else "")
                else:
                    close_label = "🏁 بستن پوزیشن"
                card = self._hit_card_fa(
                    new_state, close_label, close_price, final=True,
                    now_ms=int(now_ms))
                # Final result chart = the ORIGINAL ALBROX tools redrawn on
                # fresh bars with the real live candle at send time.
                symbol_name = str(state.get("symbol") or "")
                png = None
                albrox_plan = state.get("albrox")
                if isinstance(albrox_plan, Mapping) and albrox_plan.get("ladder"):
                    try:
                        from smart_money.vsm_albrox import (
                            load_albrox_frames, render_albrox_chart)
                        bundle = load_albrox_frames(
                            symbol_name,
                            klines_loader=(self.klines_fn or fetch_flow_klines))
                        if bundle is not None:
                            png = render_albrox_chart(
                                albrox_plan, bundle, code=code,
                                live_price=float(close_price or 0.0))
                    except Exception:
                        logger.warning(
                            "vsm_albrox_close_chart_failed code=%s",
                            code, exc_info=True)
                # Owner 2026-12-25: ALBROX charts only -- the legacy
                # non-ALBROX result chart is retired; chartless is fine.
                caption = (f"📉 <b>چارت نتیجه</b> · <code>{code}</code> · "
                           f"{close_reason}")
                # Owner 2026-12-26: the FINAL result (original ALBROX
                # win-rate format + chart) goes to the win-rate channel;
                # the main confirmation card is edited with 🔗 links.
                res_mid = 0
                _final_delivered = False
                if self.results_publisher is not None:
                    try:
                        _res_card = self._winrate_final_card_fa(
                            new_state, str(close_reason),
                            float(close_price or 0.0), int(now_ms))
                        res_mid = int(self.results_publisher.send(_res_card) or 0)
                    except Exception:
                        logger.warning(
                            "flow_winrate_final_send_failed code=%s", code,
                            exc_info=True)
                        res_mid = 0
                    if res_mid > 0:
                        new_state["results_last_mid"] = res_mid
                        _photo_mid = 0
                        if png:
                            _photo_mid = self._send_photo_to(
                                self.results_publisher, png, caption,
                                reply_to=res_mid)
                        self._mark_main_confirm(
                            new_state, "", res_mid, final=True,
                            photo_mid=_photo_mid)
                if res_mid <= 0:
                    try:
                        reply_to = int(new_state.get("last_msg_id") or 0)
                        msg_id = 0
                        _pub_st = self._pub_for_state(new_state)
                        if reply_to > 0:
                            msg_id = int(_pub_st.send(
                                card, reply_to_message_id=reply_to) or 0)
                        if msg_id <= 0:
                            msg_id = int(_pub_st.send(card) or 0)
                        if msg_id > 0:
                            _final_delivered = True
                            new_state["last_msg_id"] = msg_id
                        if png:
                            self._send_photo_to(
                                _pub_st, png, caption,
                                reply_to=int(new_state.get("last_msg_id") or 0))
                    except Exception:
                        logger.warning("flow_close_send_failed code=%s", code,
                                       exc_info=True)
                if not _final_delivered:
                    # Final card never reached Telegram (outage / deploy
                    # kill): queue it durably -- reconciliation resends
                    # from the stored position state so results are
                    # never lost mid-deploy (owner 2026-12-28).
                    try:
                        _pend = [p for p in (self._kv("pending_finals", [])
                                             or [])
                                 if isinstance(p, Mapping)
                                 and p.get("code") != code]
                        _pend.append({"code": str(code),
                                      "reason": str(close_reason),
                                      "ts_ms": int(now_ms)})
                        self._kv_set("pending_finals", _pend[-200:])
                    except Exception:
                        pass
                sent += 1
                index.remove(code)
                self._kv_set("pos_index", index)
                try:
                    base_of = str(new_state.get("base") or "").upper()
                    if base_of:
                        self._kv_set(f"symcard:{base_of}", {})
                except Exception:
                    pass
            # Persist AFTER delivery so the domino tail (last_msg_id) and
            # only-delivered hits survive a Telegram outage.  The 5s
            # hard-level pass skips the write when nothing changed
            # (peak/hits/stop/status/tail identical) -- no KV churn on
            # quiet cycles.
            if hard_only:
                _changed = (
                    float(new_state.get("peak_px") or 0.0)
                    != float(state.get("peak_px") or 0.0)
                    or len(new_state.get("hits") or ())
                    != len(state.get("hits") or ())
                    or float(new_state.get("sl") or 0.0)
                    != float(state.get("sl") or 0.0)
                    or str(new_state.get("status") or "")
                    != str(state.get("status") or "")
                    or int(new_state.get("last_msg_id") or 0)
                    != int(state.get("last_msg_id") or 0))
                if not _changed:
                    continue
            self._kv_set(f"pos:{code}", new_state)
        return sent

    def monitor_step(self, *, now_ms: int | None = None,
                     publish: bool = True) -> int:
        """Fast hard-level pass (owner stop law 2026-12-29).

        Fresh (UNCACHED) prices for OPEN positions only; TP/SL execute
        the moment the card's level is broken -- instead of waiting
        for the 120s scan cycle over a 60s-cached ticker tape, which
        was the stop-overshoot source (exits recorded minutes and
        percent past the stated stop).  Soft evidence checks stay on
        the scan cadence (``hard_only``).  Returns 0 immediately when
        nothing is open, so the runtime can slice it every 5s cheaply.
        """
        if not publish or self.kv_get is None:
            return 0
        index = [c for c in (self._kv("pos_index", []) or []) if c]
        if not index:
            return 0
        bases: list[str] = []
        any_open = False
        for code in index:
            st = self._kv(f"pos:{code}")
            if not isinstance(st, Mapping):
                continue
            if str(st.get("status") or "") != "OPEN":
                continue
            any_open = True
            b = str(st.get("base") or "").upper()
            if b and b not in bases:
                bases.append(b)
        if not any_open:
            return 0
        now = int(now_ms or int(time.time() * 1000))
        prices: dict[str, float] = {}
        # One FRESH full-tape fetch (no 60s cache) covers every base.
        try:
            from data.ourbit import get_ourbit_tickers

            for row in get_ourbit_tickers(use_cache=False) or ():
                sym = str(row.get("symbol") or "").upper()
                if not sym.endswith("USDT"):
                    continue
                b = sym[:-4]
                if b in bases:
                    px = float(row.get("last_price") or 0.0)
                    if px > 0:
                        prices[b] = px
        except Exception:
            logger.warning("flow_monitor_fresh_tape_failed", exc_info=True)
        # Per-symbol fresh fallback for bases missing from the tape.
        for b in bases:
            if prices.get(b, 0.0) <= 0:
                px = _fresh_price(f"{b}USDT", 0.0)
                if px > 0:
                    prices[b] = float(px)
        if not prices:
            return 0
        try:
            return int(self._check_open_signals(
                prices, now, hard_only=True) or 0)
        except Exception:
            logger.exception("flow_monitor_step_failed")
            return 0

    # ── outcome reconciliation / stats repair (owner 2026-12-28) ────
    def _estimate_close_px(self, state: Mapping[str, Any], reason: str) -> float:
        """Exit price for a legacy closed state that never stored one
        (closes before the 2026-12-28 closed_exit_px field): the level
        the engine exited AT by construction of each reason, taken
        conservatively (lowest banked level) so repaired stats never
        overstate a win."""
        r = str(reason or "").upper()
        entry = float(state.get("entry") or 0.0)
        if r == "CLOSED_TP3":
            return float(state.get("tp3") or entry)
        if r in ("CLOSED_WIN_TRAIL_TP2", "CLOSED_FLOOR_TP2"):
            return float(state.get("tp2") or state.get("sl") or entry)
        if r == "CLOSED_FLOOR_TP1":
            return float(state.get("tp1") or entry)
        if r == "CLOSED_WIN_TRAIL":
            return float(state.get("sl") or entry)
        if r == "CLOSED_SL":
            return float(state.get("initial_sl") or state.get("sl")
                         or entry)
        if r == "CLOSED_PROFIT_LOCK":
            peak = float(state.get("peak_px") or 0.0)
            if peak > 0 and entry > 0:
                return entry + 0.5 * (peak - entry)
            return entry
        return entry

    def _reconcile_outcomes(self, now_ms: int) -> dict:
        """Repair outcome-log gaps from durable position states and
        resend undelivered final cards (owner 2026-12-28: TP-hit
        positions missing from the channel biased the 24h win-rate
        down; deploys must never lose results/confirmations).

        Idempotent: a code already holding an OPEN/CLOSE outcome is
        never re-emitted.  Runs at most hourly from step()."""
        stats: dict[str, Any] = {"codes": 0, "open_emitted": 0,
                                 "close_emitted": 0, "finals_resent": 0,
                                 "finals_pending": 0}
        if self.kv_get is None:
            return stats
        try:
            from smart_money.outcome_log import (
                entry_feature_extra, load_outcomes, record_outcome)
        except Exception:
            return stats
        try:
            rows = load_outcomes(since_ms=_RECONCILE_SINCE_MS)
        except Exception:
            rows = []
        open_codes: set[str] = set()
        close_codes: set[str] = set()
        for rec in rows or ():
            code = str(rec.get("code") or "")
            ev = str(rec.get("event") or "").upper()
            if not code:
                continue
            if ev == "OPEN":
                open_codes.add(code)
            elif ev == "CLOSE":
                close_codes.add(code)
        index = [c for c in (self._kv("pos_index", []) or []) if c]
        recent = [c for c in (self._kv("closed_recent", []) or []) if c]
        codes: list[str] = []
        # DB-derived universe (owner 2026-12-30 diag): closes recorded
        # BEFORE the closed_recent index existed (pre-2026-12-28) never
        # entered it, so 95 orphan CLOSEs (88 ignite_vsm + 7 scorer)
        # stayed invisible on every daily page -- Telegram posted them,
        # the app could not pair them.  Their durable pos states
        # survive in KV, so visiting close_codes too heals the missing
        # OPENs (and missing CLOSEs) from state, idempotently.
        for c in index + recent + sorted(open_codes) + sorted(close_codes):
            if c not in codes:
                codes.append(c)
        stats["codes"] = len(codes)
        for code in codes:
            state = self._kv(f"pos:{code}")
            if not isinstance(state, Mapping):
                continue
            status = str(state.get("status") or "")
            opened = int(state.get("opened_at_ms") or 0)
            lane = str(state.get("lane") or "scorer")
            if code not in open_codes and opened > 0:
                try:
                    _src = {**dict(state),
                            **dict(state.get("albrox") or {})}
                    if bool(record_outcome(
                            lane=lane,
                            symbol=str(state.get("symbol") or ""),
                            direction=str(state.get("direction") or ""),
                            event="OPEN",
                            entry=float(state.get("entry") or 0.0),
                            code=code, ts_ms=opened,
                            extra=entry_feature_extra(_src))):
                        open_codes.add(code)
                        stats["open_emitted"] += 1
                except Exception:
                    pass
            if status.startswith("CLOSED") and code not in close_codes:
                exit_px = float(state.get("closed_exit_px") or 0.0) \
                    or self._estimate_close_px(state, status)
                ts_ms = int(state.get("closed_at_ms") or now_ms)
                extra: dict[str, Any] = {"backfilled": True}
                try:
                    _tpd = {str(_l).upper(): float(_px or 0.0)
                            for _l, _px in (state.get("hits") or ())}
                    _tot = position_money.total_pnl(
                        str(state.get("direction") or "LONG"),
                        float(state.get("entry") or 0.0),
                        tp1_px=(float(state.get("tp1") or 0.0)
                                if "TP1" in _tpd else None),
                        tp2_px=(float(state.get("tp2") or 0.0)
                                if "TP2" in _tpd else None),
                        tp3_px=(float(state.get("tp3") or 0.0)
                                if "TP3" in _tpd else None),
                        exit_px=float(exit_px or 0.0),
                        position=float(state.get("position_usd") or 100.0),
                        leverage=int(state.get("leverage") or 20))
                    extra.update({
                        "pnl_usd": round(float(_tot.get("total_usd") or 0.0), 2),
                        "pnl_pct": round(float(_tot.get("total_pct") or 0.0), 2),
                        "hits": sorted(_tpd)})
                except Exception:
                    pass
                try:
                    if bool(record_outcome(
                            lane=lane,
                            symbol=str(state.get("symbol") or ""),
                            direction=str(state.get("direction") or ""),
                            event="CLOSE",
                            entry=float(state.get("entry") or 0.0),
                            exit_price=float(exit_px or 0.0),
                            reason=status, code=code, ts_ms=ts_ms,
                            extra=extra)):
                        close_codes.add(code)
                        stats["close_emitted"] += 1
                except Exception:
                    pass
        # Undelivered final cards: resend from stored state.
        # Dedupe 2026-12-31: drop pend items whose code already has
        # a CLOSE outcome (hourly repair already emitted it) — this
        # is the 2-3x duplicate result-card source.
        try:
            _raw_pend = [p for p in (self._kv("pending_finals", []) or []) if isinstance(p, Mapping) and p.get("code")]
            _filtered = [p for p in _raw_pend if str(p.get("code")) not in close_codes]
            if len(_filtered) != len(_raw_pend):
                self._kv_set("pending_finals", _filtered)
        except Exception:
            pass
        pend = [p for p in (self._kv("pending_finals", []) or [])
                if isinstance(p, Mapping) and p.get("code")]
        remaining = []
        for item in pend:
            code = str(item.get("code"))
            state = self._kv(f"pos:{code}")
            if not isinstance(state, Mapping):
                continue  # state gone: drop the stale queue entry
            reason = str(state.get("status") or item.get("reason") or "")
            exit_px = float(state.get("closed_exit_px") or 0.0) \
                or self._estimate_close_px(state, reason)
            sent_ok = False
            try:
                card = self._winrate_final_card_fa(
                    state, reason, float(exit_px or 0.0), int(now_ms))
            except Exception:
                card = ""
            if card:
                if self.results_publisher is not None:
                    try:
                        sent_ok = int(
                            self.results_publisher.send(card) or 0) > 0
                    except Exception:
                        sent_ok = False
                if not sent_ok:
                    try:
                        _reply = int(state.get("last_msg_id") or 0)
                        _mid = 0
                        _pub_st = self._pub_for_state(state)
                        if _reply > 0:
                            _mid = int(_pub_st.send(
                                card, reply_to_message_id=_reply) or 0)
                        if _mid <= 0:
                            _mid = int(_pub_st.send(card) or 0)
                        sent_ok = _mid > 0
                    except Exception:
                        sent_ok = False
            if sent_ok:
                stats["finals_resent"] += 1
            else:
                remaining.append(item)
        stats["finals_pending"] = len(remaining)
        try:
            if len(remaining) != len(pend):
                self._kv_set("pending_finals", remaining)
        except Exception:
            pass
        # ── stale index heal (owner 2026-12-30 VIP ghost): a code that
        # is already CLOSED in the durable log but still sits in
        # sm_flow:pos_index keeps a LIVE chip forever until a real
        # price tick trips its close path.  Reconcile it here: drop any
        # index entry whose durable state is CLOSED or whose code is
        # in close_codes (deploy killed between close+remove).
        try:
            _idx = [c for c in (self._kv("pos_index", []) or []) if c]
            _cleaned = []
            _changed = False
            for _c in _idx:
                _st = self._kv(f"pos:{_c}")
                _is_closed = False
                if isinstance(_st, Mapping) and str(_st.get("status") or "").startswith("CLOSED"):
                    _is_closed = True
                if _c in close_codes:
                    _is_closed = True
                if _is_closed:
                    _changed = True
                    # ensure closed_recent remembers it (daily page needs it)
                    try:
                        _rc = [x for x in (self._kv("closed_recent", []) or []) if x]
                        if _c not in _rc:
                            _rc.append(_c)
                            self._kv_set("closed_recent", _rc[-800:])
                    except Exception:
                        pass
                else:
                    _cleaned.append(_c)
            if _changed:
                self._kv_set("pos_index", _cleaned)
                logger.info("flow_reconcile_index_cleaned removed=%s", len(_idx) - len(_cleaned))
        except Exception:
            pass
        if (stats["open_emitted"] or stats["close_emitted"]
                or stats["finals_resent"]):
            logger.info("flow_reconcile_outcomes %s", stats)
        return stats

    # ── main step ──
    def step(self, *, publish: bool = True) -> int:
        now_ms = int(time.time() * 1000)
        # Channel liveness card (owner 2026-12-19: «به کانال VSM یه پیام تست
        # بفرست»): at most once per 24h, proving the bot→channel wiring
        # end-to-end even on quiet market days. Throttled in kv state.
        try:
            last_ping = int(self._kv("boot_ping_ms", 0) or 0)
            if now_ms - last_ping >= 24 * 3_600_000:
                self._kv_set("boot_ping_ms", now_ms)
                self.publisher.send(
                    "✅ <b>تست اتصال VSM</b>\n"
                    "موتور جریان سفارشات فیوچرز (VSM) فعال است و به این "
                    "کانال متصل است.\n"
                    "سیگنال‌ها به‌محض برآورده شدن گیت‌ها همین‌جا ارسال می‌شوند.\n"
                    f"⏱ <b>زمان تهران:</b> {_tehran(now_ms)}\n"
                    "⚡ <b>VIVA-MON-1D</b>")
        except Exception:
            logger.warning("flow_channel_ping_failed", exc_info=True)
        # Hourly outcome reconciliation (owner 2026-12-28): repairs any
        # OPEN/CLOSE outcome the deploy chaos dropped and resends
        # undelivered final cards -- stats stay whole across deploys.
        try:
            _last_rec = int(self._kv("reconcile_ms", 0) or 0)
            if now_ms - _last_rec >= _RECONCILE_INTERVAL_MS:
                self._kv_set("reconcile_ms", now_ms)
                self._reconcile_outcomes(now_ms)
        except Exception:
            logger.warning("flow_reconcile_failed", exc_info=True)
        try:
            rows = self.tickers_fn()
        except Exception as exc:
            self.last_diag = {"error": str(exc)[:160], "at_ms": now_ms}
            logger.warning("flow_engine_tickers_failed error=%s", str(exc)[:160])
            return 0
        prices = {str(r.get("base") or "").upper(): float(r.get("price") or 0.0)
                  for r in rows or ()}
        hit_sent = 0
        try:
            hit_sent = self._check_open_signals(prices, now_ms)
        except Exception:
            logger.exception("flow_engine_hit_check_failed")
        meta: Mapping[str, Mapping[str, Any]] = {}
        if self.metadata_fn is not None:
            try:
                meta = self.metadata_fn() or {}
            except Exception as exc:
                logger.warning("flow_engine_metadata_failed error=%s",
                               str(exc)[:160])
                meta = {}
        meta_empty = self.metadata_fn is not None and not meta
        if meta_empty:
            # Owner 2026-12-20: a dead credibility source must NOT kill the
            # cycle. Run flow-only this cycle with a bounded deep budget.
            logger.warning("flow_engine_metadata_empty flow_only=true")
        excluded: set[str] = set()
        if self.exclude_assets_fn is not None:
            try:
                excluded = {str(x).upper() for x in (self.exclude_assets_fn() or ())}
            except Exception:
                excluded = set()
        universe, rejects = self._eligible_universe(rows, meta, excluded)
        deep_budget = 3 if meta_empty else int(self.cfg.deep_top_k)
        deep_done = 0
        found = 0
        sent = 0
        for _stage1, row, rank in universe:
            if deep_done >= deep_budget:
                break
            base = str(row.get("base") or "").upper()
            if not self._cooldown_ok(base, now_ms):
                continue
            last_deep = int(self._deep_seen.get(base) or 0)
            if now_ms - last_deep < int(self.cfg.deep_symbol_cooldown_ms):
                continue
            symbol = str(row.get("symbol") or f"{base}USDT")
            try:
                if self.klines_fn is not None:
                    bars = list(self.klines_fn(symbol) or [])
                    depth = (dict(self.depth_fn(symbol) or {})
                             if self.depth_fn is not None else {})
                else:
                    market = fetch_flow_market(symbol, now_ms=now_ms)
                    if market is None:
                        continue
                    bars, depth = market
            except Exception:
                continue
            if not bars:
                continue
            self._deep_seen[base] = now_ms
            deep_done += 1
            if len(self._deep_seen) > 512:
                cutoff = now_ms - 6 * 3_600_000
                self._deep_seen = {k: v for k, v in self._deep_seen.items()
                                   if v >= cutoff}
            sig = score_flow_candidate(
                base, bars, depth, cfg=self.cfg, now_ms=now_ms,
                ticker_row=row, rank=rank, rejects=rejects)
            if sig is None:
                continue
            found += 1
            if publish and self._publish(sig, bars, now_ms):
                sent += 1
        rejects["g_deep"] = deep_done
        self.last_diag = {
            "at_ms": now_ms,
            "universe": len(rows or ()),
            "eligible": len(universe),
            "deep": deep_done,
            "found": found,
            "meta_empty": 1 if meta_empty else 0,
            "rejects": rejects,
            "sent": sent,
            "hits": hit_sent,
            "excluded": len(excluded),
            "albrox_ok": int(getattr(self, "_albrox_ok_n", 0)),
            "albrox_fallback": int(getattr(self, "_albrox_fallback_n", 0)),
            "cap_suppressed_24h": sum(
                1 for _t in self._cap_suppressed_ts
                if now_ms - _t < 86_400_000),
            "cap_suppressed_7d": sum(
                1 for _t in self._cap_suppressed_ts
                if now_ms - _t < 7 * 86_400_000),
        }
        return sent + hit_sent
