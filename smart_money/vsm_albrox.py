"""VSM → ALBROX setup handoff (owner 2026-12-20).

«وقتی یک نماد انتخاب میشه برای سیگنال باید بقیه کارها به ستاپ البروکس
سپرده بشه» — VSM chooses ONLY the symbol and the entry; the analytical chart,
the TP ladder, the stop, the trailing policy and the money management are
produced by the ALBROX setup engines, exactly as the wallet charts do.

This module CALLS those engines; it never changes their settings:

- ``find_structural_stop``          -> anti-hunt structural stop (1h/4h bands)
- ``collect_target_zones``          -> Supply/Demand + swing target zones
- ``build_smart_money_ladder``      -> 3-target ladder + trailing policy
- ``_select_chart_render_zones``    -> zone bands painted on the chart
- ``compute_smart_money_mm``        -> leverage/margin/PnL money management
- ``attach_chart_geometry``         -> patterns / trendlines / pivots (inside
                                       ``render_viva_chart``)
- ``render_viva_chart``             -> the canonical VIVA renderer — the very
                                       pipeline behind the wallet charts

Everything here is offline-pure given a klines loader, so tests can drive the
REAL ALBROX engines with synthetic tapes and production uses the flow klines
fetcher (Ourbit futures — Ourbit-only venue).
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Callable, Mapping, Sequence

logger = logging.getLogger(__name__)

# The ALBROX setup context tape (1d = engine context) and the VSM analysis
# timeframes.  Owner 2026-12-21: «تایم فریمهای VSM فقط ۱ ساعته .. ۳۰ دقیقه و
# ۴ ساعته» — plans are evaluated on 30m/1h/4h and the BEST of them (structure
# score + volume behaviour) decides the chart and the SCALP/SWING label.
CHART_TFS: tuple[str, ...] = ("30m", "1h", "4h", "1d")
PICK_TFS: tuple[str, ...] = ("30m", "1h", "4h")

# ── payout-structure quality gate (owner 2026-12-27) ─────────────────────
# Diagnosis: ~64% win rate yet net-negative $ because the average loss was
# ~2.1x the average win.  Risk-budget sizing caps the loss side; this gate
# rejects plans whose TARGET structure cannot pay for the stop:
#   rr_tp1 < 0.55  -> TP1 too close to ever pay for the stop
#   ev_r   < 0.85  -> leg-weighted (60/20/20) reward multiple too thin
# Softened same-day (owner: the first 0.75/1.10 cut suffocated VSM to
# 1-2 signals in 3h) — the volume-agreement law now carries the quality
# filtering, this gate only removes mathematically broken payouts.
QUALITY_RR1_MIN = 0.55
QUALITY_EV_MIN = 0.85


class AlbroxWithheld(Exception):
    """Frames loaded fine but NO timeframe produced a legal structure
    (owner 2026-12-28 stop surge audit): the signal must be WITHHELD,
    never quietly published on the ungated legacy fallback (no RR/EV
    gate, stop clamped to a fixed band).  Raised only when the tape
    itself loaded -- a fetch failure still returns None (legacy path)."""


def mm_payout_reject(mm: Mapping[str, Any]) -> str:
    """Direct RR/EV recheck on ANY mm-shaped dict (owner 2026-12-28):
    independent of which builder produced it or how its
    ``quality_reject`` string was plumbed.  "" = pass / not decidable."""
    try:
        entry = float((mm or {}).get("entry") or 0.0)
        stop = float((mm or {}).get("sl") or 0.0)
        targets = [float((mm or {}).get(k) or 0.0) for k in ("tp1", "tp2", "tp3")]
    except Exception:
        return ""
    if entry <= 0 or stop <= 0 or not targets or targets[0] <= 0:
        return ""
    reason, _rr, _ev = quality_reject_for(entry, targets, abs(entry - stop))
    return reason


def quality_reject_for(entry: float, targets, risk: float) -> tuple[str, float, float]:
    """(reason, rr_tp1, ev_r) for a candidate plan's payout structure.

    ``reason`` is empty when the plan passes; callers WITHHOLD the signal
    on a non-empty reason (the plan is never published chartless instead).
    """
    risk_v = abs(float(risk or 0.0)) or 1e-9
    entry_v = float(entry or 0.0)
    rrs = [abs(float(t or 0.0) - entry_v) / risk_v for t in (targets or ())]
    rr_tp1 = rrs[0] if rrs else 0.0
    padded = (rrs + [0.0, 0.0, 0.0])[:3]
    ev_r = 0.6 * padded[0] + 0.2 * padded[1] + 0.2 * padded[2]
    if rr_tp1 < QUALITY_RR1_MIN:
        return "RR_TP1_LOW", rr_tp1, ev_r
    if ev_r < QUALITY_EV_MIN:
        return "EV_LOW", rr_tp1, ev_r
    return "", rr_tp1, ev_r


# ── trend / break / candle legality gate (owner 2026-12-28) ───────────
# Chart audit of 18 live signals: the dominant defect was DIRECTION, not
# stop placement — LONGs inside descending channels / pre-break ranges, a
# SHORT against an uptrend, entries taken while the card itself said
# "wait for a valid break", and strong opposing candles right at entry.
# Owner law: never enter AGAINST the trend, without a valid break in a
# range, or against the preceding candle.  Candlestick evidence
# (engulfing / pin bars / doji / compression) confirms or refuses.
# Computed on CLOSED bars only (the bundle frames exclude the forming
# bar).  Vetoes are per-timeframe; when every timeframe vetoes, the best
# vetoed plan is returned WITH the veto as quality_reject so both publish
# lanes withhold it -- the legacy fallback must never publish it.

TREND_VETO_AGAINST = "AGAINST_TREND"
TREND_VETO_NO_BREAK = "NO_BREAK"
CANDLE_VETO = "AGAINST_CANDLE"
# Zone-location vetoes (owner 2026-12-29): the entry point itself must
# respect the FVG/IFVG/OB/FLIP/supply-demand map -- entering inside or
# immediately against an opposing zone, or floating with no supporting
# zone anywhere near, is an illegal location even if volume confirms.
ZONE_VETO_INTO_OPPOSITION = "ZONE_INTO_OPPOSITION"
ZONE_VETO_CLOSE_OPPOSITION = "ZONE_TOO_CLOSE_OPPOSITION"
ZONE_VETO_NO_SUPPORT = "ZONE_NO_SUPPORT"


def _swing_scan(frame, *, lookback: int = 120, left: int = 3, right: int = 3):
    """Confirmed swing highs/lows as ``(index, price)`` lists (recent tape)."""
    try:
        highs = [float(v) for v in frame["high"].tolist()]
        lows = [float(v) for v in frame["low"].tolist()]
    except Exception:
        return [], []
    n = len(highs)
    start = max(0, n - int(lookback))
    sw_h: list[tuple[int, float]] = []
    sw_l: list[tuple[int, float]] = []
    for i in range(max(start, left), n - right):
        if highs[i] >= max(highs[i - left:i + right + 1]) and highs[i] > highs[i - 1]:
            sw_h.append((i, highs[i]))
        if lows[i] <= min(lows[i - left:i + right + 1]) and lows[i] < lows[i - 1]:
            sw_l.append((i, lows[i]))
    return sw_h, sw_l


TREND_VETO_BREAK_AGAINST = "BREAK_AGAINST"

def _trend_and_break(frame, atr: float) -> dict[str, Any]:
    """Swing-trend state + range box + whether price has broken it.

    Hardened 2026-12-31: 40-bar slope alone mis-labelled DOWN as UP
    on choppy tapes (CKB case); swing + slope must now agree.  Break
    needs *both* range_high/low AND prev10 high/low (was OR) plus a
    0.10*ATR buffer — a 10-bar micro-break under the channel top no
    longer counts as a valid breakout (owner: «زیر سقف پترن لانگ نده»)."""
    info: dict[str, Any] = {"state": "UNKNOWN", "range_high": 0.0,
                            "range_low": 0.0, "broken_long": False,
                            "broken_short": False, "slope_z": 0.0}
    try:
        closes = [float(v) for v in frame["close"].tolist()]
        highs = [float(v) for v in frame["high"].tolist()]
        lows = [float(v) for v in frame["low"].tolist()]
    except Exception:
        return info
    if len(closes) < 25:
        return info
    sw_h, sw_l = _swing_scan(frame)
    tail = closes[-40:]
    if atr and atr > 0 and len(tail) >= 10:
        info["slope_z"] = round(
            (tail[-1] - tail[0]) / (atr * (len(tail) ** 0.5)), 3)
    # Swing + slope agreement: a DOWN swing is not overridden by a
    # short 40-bar up wiggle (owner: CKB LONG inside DOWN channel).
    sw_state = "UNKNOWN"
    if len(sw_h) >= 2 and len(sw_l) >= 2:
        h_prev, h_last = sw_h[-2][1], sw_h[-1][1]
        l_prev, l_last = sw_l[-2][1], sw_l[-1][1]
        if h_last > h_prev and l_last > l_prev:
            sw_state = "UP"
        elif h_last < h_prev and l_last < l_prev:
            sw_state = "DOWN"
        else:
            sw_state = "RANGE"
        info["range_high"] = max(p for _, p in sw_h[-3:])
        info["range_low"] = min(p for _, p in sw_l[-3:])
    else:
        z = float(info["slope_z"])
        sw_state = "UP" if z > 1.2 else ("DOWN" if z < -1.2 else "RANGE")
        info["range_high"] = max(highs[-20:])
        info["range_low"] = min(lows[-20:])
    # Slope confirmation: swing DOWN + strong up slope -> keep DOWN
    # unless slope is decisively >1.5 (real reversal).  Same for UP.
    z = float(info["slope_z"] or 0.0)
    if sw_state == "DOWN" and z > 1.5:
        info["state"] = "RANGE"
    elif sw_state == "UP" and z < -1.5:
        info["state"] = "RANGE"
    else:
        info["state"] = sw_state
    # Also keep slope as fallback when swing is RANGE but slope is strong
    if info["state"] == "RANGE":
        if z > 1.2:
            info["state"] = "UP"
        elif z < -1.2:
            info["state"] = "DOWN"
    last_close = closes[-1]
    prev10_high = max(highs[-11:-1]) if len(highs) >= 11 else info["range_high"]
    prev10_low = min(lows[-11:-1]) if len(lows) >= 11 else info["range_low"]
    buf = 0.10 * float(atr or 0.0)
    info["broken_long"] = bool(
        last_close > info["range_high"] + buf and last_close > prev10_high + buf)
    info["broken_short"] = bool(
        last_close < info["range_low"] - buf and last_close < prev10_low - buf)
    return info


def _candle_legality(frame, atr: float, direction: str) -> dict[str, Any]:
    """Last-closed-bar confirmation evidence (engulfing/pin/doji/compression)."""
    info: dict[str, Any] = {
        "last_dir": "flat", "engulfing": False, "opp_engulfing": False,
        "pin_bar": False, "opp_pin": False, "doji": False,
        "compressed": False, "body_atr": 0.0, "strong_against": False,
    }
    try:
        o = [float(v) for v in frame["open"].tolist()]
        h = [float(v) for v in frame["high"].tolist()]
        l = [float(v) for v in frame["low"].tolist()]
        c = [float(v) for v in frame["close"].tolist()]
    except Exception:
        return info
    if len(c) < 4 or not atr or atr <= 0:
        return info
    long_side = str(direction or "").upper() == "LONG"
    co, ch, cl, cc = o[-1], h[-1], l[-1], c[-1]
    po, pc = o[-2], c[-2]
    body = cc - co
    rng = ch - cl
    info["body_atr"] = round(abs(body) / atr, 3)
    body_frac = (abs(body) / rng) if rng > 0 else 0.0
    if body_frac >= 0.30:
        with_trade = (body > 0) if long_side else (body < 0)
        info["last_dir"] = "with" if with_trade else "against"
    bull_engulf = (pc < po) and (cc > co) and co <= pc and cc >= po
    bear_engulf = (pc > po) and (cc < co) and co >= pc and cc <= po
    if long_side:
        info["engulfing"] = bool(bull_engulf)
        info["opp_engulfing"] = bool(bear_engulf)
    else:
        info["engulfing"] = bool(bear_engulf)
        info["opp_engulfing"] = bool(bull_engulf)
    lower_wick = min(co, cc) - cl
    upper_wick = ch - max(co, cc)
    pin_reject_low = rng > 0 and lower_wick >= 2.0 * abs(body) and lower_wick >= 0.6 * rng
    pin_reject_high = rng > 0 and upper_wick >= 2.0 * abs(body) and upper_wick >= 0.6 * rng
    if long_side:
        info["pin_bar"] = bool(pin_reject_low)
        info["opp_pin"] = bool(pin_reject_high)
    else:
        info["pin_bar"] = bool(pin_reject_high)
        info["opp_pin"] = bool(pin_reject_low)
    info["doji"] = bool(body_frac <= 0.10)
    recent_ranges = [h[i] - l[i] for i in range(max(0, len(c) - 3), len(c))]
    if recent_ranges:
        info["compressed"] = bool(
            (sum(recent_ranges) / len(recent_ranges)) < 0.7 * atr)
    info["strong_against"] = bool(
        info["last_dir"] == "against" and abs(body) >= 0.7 * atr)
    return info


def _legality(frame, atr: float, direction: str) -> tuple[str, dict[str, Any]]:
    """(veto_reason, info) -- empty veto means the direction is legal here.

    Extended 2026-12-31: BREAK_AGAINST veto — when price has already
    broken one side, the opposite direction is illegal (owner: «ضلع
    بالای پترن شکسته چرا شورت می‌گیری؟»)."""
    trend = _trend_and_break(frame, atr)
    candle = _candle_legality(frame, atr, direction)
    info = {"trend": trend, "candle": candle}
    long_side = str(direction or "").upper() == "LONG"
    state = trend["state"]
    # Break-against veto: broken UP -> SHORT illegal, broken DOWN -> LONG illegal
    if trend.get("broken_long") and not long_side:
        return TREND_VETO_BREAK_AGAINST, info
    if trend.get("broken_short") and long_side:
        return TREND_VETO_BREAK_AGAINST, info
    if long_side and state == "DOWN":
        return TREND_VETO_AGAINST, info
    if not long_side and state == "UP":
        return TREND_VETO_AGAINST, info
    if state == "RANGE":
        broken = trend["broken_long"] if long_side else trend["broken_short"]
        if not broken:
            return TREND_VETO_NO_BREAK, info
    if candle["strong_against"] or candle["opp_engulfing"] or candle["opp_pin"]:
        return CANDLE_VETO, info
    return "", info


def _zone_verdict(frame, direction: str, entry: float,
                  risk: float,
                  trend_state: str = "") -> tuple[str, dict[str, Any]]:
    """Zone-location verdict for the entry point (owner 2026-12-29).

    Uses the SAME doctrine detector the charts/targets use
    (``analysis.render_kit.detect_zones``: FVG, IFVG, OB, FLIP, BOS,
    SUPPLY, DEMAND) on this timeframe's closed tape:

    - ``ZONE_INTO_OPPOSITION``: entry sits INSIDE an opposing zone
      (supply-side for LONG / demand-side for SHORT) -- entering
      straight into the wall it would have to break.
    - ``ZONE_TOO_CLOSE_OPPOSITION``: the nearest opposing zone edge
      in the profit direction is closer than 0.35R -- TP1 would have
      to punch through fresh opposing inventory immediately.
    - ``ZONE_NO_SUPPORT``: zones were detected but NONE supports the
      entry within 2R on the loss side -- the stop hangs in air with
      no demand/supply base under it (fail-open when the detector
      finds nothing at all on a thin tape).  Only applies in RANGE
      context: a confirmed trend/break entry (the volume-momentum
      lanes) legitimately sits far above its base zone, and blocking
      those would silence the lane -- pattern/stable law taught the
      same lesson on spot (absorption needs LOCATION; breakouts are
      location by break).

    Returns ``("", info)`` when the location is legal.  Detector
    failures fail open (the structural/volume gates still apply).
    """
    info: dict[str, Any] = {"zones": 0, "verdict": ""}
    try:
        if frame is None or entry <= 0 or risk <= 0:
            return "", info
        if len(frame) < 30 or not {"open", "high", "low", "close"}.issubset(
                set(getattr(frame, "columns", ()))):
            return "", info
        work = frame.tail(260).reset_index(drop=True)
        if "timestamp" not in work.columns:
            work = work.assign(timestamp=work.index)
        from analysis.render_kit import detect_zones

        zones = detect_zones(
            work, str(direction or ""),
            entry_bottom=float(entry), entry_top=float(entry), cap=18)
    except Exception:
        return "", info
    long_side = str(direction or "").upper() == "LONG"
    opp_bias = "SUPPLY" if long_side else "DEMAND"
    sup_bias = "DEMAND" if long_side else "SUPPLY"
    parsed: list[tuple[str, float, float]] = []
    for z in zones or ():
        if not isinstance(z, Mapping):
            continue
        zb = float(z.get("bottom") or 0.0)
        zt = float(z.get("top") or 0.0)
        if zb <= 0 or zt <= zb:
            continue
        parsed.append((str(z.get("bias") or "").upper(), zb, zt))
    info["zones"] = len(parsed)
    if not parsed:
        return "", info
    e = float(entry)
    r = float(risk)
    nearest_opp: float | None = None
    nearest_sup: float | None = None
    for bias, zb, zt in parsed:
        if bias == opp_bias:
            if zb <= e <= zt:
                info["verdict"] = ZONE_VETO_INTO_OPPOSITION
                info["nearest_opp_dist_r"] = 0.0
                return ZONE_VETO_INTO_OPPOSITION, info
            dist = (zb - e) if long_side else (e - zt)
            if dist > 0 and (nearest_opp is None or dist < nearest_opp):
                nearest_opp = dist
        elif bias == sup_bias:
            if zb <= e <= zt:
                nearest_sup = 0.0
            else:
                dist = (e - zt) if long_side else (zb - e)
                if dist > 0 and (nearest_sup is None or dist < nearest_sup):
                    nearest_sup = dist
    info["nearest_opp_dist_r"] = (round(float(nearest_opp) / r, 3)
                                  if nearest_opp is not None else None)
    info["nearest_sup_dist_r"] = (round(float(nearest_sup) / r, 3)
                                  if nearest_sup is not None else None)
    # Hardened 2026-12-31: 0.35R was too permissive under a
    # resistance ceiling (PUMP case 0.89R still opened LONG).  In
    # RANGE we need room to breathe before the next supply/demand
    # wall; volume spike near a wall is a mean-reversion hint, not a
    # breakout guarantee (owner: «احتمالا اصلاح کوتاه داریم نه بریک ۱۰۰٪»).
    _opp_close_r = 0.75 if str(trend_state or "").upper() == "RANGE" else 0.45
    if nearest_opp is not None and nearest_opp < _opp_close_r * r:
        info["verdict"] = ZONE_VETO_CLOSE_OPPOSITION
        return ZONE_VETO_CLOSE_OPPOSITION, info
    _aligned_trend = (
        (long_side and str(trend_state or "").upper() == "UP")
        or (not long_side and str(trend_state or "").upper() == "DOWN"))
    if not _aligned_trend and (nearest_sup is None or nearest_sup > 2.0 * r):
        info["verdict"] = ZONE_VETO_NO_SUPPORT
        return ZONE_VETO_NO_SUPPORT, info
    return "", info


_TF_LIMIT = {"30m": 240, "1h": 240, "4h": 240, "1d": 180}
_BAR_HOURS = {"30m": 0.5, "1h": 1.0, "4h": 4.0, "1d": 24.0}


# ── frames ──────────────────────────────────────────────────────────────
_TF_STEP_MS = {"30m": 1_800_000, "1h": 3_600_000,
               "4h": 14_400_000, "1d": 86_400_000}


def _bars_to_frame_and_forming(bars: Sequence[Mapping[str, Any]], tf: str = "1h"):
    """(closed frame, real forming row | None) from a RAW Ourbit tape.

    Owner 2026-12-25 candle-exactness law: every candle on the card --
    including the live one -- must be the exchange's own candle.
    Loaders now return the tape INCLUDING the forming bar; the forming
    bar is the last row whose [open, open+step) window still contains
    now.  It is split out so geometry/plans stay on closed data while
    the renderer draws the REAL forming candle (never a fabricated
    open=prev-close bar: the old always-drop-the-last-row + synthetic
    append shifted every chart one candle vs Ourbit -- green candles
    rendered red and entries anchored at untraded prices).  A tape
    that ends on a closed bar simply yields forming=None.
    """
    import time as _time

    import pandas as pd

    rows: list[dict[str, Any]] = []
    for bar in bars or ():
        try:
            close = float(bar.get("close") or 0.0)
            quote = float(bar.get("volume_quote") or 0.0)
            rows.append({
                "timestamp": pd.to_datetime(int(bar.get("open_time_ms") or 0),
                                            unit="ms"),
                "open": float(bar.get("open") or 0.0),
                "high": float(bar.get("high") or 0.0),
                "low": float(bar.get("low") or 0.0),
                "close": close,
                "volume": (quote / close) if close > 0 else 0.0,
                "turnover": quote,
            })
        except (TypeError, ValueError):
            continue
    if len(rows) < 2:
        return None, None
    df = pd.DataFrame(rows)
    df = df.drop_duplicates("timestamp").sort_values("timestamp")
    forming = None
    try:
        step = int(_TF_STEP_MS.get(str(tf or "1h").lower(), 3_600_000))
        now_ms = int(_time.time() * 1000)
        last_ts = df["timestamp"].iloc[-1]
        last_ms = int(last_ts.value // 1_000_000)
        if last_ms <= now_ms < last_ms + step:
            forming = df.iloc[-1].to_dict()
            df = df.iloc[:-1]
    except Exception:
        forming = None
    df = df.reset_index(drop=True)
    return (df if len(df) >= 40 else None), forming


def _bars_to_frame(bars: Sequence[Mapping[str, Any]], tf: str = "1h"):
    """Closed-candle DataFrame in the exact wallet-frame schema."""
    frame, _forming = _bars_to_frame_and_forming(bars, tf)
    return frame


def load_albrox_frames(symbol: str, *,
                       klines_loader: Callable[..., Any],
                       chart_tfs: tuple[str, ...] | None = None,
                       ) -> dict[str, Any] | None:
    """Fetch 1h/4h/1d closed tapes via the flow klines loader."""
    bundle: dict[str, Any] = {}
    for tf in (tuple(chart_tfs) if chart_tfs else CHART_TFS):
        try:
            bars = klines_loader(symbol, interval=tf,
                                 limit=_TF_LIMIT.get(tf, 200))
        except Exception:
            # One dead timeframe must never sink the plan (2026-12-21: this
            # exact path fell back to the non-ALBROX legacy chart).
            logger.warning("vsm_albrox_klines_failed symbol=%s tf=%s",
                           symbol, tf, exc_info=True)
            continue
        frame, forming = _bars_to_frame_and_forming(bars, tf)
        if frame is None:
            continue
        bundle[tf] = frame
        if forming is not None:
            # The exchange's REAL forming candle for this timeframe --
            # render_viva_chart appends it verbatim (owner 2026-12-25
            # candle-exactness law; the synthetic append is wallet-only).
            bundle[f"forming_{tf}"] = forming
    if not any(tf in bundle for tf in PICK_TFS):
        return None
    live = 0.0
    for _tf in ("1h", "30m", "4h"):
        _frow = bundle.get(f"forming_{_tf}")
        if _frow:
            try:
                live = float(_frow.get("close") or 0.0)
            except Exception:
                live = 0.0
            if live > 0:
                break
        if _tf in bundle:
            try:
                live = float((bundle[_tf]["close"].iloc[-1]))
            except Exception:
                live = 0.0
            if live > 0:
                break
    bundle["ticker"] = {"live_price": live, "source": "OURBIT"}
    return bundle


def _plan_tool_anchors(tf: str, bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Frozen tool geometry stamped ONCE at plan time (owner 2026-12-28).

    The confirmation candle is the timeframe's LIVE forming bar when the
    tape carries one (the live candle must sit INSIDE the tool), else the
    last closed bar.  Persisted in the plan snapshot so every later render
    (TP hits, final result, higher-timeframe views) redraws the tool at
    the exact same place -- it must never drift along the time axis or
    stretch/widen after anchoring.
    """
    import pandas as pd

    from smart_money.albrox import SM_TOOL_WIDTH_BARS_BY_TF

    tf_l = str(tf or "1h").lower()
    width = float(SM_TOOL_WIDTH_BARS_BY_TF.get(tf_l, 12.0))
    confirmed = None
    try:
        forming = (bundle or {}).get(f"forming_{tf_l}")
        if forming is not None and forming.get("timestamp") is not None:
            confirmed = pd.Timestamp(forming["timestamp"])
        else:
            frame = (bundle or {}).get(tf_l)
            if frame is not None and len(frame) > 0:
                confirmed = pd.Timestamp(frame["timestamp"].iloc[-1])
    except Exception:
        confirmed = None
    if confirmed is None:
        return {"tool_width_bars": width, "tf": tf_l}
    left = confirmed
    try:
        from analysis.position_tool import timeframe_bucket

        bucketed = timeframe_bucket(confirmed, tf_l)
        if bucketed is not None:
            left = bucketed
    except Exception:
        pass
    step_ms = int(_TF_STEP_MS.get(tf_l, 3_600_000))
    right = left + pd.Timedelta(milliseconds=int(round(width * step_ms)))
    return {
        "confirmed_at": confirmed.isoformat(),
        "tool_confirmation_ts": confirmed.isoformat(),
        "tool_entry_ts": left.isoformat(),
        "tool_right_ts": right.isoformat(),
        "tool_width_bars": width,
        "tool_geometry_schema": "CONFIRMATION_BUCKET_CANDLE_COUNT_V2",
        "tf": tf_l,
    }


