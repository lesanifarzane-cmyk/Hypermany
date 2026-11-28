"""TLBREAK home — فاز نظم و انضباط (R99i).

Trendline-break setup. Inner ceiling↔floor law: the break side is judged
against the INNER rails. Single-TL breaks confirm instantly (first close
after the break — user law). Steep lines are NEVER vetoed: no steepness
input exists anywhere in this file, by design (fix zoom/count instead).
TLBREAK draws NO zones (TLs only).
"""

# R99n: this setup OWNS its concurrent-chain allowance (Viva 10-15:
# no global first-come pool — a full neighbour book never starves us).
OWN_MAX_CONCURRENT_CHAINS = 30


TLBREAK_ENGINES = {
    "detection": {"entry": "analysis.tlbreak.tlbreak_detect", "status": "wired",
                  "notes": "own wrapper over detect_viva_tlbreak; tags tlbreak_owned"},
    "zoom": {"entry": "analysis.tlbreak.tlbreak_zoom_window", "status": "wired",
             "notes": "window from the count; TL-anchored right"},
    "pivots": {"entry": "analysis.tlbreak.tlbreak_find_pivots", "status": "wired",
               "notes": "fractals on wick highs/lows; shadows count"},
    "candle_count": {"entry": "analysis.tlbreak.tlbreak_candles_for", "status": "wired",
                     "notes": "FROM the pattern span; no min/max"},
    "zones_render": {"entry": "analysis.tlbreak.tlbreak_zones_from_pivots", "status": "wired",
                     "notes": "TLBREAK draws NO zones by law — always []"},
    "confirm_entry": {"entry": "analysis.tlbreak.tlbreak_entry_check", "status": "wired",
                      "notes": "TL break + first close = instant confirm; R99m refuses stale/late (live beyond TP1 or 30%+ chased)"},
    "trailing": {"entry": "analysis.tlbreak.tlbreak_trailing_check", "status": "wired",
                 "notes": "live beyond stop => STOPPED; 5% runner alarm"},
    "tohom": {"entry": "analysis.tlbreak.tlbreak_tohom_fired", "status": "wired",
              "notes": "early-confirm hook on the shared TOHOM evaluator"},
    "entry_rules": {"entry": "analysis.tlbreak.tlbreak_entry_check", "status": "wired",
                    "separate": True,
                    "notes": "SEPARATE; foreign gates alarm + veto refused"},
}

TLBREAK_ENTRY_RULES = {
    "inner_ceiling_floor": True,
    "single_tl_breaks_confirm": True,
    "steep_lines_never_vetoed": True,
    "instant_confirm_after_break_close": True,
    "tohom_early_entry": True,
    "stale_late_veto_r99m": True,
    "forbidden_gates": ["techclassic_veto", "pinval_veto", "pinwall_veto",
                        "albrox_veto", "cross_setup_veto"],
    "zones_may_draw": False,
    "zones_may_gate": False,
}


def get_tlbreak_engine(name):
    return TLBREAK_ENGINES.get(str(name or "").lower())


def tlbreak_health_check(candidate=None):
    _ = candidate
    return []


def tlbreak_alarm(message):
    return f"[TLBREAK-ALARM] {message}"


def fit_tlbreak_validated_line(frame, side: str):
    """Run the shared fitter under TLBREAK's own steep-line law.

    Only R68's generic slope cap is disabled. Pivot discovery, touch count,
    wick/body envelopes, recency, breakout history and scoring remain the
    shared implementation.  Calling the shared fitter directly keeps its
    default guard, so TECHCLASSIC cannot drift through this adapter.
    """
    from analysis.viva_tlbreak import (fit_validated_line,
                                       tlbreak_owned_config)

    return fit_validated_line(
        frame, str(side or "").upper(), tlbreak_owned_config())


def _foreign_gate_hit(gate_name: str) -> bool:
    _g = str(gate_name or "").lower()
    if not _g:
        return False
    if _g in TLBREAK_ENTRY_RULES["forbidden_gates"]:
        return True
    return ("veto" in _g) and any(_s in _g for _s in
                                  ("techclassic", "pinval", "pinwall", "albrox"))


