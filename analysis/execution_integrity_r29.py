"""R29 final execution integration.

This layer sits beside the five existing setup cores. It never creates a CORE
from context alone and never rewrites Telegram/public identity fields.
All geometry is causal: pivots used for decisions are confirmed pivots and
event timestamps never point into the future.

R29 keeps three answers separate:
  CORE       -> does a setup already exist?
  CONTEXT    -> what is the market doing?
  EXECUTION  -> can the existing setup execute now?
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from analysis.indicators import atr, pivots


TF_STOP_FLOOR_PCT = {
    "1m": 0.20, "3m": 0.25, "5m": 0.30, "15m": 0.45,
    "30m": 0.55, "1h": 0.75, "2h": 0.90, "4h": 1.20, "1d": 2.00,
}

MTF_MAP = {"15m": "5m", "1h": "15m", "4h": "1h", "1d": "4h"}
KNOWN_CORES = {"ALBROX", "PINVAL", "PINWALLQ", "TLBREAK", "TECHCLASSIC",
               "LSR", "BOS1", "TLR", "SDR", "IFVG", "P1234"}

EDGE_EVENTS = {
    "EDGE_NEAR", "EDGE_TOUCH", "BREAK_INTRABAR", "BREAK_CLOSED",
    "RETEST", "REJECTION", "INVALIDATION", "TARGET_REACHED",
}


@dataclass(frozen=True)
class CausalPivot:
    index: int
    timestamp: str
    price: float
    kind: str
    confirmation_timestamp: str
    strength: int
    source_tf: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _ts(v: Any) -> str:
    try:
        return pd.Timestamp(v).isoformat()
    except Exception:
        return str(v)


def causal_pivots(df: pd.DataFrame, source_tf: str, left: int = 3,
                  right: int = 3) -> Tuple[CausalPivot, ...]:
    """Return only pivots whose right-side confirmation bars are already closed."""
    if df is None or len(df) < left + right + 1:
        return ()
    highs, lows = pivots(df, left, right)
    out = []
    for kind, points in (("HIGH", highs), ("LOW", lows)):
        for p in points:
            idx = int(p["index"])
            confirm_idx = idx + right
            if confirm_idx >= len(df):
                continue
            out.append(CausalPivot(
                index=idx,
                timestamp=_ts(df["timestamp"].iloc[idx]),
                price=float(p["price"]),
                kind=kind,
                confirmation_timestamp=_ts(df["timestamp"].iloc[confirm_idx]),
                strength=left + right,
                source_tf=str(source_tf),
            ))
    return tuple(sorted(out, key=lambda p: p.index))


def _slope_quality(df: pd.DataFrame, direction: str, lookback: int = 32) -> Tuple[float, str]:
    if df is None or len(df) < 8:
        return 0.0, "INSUFFICIENT_DATA"
    x = np.arange(min(lookback, len(df)), dtype=float)
    close = pd.to_numeric(df["close"].tail(len(x)), errors="coerce").to_numpy()
    if len(close) < 8 or not np.all(np.isfinite(close)):
        return 0.0, "INSUFFICIENT_DATA"
    norm = (close[-1] - close[0]) / max(abs(close[0]), 1e-12) * 100.0
    expected = 1 if str(direction).upper() == "LONG" else -1
    sign = 1 if norm > 0.05 else -1 if norm < -0.05 else 0
    quality = min(100.0, abs(norm) * 25.0)
    if sign == expected:
        quality += 20.0
    elif sign and sign != expected:
        quality *= 0.35
    return max(0.0, min(100.0, quality)), (
        "UPTREND" if sign > 0 else "DOWNTREND" if sign < 0 else "RANGING"
    )


def trend_quality(frames: Mapping[str, Any], trigger_tf: str,
                  direction: str) -> Dict[str, Any]:
    tf = str(trigger_tf or "").lower()
    local_score, structure = _slope_quality(frames.get(tf), direction)
    htf = MTF_MAP.get(tf)
    htf_score, _ = _slope_quality(frames.get(htf), direction) if htf else (0.0, "")
    broader = {"15m": "1h", "1h": "4h", "4h": "1d"}.get(tf)
    broader_score, _ = _slope_quality(frames.get(broader), direction) if broader else (0.0, "")
    aligned = sum(x >= 50 for x in (local_score, htf_score, broader_score))
    conflict = sum(x < 25 for x in (local_score, htf_score, broader_score)) >= 2
    score = int(max(0, min(100, local_score * 0.55 + htf_score * 0.30 + broader_score * 0.15)))
    if aligned >= 2:
        score = min(100, score + 10)
    return {
        "direction": str(direction).upper(),
        "strength": int(local_score),
        "structure": structure,
        "momentum": "BULLISH" if local_score >= 50 and str(direction).upper() == "LONG"
                    else "BEARISH" if local_score >= 50 and str(direction).upper() == "SHORT"
                    else "NEUTRAL",
        "HTF_alignment": "ALIGNED" if htf_score >= 50 else "CONFLICT" if htf_score else "UNKNOWN",
        "MTF_alignment": "ALIGNED" if aligned >= 2 else "CONFLICT" if conflict else "MIXED",
        "trend_quality": score,
        "conflict": bool(conflict),
        "evidence": {
            "local": round(local_score, 2),
            "mtf": round(htf_score, 2),
            "htf": round(broader_score, 2),
        },
    }


def _local_base(df: pd.DataFrame, direction: str, bars: int = 10) -> Dict[str, Any]:
    """Return the latest compact *causal* base before a directional impulse.

    ``latest`` is a time decision, not a smallest-range contest: inspect the
    newest closed candle first, then walk backwards only a short distance.  For
    that impulse choose the longest immediately-preceding window that remains
    locally compact (≤2.5 ATR). No future bar or centred pivot is used.
    """
    direction = str(direction or "").upper()
    if direction not in {"LONG", "SHORT"}:
        return {"valid": False, "reason": "DIRECTION_INVALID"}
    if df is None or len(df) < 18:
        return {"valid": False, "reason": "INSUFFICIENT_DATA"}
    try:
        frame = df.reset_index(drop=True).copy()
        for column in ("open", "high", "low", "close"):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if frame[["open", "high", "low", "close"]].tail(32).isna().any().any():
            return {"valid": False, "reason": "OHLC_INVALID"}
        atr_series = atr(frame)
        recent_start = max(0, len(frame) - 32)
        # The newest closed decision bar owns the latest local base. If its
        # immediately preceding window is not compact, the micro-base fallback
        # below uses the newest three bars; an older compact range never wins
        # merely because it looks prettier.
        first_impulse = len(frame) - 1
        # Chronology outranks candle colour: several setup cores validate a
        # line/zone break while the newest bar is a doji or retest candle. The
        # newest qualifying base is therefore selected first; direction match
        # remains explicit audit evidence, never a reason to choose an older base.
        for require_direction in (False,):
            for impulse_idx in range(len(frame) - 1, first_impulse - 1, -1):
                av = float(atr_series.iloc[impulse_idx]) if pd.notna(
                    atr_series.iloc[impulse_idx]) else 0.0
                if av <= 0:
                    continue
                impulse = frame.iloc[impulse_idx]
                signed = float(impulse["close"]) - float(impulse["open"])
                expected = signed > 0 if direction == "LONG" else signed < 0
                if require_direction and not expected:
                    continue
                choices = []
                max_width = min(int(bars), impulse_idx - recent_start)
                for width in range(3, max_width + 1):
                    start = impulse_idx - width
                    base = frame.iloc[start:impulse_idx]
                    if len(base) != width:
                        continue
                    lo = float(base["low"].min())
                    hi = float(base["high"].max())
                    span = hi - lo
                    # A zero-range base can occur on coarse/tick-constrained
                    # tapes; the boundary still receives a non-zero buffer.
                    if not (lo > 0 and hi >= lo and span <= 2.50 * av):
                        continue
                    compression = float((base["high"] - base["low"]).mean()) / av
                    choices.append((width, -compression, start, lo, hi, span))
                if not choices:
                    continue
                width, neg_comp, start, lo, hi, span = max(choices)

                def _stamp(index: int) -> str:
                    try:
                        return _ts(frame["timestamp"].iloc[index])
                    except Exception:
                        return ""

                return {
                    "valid": True,
                    "bottom": float(lo), "top": float(hi), "span": float(span),
                    "bars": int(width), "compression_atr": round(-neg_comp, 3),
                    "base_start_index": int(start),
                    "base_end_index": int(impulse_idx - 1),
                    "impulse_index": int(impulse_idx),
                    "base_start_timestamp": _stamp(start),
                    "base_end_timestamp": _stamp(impulse_idx - 1),
                    "impulse_timestamp": _stamp(impulse_idx),
                    "impulse_open": float(impulse["open"]),
                    "impulse_high": float(impulse["high"]),
                    "impulse_low": float(impulse["low"]),
                    "impulse_close": float(impulse["close"]),
                    "impulse_direction": direction,
                    "impulse_direction_match": bool(expected),
                    "atr": float(av),
                    "source": "LATEST_CAUSAL_LOCAL_BASE_V2",
                }
        # No compression window met the calibrated threshold. A valid setup
        # still needs structural invalidation, so use the newest three closed
        # candles as a causal micro-base rather than falling back to a percent.
        width = min(3, len(frame))
        start = len(frame) - width
        micro = frame.iloc[start:]
        lo = float(micro["low"].min())
        hi = float(micro["high"].max())
        av = float(atr_series.iloc[-1]) if pd.notna(atr_series.iloc[-1]) else 0.0
        if lo > 0 and hi >= lo and av > 0:
            impulse = frame.iloc[-1]

            def _stamp_micro(index: int) -> str:
                try:
                    return _ts(frame["timestamp"].iloc[index])
                except Exception:
                    return ""

            signed = float(impulse["close"]) - float(impulse["open"])
            expected = signed > 0 if direction == "LONG" else signed < 0
            return {
                "valid": True,
                "bottom": lo, "top": hi, "span": hi - lo,
                "bars": int(width),
                "compression_atr": round(float((micro["high"] - micro["low"]).mean()) / av, 3),
                "base_start_index": int(start),
                "base_end_index": int(len(frame) - 1),
                "impulse_index": int(len(frame) - 1),
                "base_start_timestamp": _stamp_micro(start),
                "base_end_timestamp": _stamp_micro(len(frame) - 1),
                "impulse_timestamp": _stamp_micro(len(frame) - 1),
                "impulse_open": float(impulse["open"]),
                "impulse_high": float(impulse["high"]),
                "impulse_low": float(impulse["low"]),
                "impulse_close": float(impulse["close"]),
                "impulse_direction": direction,
                "impulse_direction_match": bool(expected),
                "atr": av,
                "source": "LATEST_CAUSAL_MICRO_BASE_FALLBACK_V2",
                "compact": False,
            }
        return {"valid": False, "reason": "NO_LOCAL_BASE"}
    except Exception as exc:
        return {"valid": False, "reason": "LOCAL_BASE_ERROR",
                "detail": str(exc)[:160]}


def local_base_stop(df: pd.DataFrame, direction: str, entry: float,
                    market: Optional[Mapping[str, Any]] = None,
                    source_tf: str = "", bars: int = 10,
                    base: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Build the canonical initial stop strictly behind the latest local base.

    The base boundary is market structure; the standard five-tick/0.10% buffer
    is placed beyond it.  A percentage cap is never allowed to pull the stop
    back inside that base—monetary risk is handled by position sizing.
    """
    direction = str(direction or "").upper()
    try:
        entry = float(entry or 0.0)
    except Exception:
        entry = 0.0
    found = dict(base or _local_base(df, direction, bars=bars))
    found["source_tf"] = str(source_tf or "").lower()
    if not found.get("valid"):
        return found
    try:
        from analysis.trade_management import structural_buffer
        if direction == "LONG":
            # The departure/rejection candle's wick is part of the local base's
            # fatal-side structure (important for a reversal off a range floor).
            boundary = min(float(found["bottom"]),
                           float(found.get("impulse_low") or found["bottom"]))
        else:
            boundary = max(float(found["top"]),
                           float(found.get("impulse_high") or found["top"]))
        buffer = float(structural_buffer(boundary or entry, dict(market or {})))
        stop = boundary - buffer if direction == "LONG" else boundary + buffer
        side_ok = ((direction == "LONG" and 0 < stop < entry and boundary < entry)
                   or (direction == "SHORT" and stop > entry and boundary > entry))
        if entry <= 0 or not side_ok:
            return {**found, "valid": False, "reason": "BASE_WRONG_SIDE",
                    "boundary": boundary, "buffer": buffer,
                    "proposed_stop": float(stop)}
        return {
            **found,
            "valid": True,
            "boundary": float(boundary),
            "buffer": float(buffer),
            "stop": float(stop),
            "stop_distance_pct": float(abs(entry - stop) / entry * 100.0),
            "stop_source": "LATEST_LOCAL_BASE_PLUS_STRUCTURAL_BUFFER",
        }
    except Exception as exc:
        return {**found, "valid": False, "reason": "LOCAL_BASE_STOP_ERROR",
                "detail": str(exc)[:160]}


