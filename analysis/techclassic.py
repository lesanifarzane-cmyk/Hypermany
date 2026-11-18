"""TECHCLASSIC home — فاز نظم و انضباط (R99b + R99d entry engine).

End-state law (VIVA_USER_LAWS.md §10): every setup owns ONE file under
analysis/ holding ALL its engines. This is TECHCLASSIC's file; its handoff
and rules live HERE (§10), separate from every other setup.

Engines (VIVA_USER_LAWS.md §6): detection, zoom, pivots, candle_count,
zones_render, confirm_entry, trailing, tohom, entry_rules (SEPARATE).

Entry law (§6.9 + §8): instant CONFIRM right after break+close (or via own
TOHOM). Zones are DRAWN for TC but must NEVER gate/veto its entries — any
foreign gate found in the TC path raises an ALARM and the entry proceeds
(the veto is REFUSED, never silent). Confirms of alerted chains are never
budget-gated; NEW mints respect the daily TOTAL cap (fail-open).
"""

# R99n: this setup OWNS its concurrent-chain allowance (Viva 10-15:
# no global first-come pool — a full neighbour book never starves us).
OWN_MAX_CONCURRENT_CHAINS = 30


TECHCLASSIC_ENGINES = {
    "detection": {
        "entry": "analysis.techclassic.tc_detect",
        "status": "wired",
        "notes": "existing detector; dedicated-geometry slice next",
    },
    "zoom": {"entry": "analysis.techclassic.tc_zoom_window", "status": "wired",
             "notes": "own smart-zoom (hand-pan spec); not the shared funnel"},
    "pivots": {"entry": "analysis.techclassic.tc_find_pivots", "status": "wired",
               "notes": "standard shadows count as pivots; body-drawn TLs rejected"},
    "candle_count": {"entry": "analysis.techclassic.tc_candles_for", "status": "wired",
                     "notes": "per-TF count from detected pattern; no min/max"},
    "zones_render": {"entry": "analysis.techclassic.tc_zones_from_pivots", "status": "wired",
                     "notes": "refined S/D boxes (soft blue/red) per TF + own render; DRAWN only"},
    "confirm_entry": {"entry": "analysis.techclassic.tc_entry_check",
                      "status": "wired",
                      "notes": "decision logic live; publish-path wiring next"},
    "trailing": {"entry": "analysis.techclassic.tc_trailing_check",
                 "status": "wired",
                 "notes": "live<=stop => STOPPED (confirm forbidden); trail-hit; precise exit"},
    "tohom": {"entry": "analysis.techclassic.tc_tohom_fired",
              "status": "wired",
              "notes": "module exists; TC hook takes tohom_fired as input (wiring next)"},
    "entry_rules": {"entry": "analysis.techclassic.tc_entry_check",
                    "status": "wired", "separate": True,
                    "notes": "SEPARATE checker; foreign gates alarm + veto refused"},
}

TC_ENTRY_RULES = {
    "instant_confirm_after_break_close": True,
    "tohom_early_entry": True,
    "final_chartless_pct": 0.4,
    "confirm_with_tool_pct": 0.2,
    "forbidden_gates": ["pinwall_zone_veto", "albrox_zone_veto", "cross_setup_veto"],
    "zones_may_draw": True,   # §6.5 — TC paints zones on its charts
    "zones_may_gate": False,  # §6.9 — zones must NEVER veto TC entries
}


def get_tc_engine(name):
    """Return one TECHCLASSIC engine entry, or None if unknown."""
    return TECHCLASSIC_ENGINES.get(str(name or "").lower())


def tc_health_check(candidate=None):
    """Debugger stub (§11): return a list of issue strings (empty = healthy).

    Wired checks land here engine by engine; any non-empty result must raise
    an alarm via tc_alarm so a human sees it.
    """
    _ = candidate
    return []


def tc_alarm(message):
    """Alarm stub (§11): format an alarm payload (routing wired later)."""
    return f"[TC-ALARM] {message}"


def _foreign_gate_hit(gate_name: str) -> bool:
    _g = str(gate_name or "").lower()
    if not _g:
        return False
    if _g in TC_ENTRY_RULES["forbidden_gates"]:
        return True
    return ("veto" in _g) or ("zone" in _g and "pinwall" in _g) or ("zone" in _g and "albrox" in _g)


def _late_veto_enabled() -> bool:
    """Viva law §6.9 + §8 («هر گیت دیگری باید حذف بشه»، «وتو ممنوع»):
    the stale/late checks are ANNOTATION-ONLY by default — the alarm is
    printed and the entry PROCEEDS. The hard refusal of commit 04d7e00 is
    opt-in only (VIVA_LATE_ENTRY_VETO=1) and never the default again.
    """
    try:
        import os as _os
        return str(_os.getenv("VIVA_LATE_ENTRY_VETO", "0")).strip().lower() in (
            "1", "true", "yes", "on")
    except Exception:
        return False