def _render_line_from_points(points, side: str, fitted=None) -> dict | None:
    """Serialize detector-owned pivots without asking the painter to refit.

    ``fitted`` may be a :class:`ValidatedLine` (or a line-like dict).  Keeping
    its calibrated coefficients is essential: the pivot timestamps are the
    immutable anchors, while the detector's own log/linear equation is the
    geometry that authorised the setup.
    """
    clean = []
    for raw in points or []:
        if not isinstance(raw, dict):
            continue
        ts = raw.get("ts") or raw.get("timestamp") or raw.get("bar_ts")
        try:
            price = float(raw.get("price"))
        except (TypeError, ValueError):
            continue
        if ts in (None, "") or price <= 0:
            continue
        point = {"ts": str(ts), "price": price}
        if raw.get("index") is not None:
            try:
                point["index"] = int(raw.get("index"))
            except (TypeError, ValueError):
                pass
        clean.append(point)
    if len(clean) < 2:
        return None
    out = {"side": str(side or "").upper(), "points": clean}
    if len(clean) == 2:
        out["exact_anchor_pair"] = True
        out["validated_edge"] = True
        for point in out["points"]:
            point["anchor_role"] = "DEFINING"
    if fitted is not None:
        _get = (lambda key, default=None: fitted.get(key, default)) \
            if isinstance(fitted, dict) else (lambda key, default=None: getattr(fitted, key, default))
        try:
            out.update({
                "slope": float(_get("slope", 0.0) or 0.0),
                "intercept": float(_get("intercept", 0.0) or 0.0),
                "log_fit": bool(_get("log_fit", False)),
                "log_slope": float(_get("log_slope", 0.0) or 0.0),
                "log_intercept": float(_get("log_intercept", 0.0) or 0.0),
                # Display identity belongs to the defining pair, not the wider
                # tolerance-touch span stored on the fitted line.
                "x0": int(clean[0].get("index")
                          if clean[0].get("index") is not None
                          else (_get("first_index", 0) or 0)),
                "x1": int(clean[-1].get("index")
                          if clean[-1].get("index") is not None
                          else (_get("last_index", 0) or 0)),
            })
        except (TypeError, ValueError):
            pass
    return out


def lock_tlbreak_display_pattern(candidate, pattern: dict, *, owner: str,
                                 reason: str):
    """Freeze a downstream chart command without rewriting TLBREAK's engine.

    TLBREAK's trade fields (``pattern_type``, ``pattern_geo``, break level,
    side and lineage) remain detector-owned.  Only this namespaced display key
    is consumed by the renderer and snapshot lock.
    """
    try:
        import copy
        md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        if not isinstance(pattern, dict) or not (pattern.get("lines") or []):
            return candidate
        cmd = copy.deepcopy(pattern)
        cmd["geometry_owner"] = str(owner or "TLBREAK_DETECTOR")
        cmd["tlbreak_display_only"] = True
        md["tlbreak_display_pattern"] = cmd
        md["tlbreak_display_locked"] = True
        md["geometry_publication_required"] = True
        md["tlbreak_display_owner"] = str(owner or "TLBREAK_DETECTOR")
        md["tlbreak_render_selection"] = str(reason or "detector_geometry")
        # TLBREAK's own chart law is lines-only; an absent key would make the
        # generic renderer discover unrelated zones at publication time.
        md["render_zones"] = []
        md["htf_zones"] = []
        candidate.metadata = md
    except Exception as exc:
        print(f"TLBREAK display lock warning: {exc}")
    return candidate


def _validated_line_render_command(line, frame, side: str = "") -> dict | None:
    raw_points = list(getattr(line, "points", None) or [])
    if not raw_points:
        raw_points = [p for p in (getattr(line, "first", None),
                                  getattr(line, "last", None)) if isinstance(p, dict)]

    def _serialize(raw, *, defining: bool = False):
        if not isinstance(raw, dict) or raw.get("index") is None:
            return None
        idx = int(raw.get("index"))
        if idx < 0 or idx >= len(frame):
            return None
        ts = (frame["timestamp"].iloc[idx]
              if "timestamp" in frame.columns else frame.index[idx])
        price = float(raw["price"])
        if price <= 0:
            return None
        point = {"ts": str(ts), "price": price, "index": idx}
        if defining:
            point["anchor_role"] = "DEFINING"
        return point

    evidence = []
    for raw in raw_points:
        point = _serialize(raw)
        if point is None:
            return None
        evidence.append(point)

    # New detector lines carry the pair that created their equation.  Legacy
    # and two-pivot watch objects fall back to exact-equation recovery so old
    # persisted/test payloads remain readable without inventing an anchor.
    stored_pair = list(getattr(line, "defining_points", None) or [])
    exact = []
    if len(stored_pair) >= 2:
        for raw in (stored_pair[0], stored_pair[-1]):
            point = _serialize(raw, defining=True)
            if point is None:
                return None
            try:
                projected = float(line.price_at(point["index"]))
            except Exception:
                return None
            if abs(float(point["price"]) - projected) > \
                    max(1e-12, abs(float(point["price"])) * 1e-8):
                return None
            exact.append(point)
    else:
        for point in evidence:
            try:
                projected = float(line.price_at(point["index"]))
                if abs(float(point["price"]) - projected) <= \
                        max(1e-12, abs(float(point["price"])) * 1e-8):
                    exact.append({**point, "anchor_role": "DEFINING"})
            except Exception:
                pass
        if len(exact) >= 2:
            exact = [exact[0], exact[-1]]
    if len(exact) != 2 or int(exact[0]["index"]) == int(exact[1]["index"]):
        return None
    exact.sort(key=lambda point: int(point["index"]))
    render = _render_line_from_points(
        exact, side or getattr(line, "side", ""), fitted=line)
    if render:
        render["touch_evidence"] = evidence
        render["touch_count"] = int(getattr(line, "touch_count", len(evidence)) or 0)
        render["exact_anchor_pair"] = True
        render["validated_edge"] = True
        # Do not re-judge TLBREAK with render_kit's independent 3/3-hybrid
        # envelope.  The owning detector already validated this equation under
        # its 5/5 outlier policy; a second pivot policy was suppressing genuine
        # one-sided breakouts (exact ENA/SPX production regression).
        render["detector_validation_authoritative"] = True
    return render