# ── plan (ALBROX engines) ───────────────────────────────────────────────
def _evaluate_tf(bundle: Mapping[str, Any], tf: str, frame, entry: float,
                 direction: str) -> dict[str, Any] | None:
    """One timeframe's structural evaluation (ALBROX engines, unmodified)."""
    from smart_money.albrox import (
        _frame_atr,
        _timeframe_structural_score,
        build_smart_money_ladder,
        collect_target_zones,
        find_structural_stop,
    )

    atr = _frame_atr(frame)
    stop_val, sl_info = find_structural_stop(
        frame, entry, direction, atr=atr, timeframe=tf)
    risk = abs(entry - stop_val)
    if risk <= 0 or stop_val <= 0:
        return None
    # Owner 2026-12-28 (stop-out cluster audit): the stop bands in
    # albrox are FIXED percents, and >=1.5xATR is only a preference
    # inside find_structural_stop — on high-volatility names the chosen
    # stop ends up INSIDE one average bar range (0.6-1.0xATR) and gets
    # swept by normal noise.  Enforce the engine's own SM_STOP_MIN_ATR_MULT
    # as a hard floor on the VSM path: a timeframe whose best structural
    # stop sits closer than 1.5xATR does not qualify (another TF may;
    # otherwise the >=2.5%-banded legacy fallback applies).
    if atr > 0:
        from smart_money.albrox import SM_STOP_MIN_ATR_MULT

        if risk < SM_STOP_MIN_ATR_MULT * atr:
            return None
    # Owner 2026-12-29 (selective restore of the 2026-12-26 70% vintage):
    # the calibration-era ">10% stop distance" TF rejection is REMOVED.
    # On 2026-12-27 it (with the HTF filter below) pushed plans onto the
    # ungated legacy fallback; today the RR/EV payout gate is the sole
    # decider of stop width, and the $10 risk-budget sizing caps the
    # dollar loss of any wide structural stop.  The >=1.5xATR floor
    # above still keeps the stop out of one-bar noise.
    target_cands, all_trig_rz = collect_target_zones(
        bundle, tf, entry, direction, atr=atr,
        entry_low=entry, entry_high=entry)
    # Owner 2026-12-29: HTF zone/swing candidates are BACK in the ladder
    # pool (the 2026-12-26 vintage law).  They carry the quality bonus in
    # collect_target_zones and snap TP1..3 to real higher-timeframe
    # supply/demand instead of blind percentage fallbacks; render zones
    # stay trigger-TF only (collect_target_zones already does that).
    ladder, tp_sources, matched_rz = build_smart_money_ladder(
        entry, stop_val, direction, tf,
        target_candidates=target_cands, atr=atr,
        trailing_stop_enabled=True)
    zone_hits = sum(1 for src in tp_sources if src.get("is_zone"))
    stop_atr = (risk / atr) if atr > 0 else 0.0
    near_pct = float(sl_info.get("nearest_swing_pct") or 0.0)
    base_score = _timeframe_structural_score(
        str(sl_info.get("source") or ""), stop_atr, zone_hits, tf,
        cohort_style="", is_long_swing=False, nearest_swing_pct=near_pct)
    # Trend/break/candle legality (owner 2026-12-28): evaluated per TF on
    # the closed tape; a vetoed TF never wins while a legal TF exists.
    veto, legality = _legality(frame, atr, direction)
    # Zone-location law (owner 2026-12-29): same per-TF partition -- an
    # entry inside/against opposing FVG/IFVG/OB/supply-demand inventory
    # (or with no supporting zone within 2R) vetoes this timeframe; the
    # trend/candle veto keeps precedence in reporting.
    _zveto, _zinfo = _zone_verdict(
        frame, direction, entry, risk,
        trend_state=str(((legality.get("trend") or {}).get("state")) or ""))
    legality = dict(legality)
    legality["zone"] = _zinfo
    if _zveto and not veto:
        veto = _zveto
    # Payout structure of THIS timeframe's ladder (owner 2026-12-29):
    # computed per TF so build_albrox_plan can prefer RR-passing
    # timeframes instead of withholding the whole signal when the
    # top-scored TF fails the RR/EV gate.
    _ladder_targets = [float(t) for t in ((ladder or {}).get("targets") or ())] \
        if isinstance(ladder, Mapping) else []
    _rr_reason, _rr_tp1, _ev_r = quality_reject_for(
        entry, _ladder_targets, risk)
    return {
        "tf": tf, "frame": frame, "atr": atr, "stop": stop_val,
        "sl_info": sl_info, "ladder": ladder, "tp_sources": tp_sources,
        "matched_rz": matched_rz, "all_trig_rz": all_trig_rz,
        "base_score": base_score, "e2": entry, "risk": risk,
        "veto": veto, "legality": legality,
        "rr_tp1": float(_rr_tp1), "ev_r": float(_ev_r),
        "rr_pass": bool(_ladder_targets) and not _rr_reason,
    }