def tc_entry_check(*, broke: bool, closed_after_break: bool,
                   tohom_fired: bool = False, foreign_gates=(),
                   direction: str = "LONG", live=None, entry=None, tp1=None,
                   break_age_bars=None, day=None, candidate=None):
    """TECHCLASSIC's own entry law (§6.9), including a hard late-entry veto.

    A true first close (or a live TOHOM trigger) can confirm immediately, but
    a stale break, a TP1 already reached, or a materially chased entry cannot
    be published as a new trade. Foreign setup vetoes remain alarm-only.
    """
    alarms, reasons = [], []
    for _g in (foreign_gates or ()):
        if _foreign_gate_hit(_g):
            alarms.append(tc_alarm(
                f"foreign gate in TC path: {_g} — veto REFUSED, entry proceeds"))
    if not broke:
        reasons.append("no break yet")
        return {"decision": "WAIT", "alarms": alarms, "reasons": reasons}
    if not (closed_after_break or tohom_fired):
        reasons.append("break without close/TOHOM — waiting for the trigger")
        return {"decision": "WAIT", "alarms": alarms, "reasons": reasons}

    # For the bar-close lane, the first-break stamp is authoritative. A later
    # rebase of the displayed plan must not reset its age to zero.
    #
    # ── PHASE 4 (handoff 2026-11-08 §3): the late veto is a SAFETY NET, and
    # it may NEVER refuse a confirmation whose entry the EVENT MONITOR already
    # observed in time. The user's complaint was precisely that a chain which
    # DID reach its entry was vetoed afterwards («چرا باید ۵۰۰ دقیقه بعد تایید
    # بده؟»). The veto only applies when the event was genuinely missed.
    if closed_after_break and break_age_bars is not None:
        try:
            if int(break_age_bars) > 2:
                reason = f"STALE: first break close is {int(break_age_bars)} bars old"
                _touch_seen = False
                try:
                    from analysis.event_monitor import touch_already_fired as _taf
                    _touch_seen = bool(_taf(candidate)) if candidate is not None else False
                except Exception:
                    _touch_seen = False
                if _late_veto_enabled() and not _touch_seen:
                    alarms.append(tc_alarm(reason + " — confirm refused"))
                    reasons.append(reason)
                    try:
                        from analysis.decision_trace import trace_gate as _dt_v
                        _dt_v("techclassic_late_entry_veto", decision="REJECT",
                               reason_code="STALE_BREAK_CLOSE",
                               setup_code="TECHCLASSIC",
                               input_values={"break_age_bars": int(break_age_bars),
                                             "touch_seen": False})
                    except Exception:
                        pass
                    return {"decision": "STALE", "alarms": alarms, "reasons": reasons}
                if _touch_seen:
                    alarms.append(tc_alarm(reason + " — annotated (entry observed in time), entry proceeds"))
                    reasons.append(reason)
                    try:
                        from analysis.decision_trace import trace_gate as _dt_v2
                        _dt_v2("techclassic_late_entry_veto", decision="PASS",
                               reason_code="TOUCH_OBSERVED_IN_TIME",
                               setup_code="TECHCLASSIC",
                               input_values={"break_age_bars": int(break_age_bars),
                                             "touch_seen": True})
                    except Exception:
                        pass
                else:
                    alarms.append(tc_alarm(reason + " — annotated, entry proceeds"))
                    reasons.append(reason)
        except (TypeError, ValueError):
            pass

    # Reject only a meaningful chase (or a target already consumed), not a
    # harmless tick beyond the entry. When TP1 is known, measure the run as a
    # fraction of the actual entry→TP1 path; without it, cap drift at 1.5%.
    try:
        _long = str(direction or "LONG").upper() != "SHORT"
        _live = float(live) if live is not None else 0.0
        _entry = float(entry) if entry is not None else 0.0
        _tp1 = float(tp1) if tp1 is not None else 0.0
        if _live > 0 and _entry > 0:
            _tp1_ok = _tp1 > _entry if _long else (0 < _tp1 < _entry)
            if _tp1_ok:
                _past_tp1 = _live >= _tp1 if _long else _live <= _tp1
                if _past_tp1:
                    reason = f"STALE: live {_live:g} already reached TP1 {_tp1:g}"
                    if _late_veto_enabled():
                        alarms.append(tc_alarm(reason + " — trade played out, confirm refused"))
                        reasons.append(reason)
                        return {"decision": "STALE", "alarms": alarms, "reasons": reasons}
                    alarms.append(tc_alarm(reason + " — annotated, entry proceeds"))
                    reasons.append(reason)
                _leg = (_tp1 - _entry) if _long else (_entry - _tp1)
                _run = (_live - _entry) if _long else (_entry - _live)
                if _leg > 0 and _run >= 0.30 * _leg:
                    reason = f"LATE: live chased {(_run / _leg) * 100:.0f}% of entry→TP1"
                    if _late_veto_enabled():
                        alarms.append(tc_alarm(reason + " — chase forbidden, confirm refused"))
                        reasons.append(reason)
                        return {"decision": "LATE", "alarms": alarms, "reasons": reasons}
                    alarms.append(tc_alarm(reason + " — annotated, entry proceeds"))
                    reasons.append(reason)
            else:
                _run_pct = ((_live - _entry) if _long else (_entry - _live)) / _entry
                if _run_pct > 0.015:
                    reason = f"LATE: live is {_run_pct * 100:.1f}% beyond entry (no valid TP1)"
                    if _late_veto_enabled():
                        alarms.append(tc_alarm(reason + " — chase forbidden, confirm refused"))
                        reasons.append(reason)
                        return {"decision": "LATE", "alarms": alarms, "reasons": reasons}
                    alarms.append(tc_alarm(reason + " — annotated, entry proceeds"))
                    reasons.append(reason)
    except (TypeError, ValueError, ZeroDivisionError):
        pass

    # The shared daily budget is retired; this is accounting only, not a gate.
    try:
        from analysis import tiered_scan as _ts2
        _ts2.daily_count_incr("futures", day)
    except Exception:
        pass
    reasons.append("tohom early entry" if tohom_fired and not closed_after_break
                   else "instant confirm after break+close")
    return {"decision": "CONFIRM", "alarms": alarms, "reasons": reasons}


def tc_trailing_check(*, entry, stop, live, direction="LONG", trail=None):
    """TC trailing/exit engine (R99e). Pure + tested.

    LONG:  live <= stop  => STOPPED (a CONFIRM must never publish; EXIT).
    SHORT: live >= stop  => STOPPED. A breached `trail` level => TRAIL_HIT.
    Returns {"state": "STOPPED"|"TRAIL_HIT"|"HEALTHY", "alarms": [...],
             "reasons": [...]}.
    """
    alarms, reasons = [], []
    try:
        _e, _s, _l = float(entry), float(stop), float(live)
    except Exception:
        return {"state": "HEALTHY", "alarms": alarms,
                "reasons": ["unusable numbers — fail-open"]}
    _long = str(direction or "LONG").upper() != "SHORT"
    _dead = (_l <= _s) if _long else (_l >= _s)
    if _dead:
        alarms.append(tc_alarm(
            f"position STOPPED (live {_l:,.0f} beyond stop {_s:,.0f}) — "
            "EXIT, never CONFIRM"))
        reasons.append("live beyond stop")
        return {"state": "STOPPED", "alarms": alarms, "reasons": reasons}
    if trail:
        try:
            _t = float(trail)
            _hit = (_l <= _t) if _long else (_l >= _t)
            if _hit:
                alarms.append(tc_alarm(f"trail level {_t:,.0f} hit — exit"))
                reasons.append("trail hit")
                return {"state": "TRAIL_HIT", "alarms": alarms,
                        "reasons": reasons}
        except Exception:
            pass
    _dist = abs(_l - _s) / _s * 100 if _s else 0.0
    reasons.append(f"healthy ({_dist:.2f}% from stop)")
    return {"state": "HEALTHY", "alarms": alarms, "reasons": reasons}


