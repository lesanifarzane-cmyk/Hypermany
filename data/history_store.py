"""r52 — the ONE-TIME deep-history store (Viva 09-28, verbatim directive):

«برای گرفتن این تعداد تاریخچه فقط یکبار اسکن بلند مدت روزانه بکنه و دیتا رو
دقیق ذخیره بکنه برای نمادهای مورد نظرمون که اسکن‌های بعدی روی قیمت لایو در
اسکن‌های فعلی دیگه دیده میشه و مصرف ریلوی کنترل بشه».

The Spot detector now keeps up to 420 complete weekly bars for macro geometry.
That needs about 2,940 DAILY bars (plus boundary context), while 3d×420 needs
about 1,270 — far beyond a single venue call. Re-downloading them every scan
would burn Railway credits.
So the DAILY tape is fetched ONCE per symbol (paginated), stored durably in
bot_kv (Supabase Postgres in prod / SQLite in dev), and every later scan only
pulls the small closed tail since the last save and merges it. 8h/12h stay
resamples of the direct 4h tape (630 bars = one call, no store needed).

Fail-open everywhere: any store error degrades to a plain direct fetch —
the scan must never die because history persistence hiccuped.
"""
from __future__ import annotations

from typing import Dict, Optional
import threading

import pandas as pd

_KV_PREFIX = "deephist:daily:"
_MEMORY: Dict[str, tuple] = {}      # symbol -> (monotonic_at, frame)
_MEMORY_LOCK = threading.RLock()
# Closed daily history changes only at the UTC day boundary. Six hours avoids
# reloading ~2,000-row Supabase JSON blobs on every 15-minute Spot pass; the
# freshness check below invalidates yesterday's snapshot at the next boundary.
_MEMORY_TTL = 6 * 3600.0
_MEMORY_STALE_GRACE = 600.0         # provider delay/retry window around 00:00 UTC
_MAX_ROWS = 3200                    # 420 complete Monday weeks + boundary context
try:
    import os as _os
    # Spot's production composition is ~100 symbols today; 256 leaves room for
    # the configured top-200 contract without cyclic LRU thrash.
    _MEMORY_MAX_SYMBOLS = max(
        16, int(_os.getenv("DEEP_HISTORY_MEMORY_SYMBOLS", "256") or 256))
except (TypeError, ValueError):
    _MEMORY_MAX_SYMBOLS = 256

_HISTORY_COST = {"memory_hits": 0, "kv_loads": 0, "deep_fetches": 0,
                 "tail_refreshes": 0, "memory_evictions": 0}


def _row_to_list(frame: pd.DataFrame) -> list:
    ts = pd.to_datetime(frame["timestamp"])
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("UTC").dt.tz_localize(None)
    return [[int(t.timestamp() * 1000), float(o), float(h), float(l),
             float(c), float(v)]
            for t, o, h, l, c, v in zip(ts, frame["open"], frame["high"],
                                        frame["low"], frame["close"],
                                        frame.get("volume",
                                                  pd.Series([0.0] * len(frame))))]


def _list_to_frame(rows: list) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=["ts_ms", "open", "high", "low",
                                        "close", "volume"])
    frame["timestamp"] = pd.to_datetime(frame["ts_ms"], unit="ms", utc=True)
    frame["timestamp"] = frame["timestamp"].dt.tz_convert("UTC").dt.tz_localize(None)
    return frame[["timestamp", "open", "high", "low", "close", "volume"]]


# R64 (Railway cost bug): a coin YOUNGER than the requested depth (listed
# < ~4 years ago) can never reach ``need`` bars — the old store treated it as
# «not deep yet» and re-ran the full PAGINATED download on EVERY scan (the
# memory cache also demanded len ≥ need). A deep fetch that returned fewer
# bars than asked has reached the listing date: the tape is COMPLETE and is
# only tail-refreshed from then on.
_COMPLETE: Dict[str, bool] = {}


