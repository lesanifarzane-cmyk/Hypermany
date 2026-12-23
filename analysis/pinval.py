"""PINVAL home — فاز نظم و انضباط (R99i).

The old multi-gate mess is unified HERE: pinval_detect walks the
PINVAL_DETECTORS list in order — first hit wins, the firing gate is tagged
(metadata pinval_gate), ONE voice speaks. PINVAL's OWN polarity gate may
delay its entries (that is its law); foreign gates alarm + veto refused.
PINVAL draws only the exact setup-owned zone that authorised the pin, plus an
optional native pattern strictly associated with the pin wick. Generic zones
and unrelated chart-time geometry are forbidden.
"""

# R99n: this setup OWNS its concurrent-chain allowance (Viva 10-15:
# no global first-come pool — a full neighbour book never starves us).
OWN_MAX_CONCURRENT_CHAINS = 30


PINVAL_ENGINES = {
    "detection": {"entry": "analysis.pinval.pinval_detect", "status": "wired",
                  "notes": "unified walk over PINVAL_DETECTORS; tags firing gate"},
    "zoom": {"entry": "analysis.pinval.pinval_zoom_window", "status": "wired",
             "notes": "window from the count; pin-anchored right"},
    "pivots": {"entry": "analysis.pinval.pinval_find_pivots", "status": "wired",
               "notes": "fractals on wick highs/lows; shadows count"},
    "candle_count": {"entry": "analysis.pinval.pinval_candles_for", "status": "wired",
                     "notes": "FROM the pattern span; no min/max"},
    "zones_render": {"entry": "analysis.pinval.pinval_zones_from_pivots", "status": "wired",
                     "notes": "generic pivot zones stay empty; the detector serializes its exact authorising zone"},
    "confirm_entry": {"entry": "analysis.pinval.pinval_entry_check", "status": "wired",
                      "notes": "pin close + own polarity; instant on trigger"},
    "trailing": {"entry": "analysis.pinval.pinval_trailing_check", "status": "wired",
                 "notes": "live beyond stop => STOPPED; 5% runner alarm"},
    "tohom": {"entry": "analysis.pinval.pinval_tohom_confirmation", "status": "wired",
              "notes": "setup-owned early confirmation on PINVAL's pin extreme; no foreign zone fallback"},
    "entry_rules": {"entry": "analysis.pinval.pinval_entry_check", "status": "wired",
                    "separate": True,
                    "notes": "SEPARATE; own polarity may delay, foreign veto refused"},
}

PINVAL_ENTRY_RULES = {
    "own_polarity_gate": True,
    "own_polarity_admission_guard": True,
                  # R99j (r40 09-26): this lane IS legacy PINWALL -
                  # users see it under the display name PINWALL.
                  "legacy_display_name": "PINWALL",
    "instant_confirm_after_break_close": True,
    "tohom_early_entry": True,
    "forbidden_gates": ["techclassic_veto", "tlbreak_veto", "pinwall_veto",
                        "albrox_veto", "cross_setup_veto"],
    # Generic pivot-zone drawing remains forbidden.  The detector-owned
    # authorising zone is serialized explicitly on the setup payload instead.
    "zones_may_draw": False,
    "zones_may_gate": False,
}


# PINVAL polarity admission v1 (2026-11-27 surgical replay).
# These are not score bands and not foreign trend filters.  They are two exact
# setup-owned location contracts whose resolved paper outcomes were 2W/16L
# together (15m LONG/SUPPLY_FLIP 1W/10L; 4h SHORT/AT_SUPPLY 1W/6L), with
# -45.89 percentage points of recorded PnL.  Even if every unresolved row had
# become a win, the combined cohort would still be only 11W/16L.  Neighbouring
# PINVAL polarity/TF/direction combinations are deliberately untouched.
_PINVAL_POLARITY_ADMISSION_BLOCKS = {
    ("15m", "LONG", "SUPPLY_FLIP"): "PINVAL_ADMISSION_15M_LONG_SUPPLY_FLIP",
    ("4h", "SHORT", "AT_SUPPLY"): "PINVAL_ADMISSION_4H_SHORT_AT_SUPPLY",
}


