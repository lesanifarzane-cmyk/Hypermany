"""R63 SNAPSHOT-LOCK + ONE-GEOMETRY law (Viva 10-01).

Verbatim rulings this module enforces:

* «وقتی یک ترند یا الگو در یک نقطه شناسایی شد و هشدار اولیه صادر شد، اون کد
  یکتا باید اسنپ‌شات بگیره از الگو و ترندش و تا پایان اون پوزیشن دیگه نباید
  نواحی جدید رسم بشه یا ترندلاین روی پیوت‌های جدید امتداد پیدا کنه و الگو
  ادامه پیدا کنه. فقط برای همون کد یکتا.»
* «ترند و الگوها در چارت و ترید متفاوته — باید یکی بشه» (audit G1: the chart
  painted the render fitter's lines while the trade used the TC/TLBREAK
  fitter's lines).

Contract
--------
``lock_render_geometry(candidate)`` is called by the renderer on EVERY chart
of a chain. The first call (the initial alert) stamps the drawn geometry into
``bot_kv['render_identity:<signal_id>']``; every later call (updates, confirm,
TP/stop receipts, zoom) restores exactly that snapshot over whatever a later
scan wrote into the metadata. The key is per signal id, so a NEW chain (new
unique code) is free to draw its own fresh structure — the lock never leaks
across codes.

``unify_trade_geometry(md)`` removes the render-fitter's own trend/pattern
lines from a chain that carries TRADE lines (``viva_upper_points`` /
``viva_lower_points`` — the very edges the confirmation projects), so the
chart shows ONE geometry: the traded one. Pivot patterns minted by the trade
lane carry ``trade_geometry=True`` and are kept (they ARE the trade geometry).
"""
from __future__ import annotations

import os

from typing import Any, Dict

# Every metadata key that paints structure on the chart. The trade-geometry
# keys (viva_*_points, pattern_geo, break_line_geo …) are frozen at the
# candidate store (absorb keep-set) — these are the RENDER-side keys.
SNAPSHOT_KEYS = (
    "render_patterns", "render_zones", "render_htf_pattern", "pattern_band",
    "base_watch", "base_gate", "render_line_watch", "tool_anchor_ts",
    "htf_zones", "render_patterns_trade",
    # 2026-10-28 one-alert/one-principal owner. These keys must restore as one
    # atomic identity or the painter's legacy overlays can reappear at a later
    # lifecycle stage under the same identifier.
    "owned_pattern", "principal_geometry_locked", "geometry_owner",
    "selected_pattern_pid", "pattern_pid",
    # R64.1 (his 10-03: «تکنوکلاسیک اسنپ‌شات نمیشه»): the TC/TLBREAK TRADE
    # lines are drawn from these metadata keys on every chart — they were
    # never snapshotted, so every update re-fitted them from the fresh scan
    # and the chain's geometry drifted (HYPE T318773: two different charts).
    "viva_upper_points", "viva_lower_points", "viva_retest_zone",
    "tc_projection", "tc_base", "tl_line", "tl_touches",
    # Viva 10-10 Hole-3 (his «تأیید باید روی چارت باشه»): the CONFIRM edges
    # (pattern_geo / break_line_geo — read by quality_engine containment +
    # veto and by the live-edge core) freeze with the render. Before this the
    # chart stayed locked while the confirmation kept re-reading fresh edges.
    "pattern_geo", "break_line_geo",
    # Downstream-only TLBREAK display command.  Namespacing keeps the frozen
    # chart geometry independent from detector/trade decisions.
    "tlbreak_display_pattern", "tlbreak_display_locked",
    "tlbreak_display_owner", "tlbreak_render_selection",
    # PINWALL/PINVAL exact authorising-zone contract.  These values freeze the
    # detector-owned zone and polarity and disable generic render-time swaps.
    "pin_authorizing_zone", "pin_zone_bias", "pin_zone_source",
    "pin_zone_locked", "pin_setup_owned_zones",
    "pin_render_contract_locked",
    # PINVAL/PINWALL confirmation must restore the complete detector-owned
    # contract atomically.  Freezing only zone keys allowed a later scan to
    # replace/remove the pattern while the authorising zone stayed old.
    "pinval_render_contract", "pinval_detected_pattern",
    # Canonical v2 identity and immutable tool coordinates.
    "pattern_instance_id", "pattern_identity_version", "pattern_identity_status",
    "pattern_type", "tl_pattern", "viva_pattern", "law_slug", "law_state",
    "pattern_label_fa", "pattern_ref", "pattern_rule_fa", "pattern_bias",
    "pattern_break_side", "tool_entry_ts", "target_ladder", "spot_stop",
    "spot_target", "entry_snapshot", "confirmed_snapshot",
    # ``chart_view_tf`` is deliberately transient: after a real tool escape
    # the same frozen geometry may be displayed exactly one TF higher. The
    # immutable native TF is candidate.trigger_timeframe below.
)