def apply_local_base_stop(candidate: Any, frame: Optional[pd.DataFrame],
                          source_tf: str = "",
                          base: Optional[Mapping[str, Any]] = None,
                          entry: float = 0.0) -> Dict[str, Any]:
    """Apply local-base geometry to a mutable plan and leave an audit packet."""
    md = (getattr(candidate, "metadata", None)
          if isinstance(getattr(candidate, "metadata", None), dict) else {})
    # A final published plan is immutable.  Stage B carries an explicitly
    # pre-confirmation READY snapshot: its chart geometry stays fixed, while the
    # first close is still entitled to one latest-causal-base stop before the
    # atomic READY→CONFIRMED promotion.
    _snapshot = md.get("confirmed_snapshot")
    _snapshot_phase = (str((_snapshot or {}).get("snapshot_phase") or "CONFIRMED").upper()
                       if isinstance(_snapshot, dict) else "")
    if isinstance(_snapshot, dict) and _snapshot_phase != "READY":
        return {"valid": False, "reason": "FROZEN_SNAPSHOT_IMMUTABLE"}
    result = local_base_stop(
        frame, str(getattr(candidate, "direction", "") or ""),
        float(entry or getattr(candidate, "planned_entry", 0) or 0),
        getattr(candidate, "market", {}) if isinstance(getattr(candidate, "market", {}), dict) else {},
        source_tf=source_tf or str(getattr(candidate, "trigger_timeframe", "") or ""),
        base=base,
    )

    # Setup engines that explicitly own their invalidation geometry outrank this
    # shared confirmation adapter. The LocalBase remains useful audit evidence,
    # but it is advisory: replacing a wick/rail/pivot/zone stop here would make
    # the chart, detector packet and persisted SL describe different plans.
    try:
        from analysis.stop_ownership import owned_stop_contract
        owner = owned_stop_contract(candidate)
    except Exception:
        owner = {"valid": False}
    if (md.get("stop_owner_locked") and md.get("stop_owner")
            and not owner.get("valid")):
        # A malformed locked detector contract is a detector bug, not
        # permission for the shared adapter to invent a replacement. Keep the
        # value untouched so the owning funnel can reject it fail-closed.
        md["stop_contract_error"] = str(
            owner.get("reason") or "OWNED_STOP_CONTRACT_INVALID")
        md["local_base_advisory"] = {
            **dict(result),
            "would_replace_stop": (float(result.get("stop"))
                                    if result.get("valid") else None),
            "owned_stop_invalid": True,
        }
        candidate.metadata = md
        return {
            "valid": False,
            "preserved": True,
            "reason": "OWNED_STOP_CONTRACT_INVALID",
            "owner": str(md.get("stop_owner") or ""),
            "policy": str(md.get("stop_owner_policy") or ""),
            "stop": float(getattr(candidate, "sl", 0) or 0),
            "local_base_valid": bool(result.get("valid")),
            "proposed_local_base_stop": (float(result.get("stop"))
                                           if result.get("valid") else None),
        }
    if owner.get("valid"):
        preferred = float(owner["stop"])
        current = float(getattr(candidate, "sl", 0) or 0)
        candidate.sl = preferred
        advisory = dict(result)
        advisory["would_replace_stop"] = (float(result.get("stop"))
                                            if result.get("valid") else None)
        advisory["current_stop"] = current
        advisory["owned_stop"] = preferred
        md["local_base_advisory"] = advisory
        # A legacy 6b10b19 overwrite may already be present on an unfrozen row.
        # Keep it as history, but remove it from canonical authority so a later
        # policy pass cannot restore the generic stop over the detector value.
        legacy_local = md.pop("local_base_stop", None)
        if isinstance(legacy_local, dict):
            md["superseded_local_base_stop"] = legacy_local
        md.pop("local_base", None)
        md.pop("local_base_stop_error", None)
        md["stop_owner_preserved"] = True
        md["stop_owner_preserved_against"] = "LATEST_LOCAL_BASE"
        md["stop_policy"] = str(owner.get("policy") or "DETECTOR_OWNED")
        md["stop_source"] = str(owner.get("owner") or "DETECTOR")
        candidate.metadata = md
        return {
            "valid": True,
            "preserved": True,
            "reason": "STOP_OWNER_PRESERVED",
            "owner": str(owner.get("owner") or ""),
            "policy": str(owner.get("policy") or ""),
            "stop": preferred,
            "previous_stop": current,
            "local_base_valid": bool(result.get("valid")),
            "proposed_local_base_stop": (float(result.get("stop"))
                                           if result.get("valid") else None),
        }

    md["local_base"] = {key: value for key, value in result.items()
                        if key not in {"stop_source"}}
    if result.get("valid"):
        previous = float(getattr(candidate, "sl", 0) or 0)
        stop = float(result["stop"])
        candidate.sl = stop
        packet = dict(result)
        packet["previous_stop"] = previous
        md["local_base_stop"] = packet
        md["stop_policy"] = "LATEST_LOCAL_BASE"
        md["stop_source"] = str(result.get("stop_source") or "")
        # A prior detector/funnel cap is now stale and would make the caption
        # falsely claim that this structural stop was shortened.
        md.pop("stop_clamped", None)
        md.pop("stop_clamped_fa", None)
        md.pop("stop_clamp_note", None)
        try:
            from analysis.trade_management import stop_ceiling_pct
            cap = float(stop_ceiling_pct(str(source_tf or getattr(
                candidate, "trigger_timeframe", "") or "")))
            if float(result.get("stop_distance_pct") or 0.0) > cap + 1e-9:
                md["stop_cap_overridden_for_local_base"] = True
                md["legacy_stop_cap_pct"] = cap
        except Exception:
            pass
    else:
        md["local_base_stop_error"] = str(result.get("reason") or "UNKNOWN")
    candidate.metadata = md
    return result