def pinval_admission_decision(trigger_tf: str, direction: str,
                              polarity_reason: str) -> dict:
    """Return PINVAL's detector-admission verdict for one polarity cohort.

    The guard is intentionally tiny and reversible.
    ``PINVAL_POLARITY_ADMISSION_GUARD=0`` disables only this v1 cohort filter; the underlying
    polarity engine and every already-persisted/public chain keep running.
    """
    import os

    enabled = str(os.getenv("PINVAL_POLARITY_ADMISSION_GUARD", "1") or "1").strip().lower() \
        not in {"0", "false", "no", "off"}
    key = (str(trigger_tf or "").lower(), str(direction or "").upper(),
           str(polarity_reason or "").upper())
    code = _PINVAL_POLARITY_ADMISSION_BLOCKS.get(key, "") if enabled else ""
    return {
        "allowed": not bool(code),
        "code": code,
        "policy": "PINVAL_POLARITY_ADMISSION_V1",
        "key": key,
        "enabled": enabled,
    }


def get_pinval_engine(name):
    return PINVAL_ENGINES.get(str(name or "").lower())


def pinval_health_check(candidate=None):
    _ = candidate
    return []


def pinval_alarm(message):
    return f"[PINVAL-ALARM] {message}"


def _foreign_gate_hit(gate_name: str) -> bool:
    _g = str(gate_name or "").lower()
    if not _g:
        return False
    if _g in PINVAL_ENTRY_RULES["forbidden_gates"]:
        return True
    return ("veto" in _g) and any(_s in _g for _s in
                                  ("techclassic", "tlbreak", "pinwall", "albrox"))


def pinval_detect(bundle, style="DAYTRADE"):
    """PINVAL detection (engine 1): unified walk — first hit wins, tagged."""
    from analysis.setups_experimental import PINVAL_DETECTORS as _gates
    for _det in (_gates or []):
        try:
            cand = _det(bundle, style)
        except Exception:
            continue
        if cand is not None:
            try:
                if not isinstance(getattr(cand, "metadata", None), dict):
                    cand.metadata = {}
                cand.metadata["pinval_owned"] = True
                cand.metadata["pinval_gate"] = getattr(_det, "__name__", "?")
            except Exception:
                pass
            return cand
    return None


def pinval_find_pivots(highs, lows, left=2, right=2):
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


# R99q v2 frame law (his 10-15 per-setup zoom law) — PINVAL's OWN numbers:
# a pin level is read against its recent taps, so the intraday window keeps
# one bar more than the pattern engines' and the higher frames cap tighter
# than TC's (pin charts are levels, not long shapes).
_PINVAL_FRAME_CAP = {"1h": 75, "2h": 70, "4h": 70, "6h": 75, "8h": 80,
                     "12h": 85, "1d": 110, "3d": 130, "1w": 140}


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


_PINVAL_FRAME_PAD = {"15m": 65, "30m": 70, "1h": 80, "2h": 90, "4h": 100, "6h": 105, "8h": 105, "12h": 110, "1d": 120, "3d": 140, "1w": 150}
_PINVAL_FRAME_CAP = {"15m": 160, "30m": 165, "1h": 175, "2h": 185, "4h": 195, "6h": 200, "8h": 205, "12h": 215, "1d": 235, "3d": 275, "1w": 295}
_PINVAL_LINE_FAMILIES = ("TRENDLINE", "CHANNEL")


def pinval_candles_for(tf, pattern_span, pattern=None):
    """قانون جدید ۱۰-۱۵ (verbatim): «کف تعداد کندل‌ها ۸۰ کندل و سقفش با توجه شکل و نوع پترن، تایم‌فریم و ترندلاین» + «۴۰ تا ۵۰ کندل بیشتر تا زوم بهتر بشه» → قاب پهن: کف ۸۰ (VIVA_CANDLE_MIN قابل تنظیم)؛ PINVAL سطح پین + لمس‌هایش را می‌خواند؛ ترندلاین/کانال قاب را پرتر می‌کند."""
    try:
        _t = str(tf or "").lower()
        _pad = _PINVAL_FRAME_PAD.get(_t, 90)
        _cap = _PINVAL_FRAME_CAP.get(_t, 200)
        _span = max(0, int(pattern_span or 0))
        _base = _span + _pad
        _fam = str(pattern or "").upper()
        if any(_k in _fam for _k in _PINVAL_LINE_FAMILIES):
            _base = _span + 2 * _pad
        return max(_candle_floor(), min(_cap, _base))
    except Exception:
        return 120


