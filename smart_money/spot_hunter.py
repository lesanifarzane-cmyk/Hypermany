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
``VIVA-HYMY-S`` codes.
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
    get_binance_spot_rolling_tickers,
    get_credible_spot_metadata,
    get_ourbit_spot_deals,
    get_ourbit_spot_depth,
    get_ourbit_spot_klines,
    get_ourbit_spot_symbols,
    is_credible_spot_asset,
    is_pure_crypto_spot_asset,
)
from smart_money.card_text import bold_line_labels

logger = logging.getLogger("smart_money.spot_hunter")
_CARD_SEP = "━━━━━━━━━━━━━━━━━━"
_KV_STATE_KEY = "sm_spot_hunter:state_v1"
_KV_WATCHLIST_KEY = "sm_spot_hunter:watchlist_v1"
_TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

# Owner's default manual watchlist (the historical sample coins + IRYS).
# Overridden live by the ``sm_spot_hunter:watchlist_v1`` key in ``bot_kv``
# (no redeploy or Railway env change needed; capped at 30 symbols).
DEFAULT_WATCHLIST_BASES: tuple[str, ...] = (
    "O", "JCT", "BTW", "AT", "EVAA", "ICNT", "SAPIEN",
    "FIGHT", "INIT", "EDEN", "AKE", "ZAMA", "IRYS",
)


def normalize_watchlist(raw: Any, *, max_items: int = 30) -> list[str]:
    """Normalize a list/dict/comma-string of tickers into clean base symbols."""
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        items = raw.get("symbols") or raw.get("bases") or raw.get("tokens") or ()
    elif isinstance(raw, str):
        items = raw.replace("،", ",").replace("\n", ",").split(",")
    elif isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        s = str(it or "").strip().upper()
        for suf in ("/USDT", "_USDT", "-USDT", "USDT"):
            if s.endswith(suf) and len(s) > len(suf):
                s = s[: -len(suf)]
                break
        if not s or not s.isalnum() or len(s) > 16 or s in seen:
            continue
        if not is_pure_crypto_spot_asset(s, exclude_megacaps=True):
            continue
        seen.add(s)
        out.append(s)
        if len(out) >= int(max_items):
            break
    return out


@dataclass(frozen=True)
class SpotHunterConfig:
    enabled: bool = True
    interval_seconds: int = 900
    initial_delay_seconds: int = 120
    max_price_usd: float = 15.0
    min_score: int = 65
    cooldown_hours: float = 8.0
    max_alerts_per_2h: int = 4
    binance_top_k: int = 60
    ourbit_top_k: int = 24
    # Tier 1 (CORE): rank <= 300 & mcap >= $8M (owner rule 2026-12-19: the old
    # $50M floor hid good projects whose caps fell below $10M in the market crash).
    core_max_mcap_rank: int = 300
    core_min_mcap_usd: float = 8_000_000.0
    # Tier 2 (HIGH-GROWTH): rank <= 1200 & mcap >= $8M (5 CoinGecko pages cached 6h).
    max_mcap_rank: int = 1200
    min_mcap_usd: float = 8_000_000.0
    # Global funnel gate (owner rule 2026-12-19): CoinGecko 24h USD volume must be
    # strictly greater than $2M so the 1200-token universe stays reviewable.
    min_global_vol_usd: float = 2_000_000.0
    enable_high_growth_tier: bool = True
    use_default_watchlist: bool = False
    max_watchlist_size: int = 30
    require_credibility: bool = True
    binance_min_24h_usd: float = 500_000.0
    binance_max_24h_usd: float = 400_000_000.0
    binance_min_trade_count_24h: int = 2_000
    binance_min_median_2h_vol_usd: float = 40_000.0
    binance_min_2h_taker_buy_usd: float = 120_000.0
    ourbit_min_24h_usd: float = 250_000.0
    ourbit_max_24h_usd: float = 150_000_000.0
    ourbit_min_2h_vol_usd: float = 60_000.0
    alt_min_24h_usd: float = 150_000.0
    alt_min_2h_vol_usd: float = 45_000.0
    watchlist_min_24h_usd: float = 50_000.0
    watchlist_min_2h_vol_usd: float = 15_000.0
    ourbit_min_age_hours: float = 168.0
    min_vol_ratio_binance: float = 2.1
    min_taker_buy_ratio: float = 2.3
    min_taker_buy_share: float = 0.54
    min_share_lift_binance: float = 0.03
    persist_min_vol_ratio: float = 1.65
    persist_min_taker_buy_ratio: float = 1.80
    persist_min_buy_share: float = 0.52
    min_vol_ratio_ourbit: float = 2.6
    min_ourbit_deal_buy_share: float = 0.56
    # Explosive-run lane (owner rule: hunt real price explosions instead of
    # hiding from them once the 24h return passes +35%).
    explosive_min_rate_24h: float = 0.35
    explosive_max_rate_24h: float = 3.0
    explosive_max_price_usd: float = 60.0
    explosive_min_vol_ratio: float = 3.0
    explosive_min_buy_share: float = 0.52
    explosive_max_bar_ret_pct: float = 70.0
    # Bottom-accumulation lane (real accumulation at bottoms).
    accum_min_vol_ratio: float = 2.0
    accum_min_buy_share: float = 0.55
    accum_min_share_lift: float = 0.03
    accum_max_dist_low_pct: float = 20.0
    accum_max_rate_24h: float = 0.18
    accum_max_bar_ret_pct: float = 6.0
    # BOTTOM_ACCUM v2 (owner rule 2026-12-19): pre-explosion hunt with
    # sustained multi-bar buying and compression detection, tier-aware
    # (HIGH-GROWTH 301-1200 need stronger buy share, looser vol spikes).
    accum_progressive_bars: int = 3
    accum_progressive_buy_share: float = 0.52
    accum_progressive_vol_ratio: float = 1.3
    accum_compression_range_pct: float = 12.0
    # EXPLOSIVE forming fast-path: catch the explosion while the 2h bar is
    # still forming (max speed), on a lower but still-anomalous bar.
    explosive_forming_bar_ret_pct: float = 8.0
    explosive_forming_vol_ratio: float = 2.5
    explosive_forming_buy_share: float = 0.55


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
    mcap_rank: int = 0
    market_cap_usd: float = 0.0
    accum_mode: str = "SURGE"
    market_tier: str = "CORE"       # "CORE", "HIGH_GROWTH", or "WATCHLIST"
    is_watchlist: bool = False
    reasons: list[str] = field(default_factory=list)
    # Domino threading (owner 2026-12-21): repeats of the same base stay in
    # ONE signal thread — same unique code, reply to the previous message,
    # growth shown vs the FIRST alert.
    is_repeat: bool = False
    repeat_seq: int = 0
    first_code: str = ""
    first_alert_ms: int = 0
    first_alert_price: float = 0.0
    prev_alert_price: float = 0.0
    # Golden-signal label (owner 2026-12-21): SKYAI/STRK/VIRTUAL signature.
    golden: bool = False
    golden_score: float = 0.0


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
    if v >= 1_000_000_000:
        return f"${v / 1_000_000_000:.2f}B"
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
    # Modest preference for accessible unit prices without letting sub-cent
    # high-supply tokens drown out credible mid-cap projects.
    if price < 0.01:
        return 4, "زیر ۰.۰۱ دلار"
    if price < 0.10:
        return 6, "زیر ۰.۱۰ دلار"
    if price < 1.00:
        return 6, "زیر ۱ دلار"
    if price < 5.00:
        return 4, "بین ۱ تا ۵ دلار"
    return 0, "بالای ۵ دلار"


