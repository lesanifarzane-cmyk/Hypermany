"""Futures order-flow engine (owner rule 2026-12-19).

Scans the top-500 crypto universe (pure crypto only — no stable/fan/tokenized
coins, no BTC/ETH and no assets held by the tracked wallets) on Binance USDT-M
futures, hunts REAL executed buy/sell flow (taker volumes) plus order-book
depth, and hands the candidate to the ALBROX tool family (zone / pattern /
single trendline + long-short tool with the current MM rules: entry, SL,
TP1-3, trailing). Signals go to the confirmed-setups channel (CHAT_ID_TF_1D).

Quality over quantity: balanced gates — nothing too tight to miss real moves,
nothing so loose that every wiggle posts a card. Per-symbol cooldown and a
global hourly card cap keep the channel quiet. Every request is budgeted.
"""
from __future__ import annotations

import json
import logging
import math
import statistics
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence
from smart_money.card_text import bold_line_labels

logger = logging.getLogger(__name__)

BINANCE_FUTURES_BASE = "https://fapi.binance.com"
TEHRAN = timezone(timedelta(hours=3, minutes=30))


# ─────────────────────────── config ───────────────────────────

@dataclass
class FlowEngineConfig:
    enabled: bool = True
    interval_seconds: int = 300
    initial_delay_seconds: int = 90
    min_score: int = 65
    # Universe (owner rule): top-500 rank, pure crypto, high liquidity, and
    # never BTC/ETH or the coins permanently held by the wallet pipeline.
    max_rank: int = 500
    max_price_usd: float = 5_000.0
    min_24h_quote_volume_usd: float = 30_000_000.0
    exclude_assets: tuple[str, ...] = ("BTC", "ETH")
    # Stage-2 deep-dive budget per cycle.
    deep_top_k: int = 6
    deep_symbol_cooldown_ms: int = 1_800_000
    # Publication gates.
    symbol_cooldown_ms: int = 21_600_000
    max_cards_per_hour: int = 3
    # Lane gates (balanced — see module docstring).
    accum_min_buy_share_15m: float = 0.56
    accum_min_depth_ratio: float = 1.10
    accum_max_rate_24h: float = 0.12
    breakout_min_buy_share: float = 0.62
    breakout_min_vol_ratio: float = 2.5
    breakout_min_depth_ratio: float = 1.20
    breakout_max_rate_24h: float = 0.35
    min_cvd_1h_usd: float = 250_000.0
    min_depth_notional_usd: float = 200_000.0
    # MM (current rules): fixed risk distance, R-multiple targets, trailing
    # stop activated after TP1.
    sl_buffer_pct: float = 0.004
    tp1_r: float = 1.5
    tp2_r: float = 2.5
    tp3_r: float = 4.0
    max_leverage: int = 10


# ─────────────────────────── data layer ───────────────────────────

def _http_json(url: str, *, timeout: float = 15.0, opener=None) -> Any:
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0"})
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_binance_futures_tickers(*, opener=None) -> list[dict[str, Any]]:
    """One request for the whole universe (24h ticker rows)."""
    rows = _http_json(f"{BINANCE_FUTURES_BASE}/fapi/v1/ticker/24hr",
                      opener=opener)
    out: list[dict[str, Any]] = []
    for row in rows or ():
        symbol = str(row.get("symbol") or "")
        if not symbol.endswith("USDT"):
            continue
        base = symbol[:-4]
        try:
            price = float(row.get("lastPrice") or 0.0)
            quote_vol = float(row.get("quoteVolume") or 0.0)
            taker_buy = float(row.get("takerBuyQuoteVolume") or 0.0)
            open_px = float(row.get("openPrice") or 0.0)
        except (TypeError, ValueError):
            continue
        rate = ((price - open_px) / open_px) if open_px > 0 else 0.0
        out.append({
            "symbol": symbol, "base": base, "price": price,
            "quote_volume": quote_vol, "taker_buy_quote": taker_buy,
            "rate_24h": rate,
            "funding_rate": 0.0, "open_interest_usd": 0.0,
        })
    return out


def fetch_binance_futures_klines(
        symbol: str, *, interval: str = "5m", limit: int = 120,
        opener=None) -> list[dict[str, float]]:
    """Klines WITH per-bar executed buy volume (takerBuyQuoteVolume)."""
    rows = _http_json(
        f"{BINANCE_FUTURES_BASE}/fapi/v1/klines"
        f"?symbol={symbol}&interval={interval}&limit={int(limit)}",
        opener=opener)
    bars: list[dict[str, float]] = []
    for row in rows or ():
        try:
            bars.append({
                "open_time_ms": int(row[0]),
                "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]),
                "volume_quote": float(row[7]),
                "taker_buy_quote": float(row[10]),
                "close_time_ms": int(row[6]),
            })
        except (TypeError, ValueError, IndexError):
            continue
    return bars


def fetch_binance_futures_depth(
        symbol: str, *, limit: int = 100, opener=None) -> dict[str, list[tuple[float, float]]]:
    """Order book snapshot (price, qty) for bids and asks."""
    rows = _http_json(
        f"{BINANCE_FUTURES_BASE}/fapi/v1/depth?symbol={symbol}&limit={int(limit)}",
        opener=opener)
    def _side(raw) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for level in raw or ():
            try:
                out.append((float(level[0]), float(level[1])))
            except (TypeError, ValueError, IndexError):
                continue
        return out
    return {"bids": _side(rows.get("bids")), "asks": _side(rows.get("asks"))}