def pattern_edges(candidate: Any, frame: Optional[pd.DataFrame]) -> Dict[str, Any]:
    md = getattr(candidate, "metadata", {}) or {}
    pattern_id = str(md.get("pattern_id") or md.get("viva_pattern") or
                       md.get("tl_pattern") or md.get("pattern_type") or "NONE")
    events = []
    edge = md.get("viva_break_line", md.get("viva_breakout_line",
                         md.get("viva_watch_line", md.get("structure_level", 0))))
    try:
        edge = float(edge or 0)
        price = float(getattr(candidate, "planned_entry", 0) or 0)
        av = float(atr(frame).iloc[-1]) if frame is not None and len(frame) >= 20 else 0.0
        if edge > 0 and price > 0 and av > 0:
            distance = abs(price - edge) / av
            events.append("EDGE_TOUCH" if distance <= 0.20 else
                          "EDGE_NEAR" if distance <= 0.75 else "EDGE_NEAR")
        if md.get("viva_state") == "S2_BREAKOUT_CLOSED" or md.get("viva_state") == "S2_BREAKOUT":
            events.append("BREAK_CLOSED")
        if md.get("viva_state") == "S0_WATCH":
            events.append("EDGE_NEAR")
        if md.get("touched") is True:
            events.append("RETEST")
    except Exception:
        pass
    return {
        "pattern_id": pattern_id,
        "events": list(dict.fromkeys(e for e in events if e in EDGE_EVENTS)),
        "edge": edge,
        "role": str(md.get("pattern_role") or "UNKNOWN"),
        "approach": str(md.get("approach_direction") or "UNKNOWN"),
    }


