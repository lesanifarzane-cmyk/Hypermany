"""Volume-ignition engine — owner 2026-12-21 («حجم تکمیل‌شده» generation-2).

Design decisions locked from the owner consultation:

1. **Scan timing** — the data pull happens in the FIRST minute of the new
   live candle and reads the PREVIOUS (just-closed) candle.  The last minute
   of a candle can never be complete (the final minute often carries 20-40%
   of a fast candle), so close+~8s is the only guaranteed-complete anchor.
2. **Robust baseline** — NOT a plain average and NOT a short window.  The
   quiet baseline is the median of the LOWER HALF of a 96-bar (8h) window
   («میانه رژیم آرام») with MAD scale: any number of pump/dump bars inside
   the window cannot pollute it (the owner's core requirement).
3. **Burst mode («۶۰ اسکن»)** — when a symbol's closed 5m completed volume
   (token count) meaningfully beats the quiet baseline (and the USD volume
   clears its floor), the symbol is LABELed and leaves the 5m cycle for
   60 minutes of 1-minute scans.  Any minute whose completed token volume
   beats **3× BOTH-or-EITHER of the two baselines** — the robust per-minute
   rate from the 5m quiet history (primary) OR the 1m quiet snapshot taken
   at burst entry (secondary) — fires the immediate entry confirmation.
   The 1m snapshot exists: 1m klines are fetched once at burst entry.
4. **Buy/sell split** — trade/deal feeds carry the aggressor side
   (``is_buy``), so per-candle buy/sell token counts are exact; order books
   only inform the depth/liquidity bonus term.
5. **Universe** — the ignition pre-screen is EVIDENCE-based over the whole
   bulk ticker map (24h-volume deltas between 5m snapshots): the HOMEUSDT
   lesson (2026-12-21) proved static seat/vetting lists miss real ignitions.

Everything here is deterministic and unit-tested in
``tests/test_volume_ignite.py``.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

# ── tuning (owner spec 2026-12-21) ─────────────────────────────────────
LABEL_RATIO = 3.0            # 5m completed volume vs quiet baseline → label
CONFIRM_RATIO = 3.0          # burst minute vs baselines → «تایید ورود فوری»
WINDOW_BARS = 96             # 8h of 5m candles for the quiet baseline
BURST_MINUTES = 60           # one hour of 1-minute scans
BURST_SCAN_SECONDS = 60
MIN_WINDOW_USD = 30_000.0    # dollar-volume floor on the 5m window
MIN_MINUTE_USD = 3_000.0     # dollar-volume floor on the burst minute
DEPTH_MIN_USD = 50_000.0     # book-size bonus threshold (bid side)


def _norm_sym(raw: Any) -> str:
    """Normalise a symbol to the canonical ``AAAAUSDT`` form (no underscore).

    The registry, the spot card, the VSM card and the exclusives card all
    key off this ONE form — a base like ``AAA`` or ``AAA_USDT`` must never
    miss the cache line.
    """
    s = str(raw or "").strip().upper().replace("_", "")
    if not s:
        return ""
    if not s.endswith("USDT"):
        s += "USDT"
    return s


def _row_token_24h(row: Mapping[str, Any]) -> float:
    """24h token/USD turnover from ANY ticker row shape.

    The three setups feed different ticker payloads (Binance/Vision 24h rows,
    Gate/Bitget rows, Bybit linear rows, Ourbit tickers) — reading only one
    key silently starves the pre-screen (the 2026-12-22 outage).
    """
    for key in ("volume_24h", "volume24h", "turnover_24h", "turnover_24h",
                "turnover24h", "quote_volume", "volume_quote",
                "volume", "turnover"):
        try:
            v = float(row.get(key) or 0.0)
        except (TypeError, ValueError):
            v = 0.0
        if v > 0:
            return v
    return 0.0


def _row_usd_24h(row: Mapping[str, Any], token_24h: float) -> float:
    for key in ("turnover_24h", "turnover24h", "quote_volume",
                "volume_quote"):
        try:
            v = float(row.get(key) or 0.0)
        except (TypeError, ValueError):
            v = 0.0
        if v > 0:
            return v
    return float(token_24h or 0.0)


def quiet_baseline(values: Sequence[float]) -> tuple[float, float]:
    """(quiet_level, mad): median of the LOWER HALF of the window.

    Pump/dump bars move to the upper half and can never inflate the quiet
    level — the owner's «مبادله نکند توی دل پامپ و دامپ قبلی» requirement.
    """
    vals = sorted(float(v) for v in values if float(v) > 0)
    if not vals:
        return 0.0, 0.0
    lower = vals[: len(vals) // 2 + 1]
    quiet = float(_median(lower))
    mad = float(_median([abs(v - quiet) for v in vals])) or max(quiet * 0.25, 1e-9)
    return quiet, mad


def _median(values: Sequence[float]) -> float:
    data = sorted(values)
    n = len(data)
    if not n:
        return 0.0
    mid = n // 2
    return data[mid] if n % 2 else (data[mid - 1] + data[mid]) / 2.0


def buy_sell_split(deals: Sequence[Mapping[str, Any]],
                   *, since_ms: int = 0, until_ms: int = 0) -> dict[str, float]:
    """Exact per-window buy/sell token counts from a deal feed.

    Each trade carries the aggressor side (``is_buy``) — the owner's
    question («از عمق معاملات … میشه فهمید چقدرش خرید بوده یا فروش؟»):
    from the order book alone NO, from trade prints YES, exactly.
    """
    buy = sell = buy_usd = sell_usd = 0.0
    for d in deals or ():
        try:
            ts = int(d.get("ts_ms") or d.get("time_ms") or 0)
            if since_ms and ts and ts < since_ms:
                continue
            if until_ms and ts and ts >= until_ms:
                continue
            qty = float(d.get("qty") or 0.0)
            usd = float(d.get("quote_usd") or 0.0) or qty * float(d.get("price") or 0.0)
            if bool(d.get("is_buy")):
                buy += qty
                buy_usd += usd
            else:
                sell += qty
                sell_usd += usd
        except (TypeError, ValueError):
            continue
    total = buy + sell
    return {
        "buy_tokens": buy, "sell_tokens": sell,
        "buy_usd": buy_usd, "sell_usd": sell_usd,
        "net_side": ((buy - sell) / total) if total > 0 else 0.0,
    }


@dataclass
class BurstState:
    started_ms: int
    quiet_5m_rate: float      # tokens per minute (from 5m quiet history)
    quiet_1m: float           # tokens per minute (1m snapshot at entry)
    quiet_usd_rate: float     # USD per minute (5m quiet history)
    scans: int = 0
    confirmed: bool = False
    confirm_ms: int = 0


@dataclass
class _SymbolState:
    window: list[float] = field(default_factory=list)      # 5m token volumes
    window_usd: list[float] = field(default_factory=list)  # 5m USD volumes
    window_ts: list[int] = field(default_factory=list)
    burst: BurstState | None = None
    label_ms: int = 0
    label_code: str = ""
    last_ratio: float = 0.0
    last_buy: float = 0.0
    last_sell: float = 0.0
    confirmed_ms: int = 0


class VolumeIgnitionRegistry:
    """Thread-safe per-symbol state + the owner's label/burst/confirm flow."""

    def __init__(self, *,
                 label_ratio: float = LABEL_RATIO,
                 confirm_ratio: float = CONFIRM_RATIO,
                 window_bars: int = WINDOW_BARS,
                 burst_minutes: int = BURST_MINUTES,
                 min_window_usd: float = MIN_WINDOW_USD,
                 min_minute_usd: float = MIN_MINUTE_USD):
        self._lock = threading.Lock()
        self._states: dict[str, _SymbolState] = {}
        self.label_ratio = float(label_ratio)
        self.confirm_ratio = float(confirm_ratio)
        self.window_bars = int(window_bars)
        self.burst_minutes = int(burst_minutes)
        self.min_window_usd = float(min_window_usd)
        self.min_minute_usd = float(min_minute_usd)

    # ── 5m cycle (first minute of the live candle reads the CLOSED one) ──
    def observe_5m(self, symbol: str, *, base_vol: float, usd_vol: float,
                   ts_ms: int) -> dict[str, Any] | None:
        """Feed one CLOSED 5m candle; returns the label payload when the
        completed volume meaningfully beats the quiet baseline."""
        sym = _norm_sym(symbol)
        if not sym or base_vol <= 0:
            return None
        with self._lock:
            st = self._states.setdefault(sym, _SymbolState())
            st.window.append(float(base_vol))
            st.window_usd.append(float(usd_vol or 0.0))
            st.window_ts.append(int(ts_ms or 0))
            if len(st.window) > self.window_bars:
                drop = len(st.window) - self.window_bars
                del st.window[:drop]
                del st.window_usd[:drop]
                del st.window_ts[:drop]
            # The fresh bar participates in the label test but NOT in its own
            # baseline: baseline over the prior bars only.
            quiet, _mad = quiet_baseline(st.window[:-1])
            quiet_usd, _ = quiet_baseline(st.window_usd[:-1])
            if quiet <= 0 or len(st.window) < 8:
                return None
            ratio = float(base_vol) / quiet
            st.last_ratio = ratio
            if ratio < self.label_ratio:
                return None
            if usd_vol < self.min_window_usd and usd_vol < max(quiet_usd * 2.0, 1.0):
                return None
            return self._label_locked(sym, st, quiet=quiet, quiet_usd=quiet_usd,
                                      base_vol=base_vol, usd_vol=usd_vol,
                                      ts_ms=ts_ms, ratio=ratio)

    def _label_locked(self, sym: str, st: _SymbolState, *, quiet: float,
                      quiet_usd: float, base_vol: float, usd_vol: float,
                      ts_ms: int, ratio: float) -> dict[str, Any]:
        st.label_ms = int(ts_ms or 0)
        st.label_code = f"VIVA-HYMY-I{int(ts_ms or 0) % 10_000_000:07d}"
        st.burst = BurstState(
            started_ms=int(ts_ms or 0),
            quiet_5m_rate=quiet / 5.0,
            quiet_1m=quiet / 5.0,          # refined by snapshot_burst_baselines
            quiet_usd_rate=quiet_usd / 5.0,
        )
        return {
            "symbol": sym,
            "label_code": st.label_code,
            "bar_ms": int(ts_ms or 0),
            "vol_base": float(base_vol),
            "vol_usd": float(usd_vol),
            "quiet_base": float(quiet),
            "quiet_usd": float(quiet_usd),
            "ratio": float(ratio),
        }

    def snapshot_burst_baselines(self, symbol: str, *, quiet_1m: float,
                                 quiet_1m_usd: float = 0.0) -> None:
        """Refine the burst's 1m baseline from a 1m-kline snapshot taken at
        burst entry (before the burst pollutes anything)."""
        sym = _norm_sym(symbol)
        with self._lock:
            st = self._states.get(sym)
            if st is not None and st.burst is not None and quiet_1m > 0:
                st.burst.quiet_1m = float(quiet_1m)

    # ── burst cycle (every minute, closed 1m bar) ───────────────────────
    def burst_tick(self, symbol: str, *, base_1m: float, usd_1m: float,
                   ts_ms: int, buy_tokens: float = 0.0,
                   sell_tokens: float = 0.0) -> dict[str, Any] | None:
        """One closed 1m bar during burst mode; >3× either per-minute
        baseline (owner: «بیش از ۳ برابر میانگین‌های ۱ یا ۵ دقیقه‌ای») →
        the immediate entry confirmation payload."""
        sym = _norm_sym(symbol)
        with self._lock:
            st = self._states.get(sym)
            if st is None or st.burst is None or st.burst.confirmed:
                return None
            burst = st.burst
            burst.scans += 1
            st.last_buy = float(buy_tokens or 0.0)
            st.last_sell = float(sell_tokens or 0.0)
            primary = base_1m >= self.confirm_ratio * max(burst.quiet_5m_rate, 1e-9)
            secondary = (burst.quiet_1m > 0
                         and base_1m >= self.confirm_ratio * burst.quiet_1m)
            usd_ok = usd_1m >= self.min_minute_usd or usd_1m >= max(
                burst.quiet_usd_rate * self.confirm_ratio, 1.0)
            if not ((primary or secondary) and usd_ok and base_1m > 0):
                return None
            burst.confirmed = True
            burst.confirm_ms = int(ts_ms or 0)
            st.confirmed_ms = int(ts_ms or 0)
            return {
                "symbol": sym,
                "label_code": st.label_code,
                "confirm_ms": int(ts_ms or 0),
                "base_1m": float(base_1m),
                "usd_1m": float(usd_1m),
                "quiet_5m_rate": float(burst.quiet_5m_rate),
                "quiet_1m": float(burst.quiet_1m),
                "ratio_5m": (float(base_1m) / burst.quiet_5m_rate
                             if burst.quiet_5m_rate > 0 else 0.0),
                "ratio_1m": (float(base_1m) / burst.quiet_1m
                             if burst.quiet_1m > 0 else 0.0),
                "buy_tokens": float(buy_tokens or 0.0),
                "sell_tokens": float(sell_tokens or 0.0),
            }

    def burst_active(self, symbol: str, *, now_ms: int | None = None) -> bool:
        now = int(now_ms or time.time() * 1000)
        with self._lock:
            st = self._states.get(_norm_sym(symbol))
            if st is None or st.burst is None:
                return False
            if st.burst.confirmed:
                return False
            return (now - st.burst.started_ms) <= self.burst_minutes * 60_000

    def transparency_line(self, symbol: str) -> str:
        """One bold card line: the completed-volume growth vs the quiet
        baseline (owner: شفافیت در کارت‌های هر ۳ ستاپ)."""
        sym = str(symbol or "").upper()
        with self._lock:
            st = self._states.get(_norm_sym(symbol))
            if st is None or not st.window or st.last_ratio <= 0:
                return ""
            ratio = st.last_ratio
            split = ""
            if st.last_buy > 0 or st.last_sell > 0:
                split = (f"  ·  خرید/فروش: <b>{st.last_buy:,.0f}/{st.last_sell:,.0f}</b>")
            return (f"🔥 <b>حجم تکمیل‌شده:</b> ×<b>{ratio:.1f}</b> میانهٔ آرام"
                    f"{split}")