def _history_identity(symbol: str, category: str = "linear") -> str:
    """Memory identity with legacy-linear compatibility and Spot isolation."""
    market = "spot" if str(category or "").lower() == "spot" else "linear"
    symbol = str(symbol or "").upper()
    # Linear owned the original symbol-only namespace. Keep it so a rolling
    # worker can reuse its warm tape; Spot gets an explicit disjoint prefix.
    return f"spot|{symbol}" if market == "spot" else symbol


def _history_kv_key(symbol: str, category: str = "linear") -> str:
    market = "spot" if str(category or "").lower() == "spot" else "linear"
    suffix = (f"spot:{str(symbol or '').upper()}" if market == "spot"
              else str(symbol or "").upper())
    return _KV_PREFIX + suffix


def _load(symbol: str, category: str = "linear") -> Optional[pd.DataFrame]:
    try:
        from database.bot_kv import get_json
        identity = _history_identity(symbol, category)
        payload = get_json(_history_kv_key(symbol, category))
        if not payload or not payload.get("rows"):
            return None
        if payload.get("complete"):
            _COMPLETE[identity] = True
        return _list_to_frame(payload["rows"])
    except Exception:
        return None


def _save(symbol: str, frame: pd.DataFrame,
          category: str = "linear") -> None:
    try:
        from database.bot_kv import set_json
        frame = frame.tail(_MAX_ROWS)
        identity = _history_identity(symbol, category)
        set_json(_history_kv_key(symbol, category), {
            "saved_at": pd.Timestamp.utcnow().tz_localize(None).isoformat(),
            "market_category": ("spot" if str(category or "").lower() == "spot"
                                else "linear"),
            "rows": _row_to_list(frame),
            "complete": bool(_COMPLETE.get(identity, False)),
        })
    except Exception:
        pass


def _load_market(symbol: str, category: str) -> Optional[pd.DataFrame]:
    """Call a category-aware store, retaining old linear adapter support."""
    try:
        return _load(symbol, category)
    except TypeError:
        if category == "spot":
            raise
        return _load(symbol)


def _save_market(symbol: str, frame: pd.DataFrame, category: str) -> None:
    try:
        _save(symbol, frame, category)
    except TypeError:
        if category == "spot":
            raise
        _save(symbol, frame)


def _deep_enough(symbol: str, frame: Optional[pd.DataFrame], need: int,
                 category: str = "linear") -> bool:
    return frame is not None and len(frame) > 0 and (
        len(frame) >= need or bool(_COMPLETE.get(
            _history_identity(symbol, category), False)))


def _daily_history_current(frame: Optional[pd.DataFrame]) -> bool:
    """Whether the newest expected *closed* UTC daily bar is present."""
    try:
        if frame is None or frame.empty:
            return False
        now = pd.Timestamp.utcnow().tz_localize(None)
        expected_open = now.floor("D") - pd.Timedelta(days=1)
        latest = pd.Timestamp(frame["timestamp"].iloc[-1])
        if latest.tzinfo is not None:
            latest = latest.tz_convert("UTC").tz_localize(None)
        return latest >= expected_open
    except Exception:
        return False


def history_cost_counters() -> dict:
    return dict(_HISTORY_COST)