def _credibility_bonus(mcap_rank: int) -> int:
    r = int(mcap_rank or 0)
    if r <= 0:
        return 0
    if r <= 100:
        return 8
    if r <= 150:
        return 6
    if r <= 200:
        return 4
    if r <= 300:
        return 2
    return 0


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
    min_buy_share: float = 0.56,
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
    if total_deals_usd < 1_000.0:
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
    mcap_rank: int = 0,
    market_cap_usd: float = 0.0,
    rate_24h: float = 0.0,
) -> SpotHunterSignal | None:
    if len(bars) < 16:
        return None
    idx, is_live = _select_eval_bar(bars, now_ms)
    if idx < 12:
        return None
    cur = bars[idx]
    close_ms = int(cur.get("close_time_ms") or (int(cur.get("open_time_ms") or 0) + 7_200_000 - 1))
    if close_ms > 0 and (now_ms - close_ms) > 6 * 3_600_000:
        return None
    prior = bars[max(0, idx - 24):idx]
    o_px = float(cur.get("open") or 0.0)
    h_px = float(cur.get("high") or 0.0)
    l_px = float(cur.get("low") or 0.0)
    c_px = float(cur.get("close") or 0.0)
    if c_px <= 0 or o_px <= 0:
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
    if base_vol < float(cfg.binance_min_median_2h_vol_usd):
        return None
    base_tb = max(500.0, statistics.median(prior_tbs))
    base_share = statistics.median(prior_ratios) if prior_ratios else 0.5

    vol_ratio = vol_2h / base_vol
    tb_ratio = tb_2h / base_tb
    buy_share = tb_2h / vol_2h
    share_lift = buy_share - base_share

    bar_ret_pct = (c_px - o_px) / o_px * 100.0
    # Explosive-run lane: a parabolic 24h/2h move is exactly what we hunt, so the
    # normal anti-chase return band must not hide it (owner rule 2026-12-19).
    is_run = (
        float(rate_24h or 0.0) > float(cfg.explosive_min_rate_24h)
        or bar_ret_pct > 24.0
    )
    if is_run:
        if bar_ret_pct < 1.5 or bar_ret_pct > float(cfg.explosive_max_bar_ret_pct):
            return None
    elif bar_ret_pct < 0.5 or bar_ret_pct > 24.0:
        return None

    bar_span = max(h_px - l_px, c_px * 1e-6)
    upper_wick = max(0.0, h_px - max(o_px, c_px)) / bar_span
    if upper_wick > (0.50 if is_run else 0.45):
        return None

    # Persistence: count consecutive immediately preceding green buying bars.
    persistent = 1
    for b in reversed(prior[-3:]):
        bv = float(b.get("volume_quote") or 0.0)
        btb = float(b.get("taker_buy_quote") or 0.0)
        bo = float(b.get("open") or 0.0)
        bc = float(b.get("close") or 0.0)
        if bv > 0 and bc >= bo and (btb / bv) >= 0.515 and bv >= base_vol * 1.20:
            persistent += 1
        else:
            break

    # Progressive accumulation (v2): consecutive quiet buying bars BEFORE the
    # current one — sustained institutional-style accumulation, not one spike.
    progressive = 0
    for b in prior[::-1][:4]:
        bv = float(b.get("volume_quote") or 0.0)
        btb = float(b.get("taker_buy_quote") or 0.0)
        if (bv > 0
                and (btb / bv) >= float(cfg.accum_progressive_buy_share)
                and bv >= base_vol * float(cfg.accum_progressive_vol_ratio)):
            progressive += 1
        else:
            break

    is_surge = (
        vol_ratio >= cfg.min_vol_ratio_binance
        and tb_ratio >= cfg.min_taker_buy_ratio
        and buy_share >= cfg.min_taker_buy_share
        and share_lift >= cfg.min_share_lift_binance
    )
    is_persistent = (
        persistent >= 2
        and upper_wick <= 0.38
        and vol_ratio >= cfg.persist_min_vol_ratio
        and tb_ratio >= cfg.persist_min_taker_buy_ratio
        and buy_share >= cfg.persist_min_buy_share
        and share_lift >= 0.02
    )
    # EXPLOSIVE forming fast-path (v2): the 2h bar is still forming and has
    # already printed an anomalous 8%+ move on 2.5x+ volume and 55%+ buy
    # share -> alert NOW instead of waiting for the bar to close.
    forming_early = (
        is_live
        and not is_run
        and bar_ret_pct >= float(cfg.explosive_forming_bar_ret_pct)
        and bar_ret_pct <= float(cfg.explosive_max_bar_ret_pct)
        and vol_ratio >= float(cfg.explosive_forming_vol_ratio)
        and buy_share >= float(cfg.explosive_forming_buy_share)
    )
    is_explosive = forming_early or (
        is_run
        and vol_ratio >= float(cfg.explosive_min_vol_ratio)
        and buy_share >= float(cfg.explosive_min_buy_share)
    )
    # BOTTOM_ACCUM v2: tier-aware admission (HIGH-GROWTH small caps need a
    # stronger buyer share; their quiet volume bands are noisier).
    accum_hg = int(mcap_rank or 0) > 300
    accum_min_buy = float(cfg.accum_min_buy_share) + (0.03 if accum_hg else 0.0)
    is_bottom_accum = (
        not is_run
        and not is_surge
        and not is_persistent
        and not is_explosive
        and vol_ratio >= float(cfg.accum_progressive_vol_ratio)
        and buy_share >= accum_min_buy
        and share_lift >= float(cfg.accum_min_share_lift)
        and 0.3 <= bar_ret_pct <= float(cfg.accum_max_bar_ret_pct)
        and float(rate_24h or 0.0) <= float(cfg.accum_max_rate_24h)
    )
    if is_explosive:
        accum_mode = "EXPLOSIVE"
    elif is_surge:
        accum_mode = "SURGE"
    elif is_persistent:
        accum_mode = "PERSISTENT"
    elif is_bottom_accum:
        accum_mode = "BOTTOM_ACCUM"
    else:
        return None
    # Price ceiling: $15 keeps the small-cap focus; only a verified explosive
    # run may trade above it, up to the explosive ceiling.
    if c_px > cfg.max_price_usd:
        if accum_mode != "EXPLOSIVE" or c_px > float(cfg.explosive_max_price_usd):
            return None

    lows_win = [float(b.get("low") or 0.0) for b in prior[-24:] if float(b.get("low") or 0.0) > 0]
    highs_12 = [float(b.get("high") or 0.0) for b in prior[-12:] if float(b.get("high") or 0.0) > 0]
    lows_12 = [float(b.get("low") or 0.0) for b in prior[-12:] if float(b.get("low") or 0.0) > 0]
    if not lows_win or not highs_12 or not lows_12:
        return None
    win_low = min(lows_win)
    dist_low_pct = (c_px - win_low) / win_low * 100.0
    if accum_mode == "BOTTOM_ACCUM" and dist_low_pct > float(cfg.accum_max_dist_low_pct):
        return None
    if accum_mode != "EXPLOSIVE" and dist_low_pct > 36.0:
        return None
    prior_range_pct = (max(highs_12) - min(lows_12)) / min(lows_12) * 100.0
    accum_flags: list[str] = []
    if accum_mode == "BOTTOM_ACCUM":
        # v2 admission: single-bar spike OR sustained multi-bar buying with a
        # compressed/squeezing structure OR compression + fresh buying lift.
        single_ok = (
            vol_ratio >= float(cfg.accum_min_vol_ratio)
            and share_lift >= float(cfg.accum_min_share_lift)
        )
        progressive_ok = progressive >= (int(cfg.accum_progressive_bars) - 1)
        compression_ok = prior_range_pct <= float(cfg.accum_compression_range_pct)
        mid = max(1, len(highs_12) // 2)
        squeeze_ok = (
            len(highs_12) >= 6
            and max(highs_12[mid:]) < max(highs_12[:mid]) * 0.99
            and min(lows_12[mid:]) >= min(lows_12[:mid]) * 0.98
        )
        compression_buy_ok = (
            compression_ok
            and vol_ratio >= 1.6
            and share_lift >= float(cfg.accum_min_share_lift)
        )
        if not (single_ok or (progressive_ok and (compression_ok or squeeze_ok))
                or compression_buy_ok):
            return None
        if single_ok:
            accum_flags.append("single_spike")
        if progressive_ok:
            accum_flags.append("progressive")
        if compression_ok:
            accum_flags.append("compression")
        if squeeze_ok:
            accum_flags.append("squeeze")

    # Composite score (0..100), weighted toward buy-flow anomaly & credibility.
    score = 0
    score += min(26, int(round(12 + 11 * math.log2(max(1.0, tb_ratio / 1.7)))))
    score += min(20, int(round(10 + 9 * math.log2(max(1.0, vol_ratio / 1.5)))))
    score += min(20, int(round(max(0.0, buy_share - 0.50) * 140)))
    score += min(10, int(round(max(0.0, share_lift) * 85)))
    score += _credibility_bonus(mcap_rank)
    p_bonus, _ = _price_tier_bonus(c_px)
    score += p_bonus
    if prior_range_pct <= 14.0:
        score += 8
    elif prior_range_pct <= 22.0:
        score += 4
    if persistent >= 3:
        score += 14
    elif persistent == 2:
        score += 9
    if also_on_ourbit:
        score += 3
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
    if accum_mode == "EXPLOSIVE":
        if forming_early and not is_run:
            reasons.append(f"🚀 حرکت انفجاری در حال شکل‌گیری (بازدهی کندل {bar_ret_pct:+.1f}٪)")
        else:
            reasons.append(f"🚀 حرکت انفجاری قیمت (بازدهی ۲۴س {rate_24h * 100.0:+.1f}٪)")
    if accum_mode == "BOTTOM_ACCUM":
        reasons.append(f"انباشت واقعی در محدوده کف (فاصله از کف {dist_low_pct:.1f}٪)")
        if "progressive" in accum_flags:
            reasons.append(f"انباشت تدریجی {int(cfg.accum_progressive_bars)} کندله خریداران")
        if "squeeze" in accum_flags:
            reasons.append("فشردگی سقف‌های نزولی (squeeze پیش از حرکت)")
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
        mcap_rank=int(mcap_rank or 0),
        market_cap_usd=float(market_cap_usd or 0.0),
        accum_mode=accum_mode,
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
    mcap_rank: int = 0,
    market_cap_usd: float = 0.0,
    venue_name: str = "OURBIT",
    also_on_ourbit: bool = True,
    min_2h_vol_usd: float | None = None,
    pair_override: str = "",
    rate_24h: float = 0.0,
) -> SpotHunterSignal | None:
    bars_2h = aggregate_bars_to_2h(hourly_bars)
    if len(bars_2h) < 12:
        return None
    idx, is_live = _select_eval_bar(bars_2h, now_ms)
    if idx < 10:
        return None
    cur = bars_2h[idx]
    close_ms = int(cur.get("close_time_ms") or (int(cur.get("open_time_ms") or 0) + 7_200_000 - 1))
    if close_ms > 0 and (now_ms - close_ms) > 6 * 3_600_000:
        return None
    prior = bars_2h[max(0, idx - 20):idx]
    o_px = float(cur.get("open") or 0.0)
    h_px = float(cur.get("high") or 0.0)
    l_px = float(cur.get("low") or 0.0)
    c_px = float(cur.get("close") or 0.0)
    vol_2h = float(cur.get("volume_quote") or 0.0)
    if c_px <= 0 or o_px <= 0:
        return None
    bar_ret_pct = (c_px - o_px) / o_px * 100.0
    # Explosive-run lane: do not hide parabolic moves behind the anti-chase band.
    is_run = (
        float(rate_24h or 0.0) > float(cfg.explosive_min_rate_24h)
        or bar_ret_pct > 25.0
    )
    if c_px > cfg.max_price_usd:
        if not (is_run and c_px <= float(cfg.explosive_max_price_usd)):
            return None
    vol_floor = float(cfg.ourbit_min_2h_vol_usd if min_2h_vol_usd is None else min_2h_vol_usd)
    if vol_2h < vol_floor:
        return None
    prior_vols = [float(b.get("volume_quote") or 0.0) for b in prior if float(b.get("volume_quote") or 0.0) > 0]
    if len(prior_vols) < 8:
        return None
    base_vol = max(1_000.0, statistics.median(prior_vols))
    vol_ratio = vol_2h / base_vol
    if vol_ratio < cfg.min_vol_ratio_ourbit:
        return None

    bar_ret_pct = (c_px - o_px) / o_px * 100.0
    if is_run:
        if bar_ret_pct < 1.5 or bar_ret_pct > float(cfg.explosive_max_bar_ret_pct):
            return None
    elif bar_ret_pct < 0.3 or bar_ret_pct > 25.0:
        return None
    bar_span = max(h_px - l_px, c_px * 1e-6)
    upper_wick = max(0.0, h_px - max(o_px, c_px)) / bar_span
    if upper_wick > (0.50 if is_run else 0.40):
        return None

    lows = [float(b.get("low") or 0.0) for b in prior if float(b.get("low") or 0.0) > 0]
    highs_10 = [float(b.get("high") or 0.0) for b in prior[-10:] if float(b.get("high") or 0.0) > 0]
    lows_10 = [float(b.get("low") or 0.0) for b in prior[-10:] if float(b.get("low") or 0.0) > 0]
    if not lows or not highs_10 or not lows_10:
        return None
    win_low = min(lows)
    dist_low_pct = (c_px - win_low) / win_low * 100.0
    if not is_run and dist_low_pct > 36.0:
        return None
    prior_range_pct = (max(highs_10) - min(lows_10)) / min(lows_10) * 100.0

    # Only finalists hit deals + depth endpoints!
    pair = str(pair_override or f"{base.upper()}_USDT").strip().upper()
    vname = str(venue_name or "OURBIT").strip().upper()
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
    # EXPLOSIVE forming fast-path (v2): alert while the 2h bar is forming.
    forming_early = (
        is_live
        and not is_run
        and bar_ret_pct >= float(cfg.explosive_forming_bar_ret_pct)
        and bar_ret_pct <= float(cfg.explosive_max_bar_ret_pct)
        and vol_ratio >= float(cfg.explosive_forming_vol_ratio)
        and buy_share >= float(cfg.explosive_forming_buy_share)
    )
    accum_flags: list[str] = []
    if is_run:
        if not (
            vol_ratio >= float(cfg.explosive_min_vol_ratio)
            and buy_share >= float(cfg.explosive_min_buy_share)
        ):
            return None
        accum_mode = "EXPLOSIVE"
    elif forming_early:
        accum_mode = "EXPLOSIVE"
        accum_flags.append("forming")
    else:
        accum_hg = int(mcap_rank or 0) > 300
        accum_min_buy = float(cfg.accum_min_buy_share) + (0.03 if accum_hg else 0.0)
        if (
            vol_ratio >= float(cfg.accum_min_vol_ratio)
            and buy_share >= accum_min_buy
            and 0.3 <= bar_ret_pct <= float(cfg.accum_max_bar_ret_pct)
            and float(rate_24h or 0.0) <= float(cfg.accum_max_rate_24h)
            and dist_low_pct <= float(cfg.accum_max_dist_low_pct)
        ):
            accum_mode = "BOTTOM_ACCUM"
            accum_flags.append("single_spike")
        else:
            accum_mode = "SURGE"

    persistent = 1
    for b in reversed(prior[-3:]):
        if float(b.get("volume_quote") or 0.0) >= base_vol * 1.4 and float(b.get("close") or 0) >= float(b.get("open") or 0):
            persistent += 1
        else:
            break

    score = 0
    score += min(28, int(round(12 + 12 * math.log2(max(1.0, vol_ratio / 2.0)))))
    score += min(20, int(round(max(0.0, buy_share - 0.52) * 105)))
    score += min(10, int(round(math.log10(max(1000.0, float(wash["bid_depth_2pct"]))) * 2.2)))
    score += _credibility_bonus(mcap_rank)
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
    if accum_mode == "EXPLOSIVE":
        if forming_early and not is_run:
            reasons.append(f"🚀 حرکت انفجاری در حال شکل‌گیری (بازدهی کندل {bar_ret_pct:+.1f}٪)")
        else:
            reasons.append(f"🚀 حرکت انفجاری قیمت (بازدهی ۲۴س {rate_24h * 100.0:+.1f}٪)")
    if accum_mode == "BOTTOM_ACCUM":
        reasons.append(f"انباشت واقعی در محدوده کف (فاصله از کف {dist_low_pct:.1f}٪)")
        if "progressive" in accum_flags:
            reasons.append(f"انباشت تدریجی {int(cfg.accum_progressive_bars)} کندله خریداران")
        if "squeeze" in accum_flags:
            reasons.append("فشردگی سقف‌های نزولی (squeeze پیش از حرکت)")
    if prior_range_pct <= 20.0:
        reasons.append(f"فشردگی قیمتی پیش از حرکت ({prior_range_pct:.1f}٪)")

    return SpotHunterSignal(
        base=base.upper(),
        symbol=f"{base.upper()}USDT",
        primary_venue=vname,
        also_on_ourbit=bool(also_on_ourbit or vname == "OURBIT"),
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
        mcap_rank=int(mcap_rank or 0),
        market_cap_usd=float(market_cap_usd or 0.0),
        accum_mode=accum_mode,
        reasons=reasons,
    )