def _target_check(candidate: Any, frame: Optional[pd.DataFrame], direction: str) -> Dict[str, Any]:
    entry = float(getattr(candidate, "planned_entry", 0) or 0)
    t1 = float(getattr(candidate, "tp1", 0) or 0)
    t2 = float(getattr(candidate, "tp2", 0) or 0)
    if entry <= 0 or t1 <= 0 or t2 <= 0:
        return {"valid": False, "reason": "TARGET_INVALID", "target_type": "TP_EXECUTION"}
    risk = abs(entry - float(getattr(candidate, "sl", 0) or 0))
    if risk <= 0:
        return {"valid": False, "reason": "RISK_INVALID", "target_type": "TP_EXECUTION"}
    good_side = (t1 > entry and t2 > entry) if direction == "LONG" else (t1 < entry and t2 < entry)
    if not good_side:
        return {"valid": False, "reason": "TARGET_WRONG_SIDE", "target_type": "TP_EXECUTION"}
    if abs(t2 - entry) / max(entry, 1e-12) < 0.0025:
        return {"valid": False, "reason": "TARGET_TOO_CLOSE", "target_type": "TP_EXECUTION"}
    # Nearby opposite pivots are an obstruction, not a silent rewrite.
    obstruction = ""
    if frame is not None and len(frame) >= 20:
        _piv = causal_pivots(frame, str(getattr(candidate, "trigger_timeframe", "")))
        ph = tuple(p for p in _piv if p.kind == "HIGH")
        pl = tuple(p for p in _piv if p.kind == "LOW")
        levels = [p.price for p in (ph if direction == "LONG" else pl)
                  if (p.price > entry if direction == "LONG" else p.price < entry)]
        nearer = min(levels, key=lambda x: abs(x-entry), default=0.0)
        if nearer:
            # If a structural level sits materially before TP2, flag it.
            if abs(nearer-entry) + 1e-12 < abs(t2-entry) * 0.75:
                obstruction = f"OPPOSITE_STRUCTURE@{nearer:g}"
    return {
        "valid": not obstruction,
        "reason": "TARGET_OBSTRUCTED" if obstruction else "OK",
        "target_type": "TP_EXECUTION",
        "target_price": t2,
        "target_distance_pct": abs(t2-entry) / entry * 100.0,
        "target_R": abs(t2-entry) / risk,
        "obstruction": obstruction,
    }


