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

Owner 2026-12-23 — 60-minute review card: the label card and the burst
confirmation cards carry a live price (resolved at render time through the
shared live-price chain, not just the snapshot price), an explicit
confirmed-vs-warning announcement, and a dedicated completed-count section
(``حجم تکمیل‌شده``).  If any of the 60 one-minute scans shows
completed-volume growth, the normal cards (label + confirmation) are
re-posted as the 60-minute review card at window end.
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

# ── tuning (owner 2026-12-24 answers — supersedes the 2026-12-21/22
# ratios; attached to this session's rules) ──────────────────────────────
LABEL_RATIO = 1.5            # prev CLOSED 5m completed > 1.5× quiet → label
BYPASS_RATIO = 3.0           # 5m ≥ 3× quiet → DIRECT confirm (volume-only,
                             # no 1m scans, no net-side/depth condition)
CONFIRM_RATIO = 1.5          # any 1m ≥ 1.5× the STARTER (مبدا) 5m candle →
                             # confirm (measured against the starter's own
                             # volume, never against the rolling average)
CONFIRM_RATIO_1M = 5.0       # legacy 2026-12-22 twin — kept for API
                             # compatibility, no longer a confirm path
GOLDEN_TIER_MIN_RATIO = 7.0  # 1m bar ≥ this × 5m baseline → GOLDEN SIGNAL badge
HIGH_TIER_MIN_RATIO = 10.0   # 1m bar ≥ this × 5m baseline → GOLDEN+ (60% target)
WINDOW_BARS = 96             # 8h of 5m candles for the quiet baseline
BURST_MINUTES = 60           # one hour of 1-minute scans
BURST_SCAN_SECONDS = 60
MIN_WINDOW_USD = 30_000.0    # dollar-volume floor on the 5m window
MIN_MINUTE_USD = 3_000.0     # dollar-volume floor on the burst minute
DEPTH_MIN_USD = 50_000.0     # book-size bonus threshold (bid side)

# Target card tiers (owner 2026-12-22): 15% base in 3 TPs (5% spacing),
# 30% golden in 3 TPs (10% spacing), 60% high in 3 TPs (20% spacing).
TARGET_BASE_PCT = 0.15
TARGET_GOLDEN_PCT = 0.30
TARGET_HIGH_PCT = 0.60


class _VolumeWithheld(Exception):
    """Owner 2026-12-26: a confirmation whose REAL volume evidence (net
    split / CVD / readable depth) is missing must be WITHHELD entirely --
    no full card and NO legacy compact fallback.  Raised by the full-card
    builders, caught in ``_confirm``."""


