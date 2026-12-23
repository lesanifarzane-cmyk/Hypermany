"""Experimental detectors under R&D evaluation (not wired into live scanning).

P1234 — classic 1-2-3-4 reversal (Ross-style), adapted to the v7 candidate
framework (alert on structure break -> first POI retest -> closed-candle trigger).

Bullish sequence (SHORT mirrors it):
  Point 1: the low of a completed down-move (last pivot low of the leg)
  Point 2: the high of the upward correction
  Point 3: a higher low that fails to break Point 1
  Point 4: price closes above Point 2  => structural trigger level
Candidate POI is the broken Point-2 level (flip zone); entry still waits for
the first retest and a closed-candle confirmation, so the pattern plugs into
the existing lifecycle unchanged. Invalidation is owned by this pattern and
sits beyond Point 3 plus the standard price/tick buffer; no shared LocalBase or
percentage stop may replace it.
"""
from __future__ import annotations

from typing import List, Optional

import os

import numpy as np
import pandas as pd

from analysis.indicators import adx, atr, structure_bias
from analysis.models import EvidenceItem, SignalCandidate, generate_viva_public_code
from analysis.pattern_engine import PATTERN_FA as _PATTERN_FA
from analysis.volatility import atr_sma_value
from config import get_settings


def _n2(value: float) -> str:
    """Viva 09-17: message numbers max 2 decimals; sub-1 -> 2 sig digits."""
    value = float(value)
    absolute = abs(value)
    if absolute >= 1000:
        return f"{value:,.2f}"
    if absolute >= 100:
        s = f"{value:.2f}"
    elif absolute >= 1:
        s = f"{value:.3f}"          # Viva 09-17: 1-99 -> 3 decimals
    elif value == 0:
        return "0"
    else:
        import math as _math        # sub-$1 -> 4 significant digits
        s = f"{value:.{max(1, 3 - _math.floor(_math.log10(absolute)))}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"

from analysis.setups_v7 import (
    SETUP_NAMES,
    SETUP_NAMES_FA,
    _base_candidate,
    _direction,
    _ensure_frames,
    _liquidity_protected_invalidation,
    _setup_stop_spec,
    _structural_targets,
    confirm_timeframe,
    confirm_timeframe_for_pattern,
    timeframe_profile,
    pivots,
)
from data.fetcher import MarketBundle

SETUP_NAMES["P1234"] = "1-2-3-4 Reversal + Point-2 Break Retest"
SETUP_NAMES_FA["P1234"] = "الگوی برگشتی ۱-۲-۳-۴ و اولین پولبک به نقطه ۲"
SETUP_NAMES["ALBROX"] = "ALBROX Spike Reclaim + Base + Pinbar"
SETUP_NAMES_FA["ALBROX"] = "ALBROX | اسپایک، بازپس‌گیری، بیس و پین‌بار"
SETUP_NAMES["PINWALLQ"] = "Pinwall Quality v1"
SETUP_NAMES_FA["PINWALLQ"] = "PINWALL Quality | کیفیت، موقعیت و کامپرشن"

# Observability only: counts of pinbar candidates the polarity gate rejected
# in the current scan process, keyed by PolarityVerdict.reason (NO_ZONE,
# UNDER_SUPPLY, ABOVE_DEMAND...). main.py logs+resets this each discovery scan.
POLARITY_REJECTS: dict = {}
# Pins the gate wanted to drop but the legacy location rule (FVG/ctx-zone)
# re-accepted without touching a counter-polarity wall. Same logging lifecycle.
POLARITY_RECOVERS: dict = {}


def drain_polarity_rejects() -> dict:
    """Return and clear the polarity-gate rejection tally (used by diagnostics)."""
    out = dict(POLARITY_REJECTS)
    POLARITY_REJECTS.clear()
    return out


def drain_polarity_recovers() -> dict:
    out = dict(POLARITY_RECOVERS)
    POLARITY_RECOVERS.clear()
    return out


def drain_pinval_admission_rejects() -> dict:
    """Return and clear setup-owned admission rejects for one scan pulse."""
    out = dict(PINVAL_ADMISSION_REJECTS)
    PINVAL_ADMISSION_REJECTS.clear()
    return out


def _find_1234(df, direction: str) -> Optional[dict]:
    ph, pl = pivots(df, 3, 3)
    atr_now = atr_sma_value(df, 14)
    if atr_now <= 0:
        return None
    highs_needed, lows_needed = (2, 3) if direction == "SHORT" else (3, 2)
    if len(ph) < highs_needed or len(pl) < lows_needed:
        return None
    fresh_from = max(0, len(df) - 90)  # only freshly completed patterns matter

    if direction == "LONG":
        outer, inner = pl, ph  # p1/p3 are lows, p2 is the correction high
        order_ok = lambda p1, p2, p3: p1["price"] < p3["price"] < p2["price"]
        height_of = lambda p1, p2: p2["price"] - p1["price"]
        retrace_of = lambda p1, p2, p3: (p3["price"] - p1["price"]) / max(height_of(p1, p2), 1e-12)
        broken = lambda close, lvl, a: close > lvl + 0.05 * a
    else:
        outer, inner = ph, pl
        order_ok = lambda p1, p2, p3: p2["price"] < p3["price"] < p1["price"]
        height_of = lambda p1, p2: p1["price"] - p2["price"]
        retrace_of = lambda p1, p2, p3: (p1["price"] - p3["price"]) / max(height_of(p1, p2), 1e-12)
        broken = lambda close, lvl, a: close < lvl - 0.05 * a

    for p3 in reversed(outer[-3:]):
        if p3["index"] < fresh_from:
            continue  # stale structure; the market has moved on
        middles = [p for p in inner if p["index"] < p3["index"]]
        if not middles:
            continue
        p2 = middles[-1]
        firsts = [p for p in outer if p["index"] < p2["index"]]
        if not firsts:
            continue
        p1 = firsts[-1]
        height = height_of(p1, p2)
        if height < 0.8 * atr_now:
            continue
        if not order_ok(p1, p2, p3):
            continue
        ratio = retrace_of(p1, p2, p3)
        if not (0.05 <= ratio <= 0.70):
            continue
        level = float(p2["price"])
        for i in range(p3["index"] + 1, len(df)):
            if broken(float(df["close"].iloc[i]), level, atr_now):
                touches = sum(
                    1 for j in range(i + 1, len(df))
                    if float(df["low"].iloc[j]) <= level + 0.18 * atr_now
                    and float(df["high"].iloc[j]) >= level - 0.18 * atr_now
                )
                if touches > 0:
                    break  # mitigated; search an older triple instead
                return {
                    "p1": p1, "p2": p2, "p3": p3, "break_index": i,
                    "level": level, "height": height, "ratio": ratio,
                }
    return None


def detect_pattern_1234(bundle: MarketBundle, style: str) -> Optional[SignalCandidate]:
    context_tf, middle_tf, trigger_tf = timeframe_profile(style)
    if str(trigger_tf or "").strip().lower() == "1d":
        return None
    if not _ensure_frames(bundle, (context_tf, middle_tf, trigger_tf)):
        return None
    context = structure_bias(bundle.get(context_tf), 5)
    if context["bias"] not in ("BULLISH", "BEARISH"):
        return None
    direction = _direction(context["bias"])
    trigger_df = bundle.get(trigger_tf)
    found = _find_1234(trigger_df, direction)
    if not found:
        return None
    # Optional regime filter: reversal patterns need directional energy, not chop.
    settings = get_settings()
    min_adx = float(getattr(settings, "p1234_min_adx", 0.0) or 0.0)
    if min_adx > 0:
        adx_now = float(adx(trigger_df, 14).iloc[-1])
        if not np.isfinite(adx_now) or adx_now < min_adx:
            return None
    atr_now = atr_sma_value(trigger_df, 14)
    level = found["level"]
    poi = {
        "bottom": level - 0.18 * atr_now,
        "top": level + 0.18 * atr_now,
        "touches": 0,
        "type": "P1234 POINT-2 FLIP",
    }
    p1, p3 = found["p1"], found["p3"]
    detail = (
        f"ساختار برگشتی ۱-۲-۳-۴ کامل شد: نقطه ۱ در {_n2(p1['price'])}، نقطه ۲ (سقف/کف اصلاح) در {_n2(level)} "
        f"و نقطه ۳ در {_n2(p3['price'])} که نتوانست نقطه ۱ را بشکند. قیمت سطح نقطه ۲ را با Close شکسته است؛ "
        f"ورود فقط پس از اولین بازگشت به سطح شکسته و تشکیل کندل تأیید بررسی می‌شود."
    )
    special = EvidenceItem(
        "p1234", "الگوی ۱-۲-۳-۴ و شکست نقطه ۲", detail, True, 2,
        level=level, timeframe=trigger_tf,
    )
    impulse = {
        "index": found["break_index"],
        "level": level,
        "valid": True,
        "direction": context["bias"],
        "body_atr": 0.8,
        "volume_ratio": 1.0,
    }
    stop_spec = _setup_stop_spec(
        "P1234", trigger_df, direction, poi, event={"p3": p3},
        trigger_tf=trigger_tf)
    if not stop_spec:
        return None
    candidate = _base_candidate(
        bundle, style, "P1234", direction, context_tf, trigger_tf, context, poi, impulse,
        special, "p1234_break", True, stop_spec=stop_spec,
    )
    if candidate:
        candidate.metadata.update({
            "p1234_p1": float(p1["price"]),
            "p1234_p2": level,
            "p1234_p3": float(p3["price"]),
            "p1234_ratio": round(float(found["ratio"]), 3),
        })
    return candidate


# ---------------------------------------------------------------------------
# TLBREAK — channel/trendline breakout (CryptoCove-style)
#
# LONG: descending resistance line through the two most recent pivot HIGHS of
# the context TF (each lower than the previous). A candidate is created while
# price is NEAR the line (pre-break watch) or has JUST closed through it. The
# entry zone hugs the broken line, so the engine's own lifecycle yields exactly
# the two alerts the style calls for:
#   1. "approaching" alert when price nears the line (نزدیک به شکست)
#   2. confirmation when a candle CLOSES beyond the zone (شکست معتبر با Close)
# Targets are measured-move fractions of the channel height (TP1 = 45%,
# TP2 = 70% of the height), per the "smaller, higher-probability targets"
# directive. SHORT mirrors it on an ascending support line through pivot lows.
# ---------------------------------------------------------------------------


def _fit_channel_line(df, direction: str) -> Optional[dict]:
    """Active trendline + parallel channel bound from context-TF pivots."""
    ph, pl = pivots(df, 3, 3)
    n = len(df)
    if n < 60:
        return None
    atr_now = atr_sma_value(df, 14)
    if atr_now <= 0:
        return None
    pts = ph if direction == "LONG" else pl
    if len(pts) < 2:
        return None
    a, b = pts[-2], pts[-1]
    if b["index"] - a["index"] < 8:
        return None  # line flanks too close together = local noise
    if direction == "LONG" and not (b["price"] < a["price"]):
        return None  # resistance must be descending
    if direction == "SHORT" and not (b["price"] > a["price"]):
        return None  # support must be ascending
    slope = (b["price"] - a["price"]) / (b["index"] - a["index"])

    def line_at(i: float) -> float:
        return b["price"] + slope * (i - b["index"])

    touches = sum(
        1 for p in pts[:-2]
        if abs(p["price"] - line_at(p["index"])) <= 0.35 * atr_now
    )
    opp = pl if direction == "LONG" else ph
    window = [p for p in opp if p["index"] > a["index"]]
    if not window:
        return None
    anchor = (min if direction == "LONG" else max)(window, key=lambda p: p["price"])

    def bound_at(i: float) -> float:
        return anchor["price"] + slope * (i - anchor["index"])

    height = (line_at(n - 1) - bound_at(n - 1)) if direction == "LONG" else (bound_at(n - 1) - line_at(n - 1))
    if height < 1.5 * atr_now or height > 25 * atr_now:
        return None  # meaningless width or crossed/wrong fit
    return {
        "a": a, "b": b, "anchor": anchor, "slope": slope,
        "line_now": line_at(n - 1), "line_prev": line_at(n - 2),
        "bound_now": bound_at(n - 1), "height": height,
        "touches": touches, "atr": atr_now,
    }


def _intrabar_base(bundle: MarketBundle, context_df, trigger_tf: str, direction: str) -> Optional[dict]:
    """Entry base INSIDE the break candle, per Viva's model.

    A strong context-candle breakout (e.g. 1D green candle through the line)
    contains a lower-TF base (consolidation) in its first portion; price
    explodes from that base and, on pullback, usually revisits the BASE — not
    the broken line. The entry zone is that base cluster on the trigger TF.
    """
    trigger_df = bundle.get(trigger_tf)
    if trigger_df is None or len(trigger_df) < 6:
        return None
    candle_open_ts = context_df["timestamp"].iloc[-1]
    inside = trigger_df[trigger_df["timestamp"] >= candle_open_ts]
    if len(inside) < 3:
        # fall back: lower (LONG) / upper (SHORT) 30% of the break candle range
        row = context_df.iloc[-1]
        lo, hi = float(row["low"]), float(row["high"])
        if direction == "LONG":
            return {"bottom": lo, "top": lo + 0.30 * (hi - lo), "kind": "FALLBACK_WICK"}
        return {"bottom": hi - 0.30 * (hi - lo), "top": hi, "kind": "FALLBACK_WICK"}
    n_in = len(inside)
    head = inside.iloc[: max(2, int(n_in * 0.6))]  # consolidation portion before the thrust
    lo = float(head["low"].min())
    hi = float(head["high"].max())
    atr_t = atr_sma_value(trigger_df, 14)
    if atr_t <= 0 or hi - lo <= 0:
        return None
    if hi - lo > 1.6 * atr_t:
        # consolidation too wide to be a base; take the cluster around the
        # densest body region instead
        body_mid = (head["open"] + head["close"]) / 2.0
        center = float(body_mid.median())
        lo, hi = center - 0.5 * atr_t, center + 0.5 * atr_t
    return {"bottom": lo, "top": hi, "kind": "INTRABAR_BASE", "bars": n_in}


def plan_already_past_target(direction: str, close: float, tp1: float) -> bool:
    """R99q40e MINT-DISTANCE LAW — «چرا هشدار نمیاد» half two.

    Measured on his ZEC card (viva-ZEC-SW-TLBREAK-10210301-18AF, minted
    2026-10-21T03:01:46Z): the TLBREAK LONG plan was entry 1147.6914 /
    TP1 1159.168 / TP2 1205.076 while the tape closed at 1260.58 — the FIRST
    target was already 100 points behind the market when the card was born.
    A watch whose own first target is behind price is not a plan; it is a
    post-mortem. RENDERUSDT, minted four minutes later, was fine (close 1.851
    vs TP1 1.8625) and did confirm.

    The rule is the mint-time twin of `ENTRY_AFTER_TARGET`: never publish a
    chain whose first target is already on the wrong side of the live close.
    """
    try:
        c, t = float(close), float(tp1)
    except Exception:
        return False
    if c <= 0 or t <= 0:
        return False
    return (c >= t) if str(direction).upper() == "LONG" else (c <= t)