_PREFIX = "render_identity:"


def snapshot_key(signal_id: str) -> str:
    return f"{_PREFIX}{signal_id}"


def _has_trade_lines(md: Dict[str, Any]) -> bool:
    up = md.get("viva_upper_points") or []
    lo = md.get("viva_lower_points") or []
    return (isinstance(up, list) and len(up) >= 2) or (isinstance(lo, list) and len(lo) >= 2)


def _cited_pattern_family(md: Dict[str, Any]) -> str:
    """Family (TRIANGLE/WEDGE/CHANNEL/TRENDLINE/...) of the pattern the chain
    CITES as its justification (the PAT pill reads these keys)."""
    for k in ("tl_pattern", "viva_pattern", "pattern_type"):
        v = str(md.get(k) or "").upper().strip()
        if v and v != "NONE":
            return v.split("_")[0]
    return ""


def unify_trade_geometry(md: Dict[str, Any]) -> bool:
    """G1: one geometry. Returns True when render-fitter lines were removed.

    Viva 10-11 (AERO class: the chart cited PAT 4H TRIANGLE but drew no
    pattern — the label Madd while the drawing was stripped): the JUSTIFYING
    pattern (the cited family) is NEVER removed — only FOREIGN render-fitter
    lines (a different family than the trade, the HYPE-T318773 second
    geometry G1 was built for) are dropped. Chains that cite nothing keep
    the legacy behavior (legacy r33 snapshots still clean on restore).
    """
    if not isinstance(md, dict):
        return False
    if md.get("principal_geometry_locked"):
        owned = md.get("owned_pattern")
        if isinstance(owned, dict):
            md["render_patterns"] = [_clone(owned)]
            md["render_patterns_trade"] = [_clone(owned)]
        return False
    from analysis.setup_identity import uses_viva_state_machine
    if not uses_viva_state_machine(md):
        if md.get("render_patterns") or md.get("render_zones"):
            md["render_geometry_source"] = "DETECTOR"
        return False
    if not _has_trade_lines(md):
        return False
    _cited = _cited_pattern_family(md)
    pats = list(md.get("render_patterns") or [])
    kept = []
    removed = False
    # the trade lane's own pattern commands (P4 pivot family) join the set
    for tp in (md.get("render_patterns_trade") or []):
        if isinstance(tp, dict) and not any(
                isinstance(p, dict) and p.get("trade_geometry")
                and p.get("type") == tp.get("type") for p in pats):
            pats.append(dict(tp, trade_geometry=True))
            removed = True
    for p in pats:
        if not isinstance(p, dict):
            continue
        t = str(p.get("type") or "").upper()
        if p.get("trade_geometry") or t == "RANGE":
            kept.append(p)
        elif _cited and t.split("_")[0] == _cited:
            # the justifying pattern stays: the PAT pill cites it, so the
            # chart must draw it (geometry+message sync law).
            kept.append(p)
        else:
            removed = True
    if removed or md.get("render_geometry_source") != "TRADE":
        md["render_patterns"] = kept
        md["render_geometry_source"] = "TRADE"
        # the render fitter's band/line-watch describe lines that are no
        # longer drawn — the confirmation reads the traded edges
        # (pattern_geo / break_line_geo) instead. A RANGE band survives.
        _band = md.get("pattern_band") or {}
        if isinstance(_band, dict) and str(_band.get("kind") or "").upper() != "RECTANGLE":
            md["pattern_band"] = {}
        _pg = md.get("pattern_geo") or {}
        if isinstance(_pg, dict) and (_pg.get("upper") or _pg.get("lower")):
            md["render_line_watch"] = []
    return removed