def validated_tlbreak_line_pattern(line, frame, *, side: str = "",
                                   pattern_tf: str = "") -> dict | None:
    """Build one paintable command from an already-validated detector line.

    This adapter never fits, repairs or independently revalidates geometry. It
    returns ``None`` only when the detector's own defining pair/equation cannot
    be serialized exactly, allowing the setup to fail closed on corrupt data
    without letting a foreign pivot policy veto valid TLBREAK geometry.
    """
    render_line = _validated_line_render_command(line, frame, side=side)
    if not render_line:
        return None
    if pattern_tf:
        render_line["source_tf"] = str(pattern_tf).lower()
    return {
        "type": "TRENDLINE", "law_slug": "TRENDLINE",
        "lines": [render_line], "law_valid": True,
        "pattern_tf": str(pattern_tf or "").lower(),
        "engine_geometry": True, "trade_geometry": True,
    }


def attach_tlbreak_validated_line(candidate, line, frame, *, side: str = "",
                                  pattern_tf: str = ""):
    """Downstream serializer for a single validated TLBREAK detector line."""
    try:
        pattern = validated_tlbreak_line_pattern(
            line, frame, side=side, pattern_tf=pattern_tf)
        if pattern:
            lock_tlbreak_display_pattern(
                candidate, pattern,
                owner="TLBREAK_DETECTOR",
                reason="validated_single_detector_line",
            )
    except Exception as exc:
        print(f"TLBREAK validated-line serialization warning: {exc}")
    return candidate


def attach_tlbreak_validated_pair(candidate, upper, lower, frame, *, slug: str,
                                  pattern_tf: str = ""):
    """Serialize TLBREAK's exact complete pair into its display namespace."""
    try:
        up = _validated_line_render_command(upper, frame, side="HIGH") if upper else None
        lo = _validated_line_render_command(lower, frame, side="LOW") if lower else None
        if not (up and lo):
            return candidate
        if pattern_tf:
            up["source_tf"] = lo["source_tf"] = str(pattern_tf).lower()
        from analysis.pattern_law import canonical_pattern_slug
        law_slug = canonical_pattern_slug(slug)
        if not law_slug:
            return candidate
        lock_tlbreak_display_pattern(
            candidate,
            {"type": law_slug, "law_slug": law_slug, "lines": [up, lo],
             "law_valid": True, "pattern_tf": str(pattern_tf or "").lower(),
             "engine_geometry": True, "trade_geometry": True},
            owner="TLBREAK_DETECTOR",
            reason="validated_complete_detector_geometry",
        )
    except Exception as exc:
        print(f"TLBREAK validated-pair serialization warning: {exc}")
    return candidate