def detect_viva_tlbreak(bundle: MarketBundle, style: str) -> Optional[SignalCandidate]:
    """Live-paper adapter for isolated Viva-TLBREAK v1.

    Existing strategies are untouched. This creates a WATCH candidate only
    after validated geometry and a closed trigger breakout; generic lifecycle
    then waits for the configured retest/5M confirmation.
    """
    from analysis.viva_tlbreak import (
        build_pattern_plan, classify_pattern, classify_pattern_detailed, fit_two_pivot_watch,
        assess_projected_breakout, score_confluences, structure_score,
        pattern_length_ok, pattern_geometry_ok, recent_failed_breakout_penalty,
    )
    from analysis.tlbreak import fit_tlbreak_validated_line
    structure_tf, refine_tf, trigger_tf = timeframe_profile(style)
    if str(trigger_tf or "").strip().lower() == "1d":
        return None
    if not _ensure_frames(bundle, (structure_tf, refine_tf, trigger_tf)):
        return None
    structure_df, refine_df, trigger_df = bundle.get(structure_tf), bundle.get(refine_tf), bundle.get(trigger_tf)
    upper = fit_tlbreak_validated_line(refine_df, "HIGH")
    lower = fit_tlbreak_validated_line(refine_df, "LOW")
    if upper is None and lower is None:
        # Two-pivot preview: visible chart watch only, never lifecycle/entry.
        for direction, side in (("LONG", "HIGH"), ("SHORT", "LOW")):
            watch = fit_two_pivot_watch(refine_df, side)
            if watch is None:
                continue
            line_price = watch.price_at(len(refine_df) - 1)
            atr_watch = atr_sma_value(trigger_df, 14)
            if atr_watch <= 0:
                continue
            _watch_entry = float(trigger_df["close"].iloc[-1])
            try:
                _watch_highs, _watch_lows = pivots(
                    refine_df.reset_index(drop=True), 3, 3)
                _watch_points = (_watch_lows if direction == "LONG"
                                 else _watch_highs)
                _watch_points = [p for p in _watch_points if (
                    (direction == "LONG" and 0 < float(p["price"]) < _watch_entry)
                    or (direction == "SHORT" and float(p["price"]) > _watch_entry))]
                if not _watch_points:
                    continue
                _watch_pivot = _watch_points[-1]
                _watch_anchor = float(_watch_pivot["price"])
                from analysis.trade_management import structural_buffer
                _watch_buffer = float(structural_buffer(
                    _watch_anchor, dict(bundle.ticker or {})))
                _watch_stop = (_watch_anchor - _watch_buffer if direction == "LONG"
                               else _watch_anchor + _watch_buffer)
            except Exception:
                continue
            candidate = SignalCandidate(
                signal_id=f"viva-vtlwatch-{bundle.symbol}-{trigger_tf}-{str(trigger_df['timestamp'].iloc[-1])[:16]}",
                symbol=bundle.symbol, style=str(style).upper(), setup_code="TLBREAK",
                setup_name="VIVA TLBREAK 2-Pivot Watch", strategy_fa="VIVA-TLBREAK | خط دوپیوتی در انتظار اعتبار", direction=direction,
                score=6, status="EDUCATIONAL", entry_zone_bottom=line_price-.15*atr_watch,
                entry_zone_top=line_price+.15*atr_watch, planned_entry=_watch_entry,
                sl=float(_watch_stop), tp1=0.0, tp2=0.0, rr_tp1=0.0, rr_tp2=0.0,
                bias="BULLISH" if direction=="LONG" else "BEARISH", trigger_timeframe=trigger_tf,
                mandatory_gates={"viva_watch_only": False},
            )
            candidate.metadata.update({
                "stop_owner": "TLBREAK_DETECTOR",
                "stop_owner_policy": "TLBREAK_WATCH_LAST_SWING",
                "stop_owner_locked": True,
                "detector_stop": float(_watch_stop),
                "detector_stop_entry": float(_watch_entry),
                "stop_anchor": float(_watch_anchor),
                "stop_anchor_kind": "TLBREAK_WATCH_LAST_SWING",
                "stop_anchor_index": int(_watch_pivot.get("index", -1) or -1),
                "stop_anchor_tf": str(refine_tf).lower(),
                "stop_buffer": float(_watch_buffer),
                "stop_contract_version": "SETUP_OWNED_V1",
            })
            _px = _watch_entry
            _dist = abs(_px - line_price) / atr_watch
            candidate.evidence = [
                EvidenceItem("tl_watch", "اعتبار خط دوپیوتی", f"خط از ۲ پیوتِ معتبر روی {refine_tf} ساخته شده؛ هر دو پیوت در جهتِ سناریو تست شده‌اند. این نسخه هنوز «در انتظار اعتبار» است و با یک کلوزِ معتبرِ فراتر از خط به ستاپ تمام‌عیار تبدیل می‌شود.", False, 1, level=line_price, timeframe=refine_tf),
                EvidenceItem("tl_position", "موقعیت قیمت نسبت به خط", f"قیمت فعلی {_n2(_px)} در فاصله‌ی {_dist:.2f} ATR از خطِ {_n2(line_price)} است؛ شرط تأیید: یک کلوزِ معتبر فراتر از خط در جهت سناریو (پولبک شرط نیست).", False, 1, level=line_price, timeframe=trigger_tf),
            ]
            candidate.warnings = [
                "این تحلیل تا بسته‌شدنِ یک کندلِ تأییدیِ معتبر، دستور ورود نیست.",
                f"عبور معتبر قیمت از {_n2(candidate.sl)} سناریوی تحلیلی را باطل می‌کند.",
            ]
            try:  # CHART-8: the WATCH chart paints zones/patterns like every setup
                from analysis.render_kit import enrich_render
                enrich_render(candidate, trigger_df,
                              htf_df=bundle.get("4h") or bundle.get("1h"))
                # ── R99q23 TLBREAK (its own file): the single-trendline lane
                # stamps its line's state (FRESH_BREAK / RETEST_BE / TOUCH /
                # REJECTED / COMPRESSION) + the trigger-TF candle evidence.
                try:
                    from analysis.pattern_law import engine_stamp as _es23
                    _es23(candidate.metadata, trigger_df, "TLBREAK")
                except Exception as _e23x:
                    print(f"TLBREAK engine stamp warning: {_e23x}")
            except Exception:
                pass
            candidate.metadata.update({"strategy_variant":"TLBREAK_NATIVE",
                                       "public_family": "Alborox-TLB",
                                       "public_board": "Alborox-TLB",
                                       "viva_state_machine_contract": "TLBREAK_EDGE_V1",
                                       "viva_state":"S0_WATCH","viva_pattern":"TWO_PIVOT_WATCH","viva_watch_line":line_price,"viva_touch_count":2,"viva_watch_points":[dict(watch.first),dict(watch.last)],"public_code":generate_viva_public_code("TLBREAK", style),
                                       "confirm_tf": confirm_timeframe_for_pattern(structure_tf, style, trigger_tf),
                                       "touched": False})
            try:
                from analysis.tlbreak import attach_tlbreak_validated_line
                attach_tlbreak_validated_line(candidate, watch, refine_df, side=side,
                                                  pattern_tf=refine_tf)
            except Exception as _render_exc:
                print(f"TLBREAK watch serialization warning {getattr(bundle, 'symbol', '?')}: {_render_exc}")
            return candidate
        return None
    atr_t = atr_sma_value(trigger_df, 14)
    if atr_t <= 0:
        return None
    for direction, line in (("LONG", upper), ("SHORT", lower)):
        if line is None:
            continue
        breakout = assess_projected_breakout(trigger_df, line, direction)
        if breakout is None or not breakout.passed:
            continue
        geometry_ok, _geometry_pattern = pattern_geometry_ok(upper, lower, len(refine_df) - 1)
        pattern = classify_pattern_detailed(upper, lower, len(refine_df) - 1)
        # ── Viva 09-23/24 (wedge NATURE law, verbatim): «رایزینگ وج ماهیت
        # نزولی داره … با شکست کف و کلوز زیرش تایید میشه». LONG-out-of-rising
        # / SHORT-out-of-falling is counter-nature and never becomes a signal.
        # Viva Universal Breakout Law: A confirmed close-break in the breakout direction
        # is ALWAYS tradeable (CHoCH UP on rising wedge / CHoCH DOWN on falling wedge)
        # when a valid displacement breakout bar is closed beyond the line!
        _is_counter_wedge = (pattern == "WEDGE_RISING" and direction == "LONG") or                             (pattern == "WEDGE_FALLING" and direction == "SHORT")
        if _is_counter_wedge and not (breakout.passed and breakout.beyond_atr >= 0.15):
            continue
        if not geometry_ok or not pattern_length_ok(line, style):
            continue
        failed_penalty = recent_failed_breakout_penalty(trigger_df, line, direction)
        plan = build_pattern_plan(refine_df, upper, lower, direction)
        if plan is None:
            continue
        poi = {"bottom": breakout.line_price - .15 * atr_t, "top": breakout.line_price + .15 * atr_t, "touches": 0, "type": f"VIVA {pattern} BREAK/RETEST"}
        bias = structure_bias(structure_df, 5)
        context = {"bias": bias.get("bias", "NEUTRAL")}
        special = EvidenceItem("viva_tlbreak", "شکست ساختاری - VIVA-TLBREAK", f"سطح {pattern} با {line.touch_count} پیوت تاییدشده و خطای فیت {line.fit_residual_atr:.2f} ATR؛ کلوز شکست {breakout.beyond_atr:.2f} ATR بیرون خط است.", True, 2, level=breakout.line_price, timeframe=refine_tf)
        impulse = {"index": len(trigger_df)-1, "level": breakout.line_price, "valid": True, "direction": "BULLISH" if direction=="LONG" else "BEARISH", "body_atr": breakout.body_atr, "volume_ratio": 1.0}
        # Resolve TLBREAK invalidation before the common builder runs.  Letting
        # that builder mint a generic stop first could reject/clamp the setup
        # before the detector got a chance to install its real pattern swing.
        _tl_entry = (float(poi["bottom"]) + float(poi["top"])) / 2.0
        _pattern_anchor = float(plan.stop_anchor or 0.0)
        if not ((direction == "LONG" and 0 < _pattern_anchor < _tl_entry)
                or (direction == "SHORT" and _pattern_anchor > _tl_entry > 0)):
            continue
        _zone_far_edge = float(poi["bottom"] if direction == "LONG" else poi["top"])
        if ((direction == "LONG" and _zone_far_edge < _pattern_anchor)
                or (direction == "SHORT" and _zone_far_edge > _pattern_anchor)):
            _final_tl_anchor = _zone_far_edge
            _final_tl_anchor_kind = "TLBREAK_RETEST_ZONE_FAR_EDGE"
        else:
            _final_tl_anchor = _pattern_anchor
            _final_tl_anchor_kind = str(
                getattr(plan, "stop_anchor_kind", "")
                or "TLBREAK_PATTERN_LAST_SWING")
        _tl_stop_spec = {
            "owner": "TLBREAK_DETECTOR",
            "policy": "TLBREAK_PATTERN_SWING",
            "anchor": float(_final_tl_anchor),
            "anchor_kind": _final_tl_anchor_kind,
            "anchor_index": -1,
            "anchor_tf": str(refine_tf).lower(),
            "zone_far_edge": _zone_far_edge,
            "setup_code": "TLBREAK",
        }
        candidate = _base_candidate(
            bundle, style, "TLBREAK", direction, structure_tf, trigger_tf,
            context, poi, impulse, special, "viva_tlbreak_geometry", True,
            stop_spec=_tl_stop_spec,
        )
        if candidate is None:
            continue
        confluence = score_confluences(structure_df, refine_df, trigger_df, direction, retest_score=0.0)
        viva_score = structure_score(line) + breakout.score + confluence.total + failed_penalty
        candidate.metadata.pop("stop_clamped", None)
        final_target = plan.structural_target or plan.measured_target
        # Viva 09-17 (XRP complaint: 15m setup announced a 24%-away final
        # target): a target must stay believable inside the trigger TF's own
        # horizon — global doctrine picks the NEAREST credible opposing
        # liquidity, not a distant weekly magnet. Beyond 25x trigger-ATR the
        # pattern's own measured projection represents the trade instead.
        try:
            _tatr = atr_sma_value(trigger_df, 14) or 0.0
        except Exception:
            _tatr = 0.0
        if _tatr > 0 and abs(final_target - candidate.planned_entry) > 25.0 * _tatr:
            _mt = float(plan.measured_target or 0.0)
            _mt_ok = ((direction == "LONG" and _mt > candidate.planned_entry)
                      or (direction == "SHORT" and _mt < candidate.planned_entry))
            if _mt_ok and abs(_mt - candidate.planned_entry) <= 25.0 * _tatr:
                final_target = _mt
        if (direction == "LONG" and final_target <= candidate.planned_entry) or (direction == "SHORT" and final_target >= candidate.planned_entry):
            continue
        risk = abs(candidate.planned_entry - candidate.sl)
        rr_final = abs(final_target - candidate.planned_entry) / max(risk, 1e-12)
        # Viva 09-20: the R:R floor no longer gates this setup (round 11:
        # «فرمول ریسک به ریوارد … اصلا اهمیت نداره»); only geometry must hold.
        # The path is the structural/measured level, clamped by the TF ceiling,
        # and TP1 sits one third of the way (three-part split).
        try:
            from analysis.trade_management import doctrine_path
            _path, _src = doctrine_path(candidate.planned_entry, trigger_tf,
                                        level=float(final_target or 0.0))
            if _path > 0:
                final_target = candidate.planned_entry + (
                    _path if direction == "LONG" else -_path)
        except Exception:
            pass
        candidate.tp2 = float(final_target)
        candidate.tp1 = float(candidate.planned_entry
                              + (final_target - candidate.planned_entry) / 3.0)
        candidate.rr_tp1 = abs(candidate.tp1 - candidate.planned_entry) / max(risk, 1e-12)
        candidate.rr_tp2 = rr_final
        # ── R99q40e: the plan must be ahead of the market, not behind it.
        try:
            if plan_already_past_target(direction, float(trigger_df["close"].iloc[-1]), candidate.tp1):
                print(f"TLBREAK mint skipped {bundle.symbol} {trigger_tf} {direction}: "
                      f"close {float(trigger_df['close'].iloc[-1]):.8g} already past TP1 "
                      f"{float(candidate.tp1):.8g}")
                continue
        except Exception:
            pass
        candidate.score = min(10, max(0, round(viva_score)))
        # Counter trend is allowed only after the lifecycle gets full retest/BOS.
        candidate.mandatory_gates["htf_alignment"] = True  # counter-trend is enforced by retest/BOS lifecycle, not a dead gate
        candidate.mandatory_gates["viva_tlbreak_geometry"] = True
        candidate.strategy_fa = f"VIVA-TLBREAK | شکست {pattern} در انتظار Retest و BOS پنج‌دقیقه"
        from analysis.viva_tlbreak_state import VivaTLState
        # R31.7: stable alert lineage = the broken line's defining pivots
        try:
            from analysis.pattern_engine import alert_lineage_key as _alk
            _identity_pair = (getattr(line, "defining_points", ())
                              or line.points)
            _lk = _alk("TLBREAK", bundle.symbol, trigger_tf, refine_tf,
                       "upper" if direction == "LONG" else "lower", direction,
                       [dict(p) for p in _identity_pair], True)
            if _lk:
                candidate.metadata["alert_lineage_key"] = _lk
        except Exception:
            pass
        candidate.metadata.update({
            "strategy_variant": "TLBREAK_NATIVE",
            "public_family": "Alborox-TLB",
            "public_board": "Alborox-TLB",
            "viva_state_machine_contract": "TLBREAK_EDGE_V1",
            # r60.6: TLBREAK breaks carry the same direction contract — the
            # counter-trend touch-veto may never eat a validated break
            # («همه این ۳ ستاپها جهت شکست رو تایید بکنن»).
            "break_direction": "UP" if direction == "LONG" else "DOWN",
            "viva_state_machine": VivaTLState(stage="S2_BREAKOUT").payload(),
            # Confirm TF bars: give the retest→rejection→micro-BOS sequence room
            # to complete (previously 16/24 on a lower TF expired too quickly).
            "viva_retest_window_bars": 32 if str(style).upper() == "SWING" else 24,
            "viva_pattern": pattern,
            "viva_touch_count": line.touch_count, "viva_fit_error_atr": line.fit_residual_atr,
            "viva_break_line": breakout.line_price, "viva_breakout_score": breakout.score,
            "viva_breakout_body_atr": breakout.body_atr, "viva_counter_trend": confluence.counter_trend,
            "viva_confluence_score": confluence.total, "viva_confluence": list(confluence.reasons),
            "viva_structure_score": structure_score(line), "viva_failed_breakout_penalty": failed_penalty,
            "viva_final_score": viva_score,
            # ``viva_stop_anchor`` remains the legacy executable-stop field;
            # SETUP_OWNED_V1 metadata written by _base_candidate records the
            # unbuffered pattern/zone reason separately.
            "viva_stop_anchor": candidate.sl, "viva_measured_target": plan.measured_target,
            "viva_final_target": final_target,
            "viva_structural_target": plan.structural_target, "viva_state": "S2_BREAKOUT_CLOSED",
            "tl_context_tf": refine_tf, "tl_pattern": pattern,
            "pattern_type": pattern,
            # Viva 2026-09-16: pattern names speak Persian in messages
            # («HORIZONTAL_SR در تایم ۱ ساعته...» scrambles the RTL line).
            "tl_pattern_fa": _PATTERN_FA.get(pattern, pattern),
            "tl_line": breakout.line_price, "tl_touches": line.touch_count,
            "viva_upper_points": [dict(p) for p in (upper.points if upper else ())],
            "viva_lower_points": [dict(p) for p in (lower.points if lower else ())],
            "viva_breakout_line": breakout.line_price,
            "viva_retest_zone": [poi["bottom"], poi["top"]],
        })
        try:
            from analysis.render_kit import enrich_render as _er_tl
            _er_tl(candidate, trigger_df, htf_df=bundle.get("4h") or bundle.get("1h"))
            # ── R99q24 (the audit's REF-003): the MAIN validated-break path of
            # TLBREAK must carry the same law stamp as the WATCH branch — the
            # published CONFIRMED/ENTRY candidate is the one users trade, and
            # it was leaving law_state/law_slug empty (visible in production:
            # BCH 15m TLBREAK 21:48 → law_state=None).
            try:
                from analysis.pattern_law import engine_stamp as _es24
                _es24(candidate.metadata, trigger_df, "TLBREAK")
            except Exception as _e24t:
                print(f"TLBREAK main-path stamp warning: {_e24t}")
        except Exception:
            pass
        try:
            from analysis.tlbreak import (attach_tlbreak_validated_line,
                                          attach_tlbreak_validated_pair)
            attach_tlbreak_validated_pair(candidate, upper, lower, refine_df,
                                          slug=pattern, pattern_tf=refine_tf)
            # A legitimate one-sided break must not disappear merely because
            # the opposite rail is not paintable.  Preserve the exact traded
            # edge; never fit a replacement pair in the renderer.
            if not isinstance(candidate.metadata.get("tlbreak_display_pattern"), dict):
                attach_tlbreak_validated_line(
                    candidate, line, refine_df,
                    side="HIGH" if direction == "LONG" else "LOW",
                    pattern_tf=refine_tf)
        except Exception as _render_exc:
            print(f"TLBREAK geometry serialization warning {getattr(bundle, 'symbol', '?')}: {_render_exc}")
        if not isinstance(candidate.metadata.get("tlbreak_display_pattern"), dict):
            # Keep the detector row for diagnostics/lifecycle accounting, but
            # the publication geometry gate will suppress every chart-bearing
            # stage.  Detection must not be rewritten merely to hide a render
            # contract failure.
            candidate.metadata["geometry_publication_blocked"] = \
                "TLBREAK_VALIDATED_EDGE_NOT_PAINTABLE"
            print(f"TLBREAK geometry unavailable {getattr(bundle, 'symbol', '?')}: "
                  "validated trade edge is not paintable")
        return candidate
    return _tlbreak_rejection_scalp(bundle, style, refine_df, refine_tf,
                                    upper, lower, trigger_df, trigger_tf)


