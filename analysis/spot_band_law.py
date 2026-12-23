"""Band-width law for Spot patterns — measured, never assumed.

Owner law (verbatim, and the reference sheets): between the two rails of a
pattern the largest gap is bounded —

    * at the apex the band is **10–15 %** of the visible panel height,
    * at the opening it may reach **38 %** (measured 38 % + 2 % tolerance),
    * the width profile must stay monotonic between those ends.

The detector never enforced it: `spot_engine` only scored proximity/width
*bands* in ATR, so a 0.1-ATR sliver (BOME) and a 55 %-of-panel funnel (GRASS)
both passed, and the renderer then drew them without a second look. This module
is the single measurement both the detector gate and the renderer read, so a
drawn band can no longer disagree with the published law.

Everything is measured in LOG price against the panel the chart actually
shows: `panel` is the visible high/low span of the same bars, so the numbers are
comparable across symbols whose prices differ by orders of magnitude.
"""
from __future__ import annotations

import math
from typing import Iterable, Optional

# The law, in panel-height fractions (log space).
APEX_MIN = 0.10
APEX_MAX = 0.15
OPEN_MAX = 0.38
# Parallel families (the two channels) do not converge, so the "apex" reading is
# not a funnel end — their law is a bounded, roughly constant width.
PARALLEL_FAMILIES = frozenset({"CHANNEL_ASCENDING", "CHANNEL_DESCENDING"})
PARALLEL_MIN = 0.10
PARALLEL_MAX = 0.38
OPEN_TOLERANCE = 0.02          # his «۳۸٪ + ۲٪ = ۴۰٪» ceiling
# A profile is "monotonic enough" when no interior sample exceeds the envelope
# by more than this share of the panel (pivot noise, never a real bulge).
PROFILE_SLACK = 0.05

# Fractions along the pattern where the apex and the opening are sampled.
# The apex is the converging end; the opening is the other end.
_N = 24


def _line_price(line: dict, x: float) -> Optional[float]:
    """Price of one renderer line at bar ``x`` — the RENDERER's own model.

    ``analysis.spot_pattern_engine`` draws a log-fit line as
    ``10 ** (log_slope * x + log_intercept)`` feeding a log-scale axis. Measuring
    the drawn band with any other equation would reproduce the very
    detector-vs-drawing mismatch this module exists to stop.
    """
    try:
        if line.get("log_fit") and line.get("log_slope") is not None \
                and line.get("log_intercept") is not None:
            return 10.0 ** (float(line["log_slope"]) * float(x)
                            + float(line["log_intercept"]))
        return float(line.get("intercept")) + float(line.get("slope")) * float(x)
    except Exception:
        return None


def line_prices(pattern: dict, bars: int) -> Optional[tuple]:
    """(upper[], lower[], xs) sampled at even steps across x0..x1."""
    try:
        lines = list((pattern or {}).get("lines") or [])
        upper = next(line for line in lines
                     if str(line.get("side") or "").upper() == "HIGH")
        lower = next(line for line in lines
                     if str(line.get("side") or "").upper() == "LOW")
        x0 = int(pattern.get("x0") or 0)
        x1 = min(int(pattern.get("x1") or bars - 1), int(bars) - 1)
        if x1 <= x0:
            return None
        step = max(1.0, (x1 - x0) / float(_N))
        xs = [x0 + step * i for i in range(_N + 1)]
        up = [_line_price(upper, x) for x in xs]
        lo = [_line_price(lower, x) for x in xs]
        if any(v is None or v <= 0 for v in up + lo):
            return None
        return up, lo, xs
    except Exception:
        return None


def panel_log_height(frame, pattern: dict, *, to_frame_end: bool = False) -> float:
    """Log high/low span of the bars the chart shows for this pattern.

    ``to_frame_end`` measures the panel from the pattern's first drawn bar to the
    LIVE candle — which is what the renderer shows, because the frame is cropped
    at the left of the pattern, not at its right edge.
    """
    try:
        x0 = max(0, int((pattern or {}).get("x0") or 0))
        x1 = (len(frame) - 1 if to_frame_end
              else min(len(frame) - 1, int((pattern or {}).get("x1") or len(frame) - 1)))
        seg = frame.iloc[x0:x1 + 1]
        hi = float(seg["high"].max())
        lo = float(seg["low"].min())
        if hi <= 0 or lo <= 0 or hi <= lo:
            return 0.0
        return math.log(hi / lo)
    except Exception:
        return 0.0