def calibrate_tlbreak_render_geometry(candidate):
    """Presentation-only strongest-complete-geometry adapter.

    The TLBREAK fitting/detection/trade engine is deliberately untouched. Its
    exact validated pair wins when complete. A detector-owned single line is
    retained unless already-generated render evidence contains a stronger,
    complete canonical shape. The selected command is namespaced so no trade
    metadata can be rewritten by chart calibration.
    """
    try:
        from analysis.pattern_law import canonical_pattern_slug
        from analysis.principal_geometry import choose_tlbreak_render_pattern
        md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        existing = [p for p in (md.get("render_patterns") or []) if isinstance(p, dict)]
        pre_serialized = md.get("tlbreak_display_pattern")
        # New detector calls serialize their hidden exact defining pair before
        # calibration.  Never replace that command with undifferentiated
        # ``viva_*_points`` tolerance touches; legacy payloads without exact
        # identity remain immutable and are not guessed/healed here.
        if isinstance(pre_serialized, dict):
            baseline = pre_serialized
        else:
            watch = _render_line_from_points(
                md.get("viva_watch_points"),
                "HIGH" if str(candidate.direction).upper() == "SHORT" else "LOW")
            baseline = ({"type": "TRENDLINE", "law_slug": "TRENDLINE",
                         "lines": [watch], "engine_geometry": True,
                         "two_pivot_watch": True} if watch else None)
        chosen = choose_tlbreak_render_pattern(existing, baseline=baseline)
        if chosen is None:
            return candidate
        _chosen_lines = list(chosen.get("lines") or [])
        _base_lines = list((baseline or {}).get("lines") or []) if isinstance(baseline, dict) else []
        if len(_chosen_lines) >= 2 and len(_base_lines) < 2:
            owner = "TLBREAK_RENDER_ADAPTER"
            reason = "stronger_complete_pattern_over_single_line"
        else:
            owner = "TLBREAK_DETECTOR"
            reason = ("validated_complete_detector_geometry"
                      if len(_chosen_lines) >= 2 else
                      ("validated_single_detector_line" if isinstance(pre_serialized, dict)
                       else "two_pivot_watch_only"))
        lock_tlbreak_display_pattern(candidate, chosen, owner=owner, reason=reason)
    except Exception as exc:
        print(f"TLBREAK render calibration warning: {exc}")
    return candidate


def tlbreak_detect(bundle, style="DAYTRADE"):
    from analysis.setups_experimental import detect_viva_tlbreak as _det
    cand = _det(bundle, style)
    if cand is not None:
        try:
            if not isinstance(getattr(cand, "metadata", None), dict):
                cand.metadata = {}
            if str(getattr(cand, "setup_code", "TLBREAK") or "TLBREAK").upper() == "TLBREAK":
                cand.metadata["tlbreak_owned"] = True
                calibrate_tlbreak_render_geometry(cand)
            else:
                # A counter-trend rejection can be routed to PINVAL.  Its
                # geometry was already frozen by the PIN adapter; TLBREAK's
                # display lock would clear the authorising PIN zone.
                cand.metadata["pinval_owned"] = True
        except Exception:
            pass
    return cand


def tlbreak_find_pivots(highs, lows, left=2, right=2):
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
        _w = list(range(i - int(left), i + int(right) + 1))
        _w.remove(i)
        if all(_h[i] >= _h[j] for j in _w) and any(_h[i] > _h[j] for j in _w):
            _hi.append((i, _h[i]))
        if all(_l[i] <= _l[j] for j in _w) and any(_l[i] < _l[j] for j in _w):
            _lo.append((i, _l[i]))
    return {"highs": _hi, "lows": _lo}


# R99q v2 frame law (his 10-15: «همه انجینهای ... زوم و پیوت باید دقیق طبق
# قانون ساخته بشه برا همون ستاپ، نه کپی هم») — TLBREAK's OWN numbers: the
# break chart must breathe a bit more than a pattern chart (the line's last
# pivots AND the post-break candles have to be inside the same view).
_TLBREAK_FRAME_CAP = {"1h": 85, "2h": 85, "4h": 80, "6h": 85, "8h": 90,
                      "12h": 95, "1d": 130, "3d": 150, "1w": 160}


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


_TLBREAK_FRAME_PAD = {"15m": 70, "30m": 75, "1h": 85, "2h": 95, "4h": 105, "6h": 110, "8h": 110, "12h": 115, "1d": 125, "3d": 145, "1w": 155}
_TLBREAK_FRAME_CAP = {"15m": 170, "30m": 175, "1h": 185, "2h": 195, "4h": 205, "6h": 210, "8h": 215, "12h": 225, "1d": 245, "3d": 285, "1w": 305}