_PARENT_TF_1009 = {"5m": "15m", "15m": "1h", "30m": "1h", "1h": "4h",
                  "2h": "4h", "4h": "1d"}


def _parent_countertrend_1009(bundle, trigger_tf, direction) -> bool:
    """10-09 PINWALL ROUTING: the MTF gate's own counter-trend definition
    (parent-TF 30-bar slope vs the trade direction — quality_engine law (a))
    evaluated at DETECTION time. Fail-closed False (unknown → old class)."""
    try:
        _ptf = _PARENT_TF_1009.get(str(trigger_tf or "").lower())
        if not _ptf:
            return False
        _pdf = bundle.get(_ptf)
        if _pdf is None or len(_pdf) < 40:
            return False
        _pc = float(_pdf["close"].iloc[-1])
        _pc0 = float(_pdf["close"].iloc[-30])
        _d = str(direction or "").upper()
        return (_d == "LONG" and _pc < _pc0) or (_d == "SHORT" and _pc > _pc0)
    except Exception:
        return False


def _tlbreak_rejection_scalp(bundle, style, refine_df, refine_tf,
                             upper, lower, trigger_df, trigger_tf):
    """r60 rejection lane (Viva 09-29 §6, verbatim): price taps the trendline,
    NO break happens and the candle rejects — the return leg may confirm a
    COUNTER-TREND SCALP through the TOHOM illusion engine only (sub-TF
    directional closes + rising volume + confirming candle pattern), with
    sensible scalp geometry: stop behind the rejection wick, targets inside
    the trigger-TF band. His candle vocabulary (pin/engulfing) is the anatomy
    of THIS event only — it never vetoes a real break (breaks carry no
    anatomy gate; fast lane untouched)."""
    settings = get_settings()
    if not getattr(settings, "viva_tlbreak_enabled", False):
        return None
    if trigger_df is None or len(trigger_df) < 8 or refine_df is None or len(refine_df) < 20:
        return None
    if upper is None and lower is None:
        return None
    atr_t = atr_sma_value(trigger_df, 14)
    if atr_t <= 0:
        return None
    row, prev = trigger_df.iloc[-1], trigger_df.iloc[-2]
    from analysis.trade_management import structural_buffer, clamp_path_to_band
    from analysis.models import generate_viva_public_code
    from analysis.pattern_engine import alert_lineage_key
    pattern_n = len(refine_df) - 1
    for line, direction in ((upper, "SHORT"), (lower, "LONG")):
        if line is None:
            continue
        lvl = float(line.price_at(pattern_n))
        close = float(row["close"])
        # the line must still sit on the correct side (resistance above / support below)
        if direction == "SHORT" and lvl <= close + 0.05 * atr_t:
            continue
        if direction == "LONG" and lvl >= close - 0.05 * atr_t:
            continue
        tap = (float(row["high"]) >= lvl - 0.15 * atr_t) if direction == "SHORT" \
            else (float(row["low"]) <= lvl + 0.15 * atr_t)
        if not tap:
            continue
        inside = (close < lvl - 0.10 * atr_t) if direction == "SHORT" \
            else (close > lvl + 0.10 * atr_t)
        if not inside:
            continue  # no rejection yet — a break may be forming; not this lane
        prev_inside = (float(prev["close"]) < lvl) if direction == "SHORT" \
            else (float(prev["close"]) > lvl)
        if not prev_inside:
            continue  # the line was already closed through → break domain
        rng = max(float(row["high"]) - float(row["low"]), 1e-12)
        body = abs(close - float(row["open"]))
        body_top = max(float(row["open"]), close)
        body_bottom = min(float(row["open"]), close)
        if direction == "SHORT":
            pin = (float(row["high"]) - body_top) >= 0.45 * rng
            engulf = (float(prev["close"]) > float(prev["open"])
                      and close < float(row["open"])
                      and float(row["open"]) >= float(prev["close"]))
        else:
            pin = (body_bottom - float(row["low"])) >= 0.45 * rng
            engulf = (float(prev["close"]) < float(prev["open"])
                      and close > float(row["open"])
                      and float(row["open"]) <= float(prev["close"]))
        if not (pin or (engulf and body >= 0.30 * atr_t) or body >= 0.55 * atr_t):
            continue
        entry = close
        wick = float(row["high"]) if direction == "SHORT" else float(row["low"])
        buffer = structural_buffer(entry)
        sl = wick + buffer if direction == "SHORT" else wick - buffer
        risk = abs(entry - sl)
        if risk <= 0 or risk > 0.035 * entry:
            continue  # scalp horizon only
        path, _psrc = clamp_path_to_band(entry, str(trigger_tf), 1.8 * risk)
        if path <= 0.8 * risk:
            continue
        tp1 = entry - min(1.2 * risk, path) if direction == "SHORT" else entry + min(1.2 * risk, path)
        tp2 = entry - min(1.8 * risk, path) if direction == "SHORT" else entry + min(1.8 * risk, path)
        # ── 10-09 PINWALL ROUTING (Viva: «این اجازه فقط مختص پینوال است»): a
        # COUNTER-TREND line tap mints as PINVAL — the pin family owns the
        # counter-trend permission. Same anatomy, same geometry; only the
        # class/lineage/fa move. With-trend taps keep the exact TLBREAK mint.
        # The TOHOM-only promise (rejection_scalp) is kept either way.
        _ct1009 = _parent_countertrend_1009(bundle, trigger_tf, direction)
        _code1009 = "PINVAL" if _ct1009 else "TLBREAK"
        _shape1009 = "PINBAR" if pin else ("ENGULF" if engulf else "POWER")
        _noun1009 = "پین‌بار" if pin else ("انگالف" if engulf else "کندل دفع")
        _side1009 = "کف خط روند" if direction == "LONG" else "زیر خط روند"
        cand = SignalCandidate(
            signal_id=f"viva-{'pinv' if _ct1009 else 'tlscalp'}-{bundle.symbol}-{trigger_tf}-{str(row['timestamp'])[:16]}",
            symbol=str(bundle.symbol), style=str(style).upper(), setup_code=_code1009,
            setup_name=SETUP_NAMES[_code1009],
            strategy_fa=(f"پینوال | {_noun1009} {'صعودی 🟢' if direction == 'LONG' else 'نزولی 🔴'} "
                         f"در {_side1009} — فقط با تأیید موتور توهم"
                         if _ct1009 else
                         "VIVA-TLBREAK | اسکلپ ریجکت خط — فقط با تأیید موتور توهم"),
            direction=direction, score=6, status="EDUCATIONAL",
            entry_zone_bottom=min(entry, lvl) - 0.10 * atr_t,
            entry_zone_top=max(entry, lvl) + 0.10 * atr_t,
            planned_entry=entry, sl=float(sl), tp1=float(tp1), tp2=float(tp2),
            rr_tp1=abs(tp1 - entry) / max(risk, 1e-12),
            rr_tp2=abs(tp2 - entry) / max(risk, 1e-12),
            bias="BEARISH" if direction == "SHORT" else "BULLISH",
            trigger_timeframe=str(trigger_tf),
            evidence=[EvidenceItem(
                "tl_rejection", "ریجکت خط روند (بدون شکست)",
                (f"قیمت به خط {'مقاومتی' if direction == 'SHORT' else 'حمایتی'} {_n2(lvl)} در "
                 f"{str(trigger_tf).upper()} برخورد کرد و با {'پین‌بار' if pin else 'کندل دفع'} برگشت؛ "
                 "هیچ کلوزی پشت خط ثبت نشده است. ورود اسکلپ خلاف روند فقط با تأیید موتور توهم "
                 "(کندل‌های تایم پایین‌تر + رشد حجم + الگوی کندلی) صادر می‌شود."),
                True, 2, level=lvl, timeframe=str(trigger_tf)),
            ],
            warnings=[
                "این اسکلپ خلاف روند است و فقط با تأیید توهم زودتر از کلوز فعال می‌شود.",
                f"عبور معتبر قیمت از {_n2(sl)} سناریو را باطل می‌کند.",
            ],
            mandatory_gates={"viva_tlbreak_rejection": True},
        )
        _identity_pair = (getattr(line, "defining_points", ())
                          or line.points or ())
        _lk = alert_lineage_key(_code1009, str(bundle.symbol), str(trigger_tf),
                                str(refine_tf), "rejection", direction,
                                [dict(p) for p in _identity_pair], is_break=False)
        cand.metadata.update({
            "strategy_variant": ("PINVAL_NATIVE" if _ct1009
                                 else "TLBREAK_NATIVE"),
            "public_family": ("Pinval" if _ct1009 else "Alborox-TLB"),
            "public_board": ("Pinval" if _ct1009 else "Alborox-TLB"),
            "viva_state_machine_contract": "TLBREAK_REJECTION_V1",
            "rejection_scalp": True,
            "tohom_required": True, "scalp": True,
            "viva_break_line": lvl, "viva_breakout_line": lvl,
            "tl_rejection_line": lvl, "atr": atr_t, "touched": True,
            "public_code": generate_viva_public_code(_code1009, style),
            "stop_owner": f"{_code1009}_DETECTOR",
            "stop_owner_policy": ("PIN_TLBREAK_REJECTION_WICK" if _ct1009
                                  else "TLBREAK_REJECTION_WICK"),
            "stop_owner_locked": True,
            "detector_stop": float(sl),
            "detector_stop_entry": float(entry),
            "stop_anchor": float(wick),
            "stop_anchor_kind": "REJECTION_CANDLE_WICK",
            "stop_anchor_tf": str(trigger_tf).lower(),
            "stop_buffer": float(buffer),
            "stop_contract_version": "SETUP_OWNED_V1",
        })
        if _ct1009:
            # the pin premise the confirm side needs (pin level + volume lift)
            cand.metadata.update({
                "pinv": 1, "pin_tf": str(trigger_tf),
                "pin_high": float(row["high"]), "pin_low": float(row["low"]),
                "pin_ts": str(row["timestamp"]),
                "pin_zone_kind": ("TL_SUPPORT" if direction == "LONG" else "TL_RESIST"),
                "pin_shape": _shape1009, "pin_routed_from": "TLBREAK_REJECTION",
            })
        if _lk:
            cand.metadata["alert_lineage_key"] = _lk
        if _ct1009:
            # The public family is PINVAL, so TLBREAK's namespaced display key
            # would be ignored by the painter.  Transfer the SAME validated
            # rejection edge into PINVAL's owned contract; no refit/fallback.
            try:
                from analysis.pinval import attach_routed_tlbreak_pin_geometry
                _pin_geo_ok = attach_routed_tlbreak_pin_geometry(
                    cand, line, refine_df, direction=direction, level=lvl,
                    atr_value=atr_t, pattern_tf=refine_tf)
            except Exception as _render_exc:
                _pin_geo_ok = False
                print(f"PINVAL routed-line serialization warning "
                      f"{getattr(bundle, 'symbol', '?')}: {_render_exc}")
            if not _pin_geo_ok:
                cand.metadata["geometry_publication_blocked"] = \
                    "PINVAL_ROUTED_TLBREAK_EDGE_NOT_PAINTABLE"
                print(f"PINVAL routed TLBREAK geometry unavailable "
                      f"{getattr(bundle, 'symbol', '?')}: validated edge is not paintable")
        else:
            # Downstream presentation boundary only.  The rejection detector's
            # validated pivots would otherwise disappear here and leave only a
            # scalar level, which the honesty gate correctly refuses to publish.
            # Serializing the already-approved line does not alter fitting,
            # detection, direction, entry, stop, targets or confirmation.
            try:
                from analysis.tlbreak import attach_tlbreak_validated_line
                attach_tlbreak_validated_line(
                    cand, line, refine_df,
                    side="HIGH" if direction == "SHORT" else "LOW",
                    pattern_tf=refine_tf)
            except Exception as _render_exc:
                print(f"TLBREAK display serialization warning {getattr(bundle, 'symbol', '?')}: {_render_exc}")
            if not isinstance(cand.metadata.get("tlbreak_display_pattern"), dict):
                cand.metadata["geometry_publication_blocked"] = \
                    "TLBREAK_REJECTION_EDGE_NOT_PAINTABLE"
                print(f"TLBREAK rejection geometry unavailable "
                      f"{getattr(bundle, 'symbol', '?')}: validated edge is not paintable")
        return cand
    return None


