"""Spot Smart-Money Hunter ("شکار اسمارت مانی") — ultra-low-cost 2-stage scanner.

Detects sustained, buy-side-only cumulative executed buy volume surges and
total 2-hour volume anomalies on low-priced pure-crypto Spot tokens (preferring
``<$1``, especially ``<$0.10``):

- **Stage A (Binance Vision ``data-api.binance.vision``)**: native 2h
  ``taker_buy_quote`` vs prior 48h median, total 2h volume ratio, taker-buy
  share & imbalance lift, compression before pump, wick hygiene, and
  cross-checking whether the token is also tradable on Ourbit Spot.
- **Stage B (Ourbit Spot micro-caps not on Binance)**: cached 20m symbol
  catalog → top ``18`` movers → ``Min60`` aggregated into ``2h`` bars →
  ``deals`` + ``depth`` fetched **only** for finalists, with a strict 0%-fee
  wash-trade guard (identical-size entropy, ping-pong alternation, book depth,
  spread, and minimum price-impact filter).

All state lives in RAM plus a single compact ``bot_kv`` entry prefixed
``sm_spot_hunter:`` (never ``spot_`` so retired-Spot retention never clears it).
Published text-only to the reused ``CHAT_ID_SPOT`` channel with atomic
``VIVA-HYMY-S0000001`` IDs and silent ``ChannelSeparatorHelper`` dividers.
"""
from __future__ import annotations

import html
import logging
import math
import statistics
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

from data.ourbit_spot import (
    aggregate_bars_to_2h,
    get_binance_spot_24h_tickers,
    get_binance_spot_klines,
    get_ourbit_spot_deals,
    get_ourbit_spot_depth,
    get_ourbit_spot_klines,
    get_ourbit_spot_symbols,
    is_pure_crypto_spot_asset,
)

logger = logging.getLogger("smart_money.spot_hunter")
_CARD_SEP = "━━━━━━━━━━━━━━━━━━"
_KV_STATE_KEY = "sm_spot_hunter:state_v1"
_TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))


@dataclass(frozen=True)
class SpotHunterConfig:
    enabled: bool = True
    interval_seconds: int = 900
    initial_delay_seconds: int = 120
    max_price_usd: float = 5.0
    min_score: int = 65
    cooldown_hours: float = 12.0
    max_alerts_per_2h: int = 3
    binance_top_k: int = 28
    ourbit_top_k: int = 18
    binance_min_24h_usd: float = 150_000.0
    binance_max_24h_usd: float = 250_000_000.0
    binance_min_2h_taker_buy_usd: float = 120_000.0
    ourbit_min_24h_usd: float = 40_000.0
    ourbit_max_24h_usd: float = 80_000_000.0
    ourbit_min_2h_vol_usd: float = 40_000.0
    min_vol_ratio_binance: float = 3.0
    min_taker_buy_ratio: float = 3.5
    min_taker_buy_share: float = 0.58
    min_vol_ratio_ourbit: float = 3.5
    min_ourbit_deal_buy_share: float = 0.60


@dataclass
class SpotHunterSignal:
    base: str
    symbol: str
    primary_venue: str          # "BINANCE" or "OURBIT"
    also_on_ourbit: bool
    also_on_binance: bool
    price: float
    entry_low: float
    entry_high: float
    invalidation: float
    targets: tuple[float, float, float]
    vol_2h_usd: float
    base_vol_2h_usd: float
    vol_ratio: float
    taker_buy_2h_usd: float
    base_taker_buy_2h_usd: float
    taker_buy_ratio: float
    buy_share: float            # 0..1 (Binance native taker buy; Ourbit deals proxy)
    buy_share_lift: float
    bar_return_pct: float
    dist_from_low_pct: float
    prior_range_pct: float
    upper_wick_ratio: float
    persistent_bars: int
    score: int
    grade: str                  # "A+" or "A" or "B"
    wash_guard_note: str = ""
    bid_depth_2pct_usd: float = 0.0
    spread_pct: float = 0.0
    is_live_bar: bool = False
    detected_at_ms: int = 0
    public_code: str = ""
    reasons: list[str] = field(default_factory=list)


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=False)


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
    return f"{v:.9f}".rstrip("0").rstrip(".")


def _fmt_usd(val: float) -> str:
    v = abs(float(val or 0.0))
    if v >= 1_000_000:
        return f"${v / 1_000_000:.2f}M"
    if v >= 1_000:
        return f"${v / 1_000:.1f}K"
    return f"${v:.0f}"