# Snapshot schema tag.  It documents the format only; it is never a licence
# to migrate/refit an existing signal.  A chart identity is immutable forever.
GEOM_LAW = os.getenv("VIVA_GEOM_LAW", "IMMUTABLE-1")
SNAPSHOT_SCHEMA_VERSION = "v2-immutable"
CANDIDATE_TOOL_FIELDS = (
    "entry_zone_bottom", "entry_zone_top", "planned_entry", "sl", "tp1", "tp2",
    "trigger_timeframe",
)


def _clone(value):
    """Detach metadata from KV/cache objects so painters cannot mutate storage."""
    try:
        import copy
        return copy.deepcopy(value)
    except Exception:
        return value


def lock_render_geometry(candidate, kv_get=None, kv_set=None, frame=None) -> str:
    """Stamp once or restore byte-for-byte geometry for one signal id.

    Restore is intentionally boring: no law reclassification, missing-key
    upgrade, current-frame fit, edge completion, label sync, or generation
    healing.  Legacy malformed anchors are handled by the strict painter as
    absent evidence; they are never repaired from later tape.
    """
    _ = frame  # accepted for API compatibility; later tape is never consulted
    sid = str(getattr(candidate, "signal_id", "") or "")
    md = getattr(candidate, "metadata", None)
    if not sid or not isinstance(md, dict):
        return ""
    if kv_get is None or kv_set is None:
        try:
            from database.bot_kv import get_json as _g, set_json as _s
            kv_get = kv_get or _g
            kv_set = kv_set or _s
        except Exception:
            return ""
    try:
        stored = kv_get(snapshot_key(sid))
    except Exception:
        stored = None

    # Canonical v2 snapshots are hash-protected and evidence-validated.  This
    # branch is deliberately separate from the immutable v1 compatibility
    # records below, so already-published October chains remain readable.
    if isinstance(stored, dict) and str(stored.get("snapshot_schema") or "") \
            == SNAPSHOT_SCHEMA_VERSION:
        recorded_hash = str(stored.get("snapshot_hash") or "")
        expected_hash = _snapshot_hash(stored)
        if not recorded_hash or recorded_hash != expected_hash:
            for key in SNAPSHOT_KEYS:
                md.pop(key, None)
            md.update({
                "snapshot_locked": True,
                "snapshot_supported": False,
                "snapshot_schema": SNAPSHOT_SCHEMA_VERSION,
                "snapshot_hash": recorded_hash,
                "snapshot_reason_code": "SNAPSHOT_HASH_MISMATCH",
            })
            return "CORRUPT"
        for key in SNAPSHOT_KEYS:
            if key in stored:
                md[key] = _clone(stored[key])
            else:
                md.pop(key, None)
        for field, value in (stored.get("candidate_fields") or {}).items():
            if field in CANDIDATE_TOOL_FIELDS:
                try:
                    setattr(candidate, field, _clone(value))
                except Exception:
                    pass
        supported, support_reason = _snapshot_geometry_support(
            stored, str(getattr(candidate, "setup_code", "") or ""))
        tools_complete, tool_reason = _snapshot_tool_support(stored)
        md.update({
            "snapshot_locked": True,
            "snapshot_supported": bool(supported and tools_complete),
            "snapshot_schema": SNAPSHOT_SCHEMA_VERSION,
            "snapshot_hash": recorded_hash,
            "render_geometry_source": str(
                stored.get("render_geometry_source") or "DETECTOR"),
        })
        if not supported:
            md["snapshot_reason_code"] = f"UNSUPPORTED_GEOMETRY:{support_reason}"
        elif not tools_complete:
            md["snapshot_reason_code"] = f"UNSUPPORTED_TOOL_GEOMETRY:{tool_reason}"
        else:
            md.pop("snapshot_reason_code", None)
        return "RESTORED"

    if isinstance(stored, dict) and stored.get("snapshot_version"):
        for key in SNAPSHOT_KEYS:
            if key in stored:
                md[key] = _clone(stored[key])
            else:
                # A missing frozen key is frozen-as-missing; fresh scan data may
                # not leak into an old identity.
                md.pop(key, None)
        for key in ("pattern_type", "tl_pattern", "viva_pattern",
                    "pattern_label_fa", "law_slug", "render_geometry_source",
                    "pattern_frame_bars", "pattern_frame_offset"):
            if key in stored:
                md[key] = _clone(stored[key])
            else:
                md.pop(key, None)
        md["snapshot_locked"] = True
        return "RESTORED"
    # Legacy snapshots had no version.  Preserve their recorded values exactly
    # and seal the missing-key set now; do not heal or restamp from ``frame``.
    if isinstance(stored, dict) and ("render_patterns" in stored or "render_zones" in stored):
        for key in SNAPSHOT_KEYS:
            if key in stored:
                md[key] = _clone(stored[key])
            else:
                md.pop(key, None)
        sealed = {key: _clone(md.get(key)) for key in SNAPSHOT_KEYS if key in md}
        sealed.setdefault("render_patterns", _clone(md.get("render_patterns") or []))
        sealed.setdefault("render_zones", _clone(md.get("render_zones") or []))
        sealed.update({
            "snapshot_version": 1,
            "geom_law": str(stored.get("geom_law") or "LEGACY-FROZEN"),
            "render_geometry_source": str(stored.get("render_geometry_source") or "LEGACY"),
        })
        for key in ("pattern_type", "tl_pattern", "viva_pattern",
                    "pattern_label_fa", "law_slug", "pattern_frame_bars",
                    "pattern_frame_offset"):
            if key in stored:
                sealed[key] = _clone(stored[key])
                md[key] = _clone(stored[key])
        try:
            kv_set(snapshot_key(sid), sealed)
        except Exception:
            pass
        md["snapshot_locked"] = True
        return "RESTORED"

    # Canonical detector commands mint the hash-protected v2 schema.  A v2
    # command is recognisable from its stable identity/provenance stamps; old
    # render commands continue through the sealed v1 branch below.
    _patterns = [item for item in (md.get("render_patterns") or [])
                 if isinstance(item, dict)]
    _canonical_v2 = bool(_patterns) and all(
        str(item.get("identity_version") or "") == "v2"
        and str(item.get("identity_status") or "").upper() == "STABLE"
        for item in _patterns
    )
    if _canonical_v2:
        unify_trade_geometry(md)
        snap = _snapshot_payload(candidate)
        supported, support_reason = _snapshot_geometry_support(
            snap, str(getattr(candidate, "setup_code", "") or ""))
        tools_complete, tool_reason = _snapshot_tool_support(snap)
        try:
            write_result = kv_set(snapshot_key(sid), snap)
            if write_result is False:
                return ""
        except Exception:
            return ""
        md.update({
            "snapshot_locked": True,
            "snapshot_supported": bool(supported and tools_complete),
            "snapshot_schema": SNAPSHOT_SCHEMA_VERSION,
            "snapshot_hash": str(snap.get("snapshot_hash") or ""),
        })
        if not supported:
            md["snapshot_reason_code"] = f"UNSUPPORTED_GEOMETRY:{support_reason}"
        elif not tools_complete:
            md["snapshot_reason_code"] = f"UNSUPPORTED_TOOL_GEOMETRY:{tool_reason}"
        else:
            md.pop("snapshot_reason_code", None)
        return "STAMPED"

    # First alert: normalize trade-vs-render ownership before freezing.  This
    # is the only mutation permitted, and it uses evidence already present on
    # the candidate (never the render frame).
    unify_trade_geometry(md)
    has_geometry = any(key in md for key in SNAPSHOT_KEYS)
    if not has_geometry:
        return ""
    snap = {key: _clone(md.get(key)) for key in SNAPSHOT_KEYS if key in md}
    snap.setdefault("render_patterns", _clone(md.get("render_patterns") or []))
    snap.setdefault("render_zones", _clone(md.get("render_zones") or []))
    snap["snapshot_version"] = 1
    snap["geom_law"] = GEOM_LAW
    snap["render_geometry_source"] = md.get("render_geometry_source") or "RENDER"
    for key in ("pattern_type", "tl_pattern", "viva_pattern",
                "pattern_label_fa", "law_slug", "pattern_frame_bars",
                "pattern_frame_offset"):
        if key in md:
            snap[key] = _clone(md[key])
    try:
        kv_set(snapshot_key(sid), snap)
    except Exception:
        return ""
    md["snapshot_locked"] = True
    return "STAMPED"