def detect_trendline_breakout(bundle: MarketBundle, style: str) -> Optional[SignalCandidate]:
    settings = get_settings()
    if str(timeframe_profile(style)[2] or "").strip().lower() == "1d":
        return None
    if getattr(settings, "viva_tlbreak_enabled", False):
        cand = detect_viva_tlbreak(bundle, style)
        if cand is not None and str(getattr(cand, "setup_code", "")).upper() == "TLBREAK":
            # Downstream presentation adapter only; the TLBREAK fitter,
            # breakout decision and trade plan above remain untouched.  A
            # counter-trend rejection routed to PINVAL already owns a PINVAL
            # contract and must never be re-locked into TLBREAK's namespace.
            try:
                from analysis.tlbreak import calibrate_tlbreak_render_geometry
                calibrate_tlbreak_render_geometry(cand)
            except Exception as _render_cal_exc:
                print(f"TLBREAK render adapter warning: {_render_cal_exc}")
        return cand
    override_tf = (getattr(settings, "tlbreak_context_tf", "") or "").strip()
    context_tf, _middle_tf, trigger_tf = timeframe_profile(style)
    context_tf = override_tf or context_tf
    if not _ensure_frames(bundle, (context_tf, trigger_tf)):
        return None
    context_df = bundle.get(context_tf)
    last_close = float(context_df["close"].iloc[-1])
    prev_close = float(context_df["close"].iloc[-2])
    last_open = float(context_df["open"].iloc[-1])

    for direction in ("LONG", "SHORT"):
        if getattr(settings, "viva_tlbreak_enabled", False):
            from analysis.viva_tlbreak import fit_viva_breakout_line
            fit = fit_viva_breakout_line(context_df, direction)
        else:
            fit = _fit_channel_line(context_df, direction)
        if not fit:
            continue
        atr_c = fit["atr"]
        line_now = fit["line_now"]
        # distance from line in ATR units (positive = still below resistance / above support)
        dist = (line_now - last_close) / atr_c if direction == "LONG" else (last_close - line_now) / atr_c
        if not (-0.90 < dist < 0.60):
            continue  # far from the line: neither a watch nor a fresh break
        if dist < 0:
            # already beyond the line: only accept a FRESH break (previous close
            # was still on the inner side) and a decisive break candle
            prev_dist = (fit["line_prev"] - prev_close) / atr_c if direction == "LONG" else (prev_close - fit["line_prev"]) / atr_c
            if prev_dist < -0.35:
                continue  # stale break, market already left
            body = (last_close - last_open) if direction == "LONG" else (last_open - last_close)
            if body < 0.25 * atr_c:
                continue  # drifted through the line; no conviction candle
            stage = "JUST_BROKE"
        else:
            stage = "PRE_BREAK"

        min_adx = float(getattr(settings, "tlbreak_min_adx", 0.0) or 0.0)
        if min_adx > 0:
            adx_now = float(adx(context_df, 14).iloc[-1])
            if not np.isfinite(adx_now) or adx_now < min_adx:
                continue

        # --- entry zone ---
        if stage == "JUST_BROKE":
            # Viva's model: no full pullback to the line is expected — price
            # revisits the intra-candle BASE, then leaves. Targets = first
            # opposing structural zone (engine's structural targets).
            base = _intrabar_base(bundle, context_df, trigger_tf, direction)
            if not base:
                continue
            zb, zt = float(base["bottom"]), float(base["top"])
            trigger_df = bundle.get(trigger_tf)
            atr_t = atr_sma_value(trigger_df, 14)
            extension = (last_close - zt) if direction == "LONG" else (zb - last_close)
            if extension > 2.5 * atr_t:
                continue  # too far above the base; pullback expectancy gone
            poi_type = f"INTRA-BREAK BASE ({base['kind']})"
        else:
            # PRE_BREAK watch candidate: zone hugs the line; the trigger-candle
            # close past the zone mid IS the valid breakout close.
            if direction == "LONG":
                zb, zt = line_now - 0.10 * atr_c, line_now + 0.18 * atr_c
            else:
                zb, zt = line_now - 0.18 * atr_c, line_now + 0.10 * atr_c
            poi_type = "TRENDLINE BREAK WATCH (line zone)"
        poi = {"bottom": zb, "top": zt, "touches": 0, "type": poi_type}
        bias = "BULLISH" if direction == "LONG" else "BEARISH"
        context = {"bias": bias}  # the line break itself is the structural event
        base_note = (
            "ورود روی **بیس داخل کندل شکست** (تجمیع تایم پایین میانه کندل) تعریف شد؛ چون پولبکِ کامل به خط "
            "داینامیک پس از شکست انفجاری معمولاً اتفاق نمی‌افتد. هدف‌ها = اولین نواحی عرضه/تقاضای ساختاری رو به‌رو."
            if stage == "JUST_BROKE" else
            "قیمت هنوز پشت خط است و در فاصله کمی از آن قرار دارد؛ با Close معتبر پشت خط، شکست تایید می‌شود."
        )
        detail = (
            f"خط {'مقاومت نزولی کانال' if direction == 'LONG' else 'حمایت صعودی کانال'} از دو پیوت "
            f"خطِ {context_tf.upper()} ({_n2(fit['a']['price'])} و {_n2(fit['b']['price'])} با {fit['touches']} برخورد قبلی رسم شده؛ "
            f"ارتفاع کانال {fit['height'] / atr_c:.1f}×ATR است. {base_note}"
        )
        special = EvidenceItem("tlbreak", "شکست خط روند/کانال داینامیک", detail, True, 2,
                               level=line_now, timeframe=context_tf)
        impulse = {"index": -1, "level": line_now, "valid": True,
                   "direction": bias,
                   "body_atr": abs(last_close - last_open) / atr_c, "volume_ratio": 1.0}
        _legacy_anchor = float(fit["bound_now"])
        if not ((direction == "LONG" and 0 < _legacy_anchor < (zb + zt) / 2.0)
                or (direction == "SHORT" and _legacy_anchor > (zb + zt) / 2.0)):
            return None
        _legacy_stop_spec = {
            "owner": "TLBREAK_DETECTOR",
            "policy": "TLBREAK_CHANNEL_OPPOSITE_RAIL",
            "anchor": _legacy_anchor,
            "anchor_kind": "TLBREAK_CHANNEL_OPPOSITE_RAIL",
            "anchor_index": int(fit.get("anchor", {}).get("index", -1) or -1),
            "anchor_tf": str(context_tf).lower(),
            "zone_far_edge": float(zb if direction == "LONG" else zt),
            "setup_code": "TLBREAK",
        }
        candidate = _base_candidate(
            bundle, style, "TLBREAK", direction, context_tf, trigger_tf,
            context, poi, impulse, special, "tlbreak_line", True,
            stop_spec=_legacy_stop_spec,
        )
        if not candidate:
            return None
        # structural targets (first opposing supply/demand) from the engine;
        # relax only the CREATION gate; confirm-time floors still apply.
        # Viva 09-20: R:R never gates an entry (reported only) — the TF
        # distance ceiling and structure own the targets.
        candidate.mandatory_gates["rr"] = True
        # For a validated trend/triangle/channel event, HTF bias is context and
        # not a veto: the break itself may be the reversal. The symbol already
        # passed the dynamic-liquidity universe, so venue-day turnover is not
        # allowed to make a technically valid alert dead-on-arrival.
        candidate.mandatory_gates["htf_alignment"] = True
        candidate.mandatory_gates["market_liquidity"] = True
        candidate.metadata["tl_context_conflict"] = not bool(context.get("bias") == bias)
        other_dir = "SHORT" if direction == "LONG" else "LONG"
        other_fit = _fit_channel_line(context_df, other_dir)
        pattern = "TRENDLINE"
        if other_fit is not None:
            def _line_price(fit_d, x):
                return fit_d["b"]["price"] + fit_d["slope"] * (x - fit_d["b"]["index"])
            x_far = int(max(fit["a"]["index"], other_fit["a"]["index"]))
            x_now = len(context_df) - 2
            gap_far = abs(_line_price(fit, x_far) - _line_price(other_fit, x_far))
            gap_now = abs(_line_price(fit, x_now) - _line_price(other_fit, x_now))
            if gap_now < 0.70 * gap_far and gap_now > 0:
                # converging dynamic structure: opposite slopes = triangle,
                # same-sign slopes narrowing = wedge
                pattern = "TRIANGLE" if fit["slope"] * other_fit["slope"] < 0 else "WEDGE"
            else:
                pattern = "CHANNEL"
        # ── Viva 09-23/24 (wedge NATURE law): a converging pair whose BOTH
        # edges rise is a RISING wedge (bearish — its confirmation is the
        # floor break with a close below) and both falling = FALLING wedge
        # (bullish — ceiling break with a close above). A LONG at the bottom
        # of a rising wedge / SHORT at the top of a falling one is a
        # counter-nature trade and dies here, before any alert.
        if pattern == "WEDGE":
            _fs, _ofs = float(fit["slope"]), float(other_fit["slope"])
            if direction == "LONG" and _fs > 0 and _ofs > 0:
                return None
            if direction == "SHORT" and _fs < 0 and _ofs < 0:
                return None
        pattern_fa = {"TRIANGLE": "الگوی مثلث", "WEDGE": "الگوی وج",
                      "CHANNEL": "کانال داینامیک", "TRENDLINE": "ترندلاین داینامیک"}[pattern]
        viva_mode = bool(getattr(settings, "viva_tlbreak_enabled", False))
        candidate.strategy_fa = ("VIVA-TLBREAK | " if viva_mode else "") + (("شکست " if stage == "JUST_BROKE" else "برخوردِ نزدیک به ") + pattern_fa)
        candidate.metadata.update({
            "tl_a_index": int(fit["a"]["index"]), "tl_a_price": float(fit["a"]["price"]),
            "tl_a_ts": str(fit["a"].get("timestamp", "")),
            "tl_b_index": int(fit["b"]["index"]), "tl_b_price": float(fit["b"]["price"]),
            "tl_b_ts": str(fit["b"].get("timestamp", "")),
            "tl_anchor_ts": str(fit["anchor"].get("timestamp", "")),
            "tl_slope": float(fit["slope"]), "tl_anchor_price": float(fit["anchor"]["price"]),
            "tl_height": float(fit["height"]), "tl_touches": int(fit["touches"]),
            "tl_stage": stage, "tl_line": float(line_now),
            "tl_context_tf": context_tf,
            "tl_bound_now": float(fit["bound_now"]),
            "tl_base_kind": base["kind"] if stage == "JUST_BROKE" else "LINE_WATCH",
            "tl_pattern": pattern,
            "pattern_type": pattern,
            "tl_pattern_fa": pattern_fa,
            "strategy_variant": ("TLBREAK_NATIVE"
                                 if viva_mode else "LEGACY_TLBREAK"),
            "public_family": "Alborox-TLB",
            "public_board": "Alborox-TLB",
            "viva_state_machine_contract": ("TLBREAK_EDGE_V1" if viva_mode else ""),
            "tl_fit_error_atr": float(fit.get("fit_error_atr", 0) or 0),
        })
        return candidate
    return None


SETUP_NAMES["TLBREAK"] = "Trendline/Channel Break (measured-move targets)"
SETUP_NAMES_FA["TLBREAK"] = "شکست خط روند/کانال داینامیک با هدف اندازه‌گیری‌شده"

TLBREAK_DETECTORS = [detect_trendline_breakout]

EXPERIMENTAL_DETECTORS = [detect_pattern_1234]


# --------------------------------------------------------------------------
# PINVAL — valid pinbar inside an important zone (Viva's alert spec).
#
# A pinbar is VALID when:
#   * range >= 0.6 * ATR(14) of its own timeframe
#   * dominant wick >= 2x body, body <= 35% of the range
#   * it rejects an IMPORTANT zone: a higher-context supply/demand pivot zone,
#     the edge of an un-mitigated FVG on the same TF, without adjacent dojis
#     next to a higher-context level (confluence bonus), or both.
# The alert is informational (🟢/🔴); the monitor resolves a verdict within
# ALERT_VERDICT_CANDLES candles: close beyond the pinbar extreme in the alert
# direction => ✅ confirmed; close beyond the wick => ❌ invalidated; else ⚪.
# --------------------------------------------------------------------------

SETUP_NAMES["PINVAL"] = "Valid Pinbar in Important Zone (alert)"
# R65: pins refused because they sat on the WRONG half of the drawn
# shape (a long pin at the top of a channel / a short at the bottom).
# A visible ledger, never a silent drop.
PINVAL_LOCATION_BLOCKS: List[str] = []
# Setup-owned cohort admission counters. They are diagnostics only and are
# incremented before candidate construction, so rejected noise never consumes a
# public identity, semantic reservation or monitor slot.
PINVAL_ADMISSION_REJECTS: dict[str, int] = {}
SETUP_NAMES_FA["PINVAL"] = "پین‌بار معتبر در ناحیه مهم"

# PinWall/PINWALLQ primary trigger ladder.
# DAYTRADE uses 30m as the primary trigger: it gives the zone/close more
# structure and materially reduces the 15m noise that was dominating the feed.
# 2026-11-27 surgical contract: PinWall keeps its productive 15m/1h/4h
# triggers and retires recent-negative 30m plus weak 2h.  The Swing engine
# already invokes each profile independently, so the detector must evaluate
# only that invocation's trigger (the old inner four-TF loop multiplied the
# same PinWall work across every outer profile).
PINVAL_TF_BY_STYLE = {"SWING": ("1h", "4h"),
                      "DAYTRADE": ("15m",), "SCALP": ()}


def _unmitigated_fvg_edge(df, direction: str, atr_v: float, lookback: int = 60):
    """Nearest un-mitigated FVG edge aligned with `direction` (demand for LONG)."""
    highs = df["high"].values
    lows = df["low"].values
    closes = df["close"].values
    n = len(df)
    best = None
    for i in range(n - 3, max(2, n - lookback) - 1, -1):
        if direction == "LONG" and lows[i] > highs[i - 2]:
            lo, hi = highs[i - 2], lows[i]
            if hi - lo < 0.15 * atr_v:
                continue
            if np.any(closes[i + 1:] < lo):  # gap traded through -> mitigated
                continue
            best = {"kind": "FVG", "bottom": float(lo), "top": float(hi), "index": i}
            break
        if direction == "SHORT" and highs[i] < lows[i - 2]:
            lo, hi = lows[i - 2], highs[i]
            if hi - lo < 0.15 * atr_v:
                continue
            if np.any(closes[i + 1:] > hi):
                continue
            best = {"kind": "FVG", "bottom": float(lo), "top": float(hi), "index": i}
            break
    return best


def _context_zone(bundle: MarketBundle, ctx_tf: str, direction: str, atr_c: float):
    """Important higher-context supply/demand zone from the latest pivots."""
    ctx = bundle.get(ctx_tf)
    if ctx is None or len(ctx) < 60:
        return None
    highs, lows = pivots(ctx, 3, 3)
    seq = highs if direction == "SHORT" else lows
    if len(seq) < 2:
        return None
    lv = float(seq[-1]["price"])
    # flip-zone hint: same level was respected from BOTH sides historically
    closes = ctx["close"].values
    for older in seq[-6:]:
        ol = float(older["price"])
        if abs(ol - lv) > 0.6 * atr_c:
            continue
        above = np.any(closes[: int(older["index"])] > lv + 0.6 * atr_c)
        below = np.any(closes[: int(older["index"])] < lv - 0.6 * atr_c)
        if above and below:
            return {"kind": "FLIP", "level": lv,
                    "index": int(seq[-1]["index"]), "tf": str(ctx_tf)}
    return {"kind": "SD_FRESH", "level": lv,
            "index": int(seq[-1]["index"]), "tf": str(ctx_tf)}


def _pin_authorizing_zone_command(bundle, trigger_df, trigger_tf: str,
                                    ctx_tf: str, direction: str, atr_value: float,
                                    *, fvg=None, in_fvg: bool = False,
                                    legacy_zone=None, legacy_in_zone: bool = False,
                                    polarity=None) -> dict | None:
    """Serialize the exact zone that authorised one pin at detection time.

    No generic inventory is consulted.  The command comes from the polarity
    verdict's active :class:`Zone`, the exact unmitigated FVG, or the legacy
    context level/tolerance that the detector itself accepted.
    """
    try:
        reason = str(getattr(polarity, "reason", "") or "").upper()
        active = getattr(polarity, "active_zone", None) if polarity is not None else None
        if reason == "SUPPLY_FLIP":
            effective_bias = "DEMAND"
        elif reason == "DEMAND_FLIP":
            effective_bias = "SUPPLY"
        else:
            effective_bias = str(getattr(active, "side", "") or
                                 ("DEMAND" if str(direction).upper() == "LONG" else "SUPPLY")).upper()
        if effective_bias not in {"SUPPLY", "DEMAND"}:
            effective_bias = "DEMAND" if str(direction).upper() == "LONG" else "SUPPLY"

        if active is not None:
            origin = str(getattr(active, "origin", "PIVOT") or "PIVOT").upper()
            zone_tf = str(getattr(active, "tf", "") or
                          (trigger_tf if origin == "FVG" else ctx_tf)).lower()
            zone_df = bundle.get(zone_tf) if bundle is not None else None
            idx = int(getattr(active, "last_index", 0) or 0)
            ts0 = ""
            if zone_df is not None and len(zone_df):
                idx = max(0, min(idx, len(zone_df) - 1))
                ts0 = str(zone_df["timestamp"].iloc[idx]) if "timestamp" in zone_df.columns else str(zone_df.index[idx])
            kind = "FLIP" if reason in {"SUPPLY_FLIP", "DEMAND_FLIP"} else (
                "FVG" if origin == "FVG" else str(getattr(polarity, "zone_kind", "") or origin))
            return {
                "kind": kind, "bottom": float(active.bottom), "top": float(active.top),
                "x0": idx, "ts0": ts0, "tf": zone_tf, "bias": effective_bias,
                "source": f"POLARITY_{origin}",
                "detector_side": str(getattr(active, "side", "") or "").upper(),
                "polarity_reason": reason,
            }

        if in_fvg and isinstance(fvg, dict):
            idx = max(0, int(fvg.get("index", 0) or 0) - 2)
            ts0 = (str(trigger_df["timestamp"].iloc[min(idx, len(trigger_df) - 1)])
                   if trigger_df is not None and len(trigger_df) and "timestamp" in trigger_df.columns else "")
            return {
                "kind": "FVG", "bottom": float(fvg["bottom"]),
                "top": float(fvg["top"]), "x0": idx, "ts0": ts0,
                "tf": str(trigger_tf).lower(), "bias": effective_bias,
                "source": "TRIGGER_FVG", "polarity_reason": reason,
            }

        if legacy_in_zone and isinstance(legacy_zone, dict):
            level = float(legacy_zone["level"])
            half = 0.70 * float(atr_value)
            zone_tf = str(legacy_zone.get("tf") or ctx_tf).lower()
            idx = int(legacy_zone.get("index", 0) or 0)
            zone_df = bundle.get(zone_tf) if bundle is not None else None
            ts0 = ""
            if zone_df is not None and len(zone_df):
                idx = max(0, min(idx, len(zone_df) - 1))
                ts0 = str(zone_df["timestamp"].iloc[idx]) if "timestamp" in zone_df.columns else str(zone_df.index[idx])
            return {
                "kind": str(legacy_zone.get("kind") or "CONTEXT"),
                "bottom": level - half, "top": level + half,
                "x0": idx, "ts0": ts0, "tf": zone_tf,
                "bias": effective_bias, "source": "LEGACY_CONTEXT",
                "polarity_reason": reason,
            }
    except Exception as exc:
        print(f"PINVAL authorising-zone serialization warning: {exc}")
    return None