def _tehran_clock(ts_ms: int) -> str:
    if ts_ms <= 0:
        dt = datetime.now(_TEHRAN_TZ)
    else:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).astimezone(_TEHRAN_TZ)
    return dt.strftime("%Y-%m-%d %H:%M")


def _select_eval_bar(bars: Sequence[Mapping[str, float]], now_ms: int,
                     bar_ms: int = 7_200_000) -> tuple[int, bool]:
    """Return ``(index, is_live_bar)`` for the latest valid 2h candle."""
    if len(bars) < 2:
        return len(bars) - 1, False
    last = bars[-1]
    open_ms = int(last.get("open_time_ms") or 0)
    close_ms = int(last.get("close_time_ms") or (open_ms + bar_ms - 1))
    if now_ms >= close_ms:
        return len(bars) - 1, False
    elapsed = now_ms - open_ms
    # Use the active 2h bar once >= 45 minutes have elapsed (and scale nothing
    # artificially — raw volume must already beat the full-bar median!).
    if elapsed >= 45 * 60_000:
        return len(bars) - 1, True
    return len(bars) - 2, False


def _price_tier_bonus(price: float) -> tuple[int, str]:
    if price < 0.01:
        return 22, "زیر ۰.۰۱ دلار (ساب‌سنت)"
    if price < 0.10:
        return 18, "زیر ۰.۱۰ دلار"
    if price < 1.00:
        return 12, "زیر ۱ دلار"
    return 0, "بین ۱ تا ۵ دلار"


def _compute_spot_levels(price: float, recent_low: float,
                         bar_low: float) -> tuple[float, float, float, tuple[float, float, float]]:
    if price <= 0:
        return 0.0, 0.0, 0.0, (0.0, 0.0, 0.0)
    entry_low = price * 0.985
    entry_high = price * 1.008
    anchor_low = min(x for x in (recent_low, bar_low, price * 0.92) if x > 0)
    inv = anchor_low * 0.97
    # Clamp invalidation between -6% and -22% for clean spot structure.
    inv = max(price * 0.78, min(price * 0.94, inv))
    targets = (price * 1.15, price * 1.35, price * 1.65)
    return entry_low, entry_high, inv, targets


def evaluate_ourbit_wash_trade(
    deals: Sequence[Mapping[str, Any]],
    depth: Mapping[str, Sequence[tuple[float, float]]],
    *,
    vol_2h_usd: float,
    price: float,
    bar_return_pct: float,
    min_buy_share: float = 0.60,
) -> tuple[bool, dict[str, float | str]]:
    """Reject likely 0%-fee wash trading on Ourbit Spot using deals + orderbook."""
    if price <= 0 or abs(bar_return_pct) < 0.8:
        return False, {"reason": "no_price_impact"}
    if len(deals) < 12:
        return False, {"reason": "too_few_deals"}

    buy_usd = 0.0
    sell_usd = 0.0
    qtys: list[str] = []
    ping_pong = 0
    prev: Mapping[str, Any] | None = None
    for d in deals:
        q_usd = float(d.get("quote_usd") or 0.0)
        if d.get("is_buy"):
            buy_usd += q_usd
        else:
            sell_usd += q_usd
        qty = float(d.get("qty") or 0.0)
        if qty > 0:
            qtys.append(f"{qty:.3g}")
        if prev is not None:
            if (bool(prev.get("is_buy")) != bool(d.get("is_buy"))
                    and abs(float(prev.get("price") or 0) - float(d.get("price") or 0))
                    / price <= 0.0002):
                ping_pong += 1
        prev = d

    total_deals_usd = buy_usd + sell_usd
    if total_deals_usd < 1_500.0:
        return False, {"reason": "thin_recent_tape"}
    buy_share = buy_usd / total_deals_usd
    if buy_share < min_buy_share:
        return False, {"reason": "weak_buy_share", "buy_share": buy_share}

    top_qty_freq = (Counter(qtys).most_common(1)[0][1] / len(qtys)) if qtys else 1.0
    if top_qty_freq > 0.45:
        return False, {"reason": "repetitive_bot_size", "top_qty_freq": top_qty_freq}

    pp_ratio = ping_pong / max(1, len(deals) - 1)
    if pp_ratio > 0.60:
        return False, {"reason": "ping_pong_churn", "pp_ratio": pp_ratio}

    bids = list(depth.get("bids") or ())
    asks = list(depth.get("asks") or ())
    if not bids or not asks:
        return False, {"reason": "empty_orderbook"}
    best_bid = max(p for p, _ in bids)
    best_ask = min(p for p, _ in asks)
    mid = (best_bid + best_ask) / 2.0
    spread_pct = ((best_ask - best_bid) / mid * 100.0) if mid > 0 else 99.0
    if spread_pct > 1.8:
        return False, {"reason": "wide_spread", "spread_pct": spread_pct}

    bid_2pct = sum(p * q for p, q in bids if p >= mid * 0.98)
    ask_2pct = sum(p * q for p, q in asks if p <= mid * 1.02)
    if bid_2pct < 1_500.0:
        return False, {"reason": "shallow_bids", "bid_depth_2pct": bid_2pct}
    vol_to_depth = vol_2h_usd / max(1.0, bid_2pct + ask_2pct)
    if vol_to_depth > 180.0:
        return False, {"reason": "ghost_book_volume", "vol_to_depth": vol_to_depth}

    return True, {
        "reason": "ok",
        "buy_share": buy_share,
        "spread_pct": spread_pct,
        "bid_depth_2pct": bid_2pct,
        "ask_depth_2pct": ask_2pct,
        "vol_to_depth": vol_to_depth,
        "top_qty_freq": top_qty_freq,
    }