def pinval_zoom_window(n_bars, count, pad_right_frac=0.12):
    try:
        _n, _c = int(n_bars), max(1, int(count))
        _x_to = _n - 1 + int(_c * float(pad_right_frac))
        return (max(0, _x_to - _c), _x_to)
    except Exception:
        return (0, max(0, int(n_bars or 0) - 1))


def pinval_zones_from_pivots(pivots, direction="LONG"):
    """Never invent generic PINVAL zones.

    The sole drawable zone is serialized by the detector as
    ``pin_authorizing_zone``; a pivot inventory cannot substitute for it.
    """
    return []


def pinval_entry_check(*, broke: bool, closed_after_break: bool,
                       tohom_fired: bool = False, polarity_ok: bool = True,
                       direction: str = "LONG", live=None, entry=None, tp1=None,
                       foreign_gates=(), day=None):
    alarms, reasons = [], []
    for _g in (foreign_gates or ()):
        if _foreign_gate_hit(_g):
            alarms.append(pinval_alarm(
                f"foreign gate in PINVAL path: {_g} — veto REFUSED, entry proceeds"))
    if not polarity_ok:
        reasons.append("own polarity gate not aligned — waiting (allowed delay)")
        return {"decision": "WAIT", "alarms": alarms, "reasons": reasons}
    if not broke:
        reasons.append("no break yet")
        return {"decision": "WAIT", "alarms": alarms, "reasons": reasons}
    if not (closed_after_break or tohom_fired):
        reasons.append("break without close/TOHOM")
        return {"decision": "WAIT", "alarms": alarms, "reasons": reasons}
    # R99q (Viva 10-15, verbatim «گفتم گیت خشک‌کننده سیگنال‌های ستاپ‌ها رو
    # بردارررر»): the daily TOTAL budget is RETIRED — a shared cap that
    # dried EVERY setup at once (today 21/25 by 04:40 Tehran → silence).
    # Capacity lives in the licence seats (3 concurrent per symbol/setup/
    # trigger-TF) and the setup's own concurrent slots. Never deferred.
    try:
        _long = str(direction or "LONG").upper() != "SHORT"
        if live is not None and entry is not None:
            _late = (float(live) > float(entry)) if _long else (float(live) < float(entry))
            if _late:
                alarms.append(pinval_alarm("LATE confirm annotated (live beyond entry)"))
                reasons.append("late annotated")
    except Exception:
        pass
    try:
        from analysis import tiered_scan as _ts2
        _ts2.daily_count_incr("futures", day)
    except Exception:
        pass
    reasons.append("pin close + polarity confirm")
    return {"decision": "CONFIRM", "alarms": alarms, "reasons": reasons}


def pinval_trailing_check(*, entry, stop, live, direction="LONG", trail=None,
                          profit_pct=None, confirmed=True):
    alarms, reasons = [], []
    try:
        _e, _s, _l = float(entry), float(stop), float(live)
    except Exception:
        return {"state": "HEALTHY", "alarms": alarms,
                "reasons": ["unusable numbers — fail-open"]}
    _long = str(direction or "LONG").upper() != "SHORT"
    if (_l <= _s) if _long else (_l >= _s):
        alarms.append(pinval_alarm("position STOPPED (live beyond stop) — never CONFIRM"))
        reasons.append("live beyond stop")
        return {"state": "STOPPED", "alarms": alarms, "reasons": reasons}
    if trail:
        try:
            _t = float(trail)
            if (_l <= _t) if _long else (_l >= _t):
                alarms.append(pinval_alarm("trail level hit — exit"))
                reasons.append("trail hit")
                return {"state": "TRAIL_HIT", "alarms": alarms, "reasons": reasons}
        except Exception:
            pass
    try:
        if profit_pct is not None and float(profit_pct) >= 5.0 and not confirmed:
            alarms.append(pinval_alarm("5% runner WITHOUT confirm — bug, annotate"))
            reasons.append("unconfirmed runner")
    except Exception:
        pass
    reasons.append("healthy")
    return {"state": "HEALTHY", "alarms": alarms, "reasons": reasons}