def classify_style(best: Mapping[str, Any], entry: float) -> str:
    """SCALP vs SWING from analytical behaviour (owner 2026-12-21): «از روی
    رفتار تحلیلی حجم توکن تکمیل شده .. حجم معاملات … بررسی کنند آیا این
    پوزیشن اسکلپ است یا سوئینگ».

    Deterministic rules (locked by tests):
    - 30m structure with tight ATR/risk → SCALP;
    - 4h structure with wide targets → SWING;
    - 1h (and ties) decided by VELOCITY (risk/ATR per bar hour) and the
      volume-expansion slope of the chosen frame: explosive + tight = SCALP,
      sustained + wide = SWING.
    """
    tf = str(best.get("tf") or "")
    try:
        risk = float(best.get("risk") or 0.0)
        targets = [float(t) for t in (best.get("ladder") or {}).get("targets") or ()]
        span_pct = (abs(targets[-1] - targets[0]) / entry * 100.0
                    if targets and entry > 0 else 0.0)
        bar_h = _BAR_HOURS.get(tf, 1.0)
        vel = (risk / entry * 100.0 / bar_h) if entry > 0 and bar_h else 0.0
        frame = best.get("frame")
        vol_slope = 0.0
        if frame is not None and "turnover" in frame.columns and len(frame) >= 24:
            recent = float(frame["turnover"].iloc[-4:].mean() or 0.0)
            prior = float(frame["turnover"].iloc[-24:-4].mean() or 0.0)
            if prior > 0:
                vol_slope = recent / prior
    except Exception:
        return "SWING"
    if tf == "4h" and span_pct >= 6.0:
        return "SWING"
    if tf == "30m" and vel >= 0.35:
        return "SCALP"
    if vel >= 1.2 or (vol_slope >= 2.5 and span_pct <= 8.0):
        return "SCALP"
    return "SWING"