# ── module-level shared registry (the three setups consult the same state)
REGISTRY = VolumeIgnitionRegistry()


def transparency_line(symbol: str) -> str:
    return REGISTRY.transparency_line(symbol)


# ── universe pre-screen + burst runner ──────────────────────────────────
class IgnitionEngine(threading.Thread):
    """The evidence-based selection mechanism (owner 2026-12-21: «ساز و کار
    مشخص، نه رندوم یا صندلی ثابت»).

    Every 5 minutes (aligned to the 5m close, pulled in the first minute of
    the new live candle) it snapshots bulk 24h tickers per venue and derives
    each symbol's just-closed 5m volume from the 24h-amount DELTA between
    snapshots (no per-symbol klines needed: 1-3 bulk calls per cycle).
    A symbol whose delta meaningfully beats its quiet baseline is LABELed
    and enters burst mode: 60 one-minute scans of its 1m closed candle,
    firing the «تایید ورود فوری» confirmation on any >3× minute.
    """

    daemon = True

    def __init__(self, *,
                 ticker_fns: Mapping[str, Callable[[], Sequence[Mapping[str, Any]]]],
                 klines_fn: Callable[[str, str, int], Sequence[Mapping[str, Any]]] | None = None,
                 deals_fn: Callable[[str], Sequence[Mapping[str, Any]]] | None = None,
                 depth_fn: Callable[[str], Mapping[str, Any]] | None = None,
                 publish: Callable[[str, str], Any] | None = None,
                 registry: VolumeIgnitionRegistry | None = None,
                 log: Callable[[str], None] | None = None,
                 fetch_limiter: Callable[[], None] | None = None,
                 now_fn: Callable[[], float] | None = None,
                 sleep_fn: Callable[[float], None] | None = None,
                 lane_klines: Mapping[str, Callable[[str, str, int], Sequence[Mapping[str, Any]]]] | None = None,
                 lane_deals: Mapping[str, Callable[[str], Sequence[Mapping[str, Any]]]] | None = None):
        super().__init__(name="volume-ignite-engine", daemon=True)
        self._ticker_fns = dict(ticker_fns or {})
        self._klines_fn = klines_fn
        self._lane_klines = dict(lane_klines or {})
        self._deals_fn = deals_fn
        self._lane_deals = dict(lane_deals or {})
        self._depth_fn = depth_fn
        self._publish = publish
        self.registry = registry or REGISTRY
        self._log = log or (lambda _m: None)
        self._fetch_limiter = fetch_limiter or (lambda: None)
        self._now = now_fn or time.time
        self._sleep = sleep_fn or time.sleep
        self._stop = threading.Event()
        # symbol -> {"vol24": last bulk amount, "usd24": last turnover, "lane": str}
        self._prev: dict[str, dict[str, float | str]] = {}
        # symbol -> lane that labelled it (drives per-lane klines/deals)
        self._burst_lane: dict[str, str] = {}
        # 5m floor already scanned (avoids double-counting two ticks in one window)
        self._last_floor: int = -1

    # ── per-lane venue dispatch ─────────────────────────────────────────
    def _lane_of(self, sym: str) -> str:
        burst = self._burst_lane.get(sym)
        if burst:
            return burst
        prev = self._prev.get(sym) or {}
        return str(prev.get("lane") or "SPOT")

    def _klines_fn_for(self, sym: str):
        lane = self._lane_of(sym)
        fn = self._lane_klines.get(lane)
        if fn is not None:
            return fn
        return self._klines_fn

    def _deals_fn_for(self, sym: str):
        lane = self._lane_of(sym)
        fn = self._lane_deals.get(lane)
        if fn is not None:
            return fn
        return self._deals_fn

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:  # pragma: no cover - schedule loop (exercised via _tick)
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:
                self._log(f"volume-ignite tick error: {exc}")
            self._sleep(60.0)

    # ── one 60s cycle: 5m arm first (aligned), then burst minutes ──────
    def _tick(self) -> None:
        now = self._now()
        now_ms = int(now * 1000)
        # One 5m-arm run per 5m window — the FIRST tick inside the first
        # minute of the live candle (close+5s).  A skipped window means a
        # delta-cliff: refuse to run and let the next window self-correct.
        floor = int(now // 300)
        if floor != self._last_floor:
            self._last_floor = floor
            if int(now) % 300 < 65:
                self._scan_5m(now_ms)
        self._scan_bursts(now_ms)

    # ── 5m arm: bulk deltas → observe_5m → labels + bursts ─────────────
    def _scan_5m(self, now_ms: int) -> None:
        for lane, fn in self._ticker_fns.items():
            try:
                self._fetch_limiter()
                rows = fn() or ()
            except Exception as exc:
                self._log(f"volume-ignite tickers[{lane}] failed: {exc}")
                continue
            for row in rows:
                try:
                    sym = _norm_sym(row.get("symbol") or "")
                    if not sym or len(sym) < 5 or "-" in sym:
                        continue
                    vol24 = _row_token_24h(row)
                    usd24 = _row_usd_24h(row, float(vol24))
                    if vol24 <= 0:
                        continue
                    prev = self._prev.get(sym)
                    self._prev[sym] = {"vol24": vol24, "usd24": usd24, "lane": lane}
                    if prev is None:
                        continue
                    d_vol = vol24 - float(prev["vol24"])
                    d_usd = usd24 - float(prev["usd24"])
                    if d_vol <= 0 or d_usd < 0:
                        continue
                    payload = self.registry.observe_5m(
                        sym, base_vol=d_vol, usd_vol=d_usd, ts_ms=now_ms)
                    if payload:
                        self._on_label(sym, payload, lane=lane)
                except (TypeError, ValueError):
                    continue

    def _on_label(self, sym: str, payload: dict[str, Any], *, lane: str) -> None:
        self._burst_lane[sym] = lane
        if self._klines_fn_for(sym) is not None:
            quiet_1m = self._snapshot_1m(sym)
            if quiet_1m > 0:
                self.registry.snapshot_burst_baselines(sym, quiet_1m=quiet_1m)
        if self._publish is not None:
            self._publish(self._format_label(sym, payload, lane=lane), lane)

    def _snapshot_1m(self, sym: str) -> float:
        """Quiet 1m baseline from the last ~90 CLOSED 1m bars (taken at
        burst entry, before the burst itself pollutes the snapshot)."""
        fn = self._klines_fn_for(sym)
        if fn is None:
            return 0.0
        try:
            self._fetch_limiter()
            rows = fn(sym, "1m", 100) or ()
        except Exception as exc:
            self._log(f"volume-ignite 1m snapshot[{sym}] failed: {exc}")
            return 0.0
        vols: list[float] = []
        for r in rows:
            v = float(r.get("vol_base") or r.get("volume_base")
                      or r.get("volume") or 0.0)
            if v > 0:
                vols.append(v)
        if len(vols) >= 30:
            vols = vols[-90:]
        quiet, _ = quiet_baseline(vols)
        return quiet

    # ── burst arm: every minute, closed 1m bar → confirm ───────────────
    def _scan_bursts(self, now_ms: int) -> None:
        for sym, st in list(self.registry._states.items()):  # noqa: SLF001
            burst = st.burst
            if burst is None or burst.confirmed:
                continue
            if (now_ms - burst.started_ms) > self.registry.burst_minutes * 60_000:
                continue
            fn = self._klines_fn_for(sym)
            if fn is None:
                continue
            try:
                self._fetch_limiter()
                rows = fn(sym, "1m", 3) or ()
            except Exception as exc:
                self._log(f"volume-ignite burst klines[{sym}] failed: {exc}")
                continue
            closed = self._last_closed_1m(rows, now_ms)
            if closed is None:
                continue
            base_1m, usd_1m, bar_ms = closed
            buy = sell = 0.0
            deals_fn = self._deals_fn_for(sym)
            if deals_fn is not None:
                try:
                    split = buy_sell_split(deals_fn(sym) or (),
                                           since_ms=bar_ms, until_ms=bar_ms + 60_000)
                    buy, sell = split["buy_tokens"], split["sell_tokens"]
                except Exception as exc:
                    self._log(f"volume-ignite deals[{sym}] failed: {exc}")
            payload = self.registry.burst_tick(
                sym, base_1m=base_1m, usd_1m=usd_1m, ts_ms=bar_ms,
                buy_tokens=buy, sell_tokens=sell)
            if payload and self._publish is not None:
                self._publish(self._format_confirm(sym, payload, lane=self._lane_of(sym)), lane=self._lane_of(sym))

    @staticmethod
    def _last_closed_1m(rows: Sequence[Mapping[str, Any]],
                        now_ms: int) -> tuple[float, float, int] | None:
        """Only a bar whose close_time has passed may be read (the owner's
        «کندل قبلی کلی و تکمیل» rule)."""
        for r in reversed(list(rows)):
            try:
                bar_ms = int(r.get("ts_ms") or r.get("ts") or r.get("open_time_ms")
                              or r.get("time_ms") or r.get("timestamp_ms") or 0)
                close_ms = int(r.get("close_time_ms") or 0) or (bar_ms + 60_000)
                if bar_ms and close_ms <= now_ms:
                    vol_base = float(r.get("vol_base") or r.get("volume_base")
                                      or r.get("volume") or 0.0)
                    vol_usd = float(r.get("vol_usd") or r.get("volume_quote")
                                     or r.get("turnover") or r.get("quote_volume") or 0.0)
                    return (vol_base, vol_usd, bar_ms)
            except (TypeError, ValueError):
                continue
        return None

    # ── card texts (per the 2026-12-21 card contract) ──────────────────
    @staticmethod
    def _format_label(sym: str, p: dict[str, Any], *, lane: str) -> str:
        return (
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔥 <b>هشدار حجم تکمیل‌شده</b>  ·  {sym}  [{lane}]\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"حجم تکمیل‌شده ۵ دقیقه: <b>{p['vol_base']:,.0f}</b> توکن"
            f"  (×<b>{p['ratio']:.1f}</b> میانهٔ ۸ ساعتهٔ آرام)\n"
            f"ارزش دلاری: <b>{p['vol_usd']:,.0f}$</b>"
            f"  (میانهٔ آرام: {p['quiet_usd']:,.0f}$)\n"
            "⏱️ حالت بررسی دقیقه‌ای به مدت ۶۰ دقیقه فعال شد."
            f"\n<i>🆔 {p['label_code']}</i>"
        )

    @staticmethod
    def _format_confirm(sym: str, p: dict[str, Any], *, lane: str) -> str:
        split = ""
        if p.get("buy_tokens") or p.get("sell_tokens"):
            split = (f"خرید/فروش دقیقه: <b>{p['buy_tokens']:,.0f}/{p['sell_tokens']:,.0f}</b> توکن\n")
        return (
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ <b>تایید ورود فوری</b>  ·  {sym}  [{lane}]\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"حجم تکمیل‌شده ۱ دقیقه: <b>{p['base_1m']:,.0f}</b> توکن"
            f"  (×<b>{max(p['ratio_5m'], p['ratio_1m']):.1f}</b> میانگین‌ها)\n"
            f"ارزش دلاری دقیقه: <b>{p['usd_1m']:,.0f}$</b>\n"
            f"{split}"
            "⚡️ رشد پایدار در بررسی دقیقه‌ای.\n"
            f"<i>🆔 {p['label_code']}</i>"
        )

