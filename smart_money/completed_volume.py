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
                    out.append({
                        "open_time_ms": ts_ms,
                        "close_time_ms": ts_ms + step - 1,
                        "volume_base": float(row.get("volume") or 0.0),
                        "volume_quote": float(row.get("turnover") or 0.0),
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
                    out.append({
                        "open_time_ms": int(bar.get("open_time_ms") or 0),
                        "close_time_ms": int(bar.get("close_time_ms")
                                               or (int(bar.get("open_time_ms") or 0) + step - 1)),
                        "volume_base": float(bar.get("volume_base") or 0.0),
                        "volume_quote": float(bar.get("volume_quote") or 0.0),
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
            rows = vf._bitget_spot_klines(f"{sym}USDT", interval, 2, opener=opener)
            source = "bitget_spot"
        if not rows:
            return None
        vol_quote = taker_buy = volume_base = 0.0
        for row in rows:
            try:
                if isinstance(row, Mapping):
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
        vol5m_base = float(rows5m[-1].get("volume_base") or 0.0) if rows5m else 0.0
        vol5m_quote = float(rows5m[-1].get("volume_quote") or 0.0) if rows5m else 0.0
        prior5m = [float(r["volume_base"]) for r in rows5m[:-1] if r["volume_base"] > 0]
        baseline5m = _trimmed_baseline_mean(prior5m)
        usd5m = float((purity5m or {}).get("volume_quote") or 0.0) or vol5m_quote
        buy5m = float((purity5m or {}).get("taker_buy_quote") or 0.0)
        sell5m = float((purity5m or {}).get("taker_sell_quote") or 0.0)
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
        vol1m_base = float(rows1m[-1].get("volume_base") or 0.0) if rows1m else 0.0
        vol1m_quote = float(rows1m[-1].get("volume_quote") or 0.0) if rows1m else 0.0
        prior1m = [float(r["volume_base"]) for r in rows1m[:-1] if r["volume_base"] > 0]
        baseline1m = _trimmed_baseline_mean(prior1m)
        usd1m = float((purity1m or {}).get("volume_quote") or 0.0) or vol1m_quote
        has1m = vol1m_base > 0 or usd1m > 0
        if has1m:
            ratio1m = float(vol1m_base / baseline1m) if baseline1m > 0 and vol1m_base > 0 else 0.0
            ratio_txt = f"  ·  ×<b>{ratio1m:.1f}</b>" if ratio1m > 0 else ""
            lines.append(f"• ۱ دقیقه: <b>{_fmt_qty(vol1m_base)}</b> توکن"
                         f" (<b>{_fmt_usd(usd1m)}</b>){ratio_txt}")

        if not has5m and not has1m:
            return ""
        if buy5m > 0 or sell5m > 0:
            lines.append(f"خرید/فروش (USD): <b>{_fmt_usd(buy5m)} / {_fmt_usd(sell5m)}</b>")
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


def buy_sell_net(symbol: str, *, interval: str = "5m",
                 futures: bool = True, opener=None) -> Optional[dict]:
    """Net buy/sell of the just-closed bar(s) for ``interval`` (5m/1h) from the
    Binance → Bitget fallback chain.

    Returns ``None`` when the venue can supply no real number — callers show
    an honest dash, never a fabricated net.
    """
    sym = str(symbol or "").upper().strip()
    if not sym:
        return None
    try:
        base = _base_symbol(sym)
        if not base:
            return None
        purity = _fallback_purity(f"{base}USDT", interval=interval, futures=futures, opener=opener)
        if not purity:
            return None
        buy = float(purity.get("taker_buy_quote") or 0.0)
        sell = float(purity.get("taker_sell_quote") or 0.0)
        if buy <= 0 and sell <= 0:
            return None
        total = buy + sell
        return {
            "interval": str(interval),
            "buy_usd": buy,
            "sell_usd": sell,
            "net_usd": buy - sell,
            "buy_share": (buy / total) if total > 0 else 0.0,
            "source": str(purity.get("source") or ""),
        }
    except Exception:
        return None