def _norm_sym(raw: Any) -> str:
    """Normalise a symbol to the canonical ``AAAAUSDT`` form (no underscore).

    The registry, the spot card and the innovation card all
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
    """24h BASE-token turnover from a ticker row shape (Ourbit: ``volume_base``).

    Owner 2026-12-24 (ZEC investigation): a token volume must only ever be read
    from token-ish keys; reading a USD field (``quote_volume`` / ``volume_quote``
    / ``turnover_24h`` / ...) as a token amount makes the card report the number
    in the wrong unit (~651K tokens shown next to ~78K$).  Ourbit rows carry the
    honest split: ``volume_base`` (base tokens) + ``volume_quote`` (USD).
    """
    for key in ("volume_base", "volume_24h", "volume24h", "volume_24h_base",
                "volume24h_base", "base_volume", "base_volume_24h", "baseVolume24h"):
        try:
            v = float(row.get(key) or 0.0)
        except (TypeError, ValueError):
            v = 0.0
        if v > 0:
            return v
    return 0.0


def _row_usd_24h(row: Mapping[str, Any], token_24h: float) -> float:
    """24h QUOTE/USD turnover from a ticker row shape (Ourbit: ``volume_quote``).

    Token-unit fields are never read here — the token/USD units must stay
    separate (2026-12-24).  The fallback returns 0.0 (honest absence) rather
    than ever printing a token volume as dollars.
    """
    for key in ("volume_quote", "quote_volume", "turnover_quote",
                "turnover_24h", "turnover24h", "volume_quote_24h"):
        try:
            v = float(row.get(key) or 0.0)
        except (TypeError, ValueError):
            v = 0.0
        if v > 0:
            return v
    return 0.0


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
    starter_5m_vol: float = 0.0  # owner 2026-12-24: the STARTER (مبدا) 5m
                                 # candle volume the 1m confirm measures
                                 # against (any 1m ≥1.5× THIS)
    scans: int = 0
    confirmed: bool = False
    confirm_ms: int = 0
    # 2026-12-23 — completed-volume growth tracking across the 60 scans:
    # the label payload (for the review card re-post) and the scans that
    # showed growth above the quiet baseline.
    label_payload: dict[str, Any] | None = None
    growth_scans: int = 0
    latest_growth_ratio: float = 0.0
    last_scan_payload: dict[str, Any] | None = None


@dataclass
class _SymbolState:
    window: list[float] = field(default_factory=list)      # 5m token volumes
    window_usd: list[float] = field(default_factory=list)  # 5m USD volumes
    window_ts: list[int] = field(default_factory=list)
    burst: BurstState | None = None
    label_ms: int = 0
    label_code: str = ""
    label_msg_id: int = 0                                   # live label card id
    label_chart_id: int = 0                                 # live label chart id
    burst_seq: int = 0                                      # per-symbol burst counter
    last_ratio: float = 0.0
    last_buy: float = 0.0
    last_sell: float = 0.0
    confirmed_ms: int = 0
    # 2026-12-24 — no-burst 5m direct confirmation (owner: notable growth +
    # volume/net-buy/depth aligned → confirm directly, no 60-scan burst).
    bypass_confirmed_ms: int = 0


def _emoji(symbol: str) -> str:
    try:
        from smart_money.card_text import symbol_coin_emoji
        return symbol_coin_emoji(symbol)
    except Exception:
        return "🪙"


def _price(v: Any) -> str:
    try:
        from smart_money.card_text import format_price_exact
        return format_price_exact(float(v or 0.0))
    except Exception:
        return f"{float(v or 0.0):,.2f}"


class VolumeIgnitionRegistry:
    """Thread-safe per-symbol state + the owner's label/burst/confirm flow."""

    def __init__(self, *,
                 label_ratio: float = LABEL_RATIO,
                 confirm_ratio: float = CONFIRM_RATIO,
                 bypass_ratio: float = BYPASS_RATIO,
                 window_bars: int = WINDOW_BARS,
                 burst_minutes: int = BURST_MINUTES,
                 min_window_usd: float = MIN_WINDOW_USD,
                 min_minute_usd: float = MIN_MINUTE_USD,
                 confirm_ratio_1m: float = CONFIRM_RATIO_1M,
                 golden_tier_min_ratio: float = GOLDEN_TIER_MIN_RATIO,
                 high_tier_min_ratio: float = HIGH_TIER_MIN_RATIO,
                 target_base_pct: float = TARGET_BASE_PCT,
                 target_golden_pct: float = TARGET_GOLDEN_PCT,
                 target_high_pct: float = TARGET_HIGH_PCT,
                 code_fn: Callable[[], str] | None = None):
        self._lock = threading.Lock()
        self._states: dict[str, _SymbolState] = {}
        self.label_ratio = float(label_ratio)
        self.confirm_ratio = float(confirm_ratio)
        self.bypass_ratio = float(bypass_ratio)
        self.window_bars = int(window_bars)
        self.burst_minutes = int(burst_minutes)
        self.min_window_usd = float(min_window_usd)
        self.min_minute_usd = float(min_minute_usd)
        self.confirm_ratio_1m = float(confirm_ratio_1m)
        self.golden_tier_min_ratio = float(golden_tier_min_ratio)
        self.high_tier_min_ratio = float(high_tier_min_ratio)
        self.target_base_pct = float(target_base_pct)
        self.target_golden_pct = float(target_golden_pct)
        self.target_high_pct = float(target_high_pct)
        # Owner 2026-12-27: injected unique-ID allocator (runtime
        # wires the store sequence); None -> suffixed fallback.
        self.code_fn = code_fn

    def _alloc_label_code(self, base: str, burst_seq: int) -> str:
        """Owner unique-ID law (2026-12-29): ONE globally-unique public
        ID per burst/label, minted ONLY by the injected allocator
        (production: the store's atomic sequence behind the
        ``smart_money.public_ids`` engine -- ``VIVA-VSM-F######`` /
        ``VIVA-VSMS-P######``).

        The legacy fallbacks (per-symbol burst counter, time-based and
        random-suffix shapes) are REMOVED: they reissued/collided IDs
        across restarts and cross-linked final cards to other symbols'
        confirmations.  When no allocator is wired (or it fails), this
        returns "" and the confirmation is WITHHELD upstream -- a
        missing card is acceptable, a duplicate/wrong ID never is.
        """
        fn = getattr(self, "code_fn", None)
        if callable(fn):
            try:
                return str(fn() or "").strip()
            except Exception:
                return ""
        return ""

    # ── 5m cycle (first minute of the live candle reads the CLOSED one) ──
    def observe_5m(self, symbol: str, *, base_vol: float, usd_vol: float,
                   ts_ms: int, price_usd: float = 0.0,
                   bypass_ok: bool = False) -> dict[str, Any] | None:
        """Feed one CLOSED 5m candle; returns the label payload when the
        completed volume meaningfully beats the quiet baseline.

        Dedup rule (owner 2026-12-22): an actively-labeled symbol carries
        ONE 60-minute burst window and ONE unique code — firing again in the
        same window returns the SAME code and the SAME burst rather than a
        fresh label.  The engine decides what to do with that payload
        (5m-level confirm vs no-op) — the registry never double-labels.

        Owner 2026-12-24 (clarified answers): the label fires above 1.5×
        the quiet baseline; a closed 5m candle ≥3× quiet confirms the card
        DIRECTLY — volume-only, no net-side/depth condition, no 1-minute
        scans — and the symbol stays confirmed (no re-label) for the rest
        of the hour.  Any confirm returns the symbol to normal 5m
        monitoring (owner: «پس از تایید، برگرد به حالت عادی مانیتورینگ
        کندل ۵ دقیقه»).
        """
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
            # Owner 2026-12-18: NO quiet-baseline escape hatch — a tiny quiet
            # level must never let a $35 penny-noise card through.  The absolute
            # floor applies unconditionally.
            if usd_vol < self.min_window_usd:
                return None
            now_ms = int(ts_ms or 0)
            burst_active = (
                st.burst is not None
                and (now_ms - st.burst.started_ms) <= self.burst_minutes * 60_000
            )
            bypass_fresh = bool(
                st.bypass_confirmed_ms
                and (now_ms - st.bypass_confirmed_ms)
                    <= self.burst_minutes * 60_000)
            if not burst_active and bypass_fresh:
                # Already confirmed directly in this window — never a label,
                # never a 60-scan burst, never a duplicate card.
                return None
            confirm_fresh = bool(
                st.confirmed_ms
                and (now_ms - st.confirmed_ms)
                    <= self.burst_minutes * 60_000)
            if not burst_active and confirm_fresh:
                # Owner 2026-12-24: after any confirm (1m starter-confirm or
                # 3× direct-confirm) the symbol is back on normal 5m
                # monitoring — no re-label for the rest of the hour.
                return None
            if not burst_active:
                if ratio >= self.bypass_ratio:
                    # Owner 2026-12-24 (clarified): closed 5m candle ≥3× the
                    # quiet baseline → DIRECT confirm, volume-only — no
                    # 1-minute scans, no net-side/depth condition.
                    st.burst_seq = int(st.burst_seq or 0) + 1
                    base = sym[:-4] if sym.endswith("USDT") else sym
                    st.label_code = self._alloc_label_code(base, st.burst_seq)
                    st.label_ms = now_ms
                    st.confirmed_ms = now_ms
                    st.bypass_confirmed_ms = now_ms
                    return {
                        "symbol": sym,
                        "label_code": st.label_code,
                        "bar_ms": now_ms,
                        "vol_base": float(base_vol),
                        "vol_usd": float(usd_vol),
                        "quiet_base": float(quiet),
                        "quiet_usd": float(quiet_usd),
                        "ratio": float(ratio),
                        "price": float(price_usd or 0.0),
                        "burst_active": False,
                        "bypass": True,
                    }
            return self._label_locked(sym, st, quiet=quiet, quiet_usd=quiet_usd,
                                      base_vol=base_vol, usd_vol=usd_vol,
                                      ts_ms=ts_ms, ratio=ratio,
                                      price_usd=float(price_usd or 0.0))

    def _label_locked(self, sym: str, st: _SymbolState, *, quiet: float,
                      quiet_usd: float, base_vol: float, usd_vol: float,
                      ts_ms: int, ratio: float,
                      price_usd: float = 0.0) -> dict[str, Any]:
        now_ms = int(ts_ms or 0)
        # One unique code per symbol per burst window — same one while the
        # 60-minute window stays open (confirmed or not), fresh only when
        # the window has expired (owner 2026-12-22 dedupe rule).
        burst_active = (
            st.burst is not None
            and (now_ms - st.burst.started_ms) <= self.burst_minutes * 60_000
        )
        if not burst_active:
            st.burst_seq = int(st.burst_seq or 0) + 1
            base = sym[:-4] if sym.endswith("USDT") else sym
            st.label_code = self._alloc_label_code(base, st.burst_seq)
            st.label_ms = now_ms
            st.burst = BurstState(
                started_ms=now_ms,
                quiet_5m_rate=quiet / 5.0,
                quiet_1m=quiet / 5.0,          # refined by snapshot_burst_baselines
                quiet_usd_rate=quiet_usd / 5.0,
                # Owner 2026-12-24: the STARTER (مبدا) 5m candle — any 1m
                # ≥1.5× THIS volume confirms the burst.
                starter_5m_vol=float(base_vol),
            )
        payload = {
            "symbol": sym,
            "label_code": st.label_code,
            "bar_ms": now_ms,
            "vol_base": float(base_vol),
            "vol_usd": float(usd_vol),
            "quiet_base": float(quiet),
            "quiet_usd": float(quiet_usd),
            "ratio": float(ratio),
            "price": float(price_usd or 0.0),
            "burst_active": bool(burst_active),
        }
        st.burst.label_payload = dict(payload)
        return payload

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
                   sell_tokens: float = 0.0,
                   price_usd: float = 0.0) -> dict[str, Any] | None:
        """One closed 1m bar during burst mode.

        Owner 2026-12-24 confirm law: ANY 1m completed volume ≥1.5× the
        STARTER (مبدا) 5m candle's completed volume → immediate entry
        confirmation (the legacy 3×/5× baseline twins no longer confirm).
        On confirm the burst is cleared — the symbol returns to normal 5m
        monitoring.  Tier badges keep their ratio axes (owner 2026-12-22):
        golden ≥7×, 60%-target high tier ≥10×.
        """
        sym = _norm_sym(symbol)
        with self._lock:
            st = self._states.get(sym)
            if st is None or st.burst is None or st.burst.confirmed:
                return None
            burst = st.burst
            burst.scans += 1
            st.last_buy = float(buy_tokens or 0.0)
            st.last_sell = float(sell_tokens or 0.0)
            starter = float(getattr(burst, "starter_5m_vol", 0.0) or 0.0)
            if starter <= 0:
                # Legacy bursts (pre-2026-12-24) carry no starter — fall
                # back to the per-minute quiet rate ×5.
                starter = float(burst.quiet_5m_rate or 0.0) * 5.0
            primary = bool(starter > 0
                           and base_1m >= self.confirm_ratio * starter)
            usd_ok = usd_1m >= self.min_minute_usd or usd_1m >= max(
                burst.quiet_usd_rate * self.confirm_ratio, 1.0)
            if not (primary and usd_ok and base_1m > 0):
                return None
            burst.confirmed = True
            burst.confirm_ms = int(ts_ms or 0)
            st.confirmed_ms = int(ts_ms or 0)
            # Owner 2026-12-24: confirm → back to normal 5m monitoring; the
            # burst must not linger (and the 60-minute review must not
            # re-post a confirmed burst).
            st.burst = None
            label_ratio_5m = float(
                (burst.label_payload or {}).get("ratio") or 0.0)
            ratio_1m = float(base_1m) / starter if starter > 0 else 0.0
            return {
                "symbol": sym,
                "label_code": st.label_code,
                "confirm_ms": int(ts_ms or 0),
                "base_1m": float(base_1m),
                "usd_1m": float(usd_1m),
                "starter_5m_vol": starter,
                "quiet_5m_rate": float(burst.quiet_5m_rate),
                "quiet_1m": float(burst.quiet_1m),
                "ratio_5m": label_ratio_5m,
                "ratio_1m": ratio_1m,
                "ratio": max(label_ratio_5m, ratio_1m),
                "buy_tokens": float(buy_tokens or 0.0),
                "sell_tokens": float(sell_tokens or 0.0),
                "price": float(price_usd or 0.0),
                "kind": "1m",
            }

    # ── 5m-level confirmation (owner rule 2026-12-22) ───────────────────
    def mark_burst_confirmed_5m(self, symbol: str, *, ts_ms: int = 0) -> bool:
        """Mark an ACTIVE burst confirmed from the 5m arm itself.

        The answered symbol carries ONE label code across its whole 60-minute
        window — confirming at the 5m level must not mint a fresh one.
        Returns True when the burst was confirmed (hence active).
        """
        sym = _norm_sym(symbol)
        with self._lock:
            st = self._states.get(sym)
            if st is None or st.burst is None or st.burst.confirmed:
                return False
            if (int(ts_ms or 0) - st.burst.started_ms) > self.burst_minutes * 60_000:
                return False
            st.burst.confirmed = True
            st.burst.confirm_ms = int(ts_ms or 0)
            st.confirmed_ms = int(ts_ms or 0)
            # Owner 2026-12-24: confirm → back to normal 5m monitoring.
            st.burst = None
            return True

    def _tier_for(self, ratio: float) -> tuple[str, float, bool]:
        """(tier, total_target_pct, golden_badge) from a ratio axis."""
        r = float(ratio or 0.0)
        if r >= self.high_tier_min_ratio:
            return "HIGH", float(self.target_high_pct), True
        if r >= self.golden_tier_min_ratio:
            return "GOLDEN", float(self.target_golden_pct), True
        return "BASE", float(self.target_base_pct), False

    def targets(self, ratio: float) -> list[tuple[float, float]]:
        """Return the 3 (index, absolute_pct_level) targets for the tier."""
        _tier, total, _badge = self._tier_for(ratio)
        step = total / 3.0
        return [(i, step * i) for i in (1, 2, 3)]

    def target_price(self, price: float, pct_level: float) -> float:
        return float(price or 0.0) * (1.0 + float(pct_level or 0.0))

    def target_lines(self, price: float, ratio: float) -> list[str]:
        """Formatted 🎯 target lines at the current price."""
        lines: list[str] = []
        if price <= 0:
            return lines
        for i, pct_level in self.targets(ratio):
            px = self.target_price(price, pct_level)
            lines.append(f"🎯 TP{i} (+{pct_level * 100:.0f}%): <b>{_price(px)}$</b>")
        return lines

    def suppress_label(self, symbol: str) -> None:
        """Clear a just-fired label the real-candle verification rejected
        (owner 2026-12-25)."""
        sym = _norm_sym(symbol)
        with self._lock:
            st = self._states.get(sym)
            if st is not None:
                st.burst = None
                st.label_code = ""
                st.label_ms = 0

    def set_label_msg_id(self, symbol: str, msg_id: int) -> None:
        with self._lock:
            st = self._states.get(_norm_sym(symbol))
            if st is not None:
                st.label_msg_id = int(msg_id or 0)

    def update_label_payload(self, symbol: str, fields: Mapping[str, Any],
                             *, starter_vol: float | None = None) -> bool:
        """Rewrite the stored burst label payload with REAL-candle values
        (owner 2026-12-25: cards must never show delta-estimate numbers)."""
        sym = _norm_sym(symbol)
        with self._lock:
            st = self._states.get(sym)
            if st is None or st.burst is None:
                return False
            if isinstance(st.burst.label_payload, dict):
                st.burst.label_payload.update(fields)
            if starter_vol is not None:
                st.burst.starter_5m_vol = float(starter_vol)
            return True

    def set_label_chart_id(self, symbol: str, chart_id: int) -> None:
        with self._lock:
            st = self._states.get(_norm_sym(symbol))
            if st is not None:
                st.label_chart_id = int(chart_id or 0)

    def burst_active(self, symbol: str, *, now_ms: int | None = None) -> bool:
        now = int(now_ms or time.time() * 1000)
        with self._lock:
            st = self._states.get(_norm_sym(symbol))
            if st is None or st.burst is None:
                return False
            if st.burst.confirmed:
                return False
            return (now - st.burst.started_ms) <= self.burst_minutes * 60_000

    def transparency_section(self, symbol: str) -> str:
        """The full 5m/1m completed-volume section for a card's top.

        Owner 2026-12-24: 5m + 1m completed volume at the start of every
        card.  5m data always comes from the registry window; the 1m line is
        shown honestly only when an active/tracked burst carries 1m data.
        """
        sym = str(symbol or "").upper()
        with self._lock:
            st = self._states.get(_norm_sym(sym))
            if st is None or not st.window or st.last_ratio <= 0:
                return ""
            payload: dict[str, Any] = {
                "kind": "5m",
                "vol_base": float(st.window[-1] if st.window else 0.0),
                "vol_usd": float(st.window_usd[-1] if st.window_usd else 0.0),
                "ratio": float(st.last_ratio or 0.0),
                "buy_tokens": float(st.last_buy or 0.0),
                "sell_tokens": float(st.last_sell or 0.0),
            }
            burst = st.burst
            if burst is not None and burst.last_scan_payload:
                p = burst.last_scan_payload or {}
                payload["base_1m"] = float(p.get("base_1m") or 0.0)
                payload["usd_1m"] = float(p.get("usd_1m") or 0.0)
                payload["ratio_1m"] = float(p.get("ratio_1m")
                                           or p.get("ratio") or 0.0)
        try:
            from smart_money.volume_ignite import IgnitionEngine
            return IgnitionEngine._vol_section(payload)
        except Exception:
            return self.transparency_line(symbol)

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


def transparency_section(symbol: str) -> str:
    return REGISTRY.transparency_section(symbol)