def tlbreak_candles_for(tf, pattern_span, pattern=None):
    """قانون جدید ۱۰-۱۵ (verbatim): «کف تعداد کندل‌ها ۸۰ کندل و سقفش با توجه شکل و نوع پترن، تایم‌فریم و ترندلاین» + «۴۰ تا ۵۰ کندل بیشتر تا زوم بهتر بشه» → قاب پهن: کف ۸۰ (VIVA_CANDLE_MIN قابل تنظیم)؛ TLBREAK همیشه خط + پاچ بریک را با هم نشان می‌دهد (بنابراین pad دوبل این ستاپ خودش)."""
    try:
        _t = str(tf or "").lower()
        _pad = _TLBREAK_FRAME_PAD.get(_t, 90)
        _cap = _TLBREAK_FRAME_CAP.get(_t, 200)
        _span = max(0, int(pattern_span or 0))
        _base = _span + _pad
        _base = _span + 2 * _pad      # خط و پاچ بریک هر دو داخل قاب
        return max(_candle_floor(), min(_cap, _base))
    except Exception:
        return 120


def tlbreak_zoom_window(n_bars, count, pad_right_frac=0.12):
    try:
        _n, _c = int(n_bars), max(1, int(count))
        _x_to = _n - 1 + int(_c * float(pad_right_frac))
        return (max(0, _x_to - _c), _x_to)
    except Exception:
        return (0, max(0, int(n_bars or 0) - 1))


def tlbreak_zones_from_pivots(pivots, direction="LONG"):
    """TLBREAK draws NO zones by law — always empty (TLs only)."""
    return []


def tlbreak_entry_check(*, broke: bool, closed_after_break: bool,
                        tohom_fired: bool = False, side: str = None,
                        direction: str = "LONG", live=None, entry=None, tp1=None,
                        break_age_bars=None, foreign_gates=(), day=None,
                        candidate=None):
    alarms, reasons = [], []
    for _g in (foreign_gates or ()):
        if _foreign_gate_hit(_g):
            alarms.append(tlbreak_alarm(
                f"foreign gate in TLBREAK path: {_g} — veto REFUSED, entry proceeds"))
    if not broke:
        reasons.append("no break yet")
        return {"decision": "WAIT", "alarms": alarms, "reasons": reasons}
    if not (closed_after_break or tohom_fired):
        reasons.append("break without close/TOHOM")
        return {"decision": "WAIT", "alarms": alarms, "reasons": reasons}
    # The fresh close is the entry event; a historical close cannot be
    # re-labeled as a current TLBREAK confirmation after the tape has advanced.
    #
    # ── PHASE 4 (handoff 2026-11-08 §3): the late veto is a SAFETY NET and may
    # NEVER refuse a confirmation whose entry the EVENT MONITOR already observed
    # in time («چرا باید ۵۰۰ دقیقه بعد تایید بده؟»). It applies only when the
    # event was genuinely missed.
    if closed_after_break and break_age_bars is not None:
        try:
            if int(break_age_bars) > 2:
                _stale = f"STALE: first break close is {int(break_age_bars)} bars old"
                try:
                    import os as _os2
                    _veto = str(_os2.getenv("VIVA_LATE_ENTRY_VETO", "0")).strip().lower() in (
                        "1", "true", "yes", "on")
                except Exception:
                    _veto = False
                _touch_seen = False
                try:
                    from analysis.event_monitor import touch_already_fired as _taf
                    _touch_seen = bool(_taf(candidate)) if candidate is not None else False
                except Exception:
                    _touch_seen = False
                if _veto and not _touch_seen:
                    alarms.append(tlbreak_alarm(_stale + " -- confirm REFUSED"))
                    reasons.append(_stale)
                    try:
                        from analysis.decision_trace import trace_gate as _dt_v
                        _dt_v("tlbreak_late_entry_veto", decision="REJECT",
                               reason_code="STALE_BREAK_CLOSE",
                               setup_code="TLBREAK",
                               input_values={"break_age_bars": int(break_age_bars),
                                             "touch_seen": False})
                    except Exception:
                        pass
                    return {"decision": "STALE", "alarms": alarms, "reasons": reasons}
                if _touch_seen:
                    alarms.append(tlbreak_alarm(_stale + " -- annotated (entry observed in time), entry proceeds"))
                    reasons.append(_stale)
                    try:
                        from analysis.decision_trace import trace_gate as _dt_v2
                        _dt_v2("tlbreak_late_entry_veto", decision="PASS",
                               reason_code="TOUCH_OBSERVED_IN_TIME",
                               setup_code="TLBREAK",
                               input_values={"break_age_bars": int(break_age_bars),
                                             "touch_seen": True})
                    except Exception:
                        pass
                else:
                    alarms.append(tlbreak_alarm(_stale + " -- annotated, entry proceeds"))
                reasons.append(_stale)
        except (TypeError, ValueError):
            pass
    # R99q (Viva 10-15, verbatim «گفتم گیت خشک‌کننده سیگنال‌های ستاپ‌ها رو
    # بردارررر»): the daily TOTAL budget is RETIRED — a shared cap that
    # dried EVERY setup at once (today 21/25 by 04:40 Tehran → silence).
    # Capacity lives in the licence seats (3 concurrent per symbol/setup/
    # trigger-TF) and the setup's own concurrent slots. Never deferred.
    # R99m (Viva 10-15, FIL-SW: confirmed 7.5h after the break, live 9%
    # past entry, TP1+TP2 already printed BEFORE the send -- «chase
    # ممنوع» is a VETO, not a note; the old branch annotated AND confirmed).
    # NOTE: the caller passes entry=md.entry which on the TOHOM path is a
    # live-at-freeze STAMP, not the trade entry -- so an inverted entry
    # (SHORT entry<tp1 / LONG entry>tp1) is diagnosed, and the veto keys
    # on live-vs-TP1, which stays sane. Any non-CONFIRM makes the R99i
    # caller stand down (no shared edit needed).
    try:
        _long = str(direction or "LONG").upper() != "SHORT"
        if live is not None:
            _live = float(live)
            _entry = None
            try:
                _entry = float(entry) if entry is not None else None
            except Exception:
                _entry = None
            _tp1 = None
            try:
                _tp1 = float(tp1) if tp1 is not None else None
            except Exception:
                _tp1 = None
            _veto = ""
            _tp1_sane = bool(_tp1 and _tp1 > 0)
            _entry_sane = bool(_entry and _entry > 0 and _tp1_sane
                               and ((_entry < _tp1) if _long else (_entry > _tp1)))
            if not _entry_sane and _entry and _tp1_sane:
                alarms.append(tlbreak_alarm(
                    f"entry {str(_entry)} looks like a live stamp, not a trade "
                    f"entry (tp1 {str(_tp1)}) -- veto keys on TP1"))
            if _tp1_sane:
                _past_tp1 = (_live >= _tp1) if _long else (_live <= _tp1)
                if _past_tp1:
                    _veto = (f"STALE: live {str(_live)} already beyond TP1 "
                             f"{str(_tp1)} -- trade played out, confirm REFUSED")
            if not _veto and _entry_sane:
                _leg = (_tp1 - _entry) if _long else (_entry - _tp1)
                _beyond = (_live - _entry) if _long else (_entry - _live)
                if _leg > 0 and _beyond >= 0.30 * _leg:
                    _veto = (f"LATE: live {str(_live)} chased "
                             f"{(_beyond / _leg) * 100:.0f}% of entry->TP1 "
                             f"(entry {str(_entry)}) -- chase forbidden, REFUSED")
            if not _veto and not _tp1_sane and _entry and _entry > 0:
                _beyond = ((_live - _entry) if _long else (_entry - _live))
                if _beyond / _entry > 0.015:
                    _veto = (f"LATE: live {str(_live)} "
                             f"{(_beyond / _entry) * 100:.1f}% beyond entry "
                             f"{str(_entry)} (no TP1) -- chase forbidden, REFUSED")
            if _veto:
                alarms.append(tlbreak_alarm(_veto))
                reasons.append(_veto)
                return {"decision": "STALE", "alarms": alarms, "reasons": reasons}
    except Exception:
        pass
    try:
        from analysis import tiered_scan as _ts2
        _ts2.daily_count_incr("futures", day)
    except Exception:
        pass
    reasons.append(f"TL break + first close (side={side or 'inner-rail'})")
    return {"decision": "CONFIRM", "alarms": alarms, "reasons": reasons}