def pinval_tohom_confirmation(candidate, lower_closed_df=None, **kw):
    """PINVAL-owned early confirmation, preserving the proven pin-edge law.

    Detection already proves the important authorising zone and its polarity.
    Confirmation therefore belongs to the pin's own extreme (``pin_high`` for
    LONG, ``pin_low`` for SHORT), exactly like the normal one-close path.  The
    dormant ``tohom_policy`` zone judge is intentionally not used here: it read
    ``entry_zone_*`` (the pin candle's body) rather than the detector-owned
    ``pin_authorizing_zone`` and its generic fallback was the real production
    path anyway.  Routing through this home makes ownership explicit without
    changing the successful lower-TF evidence contract.
    """
    from analysis.publication_policy import geometry_publication_decision
    from analysis.tohom import evaluate_tohom_confirmation as _evaluate

    geometry = geometry_publication_decision(candidate, stage="confirmation")
    if not geometry.allowed:
        md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
        md["last_reject_code"] = geometry.reason
        candidate.metadata = md
        return (False, candidate,
                "هندسهٔ بومی PINVAL ناقص است؛ پترن یا TRENDLINE مستقل با بیش از ۳ برخورد لازم است.")
    ok, candidate, reason = _evaluate(candidate, lower_closed_df, **kw)
    if ok:
        md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
        md["tohom_owner"] = "PINVAL"
        md["tohom_policy"] = "PINVAL_PIN_EDGE_V1"
        md["tohom_foreign_fallback"] = False
        candidate.metadata = md
    return ok, candidate, reason


def pinval_tohom_fired(candidate, lower_closed_df=None, **kw):
    """Boolean compatibility view over :func:`pinval_tohom_confirmation`."""
    try:
        ok, _candidate, _reason = pinval_tohom_confirmation(
            candidate, lower_closed_df, **kw)
        return bool(ok)
    except Exception:
        return False


# ── R99q14 PRE-BREAK EARLY ALERT — PINVAL's OWN pin lines (Viva 10-15: the first
# alert must arrive while price is still on the pattern side, before the break).
# The pin's own anatomy rules are the judge (same thresholds the PINVAL detector
# uses); the edge is the line whose close is the confirmation — the pin's HIGH
# for a LONG trigger and its LOW for a SHORT.
_PINVAL_MIN_GAP_BARS = 2


def _prebreak_atr(df) -> float:
    try:
        from analysis.brooks_pa import atr as _atr_b
        _v = float(_atr_b(df))
        return _v if _v > 0 else 0.0
    except Exception:
        return 0.0


# Recall calibration remains association-only: geometry strength/equations are
# untouched. A wick can visually interact with a thick market edge within
# 0.75 ATR, while a 0.45 ATR overlap guard still rejects remote extrapolations.
PIN_PATTERN_TOUCH_TOLERANCE_ATR = 0.75
PIN_PATTERN_OVERLAP_TOLERANCE_ATR = 0.45