def tc_detect(bundle, style="DAYTRADE"):
    """TC detection (engine 1): own wrapper over detect_technoclassic.

    Tags every minted candidate as TC-owned so the TC path (and only it)
    judges the chain afterwards.
    """
    from analysis.pattern_engine import detect_technoclassic as _det
    cand = _det(bundle, style)
    if cand is not None:
        try:
            if not isinstance(getattr(cand, "metadata", None), dict):
                cand.metadata = {}
            cand.metadata["tc_owned"] = True
        except Exception:
            pass
    return cand


def tc_find_pivots(highs, lows, left=2, right=2):
    """TC pivots (engine 3): fractal swings on WICK highs/lows.

    Standard shadows COUNT as pivots (user law) — highs/lows include wicks.
    Returns {"highs": [(i, price)], "lows": [(i, price)]}.
    """
    try:
        # R99q14: `x or []` is a numpy/pandas landmine — `bool(array)` raises
        # ValueError and the guard below then reports an EMPTY pivot set, i.e.
        # geometry silently disappears on any engine given arrays/series.
        _h = [float(x) for x in ([] if highs is None else highs)]
        _l = [float(x) for x in ([] if lows is None else lows)]
    except Exception:
        return {"highs": [], "lows": []}
    _n = min(len(_h), len(_l))
    _hi, _lo = [], []
    for i in range(int(left), _n - int(right)):
        _ph = _h[i]
        if all(_ph >= _h[j] for j in range(i - int(left), i + int(right) + 1) if j != i) and \
                any(_ph > _h[j] for j in range(i - int(left), i + int(right) + 1) if j != i):
            _hi.append((i, _ph))
        _pl = _l[i]
        if all(_pl <= _l[j] for j in range(i - int(left), i + int(right) + 1) if j != i) and \
                any(_pl < _l[j] for j in range(i - int(left), i + int(right) + 1) if j != i):
            _lo.append((i, _pl))
    return {"highs": _hi, "lows": _lo}


# R99q TC v2 zoom law (his 10-15 corrected TECHCLASSIC charts: ETC 15M and
# TAO 15M «پترن و زوم و تعداد کندل غلطه»، BNB 1D «پترن درسته .. تعداد کندل و
# زوم غلطه»): the frame is the detected pattern + a slim 20-bar pad, capped
# per TF. If the pattern itself is longer than the cap it wins (never cut a
# detected shape) and only the pad shrinks.
_TC_FRAME_PAD = {"1m": 50, "3m": 50, "5m": 55, "15m": 55, "30m": 60,
                 "1h": 75, "2h": 85, "4h": 95, "6h": 100, "8h": 100,
                 "12h": 105, "1d": 115, "3d": 135, "1w": 145}
_TC_FRAME_CAP = {"1m": 140, "3m": 140, "5m": 145, "15m": 150, "30m": 155,
                 "1h": 170, "2h": 180, "4h": 190, "6h": 195, "8h": 200,
                 "12h": 210, "1d": 230, "3d": 270, "1w": 290}
_TC_LINE_FAMILIES = ("TRENDLINE", "CHANNEL")


_CANDLE_FLOOR = 80   # کف قانونی او؛ VIVA_CANDLE_MIN آن را override می‌کند


def _candle_floor() -> int:
    """R99q14 SETUP-CANDLE LAW (Viva 10-15, verbatim: «ستاپ‌ها هم از ۱۲۰ به بالا
    باید باشه بر اساس انتخاب پترن در زوم درست … چارت‌ها اکثرا نه هندسه دارن نه
    اینکه زوم درستی دارن»): the setup's own floor is 120 candles now (his 80-floor
    of 10-15 stayed for the raw detection tape; the PICTURE of a setup must show
    the pattern), still overridable per deploy.
    """
    try:
        import os as _os
        _own = int(str(_os.getenv("VIVA_SETUP_CANDLE_MIN", "") or "").strip() or 120)
        _old = int(str(_os.getenv("VIVA_CANDLE_MIN", "") or "").strip() or 80)
        return max(20, _own, _old)
    except Exception:
        return 120


def tc_candles_for(tf, pattern_span, pattern=None):
    """قانون جدید ۱۰-۱۵ (verbatim): «کمترین حالت ... کف تعداد کندل‌ها ۸۰ کندل
    هست و سقفش با توجه شکل و نوع پترن، تایم‌فریم و ترندلاین باید انتخاب بشه»
    + HYPE: «۴۰ تا ۵۰ تا کندل بیشتر باشه تا زوم بهتر بشه» → قاب پهن است:
    کف ۸۰ (قابل تنظیم با VIVA_CANDLE_MIN)، سقف با تایم‌فریم، و ترندلاین/کانال
    (خطوط بلند) قاب را پرتر می‌کند.
    """
    try:
        _t = str(tf or "").lower()
        _pad = _TC_FRAME_PAD.get(_t, 85)
        _cap = _TC_FRAME_CAP.get(_t, 190)
        _span = max(0, int(pattern_span or 0))
        _base = _span + _pad
        _fam = str(pattern or "").upper()
        if any(_k in _fam for _k in _TC_LINE_FAMILIES):
            _base = _span + 2 * _pad
        # R99q19 note: the per-TF ceiling stays the R99q9 law (15m→160, 4h→200
        # …). The zoom bug was never the cap — it was pattern_span collapsing
        # to 0 because the validators dropped every sloped pattern; with the
        # span real (LIT 1h: 168) the frame reaches 170 = the cap honestly.
        return max(_candle_floor(), min(_cap, _base))
    except Exception:
        return 120