def _plan_usd24(sig: Mapping[str, Any], bundle: Mapping[str, Any]) -> float:
    """24h USD turnover for the volume-tier sizing (calibration 2026-12-27).

    Sources in order: the signal row (flow scorer ``vol_24h_usd`` / ignite
    ``quote_volume``), then the bundle's closed 1h turnovers (last 24 bars).
    Zero when honestly unknown — the safest tier then applies.
    """
    for key in ("vol_24h_usd", "quote_volume", "usd24", "vol24_usd",
                "turnover24h", "quote_volume_24h"):
        try:
            v = float(sig.get(key) or 0.0)
        except Exception:
            v = 0.0
        if v > 0:
            return v
    try:
        fr = bundle.get("1h") if bundle else None
        if fr is not None and "turnover" in getattr(fr, "columns", ()):
            v = float(fr["turnover"].iloc[-24:].sum() or 0.0)
            if v > 0:
                return v
    except Exception:
        pass
    return 0.0


def build_albrox_plan(sig: Mapping[str, Any], *,
                      klines_loader: Callable[..., Any],
                      pick_tfs: tuple[str, ...] | None = None,
                      chart_tfs: tuple[str, ...] | None = None,
                      ) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Symbol+entry from VSM, everything else from the ALBROX plan engines.

    Returns ``(plan, frames_bundle)`` or ``None`` (the signal still goes out —
    chartless, NEVER with the banned legacy chart; a transient fetch failure
    must not drop a signal nor demote it to a non-ALBROX chart).
    """
    from smart_money.albrox import _select_chart_render_zones

    base = str(sig.get("base") or "").upper()
    symbol = str(sig.get("symbol") or f"{base}USDT")
    direction = str(sig.get("direction") or "").upper()
    entry = float(sig.get("price") or 0.0)
    if not base or direction not in {"LONG", "SHORT"} or entry <= 0:
        return None
    if chart_tfs:
        bundle = load_albrox_frames(symbol, klines_loader=klines_loader,
                                    chart_tfs=chart_tfs)
    else:
        bundle = load_albrox_frames(symbol, klines_loader=klines_loader)
    if bundle is None:
        return None

    # Owner 2026-12-29: spot plans pick ONLY mid/long timeframes
    # (4h/1d -- no short-term TFs for spot, VIP or normal); futures
    # keeps the default PICK_TFS.
    _pick_tfs = tuple(pick_tfs) if pick_tfs else PICK_TFS
    evaluated: list[dict[str, Any]] = []
    for tf in _pick_tfs:
        frame = bundle.get(tf)
        if frame is None:
            continue
        try:
            evaluated.append(_evaluate_tf(
                bundle, tf, frame, entry, direction))
        except Exception:
            logger.warning("vsm_albrox_tf_failed symbol=%s tf=%s",
                           symbol, tf, exc_info=True)
            continue
    evaluated = [e for e in evaluated if e]
    if not evaluated:
        # Frames loaded but every timeframe rejected the structure
        # (stop ATR floor / width cap): withhold -- never the legacy
        # fallback, whose fixed-band stop has no RR/EV gate at all
        # (owner 2026-12-28: stop-out surge on ungated publishes).
        raise AlbroxWithheld("NO_STRUCTURE")
    # Legality partition (owner 2026-12-28): a legal timeframe always wins;
    # only when EVERY timeframe vetoes do we take the best vetoed plan --
    # it is then withheld via quality_reject below (never legacy-published).
    legal = [e for e in evaluated if not e.get("veto")]
    pool = legal or evaluated
    # RR partition (owner 2026-12-29 selective restore): within the legal
    # pool, timeframes whose payout structure passes the RR/EV gate win
    # first -- the top-scored TF failing RR no longer withholds a signal
    # another TF could have carried (2026-12-26 vintage published the
    # best structural plan; this keeps that behaviour inside today's
    # payout protection).  No RR-passing TF -> best overall is taken and
    # withheld via quality_reject below, exactly as before.
    rr_pool = [e for e in pool if e.get("rr_pass")]
    if rr_pool:
        pool = rr_pool
    pool.sort(key=lambda r: (r["base_score"], r["tf"] == "4h",
                             r["tf"] == "1h"), reverse=True)
    best = pool[0]
    tf = best["tf"]


    stop_val = best["stop"]
    targets = [float(t) for t in (best["ladder"].get("targets") or ())]
    if not targets:
        raise AlbroxWithheld("NO_STRUCTURE")
    _q_reason, _rr_tp1, _ev_r = quality_reject_for(
        entry, targets, float(best["risk"]))
    # Trend/break/candle veto outranks the payout gate in reporting (the
    # rr/ev numbers stay recorded for the loser profiler).
    _veto = str(best.get("veto") or "")
    if _veto:
        _q_reason = _veto
    render_zones = _select_chart_render_zones(
        best["matched_rz"], best["all_trig_rz"], direction=direction,
        entry=entry, stop=stop_val, tp1=float(targets[0]))
    style = classify_style(best, entry)
    plan = {
        "base": base, "symbol": symbol, "direction": direction,
        "entry": entry, "e2": entry, "stop": stop_val,
        "sl_info": best["sl_info"], "ladder": best["ladder"],
        "tp_sources": best["tp_sources"], "render_zones": render_zones,
        "tf": tf, "style": style, "risk": float(best["risk"]),
        "base_score": float(best["base_score"]), "atr": float(best["atr"]),
        # Calibration 2026-12-27: 24h turnover drives margin/leverage tier.
        "usd24": _plan_usd24(sig, bundle),
        # Quality gate 2026-12-27: payout structure ("" = pass).
        "rr_tp1": float(_rr_tp1), "ev_r": float(_ev_r),
        "quality_reject": _q_reason,
        # Legality evidence (owner 2026-12-28) + frozen tool anchors.
        "veto": _veto,
        "trend": ((best.get("legality") or {}).get("trend") or {}),
        "candle": ((best.get("legality") or {}).get("candle") or {}),
        # Zone-location evidence (owner 2026-12-29).
        "zone": ((best.get("legality") or {}).get("zone") or {}),
        "tool": _plan_tool_anchors(tf, bundle),
    }
    return plan, bundle


def _plan_sizing(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Volume-tier + risk-distance margin for the plan (2026-12-27)."""
    from smart_money.position_money import margin_for_trade

    return margin_for_trade(
        float(plan.get("usd24") or 0.0), float(plan["entry"]),
        float(plan["stop"]), str(plan["direction"]))


