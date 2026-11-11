"""Surgical patch: per-setup / per-brand pattern selection (2026-11-07).

Scope is intentionally narrow — only the defect sites named in the
2026-11-07 audit (F01 shared funnel, F02 fabricated spot fallback) plus the
uniform-stroke law.  Nothing else is refactored.

    python tools/patch_per_setup_2026_11_07.py
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
applied: list[str] = []


def patch(rel: str, old: str, new: str, tag: str, count: int = 1) -> None:
    p = ROOT / rel
    s = p.read_text(encoding="utf-8")
    if new in s:
        applied.append(f"{tag}: already applied ({rel})")
        return
    n = s.count(old)
    if n != count:
        raise SystemExit(f"{tag}: anchor found {n}x (expected {count}) in {rel}")
    p.write_text(s.replace(old, new, count), encoding="utf-8")
    applied.append(f"{tag}: ok ({rel})")


# ── 1. render_kit: per-setup selection of the DETECTOR's own candidates ─────
OLD_RK = '''    md["render_patterns"] = pats
'''
NEW_RK = '''    # ── 2026-11-07 PER-SETUP SELECTION (audit F01) ─────────────────────────
    # Until today every setup painted the same shared funnel: one
    # detect_patterns() call, one ranking, so PINVAL/TLBREAK/TECHCLASSIC/
    # ALBROX produced identical geometry for the same symbol+TF.  Here the
    # DETECTOR's own candidates are gated and ranked with the setup's own
    # profile (analysis/pattern_selection_v2).  Rules kept:
    #   * never re-fit — geometry and coordinates stay the detector's;
    #   * no candidate surviving => the previous list is kept (a chart is
    #     never emptied by this law);
    #   * line-less candidates (RANGE bands) pass through untouched, they are
    #     structure, not edges;
    #   * the chosen bars are published in md["setup_sel"] for the zoom step.
    try:
        from analysis.pattern_selection_v2 import (
            rank_candidates as _rank07, choose_window as _win07)
        _code07 = str(getattr(candidate, "setup_code", "") or "").upper()
        if _code07 in ("TECHCLASSIC", "TLBREAK", "ALBROX", "PINVAL"):
            _slice07 = trigger_df.tail(_rw64).reset_index(drop=True)
            _live07 = len(_slice07) - 1
            _px07 = float(_slice07["close"].iloc[-1])
            _atr07 = float((_slice07["high"] - _slice07["low"]).tail(14).mean() or 0.0)
            _rows07 = _rank07(pats, setup_code=_code07, live_index=_live07,
                              live_price=_px07, atr=_atr07)
            if _rows07:
                _keep07 = [r["candidate"] for r in _rows07][:2]
                for _p07 in pats:
                    if isinstance(_p07, dict) and not (_p07.get("lines") or []) \\
                            and _p07 not in _keep07:
                        _keep07.append(_p07)
                pats = _keep07
                _winplan07 = _win07(_rows07[0]["candidate"],
                                    available_bars=len(trigger_df),
                                    live_index=_live07, setup_code=_code07)
                md["setup_sel"] = {
                    "setup": _code07,
                    "patterns": [str(r["candidate"].get("type") or "") for r in _rows07[:2]],
                    "scores": [round(float(r["score"]), 4) for r in _rows07[:2]],
                    "nearest_atr": [round(float(r["nearest_distance_atr"]), 3) for r in _rows07[:2]],
                    "bars": int(_winplan07["bars"]),
                    "window_profile": [_winplan07["profile_min"], _winplan07["profile_max"]],
                    "geometry_span": int(_winplan07["geometry_span"]),
                    "rejected": max(0, len(pats) - len(_rows07[:2])),
                }
            else:
                md["setup_sel"] = {"setup": _code07, "patterns": [], "bars": None,
                                   "rejected": len(pats), "kept_previous": True}
    except Exception as _sel07e:
        print(f"per-setup selection skipped: {_sel07e}")
    md["render_patterns"] = pats
'''
patch("analysis/render_kit.py", OLD_RK, NEW_RK, "R01 render_kit per-setup selection")

# ── 2. engine_perp: per-brand ranking instead of one shared argmax ──────────
OLD_EP = '''    two = vg.fit_patterns(df, lookback=lookback)
    piv = vg.detect_pivot_patterns(df, lookback=lookback)
    allp = sorted(two + piv, key=lambda r: -r.score)
    if not allp:
        return None
    res = allp[0]
'''
NEW_EP = '''    two = vg.fit_patterns(df, lookback=lookback)
    piv = vg.detect_pivot_patterns(df, lookback=lookback)
    allp = sorted(two + piv, key=lambda r: -r.score)
    if not allp:
        return None
    # ── 2026-11-07 PER-BRAND SELECTION (audit F01) ─────────────────────────
    # `allp[0]` was the highest score of ONE shared detector, so all four
    # brands traded the same shape on the same frame. The winner is now chosen
    # with the brand's own profile; if the profile rejects every candidate the
    # detector's own ranking stands (never an empty/synthetic geometry).
    res = _brand_pick(df, allp, brand) or allp[0]
'''
patch("analysis/engine_perp.py", OLD_EP, NEW_EP, "R02 engine_perp per-brand pick")

OLD_EP2 = '''def analyze(df: pd.DataFrame, tf: str, brand: str = "PINVAL",
'''
NEW_EP2 = '''def _brand_pick(df: pd.DataFrame, allp, brand: str):
    """Rank the vg candidates with this brand's profile (audit F01)."""
    try:
        from analysis.pattern_selection_v2 import rank_candidates as _rank
        L = vg.log_ohlc(df)
        atr = float(vg.atr_log(L))
        live_px = float(df["close"].iloc[-1])
        live_i = len(df) - 1
        cands = []
        for r in allp:
            lines = []
            for ln in (r.upper, r.lower):
                if ln is None:
                    continue
                lines.append({
                    "side": "HIGH" if ln is r.upper else "LOW",
                    "slope": float(ln.slope), "intercept": float(ln.intercept),
                    "log_fit": True, "touches": list(ln.touches or ()),
                    "x0": int(r.x0), "x1": int(r.x1),
                })
            st = "INSIDE"
            try:
                brk = vg.breakout_lifecycle(df, r, atr)
                st = "BREAKING" if brk.get("event_index") is not None else "INSIDE"
            except Exception:
                pass
            cands.append({
                "type": r.slug, "shape": "CONVERGING" if r.kind != "pivot_pattern" else "TRIANGLE",
                "lines": lines, "state": st, "score": float(r.score),
                "x0": int(r.x0), "x1": int(r.x1), "_ref": r,
            })
        rows = _rank(cands, setup_code=brand, live_index=live_i,
                     live_price=live_px, atr=atr)
        if rows:
            return rows[0]["candidate"].get("_ref")
    except Exception as exc:  # noqa: BLE001 - selection must never kill a chart
        print(f"per-brand pick skipped: {exc}")
    return None


