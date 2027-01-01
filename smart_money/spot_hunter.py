"""Spot Smart-Money Hunter ("شکار اسمارت مانی") — Ourbit-only single-stage scanner.

Detects sustained, buy-side-only cumulative executed buy volume surges and
total 2-hour volume anomalies on low-priced pure-crypto Spot tokens listed on
Ourbit (preferring ``<$1``, especially ``<$0.10``):

- Ourbit Spot is the single venue (owner 2026-12-22: Ourbit-only collapse).
  Cached 20m ``/market/symbols`` catalog → top movers → ``Min60`` aggregated
  into ``2h`` bars → ``deals`` + ``depth`` fetched **only** for finalists,
  with a strict 0%-fee wash-trade guard (identical-size entropy, ping-pong
  alternation, book depth, spread, and minimum price-impact filter).

All state lives in RAM plus a single compact ``bot_kv`` entry prefixed
``sm_spot_hunter:`` (never ``spot_`` so retired-Spot retention never clears it).
Published text-only to the reused ``CHAT_ID_SPOT`` channel with atomic
``VIVA-HYMY-S`` codes.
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
    get_ourbit_spot_credibility,
    get_ourbit_spot_deals,
    get_ourbit_spot_depth,
    get_ourbit_spot_klines,
    get_ourbit_spot_symbols,
    is_credible_spot_asset,
    is_pure_crypto_spot_asset,
)
from smart_money.card_text import bold_line_labels, duration_fa, fetch_live_price
from smart_money import position_money

logger = logging.getLogger("smart_money.spot_hunter")
_CARD_SEP = "━━━━━━━━━━━━━━━━━━"
_KV_STATE_KEY = "sm_spot_hunter:state_v1"
_KV_WATCHLIST_KEY = "sm_spot_hunter:watchlist_v1"
_TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

# Owner's default manual watchlist (the 40-token exclusives list — EMPTY
# for now: the owner will supply the list later, 2026-12-24).
# Overridden live by the ``sm_spot_hunter:watchlist_v1`` key in ``bot_kv``
# (no redeploy or Railway env change needed; capped at 40 symbols).
DEFAULT_WATCHLIST_BASES: tuple[str, ...] = ()


def normalize_watchlist(raw: Any, *, max_items: int = 40) -> list[str]:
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
    # Owner 2026-12-25 (spot-silence audit): NO hard price cap -- the old
    # $15 ceiling was an extra gate beyond the owner's selection law
    # (>= $500k 24h volume, no upper cap) and silently excluded every
    # mid-cap above $15 from the hunter.  Price tier only ranks/scores.
    max_price_usd: float = 1_000_000_000.0
    # Owner 2026-12-25: the 65-point score gate is REMOVED from the
    # decision path (shadow-counted only, see score_ourbit_candidate).
    min_score: int = 65
    cooldown_hours: float = 8.0
    max_alerts_per_2h: int = 4
    # Owner 2026-12-25 (spot-silence audit): scan EVERY eligible symbol
    # (the pool is already filtered by the owner's >= $500k law).  The old
    # top-100 truncation missed exactly the quiet accumulators whose 24h
    # rank key had not moved yet.
    ourbit_top_k: int = 10**9
    # Tier 1 (CORE): rank <= 300 & mcap >= $8M (owner rule 2026-12-19: the old
    # $50M floor hid good projects whose caps fell below $10M in the market crash).
    core_max_mcap_rank: int = 300
    core_min_mcap_usd: float = 8_000_000.0
    # Tier 2 (HIGH-GROWTH): rank <= 1200 & mcap >= $8M (display only).
    max_mcap_rank: int = 1200
    min_mcap_usd: float = 8_000_000.0
    # Global funnel gate (owner 2026-12-24 answers): selection needs Ourbit
    # 24h volume ≥ $500k with NO upper cap — replaces the earlier $1M
    # floors and the closed $1M–$150M band theory (floor-only now).
    min_global_vol_usd: float = 500_000.0
    enable_high_growth_tier: bool = True
    use_default_watchlist: bool = False
    max_watchlist_size: int = 40
    require_credibility: bool = True
    ourbit_min_24h_usd: float = 500_000.0
    ourbit_max_24h_usd: float = 150_000_000.0  # legacy field, no longer enforced
    ourbit_min_2h_vol_usd: float = 60_000.0
    watchlist_min_24h_usd: float = 50_000.0
    watchlist_min_2h_vol_usd: float = 15_000.0
    ourbit_min_age_hours: float = 168.0
    # Owner 2026-12-25: the 2.6x 2h-volume hard gate is REMOVED (the
    # field still drives run-detection + shadow counting).
    min_vol_ratio_ourbit: float = 2.6
    min_ourbit_deal_buy_share: float = 0.56
    # Explosive-run lane (owner 2026-12-31 early-catch: شل برای اوایل انفجار)
    explosive_min_rate_24h: float = 0.35
    explosive_max_rate_24h: float = 3.0
    explosive_max_price_usd: float = 60.0
    explosive_min_vol_ratio: float = 2.2
    explosive_min_buy_share: float = 0.50
    explosive_max_bar_ret_pct: float = 70.0
    # Bottom-accumulation lane (real accumulation at bottoms) — شل شده
    accum_min_vol_ratio: float = 1.5
    accum_min_buy_share: float = 0.52
    accum_min_share_lift: float = 0.02
    accum_max_dist_low_pct: float = 28.0
    accum_max_rate_24h: float = 0.25
    accum_max_bar_ret_pct: float = 8.0
    # BOTTOM_ACCUM v2 — شکار پیش‌انفجار
    accum_progressive_bars: int = 3
    accum_progressive_buy_share: float = 0.50
    accum_progressive_vol_ratio: float = 1.15
    accum_compression_range_pct: float = 14.0
    # EXPLOSIVE forming fast-path: catch the explosion while the 2h bar is
    # still forming — thresholds lowered for EARLY catch (was 8/2.5/0.55)
    explosive_forming_bar_ret_pct: float = 3.0
    explosive_forming_vol_ratio: float = 1.8
    explosive_forming_buy_share: float = 0.52
    # Domino severe-move updates while a spot position is OPEN
    # (owner 2026-12-29): short numbered UPDATE cards under the
    # original unique code/thread, at most one per 30m per symbol.
    spot_update_move_pct: float = 7.0
    spot_update_min_interval_ms: int = 1_800_000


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
    buy_share: float            # 0..1 (Ourbit deals proxy)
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
    # Owner VIP lane (2026-12-29): True when the symbol is on the
    # owner's VIP list -- the card carries the VIP header label and
    # the signal routes to the VIP spot channel when configured.
    vip: bool = False
    # Owner spot horizon law (2026-12-29): completed DAILY volume
    # trend (last 3 completed days vs the prior 3, %) measured at
    # emit time; None = not measured (thin tape).  Diagnostic line
    # on the card -- rising completed volume + readable depth is
    # the careful-confirmation evidence for low-volume names.
    daily_vol_trend_pct: float | None = None
    # Accumulation/distribution zones (owner 2026-12-24) — pure geometry on
    # the 2h tape (spot is long-only, so LONG-biased zones).
    zone_kind: str = "ACCUMULATION"
    zone_confidence: float = 0.0
    zone_support: float = 0.0
    zone_resistance: float = 0.0
    accumulation_zone: float = 0.0
    distribution_zone: float = 0.0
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
    # Professional volume-microstructure features (owner 2026-12-29):
    # RVOL percentile in the symbol's own 2h history, eval-bar close
    # strength, ±2% book bid share, deal-delta momentum (newer vs
    # older executed tape), and the effort-vs-result absorption flag.
    vol_percentile: float = 0.0
    close_strength: float = 0.0
    depth_bid_share: float = 0.0
    delta_momentum: float = 0.0
    absorption: bool = False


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


def _fill_wash_metrics(wash: dict, deals, depth) -> None:
    """Fill MEASURED metrics when the wash check declined (owner
    2026-12-25: guard removed -- the data still feeds score/card)."""
    try:
        if wash.get("buy_share") is None:
            b = sum(float(d.get("quote_usd") or 0.0) for d in (deals or ())
                    if d.get("is_buy"))
            s = sum(float(d.get("quote_usd") or 0.0) for d in (deals or ())
                    if not d.get("is_buy"))
            wash["buy_share"] = (b / (b + s)) if (b + s) > 0 else 0.0
        bids = list((depth or {}).get("bids") or ())
        asks = list((depth or {}).get("asks") or ())
        if bids and asks and (wash.get("spread_pct") is None
                              or wash.get("bid_depth_2pct") is None):
            bb = max(p for p, _ in bids)
            ba = min(p for p, _ in asks)
            mid = (bb + ba) / 2.0
            if wash.get("spread_pct") is None:
                wash["spread_pct"] = ((ba - bb) / mid * 100.0) if mid > 0 else 0.0
            if wash.get("bid_depth_2pct") is None:
                wash["bid_depth_2pct"] = sum(
                    p * q for p, q in bids if p >= mid * 0.98) if mid > 0 else 0.0
        wash.setdefault("spread_pct", 0.0)
        wash.setdefault("bid_depth_2pct", 0.0)
    except Exception:
        pass


def spot_depth_ourbit_first(pair: str, *, fallback_fn=None):
    """Spot order book from Ourbit first (owner 2026-12-25: the card's
    depth must be THIS market's book); Binance only when Ourbit is empty."""
    try:
        from data.ourbit_spot import get_ourbit_spot_depth
        book = get_ourbit_spot_depth(pair) or {}
        if book.get("bids") and book.get("asks"):
            return book
    except Exception:
        pass
    if fallback_fn is not None:
        try:
            return fallback_fn(pair) or {"bids": [], "asks": []}
        except Exception:
            pass
    return {"bids": [], "asks": []}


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
    rejects: dict[str, int] | None = None,
) -> SpotHunterSignal | None:
    def _rej(name: str) -> None:
        if rejects is not None:
            try:
                rejects[name] = int(rejects.get(name) or 0) + 1
            except Exception:
                pass

    bars_2h = aggregate_bars_to_2h(hourly_bars)
    if len(bars_2h) < 12:
        _rej("few_2h_bars")
        return None
    idx, is_live = _select_eval_bar(bars_2h, now_ms)
    if idx < 10:
        _rej("few_2h_bars")
        return None
    cur = bars_2h[idx]
    close_ms = int(cur.get("close_time_ms") or (int(cur.get("open_time_ms") or 0) + 7_200_000 - 1))
    if close_ms > 0 and (now_ms - close_ms) > 6 * 3_600_000:
        _rej("stale_bar")
        return None
    prior = bars_2h[max(0, idx - 20):idx]
    o_px = float(cur.get("open") or 0.0)
    h_px = float(cur.get("high") or 0.0)
    l_px = float(cur.get("low") or 0.0)
    c_px = float(cur.get("close") or 0.0)
    vol_2h = float(cur.get("volume_quote") or 0.0)
    if c_px <= 0 or o_px <= 0:
        _rej("bad_price")
        return None
    bar_ret_pct = (c_px - o_px) / o_px * 100.0
    # Explosive-run lane: do not hide parabolic moves behind the anti-chase band.
    is_run = (
        float(rate_24h or 0.0) > float(cfg.explosive_min_rate_24h)
        or bar_ret_pct > 25.0
    )
    # Owner 2026-12-25 (spot silence audit): a symbol that already pumped
    # over the last TWO days can have rate_24h back under +35% while its
    # current 2h bar expands volume violently.  That expansion is itself
    # run evidence -- without it the dist-from-low anti-chase gate rejects
    # exactly the movers the hunter exists to catch.  vol_ratio needs the
    # prior median, computed here (the same median reused below).
    _vol_run = False
    _prior_vols_early = [float(b.get("volume_quote") or 0.0) for b in prior
                         if float(b.get("volume_quote") or 0.0) > 0]
    if len(_prior_vols_early) >= 8:
        _early_base = max(1_000.0, statistics.median(_prior_vols_early))
        if _early_base > 0 and (vol_2h / _early_base) >= \
                2.0 * float(cfg.min_vol_ratio_ourbit):
            _vol_run = True
    if c_px > cfg.max_price_usd:
        if not (is_run and c_px <= float(cfg.explosive_max_price_usd)):
            _rej("price_cap")
            return None
    vol_floor = float(cfg.ourbit_min_2h_vol_usd if min_2h_vol_usd is None else min_2h_vol_usd)
    if vol_2h < vol_floor:
        _rej("vol_floor_2h")
        return None
    prior_vols = [float(b.get("volume_quote") or 0.0) for b in prior if float(b.get("volume_quote") or 0.0) > 0]
    if len(prior_vols) < 8:
        _rej("few_prior_vols")
        return None
    base_vol = max(1_000.0, statistics.median(prior_vols))
    vol_ratio = vol_2h / base_vol

    # BOTTOM_ACCUM v2 (owner rule 2026-12-19) — structural pre-check for the
    # progressive compression lane: consecutive green bars above the
    # progressive-vol threshold inside a tight range. These can ride WITHOUT
    # the single-bar volume gate — the whole point of v2 is pre-explosion
    # detection. Explosive runs are never overridden by this lane.
    progressive_bars = 0
    progressive_highs: list[float] = []
    progressive_lows: list[float] = []
    for i in range(idx, idx - int(cfg.accum_progressive_bars), -1):
        _b = bars_2h[i]
        _o = float(_b.get("open") or 0.0)
        _c = float(_b.get("close") or 0.0)
        _h = float(_b.get("high") or 0.0)
        _l = float(_b.get("low") or 0.0)
        _v = float(_b.get("volume_quote") or 0.0)
        if _c >= _o and _v >= base_vol * float(cfg.accum_progressive_vol_ratio) and _l > 0.0 and _h > 0.0:
            progressive_bars += 1
            progressive_highs.append(_h)
            progressive_lows.append(_l)
        else:
            break
    progressive_range_pct = (
        (max(progressive_highs) - min(progressive_lows)) / min(progressive_lows) * 100.0
        if progressive_bars >= 2 and min(progressive_lows) > 0.0 else 0.0
    )
    progressive_pre = (
        progressive_bars >= int(cfg.accum_progressive_bars)
        and progressive_range_pct <= float(cfg.accum_compression_range_pct)
    )
    if vol_ratio < cfg.min_vol_ratio_ourbit and not (progressive_pre and not is_run):
        # Owner 2026-12-25: the 2.6x 2h-volume gate is REMOVED -- the
        # completed-volume 1.5x law + structure + depth decide.  Counted
        # shadow-wise so calibration sees what the removal lets through.
        _rej("shadow_vol_ratio_below_2_6")

    bar_ret_pct = (c_px - o_px) / o_px * 100.0
    if is_run:
        if bar_ret_pct < 1.0 or bar_ret_pct > float(cfg.explosive_max_bar_ret_pct):
            _rej("bar_ret_out_of_band")
            return None
    elif bar_ret_pct < 0.20 or bar_ret_pct > 25.0:
        _rej("bar_ret_out_of_band")
        return None
    bar_span = max(h_px - l_px, c_px * 1e-6)
    upper_wick = max(0.0, h_px - max(o_px, c_px)) / bar_span
    if upper_wick > (0.50 if is_run else 0.40):
        _rej("upper_wick")
        return None

    lows = [float(b.get("low") or 0.0) for b in prior if float(b.get("low") or 0.0) > 0]
    highs_10 = [float(b.get("high") or 0.0) for b in prior[-10:] if float(b.get("high") or 0.0) > 0]
    lows_10 = [float(b.get("low") or 0.0) for b in prior[-10:] if float(b.get("low") or 0.0) > 0]
    if not lows or not highs_10 or not lows_10:
        _rej("no_range")
        return None
    win_low = min(lows)
    dist_low_pct = (c_px - win_low) / win_low * 100.0
    # Early-catch: allow higher dist_from_low if volume itself screams run (55% was 36%)
    _dist_cap = 55.0 if (float(vol_ratio or 0) >= 2.2 or _vol_run) else 36.0
    if not is_run and not _vol_run and dist_low_pct > _dist_cap:
        _rej("dist_from_low")
        return None
    prior_range_pct = (max(highs_10) - min(lows_10)) / min(lows_10) * 100.0

    # Only finalists hit deals + depth endpoints!
    pair = str(pair_override or f"{base.upper()}_USDT").strip().upper()
    vname = str(venue_name or "OURBIT").strip().upper()
    try:
        deals = deals_loader(pair)
        depth = depth_loader(pair)
    except Exception:
        _rej("deals_depth_fetch_failed")
        return None
    ok, wash = evaluate_ourbit_wash_trade(
        deals, depth, vol_2h_usd=vol_2h, price=c_px,
        bar_return_pct=bar_ret_pct, min_buy_share=cfg.min_ourbit_deal_buy_share,
    )
    if not ok:
        # Owner 2026-12-25: the wash-trade GUARD is REMOVED -- deals/depth
        # data still feeds score and reasons, but never rejects.  The
        # owner laws (completed volume, 15m flow, depth, net side) judge.
        _rej(f"shadow_wash_{wash.get('reason') or 'reject'}")
        _fill_wash_metrics(wash, deals, depth)

    buy_share = float(wash.get("buy_share") or 0.0)
    est_buy_2h = vol_2h * buy_share
    est_base_buy = base_vol * 0.50
    tb_ratio = est_buy_2h / max(500.0, est_base_buy)

    # ── professional volume microstructure (owner 2026-12-29) ──────
    # RVOL percentile inside the symbol's own 2h history, eval-bar
    # close strength, ±2% book bid share, deal-delta momentum (newer
    # vs older executed tape) and the effort-vs-result absorption
    # flag.  Confluence features: they grade the signal (score +
    # reasons), never veto it beyond the existing laws.
    _prior_vol_list = [float(b.get("volume_quote") or 0.0) for b in prior
                       if float(b.get("volume_quote") or 0.0) > 0]
    vol_percentile = (100.0 * sum(1 for v in _prior_vol_list if v < vol_2h)
                      / len(_prior_vol_list)) if _prior_vol_list else 0.0
    _span = max(h_px - l_px, 0.0)
    close_strength = ((c_px - l_px) / _span) if _span > 0 else 0.5
    depth_bid_share = 0.0
    try:
        _bids = list((depth or {}).get("bids") or ())
        _asks = list((depth or {}).get("asks") or ())
        if _bids and _asks:
            _bb = max(p for p, _ in _bids)
            _ba = min(p for p, _ in _asks)
            _mid = (_bb + _ba) / 2.0
            _bid2 = sum(p * q for p, q in _bids if p >= _mid * 0.98)
            _ask2 = sum(p * q for p, q in _asks if p <= _mid * 1.02)
            depth_bid_share = (_bid2 / (_bid2 + _ask2)) \
                if (_bid2 + _ask2) > 0 else 0.0
    except Exception:
        depth_bid_share = 0.0
    delta_momentum = 0.0
    try:
        _ordered = sorted(deals or (),
                          key=lambda d: float(d.get("time_ms") or 0))
        _tot_q = sum(float(d.get("quote_usd") or 0.0) for d in _ordered)
        if len(_ordered) >= 12 and _tot_q > 0:
            _acc = 0.0
            _split = len(_ordered)
            for _i, _d in enumerate(_ordered):
                _acc += float(_d.get("quote_usd") or 0.0)
                if _acc >= 0.5 * _tot_q:
                    _split = _i + 1
                    break

            def _half_share(_ds) -> float:
                _b = sum(float(d.get("quote_usd") or 0.0) for d in _ds
                         if d.get("is_buy"))
                _s = sum(float(d.get("quote_usd") or 0.0) for d in _ds
                         if not d.get("is_buy"))
                return (_b / (_b + _s)) if (_b + _s) > 0 else 0.5

            delta_momentum = (_half_share(_ordered[_split:])
                              - _half_share(_ordered[:_split]))
    except Exception:
        delta_momentum = 0.0
    # Absorption (effort without result): buyers pushed the bar at
    # least +2% intraday yet it closed back at <= +1% on heavy
    # volume -- aggressive buying met passive supply.  Flagged and
    # score-penalised; the upper-wick law stays the hard gate.
    absorption = bool(
        buy_share >= 0.60 and vol_ratio >= 2.0
        and ((h_px - o_px) / o_px * 100.0 if o_px > 0 else 0.0) >= 2.0
        and bar_ret_pct <= 1.0)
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

    # Final progressive verdict (the structural check above + real buy support).
    progressive_ok = (
        progressive_pre
        and buy_share >= float(cfg.accum_progressive_buy_share)
        and not is_run
    )

    if is_run:
        if not (
            vol_ratio >= float(cfg.explosive_min_vol_ratio)
            and buy_share >= float(cfg.explosive_min_buy_share)
        ):
            _rej("run_requirements")
            return None
        accum_mode = "EXPLOSIVE"
    elif forming_early:
        accum_mode = "EXPLOSIVE"
        accum_flags.append("forming")
    elif progressive_ok:
        accum_mode = "BOTTOM_ACCUM"
        accum_flags.append("progressive")
        if len(progressive_highs) >= 2 and progressive_highs[0] < progressive_highs[1]:
            accum_flags.append("squeeze")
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
    if "progressive" in accum_flags and persistent < int(cfg.accum_progressive_bars):
        persistent = int(cfg.accum_progressive_bars)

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
    # Microstructure confluence (owner 2026-12-29).
    if vol_percentile >= 90.0:
        score += 4
    if depth_bid_share >= 0.58:
        score += 4
    if delta_momentum >= 0.10:
        score += 4
    if close_strength >= 0.75:
        score += 3
    if absorption:
        score -= 6
    if float(wash["spread_pct"]) <= 0.5:
        score += 4
    # Slight conservative haircut because Ourbit taker-buy is sampled from deals.
    score = max(0, min(95, score - 2))
    if score < cfg.min_score:
        # Owner 2026-12-25: the 65-point score gate is REMOVED -- score
        # now only grades/ranks.  Shadow-counted for calibration.
        _rej("shadow_score_below_min")

    grade = "A+" if score >= 82 else ("A" if score >= 68 else "B")
    e_lo, e_hi, inv, targets = _compute_spot_levels(c_px, win_low, l_px)
    reasons = [
        f"جهش حجم کل ۲ ساعته {vol_ratio:.1f} برابر میانگین",
        f"سهم خرید معاملات اخیر {buy_share * 100:.1f}٪ (دیل‌های اخیر اوربیت)",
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
    if vol_percentile >= 80.0:
        reasons.append(
            f"📊 رتبه درصدی حجم ۲ساعته: {vol_percentile:.0f}٪ از "
            f"تاریخچه‌ی خود نماد (RVOL percentile)")
    if depth_bid_share >= 0.58:
        reasons.append(
            f"📖 برتری عمق خرید دفتر سفارشات: {depth_bid_share * 100.0:.0f}٪ "
            f"از عمق ±۲٪")
    if delta_momentum >= 0.10:
        reasons.append(
            f"🌊 شتاب دلتای معاملات: سهم خرید نیمه جدید tape "
            f"{delta_momentum * 100.0:+.0f} واحد بالاتر از نیمه قدیمی")
    elif delta_momentum <= -0.15:
        reasons.append(
            f"🌊 ⚠ واگرایی دلتا: سهم خرید معاملات اخیر "
            f"{abs(delta_momentum) * 100.0:.0f} واحد افت کرده")
    if close_strength >= 0.75:
        reasons.append("🕯️ بسته‌شدن قوی کندل نزدیک سقف (تلاش = نتیجه)")
    if absorption:
        reasons.append(
            "⚠ جذب تلاش خریداران (absorption): پوش intraday برگشت — "
            "امتیاز کسر شد")

    # Owner law (2026-12-24): a SPOT position is only CONFIRMED when its
    # 5-minute OR 1-minute completed volume is at least 1.5x the average of
    # that same timeframe (pump-proof trimmed baseline, Ourbit-only) — the
    # check needs real candle data, never a synthetic ratio.
    try:
        from smart_money.completed_volume import completed_volume_ratios
        _cv_ratios = completed_volume_ratios(f"{base.upper()}USDT",
                                             futures=False)
    except Exception:
        _cv_ratios = None
    if not _cv_ratios:
        _rej("completed_volume_missing")
        return None
    _cv_max = max(float(_cv_ratios.get("ratio_5m") or 0.0),
                  float(_cv_ratios.get("ratio_1m") or 0.0))
    # Early-catch 2026-12-31: 1.5→1.2 hard floor; 1.2-1.5 passes with confluence
    if _cv_max < 1.2:
        _rej("completed_volume_below_1_2")
        return None
    if _cv_max < 1.5 and not (float(vol_ratio or 0) >= 1.8 or forming_early or bool(progressive_pre)):
        _rej("completed_volume_below_1_5_no_confluence")
        return None

    # Accumulation/distribution zones (owner 2026-12-24).
    try:
        from smart_money.zone_module import detect_zones as _detect_zones
        _zone_detect = _detect_zones(bars_2h, price=c_px, direction="LONG")
    except Exception:
        _zone_detect = {"kind": "ACCUMULATION", "confidence": 0.0,
                        "support": 0.0, "resistance": 0.0,
                        "accumulation_zone": 0.0, "distribution_zone": 0.0}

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
            f"عمق خرید ۲٪: {_fmt_usd(float(wash.get('bid_depth_2pct') or 0.0))} · "
            f"اسپرد: {float(wash.get('spread_pct') or 0.0):.2f}٪ · "
            f"سهم خریدیل: {buy_share * 100:.1f}٪"
        ),
        bid_depth_2pct_usd=float(wash.get("bid_depth_2pct") or 0.0),
        spread_pct=float(wash.get("spread_pct") or 0.0),
        is_live_bar=is_live,
        detected_at_ms=now_ms,
        mcap_rank=int(mcap_rank or 0),
        market_cap_usd=float(market_cap_usd or 0.0),
        accum_mode=accum_mode,
        vol_percentile=float(vol_percentile),
        close_strength=float(close_strength),
        depth_bid_share=float(depth_bid_share),
        delta_momentum=float(delta_momentum),
        absorption=bool(absorption),
        zone_kind=str(_zone_detect.get("kind") or "ACCUMULATION"),
        zone_confidence=float(_zone_detect.get("confidence") or 0.0),
        zone_support=float(_zone_detect.get("support") or 0.0),
        zone_resistance=float(_zone_detect.get("resistance") or 0.0),
        accumulation_zone=float(_zone_detect.get("accumulation_zone") or 0.0),
        distribution_zone=float(_zone_detect.get("distribution_zone") or 0.0),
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