def _channel_zone_geometry(df: pd.DataFrame) -> tuple:
    """Return the exact native-frame lines used by the PIN location verdict.

    The fifth element is a setup-owned render command (or ``None``).  Pivot
    timestamps are resolved from their native indices here, at detection time;
    the generic renderer is never asked to rediscover a different pattern.
    """
    try:
        import dataclasses as _dc
        from analysis.viva_tlbreak import fit_validated_line, load_config
        from analysis.pattern_engine import classify_shape
        from analysis.render_kit import _law_stamp
        # PINVAL location geometry is trade authority, not a render preview.
        # It therefore obeys the same native law as association: 3 contacts on
        # every owned rail and no historical/broken line. The former 2-touch +
        # require_alive=False clone bypassed associate_pin_pattern entirely.
        cfg = _dc.replace(load_config(), pivot_left=3, pivot_right=3, min_touches=3,
                          touch_tolerance_atr=0.20, max_fit_residual_atr=0.45,
                          require_alive=True)
        d = df.copy()
        if "timestamp" not in d.columns:
            d["timestamp"] = d.index
        d = d.reset_index(drop=True)
        n = len(d) - 1
        up = fit_validated_line(d, "HIGH", cfg)
        lo = fit_validated_line(d, "LOW", cfg)
        if (up is None or lo is None
                or int(getattr(up, "touch_count", 0) or 0) < 3
                or int(getattr(lo, "touch_count", 0) or 0) < 3
                or getattr(up, "break_index", None) is not None
                or getattr(lo, "break_index", None) is not None):
            return None, "", 0.0, 0.0, None
        hi = float(up.price_at(n))
        low = float(lo.price_at(n))
        if hi <= low:
            return None, "", 0.0, 0.0, None

        def _line(ln, side):
            pts = []
            idxs = []
            for p in (ln.points or ()):
                i = int(p.get("index"))
                if i < 0 or i >= len(d):
                    return None
                ts = pd.Timestamp(d["timestamp"].iloc[i])
                if pd.isna(ts):
                    return None
                pts.append({"ts": ts.isoformat(), "price": float(p["price"]),
                            "index": i})
                idxs.append(i)
            if len(pts) < 2:
                return None
            return {"side": side, "slope": float(ln.slope),
                    "intercept": float(ln.intercept),
                    "log_fit": bool(getattr(ln, "log_fit", False)),
                    "log_slope": float(getattr(ln, "log_slope", 0.0) or 0.0),
                    "log_intercept": float(getattr(ln, "log_intercept", 0.0) or 0.0),
                    "x0": min(idxs), "x1": n, "points": pts,
                    "touch_evidence": list(pts),
                    "touch_count": int(getattr(ln, "touch_count", len(pts)) or 0),
                    "break_x": None, "validated_edge": True,
                    "pinval_native_alive": True}

        upper, lower = _line(up, "HIGH"), _line(lo, "LOW")
        if upper is None or lower is None:
            return None, "", 0.0, 0.0, None
        kind = str(classify_shape(up, lo, n, df=d) or "NONE").upper()
        command = None
        if kind not in {"", "NONE", "TRENDLINE"}:
            stamped = _law_stamp({"type": kind, "lines": [upper, lower]},
                                 d, up, lo, replace_type=True)
            if stamped.get("law_valid") and str(stamped.get("type") or "") != "NONE":
                command = stamped
                kind = str(stamped["type"])
        return (hi - low), kind, hi, low, {
            "shape": command, "upper": upper, "lower": lower,
        }
    except Exception:
        return None, "", 0.0, 0.0, None


def _channel_zone_position(df: pd.DataFrame) -> tuple:
    """Compatibility view: (height, kind, upper, lower)."""
    return _channel_zone_geometry(df)[:4]


def _pin_channel_top_blocked(df: pd.DataFrame, direction: str, probe: float,
                              _czp=None) -> tuple:
    """(blocked, note) — True when the pin contradicts its own half of the
    drawn channel/box.

    * LONG pin with the probe in the TOP third of the shape (pos ≥ 0.66) and
      still INSIDE it → refused: that is a reversal DOWN, not a long («پین‌بار
      معکوس در بالای کانال»).
    * SHORT pin mirrored at the bottom third.
    * A probe BEYOND an edge (price broke out and is retesting from outside)
      is not a rejection — the guard stands down; break flows own that case.
    10-09: `_czp` accepts the precomputed `_channel_zone_position` tuple so
    the detector fits the two validated lines ONCE per TF (guard + the new
    line/edge locations share it).
    """
    try:
        height, kind, hi, low = _czp if _czp is not None else _channel_zone_position(df)
        if not height or height <= 0:
            return False, ""
        pos = (float(probe) - low) / height
        d = str(direction or "").upper()
        if d == "LONG":
            if probe > hi:                      # above the shape: post-break zone
                return False, ""
            if pos >= 0.66:
                return True, (f"پین صعودی در یک‌سوم بالای {kind or 'کانال'} "
                              f"(موقعیت {pos:.0%}) — برگشت از سقف، نه ورود خرید")
        elif d == "SHORT":
            if probe < low:
                return False, ""
            if pos <= 0.34:
                return True, (f"پین نزولی در یک‌سوم پایین {kind or 'کانال'} "
                              f"(موقعیت {pos:.0%}) — خرید از کف، نه ورود فروش")
        return False, ""
    except Exception:
        return False, ""