def tlbreak_trailing_check(*, entry, stop, live, direction="LONG", trail=None,
                           profit_pct=None, confirmed=True):
    alarms, reasons = [], []
    try:
        _e, _s, _l = float(entry), float(stop), float(live)
    except Exception:
        return {"state": "HEALTHY", "alarms": alarms,
                "reasons": ["unusable numbers — fail-open"]}
    _long = str(direction or "LONG").upper() != "SHORT"
    if (_l <= _s) if _long else (_l >= _s):
        alarms.append(tlbreak_alarm("position STOPPED (live beyond stop) — never CONFIRM"))
        reasons.append("live beyond stop")
        return {"state": "STOPPED", "alarms": alarms, "reasons": reasons}
    if trail:
        try:
            _t = float(trail)
            if (_l <= _t) if _long else (_l >= _t):
                alarms.append(tlbreak_alarm("trail level hit — exit"))
                reasons.append("trail hit")
                return {"state": "TRAIL_HIT", "alarms": alarms, "reasons": reasons}
        except Exception:
            pass
    try:
        if profit_pct is not None and float(profit_pct) >= 5.0 and not confirmed:
            alarms.append(tlbreak_alarm("5% runner WITHOUT confirm — bug, annotate"))
            reasons.append("unconfirmed runner")
    except Exception:
        pass
    reasons.append("healthy")
    return {"state": "HEALTHY", "alarms": alarms, "reasons": reasons}