def tc_zoom_window(n_bars, count, pad_right_frac=0.12):
    """TC zoom (engine 2): window from the count — pattern-anchored right.

    Returns (x_from, x_to); the right pad keeps the live edge breathing.
    """
    try:
        _n, _c = int(n_bars), max(1, int(count))
        _x_to = _n - 1 + int(_c * float(pad_right_frac))
        return (max(0, _x_to - _c), _x_to)
    except Exception:
        return (0, max(0, int(n_bars or 0) - 1))


def tc_zones_from_pivots(pivots, direction="LONG"):
    """TC zones (engine 5): refined S/D boxes from the two latest swings.

    DRAWN on TC charts only — never gates entries (§6.9).
    Returns [{"side": "supply"|"demand", "top": f, "bottom": f}].
    """
    try:
        _p = pivots or {}
        _out = []
        _his = [float(p[1]) for p in (_p.get("highs") or [])[-2:]]
        _los = [float(p[1]) for p in (_p.get("lows") or [])[-2:]]
        if len(_his) == 2:
            _out.append({"side": "supply", "top": max(_his), "bottom": min(_his)})
        if len(_los) == 2:
            _out.append({"side": "demand", "top": max(_los), "bottom": min(_los)})
        return _out
    except Exception:
        return []


def tc_tohom_fired(candidate, lower_closed_df=None, **kw):
    """TC TOHOM hook (engine 8): True when the smart engine confirms early."""
    try:
        from analysis.tohom import evaluate_tohom_confirmation as _ev
        _ok, _c, _reason = _ev(candidate, lower_closed_df, **kw)
        return bool(_ok)
    except Exception:
        return False
# ── R99o TC-owned geometry (Viva 10-15, DOGE 15m: the shared funnel drew a
# CHANNEL while the pill cited TRIANGLE, anchored 164 bars back) ──
TC_MAX_ANCHOR_SPAN = {
    "1m": 96, "3m": 96, "5m": 96, "15m": 96, "30m": 96,
    "1h": 72, "2h": 72, "4h": 48, "8h": 48, "12h": 48,
    "1d": 30, "3d": 30, "1w": 30,
}
_TC_MULTI_EDGE = {"WEDGE", "CHANNEL", "TRIANGLE", "FLAG", "PENNANT"}


def _tc_fam(ptype) -> str:
    return str(ptype or "").upper().split("_")[0]


def tc_validate_pattern(pat, label_family, live_idx, tf):
    """(keep, reason, new_type). TC's own honesty gate — see R99o header."""
    if not isinstance(pat, dict):
        return (False, "not-a-dict", None)
    _t = str(pat.get("type") or pat.get("name") or "").upper()
    _lines = [L for L in (pat.get("lines") or []) if isinstance(L, dict)]
    if not _lines:
        return (True, "band-kept", None)  # RANGE band: no lines to lie
    _live = int(live_idx or 0)
    try:
        _x1s = [int(L.get("x1") or 0) for L in _lines]
        _x0s = [int(L.get("x0") or 0) for L in _lines]
    except Exception:
        return (False, "bad-coords", None)
    if _live and max(_x1s) < _live - 6:
        return (False, "stale-end", None)  # R4: must reach live
    try:
        _touches = sum(len(L.get("points") or []) for L in _lines)
        # Preserve the established under-touched reason for shapes that do not
        # even reach the three-pivot minimum. Once that minimum is met, enforce
        # the stricter per-edge two-anchor contract (F05).
        if _tc_fam(_t) in _TC_MULTI_EDGE and len(_lines) >= 2 and _touches < 3:
            return (False, "under-touched", None)
        _edge_anchor_counts = [len(L.get("points") or []) for L in _lines]
        if any(n < 2 for n in _edge_anchor_counts):
            return (False, "edge-insufficient-anchors", None)
        for _line in _lines:
            _x0, _x1 = int(_line.get("x0") or 0), int(_line.get("x1") or 0)
            if _x0 < 0 or _x1 <= _x0:
                return (False, "invalid-anchor-span", None)
    except Exception:
        _touches = 0
        return (False, "invalid-anchor-data", None)
    # R99q19 (his 10-16: «چرا تکنوکلاسیک حتی یک پترن درست نمی‌ده .. ترندلاین‌های
    # ول از گذشته .. زوم اشتباه»): the anchor cap used to be a fixed 72 bars on
    # 1h / 48 on 4h, so a REAL 7-day falling wedge on 4 pivots died as
    # «ancient-anchor» — while his own candle law says the frame's ceiling
    # follows the shape («سقفش با توجه شکل و نوع پترن، تایم‌فریم و ترندلاین»).
    # A multi-edge shape standing on ≥3 pivots now earns the TF's own legal
    # picture cap (_TC_FRAME_CAP); single lines and under-touched junk keep the
    # tight cap, so the long-trash law still kills the 1000-bar relics.
    _cap = TC_MAX_ANCHOR_SPAN.get(str(tf or "").lower(), 96)
    try:
        if (_tc_fam(_t) in _TC_MULTI_EDGE and len(_lines) >= 2 and _touches >= 3):
            _cap = max(_cap, int(_TC_FRAME_CAP.get(str(tf or "").lower(), _cap)))
    except Exception:
        pass
    if _live and (_live - min(_x0s)) > _cap:
        return (False, "ancient-anchor", None)  # R2: the long-trash law
    if _touches == 0 and (max(_x1s) - min(_x0s)) < 20:
        return (False, "empty-noise", None)  # R5

    if _tc_fam(_t) in _TC_MULTI_EDGE:
        if label_family and _tc_fam(_t) != str(label_family).upper():
            if len(_lines) == 1:
                return (True, "relabel-trendline", "TRENDLINE")
            # R99q19 (his 10-16: «از پترن‌ها فقط فالینگ وج رو گاهی درست می‌کشن
            # بقیه پترن‌ها رو انگار اصلا نمی‌شناسن»): a TWO-line shape standing on
            # ≥3 real pivots is a pattern the tape actually shows — killing it
            # for a naming difference (TC says CHANNEL_ASCENDING, the shared
            # descriptor fits WEDGE_FALLING on this frame) left the canvas with
            # NO geometry and the painter then invented hull lines. The shape is
            # KEPT and honestly relabeled to its own geometry family; the
            # pill/label then follows the drawn type (display keys only —
            # confirm/entry logic untouched). Under-touched two-liners keep
            # dying above as «under-touched».
            return (True, "relabel-shape", _t if _t.endswith(tuple("0123456789")) is False else _t)
        if len(_lines) < 2:
            return (True, "relabel-trendline", "TRENDLINE")  # R3 honest single
    return (True, "ok", None)