def detect_pinbar_zone(bundle: MarketBundle, style: str) -> Optional[SignalCandidate]:
    settings = get_settings()
    if not getattr(settings, "pinv_enabled", True):
        return None
    ctx_tf, _middle_tf, _trigger_tf = timeframe_profile(style)
    from analysis.setup_timeframes import setup_trigger_enabled
    if not setup_trigger_enabled("PINVAL", _trigger_tf):
        return None
    if not _ensure_frames(bundle, (ctx_tf,)):
        return None
    best = None
    # One outer profile owns one PinWall trigger.  Never loop all Swing frames
    # again inside each profile (that was 4×4 duplicate detector work/symbol).
    for tf in (str(_trigger_tf).lower(),):
        df = bundle.get(tf)
        if df is None or len(df) < 40:
            continue
        atr_ser = atr(df)
        atr_v = float(atr_ser.iloc[-1]) if np.isfinite(atr_ser.iloc[-1]) else 0.0
        if atr_v <= 0:
            continue
        row = df.iloc[-1]
        o, h, l, c = (float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]))
        rng = h - l
        body = abs(c - o)
        if rng < getattr(settings, "pinv_min_range_atr", 0.6) * atr_v or body <= 0:
            continue
        upper = h - max(o, c)
        lower = min(o, c) - l
        # R66 ASYMMETRY LAW (Viva 10-03: «پینوال خیلی وقتها برعکس تایید پوزیشن
        # میکنه … یه جا باید لانگ بده برعکس شورت میده»): a true pinbar is
        # fundamentally asymmetric — the rejecting wick MUST substantially dominate
        # the nose wick (at least 1.6x). A candle with two long wicks is an
        # indecision doji/spinning-top, not a directional pinbar.
        is_bull = (lower >= getattr(settings, "pinv_min_wick_body", 2.0) * body
                   and lower >= 1.6 * max(upper, 1e-9)
                   and body <= getattr(settings, "pinv_max_body_frac", 0.35) * rng
                   and c >= l + rng * 0.45)
        is_bear = (upper >= getattr(settings, "pinv_min_wick_body", 2.0) * body
                   and upper >= 1.6 * max(lower, 1e-9)
                   and body <= getattr(settings, "pinv_max_body_frac", 0.35) * rng
                   and c <= h - rng * 0.45)
        # ── 10-09 PINWALL ENGULF VOCABULARY (Viva: «پینبار یا انگالف میبینه
        # میتونه لانگ بده»): a full engulf with a real body (≥0.30 ATR, the
        # r60 rejection-lane floor) is the same rejection event as a pinbar.
        # Shape mirrors the engine's own TOHOM definition (opposite prev
        # body + full engulf); the location catalog below gates engulfs and
        # pinbars equally. R66 asymmetry stays pin-only by construction.
        _is_engulf1009 = False
        try:
            _prow = df.iloc[-2]
            _po, _pc = float(_prow["open"]), float(_prow["close"])
            _engulf_bull = (_pc < _po and c > o and c >= _po and o <= _pc)
            _engulf_bear = (_pc > _po and c < o and c <= _po and o >= _pc)
            if (_engulf_bull or _engulf_bear) and body >= 0.30 * atr_v:
                _is_engulf1009 = True
                if _engulf_bull and not is_bear:
                    is_bull = True
                elif _engulf_bear and not is_bull:
                    is_bear = True
        except Exception:
            pass
        if not (is_bull or is_bear) or (is_bull and is_bear):
            continue
        direction = "LONG" if is_bull else "SHORT"
        probe = l if is_bull else h

        # ── R65 PIN-LOCATION LAW (Viva 10-02: «قبل از بریک چرا با وجود دیدن
        # پین‌بار معکوس در بالای کانال سیگنال لانگ داده؟»): a LONG pin in the
        # top third of the drawn channel/box (or a SHORT pin in the bottom
        # third) is a reversal against itself — refused here, recorded in the
        # metadata so the funnel stays visible. Probe beyond an edge stands the
        # guard down (that is a post-break retest, not a rejection).
        # 10-09: one validated-line fit per TF — shared by the R65 guard and
        # the line/edge locations below.
        try:
            _czgeo1009 = _channel_zone_geometry(df)
            _czp1009 = _czgeo1009[:4]
        except Exception:
            _czgeo1009 = None
            _czp1009 = None

        _chan_blocked, _chan_note = _pin_channel_top_blocked(df, direction, probe, _czp1009)
        if _chan_blocked and str(os.getenv("PINVAL_CHANNEL_TOP_GATE", "1") or "1").strip() \
                not in ("0", "false", "no", "off"):
            try:
                PINVAL_LOCATION_BLOCKS.append(
                    f"{bundle.symbol}|{tf}|{direction}|{_chan_note}")
            except Exception:
                pass
            continue

        # A direction-consistent independent TRENDLINE is a complete PINVAL
        # location in its own right when the native association law proves 4+
        # contacts and the wick reaches it.  This runs after the cheap channel
        # direction veto but before two-rail location admission.  The channel
        # fitter intentionally has no artificial opposite rail, so requiring a
        # height first made every genuine one-rail result unreachable even
        # though association/publication already accepted it.
        _pin_location_pattern = None
        try:
            from analysis.candle_counts import render_count as _pin_rc_loc
            from analysis.pinval import associate_pin_pattern as _pin_assoc_loc
            _pin_loc_frame = df.tail(
                _pin_rc_loc(str(tf or ""), 200)).reset_index(drop=True)
            _pin_location_pattern = _pin_assoc_loc(
                _pin_loc_frame, pin_index=len(_pin_loc_frame) - 1,
                direction=direction, pin_low=l, pin_high=h,
                atr_value=atr_v,
            )
        except Exception as _pin_loc_exc:
            print(f"PINVAL native location association warning: {_pin_loc_exc}")
            _pin_location_pattern = None

        fvg = _unmitigated_fvg_edge(df, direction, atr_v)
        in_fvg = bool(fvg) and fvg["bottom"] - 0.35 * atr_v <= probe <= fvg["top"] + 0.35 * atr_v
        # ── 10-09 PINWALL LINE/EDGE LOCATIONS (Viva: «روی کف یک ترندلاین یا
        # … ضلع پایین پترنها» / «زیر یک ترندلاین یا ضلع بالای پترن»): the
        # validated upper/lower lines the CHART draws (same fitter, fitted
        # once above) are important areas too — the pin/engulf EXTREME
        # touching the direction-consistent edge mints. Tolerance mirrors
        # the FVG rule (0.35 ATR). Precedence stays FVG-first below.
        in_line = isinstance(_pin_location_pattern, dict)
        line_kind = ("TL_SUPPORT" if direction == "LONG" else "TL_RESIST") \
            if in_line else ""
        line_shape = (str(_pin_location_pattern.get("law_slug")
                          or _pin_location_pattern.get("type") or "TRENDLINE")
                      if in_line else "")
        # Compatibility fallback for an already-proven complete two-rail shape.
        # It does not help a one-rail line: that path must pass the stricter
        # 4+ contact association above and never receives a synthetic mate.
        if not in_line:
            try:
                _lh, _lk, _hi, _lo = _czp1009 or (None, "", 0.0, 0.0)
                if _lh and _lh > 0 and _hi > _lo:
                    line_shape = str(_lk or "")
                    if direction == "LONG":
                        in_line = abs(probe - _lo) <= 0.35 * atr_v
                        line_kind = "TL_SUPPORT"
                    else:
                        in_line = abs(probe - _hi) <= 0.35 * atr_v
                        line_kind = "TL_RESIST"
            except Exception:
                in_line = False

        _pin_render_pattern = (dict(_pin_location_pattern)
                               if isinstance(_pin_location_pattern, dict) else None)
        if (_pin_render_pattern is None and in_line
                and isinstance(_czgeo1009, tuple) and len(_czgeo1009) >= 5):
            try:
                _owned = _czgeo1009[4] or {}
                if _owned.get("shape"):
                    _pin_render_pattern = dict(_owned["shape"])
                else:
                    # A canonical pair rejection does not erase the one edge
                    # the pin actually touched.  Draw that validated native
                    # line only; never resurrect the rejected shape.
                    _edge = _owned.get("lower" if direction == "LONG" else "upper")
                    if (_edge and int(_edge.get("touch_count") or 0) > 3):
                        _pin_render_pattern = {
                            "type": "TRENDLINE", "law_slug": "TRENDLINE",
                            "lines": [dict(_edge)],
                            "law_valid": True, "pinval_owned": True,
                        }
            except Exception:
                _pin_render_pattern = None
        if _pin_render_pattern:
            _pin_render_pattern["pinval_owned"] = True

        polarity_on = bool(getattr(settings, "pinv_polarity_gate_enabled", False))
        polarity = None
        zone_kind = "NONE"
        polarity_recovered = False
        # The legacy location rule (what discovery used before the gate): the
        # pin must sit at an unmitigated FVG or a direction-context zone. It is
        # computed under both modes so the gate can only *remove* locations,
        # never invent a stricter location catalog than the proven ruleset.
        legacy_zone = _context_zone(bundle, ctx_tf, direction, atr_v)
        legacy_in_zone = bool(legacy_zone) and abs(probe - legacy_zone["level"]) <= 0.7 * atr_v
        if polarity_on:
            from analysis.zone_polarity import evaluate_polarity
            ctx_df = bundle.get(ctx_tf)
            polarity = evaluate_polarity(
                ctx_df, df, direction, probe, atr_v,
                near_atr=float(getattr(settings, "pinv_polarity_near_atr", 1.2)),
                block_atr=float(getattr(settings, "pinv_polarity_block_atr", 1.8)),
                breakout_body_atr=float(getattr(settings, "pinv_polarity_breakout_body_atr", 0.5)),
                include_fvg=True,
            )
            if not polarity.allowed:
                wall_block = str(getattr(polarity, "reason", "") or "") in {"UNDER_SUPPLY", "ABOVE_DEMAND"}
                if not wall_block and (in_fvg or legacy_in_zone or in_line):
                    # Recovery (funnel audit 2026-09-09): the gate rejected with
                    # "no key zone in its catalog", yet the pin sits on an
                    # unmitigated FVG / legacy ctx zone that the pre-gate rules
                    # accepted. Viva's rule is about counter-polarity WALLS, not
                    # about zone catalogs — so keep the wall block (else-branch)
                    # and accept this location instead of killing the setup.
                    try:
                        key = str(getattr(polarity, "reason", "") or "UNKNOWN")
                        POLARITY_RECOVERS[key] = int(POLARITY_RECOVERS.get(key, 0)) + 1
                    except Exception:
                        pass
                    zone_kind = "FVG" if in_fvg else (line_kind if in_line else str((legacy_zone or {}).get("kind") or "CONTEXT"))
                    polarity_recovered = True
                else:
                    # Counter-polarity pin at a real wall: a bullish pin under
                    # untouched supply (or mirror). No confirmation until the
                    # wall is validly broken; the scan keeps looking for the
                    # opposing pin at that wall instead.
                    try:
                        POLARITY_REJECTS[polarity.reason] = int(POLARITY_REJECTS.get(polarity.reason, 0)) + 1
                    except Exception:
                        pass
                    continue
            else:
                zone_kind = polarity.zone_kind

            # PINVAL owns its admission after polarity has identified the exact
            # location contract.  This is deliberately before candidate/public
            # identity construction: blocked cohorts remain detector noise, not
            # QUALITY_HOLD rows, licence seats or Telegram ghosts.
            from analysis.pinval import pinval_admission_decision as _pin_admit
            _admission = _pin_admit(tf, direction, polarity.reason)
            if not _admission["allowed"]:
                _acode = str(_admission["code"])
                PINVAL_ADMISSION_REJECTS[_acode] = int(
                    PINVAL_ADMISSION_REJECTS.get(_acode, 0)) + 1
                continue
        else:
            zone = legacy_zone
            in_zone = legacy_in_zone
            if not (in_fvg or in_zone or in_line):
                continue  # Viva's rule: pinbar matters only inside an important area
            zone_kind = "FVG" if in_fvg else (line_kind if in_line else (zone["kind"] if in_zone else "NONE"))

        _pin_authorizing_zone = _pin_authorizing_zone_command(
            bundle, df, tf, ctx_tf, direction, atr_v,
            fvg=fvg, in_fvg=bool(in_fvg),
            legacy_zone=legacy_zone, legacy_in_zone=bool(legacy_in_zone),
            polarity=polarity,
        )
        _pin_zone_bias = str(
            (_pin_authorizing_zone or {}).get("bias") or
            ("DEMAND" if direction == "LONG" else "SUPPLY")
        ).upper()

        # adjacent doji confluence (previous two candles)
        has_doji = False
        for j in (-2, -3):
            if len(df) + j < 0:
                continue
            r2 = df.iloc[j]
            b2 = abs(float(r2["close"]) - float(r2["open"]))
            r2_rng = float(r2["high"]) - float(r2["low"])
            if r2_rng >= 0.3 * atr_v and b2 <= 0.15 * r2_rng:
                has_doji = True

        entry = c
        # A valid pinbar is only a location clue. Execution risk must live
        # beyond actual nearby liquidity, with adaptive volatility/price floors.
        poi = {"bottom": min(o, c), "top": max(o, c), "touches": 0, "type": "PINVAL"}
        invalidation = _liquidity_protected_invalidation(
            df, poi, direction, atr_v, str(style).upper(),
            float((bundle.ticker or {}).get("spread_pct", 0) or 0),
        )
        sl = float(invalidation["price"])
        # Brooks stop law (Viva 09-17, his verbatim doctrine): «استاپ باید پشت
        # آخرین کف یا آخرین سقف ماقبل با یک بافر استاندارد قرار بگیرد» — the
        # stop must sit BEYOND the signal (pin) bar's extreme plus a standard
        # buffer; a liquidity anchor landing INSIDE the pin bar is simply
        # wrong. The farther of (liquidity anchor, pin-extreme+buffer) wins.
        # round 11: the buffer is price-based (already computed by the shared
        # invalidation helper) — no ATR term is added on top.
        _sbuf = max(float(invalidation.get("buffer") or 0.0),
                    abs(entry) * 0.0010)
        if direction == "LONG":
            sl = min(sl, l - _sbuf)
        else:
            sl = max(sl, h + _sbuf)
        # HYPE chart ruling (Viva 09-17): «پشت آخرین کف یا آخرین سقف ماقبل» —
        # the stop must also clear the LAST SWING PIVOT of the trigger TF;
        # a stop inside the recent swing high/low is doctrine-wrong.
        try:
            from analysis.indicators import pivots as _pv
            _ph, _pl = _pv(df.reset_index(drop=True), 3, 3)
        except Exception:
            _ph, _pl = [], []
        # Viva 09-21: «پشت آخرین سویینگ» = the LAST swing, not the highest /
        # lowest of the recent six — picking the extreme produced the 10–14%
        # stops he crossed out (SEI/LIT charts). The most recent pivot above
        # the short's entry (or below the long's) is the premise.
        _piv = None
        if direction == "SHORT":
            _above = [pt for pt in list(_ph)[-8:] if float(pt["price"]) > entry]
            if _above:
                _piv = float(_above[-1]["price"])
            if _piv:
                sl = max(sl, _piv + _sbuf)
            elif sl < entry:
                sl = entry + _sbuf
        else:
            _below = [pt for pt in list(_pl)[-8:] if float(pt["price"]) < entry]
            if _below:
                _piv = float(_below[-1]["price"])
            if _piv:
                sl = min(sl, _piv - _sbuf)
            elif sl > entry:
                sl = entry - _sbuf
        risk = abs(entry - sl)
        if risk <= 0:
            continue
        # Setup-owned stop law: the pin is disproved only beyond its own wick
        # and latest causal same-TF swing. A 3.5/5% corridor is a portfolio
        # convention, not PINWALL structure, and may not move this invalidation.
        # Position sizing absorbs the resulting risk distance.
        _structural_stop_anchor = (
            float(sl + _sbuf) if direction == "LONG" else float(sl - _sbuf))
        # PINWALL-only execution refinement: after a valid directional break,
        # place a second, earlier limit-entry zone just above the last valid
        # local swing for LONG (below it for SHORT), while the structural stop
        # remains beyond that swing + buffer. This is intentionally stored as
        # PINWALL metadata so the rule does not leak into ALBROX/TLBREAK/etc.
        pinwall_entry2 = 0.0
        try:
            if direction == "LONG" and _piv and _piv < entry:
                pinwall_entry2 = float(_piv + 0.25 * (entry - _piv))
            elif direction == "SHORT" and _piv and _piv > entry:
                pinwall_entry2 = float(_piv - 0.25 * (_piv - entry))
            if direction == "LONG" and not (sl < pinwall_entry2 < entry):
                pinwall_entry2 = 0.0
            if direction == "SHORT" and not (sl > pinwall_entry2 > entry):
                pinwall_entry2 = 0.0
        except Exception:
            pinwall_entry2 = 0.0
        # Do not invent targets from fixed R multiples. Both targets must be
        # real opposing context pivots, otherwise this is an alert-only chart
        # with no executable trade and must not be published.
        ctx_df = bundle.get(ctx_tf)
        # Round 11: the shared doctrine builds the targets (valid level of the
        # trigger TF / higher TF, else the 3–5% band) — the pinbar setup gets
        # exactly the same treatment as every other setup.
        targets = (_structural_targets(ctx_df, direction, entry, sl,
                                       trigger_tf=str(tf),
                                       extra_df=df,
                                       require_real_levels=False) if ctx_df is not None else None)
        if not targets:
            continue
        tp1, tp2 = float(targets["tp1"]), float(targets["tp2"])
        rr1, rr2 = float(targets["rr1"]), float(targets["rr2"])
        # Viva 09-20 round 11: «فرمول ریسک به ریوارد … اصلا اهمیت نداره» and
        # «همه این تغییرات روی همه ستاپها» → the PINVAL R:R floors are gone
        # (the ratios are reported on the message only).
        # R65: the map used to stop at 1h — 30m/2h/4h pins were judged on a
        # 300 s clock and killed as stale. One canonical table now.
        from analysis.candle_counts import tf_seconds as _tfsec65
        tf_seconds = _tfsec65(str(tf))
        # Legacy one-direction / one-zone band-aid filters. When the polarity
        # gate is active it already decides correct direction + zone polarity
        # (including valid SHORTs at supply and post-break flips), so these
        # crude filters must be bypassed or they would re-block the good setups.
        if not (polarity_on and getattr(settings, "pinv_polarity_bypass_legacy_filters", True)):
            allowed_dirs = {x.strip().upper() for x in str(getattr(settings, "pinv_allowed_directions", "") or "").split(",") if x.strip()}
            allowed_zones = {x.strip().upper() for x in str(getattr(settings, "pinv_allowed_zone_kinds", "") or "").split(",") if x.strip()}
            if allowed_dirs and direction not in allowed_dirs:
                continue
            if allowed_zones and zone_kind.upper() not in allowed_zones:
                continue
        # 10-09: the line/edge location names the drawn shape (his «ضلع پایین/
        # بالای پترنها») — a lone validated line reads as trendline.
        _shape_fa = {"TRENDLINE": "خط روند", "CHANNEL_ASCENDING": "کانال صعودی",
                     "CHANNEL_DESCENDING": "کانال نزولی", "CHANNEL_FLAT": "کانال خنثی",
                     "TRIANGLE_ASCENDING": "مثلث صعودی", "TRIANGLE_DESCENDING": "مثلث نزولی",
                     "TRIANGLE": "مثلث", "TRIANGLE_SYMMETRICAL": "مثلث متقارن",
                     "WEDGE_FALLING": "وج نزولی", "WEDGE_RISING": "وج صعودی",
                     "BROADENING": "الگوی پهن‌شونده"}.get(line_shape, "الگو")
        zone_fa = {
            "FVG": "لبهٔ FVG «فلگ‌لیمیت»",
            "FLIP": "فلیپ‌زون مهم (پس از شکست معتبر)",
            "DEMAND": "تقاضای کلیدی تایم بالاتر",
            "SUPPLY": "عرضهٔ کلیدی تایم بالاتر",
            "SD_FRESH": "زون تازهٔ عرضه/تقاضای تایم بالاتر",
            "TL_SUPPORT": f"کف {_shape_fa} (ضلع پایین/حمایت)",
            "TL_RESIST": f"زیر سقف {_shape_fa} (ضلع بالا/مقاومت)",
            "NONE": "ناحیهٔ مرتبط",
        }.get(zone_kind, "ناحیهٔ مهم")
        last_ts = df["timestamp"].iloc[-1]
        from analysis.models import iso_now
        created = iso_now()
        # Freshness guard: an alerting pinbar must have just closed. Without
        # this, a stale pin (e.g. a 1h pin from 45 minutes ago) gets alerted
        # and the monitor instantly mass-verdicts it from already-closed
        # candles — Viva's "10 alerts, all cancelled 1 minute later" bug.
        try:
            # R67: the naive utcnow(−)tz-aware subtraction raised TypeError on
            # EVERY scan → `except: pass` → the guard was DEAD; stale pins
            # (ETC: candle 15:30, alert 17:21) alerted and the monitor
            # mass-verdicted them from candles closed BEFORE the alert —
            # Viva round-7: «قوانین اولین کلوز بعد از شکست کجا رفته؟؟».
            _now67 = pd.Timestamp.utcnow().tz_localize(None)
            _last67 = pd.Timestamp(last_ts)
            if _last67.tzinfo is not None:
                _last67 = _last67.tz_convert("UTC").tz_localize(None)
            age_s = (_now67 - _last67).total_seconds()
            _max_age67 = max(2.0 * tf_seconds,
                             (float(getattr(settings, "full_scan_minutes", 15)) + 5.0) * 60.0)
            if age_s > _max_age67:
                continue
        except Exception:
            pass
        # r61.1 SANE-ZONE LAW (SUI K264244: the dumbest invalidation — zone
        # and cancel less than a cent apart): a pin whose stop sits at the
        # door of its own body-zone is not a setup, it is a trap.
        try:
            from analysis.trade_management import sane_zone_geometry_ok as _szg61
            _a61 = float((df["high"] - df["low"]).tail(14).mean() or 0.0)
            if not _szg61(min(o, c), max(o, c), float(entry), float(sl),
                          direction, _a61, str(style),
                          trigger_tf=str(tf)):  # R64: floor ≤ 0.9× TF ceiling
                continue
        except Exception:
            pass
        style_name = str(style).upper()
        candidate = SignalCandidate(
            signal_id=f"viva-pinv-{bundle.symbol}-{tf}-{str(last_ts)[:16]}",
            symbol=bundle.symbol,
            style=style_name,
            setup_code="PINVAL",
            setup_name=SETUP_NAMES["PINVAL"],
            strategy_fa=f"{'انگالف' if _is_engulf1009 else 'پین‌بار'} {'صعودی 🟢' if is_bull else 'نزولی 🔴'} در {zone_fa}",
            direction=direction,
            score=8 + (1 if has_doji else 0),
            status="EDUCATIONAL",
            entry_zone_bottom=min(o, c),
            entry_zone_top=max(o, c),
            planned_entry=entry,
            sl=sl,
            tp1=tp1,
            tp2=tp2,
            rr_tp1=round(rr1, 2),
            rr_tp2=round(rr2, 2),
            bias=("BULLISH" if is_bull else "BEARISH"),
            trigger_timeframe=tf,
            expires_at="",
        )
        candidate.metadata.update({
            "pinv": 1,
            "public_code": generate_viva_public_code("PINVAL", style_name),
            "pin_tf": tf,
            "pin_high": h,
            "pin_low": l,
            "pin_ts": str(last_ts),
            "pin_zone_kind": zone_kind,
            "pin_zone_fa": zone_fa,
            "pin_zone_bias": _pin_zone_bias,
            "pin_zone_source": str((_pin_authorizing_zone or {}).get("source") or zone_kind),
            "pin_authorizing_zone": _pin_authorizing_zone,
            "pin_zone_locked": True,
            "pin_setup_owned_zones": True,
            "pin_ctx_tf": ctx_tf,
            "pin_has_doji": bool(has_doji),
            "pin_shape": ("ENGULF" if _is_engulf1009 else "PINBAR"),
            "pin_line_shape": line_shape,
            "pinval_detected_pattern": _pin_render_pattern,
            # Cost/consistency lock: location admission already ran the native
            # association on this exact render window with indicator ATR. Do
            # not fit the same patterns again after generic render enrichment.
            "pin_location_association_checked": True,
            "pin_location_association_atr": float(atr_v),
            "pin_verdict_candles": int(getattr(settings, "alert_verdict_candles", 3)),
            "context_tf": ctx_tf,
            "confirm_tf": confirm_timeframe_for_pattern(ctx_tf, style, tf),
            "invalidation_liquidity_anchor": invalidation["liquidity_anchor"],
            "invalidation_buffer": invalidation["buffer"],
            "stop_owner": "PINVAL_DETECTOR",
            "stop_owner_policy": "PIN_EXTREME_SWING",
            "stop_owner_locked": True,
            "detector_stop": float(sl),
            "detector_stop_entry": float(entry),
            "stop_anchor": float(_structural_stop_anchor),
            "stop_anchor_kind": "PIN_EXTREME_AND_LAST_SWING",
            "stop_anchor_tf": str(tf).lower(),
            "stop_buffer": float(_sbuf),
            "stop_contract_version": "SETUP_OWNED_V1",
            # PINVAL is now eligible for the same real confirmation lifecycle
            # as every other setup; it is not a verdict-only pseudo-signal.
            "alert_only": 0,
            "pinwall_entry2": float(pinwall_entry2 or 0.0),
            "pinwall_entry2_rule": "پس از کلوز معتبر، ورود دوم نزدیک سویینگ محلی؛ استاپ پشت همان سویینگ با بافر.",
        })
        # No percentage corridor metadata is emitted: the detector-owned wick
        # and swing are the sole initial-stop authority.
        # Rendering is enriched once, after the winning pin is selected.  The
        # old in-loop call plus the final call fitted two potentially different
        # generic structures for one pin identifier.
        if polarity_on and polarity is not None:
            active = polarity.active_zone
            candidate.metadata.update({
                "pin_admission_policy": str(_admission["policy"]),
                "pin_admission_allowed": True,
                "pin_admission_guard_enabled": bool(_admission["enabled"]),
                "pin_admission_key": "/".join(str(v) for v in _admission["key"]),
                "pin_polarity_recovered": bool(polarity_recovered),
                "pin_polarity_reason": polarity.reason,
                "pin_polarity_reason_fa": polarity.reason_fa,
                "pin_polarity_zone_kind": polarity.zone_kind,
                "pin_polarity_zone_tf": (active.tf if active else ""),
                "pin_polarity_zone_dist_atr": float(polarity.details.get("zone_dist_atr", 0.0) or 0.0),
                "pin_nearest_supply_atr": float(polarity.nearest_supply.dist_atr if polarity.nearest_supply else -1),
                "pin_nearest_demand_atr": float(polarity.nearest_demand.dist_atr if polarity.nearest_demand else -1),
            })
        # FORMAT-2 (audit 09-15): the pin family was the only setup whose
        # detailed message carried ZERO doctrine prose blocks — Viva's golden
        # shape (✅/⚠️ titled evidence separated by ━━━, like TECHCLASSIC)
        # must hold for every setup. These four blocks are the pin's own
        # doctrine: anatomy → zone/location → polarity/bias → targets & RR.
        _wick = lower if is_bull else upper
        _close_pos = ((c - l) / rng) if is_bull else ((h - c) / rng)
        _pol_fa = str(getattr(polarity, "reason_fa", "") or "").strip() if polarity is not None else ""
        candidate.evidence = [
            EvidenceItem(
                "pin_anatomy", "آناتومی پین‌بار",
                (f"پین در تایم‌فریم {tf}: شدوی اصلی {_wick / max(rng, 1e-12):.0%} از کل دامنه "
                 f"(حداقلِ ستاپ {getattr(settings, 'pinv_min_wick_body', 2.0):g} برابر بدنه)، "
                 f"بدنه {body / max(atr_v, 1e-12):.2f} برابر ATR "
                 f"(حداکثر مجاز {getattr(settings, 'pinv_max_body_frac', 0.35):.0%} دامنه)، "
                 f"کلوز در {_close_pos:.0%} دامنه"
                 + ("؛ کندل فشردهٔ دوجی‌مانند پیش از پین هم دیده شد." if has_doji else ".")),
                bool(_wick / max(rng, 1e-12) >= 0.60 and _close_pos >= 0.60), 2, timeframe=tf),
            EvidenceItem(
                "pin_location", "ناحیه و موقعیت پین",
                f"پین‌بار روی {zone_fa} (نوع ناحیه: {zone_kind}) در تایم‌فریم کانتکست {ctx_tf} "
                "تشکیل شده؛ نوک شدوی پین (probe) در فاصلهٔ مجاز ATR از این ناحیه قرار گرفت.",
                zone_kind.upper() in {"FVG", "FLIP", "SD_FRESH", "DEMAND", "SUPPLY"}, 2),
            EvidenceItem(
                "pin_bias", "قطبیت ناحیه و بایاس جهت",
                (_pol_fa
                 or (f"داوری گیت قطبیت ناحیه: {polarity.reason}" if polarity is not None else "")
                 or "گیت قطبیت در این اسکن فعال نبود؛ جهت فقط از آناتومی کندل پین استخراج شده است."),
                bool(polarity is not None and polarity.allowed), 2),
            EvidenceItem(
                "pin_targets", "اهداف ساختاری و نسبت سود به زیان",
                f"ابطال: {sl:g} (پشت نقدشوندگی واقعی + بافر {float(invalidation.get('buffer', 0) or 0):g})؛ "
                f"TP1 = {tp1:g} با RR {rr1:.2f} و TP2 = {tp2:g} با RR {rr2:.2f} — "
                "هر دو هدف پیوتِ واقعیِ سمت مقابل در تایم کانتکست هستند، نه ضریب R ثابت.",
                True, 1),     # round 11: R:R never gates PINVAL (reported only)
        ]
        # FORMAT-3: the pin IS the active sign on the zone — carry its
        # two-line analysis like every other setup's zone_trigger.
        candidate.metadata["zone_trigger"] = {
            "title_fa": f"پین‌بار {'صعودی' if is_bull else 'نزولی'} روی ناحیه",
            "lines": [
                f"شدوی {_wick / max(rng, 1e-12):.0%} دامنه نقدینگیِ ناحیه را جارو کرد و کلوز به سمت مقابل برگشت — امضای کلاسیک بازگشت.",
                "نشانه تا شکسته‌شدن نوک شدو با کلوز معتبر حفظ می‌شود؛ کلوز در جهت سناریو آن را فعال می‌کند.",
            ],
        }
        # Base gates prove the pin sits in a real zone with executable targets.
        candidate.mandatory_gates = {"pin_zone": True, "structural_targets": True, "risk_reward": True}
        if polarity_on and polarity is not None:
            # The zone-polarity gate is the real direction/context test for the
            # pin family (counter-polarity pins were rejected at detection).
            candidate.mandatory_gates["zone_polarity"] = True
        if not candidate.expires_at:
            from datetime import datetime, timedelta, timezone
            hours = 24 if style == "SWING" else (10 if style == "DAYTRADE" else 3)
            candidate.expires_at = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
        if best is None or candidate.score > best.score:
            best = candidate
    # CHART-8: the pin family paints its zones/patterns like every other setup
    if best is not None:
        # Stamp the strict boundary before enrichment.  If frame retrieval or
        # serialization fails, the row survives but cannot publish a chart.
        best.metadata["geometry_publication_required"] = True
        try:
            from analysis.render_kit import enrich_render
            _pdf = bundle.get(str(best.trigger_timeframe or "").lower())
            if _pdf is not None:
                _phtf = bundle.get("4h")
                if _phtf is None or getattr(_phtf, "empty", True):
                    _phtf = bundle.get("1h")
                enrich_render(best, _pdf, htf_df=_phtf)
                # A complete native structure may explain the pin only when the
                # pin wick actually touches one of its two validated boundaries.
                # This strict association is setup-owned; it never accepts a
                # generic nearby pattern merely because both share the frame.
                if (not isinstance(best.metadata.get("pinval_detected_pattern"), dict)
                        and not best.metadata.get("pin_location_association_checked")):
                    try:
                        from analysis.candle_counts import render_count as _pin_rc
                        from analysis.pinval import associate_pin_pattern as _pin_assoc
                        _pin_frame = _pdf.tail(_pin_rc(str(best.trigger_timeframe or ""), 200)).reset_index(drop=True)
                        _pin_atr = float((_pin_frame["high"] - _pin_frame["low"]).tail(14).mean() or 0.0)
                        _associated = _pin_assoc(
                            _pin_frame, pin_index=len(_pin_frame) - 1,
                            direction=best.direction,
                            pin_low=float(best.metadata.get("pin_low") or _pin_frame["low"].iloc[-1]),
                            pin_high=float(best.metadata.get("pin_high") or _pin_frame["high"].iloc[-1]),
                            atr_value=_pin_atr,
                        )
                        if isinstance(_associated, dict):
                            best.metadata["pinval_detected_pattern"] = _associated
                    except Exception as _assoc_exc:
                        print(f"PINVAL native association warning: {_assoc_exc}")
                # The generic pass supplies base/confirmation context only.
                # Geometry is reduced to the exact authorising zone and, when
                # present, the strictly associated native pivot line/pair.
                from analysis.pinval import pinval_apply_render_contract as _pcontract
                _pcontract(best, _pdf)
                # ── R99q23 PINVAL (its own file): the zone lane's pattern is
                # OPTIONAL — when the law sees one it is named and referenced,
                # never invented.
                try:
                    from analysis.pattern_law import engine_stamp as _es23
                    _es23(best.metadata, _pdf, "PINVAL")
                except Exception as _e23x:
                    print(f"PINVAL engine stamp warning: {_e23x}")
        except Exception:
            pass
        # Native geometry is an admission condition, not a renderer concern.
        # PINWALL quality is carried by this PINVAL identity, so a zone-only pin
        # must die here before it consumes a persisted public identity, monitor
        # row or later technical-confirmation path.  No opposite edge is fabricated.
        try:
            from analysis.publication_policy import geometry_publication_decision
            _pin_geometry = geometry_publication_decision(best, stage="alert")
        except Exception:
            _pin_geometry = None
        if _pin_geometry is None or not _pin_geometry.allowed:
            _reason = (_pin_geometry.reason if _pin_geometry is not None
                       else "PINVAL_GEOMETRY_POLICY_ERROR")
            PINVAL_ADMISSION_REJECTS[_reason] = int(
                PINVAL_ADMISSION_REJECTS.get(_reason, 0)) + 1
            return None
        # PINWALL quality is a PINVAL-owned diagnostic, never another setup
        # identity.  The four components ride on the one classic pin and may
        # mark it quality-qualified, but setup code, signal/public identity and
        # score remain PINVAL.  Historical PINWALLQ rows stay renderable only.
        try:
            _qdf = bundle.get(str(best.trigger_timeframe or "").lower())
            if _qdf is not None and len(_qdf) >= 20:
                _qscore, _qdetails = _pinwall_quality_score(_qdf, best.direction, best)
                best.metadata["pinwall_quality"] = _qdetails
                _comp_max = {"anatomy": 30.0, "location": 27.0, "context": 20.0, "bias": 10.0}
                _comp_fa = {
                    "anatomy": ("کیفیت آناتومی پین", "نسبت شدو به دامنه، محل کلوز و اندازهٔ بدنه نسبت به ATR."),
                    "location": ("کیفیت ناحیه و مکان", "نوع ناحیهٔ پین (FVG/فلیپ/عرضه-تقاضای تازه/ناحیهٔ کلیدی) و تازگی لمس."),
                    "context": ("کامپرشن و کانتکست کندلی", "فشردگی ۵ کندل اخیر نسبت به ATR و کندل‌های دوجی‌مانندِ پیش از پین."),
                    "bias": ("همسویی بایاس تایم بالاتر", "داوری گیت قطبیت ناحیه — نه جهت خودِ پین."),
                }
                for _k in ("anatomy", "location", "context", "bias"):
                    _v = float(_qdetails.get(_k) or 0.0)
                    _t, _d = _comp_fa[_k]
                    best.evidence = list(best.evidence or []) + [EvidenceItem(
                        f"pinq_{_k}", _t,
                        f"{_d} امتیاز جزء: {_v:g} از {_comp_max[_k]:g} ({_v / _comp_max[_k]:.0%}).",
                        _v >= 0.6 * _comp_max[_k], 2, timeframe=best.trigger_timeframe)]
                _qsettings = get_settings()
                _qmin = float(getattr(_qsettings, "pinwall_quality_min_score", 60.0))
                if bool(getattr(_qsettings, "pinwall_quality_enabled", True)):
                    _annotate_pinwall_quality(best, _qscore, _qdetails, _qmin)
        except Exception:
            pass
    return best