def _zone_kind_fa(kind: Any) -> str:
    """Persian label for the accumulation/distribution zone kind."""
    k = str(kind or "ACCUMULATION").upper()
    return {"ACCUMULATION": "انباشت", "DISTRIBUTION": "توزیع",
            "NEUTRAL": "خنثی"}.get(k, k)


def render_spot_chart(bars: Sequence[Mapping[str, float]], *, symbol: str,
                      entry: float, sl: float, tps: Sequence[float],
                      live_price: float = 0.0, hits: Sequence[Any] = (),
                      final: bool = False, code: str = "") -> bytes | None:
    """Spot confirmation/final chart (owner 2026-12-29: EVERY spot
    signal gets a chart at confirmation AND at the final result).

    Candles + volume panel with entry / stop / TP levels on the dark
    house theme.  Pure data-in/data-out: returns None when the tape
    is too thin to draw honestly (<8 valid bars) so callers fall back
    to text with a warning, never a fabricated chart.
    """
    try:
        import io

        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
    except Exception:
        return None
    rows: list[tuple[float, float, float, float, float]] = []
    for b in bars or ():
        try:
            o = float(b.get("open") or 0.0)
            h = float(b.get("high") or 0.0)
            l = float(b.get("low") or 0.0)
            c = float(b.get("close") or 0.0)
            v = float(b.get("volume_quote") or b.get("volume") or 0.0)
        except Exception:
            continue
        if min(o, h, l, c) <= 0:
            continue
        rows.append((o, h, l, c, v))
    if len(rows) < 8:
        return None
    rows = rows[-48:]
    bg = "#0e1116"
    fig, (ax, axv) = plt.subplots(
        2, 1, figsize=(10, 6), sharex=True,
        gridspec_kw={"height_ratios": [3, 1], "hspace": 0.08})
    fig.patch.set_facecolor(bg)
    for _a in (ax, axv):
        _a.set_facecolor(bg)
        for _sp in _a.spines.values():
            _sp.set_visible(False)
        _a.tick_params(colors="#90a4ae", labelsize=8)
        _a.grid(True, color="#263238", lw=0.5, alpha=0.7)
    for i, (o, h, l, c, v) in enumerate(rows):
        col = "#26a69a" if c >= o else "#ef5350"
        ax.plot([i, i], [l, h], color=col, lw=0.9)
        body_h = abs(c - o) or max((h - l) * 0.02, 1e-12)
        ax.add_patch(Rectangle((i - 0.35, min(o, c)), 0.7, body_h,
                               facecolor=col, edgecolor=col))
        axv.bar(i, v, color=col, width=0.7)
    levels = []
    if entry > 0:
        levels.append((entry, "#2196f3", "ورود", "-"))
    if sl > 0:
        levels.append((sl, "#ef5350", "حد ضرر", "-"))
    for _i, _tp in enumerate([float(x or 0.0) for x in (tps or ())][:3], 1):
        if _tp > 0:
            levels.append((_tp, "#26a69a", f"TP{_i}", "--"))
    if live_price and float(live_price) > 0:
        levels.append((float(live_price), "#ffca28", "لایو", ":"))
    for _px, _col, _lbl, _ls in levels:
        ax.axhline(_px, color=_col, lw=1.1, ls=_ls, alpha=0.9)
        ax.text(len(rows) - 0.5, _px, f" {_lbl} ", color=_col, fontsize=8,
                ha="right", va="bottom",
                bbox={"facecolor": bg, "edgecolor": "none", "alpha": 0.75,
                      "pad": 1})
    _hit_set = {str(h[0]).upper() for h in (hits or ()) if h}
    _hit_txt = (" · ".join(sorted(_hit_set))) if _hit_set else ""
    ax.set_title(
        f"{str(symbol or '').upper()} · "
        f"{'نتیجه اسپات' if final else 'تأیید اسپات'}"
        + (f" · {_hit_txt}" if _hit_txt else ""),
        color="#eceff1", fontsize=11, loc="left")
    ax.set_xlim(-1, len(rows))
    # Owner unique-ID law (2026-12-29): the position's public ID is
    # stamped bottom-left INSIDE the chart canvas on every spot chart
    # (confirmation, hits, final) so the artifact itself carries it.
    _code_txt = str(code or "").strip()
    if _code_txt:
        fig.text(0.012, 0.012, _code_txt, color="#eceff1", fontsize=10,
                 fontweight="bold", ha="left", va="bottom", zorder=30,
                 bbox={"facecolor": "#263238", "edgecolor": "none",
                       "alpha": 0.85, "pad": 3})
    try:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=110, facecolor=bg,
                    bbox_inches="tight")
        plt.close(fig)
        return buf.getvalue() or None
    except Exception:
        try:
            plt.close(fig)
        except Exception:
            pass
        return None