def quality_reject(sig) -> str:
    """The plan-level quality verdict ("" when the plan passed the gate)."""
    s = sig or {}
    for src in (s, s.get("mm") or {}):
        if not isinstance(src, Mapping):
            continue
        for k in ("quality_reject", "quality_reject_vsm", "quality_reject_mm"):
            v = str(src.get(k) or "")
            if v:
                return v
    return ""


def plan_mm(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Flow-shaped ``mm`` dict whose numbers are the ALBROX plan's.

    Calibration 2026-12-27: SINGLE entry (owner removed the second entry
    point); margin/leverage from the 24h-volume tier shrunk by the $10
    risk budget over the structural stop distance.
    """
    from smart_money.aggregate import compute_smart_money_mm

    entry = float(plan["entry"])
    stop = float(plan["stop"])
    direction = str(plan["direction"])
    targets = [float(t) for t in (plan["ladder"].get("targets") or ())]
    risk = abs(entry - stop) or 1e-9
    sizing = _plan_sizing(plan)
    mm_plan = compute_smart_money_mm(
        entry=entry, stop=stop, direction=direction,
        targets=targets, exit_weights=plan["ladder"].get("weights"),
        entry_weights=(), has_entry_2=False, entry_2=None,
        timeframe=str(plan["tf"]),
        position_margin=float(sizing["margin_usd"]))
    trailing_on = bool(plan["ladder"].get("trail_stops"))
    return {
        "entry": entry, "sl": stop,
        "tp1": targets[0], "tp2": targets[1], "tp3": targets[2],
        "risk_abs": risk,
        "rr_tp2": abs(targets[1] - entry) / risk,
        "trailing": "فعال پس از TP1 (حد ضرر روی ورود)" if trailing_on else "—",
        # Calibration 2026-12-27: tier leverage (was flat 20x for every coin).
        "leverage": int(sizing["leverage"]),
        "margin_usd": float(sizing["margin_usd"]),
        "tier_cap_usd": float(sizing["tier_cap_usd"]),
        "tier_label": str(sizing["tier_label"]),
        "vol24_usd": float(plan.get("usd24") or 0.0),
        "risk_usd": float(sizing["risk_usd"]),
        "stop_frac": float(sizing["stop_frac"]),
        "entry2": 0.0,
        "rr_tp1": float(plan.get("rr_tp1") or 0.0),
        "ev_r": float(plan.get("ev_r") or 0.0),
        "quality_reject": str(plan.get("quality_reject") or ""),
        # Legality evidence (owner 2026-12-28): flat keys so the OPEN
        # outcome snapshot (entry_feature_extra) records them.
        "veto": str(plan.get("veto") or ""),
        "zone_verdict": str(((plan.get("zone") or {}).get("verdict")) or ""),
        "trend_state": str(((plan.get("trend") or {}).get("state")) or ""),
        "candle_last_dir": str(((plan.get("candle") or {}).get("last_dir")) or ""),
        "candle_engulfing": 1.0 if (plan.get("candle") or {}).get("engulfing") else 0.0,
        "candle_opp_engulfing": 1.0 if (plan.get("candle") or {}).get("opp_engulfing") else 0.0,
        "candle_pin_bar": 1.0 if (plan.get("candle") or {}).get("pin_bar") else 0.0,
        "candle_doji": 1.0 if (plan.get("candle") or {}).get("doji") else 0.0,
        "candle_compressed": 1.0 if (plan.get("candle") or {}).get("compressed") else 0.0,
        "candle_body_atr": float(((plan.get("candle") or {}).get("body_atr")) or 0.0),
        "style": str(plan.get("style") or ""),
        "albrox": True, "albrox_tf": str(plan["tf"]),
    }


# ── chart candidate (the exact wallet-chart contract) ───────────────────
def build_chart_candidate(plan: Mapping[str, Any], *, code: str):
    """SignalCandidate carrying the ALBROX aggregate metadata contract."""
    from analysis.models import SignalCandidate

    entry = float(plan["entry"])
    stop = float(plan["stop"])
    targets = [float(t) for t in (plan["ladder"].get("targets") or ())]
    direction = str(plan["direction"])
    risk = abs(entry - stop) or 1e-9
    e2 = entry  # calibration 2026-12-27: single entry point, no e2
    tf = str(plan["tf"])
    style = str(plan["style"])
    candidate = SignalCandidate(
        signal_id=str(code or ""),
        symbol=str(plan["symbol"]),
        style=style,
        setup_code="ALBROX",
        setup_name="VSM Flow",
        strategy_fa="جریان هوشمند ورود پول",
        direction=direction,
        score=8,
        status="CONFIRMED",
        entry_zone_bottom=float(min(entry, e2)),
        entry_zone_top=float(max(entry, e2)),
        planned_entry=entry,
        sl=stop,
        tp1=targets[0],
        tp2=targets[-1],
        rr_tp1=abs(targets[0] - entry) / risk,
        rr_tp2=abs(targets[-1] - entry) / risk,
        bias="BULLISH" if direction == "LONG" else "BEARISH",
        trigger_timeframe=tf,
        mandatory_gates={"flow": True, "structure": True},
        market={"venue": "BINANCE", "asset_class": "CRYPTO"},
        metadata={},
    )
    from smart_money.aggregate import compute_smart_money_mm
    _sizing = _plan_sizing(plan)
    mm_plan = compute_smart_money_mm(
        entry=entry, stop=stop, direction=direction,
        targets=targets, exit_weights=plan["ladder"].get("weights"),
        entry_weights=(), has_entry_2=False, entry_2=None,
        timeframe=tf, position_margin=float(_sizing["margin_usd"]))
    sl_info = dict(plan.get("sl_info") or {})
    ladder = copy.deepcopy(plan["ladder"])
    metadata = {
        "smart_money_aggregate": True,
        "smart_money_aggregate_schema": "SM_ALBROX_AGGREGATE_V3",
        "smart_money_ohlcv_source": "BINANCE",
        "aggregate_tier_label": "",
        "aggregate_style": style,
        "aggregate_style_meta": {"style": style},
        "aggregate_reversal_monitor_tf": "15m",
        "smart_money_mm": mm_plan,
        "aggregate_entry_low": float(min(entry, e2)),
        "aggregate_entry_high": float(max(entry, e2)),
        "aggregate_planned_entry": entry,
        "aggregate_entry_1": entry,
        "aggregate_entry_2": e2,
        "aggregate_entry_2_source": "SINGLE_ENTRY_20261227",
        "aggregate_entry_weights": [100.0],
        "aggregate_entry_blended": entry,
        "calibration_margin_usd": float(_sizing["margin_usd"]),
        "calibration_leverage": int(_sizing["leverage"]),
        "calibration_tier_label": str(_sizing["tier_label"]),
        "calibration_vol24_usd": float(plan.get("usd24") or 0.0),
        "aggregate_live_price": entry,
        "aggregate_trailing_stop_enabled": True,
        "aggregate_stop_meta": sl_info,
        "aggregate_stop_pct": round(risk / entry * 100.0, 2) if entry else 0.0,
        "aggregate_tp_sources": copy.deepcopy(plan.get("tp_sources") or []),
        "trigger_timeframe": tf,
        "timeframe": tf,
        "target_ladder": ladder,
        "initial_sl": stop,
        "original_sl": stop,
        "pattern_type": "SMART_MONEY_STRUCTURAL",
        "analysis_mode": "STRUCTURAL_SWING_SD_V3",
    }
    metadata["render_zones"] = copy.deepcopy(plan.get("render_zones") or [])
    metadata["smart_money_zones_locked"] = True
    # Owner unique-ID law (2026-12-29): the minted public ID rides the
    # chart candidate so the renderer's bottom-left footer stamps THIS
    # position's ID inside the canvas (never another card's).
    metadata["public_code"] = str(code or "")
    metadata["artifact_signal_id"] = str(code or "")
    # Frozen tool anchors (owner 2026-12-28): stamped at plan time; the
    # renderer's _stamp_tool_anchors uses setdefault, so these always win
    # and the tool can never drift between the entry and result renders.
    _tool = plan.get("tool") if isinstance(plan, Mapping) else None
    if isinstance(_tool, Mapping):
        for _k in ("tool_confirmation_ts", "confirmed_at", "tool_entry_ts",
                   "tool_right_ts", "tool_width_bars", "tool_geometry_schema"):
            if _tool.get(_k) is not None:
                metadata[_k] = _tool[_k]
    candidate.metadata = metadata
    return candidate


def render_albrox_chart(plan: Mapping[str, Any], bundle: Mapping[str, Any], *,
                        code: str, live_price: float = 0.0) -> bytes | None:
    """Render through the canonical VIVA renderer (the wallet-chart path).

    Retry ladder (owner 2026-12-28: many confirmations arrived WITHOUT
    a chart): a None from the canonical renderer is usually recoverable
    inside ALBROX -- attempt 1 full render, attempt 2 without the
    forming-candle append (a malformed forming row must not kill the
    chart), attempt 3 with pattern citations stripped (the honesty
    veto drops clipped geometry; the plain structural chart remains).
    All attempts stay on the canonical ALBROX pipeline -- the legacy
    flow chart remains banned.
    """
    from smart_money.albrox import AggregateCandidate, render_viva_chart

    tf = str(plan["tf"])
    live = float(live_price or 0.0)
    if live <= 0:
        try:
            live = float((bundle.get("ticker") or {}).get("live_price") or 0.0)
        except Exception:
            live = 0.0

    def _stamp(candidate) -> None:
        try:
            from smart_money.albrox import _stamp_tool_anchors
            frame = bundle.get(tf)
            md = getattr(candidate, "metadata", None)
            if not isinstance(md, dict) or not md.get("tool_confirmation_ts"):
                # Legacy plan without frozen anchors (opened before the
                # 2026-12-28 freeze): anchor to the LIVE forming candle
                # when the tape carries one, else the last closed bar.
                forming = bundle.get(f"forming_{tf}")
                stamp_frame = frame
                if forming is not None and forming.get("timestamp") is not None:
                    try:
                        import pandas as _pd

                        stamp_frame = _pd.DataFrame(
                            {"timestamp": [forming["timestamp"]]})
                    except Exception:
                        stamp_frame = frame
                if stamp_frame is not None:
                    _stamp_tool_anchors(candidate, stamp_frame, tf)
            elif frame is not None:
                # Frozen anchors already stamped from the plan; this
                # call is a setdefault no-op for timestamps.
                _stamp_tool_anchors(candidate, frame, tf)
        except Exception:
            pass

    for attempt in range(3):
        candidate = build_chart_candidate(plan, code=code)
        _stamp(candidate)
        bundle2 = dict(bundle)
        bundle2["ticker"] = {"live_price": live, "source": "OURBIT"}
        if attempt >= 1:
            bundle2.pop(f"forming_{tf}", None)
        if attempt >= 2:
            try:
                from smart_money.albrox import _PATTERN_META_KEYS

                md = getattr(candidate, "metadata", None)
                if isinstance(md, dict):
                    for _k in _PATTERN_META_KEYS:
                        md.pop(_k, None)
                    md["pattern_type"] = "SMART_MONEY_STRUCTURAL"
            except Exception:
                pass
        agg = AggregateCandidate(
            candidate=candidate, bundle=bundle2, trigger_timeframe=tf,
            pattern_name="", stop_price=float(plan["stop"]),
            targets=(float(plan["ladder"]["targets"][0]),
                     float(plan["ladder"]["targets"][1]),
                     float(plan["ladder"]["targets"][2])),
            ladder=copy.deepcopy(plan["ladder"]),
            score_key=())
        try:
            png = render_viva_chart(agg)
        except Exception:
            png = None
        if png:
            return png
    logger.warning("vsm_albrox_chart_render_none code=%s tf=%s", code, tf)
    return None