def associate_pin_pattern(df, *, pin_index: int, direction: str,
                          pin_low: float, pin_high: float,
                          atr_value: float,
                          patterns=None):
    """Attach one strong native-TF shape only when the pin touches its boundary.

    This is association, not a generic decoration scan. A named pattern needs
    both calibrated 3-contact rails; a native one-rail TRENDLINE needs more
    than three contacts on the direction-consistent wick side. The relevant pin wick must
    reach the calibrated 0.75 ATR edge band. Geometry is never refit, completed,
    or weakened for appearance.
    """
    try:
        import copy
        from analysis.pattern_law import canonical_pattern_slug
        from analysis.principal_geometry import pattern_strength
        from analysis.render_kit import detect_patterns, line_y

        if df is None or len(df) < 45 or float(atr_value or 0.0) <= 0:
            return None
        pats = (detect_patterns(df, str(direction or ""), include_past_market=False)
                if patterns is None else list(patterns or []))
        relevant = []
        idx = int(pin_index)
        anchor = float(pin_low if str(direction).upper() == "LONG" else pin_high)
        atr_v = float(atr_value)
        for raw in pats:
            # PIN is a boundary-reaction setup, not a breakout setup. A strong
            # live native shape need not be in the generic ``near_break`` state
            # when the pin wick itself proves the boundary interaction.
            if not isinstance(raw, dict) or raw.get("law_valid") is False:
                continue
            raw_slug = str(raw.get("law_slug") or raw.get("type") or "").upper()
            is_trendline = raw_slug == "TRENDLINE"
            if canonical_pattern_slug(raw_slug) is None and not is_trendline:
                continue
            lines = [line for line in (raw.get("lines") or []) if isinstance(line, dict)]

            # Optional PIN geometry must be genuinely strong, not merely a
            # complete-looking 2+2 stub minted around the signal candle.  The
            # detector's defining pair stays in ``points``; additional valid
            # contacts live in ``touch_evidence``/``touch_count``.
            def _touches(line):
                try:
                    return max(int(line.get("touch_count") or 0),
                               len(line.get("touch_evidence") or []),
                               len(line.get("points") or []))
                except Exception:
                    return 0

            def _alive(line):
                """Native close-envelope proof; missing break metadata cannot bypass it."""
                try:
                    side = str(line.get("side") or "").upper()
                    if side not in {"HIGH", "LOW"}:
                        return False
                    anchor_indices = []
                    for point in (line.get("points") or []):
                        if isinstance(point, dict) and point.get("index") is not None:
                            anchor_indices.append(int(point["index"]))
                    if len(anchor_indices) < 2:
                        return False
                    start = max(anchor_indices)
                    # A serialized break that occurs *after* the immutable
                    # defining pair is authoritative. A break_x older than a
                    # later defining pivot is stale serializer metadata (the
                    # strict envelope may have repaired/re-anchored the line);
                    # in that case the close scan below re-proves life from the
                    # newer anchor instead of accepting or rejecting by label.
                    raw_break = line.get("break_x")
                    if raw_break not in (None, "") and int(raw_break) > start:
                        return False
                    if start >= idx:
                        return True
                    closes = df["close"].astype(float).reset_index(drop=True)
                    for bar in range(start + 1, min(idx, len(closes) - 1) + 1):
                        projected = float(line_y(line, bar))
                        close_at = float(closes.iloc[bar])
                        if side == "HIGH" and close_at > projected + 0.35 * atr_v:
                            return False
                        if side == "LOW" and close_at < projected - 0.35 * atr_v:
                            return False
                    return True
                except Exception:
                    return False

            if is_trendline:
                # A real one-rail trendline is valid PINWALL structure too. It
                # was previously discarded solely because this association
                # path demanded a two-edge named pattern, even when the native
                # fitter supplied 4+ contacts on the exact wick-facing side.
                # Keep only the direction-consistent boundary: support/LOW for
                # LONG, resistance/HIGH for SHORT. Never complete a second rail
                # and never accept a weak two/three-touch chart stub.
                wanted_side = "LOW" if str(direction).upper() == "LONG" else "HIGH"
                eligible = [line for line in lines
                            if str(line.get("side") or "").upper() == wanted_side
                            and len(line.get("points") or []) >= 2
                            and _touches(line) > 3
                            and _alive(line)]
                if not eligible:
                    continue
                line = max(eligible, key=_touches)
                value = float(line_y(line, idx))
                touch = abs(anchor - value)
                if touch > PIN_PATTERN_TOUCH_TOLERANCE_ATR * atr_v:
                    continue
                # The calibrated tolerance describes the thickness of the
                # market edge. The actual candle must still reach that band;
                # a remote extrapolation on the same tape is not association.
                if float(pin_high) < value - PIN_PATTERN_TOUCH_TOLERANCE_ATR * atr_v \
                        or float(pin_low) > value + PIN_PATTERN_TOUCH_TOLERANCE_ATR * atr_v:
                    continue
                candidate = copy.deepcopy(raw)
                candidate["lines"] = [copy.deepcopy(line)]
                candidate["type"] = "TRENDLINE"
                candidate["law_slug"] = "TRENDLINE"
                relevant.append((pattern_strength(candidate) - 250.0 * touch / atr_v,
                                 candidate, "SINGLE_VALIDATED_TRENDLINE",
                                 wanted_side, touch / atr_v))
                continue

            if len(lines) < 2 or any(len(line.get("points") or []) < 2 for line in lines[:2]):
                continue
            # Named patterns remain stricter: both detector-owned rails need at
            # least three contacts. A 2+2 pair is not promoted for appearance.
            if (min(_touches(lines[0]), _touches(lines[1])) < 3
                    or not _alive(lines[0]) or not _alive(lines[1])):
                continue
            vals = [float(line_y(line, idx)) for line in lines[:2]]
            lo_edge, hi_edge = min(vals), max(vals)
            touch = min(abs(anchor - val) for val in vals)
            if touch > PIN_PATTERN_TOUCH_TOLERANCE_ATR * atr_v:
                continue
            # The pin candle must interact with the shape, not merely share a
            # distant extrapolated equation on the same tape.
            if float(pin_high) < lo_edge - PIN_PATTERN_OVERLAP_TOLERANCE_ATR * atr_v \
                    or float(pin_low) > hi_edge + PIN_PATTERN_OVERLAP_TOLERANCE_ATR * atr_v:
                continue
            relevant.append((pattern_strength(raw) - 250.0 * touch / atr_v,
                             raw, "TWO_EDGE_PATTERN", "", touch / atr_v))
        if not relevant:
            return None
        _score, raw_selected, association_kind, association_side, touch_atr = max(
            relevant, key=lambda item: item[0])
        selected = copy.deepcopy(raw_selected)
        selected["geometry_owner"] = "PINVAL_NATIVE_ASSOCIATION"
        selected["pinval_owned"] = True
        selected["pin_association"] = True
        selected["pin_association_state"] = "BOUNDARY_TOUCH"
        selected["pin_association_kind"] = association_kind
        if association_side:
            selected["pin_association_side"] = association_side
        selected["pin_association_touch_atr"] = round(float(touch_atr), 6)
        selected["near_break_at_association"] = bool(selected.get("near_break"))
        selected["pin_index"] = idx
        return selected
    except Exception as exc:
        print(f"PINVAL pattern association skipped: {exc}")
        return None