def _annotate_pinwall_quality(candidate: SignalCandidate, score: float,
                              details: dict, threshold: float) -> bool:
    """Attach the optional quality audit while preserving PINVAL identity.

    PINWALLQ is historical display compatibility only. A strong pin remains the
    same PINVAL candidate: no setup/signal/public-code rewrite, no extra score,
    no second provider and no semantic twin.
    """
    try:
        if candidate is None or str(candidate.setup_code or "").upper() != "PINVAL":
            return False
        qualified = float(score) >= float(threshold)
        md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        md.setdefault("pinwall_quality_score", dict(details or {}))
        md.update({
            "pinwall_quality_qualified": bool(qualified),
            "pinwall_quality_total": float(score),
            "pinwall_quality_threshold": float(threshold),
            "pinwall_quality_identity": "PINVAL",
            "pinwall_classic_fallback": not bool(qualified),
        })
        # Remove stale in-memory route markers if an old caller recycled a
        # pre-retirement object before persistence.
        md.pop("pinwall_quality_promoted", None)
        candidate.metadata = md
        return bool(qualified)
    except Exception:
        return False


def _pinwall_quality_score(df, direction: str, base: SignalCandidate) -> tuple[float, dict]:
    row = df.iloc[-1]; rng=max(float(row["high"])-float(row["low"]),1e-12); body=abs(float(row["close"])-float(row["open"]))
    is_long=direction=="LONG"; main_wick=(min(float(row["open"]),float(row["close"]))-float(row["low"])) if is_long else (float(row["high"])-max(float(row["open"]),float(row["close"])))
    opp_wick=(float(row["high"])-max(float(row["open"]),float(row["close"]))) if is_long else (min(float(row["open"]),float(row["close"]))-float(row["low"]))
    anatomy=0.0
    if main_wick/rng>=.70: anatomy+=12
    elif main_wick/rng>=.60: anatomy+=6
    close_pos=((float(row["close"])-float(row["low"]))/rng) if is_long else ((float(row["high"])-float(row["close"]))/rng)
    if close_pos>=.75: anatomy+=10
    elif close_pos>=.60: anatomy+=5
    atr_v=float((df["high"]-df["low"]).tail(14).mean())
    if body<.5*atr_v: anatomy+=8
    if opp_wick/rng>.15: anatomy=max(0,anatomy-6)
    md=base.metadata or {}; location=15.0 if md.get("pin_zone_kind") in {"FVG","FLIP","SD_FRESH","DEMAND","SUPPLY"} else 0.0
    # First-touch credit requires an explicit history verdict. Missing history
    # is UNKNOWN, not evidence that the zone has never been touched.
    if "touched" not in md:
        md["pinwall_touch_state"] = "UNKNOWN"
    elif md.get("touched") is False:
        md["pinwall_touch_state"] = "FIRST_TOUCH"
        location += 12
    else:
        md["pinwall_touch_state"] = "TOUCHED"
    recent=df.iloc[max(0,len(df)-6):len(df)-1]; avg=float((recent["high"]-recent["low"]).mean()) if not recent.empty else 0
    context=12.0 if atr_v>0 and avg<.6*atr_v else 0.0
    if any(abs(float(r["close"])-float(r["open"]))<=.12*max(float(r["high"])-float(r["low"]),1e-12) for _,r in recent.tail(2).iterrows()): context+=8
    # HTF/zone alignment must reflect REAL higher-timeframe polarity, not the
    # pin's own direction (base.bias is derived from the pin candle and would
    # make this term always true). The polarity gate's verdict is the real
    # alignment signal: AT_DEMAND/AT_SUPPLY = strong; *_FLIP post-breakout = strong.
    pol_reason=str(md.get("pin_polarity_reason") or "")
    if pol_reason in {"AT_DEMAND","AT_SUPPLY"}:
        bias_score=10.0
    elif pol_reason in {"SUPPLY_FLIP","DEMAND_FLIP"}:
        bias_score=8.0
    else:
        # Polarity gate absent/disabled: fall back to a neutral small credit
        # only when anatomy+location are already strong, never a free 10.
        bias_score=3.0 if anatomy+location>=45 else 0.0
    total=anatomy+location+context+bias_score
    return total,{"anatomy":anatomy,"location":location,"context":context,"bias":bias_score,"total":total}


def detect_pinwall_quality(bundle: MarketBundle, style: str) -> Optional[SignalCandidate]:
    """Historical import only; PINWALLQ has no live detector or identity.

    The four-component audit is optional metadata on ``detect_pinbar_zone``'s
    PINVAL candidate. Keeping this symbol inert also protects older imports
    from emitting a duplicate setup.
    """
    return None



# r40 SETUP-CONSOLIDATION (Viva 09-26): PINWALLQ is no longer emitted — its
# quality audit was merged INTO the classic pin (detect_pinbar_zone) and the
# surviving setup is PINWALL LEGACY (PINVAL) only. The detector function and
# every legacy display branch stay: old PINWALLQ rows must keep rendering.
PINWALL_QUALITY_DETECTORS: list = []

def _albrox_spike_context(df: np.ndarray | object) -> dict | None:
    # Placeholder marker; detector below works with pandas dataframes.
    return None


def detect_albrox(bundle: MarketBundle, style: str) -> Optional[SignalCandidate]:
    """r60 ALBROX (Viva 09-29 §6, dictated): the UNION setup.

    Lane A — pattern breaks/fades: the exact TECHCLASSIC engine under the
    ALBROX name (with-trend only, zones never veto, first-close doctrine).
    Lane B — zone break/reclaim: FVG / flip / supply-demand / order block —
    the trigger candle taps the zone and prints the FIRST close beyond its
    edge (or TOHOM pre-close; the ladder only arms while price stays beyond
    the level — CLOSE_THROUGH_INVALIDATION and the break contract guard it).
    Lane C — zone rejection scalp: tap the NEAR edge, close back out with
    rejection anatomy and NO close-through → counter-trend scalp confirmed
    ONLY by the TOHOM illusion engine (rejection_scalp + tohom_required).
    Per his law, zones may only ADD score here — they never gate.
    """
    settings = get_settings()
    if not getattr(settings, "albrox_enabled", False):
        return None
    try:
        from analysis.pattern_engine import detect_technoclassic as _tc_engine
        cand = _tc_engine(bundle, style, setup_code="ALBROX")
        if cand is not None:
            md = getattr(cand, "metadata", None)
            if isinstance(md, dict):
                md["albrox_lane"] = "ALBROX_LANEA"
                md["albrox_origin"] = "ALBROX_PATTERN_LANE"
                md["albrox_trigger"] = "PATTERN_EDGE_BREAK"
                md["albrox_pattern_trigger"] = True
            return cand
    except Exception as exc:
        print(f"ALBROX pattern lane skipped {getattr(bundle, 'symbol', '?')}: {exc}")
    return _albrox_zone_lane(bundle, style)


def _albrox_zones(sdf, bundle, structure_tf: str, atr_s: float) -> list:
    """Fresh zone inventory (r60): un-mitigated FVGs, pivot SD/flip zones and
    the freshest order blocks on the structure frame. Inventory only — the
    trigger is always a trigger-TF close or a TOHOM pre-close confirmation."""
    zones = []
    try:
        for direction in ("LONG", "SHORT"):
            f = _unmitigated_fvg_edge(sdf, direction, atr_s)
            if f:
                zones.append({"kind": "FVG", "bottom": float(f["bottom"]),
                              "top": float(f["top"]),
                              "ts": str(sdf["timestamp"].iloc[int(f["index"])]),
                              "score": 0})
    except Exception:
        pass
    try:
        for direction in ("LONG", "SHORT"):
            z = _context_zone(bundle, structure_tf, direction, atr_s)
            if z:
                lvl = float(z["level"])
                zones.append({"kind": str(z["kind"]), "bottom": lvl - 0.25 * atr_s,
                              "top": lvl + 0.25 * atr_s, "ts": "",
                              "score": 1 if str(z["kind"]) == "FLIP" else 0})
    except Exception:
        pass
    try:
        o = sdf["open"].values[-70:]
        h = sdf["high"].values[-70:]
        l = sdf["low"].values[-70:]
        c = sdf["close"].values[-70:]
        ts70 = sdf["timestamp"].iloc[-70:]
        for i in range(len(c) - 3, 2, -1):        # bullish OB: last down candle before displacement up
            if c[i] < o[i] and c[i + 1] > h[i] and c[i + 2] > h[i]:
                zones.append({"kind": "OB_DEMAND", "bottom": float(l[i]),
                              "top": float(h[i]), "ts": str(ts70.iloc[i]), "score": 1})
                break
        for i in range(len(c) - 3, 2, -1):        # bearish OB: last up candle before displacement down
            if c[i] > o[i] and c[i + 1] < l[i] and c[i + 2] < l[i]:
                zones.append({"kind": "OB_SUPPLY", "bottom": float(l[i]),
                              "top": float(h[i]), "ts": str(ts70.iloc[i]), "score": 1})
                break
    except Exception:
        pass
    return zones[:6]


