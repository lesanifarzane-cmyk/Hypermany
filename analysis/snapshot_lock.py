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
    if str(md.get("strategy_variant") or "").upper() != "VIVA_TLBREAK":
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


def restamp_render_geometry(candidate, kv_set=None) -> bool:
    """Deprecated by the immutable-snapshot law.

    The painter is not an evidence engine and may never rewrite a snapshot.
    Kept as a no-op for old imports during a rolling deploy.
    """
    _ = (candidate, kv_set)
    return False