def pinval_prebreak(df, tf: str, symbol: str = "", bundle=None,
                    live_price: float = None) -> list:
    """Pre-break events from PINVAL's own pin anatomy + relevant native shape."""
    if df is None or len(df) < 45:
        return []
    atr_v = _prebreak_atr(df)
    if atr_v <= 0:
        return []
    try:
        from config import get_settings
        min_range = float(getattr(get_settings(), "pinv_min_range_atr", 0.6) or 0.6)
    except Exception:
        min_range = 0.6
    live = live_price
    if live is None:
        try:
            live = float(df["close"].iloc[-1])
        except Exception:
            return []
    band = 0.85
    try:
        from analysis.prebreak_lane import band_atr as _band
        band = float(_band())
    except Exception:
        pass
    n = len(df)
    out = []
    seen_sides = set()
    for i in range(n - 1, max(0, n - 26), -1):
        if n - 1 - i < _PINVAL_MIN_GAP_BARS:
            continue
        try:
            row = df.iloc[i]
            o, h, l, c = (float(row["open"]), float(row["high"]),
                          float(row["low"]), float(row["close"]))
        except Exception:
            continue
        rng = h - l
        body = abs(c - o)
        if rng < min_range * atr_v or body <= 0:
            continue
        upper_wick = h - max(o, c)
        lower_wick = min(o, c) - l
        side = direction = None
        if lower_wick >= 0.60 * rng and body <= 0.35 * rng and c >= o:
            edge, side, direction = h, "upper", "LONG"       # reclaim of the pin high
        elif upper_wick >= 0.60 * rng and body <= 0.35 * rng and c <= o:
            edge, side, direction = l, "lower", "SHORT"
        if side is None or side in seen_sides:
            continue
        # the edge must NOT be broken yet (that is the confirm lane's moment)
        if side == "upper" and live > edge + 0.10 * atr_v:
            continue
        if side == "lower" and live < edge - 0.10 * atr_v:
            continue
        dist = abs(live - edge) / atr_v
        if dist > 2.4:
            continue
        if dist > band:
            # inside/near the pin body is also a valid watch, but only while the
            # pin's own zone still holds price (never a far-away edge)
            if not (l - 0.25 * atr_v <= live <= h + 0.25 * atr_v):
                continue
        seen_sides.add(side)
        _event = {
            "setup": "PINVAL",
            "setup_name": "PINVAL",
            "tf": tf,
            "pattern_tf": tf,
            "side": side,
            "direction": direction,
            "pattern": "PINBAR",
            "pattern_fa": "پین‌بار (خط پین)",
            "edge": edge,
            "distance_atr": round(dist, 3),
            "line_geo": {"price": edge, "a": edge, "b": 0.0, "slope": 0.0,
                         "ts": str(df["timestamp"].iloc[i]) if "timestamp" in df.columns else ""},
            "pattern_geo": {},
            "pin_high": h, "pin_low": l,
            "pin_points": [{"ts": str(df["timestamp"].iloc[i]) if "timestamp" in df.columns else "",
                            "price": edge}],
            "measured": {"from": edge, "to": edge, "pct": 0.0, "height": 0.0},
            "touches": 1,
            "score": 6,
            "atr": atr_v,
            "state": "EDGE_NEAR",
            "note_fa": ("پین‌بار تازه شکل گرفته و قیمت هنوز خط پین را با کلوز "
                        f"({edge:g}) نشکسته — تأیید فقط با کلوزِ معتبر."),
        }
        _associated = associate_pin_pattern(
            df, pin_index=i, direction=direction, pin_low=l, pin_high=h,
            atr_value=atr_v)
        if isinstance(_associated, dict):
            _event["owned_pattern"] = _associated
            _event["associated_pattern"] = str(
                _associated.get("law_slug") or _associated.get("type") or "")
            _event["pattern_id"] = str(
                _associated.get("pid") or _associated.get("pattern_id") or "")
            _event["note_fa"] += (" پترن معتبر همان تایم‌فریم که پین روی ضلع آن "
                                  "شکل گرفته نیز به‌عنوان هندسهٔ اصلی قفل شد.")
        out.append(_event)
    return out


