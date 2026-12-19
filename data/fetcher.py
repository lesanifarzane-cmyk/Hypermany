"""Rate-aware Bybit market-data client with caching and endpoint fallback."""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from config import get_settings

TF_MAP = {"1d": "D", "12h": "720", "8h": "360", "4h": "240", "2h": "120", "1h": "60", "30m": "30", "15m": "15", "5m": "5", "3m": "3", "1m": "1"}

_SETTINGS = get_settings()
_BASE_URLS = [
    item.strip().rstrip("/")
    for item in os.getenv(
        "BYBIT_BASE_URLS", "https://api.bybit.com,https://api.bytick.com"
    ).split(",")
    if item.strip()
]

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": "viva-signal-bot/7.0"})
_PROXY_URL = os.getenv("BYBIT_PROXY_URL", "").strip()
if _PROXY_URL:
    # Optional static outbound proxy for cloud IPs explicitly approved for the
    # deployment. Never put proxy credentials in source control.
    _SESSION.proxies.update({"http": _PROXY_URL, "https": _PROXY_URL})
_RETRY = Retry(
    total=3,
    connect=3,
    read=3,
    backoff_factor=0.5,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset(["GET"]),
    respect_retry_after_header=True,
)
_SESSION.mount("https://", HTTPAdapter(max_retries=_RETRY, pool_connections=20, pool_maxsize=20))

_RATE_LOCK = threading.Lock()
_LAST_REQUEST_AT = 0.0
_CACHE_LOCK = threading.Lock()
_CACHE: Dict[Tuple, Tuple[float, object]] = {}
_LAST_ERROR: Dict[str, float] = {}


@dataclass
class MarketBundle:
    symbol: str
    frames: Dict[str, Optional[pd.DataFrame]] = field(default_factory=dict)
    ticker: Dict = field(default_factory=dict)

    def get(self, timeframe: str) -> Optional[pd.DataFrame]:
        return self.frames.get(timeframe)


# ── Round-15 (Viva 09-21): «برای صرفه‌جویی مصرف هم ببین استفاده الکی نداشته
# باشیم» — a CLOSED candle cannot change until its own timeframe closes, yet the
# old cache lived 45 seconds, so every 5-minute discovery pass re-downloaded and
# re-analysed the very same closed candles for all 40–47 symbols. The cache now
# lives exactly as long as the candle itself (capped at 30 minutes for safety).
_TF_SECONDS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
               "1h": 3600, "2h": 7200, "4h": 14400, "8h": 28800, "12h": 43200,
               "1d": 86400,
               # ── round 15 (Viva 09-22): the SPOT engine scans 4h/1d/3d/1w and
               # no venue serves 3d/1w, so those two are AGGREGATED locally
               # from the daily tape (see _aggregate_daily).
               "3d": 259200, "1w": 604800}
_AGG_FROM_DAILY = {"3d": 3, "1w": 7}