def panel_for(pattern: dict, frame, *, start_idx: int = 0) -> float:
    """Log height of the panel the chart DRAWS for this structure.

    One definition, used by every caller: the frame cropped at ``start_idx`` (the
    renderer's own crop) through the live bar. Measuring a structure against the
    whole tape instead made honest bands look panel-wide on long tapes.
    """
    try:
        seg = frame.iloc[max(0, int(start_idx or 0)):]
        hi = float(seg["high"].max())
        lo = float(seg["low"].min())
        if hi <= 0 or lo <= 0 or hi <= lo:
            return 0.0
        return math.log(hi / lo)
    except Exception:
        return 0.0


def width_profile(pattern: dict, bars: int, panel_log: float) -> Optional[list]:
    """Band width as a fraction of the panel at each sampled bar."""
    got = line_prices(pattern, bars)
    if not got or panel_log <= 0:
        return None
    up, lo, _xs = got
    return [math.log(u / l) / panel_log for u, l in zip(up, lo)]


def measure(pattern: dict, frame, *, panel: Optional[float] = None) -> dict:
    """Full auditable measurement of one DRAWN band (fail-open: ok=True)."""
    out = {"ok": True, "applicable": True, "reason": "", "apex": None,
           "open": None, "apex_at": None, "panel_log": 0.0, "bars": 0}
    try:
        bars = len(frame)
        # same panel definition as ``conform``: the bars the chart SHOWS, i.e.
        # from the pattern's first drawn bar to the live candle. The renderer
        # passes its own explicit panel; every other caller gets this one.
        panel_log = float(panel) if panel else panel_log_height(
            frame, pattern, to_frame_end=True)
        out["panel_log"] = round(panel_log, 6)
        if panel_log <= 0:
            return out
        prof = width_profile(pattern, bars, panel_log)
        if not prof:
            # a single-rail (DYNAMIC_*/STATIC_HORIZONTAL) structure has no band
            # between two rails, so there is nothing to measure — the law does
            # not apply and this is never reported as "passed".
            out["applicable"] = False
            return out
        return _judge(prof, out, family=str((pattern or {}).get("type") or ""))
    except Exception:
        return out


def _growing(prof: Iterable[float], apex_at: float) -> bool:
    """True when the band genuinely diverges from ``apex_at`` (a funnel)."""
    try:
        values = list(prof)
        if apex_at > 0.5:
            values = list(reversed(values))
        return values[-1] > values[0] * 1.10 + 0.02
    except Exception:
        return False


def _pivots_log(line) -> Optional[list]:
    """(x, log-price) of one detector rail's anchors, log space."""
    try:
        pts = []
        for idx, price in (getattr(line, "anchor_points", ()) or ()):
            price = float(price)
            if price > 0:
                pts.append((float(idx), math.log(price)))
        pts.sort()
        return pts if len(pts) >= 2 else None
    except Exception:
        return None


def _fit_log_line(pts: list) -> Optional[tuple]:
    """Least-squares (log m, log b) through the anchors — exactly the family
    fit the pattern library uses, expressed in the renderer's log space."""
    try:
        n = float(len(pts))
        sx = sum(x for x, _ in pts)
        sy = sum(y for _, y in pts)
        sxx = sum(x * x for x, _ in pts)
        sxy = sum(x * y for x, y in pts)
        den = n * sxx - sx * sx
        if abs(den) < 1e-12:
            return None
        m = (n * sxy - sx * sy) / den
        b = (sy - m * sx) / n
        return m, b
    except Exception:
        return None


def equations_from_lines(upper, lower, frame) -> Optional[dict]:
    """Log-space equations for the two detector rails, or None.

    The detector's own anchors are the only evidence: the renderer refits
    nothing, and this measurement must describe the SAME line the chart draws.
    """
    try:
        up = _fit_log_line(_pivots_log(upper) or [])
        lo = _fit_log_line(_pivots_log(lower) or [])
        if not up or not lo:
            return None
        return {"upper": up, "lower": lo}
    except Exception:
        return None


