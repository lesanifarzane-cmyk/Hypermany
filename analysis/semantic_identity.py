"""Stable scenario identity derived from market geometry, never display IDs.

Signal IDs, public codes and Telegram file IDs are delivery identifiers.  They
cannot prove that two publications describe different market scenarios.  This
module canonicalises the detector-owned candle/line/zone evidence so separate
workers and even separate setup aliases reserve the same semantic event.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any


_SOURCE_CLOCK_KEYS = (
    "source_candle_close_utc", "source_candle_ts", "break_bar_ts",
    "spot_break_bar", "confirm_bar_ts", "pin_ts", "tool_entry_ts",
    "pattern_event_ts", "detected_candle_ts",
)
_BREAK_LEVEL_KEYS = (
    "viva_break_line", "viva_breakout_line", "structure_level",
    "spot_broken_level", "tl_line", "breakout_line",
)


def _field(subject: Any, name: str, default=None):
    if isinstance(subject, dict):
        return subject.get(name, default)
    return getattr(subject, name, default)


def _metadata(subject: Any) -> dict:
    value = _field(subject, "metadata", {})
    return value if isinstance(value, dict) else {}


def _num(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(number):
        return ""
    # Twelve significant digits preserve market geometry while normalising
    # numpy/Python representations and harmless JSON float spelling changes.
    return format(number, ".12g")


def _stamp(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        import pandas as pd
        ts = pd.Timestamp(raw)
        if pd.isna(ts):
            return ""
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        else:
            ts = ts.tz_convert("UTC")
        return ts.isoformat()
    except Exception:
        return raw


def _point(point: dict) -> dict:
    return {
        "ts": _stamp(point.get("ts") or point.get("timestamp")),
        "index": str(point.get("index")) if point.get("index") is not None else "",
        "price": _num(point.get("price")),
    }


def _line(line: dict) -> dict:
    points = [_point(point) for point in (line.get("points") or [])
              if isinstance(point, dict)]
    return {
        "side": str(line.get("side") or "").upper(),
        "points": points,
        "slope": _num(line.get("slope")),
        "intercept": _num(line.get("intercept")),
        "log_fit": bool(line.get("log_fit")),
        "log_slope": _num(line.get("log_slope")),
        "log_intercept": _num(line.get("log_intercept")),
    }


def _pattern(pattern: dict) -> dict:
    return {
        "type": str(pattern.get("law_slug") or pattern.get("type") or "").upper(),
        "tf": str(pattern.get("tf") or pattern.get("pattern_tf") or "").lower(),
        "break_direction": str(pattern.get("break_direction") or "").upper(),
        "break_side": str(pattern.get("break_side") or pattern.get("side") or "").upper(),
        "lines": [_line(line) for line in (pattern.get("lines") or [])
                  if isinstance(line, dict)],
    }


def _owned_patterns(md: dict) -> list[dict]:
    owned = md.get("owned_pattern")
    if isinstance(owned, dict):
        candidates = [owned]
    else:
        candidates = (md.get("render_patterns_trade") or md.get("pattern_law_all")
                      or md.get("render_patterns") or [])
    return [_pattern(pattern) for pattern in candidates
            if isinstance(pattern, dict) and (pattern.get("lines") or [])]


def _zone(zone: dict) -> dict:
    return {
        "kind": str(zone.get("kind") or zone.get("type") or "").upper(),
        "tf": str(zone.get("tf") or "").lower(),
        "bias": str(zone.get("bias") or zone.get("side") or "").upper(),
        "bottom": _num(zone.get("bottom", zone.get("lo"))),
        "top": _num(zone.get("top", zone.get("hi"))),
        "ts0": _stamp(zone.get("ts0") or zone.get("timestamp")),
        "x0": str(zone.get("x0")) if zone.get("x0") is not None else "",
    }


def semantic_payload(subject: Any) -> dict:
    """Canonical detector evidence used by candidate and delivery reservations."""
    md = _metadata(subject)
    patterns = _owned_patterns(md)
    zones = []
    authorising = md.get("pin_authorizing_zone")
    if isinstance(authorising, dict):
        zones.append(_zone(authorising))
    if not zones:
        zones = [_zone(zone) for zone in (md.get("render_zones") or [])
                 if isinstance(zone, dict)]

    source_clock = ""
    for key in _SOURCE_CLOCK_KEYS:
        source_clock = _stamp(md.get(key))
        if source_clock:
            break

    break_level = ""
    for key in _BREAK_LEVEL_KEYS:
        break_level = _num(md.get(key))
        if break_level:
            break

    pin = {}
    if md.get("pin_ts") or md.get("pin_high") or md.get("pin_low"):
        pin = {
            "ts": _stamp(md.get("pin_ts")),
            "high": _num(md.get("pin_high")),
            "low": _num(md.get("pin_low")),
            "shape": str(md.get("pin_shape") or "").upper(),
        }

    market = str(md.get("market") or _field(subject, "market", "") or "FUTURES")
    if isinstance(_field(subject, "market", None), dict):
        market = str(md.get("market") or "FUTURES")
    payload = {
        "schema": "semantic-scenario-v1",
        "market": market.upper(),
        "symbol": str(_field(subject, "symbol", "") or "").upper(),
        "trigger_tf": str(_field(subject, "trigger_timeframe", "")
                          or _field(subject, "tf", "") or "").lower(),
        "direction": str(_field(subject, "direction", "") or "").upper(),
        "source_clock": source_clock,
        "patterns": patterns,
        "zones": zones,
        "pin": pin,
        "break_level": break_level,
        "spot_pattern_id": str(md.get("spot_pattern_id")
                               or _field(subject, "spot_pattern_id", "") or ""),
        "entry_zone": [
            _num(_field(subject, "entry_zone_bottom", "")),
            _num(_field(subject, "entry_zone_top", "")),
        ],
    }

    # An explicit detector lineage key is corroborating evidence, not the
    # identity by itself. It is used only when no drawable geometry survived.
    if not patterns and not zones and not pin and not break_level:
        payload["lineage_fallback"] = str(md.get("alert_lineage_key") or "")
        # Weak lanes remain setup-scoped to avoid collapsing unrelated methods
        # merely because they share a broad entry band.
        payload["setup_fallback"] = str(_field(subject, "setup_code", "") or "").upper()
    return payload


def has_semantic_evidence(subject: Any) -> bool:
    """Whether cross-ID comparison is supported by detector evidence."""
    payload = semantic_payload(subject)
    return bool(payload.get("patterns") or payload.get("zones") or payload.get("pin")
                or payload.get("break_level") or payload.get("spot_pattern_id")
                or payload.get("lineage_fallback"))


def semantic_key(subject: Any) -> str:
    payload = semantic_payload(subject)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), default=str).encode("utf-8")
    return "scenario:" + hashlib.sha256(raw).hexdigest()


def reservation_key(subject: Any) -> str:
    """Use semantics when provable; isolate legacy diagnostic rows otherwise.

    A geometry-less legacy row has insufficient evidence to decide that another
    ID is the same market event.  Such rows remain ID-isolated and, separately,
    the public geometry boundary rejects them before publication.
    """
    if has_semantic_evidence(subject):
        return semantic_key(subject)
    sid = str(_field(subject, "signal_id", "") or "")
    return "legacy-signal:" + hashlib.sha256(sid.encode("utf-8")).hexdigest()