def get_deep_daily(symbol: str, need: int,
                   category: str = "linear") -> Optional[pd.DataFrame]:
    """Durable daily tape for the caller's exact linear/Spot market.

    Market category is part of both memory and KV identity: a futures history
    can never satisfy a Spot request (or vice versa).
    """
    symbol = str(symbol or "").upper()
    category = "spot" if str(category or "").lower() == "spot" else "linear"
    identity = _history_identity(symbol, category)
    need = max(200, int(need or 200))
    import time as _t
    with _MEMORY_LOCK:
        hit = _MEMORY.get(identity)
    if hit:
        age = _t.monotonic() - float(hit[0] or 0.0)
        # Current daily history lives for six hours. If the provider has not
        # exposed the just-closed midnight bar yet, retry after ten minutes
        # rather than pinning a stale day for the full TTL.
        reusable = (age < _MEMORY_TTL and _deep_enough(symbol, hit[1], need, category)
                    and (_daily_history_current(hit[1])
                         or age < _MEMORY_STALE_GRACE))
        if reusable:
            _HISTORY_COST["memory_hits"] += 1
            return hit[1].tail(need).reset_index(drop=True)

    _HISTORY_COST["kv_loads"] += 1
    try:
        frame = _load_market(symbol, category)
    except Exception:
        frame = None
    fetched_full = False
    if not _deep_enough(symbol, frame, need, category):
        # ONE-TIME deep scan (paginated), plus headroom for future 1w growth.
        try:
            from data.fetcher import get_klines_paginated
            _ask = max(need + 220, 1500)
            _HISTORY_COST["deep_fetches"] += 1
            try:
                _deep = get_klines_paginated(
                    symbol, "1d", _ask, closed_only=True, category=category)
            except TypeError:
                if category == "spot":
                    raise
                _deep = get_klines_paginated(
                    symbol, "1d", _ask, closed_only=True)
            if _deep is not None and len(_deep) > 0:
                frame = _deep
                fetched_full = True
                if len(_deep) < need:
                    _COMPLETE[identity] = True     # listing date reached
        except Exception:
            frame = frame  # keep whatever the kv had
    else:
        # cheap tail refresh: only the closed bars since the last saved bar
        try:
            from data.fetcher import get_klines
            last = pd.Timestamp(frame["timestamp"].iloc[-1])
            gap_bars = max(1, int((pd.Timestamp.utcnow().tz_localize(None)
                                   - last).total_seconds() // 86400))
            _HISTORY_COST["tail_refreshes"] += 1
            try:
                tail = get_klines(
                    symbol, "1d", min(30, gap_bars + 4), closed_only=True,
                    use_cache=False, category=category)
            except TypeError:
                if category == "spot":
                    raise
                tail = get_klines(
                    symbol, "1d", min(30, gap_bars + 4), closed_only=True,
                    use_cache=False)
            if tail is not None and len(tail):
                merged = pd.concat([frame, tail], ignore_index=True)
                merged = merged.drop_duplicates("timestamp").sort_values(
                    "timestamp").reset_index(drop=True)
                if len(merged) > len(frame):
                    frame = merged
                    _save_market(symbol, frame, category)
        except Exception:
            pass
    if frame is None or frame.empty:
        return None
    if fetched_full:
        try:
            _save_market(symbol, frame, category)
        except Exception:
            pass
    out = frame.tail(need).reset_index(drop=True)
    try:
        with _MEMORY_LOCK:
            _MEMORY[identity] = (_t.monotonic(), frame)
            if len(_MEMORY) > _MEMORY_MAX_SYMBOLS:
                for old_symbol in sorted(
                        _MEMORY, key=lambda key: _MEMORY[key][0])[
                        :len(_MEMORY) - _MEMORY_MAX_SYMBOLS]:
                    if _MEMORY.pop(old_symbol, None) is not None:
                        _HISTORY_COST["memory_evictions"] += 1
    except Exception:
        pass
    return out


def trim_history_memory(max_symbols: int = 48) -> dict:
    """Drop oldest deserialized deep histories; durable KV rows stay intact."""
    keep = max(0, int(max_symbols or 0))
    removed = 0
    with _MEMORY_LOCK:
        if len(_MEMORY) > keep:
            for symbol in sorted(_MEMORY, key=lambda key: _MEMORY[key][0])[
                    :len(_MEMORY) - keep]:
                if _MEMORY.pop(symbol, None) is not None:
                    removed += 1
                    _HISTORY_COST["memory_evictions"] += 1
        left = len(_MEMORY)
    return {"removed": removed, "left": left}