def format_spot_update_card_fa(*, code_line: str, symbol: str, seq: int,
                               entry: float, price: float, prev_price: float,
                               sl: float, tps: Sequence[float],
                               hits: Sequence[Any], now_ms: int) -> str:
    """Short numbered domino UPDATE for an OPEN spot position (owner
    2026-12-29): severe moves only, live price + change vs the
    confirmation card and vs the previous update, TP/SL distances,
    always under the ORIGINAL unique code/thread."""
    entry = float(entry or 0.0)
    price = float(price or 0.0)
    prev = float(prev_price or entry or 0.0)
    up = price >= prev
    arrow = "📈" if up else "📉"
    vs_entry = ((price - entry) / entry * 100.0) if entry > 0 else 0.0
    vs_prev = ((price - prev) / prev * 100.0) if prev > 0 else 0.0
    hit_labels = [str(h[0]).upper() for h in (hits or ()) if h]
    tp_txt = " · ".join(
        f"{f'TP{i}'} {'✅' if f'TP{i}' in hit_labels else '—'}"
        for i in (1, 2, 3)) or "—"
    sl_txt = "—"
    if sl > 0 and price > 0:
        sl_txt = f"{(price - sl) / price * 100.0:+.1f}٪"
    lines = [
        f"🟢 <b>VSMS · آپدیت #{int(seq or 1)}</b>",
        f"🌍 <b>{_esc(symbol)}</b> · <b>لانگ</b> · حرکت شدید قیمت",
        f"{code_line}",
        f"⚡️ <b>قیمت لایو:</b> <b><code>{_fmt_price(price)}</code></b>",
        f"{arrow} نسبت به کارت تأیید: <b>{vs_entry:+.1f}٪</b>"
        f" · نسبت به آپدیت قبلی: <b>{vs_prev:+.1f}٪</b>",
        f"🎯 <b>تارگت‌ها:</b> {_esc(tp_txt)}"
        f" · 🛑 فاصله تا حد ضرر: <b>{_esc(sl_txt)}</b>",
        f"⏱ <b>زمان تهران:</b> <b>{_tehran_clock(int(now_ms or 0))}</b>",
        "⚡ <b>VSMS</b> · آپدیت دومینویی زیر پیام قبلی همین شناسه",
    ]
    return bold_line_labels("\n".join(lines))