def pinwall_prebreak(df, tf: str, symbol: str = "", bundle=None,
                     live_price: float = None) -> list:
    """Historical alias; it may only return the native PINVAL watch identity."""
    return pinval_prebreak(
        df, tf, symbol=symbol, bundle=bundle, live_price=live_price)


def attach_routed_tlbreak_pin_geometry(candidate, line, frame, *, direction: str,
                                        level: float, atr_value: float,
                                        pattern_tf: str = "") -> bool:
    """Freeze the exact TLBREAK rejection edge under PINVAL ownership.

    Counter-trend line rejections are intentionally routed into PINVAL.  The
    route changes the public setup family, so TLBREAK's display namespace is
    not consumed by the renderer.  This adapter transfers only the already
    validated edge and its detector-authorising tolerance band into PINVAL's
    own contract; it never refits a replacement line.
    """
    try:
        import copy
        from analysis.tlbreak import validated_tlbreak_line_pattern

        if int(getattr(line, "touch_count", 0) or 0) <= 3:
            return False
        side = "LOW" if str(direction or "").upper() == "LONG" else "HIGH"
        pattern = validated_tlbreak_line_pattern(
            line, frame, side=side, pattern_tf=pattern_tf)
        if not isinstance(pattern, dict):
            return False
        pattern = copy.deepcopy(pattern)
        pattern.update({
            "pinval_owned": True,
            "pin_association": True,
            "geometry_owner": "PINVAL_ROUTED_TLBREAK_REJECTION",
            "routed_from": "TLBREAK_REJECTION",
        })

        lvl = float(level)
        atr_v = float(atr_value)
        if not (lvl > 0 and atr_v > 0):
            return False
        first = int(getattr(line, "first_index", 0) or 0)
        first = max(0, min(first, len(frame) - 1))
        ts0 = (str(frame["timestamp"].iloc[first])
               if "timestamp" in frame.columns else str(frame.index[first]))
        long_side = str(direction or "").upper() == "LONG"
        md = candidate.metadata if isinstance(getattr(candidate, "metadata", None), dict) else {}
        md.update({
            "pinval_detected_pattern": pattern,
            "pin_authorizing_zone": {
                "kind": "TL_SUPPORT" if long_side else "TL_RESIST",
                "bottom": lvl - 0.15 * atr_v,
                "top": lvl + 0.15 * atr_v,
                "x0": first,
                "ts0": ts0,
                "tf": str(pattern_tf or "").lower(),
                "bias": "DEMAND" if long_side else "SUPPLY",
                "source": "TLBREAK_REJECTION_VALIDATED_LINE",
                "detector_side": side,
            },
            "pin_zone_kind": "TL_SUPPORT" if long_side else "TL_RESIST",
            "pin_zone_bias": "DEMAND" if long_side else "SUPPLY",
            "pin_zone_source": "TLBREAK_REJECTION_VALIDATED_LINE",
            "pin_zone_locked": True,
            "pin_setup_owned_zones": True,
        })
        candidate.metadata = md
        pinval_apply_render_contract(candidate, frame)
        owned = candidate.metadata.get("owned_pattern")
        return bool(isinstance(owned, dict) and (owned.get("lines") or []))
    except Exception as exc:
        print(f"PINVAL routed TLBREAK geometry warning: {exc}")
        return False