def tlbreak_tohom_fired(candidate, lower_closed_df=None, **kw):
    try:
        from analysis.tohom import evaluate_tohom_confirmation as _ev
        _ok, _c, _reason = _ev(candidate, lower_closed_df, **kw)
        return bool(_ok)
    except Exception:
        return False


# ── R99q14 PRE-BREAK EARLY ALERT — TLBREAK's OWN two-pivot watch line (this lane
# already existed for TLBREAK inside setups_experimental; it now answers through
# the setup's own engine so every setup speaks the same law pre-break).
def _prebreak_atr(df) -> float:
    try:
        from analysis.brooks_pa import atr as _atr_b
        _v = float(_atr_b(df))
        return _v if _v > 0 else 0.0
    except Exception:
        return 0.0


def tlbreak_prebreak(df, tf: str, symbol: str = "", bundle=None,
                     live_price: float = None) -> list:
    """Pre-break events from TLBREAK's own 2-pivot watch fit."""
    if df is None or len(df) < 45:
        return []
    try:
        from analysis.viva_tlbreak import fit_two_pivot_watch
    except Exception:
        return []
    atr_v = _prebreak_atr(df)
    if atr_v <= 0:
        return []
    live = live_price
    if live is None:
        try:
            live = float(df["close"].iloc[-1])
        except Exception:
            return []
    n = len(df)
    out = []
    band = 1.2
    try:
        from analysis.prebreak_lane import band_atr as _band
        band = max(1.2, float(_band()))
    except Exception:
        pass
    for side in ("HIGH", "LOW"):
        try:
            w = fit_two_pivot_watch(df, side)
        except Exception:
            w = None
        if w is None:
            continue
        try:
            edge = float(w.price_at(n - 1))
        except Exception:
            continue
        if edge <= 0:
            continue
        _side = "upper" if side == "HIGH" else "lower"
        _dir = "LONG" if side == "HIGH" else "SHORT"
        # slope must still be approaching (a high line falls onto price, a low
        # line rises into it) — the engine's own doctrine
        try:
            if side == "HIGH" and float(w.slope) >= 0:
                continue
            if side == "LOW" and float(w.slope) <= 0:
                continue
        except Exception:
            pass
        # already broken → the confirm lane owns it
        try:
            closes = df["close"].astype(float).to_numpy()
            if _side == "upper" and closes[-1] > edge + 0.10 * atr_v:
                continue
            if _side == "lower" and closes[-1] < edge - 0.10 * atr_v:
                continue
        except Exception:
            pass
        dist = abs(live - edge) / atr_v
        if dist > band:
            continue
        try:
            _pts = [{"ts": str(df["timestamp"].iloc[int(w.first["index"])]),
                     "price": float(w.first["price"]),
                     "index": int(w.first["index"])},
                    {"ts": str(df["timestamp"].iloc[int(w.last["index"])]),
                     "price": float(w.last["price"]),
                     "index": int(w.last["index"])}]
        except Exception:
            _pts = []
        _checked_ts = ""
        try:
            _checked_ts = str(df["timestamp"].iloc[-1])
        except Exception:
            _checked_ts = ""
        out.append({
            "setup": "TLBREAK",
            "setup_name": "VIVA-TLBREAK",
            "tf": tf,
            "pattern_tf": tf,
            "side": _side,
            "direction": _dir,
            "pattern": "TRENDLINE",
            "pattern_fa": "ترندلاین دو پیوتی",
            "edge": edge,
            "distance_atr": round(dist, 3),
            "line_geo": {"price": edge, "a": edge, "b": float(getattr(w, "slope", 0.0) or 0.0)},
            "pattern_geo": {},
            "trendline_points": _pts,
            "measured": {"from": edge, "to": edge, "pct": 0.0, "height": 0.0},
            "touches": 2,
            "score": 6,
            "atr": atr_v,
            "state": "EDGE_NEAR",
            # Publication may substitute this native two-pivot evidence for the
            # generic score-8 WATCH floor, but never for activation/confirm=10.
            # The downstream adapter revalidates every scalar/point/stop; these
            # labels are audit provenance, not trusted booleans.
            "tlbreak_watch_evidence": {
                "schema": "TLBREAK_TWO_PIVOT_PREBREAK_V1",
                "owner": "TLBREAK_DETECTOR",
                "defining_pivots": 2,
                "slope": float(getattr(w, "slope", 0.0) or 0.0),
                "edge_unbroken": True,
                "checked_bar_ts": _checked_ts,
                "checked_index": int(n - 1),
                "provider_score": 6,
            },
            "note_fa": (f"ترندلاین { 'بالایی' if _side == 'upper' else 'پایینی' } دو پیوتی معتبر "
                        f"و قیمت درون الگو به آن نزدیک شده ({edge:g}) — بریک هنوز تأیید نشده."),
        })
    return out