def format_spot_hunter_card_fa(sig: SpotHunterSignal) -> str:
    """VSMS spot card -- mirrors the agreed VSM card format (owner 2026-12-25).

    Same structure/sections as the VSM flow card (completed volume →
    executed flow → depth → market quality → ALBROX structure → entry
    tools → reasons → money management), branded VSMS, with the spot
    channel and the VIVA-HYMY-S code unchanged (existing code contract).
    Every number is exact data under the new laws: real closed 5m/1m
    completed candles, real executed net from the Binance spot → Bitget
    pure subset, real scan-time depth.  Text-only publication unchanged.
    """
    badge = "🔥 ACCUMULATION A+" if sig.grade == "A+" else "⚡ ACCUMULATION A"
    mode_label = {
        "PERSISTENT": "انباشت تدریجی پیوسته",
        "EXPLOSIVE": "حرکت انفجاری قیمت",
        "BOTTOM_ACCUM": "انباشت واقعی در کف",
    }.get(sig.accum_mode, "جهش خرید ۲ ساعته")
    inv_pct = (sig.invalidation - sig.price) / sig.price * 100.0 if sig.price > 0 else 0.0
    # ── exact data sections (honest-empty on any venue failure) ──
    try:
        from smart_money.completed_volume import completed_volume_section
        vol_section = completed_volume_section(sig.symbol, futures=False)
    except Exception:
        vol_section = ""
    exec_summary = None
    try:
        from smart_money.completed_volume import executed_flow_summary
        exec_summary = executed_flow_summary(sig.symbol, futures=False)
    except Exception:
        exec_summary = None
    # Unique-ID law: never substitute a constant placeholder code --
    # codeless signals are withheld at emit time (step()); here the
    # code simply renders empty rather than a duplicate fake ID.
    code = sig.public_code or ""
    try:
        from smart_money.card_text import fetch_live_price
        live_px = float(fetch_live_price(
            sig.symbol, fallback=float(sig.price or 0.0)) or 0.0)
    except Exception:
        live_px = float(sig.price or 0.0)
    # repeat/update context (existing spot law, kept verbatim)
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
            d_prev = sig.price - sig.first_alert_price
            p_prev = d_prev / sig.first_alert_price * 100.0
            growth_line += (
                f"  |  نسبت به هشدار قبلی: <b>{p_prev:+.1f}٪</b>"
            )
        if sig.first_alert_ms > 0:
            first_line = (
                f"🕓 هشدار اول: <b>{_tehran_clock(sig.first_alert_ms)}</b> · "
                f"قیمت اول: <code>{_fmt_price(sig.first_alert_price)}</code>"
            )
    # Owner spot horizon law (2026-12-29): spot is mid/long-term only
    # (4h/daily/weekly) -- no short-term framing on the card.
    style_tf = f" · <b>{_esc(sig.grade or 'A')} · میان‌مدت/بلندمدت (4H/1D/1W)</b>"
    _hdr_vip = " · <b>پوزیشن VIP VSMS</b>" if getattr(sig, "vip", False) else ""
    head = ("🟢 <b>VSMS · جریان سفارشات اسپات</b>" + _hdr_vip
            + (f" · <b>UPDATE #{max(1, int(sig.repeat_seq))}</b>"
               if sig.is_repeat else ""))
    lines = [
        head,
        f"🌍 <b>{_esc(sig.symbol)}</b> · <b>لانگ</b>{style_tf} (<b>{mode_label}</b>)",
    ]
    if growth_line:
        lines.append(growth_line)
    if first_line:
        lines.append(first_line)
    if vol_section:
        lines.append(vol_section)
    # Owner 2026-12-25 clarification: real net buy/sell lines stay (spot
    # chain: Binance spot → Bitget; honest dash, never fabricated).
    try:
        from smart_money.completed_volume import buy_sell_net
        for _iv in ("5m", "1m", "1h"):
            _n = buy_sell_net(sig.symbol, interval=_iv, futures=False)
            if _n:
                lines.append(
                    f"💰 <b>خالص خرید/فروش {_iv}:</b> "
                    f"خرید <b>{_fmt_usd(_n['buy_usd'])}</b> / فروش "
                    f"<b>{_fmt_usd(_n['sell_usd'])}</b> "
                    f"(خالص <b>{'+' if _n['net_usd'] >= 0 else '-'}"
                    f"{_fmt_usd(abs(_n['net_usd']))}</b> · "
                    f"{_n['buy_share'] * 100.0:.0f}٪ خریدار · "
                    f"{str(_n['source'] or '—')})")
            else:
                lines.append(f"💰 <b>خالص خرید/فروش {_iv}:</b> —")
    except Exception:
        pass
    if sig.golden:
        lines.append("🥇 <b>GOLDEN SIGNAL</b>")
    lines.append(
        f"⚡️ <b>قیمت لایو:</b> <b><code>{live_px:.6g}</code></b>")
    lines.append("━" * 20)
    lines.append("")
    # ── executed flow (Binance spot → Bitget, pure subset) ──
    lines.append("📊 <b>جریان اجرایی (انجام‌شده)</b>")
    if exec_summary and (float(exec_summary.get("buy_15m_usd") or 0.0)
                         + float(exec_summary.get("sell_15m_usd") or 0.0)) > 0:
        lines.append(
            f"• <b>خرید/فروش ۱۵ دقیقه:</b> خرید "
            f"<b>{_fmt_usd(float(exec_summary.get('buy_15m_usd') or 0.0))}</b> / فروش "
            f"<b>{_fmt_usd(float(exec_summary.get('sell_15m_usd') or 0.0))}</b> "
            f"(<b>{float(exec_summary.get('buy_share_15m') or 0.5) * 100.0:.1f}٪ خریدار</b>)")
        lines.append(
            f"• <b>دلتای حجم ۱ ساعته:</b> "
            f"<b>{_fmt_usd(float(exec_summary.get('cvd_1h_usd') or 0.0))}</b>")
    else:
        lines.append("• <b>خرید/فروش ۱۵ دقیقه:</b> — تفکیک اجرایی در دسترس نیست")
        lines.append("• <b>دلتای حجم ۱ ساعته:</b> —")
    _vr = (float(exec_summary.get("vol_ratio") or 0.0) if exec_summary
           else float(sig.vol_ratio or 0.0))
    lines.append(f"• <b>نسبت حجم آخرین کندل به میانه:</b> <b>{_vr:.1f}×</b>")
    lines.append("")
    # ── order-book depth (scan-time, real Ourbit spot book) ──
    lines.append("📖 <b>دفتر سفارشات</b>")
    if float(sig.bid_depth_2pct_usd or 0.0) > 0:
        _depth_line = (f"• <b>عمق خرید ۲٪:</b> "
                       f"<b>{_fmt_usd(float(sig.bid_depth_2pct_usd))}</b>")
        if float(sig.spread_pct or 0.0) > 0:
            _depth_line += f" · <b>اسپرد:</b> <b>{float(sig.spread_pct):.3f}٪</b>"
        if float(sig.depth_bid_share or 0.0) > 0:
            _depth_line += (
                f" · <b>سهم عمق خرید:</b> "
                f"<b>{float(sig.depth_bid_share) * 100.0:.0f}٪</b>")
        lines.append(_depth_line)
    else:
        lines.append("• <b>عمق دفتر سفارشات:</b> در دسترس نیست — بدون سویه‌ی "
                     "عمق منتشر شد")
    lines.append("")
    # ── market quality (spot adaptation: real 2h volume + cap/rank) ──
    _, price_tag = _price_tier_bonus(sig.price)
    lines.append("📈 <b>کیفیت بازار</b>")
    _q_line = (f"• <b>حجم ۲ ساعته:</b> <b>{_fmt_usd(float(sig.vol_2h_usd or 0.0))}</b>"
               f" · <b>رده قیمتی:</b> <b>{_esc(price_tag)}</b>")
    lines.append(_q_line)
    # Owner spot horizon diagnostics (2026-12-29): completed-volume
    # trend on the daily frame + order-book depth -- the careful
    # confirmation evidence, especially for low-volume names.
    _dvt = getattr(sig, "daily_vol_trend_pct", None)
    if _dvt is not None:
        try:
            _dvt_f = float(_dvt)
            _dvt_word = ("روند صعودی حجم تکمیل‌شده" if _dvt_f > 2.0
                         else "روند نزولی حجم تکمیل‌شده" if _dvt_f < -2.0
                         else "حجم تکمیل‌شده روزانه پایدار")
            lines.append(
                f"• <b>روند حجم تکمیل‌شده روزانه (۳ روز اخیر در برابر ۳ روز قبل):</b> "
                f"<b>{_dvt_f:+.1f}٪</b> · {_dvt_word}")
        except Exception:
            pass
    if float(getattr(sig, "bid_depth_2pct_usd", 0.0) or 0.0) > 0:
        lines.append(
            f"• <b>عمق خرید ۲٪ دفتر سفارشات:</b> "
            f"<b>{_fmt_usd(float(sig.bid_depth_2pct_usd or 0.0))}</b>")
    _venue_txt = ("Ourbit Spot (ارز معتبر)" if str(sig.primary_venue or "").upper()
                  == "OURBIT" else "Binance → Ourbit Spot")
    lines.append(f"• <b>صرافی:</b> <b>{_esc(_venue_txt)}</b>")
    if sig.mcap_rank > 0 and sig.market_cap_usd > 0:
        lines.append(f"• <b>رتبه بازار:</b> <b>#{sig.mcap_rank}</b> · "
                     f"<b>مارکت‌کپ:</b> <b>{_fmt_usd(sig.market_cap_usd)}</b>")
    elif sig.mcap_rank > 0:
        lines.append(f"• <b>رتبه بازار:</b> <b>#{sig.mcap_rank}</b>")
    elif sig.market_cap_usd > 0:
        lines.append(f"• <b>مارکت‌کپ:</b> <b>{_fmt_usd(sig.market_cap_usd)}</b>")
    lines.append("")
    # ── ALBROX structure ──
    lines.append("🧩 <b>ساختار البروکس</b>")
    _ztop = float(sig.zone_resistance or 0.0) or float(sig.entry_high or 0.0)
    _zbot = float(sig.zone_support or 0.0) or float(sig.entry_low or 0.0)
    lines.append(f"• <b>ناحیه:</b> سقف <code>{_fmt_price(_ztop)}</code> / "
                 f"کف <code>{_fmt_price(_zbot)}</code>")
    lines.append(f"• <b>انباشت/توزیع:</b> <code>{_zone_kind_fa(sig.zone_kind)}</code> · "
                 f"اطمینان <code>{float(sig.zone_confidence or 0.0) * 100.0:.0f}٪</code>")
    _sr = f"• <b>حمایت/مقاومت:</b> <code>{_fmt_price(sig.zone_support)}</code>"
    if sig.zone_resistance > 0:
        _sr += f" / <code>{_fmt_price(sig.zone_resistance)}</code>"
    lines.append(_sr)
    lines.append(f"• <b>نوسان قبلی:</b> <b>{float(sig.prior_range_pct or 0.0):.1f}٪</b> · "
                 f"<b>فاصله از کف اخیر:</b> <b>+{float(sig.dist_from_low_pct or 0.0):.1f}٪</b>")
    lines.append("")
    # ── entry / exit tools ──
    lines.append("🎯 <b>ابزار ورود و خروج (قوانین فعلی مدیریت سرمایه)</b>")
    lines.append(f"• <b>ورود:</b> <b><code>{_fmt_price(sig.entry_low)} – "
                 f"{_fmt_price(sig.entry_high)}</code></b>")
    lines.append(f"• <b>حد ضرر:</b> <b><code>{_fmt_price(sig.invalidation)}</code></b> "
                 f"(<b>{inv_pct:.1f}٪</b>)")
    _tgts = list(sig.targets or ())
    if len(_tgts) >= 3:
        lines.append(f"• <b>اهداف:</b> <b><code>{_fmt_price(_tgts[0])}</code></b> / "
                     f"<b><code>{_fmt_price(_tgts[1])}</code></b> / "
                     f"<b><code>{_fmt_price(_tgts[2])}</code></b>")
    lines.append("• <b>حد ضرر شناور:</b> غیرفعال (اسپات)")
    if float(sig.invalidation or 0.0) > 0:
        lines.append(
            f"• <b>شرط ورود:</b> حفظ قیمت بالای <code>{_fmt_price(sig.invalidation)}</code> "
            f"و ادامه فشار خرید در کندل بعدی — ورود صرفاً پیشنهاد تحلیلی است")
    lines.append("")
    # ── reasons ──
    lines.append("📋 <b>دلایل</b>")
    _reasons = list(sig.reasons or ())
    for _r in _reasons:
        lines.append(f"• {_r}")
    lines.append(f"• <b>{badge}</b> · امتیاز انباشت: <b>{sig.score}/100</b>")
    lines.append(
        f"• خرید تهاجمی ۲ ساعته: <b>{_fmt_usd(float(sig.taker_buy_2h_usd or 0.0))}</b> "
        f"(<b>{float(sig.taker_buy_ratio or 0.0):.1f}×</b> میانگین) · "
        f"سهم خریداران تهاجمی: <b>{float(sig.buy_share or 0.0) * 100.0:.1f}٪</b>")
    lines.append(f"• تداوم فشار خرید: <b>{int(sig.persistent_bars or 0)} کندل ۲ ساعته</b>")
    if sig.wash_guard_note:
        lines.append(f"• کیفیت بازار (عمق/اسپرد اوربیت): <b>{_esc(sig.wash_guard_note)}</b>")
    if sig.is_watchlist:
        lines.append("• ⭐ <b>WATCHLIST · واچ‌لیست اختصاصی شما</b>")
    if sig.market_tier == "HIGH_GROWTH":
        lines.append("• ⚡ رده پروژه: <b>HIGH-GROWTH (اسمال‌کپ · ریسک بالاتر)</b>")
    # ── money management (shared law, no leverage on spot) ──
    try:
        from smart_money import position_money
        _entry_mid = ((float(sig.entry_low or 0.0) + float(sig.entry_high or 0.0)) / 2.0
                      if float(sig.entry_low or 0.0) > 0
                      and float(sig.entry_high or 0.0) > 0
                      else float(sig.price or 0.0))
        _money = position_money.money_block_lines(
            entry=_entry_mid, stop=float(sig.invalidation or 0.0),
            targets=[float(x) for x in _tgts if float(x) > 0],
            direction="LONG", e2=None, leverage=None,
            header="مدیریت سرمایه (اسپات)")
        lines.extend([""] + _money)
    except Exception:
        pass
    lines += [
        "",
        f"⏱ <b>زمان تهران:</b> <b>{_tehran_clock(sig.detected_at_ms)}</b>",
        f"🆔 <code>{_esc(code)}</code>",
        "⚡ <b>VSMS</b> · Viva Smart Money Spot · شکار اسمارت مانی",
    ]
    return bold_line_labels("\n".join(lines))

def _pfmt_spot(value: float) -> str:
    return f"{float(value or 0.0):.6g}"