def mtf_evidence_matrix(frames: Mapping[str, Any], trigger_tf: str, direction: str) -> Dict[str, Any]:
    """Additive five-layer MTF evidence matrix; never a setup gate or score writer."""
    direction = str(direction or "").upper()
    trigger = str(trigger_tf or "").lower()
    order = ["1d", "4h", "1h", "15m", "5m"]
    # Keep the requested matrix stable; unavailable frames are explicitly marked.
    rows = []
    for tf in order:
        frame = frames.get(tf)
        if frame is None or len(frame) < 8:
            rows.append({"tf": tf, "state": "UNAVAILABLE"})
            continue
        local, structure = _slope_quality(frame, direction, lookback=min(32, len(frame)))
        try:
            av = float(atr(frame).iloc[-1])
            close = float(frame["close"].iloc[-1])
            atr_pct = (av / close * 100.0) if close > 0 else 0.0
        except Exception:
            atr_pct = 0.0
        rows.append({
            "tf": tf,
            "state": "AVAILABLE",
            "role": ("TRIGGER" if tf == trigger else
                     "HTF_STRUCTURE" if trigger in order and order.index(tf) < order.index(trigger)
                     else "LTF_CONFIRMATION"),
            "structure": structure,
            "direction": direction,
            "alignment": "ALIGNED" if local >= 50 else "CONFLICT" if local < 25 else "MIXED",
            "strength": round(float(local), 2),
            "volatility_pct": round(float(atr_pct), 4),
        })
    available = [r for r in rows if r.get("state") == "AVAILABLE"]
    aligned = sum(r.get("alignment") == "ALIGNED" for r in available)
    conflicts = sum(r.get("alignment") == "CONFLICT" for r in available)
    return {
        "version": "MTF-EVIDENCE-1",
        "trigger_tf": trigger,
        "direction": direction,
        "layers": rows,
        "summary": {
            "available": len(available),
            "aligned": aligned,
            "conflicts": conflicts,
            "state": "ALIGNED" if aligned >= 3 and conflicts == 0 else "CONFLICT" if conflicts >= 2 else "MIXED",
        },
        "advisory_only": True,
    }