def tc_geometry_contract(candidate):
    """Return ``(ok, code, reason)`` for one immutable TECHCLASSIC event.

    This is not a market-quality veto.  It is an identity invariant: the
    originating timeframe, detector geometry, breakout side and trade side
    must describe the *same* event.  A contradiction is terminal because a
    later retry/TOHOM close cannot turn one object into another.
    """
    try:
        if str(getattr(candidate, "setup_code", "") or "").upper() != "TECHCLASSIC":
            return True, "", ""
        md = getattr(candidate, "metadata", None)
        if not isinstance(md, dict):
            return True, "", ""
        tc = md.get("technoclassic")
        # Old hand-built/unit fixtures predate the detector contract; their
        # ordinary confirmation laws remain covered by quality_engine.  Real
        # detector candidates always carry this nested event payload.
        if not isinstance(tc, dict) and not md.get("geometry_timeframe_contract"):
            return True, "", ""

        trigger_tf = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
        origin_tf = str(md.get("pattern_origin_tf") or tc.get("pattern_tf") or "").lower()
        if not trigger_tf or not origin_tf or origin_tf != trigger_tf:
            return False, "TC_GEOMETRY_TF_MISMATCH", (
                f"TECHCLASSIC geometry belongs to {origin_tf or '?'} but the event/chart "
                f"origin is {trigger_tf or '?'}")

        direction = str(getattr(candidate, "direction", "") or "").upper()
        break_direction = str(md.get("break_direction") or "").upper()
        expected = {"UP": "LONG", "DOWN": "SHORT"}.get(break_direction)
        if expected is None:
            return False, "TC_NATIVE_BREAK_MISSING", (
                "detector-owned TECHCLASSIC event has no completed UP/DOWN breakout")
        if direction != expected:
            return False, "TC_BREAK_TRADE_MISMATCH", (
                f"native break {break_direction} requires {expected}, not {direction or '?'}")

        owned = [p for p in (md.get("render_patterns_trade") or [])
                 if isinstance(p, dict) and p.get("trade_geometry")]
        if str(md.get("geometry_timeframe_contract") or "").upper() == "TRIGGER_NATIVE_V1" \
                and not owned:
            return False, "TC_OWNED_GEOMETRY_MISSING", (
                "native TECHCLASSIC event has no detector-owned render geometry")
        for pat in owned:
            ptf = str(pat.get("tf") or "").lower()
            if ptf and ptf != trigger_tf:
                return False, "TC_GEOMETRY_TF_MISMATCH", (
                    f"owned pattern belongs to {ptf}, expected {trigger_tf}")
            pdir = str(pat.get("break_direction") or "").upper()
            if pdir in ("UP", "DOWN") and pdir != break_direction:
                return False, "TC_RENDER_BREAK_MISMATCH", (
                    f"drawn geometry breaks {pdir}, traded event breaks {break_direction}")
            event_pattern = str(tc.get("pattern") or md.get("pattern_type") or "").upper()
            drawn_pattern = str(pat.get("type") or pat.get("law_slug") or "").upper()
            if event_pattern and drawn_pattern and event_pattern != drawn_pattern:
                return False, "TC_PATTERN_OBJECT_MISMATCH", (
                    f"trade cites {event_pattern}, owned chart object is {drawn_pattern}")
            event_pid = str(md.get("pattern_id") or md.get("selected_pattern_pid") or "")
            drawn_pid = str(pat.get("pattern_id") or pat.get("pid") or pat.get("event_id") or "")
            if event_pid and drawn_pid and event_pid != drawn_pid:
                return False, "TC_PATTERN_OBJECT_MISMATCH", (
                    "trade PID and owned chart PID are different objects")
            pstate = str(pat.get("break_state") or "").upper()
            if str(tc.get("kind") or "").lower() == "break" \
                    and pstate not in ("BREAK", "FRESH_BREAK", "RETEST_BE"):
                return False, "TC_NATIVE_BREAK_MISSING", (
                    f"owned pattern state is {pstate or '?'}, not a completed break")
            lines = [ln for ln in (pat.get("lines") or []) if isinstance(ln, dict)]
            if not lines or not all(len(ln.get("points") or []) >= 2 for ln in lines):
                return False, "TC_OWNED_GEOMETRY_INVALID", (
                    "detector-owned TECHCLASSIC geometry has incomplete pivot anchors")
        return True, "", ""
    except Exception as exc:
        # Identity evidence must fail closed for real detector candidates.  A
        # malformed contract must never be laundered by a later retry path.
        return False, "TC_GEOMETRY_CONTRACT_ERROR", str(exc)[:240]


def tc_apply_terminal_geometry_veto(candidate):
    """Stamp a non-retryable invalidation when :func:`tc_geometry_contract` fails."""
    ok, code, reason = tc_geometry_contract(candidate)
    if ok:
        return True, "", ""
    try:
        md = candidate.metadata
        md["geometry_terminal_veto"] = True
        md["geometry_terminal_veto_code"] = code
        md["geometry_terminal_veto_reason"] = reason
        md["last_reject_code"] = code
        md["technical_confirmation_complete"] = False
        candidate.status = "INVALIDATED"
    except Exception:
        pass
    return False, code, reason