def _live_line(symbol: str, fallback: float) -> str:
    """💰 live price at SEND time (owner 2026-12-21: real, moment-accurate)."""
    try:
        from smart_money.card_text import fetch_live_price, live_price_line_fa
        return live_price_line_fa(symbol, fetch_live_price(
            str(symbol or ""), fallback=float(fallback or 0.0)))
    except Exception:
        return f"💰 <b>قیمت لایو:</b> <code>{float(fallback or 0.0):,.2f}</code>"


def format_spot_hunter_card_fa(sig: SpotHunterSignal) -> str:
    """Format a text-only Spot Hunter card matching ``VIVA-HYPERMONEY-SIGNALS``."""
    badge = "🔥 ACCUMULATION A+" if sig.grade == "A+" else "⚡ ACCUMULATION A"
    _, price_tag = _price_tier_bonus(sig.price)
    if sig.also_on_binance and sig.also_on_ourbit:
        venue_txt = "Binance + Ourbit (موجود در اوربیت)"
    elif sig.primary_venue == "GATE":
        venue_txt = "Gate.io Spot (موجود در اوربیت)" if sig.also_on_ourbit else "Gate.io Spot"
    elif sig.primary_venue == "BITGET":
        venue_txt = "Bitget Spot (موجود در اوربیت)" if sig.also_on_ourbit else "Bitget Spot"
    elif sig.primary_venue == "OURBIT":
        venue_txt = "Ourbit Spot (ارز معتبر)"
    else:
        venue_txt = "Binance Spot"
    bar_mode = "در حال تشکیل (بالای ۴۵ دقیقه)" if sig.is_live_bar else "بسته‌شده"
    tb_label = "خرید واقعی" if sig.primary_venue == "BINANCE" else "برآورد خرید"
    mode_label = {
        "PERSISTENT": "انباشت تدریجی پیوسته",
        "EXPLOSIVE": "حرکت انفجاری قیمت",
        "BOTTOM_ACCUM": "انباشت واقعی در کف",
    }.get(sig.accum_mode, "جهش خرید ۲ ساعته")
    inv_pct = (sig.invalidation - sig.price) / sig.price * 100.0 if sig.price > 0 else 0.0
    try:
        from smart_money.volume_ignite import transparency_line as _vol_ignite_line
        vol_ignite_line = _vol_ignite_line(sig.symbol)
    except Exception:
        vol_ignite_line = ""
    code = sig.public_code or "VIVA-HYMY-S0000000"
    growth_line = ""
    first_line = ""
    if sig.is_repeat and sig.first_alert_price > 0:
        delta = sig.price - sig.first_alert_price
        pct = delta / sig.first_alert_price * 100.0
        arrow = "📈" if delta >= 0 else "📉"
        word = "رشد" if delta >= 0 else "کاهش"
        growth_line = (
            f"{arrow} {word} نسبت به هشدار اول (<code>{_esc(sig.first_code)}</code>): "
            f"<b>{pct:+.1f}٪</b> ({_esc(_fmt_price(abs(delta)))})"
        )
        if sig.prev_alert_price > 0 and abs(
                sig.prev_alert_price - sig.first_alert_price) > 1e-12:
            d_prev = sig.price - sig.prev_alert_price
            p_prev = d_prev / sig.prev_alert_price * 100.0
            growth_line += (
                f"  |  نسبت به هشدار قبلی: <b>{p_prev:+.1f}٪</b>"
            )
        if sig.first_alert_ms > 0:
            first_line = (
                f"🕓 هشدار اول: <b>{_tehran_clock(sig.first_alert_ms)}</b> · "
                f"قیمت اول: <code>{_fmt_price(sig.first_alert_price)}</code>"
            )
    mcap_line = ""
    if sig.mcap_rank > 0 and sig.market_cap_usd > 0:
        mcap_line = f"🏷 رتبه بازار: <b>#{sig.mcap_rank}</b>  ·  مارکت‌کپ: <b>{_fmt_usd(sig.market_cap_usd)}</b>"
    elif sig.mcap_rank > 0:
        mcap_line = f"🏷 رتبه بازار: <b>#{sig.mcap_rank}</b>"
    elif sig.market_cap_usd > 0:
        mcap_line = f"🏷 مارکت‌کپ: <b>{_fmt_usd(sig.market_cap_usd)}</b>"

    head = ("➕ <b>VIVA-HYPERMONEY-SIGNALS · SPOT HUNTER · UPDATE "
            f"#{max(1, int(sig.repeat_seq))}</b>"
            if sig.is_repeat else "🟢 <b>VIVA-HYPERMONEY-SIGNALS · SPOT HUNTER</b>")
    lines = [
        head,
        f"<b>{badge}</b>  ·  امتیاز انباشت: <b>{sig.score}/100</b>",
        _CARD_SEP,
        f"🪙 <b>{_esc(sig.symbol)}</b>",
        _live_line(sig.symbol, sig.price),
        "📈 <b>DIRECTION: BUY (SPOT)</b>",
        f"🕒 زمان تهران: <b>{_tehran_clock(sig.detected_at_ms)}</b>",
        _CARD_SEP,
        f"🏛 صرافی: <b>{_esc(venue_txt)}</b>",
    ]
    extra_head: list[str] = []
    if sig.golden:
        extra_head.append("🥇 <b>GOLDEN SIGNAL</b>  ·  امضای حجم/گردش/شتاب SKYAI-STRK")
    if growth_line:
        extra_head.append(growth_line)
    if first_line:
        extra_head.append(first_line)
    for _idx, _line in enumerate(extra_head):
        lines.insert(2 + _idx, _line)
    if mcap_line:
        lines.append(mcap_line)
    if sig.is_watchlist:
        lines.append("⭐ <b>WATCHLIST · واچ‌لیست اختصاصی شما</b>")
    if sig.market_tier == "HIGH_GROWTH":
        lines.append("⚡ رده پروژه: <b>HIGH-GROWTH (اسمال‌کپ · ریسک بالاتر)</b>")
    lines.extend([
        f"💵 رده قیمتی: <b>{_esc(price_tag)}</b>",
        f"🧭 الگو: <b>{mode_label}</b>",
    ])
    if vol_ignite_line:
        lines.append(vol_ignite_line)
    lines.extend([
        _CARD_SEP,
        "⚡ <b>ENTRY ZONE</b>",
        f"• قیمت فعلی: <code>{_fmt_price(sig.price)}</code>  (<b>{sig.bar_return_pct:+.1f}٪</b> در ۲ ساعت)",
        f"• محدوده ورود: <code>{_fmt_price(sig.entry_low)}</code> – <code>{_fmt_price(sig.entry_high)}</code>",
        f"• تایم‌فریم بررسی: <b>2H</b> ({bar_mode})",
        _CARD_SEP,
        "📊 <b>داده‌های انباشت و خرید ۲ ساعته</b>",
        f"• حجم کل ۲ ساعته: <b>{_fmt_usd(sig.vol_2h_usd)}</b> (<b>{sig.vol_ratio:.1f}×</b> میانگین)",
        f"• {tb_label} ۲ ساعته: <b>{_fmt_usd(sig.taker_buy_2h_usd)}</b> (<b>{sig.taker_buy_ratio:.1f}×</b> میانگین)",
        f"• سهم خریداران تهاجمی: <b>{sig.buy_share * 100:.1f}٪</b>",
        f"• فاصله از کف اخیر: <b>+{sig.dist_from_low_pct:.1f}٪</b>  ·  نوسان قبلی: <b>{sig.prior_range_pct:.1f}٪</b>",
        f"• تداوم فشار خرید: <b>{sig.persistent_bars} کندل ۲ ساعته</b>",
        f"• اصالت حجم: <b>{_esc(sig.wash_guard_note)}</b>",
        _CARD_SEP,
        "🛑 <b>سطح بی‌اعتباری (اسپات)</b>",
        f"• حد بی‌اعتباری ساختاری: <code>{_fmt_price(sig.invalidation)}</code> (<b>{inv_pct:.1f}٪</b>)",
        _CARD_SEP,
        "🎯 <b>اهداف مرجع اسپات</b>",
        f"• 🥇 <b>TP1:</b> <code>{_fmt_price(sig.targets[0])}</code> (<b>+15٪</b>)",
        f"• 🥈 <b>TP2:</b> <code>{_fmt_price(sig.targets[1])}</code> (<b>+35٪</b>)",
        f"• 🥉 <b>TP3:</b> <code>{_fmt_price(sig.targets[2])}</code> (<b>+65٪</b>)",
        _CARD_SEP,
        "ℹ️ صرفاً فرصت خرید اسپات مبتنی بر جریان واقعی خرید است (بدون اهرم).",
        f"🆔 <code>{_esc(code)}</code>",
        "⚡ شکار اسمارت مانی · <b>VIVA-MON-SPOT</b>",
    ])
    return bold_line_labels("\n".join(lines))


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
        binance_rolling_2h_fn=get_binance_spot_rolling_tickers,
        binance_klines_fn=get_binance_spot_klines,
        ourbit_symbols_fn=get_ourbit_spot_symbols,
        ourbit_klines_fn=get_ourbit_spot_klines,
        ourbit_deals_fn=get_ourbit_spot_deals,
        ourbit_depth_fn=get_ourbit_spot_depth,
        credibility_fn=get_credible_spot_metadata,
        gate_tickers_fn=None,
        gate_klines_fn=None,
        gate_deals_fn=None,
        gate_depth_fn=None,
        bitget_tickers_fn=None,
        bitget_klines_fn=None,
        bitget_deals_fn=None,
        bitget_depth_fn=None,
    ):
        self.cfg = cfg
        self.publisher = publisher
        self.next_code_fn = next_code_fn
        self.separator = separator
        self._kv_get = kv_get
        self._kv_set = kv_set
        self._binance_tickers = binance_tickers_fn
        self._binance_rolling_2h = binance_rolling_2h_fn
        self._binance_klines = binance_klines_fn
        self._ourbit_symbols = ourbit_symbols_fn
        self._ourbit_klines = ourbit_klines_fn
        self._ourbit_deals = ourbit_deals_fn
        self._ourbit_depth = ourbit_depth_fn
        self._credibility = credibility_fn
        self._gate_tickers = gate_tickers_fn
        self._gate_klines = gate_klines_fn
        self._gate_deals = gate_deals_fn
        self._gate_depth = gate_depth_fn
        self._bitget_tickers = bitget_tickers_fn
        self._bitget_klines = bitget_klines_fn
        self._bitget_deals = bitget_deals_fn
        self._bitget_depth = bitget_depth_fn
        self._state = self._load_state()
        self._wl_cache: tuple[int, set[str]] = (0, set())
        self.last_error = ""
        self.last_diag: dict[str, Any] = {}

    def _load_watchlist(self, now_ms: int) -> set[str]:
        """Load manual watchlist from ``bot_kv`` (cached 10m in RAM; read-only)."""
        cached_at, cached_set = self._wl_cache
        if cached_at > 0 and (now_ms - cached_at) < 600_000:
            return cached_set
        raw = None
        if self._kv_get is not None:
            try:
                raw = self._kv_get(_KV_WATCHLIST_KEY, None)
            except Exception as exc:
                logger.warning("spot_hunter_watchlist_read_failed error=%s", str(exc)[:140])
                raw = None
        if raw is not None:
            wl = set(normalize_watchlist(raw, max_items=int(self.cfg.max_watchlist_size)))
        elif self.cfg.use_default_watchlist:
            wl = set(normalize_watchlist(DEFAULT_WATCHLIST_BASES, max_items=int(self.cfg.max_watchlist_size)))
        else:
            wl = set()
        self._wl_cache = (now_ms, wl)
        return wl

    def _classify_tier(self, rank: int, mcap: float, *, is_watchlist: bool) -> str:
        r = int(rank or 0)
        m = float(mcap or 0.0)
        if r > 0 and r <= int(self.cfg.core_max_mcap_rank) and (m <= 0 or m >= float(self.cfg.core_min_mcap_usd)):
            return "CORE"
        if r <= 0 and m >= float(self.cfg.core_min_mcap_usd):
            return "CORE"
        if (r > 0 and r <= int(self.cfg.max_mcap_rank) and m >= float(self.cfg.min_mcap_usd)):
            return "HIGH_GROWTH"
        return "WATCHLIST" if is_watchlist else "HIGH_GROWTH"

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
        # Owner rule 2026-12-19 (explosive-lane anti-spam): 8h cooldown OR at
        # most 4 alerts per pair per window — the pair budget caps the
        # score-escalation escape hatch so one pair can never flood the channel.
        window_ms = int(self.cfg.cooldown_hours * 3_600_000)
        pair_hits = [int(t) for t in (self._state.get("pair_ms", {}).get(base) or ())
                     if now_ms - int(t) < window_ms]
        if len(pair_hits) >= 4:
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
        watchlist = self._load_watchlist(now)
        eff_max_rank = (
            int(self.cfg.max_mcap_rank)
            if self.cfg.enable_high_growth_tier
            else int(self.cfg.core_max_mcap_rank)
        )
        eff_min_mcap = (
            float(self.cfg.min_mcap_usd)
            if self.cfg.enable_high_growth_tier
            else float(self.cfg.core_min_mcap_usd)
        )
        seed_cap = eff_max_rank if self.cfg.enable_high_growth_tier else 200
        cred_map: dict[str, Mapping[str, Any]] = {}
        cred_source = "disabled"
        if self.cfg.require_credibility and self._credibility is not None:
            try:
                raw_cred = self._credibility(
                    max_rank=eff_max_rank,
                    min_mcap_usd=eff_min_mcap,
                )
                if isinstance(raw_cred, Mapping):
                    cred_map = {str(k).upper(): v for k, v in raw_cred.items() if isinstance(v, Mapping)}
                first_entry = next(iter(cred_map.values()), {})
                cred_source = str(first_entry.get("source") or ("custom" if cred_map else "empty"))
            except Exception as exc:
                cred_source = "error"
                logger.warning("spot_hunter_credibility_failed error=%s", str(exc)[:160])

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

        gate_rows: list[dict[str, Any]] = []
        if self._gate_tickers is not None:
            try:
                gate_rows = list(self._gate_tickers() or ())
            except Exception as exc:
                logger.warning("spot_hunter_gate_tickers_failed error=%s", str(exc)[:160])

        bitget_rows: list[dict[str, Any]] = []
        if self._bitget_tickers is not None:
            try:
                bitget_rows = list(self._bitget_tickers() or ())
            except Exception as exc:
                logger.warning("spot_hunter_bitget_tickers_failed error=%s", str(exc)[:160])

        found: list[SpotHunterSignal] = []

        # Stage A: Binance Vision native taker-buy scan (credible + watchlist).
        eligible_bn: list[tuple[str, str, float, float, float, Mapping[str, Any]]] = []
        stale_dropped = 0
        for r in binance_rows:
            base = str(r.get("base") or "").upper()
            in_wl = base in watchlist
            px = float(r.get("price") or 0.0)
            vq = float(r.get("volume_quote") or 0.0)
            rate = float(r.get("rate_24h") or 0.0)
            close_ms = int(r.get("close_time_ms") or 0)
            if close_ms > 0 and (now - close_ms) > 6 * 3_600_000:
                stale_dropped += 1
                continue
            if not in_wl and "trade_count" in r and int(r.get("trade_count") or 0) < int(self.cfg.binance_min_trade_count_24h):
                continue
            if not is_pure_crypto_spot_asset(base, exclude_megacaps=True):
                continue
            cinfo = cred_map.get(base)
            if (self.cfg.require_credibility and not in_wl and cred_map):
                if cinfo is None:
                    continue
                if str(cinfo.get("trading_status") or "").upper() == "BREAK":
                    continue
                rank = int(cinfo.get("rank") or 0)
                mcap = float(cinfo.get("market_cap") or 0.0)
                if rank > 0 and rank > eff_max_rank:
                    continue
                if mcap > 0 and mcap < eff_min_mcap:
                    continue
                vol24 = float(cinfo.get("volume_24h") or 0.0)
                if vol24 > 0 and vol24 <= float(self.cfg.min_global_vol_usd):
                    continue
                if not is_credible_spot_asset(
                    base,
                    tags=cinfo.get("tags") or (),
                    full_name=str(cinfo.get("name") or ""),
                    mcap_rank=rank,
                    max_seed_rank=seed_cap,
                ):
                    continue
            elif not in_wl:
                # Credibility source is down/empty — fall back to the hard
                # gates (purity/rank-if-known/volume) instead of starving
                # the engine into the small fixed watchlist.
                if not is_credible_spot_asset(base, mcap_rank=100):
                    continue
            if px <= 0 or (px > self.cfg.max_price_usd and not in_wl):
                continue
            min_bn_vq = float(self.cfg.watchlist_min_24h_usd) if in_wl else float(self.cfg.binance_min_24h_usd)
            if vq < min_bn_vq or vq > self.cfg.binance_max_24h_usd:
                continue
            if not in_wl and (rate < -0.14 or rate > float(self.cfg.explosive_max_rate_24h)):
                continue
            sym = str(r.get("symbol") or f"{base}USDT")
            eligible_bn.append((base, sym, px, vq, rate, cinfo or {}))

        rolling_2h: Mapping[str, Mapping[str, Any]] = {}
        if eligible_bn and self._binance_rolling_2h is not None:
            try:
                rolling_2h = self._binance_rolling_2h(
                    [sym for _, sym, *_ in eligible_bn],
                    window_size="2h",
                ) or {}
            except Exception as exc:
                logger.warning("spot_hunter_rolling_2h_failed error=%s", str(exc)[:160])

        bn_pool = []
        for base, sym, px, vq, rate, cinfo in eligible_bn:
            p_bonus, _ = _price_tier_bonus(px)
            ob_bonus = 4.0 if base in ourbit_bases else 0.0
            rank = int(cinfo.get("rank") or 0)
            cred_bonus = _credibility_bonus(rank)
            r2 = rolling_2h.get(base)
            if isinstance(r2, Mapping) and float(r2.get("volume_quote") or 0.0) > 0:
                vol_2h = float(r2.get("volume_quote") or 0.0)
                ret_2h_pct = float(r2.get("rate") or 0.0) * 100.0
                avg_2h = max(1.0, vq / 12.0)
                est_ratio = vol_2h / avg_2h
                rank_key = (
                    min(10.0, est_ratio) * 18.0
                    + max(-3.0, min(12.0, ret_2h_pct)) * 2.5
                    + max(0.0, min(15.0, rate * 100.0)) * 0.4
                    + math.log10(max(1.0, vq)) * 2.5
                    + cred_bonus * 0.8
                    + p_bonus * 0.5
                    + ob_bonus
                )
            else:
                # Fallback if rolling 2h ticker is unavailable: avoid rewarding exhausted pumps.
                early_rate = max(0.0, min(18.0, rate * 100.0))
                rank_key = (
                    early_rate * 1.1
                    + math.log10(max(1.0, vq)) * 3.0
                    + cred_bonus * 1.2
                    + p_bonus * 0.5
                    + ob_bonus
                )
            bn_pool.append((rank_key, base, sym, cinfo, rate))
        bn_pool.sort(key=lambda x: -x[0])
        selected_bn = bn_pool[: int(self.cfg.binance_top_k)]
        selected_bn_bases = {b for _, b, _, _, _ in selected_bn}
        for item in bn_pool[int(self.cfg.binance_top_k):]:
            if item[1] in watchlist and item[1] not in selected_bn_bases:
                selected_bn.append(item)
                selected_bn_bases.add(item[1])

        bn_checked = 0
        wl_checked = 0
        for _, base, sym, cinfo, rate in selected_bn:
            in_wl = base in watchlist
            try:
                bars = self._binance_klines(sym, interval="2h", limit=32)
            except Exception:
                continue
            bn_checked += 1
            if in_wl:
                wl_checked += 1
            rank = int(cinfo.get("rank") or 0)
            mcap = float(cinfo.get("market_cap") or 0.0)
            sig = score_binance_candidate(
                base, bars, cfg=self.cfg, now_ms=now,
                also_on_ourbit=(base in ourbit_bases),
                mcap_rank=rank,
                market_cap_usd=mcap,
                rate_24h=rate,
            )
            if sig is not None:
                sig.is_watchlist = in_wl
                sig.market_tier = self._classify_tier(rank, mcap, is_watchlist=in_wl)
                found.append(sig)

        # Stage B: Non-Binance Spot — pick the SINGLE highest-volume venue among
        # Gate.io, Bitget, and Ourbit for each base so klines are fetched once.
        ourbit_meta_by_base = {str(r.get("base") or "").upper(): r for r in ourbit_rows if r.get("base")}
        best_alt: dict[str, dict[str, Any]] = {}

        def _consider_alt(row: Mapping[str, Any], venue: str) -> None:
            base = str(row.get("base") or "").upper()
            if not base or base in binance_bases:
                return
            vq = float(row.get("volume_quote") or 0.0)
            px = float(row.get("price") or 0.0)
            if vq <= 0 or px <= 0:
                return
            prev = best_alt.get(base)
            if prev is None or vq > float(prev.get("volume_quote") or 0.0):
                best_alt[base] = {**dict(row), "venue": venue, "base": base}

        for r in gate_rows:
            _consider_alt(r, "GATE")
        for r in bitget_rows:
            _consider_alt(r, "BITGET")
        for r in ourbit_rows:
            if int(r.get("status") or 0) not in {1, 2}:
                continue
            if r.get("maintain_reason") or r.get("market_order_enabled") is False:
                continue
            _consider_alt(r, "OURBIT")

        ob_pool = []
        min_age_ms = int(max(0.0, float(self.cfg.ourbit_min_age_hours)) * 3_600_000)
        for base, r in best_alt.items():
            in_wl = base in watchlist
            venue = str(r.get("venue") or "OURBIT").upper()
            ob_meta = ourbit_meta_by_base.get(base) or {}
            if venue == "OURBIT":
                assess_end = int(ob_meta.get("assess_end_time_ms") or r.get("assess_end_time_ms") or 0)
                if assess_end > now and not in_wl:
                    continue
            if not is_pure_crypto_spot_asset(
                base,
                full_name=str(ob_meta.get("full_name") or r.get("full_name") or ""),
                concept_plate=ob_meta.get("concept_plate") or r.get("concept_plate") or (),
                etf=bool(ob_meta.get("etf") or r.get("etf")),
                buy_fee_rate=float(ob_meta.get("buy_fee_rate") or r.get("buy_fee_rate") or 0.0),
                exclude_megacaps=True,
            ):
                continue
            cinfo = cred_map.get(base)
            rank = int(cinfo.get("rank") or 0) if cinfo else 0
            if self.cfg.require_credibility and not in_wl and cred_map:
                if cinfo is None:
                    continue
                if str(cinfo.get("trading_status") or "").upper() == "BREAK":
                    continue
                mcap = float(cinfo.get("market_cap") or 0.0)
                if rank > 0 and rank > eff_max_rank:
                    continue
                if mcap > 0 and mcap < eff_min_mcap:
                    continue
                vol24 = float(cinfo.get("volume_24h") or 0.0)
                if vol24 > 0 and vol24 <= float(self.cfg.min_global_vol_usd):
                    continue
            if not in_wl and not is_credible_spot_asset(
                base,
                tags=(cinfo.get("tags") or ()) if cinfo else (),
                concept_plate=ob_meta.get("concept_plate") or (),
                st_label=bool(ob_meta.get("st_label")),
                full_name=str((cinfo.get("name") if cinfo else "") or ob_meta.get("full_name") or ""),
                mcap_rank=rank or 100,
                max_seed_rank=seed_cap,
            ):
                continue
            px = float(r.get("price") or 0.0)
            vq = float(r.get("volume_quote") or 0.0)
            rate = float(r.get("rate_24h") or 0.0)
            is_run_px = rate > float(self.cfg.explosive_min_rate_24h)
            if px <= 0:
                continue
            if px > self.cfg.max_price_usd and not in_wl:
                if not (is_run_px and px <= float(self.cfg.explosive_max_price_usd)):
                    continue
            if in_wl:
                min_vq = float(self.cfg.watchlist_min_24h_usd)
            elif venue == "OURBIT":
                min_vq = float(self.cfg.ourbit_min_24h_usd)
            else:
                min_vq = float(self.cfg.alt_min_24h_usd)
            if vq < min_vq or vq > self.cfg.ourbit_max_24h_usd:
                continue
            if not in_wl and (rate < -0.14 or rate > float(self.cfg.explosive_max_rate_24h)):
                continue
            # Skip new Ourbit listings (<7d) — covered by Ourbit Innovation Zone.
            if venue == "OURBIT" and not in_wl:
                first_ms = int(ob_meta.get("first_open_time_ms") or ob_meta.get("open_time_ms") or 0)
                if first_ms > 0 and (now - first_ms) < min_age_ms:
                    continue
            vchg_pct = max(0.0, float(r.get("vol_change_24h_pct") or ob_meta.get("vol_change_24h_pct") or 0.0))
            p_bonus, _ = _price_tier_bonus(px)
            venue_bonus = 4.0 if venue in {"GATE", "BITGET"} else 0.0
            rank_key = (
                min(80.0, vchg_pct * 0.25)
                + max(0.0, min(20.0, rate * 100.0)) * 1.1
                + _credibility_bonus(rank) * 1.2
                + p_bonus * 0.5
                + math.log10(max(1.0, vq)) * 2.0
                + venue_bonus
            )
            default_pair = f"{base}USDT" if venue == "BITGET" else f"{base}_USDT"
            ob_pool.append((rank_key, base, venue, str(r.get("symbol") or default_pair), cinfo or {}, rate))
        ob_pool.sort(key=lambda x: -x[0])

        selected_alt = ob_pool[: int(self.cfg.ourbit_top_k)]
        selected_alt_bases = {b for _, b, _, _, _, _ in selected_alt}
        for item in ob_pool[int(self.cfg.ourbit_top_k):]:
            if item[1] in watchlist and item[1] not in selected_alt_bases:
                selected_alt.append(item)
                selected_alt_bases.add(item[1])

        ob_checked = 0
        for _, base, venue, pair, cinfo, rate in selected_alt:
            in_wl = base in watchlist
            try:
                if venue == "GATE" and self._gate_klines is not None and self._gate_deals is not None and self._gate_depth is not None:
                    hourly = self._gate_klines(pair, interval="1h", limit=48)
                    d_loader, dp_loader = self._gate_deals, self._gate_depth
                    min_2h = self.cfg.watchlist_min_2h_vol_usd if in_wl else self.cfg.alt_min_2h_vol_usd
                elif venue == "BITGET" and self._bitget_klines is not None and self._bitget_deals is not None and self._bitget_depth is not None:
                    hourly = self._bitget_klines(pair, granularity="1h", limit=48)
                    d_loader, dp_loader = self._bitget_deals, self._bitget_depth
                    min_2h = self.cfg.watchlist_min_2h_vol_usd if in_wl else self.cfg.alt_min_2h_vol_usd
                else:
                    venue = "OURBIT"
                    pair = f"{base}_USDT"
                    hourly = self._ourbit_klines(pair, interval="Min60", limit=48, now_ms=now)
                    d_loader, dp_loader = self._ourbit_deals, self._ourbit_depth
                    min_2h = self.cfg.watchlist_min_2h_vol_usd if in_wl else self.cfg.ourbit_min_2h_vol_usd
            except Exception:
                continue
            ob_checked += 1
            if in_wl:
                wl_checked += 1
            rank = int(cinfo.get("rank") or 0)
            mcap = float(cinfo.get("market_cap") or 0.0)
            sig = score_ourbit_candidate(
                base, hourly,
                deals_loader=d_loader,
                depth_loader=dp_loader,
                cfg=self.cfg, now_ms=now,
                mcap_rank=rank,
                market_cap_usd=mcap,
                venue_name=venue,
                also_on_ourbit=(base in ourbit_bases),
                min_2h_vol_usd=min_2h,
                pair_override=pair,
                rate_24h=rate,
            )
            if sig is not None:
                sig.is_watchlist = in_wl
                sig.market_tier = self._classify_tier(rank, mcap, is_watchlist=in_wl)
                found.append(sig)

        self.last_diag = {
            "at_ms": now,
            "cred_source": cred_source,
            "cred_count": len(cred_map),
            "bn_raw": len(binance_rows),
            "bn_stale_dropped": stale_dropped,
            "bn_eligible": len(eligible_bn),
            "bn_rolling": len(rolling_2h),
            "bn_checked": bn_checked,
            "ob_raw": len(ourbit_rows),
            "gate_raw": len(gate_rows),
            "bitget_raw": len(bitget_rows),
            "ob_eligible": len(ob_pool),
            "ob_checked": ob_checked,
            "watchlist_size": len(watchlist),
            "watchlist_checked": wl_checked,
            "hg_found": sum(1 for s in found if s.market_tier == "HIGH_GROWTH"),
            "found": len(found),
        }
        found.sort(key=lambda s: (
            -(1 if s.is_watchlist else 0),
            -(1 if s.market_tier == "CORE" else 0),
            -s.score,
            -s.taker_buy_ratio,
            -s.vol_ratio,
        ))
        return found

    def step(self, *, now_ms: int | None = None, publish: bool = True) -> int:
        now = int(now_ms or time.time() * 1000)
        signals = self.scan_once(now_ms=now)
        sent = 0
        # Prune stale cooldown entries (>72h) so KV stays tiny.
        cds = self._state.setdefault("cooldowns", {})
        for k in [k for k, v in cds.items() if now - int((v or {}).get("ts") or 0) > 72 * 3_600_000]:
            cds.pop(k, None)
        pair_ms = self._state.setdefault("pair_ms", {})
        for k in [k for k, v in pair_ms.items()
                  if not [t for t in (v or ())
                          if now - int(t) <= 72 * 3_600_000]]:
            pair_ms.pop(k, None)

        for sig in signals:
            # Golden signature (owner 2026-12-21, SKYAI/STRK/VIRTUAL audit).
            try:
                from smart_money.golden import (
                    GOLDEN_SCORE_BOOST, golden_from_spot_metrics)
                gsig = golden_from_spot_metrics(
                    vol_ratio=float(sig.vol_ratio or 0.0),
                    taker_buy_ratio=float(sig.taker_buy_ratio or 0.0),
                    buy_share=float(sig.buy_share or 0.0),
                    bar_return_pct=float(sig.bar_return_pct or 0.0),
                    persist_ratio=max(1.0, float(sig.persistent_bars or 1) / 2.0),
                )
                sig.golden = bool(gsig.get("is_golden"))
                sig.golden_score = float(gsig.get("score") or 0.0)
                if sig.golden:
                    sig.score = min(100, int(sig.score) + int(GOLDEN_SCORE_BOOST))
            except Exception:
                sig.golden = False
            if not self._can_emit(sig.base, sig.score, now):
                continue
            if not publish or self.publisher is None:
                continue
            # Domino threading (owner 2026-12-21): a repeat of the same base
            # keeps the FIRST unique code and replies to the previous message
            # of the same thread — never a new standalone card.
            first_rec = cds.get(sig.base) if isinstance(cds.get(sig.base), Mapping) else {}
            reply_to = 0
            if first_rec.get("code"):
                sig.is_repeat = True
                sig.first_code = str(first_rec.get("code") or "")
                sig.first_alert_price = float(first_rec.get("first_price")
                                              or first_rec.get("price") or 0.0)
                sig.prev_alert_price = float(first_rec.get("price") or 0.0)
                sig.first_alert_ms = int(first_rec.get("first_ts")
                                         or first_rec.get("ts") or 0)
                sig.repeat_seq = int(first_rec.get("seq") or 1) + 1
                sig.public_code = sig.first_code
                reply_to = int(first_rec.get("last_msg_id")
                               or first_rec.get("msg_id") or 0)
                # Growth vs the FIRST alert can upgrade the update to 🥇.
                if sig.first_alert_price > 0:
                    growth_pct = ((sig.price - sig.first_alert_price)
                                  / sig.first_alert_price * 100.0)
                    try:
                        from smart_money.golden import golden_signature
                        g2 = golden_signature(
                            vol_expansion=float(sig.vol_ratio or 0.0),
                            vol_sustain=1.0,
                            token_turnover=float(sig.taker_buy_ratio or 0.0),
                            price_impulse_pct=growth_pct,
                            taker_buy_share=float(sig.buy_share or 0.0),
                        )
                        if g2.get("is_golden"):
                            sig.golden = True
                    except Exception:
                        pass
            else:
                sig.public_code = self.next_code_fn()
            text = format_spot_hunter_card_fa(sig)
            try:
                if self.separator is not None and not sig.is_repeat:
                    self.separator.maybe_send_before(
                        self.publisher,
                        chat_id=str(getattr(self.publisher, "chat_id", "") or ""),
                        group_key=f"SPOT:{sig.public_code}",
                    )
                msg_id = int(self.publisher.send(
                    text, reply_to_message_id=reply_to) or 0)
                if self.separator is not None and not sig.is_repeat:
                    self.separator.mark_posted(
                        str(getattr(self.publisher, "chat_id", "") or ""),
                        group_key=f"SPOT:{sig.public_code}",
                    )
                cds[sig.base] = {
                    "ts": now,
                    "first_ts": int(first_rec.get("first_ts")
                                    or first_rec.get("ts") or now),
                    "score": sig.score,
                    "code": sig.public_code,
                    "price": float(sig.price or 0.0),
                    "first_price": float(first_rec.get("first_price")
                                         or first_rec.get("price")
                                         or sig.price or 0.0),
                    "seq": max(1, int(sig.repeat_seq or 1)),
                    "msg_id": int(first_rec.get("msg_id") or msg_id or 0) or msg_id,
                    "last_msg_id": msg_id,
                }
                pair_ms = self._state.setdefault("pair_ms", {})
                hits = [int(t) for t in (pair_ms.get(sig.base) or ())
                        if now - int(t) < int(self.cfg.cooldown_hours * 3_600_000)]
                hits.append(now)
                pair_ms[sig.base] = hits
                self._state.setdefault("recent_ms", []).append(now)
                sent += 1
            except Exception as exc:
                self.last_error = f"send:{sig.base}:{exc}"[:300]
                logger.warning("spot_hunter_send_failed symbol=%s error=%s", sig.base, str(exc)[:180])
                break
        if sent > 0:
            self._save_state()
        self.last_diag["sent"] = sent
        logger.info(
            "spot_hunter_scan cred=%s(%d) bn=%d/%d/%d stale=%d roll=%d alt=%d/%d gate=%d bg=%d wl=%d/%d hg=%d found=%d sent=%d",
            self.last_diag.get("cred_source", ""),
            int(self.last_diag.get("cred_count") or 0),
            int(self.last_diag.get("bn_checked") or 0),
            int(self.last_diag.get("bn_eligible") or 0),
            int(self.last_diag.get("bn_raw") or 0),
            int(self.last_diag.get("bn_stale_dropped") or 0),
            int(self.last_diag.get("bn_rolling") or 0),
            int(self.last_diag.get("ob_checked") or 0),
            int(self.last_diag.get("ob_eligible") or 0),
            int(self.last_diag.get("gate_raw") or 0),
            int(self.last_diag.get("bitget_raw") or 0),
            int(self.last_diag.get("watchlist_checked") or 0),
            int(self.last_diag.get("watchlist_size") or 0),
            int(self.last_diag.get("hg_found") or 0),
            len(signals),
            sent,
        )
        return sent