def score_binance_candidate(
    base: str,
    bars: Sequence[Mapping[str, float]],
    *,
    cfg: SpotHunterConfig,
    now_ms: int,
    also_on_ourbit: bool = False,
) -> SpotHunterSignal | None:
    if len(bars) < 16:
        return None
    idx, is_live = _select_eval_bar(bars, now_ms)
    if idx < 12:
        return None
    cur = bars[idx]
    prior = bars[max(0, idx - 24):idx]
    o_px = float(cur.get("open") or 0.0)
    h_px = float(cur.get("high") or 0.0)
    l_px = float(cur.get("low") or 0.0)
    c_px = float(cur.get("close") or 0.0)
    if c_px <= 0 or o_px <= 0 or c_px > cfg.max_price_usd:
        return None

    vol_2h = float(cur.get("volume_quote") or 0.0)
    tb_2h = float(cur.get("taker_buy_quote") or 0.0)
    if vol_2h <= 0 or tb_2h < cfg.binance_min_2h_taker_buy_usd:
        return None

    prior_vols = [float(b.get("volume_quote") or 0.0) for b in prior if float(b.get("volume_quote") or 0.0) > 0]
    prior_tbs = [float(b.get("taker_buy_quote") or 0.0) for b in prior if float(b.get("taker_buy_quote") or 0.0) > 0]
    prior_ratios = [
        float(b.get("taker_buy_quote") or 0.0) / float(b.get("volume_quote") or 1.0)
        for b in prior if float(b.get("volume_quote") or 0.0) > 0
    ]
    if len(prior_vols) < 10 or len(prior_tbs) < 10:
        return None
    base_vol = max(1_000.0, statistics.median(prior_vols))
    base_tb = max(500.0, statistics.median(prior_tbs))
    base_share = statistics.median(prior_ratios) if prior_ratios else 0.5

    vol_ratio = vol_2h / base_vol
    tb_ratio = tb_2h / base_tb
    buy_share = tb_2h / vol_2h
    share_lift = buy_share - base_share

    if vol_ratio < cfg.min_vol_ratio_binance:
        return None
    if tb_ratio < cfg.min_taker_buy_ratio:
        return None
    if buy_share < cfg.min_taker_buy_share or share_lift < 0.05:
        return None

    bar_ret_pct = (c_px - o_px) / o_px * 100.0
    if bar_ret_pct < 0.5 or bar_ret_pct > 24.0:
        return None

    bar_span = max(h_px - l_px, c_px * 1e-6)
    upper_wick = max(0.0, h_px - max(o_px, c_px)) / bar_span
    if upper_wick > 0.45:
        return None

    lows_win = [float(b.get("low") or 0.0) for b in prior[-24:] if float(b.get("low") or 0.0) > 0]
    highs_12 = [float(b.get("high") or 0.0) for b in prior[-12:] if float(b.get("high") or 0.0) > 0]
    lows_12 = [float(b.get("low") or 0.0) for b in prior[-12:] if float(b.get("low") or 0.0) > 0]
    if not lows_win or not highs_12 or not lows_12:
        return None
    win_low = min(lows_win)
    dist_low_pct = (c_px - win_low) / win_low * 100.0
    if dist_low_pct > 38.0:
        return None
    prior_range_pct = (max(highs_12) - min(lows_12)) / min(lows_12) * 100.0

    # Persistence: count consecutive immediately preceding bars showing buy pressure.
    persistent = 1
    for b in reversed(prior[-3:]):
        bv = float(b.get("volume_quote") or 0.0)
        btb = float(b.get("taker_buy_quote") or 0.0)
        if bv > 0 and (btb / bv) >= 0.53 and bv >= base_vol * 1.25:
            persistent += 1
        else:
            break

    # Composite score (0..100).
    score = 0
    score += min(24, int(round(10 + 10 * math.log2(max(1.0, tb_ratio / 2.5)))))
    score += min(18, int(round(8 + 8 * math.log2(max(1.0, vol_ratio / 2.2)))))
    score += min(16, int(round((buy_share - 0.54) * 100)))
    score += min(8, int(round(share_lift * 50)))
    p_bonus, _ = _price_tier_bonus(c_px)
    score += p_bonus
    if prior_range_pct <= 14.0:
        score += 8
    elif prior_range_pct <= 22.0:
        score += 4
    if persistent >= 3:
        score += 8
    elif persistent == 2:
        score += 5
    if also_on_ourbit:
        score += 4
    if dist_low_pct > 25.0:
        score -= 6
    if upper_wick > 0.30:
        score -= 5
    score = max(0, min(100, score))
    if score < cfg.min_score:
        return None

    grade = "A+" if score >= 82 else ("A" if score >= 68 else "B")
    e_lo, e_hi, inv, targets = _compute_spot_levels(c_px, win_low, l_px)
    reasons = [
        f"جهش خرید واقعی {tb_ratio:.1f} برابر میانگین",
        f"جهش حجم کل {vol_ratio:.1f} برابر میانگین",
        f"سهم خریداران تهاجمی {buy_share * 100:.1f}٪",
    ]
    if prior_range_pct <= 18.0:
        reasons.append(f"فشردگی قیمتی پیش از حرکت ({prior_range_pct:.1f}٪)")
    if persistent >= 2:
        reasons.append(f"تداوم فشار خرید در {persistent} کندل ۲ ساعته")

    return SpotHunterSignal(
        base=base.upper(),
        symbol=f"{base.upper()}USDT",
        primary_venue="BINANCE",
        also_on_ourbit=also_on_ourbit,
        also_on_binance=True,
        price=c_px,
        entry_low=e_lo,
        entry_high=e_hi,
        invalidation=inv,
        targets=targets,
        vol_2h_usd=vol_2h,
        base_vol_2h_usd=base_vol,
        vol_ratio=vol_ratio,
        taker_buy_2h_usd=tb_2h,
        base_taker_buy_2h_usd=base_tb,
        taker_buy_ratio=tb_ratio,
        buy_share=buy_share,
        buy_share_lift=share_lift,
        bar_return_pct=bar_ret_pct,
        dist_from_low_pct=dist_low_pct,
        prior_range_pct=prior_range_pct,
        upper_wick_ratio=upper_wick,
        persistent_bars=persistent,
        score=score,
        grade=grade,
        wash_guard_note="داده رسمی Taker Buy بایننس",
        is_live_bar=is_live,
        detected_at_ms=now_ms,
        reasons=reasons,
    )