def pinval_apply_render_contract(candidate, frame):
    """Keep only geometry that participated in this PINVAL detection.

    The exact FVG/context/polarity zone remains useful context, but it cannot
    authorise public geometry by itself. A generic post-selection scan may
    discover an unrelated wedge/channel on the same tape; that shape did not
    mint the pin and may not appear as its explanation. Only a complete native
    pattern strictly associated with the wick, or the exact independent 4+
    touch line accepted by the detector, is retained. Higher-timeframe context
    remains prose only.
    """
    try:
        md = getattr(candidate, "metadata", None)
        if not isinstance(md, dict):
            return candidate
        import copy
        owned = md.get("pinval_detected_pattern")
        pats = [copy.deepcopy(owned)] if isinstance(owned, dict) else []
        zone = md.get("pin_authorizing_zone")
        zones = []
        if isinstance(zone, dict):
            try:
                bottom, top = float(zone.get("bottom")), float(zone.get("top"))
                bias = str(zone.get("bias") or md.get("pin_zone_bias") or "").upper()
                if top > bottom > 0 and bias in {"SUPPLY", "DEMAND"}:
                    z = copy.deepcopy(zone)
                    z.update({"bottom": bottom, "top": top, "bias": bias,
                              "setup_owned": True, "pin_authorizing": True})
                    zones = [z]
            except (TypeError, ValueError):
                zones = []
        md["render_patterns"] = pats
        md["pattern_law_all"] = list(pats)
        md["render_zones"] = zones
        md["htf_zones"] = []
        md["render_htf_pattern"] = None
        md["render_htf_tf"] = None
        md["render_line_watch"] = []
        md.pop("pattern_band", None)
        if pats:
            lines = [ln for ln in (pats[0].get("lines") or [])
                     if isinstance(ln, dict)]
            md["render_line_watch"] = [
                {"side": ln.get("side"), "slope": ln.get("slope"),
                 "intercept": ln.get("intercept"),
                 "log_fit": bool(ln.get("log_fit")),
                 "log_slope": float(ln.get("log_slope") or 0.0),
                 "log_intercept": float(ln.get("log_intercept") or 0.0),
                 "ts0": ((ln.get("points") or [{}])[0].get("ts")),
                 "p0": ((ln.get("points") or [{}])[0]),
                 "p1": ((ln.get("points") or [{}])[-1]),
                 "touch_count": int(ln.get("touch_count") or 0),
                 "touch_evidence": list(ln.get("touch_evidence") or []),
                 "touch_indices": list(ln.get("touch_indices") or []),
                 "break_x": ln.get("break_x")}
                for ln in lines
            ]
            if len(lines) == 2 and frame is not None and len(frame):
                try:
                    from analysis.render_kit import line_y, line_tangent
                    n = len(frame) - 1
                    y0, y1 = line_y(lines[0], n), line_y(lines[1], n)
                    lo, hi = ((lines[0], lines[1]) if y0 <= y1 else
                              (lines[1], lines[0]))
                    ts = str(frame["timestamp"].iloc[-1]) if "timestamp" in frame.columns else str(frame.index[-1])
                    md["pattern_band"] = {
                        "kind": str(pats[0].get("type") or ""),
                        "lo": float(min(y0, y1)), "hi": float(max(y0, y1)),
                        "slope_lo": float(line_tangent(lo, n)),
                        "slope_hi": float(line_tangent(hi, n)),
                        "ts_last": ts,
                        "tf_minutes": 0.0,
                    }
                except Exception:
                    pass
            try:
                from analysis.pattern_law import sync_labels
                sync_labels(md, pats)
            except Exception:
                pass
            # ``sync_labels`` maintains legacy display aliases, including the
            # old HTF slot.  PINVAL geometry is native-only, so clear that slot
            # again after label synchronization.
            md["render_htf_pattern"] = None
            md["render_htf_tf"] = None
        else:
            # Remove names written by the discarded generic scan.  The engine
            # stamp will add PINVAL's own ZONE_REACTION structure name.
            for key in ("law_slug", "pattern_type", "tl_pattern",
                        "pattern_label_fa", "selected_pattern_pid"):
                md.pop(key, None)
        md["pinval_render_contract"] = "SETUP_OWNED_NATIVE_V2"
        md["geometry_publication_required"] = True
        md["pin_render_contract_locked"] = True
        md["pin_zone_locked"] = True
        md["pin_setup_owned_zones"] = True
        if pats:
            try:
                from analysis.principal_geometry import lock_principal_geometry
                lock_principal_geometry(md, preferred=pats[0], owner="PINVAL_DETECTOR")
            except Exception as _lock_exc:
                print(f"PINVAL principal lock warning: {_lock_exc}")
        candidate.metadata = md
        return candidate
    except Exception:
        return candidate