def _aggregate_daily(frame: pd.DataFrame, k: int) -> Optional[pd.DataFrame]:
    """Fold k closed daily candles into one 3d/1w candle (no partial bucket).

    Only COMPLETE buckets are emitted, so a 3d/1w candle is never a half-formed
    bar pretending to be closed — the confirmation law («کلوز معتبر») stays
    honest on the spot timeframes.
    """
    try:
        if frame is None or frame.empty:
            return None
        d = frame.reset_index(drop=True).copy()
        d["timestamp"] = pd.to_datetime(d["timestamp"])
        d = d.sort_values("timestamp")
        # ── buckets are EPOCH-ALIGNED (every calendar k-th day), never aligned
        # to the fetch window: a window-aligned bucket would shift its open/
        # close every time the lookback changed, which is exactly how a 3d bar
        # can disagree with the daily tape it came from.
        _ts = d["timestamp"]
        if getattr(_ts.dt, "tz", None) is not None:
            _ts = _ts.dt.tz_convert("UTC").dt.tz_localize(None)
        _day_index = ((_ts - pd.Timestamp("1970-01-01")) // pd.Timedelta(days=1)).astype("int64")
        # R63: 1970-01-01 was a THURSDAY — a plain epoch bucket made every
        # «1w» candle run Thu→Wed, while the venue/TradingView week runs
        # Mon→Sun (a different open/close than the chart he reads). Weekly
        # buckets are shifted to Monday; 3d stays epoch-aligned.
        _shift = 3 if int(k) == 7 else 0
        d["_g"] = ((_day_index + _shift) // k).astype("int64")
        if d.empty or len(d) < k * 2:
            return None
        rows = []
        for _, g in d.groupby("_g"):
            if len(g) < k:
                continue
            rows.append({
                "timestamp": pd.Timestamp(g["timestamp"].iloc[0]),
                "open": float(g["open"].iloc[0]),
                "high": float(g["high"].max()),
                "low": float(g["low"].min()),
                "close": float(g["close"].iloc[-1]),
                "volume": float(g["volume"].sum()) if "volume" in g else 0.0,
            })
        if not rows:
            return None
        return pd.DataFrame(rows)
    except Exception as exc:
        print(f"aggregate warning: {exc}")
        return None

_COST = {
    "kline_calls": 0,
    "kline_cache_hits": 0,
    "tape_serves": 0,
    "tape_syncs": 0,
    "tape_cold_fetches": 0,
    "tape_growth_fetches": 0,
    "tape_small_syncs": 0,
    "tape_fresh_coalesced": 0,
    "tape_idle_skips": 0,
    "tape_boundary_waits": 0,
    "tape_evictions": 0,
    "route_cache_evictions": 0,
    "candles_downloaded": 0,
}


# ── Round-68 TAPE CACHE (Viva 10-11, verbatim: «اول ۳۰۰ تا بگیر نگه‌دار …
# هر سایکل فقط کندل زنده رو سینک کن … وقتی کندل جدید اومد قدیمی‌ترین حذف»):
# one canonical CLOSED tape per (venue-route, symbol, TF) is held in memory.
# A cold tape costs ONE full fetch (≥300 bars); every later call syncs ≤3
# bars (newly closed + forming) and slices whatever limit the caller asked.
# All lanes (spot, futures discovery, candidate monitor, trade monitor,
# pre-break, charts) call get_klines, so all of them inherit this
# transparently — no caller changes. Freshness law: use_cache=False (the
# monitor lanes) requests a fresh sync, but concurrent/repeated requests for
# the same symbol/TF are single-flighted and coalesced inside a ten-second
# window. This preserves the monitor's ten-second freshness contract without
# downloading the same three rows once per candidate/style. use_cache=True
# obeys the candle/live refresh deadline. Merge law: first-write-wins per
# timestamp, so geometry the detector already read cannot shift mid-pass.
_TAPE_LOCK = threading.Lock()
# Fixed stripes prevent unbounded per-symbol lock growth. The lock covers the
# check+network+merge transaction for one key; unrelated keys remain parallel.
_TAPE_SYNC_LOCKS = tuple(threading.Lock() for _ in range(128))
_TAPE: Dict[Tuple[str, str, str], pd.DataFrame] = {}
_TAPE_LIVE: Dict[Tuple[str, str, str], pd.DataFrame] = {}   # last forming row
_TAPE_SYNCED_AT: Dict[Tuple[str, str, str], float] = {}
_TAPE_TOUCHED_AT: Dict[Tuple[str, str, str], float] = {}
# Refresh deadlines belong to the canonical tape, not to a second DataFrame
# cache.  Closed and forming candles have different clocks: a closed 4h bar is
# immutable until the next 4h boundary, while a forming row may be re-read on
# the short live-cache cadence.
_TAPE_CLOSED_REFRESH_AT: Dict[Tuple[str, str, str], float] = {}
_TAPE_LIVE_REFRESH_AT: Dict[Tuple[str, str, str], float] = {}
# A successful full-window response shorter than requested usually reached the
# listing date. Remember it for several hours so young coins are not downloaded
# in full every pass, then re-probe: a one-off partial venue response must not
# freeze a shallow tape for the lifetime of the process.
_TAPE_HISTORY_COMPLETE: Dict[Tuple[str, str, str], float] = {}
try:
    _TAPE_SHORT_HISTORY_RECHECK_SECONDS = max(
        300.0, float(os.getenv("MARKET_SHORT_HISTORY_RECHECK_SECONDS", "21600") or 21600))
except (TypeError, ValueError):
    _TAPE_SHORT_HISTORY_RECHECK_SECONDS = 21600.0
_TAPE_MAX_BARS = 1000
try:
    # Production's measured working set is larger than the nominal 100×5
    # discovery bases: monitor lower-TFs and the four-frame Spot lane brought
    # it to 751 distinct tapes on the 2026-11-27 containment deploy. A 640 cap
    # therefore evicted 111 keys during the first pass and guaranteed cold
    # refetches on the next one. 896 retains that measured set plus bounded
    # headroom; the RAM guard still trims it only under real settled pressure.
    _TAPE_MAX_TAPES = max(
        32, int(os.getenv("MARKET_TAPE_MAX_TAPES", "896") or 896))
except (TypeError, ValueError):
    _TAPE_MAX_TAPES = 896
try:
    _CACHE_MAX_ENTRIES = max(
        16, int(os.getenv("MARKET_ROUTE_CACHE_MAX_ENTRIES", "96") or 96))
except (TypeError, ValueError):
    _CACHE_MAX_ENTRIES = 96
# Legacy opt-in only. The canonical tape already returns an isolated copy and
# now owns candle-boundary refresh deadlines; caching another deep copy per
# (symbol, TF, limit) wastes RAM and thrashes under a 500-key sequential pass.
_ROUTE_FRAME_CACHE_ENABLED = str(
    os.getenv("MARKET_ROUTE_FRAME_CACHE_ENABLED", "0") or "0"
).strip().lower() in {"1", "true", "on", "yes"}
_TAPE_COLD_MIN_BARS = 300
_TAPE_SYNC_BARS = 3
_TAPE_SYNC_MIN_SECONDS = 10.0


def _market_category(value: str = "linear") -> str:
    """Normalize the only two public Bybit market categories we consume."""
    return "spot" if str(value or "").strip().lower() == "spot" else "linear"


_SPOT_RETIRED_TFS = frozenset(("8h", "12h"))


def _spot_frame_retired(interval: str, category: str) -> bool:
    """The legacy synthetic 8h/12h frames are not Spot data products."""
    return (_market_category(category) == "spot"
            and str(interval or "").strip().lower() in _SPOT_RETIRED_TFS)


def _tape_route(symbol: str, category: str = "linear") -> str:
    # A Spot candle must never silently fall through to Ourbit's futures tape.
    # Ourbit Hot/Trending may rank the universe, but the selected contract is
    # validated against Bybit Spot and its OHLCV route remains spot end-to-end.
    if _market_category(category) == "spot":
        return "bybit_spot"
    # Same futures precedence as the old inline path (Ourbit first, Bybit
    # fallback) — imported locally so tests patching data.ourbit keep working.
    provider = os.getenv("DATA_PROVIDER", "ourbit").strip().lower()
    if provider != "bybit":
        try:
            from data.ourbit import ourbit_listed
            if ourbit_listed(symbol):
                return "ourbit"
        except Exception:
            pass
    return "bybit"


def _resolve_tape_route(symbol: str, category: str) -> str:
    """Resolve the market route without weakening Spot's hard boundary.

    Legacy linear adapters accepted only ``symbol``.  They remain usable during
    a rolling deploy; Spot must support the explicit category or fail closed.
    """
    try:
        return str(_tape_route(symbol, category))
    except TypeError:
        if _market_category(category) == "spot":
            raise
        return str(_tape_route(symbol))


def _venue_tail(symbol: str, interval: str, limit: int, closed_only: bool,
                end_ms: Optional[int] = None,
                route: Optional[str] = None,
                category: str = "linear") -> Optional[pd.DataFrame]:
    """ONE fresh venue fetch, bypassing every TTL cache (the tape owns
    freshness). Ourbit first, Bybit fallback — the old precedence, kept.

    ``route`` lets a tape pass its already-resolved venue. Previously every
    request rebuilt/copied the complete Ourbit contract catalogue twice: once
    for the tape key and again here.
    """
    category = _market_category(category)
    if _spot_frame_retired(interval, category):
        return None
    route = str(route or _resolve_tape_route(symbol, category))
    # Spot is a hard route, not a preference with a futures fallback. Futures
    # retain the historical Ourbit→Bybit-linear failover.
    venues = (("bybit_spot",) if category == "spot" else
              ((route,) if route == "bybit" else (route, "bybit")))
    for venue in venues:
        try:
            if venue == "ourbit":
                from data.ourbit import get_ourbit_klines
                _COST["kline_calls"] += 1
                frame = get_ourbit_klines(
                    symbol, interval, limit=limit, closed_only=closed_only,
                    end_s=int(end_ms / 1000) if end_ms else None,
                    use_cache=False)
            else:
                _COST["kline_calls"] += 1
                try:
                    frame = _get_klines_bybit(
                        symbol, interval, limit, closed_only, False, end_ms,
                        category=("spot" if venue == "bybit_spot" else "linear"))
                except TypeError as exc:
                    # Rolling-deploy/test compatibility for an old six-argument
                    # adapter. Spot production never uses that legacy shim.
                    if "category" not in str(exc) or venue == "bybit_spot":
                        raise
                    frame = _get_klines_bybit(
                        symbol, interval, limit, closed_only, False, end_ms)
            if frame is not None and not frame.empty:
                try:
                    _COST["candles_downloaded"] += int(len(frame))
                except Exception:
                    pass
                return frame
        except Exception as exc:
            _log_error_once(f"tape-route:{symbol}:{interval}:{venue}",
                            f"Tape route failed {symbol} {interval} {venue}: {exc}")
    return None


def _tape_merge(tape: Optional[pd.DataFrame],
                fetched_closed: pd.DataFrame) -> pd.DataFrame:
    """Union of tape + newly fetched CLOSED bars. Overlap is discarded
    (first-write-wins: geometry never shifts); beyond 1000 bars the oldest
    drop. A still-disjoint fetch (gap > window, e.g. hours without any call
    on a fast TF) replaces the tape — honest newest-1000, like a refetch."""
    try:
        new = fetched_closed.reset_index(drop=True)
        if tape is None or tape.empty:
            return new.tail(_TAPE_MAX_BARS).reset_index(drop=True)
        old = tape.reset_index(drop=True)
        t_oldest = pd.Timestamp(old["timestamp"].iloc[0])
        t_newest = pd.Timestamp(old["timestamp"].iloc[-1])
        _nts = pd.to_datetime(new["timestamp"])
        older = new[_nts < t_oldest]
        newer = new[_nts > t_newest]
        if older.empty and not newer.empty and len(old) >= 2:
            # Fetched window sits entirely ABOVE the tape: contiguous only
            # if it starts at the very next bar, else the middle is unknown
            # (hours without any call) → cold restart, never a gapped tape.
            step = (t_newest - t_oldest) / max(1, len(old) - 1)
            try:
                if (pd.Timestamp(newer["timestamp"].iloc[0]) - t_newest
                        > step * 1.5):
                    return new.tail(_TAPE_MAX_BARS).reset_index(drop=True)
            except Exception:
                pass
        merged = pd.concat([older, old, newer], ignore_index=True)
        merged = merged.drop_duplicates("timestamp").sort_values(
            "timestamp").reset_index(drop=True)
        return merged.tail(_TAPE_MAX_BARS).reset_index(drop=True)
    except Exception as exc:
        print(f"tape merge warning: {exc}")
        return tape if tape is not None else fetched_closed


def _drop_tape_key(key: Tuple[str, str, str]) -> bool:
    """Drop all state owned by one tape. Caller must hold ``_TAPE_LOCK``."""
    removed = _TAPE.pop(key, None) is not None
    _TAPE_LIVE.pop(key, None)
    _TAPE_SYNCED_AT.pop(key, None)
    _TAPE_TOUCHED_AT.pop(key, None)
    _TAPE_CLOSED_REFRESH_AT.pop(key, None)
    _TAPE_LIVE_REFRESH_AT.pop(key, None)
    _TAPE_HISTORY_COMPLETE.pop(key, None)
    return removed


def _tape_touch(key: Tuple[str, str, str]) -> None:
    with _TAPE_LOCK:
        _TAPE_TOUCHED_AT[key] = time.monotonic()
        if len(_TAPE) > _TAPE_MAX_TAPES:
            overflow = len(_TAPE) - _TAPE_MAX_TAPES
            for _k in sorted(_TAPE,
                             key=lambda k: _TAPE_TOUCHED_AT.get(k, 0)
                             )[:overflow]:
                if _drop_tape_key(_k):
                    _COST["tape_evictions"] += 1


_TAPE_PASS_IVS: Tuple[str, ...] = ()  # linear compatibility view
_TAPE_PASS_IVS_BY_CATEGORY: Dict[str, Tuple[str, ...]] = {"linear": ()}


def set_tape_pass(intervals=(), category: str = "linear") -> None:
    """Declare one market category's active deep-pass timeframes.

    Linear discovery and Spot can overlap.  Their boundary receipts must not
    overwrite or clear each other, so each market owns an independent pass
    declaration.  ``_TAPE_PASS_IVS`` remains the legacy linear-only view used by
    older diagnostics/tests.  Clear with ``set_tape_pass((), category=...)``.
    """
    global _TAPE_PASS_IVS
    market = _market_category(category)
    try:
        values = tuple(dict.fromkeys(
            str(tf).lower() for tf in (intervals or ()) if str(tf).strip()))
    except Exception:
        values = ()
    with _TAPE_LOCK:
        _TAPE_PASS_IVS_BY_CATEGORY[market] = values
        if market == "linear":
            _TAPE_PASS_IVS = values


def _tape_serve(symbol: str, interval: str, limit: int, closed_only: bool,
                fresh: bool, category: str = "linear") -> Optional[pd.DataFrame]:
    """Single-flight one canonical tape transaction per symbol/timeframe/market."""
    sym = str(symbol).upper()
    iv = str(interval).lower()
    category = _market_category(category)
    route = _resolve_tape_route(sym, category)
    key = (route, sym, iv)
    lock = _TAPE_SYNC_LOCKS[hash(key) % len(_TAPE_SYNC_LOCKS)]
    with lock:
        return _tape_serve_serialized(
            sym, iv, limit, closed_only, fresh, route=route,
            category=category)


# ── Closed-bar moat (owner 2026-12-02: «هرجا هدر رفتن و مصرف بیهوده داریم
# جلوش رو بگیر»). A closed-only caller cannot learn anything new until the next
# candle of ITS timeframe closes. A pass that starts 40 seconds before the
# boundary used to pay for every symbol mid-bar and then pay AGAIN for the same
# symbols seconds later. Waiting out the last sliver of the bar converts that
# double download into one — the pass geometry is identical, only the start is
# nudged by at most _TAPE_BOUNDARY_WAIT_MAX seconds.
_TAPE_BOUNDARY_WAIT_MIN = float(os.getenv("TAPE_BOUNDARY_WAIT_MIN", "100") or 100)
_TAPE_BOUNDARY_WAIT_MAX = float(os.getenv("TAPE_BOUNDARY_WAIT_MAX", "240") or 240)


def _seconds_to_boundary(interval: str) -> float:
    """Seconds until the next close of ``interval`` (≤ the bar itself)."""
    try:
        sec = float(_TF_SECONDS.get(str(interval).lower(), 300)) or 300.0
        return sec - (time.time() % sec)
    except Exception:
        return 0.0


def wait_for_pass_boundary(category: str = "linear") -> float:
    """Wait out an imminent close for one market category's current pass.

    Only the owning lane calls this (never the tape lock, never the realtime
    monitor), and only between symbols, so a confirmation lane is never stalled.
    Returns the seconds slept (0 when the boundary is not close enough).
    """
    try:
        market = _market_category(category)
        with _TAPE_LOCK:
            intervals = tuple(_TAPE_PASS_IVS_BY_CATEGORY.get(market, ()))
        waits = [_seconds_to_boundary(iv) for iv in intervals]
        waits = [w for w in waits if w > 0]
        if not waits:
            return 0.0
        remaining = min(waits)
        if not (_TAPE_BOUNDARY_WAIT_MIN < remaining <= _TAPE_BOUNDARY_WAIT_MAX):
            return 0.0
        time.sleep(remaining + 1.0)
        with _TAPE_LOCK:
            _COST["tape_boundary_waits"] += 1
        return remaining + 1.0
    except Exception:
        return 0.0


def _tape_serve_serialized(symbol: str, interval: str, limit: int,
                           closed_only: bool, fresh: bool, *,
                           route: str, category: str = "linear") -> Optional[pd.DataFrame]:
    """Serve ``limit`` bars, coalescing repeated fresh requests for ten seconds.

    Candidate/discovery lanes can ask for the same lower timeframe several
    times in one pass. The first request performs the tiny venue sync; later
    requests inside ``_TAPE_SYNC_MIN_SECONDS`` reuse that exact canonical tape.
    Closed-cache callers continue to obey the actual candle boundary.
    """
    sym = str(symbol).upper()
    iv = str(interval).lower()
    want = max(1, int(limit))
    route = str(route or _resolve_tape_route(sym, category))
    key = (route, sym, iv)
    now = time.monotonic()
    with _TAPE_LOCK:
        tape = _TAPE.get(key)
        last_sync = _TAPE_SYNCED_AT.get(key, 0.0)
        old_closed_due = _TAPE_CLOSED_REFRESH_AT.get(key, 0.0)
        old_live_due = _TAPE_LIVE_REFRESH_AT.get(key, 0.0)
        complete_until = float(_TAPE_HISTORY_COMPLETE.get(key, 0.0) or 0.0)
        history_complete = complete_until > now
        if complete_until and not history_complete:
            _TAPE_HISTORY_COMPLETE.pop(key, None)
    have = 0 if tape is None or tape.empty else len(tape)
    need_full = have <= 0 or (
        have < min(want, _TAPE_MAX_BARS) and not history_complete)
    refresh_due = old_closed_due if closed_only else old_live_due
    # ``fresh`` means no older than the monitor contract, not "one network
    # request for every caller". The serialized re-check here coalesces a burst
    # of candidates/styles while still allowing one fresh sync every 10s.
    fresh_due = now - float(last_sync or 0.0) >= _TAPE_SYNC_MIN_SECONDS
    do_sync = bool(need_full or now >= refresh_due or (fresh and fresh_due))
    if fresh and not do_sync and have > 0:
        _COST["tape_fresh_coalesced"] += 1
    live_row = None

    def _mark_closed_refresh() -> None:
        with _TAPE_LOCK:
            _TAPE_CLOSED_REFRESH_AT[key] = (
                time.monotonic() + float(closed_candle_ttl(iv)))

    def _mark_live_refresh() -> None:
        try:
            ttl = max(5.0, float(_SETTINGS.bybit_cache_seconds or 45))
        except Exception:
            ttl = 45.0
        with _TAPE_LOCK:
            _TAPE_LIVE_REFRESH_AT[key] = time.monotonic() + ttl

    def _sync_small() -> bool:
        # One ≤3-bar sync: merge newly closed, capture the forming bar, and
        # backfill anything missed while no lane called.
        fetched = _venue_tail(
            sym, iv, _TAPE_SYNC_BARS, False, route=route, category=category)
        if fetched is None or fetched.empty:
            return False
        f = fetched.reset_index(drop=True)
        if len(f) > 1:
            try:
                with _TAPE_LOCK:
                    _cur = _TAPE.get(key)
                _prev_new = pd.Timestamp(_cur["timestamp"].iloc[-1])
            except Exception:
                _prev_new = None
            # Backfill FIRST (a 15-min discovery gap is 3× 5m bars): bridging
            # the hole before merging the sync rows keeps the disjoint-rule
            # for genuinely unbridgeable (>1000-bar) gaps.
            try:
                if _prev_new is not None:
                    _tf_sec = float(_TF_SECONDS.get(iv, 300)) or 300.0
                    _s_old = pd.Timestamp(f["timestamp"].iloc[0])
                    _missing = int(round((_s_old - _prev_new).total_seconds()
                                         / _tf_sec)) - 1
                    if _missing > 0:
                        _bf = _venue_tail(
                            sym, iv, min(_TAPE_MAX_BARS, _missing + 3), True,
                            route=route, category=category)
                        if _bf is not None and not _bf.empty:
                            with _TAPE_LOCK:
                                _TAPE[key] = _tape_merge(_TAPE.get(key), _bf)
            except Exception:
                pass
            with _TAPE_LOCK:
                _TAPE[key] = _tape_merge(_TAPE.get(key), f.iloc[:-1])
        with _TAPE_LOCK:
            _TAPE_LIVE[key] = f.iloc[[-1]].reset_index(drop=True)
        _mark_closed_refresh()
        _mark_live_refresh()
        _COST["tape_small_syncs"] += 1
        return True

    def _fetch_full(n: int, *, growth: bool = False) -> bool:
        ask = min(_TAPE_MAX_BARS, max(1, int(n)))
        fetched = _venue_tail(
            sym, iv, ask, True, route=route, category=category)
        if fetched is None or fetched.empty:
            return False
        with _TAPE_LOCK:
            _TAPE[key] = _tape_merge(_TAPE.get(key), fetched)
            if len(fetched) < ask:
                _TAPE_HISTORY_COMPLETE[key] = (
                    time.monotonic() + _TAPE_SHORT_HISTORY_RECHECK_SECONDS)
            else:
                _TAPE_HISTORY_COMPLETE.pop(key, None)
        _mark_closed_refresh()
        _COST["tape_growth_fetches" if growth else "tape_cold_fetches"] += 1
        return True

    if do_sync:
        # A short provisional deadline lets another cache caller reuse an
        # existing tape while this fetch is in flight. A failed fetch restores
        # the old deadline so the next lane can retry promptly.
        with _TAPE_LOCK:
            _TAPE_SYNCED_AT[key] = now
            if closed_only:
                _TAPE_CLOSED_REFRESH_AT[key] = now + _TAPE_SYNC_MIN_SECONDS
            else:
                _TAPE_LIVE_REFRESH_AT[key] = now + _TAPE_SYNC_MIN_SECONDS
        answered = False
        try:
            if have <= 0:
                # Cold: ONE full fetch (≥300 bars, his «اول ۳۰۰ تا بگیر»).
                answered = _fetch_full(max(want, _TAPE_COLD_MIN_BARS))
                if not closed_only:
                    answered = _sync_small() or answered
            elif have < min(want, _TAPE_MAX_BARS) and not history_complete:
                # Growth: one full-window fetch brings the older bars.
                answered = _fetch_full(want, growth=True)
                if not closed_only:
                    answered = _sync_small() or answered
            else:
                answered = _sync_small()
            _COST["tape_syncs"] += 1
        except Exception as exc:
            print(f"tape sync warning {sym} {iv}: {exc}")
            answered = False
        if not answered:
            with _TAPE_LOCK:
                _TAPE_SYNCED_AT[key] = last_sync
                if closed_only:
                    _TAPE_CLOSED_REFRESH_AT[key] = old_closed_due
                else:
                    _TAPE_LIVE_REFRESH_AT[key] = old_live_due
    else:
        # This is the canonical replacement for a route-frame cache hit: no
        # venue call and no duplicate resident DataFrame.
        _COST["kline_cache_hits"] += 1

    with _TAPE_LOCK:
        tape = _TAPE.get(key)
        if live_row is None:
            live_row = _TAPE_LIVE.get(key)
    if tape is None or tape.empty:
        return None
    _tape_touch(key)
    _COST["tape_serves"] += 1
    try:
        # Detectors receive an isolated frame. Mutating a returned bundle can
        # never rewrite the canonical tape used by another setup/lane.
        closed_all = tape.tail(want).reset_index(drop=True).copy(deep=True)
        if closed_only or live_row is None or live_row.empty:
            return closed_all
        live = live_row.reset_index(drop=True).copy(deep=True)
        if pd.Timestamp(live["timestamp"].iloc[0]) <= pd.Timestamp(closed_all["timestamp"].iloc[-1]):
            return closed_all   # forming bar already closed & merged — no dup
        # Live contract (same as the old path): len INCLUDES the forming bar.
        keep = (closed_all.iloc[-(want - 1):].reset_index(drop=True) if want > 1
                else closed_all.iloc[0:0])
        return pd.concat([keep, live], ignore_index=True)
    except Exception as exc:
        print(f"tape serve warning {sym} {iv}: {exc}")
        return None


def _venue_history(symbol: str, interval: str, limit: int, closed_only: bool,
                   end_ms: int, category: str = "linear") -> Optional[pd.DataFrame]:
    """Historical pages (end_ms) on the caller's exact market category."""
    return _venue_tail(
        symbol, interval, limit, closed_only, end_ms=end_ms,
        category=category)


def closed_candle_ttl(interval: str, cap: Optional[int] = None) -> int:
    """Seconds until this timeframe's next close (min 20s).
    HTF candles (4h, 8h, 12h, 1d, 3d, 1w) cache until their actual close
    to prevent repetitive API calls and reduce Railway CPU / network costs."""
    try:
        sec = int(_TF_SECONDS.get(str(interval).lower(), 300))
        remaining = int(sec - (time.time() % sec)) + 2
        _cap = cap if cap is not None else sec
        return int(max(20, min(remaining, _cap)))
    except Exception:
        return 45


def cost_counters() -> dict:
    """Cumulative process-local market-data counters (returned by value)."""
    return dict(_COST)


def cost_delta(before: Optional[Dict[str, int]] = None) -> dict:
    """Difference from a prior :func:`cost_counters` snapshot."""
    prior = dict(before or {})
    return {key: int(value or 0) - int(prior.get(key, 0) or 0)
            for key, value in _COST.items()}


def market_cache_stats() -> dict:
    """Cheap cache-cardinality diagnostics; never walks DataFrame payloads."""
    with _CACHE_LOCK:
        route_entries = sum(1 for key in _CACHE
                            if isinstance(key, tuple) and key and key[0] == "route")
        cache_entries = len(_CACHE)
    with _TAPE_LOCK:
        tape_entries = len(_TAPE)
        complete_entries = len(_TAPE_HISTORY_COMPLETE)
    return {"tapes": tape_entries, "tape_cap": int(_TAPE_MAX_TAPES),
            "history_complete_tapes": complete_entries,
            "cache_entries": cache_entries, "route_entries": route_entries,
            "cache_cap": int(_CACHE_MAX_ENTRIES)}


def _throttle() -> None:
    global _LAST_REQUEST_AT
    with _RATE_LOCK:
        wait = _SETTINGS.bybit_min_request_interval - (time.monotonic() - _LAST_REQUEST_AT)
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST_AT = time.monotonic()


def _log_error_once(key: str, message: str, cooldown: int = 60) -> None:
    now = time.monotonic()
    if now - _LAST_ERROR.get(key, 0) >= cooldown:
        print(message)
        _LAST_ERROR[key] = now


def _cache_get(key: Tuple):
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if not item or item[0] <= time.monotonic():
            if item:
                _CACHE.pop(key, None)
            return None
        value = item[1]
        return value.copy(deep=True) if isinstance(value, pd.DataFrame) else value


def _cache_set(key: Tuple, value, ttl: int) -> None:
    stored = value.copy(deep=True) if isinstance(value, pd.DataFrame) else value
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic() + ttl, stored)
        if len(_CACHE) > _CACHE_MAX_ENTRIES:
            for _k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[
                    :len(_CACHE) - _CACHE_MAX_ENTRIES]:
                if _CACHE.pop(_k, None) is not None:
                    _COST["route_cache_evictions"] += 1


def clear_market_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
    with _TAPE_LOCK:   # round-68: the tapes are cache too (test determinism)
        _TAPE.clear()
        _TAPE_LIVE.clear()
        _TAPE_SYNCED_AT.clear()
        _TAPE_TOUCHED_AT.clear()
        _TAPE_CLOSED_REFRESH_AT.clear()
        _TAPE_LIVE_REFRESH_AT.clear()
        _TAPE_HISTORY_COMPLETE.clear()


def trim_market_cache(max_cache_entries: Optional[int] = None,
                      max_tapes: Optional[int] = None) -> dict:
    """Evict expired/LRU market frames under process-memory pressure.

    This never mutates a frame already handed to a detector. It only drops
    cache ownership, so the next request honestly refetches/syncs that tape.
    """
    now = time.monotonic()
    cache_keep = max(0, int(
        _CACHE_MAX_ENTRIES if max_cache_entries is None else max_cache_entries))
    tape_keep = max(0, int(_TAPE_MAX_TAPES if max_tapes is None else max_tapes))
    cache_removed = 0
    tape_removed = 0
    with _CACHE_LOCK:
        expired = [key for key, item in _CACHE.items() if item[0] <= now]
        for key in expired:
            if _CACHE.pop(key, None) is not None:
                cache_removed += 1
        overflow = max(0, len(_CACHE) - cache_keep)
        if overflow:
            for key in sorted(_CACHE, key=lambda item: _CACHE[item][0])[:overflow]:
                if _CACHE.pop(key, None) is not None:
                    cache_removed += 1
        cache_left = len(_CACHE)
    with _TAPE_LOCK:
        overflow = max(0, len(_TAPE) - tape_keep)
        if overflow:
            oldest = sorted(
                _TAPE, key=lambda item: _TAPE_TOUCHED_AT.get(item, 0))[:overflow]
            for key in oldest:
                if _drop_tape_key(key):
                    tape_removed += 1
                    _COST["tape_evictions"] += 1
        tape_left = len(_TAPE)
    return {"cache_removed": cache_removed, "cache_left": cache_left,
            "tape_removed": tape_removed, "tape_left": tape_left}


_BYBIT_BLOCKED_UNTIL: float = 0.0

def _request_impl(path: str, params: Dict) -> Optional[Dict]:
    global _BYBIT_BLOCKED_UNTIL
    now_m = time.monotonic()
    if now_m < _BYBIT_BLOCKED_UNTIL:
        return None
    last_error = ""
    blocked = False
    for attempt, base in enumerate(_BASE_URLS, start=1):
        if attempt > 1:
            try:
                from runtime_cost_guard import record_cost_event
                record_cost_event(
                    "retry", lane="bybit", operation=path,
                    count=1, retries=1)
            except Exception:
                pass
        url = f"{base}{path}"
        try:
            _throttle()
            response = _SESSION.get(url, params=params, timeout=_SETTINGS.bybit_timeout_seconds)
            if response.status_code in (403, 451):
                last_error = f"HTTP {response.status_code} from {base}"
                blocked = True
                continue
            response.raise_for_status()
            payload = response.json()
            if payload.get("retCode") != 0:
                last_error = str(payload.get("retMsg") or "unknown Bybit error")
                continue
            return payload
        except Exception as exc:
            last_error = str(exc)
    if blocked:
        # Cooldown Bybit requests for 180s when geo-blocked (403/451) to save Railway CPU/traffic
        _BYBIT_BLOCKED_UNTIL = time.monotonic() + 180.0
    _log_error_once(
        f"{path}:{params.get('symbol', '')}",
        f"Bybit request failed {path} {params.get('symbol', '')}: {last_error}",
    )
    return None


def _request(path: str, params: Dict) -> Optional[Dict]:
    from runtime_cost_guard import cost_span
    category = str((params or {}).get("category") or "linear").lower()
    with cost_span("network_fetch", lane=f"bybit_{category}",
                   operation=str(path or "request")):
        return _request_impl(path, params)


def _parse_klines(raw: List[List]) -> Optional[pd.DataFrame]:
    if not raw:
        return None
    rows = list(reversed(raw))
    df = pd.DataFrame(
        rows,
        columns=["timestamp", "open", "high", "low", "close", "volume", "turnover"],
    )
    for col in ["open", "high", "low", "close", "volume", "turnover"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["timestamp"] = pd.to_datetime(
        pd.to_numeric(df["timestamp"], errors="coerce"), unit="ms", utc=True
    ).dt.tz_localize(None)
    return df.dropna().drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)


def get_klines(
    symbol: str,
    interval: str,
    limit: int = 200,
    closed_only: bool = True,
    use_cache: bool = True,
    end_ms: Optional[int] = None,
    category: str = "linear",
) -> Optional[pd.DataFrame]:
    """Fetch candles on the caller's exact market (linear or Spot).

    Linear retains Ourbit-first execution-venue routing with Bybit fallback.
    Spot is hard-routed to Bybit Spot; it can never borrow a futures candle.

    Round-68: the live path is served from the canonical per-symbol/TF tape
    (cold-fetch once, then ≤3-bar syncs); historical end_ms pages still go
    direct to the venue, exactly as before."""
    # ── 3d / 1w exist only as AGGREGATES of the daily tape (round 15 spot).
    # The 1d leg now rides the tape too: no more 900-bar downloads.
    category = _market_category(category)
    _iv = str(interval or "").strip().lower()
    if _spot_frame_retired(_iv, category):
        return None
    if _iv in _AGG_FROM_DAILY:
        _k = int(_AGG_FROM_DAILY[_iv])
        _base = get_klines(
            symbol, "1d", min(1000, int(limit) * _k + _k + 2),
            closed_only=closed_only, use_cache=use_cache,
            category=category)
        _agg = _aggregate_daily(_base, _k)
        if _agg is not None and int(limit) > 0:
            _agg = _agg.tail(int(limit)).reset_index(drop=True)
        return _agg
    if end_ms is not None:
        # Historical/backfill page — direct venue fetch, never cached.
        return _venue_history(
            symbol, interval, limit, closed_only, end_ms,
            category=category)
    _route_key = ("route", category, str(symbol).upper(),
                  str(interval).lower(), int(limit), bool(closed_only))
    if use_cache and _ROUTE_FRAME_CACHE_ENABLED:
        cached = _cache_get(_route_key)
        if cached is not None and not cached.empty:
            _COST["kline_cache_hits"] += 1
            return cached
    frame = _tape_serve(
        symbol, interval, limit, closed_only=closed_only,
        fresh=not use_cache, category=category)
    if (frame is not None and not frame.empty and use_cache
            and _ROUTE_FRAME_CACHE_ENABLED):
        _cache_set(_route_key, frame,
                   closed_candle_ttl(interval) if closed_only
                   else _SETTINGS.bybit_cache_seconds)
    return frame


def _get_klines_bybit(
    symbol: str,
    interval: str,
    limit: int = 200,
    closed_only: bool = True,
    use_cache: bool = True,
    end_ms: Optional[int] = None,
    category: str = "linear",
) -> Optional[pd.DataFrame]:
    """Fetch up to 1000 bars. Use get_klines_paginated for longer history."""
    if interval not in TF_MAP:
        _log_error_once(f"interval:{interval}", f"Unknown interval: {interval}")
        return None
    category = _market_category(category)
    if _spot_frame_retired(interval, category):
        return None
    requested = min(max(int(limit), 1), 1000)
    key = ("kline", category, symbol.upper(), interval, requested,
           closed_only, end_ms)
    if use_cache and end_ms is None:
        cached = _cache_get(key)
        if cached is not None:
            return cached

    fetch_limit = min(requested + (1 if closed_only and end_ms is None else 0), 1000)
    params = {
        "category": category,
        "symbol": symbol.upper(),
        "interval": TF_MAP[interval],
        "limit": fetch_limit,
    }
    if end_ms is not None:
        params["end"] = int(end_ms)
    payload = _request("/v5/market/kline", params)
    raw = ((payload or {}).get("result") or {}).get("list") or []
    df = _parse_klines(raw)
    if df is None or df.empty:
        return None

    # With no historical end, the newest row is the currently forming candle.
    if closed_only and end_ms is None and len(df) > 1:
        df = df.iloc[:-1].reset_index(drop=True)
    if len(df) > requested:
        df = df.iloc[-requested:].reset_index(drop=True)
    if use_cache and end_ms is None:
        _cache_set(key, df, _SETTINGS.bybit_cache_seconds)
    return df


def get_klines_paginated(
    symbol: str, interval: str, limit: int, closed_only: bool = True,
    category: str = "linear",
) -> Optional[pd.DataFrame]:
    """Fetch historical bars backwards without silently truncating at 1000."""
    if _spot_frame_retired(interval, category):
        return None
    remaining = max(1, int(limit))
    frames: List[pd.DataFrame] = []
    end_ms: Optional[int] = None
    first = True
    while remaining > 0:
        batch_size = min(remaining + (1 if first and closed_only else 0), 1000)
        frame = get_klines(
            symbol,
            interval,
            batch_size,
            closed_only=closed_only if first else False,
            use_cache=first,
            end_ms=end_ms,
            category=category,
        )
        if frame is None or frame.empty:
            break
        frames.append(frame)
        remaining -= len(frame)
        oldest = pd.Timestamp(frame["timestamp"].iloc[0])
        end_ms = int(oldest.timestamp() * 1000) - 1
        first = False
        if len(frame) < min(batch_size, 1000):
            break
    if not frames:
        return None
    result = pd.concat(frames, ignore_index=True)
    result = result.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    return result.iloc[-limit:].reset_index(drop=True)


def get_tickers(use_cache: bool = True, category: str = "linear") -> List[Dict]:
    # R64.4: category-aware — the spot line-watch reads the SPOT tape (one
    # request covers every symbol), perps keep the legacy call shape.
    cat = "spot" if str(category or "").lower() == "spot" else "linear"
    key = ("tickers", cat)
    if use_cache:
        cached = _cache_get(key)
        if cached is not None:
            return [dict(item) for item in cached]
    payload = _request("/v5/market/tickers", {"category": cat})
    items = ((payload or {}).get("result") or {}).get("list") or []
    result = [dict(item) for item in items]
    if result:
        _cache_set(key, result, 30 if cat == "spot" else 60)
    return result


def get_instruments(use_cache: bool = True,
                    category: str = "linear") -> List[Dict]:
    category = _market_category(category)
    key = ("instruments", category)
    if use_cache:
        cached = _cache_get(key)
        if cached is not None:
            return [dict(item) for item in cached]
    cursor = ""
    result: List[Dict] = []
    while True:
        params = {"category": category, "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        payload = _request("/v5/market/instruments-info", params)
        block = (payload or {}).get("result") or {}
        result.extend(dict(item) for item in (block.get("list") or []))
        cursor = block.get("nextPageCursor") or ""
        if not cursor:
            break
    if result:
        _cache_set(key, result, 6 * 3600)
    return result


def _resample_ohlcv(frame: Optional[pd.DataFrame], rule: str, min_bars: int) -> Optional[pd.DataFrame]:
    """Build a higher closed candle locally from a lower structural tape.

    The input timestamps are candle-open timestamps. Buckets are therefore
    left-labeled/left-closed, and incomplete first/last buckets are discarded.
    This is used only where the source timeframe has enough history; long
    history (1D) remains a direct tape so 3D/1W patterns do not silently lose
    context.
    """
    try:
        if frame is None or frame.empty:
            return None
        d = frame.copy()
        d["timestamp"] = pd.to_datetime(d["timestamp"])
        d = d.sort_values("timestamp").drop_duplicates("timestamp")
        d = d.set_index("timestamp")
        agg = d.resample(rule, label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min",
             "close": "last", "volume": "sum"}
        )
        counts = d["close"].resample(rule, label="left", closed="left").count()
        expected = max(1, int(min_bars))
        agg = agg[counts >= expected].dropna(subset=["open", "high", "low", "close"])
        if agg.empty:
            return None
        return agg.reset_index().reset_index(drop=True)
    except Exception as exc:
        _log_error_once(f"resample:{rule}", f"local resample failed {rule}: {exc}")
        return None


def _derive_from_base(
    base_15m: Optional[pd.DataFrame],
    base_4h: Optional[pd.DataFrame],
    daily: Optional[pd.DataFrame],
    requested: tuple,
    limits: Dict[str, int],
    base_1h: Optional[pd.DataFrame] = None,
    category: str = "linear",
) -> Dict[str, Optional[pd.DataFrame]]:
    """Derive exact multiples locally where this saves a venue request.

    5m is always a real venue tape (never reconstructed from 15m).
    1h/30m come from 15m; linear-only 8h/12h come from 4h; 3d/1w come from
    1d. Spot retired 8h/12h at the bundle boundary and this helper enforces the
    same rule when called directly with an explicit market category.
    """
    out: Dict[str, Optional[pd.DataFrame]] = {}
    retired_spot = _market_category(category) == "spot"
    for tf in requested:
        if retired_spot and str(tf or "").lower() in _SPOT_RETIRED_TFS:
            continue
        if tf == "5m":
            # 5m is filled by the caller from the direct venue tape.
            out[tf] = None
        elif tf == "15m":
            out[tf] = base_15m
        elif tf == "4h":
            out[tf] = base_4h
        elif tf == "1d":
            out[tf] = daily
        elif tf == "1h":
            # R64: the direct 1h tape (300+ bars) wins when fetched — a 15m
            # base can only ever give 250 hourly candles in one venue call.
            out[tf] = base_1h.tail(int(limits.get("1h", 340))).reset_index(drop=True) \
                if base_1h is not None and len(base_1h) else \
                _resample_ohlcv(base_15m, "1h", 4)
        elif tf == "30m":
            out[tf] = _resample_ohlcv(base_15m, "30min", 2)
        elif tf == "2h":
            # r48: the 2h trigger lane rides the SAME 15m base (8×15m) — no
            # extra venue request, honest OHLCV aggregation.
            # R64: with the direct 1h tape present, 2h = 2×1h (500 candles
            # from one call instead of 125 from the 15m base).
            _h2 = _resample_ohlcv(base_1h, "2h", 2) \
                if base_1h is not None and len(base_1h) else None
            out[tf] = _h2.tail(int(limits.get("2h", 290))).reset_index(drop=True) \
                if _h2 is not None and len(_h2) else \
                _resample_ohlcv(base_15m, "2h", 8)
        elif tf == "8h":
            out[tf] = _resample_ohlcv(base_4h, "8h", 2)
        elif tf == "12h":
            out[tf] = _resample_ohlcv(base_4h, "12h", 3)
        elif tf == "3d":
            out[tf] = _aggregate_daily(daily, 3)
        elif tf == "1w":
            out[tf] = _aggregate_daily(daily, 7)
    return out


def _call_category_compatible(callable_, *args, category: str, **kwargs):
    """Bridge old linear callables while keeping Spot category mandatory."""
    try:
        return callable_(*args, category=category, **kwargs)
    except TypeError as exc:
        if _market_category(category) == "spot" or "category" not in str(exc):
            raise
        return callable_(*args, **kwargs)


def get_market_bundle(
    symbol: str,
    timeframes=("1d", "4h", "1h", "15m", "5m"),
    limits: Optional[Dict[str, int]] = None,
    ticker: Optional[Dict] = None,
    category: str = "linear",
) -> MarketBundle:
    """Fetch the smallest honest base set, then derive safe higher multiples.

    Cost/accuracy law:
      * 5m is fetched directly — it cannot be reconstructed from 15m.
      * 15m is fetched directly and is the operational LTF source.
      * 1h/30m are resampled from 15m.
      * linear-only 8h/12h are resampled from the direct 4h tape; Spot rejects
        these retired frames before any fetch or synthetic data construction.
      * 3d/1w are resampled from the direct 1d macro tape.
      * 4h/1d stay direct because reconstructing enough long history from 5m/15m
        would require pagination and more API calls, not fewer.

    The returned API remains the same MarketBundle, so Telegram formats,
    lineage links and unique IDs are untouched.
    """
    requested = tuple(dict.fromkeys(str(tf).lower() for tf in (timeframes or ())))
    category = _market_category(category)
    limits = dict(limits or {})
    if category == "spot":
        requested = tuple(tf for tf in requested
                          if tf not in _SPOT_RETIRED_TFS)
        for _retired_tf in _SPOT_RETIRED_TFS:
            limits.pop(_retired_tf, None)
    if not requested:
        return MarketBundle(symbol=symbol.upper(), frames={}, ticker=ticker or {})
    # R64 CANDLE-COUNT LAW: unspecified depths default to the dictated map
    # (+40 warm-up bars) — detection and chart both read analysis.candle_counts.
    try:
        from analysis.candle_counts import CANDLE_COUNTS as _CC64
        for _tf64 in requested:
            if _tf64 not in limits and _tf64 in _CC64:
                limits[_tf64] = int(_CC64[_tf64]) + 40
    except Exception:
        pass
    # Fetch only the base tapes that the caller actually needs. In particular,
    # a Spot 4h/1d/3d/1w scan must not pull unused 5m/15m data or materialize
    # the retired synthetic 8h/12h views.
    need_5m = "5m" in requested
    # R63 (audit W8): 2h is resampled from the 15m base too — requesting it
    # alone used to return None (base never fetched).
    # R64: 1h/2h ride a DIRECT 1h tape (one call, cached until the next 1h
    # close) — 300 hourly / 250 two-hour candles cannot come from ≤1000 15m.
    need_1h = any(tf in requested for tf in ("1h", "2h"))
    need_15m = any(tf in requested for tf in ("15m", "30m"))
    need_4h = any(tf in requested for tf in ("4h", "8h", "12h"))
    need_1d = any(tf in requested for tf in ("1d", "3d", "1w"))

    base_5m = _call_category_compatible(
        get_klines,
        symbol, "5m", max(300, int(limits.get("5m", 300))),
        closed_only=True, category=category
    ) if need_5m else None

    # Derived 30m/1h views must retain enough source bars for the detector's
    # structural windows. Size the 15m base from the requested output history.
    need_15m_bars = max(
        int(limits.get("15m", 200)),
        int(limits.get("30m", 200)) * 2 if "30m" in requested else 0,
    )
    base_15m = _call_category_compatible(
        get_klines,
        symbol, "15m", min(1000, max(200, need_15m_bars)),
        closed_only=True, category=category
    ) if need_15m else None
    need_1h_bars = max(
        int(limits.get("1h", 340)) if "1h" in requested else 0,
        int(limits.get("2h", 290)) * 2 + 2 if "2h" in requested else 0,
    )
    base_1h = _call_category_compatible(
        get_klines,
        symbol, "1h", min(1000, max(200, need_1h_bars)),
        closed_only=True, category=category
    ) if need_1h else None
    if need_1h and (base_1h is None or not len(base_1h)) and base_15m is None:
        # venue without a 1h route: fall back to the legacy 15m-derived path
        base_15m = _call_category_compatible(
            get_klines, symbol, "15m", 1000,
            closed_only=True, category=category)

    # Derived 8h/12h views must retain enough source 4h candles to preserve
    # the same structural lookback that a direct feed would have provided.
    # r52 CryptoCove counts (his dictation): 8h→170, 12h→210 candles.
    need_4h_bars = max(
        int(limits.get("4h", 200)),
        int(limits.get("8h", 170)) * 2 if "8h" in requested else 0,
        int(limits.get("12h", 210)) * 3 if "12h" in requested else 0,
    )
    base_4h = _call_category_compatible(
        get_klines,
        symbol, "4h", max(60, need_4h_bars),
        closed_only=True, category=category
    ) if need_4h else None

    # 1D is the economical long-history anchor. For 3D/1W, request enough
    # daily bars to produce the requested number of complete higher bars.
    # r52 (Viva 09-28): 3d→300 and 1w→210 candles need 906/1477 daily bars —
    # beyond a single venue call, so anything deep rides the ONE-TIME
    # history store (fetch deep once, tail-refresh after; Railway cost law).
    daily_need = int(limits.get("1d", 200)) if "1d" in requested else 0
    # Only long-frame Spot callers need the durable ~2,000-row daily history.
    # The former unconditional defaults made a futures bundle requesting just
    # 1d load/deserialize the full 1w history for every one of 100 symbols.
    if "3d" in requested:
        daily_need = max(daily_need, int(limits.get("3d", 300)) * 3 + 6)
    if "1w" in requested:
        daily_need = max(daily_need, int(limits.get("1w", 210)) * 7 + 7)
    daily = None
    if need_1d:
        if daily_need > 900:
            try:
                from data.history_store import get_deep_daily
                daily = _call_category_compatible(
                    get_deep_daily,
                    symbol, daily_need, category=category)
            except Exception:
                daily = None
        if daily is None:
            daily = _call_category_compatible(
                get_klines, symbol, "1d", min(daily_need, 1000),
                closed_only=True, category=category)

    # Direct fallbacks for unusual requested frames not covered by the local
    # resampler. They preserve backward compatibility without changing callers.
    frames = _derive_from_base(base_15m, base_4h, daily, requested, limits,
                               base_1h=base_1h, category=category)
    for tf in requested:
        if frames.get(tf) is None and tf not in (
                "5m", "15m", "4h", "1d", "1h", "30m", "8h", "12h",
                "3d", "1w"):
            frames[tf] = _call_category_compatible(
                get_klines, symbol, tf, int(limits.get(tf, 200)),
                closed_only=True, category=category)
    # 5m is direct; keep it separate from _derive_from_base to make the
    # impossible 15m→5m reconstruction explicit.
    if "5m" in requested:
        frames["5m"] = base_5m
    return MarketBundle(symbol=symbol.upper(), frames=frames, ticker=ticker or {})


def get_multi_tf(symbol: str) -> Dict[str, Optional[pd.DataFrame]]:
    """Backward-compatible helper. New code should fetch one MarketBundle."""
    return get_market_bundle(symbol, ("1d", "4h", "1h", "15m", "5m")).frames