# ── geo-free fallbacks (owner rule 2026-12-19): ``fapi.binance.com`` is
# geo-blocked from the production egress — the whole project standardised on
# ``data-api.binance.vision`` (no geo-block) and the Ourbit futures API. The
# flow engine prefers fapi when reachable and falls back without losing the
# executed-flow metrics (Vision spot klines carry the same taker-buy split).

BINANCE_VISION_BASE = "https://data-api.binance.vision"
_FAPI_DOWN_UNTIL_MS = 0


def _fapi_available() -> bool:
    return time.time() * 1000 >= _FAPI_DOWN_UNTIL_MS


def _fapi_mark_down(minutes: int = 30) -> None:
    global _FAPI_DOWN_UNTIL_MS
    _FAPI_DOWN_UNTIL_MS = time.time() * 1000 + minutes * 60_000


def fetch_ourbit_futures_tickers() -> list[dict[str, Any]]:
    """Ourbit futures 24h tickers (contract API — always reachable).

    Adds the quality extras the mandate asks for: ``funding_rate`` and
    ``open_interest_usd``. ``taker_buy_quote`` is unknown here (0.0) — the
    executed share comes from the per-candidate klines.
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
        })
    return out


def fetch_universe_tickers(*, opener=None) -> list[dict[str, Any]]:
    """Futures 24h tickers: fapi first, Ourbit futures fallback (circuit
    breaker keeps the relay budget clean once fapi proves unreachable)."""
    if _fapi_available():
        try:
            rows = fetch_binance_futures_tickers(opener=opener)
            if rows:
                return rows
        except Exception:
            _fapi_mark_down()
            logger.warning("flow_fapi_tickers_down fallback=ourbit_futures")
    return fetch_ourbit_futures_tickers()


def fetch_flow_klines(symbol: str, *, interval: str = "5m", limit: int = 120,
                      opener=None) -> list[dict[str, float]]:
    """Executed-flow klines: fapi first, Binance Vision spot fallback.

    Both APIs share the same kline row layout (index 7 = quote volume,
    index 10 = taker-buy quote), so the executed buy/sell split survives
    the fallback unchanged.
    """
    if _fapi_available():
        try:
            bars = fetch_binance_futures_klines(
                symbol, interval=interval, limit=limit, opener=opener)
            if bars:
                return bars
        except Exception:
            _fapi_mark_down()
            logger.warning("flow_fapi_klines_down fallback=vision symbol=%s",
                           symbol)
    rows = _http_json(
        f"{BINANCE_VISION_BASE}/api/v3/klines"
        f"?symbol={symbol}&interval={interval}&limit={int(limit)}",
        opener=opener)
    bars = []
    for row in rows or ():
        try:
            bars.append({
                "open_time_ms": int(row[0]),
                "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]),
                "volume_quote": float(row[7]),
                "taker_buy_quote": float(row[10]),
                "close_time_ms": int(row[6]),
            })
        except (TypeError, ValueError, IndexError):
            continue
    return bars


def fetch_flow_depth(symbol: str, *, limit: int = 100,
                     opener=None) -> dict[str, list[tuple[float, float]]]:
    """Order book: fapi first, Binance Vision spot fallback (same shape)."""
    if _fapi_available():
        try:
            book = fetch_binance_futures_depth(
                symbol, limit=limit, opener=opener)
            if book.get("bids") or book.get("asks"):
                return book
        except Exception:
            _fapi_mark_down()
            logger.warning("flow_fapi_depth_down fallback=vision symbol=%s",
                           symbol)
    rows = _http_json(
        f"{BINANCE_VISION_BASE}/api/v3/depth"
        f"?symbol={symbol}&limit={int(limit)}", opener=opener)

    def _side(raw) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for level in raw or ():
            try:
                out.append((float(level[0]), float(level[1])))
            except (TypeError, ValueError, IndexError):
                continue
        return out
    return {"bids": _side(rows.get("bids")), "asks": _side(rows.get("asks"))}


# ─────────────────────────── metrics ───────────────────────────

def _executed_share(bars: Sequence[Mapping[str, float]], lookback: int) -> tuple[float, float, float]:
    """(buy_share, executed_buy_usd, executed_sell_usd) over the last N bars."""
    buy = 0.0
    total = 0.0
    for b in list(bars)[-lookback:]:
        vol = float(b.get("volume_quote") or 0.0)
        tb = float(b.get("taker_buy_quote") or 0.0)
        buy += tb
        total += vol
    if total <= 0:
        return 0.5, 0.0, 0.0
    return buy / total, buy, total - buy


def _cvd_usd(bars: Sequence[Mapping[str, float]], lookback: int) -> float:
    """Cumulative volume delta (executed buy − sell) over N bars."""
    delta = 0.0
    for b in list(bars)[-lookback:]:
        vol = float(b.get("volume_quote") or 0.0)
        tb = float(b.get("taker_buy_quote") or 0.0)
        delta += (2.0 * tb) - vol
    return delta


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
                    high_10h: float, cfg: FlowEngineConfig) -> dict[str, Any]:
    """Long/short tool per current MM rules: entry, SL, TP1-3, trailing."""
    direction = str(direction or "LONG").upper()
    price = float(price)
    buffer_abs = max(price * float(cfg.sl_buffer_pct), 1e-9)
    if direction == "LONG":
        base_sl = low_10h if low_10h > 0 else price * 0.97
        sl = min(base_sl, price * (1.0 - float(cfg.sl_buffer_pct))) - buffer_abs * 0.0
        if sl >= price:
            sl = price * 0.97
        risk = price - sl
    else:
        base_sl = high_10h if high_10h > 0 else price * 1.03
        sl = max(base_sl, price * (1.0 + float(cfg.sl_buffer_pct)))
        if sl <= price:
            sl = price * 1.03
        risk = sl - price
    if risk <= 0:
        risk = price * 0.02
    sign = 1.0 if direction == "LONG" else -1.0
    tp1 = price + sign * risk * float(cfg.tp1_r)
    tp2 = price + sign * risk * float(cfg.tp2_r)
    tp3 = price + sign * risk * float(cfg.tp3_r)
    rr = float(cfg.tp2_r)
    return {
        "entry": price, "sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "risk_abs": risk, "rr_tp2": rr,
        "trailing": "فعال پس از TP1 (حد ضرر روی ورود)",
        "leverage": min(int(cfg.max_leverage), 10),
    }


def score_flow_candidate(
    base: str,
    bars: Sequence[Mapping[str, float]],
    depth: Mapping[str, Sequence[tuple[float, float]]],
    *, cfg: FlowEngineConfig, now_ms: int,
    ticker_row: Mapping[str, Any] | None = None,
    rank: int = 0,
) -> dict[str, Any] | None:
    """Score one deep-dived symbol and return a flow signal dict or None."""
    if len(bars) < 24:
        return None
    row = ticker_row or {}
    price = float(row.get("price") or bars[-1].get("close") or 0.0)
    if price <= 0:
        return None
    rate_24h = float(row.get("rate_24h") or 0.0)
    vol_24h = float(row.get("quote_volume") or 0.0)
    funding_rate = float(row.get("funding_rate") or 0.0)
    oi_usd = float(row.get("open_interest_usd") or 0.0)

    buy_5m, buy_usd_5m, sell_usd_5m = _executed_share(bars, 3)
    buy_15m, buy_usd_15m, sell_usd_15m = _executed_share(bars, 3 * 3)
    buy_1h, buy_usd_1h, sell_usd_1h = _executed_share(bars, 12)
    cvd_1h = _cvd_usd(bars, 12)
    cvd_2h = _cvd_usd(bars, 24)
    bands = _depth_bands(depth, price)
    low_10h, high_10h = _pivot_extremes(bars[-120:])

    prior_vols = [float(b.get("volume_quote") or 0.0)
                  for b in bars[:-1][-24:] if float(b.get("volume_quote") or 0.0) > 0]
    base_vol = max(1.0, statistics.median(prior_vols)) if prior_vols else 1.0
    vol_ratio = float(bars[-1].get("volume_quote") or 0.0) / base_vol

    last_open = float(bars[-1].get("open") or 0.0)
    bar_ret_pct = ((price - last_open) / last_open * 100.0) if last_open > 0 else 0.0
    range_12_pct = 0.0
    recent = list(bars[-12:])
    if recent:
        hi12 = max(float(b.get("high") or 0.0) for b in recent)
        lo12 = min(float(b.get("low") or 0.0) for b in recent)
        if lo12 > 0:
            range_12_pct = (hi12 - lo12) / lo12 * 100.0

    depth_ratio = float(bands.get("ratio_5pct") or 0.0)
    depth_ok_notional = (
        float(bands.get("bid_5pct") or 0.0) >= float(cfg.min_depth_notional_usd)
        and float(bands.get("ask_5pct") or 0.0) >= float(cfg.min_depth_notional_usd))

    # Breakout detection: price leaving the 40-bar range on real flow.
    win = list(bars[-41:-1])
    hi40 = max(float(b.get("high") or 0.0) for b in win) if win else 0.0
    lo40 = min(float(b.get("low") or 0.0) for b in win) if win else 0.0
    breakout_up = hi40 > 0 and price > hi40
    breakout_down = lo40 > 0 and price < lo40

    lane = ""
    direction = ""
    reasons: list[str] = []
    score = 0

    accum_long = (
        not breakout_down
        and buy_15m >= float(cfg.accum_min_buy_share_15m)
        and cvd_1h >= float(cfg.min_cvd_1h_usd)
        and cvd_1h > cvd_2h * 0.25
        and depth_ratio >= float(cfg.accum_min_depth_ratio)
        and depth_ok_notional
        and rate_24h <= float(cfg.accum_max_rate_24h)
    )
    accum_short = (
        not breakout_up
        and (1.0 - buy_15m) >= float(cfg.accum_min_buy_share_15m)
        and cvd_1h <= -float(cfg.min_cvd_1h_usd)
        and cvd_1h < cvd_2h * 0.25
        and float(bands.get("ratio_5pct") or 0.0) > 0
        and (1.0 / max(depth_ratio, 1e-9)) >= float(cfg.accum_min_depth_ratio)
        and depth_ok_notional
        and rate_24h >= -float(cfg.accum_max_rate_24h)
    )
    breakout_long = (
        breakout_up
        and buy_15m >= float(cfg.breakout_min_buy_share)
        and vol_ratio >= float(cfg.breakout_min_vol_ratio)
        and depth_ratio >= float(cfg.breakout_min_depth_ratio)
        and depth_ok_notional
        and rate_24h <= float(cfg.breakout_max_rate_24h)
    )
    breakout_short = (
        breakout_down
        and (1.0 - buy_15m) >= float(cfg.breakout_min_buy_share)
        and vol_ratio >= float(cfg.breakout_min_vol_ratio)
        and (1.0 / max(depth_ratio, 1e-9)) >= float(cfg.breakout_min_depth_ratio)
        and depth_ok_notional
        and rate_24h >= -float(cfg.breakout_max_rate_24h)
    )

    if breakout_long:
        lane, direction = "BREAKOUT_FLOW", "LONG"
    elif breakout_short:
        lane, direction = "BREAKOUT_FLOW", "SHORT"
    elif accum_long:
        lane, direction = "ACCUM_FLOW", "LONG"
    elif accum_short:
        lane, direction = "DISTRIB_FLOW", "SHORT"
    else:
        return None

    # Composite score: executed flow first, book support second, structure third.
    side_share = buy_15m if direction == "LONG" else (1.0 - buy_15m)
    side_cvd = cvd_1h if direction == "LONG" else -cvd_1h
    side_depth = depth_ratio if direction == "LONG" else (1.0 / max(depth_ratio, 1e-9))
    score += min(30, int(round(max(0.0, side_share - 0.50) * 260)))
    score += min(22, int(round(math.log10(max(10_000.0, abs(side_cvd))) * 3.6)))
    score += min(18, int(round(min(3.0, side_depth) * 6.0)))
    score += min(12, int(round(math.log10(max(1_000_000.0, vol_24h)) * 1.2)))
    if lane == "BREAKOUT_FLOW":
        score += 10
    if range_12_pct <= 6.0:
        score += 6
    elif range_12_pct <= 12.0:
        score += 3
    if depth_ok_notional:
        score += 4
    # Quality extras (funding + open interest): small bonuses only.
    if 0.0 < oi_usd <= 1e12:
        score += 2
    if funding_rate and abs(funding_rate) <= 0.001:
        score += 1
    score = max(0, min(100, score))
    if score < int(cfg.min_score):
        return None

    if lane == "BREAKOUT_FLOW":
        reasons.append(
            "شکست محدوده ۴۰ کندله با جریان اجرایی واقعی")
    elif lane == "ACCUM_FLOW":
        reasons.append("انباشت خریدهای اجرایی (جریان ورود پول)")
    else:
        reasons.append("توزیع با فشار فروش اجرایی (جریان خروج پول)")
    reasons.append(
        f"حجم خرید اجرایی ۱۵ دقیقه: {side_share * 100.0:.1f}٪ "
        f"(خرید ${buy_usd_15m:,.0f} / فروش ${sell_usd_15m:,.0f})")
    reasons.append(
        f"دلتای حجم اجرایی ۱ ساعته: ${side_cvd:,.0f}")
    reasons.append(
        f"عدالت دفتر سفارشات (۵٪): {side_depth:.2f} برابر")
    if range_12_pct <= 12.0:
        reasons.append(f"فشردگی محدوده ۱۲ کندله ({range_12_pct:.1f}٪)")

    highs, lows = _swing_points(bars[-60:])
    zone_top = max((h for _, h in highs), default=high_10h)
    zone_bottom = min((l for _, l in lows), default=low_10h)
    if direction == "LONG":
        zone_top, zone_bottom = price * 1.01, min(zone_bottom, low_10h)
    else:
        zone_top, zone_bottom = max(zone_top, high_10h), price * 0.99

    mm = compute_flow_mm(
        price=price, direction=direction,
        low_10h=low_10h, high_10h=high_10h, cfg=cfg)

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
        "executed_buy_15m_usd": buy_usd_15m,
        "executed_sell_15m_usd": sell_usd_15m,
        "cvd_1h_usd": cvd_1h,
        "cvd_2h_usd": cvd_2h,
        "depth_ratio_5pct": depth_ratio,
        "depth_ratio_10pct": float(bands.get("ratio_10pct") or 0.0),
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
        "mm": mm,
        "score": score,
        "grade": "A+" if score >= 82 else ("A" if score >= 68 else "B"),
        "reasons": reasons,
        "mcap_rank": int(rank or 0),
        "detected_at_ms": int(now_ms),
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


def format_flow_signal_card_fa(sig: Mapping[str, Any], *, code: str) -> str:
    direction_fa = "لانگ" if str(sig.get("direction")) == "LONG" else "شورت"
    direction_en = str(sig.get("direction") or "LONG")
    lane = str(sig.get("lane") or "")
    lane_fa = {
        "ACCUM_FLOW": "انباشت جریان سفارشات",
        "DISTRIB_FLOW": "توزیع جریان سفارشات",
        "BREAKOUT_FLOW": "شکست با جریان سفارشات",
    }.get(lane, lane)
    mm = dict(sig.get("mm") or {})
    side = "🟢" if direction_en == "LONG" else "🔴"
    lines = [
        f"{side} <b>VSM · جریان سفارشات فیوچرز</b>",
        f"🏷 <b>{sig.get('symbol')}</b> · <b>{direction_fa}</b> (<b>{lane_fa}</b>)",
        f"⚡️ <b>قیمت لایو:</b> <code>{float(sig.get('price') or 0.0):.6g}</code>",
        "━" * 20,
        "",
        "📊 <b>جریان اجرایی (انجام‌شده)</b>",
        f"• <b>خرید/فروش ۱۵ دقیقه:</b> خرید {_usd(float(sig.get('executed_buy_15m_usd') or 0.0))} / "
        f"فروش {_usd(float(sig.get('executed_sell_15m_usd') or 0.0))} "
        f"({float(sig.get('buy_share_15m') or 0.5) * 100.0:.1f}٪ خریدار)",
        f"• <b>دلتای حجم ۱ ساعته:</b> {_usd(float(sig.get('cvd_1h_usd') or 0.0))}",
        f"• <b>نسبت حجم آخرین کندل به میانه:</b> {float(sig.get('vol_ratio') or 0.0):.1f}×",
        "",
        "📖 <b>دفتر سفارشات</b>",
        f"• <b>عمق خرید/فروش ۵٪:</b> {_usd(float(sig.get('bid_5pct_usd') or 0.0))} / "
        f"{_usd(float(sig.get('ask_5pct_usd') or 0.0))} "
        f"(نسبت {float(sig.get('depth_ratio_5pct') or 0.0):.2f})",
        f"• <b>نسبت ۱۰٪:</b> {float(sig.get('depth_ratio_10pct') or 0.0):.2f} · "
        f"<b>۲۰٪:</b> {float(sig.get('depth_ratio_20pct') or 0.0):.2f}",
        "",
        "📈 <b>کیفیت بازار (فاندینگ و باز)</b>",
        f"• <b>نرخ فاندینگ:</b> {float(sig.get('funding_rate') or 0.0) * 100.0:.4f}٪"
        + (f" · <b>بهره باز:</b> {_usd(float(sig.get('open_interest_usd') or 0.0))}"
           if float(sig.get('open_interest_usd') or 0.0) > 0 else ""),
        "",
        "🧩 <b>ساختار البروکس</b>",
        f"• <b>ناحیه:</b> سقف <code>{float(sig.get('zone_top') or 0.0):.6g}</code> / "
        f"کف <code>{float(sig.get('zone_bottom') or 0.0):.6g}</code>",
        f"• <b>محدوده ۱۲ کندله:</b> {float(sig.get('range_12_pct') or 0.0):.1f}٪ · "
        f"<b>فاصله از کف ۱۰ ساعته:</b> "
        f"{((float(sig.get('price') or 0.0) - float(sig.get('low_10h') or 1.0)) / max(float(sig.get('low_10h') or 1.0), 1e-9)) * 100.0:.1f}٪",
        "",
        "🎯 <b>ابزار ورود و خروج (قوانین فعلی مدیریت سرمایه)</b>",
        f"• <b>ورود:</b> <code>{float(mm.get('entry') or 0.0):.6g}</code>",
        f"• <b>حد ضرر:</b> <code>{float(mm.get('sl') or 0.0):.6g}</code>",
        f"• <b>اهداف:</b> <code>{float(mm.get('tp1') or 0.0):.6g}</code> / "
        f"<code>{float(mm.get('tp2') or 0.0):.6g}</code> / "
        f"<code>{float(mm.get('tp3') or 0.0):.6g}</code>",
        f"• <b>حد ضرر شناور:</b> {mm.get('trailing') or '—'}",
        f"• <b>اهرم پیشنهادی:</b> حداکثر {int(mm.get('leverage') or 10)}×",
        "",
        "📋 <b>دلایل</b>",
    ]
    for reason in list(sig.get("reasons") or ()):
        lines.append(f"• {reason}")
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
    """Candles + ALBROX tools (zone band, trendline) + MM lines.

    Per owner rule 2026-12-19 the chart closes on the LIVE candle: a forming
    candle built from the signal price is appended so tools are anchored to
    what the user sees at send time.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return None
    seq = [dict(b) for b in list(bars)[-60:]]
    if len(seq) < 12:
        return None
    # Append the forming (live) candle anchored at send time.
    last = seq[-1]
    live_price = float(sig.get("price") or last.get("close") or 0.0)
    seq.append({
        "open_time_ms": int(last.get("open_time_ms") or 0) + 300_000,
        "open": float(last.get("close") or live_price),
        "high": max(float(last.get("close") or live_price), live_price),
        "low": min(float(last.get("close") or live_price), live_price),
        "close": live_price,
        "volume_quote": 0.0,
        "live": True,
    })
    fig, ax = plt.subplots(figsize=(10, 5.2), dpi=110)
    for i, b in enumerate(seq):
        o = float(b.get("open") or 0.0)
        c = float(b.get("close") or 0.0)
        h = max(float(b.get("high") or 0.0), o, c)
        l = min(float(b.get("low") or 0.0), o, c)
        live = bool(b.get("live"))
        color = "#1b9e4b" if c >= o else "#d62c2c"
        edge = "#111111" if live else color
        width = 1.6 if live else 1.0
        ax.plot([i, i], [l, h], color=edge, linewidth=width, zorder=3 if live else 2)
        ax.add_patch(plt.Rectangle(
            (i - 0.32, min(o, c)), 0.64, max(abs(c - o), 1e-12),
            facecolor=("#f2c94c" if live else color),
            edgecolor=edge, linewidth=width, zorder=4 if live else 3))
    # Zone band (ALBROX handoff).
    zt = float(sig.get("zone_top") or 0.0)
    zb = float(sig.get("zone_bottom") or 0.0)
    if zt > 0 and zb > 0 and zt > zb:
        ax.axhspan(zb, zt, color="#2f80ed", alpha=0.10, zorder=1)
        ax.axhline(zt, color="#2f80ed", linewidth=0.9, linestyle="--", zorder=2)
        ax.axhline(zb, color="#2f80ed", linewidth=0.9, linestyle="--", zorder=2)
    # Single trendline through the last two swing lows (LONG) or highs (SHORT).
    highs, lows = _swing_points(seq[:-1])
    pts = lows[-2:] if str(sig.get("direction")) == "LONG" else highs[-2:]
    if len(pts) == 2:
        (i0, p0), (i1, p1) = pts
        if i1 > i0:
            slope = (p1 - p0) / (i1 - i0)
            x_end = len(seq) - 1
            ax.plot([i0, x_end], [p0, p0 + slope * (x_end - i0)],
                    color="#9b51e0", linewidth=1.3, zorder=3)
    # MM lines.
    mm = dict(sig.get("mm") or {})
    for key, color, style in (("entry", "#f2994a", "-"),
                              ("sl", "#eb5757", "--"),
                              ("tp1", "#27ae60", ":"),
                              ("tp2", "#27ae60", ":"),
                              ("tp3", "#27ae60", ":")):
        value = float(mm.get(key) or 0.0)
        if value > 0:
            ax.axhline(value, color=color, linewidth=1.0, linestyle=style, zorder=2)
            ax.text(len(seq) - 0.6, value, f" {key.upper()}",
                    color=color, fontsize=7, va="center")
    ax.set_title(f"{sig.get('symbol')} · {sig.get('direction')} · FLOW (live candle highlighted)")
    ax.grid(alpha=0.25)
    fig.tight_layout()
    buf = __import__("io").BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    return buf.read()