def execution_gate(candidate: Any, frames: Mapping[str, Any]) -> Dict[str, Any]:
    direction = str(getattr(candidate, "direction", "") or "").upper()
    tf = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
    entry = float(getattr(candidate, "planned_entry", 0) or 0)
    sl = float(getattr(candidate, "sl", 0) or 0)
    if entry <= 0 or sl <= 0:
        return {"state": "BLOCKED", "score": 0, "reasons": ["GEOMETRY_MISSING"]}
    side_ok = (direction == "LONG" and sl < entry) or (direction == "SHORT" and sl > entry)
    if not side_ok:
        return {"state": "BLOCKED", "score": 0, "reasons": ["STOP_WRONG_SIDE"]}
    stop_pct = abs(entry - sl) / entry * 100.0
    floor = TF_STOP_FLOOR_PCT.get(tf, 0.45)
    reasons = []
    if stop_pct + 1e-9 < floor:
        reasons.append("STOP_TOO_TIGHT")
    target = _target_check(candidate, frames.get(tf), direction)
    if not target["valid"]:
        reasons.append(target["reason"])
    market = str((getattr(candidate, "metadata", {}) or {}).get("market") or
                 getattr(candidate, "market", {}).get("market") or "").upper()
    if market == "SPOT" and direction != "LONG":
        reasons.append("SPOT_SHORT_ILLEGAL")
    if stop_pct > 12.0:
        reasons.append("STOP_TOO_WIDE")
    score = 100
    score -= 35 if "STOP_TOO_TIGHT" in reasons else 0
    score -= 45 if "STOP_TOO_WIDE" in reasons else 0
    score -= 30 if any(x.startswith("TARGET_") for x in reasons) else 0
    blocked = bool(reasons)
    return {
        "state": "BLOCKED" if blocked else "READY",
        "score": max(0, score),
        "reasons": reasons,
        "stop_distance_pct": stop_pct,
        "stop_floor_pct": floor,
        "target": target,
    }