def tc_refine_geometry(candidate, bundle=None):
    """Validate detector-owned TC geometry; never invent, refit or recertify it."""
    try:
        md = getattr(candidate, "metadata", None)
        if not isinstance(md, dict):
            return candidate
        _owned = [p for p in (md.get("render_patterns_trade") or [])
                  if isinstance(p, dict) and p.get("trade_geometry")]
        # Detector output wins absolutely.  The shared render classifier is a
        # fallback only for historical/non-contracted fixtures; it may never
        # replace or recertify a detector-owned TECHCLASSIC object.
        _pats = list(_owned or md.get("render_patterns") or [])
        _detector_owned = bool(_owned)
        _tf = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
        # R99q19: the live bar index in the PATTERN's coordinate space (the fit
        # window stamped by render_kit) — never the full frame's length, which
        # made every sloped pattern look «stale» and killed the whole set.
        try:
            from analysis.render_kit import pattern_live_index as _pli19
            _live = int(_pli19(md, bundle, str(getattr(candidate, "trigger_timeframe", "")
                                               or ""), _pats) or 0)
        except Exception:
            _live = 0
        _label = str(md.get("tl_pattern") or md.get("pattern_type") or "")
        _fam = _label.split("_")[0].upper() if _label else ""
        _kept, _dropped, _spans = [], [], []
        for _p in _pats:
            if _detector_owned:
                # Exact object: preserve type, timestamps, prices, edge and
                # breakout metadata byte-for-byte.  Validity is checked by the
                # immutable contract below, not by a second classifier.
                _keep, _reason, _newt = True, "DETECTOR_OWNED", None
            else:
                _keep, _reason, _newt = tc_validate_pattern(_p, _fam, _live, _tf)
            if _keep:
                # Canonical family and identity are detector-owned. A naming
                # disagreement drops the command; this setup layer never
                # relabels geometry under an existing PID.
                if _newt and str(_newt).upper() != str(_p.get("type") or "").upper():
                    _dropped.append(f"{(_p.get('type') or _p.get('name'))}:RELABEL_FORBIDDEN")
                    continue
                _q = dict(_p)
                # Hash-schema v2 must satisfy the immutable provenance law.
                # Historical commands and the established native TC contract
                # retain their own validators; migration may not retroactively
                # erase already-published detector geometry.
                _is_v2_q = (str(_q.get("identity_version") or "") == "v2"
                            and str(_q.get("identity_status") or "").upper() == "STABLE")
                if _is_v2_q:
                    try:
                        from analysis.snapshot_lock import _snapshot_geometry_support
                        _ok_q, _why_q = _snapshot_geometry_support(
                            {"render_patterns": [_q], "render_zones": []},
                            "TECHCLASSIC")
                    except Exception:
                        _ok_q, _why_q = False, "VALIDATOR_UNAVAILABLE"
                    if not _ok_q:
                        _dropped.append(
                            f"{(_p.get('type') or _p.get('name'))}:{_why_q}")
                        continue
                _kept.append(_q)
                try:
                    _lx = [int(L.get("x1") or 0) - int(L.get("x0") or 0)
                           for L in (_q.get("lines") or []) if isinstance(L, dict)
                           and L.get("x0") is not None and L.get("x1") is not None]
                    if _lx:
                        _spans.append(max(_lx))
                except Exception:
                    pass
            else:
                _dropped.append(f"{(_p.get('type') or _p.get('name'))}:{_reason}")
        # R99q v2: the lead (kept[0] → pill + span + view) is the pattern whose
        # first anchor lives inside the tight frame — in-frame first, order kept.
        try:
            _kept.sort(key=lambda _q: 0 if (_live and all(
                int(L.get("x0") or 0) >= _live - 130
                for L in (_q.get("lines") or []) if isinstance(L, dict))
                ) else 1)
        except Exception:
            pass
        md["render_patterns"] = _kept
        md["tc_pattern_span"] = max(_spans) if _spans else 0
        # R99o context honesty (Viva 10-15, honesty-veto class): surviving
        # lines are TRIGGER-native (x-coords fit the trigger frame, not a 4H
        # one); the 4H was the dropped pattern's HTF story. Leaving it makes
        # the painter divide every slope by pattern/trigger (AERO misfire —
        # the flat green monster) and a kept single collapses into a band
        # the veto rejects (0 sloped lines → no photo). Certifies survivors.
        _trig99o = str(getattr(candidate, "trigger_timeframe", "") or "")
        if _kept and _trig99o:
            if str(md.get("tl_context_tf") or "") != _trig99o:
                md["tc_context_was"] = md.get("tl_context_tf")
            md["tl_context_tf"] = _trig99o
        if _kept:
            _drawn = str(_kept[0].get("type") or _kept[0].get("name") or "")
            if _drawn:  # pill↔chart sync (display keys only; confirm untouched)
                # This is trigger-native geometry, never an HTF overlay.  The
                # old alias is explicitly cleared so a later stage cannot
                # reinterpret/relabel the same coordinates as 1D/4H geometry.
                md["render_htf_pattern"] = None
                md["render_htf_tf"] = None
                md["tc_label_was"] = _label
                md["tl_pattern"] = _drawn
                md["pattern_type"] = _drawn
                md["viva_pattern"] = _drawn
                md["pattern_origin_tf"] = _trig99o.lower()
            # R99q21 ONE NAME: the setup engine's own `pattern_type` was minted
            # by a DIFFERENT detector than the drawn geometry — on his LIT id it
            # said CHANNEL_ASCENDING while the chart drew a falling wedge and
            # the pill said RANGE. The law decides now (all keys = one slug).
            try:
                from analysis.pattern_law import sync_labels as _sync21
                _sync21(md, _kept)
            except Exception as _e21t:
                print(f"tc label sync warning: {_e21t}")
        # ── R99q23 ENGINE SURGERY (TECHCLASSIC, his 10-17): the engine's own
        # candidate carries the law — the slug the classifier actually drew,
        # the selection state it stands in, and that pattern's ENGINE
        # REFERENCE. TC also declares when it is waiting for the edge: a shape
        # deep inside its band is not yet a TC entry (his «پترن رو نمی‌شناسه»).
        try:
            _md23 = getattr(candidate, "metadata", None) or {}
            if _detector_owned:
                # Never ask the later/current tape to recertify an immutable
                # detector event.  Copy only the detector's already-stamped
                # identity into the display-law keys.
                _lead23 = _kept[0] if _kept else {}
                _slug23 = str(_lead23.get("type") or "").upper()
                _state23 = str(_lead23.get("break_state") or "").upper()
                _md23["law_slug"] = _slug23
                _md23["law_state"] = _state23
                _md23["selected_pattern_pid"] = (
                    _lead23.get("pattern_id") or _lead23.get("event_id")
                    or _md23.get("selected_pattern_pid"))
                _info23 = {"law_slug": _slug23, "law_state": _state23}
                _md23.pop("tc_awaits_edge", None)
                _md23.pop("tc_awaits_edge_fa", None)
            else:
                from analysis.pattern_law import engine_stamp as _es23
                _tf23 = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
                _df23 = None
                try:
                    _df23 = bundle.get(_tf23) if bundle is not None else None
                except Exception:
                    _df23 = None
                _info23 = _es23(_md23, _df23, "TECHCLASSIC")
                try:
                    _dist23 = None
                    for _p23 in (_md23.get("render_patterns") or []):
                        if str(_p23.get("law_slug") or _p23.get("type") or "").upper() \
                                == str(_info23.get("law_slug") or ""):
                            _dist23 = _p23.get("dist_atr")
                            break
                    if str(_info23.get("law_state")) in ("INSIDE",) and _dist23 is not None \
                            and float(_dist23) > 3.0:
                        _md23["tc_awaits_edge"] = True
                        _md23["tc_awaits_edge_fa"] = "داخل پترن است؛ منتظر نزدیک‌شدن به ضلع"
                except Exception:
                    pass
        except Exception as _e23tc:
            print(f"tc engine stamp warning: {_e23tc}")
        md["tc_owned"] = True
        md["tc_refined"] = True
        md["tc_dropped"] = _dropped
        # ``sync_labels`` is shared with historical HTF overlays and may
        # repopulate this display alias.  Clear it *after* all shared helpers:
        # the owned object is trigger-native and MTF remains text-only.
        if _detector_owned:
            md["render_htf_pattern"] = None
            md["render_htf_tf"] = None
        _ok_contract, _contract_code, _contract_reason = tc_apply_terminal_geometry_veto(candidate)
        if not _ok_contract:
            print(f"[TC-GEOMETRY-VETO] {getattr(candidate, 'signal_id', '?')} | "
                  f"{_contract_code} | {_contract_reason}")
            return None
        try:
            if __import__("os").getenv("VIVA_TC_DEBUG"):
                print(f"[tc19] live={_live} label={_label!r} kept="
                      f"{[(q.get('type'), [(L.get('side'), L.get('x0'), L.get('x1'), len(L.get('points') or [])) for L in (q.get('lines') or [])]) for q in _kept]} "
                      f"dropped={_dropped} span={md.get('tc_pattern_span')}")
        except Exception:
            pass
        return candidate
    except Exception as _exc:
        try:
            print(f"[TC-REFINE] error: {_exc}")
            _md_exc = getattr(candidate, "metadata", None) or {}
            if (_md_exc.get("geometry_timeframe_contract")
                    or isinstance(_md_exc.get("technoclassic"), dict)):
                _md_exc["geometry_terminal_veto"] = True
                _md_exc["geometry_terminal_veto_code"] = "TC_GEOMETRY_CONTRACT_ERROR"
                _md_exc["geometry_terminal_veto_reason"] = str(_exc)[:240]
                _md_exc["last_reject_code"] = "TC_GEOMETRY_CONTRACT_ERROR"
                _md_exc["technical_confirmation_complete"] = False
                candidate.status = "INVALIDATED"
                return None
        except Exception:
            pass
        # Historical hand-built fixtures without a detector contract retain
        # the previous fail-open behavior; production detector objects do not.
        return candidate