def analyze(df: pd.DataFrame, tf: str, brand: str = "PINVAL",
'''
patch("analysis/engine_perp.py", OLD_EP2, NEW_EP2, "R03 engine_perp helper")

# ── 3. uniform stroke: no setup gets a heavier/darker edge ─────────────────
OLD_W = '''    _ = side
    if str(setup_code or "").upper() == "ALBROX":
        return _darken_hex(base_color, 0.84), max(float(base_width), 2.25)
    return base_color, float(base_width)
'''
NEW_W = '''    # 2026-11-07 (his 10-16 «یه خط کلفت‌تر یه خط نازک‌تر»): every setup's
    # pattern edges are drawn with ONE stroke weight and ONE colour rule. The
    # ALBROX-only 0.84 darken + 2.25 width was the visible mismatch between the
    # two edges of the same shape.
    _ = side
    _ = setup_code
    _ = _darken_hex
    return base_color, 2.20
'''
patch("bot/messages_v7.py", OLD_W, NEW_W, "R04 uniform edge width")

# ── 4. spot: delete the fabricated "adaptive fit" line (audit F02/R07) ─────
OLD_SP = '''    # If no lines in metadata (fallback to adaptive fit)
    if not drawn_lines:
        pk_idx = int(np.argmax(highs[:max(5, n//3)]))
        lo_idx = int(np.argmin(lows[:max(5, n//3)]))
        slope_u = (np.log10(highs[-2]) - np.log10(highs[pk_idx])) / max(1, (n - 2 - pk_idx))
        ic_u = np.log10(highs[pk_idx]) - slope_u * pk_idx
        xs_u = np.linspace(pk_idx, n + future - 4, 100)
        ax.plot(xs_u, 10.0 ** (slope_u * xs_u + ic_u), color='#1F2328', linewidth=1.4, zorder=5)
'''
NEW_SP = '''    # 2026-11-07 (audit F02/R07): the "adaptive fit" line that used to be drawn
    # here was fabricated geometry — a trendline through an arbitrary argmax
    # high and the previous close, with no pivot, no touch count and no
    # validation. It is gone. No validated edge => no edge is drawn.
'''
patch("analysis/spot_pattern_engine.py", OLD_SP, NEW_SP, "R05 spot fabricated line removed")

print("\n".join(applied))