@dataclass
class ProfessionalTrailingEngine:
    entry: float
    initial_stop: float
    current_stop: float
    risk_R: float
    tp1: float
    tp2: float
    tp1_hit: bool = False
    tp2_hit: bool = False
    highest_since_entry: float = 0.0
    lowest_since_entry: float = 0.0
    atr_value: float = 0.0
    atr_multiplier: float = 1.5
    structure_stop: float = 0.0
    chandelier_stop: float = 0.0
    profit_floor: float = 0.0
    regime: str = "PRE_TP1"

    def update(self, direction: str, price: float, fee_buffer: float = 0.0,
               slippage_buffer: float = 0.0) -> Dict[str, Any]:
        d = str(direction or "").upper()
        px = float(price or 0)
        old = float(self.current_stop)
        if px <= 0 or old <= 0:
            return {"new_stop": old, "reason": "GEOMETRY_MISSING", "regime": self.regime}
        if d == "LONG":
            self.highest_since_entry = max(float(self.highest_since_entry or px), px)
            if self.tp1_hit:
                be = self.entry + float(fee_buffer) + float(slippage_buffer)
                self.profit_floor = max(self.profit_floor, be)
                self.regime = "NET_BREAKEVEN" if not self.tp2_hit else "RUNNER_TRAIL"
                candidates = [self.profit_floor]
                if self.structure_stop > 0:
                    candidates.append(self.structure_stop)
                if self.atr_value > 0:
                    self.chandelier_stop = self.highest_since_entry - self.atr_multiplier * self.atr_value
                    candidates.append(self.chandelier_stop)
                new = max([old] + candidates)
            else:
                self.regime = "PRE_TP1"
                # Never move to BE before TP1. Structure/chandelier may tighten
                # only if they remain safely below current market price.
                candidates = [old]
                if self.structure_stop > 0:
                    candidates.append(self.structure_stop)
                new = max(candidates)
            if new >= px:
                new = old
            self.current_stop = max(old, min(new, px - max(self.atr_value * 0.05, px * 0.0005)))
        elif d == "SHORT":
            self.lowest_since_entry = min(float(self.lowest_since_entry or px), px)
            if self.tp1_hit:
                be = self.entry - float(fee_buffer) - float(slippage_buffer)
                self.profit_floor = min(self.profit_floor or be, be)
                self.regime = "NET_BREAKEVEN" if not self.tp2_hit else "RUNNER_TRAIL"
                candidates = [self.profit_floor]
                if self.structure_stop > 0:
                    candidates.append(self.structure_stop)
                if self.atr_value > 0:
                    self.chandelier_stop = self.lowest_since_entry + self.atr_multiplier * self.atr_value
                    candidates.append(self.chandelier_stop)
                new = min([old] + candidates)
            else:
                self.regime = "PRE_TP1"
                candidates = [old]
                if self.structure_stop > 0:
                    candidates.append(self.structure_stop)
                new = min(candidates)
            if new <= px:
                new = old
            self.current_stop = min(old, max(new, px + max(self.atr_value * 0.05, px * 0.0005)))
        else:
            return {"new_stop": old, "reason": "DIRECTION_INVALID", "regime": self.regime}
        reason = "TP1_NET_BE" if self.tp1_hit and self.current_stop != old else "TRAIL_UPDATE" if self.current_stop != old else "KEEP_PREVIOUS_STOP"
        return {"new_stop": float(self.current_stop), "reason": reason, "regime": self.regime}

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def trailing_from_ladder(ladder: Dict[str, Any], candles: Sequence[Mapping[str, Any]],
                         direction: str) -> Dict[str, Any]:
    """Live-path adapter: ratchet an existing v2 ladder without changing its IDs."""
    if not ladder or not candles:
        return {"state": ladder, "events": []}
    if float(ladder.get("entry") or 0) <= 0:
        return {"state": ladder, "events": []}
    frame = pd.DataFrame(candles)
    if frame.empty or not {"high", "low", "close"}.issubset(frame.columns):
        return {"state": ladder, "events": []}
    atr_series = atr(frame)
    atr_value = float(atr_series.iloc[-1]) if pd.notna(atr_series.iloc[-1]) else 0.0
    targets = [float(x) for x in (ladder.get("targets") or [])]
    idx = int(ladder.get("hit_index") or 0)
    tp1 = targets[0] if targets else float(ladder.get("tp1") or 0)
    tp2 = targets[1] if len(targets) > 1 else float(ladder.get("tp2") or 0)
    eng = ProfessionalTrailingEngine(
        entry=float(ladder.get("entry") or 0),
        initial_stop=float(ladder.get("initial_sl") or ladder.get("current_sl") or 0),
        current_stop=float(ladder.get("current_sl") or ladder.get("initial_sl") or 0),
        risk_R=float(ladder.get("risk") or 0),
        tp1=tp1, tp2=tp2, tp1_hit=idx >= 1, tp2_hit=idx >= 2,
        highest_since_entry=float(ladder.get("highest_since_entry") or 0),
        lowest_since_entry=float(ladder.get("lowest_since_entry") or 0),
        atr_value=atr_value,
        structure_stop=float(ladder.get("structure_stop") or 0),
        chandelier_stop=float(ladder.get("chandelier_stop") or 0),
        profit_floor=float(ladder.get("profit_floor") or 0),
        regime=str(ladder.get("r29_regime") or "PRE_TP1"),
    )
    price = float(frame["close"].iloc[-1])
    result = eng.update(direction, price,
                        fee_buffer=float(ladder.get("fee_buffer") or 0),
                        slippage_buffer=float(ladder.get("slippage_buffer") or 0))
    old_stop = float(ladder.get("current_sl") or 0)
    changed = abs(float(result["new_stop"]) - old_stop) > 1e-12
    if changed:
        ladder["current_sl"] = result["new_stop"]
        ladder["r29_trailing_used"] = True
        ladder["r29_reason"] = result["reason"]
    ladder.update({
        "r29_regime": eng.regime,
        "highest_since_entry": eng.highest_since_entry,
        "lowest_since_entry": eng.lowest_since_entry,
        "r29_atr": eng.atr_value,
        "r29_chandelier_stop": eng.chandelier_stop,
        "r29_profit_floor": eng.profit_floor,
    })
    return {"state": ladder, "events": ([{"event": "PROFIT_FLOOR", "reason": result["reason"],
                    "stop": result["new_stop"]}] if changed else [])}


