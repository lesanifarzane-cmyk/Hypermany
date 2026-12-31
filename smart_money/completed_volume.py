"""Completed-volume section — 5m/1m, real data, never fabricated.

Owner 2026-12-24 law (VSM / Innovation Zone / SPOT cards):
- Ourbit is a SYMBOLS source. It also supplies the completed-volume BASE
  (tokens) for 5m/1m bars, which is honest for that venue.
- Everything else — the USD split of completed volume, net buy/sell purity —
  comes from the Binance futures → Bitget fallback chain (spot likewise:
  Binance spot → Bitget). No source may fabricate: any failure returns
  honestly-empty data and the caller decides.

The 5m/1m story printed in every card comes from exactly one helper so the
three surfaces can never drift apart (locked by tests).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Mapping, Optional

logger = logging.getLogger("smart_money.completed_volume")

_STEP_MS = {"1m": 60_000, "5m": 300_000, "1h": 3_600_000}


def _fmt_usd(value: float) -> str:
    return f"{float(value or 0.0):,.0f}$"


def _fmt_qty(value: float) -> str:
    return f"{float(value or 0.0):,.0f}"


def _base_symbol(symbol: str) -> str:
    s = str(symbol or "").upper().strip().replace("_", "")
    if s.endswith("USDT"):
        s = s[:-4]
    return s


def _step_ms(interval: str) -> int:
    return _STEP_MS.get(str(interval or "5m").lower(), 300_000)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _unit_safe_base(base: float, quote: float, px: float) -> float:
    """Token base consistent with the candle's own USD turnover.

    Owner 2026-12-25 audit: Ourbit futures ``volume`` is in scaled
    contract lots (e.g. BTC 1e-4 coin), so reading it as coins printed
    '2,404,408 BTC' next to an $11.9M candle.  The candle's real USD
    turnover is authoritative -- when the raw base contradicts
    quote/close by >50% it is a lot-scaled reading and the coin base is
    derived from the turnover itself.  Ratios are scale-invariant, so
    correcting every bar the same way keeps baselines honest too.
    """
    base = float(base or 0.0)
    quote = float(quote or 0.0)
    px = float(px or 0.0)
    if px > 0 and quote > 0:
        implied = quote / px
        if implied > 0 and (base <= 0 or abs(base - implied) > 0.5 * implied):
            return implied
    return base


def _ourbit_closed_bars(symbol: str, *, futures: bool, interval: str,
                        limit: int) -> list[dict[str, float]]:
    """Closed Ourbit rows (base + quote) for ``interval`` — empty when dead."""
    sym = _base_symbol(symbol)
    if not sym:
        return []
    step = _step_ms(interval)
    out: list[dict[str, float]] = []
    try:
        if futures:
            from data.ourbit import get_ourbit_klines
            frame = get_ourbit_klines(f"{sym}USDT", str(interval or "5m").lower(),
                                      int(limit or 30), closed_only=True)
            if frame is not None and not getattr(frame, "empty", True):
                for _, row in frame.iterrows():
                    ts_ms = _row_ts_ms(row.get("timestamp"))
                    if ts_ms <= 0:
                        continue
                    _px = float(row.get("close") or 0.0)
                    _tov = float(row.get("turnover") or 0.0)
                    out.append({
                        "open_time_ms": ts_ms,
                        "close_time_ms": ts_ms + step - 1,
                        "close": _px,
                        "volume_base": _unit_safe_base(
                            float(row.get("volume") or 0.0), _tov, _px),
                        "volume_quote": _tov,
                    })
        else:
            from data.ourbit_spot import get_ourbit_spot_klines
            inv = {"1m": "Min1", "5m": "Min5", "1h": "Min60"}.get(
                str(interval or "").lower(), "Min5")
            bars = get_ourbit_spot_klines(
                f"{sym}_USDT", interval=inv,
                limit=max(int(limit or 30) + 1, 2), now_ms=_now_ms())
            for bar in (bars or ()):
                try:
                    _px = float(bar.get("close") or 0.0)
                    _vq = float(bar.get("volume_quote") or 0.0)
                    out.append({
                        "open_time_ms": int(bar.get("open_time_ms") or 0),
                        "close_time_ms": int(bar.get("close_time_ms")
                                               or (int(bar.get("open_time_ms") or 0) + step - 1)),
                        "close": _px,
                        "volume_base": _unit_safe_base(
                            float(bar.get("volume_base") or 0.0), _vq, _px),
                        "volume_quote": _vq,
                    })
                except Exception:
                    continue
    except Exception:
        return []
    out = [r for r in out if r["volume_base"] > 0]
    out.sort(key=lambda r: r["open_time_ms"])
    return out[-int(limit or 30):]


def _row_ts_ms(value) -> int:
    try:
        import pandas as pd
        ts = pd.Timestamp(value)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        return int(ts.timestamp() * 1000)
    except Exception:
        pass
    try:
        n = int(float(value))
        return n if n > 10**11 else n * 1000
    except Exception:
        return 0


def _fallback_purity(symbol: str, *, interval: str, futures: bool,
                     opener=None):
    """Binance futures/spot → Bitget net buy/sell purity for the closed bars."""
    sym = _base_symbol(symbol)
    if not sym:
        return None
    now_ms = _now_ms()
    step = _step_ms(interval)
    slot = now_ms - (now_ms % step)
    try:
        from data import venue_fallback as vf
        source = ""
        rows = None
        if futures:
            rows = vf._binance_futures_klines(f"{sym}USDT", interval, 2, opener=opener)
            source = "binance_futures"
        else:
            rows = vf._binance_spot_klines(f"{sym}USDT", interval, 2, opener=opener)
            source = "binance_spot"
        if not rows:
            # Geo-proof mirror: api.binance.com/fapi return 451 from many
            # datacenter IPs, which left every net line a dash in prod.
            rows = vf._binance_spot_klines_vision(f"{sym}USDT", interval, 2, opener=opener)
            source = "binance_spot_vision"
        if not rows:
            rows = vf._bitget_spot_klines(f"{sym}USDT", interval, 2, opener=opener)
            source = "bitget_spot"
        if not rows:
            # Final fallback: Ourbit spot deals net (owner 2026-12-31 — Ourbit-only symbols)
            # When Binance+Vision+Bitget all miss (e.g. fresh Ourbit listing), use the
            # executed spot deals of that same base (if Ourbit lists both spot & futures)
            # to infer direction. It's still real executed volume, not a formula.
            try:
                _ob = _ourbit_deals_net(sym, str(interval))
                if _ob and float(_ob.get("buy_share") or 0) > 0:
                    vol_quote = float(_ob.get("buy_usd") or 0) + float(_ob.get("sell_usd") or 0)
                    taker_buy = float(_ob.get("buy_usd") or 0)
                    return {
                        "symbol": f"{sym}USDT",
                        "interval": str(interval),
                        "volume_quote": float(vol_quote),
                        "volume_base": float(vol_quote / max(0.0001, float(_ob.get("price") or 1))),
                        "taker_buy_quote": float(taker_buy),
                        "taker_sell_quote": float(max(0.0, vol_quote - taker_buy)),
                        "buy_share": float(_ob.get("buy_share") or 0.0),
                        "source": "ourbit_spot_deals",
                    }
            except Exception:
                pass
            return None
        vol_quote = taker_buy = volume_base = 0.0
        for row in rows:
            try:
                if isinstance(row, Mapping):
                    if row.get("split_known") is False:
                        continue  # no taker split on this row -- never guess
                    ts = int(row.get("open_time_ms") or 0)
                    vb = float(row.get("volume_base") or 0.0)
                    buy = float(row.get("buy_vol_base") or 0.0)
                    px = float(row.get("close") or 0.0)
                    if ts >= slot:
                        continue  # forming — skip
                    vol_quote += vb * px
                    taker_buy += buy * px
                    volume_base += vb
                    continue
                ts = int(float(row[0]))
                if ts >= slot:
                    continue  # forming — skip
                vb = float(row[5]) if len(row) > 5 else 0.0
                vq = float(row[7]) if len(row) > 7 else vb * float(row[4] or 0.0)
                tb = float(row[10]) if len(row) > 10 else 0.0
                vol_quote += vq
                taker_buy += tb
                volume_base += vb
            except (TypeError, ValueError, IndexError):
                continue
        if vol_quote <= 0 and volume_base <= 0:
            # No kline purity — try Ourbit spot deals as last resort
            try:
                _ob = _ourbit_deals_net(sym, str(interval))
                if _ob and float(_ob.get("buy_share") or 0) >= 0:
                    vol_quote = float(_ob.get("buy_usd") or 0) + float(_ob.get("sell_usd") or 0)
                    taker_buy = float(_ob.get("buy_usd") or 0)
                    if vol_quote > 0:
                        return {
                            "symbol": f"{sym}USDT",
                            "interval": str(interval),
                            "volume_quote": float(vol_quote),
                            "volume_base": float(vol_quote / max(0.0001, float(_ob.get("price") or 1))),
                            "taker_buy_quote": float(taker_buy),
                            "taker_sell_quote": float(max(0.0, vol_quote - taker_buy)),
                            "buy_share": float(_ob.get("buy_share") or 0.0),
                            "source": "ourbit_spot_deals",
                        }
            except Exception:
                pass
            return None
        return {
            "symbol": f"{sym}USDT",
            "interval": str(interval),
            "volume_quote": float(vol_quote),
            "volume_base": float(volume_base),
            "taker_buy_quote": float(taker_buy),
            "taker_sell_quote": float(max(0.0, vol_quote - taker_buy)),
            "buy_share": float(taker_buy / vol_quote) if vol_quote > 0 else 0.0,
            "source": source,
        }
    except Exception:
        return None


def _trimmed_baseline_mean(values: list[float]) -> float:
    """Owner rule (2026-12-24): baseline = MEAN of the prior 50–100 closed
    candles with sharp moves excluded.

    Any bar above 2× the window median is a pump/spike and must not drag
    the average up — otherwise a quiet-then-spike candle hides behind its
    own echo (the exact failure the old plain-median baseline had).
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    median = ordered[len(ordered) // 2]
    if median <= 0:
        return 0.0
    keep = [v for v in values if 0.0 < v <= 2.0 * median]
    if not keep:
        keep = [v for v in values if v > 0.0]
    if not keep:
        return 0.0
    return sum(keep) / len(keep)


def completed_volume_section(symbol: str, *, futures: bool = True,
                             now_ms: Optional[int] = None,
                             opener=None) -> str:
    """The 5m/1m completed-volume section, honest.

    Returns an empty string when nothing real is available — the card then
    says nothing rather than inventing a number.

    Baseline (owner rule 2026-12-24): trimmed mean of the prior 96 closed
    5m bars / 60 closed 1m bars on the SAME exchange as the candle (Ourbit
    both sides), sharp moves (>2× median) excluded — never a cross-exchange
    average.
    """
    sym_in = str(symbol or "").upper().strip()
    if not sym_in:
        return ""
    try:
        base = _base_symbol(sym_in)
        sym = f"{base}USDT"
        now_ms = int(now_ms or _now_ms())
        lines: list[str] = ["🔥 <b>حجم تکمیل‌شده (۵m / ۱m)</b>"]

        # ── 5m ──
        rows5m = _ourbit_closed_bars(sym, futures=futures, interval="5m", limit=96)
        rows5m = [r for r in rows5m if r["close_time_ms"] <= now_ms]
        purity5m = _fallback_purity(sym, interval="5m", futures=futures, opener=opener)
        def _safe_row(r):
            return _unit_safe_base(float(r.get("volume_base") or 0.0),
                                   float(r.get("volume_quote") or 0.0),
                                   float(r.get("close") or 0.0))
        vol5m_base = _safe_row(rows5m[-1]) if rows5m else 0.0
        vol5m_quote = float(rows5m[-1].get("volume_quote") or 0.0) if rows5m else 0.0
        prior5m = [_safe_row(r) for r in rows5m[:-1] if r["volume_base"] > 0]
        baseline5m = _trimmed_baseline_mean(prior5m)
        # Owner 2026-12-25: the USD of a completed candle is that same
        # candle's real Ourbit turnover (exact, same venue/candle); the
        # Binance purity quote is only a fallback when turnover is absent.
        usd5m = vol5m_quote or float((purity5m or {}).get("volume_quote") or 0.0)
        has5m = vol5m_base > 0 or usd5m > 0
        if has5m:
            ratio5m = float(vol5m_base / baseline5m) if baseline5m > 0 and vol5m_base > 0 else 0.0
            ratio_txt = f"  ·  ×<b>{ratio5m:.1f}</b>" if ratio5m > 0 else ""
            lines.append(f"• ۵ دقیقه: <b>{_fmt_qty(vol5m_base)}</b> توکن"
                         f" (<b>{_fmt_usd(usd5m)}</b>){ratio_txt}")

        # ── 1m ──
        rows1m = _ourbit_closed_bars(sym, futures=futures, interval="1m", limit=60)
        rows1m = [r for r in rows1m if r["close_time_ms"] <= now_ms]
        purity1m = _fallback_purity(sym, interval="1m", futures=futures, opener=opener)
        vol1m_base = _safe_row(rows1m[-1]) if rows1m else 0.0
        vol1m_quote = float(rows1m[-1].get("volume_quote") or 0.0) if rows1m else 0.0
        prior1m = [_safe_row(r) for r in rows1m[:-1] if r["volume_base"] > 0]
        baseline1m = _trimmed_baseline_mean(prior1m)
        usd1m = vol1m_quote or float((purity1m or {}).get("volume_quote") or 0.0)
        has1m = vol1m_base > 0 or usd1m > 0
        if has1m:
            ratio1m = float(vol1m_base / baseline1m) if baseline1m > 0 and vol1m_base > 0 else 0.0
            ratio_txt = f"  ·  ×<b>{ratio1m:.1f}</b>" if ratio1m > 0 else ""
            lines.append(f"• ۱ دقیقه: <b>{_fmt_qty(vol1m_base)}</b> توکن"
                         f" (<b>{_fmt_usd(usd1m)}</b>){ratio_txt}")

        if not has5m and not has1m:
            return ""
        return "\n".join(lines)
    except Exception as exc:
        logger.debug("completed_volume_section_failed symbol=%s error=%s", sym_in, str(exc)[:140])
        return ""


def latest_completed_purity(symbol: str, *, futures: bool = True,
                            interval: str = "5m", opener=None) -> Optional[dict]:
    """Net buy/sell purity of the just-closed bar (Binance → Bitget fallback).

    Honest-empty on any failure: ``None``. Callers never invent a number.
    """
    return _fallback_purity(symbol, interval=interval, futures=futures, opener=opener)


def completed_volume_ratios(symbol: str, *, futures: bool = True,
                            now_ms: Optional[int] = None, opener=None) -> Optional[dict]:
    """Base-token volume ratios for 5m and 1m vs the same timeframe baseline.

    Only Ourbit is used for the BASE volume (5m/1m closed bars) — no source
    ever fabricates.  Returns ``None`` when neither 5m nor 1m base is real.
    The confirmation gate consumes this: a position is only CONFIRMED when the
    5m or the 1m volume is at least ``THRESHOLD``x its own baseline.

    Baseline (owner 2026-12-24): trimmed mean of the prior closed bars on the
    SAME venue as the candle (Ourbit), pump/spike bars (>2× median) excluded —
    never a cross-exchange average.
    """
    sym_in = str(symbol or "").upper().strip()
    if not sym_in:
        return None
    try:
        base = _base_symbol(sym_in)
        sym = f"{base}USDT"
        now = int(now_ms or _now_ms())
        out: dict[str, Any] = {}
        for label, interval, bar_limit in (
                ("ratio_5m", "5m", 96), ("ratio_1m", "1m", 60)):
            rows = _ourbit_closed_bars(sym, futures=futures,
                                       interval=interval, limit=bar_limit)
            rows = [r for r in rows if r["close_time_ms"] <= now]
            if not rows:
                out[label] = 0.0
                continue
            last = float(rows[-1].get("volume_base") or 0.0)
            prior = [float(r["volume_base"]) for r in rows[:-1]
                     if r["volume_base"] > 0]
            baseline = _trimmed_baseline_mean(prior)
            out[label] = (last / baseline) if baseline > 0 and last > 0 else 0.0
            suffix = "5m" if interval == "5m" else "1m"
            out["vol_base_" + suffix] = last
            out["baseline_" + suffix] = baseline
        real = max(float(out.get("ratio_5m") or 0.0),
                   float(out.get("ratio_1m") or 0.0))
        if real <= 0.0:
            return None
        return out
    except Exception:
        return None


_DEALS_CACHE: dict[str, tuple[float, list]] = {}
_DEALS_TTL_S = 10.0


def _fetch_ourbit_spot_deals(symbol: str):
    """Recent Ourbit spot deals (real executed trades). Test indirection."""
    key = str(symbol or "").upper()
    now = time.monotonic()
    hit = _DEALS_CACHE.get(key)
    if hit and hit[0] > now:
        return list(hit[1])
    from data.ourbit_spot import get_ourbit_spot_deals
    rows = get_ourbit_spot_deals(symbol) or []
    _DEALS_CACHE[key] = (now + _DEALS_TTL_S, list(rows))
    if len(_DEALS_CACHE) > 256:
        for stale in [k for k, (exp, _r) in _DEALS_CACHE.items() if exp <= now]:
            _DEALS_CACHE.pop(stale, None)
    return list(rows)


def _window_net_from_trades(rows, *, interval: str, source: str) -> Optional[dict]:
    """Buy/sell USD of the last CLOSED ``interval`` window from real trades.

    Coverage law: the tape must reach (near) the window start -- a short
    recent-trades page would silently undercount the candle, so it is
    rejected (honest ``None``) instead of printed as the full net.
    """
    try:
        step = _step_ms(interval)
        now_ms = _now_ms()
        end_ms = now_ms - (now_ms % step)
        start_ms = end_ms - step
        buy = sell = 0.0
        earliest = None
        seen = 0
        for r in rows or ():
            try:
                ts = int(r.get("ts_ms") or r.get("time_ms") or 0)
                if ts <= 0:
                    continue
                if earliest is None or ts < earliest:
                    earliest = ts
                if ts < start_ms or ts >= end_ms:
                    continue
                q = float(r.get("quote_usd") or 0.0)
                if q <= 0:
                    continue
                seen += 1
                if r.get("is_buy"):
                    buy += q
                else:
                    sell += q
            except (TypeError, ValueError, AttributeError):
                continue
        if seen == 0 or earliest is None:
            return None
        if earliest > start_ms + max(30_000, step // 10):
            return None  # window start not covered -- never undercount
        total = buy + sell
        if total <= 0:
            return None
        return {
            "interval": str(interval),
            "buy_usd": buy,
            "sell_usd": sell,
            "net_usd": buy - sell,
            "buy_share": (buy / total) if total > 0 else 0.0,
            "source": source,
        }
    except Exception:
        return None


def _ourbit_deals_net(base: str, interval: str) -> Optional[dict]:
    """Ourbit spot-deals window net -- venue-exact (owner 2026-12-25)."""
    try:
        rows = _fetch_ourbit_spot_deals(f"{base}USDT")
    except Exception:
        return None
    return _window_net_from_trades(rows, interval=interval,
                                   source="ourbit_spot_deals")


def _recent_trades_net(base: str, interval: str, *, futures: bool,
                       opener=None) -> Optional[dict]:
    """Executed-trades window net (Binance aggTrades -> Bitget trades)."""
    try:
        from data import venue_fallback as vf
        rows = vf.fetch_recent_trades(f"{base}USDT", futures=futures,
                                      limit=1000, opener=opener)
    except Exception:
        return None
    return _window_net_from_trades(rows, interval=interval,
                                   source="recent_trades")


def buy_sell_net(symbol: str, *, interval: str = "5m",
                 futures: bool = True, opener=None) -> Optional[dict]:
    """Net buy/sell USD of the just-closed ``interval`` candle.

    Source chain (owner 2026-12-25: real numbers, filled whenever any
    venue can supply them; honest ``None`` only at the very end):
    1. Ourbit spot deals aggregated over the closed window (venue-exact;
       live mode only -- an explicit test opener drives rungs 2-3 itself);
    2. Binance/Bitget kline taker split (``_fallback_purity``);
    3. recent executed trades aggregated over the closed window
       (coverage-guarded so a short page never prints as the full net).
    """
    sym = str(symbol or "").upper().strip()
    if not sym:
        return None
    try:
        base = _base_symbol(sym)
        if not base:
            return None
        if opener is None:
            _d = _ourbit_deals_net(base, str(interval))
            if _d:
                return _d
        purity = _fallback_purity(f"{base}USDT", interval=interval, futures=futures, opener=opener)
        if purity:
            buy = float(purity.get("taker_buy_quote") or 0.0)
            sell = float(purity.get("taker_sell_quote") or 0.0)
            if buy > 0 or sell > 0:
                total = buy + sell
                return {
                    "interval": str(interval),
                    "buy_usd": buy,
                    "sell_usd": sell,
                    "net_usd": buy - sell,
                    "buy_share": (buy / total) if total > 0 else 0.0,
                    "source": str(purity.get("source") or ""),
                }
        return _recent_trades_net(base, str(interval), futures=futures,
                                  opener=opener)
    except Exception:
        return None


def executed_flow_summary(symbol: str, *, futures: bool = False,
                          opener=None) -> Optional[dict]:
    """Executed 15m buy/sell + 1h CVD + last-bar/median from the real tape.

    Source chain (owner 2026-12-25): Binance (futures or spot) 5m klines
    with their taker split, Bitget fallback.  Only CLOSED bars with a
    real taker split count (pure subset -- missing purity is never read
    as sell).  Returns ``None`` when no pure bar exists in the last hour
    so the card prints an honest unavailable line instead of $0.
    """
    sym = _base_symbol(symbol)
    if not sym:
        return None
    step = _step_ms("5m")
    slot = _now_ms() - (_now_ms() % step)
    try:
        from data import venue_fallback as vf
        import statistics as _stats

        rows = None
        source = ""
        if futures:
            rows = vf._binance_futures_klines(f"{sym}USDT", "5m", 25, opener=opener)
            source = "binance_futures"
        else:
            rows = vf._binance_spot_klines(f"{sym}USDT", "5m", 25, opener=opener)
            source = "binance_spot"
        if not rows:
            rows = vf._bitget_spot_klines(f"{sym}USDT", "5m", 25, opener=opener)
            source = "bitget_spot"
        if not rows:
            return None
        bars: list[dict[str, float]] = []
        for row in rows:
            try:
                if isinstance(row, Mapping):
                    if row.get("split_known") is False:
                        continue  # no taker split -- not a pure bar
                    ts = int(row.get("open_time_ms") or 0)
                    if ts >= slot:
                        continue
                    vb = float(row.get("volume_base") or 0.0)
                    buy_b = float(row.get("buy_vol_base") or 0.0)
                    px = float(row.get("close") or 0.0)
                    bars.append({"vol_quote": vb * px,
                                 "taker_buy": buy_b * px})
                    continue
                ts = int(float(row[0]))
                if ts >= slot:
                    continue
                vb = float(row[5]) if len(row) > 5 else 0.0
                vq = float(row[7]) if len(row) > 7 else vb * float(row[4] or 0.0)
                tb = float(row[10]) if len(row) > 10 else 0.0
                bars.append({"vol_quote": vq, "taker_buy": tb})
            except (TypeError, ValueError, IndexError):
                continue
        if len(bars) < 3:
            return None
        pure = [b for b in bars if b["taker_buy"] > 0 and b["vol_quote"] > 0]
        if not pure:
            return None
        last3 = pure[-3:]
        buy15 = sum(b["taker_buy"] for b in last3)
        tot15 = sum(b["vol_quote"] for b in last3)
        last12 = pure[-12:]
        cvd1h = sum(2.0 * b["taker_buy"] - b["vol_quote"] for b in last12)
        prior_vols = [b["vol_quote"] for b in bars[:-1][-24:] if b["vol_quote"] > 0]
        med = _stats.median(prior_vols) if prior_vols else 0.0
        vol_ratio = (bars[-1]["vol_quote"] / med) if med > 0 else 0.0
        return {
            "buy_15m_usd": float(buy15),
            "sell_15m_usd": float(max(0.0, tot15 - buy15)),
            "buy_share_15m": float(buy15 / tot15) if tot15 > 0 else 0.5,
            "cvd_1h_usd": float(cvd1h),
            "vol_ratio": float(vol_ratio),
            "source": source,
        }
    except Exception:
        return None