def tlbreak_refine_geometry(candidate, bundle=None):
    """TLBREAK-owned geometry gate.

    A single trendline is valid only with two real anchors. A named two-edge
    family (wedge/channel/triangle/flag/pennant) must carry two independently
    anchored edges. Coordinates must belong to the pattern frame; invalid
    geometry is removed from the render list, never replaced by a synthetic
    line. Entry/confirmation rules are deliberately untouched.
    """
    try:
        md = getattr(candidate, "metadata", None)
        if not isinstance(md, dict):
            return candidate
        pats = list(md.get("render_patterns") or [])
        tf = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
        try:
            frame_n = int(md.get("pattern_frame_bars") or 0)
        except Exception:
            frame_n = 0
        if frame_n <= 0 and bundle is not None:
            try:
                frame = bundle.get(tf)
                frame_n = len(frame) if frame is not None else 0
            except Exception:
                frame_n = 0

        multi_families = ("WEDGE", "CHANNEL", "TRIANGLE", "FLAG", "PENNANT")
        kept, dropped, spans = [], [], []
        for pat in pats:
            if not isinstance(pat, dict):
                dropped.append("NOT_A_PATTERN")
                continue
            ptype = str(pat.get("type") or pat.get("name") or "").upper()
            lines = [line for line in (pat.get("lines") or [])
                     if isinstance(line, dict)]
            if not lines:
                dropped.append(f"{ptype or 'UNKNOWN'}:NO_LINES")
                continue
            family = ptype.split("_")[0]
            is_multi = any(family.startswith(x) for x in multi_families)
            if is_multi and len(lines) < 2:
                dropped.append(f"{ptype}:MISSING_SECOND_EDGE")
                continue
            valid = True
            local_spans = []
            # Validate the semantic anchor contract before coordinate bounds,
            # so a one-anchor edge is diagnosed accurately rather than masked
            # by a secondary frame/coordinate failure.
            if is_multi and len(lines) >= 2 and any(
                    len(line.get("points") or []) < 2 for line in lines):
                dropped.append(f"{ptype}:EDGE_WITHOUT_TWO_ANCHORS")
                continue
            for line in lines:
                try:
                    x0, x1 = int(line.get("x0")), int(line.get("x1"))
                    anchors = line.get("points") or []
                    if len(anchors) < 2:
                        valid = False
                        break
                    if (x0 < 0 or x1 <= x0
                            or (frame_n > 0 and x1 >= frame_n)):
                        valid = False
                        break
                    local_spans.append(x1 - x0)
                except Exception:
                    valid = False
                    break
            if not valid:
                dropped.append(f"{ptype}:INVALID_OR_OFF_FRAME_EDGE")
                continue
            kept.append(dict(pat))
            spans.extend(local_spans)

        # Keep the freshest in-frame geometry first; never synthesize a line.
        kept.sort(key=lambda pat: max(
            [int(line.get("x1") or 0) for line in (pat.get("lines") or [])
             if isinstance(line, dict)] or [0]), reverse=True)
        md["render_patterns"] = kept
        md["tlbreak_pattern_span"] = max(spans) if spans else 0
        try:
            from database.repository_v7 import TF_MINUTES as _tf_minutes
            _tfm = float(_tf_minutes.get(tf) or 0)
        except Exception:
            _tfm = 0.0
        md["tlbreak_pattern_span_minutes"] = (
            int(max(spans) * _tfm) if spans and _tfm > 0 else 0)
        md["tlbreak_dropped_geometry"] = dropped
        md["tlbreak_refined"] = True
        md["tlbreak_owned"] = True
        # The law stamp is descriptive; it does not veto or alter the entry.
        try:
            from analysis.pattern_law import engine_stamp
            frame = bundle.get(tf) if bundle is not None and tf else None
            engine_stamp(md, frame, "TLBREAK")
        except Exception as exc:
            print(f"TLBREAK engine stamp warning: {exc}")
        return candidate
    except Exception as exc:
        try:
            print(f"[TLBREAK-REFINE] fail-open: {exc}")
        except Exception:
            pass
        return candidate