def restamp_render_geometry(candidate, kv_get=None, kv_set=None) -> bool:
    """Deprecated immutable API; it never creates or rewrites a snapshot."""
    _ = (candidate, kv_get, kv_set)
    return False


def _snapshot_hash(payload: Dict[str, Any]) -> str:
    import hashlib
    import json
    try:
        body = {
            "metadata": {k: payload.get(k) for k in SNAPSHOT_KEYS if k in payload},
            "candidate_fields": payload.get("candidate_fields") or {},
            "schema": payload.get("snapshot_schema"),
        }
        raw = json.dumps(body, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), default=str).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()
    except Exception:
        return ""

def _snapshot_payload(candidate) -> Dict[str, Any]:
    import copy
    from datetime import datetime, timezone

    md = getattr(candidate, "metadata", None) or {}
    snap = {k: copy.deepcopy(md.get(k)) for k in SNAPSHOT_KEYS if k in md}
    snap.setdefault("render_patterns", copy.deepcopy(md.get("render_patterns") or []))
    snap.setdefault("render_zones", copy.deepcopy(md.get("render_zones") or []))
    snap["render_geometry_source"] = str(md.get("render_geometry_source") or "RENDER")
    snap["snapshot_schema"] = SNAPSHOT_SCHEMA_VERSION
    snap["frozen_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    snap["candidate_fields"] = {
        field: copy.deepcopy(getattr(candidate, field, None))
        for field in CANDIDATE_TOOL_FIELDS
    }
    snap["snapshot_hash"] = _snapshot_hash(snap)
    return snap