def score_ourbit_candidate(
    base: str,
    hourly_bars: Sequence[Mapping[str, float]],
    *,
    deals_loader: Callable[[str], list[dict[str, Any]]],
    depth_loader: Callable[[str], dict[str, list[tuple[float, float]]]],
    cfg: SpotHunterConfig,
    now_ms: int,
) -> SpotHunterSignal | None:
    bars_2h = aggregate_bars_to_2h(hourly_bars)
    if len(bars_2h) < 12:
        return None
    idx, is_live = _select_eval_bar(bars_2h, now_ms)
    if idx < 10:
        return None
    cur = bars_2h[idx]
    prior = bars_2h[max(0, idx - 20):idx]
    o_px = float(cur.get("open") or 0.0)
    h_px = float(cur.get("high") or 0.0)
    l_px = float(cur.get("low") or 0.0)
    c_px = float(cur.get("close") or 0.0)
    vol_2h = float(cur.get("volume_quote") or 0.0)
    if c_px <= 0 or o_px <= 0 or c_px > cfg.max_price_usd:
        return None
    if vol_2h < cfg.ourbit_min_2h_vol_usd:
        return None
    prior_vols = [float(b.get("volume_quote") or 0.0) for b in prior if float(b.get("volume_quote") or 0.0) > 0]
    if len(prior_vols) < 8:
        return None
    base_vol = max(1_000.0, statistics.median(prior_vols))
    vol_ratio = vol_2h / base_vol
    if vol_ratio < cfg.min_vol_ratio_ourbit:
        return None

    bar_ret_pct = (c_px - o_px) / o_px * 100.0
    if bar_ret_pct < 1.0 or bar_ret_pct > 25.0:
        return None
    bar_span = max(h_px - l_px, c_px * 1e-6)
    upper_wick = max(0.0, h_px - max(o_px, c_px)) / bar_span
    if upper_wick > 0.40:
        return None

    lows = [float(b.get("low") or 0.0) for b in prior if float(b.get("low") or 0.0) > 0]
    highs_10 = [float(b.get("high") or 0.0) for b in prior[-10:] if float(b.get("high") or 0.0) > 0]
    lows_10 = [float(b.get("low") or 0.0) for b in prior[-10:] if float(b.get("low") or 0.0) > 0]
    if not lows or not highs_10 or not lows_10:
        return None
    win_low = min(lows)
    dist_low_pct = (c_px - win_low) / win_low * 100.0
    if dist_low_pct > 36.0:
        return None
    prior_range_pct = (max(highs_10) - min(lows_10)) / min(lows_10) * 100.0

    # Only finalists hit deals + depth endpoints!
    pair = f"{base.upper()}_USDT"
    try:
        deals = deals_loader(pair)
        depth = depth_loader(pair)
    except Exception:
        return None
    ok, wash = evaluate_ourbit_wash_trade(
        deals, depth, vol_2h_usd=vol_2h, price=c_px,
        bar_return_pct=bar_ret_pct, min_buy_share=cfg.min_ourbit_deal_buy_share,
    )
    if not ok:
        return None

    buy_share = float(wash["buy_share"])
    est_buy_2h = vol_2h * buy_share
    est_base_buy = base_vol * 0.50
    tb_ratio = est_buy_2h / max(500.0, est_base_buy)

    persistent = 1
    for b in reversed(prior[-3:]):
        if float(b.get("volume_quote") or 0.0) >= base_vol * 1.4 and float(b.get("close") or 0) >= float(b.get("open") or 0):
            persistent += 1
        else:
            break

    score = 0
    score += min(24, int(round(10 + 10 * math.log2(max(1.0, vol_ratio / 2.5)))))
    score += min(18, int(round((buy_share - 0.55) * 100)))
    score += min(10, int(round(math.log10(max(1000.0, float(wash["bid_depth_2pct"]))) * 2.2)))
    p_bonus, _ = _price_tier_bonus(c_px)
    score += p_bonus
    if prior_range_pct <= 15.0:
        score += 8
    elif prior_range_pct <= 24.0:
        score += 4
    if persistent >= 2:
        score += 6
    if float(wash["spread_pct"]) <= 0.5:
        score += 4
    # Slight conservative haircut because Ourbit taker-buy is sampled from deals.
    score = max(0, min(95, score - 2))
    if score < cfg.min_score:
        return None

    grade = "A+" if score >= 82 else ("A" if score >= 68 else "B")
    e_lo, e_hi, inv, targets = _compute_spot_levels(c_px, win_low, l_px)
    reasons = [
        f"جهش حجم کل ۲ ساعته {vol_ratio:.1f} برابر میانگین",
        f"سهم خرید معاملات اخیر {buy_share * 100:.1f}٪ (تایید فیلتر واش‌ترید)",
    ]
    if prior_range_pct <= 20.0:
        reasons.append(f"فشردگی قیمتی پیش از حرکت ({prior_range_pct:.1f}٪)")

    return SpotHunterSignal(
        base=base.upper(),
        symbol=f"{base.upper()}USDT",
        primary_venue="OURBIT",
        also_on_ourbit=True,
        also_on_binance=False,
        price=c_px,
        entry_low=e_lo,
        entry_high=e_hi,
        invalidation=inv,
        targets=targets,
        vol_2h_usd=vol_2h,
        base_vol_2h_usd=base_vol,
        vol_ratio=vol_ratio,
        taker_buy_2h_usd=est_buy_2h,
        base_taker_buy_2h_usd=est_base_buy,
        taker_buy_ratio=tb_ratio,
        buy_share=buy_share,
        buy_share_lift=buy_share - 0.50,
        bar_return_pct=bar_ret_pct,
        dist_from_low_pct=dist_low_pct,
        prior_range_pct=prior_range_pct,
        upper_wick_ratio=upper_wick,
        persistent_bars=persistent,
        score=score,
        grade=grade,
        wash_guard_note=(
            f"تایید شده (عمق ۲٪: {_fmt_usd(float(wash['bid_depth_2pct']))} · "
            f"اسپرد: {float(wash['spread_pct']):.2f}٪)"
        ),
        bid_depth_2pct_usd=float(wash["bid_depth_2pct"]),
        spread_pct=float(wash["spread_pct"]),
        is_live_bar=is_live,
        detected_at_ms=now_ms,
        reasons=reasons,
    )