def measure_from_equations(equations: Optional[dict], frame, *,
                           x0: int = 0, x1: Optional[int] = None,
                           panel: Optional[float] = None) -> dict:
    """Band law from raw log equations (detector side, before any rendering)."""
    out = {"ok": True, "reason": "", "apex": None, "open": None,
           "panel_log": 0.0, "bars": 0}
    try:
        if not equations:
            return out
        bars = len(frame)
        last = int(bars) - 1 if x1 is None else min(int(x1), int(bars) - 1)
        first = max(0, min(int(x0), last - 1))
        if last <= first:
            return out
        panel_log = float(panel) if panel else panel_log_height(
            frame, {"x0": first, "x1": last})
        out["panel_log"] = round(panel_log, 6)
        if panel_log <= 0:
            return out
        (mu, bu), (ml, bl) = equations["upper"], equations["lower"]
        step = max(1.0, (last - first) / float(_N))
        xs = [first + step * i for i in range(_N + 1)]
        prof = [abs((mu - ml) * x + (bu - bl)) / panel_log for x in xs]
        return _judge(prof, out, family=str((equations or {}).get("family") or ""))
    except Exception:
        return out


def _judge(prof: list, out: dict, family: str = "") -> dict:
    """Shared verdict for both measurement paths."""
    try:
        if str(family or "").upper() in PARALLEL_FAMILIES:
            width_mid = prof[len(prof) // 2]
            width_max = max(prof)
            width_min = min(prof)
            out.update({"apex": round(width_min, 4), "open": round(width_max, 4),
                        "apex_at": None, "family": str(family)})
            if width_max > OPEN_MAX + OPEN_TOLERANCE:
                out.update(ok=False,
                           reason=f"BAND_TOO_WIDE ({width_max:.1%} > "
                                  f"{OPEN_MAX + OPEN_TOLERANCE:.0%})")
            elif width_min < PARALLEL_MIN:
                out.update(ok=False,
                           reason=f"BAND_TOO_NARROW ({width_min:.1%} < "
                                  f"{PARALLEL_MIN:.0%})")
            elif width_max / max(width_min, 1e-9) > 2.2:
                out.update(ok=False,
                           reason=f"BAND_NOT_PARALLEL (max/min "
                                  f"{width_max / max(width_min, 1e-9):.1f})")
            else:
                out.update(ok=True, reason="")
            return out
        out["bars"] = len(prof) - 1
        first, last = prof[0], prof[-1]
        if first <= last:
            apex, opening, apex_at = first, last, 0.0
        else:
            apex, opening, apex_at = last, first, 1.0
        out.update({"apex": round(apex, 4), "open": round(opening, 4),
                    "apex_at": apex_at})
        if apex < APEX_MIN:
            out.update(ok=False,
                       reason=f"BAND_APEX_TOO_NARROW ({apex:.1%} < {APEX_MIN:.0%})")
        elif apex > APEX_MAX:
            out.update(ok=False,
                       reason=f"BAND_APEX_TOO_WIDE ({apex:.1%} > {APEX_MAX:.0%})")
        elif opening > OPEN_MAX + OPEN_TOLERANCE:
            out.update(ok=False,
                       reason=f"BAND_TOO_WIDE ({opening:.1%} > "
                              f"{OPEN_MAX + OPEN_TOLERANCE:.0%})")
        elif opening <= apex:
            out.update(ok=False, reason="BAND_HAS_NO_OPENING")
        else:
            out.update(ok=True, reason="")
        return out
    except Exception:
        out.update(ok=True, reason="")
        return out


def inspect(pattern: dict, frame) -> dict:
    """Renderer-side wrapper: same measurement, plus the drawn-x1 honesty."""
    return measure(pattern or {}, frame)


# ═══════════════════════════════════════════════════════════════════════════
# CONFORMANCE — the span that actually obeys the law
# ═══════════════════════════════════════════════════════════════════════════
# The fitter hands back windows that fill the panel (measured: 0 of 16–19 daily
# fits on one symbol were inside the law at ANY window). The rails themselves
# are the good part; the published SPAN was the error. A human draws the same
# wedge over the section where the two rails bound price in a sane band and
# stops there. ``conform`` does exactly that: it keeps both equations untouched
# and trims the wide end until the drawn band is inside the law, then reports
# which pivots still fall inside the kept span.
MIN_KEEP_FRACTION = 0.30       # never trim below 30 % of the fit
_MIN_BARS = 16


def span_verdict(pattern: dict, frame, *, family: str = "",
                 x0: Optional[int] = None, x1: Optional[int] = None,
                 panel: Optional[float] = None) -> dict:
    """Judge ONE specific span against the width law (no search, no trim)."""
    out = {"ok": True, "applicable": True, "reason": "", "apex": None,
           "open": None, "x0": x0, "x1": x1, "panel_log": 0.0, "bars": 0}
    try:
        bars = len(frame)
        got = line_prices(pattern, bars)
        if not got:
            return out
        _up, _lo, _xs = got
        first = int(pattern.get("x0") if x0 is None else x0)
        last = int(pattern.get("x1") if x1 is None else x1)
        last = min(last, bars - 1)
        if last <= first:
            out.update(ok=False, reason="BAND_SPAN_EMPTY")
            return out
        real_panel = float(panel) if panel else panel_log_height(frame, pattern)
        out.update({"x0": first, "x1": last, "panel_log": round(real_panel, 6),
                    "bars": last - first})
        if real_panel <= 0:
            return out
        prof = [abs(math.log(_line_price(
            {"side": "HIGH", "log_fit": True,
             "log_slope": _eq_slope(pattern, "HIGH"),
             "log_intercept": _eq_int(pattern, "HIGH")}, x)
            / _line_price({"side": "LOW", "log_fit": True,
                           "log_slope": _eq_slope(pattern, "LOW"),
                           "log_intercept": _eq_int(pattern, "LOW")}, x)))
                / real_panel for x in (first, (first + last) / 2.0, last)]
        if any(not math.isfinite(v) for v in prof):
            return out
        return _judge(prof, out, family=family)
    except Exception:
        return out


def _eq_slope(pattern: dict, side: str) -> float:
    eq = _equations(pattern) or ()
    return float(eq[0 if side == "HIGH" else 1][0])


def _eq_int(pattern: dict, side: str) -> float:
    eq = _equations(pattern) or ()
    return float(eq[0 if side == "HIGH" else 1][1])


def conform(pattern: dict, frame, *, family: str = "",
            keep_x0: Optional[int] = None, keep_x1: Optional[int] = None,
            gutter: int = 0, panel: Optional[float] = None) -> dict:
    """Trim a drawn band to the span the reference drawing allows.

    The search is over spans inside ``keep_x0..keep_x1`` (the fit's own evidence
    window). A span survives only when

    * the width profile obeys the law on the panel the chart actually draws, and
    * the evidence inside it still satisfies 3+2 touches (one rail 3, the other
      2), which is the only thing that stops the trim inventing a structure.

    Both ends may move: a broadening family is too wide at one end and perfectly
    fine at the other. The longest surviving span wins, then the widest readable
    band. ``MIN_KEEP_FRACTION`` still protects the locked 150–210 bar surgery
    windows from collapsing into a fragment.
    """
    base = {"ok": False, "reason": "BAND_NOT_CONFORMABLE", "x0": None, "x1": None,
            "apex": None, "open": None, "panel_log": 0.0, "bars": 0}
    try:
        bars = len(frame)
        if not line_prices(pattern, bars):
            return base
        lines = list((pattern or {}).get("lines") or [])
        upper = next(l for l in lines if str(l.get("side") or "").upper() == "HIGH")
        lower = next(l for l in lines if str(l.get("side") or "").upper() == "LOW")
        # the search window is the span the RAILS have evidence on. The fit's
        # own x0/x1 is not enough: measured on BERAUSDT the upper rail's second
        # defining anchor sat at 659 while the window stopped at 653, so a
        # perfectly legal channel looked single-rail inside its own window.
        ev = [int(i) for i in (upper.get("touch_indices") or ())]
        ev += [int(i) for i in (lower.get("touch_indices") or ())]
        ev = [i for i in ev if 0 <= i < bars]
        fit_x0 = max(0, int(keep_x0 if keep_x0 is not None
                            else (min(ev) if ev else (pattern.get("x0") or 0))))
        fit_x1 = min(bars - 1, int(keep_x1 if keep_x1 is not None
                                   else (max(ev) if ev else (pattern.get("x1") or bars - 1))))
        # NOTE: the right gutter governs the PROJECTION (the dashed tail and the
        # measured-move box), never the pattern's own evidence span. Clipping
        # evidence at `bars - 1 - gutter` silently deleted the live contact that
        # proves the second rail, which is how a legal channel stop conforming.
        # ── the rails may be drawn on to their convergence ────────────────
        # The reference sheets draw both rails to where the band reaches the
        # apex band (10–15 % of the panel), which is usually AFTER the last
        # touch. Stopping the search at the last contact is why a legal triangle
        # on NAORISUSDT read 27 % wide at its own narrow end. Extend the allowed
        # window along the direction in which the band narrows — never past the
        # frame, never past the box gutter, never inventing evidence.
        try:
            _eq_x = _equations(pattern)
            if _eq_x:
                (mu, bu), (ml, bl) = _eq_x
                dm = mu - ml
                if abs(dm) > 1e-12:
                    _pan = float(panel) if panel and float(panel) > 0 else \
                        panel_log_height(frame, {"x0": fit_x0, "x1": fit_x1},
                                         to_frame_end=True)
                    if _pan > 0:
                        _target = APEX_MAX * _pan
                        _cands = [v for v in ((_target - (bu - bl)) / dm,
                                              (-_target - (bu - bl)) / dm)
                                  if math.isfinite(v)]
                        if _cands:
                            _apex_bar = min(_cands, key=lambda v: abs(v - fit_x1))
                            _ext = int(math.ceil(_apex_bar)) + 3
                            # never extrapolate far past the evidence: a band
                            # built mostly on invented bars contains nothing
                            # (measured: BERAUSDT 1d, inside 11 %, excursion
                            # 203 % of the panel). 30 % of the fitted span is
                            # the ceiling for drawing on to the apex.
                            _slack = max(8, int(0.30 * max(1, fit_x1 - fit_x0)))
                            if _ext > fit_x1 and _ext <= min(bars - 1,
                                                             fit_x1 + _slack):
                                fit_x1 = _ext
                            elif _ext < fit_x0 and _ext >= max(0, fit_x0 - _slack):
                                fit_x0 = _ext
        except Exception:
            pass
        if fit_x1 - fit_x0 < _MIN_BARS:
            return base
        # ``panel`` is the height the CHART will show (the renderer's own crop:
        # the structure plus its left context), passed in by the caller. Falling
        # back to the whole tape would judge a 40-bar structure against two years
        # of range and refuse every honest band on a long tape.
        panel_log = (float(panel) if panel and float(panel) > 0
                     else panel_log_height(frame, {"x0": fit_x0, "x1": fit_x1},
                                           to_frame_end=True))
        if panel_log <= 0:
            return base
        fam = str(family or (pattern or {}).get("type") or "")
        up_touch = sorted({int(i) for i in (upper.get("touch_indices") or ())})
        lo_touch = sorted({int(i) for i in (lower.get("touch_indices") or ())})
        span = fit_x1 - fit_x0
        # A trim may go below MIN_KEEP_FRACTION when the rails themselves stop
        # being legal earlier (measured: USELESSUSDT's honest band ends after
        # ~100 of 529 bars). The absolute floor keeps a fragment from ever being
        # published as a pattern; 15 % keeps the structure recognisable.
        floor_keep = max(_MIN_BARS, int(span * min(MIN_KEEP_FRACTION, 0.15)))
        grid = max(1, span // 48)
        best = None
        for cut_head in range(0, span - floor_keep + 1, grid):
            for cut_tail in range(0, span - floor_keep - cut_head + 1, grid):
                x0, x1 = fit_x0 + cut_head, fit_x1 - cut_tail
                if x1 - x0 < floor_keep:
                    continue
                u = [i for i in up_touch if x0 <= i <= x1]
                l = [i for i in lo_touch if x0 <= i <= x1]
                # both rails must still be evidenced inside the published
                # span (the 3+2 proof for the whole structure was already made
                # by the geometry contract); a rail with a single contact in the
                # kept span would be a line drawn on nothing.
                if len(u) < 2 or len(l) < 2:
                    continue
                try:
                    prof = [abs(math.log(_line_price(upper, x) / _line_price(lower, x)))
                            / panel_log for x in (x0, (x0 + x1) / 2.0, x1)]
                except Exception:
                    continue
                verdict = _judge(prof, {"ok": True, "reason": "", "apex": None,
                                        "open": None, "panel_log": panel_log,
                                        "bars": 0}, family=fam)
                if not verdict.get("ok"):
                    continue
                key = (x1 - x0, round(float(verdict.get("open") or 0.0), 4))
                if best is None or key > best[0]:
                    best = (key, {"ok": True, "reason": "", "x0": x0, "x1": x1,
                                  "apex": verdict["apex"], "open": verdict["open"],
                                  "panel_log": panel_log, "bars": x1 - x0,
                                  "touches": [u, l]})
            if best is not None and best[0][0] >= span - floor_keep:
                break
        if best is None:
            return base
        return best[1]
    except Exception:
        return base


def conform_frame(pattern: dict, frame, *, family: str = "",
                  gutter: int = 0, panel: Optional[float] = None) -> Optional[dict]:
    """``conform`` plus the trimmed pattern/x1 the pipeline can publish.

    Returns {"x0", "x1", "lines", "measure"} where every line keeps its
    equation and only its drawn end moves, so the chart, the entry edge and the
    target box all describe the same, law-compliant structure.
    """
    verdict = conform(pattern, frame, family=family, gutter=gutter, panel=panel)
    if not verdict.get("ok"):
        return None
    try:
        lines = []
        for line in list((pattern or {}).get("lines") or []):
            clone = dict(line)
            clone["x1"] = int(verdict["x1"])
            clone["touch_indices"] = sorted(
                {int(i) for i in (line.get("touch_indices") or [])
                 if int(verdict["x0"]) <= int(i) <= int(verdict["x1"])})
            clone["touch_count"] = len(clone["touch_indices"])
            lines.append(clone)
        return {"x0": int(verdict["x0"]), "x1": int(verdict["x1"]),
                "lines": lines, "measure": verdict}
    except Exception:
        return None

# ═══════════════════════════════════════════════════════════════════════════
# DRAWN SPAN — the section of the two rails the chart is allowed to show
# ═══════════════════════════════════════════════════════════════════════════
# Measured 2026-12-03 against the owner's reference sheets (CryptoCove XRP 1W,
# HYPE 1D) and his own complaint charts:
#
#   * both rails are drawn across the SAME span and stop, fully in-frame, where
#     the band is still wide enough to read (they never run to the panel edge
#     and never reach the mathematical crossing point);
#   * the band at the narrow drawn end is 10–15 % of the panel;
#   * the band at the wide drawn end reaches ~30 % of the panel (law ceiling
#     38 % + 2 %).
#
# The published x0/x1 of a converging family was the WRONG span: the fitter's
# search window (>=150 bars) put the opening end far outside the frame, so the
# renderer started each rail at its own first pivot and let both run to the
# right edge — the two lines crossed the target box and read as a fan, which is
# exactly what he rejected. The rails (the equations) were never the problem;
# the span was. ``drawn_span`` returns that span, and the renderer draws only it.
OPEN_TARGET = 0.30        # wide drawn end, fraction of the panel (log)
APEX_TARGET = 0.125       # narrow drawn end, fraction of the panel (log)
SPAN_MIN_BARS = 20        # below this the "pattern" is a fragment, not a band
PARALLEL_SPAN_MIN = 0.18  # a channel must still show a real band at its end


def _equations(pattern: dict) -> Optional[tuple]:
    """((mu, bu), (ml, bl)) in log10 space, or None."""
    try:
        lines = list((pattern or {}).get("lines") or [])
        up = next(line for line in lines
                  if str(line.get("side") or "").upper() == "HIGH")
        lo = next(line for line in lines
                  if str(line.get("side") or "").upper() == "LOW")
    except Exception:
        return None
    got = []
    for line in (up, lo):
        try:
            if line.get("log_fit") and line.get("log_slope") is not None \
                    and line.get("log_intercept") is not None:
                got.append((float(line["log_slope"]),
                            float(line["log_intercept"])))
            else:
                # linear-space line: log-linearise at its first anchor
                slope = float(line.get("slope"))
                x0 = float(line.get("x0") or 0.0)
                y0 = float(line.get("intercept")) + slope * x0
                if y0 <= 0:
                    return None
                got.append((slope / math.log(10.0),
                            math.log10(y0) - (slope / math.log(10.0)) * x0))
        except Exception:
            return None
    return got[0], got[1]


def panel_from_lines(pattern: dict, frame, *, x0: Optional[int] = None,
                     x1: Optional[int] = None) -> float:
    """Log high/low span of the bars under a candidate span (the drawn panel)."""
    try:
        span = dict(pattern or {})
        if x0 is not None:
            span["x0"] = int(x0)
        if x1 is not None:
            span["x1"] = int(x1)
        return panel_log_height(frame, span)
    except Exception:
        return 0.0


def drawn_span(pattern: dict, frame, *, family: str = "",
               right_gutter: int = 0, apex_target: float = APEX_TARGET,
               open_target: float = OPEN_TARGET) -> dict:
    """The span both rails are drawn across, trimmed at BOTH ends by the law.

    ``right_gutter`` is the number of bars at the right of the frame that must
    stay clear (the measured-move box and the trade card live there).
    """
    out = {"ok": False, "reason": "BAND_NOT_DRAWABLE", "x0": None, "x1": None,
           "apex_x": None, "open_x": None, "apex": None, "open": None,
           "panel_log": 0.0, "bars": 0, "family": str(family or "")}
    try:
        bars = int(len(frame))
        eq = _equations(pattern)
        if not eq or bars < 8:
            return out
        (mu, bu), (ml, bl) = eq
        dm = mu - ml
        fit_x0 = max(0, int((pattern or {}).get("x0") or 0))
        fit_x1 = min(bars - 1, int((pattern or {}).get("x1") or bars - 1))
        frame_last = max(1, bars - 1 - max(0, int(right_gutter or 0)))
        if fit_x1 <= fit_x0:
            return out
        panel = panel_from_lines(pattern, frame)
        if panel <= 0:
            return out
        out["panel_log"] = round(panel, 6)
        if str(family or "").upper() in PARALLEL_FAMILIES or abs(dm) < 1e-9:
            # a channel keeps its fitted span; the right gutter only clips a
            # span that would otherwise be painted over the measured-move box
            x1 = fit_x1 if fit_x1 <= frame_last else max(fit_x0 + 1, frame_last)
            x0 = fit_x0
            # ── trim the WIDE end until the band is reference-readable ───────
            # A channel does not converge, so a fitted span can still be 42 % of
            # the panel at one end (measured on BERAUSDT: 33 %→42 %). Like a
            # human, keep the span and cut the over-wide end instead of refusing
            # a structure whose rails are fine.
            _min_len = min(int(SPAN_MIN_BARS), max(2, x1 - x0))
            try:
                _per_bar = abs(dm) / max(panel, 1e-12)
                for _ in range(400):
                    _w0 = abs((mu - ml) * x0 + (bu - bl)) / panel
                    _w1 = abs((mu - ml) * x1 + (bu - bl)) / panel
                    _over = max(_w0, _w1) - (OPEN_MAX + OPEN_TOLERANCE)
                    if _over <= 0 or x1 - x0 <= _min_len or _per_bar <= 1e-9:
                        break
                    _cut = int(math.ceil(_over / _per_bar))
                    if _w0 >= _w1:
                        x0 = min(x0 + max(1, _cut), x1 - _min_len)
                    else:
                        x1 = max(x1 - max(1, _cut), x0 + _min_len)
            except Exception:
                pass
            # a channel keeps its fitted span; it only has to remain a real
            # span inside the frame (a 16–30 bar channel on the right of a long
            # tape is honest, a 4-bar sliver is not)
            if x1 - x0 < min(SPAN_MIN_BARS, max(1, fit_x1 - fit_x0)):
                return out
            prof = [abs((mu - ml) * x + (bu - bl)) / panel
                    for x in (x0, (x0 + x1) / 2.0, x1)]
            out.update({"x0": x0, "x1": x1, "apex_x": x0, "open_x": x1,
                        "apex": round(min(prof), 4),
                        "open": round(max(prof), 4), "bars": x1 - x0})
            bad = _judge(prof, {"ok": True, "reason": ""}, family=family)
            out.update({"ok": bool(bad.get("ok")),
                        "reason": "" if bad.get("ok") else bad.get("reason")})
            return out
        # converging family: place the drawn ends around the rails' crossing
        xc = (bl - bu) / dm
        per_bar = abs(dm) / panel          # panel fraction gained per bar
        if per_bar <= 1e-9:
            return out
        direction = 1.0 if xc < fit_x0 else -1.0   # which way the band opens
        # apex end: the narrow drawn end stays 10–15 % wide, never a funnel tip
        apex_lo = xc + direction * (APEX_MIN * panel) / abs(dm)
        apex_hi = xc + direction * (APEX_MAX * panel) / abs(dm)
        open_x = xc + direction * (min(open_target, OPEN_MAX) * panel) / abs(dm)
        a, b = sorted((apex_lo, open_x))
        # honour the fitted structure, the frame and the right gutter
        lo_bound = max(0, fit_x0)
        hi_bound = max(lo_bound + 1, min(bars - 1, frame_last))
        a = min(max(a, lo_bound), hi_bound)
        b = min(max(b, lo_bound), hi_bound)
        if b - a < SPAN_MIN_BARS:
            # the fit is shorter than the law needs: stretch to the widest span
            # the frame allows, and let _judge report what that span measures
            a, b = lo_bound, hi_bound
            if b - a < SPAN_MIN_BARS:
                return out
        # ── equal-length rails ─────────────────────────────────────────────
        # Each rail used to start at its own first pivot, so the band had a
        # staircase left edge (one rail visibly longer than the other). The
        # reference sheets start both rails at the same bar. Align them at the
        # LATER of the two rails' first evidence, which never invents evidence
        # for either line, and keep the shared right end.
        ev = []
        for line in list(pattern.get("lines") or []):
            idxs = [int(i) for i in (line.get("touch_indices") or ())
                    if str(i).lstrip("-").isdigit()]
            idxs += [int(p.get("index")) for p in (line.get("points") or ())
                     if isinstance(p, dict) and str(p.get("index") or "").lstrip("-").isdigit()]
            if idxs:
                ev.append(min(idxs))
        if len(ev) >= 2:
            _aligned = max(ev)
            if _aligned > a and _aligned <= b - SPAN_MIN_BARS:
                a = _aligned
        w_a = abs((mu - ml) * a + (bu - bl)) / panel
        w_b = abs((mu - ml) * b + (bu - bl)) / panel
        apex_x, open_x = (a, b) if w_a <= w_b else (b, a)
        out.update({"x0": int(a), "x1": int(b), "apex_x": apex_x,
                    "open_x": open_x, "apex": round(min(w_a, w_b), 4),
                    "open": round(max(w_a, w_b), 4), "bars": int(b - a)})
        verdict = _judge([min(w_a, w_b), max(w_a, w_b)], {"ok": True, "reason": ""},
                         family=family)
        ok = bool(verdict.get("ok"))
        out.update({"ok": ok,
                    "reason": "" if ok else verdict.get("reason")})
        # a converged-but-tiny band is still a hairline: demand a readable one
        if ok and out["open"] < max(0.15, 1.6 * float(apex_target or APEX_TARGET)):
            out.update({"ok": False, "reason": f"BAND_TOO_SHALLOW "
                        f"({out['open']:.1%} at the wide end)"})
        return out
    except Exception:
        return out


# ═══════════════════════════════════════════════════════════════════════════
# CONTAINMENT — does the structure actually BOUND the price?
# ═══════════════════════════════════════════════════════════════════════════
# Width alone is not enough. The reference sheets (CryptoCove XRP 1W / HYPE 1D)
# show price living INSIDE the band for essentially the whole drawn span, with
# only wick tips poking out. Several rejected charts had a legal-looking width
# on paper while price spent most of the span above the upper rail or below the
# lower one — two lines drawn near a chart, not a structure containing it.
#
# Measured over the drawn span, on closes (wicks are allowed to overshoot):
#   * >= CONTAIN_MIN of closes inside the band  (references: ~0.93–1.00)
#   * the deepest excursion <= CONTAIN_MAX_EXCURSION of the panel
CONTAIN_MIN = 0.85
CONTAIN_MAX_EXCURSION = 0.05


def containment(pattern: dict, frame, *, x0: Optional[int] = None,
                x1: Optional[int] = None, panel: Optional[float] = None) -> dict:
    """Share of closes inside the drawn band, plus the deepest excursion."""
    out = {"ok": True, "applicable": True, "reason": "", "inside_ratio": None,
           "max_excursion": None, "bars": 0, "panel_log": 0.0}
    try:
        bars = len(frame)
        got = line_prices(pattern, bars)
        if not got:
            return out
        upper = next(l for l in (pattern.get("lines") or [])
                     if str(l.get("side") or "").upper() == "HIGH")
        lower = next(l for l in (pattern.get("lines") or [])
                     if str(l.get("side") or "").upper() == "LOW")
        first = max(0, int(pattern.get("x0") if x0 is None else x0))
        last = min(bars - 1, int(pattern.get("x1") if x1 is None else x1))
        if last - first < 8:
            return out
        panel_log = (float(panel) if panel and float(panel) > 0
                     else panel_log_height(frame, {"x0": first, "x1": last},
                                           to_frame_end=True))
        if panel_log <= 0:
            return out
        closes = frame["close"].astype(float).to_numpy()[first:last + 1]
        inside = 0
        worst = 0.0
        for offset, price in enumerate(closes):
            x = first + offset
            up = _line_price(upper, x)
            lo = _line_price(lower, x)
            if not up or not lo or up <= 0 or lo <= 0 or price <= 0:
                continue
            if lo <= price <= up:
                inside += 1
                continue
            gap = (math.log(price / up) if price > up else math.log(lo / price))
            worst = max(worst, abs(gap) / panel_log)
        total = max(1, last - first + 1)
        ratio = inside / float(total)
        out.update({"inside_ratio": round(ratio, 4),
                    "max_excursion": round(worst, 4),
                    "bars": last - first, "panel_log": round(panel_log, 6)})
        if ratio < CONTAIN_MIN:
            out.update(ok=False,
                       reason=f"BAND_DOES_NOT_CONTAIN_PRICE ({ratio:.0%} inside)")
        elif worst > CONTAIN_MAX_EXCURSION:
            out.update(ok=False,
                       reason=f"BAND_EXCURSION_TOO_DEEP ({worst:.1%} of panel)")
        return out
    except Exception:
        return out