def _snapshot_geometry_support(stored: Dict[str, Any],
                               setup_code: str = "") -> tuple[bool, str]:
    """Validate equation-backed canonical geometry without repairing it."""
    import math
    try:
        from analysis.geometry_contract import (
            CANONICAL_PATTERN_FAMILIES, CANONICAL_SINGLE_LINE_TYPES,
            normalize_pivot_evidence, stable_pattern_identity,
        )
    except Exception:
        return False, "GEOMETRY_VALIDATOR_UNAVAILABLE"

    patterns = stored.get("render_patterns") or []
    zones = stored.get("render_zones") or []
    setup = str(setup_code or "").upper()
    snapshot_tf = str((stored.get("candidate_fields") or {}).get(
        "trigger_timeframe") or "").lower()
    if zones and setup != "ALBROX":
        return False, "ZONE_OWNER_MISMATCH"
    zone_kinds = {"FVG", "IFVG", "OB", "FLIP", "BOS", "SUPPLY", "DEMAND",
                  "DIAMOND", "FLAG-LIMIT"}
    for zone in zones:
        if not isinstance(zone, dict):
            return False, "ZONE_MALFORMED"
        try:
            bottom, top = float(zone.get("bottom")), float(zone.get("top"))
        except Exception:
            return False, "ZONE_PRICE_MISSING"
        if not (math.isfinite(bottom) and math.isfinite(top)
                and 0 < bottom < top):
            return False, "ZONE_PRICE_INVALID"
        if str(zone.get("kind") or "").upper() not in zone_kinds:
            return False, "ZONE_KIND_UNSUPPORTED"
        zone_tf = str(zone.get("timeframe") or zone.get("tf") or "").lower()
        if not zone_tf:
            return False, "ZONE_TIMEFRAME_MISSING"
        if snapshot_tf and zone_tf != snapshot_tf:
            return False, "ZONE_TIMEFRAME_MISMATCH"
        if not str(zone.get("ts0") or "").strip():
            return False, "ZONE_TIMESTAMP_MISSING"
        if str(zone.get("source") or "").upper() != "DETECTOR":
            return False, "ZONE_SOURCE_UNVERIFIED"
        if str(zone.get("owner") or "").upper() != "ALBROX":
            return False, "ZONE_OWNER_UNSTAMPED"

    if not patterns:
        return (True, "OK") if zones else (False, "NO_CANONICAL_RENDER_GEOMETRY")
    if not isinstance(patterns, list):
        return False, "PATTERN_SET_MALFORMED"

    for pattern in patterns:
        if not isinstance(pattern, dict):
            return False, "PATTERN_MALFORMED"
        family = str(pattern.get("type") or "").upper()
        is_pair = family in CANONICAL_PATTERN_FAMILIES
        is_single = family in CANONICAL_SINGLE_LINE_TYPES
        if not (is_pair or is_single):
            return False, "PATTERN_FAMILY_UNSUPPORTED"
        classification_reason = pattern.get("classification_reason")
        if str(pattern.get("law_slug") or "").upper() != family \
                or str(pattern.get("classification_source") or "") != "PATTERN_LAW_V1_3" \
                or not isinstance(classification_reason, list) \
                or not any(str(item).strip() for item in classification_reason):
            return False, "PATTERN_CLASSIFICATION_PROVENANCE_MISSING"
        tf = str(pattern.get("tf") or pattern.get("timeframe") or "").lower()
        if not tf:
            return False, "PATTERN_TIMEFRAME_MISSING"
        symbol = str(pattern.get("symbol") or "").upper()
        market = str(pattern.get("market") or "").upper()
        if not symbol or not market:
            return False, "PATTERN_IDENTITY_CONTEXT_MISSING"
        lines = [line for line in (pattern.get("lines") or [])
                 if isinstance(line, dict)]
        expected_count = 2 if is_pair else 1
        if len(lines) != expected_count:
            return False, "PATTERN_EDGE_COUNT_INVALID"
        upper = lower = None
        evidence_counts = []
        for line in lines:
            side = str(line.get("side") or "").upper()
            if side in {"HIGH", "UPPER"}:
                expected, upper = "PH", line
            elif side in {"LOW", "LOWER"}:
                expected, lower = "PL", line
            else:
                return False, "EDGE_SIDE_MISSING"
            log_fit = bool(line.get("log_fit"))
            space = str(line.get("geometry_space") or "").upper()
            if log_fit:
                values = (line.get("log_slope"), line.get("log_intercept"))
                if space != "LOG10":
                    return False, "EDGE_COORDINATE_SPACE_MISMATCH"
            else:
                values = (line.get("slope"), line.get("intercept"))
                if space != "LINEAR_PRICE":
                    return False, "EDGE_COORDINATE_SPACE_MISMATCH"
            try:
                if not all(math.isfinite(float(value)) for value in values):
                    raise ValueError
                fit_atr = float(line.get("fit_atr"))
                evidence_tol = float(line.get("evidence_tolerance_atr"))
                if not (math.isfinite(fit_atr) and fit_atr > 0
                        and math.isfinite(evidence_tol) and 0 < evidence_tol <= 1.0):
                    raise ValueError
            except Exception:
                return False, "EDGE_EQUATION_MISSING"
            try:
                window_length = max(
                    1, int(line.get("fit_window_length") or 0)
                    or (int(line.get("x1")) - int(line.get("x0")) + 1))
            except Exception:
                window_length = 0
            evidence = normalize_pivot_evidence(
                line.get("points"), expected_type=expected, timeframe=tf,
                require_absolute_timestamp=True,
                require_explicit_timeframe=True,
                require_explicit_source_id=True,
                minimum=2, window_length=window_length,
            )
            if not evidence.ok:
                return False, f"EDGE_{evidence.reason_code}"
            if int(line.get("touch_count") or 0) != int(evidence.touch_count):
                return False, "EDGE_TOUCH_COUNT_MISMATCH"
            for pivot in evidence.pivots:
                try:
                    x = float(pivot["index"])
                    if log_fit:
                        predicted = 10.0 ** (
                            float(line["log_slope"]) * x
                            + float(line["log_intercept"]))
                    else:
                        predicted = (float(line["slope"]) * x
                                     + float(line["intercept"]))
                    residual = abs(float(pivot["price"]) - predicted)
                    if not (math.isfinite(predicted) and predicted > 0
                            and residual <= evidence_tol * fit_atr + 1e-9):
                        raise ValueError
                except Exception:
                    return False, "EDGE_EQUATION_EVIDENCE_MISMATCH"
            evidence_counts.append(int(evidence.touch_count))
        if is_pair and (upper is None or lower is None):
            return False, "PATTERN_REQUIRES_UPPER_AND_LOWER"
        if is_single:
            from analysis.geometry_contract import single_line_type
            only_line = upper if upper is not None else lower
            if single_line_type(only_line) != family:
                return False, "SINGLE_LINE_FAMILY_MISMATCH"
        expected_stage = ("CONFIRMED" if evidence_counts and min(evidence_counts) >= 3
                          else "CANDIDATE")
        if str(pattern.get("formation_stage") or "").upper() != expected_stage:
            return False, "PATTERN_FORMATION_STAGE_MISMATCH"
        identity = stable_pattern_identity(
            symbol=symbol, market=market, timeframe=tf, family=family,
            upper=upper, lower=lower,
        )
        if not identity.ok:
            return False, f"IDENTITY_{identity.reason_code}"
        if str(pattern.get("identity_status") or "").upper() != "STABLE" \
                or str(pattern.get("identity_version") or "") != "v2":
            return False, "PATTERN_IDENTITY_NOT_STABLE"
        if str(pattern.get("pid") or "") != identity.pattern_id:
            return False, "PATTERN_IDENTITY_MISMATCH"
    return True, "OK"