def _albrox_owned_watch_pattern(metadata: dict, frame, direction: str):
    """Promote one already-detected, edge-relevant watch line—never refit.

    A zone alert may legitimately stand on a standalone trend edge rather than
    a complete two-line pattern.  The old principal lock converted ``None`` to
    an empty locked chart and also hid ``render_line_watch``.  This adapter can
    preserve an existing exact watched edge only when it is the directional
    break edge and projects onto the setup's own level.  Otherwise the caller
    suppresses the candidate instead of inventing unrelated geometry.
    """
    try:
        if not isinstance(metadata, dict) or frame is None or len(frame) < 7:
            return None
        from analysis.render_kit import (line_y as _line_y,
                                         strict_standard_pivot_envelope_ok)
        n = len(frame) - 1
        target = float(metadata.get("viva_break_line")
                       or metadata.get("viva_breakout_line") or 0.0)
        atr_v = float((frame["high"] - frame["low"]).tail(14).mean() or 0.0)
        wanted = "HIGH" if str(direction).upper() == "LONG" else "LOW"
        ranked = []
        for raw in (metadata.get("render_line_watch") or []):
            if not isinstance(raw, dict):
                continue
            side = str(raw.get("side") or "").upper()
            side = "HIGH" if side == "UPPER" else ("LOW" if side == "LOWER" else side)
            if side != wanted:
                continue
            p0, p1 = raw.get("p0"), raw.get("p1")
            if not (isinstance(p0, dict) and isinstance(p1, dict)):
                continue
            points = []
            for point in (p0, p1):
                price = float(point.get("price") or 0.0)
                if price <= 0:
                    points = []
                    break
                points.append({"ts": str(point.get("ts") or point.get("timestamp") or ""),
                               "timestamp": str(point.get("timestamp") or point.get("ts") or ""),
                               "index": point.get("index"), "price": price,
                               "anchor_role": "DEFINING"})
            if len(points) < 2:
                continue
            line = {
                "side": side,
                "slope": float(raw.get("slope") or 0.0),
                "intercept": float(raw.get("intercept") or 0.0),
                "log_fit": bool(raw.get("log_fit")),
                "log_slope": float(raw.get("log_slope") or 0.0),
                "log_intercept": float(raw.get("log_intercept") or 0.0),
                "x0": min(int(p.get("index")) for p in points if p.get("index") is not None),
                "x1": n,
                "points": points,
                "touch_count": int(raw.get("touch_count") or 0),
                "touch_evidence": list(raw.get("touch_evidence") or []),
                "touch_indices": list(raw.get("touch_indices") or []),
                "exact_anchor_pair": True,
                "validated_edge": True,
            }
            contacts = max(
                int(line.get("touch_count") or 0),
                len(line.get("touch_evidence") or []),
                len(line.get("touch_indices") or []),
                len(line.get("points") or []),
            )
            if contacts <= 3:
                continue
            projected = float(_line_y(line, n))
            tolerance = max(1.25 * atr_v, 0.015 * max(abs(target), abs(projected), 1e-12))
            if target > 0 and abs(projected - target) > tolerance:
                continue
            if not strict_standard_pivot_envelope_ok(line, frame.reset_index(drop=True)):
                continue
            ranked.append((abs(projected - target) if target > 0 else 0.0, line))
        if not ranked:
            return None
        line = min(ranked, key=lambda pair: pair[0])[1]
        return {
            "type": "TRENDLINE", "law_slug": "TRENDLINE", "law_valid": True,
            "near_break": True, "lines": [line],
            "select_state": "FRESH_BREAK", "break_state": "FRESH_BREAK",
            "geometry_owner": "ALBROX_DETECTOR", "engine_geometry": True,
            "trade_geometry": True,
        }
    except Exception:
        return None


def _albrox_zone_lane(bundle, style):
    settings = get_settings()
    structure_tf, _refine_tf, trigger_tf = timeframe_profile(style)
    if str(trigger_tf or "").strip().lower() == "1d":
        try:
            from analysis.setup_timeframes import smart_money_albrox_analysis_enabled
            if not smart_money_albrox_analysis_enabled():
                return None
        except Exception:
            return None
    if not _ensure_frames(bundle, (structure_tf, trigger_tf)):
        return None
    sdf, tdf = bundle.get(structure_tf), bundle.get(trigger_tf)
    if sdf is None or len(sdf) < 60 or tdf is None or len(tdf) < 6:
        return None
    atr_s = atr_sma_value(sdf, 14)
    atr_t = atr_sma_value(tdf, 14) or atr_s
    if atr_t <= 0:
        return None
    zones = _albrox_zones(sdf, bundle, structure_tf, atr_s)
    row, prev = tdf.iloc[-1], tdf.iloc[-2]
    close, prev_close = float(row["close"]), float(prev["close"])
    body = abs(close - float(row["open"]))
    from analysis.trade_management import structural_buffer, clamp_path_to_band
    from analysis.models import generate_viva_public_code
    from analysis.pattern_engine import alert_lineage_key
    for z in zones:
        zlo, zhi = sorted((float(z["bottom"]), float(z["top"])))
        tapped_long = float(row["low"]) <= zhi and float(row["low"]) >= zlo - 0.5 * atr_t
        tapped_short = float(row["high"]) >= zlo and float(row["high"]) <= zhi + 0.5 * atr_t
        direction, edge, scalp = None, None, False
        # Lane B — first close beyond the edge after the tap (break/reclaim)
        if tapped_long and close > zhi and prev_close <= zhi and body >= 0.25 * atr_t:
            direction, edge, scalp = "LONG", zhi, False
        elif tapped_short and close < zlo and prev_close >= zlo and body >= 0.25 * atr_t:
            direction, edge, scalp = "SHORT", zlo, False
        # Lane C — rejection at the near edge with pin anatomy, no close-through
        if direction is None:
            body_top = max(float(row["open"]), close)
            body_bottom = min(float(row["open"]), close)
            rng = max(float(row["high"]) - float(row["low"]), 1e-12)
            if tapped_short and close < zlo - 0.10 * atr_t and prev_close < zlo \
                    and (float(row["high"]) - body_top) >= 0.45 * rng:
                direction, edge, scalp = "SHORT", zlo, True
            elif tapped_long and close > zhi + 0.10 * atr_t and prev_close > zhi \
                    and (body_bottom - float(row["low"])) >= 0.45 * rng:
                direction, edge, scalp = "LONG", zhi, True
        if direction is None or edge is None:
            continue
        entry = close
        buffer = structural_buffer(entry)
        sl = (zlo - buffer) if direction == "LONG" else (zhi + buffer)
        if (direction == "LONG" and sl >= entry) or (direction == "SHORT" and sl <= entry):
            continue
        # r61.1 SANE-ZONE LAW: no 4.7%-wide «zones», no stop glued to the box
        # («این چه ناحیه ای است که دنبال سیگناله؟؟» / «کمتر از ۱ سنت»).
        from analysis.trade_management import sane_zone_geometry_ok as _szg61
        if not _szg61(zlo, zhi, entry, sl, direction, atr_t, str(style),
                      trigger_tf=str(trigger_tf)):  # R64: floor ≤ 0.9× TF ceiling
            continue
        risk = abs(entry - sl)
        if risk <= 0 or risk > 0.06 * entry:
            continue
        path, _psrc = clamp_path_to_band(entry, str(trigger_tf), 5.0 * risk)
        if path <= risk:
            continue
        tp2 = entry + path if direction == "LONG" else entry - path
        tp1 = entry + (tp2 - entry) / 3.0 if direction == "LONG" else entry - (entry - tp2) / 3.0
        _kind = str(z["kind"])
        _ts = str(z.get("ts") or str(row["timestamp"])[:16])
        # ── 10-09 PINWALL ROUTING (Viva: «این اجازه فقط مختص پینوال است»):
        # a COUNTER-TREND zone-rejection scalp (Lane C, pin anatomy) mints as
        # PINVAL. Lane-B zone BREAKS always keep ALBROX + the break contract.
        _ct1009 = bool(scalp) and _parent_countertrend_1009(bundle, trigger_tf, direction)
        _code1009 = "PINVAL" if _ct1009 else "ALBROX"
        cand = SignalCandidate(
            signal_id=f"viva-{'pinv' if _ct1009 else 'albroxz'}-{bundle.symbol}-{trigger_tf}-{str(row['timestamp'])[:16]}-{_kind}-{direction}",
            symbol=str(bundle.symbol), style=str(style).upper(), setup_code=_code1009,
            setup_name=SETUP_NAMES[_code1009],
            strategy_fa=(f"پینوال | پین‌بار {'صعودی 🟢' if direction == 'LONG' else 'نزولی 🔴'} "
                         f"در ناحیهٔ {_kind} — فقط با تأیید موتور توهم"
                         if _ct1009 else
                         ("آلبروکس | اسکلپ ریجکت ناحیه — فقط با تأیید موتور توهم" if scalp
                          else f"آلبروکس | شکست ناحیهٔ {_kind} — اولین کلوز یا موتور توهم")),
            direction=direction, score=min(10, 7 + int(z.get("score") or 0)),
            status="EDUCATIONAL",
            entry_zone_bottom=zlo, entry_zone_top=zhi,
            planned_entry=entry, sl=float(sl), tp1=float(tp1), tp2=float(tp2),
            rr_tp1=abs(tp1 - entry) / max(risk, 1e-12),
            rr_tp2=abs(tp2 - entry) / max(risk, 1e-12),
            bias="BULLISH" if direction == "LONG" else "BEARISH",
            trigger_timeframe=str(trigger_tf),
            evidence=[EvidenceItem(
                "albrox_zone", f"ناحیهٔ {_kind} روی {structure_tf}",
                (f"ناحیهٔ {_kind} [{_n2(zlo)} تا {_n2(zhi)}] در {structure_tf} لمس شد و کندل "
                 f"{str(trigger_tf).upper()} " +
                 ("داخل آن ریجکت کرد" if scalp else "با اولین کلوز از لبهٔ آن عبور کرد") +
                 f" (لبهٔ {_n2(edge)}). ناحیه‌ها فقط امتیاز می‌دهند؛ تأیید = کلوز معتبر فراتر "
                 "از لبه یا موتور توهم پیش از کلوز."),
                True, 2, level=edge, timeframe=str(structure_tf)),
            ],
            warnings=[
                "این تحلیل تا بسته‌شدن کندلِ تأییدیِ معتبر، دستور ورود نیست.",
                f"عبور معتبر قیمت از {_n2(sl)} سناریوی تحلیلی را باطل می‌کند.",
            ],
            mandatory_gates={"albrox_zone_rejection" if scalp else "albrox_zone_break": True},
        )
        _lk = alert_lineage_key(_code1009, str(bundle.symbol), str(trigger_tf),
                                str(structure_tf), _kind, direction,
                                [{"timestamp": _ts, "price": edge},
                                 {"timestamp": str(row["timestamp"]), "price": entry}],
                                is_break=not scalp)
        cand.metadata.update({
            "strategy_variant": "ALBROX_ZONE", "zone_kind": _kind, "poi_type": _kind,
            "viva_break_line": edge, "viva_breakout_line": edge,
            "break_direction": "UP" if direction == "LONG" else "DOWN",
            "atr": atr_t, "touched": True, "scalp": bool(scalp),
            "public_code": generate_viva_public_code(_code1009, style),
            "albrox_lane": "ALBROX_LANEC" if scalp else "ALBROX_LANEB",
            "albrox_origin": "ALBROX_ZONE_LANE",
            "albrox_trigger": "ZONE_REJECTION" if scalp else "ZONE_BREAK_RECLAIM",
            "albrox_pattern_trigger": False,
            "stop_owner": f"{_code1009}_DETECTOR",
            "stop_owner_policy": ("PIN_ALBROX_ZONE_REJECTION_FAR_EDGE" if _ct1009
                                  else ("ALBROX_ZONE_REJECTION_FAR_EDGE" if scalp
                                        else "ALBROX_ZONE_FAR_EDGE")),
            "stop_owner_locked": True,
            "detector_stop": float(sl),
            "detector_stop_entry": float(entry),
            "stop_anchor": float(zlo if direction == "LONG" else zhi),
            "stop_anchor_kind": "ALBROX_ZONE_FAR_EDGE",
            "stop_anchor_tf": str(structure_tf).lower(),
            "stop_buffer": float(buffer),
            "stop_contract_version": "SETUP_OWNED_V1",
        })
        if scalp:
            cand.metadata["rejection_scalp"] = True
            cand.metadata["tohom_required"] = True
        if _ct1009:
            # a scalp is not a break: no contract. Pin premise for the lift.
            cand.metadata.pop("break_direction", None)
            cand.metadata.update({
                "pinv": 1, "pin_tf": str(trigger_tf),
                "pin_high": float(row["high"]), "pin_low": float(row["low"]),
                "pin_ts": str(row["timestamp"]),
                "pin_zone_kind": _kind, "pin_shape": "PINBAR",
                "pin_routed_from": "ALBROX_LANEC",
            })
        if _lk:
            cand.metadata["alert_lineage_key"] = _lk
        try:  # r41 parity: zone-lane charts paint zones/HTF context like every setup
            from analysis.render_kit import enrich_render
            enrich_render(cand, tdf, htf_df=sdf)
            if str(cand.setup_code).upper() == "PINVAL":
                # Lane-C was routed into the PIN family.  Generic geometry that
                # enrich_render happened to find is not the reason this pin
                # exists, so it may not be locked under ALBROX ownership.  Keep
                # only the exact authorising zone and an optional native shape
                # whose boundary the routed pin wick genuinely touches.
                from analysis.pinval import (associate_pin_pattern as _pin_assoc,
                                             pinval_apply_render_contract as _pin_contract)
                _associated_pin = _pin_assoc(
                    tdf.reset_index(drop=True), pin_index=len(tdf) - 1,
                    direction=cand.direction,
                    pin_low=float(cand.metadata.get("pin_low") or row["low"]),
                    pin_high=float(cand.metadata.get("pin_high") or row["high"]),
                    atr_value=float(atr_t),
                )
                if isinstance(_associated_pin, dict):
                    _associated_pin["pinval_owned"] = True
                    _associated_pin["routed_from"] = "ALBROX_LANEC"
                    cand.metadata["pinval_detected_pattern"] = _associated_pin
                cand.metadata.update({
                    "pin_authorizing_zone": {
                        "kind": _kind, "bottom": zlo, "top": zhi,
                        "x0": 0, "ts0": _ts, "tf": str(structure_tf).lower(),
                        "bias": "DEMAND" if direction == "LONG" else "SUPPLY",
                        "source": "ALBROX_ZONE_REJECTION",
                        "detector_side": "LOW" if direction == "LONG" else "HIGH",
                    },
                    "pin_zone_bias": "DEMAND" if direction == "LONG" else "SUPPLY",
                    "pin_zone_source": "ALBROX_ZONE_REJECTION",
                    "pin_zone_locked": True,
                    "pin_setup_owned_zones": True,
                })
                _pin_contract(cand, tdf)
                try:
                    from analysis.pattern_law import engine_stamp as _es23
                    _es23(cand.metadata, tdf, "PINVAL")
                except Exception as _e23p:
                    print(f"PINVAL routed ALBROX stamp warning: {_e23p}")
            else:
                # ── R99q23 ALBROX (its own file): the union lane (TLBREAK +
                # TECHCLASSIC + zones) carries the law of whichever geometry
                # its chart actually draws.
                try:
                    from analysis.pattern_law import engine_stamp as _es23
                    _es23(cand.metadata, tdf, "ALBROX")
                    from analysis.principal_geometry import lock_principal_geometry as _lock_albrox
                    _selected_albrox = _lock_albrox(cand.metadata, owner="ALBROX_DETECTOR")
                    if _selected_albrox is None:
                        _watch_albrox = _albrox_owned_watch_pattern(
                            cand.metadata, tdf, cand.direction)
                        if isinstance(_watch_albrox, dict):
                            _selected_albrox = _lock_albrox(
                                cand.metadata, preferred=_watch_albrox,
                                owner="ALBROX_DETECTOR")
                    cand.metadata["geometry_publication_required"] = True
                    cand.metadata["albrox_actionable_geometry"] = bool(_selected_albrox)
                except Exception as _e23x:
                    print(f"ALBROX engine stamp warning: {_e23x}")
        except Exception as _render_exc:
            print(f"ALBROX/PINVAL render contract warning: {_render_exc}")
        # Preserve detector truth even when no ALBROX-owned edge can be
        # serialized.  The shared publication boundary (not the detector) owns
        # suppression of every chart-bearing stage; no renderer refit is legal.
        if (str(cand.setup_code).upper() == "ALBROX"
                and not bool(cand.metadata.get("albrox_actionable_geometry"))):
            cand.metadata["geometry_publication_required"] = True
            cand.metadata["geometry_publication_blocked"] = \
                "ALBROX_OWNED_GEOMETRY_NOT_PAINTABLE"
        return cand
    return None

ALBROX_DETECTORS = [detect_albrox]
PINVAL_DETECTORS = [detect_pinbar_zone]
SETUP_NAMES["TECHCLASSIC"] = "TechnoClassic Native Pattern Break"
SETUP_NAMES_FA["TECHCLASSIC"] = "تکنوکلاسیک | شکست الگوی کلاسیک در تایم‌فریم مبدأ با اولین کلوز معتبر"

def detect_technoclassic(bundle, style: str) -> Optional[SignalCandidate]:
    """Stage-5 wrapper: keeps the module gate (experimental symbol allowlists)
    uniform while the real engine lives in analysis/pattern_engine.py."""
    from analysis.pattern_engine import detect_technoclassic as _tc
    return _tc(bundle, style)


TECHCLASSIC_DETECTORS = [detect_technoclassic]