def apply_r29(candidate: Any, frames: Mapping[str, Any]) -> Dict[str, Any]:
    """Attach CORE/CONTEXT/EXECUTION without touching transport identity."""
    setup = str(getattr(candidate, "setup_code", "") or "").upper()
    direction = str(getattr(candidate, "direction", "") or "").upper()
    tf = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
    frame = frames.get(tf)
    core_valid = setup in KNOWN_CORES and any(
        bool(getattr(e, "confirmed", False)) for e in (getattr(candidate, "evidence", []) or [])
    )
    ctx = trend_quality(frames, tf, direction)
    base = _local_base(frame, direction)
    # The execution layer now owns initial-stop construction, not merely its
    # diagnosis: every mutable futures plan uses the newest causal LocalBase.
    # This runs before the execution gate so reward/risk and stop-distance
    # checks all see the same canonical stop.
    base_stop = apply_local_base_stop(candidate, frame, source_tf=tf, base=base)
    edges = pattern_edges(candidate, frame)
    gate = execution_gate(candidate, frames)
    if not base_stop.get("valid"):
        reasons = list(gate.get("reasons") or [])
        if "LOCAL_BASE_MISSING" not in reasons:
            reasons.append("LOCAL_BASE_MISSING")
        gate["reasons"] = reasons
        gate["state"] = "BLOCKED"
        gate["score"] = max(0, int(gate.get("score") or 0) - 40)
        gate["local_base_reason"] = str(base_stop.get("reason") or "UNKNOWN")
    mtf_matrix = mtf_evidence_matrix(frames, tf, direction)
    return {
        "CORE_STATE": "VALID" if core_valid else "OBSERVATION",
        "CORE_SCORE": int(getattr(candidate, "score", 0) or 0),
        "CONTEXT_STATE": "AVAILABLE" if frame is not None else "UNKNOWN",
        "CONTEXT_SCORE": int(ctx["trend_quality"]),
        "EXECUTION_STATE": gate["state"],
        "EXECUTION_SCORE": int(gate["score"]),
        "TrendQuality": ctx,
        "LocalBase": base,
        "LocalBaseStop": base_stop,
        "PatternEdges": edges,
        "ExecutionGate": gate,
        "MTF_Evidence_Matrix": mtf_matrix,
        "causal": True,
    }


__all__ = [
    "CausalPivot", "causal_pivots", "trend_quality", "pattern_edges",
    "execution_gate", "mtf_evidence_matrix", "ProfessionalTrailingEngine", "trailing_from_ladder",
    "_local_base", "local_base_stop", "apply_local_base_stop", "apply_r29",
    "TF_STOP_FLOOR_PCT", "KNOWN_CORES",
]