# ── R99q14 PRE-BREAK EARLY ALERT (Viva 10-15, verbatim: «باید قبل از اینکه قیمت
# به اضلاع الگوها و یا در حال بریک پترنها و ترندلاینها برسه اولین هشدار ابتدایی
# بده .. و بعد از بریک تایید بده … در همه ستاپها یکسانه … فقط بدون هر ستاپ جدا
# جدا جراحی بشه»). TECHCLASSIC answers with its OWN engine states — the
# EDGE_NEAR/BREAK_READY events `scan_edges` already mints while price is still
# inside the pattern, near the edge, BEFORE the break. The lane owns the
# cadence; this provider never touches the break lane's cooldown.
_PREBREAK_TF_BELOW = {"5m": "1m", "15m": "5m", "30m": "15m", "1h": "15m",
                      "2h": "30m", "4h": "1h", "8h": "2h", "1d": "4h", "3d": "1d"}


def _prebreak_atr(df) -> float:
    from analysis.volatility import atr_sma_value
    return atr_sma_value(df, 14)


def techclassic_prebreak(df, tf: str, symbol: str = "", bundle=None,
                         live_price: float = None) -> list:
    """Pre-break events from the same native object the trade detector owns."""
    try:
        from analysis.pattern_engine import evaluate_prebreak as _pb
    except Exception:
        return []
    if df is None or len(df) < 45:
        return []

    # The selected two-edge shape has priority over any independently fitted
    # single line.  This keeps watch→break one immutable object (ADA's 2H
    # falling wedge), while INSIDE/AT_EDGE remains a watch rather than a trade.
    try:
        import copy as _copy_pb
        from analysis.render_kit import detect_patterns as _detect_pb
        from analysis.pattern_law import select_shape as _select_pb
        _native_pb = df.copy().reset_index(drop=True)
        _pats_pb = _detect_pb(_native_pb, direction="") or []
        _sel_pb = _select_pb({"render_patterns": _copy_pb.deepcopy(_pats_pb)},
                             _native_pb) or {}
        _kind_pb = str(_sel_pb.get("law_slug") or _sel_pb.get("type") or "").upper()
        _lines_pb = [q for q in (_sel_pb.get("lines") or []) if isinstance(q, dict)]
        _has_shape_pb = bool(_kind_pb not in ("", "NONE", "TRENDLINE", "RANGE")
                             and len(_lines_pb) >= 2)
        if _has_shape_pb:
            _state_pb = str(_sel_pb.get("select_state")
                            or _sel_pb.get("break_state") or "").upper()
            _dist_pb = float(_sel_pb.get("dist_atr") or 99.0)
            # A completed break belongs to the trade detector, not this watch
            # provider.  A far INSIDE shape emits nothing and, crucially, does
            # not fall through to unrelated geometry.
            if _state_pb in ("FRESH_BREAK", "RETEST_BE") or _dist_pb > 1.2:
                return []
            _bdir_pb = str(_sel_pb.get("break_direction") or "").upper()
            _bside_pb = str(_sel_pb.get("break_side") or "").upper()
            if _bdir_pb not in ("UP", "DOWN"):
                _bdir_pb = "UP" if _bside_pb in ("UPPER", "HIGH", "UP") else "DOWN"
            _side_pb = "upper" if _bdir_pb == "UP" else "lower"
            _dir_pb = "LONG" if _bdir_pb == "UP" else "SHORT"
            _up_pb = next((q for q in _lines_pb if str(q.get("side") or "").upper()
                           in ("HIGH", "UPPER")), None)
            _lo_pb = next((q for q in _lines_pb if str(q.get("side") or "").upper()
                           in ("LOW", "LOWER")), None)
            _edge_pb = _up_pb if _side_pb == "upper" else _lo_pb
            if _edge_pb is None:
                return []
            _n_pb = len(_native_pb) - 1
            def _ly_pb(line, x):
                if line.get("log_fit") and line.get("log_slope") is not None \
                        and line.get("log_intercept") is not None:
                    return 10.0 ** (float(line["log_slope"]) * float(x)
                                    + float(line["log_intercept"]))
                return float(line.get("slope") or 0.0) * float(x) \
                    + float(line.get("intercept") or 0.0)
            _edge_price_pb = float(_ly_pb(_edge_pb, _n_pb))
            _atr_pb = _prebreak_atr(_native_pb)
            _height_pb = abs(float(_ly_pb(_up_pb, max(0, _n_pb - 60)))
                             - float(_ly_pb(_lo_pb, max(0, _n_pb - 60))))
            def _pts_pb(line):
                return [dict(timestamp=str(q.get("timestamp") or q.get("ts")),
                             price=float(q.get("price")))
                        for q in (line.get("points") or []) if q.get("price") is not None]
            def _geo_pb(line):
                _back = min(20, _n_pb)
                return {"ts": str(_native_pb["timestamp"].iloc[-1]),
                        "price": float(_ly_pb(line, _n_pb)),
                        "price_back": float(_ly_pb(line, _n_pb - _back)),
                        "back_bars": _back, "tf_min": 0.0,
                        "log": bool(line.get("log_fit")),
                        "a_ts": str((line.get("points") or [{}])[0].get("ts") or "")}
            return [{
                "setup": "TECHCLASSIC", "setup_name": "TECNOCLASIC", "tf": tf,
                "pattern_tf": tf, "side": _side_pb, "direction": _dir_pb,
                "break_direction": _bdir_pb,
                "pattern": _kind_pb,
                "pattern_fa": str(_sel_pb.get("name_fa") or _kind_pb),
                "edge": _edge_price_pb, "distance_atr": _dist_pb,
                "line_geo": _geo_pb(_edge_pb),
                "edge_points": _pts_pb(_edge_pb),
                "pattern_geo": {"upper": _geo_pb(_up_pb), "lower": _geo_pb(_lo_pb)},
                "upper_points": _pts_pb(_up_pb), "lower_points": _pts_pb(_lo_pb),
                "measured": {"from": _edge_price_pb,
                             "to": _edge_price_pb + (_height_pb if _dir_pb == "LONG" else -_height_pb),
                             "height": _height_pb},
                "touches": len(_pts_pb(_edge_pb)),
                "score": max(7, min(10, 6 + len(_pts_pb(_edge_pb)))),
                "atr": _atr_pb,
                "state": "BREAK_READY" if _state_pb == "AT_EDGE" else "EDGE_NEAR",
                "pattern_role": "REVERSAL" if _kind_pb.startswith("WEDGE") else "CONTINUATION",
                "pattern_id": _sel_pb.get("pid"),
                "owned_pattern": _copy_pb.deepcopy(_sel_pb),
                "note_fa": (f"قیمت هنوز در/کنار {_kind_pb} است و به ضلع "
                            f"{'بالایی' if _side_pb == 'upper' else 'پایینی'} نزدیک شده؛ "
                            "شکست هنوز تأیید نشده است."),
            }]
    except Exception as _native_pb_exc:
        print(f"TC native prebreak skipped {symbol} {tf}: {_native_pb_exc}")
    _below = _PREBREAK_TF_BELOW.get(str(tf or "").lower())
    trig = None
    if bundle is not None and _below:
        try:
            trig = bundle.get(_below)
        except Exception:
            trig = None
    if trig is None or len(trig) < 12:
        trig = df
    live = live_price
    if live is None:
        try:
            live = float(df["close"].iloc[-1])
        except Exception:
            live = None
    atr_v = _prebreak_atr(df)
    out = []
    try:
        evs = _pb(str(symbol or ""), df, trig, str(tf or ""), live_price=live,
                  ignore_cooldown=True) or []
    except Exception as exc:
        print(f"TC prebreak skipped {symbol} {tf}: {exc}")
        return []
    for ev in evs:
        if str(ev.get("state") or "").upper() not in ("EDGE_NEAR", "BREAK_READY"):
            continue
        out.append({
            "setup": "TECHCLASSIC",
            "setup_name": "TECNOCLASIC",
            "tf": tf,
            "pattern_tf": ev.get("pattern_tf") or tf,
            "side": ev.get("side"),
            "direction": ev.get("direction"),
            "pattern": ev.get("pattern"),
            "pattern_fa": ev.get("pattern_fa"),
            "edge": ev.get("line_price"),
            "distance_atr": ev.get("distance_atr"),
            "line_geo": ev.get("line_geo") or {},
            "edge_points": ev.get("edge_points") or [],
            "pattern_geo": ev.get("pattern_geo") or {},
            "render_pattern": ev.get("render_pattern") or {},
            "upper_points": ev.get("upper_points") or [],
            "lower_points": ev.get("lower_points") or [],
            "measured": ev.get("measured") or {},
            "touches": ev.get("touches"),
            "score": ev.get("structure_score"),
            "atr": atr_v,
            "state": ev.get("state"),
            "pattern_role": ev.get("pattern_role"),
            "note_fa": (f"قیمت هنوز داخل الگوست و به ضلع {'بالایی' if str(ev.get('side')) == 'upper' else 'پایینی'} "
                        f"نزدیک شده — شکست هنوز تأیید نشده."),
        })
    return out
