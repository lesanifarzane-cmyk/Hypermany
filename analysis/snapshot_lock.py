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
    "tool_entry_ts", "tool_right_ts", "tool_width_bars", "tool_geometry_hash",
    "htf_zones", "render_patterns_trade",
    "pattern_type", "viva_pattern", "tl_pattern", "pattern_bias",
    "pattern_direction", "pattern_id", "pattern_instance_id",
    "pattern_law_verdict", "pattern_law_reason",
    "pattern_frame_bars", "pattern_frame_offset", "render_geometry_source",
    "chart_view_tf",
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
    # his law (10-07): the FRAME of the first alert is part of the snapshot —
    # the confirmation must render on the same TF, never on a stepped view.
    "chart_view_tf",
)

_RENDER_GEOMETRY_KEYS = (
    "render_patterns", "render_zones", "render_htf_pattern", "pattern_band",
    "base_watch", "base_gate", "render_line_watch", "htf_zones",
    "render_patterns_trade", "viva_upper_points", "viva_lower_points",
    "viva_retest_zone", "tc_projection", "tc_base", "tl_line", "tl_touches",
    "pattern_geo", "break_line_geo", "pattern_type", "viva_pattern",
    "tl_pattern", "pattern_bias", "pattern_direction", "pattern_id",
    "pattern_instance_id", "pattern_law_verdict", "pattern_law_reason",
    "pattern_frame_bars", "pattern_frame_offset", "render_geometry_source",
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


# Informational geometry-law generation. A mismatch never triggers a refit:
# existing signal IDs remain immutable; new geometry laws apply to new IDs only.
GEOM_LAW = os.getenv("VIVA_GEOM_LAW", "R64.3")


def lock_render_geometry(candidate, kv_get=None, kv_set=None, frame=None) -> str:
    """Stamp (first chart) or restore (every later chart) the per-code render
    snapshot. Returns "STAMPED", "RESTORED" or "" (nothing to do / KV down).
    Fail-open: any KV problem leaves the metadata as it is."""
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
        stored = kv_get(snapshot_key(sid)) or None
    except Exception:
        stored = None
    if isinstance(stored, dict) and any(k in stored for k in _RENDER_GEOMETRY_KEYS):
        # Immutable restore: apply exactly the first-chart snapshot. Missing
        # geometry keys are cleared, never filled from a later detector fit.
        for k in SNAPSHOT_KEYS:
            if k in stored:
                md[k] = stored[k]
        for k in _RENDER_GEOMETRY_KEYS:
            if k not in stored:
                md.pop(k, None)
        md["snapshot_locked"] = True
        md["snapshot_drawn_set"] = bool(stored.get("drawn_set"))
        return "RESTORED"
    if not any(md.get(k) for k in (
            "render_patterns", "render_zones", "viva_upper_points",
            "viva_lower_points", "pattern_geo", "break_line_geo",
            "tl_line", "render_patterns_trade",
    )):
        return ""
    unify_trade_geometry(md)
    snap = {k: md.get(k) for k in SNAPSHOT_KEYS if k in md}
    snap.setdefault("render_patterns", md.get("render_patterns") or [])
    snap.setdefault("render_zones", md.get("render_zones") or [])
    snap["render_geometry_source"] = md.get("render_geometry_source") or "RENDER"
    try:
        kv_set(snapshot_key(sid), snap)
    except Exception:
        return ""
    md["snapshot_locked"] = True
    return "STAMPED"

def restamp_render_geometry(candidate, kv_set=None, kv_get=None) -> bool:
    """R99q37e — freeze what the FIRST card actually DREW.

    The lock stamps at the top of the render, before the painter has decided
    which shapes survive (native refit, far-major preserve, both-edges
    guarantee, dedupe). So a chain could freeze a set the alert never showed,
    and every later card painted something the alert did not — his «هشدار
    ابتدایی پترن درست اسنپ‌شات بشه». The painter now hands its final set
    back and the snapshot is re-written from it, once, on the card that
    stamped the chain.
    """
    sid = str(getattr(candidate, "signal_id", "") or "")
    md = getattr(candidate, "metadata", None)
    if not sid or not isinstance(md, dict):
        return False
    if kv_set is None or kv_get is None:
        try:
            from database.bot_kv import get_json as _g, set_json as _s
            kv_get = kv_get or _g
            kv_set = kv_set or _s
        except Exception:
            return False
    try:
        stored = kv_get(snapshot_key(sid)) or None
        if isinstance(stored, dict) and stored.get("drawn_set"):
            return False
        snap = {k: md.get(k) for k in SNAPSHOT_KEYS if k in md}
        snap.setdefault("render_patterns", md.get("render_patterns") or [])
        snap.setdefault("render_zones", md.get("render_zones") or [])
        snap["render_geometry_source"] = md.get("render_geometry_source") or "RENDER"
        snap["geom_law"] = GEOM_LAW
        snap["drawn_set"] = True
        kv_set(snapshot_key(sid), snap)
        md["snapshot_drawn_set"] = True
        return True
    except Exception:
        return False
