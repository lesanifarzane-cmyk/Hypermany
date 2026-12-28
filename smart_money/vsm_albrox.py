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
                       klines_loader: Callable[..., Any]) -> dict[str, Any] | None:
    """Fetch 1h/4h/1d closed tapes via the flow klines loader."""
    bundle: dict[str, Any] = {}
    for tf in CHART_TFS:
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
    # Calibration 2026-12-27 (owner: remove second entry, refine entry
    # location): an extremely wide structural stop means the entry sits far
    # from invalidation — a risky location.  Reject this timeframe's plan
    # (another TF may still qualify; risk-based margin sizing handles the
    # merely-wide ones by shrinking size instead of moving the stop).
    if entry > 0 and (risk / entry) > 0.10:
        return None
    target_cands, all_trig_rz = collect_target_zones(
        bundle, tf, entry, direction, atr=atr,
        entry_low=entry, entry_high=entry)
    # TF purity (owner 2026-12-27): NOTHING from another timeframe may enter
    # the trigger-timeframe plan — HTF zones/swings are dropped from the
    # target ladder (render zones were already trigger-only).
    target_cands = [c for c in (target_cands or ()) if not c.get("is_htf")]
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
    return {
        "tf": tf, "frame": frame, "atr": atr, "stop": stop_val,
        "sl_info": sl_info, "ladder": ladder, "tp_sources": tp_sources,
        "matched_rz": matched_rz, "all_trig_rz": all_trig_rz,
        "base_score": base_score, "e2": entry, "risk": risk,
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
    bundle = load_albrox_frames(symbol, klines_loader=klines_loader)
    if bundle is None:
        return None

    evaluated: list[dict[str, Any]] = []
    for tf in PICK_TFS:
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
        return None
    evaluated.sort(key=lambda r: (r["base_score"], r["tf"] == "4h",
                                  r["tf"] == "1h"), reverse=True)
    best = evaluated[0]
    tf = best["tf"]


    stop_val = best["stop"]
    targets = [float(t) for t in (best["ladder"].get("targets") or ())]
    if not targets:
        return None
    _q_reason, _rr_tp1, _ev_r = quality_reject_for(
        entry, targets, float(best["risk"]))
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
    candidate.metadata = metadata
    return candidate


def render_albrox_chart(plan: Mapping[str, Any], bundle: Mapping[str, Any], *,
                        code: str, live_price: float = 0.0) -> bytes | None:
    """Render through the canonical VIVA renderer (the wallet-chart path)."""
    from smart_money.albrox import AggregateCandidate, render_viva_chart

    candidate = build_chart_candidate(plan, code=code)
    try:
        from smart_money.albrox import _stamp_tool_anchors
        frame = bundle.get(str(plan["tf"]))
        if frame is not None:
            _stamp_tool_anchors(candidate, frame, str(plan["tf"]))
    except Exception:
        pass
    live = float(live_price or 0.0)
    if live <= 0:
        try:
            live = float((bundle.get("ticker") or {}).get("live_price") or 0.0)
        except Exception:
            live = 0.0
    bundle2 = dict(bundle)
    bundle2["ticker"] = {"live_price": live, "source": "OURBIT"}
    agg = AggregateCandidate(
        candidate=candidate, bundle=bundle2, trigger_timeframe=str(plan["tf"]),
        pattern_name="", stop_price=float(plan["stop"]),
        targets=(float(plan["ladder"]["targets"][0]),
                 float(plan["ladder"]["targets"][1]),
                 float(plan["ladder"]["targets"][2])),
        ladder=copy.deepcopy(plan["ladder"]),
        score_key=())
    return render_viva_chart(agg)