def format_spot_hunter_card_fa(sig: SpotHunterSignal) -> str:
    """Format a text-only Spot Hunter card matching ``VIVA-HYPERMONEY-SIGNALS``."""
    badge = "🔥 ACCUMULATION A+" if sig.grade == "A+" else "⚡ ACCUMULATION A"
    _, price_tag = _price_tier_bonus(sig.price)
    if sig.also_on_binance and sig.also_on_ourbit:
        venue_txt = "Binance + Ourbit (موجود در اوربیت)"
    elif sig.primary_venue == "OURBIT":
        venue_txt = "Ourbit Spot (میکروکپ)"
    else:
        venue_txt = "Binance Spot"
    bar_mode = "در حال تشکیل (بالای ۴۵ دقیقه)" if sig.is_live_bar else "بسته‌شده"
    tb_label = "خرید واقعی" if sig.primary_venue == "BINANCE" else "برآورد خرید"
    inv_pct = (sig.invalidation - sig.price) / sig.price * 100.0 if sig.price > 0 else 0.0
    code = sig.public_code or "VIVA-HYMY-S0000000"

    lines = [
        "🟢 <b>VIVA-HYPERMONEY-SIGNALS · SPOT HUNTER</b>",
        f"<b>{badge}</b>",
        f"امتیاز انباشت: <b>{sig.score}/100</b>",
        _CARD_SEP,
        f"🪙 <b>{_esc(sig.symbol)}</b>",
        "📈 <b>DIRECTION: BUY (SPOT)</b>",
        f"🕒 Tehran time: {_tehran_clock(sig.detected_at_ms)}",
        f"صرافی: <b>{_esc(venue_txt)}</b>",
        f"رده قیمتی: <b>{_esc(price_tag)}</b>",
        _CARD_SEP,
        "⚡ <b>ENTRY ZONE</b>",
        f"قیمت فعلی: <code>{_fmt_price(sig.price)}</code> ({sig.bar_return_pct:+.1f}٪ در ۲ ساعت)",
        f"محدوده ورود: <code>{_fmt_price(sig.entry_low)}</code> – <code>{_fmt_price(sig.entry_high)}</code>",
        f"تایم‌فریم بررسی: <b>2H</b> ({bar_mode})",
        _CARD_SEP,
        "<b>داده‌های انباشت و خرید ۲ ساعته</b> 📊",
        f"حجم کل ۲ ساعته: <b>{_fmt_usd(sig.vol_2h_usd)}</b> (<b>{sig.vol_ratio:.1f}×</b> میانگین)",
        f"{tb_label} ۲ ساعته: <b>{_fmt_usd(sig.taker_buy_2h_usd)}</b> (<b>{sig.taker_buy_ratio:.1f}×</b> میانگین)",
        f"سهم خریداران تهاجمی: <b>{sig.buy_share * 100:.1f}٪</b>",
        f"فاصله از کف اخیر: <b>+{sig.dist_from_low_pct:.1f}٪</b> | نوسان قبلی: <b>{sig.prior_range_pct:.1f}٪</b>",
        f"تداوم فشار خرید: <b>{sig.persistent_bars} کندل ۲ ساعته</b>",
        f"فیلتر اصالت حجم: <b>{_esc(sig.wash_guard_note)}</b>",
        _CARD_SEP,
        "<b>سطح بی‌اعتباری (اسپات)</b> 🛑",
        f"حد بی‌اعتباری ساختاری: <code>{_fmt_price(sig.invalidation)}</code> ({inv_pct:.1f}٪)",
        _CARD_SEP,
        "<b>اهداف مرجع اسپات</b> 🎯",
        f"• <b>TP1:</b> <code>{_fmt_price(sig.targets[0])}</code> (+15٪)",
        f"• <b>TP2:</b> <code>{_fmt_price(sig.targets[1])}</code> (+35٪)",
        f"• <b>TP3:</b> <code>{_fmt_price(sig.targets[2])}</code> (+65٪)",
        _CARD_SEP,
        "توجه: صرفاً فرصت خرید اسپات مبتنی بر جهش واقعی خرید است (بدون اهرم).",
        f"🆔 <code>{_esc(code)}</code>",
        "شکار اسمارت مانی · <b>VIVA-MON-SPOT</b> ⚡",
    ]
    return "\n".join(lines)


