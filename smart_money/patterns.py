"""Calibrated log-space chart pattern, trendline & smart-zoom geometry engine.

Designed specifically for Smart Money aggregate charts (1h / 4h / 1d) so every
drawn structure matches how a skilled human technical analyst annotates a
logarithmic TradingView chart — while leaving the legacy ``viva-scanner``
detectors and all chart colors/themes completely untouched.

Core invariants
---------------
1. **Pure log10 geometry**: lines, tolerances, prominences, slopes, and
   internal pattern heights are evaluated in ``log10(price)`` — the exact
   coordinate space of the rendered logarithmic price axis — so painted lines
   stay razor-straight through their true pivots across 2x–20x crypto ranges.
2. **Robust volatility ruler**: all tolerances scale with the median candle
   log-range (``u_log``) rather than raw ATR, preventing a single liquidation
   spike from distorting pivot selection or flattening tolerances.
3. **Hybrid human wicks**: normal wicks anchor exactly on the candle high/low;
   isolated extreme liquidation spikes trim smoothly toward the candle body so
   one freak wick cannot tilt an entire wedge into empty space.
4. **Multi-scale prominent pivots**: fractals are extracted across scales
   ``(3, 5, 8, 12)`` and scored by log-prominence, rejecting tiny noise wiggles.
5. **Joint two-rail evaluation**: instead of picking one isolated ``HIGH`` line
   and one isolated ``LOW`` line and hoping they match, the top non-redundant
   rails on each side compete *together* as enclosing pairs — checking overlap,
   minimum internal height, convergence/apex health, zero body-slicing,
   price containment, alternating top↔bottom touches, and live-price freshness.
6. **Full classic family coverage**:
   - Converging: ``WEDGE_FALLING``, ``WEDGE_RISING``, ``TRIANGLE_ASCENDING``,
     ``TRIANGLE_DESCENDING``, ``TRIANGLE_SYMMETRICAL``, ``PENNANT_BULL``,
     ``PENNANT_BEAR``
   - Parallel / horizontal: ``CHANNEL_DESCENDING``, ``CHANNEL_ASCENDING``,
     ``FLAG_BULL``, ``FLAG_BEAR``, ``RECTANGLE``
   - Diverging: ``BROADENING`` (with ``subtype``: ``ASCENDING``/``DESCENDING``/``EXPANDING``)
   - Pivot reversals: ``DOUBLE_TOP``, ``DOUBLE_BOTTOM``, ``TRIPLE_TOP``,
     ``TRIPLE_BOTTOM``, ``HEAD_AND_SHOULDERS``, ``INVERSE_HEAD_AND_SHOULDERS``
   - Fallback: single major ``TRENDLINE`` (strictly rejecting tiny 2-touch
     micro-lines near live price).
7. **Human-calibrated smart zoom**: ``compute_smart_zoom_x_bars`` and
   ``compute_smart_zoom_y_limits`` frame the whole pattern with balanced left
   lead-in context, readable candle heights, and full inclusion of the trade
   tool (``SL``, ``E1``, ``E2``, ``TP1``, ``TP2``, ``TP3``).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd


MAX_ANALYSIS_BARS = 360
MIN_ANALYSIS_BARS = 45

_BULLISH_SLUGS = frozenset({
    "WEDGE_FALLING", "TRIANGLE_ASCENDING", "FLAG_BULL", "PENNANT_BULL",
    "DOUBLE_BOTTOM", "TRIPLE_BOTTOM", "INVERSE_HEAD_AND_SHOULDERS",
})
_BEARISH_SLUGS = frozenset({
    "WEDGE_RISING", "TRIANGLE_DESCENDING", "FLAG_BEAR", "PENNANT_BEAR",
    "DOUBLE_TOP", "TRIPLE_TOP", "HEAD_AND_SHOULDERS",
})
# Channels are context-continuation / reversal-friendly when aligned cleanly.
_SOFT_BULL_SLUGS = frozenset({"CHANNEL_DESCENDING", "CHANNEL_ASCENDING"})
_SOFT_BEAR_SLUGS = frozenset({"CHANNEL_ASCENDING", "CHANNEL_DESCENDING"})

_DEFAULT_VISIBLE_BARS_BY_TF = {"1h": 115, "4h": 120, "1d": 135}
_MAX_VISIBLE_BARS_BY_TF = {"1h": 240, "4h": 265, "1d": 310}


@dataclass(frozen=True)
class _Pivot:
    index: int
    side: str          # "HIGH" or "LOW"
    price: float       # anchor price in linear space
    log_y: float       # log10(price)
    raw_price: float   # raw high/low
    raw_log_y: float
    prom: float        # log-prominence in units of u_log
    scale: int         # strongest fractal half-width
    is_trimmed: bool   # True when extreme liquidation spike was trimmed to body


@dataclass(frozen=True)
class _Rail:
    side: str          # "HIGH" or "LOW"
    p0: _Pivot         # left defining anchor
    p1: _Pivot         # right defining anchor
    log_slope: float
    log_intercept: float
    first_x: int       # earliest touch index (<= p0.index)
    last_x: int        # latest touch index (>= p1.index)
    touches: tuple[_Pivot, ...]
    touch_count: int
    prom_sum: float
    mean_res_u: float
    body_viol_count: int
    wick_viol_count: int
    break_x: int | None
    score: float

    def log_at(self, x: float) -> float:
        return self.log_slope * float(x) + self.log_intercept

    def price_at(self, x: float) -> float:
        return float(10.0 ** self.log_at(x))


def _iso_ts(stamps: Sequence[Any], idx: int) -> str:
    raw = stamps[int(idx)]
    try:
        ts = pd.Timestamp(raw)
        if not pd.isna(ts):
            return ts.isoformat()
    except Exception:
        pass
    return str(raw)


def _prepare_tape(frame: Any) -> tuple[
    list[Any], np.ndarray, np.ndarray, np.ndarray, np.ndarray,
    np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float, float,
] | None:
    """Validate and convert the tail of an OHLCV DataFrame into log10 arrays."""
    if frame is None or not hasattr(frame, "columns") or len(frame) < MIN_ANALYSIS_BARS:
        return None
    req = ("open", "high", "low", "close")
    if any(col not in frame.columns for col in req):
        return None

    df = frame.tail(MAX_ANALYSIS_BARS).copy()
    if "timestamp" in df.columns:
        raw_stamps = list(df["timestamp"].tolist())
    else:
        raw_stamps = list(df.index.tolist())

    try:
        o = pd.to_numeric(df["open"], errors="coerce").to_numpy(dtype=float)
        h = pd.to_numeric(df["high"], errors="coerce").to_numpy(dtype=float)
        l = pd.to_numeric(df["low"], errors="coerce").to_numpy(dtype=float)
        c = pd.to_numeric(df["close"], errors="coerce").to_numpy(dtype=float)
    except Exception:
        return None

    valid = (
        np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c)
        & (o > 0) & (h > 0) & (l > 0) & (c > 0) & (h >= l)
    )
    if int(np.sum(valid)) < MIN_ANALYSIS_BARS:
        return None
    if not bool(np.all(valid)):
        idxs = np.nonzero(valid)[0]
        o, h, l, c = o[idxs], h[idxs], l[idxs], c[idxs]
        raw_stamps = [raw_stamps[int(k)] for k in idxs]

    h_log = np.log10(h)
    l_log = np.log10(l)
    o_log = np.log10(o)
    c_log = np.log10(c)
    bhi_log = np.maximum(o_log, c_log)
    blo_log = np.minimum(o_log, c_log)
    ranges = h_log - l_log
    pos_ranges = ranges[ranges > 0]
    if pos_ranges.size < MIN_ANALYSIS_BARS // 2:
        return None

    u_global = float(np.median(pos_ranges))
    recent = ranges[-28:]
    pos_recent = recent[recent > 0]
    u_local = float(np.median(pos_recent)) if pos_recent.size >= 8 else u_global
    # Clamp u_local softly so an unusually tiny 2-day pause does not collapse tolerances.
    u_local = max(0.55 * u_global, min(1.85 * u_global, u_local))
    # Blend slightly toward global median for stable multi-month framing.
    u_log = max(u_global, 1e-6)
    u_loc = max(u_local, 1e-6)
    return raw_stamps, o, h, l, c, h_log, l_log, bhi_log, blo_log, c_log, u_log, u_loc


def _extract_pivots(
    h: np.ndarray, l: np.ndarray,
    h_log: np.ndarray, l_log: np.ndarray,
    bhi_log: np.ndarray, blo_log: np.ndarray,
    u_log: float,
) -> tuple[list[_Pivot], list[_Pivot]]:
    """Extract multi-scale prominent swing highs and lows with hybrid wicks."""
    n = len(h_log)
    raw_by_side: dict[str, dict[int, int]] = {"HIGH": {}, "LOW": {}}

    scales = ((3, 3), (5, 5), (8, 8), (12, 12))
    for left, right in scales:
        if n <= left + right + 2:
            continue
        for i in range(left, n - right):
            win_h = h_log[i - left:i + right + 1]
            if h_log[i] >= float(np.max(win_h)) and h_log[i] > float(h_log[i - 1]):
                prev = raw_by_side["HIGH"].get(i, 0)
                if left > prev:
                    raw_by_side["HIGH"][i] = left
            elif (h_log[i] == float(np.max(win_h))
                  and h_log[i] > float(np.max(h_log[i - left:i]))
                  and h_log[i] >= float(np.max(h_log[i + 1:i + right + 1]))):
                prev = raw_by_side["HIGH"].get(i, 0)
                if left > prev:
                    raw_by_side["HIGH"][i] = left

            win_l = l_log[i - left:i + right + 1]
            if l_log[i] <= float(np.min(win_l)) and l_log[i] < float(l_log[i - 1]):
                prev = raw_by_side["LOW"].get(i, 0)
                if left > prev:
                    raw_by_side["LOW"][i] = left
            elif (l_log[i] == float(np.min(win_l))
                  and l_log[i] < float(np.min(l_log[i - left:i]))
                  and l_log[i] <= float(np.min(l_log[i + 1:i + right + 1]))):
                prev = raw_by_side["LOW"].get(i, 0)
                if left > prev:
                    raw_by_side["LOW"][i] = left

    # Allow a very recent 2-bar-confirmed swing touch near the live bar so a
    # fresh rail retest 2 bars before close is visible as an anchor/touch.
    if n >= 10:
        for i in range(max(4, n - 5), n - 1):
            r_end = n
            l_start = max(0, i - 4)
            if h_log[i] >= float(np.max(h_log[l_start:r_end])) and h_log[i] > float(h_log[i - 1]):
                raw_by_side["HIGH"].setdefault(i, 2)
            if l_log[i] <= float(np.min(l_log[l_start:r_end])) and l_log[i] < float(l_log[i - 1]):
                raw_by_side["LOW"].setdefault(i, 2)

    out_high: list[_Pivot] = []
    out_low: list[_Pivot] = []
    for side in ("HIGH", "LOW"):
        is_hi = side == "HIGH"
        built: list[_Pivot] = []
        for idx, scale in sorted(raw_by_side[side].items()):
            hw = max(14, 3 * max(scale, 3))
            lo_i = max(0, idx - hw)
            hi_i = min(n, idx + hw + 1)
            if is_hi:
                left_dep = float(h_log[idx] - np.min(l_log[lo_i:idx])) if idx > lo_i else 0.0
                right_dep = float(h_log[idx] - np.min(l_log[idx + 1:hi_i])) if idx + 1 < hi_i else 0.0
                if idx <= 3:
                    prom_raw = right_dep * 0.85
                elif idx >= n - 4:
                    prom_raw = left_dep * 0.85
                else:
                    prom_raw = min(left_dep, right_dep)
                wick = float(h_log[idx] - bhi_log[idx])
                body = float(bhi_log[idx] - blo_log[idx])
                # Neighbor extreme excluding idx itself (detects lone 1-bar flash spike).
                nb_vals = [h_log[k] for k in range(max(0, idx - 2), min(n, idx + 3)) if k != idx]
                nb_ref = max(nb_vals) if nb_vals else bhi_log[idx]
                spike_excess = float(h_log[idx] - max(bhi_log[idx], nb_ref))
                trimmed = bool(wick > 2.2 * u_log and spike_excess > 1.7 * u_log and wick > 2.0 * max(body, 0.3 * u_log))
                raw_p = float(h[idx])
                raw_ly = float(h_log[idx])
                if trimmed:
                    anc_ly = float(max(bhi_log[idx], nb_ref) + 0.15 * u_log)
                    anc_p = float(10.0 ** anc_ly)
                else:
                    anc_ly = raw_ly
                    anc_p = raw_p
            else:
                left_dep = float(np.max(h_log[lo_i:idx]) - l_log[idx]) if idx > lo_i else 0.0
                right_dep = float(np.max(h_log[idx + 1:hi_i]) - l_log[idx]) if idx + 1 < hi_i else 0.0
                if idx <= 3:
                    prom_raw = right_dep * 0.85
                elif idx >= n - 4:
                    prom_raw = left_dep * 0.85
                else:
                    prom_raw = min(left_dep, right_dep)
                wick = float(blo_log[idx] - l_log[idx])
                body = float(bhi_log[idx] - blo_log[idx])
                nb_vals = [l_log[k] for k in range(max(0, idx - 2), min(n, idx + 3)) if k != idx]
                nb_ref = min(nb_vals) if nb_vals else blo_log[idx]
                spike_excess = float(min(blo_log[idx], nb_ref) - l_log[idx])
                trimmed = bool(wick > 2.2 * u_log and spike_excess > 1.7 * u_log and wick > 2.0 * max(body, 0.3 * u_log))
                raw_p = float(l[idx])
                raw_ly = float(l_log[idx])
                if trimmed:
                    anc_ly = float(min(blo_log[idx], nb_ref) - 0.15 * u_log)
                    anc_p = float(10.0 ** anc_ly)
                else:
                    anc_ly = raw_ly
                    anc_p = raw_p

            prom = prom_raw / u_log
            if prom < 1.05:
                continue
            built.append(_Pivot(
                index=idx, side=side, price=anc_p, log_y=anc_ly,
                raw_price=raw_p, raw_log_y=raw_ly, prom=prom,
                scale=scale, is_trimmed=trimmed,
            ))

        # Merge duplicate pivots within 2 bars, keeping the more extreme one.
        merged: list[_Pivot] = []
        for pv in built:
            if merged and pv.index - merged[-1].index <= 2:
                prev = merged[-1]
                better = (pv.raw_log_y > prev.raw_log_y) if is_hi else (pv.raw_log_y < prev.raw_log_y)
                if better:
                    merged[-1] = pv
            else:
                merged.append(pv)

        # Keep up to 48 strongest pivots (preserving chronological order and
        # always retaining the 4 most recent swings for live-edge relevance).
        if len(merged) > 48:
            recent_keep = {p.index for p in merged[-4:]}
            ranked = sorted(
                merged,
                key=lambda p: (p.prom + 0.35 * p.scale + (1.5 if p.index in recent_keep else 0.0)),
                reverse=True,
            )[:48]
            keep_ix = {p.index for p in ranked}
            merged = [p for p in merged if p.index in keep_ix]

        if is_hi:
            out_high = merged
        else:
            out_low = merged

    return out_high, out_low


def _is_cluster_extreme(pv: _Pivot, pool: Sequence[_Pivot], side: str, u_log: float) -> bool:
    """Reject starting an edge on an interior pivot next to a stronger neighbor."""
    is_hi = side == "HIGH"
    for other in pool:
        if other.index == pv.index:
            continue
        if abs(other.index - pv.index) <= 6:
            if is_hi and other.log_y > pv.log_y + 0.42 * u_log:
                return False
            if not is_hi and other.log_y < pv.log_y - 0.42 * u_log:
                return False
    return True


def _find_candidate_rails(
    pool: Sequence[_Pivot],
    side: str,
    h_log: np.ndarray, l_log: np.ndarray,
    bhi_log: np.ndarray, blo_log: np.ndarray,
    c_log: np.ndarray,
    u_log: float, u_loc: float,
    *,
    max_keep: int = 38,
) -> list[_Rail]:
    """Enumerate and score clean, non-body-slicing log10 rails for one side."""
    n_bars = len(c_log)
    n = n_bars - 1
    if len(pool) < 2:
        return []
    is_hi = side == "HIGH"
    xs_all = np.arange(n_bars, dtype=float)
    p_idx = np.asarray([p.index for p in pool], dtype=float)
    p_ly = np.asarray([p.log_y for p in pool], dtype=float)
    p_raw_ly = np.asarray([p.raw_log_y for p in pool], dtype=float)

    extreme_ok = [_is_cluster_extreme(p, pool, side, u_log) for p in pool]
    tol_u = 0.42
    cands: list[_Rail] = []

    for i in range(len(pool) - 1):
        if not extreme_ok[i]:
            continue
        p0 = pool[i]
        # Avoid tiny micro-lines anchored 5 bars from the right edge.
        if n - p0.index < 14:
            continue
        for j in range(i + 1, len(pool)):
            p1 = pool[j]
            pair_span = p1.index - p0.index
            if pair_span < 12:
                continue
            ls = (p1.log_y - p0.log_y) / float(pair_span)
            # Reject near-vertical lines (> ~7.2% compounded per bar).
            if abs(ls) > 0.030:
                continue
            li = p0.log_y - ls * float(p0.index)

            # Determine factual break after p1 (decisive close or 2 closes beyond).
            break_x: int | None = None
            if p1.index + 1 <= n:
                tail_x = xs_all[p1.index + 1:]
                tail_line = ls * tail_x + li
                tail_c = c_log[p1.index + 1:]
                diff = (tail_c - tail_line) if is_hi else (tail_line - tail_c)
                diff_u = diff / u_log
                decisive = np.nonzero(diff_u > 0.95)[0]
                soft = diff_u > 0.55
                consec_pos: int | None = None
                if soft.size >= 2:
                    both = np.nonzero(soft[:-1] & soft[1:])[0]
                    if both.size:
                        consec_pos = int(both[0])
                hits = []
                if decisive.size:
                    hits.append(int(decisive[0]))
                if consec_pos is not None:
                    hits.append(consec_pos)
                if hits:
                    break_x = int(p1.index + 1 + min(hits))

            if break_x is not None:
                # Only keep broken rails that broke recently (fresh breakout/retest)
                # and lived meaningfully before breaking.
                age_since_break = n - break_x
                max_break_age = min(20, max(10, int(0.18 * (break_x - p0.index))))
                if age_since_break > max_break_age:
                    continue
                if break_x - p0.index < 18:
                    continue

            x_end_ev = (break_x - 1) if break_x is not None else n
            if x_end_ev <= p0.index + 10:
                continue

            # Strict human skin / body-envelope test on [p0.index, x_end_ev].
            seg_len = x_end_ev - p0.index + 1
            seg_line = ls * xs_all[p0.index:x_end_ev + 1] + li
            if is_hi:
                body_over = (bhi_log[p0.index:x_end_ev + 1] - seg_line) / u_log
                wick_over = (h_log[p0.index:x_end_ev + 1] - seg_line) / u_log
            else:
                body_over = (seg_line - blo_log[p0.index:x_end_ev + 1]) / u_log
                wick_over = (seg_line - l_log[p0.index:x_end_ev + 1]) / u_log

            max_body_over = float(np.max(body_over))
            if max_body_over > 0.78:
                continue
            body_viol_n = int(np.sum(body_over > 0.42))
            if body_viol_n > max(2, int(0.035 * seg_len)):
                continue
            # Also reject lines with a whole cluster of wicks piercing through.
            wick_viol_n = int(np.sum(wick_over > 0.90))
            if wick_viol_n > max(2, int(0.035 * seg_len)):
                continue
            # Reject a huge sustained pivot poke in the middle (even via raw wick).
            if int(np.sum(wick_over > 1.85)) > 2:
                continue

            # Reject rails whose defining pair doesn't hold against a slightly
            # wider interior extreme pivot right inside [p0, x_end_ev].
            p_line = ls * p_idx + li
            res_anc = np.abs(p_ly - p_line) / u_log
            res_raw = np.abs(p_raw_ly - p_line) / u_log
            res_best = np.minimum(res_anc, res_raw)

            in_ev = p_idx <= float(x_end_ev + 1)
            # Only look slightly left of p0 if cleanly collinear without piercing.
            near_mask = in_ev & (p_idx >= float(p0.index)) & (res_best <= tol_u)
            hit_positions = np.nonzero(near_mask)[0]
            if hit_positions.size < 2:
                continue

            min_gap = max(5, int(0.055 * max(pair_span, x_end_ev - p0.index)))
            touches: list[_Pivot] = []
            t_res: list[float] = []
            for pos in hit_positions:
                pv = pool[int(pos)]
                rv = float(res_best[int(pos)])
                if touches and (pv.index - touches[-1].index) < min_gap:
                    # Keep the defining anchor or the tighter/more prominent touch.
                    prev_is_def = touches[-1].index in (p0.index, p1.index)
                    cur_is_def = pv.index in (p0.index, p1.index)
                    if (cur_is_def and not prev_is_def) or (
                        cur_is_def == prev_is_def and rv < t_res[-1]
                    ):
                        touches[-1] = pv
                        t_res[-1] = rv
                else:
                    touches.append(pv)
                    t_res.append(rv)

            # Guarantee both defining pivots count if distinct enough.
            if p0.index not in {t.index for t in touches}:
                touches.insert(0, p0)
                t_res.insert(0, 0.0)
            if p1.index not in {t.index for t in touches}:
                touches.append(p1)
                t_res.append(0.0)
            touches.sort(key=lambda t: t.index)
            t_count = len(touches)
            if t_count < 2:
                continue

            first_x = touches[0].index
            last_x = touches[-1].index
            live_span = n - first_x
            if last_x - first_x < 12:
                continue

            # Must remain somewhat near live price (avoid distant dead lines).
            # Use global u_log (not compressed u_loc) with generous coarse cap so
            # the opposite rail of a tall converging wedge is still retained when
            # live price sits calmly against the active rail.
            dist_live_u = abs(float(c_log[n]) - (ls * float(n) + li)) / u_log
            if dist_live_u > 36.0:
                continue
            # Also if unbroken, shouldn't leave the rail untouched for 85%+ of history
            # when very long, unless it's a 3+ touch macro boundary.
            stale_age = n - last_x
            if break_x is None and t_count == 2 and stale_age > max(55, int(0.58 * live_span)):
                continue

            prom_sum = sum(min(t.prom, 6.0) for t in touches)
            mean_res = float(sum(t_res) / max(len(t_res), 1))
            # Soft score for pruning per-side rail pool (joint scoring runs later).
            span_factor = math.log1p(float(last_x - first_x))
            fit_factor = 1.0 / (1.0 + 1.8 * mean_res + 0.55 * body_viol_n + 0.25 * wick_viol_n)
            prox_factor = 1.0 / (1.0 + max(0.0, dist_live_u - 2.0) * 0.14)
            # Sweet spot for starting pivot prominence.
            start_bonus = 1.0 + 0.12 * min(p0.prom, 5.0)
            touch_factor = (float(t_count) ** 1.95) * (1.0 + 0.18 * (prom_sum / t_count))
            score = touch_factor * span_factor * fit_factor * prox_factor * start_bonus
            cands.append(_Rail(
                side=side, p0=p0, p1=p1, log_slope=ls, log_intercept=li,
                first_x=first_x, last_x=last_x, touches=tuple(touches),
                touch_count=t_count, prom_sum=prom_sum, mean_res_u=mean_res,
                body_viol_count=body_viol_n, wick_viol_count=wick_viol_n,
                break_x=break_x, score=score,
            ))

    if not cands:
        return []

    cands.sort(key=lambda r: r.score, reverse=True)
    # Deduplicate near-identical rails while preserving diverse scales & angles
    # (e.g. a flat resistance rail AND a slanted macro resistance rail both survive).
    kept: list[_Rail] = []
    for r in cands:
        dup = False
        for k in kept:
            if abs(r.first_x - k.first_x) <= 10:
                x_mid = 0.5 * (max(r.first_x, k.first_x) + float(n))
                d0 = abs(r.log_at(max(r.first_x, k.first_x)) - k.log_at(max(r.first_x, k.first_x))) / u_log
                dm = abs(r.log_at(x_mid) - k.log_at(x_mid)) / u_log
                dn = abs(r.log_at(n) - k.log_at(n)) / u_log
                if max(d0, dm, dn) <= 0.45:
                    dup = True
                    break
        if not dup:
            kept.append(r)
            if len(kept) >= max_keep:
                break
    return kept


def _detect_flagpole(
    c_log: np.ndarray, h_log: np.ndarray, l_log: np.ndarray,
    xs: int, pat_span: int, w_ov: float, u_log: float,
) -> tuple[int, float]:
    """Return ``(direction, abs_move_log)`` for an impulsive flagpole before ``xs``."""
    if xs < 10 or pat_span > 62:
        return 0, 0.0
    best_dir = 0
    best_move = 0.0
    for look in (max(8, int(0.4 * pat_span)), max(14, int(0.75 * pat_span)), max(22, int(1.15 * pat_span))):
        s = max(0, xs - look)
        if xs - s < 7:
            continue
        seg_h = h_log[s:xs + 1]
        seg_l = l_log[s:xs + 1]
        hi_i = int(np.argmax(seg_h))
        lo_i = int(np.argmin(seg_l))
        net = float(c_log[xs] - c_log[s])
        total_path = float(np.sum(seg_h - seg_l))
        if total_path <= 1e-12:
            continue
        swing = float(seg_h[hi_i] - seg_l[lo_i])
        eff = abs(net) / total_path
        if swing >= max(5.2 * u_log, 1.45 * w_ov) and eff >= 0.20:
            d = 1 if (net > 0 and lo_i < hi_i) else (-1 if (net < 0 and hi_i < lo_i) else 0)
            if d != 0 and swing > best_move:
                best_dir = d
                best_move = swing
    return best_dir, best_move


def _count_alternations(
    upper: _Rail, lower: _Rail, xs: int, x_ref: int,
) -> tuple[int, int, int]:
    """Return ``(n_upper_touches, n_lower_touches, alternations)`` inside window."""
    u_pts = [(t.index, "U") for t in upper.touches if xs <= t.index <= x_ref + 2]
    l_pts = [(t.index, "L") for t in lower.touches if xs <= t.index <= x_ref + 2]
    seq = sorted(u_pts + l_pts, key=lambda item: item[0])
    if not seq:
        return len(u_pts), len(l_pts), 0
    alt = 0
    last_side = seq[0][1]
    last_x = seq[0][0]
    for ix, sd in seq[1:]:
        if sd != last_side and (ix - last_x) >= 3:
            alt += 1
            last_side = sd
            last_x = ix
        elif sd == last_side:
            last_x = ix
    return len(u_pts), len(l_pts), alt


def _direction_multiplier(slug: str, break_dir: str, direction: str) -> float:
    """Soft contextual boost for patterns agreeing with the Smart Money direction."""
    d = str(direction or "").upper()
    if d not in ("LONG", "SHORT"):
        return 1.0
    if break_dir:
        if (d == "LONG" and break_dir == "UP") or (d == "SHORT" and break_dir == "DOWN"):
            return 1.24
        return 0.72
    if d == "LONG":
        if slug in _BULLISH_SLUGS:
            return 1.18
        if slug in _SOFT_BULL_SLUGS:
            return 1.05
        if slug in _BEARISH_SLUGS:
            return 0.88
    else:
        if slug in _BEARISH_SLUGS:
            return 1.18
        if slug in _SOFT_BEAR_SLUGS:
            return 1.05
        if slug in _BULLISH_SLUGS:
            return 0.88
    return 1.0


def _classify_and_score_pair(
    upper: _Rail, lower: _Rail,
    c_log: np.ndarray, h_log: np.ndarray, l_log: np.ndarray,
    u_log: float, u_loc: float, direction: str,
) -> dict[str, Any] | None:
    """Validate and score a joint (upper, lower) rail pair in log10 space."""
    n = len(c_log) - 1
    # At most one side may be freshly broken (a pair broken both ways is dead).
    if upper.break_x is not None and lower.break_x is not None:
        return None

    xs = min(upper.first_x, lower.first_x)
    ov_s = max(upper.first_x, lower.first_x)
    brk_x = upper.break_x if upper.break_x is not None else lower.break_x
    x_ref = min(n, brk_x - 1) if brk_x is not None else n
    total_span = n - xs
    ov_span = x_ref - ov_s
    if total_span < 18 or ov_span < 14:
        return None
    # Reject pairing a 180-bar old rail with a tiny 20-bar micro rail near live.
    if ov_span < 0.45 * float(max(x_ref - xs, 1)):
        return None
    if abs(upper.first_x - lower.first_x) > max(36, int(0.55 * total_span)):
        return None

    w_ov = upper.log_at(ov_s) - lower.log_at(ov_s)
    w_ref = upper.log_at(x_ref) - lower.log_at(x_ref)
    x_mid = 0.5 * (ov_s + x_ref)
    w_mid = upper.log_at(x_mid) - lower.log_at(x_mid)
    if w_ov <= 0 or w_ref <= 0 or w_mid <= 0:
        return None

    # Minimum internal height (prevents paper-thin horizontal slivers).
    w_max = max(w_ov, w_ref)
    min_h_u = 3.2 if total_span < 60 else 4.2
    if (w_max / u_log) < min_h_u or (w_mid / u_log) < 2.2:
        return None
    # Also ensure upper rail actually sits above lower at start anchor xs.
    if upper.log_at(xs) <= lower.log_at(xs):
        return None

    w_ratio = w_ref / w_ov
    min_w_ratio = 0.11 if total_span <= 54 else 0.14
    if w_ratio < min_w_ratio or w_ratio > 2.35:
        return None

    # Apex position for converging structures.
    ls_u, ls_l = upper.log_slope, lower.log_slope
    slope_diff = ls_l - ls_u
    apex_x: float | None = None
    if slope_diff > 1e-12:  # converging
        apex_x = (upper.log_intercept - lower.log_intercept) / slope_diff
        if brk_x is None:
            if apex_x < float(n) - 1.0:
                return None
        else:
            if apex_x < float(n) - max(5.0, 0.10 * float(total_span)):
                return None
        # Ensure minimum internal width at reference/live isn't microscopic.
        min_w_ref_u = 0.85 if total_span <= 54 else 1.15
        if (w_ref / u_log) < min_w_ref_u:
            return None

    # Live-price relevance (inside/hugging the pattern OR freshly broken out).
    u_live = upper.log_at(n)
    l_live = lower.log_at(n)
    c_now = float(c_log[n])
    break_dir = ""
    if brk_x is not None:
        if upper.break_x is not None:
            if c_now < u_live - 1.5 * u_loc:
                return None  # failed breakout deep back inside; let unbroken pair compete
            dist_brk = abs(c_now - u_live) / u_loc
            if dist_brk > 4.6:
                return None
            break_dir = "UP"
        else:
            if c_now > l_live + 1.5 * u_loc:
                return None
            dist_brk = abs(c_now - l_live) / u_loc
            if dist_brk > 4.6:
                return None
            break_dir = "DOWN"
        if (n - brk_x) > 16:
            return None
    else:
        if c_now > u_live + 0.95 * u_loc or c_now < l_live - 0.95 * u_loc:
            return None
        if c_now >= u_live + 0.25 * u_loc:
            break_dir = "UP"
        elif c_now <= l_live - 0.25 * u_loc:
            break_dir = "DOWN"

    # Containment & internal oscillation quality (rejects empty-air shells).
    seg_x = np.arange(ov_s, x_ref + 1, dtype=float)
    seg_u = ls_u * seg_x + upper.log_intercept
    seg_l = ls_l * seg_x + lower.log_intercept
    seg_w = np.maximum(seg_u - seg_l, 1e-9)
    seg_c = c_log[ov_s:x_ref + 1]
    pos = (seg_c - seg_l) / seg_w
    inside_frac = float(np.mean((pos >= -0.08) & (pos <= 1.08)))
    if inside_frac < 0.78:
        return None
    low_band = float(np.mean(pos <= 0.42))
    high_band = float(np.mean(pos >= 0.58))
    pos_std = float(np.std(pos))
    if pos_std < 0.19 or low_band < 0.16 or high_band < 0.16:
        return None

    # Alternating top↔bottom touches.
    nu, nl, alt = _count_alternations(upper, lower, xs, x_ref)
    if nu < 2 or nl < 2 or (nu + nl) < 4 or alt < 3:
        return None

    # Recency of most recent interaction with either rail.
    last_touch = max(upper.last_x, lower.last_x)
    touch_age = n - last_touch
    if touch_age > max(28, int(0.40 * total_span)):
        return None
    # Both individual rails must have participated recently enough (no stale
    # 120-bar-old touch paired with a 1-week recent bottom).
    if brk_x is None:
        if (n - upper.last_x) > max(48, int(0.62 * total_span)):
            return None
        if (n - lower.last_x) > max(48, int(0.62 * total_span)):
            return None
        # For a plain 2+2 pair, require genuinely strong prominent swings.
        if (nu + nl) == 4:
            if min(upper.p0.prom, lower.p0.prom) < 1.9 or total_span < 22:
                return None

    # Reject runaway rails that fly far into empty space above/below the actual
    # price excursion inside [xs, x_ref] (e.g. a steep upper line at 2x price
    # over a pump-and-dump).
    hi_pat = float(np.max(h_log[xs:x_ref + 1]))
    lo_pat = float(np.min(l_log[xs:x_ref + 1]))
    pat_range = max(hi_pat - lo_pat, 1e-9)
    max_sky = max(2.2 * u_log, 0.21 * pat_range)
    if (u_live - hi_pat) > max_sky or (lo_pat - l_live) > max_sky:
        return None

    # Classify the exact geometry using canonical slugs.
    du = ls_u * float(ov_span)
    dl = ls_l * float(ov_span)
    flat_thr = max(0.95 * u_log, 0.14 * w_max)
    u_flat = (abs(du) <= flat_thr) or (abs(du) <= 1.85 * u_log and abs(du) <= 0.22 * abs(dl))
    l_flat = (abs(dl) <= flat_thr) or (abs(dl) <= 1.85 * u_log and abs(dl) <= 0.22 * abs(du))

    slug = ""
    subtype = ""
    clarity = 1.0
    if w_ratio >= 1.26 and total_span >= 28 and (nu + nl) >= 5 and alt >= 4:
        # Diverging / broadening formation (megaphone): strictly reject runaway
        # outer lines shooting into empty sky above/below a random pump-and-dump.
        hi_pat = float(np.max(h_log[xs:x_ref + 1]))
        lo_pat = float(np.min(l_log[xs:x_ref + 1]))
        pat_range = max(hi_pat - lo_pat, 1e-9)
        u_excess = u_live - hi_pat
        l_excess = lo_pat - l_live
        max_excess = max(1.8 * u_log, 0.18 * pat_range)
        both_recent = (
            (n - upper.last_x) <= max(36, int(0.45 * total_span))
            and (n - lower.last_x) <= max(36, int(0.45 * total_span))
        )
        # Ensure the upper start isn't a minor bounce right after a taller peak.
        pre_u = h_log[max(0, upper.first_x - 18):upper.first_x]
        pre_l = l_log[max(0, lower.first_x - 18):lower.first_x]
        clean_heads = (
            (pre_u.size == 0 or float(np.max(pre_u)) <= upper.p0.log_y + 0.85 * u_log or ls_u < 0)
            and (pre_l.size == 0 or float(np.min(pre_l)) >= lower.p0.log_y - 0.85 * u_log or ls_l > 0)
        )
        if (not (u_flat and l_flat)
                and (w_ov / u_log) >= 3.2
                and (u_live - l_live) <= 1.25 * pat_range
                and u_excess <= max_excess
                and l_excess <= max_excess
                and (brk_x is not None or both_recent)
                and clean_heads):
            slug = "BROADENING"
            if ls_u > 0 and ls_l > 0:
                subtype = "ASCENDING"
            elif ls_u < 0 and ls_l < 0:
                subtype = "DESCENDING"
            else:
                subtype = "EXPANDING"
            clarity = 0.78  # strongly prefer textbook wedges/channels/triangles on ties
    elif u_flat and l_flat and 0.76 <= w_ratio <= 1.24 and total_span >= 24:
        slug = "RECTANGLE"
        clarity = 0.96
    elif u_flat and (not l_flat) and ls_l > 0 and w_ratio <= 0.78:
        slug = "TRIANGLE_ASCENDING"
        clarity = 1.08
    elif l_flat and (not u_flat) and ls_u < 0 and w_ratio <= 0.78:
        slug = "TRIANGLE_DESCENDING"
        clarity = 1.08
    elif 0.72 <= w_ratio <= 1.26 and (not u_flat) and (not l_flat) and (ls_u * ls_l > 0):
        pole_dir, pole_move = _detect_flagpole(c_log, h_log, l_log, xs, total_span, w_ov, u_log)
        if ls_u < 0:
            if pole_dir == 1 and 14 <= total_span <= 58 and w_ov <= 0.78 * pole_move:
                slug = "FLAG_BULL"
                clarity = 1.06
            else:
                slug = "CHANNEL_DESCENDING"
                clarity = 1.04
        else:
            if pole_dir == -1 and 14 <= total_span <= 58 and w_ov <= 0.78 * pole_move:
                slug = "FLAG_BEAR"
                clarity = 1.06
            else:
                slug = "CHANNEL_ASCENDING"
                clarity = 1.04
    elif w_ratio < 0.76 and (not u_flat) and (not l_flat) and (ls_u * ls_l > 0):
        # Reject near-parallel wedge with absurdly distant apex.
        if apex_x is not None and apex_x > float(n) + 2.8 * float(total_span):
            slug = "CHANNEL_DESCENDING" if ls_u < 0 else "CHANNEL_ASCENDING"
            clarity = 0.98
        elif ls_u < ls_l < 0:
            slug = "WEDGE_FALLING"
            clarity = 1.12
        elif ls_l > ls_u > 0:
            slug = "WEDGE_RISING"
            clarity = 1.12
    elif w_ratio <= 0.76 and ls_u < 0 and ls_l > 0 and (not u_flat) and (not l_flat):
        ratio_sl = abs(ls_u) / max(abs(ls_l), 1e-12)
        if 0.28 <= ratio_sl <= 3.55:
            pole_dir, pole_move = _detect_flagpole(c_log, h_log, l_log, xs, total_span, w_ov, u_log)
            if pole_dir != 0 and 14 <= total_span <= 52 and w_ov <= 0.78 * pole_move:
                slug = "PENNANT_BULL" if pole_dir == 1 else "PENNANT_BEAR"
                clarity = 1.05
            else:
                slug = "TRIANGLE_SYMMETRICAL"
                clarity = 1.06

    if not slug:
        return None

    # Joint human-eye quality score.
    total_touches = nu + nl
    touch_score = (float(total_touches) ** 1.75) * (1.0 + 0.16 * min(nu, nl))
    alt_score = 1.0 + 0.26 * min(alt, 8)
    prom_avg = (upper.prom_sum + lower.prom_sum) / max(upper.touch_count + lower.touch_count, 1)
    prom_score = 0.75 + 0.22 * min(prom_avg, 5.5)

    # Prefer natural macro spans (45–190 bars) over tiny 20-bar wiggles or 350-bar fossils.
    log_span = math.log(float(total_span))
    log_ideal = math.log(96.0)
    span_score = math.exp(-0.5 * ((log_span - log_ideal) / 0.85) ** 2)
    span_score = 0.55 + 0.65 * span_score

    # Prefer healthy internal oscillation & clean boundaries.
    fill_score = 0.70 + 0.60 * min(pos_std / 0.30, 1.15)
    ov_score = 0.70 + 0.35 * (float(ov_span) / float(max(total_span, 1)))
    fit_pen = 1.0 / (
        1.0
        + 1.3 * (upper.mean_res_u + lower.mean_res_u)
        + 0.45 * (upper.body_viol_count + lower.body_viol_count)
        + 0.18 * (upper.wick_viol_count + lower.wick_viol_count)
    )
    # Engagement boost when price is right at a boundary or freshly broke out.
    near_edge_u = min(abs(c_now - u_live), abs(c_now - l_live)) / u_loc
    if brk_x is not None:
        fresh_score = 1.18 * (1.0 / (1.0 + 0.08 * (n - brk_x)))
    else:
        fresh_score = 1.0 + (0.14 if near_edge_u <= 1.2 else 0.0) - 0.18 * (touch_age / max(total_span, 1))
        fresh_score = max(0.75, fresh_score)

    # Also check how cleanly the pair's height matches the enclosing tape height
    # (prevents choosing a tiny sub-wedge covering 12% of a huge rally when a full
    # macro channel/wedge spans 60% of the rally).
    tape_span = float(np.max(h_log[xs:n + 1]) - np.min(l_log[xs:n + 1]))
    height_share = w_max / max(tape_span, 1e-9)
    height_score = 0.72 + 0.40 * min(height_share, 1.0)

    # For converging patterns, reward clean apex distance (20–120% of span ahead).
    apex_score = 1.0
    if apex_x is not None and slope_diff > 1e-12 and w_ratio < 0.78:
        ahead_frac = (apex_x - float(n)) / float(max(total_span, 1))
        if -0.05 <= ahead_frac <= 0.95:
            apex_score = 1.10
        elif ahead_frac > 1.8:
            apex_score = 0.88

    # Alignment with Smart Money cohort direction.
    dir_mult = _direction_multiplier(slug, break_dir, direction)

    score = (
        touch_score * alt_score * prom_score * span_score * fill_score
        * ov_score * fit_pen * fresh_score * height_score * apex_score
        * clarity * dir_mult
    )
    return {
        "kind": "PAIR",
        "slug": slug,
        "subtype": subtype,
        "upper": upper,
        "lower": lower,
        "first_x": xs,
        "last_x": n,
        "span": total_span,
        "touches": total_touches,
        "u_touches": nu,
        "l_touches": nl,
        "alternations": alt,
        "w_ratio": w_ratio,
        "height_u": w_max / u_log,
        "apex_x": apex_x,
        "break_x": brk_x,
        "break_direction": break_dir,
        "status": "FRESH_BREAK" if brk_x is not None else "ACTIVE",
        "score": float(score),
    }


def _alternating_zigzag(
    highs: Sequence[_Pivot], lows: Sequence[_Pivot],
    u_log: float, *, min_prom: float = 1.9, min_step: int = 5,
) -> list[_Pivot]:
    """Build a clean strictly-alternating H-L-H-L swing sequence."""
    combined = sorted(
        [p for p in (*highs, *lows) if p.prom >= min_prom],
        key=lambda p: p.index,
    )
    zz: list[_Pivot] = []
    for pv in combined:
        if not zz:
            zz.append(pv)
            continue
        prev = zz[-1]
        if pv.side == prev.side:
            better = (pv.log_y > prev.log_y) if pv.side == "HIGH" else (pv.log_y < prev.log_y)
            if better:
                zz[-1] = pv
        else:
            if (pv.index - prev.index) >= min_step and abs(pv.log_y - prev.log_y) >= 2.0 * u_log:
                zz.append(pv)
    return zz


def _detect_pivot_reversals(
    highs: Sequence[_Pivot], lows: Sequence[_Pivot],
    c_log: np.ndarray, h_log: np.ndarray, l_log: np.ndarray,
    u_log: float, u_loc: float, direction: str,
) -> dict[str, Any] | None:
    """Detect Double/Triple Top/Bottom and Head & Shoulders / Inverse H&S."""
    n = len(c_log) - 1
    c_now = float(c_log[n])
    cands: list[dict[str, Any]] = []

    for min_prom in (2.3, 1.75):
        zz = _alternating_zigzag(highs, lows, u_log, min_prom=min_prom, min_step=5)
        if len(zz) < 3:
            continue
        m = len(zz)

        # ── Head & Shoulders / Inverse H&S (5 pivots: S1, N1, H, N2, S2) ───
        for k in range(m - 4):
            a, b, c, d, e = zz[k:k + 5]
            if not (a.side == c.side == e.side and b.side == d.side):
                continue
            span = e.index - a.index
            if span < 24 or span > 185 or (n - e.index) > 34:
                continue
            leg1 = c.index - a.index
            leg2 = e.index - c.index
            if leg1 < 10 or leg2 < 10 or not (0.42 <= leg1 / leg2 <= 2.38):
                continue
            is_top = a.side == "HIGH"
            nk_slope = (d.log_y - b.log_y) / float(max(d.index - b.index, 1))
            nk_int = b.log_y - nk_slope * float(b.index)
            nk_at_h = nk_slope * float(c.index) + nk_int
            nk_at_n = nk_slope * float(n) + nk_int
            if is_top:
                depth = c.log_y - nk_at_h
                sh_diff = abs(a.log_y - e.log_y)
                head_margin = c.log_y - max(a.log_y, e.log_y)
                if depth < 4.2 * u_log or head_margin < max(1.1 * u_log, 0.18 * depth):
                    continue
                if sh_diff > max(1.0 * u_log, 0.22 * depth):
                    continue
                if abs(d.log_y - b.log_y) > 0.34 * depth:
                    continue
                if c_now > max(a.log_y, e.log_y) + 0.6 * u_loc or c_now < nk_at_n - 3.6 * u_loc:
                    continue
                slug = "HEAD_AND_SHOULDERS"
                brk_dir = "DOWN" if c_now < nk_at_n - 0.35 * u_loc else ""
            else:
                depth = nk_at_h - c.log_y
                sh_diff = abs(a.log_y - e.log_y)
                head_margin = min(a.log_y, e.log_y) - c.log_y
                if depth < 4.2 * u_log or head_margin < max(1.1 * u_log, 0.18 * depth):
                    continue
                if sh_diff > max(1.0 * u_log, 0.22 * depth):
                    continue
                if abs(d.log_y - b.log_y) > 0.34 * depth:
                    continue
                if c_now < min(a.log_y, e.log_y) - 0.6 * u_loc or c_now > nk_at_n + 3.6 * u_loc:
                    continue
                slug = "INVERSE_HEAD_AND_SHOULDERS"
                brk_dir = "UP" if c_now > nk_at_n + 0.35 * u_loc else ""

            sym = 1.0 - min(sh_diff / max(depth, 1e-9), 0.30)
            time_sym = 1.0 - min(abs(leg1 - leg2) / float(max(leg1, leg2)), 0.60) * 0.5
            score = 62.0 * sym * time_sym * (0.85 + 0.08 * min(depth / u_log, 10.0))
            score *= _direction_multiplier(slug, brk_dir, direction)
            cands.append({
                "kind": "PIVOT",
                "slug": slug,
                "pivots": (a, b, c, d, e),
                "nk_p0": b,
                "nk_p1": d,
                "first_x": a.index,
                "last_x": n,
                "span": n - a.index,
                "touches": 5,
                "alternations": 4,
                "height_u": depth / u_log,
                "break_direction": brk_dir,
                "status": "FRESH_BREAK" if brk_dir else "ACTIVE",
                "score": float(score),
            })

        # ── Triple Top / Triple Bottom (5 pivots: P1, N1, P2, N2, P3) ──────
        for k in range(m - 4):
            a, b, c, d, e = zz[k:k + 5]
            if not (a.side == c.side == e.side and b.side == d.side):
                continue
            span = e.index - a.index
            if span < 22 or span > 180 or (n - e.index) > 30:
                continue
            is_top = a.side == "HIGH"
            tops = [a.log_y, c.log_y, e.log_y]
            spread = max(tops) - min(tops)
            nk_avg = 0.5 * (b.log_y + d.log_y)
            depth = (min(tops) - nk_avg) if is_top else (nk_avg - max(tops))
            if depth < 3.6 * u_log or spread > max(0.90 * u_log, 0.14 * depth):
                continue
            if abs(d.log_y - b.log_y) > 0.36 * depth:
                continue
            if is_top and (c_now > max(tops) + 0.5 * u_loc or c_now < nk_avg - 3.4 * u_loc):
                continue
            if (not is_top) and (c_now < min(tops) - 0.5 * u_loc or c_now > nk_avg + 3.4 * u_loc):
                continue
            slug = "TRIPLE_TOP" if is_top else "TRIPLE_BOTTOM"
            brk_dir = ("DOWN" if (is_top and c_now < nk_avg - 0.35 * u_loc)
                       else ("UP" if ((not is_top) and c_now > nk_avg + 0.35 * u_loc) else ""))
            sym = 1.0 - min(spread / max(depth, 1e-9), 0.25)
            score = 54.0 * sym * (0.85 + 0.08 * min(depth / u_log, 10.0))
            score *= _direction_multiplier(slug, brk_dir, direction)
            cands.append({
                "kind": "PIVOT",
                "slug": slug,
                "pivots": (a, b, c, d, e),
                "nk_p0": b,
                "nk_p1": d,
                "first_x": a.index,
                "last_x": n,
                "span": n - a.index,
                "touches": 5,
                "alternations": 4,
                "height_u": depth / u_log,
                "break_direction": brk_dir,
                "status": "FRESH_BREAK" if brk_dir else "ACTIVE",
                "score": float(score),
            })

        # ── Double Top / Double Bottom (3 pivots: P1, N1, P2) ──────────────
        for k in range(m - 2):
            a, b, c = zz[k:k + 3]
            if not (a.side == c.side and b.side != a.side):
                continue
            span = c.index - a.index
            if span < 14 or span > 125 or (n - c.index) > 28:
                continue
            mid_pos = (b.index - a.index) / float(span)
            if not (0.24 <= mid_pos <= 0.76):
                continue
            is_top = a.side == "HIGH"
            diff = abs(a.log_y - c.log_y)
            depth = (min(a.log_y, c.log_y) - b.log_y) if is_top else (b.log_y - max(a.log_y, c.log_y))
            if depth < 4.2 * u_log or diff > max(0.75 * u_log, 0.12 * depth):
                continue
            # Ensure no candle close broke strongly beyond the twin peaks/troughs between them.
            inner_c = c_log[a.index + 1:c.index]
            if inner_c.size:
                if is_top and float(np.max(inner_c)) > max(a.log_y, c.log_y) + 0.35 * u_log:
                    continue
                if (not is_top) and float(np.min(inner_c)) < min(a.log_y, c.log_y) - 0.35 * u_log:
                    continue
            if is_top and (c_now > max(a.log_y, c.log_y) + 0.5 * u_loc or c_now < b.log_y - 3.0 * u_loc):
                continue
            if (not is_top) and (c_now < min(a.log_y, c.log_y) - 0.5 * u_loc or c_now > b.log_y + 3.0 * u_loc):
                continue
            # Require a meaningful prior trend/leg before the first peak/trough
            # so a flat sideways bounce isn't mislabeled Double Top/Bottom.
            slug = "DOUBLE_TOP" if is_top else "DOUBLE_BOTTOM"
            brk_dir = ("DOWN" if (is_top and c_now < b.log_y - 0.35 * u_loc)
                       else ("UP" if ((not is_top) and c_now > b.log_y + 0.35 * u_loc) else ""))
            sym = 1.0 - min(diff / max(depth, 1e-9), 0.20)
            score = 38.0 * sym * (0.82 + 0.08 * min(depth / u_log, 10.0))
            score *= _direction_multiplier(slug, brk_dir, direction)
            cands.append({
                "kind": "PIVOT",
                "slug": slug,
                "pivots": (a, b, c),
                "nk_p0": b,
                "nk_p1": b,
                "first_x": a.index,
                "last_x": n,
                "span": n - a.index,
                "touches": 3,
                "alternations": 2,
                "height_u": depth / u_log,
                "break_direction": brk_dir,
                "status": "FRESH_BREAK" if brk_dir else "ACTIVE",
                "score": float(score),
            })

    if not cands:
        return None
    return max(cands, key=lambda item: item["score"])


def _select_single_trendline(
    high_rails: Sequence[_Rail], low_rails: Sequence[_Rail],
    c_log: np.ndarray, u_log: float, u_loc: float, direction: str,
) -> dict[str, Any] | None:
    """Fallback single major multi-touch trendline (strictly no micro-lines)."""
    n = len(c_log) - 1
    c_now = float(c_log[n])
    d = str(direction or "").upper()
    best: dict[str, Any] | None = None

    for rail in (*high_rails, *low_rails):
        touch_span = rail.last_x - rail.first_x
        live_span = n - rail.first_x
        # Eliminate stubby 2-touch micro-lines near live price.
        if touch_span < 26 or live_span < 30:
            continue
        # Must have visible slope (flat standalone lines belong to S/D zones).
        if abs(rail.log_slope) * float(live_span) < 1.35 * u_log:
            continue
        if rail.touch_count == 2:
            if touch_span < 36 or live_span < 42:
                continue
            if min(rail.p0.prom, rail.p1.prom) < 2.5:
                continue
            if (n - rail.last_x) > 30:
                continue
            if rail.body_viol_count > 0:
                continue

        # Must actually interact with live price (near rail or freshly broken).
        y_live = rail.log_at(n)
        dist_u = abs(c_now - y_live) / u_loc
        if rail.break_x is not None:
            if (n - rail.break_x) > 12 or dist_u > 4.2:
                continue
        else:
            if dist_u > 3.8:
                continue

        # Direction context weight: on LONG prefer rising support beneath price
        # or falling resistance overhead (breakout line); mirror for SHORT.
        is_hi = rail.side == "HIGH"
        dir_w = 1.0
        if d == "LONG":
            if (not is_hi and rail.log_slope > 0) or (is_hi and rail.log_slope < 0):
                dir_w = 1.30
            else:
                dir_w = 0.72
        elif d == "SHORT":
            if (is_hi and rail.log_slope < 0) or (not is_hi and rail.log_slope > 0):
                dir_w = 1.30
            else:
                dir_w = 0.72

        if rail.break_x is not None:
            brk_dir = "UP" if is_hi else "DOWN"
            if (d == "LONG" and brk_dir == "DOWN") or (d == "SHORT" and brk_dir == "UP"):
                dir_w *= 0.65
            elif d in ("LONG", "SHORT"):
                dir_w *= 1.15
        else:
            brk_dir = ""

        touch_w = float(rail.touch_count) ** 2.35
        span_w = float(live_span) ** 0.65
        prom_w = 0.75 + 0.18 * min(rail.prom_sum / rail.touch_count, 5.5)
        prox_w = 1.0 / (1.0 + 0.25 * max(0.0, dist_u - 0.8))
        fit_w = 1.0 / (1.0 + 1.5 * rail.mean_res_u + 0.5 * rail.body_viol_count)
        score = touch_w * span_w * prom_w * prox_w * fit_w * dir_w

        item = {
            "kind": "SINGLE",
            "slug": "TRENDLINE",
            "rail": rail,
            "first_x": rail.first_x,
            "last_x": n,
            "span": live_span,
            "touches": rail.touch_count,
            "break_x": rail.break_x,
            "break_direction": brk_dir,
            "status": "FRESH_BREAK" if rail.break_x is not None else "ACTIVE",
            "score": float(score),
        }
        if best is None or item["score"] > best["score"]:
            best = item
    return best


def _serialize_rail(
    rail: _Rail, stamps: Sequence[Any], n: int,
) -> dict[str, Any]:
    """Convert a ``_Rail`` into the exact canonical log-fit dict for ``messages_v7``."""
    p0, p1 = rail.p0, rail.p1
    x0, x1 = int(p0.index), int(p1.index)
    y0, y1 = float(p0.price), float(p1.price)
    slope_lin = (y1 - y0) / float(max(x1 - x0, 1))
    intercept_lin = y0 - slope_lin * float(x0)

    def _pt(pv: _Pivot, role: str = "TOUCH") -> dict[str, Any]:
        return {
            "ts": _iso_ts(stamps, pv.index),
            "price": float(pv.price),
            "index": int(pv.index),
            "anchor_role": role,
        }

    # Include earliest/latest defining pivots first; renderer re-anchors exact
    # log_intercept onto points[0] and spans from min(points.x) - 1 to LIVE+6.
    anchors = [_pt(p0, "DEFINING"), _pt(p1, "DEFINING")]
    evidence = [_pt(t, "DEFINING" if t.index in (x0, x1) else "TOUCH") for t in rail.touches]
    payload: dict[str, Any] = {
        "side": rail.side,
        "slope": float(slope_lin),
        "intercept": float(intercept_lin),
        "log_fit": True,
        "log_slope": float(rail.log_slope),
        "log_intercept": float(rail.log_intercept),
        "x0": int(x0),
        "x1": int(n),
        "points": anchors,
        "touch_evidence": evidence,
        "touch_count": int(rail.touch_count),
        "exact_anchor_pair": True,
        "validated_edge": True,
    }
    if rail.break_x is not None and 0 <= rail.break_x <= n:
        payload["break_x"] = int(rail.break_x)
        payload["break_ts"] = _iso_ts(stamps, rail.break_x)
    return payload


def _pattern_display_meta(slug: str, break_dir: str) -> dict[str, str]:
    """Attach canonical label/name metadata without failing on extended slugs."""
    try:
        from analysis import patterns as _pats_lib
        info = _pats_lib.pattern_info(slug)
        if str(info.get("name") or "").upper() != "NONE" or slug == "NONE":
            return {
                "name": slug,
                "name_fa": str(info.get("fa") or slug),
                "bias": str(info.get("bias") or "NEUTRAL"),
                "shape": str(info.get("shape") or slug),
                "rule_fa": str(info.get("rule_fa") or ""),
                "label": str(_pats_lib.state_label(slug, break_dir) or slug),
            }
    except Exception:
        pass
    ext = {
        "DOUBLE_TOP": ("سقف دوقلو", "BEAR"),
        "DOUBLE_BOTTOM": ("کف دوقلو", "BULL"),
        "TRIPLE_TOP": ("سقف سه‌قلو", "BEAR"),
        "TRIPLE_BOTTOM": ("کف سه‌قلو", "BULL"),
        "HEAD_AND_SHOULDERS": ("سر و شانه سقف", "BEAR"),
        "INVERSE_HEAD_AND_SHOULDERS": ("سر و شانه کف", "BULL"),
        "PENNANT_BULL": ("پرچم سه‌گوش صعودی", "BULL"),
        "PENNANT_BEAR": ("پرچم سه‌گوش نزولی", "BEAR"),
    }
    fa, bias = ext.get(slug, (slug.replace("_", " "), "NEUTRAL"))
    return {
        "name": slug,
        "name_fa": fa,
        "bias": bias,
        "shape": slug,
        "rule_fa": "",
        "label": slug.replace("_", " "),
    }


def _materialize_candidate(
    winner: Mapping[str, Any], stamps: Sequence[Any], n: int, timeframe: str,
) -> dict[str, Any]:
    """Serialize winning geometry into the canonical ``owned_pattern`` contract."""
    slug = str(winner["slug"]).upper()
    break_dir = str(winner.get("break_direction") or "")
    first_x = int(winner["first_x"])
    span = int(winner["span"])
    meta = _pattern_display_meta(slug, break_dir)
    kind = str(winner["kind"])

    cmd: dict[str, Any] = {
        "type": slug,
        "law_slug": slug,
        "law_valid": True,
        "engine": "SM_PATTERNS_V2",
        "pattern_tf": str(timeframe or "").lower(),
        "x0": first_x,
        "x1": int(n),
        "ts0": _iso_ts(stamps, first_x),
        "pattern_span": span,
        "touch_count": int(winner.get("touches") or 0),
        "alternations": int(winner.get("alternations") or 0),
        "height_u": round(float(winner.get("height_u") or 0.0), 2),
        "status": str(winner.get("status") or "ACTIVE"),
        "break_direction": break_dir,
        "quality_score": round(float(winner.get("score") or 0.0), 2),
        "engine_geometry": True,
        "validated_edge": True,
        **meta,
    }

    if kind == "PAIR":
        upper: _Rail = winner["upper"]
        lower: _Rail = winner["lower"]
        cmd["lines"] = [
            _serialize_rail(upper, stamps, n),
            _serialize_rail(lower, stamps, n),
        ]
        if winner.get("subtype"):
            cmd["subtype"] = str(winner["subtype"])
        if winner.get("w_ratio") is not None:
            cmd["width_ratio"] = round(float(winner["w_ratio"]), 3)
        if winner.get("apex_x") is not None and math.isfinite(float(winner["apex_x"])):
            cmd["apex_x"] = round(float(winner["apex_x"]), 1)
    elif kind == "SINGLE":
        rail: _Rail = winner["rail"]
        cmd["lines"] = [_serialize_rail(rail, stamps, n)]
    elif kind == "PIVOT":
        pvs: Sequence[_Pivot] = winner["pivots"]
        nk0: _Pivot = winner["nk_p0"]
        nk1: _Pivot = winner["nk_p1"]
        is_bear = slug in _BEARISH_SLUGS
        cmd["pivots_ts"] = [
            {
                "timestamp": _iso_ts(stamps, p.index),
                "ts": _iso_ts(stamps, p.index),
                "price": float(p.price),
                "index": int(p.index),
                "side": p.side,
            }
            for p in pvs
        ]
        if nk0.index != nk1.index:
            ls = (nk1.log_y - nk0.log_y) / float(nk1.index - nk0.index)
            li = nk0.log_y - ls * float(nk0.index)
            nk_live = float(10.0 ** (ls * float(n) + li))
            sl_lin = (nk1.price - nk0.price) / float(nk1.index - nk0.index)
            ic_lin = nk0.price - sl_lin * float(nk0.index)
            nk_pts = [
                {"ts": _iso_ts(stamps, nk0.index), "timestamp": _iso_ts(stamps, nk0.index),
                 "price": float(nk0.price), "index": int(nk0.index)},
                {"ts": _iso_ts(stamps, nk1.index), "timestamp": _iso_ts(stamps, nk1.index),
                 "price": float(nk1.price), "index": int(nk1.index)},
            ]
        else:
            ls = 0.0
            li = nk0.log_y
            nk_live = float(nk0.price)
            sl_lin = 0.0
            ic_lin = float(nk0.price)
            x_r = min(n, nk0.index + max(8, (pvs[-1].index - pvs[0].index) // 2))
            nk_pts = [
                {"ts": _iso_ts(stamps, nk0.index), "timestamp": _iso_ts(stamps, nk0.index),
                 "price": float(nk0.price), "index": int(nk0.index)},
                {"ts": _iso_ts(stamps, x_r), "timestamp": _iso_ts(stamps, x_r),
                 "price": float(nk0.price), "index": int(x_r)},
            ]
        cmd["neckline"] = float(nk_live)
        cmd["neckline_points"] = nk_pts
        # Keep the neckline as a canonical line entry so lock_principal_geometry
        # and generic anchor scanners treat the reversal pattern as first-class.
        cmd["lines"] = [{
            "side": "LOW" if is_bear else "HIGH",
            "role": "NECKLINE",
            "slope": float(sl_lin),
            "intercept": float(ic_lin),
            "log_fit": True,
            "log_slope": float(ls),
            "log_intercept": float(li),
            "x0": int(nk_pts[0]["index"]),
            "x1": int(n),
            "points": nk_pts,
            "touch_count": 2 if nk0.index != nk1.index else 1,
            "exact_anchor_pair": True,
            "validated_edge": True,
        }]
    return cmd


def detect_best_smart_money_pattern(
    frame: Any,
    *,
    direction: str = "",
    timeframe: str = "",
) -> dict[str, Any] | None:
    """Detect the single best human-calibrated chart pattern or major trendline.

    Returns a JSON-safe canonical render-command dict ready for
    ``analysis.principal_geometry.lock_principal_geometry``, or ``None`` when
    the tape has no trustworthy geometry (never invents a micro 2-touch line).
    """
    tape = _prepare_tape(frame)
    if tape is None:
        return None
    stamps, _o, h, l, _c, h_log, l_log, bhi_log, blo_log, c_log, u_log, u_loc = tape
    n = len(c_log) - 1

    highs, lows = _extract_pivots(h, l, h_log, l_log, bhi_log, blo_log, u_log)
    if len(highs) < 2 and len(lows) < 2:
        return None

    high_rails = _find_candidate_rails(
        highs, "HIGH", h_log, l_log, bhi_log, blo_log, c_log, u_log, u_loc)
    low_rails = _find_candidate_rails(
        lows, "LOW", h_log, l_log, bhi_log, blo_log, c_log, u_log, u_loc)

    # 1. Joint two-rail enclosing patterns (wedges, channels, triangles, flags,
    #    pennants, broadening, rectangles).
    best_pair: dict[str, Any] | None = None
    for ur in high_rails:
        for lr in low_rails:
            res = _classify_and_score_pair(
                ur, lr, c_log, h_log, l_log, u_log, u_loc, direction)
            if res is not None and (best_pair is None or res["score"] > best_pair["score"]):
                best_pair = res

    # 2. Classic pivot reversal patterns (H&S, Inv H&S, Triple/Double Top/Bottom).
    best_pivot = _detect_pivot_reversals(
        highs, lows, c_log, h_log, l_log, u_log, u_loc, direction)

    # Strong 2-rail enclosing patterns win unless a very crisp H&S/Triple/Double
    # clearly beats a weak 4-touch pair (prevents random channel swings from
    # being mislabeled Double Top/Bottom).
    winner: dict[str, Any] | None = None
    if best_pair is not None and best_pivot is not None:
        if (best_pivot["slug"] in ("HEAD_AND_SHOULDERS", "INVERSE_HEAD_AND_SHOULDERS",
                                   "TRIPLE_TOP", "TRIPLE_BOTTOM")
                and best_pivot.get("status") == "FRESH_BREAK"
                and best_pair["slug"] in ("RECTANGLE", "BROADENING")
                and best_pair.get("touches", 0) <= 5):
            winner = best_pivot
        elif best_pair["touches"] >= 5 and best_pair["alternations"] >= 4:
            winner = best_pair
        elif best_pivot["score"] > best_pair["score"] * 1.15:
            winner = best_pivot
        else:
            winner = best_pair
    elif best_pair is not None:
        winner = best_pair
    elif best_pivot is not None:
        winner = best_pivot

    # 3. Fallback: single major multi-touch trendline (no tiny 2-touch stubs).
    if winner is None:
        winner = _select_single_trendline(
            high_rails, low_rails, c_log, u_log, u_loc, direction)

    if winner is None:
        return None
    return _materialize_candidate(winner, stamps, n, timeframe)


def pattern_anchor_timestamps(metadata: Mapping[str, Any] | None) -> list[str]:
    """Collect every anchor timestamp from locked/owned Smart Money geometry."""
    if not isinstance(metadata, Mapping):
        return []
    pats: list[Any] = []
    owned = metadata.get("owned_pattern")
    if isinstance(owned, Mapping):
        pats.append(owned)
    for p in (metadata.get("render_patterns") or ()):
        if isinstance(p, Mapping):
            pats.append(p)
    out: list[str] = []
    for p in pats:
        ts0 = p.get("ts0")
        if ts0:
            out.append(str(ts0))
        for q in (p.get("pivots_ts") or ()):
            if isinstance(q, Mapping):
                t = q.get("timestamp") or q.get("ts")
                if t:
                    out.append(str(t))
        for ln in (p.get("lines") or ()):
            if not isinstance(ln, Mapping):
                continue
            for q in (ln.get("points") or ()):
                if isinstance(q, Mapping):
                    t = q.get("ts") or q.get("timestamp")
                    if t:
                        out.append(str(t))
    return out


def compute_smart_zoom_x_bars(
    df: Any,
    metadata: Mapping[str, Any] | None,
    timeframe: str = "",
) -> int:
    """Choose the ideal visible historical bar count for a Smart Money chart.

    Keeps the entire locked pattern (starting at its earliest anchor pivot)
    plus ~24% left lead-in context (12–42 bars), bounded so candles stay crisp
    and readable rather than turning into a wall of needles.
    """
    if df is None or not hasattr(df, "__len__"):
        return 120
    n_total = int(len(df))
    if n_total <= 0:
        return 0
    tf = str(timeframe or "").strip().lower()
    default_n = _DEFAULT_VISIBLE_BARS_BY_TF.get(tf, 120)
    max_n = min(n_total, _MAX_VISIBLE_BARS_BY_TF.get(tf, 265))
    min_n = min(n_total, 82)

    if not isinstance(metadata, Mapping):
        return min(n_total, max(min_n, default_n))

    pat_span = 0
    try:
        stamps = df["timestamp"] if (hasattr(df, "columns") and "timestamp" in df.columns) else df.index
        idx = pd.DatetimeIndex(pd.to_datetime(stamps))
        tss = pattern_anchor_timestamps(metadata)
        rows = []
        for raw_ts in tss:
            try:
                ts = pd.Timestamp(raw_ts)
                if idx.tz is not None and ts.tz is None:
                    ts = ts.tz_localize(idx.tz)
                elif idx.tz is None and ts.tz is not None:
                    ts = ts.tz_convert("UTC").tz_localize(None)
                pos = int(idx.searchsorted(ts))
                if 0 <= pos < n_total:
                    rows.append(pos)
            except Exception:
                continue
        if rows:
            first_row = min(rows)
            pat_span = max(0, (n_total - 1) - first_row)
    except Exception:
        pat_span = 0

    if pat_span <= 0:
        try:
            pat_span = int(metadata.get("smart_money_pattern_span")
                           or metadata.get("albrox_pattern_span") or 0)
        except Exception:
            pat_span = 0

    if pat_span <= 0:
        return min(n_total, max(min_n, default_n))

    left_pad = int(round(max(12.0, min(42.0, 0.24 * float(pat_span)))))
    target = pat_span + left_pad
    if target > max_n:
        # Never slice off the pattern's head — allow stretching slightly past
        # the soft cap with a tighter 10-bar left cushion up to n_total.
        target = min(n_total, max(max_n, pat_span + 10))
    return int(min(n_total, max(min_n, target)))


def compute_smart_zoom_y_limits(
    vis_frame: Any,
    tool_levels: Sequence[float],
    pattern_levels: Sequence[float] = (),
    *,
    direction: str = "",
) -> tuple[float, float] | None:
    """Compute balanced log10-calibrated ``(y_lo, y_hi)`` for a Smart Money chart.

    Guarantees:
    - 100% of the visible candles (guarding only against extreme single-bar
      flash-wick outliers > 3.5 × median bar range beyond p1/p99),
    - 100% of the trade tool (``SL``, ``E1``, ``E2``, ``TP1``, ``TP2``, ``TP3``),
    - 100% of visible pattern anchors/endpoints (soft-bounded near the tape),
    - balanced vertical breathing room (~70–76% occupied height) so candles are
      neither crushed by dead empty space (e.g. above a falling wedge) nor
      jammed against the top info box / bottom border.
    """
    _ = direction
    if vis_frame is None or getattr(vis_frame, "empty", True):
        return None
    try:
        hi = pd.to_numeric(vis_frame["high"], errors="coerce").to_numpy(dtype=float)
        lo = pd.to_numeric(vis_frame["low"], errors="coerce").to_numpy(dtype=float)
    except Exception:
        return None
    ok = np.isfinite(hi) & np.isfinite(lo) & (hi > 0) & (lo > 0) & (hi >= lo)
    if int(np.sum(ok)) < 4:
        return None
    hi_l = np.log10(hi[ok])
    lo_l = np.log10(lo[ok])
    ranges = hi_l - lo_l
    pos_r = ranges[ranges > 0]
    u_log = float(np.median(pos_r)) if pos_r.size else math.log10(1.01)

    p1 = float(np.percentile(lo_l, 1.0))
    p99 = float(np.percentile(hi_l, 99.0))
    c_lo = max(float(np.min(lo_l)), p1 - 3.5 * u_log)
    c_hi = min(float(np.max(hi_l)), p99 + 3.5 * u_log)
    if c_hi <= c_lo:
        c_hi = c_lo + max(2.0 * u_log, math.log10(1.02))

    tools = [math.log10(float(v)) for v in (tool_levels or ())
             if v is not None and math.isfinite(float(v)) and float(v) > 0]
    pats = [math.log10(float(v)) for v in (pattern_levels or ())
            if v is not None and math.isfinite(float(v)) and float(v) > 0]
    # Keep visible pattern endpoints on-canvas unless astronomically far away.
    pats = [v for v in pats if (c_lo - 3.2 * u_log) <= v <= (c_hi + 3.2 * u_log)]

    req_lo = min([c_lo, *tools, *pats])
    req_hi = max([c_hi, *tools, *pats])
    req_span = max(req_hi - req_lo, math.log10(1.03))
    c_span = max(c_hi - c_lo, math.log10(1.01))

    med_r = float(np.median(pos_r)) if pos_r.size else u_log
    p98_r = float(np.percentile(pos_r, 98.0)) if pos_r.size else u_log
    # Readable candle heights: no single normal candle > 46%, median <= 11%,
    # full candle block <= 66%, full content (candles + tool + pattern) <= 78%.
    pane = max(
        req_span / 0.78,
        c_span / 0.66,
        p98_r / 0.46,
        med_r / 0.11,
        math.log10(1.045),
    )

    slack = max(0.0, pane - (req_hi - req_lo))
    # Give slightly more headroom above (56%) for the top-left INFO box & title.
    y_lo = req_lo - 0.44 * slack
    y_hi = req_hi + 0.56 * slack

    # Guarantee crisp minimum margin on both top and bottom.
    min_bot = 0.055 * pane
    min_top = 0.065 * pane
    if req_lo - y_lo < min_bot:
        y_lo = req_lo - min_bot
    if y_hi - req_hi < min_top:
        y_hi = req_hi + min_top

    if not (math.isfinite(y_lo) and math.isfinite(y_hi) and y_hi > y_lo):
        return None
    return float(10.0 ** y_lo), float(10.0 ** y_hi)