def format_spot_result_card_fa(*, code_line: str, symbol: str, entry: float,
                               sl: float, tps: Sequence[float],
                               hits: Sequence[Any], price: float,
                               opened_ms: int, now_ms: int, final: bool,
                               reason: str = "") -> str:
    """Spot TP-hit / final result card — ORIGINAL ALBROX win-rate format
    adapted for spot (owner 2026-12-26: results ONLY in the bot DM, never
    the spot channel).  $100 position, no leverage."""
    tps = [float(x or 0.0) for x in (tps or ())]
    hit_labels = [str(h[0]).upper() for h in (hits or ()) if h]
    margin = 200.0
    timing = [
        "⏰️ <b>زمان‌ها — ایران</b>",
        (f"• تایید سیگنال: <b>{_tehran_clock(int(opened_ms))}</b>"
         if opened_ms else "• تایید سیگنال: —"),
        (f"• مدت پوزیشن: <b>{duration_fa(int(now_ms) - int(opened_ms))}</b>"
         if opened_ms else "• مدت پوزیشن: —"),
        f"• این رویداد: <b>{_tehran_clock(int(now_ms))}</b>",
    ]
    if not final:
        lbl = hit_labels[-1] if hit_labels else "TP1"
        idx = {"TP1": 0, "TP2": 1, "TP3": 2}.get(lbl, 0)
        plan = position_money.exit_plan("LONG", entry, tps, position=margin)
        row = plan[idx] if idx < len(plan) else {}
        leg_pct = float(row.get("leg_pct") or position_money.exit_leg_pct(idx))
        leg_pnl = float(row.get("pnl_usd") or 0.0)
        leg_px = tps[idx] if idx < len(tps) and tps[idx] > 0 else float(price or 0.0)
        move_pct = (leg_px - entry) / entry * 100.0 if entry > 0 else 0.0
        lines = [
            f"🎯 <b>{lbl} HIT</b>   {code_line}",
            "",
            "🏷 <b>VSMS · شکار اسمارت مانی اسپات</b>",
            "",
            f"🏦 <b>{symbol}</b> • LONG",
            "",
            _CARD_SEP,
            *timing,
            _CARD_SEP,
            f"🔰 Entry: <b>{_pfmt_spot(entry)}</b>",
            f"⭕️ Stop: <b>{_pfmt_spot(sl)}</b>",
            f"📈 Live Price: <b>{_pfmt_spot(price)}</b>",
            _CARD_SEP,
            "📊 <b>جزئیات این پله</b>",
            "",
            f"• حجم بسته‌شده: <b>{leg_pct:.0f}%</b>",
            "",
            f"• حرکت قیمت: <b>{move_pct:+.2f}%</b>",
            "",
            f"• سود پله: <b>${leg_pnl:+.2f}</b>",
            "",
            f"• اثر بر کل سرمایه: <b>{(leg_pnl / margin * 100.0 if margin else 0.0):+.2f}%</b>",
            _CARD_SEP,
            f"💼 سرمایه هر پوزیشن: <b>${margin:,.2f}</b> · بدون لوریج (اسپات)",
            _CARD_SEP,
            "📌 <b>VIVAMON-Labs-Pro</b>",
        ]
        return bold_line_labels("\n".join(lines))
    tp_pxs = {lbl: tps[i] for i, lbl in enumerate(("TP1", "TP2", "TP3"))
              if lbl in hit_labels and i < len(tps) and tps[i] > 0}
    exit_px = float(price or 0.0)
    if "TP3" in hit_labels and len(tps) > 2 and tps[2] > 0:
        exit_px = tps[2]
    total = position_money.total_pnl(
        "LONG", entry,
        tp1_px=tp_pxs.get("TP1"), tp2_px=tp_pxs.get("TP2"),
        tp3_px=tp_pxs.get("TP3"), exit_px=exit_px, position=margin)
    win = bool(float(total.get("total_usd") or 0.0) > 0 or "TP1" in hit_labels)
    emoji = "✅" if win else "❌"
    parts = [f"TP{int(lg['index']) + 1} <b>${float(lg['pnl']):+.2f}</b>"
             for lg in total.get("legs") or ()]
    if float(total.get("safe_usd") or 0.0) > 0 and total.get("legs"):
        parts.append(
            f"باقی‌مانده <b>${float(total.get('safe_leg_pnl') or 0.0):+.2f}</b>")
    price_ret = (exit_px - entry) / entry * 100.0 if entry > 0 else 0.0
    lines = [
        f"{emoji} <b>نتیجه نهایی پوزیشن (اسپات)</b>   {code_line}",
        "",
        "🏷 <b>VSMS · شکار اسمارت مانی اسپات</b>",
        "",
        f"🏦 <b>{symbol}</b> • LONG",
        "",
        _CARD_SEP,
        *timing,
        _CARD_SEP,
        f"🔰 ورود: <b>{_pfmt_spot(entry)}</b>",
        f"⭕️ استاپ: <b>{_pfmt_spot(sl)}</b>",
        f"📈 قیمت خروج: <b>{_pfmt_spot(exit_px)}</b>",
        f"🏁 TPهای زده‌شده: <b>{len(hit_labels)}/3</b>",
        _CARD_SEP,
        f"📌 نوع خروج: <b>{position_money.reason_fa(str(reason or ''))}</b>",
        "",
        f"• سود/ضرر نهایی: <b>${float(total.get('total_usd') or 0.0):+.2f}</b>",
        "",
        f"• بازده قیمت: <b>{price_ret:+.2f}%</b>",
        "",
        f"• بازده روی سرمایه: <b>{float(total.get('total_pct') or 0.0):+.2f}%</b>",
    ]
    if parts:
        lines += ["", "▪️ " + " · ".join(parts)]
    lines += [
        _CARD_SEP,
        f"📍 نتیجه: <b>{'برد ✅' if win else 'باخت ❌'}</b>",
        _CARD_SEP,
        "📌 <b>VIVAMON-Labs-Pro</b>",
    ]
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
        ourbit_symbols_fn=get_ourbit_spot_symbols,
        ourbit_klines_fn=get_ourbit_spot_klines,
        ourbit_deals_fn=get_ourbit_spot_deals,
        ourbit_depth_fn=get_ourbit_spot_depth,
        credibility_fn=get_ourbit_spot_credibility,
        results_publisher: Any = None,
        price_fn: Callable[[str], float] | None = None,
        vip_publisher: Any = None,
    ):
        self.cfg = cfg
        self.publisher = publisher
        # Owner VIP lane (2026-12-29): dedicated VIP spot channel
        # publisher; None until the owner announces the channel --
        # VIP cards then publish in the normal spot channel carrying
        # the «پوزیشن VIP VSMS» header label.
        self.vip_publisher = vip_publisher
        self._vip_cache: tuple[int, set[str]] = (0, set())
        self.next_code_fn = next_code_fn
        self.separator = separator
        self._kv_get = kv_get
        self._kv_set = kv_set
        self._ourbit_symbols = ourbit_symbols_fn
        self._ourbit_klines = ourbit_klines_fn
        self._ourbit_deals = ourbit_deals_fn
        self._ourbit_depth = ourbit_depth_fn
        self._credibility = credibility_fn
        self.results_publisher = results_publisher
        self._price_fn = price_fn
        self._state = self._load_state()
        self._reject_counts: dict[str, int] = dict(
            self._state.get("reject_counts") or {})
        self._state["reject_counts"] = self._reject_counts
        self._wl_cache: tuple[int, set[str]] = (0, set())
        # Last scanned tape per base (RAM only): the confirmation
        # chart reuses the scan's own klines instead of a second
        # venue fetch per signal.
        self._bars_by_base: dict[str, Any] = {}
        self.last_error = ""
        self.last_diag: dict[str, Any] = {}

    def _vip_bases_cached(self, now_ms: int) -> set[str]:
        """Owner VIP bases (2026-12-29), bot_kv-cached 10m in RAM."""
        cached_at, cached = self._vip_cache
        if cached_at > 0 and (now_ms - cached_at) < 600_000:
            return set(cached)
        result: set[str] = set()
        try:
            from smart_money.owner_laws import load_vip_bases
            result = load_vip_bases(self._kv_get)
        except Exception:
            result = set()
        self._vip_cache = (int(now_ms), set(result))
        return set(result)

    def _pub_for_base(self, base: str):
        """Channel publisher for a spot base (owner VIP law): VIP
        bases go to the VIP spot channel when configured, else --
        transitionally -- the normal spot channel (card still carries
        the VIP header label via ``sig.vip``)."""
        try:
            if self.vip_publisher is not None and \
                    str(base or "").upper() in self._vip_bases_cached(
                        int(time.time() * 1000)):
                return self.vip_publisher
        except Exception:
            pass
        return self.publisher

    def _pub_for_rec(self, rec: Mapping[str, Any]):
        """Publisher for a tracked spot record (VIP-tagged records
        follow their confirmation channel)."""
        try:
            if rec and rec.get("vip") and self.vip_publisher is not None:
                return self.vip_publisher
        except Exception:
            pass
        return self.publisher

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

    def _bump_reject(self, name: str) -> None:
        try:
            self._reject_counts[name] = int(
                self._reject_counts.get(name) or 0) + 1
        except Exception:
            pass

    def _load_state(self) -> dict[str, Any]:
        if self._kv_get is not None:
            try:
                raw = self._kv_get(_KV_STATE_KEY, None)
                if isinstance(raw, Mapping):
                    return {
                        "cooldowns": dict(raw.get("cooldowns") or {}),
                        "recent_ms": list(raw.get("recent_ms") or []),
                        # pair_ms was silently dropped on restart (owner
                        # audit 2026-12-25) -- persist it with the counters.
                        "pair_ms": dict(raw.get("pair_ms") or {}),
                        "reject_counts": dict(raw.get("reject_counts") or {}),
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
        if isinstance(prev, Mapping) and str(prev.get("status") or "") != "CLOSED":
            age_ms = now_ms - int(prev.get("ts") or 0)
            prev_score = int(prev.get("score") or 0)
            cd_ms = int(self.cfg.cooldown_hours * 3_600_000)
            if age_ms < cd_ms:
                if not (age_ms >= 4 * 3_600_000 and score >= prev_score + 15):
                    return False
        return True

    def scan_once(self, *, now_ms: int | None = None) -> list[SpotHunterSignal]:
        """Run one scan over the Ourbit Spot catalog and return ranked signals."""
        now = int(now_ms or time.time() * 1000)
        watchlist = self._load_watchlist(now)
        # Owner VIP law (2026-12-29 evening, supersedes the nonce-90
        # pool restriction): VIP is a ROUTING separation, not a scan
        # restriction -- the full pool scans; VIP signals are tagged
        # (``sig.vip``) and routed to the VIP spot channel when
        # configured (transitionally the normal channel + label).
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
        seed_cap = 10**9  # no rank cap — Ourbit trends (owner 2026-12-24)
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
        try:
            ourbit_rows = list(self._ourbit_symbols() or ())
        except Exception as exc:
            logger.warning("spot_hunter_ourbit_catalog_failed error=%s", str(exc)[:160])

        found: list[SpotHunterSignal] = []

        # Single Ourbit Spot stage: credible + watchlist universes.
        ourbit_meta_by_base = {str(r.get("base") or "").upper(): r for r in ourbit_rows if r.get("base")}
        ob_pool: list[tuple[float, str, Mapping[str, Any], float]] = []
        min_age_ms = int(max(0.0, float(self.cfg.ourbit_min_age_hours)) * 3_600_000)
        for r in ourbit_rows:
            base = str(r.get("base") or "").upper()
            if not base:
                self._bump_reject("pool_no_base")
                continue
            if int(r.get("status") or 0) not in {1, 2}:
                self._bump_reject("pool_status")
                continue
            if r.get("maintain_reason") or r.get("market_order_enabled") is False:
                self._bump_reject("pool_maintain")
                continue
            in_wl = base in watchlist
            # Owner 2026-12-26: the assessment-zone window NO LONGER
            # blocks the spot pool (it was the silent spot choke -- most
            # fresh pure-crypto pairs sit in assessment).  Shadow-counted
            # for diagnostics only.
            assess_end = int(r.get("assess_end_time_ms") or 0)
            if assess_end > now and not in_wl:
                self._bump_reject("shadow_pool_assess")
            # VIP bypass megacap exclusion (owner 2026-12-31: VIP BTC/ETH etc must still be scanned)
            _is_vip_base = base in self._vip_bases_cached(now)
            if not is_pure_crypto_spot_asset(
                base,
                full_name=str(r.get("full_name") or ""),
                concept_plate=r.get("concept_plate") or (),
                etf=bool(r.get("etf")),
                buy_fee_rate=float(r.get("buy_fee_rate") or 0.0),
                exclude_megacaps=not _is_vip_base,
            ):
                self._bump_reject("pool_not_pure_crypto")
                continue
            cinfo = cred_map.get(base)
            rank = int(cinfo.get("rank") or 0) if cinfo else 0
            # Owner 2026-12-25 (spot-silence audit): credibility metadata
            # is INFORMATIONAL only (rank/mcap/tier display).  The old
            # hard intersection (must appear in the top-1200 / >= $8M
            # credibility map) starved the universe far below the
            # owner's law (>= $500k Ourbit 24h volume, pure crypto).
            # A missing entry NEVER excludes; only a cred-declared
            # BREAK (delisted) still skips.
            if self.cfg.require_credibility and not in_wl and cinfo is not None:
                if str(cinfo.get("trading_status") or "").upper() == "BREAK":
                    self._bump_reject("pool_break")
                    continue
            if not in_wl and not is_credible_spot_asset(
                base,
                tags=(cinfo.get("tags") or ()) if cinfo else (),
                concept_plate=r.get("concept_plate") or (),
                st_label=bool(r.get("st_label")),
                full_name=str((cinfo.get("name") if cinfo else "") or r.get("full_name") or ""),
                mcap_rank=rank or 100,
                max_seed_rank=seed_cap,
            ):
                self._bump_reject("pool_credible")
                continue
            px = float(r.get("price") or 0.0)
            vq = float(r.get("volume_quote") or 0.0)
            rate = float(r.get("rate_24h") or 0.0)
            is_run_px = rate > float(self.cfg.explosive_min_rate_24h)
            if px <= 0:
                self._bump_reject("pool_bad_price")
                continue
            if px > self.cfg.max_price_usd and not in_wl:
                if not (is_run_px and px <= float(self.cfg.explosive_max_price_usd)):
                    self._bump_reject("pool_price_cap")
                    continue
            min_vq = float(self.cfg.watchlist_min_24h_usd) if in_wl else float(self.cfg.ourbit_min_24h_usd)
            # Owner 2026-12-24 answers: ≥$500k 24h volume, NO upper cap.
            if vq < min_vq:
                self._bump_reject("pool_vol24h_low")
                continue
            # Owner 2026-12-25 (spot-silence audit): the old [-14%, +300%]
            # 24h-rate band was an extra selection gate beyond the >=$500k
            # law -- it excluded exactly the beaten-down bottom
            # accumulators this hunter exists to catch.  Selection is
            # liquidity + purity only; the scorer's own rate logic
            # (explosive/accum lanes) still judges each candidate.
            # Skip new listings (<7d) — covered by the Ourbit Innovation Zone.
            first_ms = int(r.get("first_open_time_ms") or r.get("open_time_ms") or 0)
            if first_ms > 0 and (now - first_ms) < min_age_ms:
                self._bump_reject("pool_too_new")
                continue
            vchg_pct = max(0.0, float(r.get("vol_change_24h_pct") or 0.0))
            p_bonus, _ = _price_tier_bonus(px)
            rank_key = (
                min(80.0, vchg_pct * 0.25)
                + max(0.0, min(20.0, rate * 100.0)) * 1.1
                + _credibility_bonus(rank) * 1.2
                + p_bonus * 0.5
                + math.log10(max(1.0, vq)) * 2.0
            )
            ob_pool.append((rank_key, base, r, rate))
        ob_pool.sort(key=lambda x: -x[0])

        selected_alt = [item[1] for item in ob_pool[: int(self.cfg.ourbit_top_k)]]
        selected_alt_bases = set(selected_alt)
        for item in ob_pool[int(self.cfg.ourbit_top_k):]:
            if item[1] in watchlist and item[1] not in selected_alt_bases:
                selected_alt.append(item[1])
                selected_alt_bases.add(item[1])

        pair_by_base = {base: str(r.get("symbol") or f"{base}_USDT") for _, base, r, _ in ob_pool}

        ob_checked = 0
        wl_checked = 0
        for base in selected_alt:
            r = ourbit_meta_by_base.get(base) or {}
            cinfo = cred_map.get(base) or {}
            rank = int(cinfo.get("rank") or 0)
            mcap = float(cinfo.get("market_cap") or 0.0)
            rate = float(r.get("rate_24h") or 0.0)
            in_wl = base in watchlist
            pair = pair_by_base.get(base) or f"{base}_USDT"
            try:
                hourly = self._ourbit_klines(pair, interval="Min60", limit=48, now_ms=now)
            except Exception:
                self._bump_reject("klines_fetch_failed")
                continue
            if hourly:
                _cache = getattr(self, "_bars_by_base", None)
                if _cache is None:
                    _cache = self._bars_by_base = {}
                if len(_cache) > 512:
                    _cache.clear()
                _cache[base] = hourly
            ob_checked += 1
            if in_wl:
                wl_checked += 1
            min_2h = self.cfg.watchlist_min_2h_vol_usd if in_wl else self.cfg.ourbit_min_2h_vol_usd
            sig = score_ourbit_candidate(
                base, hourly,
                deals_loader=self._ourbit_deals,
                depth_loader=self._ourbit_depth,
                cfg=self.cfg, now_ms=now,
                mcap_rank=rank,
                market_cap_usd=mcap,
                venue_name="OURBIT",
                also_on_ourbit=True,
                min_2h_vol_usd=min_2h,
                pair_override=pair,
                rate_24h=rate,
                rejects=self._reject_counts,
            )
            if sig is not None:
                sig.is_watchlist = in_wl
                # Owner VIP lane (2026-12-29): tag VIP-list signals so
                # the card carries the VIP header label and routing
                # sends them to the VIP spot channel when configured.
                try:
                    sig.vip = base in self._vip_bases_cached(now)
                except Exception:
                    sig.vip = False
                sig.market_tier = self._classify_tier(rank, mcap, is_watchlist=in_wl)
                found.append(sig)

        self.last_diag = {
            "at_ms": now,
            "cred_source": cred_source,
            "cred_count": len(cred_map),
            "ob_raw": len(ourbit_rows),
            "ob_eligible": len(ob_pool),
            "ob_checked": ob_checked,
            "watchlist_size": len(watchlist),
            "watchlist_checked": wl_checked,
            "hg_found": sum(1 for s in found if s.market_tier == "HIGH_GROWTH"),
            "found": len(found),
            "reject_counts": dict(self._reject_counts),
        }
        found.sort(key=lambda s: (
            -(1 if s.is_watchlist else 0),
            -(1 if s.market_tier == "CORE" else 0),
            -s.score,
            -s.taker_buy_ratio,
            -s.vol_ratio,
        ))
        return found

    def _spot_chart_png(self, base: str, *, entry: float, sl: float,
                        tps: Sequence[float], live_price: float = 0.0,
                        hits: Sequence[Any] = (),
                        final: bool = False, code: str = "") -> bytes | None:
        """Fetch the venue tape and render the spot chart; None when
        the tape is unavailable/thin (caller logs + falls back)."""
        pair = f"{str(base or '').upper()}_USDT"
        now_ms = int(time.time() * 1000)
        bars = getattr(self, "_bars_by_base", {}).get(
            str(base or "").upper())
        if not bars or len(bars) < 8:
            bars = None
        for _lim in (48, 96) if not bars else ():
            try:
                cand = self._ourbit_klines(pair, interval="Min60",
                                           limit=_lim, now_ms=now_ms)
            except Exception:
                cand = None
            if cand and len(cand) >= 8:
                bars = cand
                break
        if not bars:
            try:
                from data.ourbit_spot import aggregate_bars_to_2h

                raw = self._ourbit_klines(pair, interval="Min60", limit=96,
                                          now_ms=now_ms)
                bars = aggregate_bars_to_2h(raw or ())
            except Exception:
                bars = None
        if not bars:
            return None
        return render_spot_chart(
            bars, symbol=pair.replace("_", ""), entry=float(entry or 0.0),
            sl=float(sl or 0.0), tps=tps, live_price=float(live_price or 0.0),
            hits=hits, final=final, code=str(code or ""))

    # ── ALBROX spot plan (owner 2026-12-29: spot charts AND levels come
    # from the ALBROX engine, like futures — the old fixed +15/+35/+65%
    # targets and clamped-% invalidation made the spot chart meaningless
    # and its TP1 nearly unreachable).  The spot hunter still chooses
    # symbol+direction+entry; stop/targets/chart are the ALBROX plan's.
    # Any ALBROX failure falls back to the legacy spot levels/chart so a
    # chart outage never loses a confirmation.
    _SPOT_TF_MAP = {"5m": "Min5", "15m": "Min15", "30m": "Min30",
                    "1h": "Min60", "4h": "Hour4", "1d": "Day1",
                    "1w": "Week1"}

    def _spot_albrox_loader(self, symbol: str, *, interval: str = "1h",
                            limit: int = 120):
        """Klines loader adapter: ALBROX tf names -> Ourbit spot tape."""
        mapped = self._SPOT_TF_MAP.get(str(interval or "1h").lower(), "Min60")
        try:
            bars = self._ourbit_klines(
                str(symbol or "").upper(), interval=mapped,
                limit=int(limit or 120))
        except TypeError:
            try:
                bars = self._ourbit_klines(
                    str(symbol or "").upper(), interval=mapped)
            except Exception:
                return []
        except Exception:
            return []
        return list(bars or ())

    def _try_spot_albrox_plan(self, sig: "SpotHunterSignal"):
        """(plan, bundle) from the ALBROX engines for this spot signal.
        Owner law (updated fix): spot MUST use ALBROX chart — veto/quality
        never blocks spot chart; we keep veto info for display but still
        render. Only missing ladder/stop is a real failure."""
        for _pick in (("4h", "1d", "1w"), ("1h", "4h", "1d")):
            try:
                from smart_money.vsm_albrox import build_albrox_plan
                built = build_albrox_plan(
                    {"base": str(sig.base or "").upper(),
                     "symbol": str(sig.symbol or f"{sig.base}USDT"),
                     "direction": "LONG",
                     "price": float(sig.price or 0.0)},
                    klines_loader=self._spot_albrox_loader,
                    pick_tfs=_pick,
                    chart_tfs=_pick)
            except Exception:
                continue
            if not built:
                continue
            plan, bundle = built
            _targets = [float(t) for t in ((plan.get("ladder") or {}).get("targets") or ())
                        if float(t or 0.0) > 0]
            if not _targets or float(plan.get("stop") or 0.0) <= 0:
                continue
            return plan, bundle
        return None, None

    def _apply_spot_albrox_plan(self, sig: "SpotHunterSignal",
                                plan: Mapping[str, Any]) -> dict[str, Any]:
        """Override the signal's stop/targets with the ALBROX plan's and
        return the durable plan snapshot for the final-result redraw."""
        targets = [float(t) for t in ((plan.get("ladder") or {}).get("targets") or ())
                   if float(t or 0.0) > 0]
        while len(targets) < 3:
            targets.append(targets[-1] if targets else 0.0)
        sig.invalidation = float(plan.get("stop") or sig.invalidation or 0.0)
        sig.targets = (float(targets[0]), float(targets[1]), float(targets[2]))
        snapshot = {k: plan[k] for k in (
            "base", "symbol", "direction", "entry", "e2", "stop",
            "sl_info", "ladder", "tp_sources", "render_zones",
            "tf", "style", "risk", "tool", "trend", "candle") if k in plan}
        try:
            import json as _json
            snapshot = _json.loads(_json.dumps(snapshot, default=float))
        except Exception:
            pass
        return snapshot

    def _albrox_spot_chart_png(self, plan: Mapping[str, Any], bundle: Any,
                               *, symbol: str, code: str,
                               live_price: float = 0.0) -> bytes | None:
        """render_albrox_chart with the futures-lane fresh-bundle retry."""
        try:
            from smart_money.vsm_albrox import render_albrox_chart
            png = render_albrox_chart(
                plan, bundle, code=str(code or ""),
                live_price=float(live_price or 0.0))
        except Exception:
            png = None
        if not png:
            try:
                from smart_money.vsm_albrox import (
                    load_albrox_frames, render_albrox_chart)
                bundle2 = load_albrox_frames(
                    str(symbol or ""), klines_loader=self._spot_albrox_loader,
                    chart_tfs=("4h", "1d", "1w"))
                if bundle2 is not None:
                    png = render_albrox_chart(
                        plan, bundle2, code=str(code or ""),
                        live_price=float(live_price or 0.0))
            except Exception:
                png = None
        return png

    def _spot_result_chart_png(self, rec: Mapping[str, Any], base: str, *,
                               entry: float, sl: float,
                               tps: Sequence[float], live_price: float = 0.0,
                               hits: Sequence[Any] = (), final: bool = False,
                               code: str = "") -> bytes | None:
        """Result/hit chart for an OPEN spot record: ALWAYS ALBROX.
        Legacy black chart retired 2026-12-31 — never fallback to it."""
        plan = (rec or {}).get("albrox_plan") or {}
        if isinstance(plan, Mapping) and plan.get("ladder"):
            png = self._albrox_spot_chart_png(
                plan, None, symbol=f"{str(base or '').upper()}USDT",
                code=str(code or ""), live_price=float(live_price or 0.0))
            if png:
                return png
            # Retry with fresh bundle if cached snapshot stale (C98 new token case)
            try:
                from smart_money.vsm_albrox import load_albrox_frames, render_albrox_chart
                for _pick in (("4h", "1d", "1w"), ("1h", "4h", "1d")):
                    bundle2 = load_albrox_frames(
                        f"{str(base or '').upper()}USDT", klines_loader=self._spot_albrox_loader,
                        chart_tfs=_pick)
                    if bundle2:
                        png2 = render_albrox_chart(plan, bundle2, code=str(code or ""), live_price=float(live_price or 0.0))
                        if png2:
                            return png2
            except Exception:
                pass
        # No legacy fallback — return None so caller logs missing (owner law: ALBROX only)
        return None

    @staticmethod
    def _send_photo_safe(pub: Any, png: bytes | None, caption: str,
                         reply_to: int = 0) -> int:
        """Best-effort photo send on publishers exposing send_photo;
        returns the message id or 0.  Never raises."""
        if not png or pub is None:
            return 0
        fn = getattr(pub, "send_photo", None)
        if not callable(fn):
            return 0
        try:
            return int(fn(png, caption,
                          reply_to_message_id=int(reply_to or 0)) or 0)
        except TypeError:
            try:
                return int(fn(png, caption) or 0)
            except Exception:
                return 0
        except Exception:
            return 0

    def _live_price(self, base: str) -> float:
        sym = f"{str(base or '').upper()}USDT"
        try:
            if self._price_fn is not None:
                return float(self._price_fn(sym) or 0.0)
            return float(fetch_live_price(sym, fallback=0.0) or 0.0)
        except Exception:
            return 0.0

    def _send_spot_result(self, text: str) -> int:
        pub = self.results_publisher
        if pub is None:
            logger.info("spot_result_suppressed_no_dm_publisher")
            return 0
        try:
            return int(pub.send(text) or 0)
        except Exception as exc:
            logger.warning("spot_result_dm_send_failed error=%s",
                           str(exc)[:180])
            return 0

    def _spot_code_line(self, rec: Mapping[str, Any]) -> str:
        code = str(rec.get("code") or "")
        esc = html.escape(code, quote=False)
        # The confirmation's own chat wins (VIP records live in the
        # VIP channel once configured -- owner 2026-12-29).
        chat = str(rec.get("chat_id") or ""
                   or getattr(self.publisher, "chat_id", "") or "")
        mid = int(rec.get("msg_id") or rec.get("last_msg_id") or 0)
        link = ""
        if chat and mid:
            try:
                from smart_money.telegram import telegram_message_link
                link = telegram_message_link(chat, mid)
            except Exception:
                link = ""
        if link:
            return f'<a href="{link}">🆔 <code>{esc}</code></a>'
        return f"🆔 <code>{esc}</code>"

    def _check_positions(self, now_ms: int, *, publish: bool = True,
                         prices: Mapping[str, float] | None = None) -> int:
        """Spot TP/SL monitoring (owner 2026-12-26): hit/final cards go ONLY
        to the bot DM publisher; closes record outcome_log CLOSE with exact
        leg-weighted $ PnL (house $100 spot law, no leverage).

        ``prices`` (owner stop law 2026-12-29): optional FRESH price map
        from the fast monitor pass -- bases present in the map use it
        verbatim (no cached tape); missing bases fall back to the
        per-symbol live fetch exactly as before.
        """
        sent = 0
        cds = self._state.setdefault("cooldowns", {})
        for base, rec in list(cds.items()):
            if not isinstance(rec, Mapping):
                continue
            if str(rec.get("status") or "OPEN") == "CLOSED":
                continue
            entry = float(rec.get("entry") or rec.get("first_price")
                          or rec.get("price") or 0.0)
            sl = float(rec.get("sl") or 0.0)
            tps = [float(rec.get(f"tp{i}") or 0.0) for i in (1, 2, 3)]
            if entry <= 0 or sl <= 0 or not any(t > 0 for t in tps):
                continue
            px = float((prices or {}).get(str(base).upper()) or 0.0)
            if px <= 0:
                px = self._live_price(str(base))
            if px <= 0:
                continue
            # Peak tracking for protective exit (spot long-only, like futures floor)
            _peak = float(rec.get("peak_px") or entry)
            if px > _peak:
                _peak = float(px)
                rec["peak_px"] = _peak
            hits = [tuple(h) for h in (rec.get("hits") or ()) if h]
            known = {str(h[0]).upper() for h in hits}
            hit_now: list[str] = []
            for i, tp in enumerate(tps, 1):
                lbl = f"TP{i}"
                if tp > 0 and lbl not in known and px >= tp:
                    hit_now.append(lbl)
                    known.add(lbl)
                    hits.append((lbl, float(px)))
            stopped = px <= sl
            final = bool(stopped or "TP3" in known)
            # Protective floor for spot (owner 2026-12-31): after TP1/TP2, if price retraced
            # 60%+ from peak with reversal evidence, lock profit and exit — don't let 10× TP ride back and forth.
            if not final and ("TP1" in known or "TP2" in known):
                try:
                    from smart_money.flow_engine import protective_floor_decision
                    _stage = 2 if "TP2" in known else 1
                    _tgt = tps[1] if _stage == 2 else tps[0]
                    _dec, _info = protective_floor_decision(direction="LONG", entry=entry, initial_sl=sl, peak_px=_peak, px=px, stage=_stage, stage_target=float(_tgt or 0), strat="SWING")
                    if _dec:
                        final = True
                        # override reason to floor so PnL reflects protected exit
                        reason = "CLOSED_FLOOR_TP2" if _stage == 2 else "CLOSED_FLOOR_TP1"
                        # will be used below
                        rec["_protective_reason"] = reason
                except Exception:
                    pass
            if not hit_now and not final:
                # Severe-move domino UPDATE (owner 2026-12-29): while
                # the spot position is OPEN no new confirmation may
                # publish on this base; violent moves surface ONLY as
                # short numbered updates under the ORIGINAL code,
                # replied to the previous message of the same thread.
                try:
                    _ref = float(rec.get("last_update_price") or entry)
                    _last_up = int(rec.get("last_update_ms") or 0)
                    _move = ((px - _ref) / _ref * 100.0) if _ref > 0 else 0.0
                    if (abs(_move) >= float(self.cfg.spot_update_move_pct)
                            and now_ms - _last_up
                            >= int(self.cfg.spot_update_min_interval_ms)):
                        _seq = int(rec.get("seq") or 1) + 1
                        _utext = format_spot_update_card_fa(
                            code_line=self._spot_code_line(rec),
                            symbol=f"{str(base).upper()}USDT", seq=_seq,
                            entry=entry,
                            price=float(px), prev_price=_ref, sl=sl,
                            tps=tps, hits=hits, now_ms=int(now_ms))
                        _umid = 0
                        if publish:
                            _umid = int(self._pub_for_rec(rec).send(
                                _utext,
                                reply_to_message_id=int(
                                    rec.get("last_msg_id")
                                    or rec.get("msg_id") or 0)) or 0)
                        if _umid > 0 or not publish:
                            rec["seq"] = _seq
                            if _umid > 0:
                                rec["last_msg_id"] = _umid
                            rec["last_update_price"] = float(px)
                            rec["last_update_ms"] = int(now_ms)
                            sent += 1 if _umid > 0 else 0
                except Exception as exc:
                    logger.warning(
                        "spot_update_failed base=%s error=%s", base,
                        str(exc)[:160])
                continue
            code = str(rec.get("code") or "")
            code_line = self._spot_code_line(rec)
            opened = int(rec.get("first_ts") or rec.get("ts") or 0)
            symbol = f"{str(base).upper()}USDT"
            if final:
                # protective reason set above takes precedence
                reason = str(rec.pop("_protective_reason", "") or ("CLOSED_TP3" if "TP3" in known else "CLOSED_SL"))
                exit_px = tps[2] if reason == "CLOSED_TP3" and tps[2] > 0 else px
                text = format_spot_result_card_fa(
                    code_line=code_line, symbol=symbol, entry=entry, sl=sl,
                    tps=tps, hits=hits, price=float(px), opened_ms=opened,
                    now_ms=int(now_ms), final=True, reason=reason)
                mid = self._send_spot_result(text) if publish else 0
                if publish and self.results_publisher is not None and mid <= 0:
                    continue  # retry next step; nothing remembered
                # Final-result chart (owner 2026-12-29: chart at the
                # final result for EVERY spot symbol, replied under
                # the result card in the DM).
                try:
                    _png = self._spot_result_chart_png(
                        rec, str(base), entry=entry, sl=sl, tps=tps,
                        live_price=float(px), hits=hits, final=True,
                        code=str(code or ""))
                    if _png:
                        self._send_photo_safe(
                            self.results_publisher, _png,
                            f"📊 <b>{symbol}</b> · چارت نتیجه اسپات · {code}",
                            reply_to=int(mid or 0))
                    elif publish:
                        logger.warning(
                            "spot_final_chart_missing base=%s code=%s",
                            base, code)
                except Exception:
                    pass
                rec["hits"] = list(hits)
                rec["status"] = "CLOSED"
                rec["closed_ts"] = int(now_ms)
                rec["close_reason"] = reason
                try:
                    _tpd = {str(h[0]).upper() for h in hits}
                    _tot = position_money.total_pnl(
                        "LONG", entry,
                        tp1_px=tps[0] if "TP1" in _tpd else None,
                        tp2_px=tps[1] if "TP2" in _tpd else None,
                        tp3_px=tps[2] if "TP3" in _tpd else None,
                        exit_px=float(exit_px), position=200.0)
                    _extra = {
                        "pnl_usd": round(float(_tot.get("total_usd") or 0.0), 2),
                        "pnl_pct": round(float(_tot.get("total_pct") or 0.0), 2),
                        "hits": sorted(_tpd),
                    }
                except Exception:
                    _extra = {}
                try:
                    from smart_money.outcome_log import record_outcome
                    record_outcome(
                        lane="spot_hunter", symbol=symbol, direction="LONG",
                        event="CLOSE", entry=float(entry),
                        exit_price=float(exit_px), reason=reason, code=code,
                        ts_ms=int(now_ms), extra=_extra)
                except Exception:
                    pass
                sent += 1
                continue
            for lbl in hit_now:
                _idx = {"TP1": 0, "TP2": 1, "TP3": 2}.get(lbl, 0)
                _sub = [h for h in hits
                        if {"TP1": 0, "TP2": 1, "TP3": 2}.get(
                            str(h[0]).upper(), 0) <= _idx]
                text = format_spot_result_card_fa(
                    code_line=code_line, symbol=symbol, entry=entry, sl=sl,
                    tps=tps, hits=_sub, price=float(px), opened_ms=opened,
                    now_ms=int(now_ms), final=False)
                mid = self._send_spot_result(text) if publish else 0
                if publish and self.results_publisher is not None and mid <= 0:
                    hits = [h for h in hits if str(h[0]).upper() != lbl]
                    known.discard(lbl)
                    continue
                try:
                    _png = self._spot_result_chart_png(
                        rec, str(base), entry=entry, sl=sl, tps=tps,
                        live_price=float(px), hits=_sub, final=False,
                        code=str(code or ""))
                    if _png:
                        self._send_photo_safe(
                            self.results_publisher, _png,
                            f"📊 <b>{symbol}</b> · چارت {lbl} اسپات · {code}",
                            reply_to=int(mid or 0))
                except Exception:
                    pass
                rec["hits"] = list(hits)
                try:
                    from smart_money.outcome_log import record_outcome
                    record_outcome(
                        lane="spot_hunter", symbol=symbol, direction="LONG",
                        event="HIT", entry=float(entry),
                        exit_price=float(px), reason=lbl, code=code,
                        ts_ms=int(now_ms))
                except Exception:
                    pass
                sent += 1
        return sent

    def monitor_step(self, *, now_ms: int | None = None,
                     publish: bool = True) -> int:
        """Fast spot hard-level pass (owner stop law 2026-12-29).

        The full scan cadence is 15 minutes -- far too slow for a
        stated stop.  This slice runs every ~15s from the runtime
        loop: FRESH (uncached) prices for OPEN spot positions only,
        then the same TP/SL/domino-update checks.  Returns 0 at once
        when nothing is open.  The severe-move update spacing inside
        ``_check_positions`` (cfg min-interval) still throttles
        UPDATE cards; TP/SL/final cards fire immediately.
        """
        if not publish:
            return 0
        cds = self._state.get("cooldowns") or {}
        open_bases = [
            str(b).upper() for b, rec in cds.items()
            if isinstance(rec, Mapping)
            and str(rec.get("status") or "OPEN") != "CLOSED"
        ]
        if not open_bases:
            return 0
        now = int(now_ms or time.time() * 1000)
        prices: dict[str, float] = {}
        try:
            from data.ourbit import get_ourbit_tickers

            for row in get_ourbit_tickers(use_cache=False) or ():
                sym = str(row.get("symbol") or "").upper()
                if sym.endswith("USDT") and sym[:-4] in open_bases:
                    px = float(row.get("last_price") or 0.0)
                    if px > 0:
                        prices[sym[:-4]] = px
        except Exception:
            prices = {}
        for b in open_bases:
            if prices.get(b, 0.0) <= 0:
                px = self._live_price(b)
                if px > 0:
                    prices[b] = float(px)
        try:
            sent = self._check_positions(now, publish=True, prices=prices)
        except Exception as exc:
            logger.warning("spot_hunter_monitor_check_failed error=%s",
                           str(exc)[:180])
            return 0
        try:
            self._save_state()
        except Exception:
            pass
        return int(sent or 0)

    def step(self, *, now_ms: int | None = None, publish: bool = True) -> int:
        now = int(now_ms or time.time() * 1000)
        signals = self.scan_once(now_ms=now)
        sent = 0
        # Prune stale CLOSED entries (>72h) so KV stays tiny.  OPEN
        # records are NEVER pruned (owner 2026-12-29): an open spot
        # position keeps its unique code/thread until TP3/SL closes
        # it -- severe moves ride domino updates under that code.
        cds = self._state.setdefault("cooldowns", {})
        for k in [k for k, v in cds.items()
                  if str((v or {}).get("status") or "") == "CLOSED"
                  and now - int((v or {}).get("closed_ts")
                                or (v or {}).get("ts") or 0)
                  > 72 * 3_600_000]:
            cds.pop(k, None)
        # Owner 2026-12-26: spot TP/SL monitoring — results go ONLY to the
        # bot DM publisher (never the spot channel); no-op when flat.
        # Runs inside the existing step loop: zero extra Railway load.
        try:
            self._check_positions(now, publish=bool(publish))
        except Exception as exc:
            logger.warning("spot_hunter_position_check_failed error=%s",
                           str(exc)[:180])
        pair_ms = self._state.setdefault("pair_ms", {})
        suppressed_repeats = 0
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
            # Owner 2026-12-29 one-OPEN-position law (spot): while a
            # position on this base is OPEN (until TP3/SL closes it in
            # _check_positions) NO new standalone confirmation may
            # publish -- no new code, no record overwrite, whatever
            # the cooldown clock says.  Severe moves surface only as
            # domino UPDATE cards under the original code/thread.
            first_rec = cds.get(sig.base) if isinstance(cds.get(sig.base), Mapping) else {}
            if first_rec.get("code") and str(first_rec.get("status") or "") != "CLOSED":
                suppressed_repeats += 1
                continue
            # One-per-symbol-per-Tehran-day law (owner 2026-12-29):
            # this base already opened a position today (06:00 Tehran
            # window, any lane) -> no second open until tomorrow.
            # (After the one-OPEN suppression above so repeat counting
            # in last_diag keeps its meaning.)
            if self._kv_get is not None:
                try:
                    from smart_money.owner_laws import symbol_opened_today
                    if symbol_opened_today(sig.base, now,
                                           kv_get=self._kv_get):
                        logger.info("spot_withheld_daily_symbol_law base=%s",
                                    sig.base)
                        continue
                except Exception:
                    pass
            # A CLOSED record starts a genuinely fresh signal: drop
            # its context so the new card gets a new unique code.
            first_rec = {}
            reply_to = 0
            if first_rec.get("code") and str(first_rec.get("status") or "") != "CLOSED":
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
            if not str(sig.public_code or "").strip():
                # Unique-ID law (2026-12-29): no minted ID -> no card.
                # (The old constant placeholder printed the SAME fake
                # code on every codeless card -- a duplicate-ID source.)
                logger.warning(
                    "spot_hunter_withheld_missing_public_id base=%s",
                    sig.base)
                break
            # ALBROX spot plan (owner 2026-12-29): levels + chart from
            # the ALBROX engines BEFORE the card text is formatted, so
            # card, chart and monitor all carry the same stop/targets.
            # Failure keeps the legacy spot levels + chart (fallback).
            _albrox_plan, _albrox_bundle = self._try_spot_albrox_plan(sig)
            _albrox_snapshot: dict[str, Any] = {}
            if _albrox_plan is not None:
                try:
                    _albrox_snapshot = self._apply_spot_albrox_plan(
                        sig, _albrox_plan)
                except Exception:
                    _albrox_plan, _albrox_bundle = None, None
                    _albrox_snapshot = {}
            # Owner spot horizon diagnostic (2026-12-29): completed
            # daily volume trend (last 3 completed days vs prior 3).
            # Best-effort -- thin tapes simply leave it unmeasured.
            if getattr(sig, "daily_vol_trend_pct", None) is None:
                try:
                    _dbars = self._ourbit_klines(
                        str(sig.symbol or f"{sig.base}USDT"),
                        interval="Day1", limit=14) or []
                    _done = [b for b in _dbars
                             if int(b.get("close_time_ms") or 0) <= now
                             and float(b.get("volume_quote") or 0.0) > 0]
                    if len(_done) >= 6:
                        _last3 = sum(float(b["volume_quote"]) for b in _done[-3:])
                        _prior3 = sum(float(b["volume_quote"]) for b in _done[-6:-3])
                        if _prior3 > 0:
                            sig.daily_vol_trend_pct = (
                                (_last3 - _prior3) / _prior3 * 100.0)
                except Exception:
                    pass
            text = format_spot_hunter_card_fa(sig)
            # Owner VIP lane (2026-12-29): VIP bases route to the VIP
            # spot channel when configured; transitionally they stay
            # in the normal spot channel with the VIP header label.
            _pub = self._pub_for_base(sig.base)
            try:
                if self.separator is not None and not sig.is_repeat:
                    self.separator.maybe_send_before(
                        _pub,
                        chat_id=str(getattr(_pub, "chat_id", "") or ""),
                        group_key=f"SPOT:{sig.public_code}",
                    )
                # Chart ROOT at confirmation (owner 2026-12-29: a
                # chart for EVERY spot symbol at confirmation AND at
                # the final result).  The text card replies under the
                # chart; chart failure falls back to text-only with a
                # warning -- a confirmation is never lost for a chart.
                chart_id = 0
                _png = None
                if _albrox_plan is not None:
                    try:
                        _png = self._albrox_spot_chart_png(
                            _albrox_plan, _albrox_bundle,
                            symbol=str(sig.symbol or ""),
                            code=str(sig.public_code or ""),
                            live_price=float(sig.price or 0.0))
                    except Exception:
                        _png = None
                # Legacy black chart retired — ALBROX only (owner 2026-12-31 black-chart fix)
                if not _png:
                    logger.warning("spot_confirm_albrox_missing base=%s code=%s", sig.base, sig.public_code)
                if _png:
                    chart_id = self._send_photo_safe(
                        _pub, _png,
                        f"📊 <b>{sig.symbol}</b> · چارت تأیید اسپات · "
                        f"{sig.public_code}")
                else:
                    logger.warning(
                        "spot_confirm_chart_missing base=%s code=%s",
                        sig.base, sig.public_code)
                msg_id = _pub.send(
                    text,
                    reply_to_message_id=int(chart_id or reply_to or 0))
                if self.separator is not None and not sig.is_repeat:
                    self.separator.mark_posted(
                        str(getattr(_pub, "chat_id", "") or ""),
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
                    "chart_msg_id": int(chart_id or 0),
                    "last_update_price": float(sig.price or 0.0),
                    "last_update_ms": int(now),
                    # Owner 2026-12-27: exact chat of the confirmation
                    # card (bot open-position links).  VIP records keep
                    # their VIP-channel binding (owner 2026-12-29).
                    "chat_id": str(getattr(_pub, "chat_id", "") or ""),
                    "vip": bool(getattr(sig, "vip", False)),
                    "entry": float(first_rec.get("entry") or sig.price or 0.0),
                    "sl": float(first_rec.get("sl") or sig.invalidation or 0.0),
                    "tp1": float(first_rec.get("tp1") or (sig.targets[0] if len(sig.targets or ()) > 0 else 0.0)),
                    "tp2": float(first_rec.get("tp2") or (sig.targets[1] if len(sig.targets or ()) > 1 else 0.0)),
                    "tp3": float(first_rec.get("tp3") or (sig.targets[2] if len(sig.targets or ()) > 2 else 0.0)),
                    "status": "OPEN",
                    "hits": list(first_rec.get("hits") or []),
                    # ALBROX plan snapshot (owner 2026-12-29): the final
                    # result chart redraws the original ALBROX tools.
                    "albrox_plan": dict(_albrox_snapshot or {}),
                }
                # One-per-symbol-per-Tehran-day law stamp (owner
                # 2026-12-29): no lane re-opens this base today.
                if self._kv_set is not None:
                    try:
                        from smart_money.owner_laws import mark_symbol_opened
                        mark_symbol_opened(
                            sig.base, now, kv_set=self._kv_set,
                            code=str(sig.public_code or ""))
                    except Exception:
                        pass
                pair_ms = self._state.setdefault("pair_ms", {})
                hits = [int(t) for t in (pair_ms.get(sig.base) or ())
                        if now - int(t) < int(self.cfg.cooldown_hours * 3_600_000)]
                hits.append(now)
                pair_ms[sig.base] = hits
                self._state.setdefault("recent_ms", []).append(now)
                sent += 1
                try:
                    from smart_money.outcome_log import record_outcome
                    record_outcome(
                        lane="spot_hunter", symbol=str(sig.symbol or ""),
                        direction="LONG", event="OPEN",
                        entry=float(sig.price or 0.0),
                        code=str(sig.public_code or ""), ts_ms=int(now),
                        extra={"score": int(sig.score or 0),
                               "repeat": bool(sig.is_repeat),
                               "vol_percentile": round(
                                   float(sig.vol_percentile or 0.0), 1),
                               "close_strength": round(
                                   float(sig.close_strength or 0.0), 3),
                               "depth_bid_share": round(
                                   float(sig.depth_bid_share or 0.0), 3),
                               "delta_momentum": round(
                                   float(sig.delta_momentum or 0.0), 3),
                               # Owner VIP lane (2026-12-29): tag so
                               # dashboard VIP stats separate cleanly.
                               "vip": bool(getattr(sig, "vip", False)),
                               "absorption": bool(sig.absorption)})
                except Exception:
                    pass
            except Exception as exc:
                self.last_error = f"send:{sig.base}:{exc}"[:300]
                logger.warning("spot_hunter_send_failed symbol=%s error=%s", sig.base, str(exc)[:180])
                break
        # Persist every scan: reject/shadow counters must accumulate even
        # on silent cycles (calibration data, owner 2026-12-25).
        self._save_state()
        self.last_diag["sent"] = sent
        self.last_diag["suppressed_repeats"] = suppressed_repeats
        logger.info(
            "spot_hunter_scan cred=%s(%d) ob=%d/%d/%d wl=%d/%d hg=%d found=%d sent=%d",
            self.last_diag.get("cred_source", ""),
            int(self.last_diag.get("cred_count") or 0),
            int(self.last_diag.get("ob_checked") or 0),
            int(self.last_diag.get("ob_eligible") or 0),
            int(self.last_diag.get("ob_raw") or 0),
            int(self.last_diag.get("watchlist_checked") or 0),
            int(self.last_diag.get("watchlist_size") or 0),
            int(self.last_diag.get("hg_found") or 0),
            len(signals),
            sent,
        )
        return sent