class SpotHunterWorker:
    """Stateful 2-stage Spot Hunter scanner with cooldown & rate-cap guards."""

    def __init__(
        self,
        *,
        cfg: SpotHunterConfig,
        publisher: Any,
        next_code_fn: Callable[[], str],
        separator: Any = None,
        kv_get: Callable[[str, Any], Any] | None = None,
        kv_set: Callable[[str, Any], Any] | None = None,
        binance_tickers_fn=get_binance_spot_24h_tickers,
        binance_klines_fn=get_binance_spot_klines,
        ourbit_symbols_fn=get_ourbit_spot_symbols,
        ourbit_klines_fn=get_ourbit_spot_klines,
        ourbit_deals_fn=get_ourbit_spot_deals,
        ourbit_depth_fn=get_ourbit_spot_depth,
    ):
        self.cfg = cfg
        self.publisher = publisher
        self.next_code_fn = next_code_fn
        self.separator = separator
        self._kv_get = kv_get
        self._kv_set = kv_set
        self._binance_tickers = binance_tickers_fn
        self._binance_klines = binance_klines_fn
        self._ourbit_symbols = ourbit_symbols_fn
        self._ourbit_klines = ourbit_klines_fn
        self._ourbit_deals = ourbit_deals_fn
        self._ourbit_depth = ourbit_depth_fn
        self._state = self._load_state()
        self.last_error = ""

    def _load_state(self) -> dict[str, Any]:
        if self._kv_get is not None:
            try:
                raw = self._kv_get(_KV_STATE_KEY, None)
                if isinstance(raw, Mapping):
                    return {
                        "cooldowns": dict(raw.get("cooldowns") or {}),
                        "recent_ms": list(raw.get("recent_ms") or []),
                    }
            except Exception:
                pass
        return {"cooldowns": {}, "recent_ms": []}

    def _save_state(self) -> None:
        if self._kv_set is not None:
            try:
                self._kv_set(_KV_STATE_KEY, self._state)
            except Exception as exc:
                logger.warning("spot_hunter_state_save_failed error=%s", str(exc)[:160])

    def _can_emit(self, base: str, score: int, now_ms: int) -> bool:
        recent = [int(t) for t in self._state.get("recent_ms", []) if now_ms - int(t) < 7_200_000]
        self._state["recent_ms"] = recent
        if len(recent) >= int(self.cfg.max_alerts_per_2h):
            return False
        prev = self._state.get("cooldowns", {}).get(base)
        if isinstance(prev, Mapping):
            age_ms = now_ms - int(prev.get("ts") or 0)
            prev_score = int(prev.get("score") or 0)
            cd_ms = int(self.cfg.cooldown_hours * 3_600_000)
            if age_ms < cd_ms:
                if not (age_ms >= 4 * 3_600_000 and score >= prev_score + 15):
                    return False
        return True

    def scan_once(self, *, now_ms: int | None = None) -> list[SpotHunterSignal]:
        """Run one 2-stage scan and return ranked signals passing all guards."""
        now = int(now_ms or time.time() * 1000)
        ourbit_rows: list[dict[str, Any]] = []
        ourbit_bases: set[str] = set()
        try:
            ourbit_rows = list(self._ourbit_symbols() or ())
            ourbit_bases = {str(r.get("base") or "").upper() for r in ourbit_rows if r.get("base")}
        except Exception as exc:
            logger.warning("spot_hunter_ourbit_catalog_failed error=%s", str(exc)[:160])

        binance_rows: list[dict[str, Any]] = []
        binance_bases: set[str] = set()
        try:
            binance_rows = list(self._binance_tickers() or ())
            binance_bases = {str(r.get("base") or "").upper() for r in binance_rows if r.get("base")}
        except Exception as exc:
            logger.warning("spot_hunter_binance_tickers_failed error=%s", str(exc)[:160])

        found: list[SpotHunterSignal] = []

        # Stage A: Binance Vision native taker-buy scan.
        bn_pool = []
        for r in binance_rows:
            base = str(r.get("base") or "").upper()
            px = float(r.get("price") or 0.0)
            vq = float(r.get("volume_quote") or 0.0)
            rate = float(r.get("rate_24h") or 0.0)
            if not is_pure_crypto_spot_asset(base, exclude_megacaps=True):
                continue
            if px <= 0 or px > self.cfg.max_price_usd:
                continue
            if vq < self.cfg.binance_min_24h_usd or vq > self.cfg.binance_max_24h_usd:
                continue
            if rate < -0.14 or rate > 0.40:
                continue
            p_bonus, _ = _price_tier_bonus(px)
            ob_bonus = 8.0 if base in ourbit_bases else 0.0
            rank_key = max(0.0, rate * 100.0) * 1.4 + p_bonus * 0.7 + math.log10(max(1.0, vq)) * 2.0 + ob_bonus
            bn_pool.append((rank_key, base, str(r.get("symbol") or f"{base}USDT")))
        bn_pool.sort(key=lambda x: -x[0])

        for _, base, sym in bn_pool[: int(self.cfg.binance_top_k)]:
            try:
                bars = self._binance_klines(sym, interval="2h", limit=32)
            except Exception:
                continue
            sig = score_binance_candidate(
                base, bars, cfg=self.cfg, now_ms=now,
                also_on_ourbit=(base in ourbit_bases),
            )
            if sig is not None:
                found.append(sig)

        # Stage B: Ourbit Spot micro-caps not already listed on Binance.
        ob_pool = []
        for r in ourbit_rows:
            base = str(r.get("base") or "").upper()
            if not base or base in binance_bases:
                continue
            if int(r.get("status") or 0) not in {1, 2}:
                continue
            if not is_pure_crypto_spot_asset(
                base,
                full_name=str(r.get("full_name") or ""),
                concept_plate=r.get("concept_plate") or (),
                etf=bool(r.get("etf")),
                buy_fee_rate=float(r.get("buy_fee_rate") or 0.0),
                exclude_megacaps=True,
            ):
                continue
            px = float(r.get("price") or 0.0)
            vq = float(r.get("volume_quote") or 0.0)
            rate = float(r.get("rate_24h") or 0.0)
            if px <= 0 or px > self.cfg.max_price_usd:
                continue
            if vq < self.cfg.ourbit_min_24h_usd or vq > self.cfg.ourbit_max_24h_usd:
                continue
            if rate < -0.14 or rate > 0.40:
                continue
            # Skip ultra-new tokens (<18h old) — covered by Ourbit Innovation Zone.
            first_ms = int(r.get("first_open_time_ms") or r.get("open_time_ms") or 0)
            if first_ms > 0 and (now - first_ms) < 18 * 3_600_000:
                continue
            vchg = max(0.0, float(r.get("vol_change_24h_pct") or 0.0))
            p_bonus, _ = _price_tier_bonus(px)
            rank_key = min(80.0, vchg * 0.2) + max(0.0, rate * 100.0) * 1.2 + p_bonus * 0.8 + math.log10(max(1.0, vq))
            ob_pool.append((rank_key, base, str(r.get("symbol") or f"{base}_USDT")))
        ob_pool.sort(key=lambda x: -x[0])

        for _, base, pair in ob_pool[: int(self.cfg.ourbit_top_k)]:
            try:
                hourly = self._ourbit_klines(pair, interval="Min60", limit=48, now_ms=now)
            except Exception:
                continue
            sig = score_ourbit_candidate(
                base, hourly,
                deals_loader=self._ourbit_deals,
                depth_loader=self._ourbit_depth,
                cfg=self.cfg, now_ms=now,
            )
            if sig is not None:
                found.append(sig)

        found.sort(key=lambda s: (-s.score, -s.taker_buy_ratio, -s.vol_ratio))
        return found

    def step(self, *, now_ms: int | None = None, publish: bool = True) -> int:
        now = int(now_ms or time.time() * 1000)
        signals = self.scan_once(now_ms=now)
        sent = 0
        # Prune stale cooldown entries (>72h) so KV stays tiny.
        cds = self._state.setdefault("cooldowns", {})
        for k in [k for k, v in cds.items() if now - int((v or {}).get("ts") or 0) > 72 * 3_600_000]:
            cds.pop(k, None)

        for sig in signals:
            if not self._can_emit(sig.base, sig.score, now):
                continue
            if not publish or self.publisher is None:
                continue
            sig.public_code = self.next_code_fn()
            text = format_spot_hunter_card_fa(sig)
            try:
                if self.separator is not None:
                    self.separator.maybe_send_before(
                        self.publisher,
                        chat_id=str(getattr(self.publisher, "chat_id", "") or ""),
                        group_key=f"SPOT:{sig.public_code}",
                    )
                self.publisher.send(text)
                if self.separator is not None:
                    self.separator.mark_posted(
                        str(getattr(self.publisher, "chat_id", "") or ""),
                        group_key=f"SPOT:{sig.public_code}",
                    )
                cds[sig.base] = {"ts": now, "score": sig.score, "code": sig.public_code}
                self._state.setdefault("recent_ms", []).append(now)
                sent += 1
            except Exception as exc:
                self.last_error = f"send:{sig.base}:{exc}"[:300]
                logger.warning("spot_hunter_send_failed symbol=%s error=%s", sig.base, str(exc)[:180])
                break
        if sent > 0:
            self._save_state()
        return sent