def _snapshot_tool_support(stored: Dict[str, Any]) -> tuple[bool, str]:
    """Validate frozen trade-tool coordinates without deriving replacements."""
    import math

    fields = stored.get("candidate_fields")
    if not isinstance(fields, dict):
        return False, "TOOL_FIELDS_MISSING"
    if not str(fields.get("trigger_timeframe") or "").strip():
        return False, "TOOL_TIMEFRAME_MISSING"
    values = {}
    for key in ("entry_zone_bottom", "entry_zone_top", "planned_entry",
                "sl", "tp1", "tp2"):
        try:
            value = float(fields.get(key))
        except Exception:
            return False, f"TOOL_{key.upper()}_MISSING"
        if not math.isfinite(value) or value <= 0:
            return False, f"TOOL_{key.upper()}_INVALID"
        values[key] = value
    if values["entry_zone_bottom"] > values["entry_zone_top"]:
        return False, "TOOL_ENTRY_ZONE_INVERTED"
    if math.isclose(values["planned_entry"], values["sl"], rel_tol=0.0,
                    abs_tol=1e-15):
        return False, "TOOL_ZERO_RISK"
    return True, "OK"

def _legacy_geometry_supported(stored: Dict[str, Any],
                               setup_code: str = "") -> bool:
    """Compatibility bool; strict reason is available internally."""
    return _snapshot_geometry_support(stored, setup_code)[0]