# ── universe pre-screen + burst runner ──────────────────────────────────
class IgnitionEngine(threading.Thread):
    """The evidence-based selection mechanism (owner 2026-12-21: «ساز و کار
    مشخص، نه رندوم یا صندلی ثابت»).

    Every 5 minutes (aligned to the 5m close, pulled in the first minute of
    the new live candle) it snapshots bulk 24h tickers per venue and derives
    each symbol's just-closed 5m volume from the 24h-amount DELTA between
    snapshots (no per-symbol klines needed: 1-3 bulk calls per cycle).
    A symbol whose delta meaningfully beats its quiet baseline (>1.5×,
    owner 2026-12-24) is LABELed and enters burst mode: 60 one-minute
    scans of its 1m closed candle, firing the «تایید ورود فوری»
    confirmation when any 1m bar ≥1.5× the starter 5m candle — or
    directly, volume-only, when a closed 5m candle ≥3× quiet.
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
                 lane_deals: Mapping[str, Callable[[str], Sequence[Mapping[str, Any]]]] | None = None,
                 delete: Callable[[int, str], Any] | None = None,
                 chart_publish: Callable[[bytes, str, str, str], Any] | None = None,
                active_fn: Callable[[str, str], bool] | None = None,
                track_fn: Callable[[dict[str, Any]], Any] | None = None,
                code_fn: Callable[[], str] | None = None,
                spot_code_fn: Callable[[], str] | None = None,
                vip_fn: Callable[[str], bool] | None = None):
        super().__init__(name="volume-ignite-engine", daemon=True)
        self._ticker_fns = dict(ticker_fns or {})
        self._klines_fn = klines_fn
        self._lane_klines = dict(lane_klines or {})
        self._deals_fn = deals_fn
        self._lane_deals = dict(lane_deals or {})
        self._depth_fn = depth_fn
        self._publish = publish
        self._delete = delete
        self._chart_publish = chart_publish
        # Owner 2026-12-25 one-active-signal law: active_fn(base, lane)
        # reports an already-open position on that lane; track_fn(meta)
        # registers a fresh confirmation into the lane's position store
        # (VSM hit engine / spot cooldown state) so no second signal --
        # from ANY lane -- can publish on the symbol until it closes.
        self._active_fn = active_fn
        self._track_fn = track_fn
        # Owner VIP lane (2026-12-29): vip_fn(base) -> bool routes the
        # confirmation to the VIP publish lane (VIP_VSM / VIP_SPOT) and
        # tags the tracked position; None falls back to the code list.
        self._vip_fn = vip_fn
        self.registry = registry or REGISTRY
        if code_fn is not None:
            self.registry.code_fn = code_fn
        # Owner format law (2026-12-29): SPOT-lane confirmations minted
        # through the lane-blind registry would carry the futures
        # series -- spot_code_fn (runtime: store SPOT sequence) mints
        # the P-series code at confirm time instead.  Burst labels are
        # channel-silent, so this costs no visible dedup surface.
        self._spot_code_fn = spot_code_fn
        self._log = log or (lambda _m: None)
        self._fetch_limiter = fetch_limiter or (lambda: None)
        self._now = now_fn or time.time
        self._sleep = sleep_fn or time.sleep
        self._stop = threading.Event()
        # "LANE|SYMBOL" -> {"vol24": last bulk amount, "usd24": last
        # turnover, "lane": str} — the delta chain is per-lane so an
        # overlapping SPOT/VSM symbol never mixes spot and futures volumes.
        self._prev: dict[str, dict[str, float | str]] = {}
        # symbol -> lane whose ticker row was seen last (chart/deals
        # dispatch before a label exists)
        self._prev_lane: dict[str, str] = {}
        # symbol -> lane that labelled it (drives per-lane klines/deals)
        self._burst_lane: dict[str, str] = {}
        # 5m floor already scanned (avoids double-counting two ticks in one window)
        self._last_floor: int = -1
        # symbol -> last ALBROX plan built for its card chart (VSM MM lines)
        self._chart_plans: dict[str, Any] = {}

    # ── per-lane venue dispatch ─────────────────────────────────────────
    def _lane_of(self, sym: str) -> str:
        burst = self._burst_lane.get(sym)
        if burst:
            return burst
        return str(self._prev_lane.get(sym) or "SPOT")

    def _is_vip_sym(self, sym: str) -> bool:
        """Owner VIP lane (2026-12-29): True when ``sym`` is on the
        owner's VIP list (injected predicate, else the code list)."""
        try:
            base = str(sym or "").upper()
            base = base[:-4] if base.endswith("USDT") else base
            if self._vip_fn is not None:
                return bool(self._vip_fn(base))
            from smart_money.vip_symbols import is_vip
            return bool(is_vip(base))
        except Exception:
            return False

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

    @staticmethod
    def _unit_safe_tokens(tok: float, usd: float, px: float) -> float:
        """Token volume that satisfies tok x px ~= usd.

        Ourbit futures ``volume`` is in contract units that are scaled
        per-contract (e.g. BTC lots of 1e-4 coin): reading it as coins
        printed '2,404,408 BTC' for an $11.9M candle (owner 2026-12-25
        audit).  When the raw token figure contradicts the USD figure at
        the candle price by >50%, the USD figure is authoritative and
        tokens are derived as usd/px -- always internally consistent.
        """
        tok = float(tok or 0.0)
        usd = float(usd or 0.0)
        px = float(px or 0.0)
        if px > 0 and usd > 0:
            implied = usd / px
            if tok <= 0 or abs(tok - implied) > 0.5 * implied:
                return implied
        return tok

    @staticmethod
    def _unit_safe_split(buy: float, sell: float, usd: float,
                         px: float) -> tuple[float, float]:
        """Buy/sell token pair consistent with the bar's USD total.

        The pair is rescaled PROPORTIONALLY (ratio preserved) only when
        its total contradicts usd/px by >2x either way (scaled contract
        units, or a recent-trades subset covering <50% of the bar); a
        plausible subset keeps its real ratio and magnitude.
        """
        buy = float(buy or 0.0)
        sell = float(sell or 0.0)
        usd = float(usd or 0.0)
        px = float(px or 0.0)
        total = buy + sell
        if px > 0 and usd > 0 and total > 0:
            implied = usd / px
            if implied > 0 and (total < 0.5 * implied or total > 2.0 * implied):
                k = implied / total
                buy *= k
                sell *= k
        return buy, sell

    def _real_closed_5m(self, sym: str, now_ms: int) -> dict[str, Any] | None:
        """REAL previous-closed 5m candle + quiet baseline from real
        prior closed candles (owner law: at the first minute of the live
        candle, read the completed candle before it -- never a rolling
        24h-ticker delta estimate on the card)."""
        fn = self._klines_fn_for(sym)
        if fn is None:
            return None
        try:
            self._fetch_limiter()
            rows = list(fn(sym, "5m", 120) or ())
        except Exception:
            return None

        def _tu(r):
            tok = float(r.get("volume_base") or r.get("vol_base")
                        or r.get("volume") or 0.0)
            usd = float(r.get("volume_quote") or r.get("turnover")
                        or r.get("vol_usd") or r.get("quote_volume") or 0.0)
            px = float(r.get("close") or r.get("close_price") or 0.0)
            return self._unit_safe_tokens(tok, usd, px), usd, px

        closed: list[tuple[int, Mapping[str, Any]]] = []
        seen: dict[int, Mapping[str, Any]] = {}
        for r in rows:
            try:
                bar_ms = int(r.get("open_time_ms") or r.get("ts_ms")
                             or r.get("ts") or 0)
                close_ms = int(r.get("close_time_ms") or 0) or (bar_ms + 300_000)
                if bar_ms and close_ms <= int(now_ms):
                    seen[bar_ms] = r
            except (TypeError, ValueError):
                continue
        closed = sorted(seen.items())
        if len(closed) < 24:
            return None
        last_ms, last_row = closed[-1]
        prior = [r for _ms, r in closed[:-1][-96:]]
        last_tok, last_usd, last_px = _tu(last_row)
        if last_tok <= 0 or last_usd <= 0:
            return None
        p_toks = [_tu(r)[0] for r in prior]
        p_usds = [_tu(r)[1] for r in prior]
        quiet_tok, _ = quiet_baseline(p_toks)
        quiet_usd, _ = quiet_baseline(p_usds)
        if quiet_tok <= 0:
            return None
        return {"vol_base": last_tok, "vol_usd": last_usd,
                "quiet_base": quiet_tok, "quiet_usd": quiet_usd,
                "ratio": last_tok / quiet_tok, "close": last_px,
                "bar_ms": int(last_ms)}

    def _verify_real_candle(self, sym: str, payload: dict[str, Any],
                            now_ms: int, *, need_ratio: float) -> dict[str, Any] | None:
        """Rewrite a delta-detected payload with REAL closed-candle
        numbers, or suppress it (None) when the real candle does not pass.
        No real candle source at all -> unit-safe rewrite of the delta
        numbers only (never a >50%-inconsistent token count)."""
        real = self._real_closed_5m(sym, now_ms)
        if real is None:
            out = dict(payload)
            out["vol_base"] = self._unit_safe_tokens(
                float(payload.get("vol_base") or 0.0),
                float(payload.get("vol_usd") or 0.0),
                float(payload.get("price") or 0.0))
            return out
        if float(real["ratio"]) < float(need_ratio):
            return None
        out = dict(payload)
        out.update({"vol_base": real["vol_base"], "vol_usd": real["vol_usd"],
                    "quiet_base": real["quiet_base"],
                    "quiet_usd": real["quiet_usd"],
                    "ratio": real["ratio"], "ratio_5m": real["ratio"],
                    "bar_ms": real["bar_ms"]})
        return out

    # ── 5m arm: bulk deltas → observe_5m → labels + bursts ─────────────
    def _buy_sell_split_for(self, sym: str, now_ms: int) -> tuple[float, float]:
        """Buy/sell token split of the just-closed 5m window (for confirm cards)."""
        deals_fn = self._deals_fn_for(sym)
        if deals_fn is None:
            return 0.0, 0.0
        try:
            split = buy_sell_split(deals_fn(sym) or (),
                                   since_ms=int(now_ms) - 5 * 60_000,
                                   until_ms=int(now_ms))
            return split["buy_tokens"], split["sell_tokens"]
        except Exception:
            return 0.0, 0.0

    def _alignment_of(self, sym: str, now_ms: int) -> tuple[float, bool | None]:
        """Net-buy fraction from the recent deals + depth alignment.

        Returns ``(net_side, depth_ok)`` where ``net_side`` is the 5-minute
        buy-vs-sell imbalance (0.0 when no deals are available) and
        ``depth_ok`` is True/False when a depth source is wired, else None
        (honest absence — the check is skipped, never fabricated).
        """
        net_side = 0.0
        deals_fn = self._deals_fn_for(sym)
        if deals_fn is not None:
            try:
                split = buy_sell_split(deals_fn(sym) or (),
                                       since_ms=int(now_ms) - 5 * 60_000)
                net_side = float(split.get("net_side") or 0.0)
            except Exception:
                net_side = 0.0
        depth_ok: bool | None = None
        depth_fn = self._depth_fn
        if depth_fn is not None:
            try:
                depth = depth_fn(sym) or {}
                bid_usd = sum(float(v or 0.0) for _, v in (depth.get("bids") or ())) \
                    if isinstance(depth, Mapping) else 0.0
                ask_usd = sum(float(v or 0.0) for _, v in (depth.get("asks") or ())) \
                    if isinstance(depth, Mapping) else 0.0
                if bid_usd > 0 or ask_usd > 0:
                    depth_ok = bid_usd >= ask_usd
            except Exception:
                depth_ok = None
        return net_side, depth_ok

    def _scan_5m(self, now_ms: int) -> None:
        from data.ourbit_spot import (
            _LOW_CREDIBILITY_SPOT_BASES, is_pure_crypto_spot_asset)

        # Owner 2026-12-18: meme/tap-to-earn/collapsed/leveraged tokens must
        # never reach the SPOT channel.  The shared purity gate only knows the
        # explicit lists — it misses most meme tokens.  Add the low-credibility
        # set + meme/fan plates outright (the innovation zone keeps its
        # own unified gate and does NOT inherit this stricter check).
        # Owner 2026-12-26: "assess" plate token REMOVED -- the assessment
        # plate was silently choking spot (and VSM) ignition candidates.
        _junk_plates = ("meme", "fan_token", "fan-token", "fantoken",
                      "tap_to_earn", "tappable", "airdrop")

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
                    base = sym[:-4] if sym.endswith("USDT") else sym
                    plates = row.get("concept_plate") or row.get("conceptPlate") or ()
                    if not isinstance(plates, (list, tuple)):
                        plates = (plates,)
                    plates = [str(p).strip().lower() for p in plates if str(p).strip()]
                    # VIP bypass: owner's VIP list is authoritative even for
                    # low-cred plates/memes (owner 2026-12-31 STRK case)
                    is_vip_base = False
                    try:
                        from smart_money.owner_laws import load_vip_bases as _lvb
                        is_vip_base = base in _lvb(self._kv_get)  # type: ignore
                    except Exception:
                        is_vip_base = False
                    if not is_vip_base and base in _LOW_CREDIBILITY_SPOT_BASES:
                        continue
                    if not is_vip_base and any(any(tok in pl for tok in _junk_plates) for pl in plates):
                        continue
                    if not is_pure_crypto_spot_asset(
                            base,
                            concept_plate=plates,
                            etf=bool(row.get("etf")),
                            buy_fee_rate=float(row.get("buy_fee_rate") or 0.0),
                            # Owner 2026-12-24: VSM scans all; VIP bypasses
                            # megacap filter on every lane (VIP BTC/ETH must
                            # still ignite on SPOT lane for VIP-spot).
                            exclude_megacaps=(lane != "VSM" and not is_vip_base)):
                        continue
                    vol24 = _row_token_24h(row)
                    usd24 = _row_usd_24h(row, float(vol24))
                    if vol24 <= 0:
                        continue
                    # Owner 2026-12-24 selection law (SPOT lane): symbols
                    # enter with >= $500k 24h traded USD, NO upper cap.
                    if lane == "SPOT" and usd24 < 500_000.0:
                        continue
                    price = self._row_price(row)
                    prev_key = f"{lane}|{sym}"
                    prev = self._prev.get(prev_key)
                    self._prev[prev_key] = {
                        "vol24": vol24, "usd24": usd24, "lane": lane}
                    self._prev_lane[sym] = lane
                    if prev is None:
                        continue
                    d_vol = vol24 - float(prev["vol24"])
                    d_usd = usd24 - float(prev["usd24"])
                    if d_vol <= 0 or d_usd < 0:
                        continue
                    payload = self.registry.observe_5m(
                        sym, base_vol=d_vol, usd_vol=d_usd, ts_ms=now_ms,
                        price_usd=price)
                    if not payload:
                        continue
                    # Owner 2026-12-25 audit: the rolling-24h DELTA is only
                    # the trigger -- the card must print the previous
                    # COMPLETED candle's real numbers, and only if that
                    # candle still passes (token counts kline-true).
                    need = (self.registry.bypass_ratio
                            if payload.get("bypass") else self.registry.label_ratio)
                    verified = self._verify_real_candle(
                        sym, payload, now_ms, need_ratio=float(need))
                    if verified is None:
                        # A rejected FRESH label never reaches a card; an
                        # already-running burst keeps its 1m scans (a later
                        # quiet candle does not cancel monitoring).
                        if not payload.get("burst_active"):
                            self.registry.suppress_label(sym)
                        continue
                    payload = verified
                    self.registry.update_label_payload(
                        sym, {k: payload[k] for k in
                              ("vol_base", "vol_usd", "quiet_base",
                               "quiet_usd", "ratio", "bar_ms")
                              if k in payload},
                        starter_vol=(float(payload.get("vol_base") or 0.0)
                                     or None)
                        if not payload.get("burst_active") else None)
                    if payload.get("burst_active"):
                        # One unique code per symbol per window: the burst
                        # already carries the label.  An open burst only
                        # confirms at the 5m level when the refresh candle
                        # is itself ≥3× quiet (owner 2026-12-24 direct-
                        # confirm law); anything else keeps the 1-minute
                        # scans running — no re-label, no new id.
                        if (float(payload.get("ratio") or 0.0)
                                >= self.registry.bypass_ratio):
                            self._confirm_at_5m(sym, payload, lane=lane)
                        continue
                    if payload.get("bypass"):
                        # Owner 2026-12-24 (clarified): closed 5m candle ≥3×
                        # quiet completed volume → confirm the card DIRECTLY,
                        # volume-only — no 60 one-minute scans, no label
                        # card, no net-side/depth condition.
                        confirm = dict(payload)
                        confirm["kind"] = "5m"
                        confirm["base_1m"] = 0.0
                        confirm["usd_1m"] = 0.0
                        buy_t, sell_t = self._buy_sell_split_for(sym, now_ms)
                        confirm["buy_tokens"] = float(buy_t or 0.0)
                        confirm["sell_tokens"] = float(sell_t or 0.0)
                        self._confirm(sym, confirm, lane=lane)
                        continue
                    _st = self.registry._states.get(_norm_sym(sym))
                    if _st is not None and payload.get("ratio") is not None:
                        _st.last_ratio = float(payload["ratio"])
                    self._on_label(sym, payload, lane=lane)
                except (TypeError, ValueError):
                    continue

    # ── chart-first publishing (owner 2026-12-23) ──────────────────────
    def _make_chart(self, sym: str, *, live_price: float = 0.0,
                    direction: str = "LONG") -> bytes | None:
        """ALBROX chart for the card (review/label/confirm).

        Owner 2026-12-25: the agreed chart is the ALBROX pipeline
        (patterns / trendlines / zones via ``vsm_albrox`` + the canonical
        VIVA renderer) -- the plain-candle logger chart the parallel
        session shipped is RETIRED here.  Any ALBROX failure returns
        ``None`` (text-only card) -- never a non-ALBROX chart.
        """
        fn = self._klines_fn_for(sym)
        if fn is None:
            return None
        try:
            self._fetch_limiter()
            rows = fn(sym, "5m", 60) or ()
        except Exception as exc:
            self._log(f"volume-ignite chart[{sym}] failed: {exc}")
            return None
        bars = []
        for r in rows:
            try:
                ts = int(r.get("open_time_ms") or r.get("ts_ms") or r.get("ts") or 0)
                if ts <= 0:
                    continue
                o = float(r.get("open") or 0.0)
                h = float(r.get("high") or 0.0)
                l = float(r.get("low") or 0.0)
                c = float(r.get("close") or 0.0)
                if min(o, h, l, c) <= 0:
                    continue
                bars.append({
                    "open_time_ms": ts,
                    "close_time_ms": int(r.get("close_time_ms") or ts + 300_000 - 1),
                    "open": o, "high": h, "low": l, "close": c,
                })
            except Exception:
                continue
        if len(bars) < 12:
            return None
        entry = float(live_price or 0.0) or float(bars[-1]["close"] or 0.0)
        if entry <= 0:
            return None
        sym_n = str(sym or "").upper()
        base = sym_n[:-4] if sym_n.endswith("USDT") else sym_n

        def _loader(symbol, interval="5m", limit=60, **_kw):
            try:
                return fn(symbol, interval, limit)
            except TypeError:
                return fn(str(symbol), str(interval), int(limit))

        try:
            from smart_money.vsm_albrox import (
                build_albrox_plan, render_albrox_chart)
            # Owner spot horizon law (2026-12-29): spot (regular + VIP)
            # plans pick ONLY mid/long timeframes -- no short-term TFs.
            _lane_u = str(self._lane_of(sym_n) or "").upper()
            _pick = ("4h", "1d") if _lane_u == "SPOT" else None
            built = build_albrox_plan(
                {"base": base, "symbol": sym_n,
                 "direction": str(direction or "LONG").upper(),
                 "price": entry},
                klines_loader=_loader, pick_tfs=_pick)
            if not built:
                return None
            plan, bundle = built
            return render_albrox_chart(plan, bundle, code=sym_n,
                                       live_price=entry)
        except Exception:
            return None

    def _publish_card(self, sym: str, text: str, lane: str, *,
                      live_price: float = 0.0,
                      caption: str | None = None) -> int:
        """Chart as ROOT message; the text card replies under it.

        Falls back to text-only on any failure — a chart must never lose a
        card.  Returns the text card id (the engine's normal contract).
        """
        if self._floor_locked(sym):
            self._log(f"volume-ignite floor-lock withheld[{sym}]")
            return 0
        title = caption or f"📈 <b>حجم تکمیل‌شده</b> · {sym}"
        png = None
        if self._chart_publish is not None:
            try:
                direction = "LONG"
                if str(lane or "").upper() == "VSM":
                    _b, _s = self._buy_sell_split_for(
                        sym, int(self._now() * 1000))
                    if float(_s or 0.0) > float(_b or 0.0):
                        direction = "SHORT"
                png = self._make_chart(sym, live_price=live_price,
                                       direction=direction)
            except Exception:
                png = None
        if png:
            try:
                published = self._chart_publish(png, title, text, lane)
                chart_id, text_id = (
                    (int(published[0] or 0), int(published[1] or 0))
                    if isinstance(published, (list, tuple)) else (0, 0))
                if chart_id > 0 or text_id > 0:
                    self.registry.set_label_chart_id(sym, int(chart_id))
                    self.registry.set_label_msg_id(sym, int(text_id or chart_id))
                    return int(text_id or chart_id)
            except Exception:
                pass
        return int(self._publish(text, lane) or 0) if self._publish else 0

    def _on_label(self, sym: str, payload: dict[str, Any], *, lane: str) -> None:
        """Arm the 60-minute 1m watch SILENTLY (owner 2026-12-25).

        The label/watch warning must NEVER reach the channel -- only a
        confirmation publishes, and then only the full owner card.  The
        burst baselines are still snapshotted so the 1m scans run exactly
        as before; the unique code is still minted in the registry and
        carried by the eventual confirmation card.
        """
        self._burst_lane[sym] = lane
        if self._klines_fn_for(sym) is not None:
            quiet_1m = self._snapshot_1m(sym)
            if quiet_1m > 0:
                self.registry.snapshot_burst_baselines(sym, quiet_1m=quiet_1m)
        self._log(f"volume-ignite label[{sym}] lane={lane} "
                  f"ratio={float(payload.get('ratio') or 0.0):.1f} "
                  f"burst armed (channel-silent)")

    def _confirm_at_5m(self, sym: str, payload: dict[str, Any], *, lane: str) -> None:
        """5m-level confirmation for an ALREADY-labeled symbol — no new
        label, no new code; confirms the burst and publishes the card."""
        if self.registry.mark_burst_confirmed_5m(sym, ts_ms=int(payload.get("bar_ms") or 0)):
            confirm_payload = dict(payload)
            confirm_payload["kind"] = "5m"
            confirm_payload["base_1m"] = 0.0
            confirm_payload["usd_1m"] = 0.0
            self._confirm(sym, confirm_payload, lane=lane)

    def _confirm(self, sym: str, payload: dict[str, Any], *, lane: str) -> None:
        """Publish the confirmation -- the ONLY ignite card the channel
        ever sees (owner 2026-12-25: no label/watch card, no review card).

        VSM/SPOT confirmations render the owner's FULL card (the exact
        format reference: completed volume -> executed flow -> depth ->
        market quality -> ALBROX structure -> entry tools -> reasons ->
        money block) built from real lane data.  There is NO legacy
        compact fallback for VSM/SPOT (owner 2026-12-26): an unbuilt
        full card withholds the confirmation entirely.
        """
        # Delete any stale live label message -- labels are channel-silent
        # now, so this is normally a no-op kept for migrated state.
        try:
            st = self.registry._states.get(_norm_sym(sym))  # noqa: SLF001
            old_id = int(st.label_msg_id) if st is not None else 0
            old_chart_id = int(st.label_chart_id) if st is not None else 0
        except Exception:
            old_id = 0
            old_chart_id = 0
        if self._delete is not None:
            for doomed in (old_chart_id, old_id):
                if int(doomed or 0) > 0:
                    try:
                        self._delete(int(doomed), lane)
                    except Exception as exc:
                        self._log(f"volume-ignite delete[{sym}] failed: {exc}")
        if self._publish is None:
            return
        lane_u = str(lane or "").upper()
        if lane_u == "INNOV":
            # Owner 2026-12-25: the Innovation channel belongs SOLELY to
            # the Ourbit Innovation Zone worker and its ULTRA HIGH RISK
            # card.  The ignite engine must never publish there (its
            # compact confirm card was never authorized for that channel).
            self._log(f"volume-ignite confirm[{sym}] lane=INNOV suppressed "
                      f"(innovation channel = Zone worker only)")
            return
        _base = _norm_sym(sym)
        _base = _base[:-4] if _base.endswith("USDT") else _base
        # Owner VIP lane (2026-12-29): VIP symbols publish on the VIP
        # lane (dedicated channel when configured, else the normal
        # channel with the VIP header label) and tag the position.
        _is_vip = bool(lane_u in ("VSM", "SPOT") and self._is_vip_sym(sym))
        _pub_lane = f"VIP_{lane_u}" if _is_vip else lane
        if _is_vip:
            payload = dict(payload)
            payload["vip"] = True
        if not str(payload.get("label_code") or "").strip():
            # Unique-ID law (2026-12-29): never publish or track a
            # confirmation without its minted public ID -- no invented
            # fallback IDs (the cross-link source).
            self._log(f"volume-ignite confirm[{sym}] lane={lane_u} "
                      f"WITHHELD missing-public-id")
            return
        if lane_u == "SPOT" and self._spot_code_fn is not None:
            # Spot confirmations carry the P-series code (owner format
            # law); the registry-minted burst code is futures-series.
            try:
                _sc = str(self._spot_code_fn() or "").strip()
                if _sc:
                    payload = dict(payload)
                    payload["label_code"] = _sc
            except Exception:
                pass
        if lane_u in ("VSM", "SPOT") and self._active_fn is not None:
            try:
                _is_active = bool(self._active_fn(_base, lane_u))
            except Exception:
                _is_active = False
            if _is_active:
                self._log(f"volume-ignite confirm[{sym}] lane={lane_u} "
                          f"suppressed (position already active)")
                return
        # Quality gate (owner 2026-12-27): loss-streak pause per symbol
        # (both lanes; closes from both lanes feed the streak).  The
        # payout-structure check lives at plan construction in
        # _confirm_full_vsm / flow_engine._publish.  Fail-open.
        try:
            from smart_money.quality_gate import pause_active as _q_pause

            if _q_pause(str(sym)):
                self._log(f"volume-ignite confirm[{sym}] lane={lane_u} "
                          f"WITHHELD quality-gate loss-streak-pause")
                return
        except Exception:
            pass
        full = None
        try:
            if lane_u == "VSM":
                full = self._confirm_full_vsm(sym, payload)
            elif lane_u == "SPOT":
                full = self._confirm_full_spot(sym, payload)
        except _VolumeWithheld as exc:
            # Owner 2026-12-26: missing REAL volume evidence withholds
            # the confirmation COMPLETELY (no legacy fallback card).
            self._log(f"volume-ignite confirm[{sym}] lane={lane_u} "
                      f"WITHHELD missing-volume-data: {exc}")
            return
        except Exception as exc:
            self._log(f"volume-ignite full-card[{sym}] failed: "
                      f"{type(exc).__name__}: {str(exc)[:120]}")
            full = None
        if full is not None:
            text, png, meta = full
            msg_id, chart_id = self._publish_full(
                sym, text, _pub_lane, png,
                title=f"📈 <b>{sym}</b> · تایید حجم تکمیل‌شده")
            try:
                if int(msg_id or 0) > 0:
                    self.registry.set_label_msg_id(sym, int(msg_id))
            except Exception:
                pass
            if self._track_fn is not None and int(msg_id or 0) > 0:
                try:
                    _m = dict(meta or {})
                    _m.update({
                        "text": text,
                        "vip": _is_vip,
                        "lane": lane_u, "base": _base, "symbol": sym,
                        "code": str(payload.get("label_code") or ""),
                        "msg_id": int(msg_id),
                        "chart_id": int(chart_id or 0),
                        "now_ms": int(payload.get("bar_ms")
                                      or int(self._now() * 1000)),
                    })
                    self._track_fn(_m)
                except Exception as exc:
                    self._log(f"volume-ignite track[{sym}] failed: {exc}")
            return
        if lane_u in ("VSM", "SPOT"):
            # Owner 2026-12-26 (TRXUSDT/AAVEUSDT compact-card leak): the
            # legacy compact confirm ("✅ تایید ورود فوری" + registry-%
            # targets, no net/depth/money/ALBROX) VIOLATES the full-card
            # law.  An unbuilt full card WITHHOLDS the confirmation --
            # the legacy fallback must never publish for VSM/SPOT.
            self._log(f"volume-ignite confirm[{sym}] lane={lane_u} "
                      f"WITHHELD full-card-unbuilt (no legacy fallback)")
            return
        # Legacy fallback -- a confirmation must never be lost.
        text = self._format_confirm(sym, payload, lane=lane,
                                    registry=self.registry)
        msg_id = self._publish_card(
            sym, text, lane,
            live_price=float(payload.get("price") or 0.0),
            caption=f"📈 <b>تایید ورود فوری</b> · {sym}")
        try:
            if int(msg_id or 0) > 0:
                self.registry.set_label_msg_id(sym, int(msg_id))
        except Exception:
            pass
        if self._track_fn is not None and int(msg_id or 0) > 0:
            try:
                _px = float(payload.get("price") or 0.0)
                _ratio = max(float(payload.get("ratio_5m") or 0.0),
                             float(payload.get("ratio") or 0.0),
                             float(payload.get("ratio_1m") or 0.0))
                _dir = "LONG"
                if lane_u == "VSM":
                    _b = float(payload.get("buy_tokens") or 0.0)
                    _s = float(payload.get("sell_tokens") or 0.0)
                    _dir = "SHORT" if _s > _b else "LONG"
                _tps = [0.0, 0.0, 0.0]
                try:
                    for _i, (_pct, _w) in enumerate(
                            self.registry.targets(_ratio)[:3]):
                        _tps[_i] = self.registry.target_price(_px, _pct)
                except Exception:
                    _tps = [0.0, 0.0, 0.0]
                self._track_fn({
                    "lane": lane_u, "base": _base, "symbol": sym,
                    "code": str(payload.get("label_code") or ""),
                    "msg_id": int(msg_id), "direction": _dir,
                    "entry": _px,
                    "sl": (_px * 0.97 if _dir == "LONG" else _px * 1.03),
                    "tp1": _tps[0], "tp2": _tps[1], "tp3": _tps[2],
                    "now_ms": int(payload.get("bar_ms")
                                  or int(self._now() * 1000)),
                })
            except Exception as exc:
                self._log(f"volume-ignite track[{sym}] failed: {exc}")

    # ── full owner-card confirmations (owner 2026-12-25) ──────────────────
    def _lane_bars(self, sym: str, *, interval: str = "5m",
                   limit: int = 120) -> list[dict[str, Any]]:
        """Normalized lane bars for card building (real venue rows only)."""
        fn = self._klines_fn_for(sym)
        if fn is None:
            return []
        try:
            self._fetch_limiter()
            rows = fn(sym, interval, limit) or ()
        except Exception as exc:
            self._log(f"volume-ignite lane-bars[{sym}] failed: {exc}")
            return []
        step = 60_000 if str(interval) == "1m" else 300_000
        bars: list[dict[str, Any]] = []
        for r in rows:
            try:
                o = float(r.get("open") or 0.0)
                h = float(r.get("high") or 0.0)
                low = float(r.get("low") or 0.0)
                c = float(r.get("close") or 0.0)
                if min(o, h, low, c) <= 0:
                    continue
                ts = int(r.get("open_time_ms") or r.get("ts_ms")
                         or r.get("ts") or r.get("time_ms") or 0)
                bars.append({
                    "open_time_ms": ts,
                    "close_time_ms": int(r.get("close_time_ms")
                                        or (ts + step - 1)),
                    "open": o, "high": h, "low": low, "close": c,
                    "volume_base": float(r.get("volume_base")
                                        or r.get("vol_base")
                                        or r.get("volume") or 0.0),
                    "volume_quote": float(r.get("volume_quote")
                                         or r.get("vol_usd")
                                         or r.get("turnover")
                                         or r.get("quote_volume") or 0.0),
                    # Owner 2026-12-26: PRESERVE the taker split when the
                    # source rows carry it -- dropping it forced every
                    # ignite card onto the network supplement (blank net
                    # whenever the fallback venue was unreachable).
                    "taker_buy_quote": float(r.get("taker_buy_quote") or 0.0),
                })
            except Exception:
                continue
        return bars

    def _klines_loader(self, sym: str):
        fn = self._klines_fn_for(sym)
        if fn is None:
            return None

        def _loader(symbol, interval="5m", limit=60, **_kw):
            try:
                return fn(symbol, interval, limit)
            except TypeError:
                return fn(str(symbol), str(interval), int(limit))

        return _loader

    def _cached_futures_ticker(self, sym: str) -> dict[str, Any]:
        """Best-effort cached Ourbit futures ticker row (funding/OI/24h)."""
        try:
            from data.ourbit import get_ourbit_tickers
            for r in get_ourbit_tickers(use_cache=True) or ():
                if str(r.get("symbol") or "").upper() == str(sym).upper():
                    return {
                        "price": float(r.get("last_price") or 0.0),
                        "quote_volume": float(r.get("turnover24h") or 0.0),
                        "rate_24h": float(r.get("price_change_24h") or 0.0) / 100.0,
                        "funding_rate": float(r.get("funding_rate") or 0.0),
                        "open_interest_usd": float(r.get("open_interest") or 0.0),
                        "spread_pct": float(r.get("spread_pct") or 0.0),
                    }
        except Exception:
            pass
        return {}

    def _publish_full(self, sym: str, text: str, lane: str,
                      png: bytes | None, *, title: str) -> tuple[int, int]:
        """Chart ROOT + full text card reply; text-only on any failure.

        Returns ``(text_msg_id, chart_msg_id)`` -- BOTH real ids from
        THIS publish call, so the track binding (code <-> messages)
        can never drift to another symbol's card (owner unique-ID
        law 2026-12-29).  Text-only fallback reports chart_id 0.
        """
        if png and self._chart_publish is not None:
            try:
                published = self._chart_publish(png, title, text, lane)
                chart_id, text_id = (
                    (int(published[0] or 0), int(published[1] or 0))
                    if isinstance(published, (list, tuple)) else (0, 0))
                if chart_id > 0 or text_id > 0:
                    self.registry.set_label_chart_id(sym, int(chart_id))
                    self.registry.set_label_msg_id(sym, int(text_id or chart_id))
                    return int(text_id or chart_id), int(chart_id)
            except Exception as exc:
                self._log(f"volume-ignite chart publish[{sym}] failed: {exc}")
        text_id = int(self._publish(text, lane) or 0) if self._publish else 0
        return text_id, 0

    def _confirm_full_vsm(self, sym: str, payload: dict[str, Any]):
        """Full VSM owner card for an ignite confirmation (real metrics)."""
        from smart_money import flow_engine as fe
        base = sym[:-4] if sym.endswith("USDT") else sym
        price = self._resolve_live_price(sym, float(payload.get("price") or 0.0))
        bars = self._lane_bars(sym, interval="5m", limit=120)
        if len(bars) < 12 or price <= 0:
            return None
        buy_tok = float(payload.get("buy_tokens") or 0.0)
        sell_tok = float(payload.get("sell_tokens") or 0.0)
        buy_tok, sell_tok = self._unit_safe_split(
            buy_tok, sell_tok, float(payload.get("usd_1m") or 0.0), price)
        direction = None
        if buy_tok > 0 or sell_tok > 0:
            direction = "LONG" if buy_tok >= sell_tok else "SHORT"
        # Real futures depth from the credible-exchange fallback chain
        # (Ourbit futures carries no book).
        _depth_book: dict[str, Any] = {}
        try:
            _depth_book = fe.fetch_flow_depth(sym) or {}
        except Exception:
            _depth_book = {}
        sig = fe.build_ignite_flow_signal(
            base, bars, direction=direction, price=price,
            now_ms=int(self._now() * 1000),
            ticker_row=self._cached_futures_ticker(sym), payload=payload,
            depth=_depth_book)
        # Owner 2026-12-26 REAL volume-trading confirmation law: the
        # split/CVD/depth evidence must exist and side with the
        # direction, else the confirmation is WITHHELD (no card at all).
        if direction is not None:
            _ok, _why = fe.volume_confirmation_evidence(
                sig, direction=direction)
            if not _ok:
                raise _VolumeWithheld(_why)
        plan = bundle = None
        _q_reason = ""
        try:
            from smart_money.vsm_albrox import (
                AlbroxWithheld, build_albrox_plan, plan_mm)
            loader = self._klines_loader(sym)
            if loader is not None:
                built = build_albrox_plan(sig, klines_loader=loader)
                if built is not None:
                    plan, bundle = built
                    sig["mm"] = plan_mm(plan)
                    _q_reason = str(sig["mm"].get("quality_reject") or "")
                    sig["albrox"] = {
                        k: plan[k] for k in (
                            "base", "symbol", "direction", "entry", "e2",
                            "stop", "sl_info", "ladder", "tp_sources",
                            "render_zones", "tf", "style", "risk",
                            # Owner 2026-12-28: frozen tool anchors +
                            # legality evidence ride into the snapshot.
                            "tool", "trend", "candle", "veto", "zone")
                        if k in plan}
        except AlbroxWithheld:
            # Frames loaded but no legal structure (owner 2026-12-28):
            # withhold via the quality gate below -- never the ungated
            # legacy mm (the stop-out surge path).
            _q_reason = "NO_STRUCTURE"
            plan = None
        except Exception as exc:
            self._log(f"volume-ignite albrox plan[{sym}] failed: {exc}")
            plan = None
        # Quality gate (owner 2026-12-27, softened same-day): payout
        # structure cannot pay for the stop (rr_tp1 < 0.55 or
        # leg-weighted EV < 0.85R) -> withhold the confirmation
        # COMPLETELY (same semantics as the missing-volume withhold
        # above; raised OUTSIDE the plan try so it is not swallowed
        # as a plan failure).
        if _q_reason:
            raise _VolumeWithheld(f"quality-gate {_q_reason}")
        # Direct payout recheck on the final mm (owner 2026-12-28):
        # RR~0.4 ignite cards reached the channel -- make the gate
        # independent of quality_reject plumbing on this lane too.
        try:
            from smart_money.vsm_albrox import mm_payout_reject

            _extra_q = mm_payout_reject(sig.get("mm") or {})
        except Exception:
            _extra_q = ""
        if _extra_q:
            raise _VolumeWithheld(f"quality-gate {_extra_q}")
        try:
            from smart_money.golden import golden_from_flow_metrics
            gsig = golden_from_flow_metrics(
                vol_ratio=float(sig.get("vol_ratio") or 0.0),
                buy_share=float(sig.get("buy_share_15m") or 0.0),
                cvd_1h_usd=float(sig.get("cvd_1h_usd") or 0.0),
                vol_24h_usd=float(sig.get("vol_24h_usd") or 1.0),
                price_impulse_pct=float(sig.get("bar_ret_pct") or 0.0))
            sig["golden"] = bool(gsig.get("is_golden"))
            sig["golden_score"] = float(gsig.get("score") or 0.0)
        except Exception:
            sig["golden"] = False
        code = str(payload.get("label_code") or "")
        if payload.get("vip"):
            sig["vip"] = True
        text = fe.format_flow_signal_card_fa(sig, code=code)
        png = None
        if plan is not None:
            try:
                from smart_money.vsm_albrox import render_albrox_chart
                png = render_albrox_chart(plan, bundle, code=code,
                                          live_price=price)
            except Exception:
                png = None
            if not png:
                # Owner 2026-12-28: retry once on a freshly loaded
                # bundle before sending chartless (same lane law as
                # flow_engine._publish).
                try:
                    from smart_money.vsm_albrox import (
                        load_albrox_frames, render_albrox_chart)
                    bundle2 = load_albrox_frames(
                        sym, klines_loader=loader)
                    if bundle2 is not None:
                        png = render_albrox_chart(
                            plan, bundle2, code=code, live_price=price)
                except Exception:
                    png = None
            if not png:
                self._log(f"ignite_chart_missing[{sym}] tf={plan.get('tf')}")
        _mm = dict(sig.get("mm") or {})
        meta = {
            "direction": str(sig.get("direction") or "LONG"),
            "entry": float(_mm.get("entry") or price),
            "sl": float(_mm.get("sl") or 0.0),
            "tp1": float(_mm.get("tp1") or 0.0),
            "tp2": float(_mm.get("tp2") or 0.0),
            "tp3": float(_mm.get("tp3") or 0.0),
            "e2": float(_mm.get("entry2") or 0.0),
            "zone_resistance": float(sig.get("zone_resistance") or 0.0),
            "zone_support": float(sig.get("zone_support") or 0.0),
            "zone_top": float(sig.get("zone_top") or 0.0),
            "zone_bottom": float(sig.get("zone_bottom") or 0.0),
            "albrox": dict(sig.get("albrox") or {}),
            # Quality-round instrumentation (owner 2026-12-27): entry-time
            # features ride along into the OPEN outcome row.
            "vol_24h_usd": float(sig.get("vol_24h_usd") or 0.0),
            "executed_buy_15m_usd": float(
                sig.get("executed_buy_15m_usd") or 0.0),
            "executed_sell_15m_usd": float(
                sig.get("executed_sell_15m_usd") or 0.0),
            "buy_usd_5m": float(sig.get("buy_usd_5m") or 0.0),
            "sell_usd_5m": float(sig.get("sell_usd_5m") or 0.0),
            "cvd_1h_usd": float(sig.get("cvd_1h_usd") or 0.0),
            "vol_ratio": float(sig.get("vol_ratio") or 0.0),
            "bid_5pct_usd": float(sig.get("bid_5pct_usd") or 0.0),
            "ask_5pct_usd": float(sig.get("ask_5pct_usd") or 0.0),
            "rr_tp1": float(_mm.get("rr_tp1") or 0.0),
            "ev_r": float(_mm.get("ev_r") or 0.0),
            "tf": str((sig.get("albrox") or {}).get("tf")
                      or _mm.get("albrox_tf") or ""),
            # Legality evidence (owner 2026-12-28) from plan_mm flat keys.
            "trend_state": str(_mm.get("trend_state") or ""),
            "candle_last_dir": str(_mm.get("candle_last_dir") or ""),
            "candle_engulfing": float(_mm.get("candle_engulfing") or 0.0),
            "candle_opp_engulfing": float(
                _mm.get("candle_opp_engulfing") or 0.0),
            "candle_pin_bar": float(_mm.get("candle_pin_bar") or 0.0),
            "candle_doji": float(_mm.get("candle_doji") or 0.0),
            "candle_compressed": float(_mm.get("candle_compressed") or 0.0),
            "candle_body_atr": float(_mm.get("candle_body_atr") or 0.0),
            "leverage": int(_mm.get("leverage") or 0),
            "margin_usd": float(_mm.get("margin_usd") or 0.0),
        }
        return text, png, meta

    def _confirm_full_spot(self, sym: str, payload: dict[str, Any]):
        """Full VSMS owner card for a spot ignite confirmation (real metrics)."""
        from smart_money.spot_hunter import (
            SpotHunterSignal, format_spot_hunter_card_fa,
            _compute_spot_levels)
        base = sym[:-4] if sym.endswith("USDT") else sym
        price = self._resolve_live_price(sym, float(payload.get("price") or 0.0))
        bars = self._lane_bars(sym, interval="5m", limit=120)
        if len(bars) < 12 or price <= 0:
            return None
        recent = bars[-24:]
        recent_low = min(float(b["low"]) for b in recent)
        e_lo, e_hi, inv, targets = _compute_spot_levels(
            price, recent_low, float(bars[-1]["low"]))
        vol_2h = sum(float(b.get("volume_quote") or 0.0) for b in recent)
        base_vol_2h = sum(float(b.get("volume_base") or 0.0) for b in recent)
        zone_kind, zconf, zsup, zres = "ACCUMULATION", 0.0, 0.0, 0.0
        accz = distz = 0.0
        try:
            from smart_money.zone_module import detect_zones
            z = detect_zones(bars, price=price, direction="LONG")
            zone_kind = str(z.get("kind") or zone_kind)
            zconf = float(z.get("confidence") or 0.0)
            zsup = float(z.get("support") or 0.0)
            zres = float(z.get("resistance") or 0.0)
            accz = float(z.get("accumulation_zone") or 0.0)
            distz = float(z.get("distribution_zone") or 0.0)
        except Exception:
            pass
        hi24 = max(float(b["high"]) for b in recent)
        prior_range = ((hi24 - recent_low) / recent_low * 100.0
                       if recent_low > 0 else 0.0)
        dist_low = ((price - recent_low) / recent_low * 100.0
                    if recent_low > 0 else 0.0)
        last = bars[-1]
        _rng = float(last["high"]) - float(last["low"])
        upper_wick = (float(last["high"])
                      - max(float(last["open"]), float(last["close"]))) / _rng \
            if _rng > 0 else 0.0
        bar_ret = ((float(last["close"]) - float(last["open"]))
                   / float(last["open"]) * 100.0
                   if float(last["open"]) > 0 else 0.0)
        persistent = 0
        _priors = [float(b.get("volume_quote") or 0.0) for b in bars[:-1][-24:]
                   if float(b.get("volume_quote") or 0.0) > 0]
        if _priors:
            _med = sorted(_priors)[len(_priors) // 2]
            for b in reversed(bars):
                if float(b.get("volume_quote") or 0.0) > 1.5 * _med:
                    persistent += 1
                else:
                    break
        # Buy side: real 1h pure net (spot chain) else the payload split.
        buy_tok, sell_tok = self._unit_safe_split(
            float(payload.get("buy_tokens") or 0.0),
            float(payload.get("sell_tokens") or 0.0),
            float(payload.get("usd_1m") or 0.0), price)
        buy_share, taker_2h = 0.5, 0.0
        net = None
        try:
            from smart_money.completed_volume import buy_sell_net
            net = buy_sell_net(sym, interval="1h", futures=False)
        except Exception:
            net = None
        if net and (float(net.get("buy_usd") or 0.0)
                    + float(net.get("sell_usd") or 0.0)) > 0:
            buy_share = float(net.get("buy_share") or 0.5)
            taker_2h = float(net.get("buy_usd") or 0.0)
        elif buy_tok > 0 or sell_tok > 0:
            buy_share = buy_tok / max(buy_tok + sell_tok, 1e-12)
            taker_2h = buy_tok * price
        if taker_2h <= 0 and vol_2h > 0 and 0 < buy_share < 1:
            taker_2h = vol_2h * buy_share
        ratio = max(float(payload.get("ratio_5m") or 0.0),
                    float(payload.get("ratio") or 0.0),
                    float(payload.get("ratio_1m") or 0.0))
        try:
            _tier, _total, golden = self.registry._tier_for(ratio)
        except Exception:
            golden = ratio >= 7.0
        score = 82 if golden else (68 if ratio >= 3.0 else 60)
        grade = "A+" if score >= 82 else ("A" if score >= 68 else "B")
        # Real spot book depth (best effort -- honest zero otherwise).
        bid2, spread = 0.0, 0.0
        try:
            from data.ourbit_spot import get_ourbit_spot_depth
            book = get_ourbit_spot_depth(sym) or {}
            _bids = book.get("bids") or []
            _asks = book.get("asks") or []
            if _bids and _asks:
                bid2 = sum(float(p) * float(q) for p, q in _bids
                           if float(p) >= price * 0.98)
                _bb = max(float(p) for p, _q in _bids)
                _ba = min(float(p) for p, _q in _asks)
                _mid = (_bb + _ba) / 2.0
                if _mid > 0:
                    spread = (_ba - _bb) / _mid * 100.0
        except Exception:
            bid2, spread = 0.0, 0.0
        if bid2 <= 0 and self._depth_fn is not None:
            try:
                _fb = self._depth_fn(sym) or {}
                _fb_bids = _fb.get("bids") or []
                if _fb_bids:
                    bid2 = sum(float(p) * float(q) for p, q in _fb_bids
                               if float(p) >= price * 0.98)
            except Exception:
                pass
        # Owner 2026-12-26 REAL volume confirmation (spot leg): a real
        # net split siding with the long context AND a readable book
        # must exist, else WITHHOLD (never an Albrox-only card).
        _gross = (float(net.get("buy_usd") or 0.0)
                  + float(net.get("sell_usd") or 0.0)) if net else 0.0
        _gross = max(_gross, buy_tok + sell_tok)
        if _gross <= 0 or buy_share < 0.5 or bid2 <= 0:
            raise _VolumeWithheld(
                "spot: real net split / book missing or opposing")
        reasons: list[str] = []
        r5 = float(payload.get("ratio_5m") or payload.get("ratio") or 0.0)
        vb = self._unit_safe_tokens(float(payload.get("vol_base") or 0.0),
                                    float(payload.get("vol_usd") or 0.0), price)
        vu = float(payload.get("vol_usd") or 0.0)
        if r5 > 0:
            _line = f"حجم تکمیل‌شده ۵ دقیقه: ×{r5:.1f} برابر میانهٔ آرام"
            if vb > 0 and vu > 0:
                _line += f" — {vb:,.0f} توکن (${vu:,.0f})"
            reasons.append(_line)
        r1 = float(payload.get("ratio_1m") or 0.0)
        if r1 > 0 and str(payload.get("kind") or "") == "1m":
            b1 = self._unit_safe_tokens(float(payload.get("base_1m") or 0.0),
                                        float(payload.get("usd_1m") or 0.0), price)
            u1 = float(payload.get("usd_1m") or 0.0)
            _line = f"حجم تکمیل‌شده ۱ دقیقه: ×{r1:.1f} برابر کندل استارتر ۵ دقیقه‌ای"
            if b1 > 0 and u1 > 0:
                _line += f" — {b1:,.0f} توکن (${u1:,.0f})"
            reasons.append(_line)
        if str(payload.get("kind") or "") == "5m":
            reasons.append("تایید مستقیم ۵ دقیقه‌ای — حجم تکمیل‌شده بدون انتظار بررسی دقیقه‌ای")
        else:
            reasons.append("تایید ورود فوری — رشد تکمیل‌شده در بررسی دقیقه‌ای")
        # Owner 2026-12-25 spot-reading law: where is price inside its
        # range, and which side carries the net?  Bottom + buy dominance
        # -> accumulation, rise likely; top + buy dominance -> trend may
        # continue; top + sell dominance -> correction risk, be careful.
        _from_high = (((hi24 - price) / hi24 * 100.0) if hi24 > 0 else 999.0)
        if dist_low <= 3.0 and buy_share >= 0.55:
            reasons.append("موقعیت: کف ناحیه + خرید غالب — انباشت در کف، رشد قیمت محتمل است")
        elif _from_high <= 3.0 and buy_share >= 0.55:
            reasons.append("موقعیت: سقف ناحیه با خرید غالب — ادامه رشد همچنان محتمل است")
        elif _from_high <= 3.0 and buy_share < 0.45:
            reasons.append("موقعیت: سقف ناحیه با فروش غالب — احتمال اصلاح؛ ورود جدید با احتیاط")
        elif dist_low <= 3.0:
            reasons.append("موقعیت: کف ناحیه — تداوم خرید در کندل بعدی را ملاک قرار دهید")
        if net and (float(net.get("buy_usd") or 0.0)
                    + float(net.get("sell_usd") or 0.0)) > 0:
            reasons.append(
                f"خالص خرید/فروش ۱ ساعته (خالص خالص): سهم خرید "
                f"{buy_share * 100:.0f}٪ · خرید ${float(net.get('buy_usd') or 0.0):,.0f} / "
                f"فروش ${float(net.get('sell_usd') or 0.0):,.0f}")
        elif buy_tok > 0 or sell_tok > 0:
            reasons.append(
                f"تفکیک معاملات دقیقه تأیید: خرید "
                f"{buy_tok:,.0f} / فروش {sell_tok:,.0f} توکن")
        if bid2 > 0:
            reasons.append(f"عمق خرید ۲٪ دفتر سفارشات: ${bid2:,.0f}")
        sig = SpotHunterSignal(
            base=base.upper(), symbol=sym.upper(),
            primary_venue="OURBIT", also_on_ourbit=True,
            also_on_binance=False, price=float(price),
            entry_low=float(e_lo), entry_high=float(e_hi),
            invalidation=float(inv), targets=tuple(float(x) for x in targets),
            vol_2h_usd=float(vol_2h), base_vol_2h_usd=float(base_vol_2h),
            vol_ratio=float(ratio), taker_buy_2h_usd=float(taker_2h),
            base_taker_buy_2h_usd=float(taker_2h / price) if price > 0 else 0.0,
            taker_buy_ratio=float(ratio), buy_share=float(buy_share),
            buy_share_lift=float(buy_share) - 0.5,
            bar_return_pct=float(bar_ret),
            dist_from_low_pct=float(dist_low),
            prior_range_pct=float(prior_range),
            upper_wick_ratio=float(upper_wick),
            persistent_bars=int(persistent), score=int(score), grade=grade,
            bid_depth_2pct_usd=float(bid2), spread_pct=float(spread),
            detected_at_ms=int(payload.get("bar_ms")
                               or int(self._now() * 1000)),
            public_code=str(payload.get("label_code") or ""),
            zone_kind=zone_kind, zone_confidence=float(zconf),
            zone_support=float(zsup), zone_resistance=float(zres),
            accumulation_zone=float(accz), distribution_zone=float(distz),
            reasons=reasons, golden=bool(golden),
            vip=bool(payload.get("vip")),
            golden_score=float(ratio) if golden else 0.0)
        text = format_spot_hunter_card_fa(sig)
        png = self._make_chart(sym, live_price=float(price), direction="LONG")
        meta = {"direction": "LONG", "entry": float(price),
                "price": float(price), "sl": float(inv or 0.0),
                "tp1": float(targets[0]) if len(targets) > 0 else 0.0,
                "tp2": float(targets[1]) if len(targets) > 1 else 0.0,
                "tp3": float(targets[2]) if len(targets) > 2 else 0.0}
        return text, png, meta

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
            if burst is None:
                continue
            if (now_ms - burst.started_ms) > self.registry.burst_minutes * 60_000:
                # Burst window expired — close the review.  If any of the 60
                # one-minute scans showed completed-volume growth, re-post
                # the normal cards (label + confirmation) as the 60-minute
                # review card (owner 2026-12-23).
                if burst.growth_scans > 0:
                    self._post_review_card(sym, burst, lane=self._lane_of(sym))
                st.burst = None
                continue
            if burst.confirmed:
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
            base_1m, usd_1m, bar_ms, close_px = closed
            buy = sell = 0.0
            deals_fn = self._deals_fn_for(sym)
            if deals_fn is not None:
                try:
                    split = buy_sell_split(deals_fn(sym) or (),
                                           since_ms=bar_ms, until_ms=bar_ms + 60_000)
                    buy, sell = split["buy_tokens"], split["sell_tokens"]
                except Exception as exc:
                    self._log(f"volume-ignite deals[{sym}] failed: {exc}")
            # 2026-12-23 — completed-volume growth tracking: ANY scan whose
            # closed 1m bar beats the quiet 5m rate counts toward the
            # 60-minute review card.
            quiet_5m_rate = float(burst.quiet_5m_rate or 0.0)
            ratio_5m = (float(base_1m) / quiet_5m_rate) if quiet_5m_rate > 0 else 0.0
            if ratio_5m > 1.0 and base_1m > 0:
                burst.growth_scans += 1
                if ratio_5m > burst.latest_growth_ratio:
                    burst.latest_growth_ratio = float(ratio_5m)
                burst.last_scan_payload = {
                    "symbol": sym,
                    "label_code": st.label_code,
                    "kind": "1m",
                    "base_1m": float(base_1m),
                    "usd_1m": float(usd_1m),
                    "ratio_5m": float(ratio_5m),
                    "ratio_1m": float(base_1m / burst.quiet_1m) if burst.quiet_1m > 0 else 0.0,
                    "ratio": float(ratio_5m),
                    "buy_tokens": float(buy or 0.0),
                    "sell_tokens": float(sell or 0.0),
                    "price": float(close_px or 0.0),
                    "bar_ms": int(bar_ms or 0),
                }
            _buy_u, _sell_u = self._unit_safe_split(
                float(buy or 0.0), float(sell or 0.0),
                float(usd_1m or 0.0), float(close_px or 0.0))
            payload = self.registry.burst_tick(
                sym, base_1m=base_1m, usd_1m=usd_1m, ts_ms=bar_ms,
                buy_tokens=_buy_u, sell_tokens=_sell_u, price_usd=close_px)
            if payload and self._publish is not None:
                self._confirm(sym, payload, lane=self._lane_of(sym))

    @staticmethod
    def _last_closed_1m(rows: Sequence[Mapping[str, Any]],
                        now_ms: int) -> tuple[float, float, int, float] | None:
        """Only a bar whose close_time has passed may be read (the owner's
        «کندل قبلی کلی و تکمیل» rule).  Returns (vol_base, vol_usd, bar_ms, close_price).
        """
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
                    close_px = float(r.get("close") or r.get("close_price")
                                      or r.get("last") or r.get("lastPrice") or 0.0)
                    return (vol_base, vol_usd, bar_ms, close_px)
            except (TypeError, ValueError):
                continue
        return None

    @staticmethod
    def _row_price(row: Mapping[str, Any]) -> float:
        """Live price from the Ourbit ticker row shape — used for confirm
        targets without an extra kline fetch."""
        for key in ("price", "last_price", "close", "lastPrice", "last"):
            try:
                p = float(row.get(key) or 0.0)
            except (TypeError, ValueError):
                p = 0.0
            if p > 0:
                return p
        return 0.0


    # ── completed-volume section (owner 2026-12-24: 5m + 1m section at the
    # start of every card — exclusives, VSM warning/confirm, 60-minute review,
    # spot warning/confirm) ──────────────────────────────────────────────
    @staticmethod
    def _vol_section(p: dict[str, Any]) -> str:
        """The 5-min/1-min completed-volume section — emoji-linked and
        transparent.  Shows whichever volumes the payload carries (5m arm vs
        1m burst arm); absence is never fabricated."""
        kind = str(p.get("kind") or "5m")
        ratio = float(p.get("ratio")
                      or max(p.get("ratio_5m") or 0.0, p.get("ratio_1m") or 0.0)
                      or 0.0)
        vol_base = float(p.get("vol_base") or 0.0)
        vol_usd = float(p.get("vol_usd") or 0.0)
        base_1m = float(p.get("base_1m") or 0.0)
        usd_1m = float(p.get("usd_1m") or 0.0)
        ratio_1m = float(p.get("ratio_1m") or 0.0)
        quiet_usd = float(p.get("quiet_usd") or 0.0)
        buy = float(p.get("buy_tokens") or 0.0)
        sell = float(p.get("sell_tokens") or 0.0)
        _px = float(p.get("price") or 0.0)
        # Final display guard (owner 2026-12-25 audit): tokens x price must
        # agree with USD -- a scaled contract-unit reading can never reach
        # the card as a token count.
        vol_base = IgnitionEngine._unit_safe_tokens(vol_base, vol_usd, _px)
        base_1m = IgnitionEngine._unit_safe_tokens(base_1m, usd_1m, _px)
        buy, sell = IgnitionEngine._unit_safe_split(buy, sell, usd_1m, _px)
        lines: list[str] = []
        has_5m = vol_base > 0 or ratio > 0.0
        has_1m = base_1m > 0 or usd_1m > 0 or ratio_1m > 0.0
        if not has_5m and not has_1m:
            return ""
        lines.append("🔥 <b>حجم تکمیل‌شده (۵m / ۱m)</b>")
        if has_5m:
            quiet = f"  ·  میانهٔ آرام: {quiet_usd:,.0f}$" if quiet_usd > 0 else ""
            if vol_base > 0:
                lines.append(f"• ۵ دقیقه: <b>{vol_base:,.0f}</b> توکن"
                             f" (<b>{vol_usd:,.0f}$</b>)"
                             f"  ·  ×<b>{ratio:.1f}</b>{quiet}")
            else:
                lines.append(f"• ۵ دقیقه:  ×<b>{ratio:.1f}</b>")
        if has_1m:
            r1 = ratio_1m if ratio_1m > 0 else ratio
            lines.append(f"• ۱ دقیقه: <b>{base_1m:,.0f}</b> توکن"
                         f" (<b>{usd_1m:,.0f}$</b>)"
                         f"  ·  ×<b>{r1:.1f}</b>")
        if buy > 0 or sell > 0:
            lines.append(f"خرید/فروش: <b>{buy:,.0f} / {sell:,.0f}</b> توکن")
        return "\n".join(lines)

    # ── 60-minute review card (owner 2026-12-23) ──────────────────────
    def _post_review_card(self, sym: str, burst: "BurstState", *,
                          lane: str) -> None:
        """60-minute review -- CHANNEL-SILENT (owner 2026-12-25).

        The review re-post (label + confirmation again at window expiry)
        is retired: the channel sees exactly one card per confirmation
        and nothing else.  The burst bookkeeping (growth tracking in
        ``_scan_bursts``) is unchanged; expiry simply closes the watch.
        """
        self._log(f"volume-ignite review[{sym}] lane={lane} "
                  f"growth_scans={int(getattr(burst, 'growth_scans', 0) or 0)} "
                  f"confirmed={bool(getattr(burst, 'confirmed', False))} "
                  f"(channel-silent)")

    # ── card texts (owner 2026-12-21 contract + 2026-12-22 tier targets) ──
    @staticmethod
    def _resolve_live_price(sym: str, fallback: float = 0.0) -> float:
        """Live price at render time (owner 2026-12-21: «قیمت لایو روی کارتها
        باید واقعی باشه … طبق لحظه‌ای که کارت اعلام میشه»).  The snapshot
        price is the fallback; never fabricate a number."""
        try:
            from smart_money.card_text import fetch_live_price
            px = float(fetch_live_price(sym, fallback=float(fallback or 0.0)) or 0.0)
            return px
        except Exception:
            return float(fallback or 0.0)

    @staticmethod
    def _format_label(sym: str, p: dict[str, Any], *, lane: str,
                      review: bool = False) -> str:
        px = IgnitionEngine._resolve_live_price(sym, float(p.get("price") or 0.0))
        price_line = f"💰 <b>قیمت لایو:</b> <code>{_price(px)}</code>\n" if px > 0 else ""
        ratio = float(p.get("ratio") or 0.0)
        if review:
            header = ("⏱ <b>مرور ۶۰ دقیقه</b>  ·  "
                      f"{_emoji(sym)} <b>{sym}</b>  [{lane}]")
            status = "وضعیت: ⚠️ هشدار — بررسی ۶۰ دقیقه‌ای به پایان رسید"
        else:
            header = f"🔥 <b>هشدار حجم تکمیل‌شده</b>  ·  {_emoji(sym)} <b>{sym}</b>  [{lane}]"
            status = "وضعیت: ⚠️ هشدار — بررسی دقیقه‌ای ۶۰ دقیقه‌ای در جریان است"
        vol_section = IgnitionEngine._vol_section(p)
        return (
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{header}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{vol_section + chr(10) if vol_section else ''}"
            f"{price_line}"
            f"{status}\n"
            "⏱️ حالت بررسی دقیقه‌ای به مدت ۶۰ دقیقه فعال شد."
            f"\n<i>🆔 {p['label_code']}</i>"
        )

    @staticmethod
    def _format_confirm(sym: str, p: dict[str, Any], *, lane: str,
                        registry: "VolumeIgnitionRegistry | None" = None,
                        review: bool = False) -> str:
        kind = str(p.get("kind") or "1m")
        ratio = float(p.get("ratio")
                      or max(p.get("ratio_5m") or 0.0, p.get("ratio_1m") or 0.0)
                      or 0.0)
        px = IgnitionEngine._resolve_live_price(sym, float(p.get("price") or 0.0))
        if kind == "5m":
            # Never print a confirmed card for a candle the real baseline
            # does not back up (owner 2026-12-25 audit).
            real_r = float(p.get("ratio_5m") or 0.0)
            if real_r and real_r < 1.5:
                return (f"✅ <b>تایید حجم تکمیل‌شده</b>  ·  {_emoji(sym)} <b>{sym}</b>  [{lane}]\n"
                        f"وضعیت: ⏳ رشد ۵ دقیقه‌ای زیر آستانهٔ تایید است (×{real_r:.1f})\n"
                        f"<i>🆔 {p['label_code']}</i>")
        if registry is not None:
            _tier, _total, golden = registry._tier_for(ratio)
            badge = "  🥇 GOLDEN SIGNAL\n" if golden else ""
            target_lines = registry.target_lines(px, ratio)
        else:
            # Fallback for unit tests — same tier logic, inline.
            golden = ratio >= 7.0
            badge = "  🥇 GOLDEN SIGNAL\n" if golden else ""
            step = 0.20 if ratio >= 10.0 else (0.10 if ratio >= 7.0 else 0.05)
            target_lines = [f"🎯 TP{i} (+{step * i * 100:.0f}%): <b>{_price(px * (1 + step * i))}$</b>" for i in (1, 2, 3)]
        split = ""
        buy = float(p.get("buy_tokens") or 0.0)
        sell = float(p.get("sell_tokens") or 0.0)
        usd_split = float(p.get("usd_1m") or 0.0)
        if buy or sell:
            buy, sell = IgnitionEngine._unit_safe_split(
                buy, sell, usd_split, px)
            split = (f"خرید/فروش دقیقه: <b>{buy:,.0f}/{sell:,.0f}</b> توکن\n")
        target_block = "\n".join(target_lines)
        vol_label = ("۵ دقیقه" if kind == "5m" else "۱ دقیقه")
        vol = p.get("vol_base") if kind == "5m" else p.get("base_1m")
        vol = float(vol or 0.0)
        usd = p.get("vol_usd") if kind == "5m" else p.get("usd_1m")
        usd = float(usd or 0.0)
        price_line = f"💰 <b>قیمت لایو:</b> <code>{_price(px)}</code>\n" if px > 0 else ""
        if review:
            header = f"⏱ <b>مرور ۶۰ دقیقه — تایید</b>  ·  {_emoji(sym)} <b>{sym}</b>  [{lane}]{badge}"
            status = "وضعیت: ✅ تایید — رشد تکمیل‌شده تایید شد"
        else:
            header = f"✅ <b>تایید ورود فوری</b>  ·  {_emoji(sym)} <b>{sym}</b>  [{lane}]{badge}"
            status = "وضعیت: ✅ تایید — رشد تکمیل‌شده تایید شد"
        vol_section = IgnitionEngine._vol_section(p)
        return (
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{header}"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{vol_section + chr(10) if vol_section else ''}"
            f"{price_line}"
            f"{status}\n"
            f"{target_block}\n"
            "⚡️ رشد پایدار در بررسی دقیقه‌ای.\n"
            f"<i>🆔 {p['label_code']}</i>"
        )