# ─────────────────────────── worker ───────────────────────────

@dataclass
class FlowEngineWorker:
    cfg: FlowEngineConfig
    publisher: Any
    next_code_fn: Callable[[], str]
    tickers_fn: Callable[[], list[dict[str, Any]]] = fetch_universe_tickers
    klines_fn: Callable[[str], list[dict[str, float]]] = (
        lambda symbol: fetch_flow_klines(symbol))
    depth_fn: Callable[[str], dict[str, list[tuple[float, float]]]] = (
        lambda symbol: fetch_flow_depth(symbol))
    metadata_fn: Callable[[], Mapping[str, Mapping[str, Any]]] | None = None
    exclude_assets_fn: Callable[[], set[str]] | None = None
    kv_get: Callable[[str, Any], Any] | None = None
    kv_set: Callable[[str, Any], None] | None = None
    separator: Any = None
    last_diag: dict[str, Any] = field(default_factory=dict)
    _deep_seen: dict[str, int] = field(default_factory=dict)
    _sent_at: list[int] = field(default_factory=list)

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

    def _cooldown_ok(self, base: str, now_ms: int) -> bool:
        last = int(self._kv(f"cd:{base}", 0) or 0)
        return (now_ms - last) >= int(self.cfg.symbol_cooldown_ms)

    def _mark_sent(self, base: str, now_ms: int) -> None:
        self._kv_set(f"cd:{base}", int(now_ms))

    def _hourly_cap_ok(self, now_ms: int) -> bool:
        window = [t for t in self._sent_at if now_ms - t < 3_600_000]
        self._sent_at = window
        return len(window) < int(self.cfg.max_cards_per_hour)

    # ── universe ──
    def _eligible_universe(self, rows: Sequence[Mapping[str, Any]],
                           meta: Mapping[str, Mapping[str, Any]],
                           excluded: set[str],
                           ) -> list[tuple[float, Mapping[str, Any], int]]:
        out: list[tuple[float, Mapping[str, Any], int]] = []
        for row in rows:
            base = str(row.get("base") or "").upper()
            if not base or base in excluded:
                continue
            if base in {str(x).upper() for x in self.cfg.exclude_assets}:
                continue
            info = meta.get(base) or {}
            rank = int(info.get("rank") or 0)
            if rank > 0 and rank > int(self.cfg.max_rank):
                continue
            if not info and self.metadata_fn is not None:
                continue
            tags = info.get("tags") or ()
            name = str(info.get("name") or "")
            try:
                from data.ourbit_spot import is_pure_crypto_spot_asset
                if not is_pure_crypto_spot_asset(base, full_name=name,
                                                 concept_plate=list(tags)):
                    continue
            except Exception:
                pass
            price = float(row.get("price") or 0.0)
            if price <= 0 or price > float(self.cfg.max_price_usd):
                continue
            vol_24h = float(row.get("quote_volume") or 0.0)
            if vol_24h < float(self.cfg.min_24h_quote_volume_usd):
                continue
            tb = float(row.get("taker_buy_quote") or 0.0)
            buy_share = (tb / vol_24h) if vol_24h > 0 else 0.5
            anomaly = abs(buy_share - 0.5)
            interest = abs(float(row.get("rate_24h") or 0.0))
            stage1 = (anomaly * 120.0) + (min(interest, 0.25) * 80.0) \
                + math.log10(max(1.0, vol_24h)) * 1.5
            out.append((stage1, row, rank))
        out.sort(key=lambda item: -item[0])
        return out

    # ── publication ──
    def _publish(self, sig: Mapping[str, Any], bars: Sequence[Mapping[str, float]],
                 now_ms: int) -> bool:
        if not self._hourly_cap_ok(now_ms):
            return False
        code = str(self.next_code_fn() or "")
        text = format_flow_signal_card_fa(sig, code=code)
        png = render_flow_chart(sig, bars)
        chat_id = str(getattr(self.publisher, "chat_id", "") or "")
        try:
            if self.separator is not None:
                self.separator.maybe_send_before(
                    self.publisher, chat_id=chat_id,
                    group_key=f"VSM:{code}")
            # Threading design (2026-12-19): the initial alert is the root;
            # the confirmation carries ONLY the chart and replies to it.
            root_id = int(self.publisher.send(text) or 0)
            chart_id = 0
            if png and root_id > 0:
                caption = (
                    f"📈 <b>تایید چارت</b> · <code>{code}</code> · "
                    f"{sig.get('symbol')} · "
                    f"{'لانگ' if str(sig.get('direction')) == 'LONG' else 'شورت'}"
                )
                try:
                    send_chart = getattr(self.publisher, "send_chart", None)
                    if callable(send_chart):
                        chart_id = int(send_chart(
                            png, caption, reply_to_message_id=root_id) or 0)
                    elif hasattr(self.publisher, "send_photo"):
                        chart_id = int(self.publisher.send_photo(
                            png, caption) or 0)
                except Exception:
                    logger.warning("flow_engine_chart_failed symbol=%s",
                                   sig.get("symbol"), exc_info=True)
            if self.separator is not None:
                self.separator.mark_posted(chat_id, group_key=f"VSM:{code}")
        except Exception:
            logger.exception("flow_engine_publish_failed symbol=%s",
                             sig.get("symbol"))
            return False
        self._mark_sent(str(sig.get("base") or ""), now_ms)
        self._sent_at.append(int(now_ms))
        self._track_position(sig, code=code, root_id=root_id,
                             chart_id=chart_id, now_ms=now_ms)
        return True

    # ── position tracking (TP/SL domino hits) ──
    def _track_position(self, sig: Mapping[str, Any], *, code: str,
                        root_id: int, chart_id: int, now_ms: int) -> None:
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
            "root_id": int(root_id or 0),
            "chart_id": int(chart_id or 0),
            "last_msg_id": int(root_id or 0),
            "hits": [],
            "opened_at_ms": int(now_ms),
            "status": "OPEN",
        }
        index = [c for c in (self._kv("pos_index", []) or []) if c]
        index.append(code)
        self._kv_set("pos_index", index)
        self._kv_set(f"pos:{code}", state)

    def _hit_card_fa(self, state: Mapping[str, Any], label: str, price: float,
                     *, final: bool = False) -> str:
        direction_fa = "لانگ" if state.get("direction") == "LONG" else "شورت"
        icon = "✅" if not final else ("🏁" if state.get("status") == "CLOSED_TP3"
                                      else "🛑")
        lines = [
            f"{icon} <b>{label} · {state.get('symbol')} ({direction_fa})</b>",
            f"⚡️ <b>قیمت لایو:</b> <code>{float(price):.6g}</code>",
            f"🎯 <b>وضعیت:</b> {len(state.get('hits') or ())} هدف خورده · "
            f"حد ضرر فعلی <code>{float(state.get('sl') or 0.0):.6g}</code>",
            f"🆔 <code>{state.get('code')}</code>",
        ]
        return bold_line_labels("\n".join(lines))

    def _check_open_signals(self, prices: Mapping[str, float],
                            now_ms: int) -> int:
        """Evaluate tracked signals against live prices; emit TP/SL hits as
        domino replies (each hit replies to the previous message) and the
        final result chart replies to the last hit before it."""
        sent = 0
        index = [c for c in (self._kv("pos_index", []) or []) if c]
        for code in index:
            state = self._kv(f"pos:{code}")
            if not isinstance(state, Mapping):
                continue
            if str(state.get("status") or "") != "OPEN":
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
            hit_labels = [h[0] for h in (state.get("hits") or ())]
            new_state = dict(state)
            new_state["hits"] = list(state.get("hits") or ())
            close_price = 0.0
            close_reason = ""
            for label, level in levels:
                if level <= 0 or label in hit_labels:
                    continue
                crossed = (px >= level) if long_side else (px <= level)
                if crossed:
                    new_state["hits"].append((label, float(px)))
                    # trailing per MM rules: after TP1 the stop rides to entry,
                    # after TP2 it rides to TP1.
                    if label == "TP1" and entry > 0:
                        new_state["sl"] = entry
                    elif label == "TP2":
                        tp1 = float(state.get("tp1") or 0.0)
                        if tp1 > 0:
                            new_state["sl"] = tp1
                    if label == "TP3":
                        close_price = float(px)
                        close_reason = "CLOSED_TP3"
                    break
            if not close_reason and sl > 0:
                stopped = (px <= sl) if long_side else (px >= sl)
                if stopped:
                    close_price = float(px)
                    close_reason = "CLOSED_SL"
            if close_reason:
                new_state["status"] = close_reason
            # Domino delivery: only NEW hit labels post.
            old_labels = [h[0] for h in (state.get("hits") or ())]
            for label, hit_px in new_state["hits"]:
                if label in old_labels:
                    continue
                final = (label == "TP3")
                card = self._hit_card_fa(new_state, f"🎯 هدف {label}", hit_px,
                                         final=final)
                try:
                    reply_to = int(new_state.get("last_msg_id") or 0)
                    msg_id = 0
                    if reply_to > 0:
                        msg_id = int(self.publisher.send(
                            card, reply_to_message_id=reply_to) or 0)
                    if msg_id <= 0:
                        msg_id = int(self.publisher.send(card) or 0)
                    if msg_id > 0:
                        new_state["last_msg_id"] = msg_id
                except Exception:
                    logger.warning("flow_hit_send_failed code=%s label=%s",
                                   code, label, exc_info=True)
                sent += 1
            if close_reason:
                card = self._hit_card_fa(
                    new_state,
                    ("🏁 بستن معامله با هدف سوم" if close_reason == "CLOSED_TP3"
                     else "🛑 حد ضرر فعال شد"),
                    close_price, final=True)
                try:
                    reply_to = int(new_state.get("last_msg_id") or 0)
                    msg_id = 0
                    if reply_to > 0:
                        msg_id = int(self.publisher.send(
                            card, reply_to_message_id=reply_to) or 0)
                    if msg_id <= 0:
                        msg_id = int(self.publisher.send(card) or 0)
                    if msg_id > 0:
                        new_state["last_msg_id"] = msg_id
                    # Final result chart replies to the last hit before it.
                    try:
                        close_bars = self.klines_fn(
                            str(state.get("symbol") or "")) or []
                    except Exception:
                        close_bars = []
                    png = render_flow_chart({"price": close_price,
                                             "mm": {"entry": entry, "sl": sl,
                                                    "tp1": state.get("tp1"),
                                                    "tp2": state.get("tp2"),
                                                    "tp3": state.get("tp3"),
                                                    "trailing": "—",
                                                    "leverage": 10},
                                             "direction": direction,
                                             "zone_top": max(float(state.get("tp1") or px), close_price) * 1.02,
                                             "zone_bottom": min(float(state.get("tp3") or px), close_price) * 0.98,
                                             "low_10h": min(float(state.get("tp3") or px), close_price) * 0.95,
                                             "high_10h": max(float(state.get("tp1") or px), close_price) * 1.05,
                                             "base": base}, close_bars)
                    if png:
                        send_chart = getattr(self.publisher, "send_chart", None)
                        caption = (f"📉 <b>چارت نتیجه</b> · <code>{code}</code> · "
                                   f"{close_reason}")
                        if callable(send_chart) and new_state.get("last_msg_id"):
                            send_chart(png, caption,
                                       reply_to_message_id=int(
                                           new_state["last_msg_id"]))
                except Exception:
                    logger.warning("flow_close_send_failed code=%s", code,
                                   exc_info=True)
                sent += 1
                index.remove(code)
                self._kv_set("pos_index", index)
            # Persist AFTER delivery so the domino tail (last_msg_id) survives.
            self._kv_set(f"pos:{code}", new_state)
        return sent

    # ── main step ──
    def step(self, *, publish: bool = True) -> int:
        now_ms = int(time.time() * 1000)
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
            if not meta:
                # Never publish unvetted: an empty vetted map means the
                # credibility source is down — loud log, skip the cycle.
                logger.warning("flow_engine_metadata_empty cycle_skipped=true")
                self.last_diag = {"error": "metadata_empty", "at_ms": now_ms,
                                  "hits": hit_sent}
                return hit_sent
        excluded: set[str] = set()
        if self.exclude_assets_fn is not None:
            try:
                excluded = {str(x).upper() for x in (self.exclude_assets_fn() or ())}
            except Exception:
                excluded = set()
        universe = self._eligible_universe(rows, meta, excluded)
        deep_done = 0
        found = 0
        sent = 0
        for _stage1, row, rank in universe:
            if deep_done >= int(self.cfg.deep_top_k):
                break
            base = str(row.get("base") or "").upper()
            if not self._cooldown_ok(base, now_ms):
                continue
            last_deep = int(self._deep_seen.get(base) or 0)
            if now_ms - last_deep < int(self.cfg.deep_symbol_cooldown_ms):
                continue
            symbol = str(row.get("symbol") or f"{base}USDT")
            try:
                bars = self.klines_fn(symbol)
                depth = self.depth_fn(symbol)
            except Exception:
                continue
            self._deep_seen[base] = now_ms
            deep_done += 1
            if len(self._deep_seen) > 512:
                cutoff = now_ms - 6 * 3_600_000
                self._deep_seen = {k: v for k, v in self._deep_seen.items()
                                   if v >= cutoff}
            sig = score_flow_candidate(
                base, bars, depth, cfg=self.cfg, now_ms=now_ms,
                ticker_row=row, rank=rank)
            if sig is None:
                continue
            found += 1
            if publish and self._publish(sig, bars, now_ms):
                sent += 1
        self.last_diag = {
            "at_ms": now_ms,
            "universe": len(rows or ()),
            "eligible": len(universe),
            "deep": deep_done,
            "found": found,
            "sent": sent,
            "hits": hit_sent,
            "excluded": len(excluded),
        }
        return sent + hit_sent
