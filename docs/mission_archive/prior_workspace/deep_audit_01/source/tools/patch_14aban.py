"""پچ‌های جراحی ۱۴ آبان (Gemini-4 audit) — فقط خطوط ذکرشده.

D0 = bot/messages_v7.py            D1 = tools/render_spot_cryptocove.py
D2 = tools/render_perp_white.py    D3 = analysis/spot_engine.py
D4 = analysis/pattern_engine.py    D5 = analysis/quality_engine.py

هیچ چیز دیگری (لینک‌چین پیام، دیتابیس، تم گرافیکی، جای جدول‌ها) لمس نمی‌شود.
اجرا: python tools/patch_14aban.py
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
D0 = ROOT / "bot" / "messages_v7.py"
D1 = ROOT / "tools" / "render_spot_cryptocove.py"
D2 = ROOT / "tools" / "render_perp_white.py"
D3 = ROOT / "analysis" / "spot_engine.py"
D4 = ROOT / "analysis" / "pattern_engine.py"
D5 = ROOT / "analysis" / "quality_engine.py"

EDITS: list[tuple[Path, str, str, str]] = []


def E(path, tag, old, new):
    EDITS.append((path, tag, old, new))


# ═══════════════════════════════════════════════════════════════════════
# D1 · جراحی ۱ + LAW-10/1 : حذف کامل لوگوی طلایی پایین‌راست اسپات
# ═══════════════════════════════════════════════════════════════════════
E(D1, "P1-LOGO-REMOVED", '''    # R99q23: the footer brand word is GONE too — only the mark remains.
    if os.path.isfile(logo_path):
        try:
            b_ax = fig.add_axes([0.956, 0.006, 0.026, 0.046], zorder=10)
            b_ax.imshow(_logo_img(), alpha=0.95, interpolation="lanczos", resample=True)
            b_ax.axis("off")
        except Exception:
            pass
''', '''    # R99q23/14-Aban Law: Small bottom-right golden logo is strictly REMOVED.
    # Only top-right brand mark and center watermark remain.
''')

# ═══════════════════════════════════════════════════════════════════════
# D2 · جراحی ۲ + LAW-03 : شکل‌دهی فارسی سرصفحهٔ پرپ + قفل ylim روی کندل‌ها
# ═══════════════════════════════════════════════════════════════════════
E(D2, "P2-FA-TITLE", '''    ax.text(0.01, 1.06, f"{symbol}  •  {a['tf']}  •  {a.get('style', '')}  •  {side or 'WATCH'}",
            transform=ax.transAxes, fontsize=14, weight="bold", color=INK)
    ax.text(0.01, 1.015, f"{a.get('brand', '')} · {a['fa']} · LOG", transform=ax.transAxes,
            fontsize=8.5, color="#8a8378")''', '''    from analysis.fa_text import fa as _fa_chart, use_persian_font as _fa_font

    _fa_font()
    _fa_title = _fa_chart(str(a.get("fa") or ""))
    ax.text(0.01, 1.06,
            f"{symbol} • {a['tf']} • {a.get('style', '')} • {side or 'WATCH'}",
            transform=ax.transAxes, fontsize=14, weight="bold", color=INK)
    ax.text(0.01, 1.015,
            f"{a.get('brand', '')} · {_fa_title} · LOG",
            transform=ax.transAxes, fontsize=8.5, color="#8a8378")''')

E(D2, "P2-YLIM-CANDLES", '''    ax.set_ylim(v["y_min"], v["y_max"])''', '''    # 14-Aban LAW-03: the panel is locked to what is actually drawn — candles
    # plus the two pattern edges plus the trade levels. No floating geometry
    # below the tape, no cluster crushed into a strip.
    ax.set_ylim(v["y_min"], v["y_max"])''')

E(D2, "P2-YLIM-LOCK", '''    # ترندها: جامد تا LIVE، خط‌چین تا لبهٔ بوم (قانون r59.2)''', '''    # 14-Aban LAW-03: ylim locked to the real drawn range (candles + edges +
    # trade levels) instead of the raw view box.
    try:
        _vals9 = [float(x) for x in h] + [float(x) for x in l]
        for _ln9 in (a.get("upper"), a.get("lower")):
            if _ln9 is not None:
                _vals9.append(float(_ln9.price_at(max(a["x0"], x_from))))
                _vals9.append(float(_ln9.price_at(int(x_to))))
        for _k9 in ("entry", "stop", "target"):
            if a.get(_k9):
                _vals9.append(float(a[_k9]))
        _pos9 = [x for x in _vals9 if x and x > 0]
        if len(_pos9) >= 2 and max(_pos9) > min(_pos9):
            _pad9 = (max(_pos9) - min(_pos9)) * 0.04
            ax.set_ylim(min(_pos9) - _pad9, max(_pos9) + _pad9)
    except Exception as _y9:
        print(f"perp ylim lock skipped: {_y9}")

    # ترندها: جامد تا LIVE، خط‌چین تا لبهٔ بوم (قانون r59.2)''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · LAW-01 / جراحی ۴-۱ : تعداد کندل پترن (۹۰..۲۳۰) حاکم بر زوم
# ═══════════════════════════════════════════════════════════════════════
E(D0, "LAW01-SELBARS", '''            if False and _selbars05 > 0:
                _lookback = max(_SETUP_CANDLE_MIN,
                                min(int(_selbars05), _SETUP_CANDLE_MAX + 90))''',
  '''            # 14-Aban LAW-01 (Gemini-4 audit LAW-01): the selector's bar count is
            # no longer dead code — the pattern's own span sets the zoom, clamped
            # to [90, 230+90]. It never rewrites geometry (that stays evidence).
            if _selbars05 > 0:
                _lookback = max(_SETUP_CANDLE_MIN,
                                min(int(_selbars05), _SETUP_CANDLE_MAX + 90))''')

E(D0, "P4A-LOOKBACK", '''        else:
            # Viva TradingView Focus Law: Frame non-spot charts strictly to the active structure (95-145 bars)
            try:
                from analysis.candle_counts import render_count as _rc65
                _rc_target = int(_rc65(str(_chart_tf), 110))
                _lookback = _r65_focus_window(
                    df, candidate, _rc_target, bool(confirmed),
                    max_n=_rc_target)
                _lookback = min(int(_lookback), _rc_target)
            except Exception:
                _lookback = 110''',
  '''        else:
            # Respect the pattern-driven _lookback (90..230 bars) from _setup_chart_count
            try:
                _lookback = _r65_focus_window(
                    df,
                    candidate,
                    int(_lookback),
                    bool(confirmed),
                    max_n=max(int(_lookback), _SETUP_CANDLE_MAX),
                )
            except Exception:
                pass''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · جراحی ۳-الف / LAW-03 : ممنوعیت مطلق خط افقیِ ساختگی (_sl0 = 0.0)
# ═══════════════════════════════════════════════════════════════════════
E(D0, "P3A-NO-FLAT-LINE", '''                        if len(_ok0) >= 2:
                            (_xa0, _ya0), (_xb0, _yb0) = _ok0[0], _ok0[-1]
                            if abs(float(_xb0) - float(_xa0)) > 1e-9:
                                _sl0 = (float(_yb0) - float(_ya0)) / (float(_xb0) - float(_xa0))
                            else:
                                _sl0 = 0.0
                            _ln0 = dict(_ln0)
                            _ln0["slope"] = float(_sl0) / float(_pscale8 or 1.0)
                            _ln0["intercept"] = float(_ya0) - float(_ln0["slope"]) * float(_xa0)''',
  '''                        if (
                            len(_ok0) >= 2
                            and abs(float(_ok0[-1][0]) - float(_ok0[0][0])) >= 3.0
                        ):
                            (_xa0, _ya0), (_xb0, _yb0) = _ok0[0], _ok0[-1]
                            _sl0 = (float(_yb0) - float(_ya0)) / (
                                float(_xb0) - float(_xa0)
                            )
                            _ln0 = dict(_ln0)
                            _ln0["slope"] = float(_sl0) / float(_pscale8 or 1.0)
                            _ln0["intercept"] = float(_ya0) - float(
                                _ln0["slope"]
                            ) * float(_xa0)
                        else:
                            # NEVER invent a 0.0 horizontal line cutting through candles!
                            continue''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · جراحی ۳-ب / LAW-02 : دایرهٔ پیوت فقط روی کندلِ همان تایم‌فریم
# ═══════════════════════════════════════════════════════════════════════
E(D0, "P3B-PIVOT-GUARD", '''                _px8, _xs8 = [], []
                for q in (_ln.get("points") or []):
                    try:
                        _qts8 = q.get("ts") or q.get("timestamp")
                        if _qts8 is None:
                            continue
                        _qx = float(np.searchsorted(
                            frame.index, pd.Timestamp(str(_qts8))))
                    except Exception:
                        continue
                    if _qx <= _xend8 + 0.5:
                        _xs8.append(_qx); _px8.append(float(q.get("price")))''',
  '''                _px8, _xs8 = [], []
                for q in (_ln.get("points") or []):
                    try:
                        _qts8 = q.get("ts") or q.get("timestamp")
                        if _qts8 is None:
                            continue
                        _qx = float(np.searchsorted(
                            frame.index, pd.Timestamp(str(_qts8))))
                        if not (
                            0 <= _qx < len(frame) and _qx <= _xend8 + 0.5
                        ):
                            continue
                        _qprice = float(q.get("price"))
                        # Pivot circle MUST belong to this timeframe's candle (no foreign HTF floating dots)
                        _c_hi = float(frame["high"].iloc[int(_qx)])
                        _c_lo = float(frame["low"].iloc[int(_qx)])
                        if not (
                            _c_lo - 0.5 * _atr9
                            <= _qprice
                            <= _c_hi + 0.5 * _atr9
                        ):
                            continue
                        _xs8.append(float(_qx))
                        _px8.append(_qprice)
                    except Exception:
                        continue''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · LAW-10 : رنگ تک‌ترندلاین بر اساس شیب + خط‌چین پررنگ ۱٫۴
# ═══════════════════════════════════════════════════════════════════════
E(D0, "LAW10-LINE-COLOR", '''                _col8 = "#1F2328" if _is_spot else (CHART_THEME["supply"] if _is_upper8 else CHART_THEME["demand"])''',
  '''                # 14-Aban LAW-10: upper edge red, lower edge green — and a
                # STANDALONE trendline takes its hue from its slope (rising =
                # green, falling = red). The flat black spot line is retired.
                if len(_lns) <= 1 and not _is_upper8:
                    _col8 = CHART_THEME["supply"] if float(_sl) < 0 else CHART_THEME["demand"]
                elif len(_lns) <= 1 and _is_upper8:
                    _col8 = CHART_THEME["supply"] if float(_sl) <= 0 else CHART_THEME["demand"]
                else:
                    _col8 = CHART_THEME["supply"] if _is_upper8 else CHART_THEME["demand"]''')

E(D0, "LAW10-DASH-A", '''                            linewidth=(max(0.75, _lw8 * 0.42) if _target_pattern_chart
                                       else _lw8 * 0.7),
                            alpha=(0.38 if _target_pattern_chart else _al8 * 0.75),''',
  '''                            linewidth=1.4,
                            alpha=(0.75 if _target_pattern_chart else max(0.75, _al8 * 0.75)),''')

E(D0, "LAW10-DASH-B", '''                            linewidth=(0.80 if _target_pattern_chart else 1.3),
                            alpha=(0.40 if _target_pattern_chart else 0.85),''',
  '''                            linewidth=1.4,
                            alpha=0.85,''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · LAW-05 : لنگر باکس تک‌خطی اسپات روی کندل لایو
# ═══════════════════════════════════════════════════════════════════════
E(D0, "LAW05-BOX-ANCHOR", '''                            _bx0, _bx1 = count + 2, count + 2 + max(8, int(future * 0.55))''',
  '''                            # 14-Aban LAW-05: anchored on the LIVE candle, never 2 bars ahead
                            _bx0 = count - 0.5
                            _bx1 = _bx0 + max(8, int(future * 0.55))''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · LAW-05 : ابزار لانگ/شورت روی کندل لایو (وقتی ایندکس ورود تازه نیست)
# ═══════════════════════════════════════════════════════════════════════
E(D0, "LAW05-TOOL-ANCHOR", '''            tool_start = int(_anchored_x(_entry_ts, max(0, count)))
            tool_start = max(0, min(tool_start, count))
            tool_end = count + 4.5''',
  '''            # 14-Aban LAW-05: a fresh READY/CONFIRMED card anchors the tool on
            # the LIVE bar edge (count - 0.5) and runs to count + 6. Only a real,
            # recent fill timestamp may pull the start back.
            try:
                _ax05 = int(_anchored_x(_entry_ts, max(0, count)))
            except Exception:
                _ax05 = int(count)
            tool_start = float(_ax05) if (count - _ax05) <= 6 else float(count) - 0.5
            tool_start = max(0.0, min(tool_start, float(count)))
            tool_end = count + 6.0''')

E(D0, "LAW05-TOOL-ZONE", '''            tool_start = int(_zone_left_edge(tool_end, tool_start, span=count))''',
  '''            tool_start = float(_zone_left_edge(tool_end, tool_start, span=count))''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · جراحی ۴-۲ / LAW-04 : جابجایی خوشه بر اساس جهت شکست (۰٫۲۲)
# ═══════════════════════════════════════════════════════════════════════
E(D0, "P4B-CLUSTER", '''            try:
                _bias05 = str((candidate.metadata or {}).get("cluster_bias") or "").upper()
                # only a bias that AGREES with the trade direction may move the
                # cluster; otherwise the picture contradicts the card
                _dir05b = str(getattr(candidate, "direction", "") or "").upper()
                if _bias05 and _dir05b in ("LONG", "SHORT") and \\
                        _bias05 != ("UP" if _dir05b == "LONG" else "DOWN"):
                    _bias05 = ""
                if _win28 and _bias05 in ("UP", "DOWN") and \\
                        str(ax.get_yscale()) == "log":
                    _lo05, _hi05 = float(_win28[0]), float(_win28[1])
                    if _lo05 > 0 and _hi05 > _lo05:
                        _sh05 = 0.08 * (math.log(_hi05) - math.log(_lo05))
                        _k05 = math.exp(-_sh05) if _bias05 == "UP" else math.exp(_sh05)
                        _win28 = (_lo05 / _k05, _hi05 / _k05)
            except Exception as _b05e:
                print(f"cluster bias skipped: {_b05e}")''',
  '''            try:
                _dir05b = str(getattr(candidate, "direction", "") or "").upper()
                _bias05 = str(
                    (candidate.metadata or {}).get("cluster_bias") or ""
                ).upper()
                # 14-Aban LAW-04 / Gemini-4 4-2: the BREAK DIRECTION itself owns
                # the cluster placement — metadata['cluster_bias'] was never set
                # on setup charts, so the shift never ran. LONG/up break → cluster
                # to the BOTTOM half (room above for the green box/tool); SHORT →
                # top half. The zoom span is untouched (log-space shift only).
                if not _bias05 and _dir05b in ("LONG", "SHORT"):
                    _bias05 = "UP" if _dir05b == "LONG" else "DOWN"
                elif _bias05 and _dir05b in ("LONG", "SHORT"):
                    _bias05 = "UP" if _dir05b == "LONG" else "DOWN"
                if (
                    _win28
                    and _bias05 in ("UP", "DOWN")
                    and str(ax.get_yscale()) == "log"
                ):
                    _lo05, _hi05 = float(_win28[0]), float(_win28[1])
                    if _lo05 > 0 and _hi05 > _lo05:
                        _span_log = math.log(_hi05) - math.log(_lo05)
                        if _bias05 == "UP":
                            # Long/Up break: push candles toward bottom, open 22% room at top
                            _win28 = (
                                _lo05 * math.exp(-0.05 * _span_log),
                                _hi05 * math.exp(0.22 * _span_log),
                            )
                        else:
                            # Short/Down break: push candles toward top, open 22% room at bottom
                            _win28 = (
                                _lo05 * math.exp(-0.22 * _span_log),
                                _hi05 * math.exp(0.05 * _span_log),
                            )
            except Exception as _b05e:
                print(f"cluster bias skipped: {_b05e}")''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · جراحی ۵ / LAW-07 : پیام build_confirmed_message — ۲ تی‌پی ۷۰/۳۰
# ═══════════════════════════════════════════════════════════════════════
E(D0, "P5-MSG-LADDER", '''    _wts = [float(w) for w in (_lad.get("weights") or [])] or [SETTINGS.partial_tp1_percent, SETTINGS.partial_tp2_percent]''',
  '''    _wts = [float(w) for w in (_lad.get("weights") or [])] or [SETTINGS.partial_tp1_percent, SETTINGS.partial_tp2_percent]
    # ── 14-Aban LAW-07 (his counter-trend law): counter-nature / counter-trend
    # trades print TWO targets — R:R 1:1.5 split 0.75R (70 %) / 1.50R (30 %) —
    # with the risk banner at the very top of the card.
    _is_counter = bool(
        (candidate.metadata or {}).get("counter_doctrine")
        or (candidate.metadata or {}).get("viva_counter_trend")
        or (candidate.metadata or {}).get("counter_trend_trade")
    )
    _counter_warn_header = ""
    if _is_counter:
        try:
            _risk_abs = abs(float(candidate.planned_entry) - float(candidate.sl))
            _sgn_c = (
                1.0
                if str(candidate.direction).upper() == "LONG"
                else -1.0
            )
            # R:R 1:1.5 split into 2 equal parts (0.75R and 1.50R), exited 70% at TP1 and 30% at TP2
            _tgts = [
                float(candidate.planned_entry) + _sgn_c * 0.75 * _risk_abs,
                float(candidate.planned_entry) + _sgn_c * 1.50 * _risk_abs,
            ]
            _wts = [70.0, 30.0]
            _counter_warn_header = "⚠️ <b>هشدار: سیگنال پرریسک و خلاف روند (تی‌پی و استاپ کوچک‌تر · R:R 1:1.5)</b>\\n"
        except Exception as _ct5:
            print(f"counter ladder skipped: {_ct5}")''')

E(D0, "P5-MSG-HEADER", '''    return (
        f"✅ <b>ENTRY CONFIRMED</b>\\n"''',
  '''    return (
        f"{_counter_warn_header}"
        f"✅ <b>ENTRY CONFIRMED</b>\\n"''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · جراحی ۵ : _tf_channel_text (کارت کانال نتایج) — ۲ تی‌پی ۷۰/۳۰
# ═══════════════════════════════════════════════════════════════════════
E(D0, "P5-TF-LADDER", '''    weights = list(ladder.get("weights") or [40, 30, 30])[:3]
    if len(weights) < len(targets):
        weights = (weights + [40.0, 30.0, 30.0])[:len(targets)]''',
  '''    weights = list(ladder.get("weights") or [40, 30, 30])[:3]
    if len(weights) < len(targets):
        weights = (weights + [40.0, 30.0, 30.0])[:len(targets)]
    # ── 14-Aban LAW-07: counter-trend / counter-nature → exactly TWO targets,
    # 0.75R (70 %) and 1.50R (30 %), plus the risk banner at the card's top.
    _is_counter = bool(
        md.get("counter_doctrine")
        or md.get("viva_counter_trend")
        or md.get("counter_trend_trade")
    )
    _counter_warn_header = ""
    if _is_counter:
        try:
            _risk_abs = abs(float(candidate.planned_entry) - float(candidate.sl))
            _sgn_c = (
                1.0
                if str(candidate.direction).upper() == "LONG"
                else -1.0
            )
            targets = [
                float(candidate.planned_entry) + _sgn_c * 0.75 * _risk_abs,
                float(candidate.planned_entry) + _sgn_c * 1.50 * _risk_abs,
            ]
            weights = [70.0, 30.0]
            _counter_warn_header = "⚠️ <b>هشدار: سیگنال پرریسک و خلاف روند (تی‌پی و استاپ کوچک‌تر · R:R 1:1.5)</b>\\n"
        except Exception as _ct6:
            print(f"counter ladder skipped: {_ct6}")''')

E(D0, "P5-TF-HEADER", '''    return head + "\\n".join(rows) + "\\n\\n" + result_line + _onchain35 + "\\n📌 <b>VIVAMON-Labs-Pro</b>"''',
  '''    return (_counter_warn_header + head + "\\n".join(rows) + "\\n\\n" + result_line
            + _onchain35 + "\\n📌 <b>VIVAMON-Labs-Pro</b>")''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · جراحی ۵ : _confirmed_chart_caption (کپشن چارت تایید) — ۲ تی‌پی
# ═══════════════════════════════════════════════════════════════════════
E(D0, "P5-CAPTION-LADDER", '''    advisory = _fa_advisory(str((candidate.metadata or {}).get("gemini_advisory") or "").strip())
    rows = [
        f"🏷 <b>{_e(badge)}</b>",''',
  '''    advisory = _fa_advisory(str((candidate.metadata or {}).get("gemini_advisory") or "").strip())
    # ── 14-Aban LAW-07: the caption obeys the same ladder law as the cards.
    _md_ct = candidate.metadata or {}
    _ct_tg = list((_md_ct.get("target_ladder") or {}).get("targets")
                  or [candidate.tp1, candidate.tp2])
    _ct_wt = list((_md_ct.get("target_ladder") or {}).get("weights") or [50, 30, 20])
    _is_counter_ct = bool(
        _md_ct.get("counter_doctrine")
        or _md_ct.get("viva_counter_trend")
        or _md_ct.get("counter_trend_trade")
    )
    _counter_warn_header = ""
    if _is_counter_ct:
        try:
            _risk_ct = abs(float(candidate.planned_entry) - float(candidate.sl))
            _sgn_ct = 1.0 if str(candidate.direction).upper() == "LONG" else -1.0
            _ct_tg = [float(candidate.planned_entry) + _sgn_ct * 0.75 * _risk_ct,
                      float(candidate.planned_entry) + _sgn_ct * 1.50 * _risk_ct]
            _ct_wt = [70.0, 30.0]
            _counter_warn_header = ("⚠️ <b>هشدار: سیگنال پرریسک و خلاف روند "
                                    "(تی‌پی و استاپ کوچک‌تر · R:R 1:1.5)</b>")
        except Exception as _ct7:
            print(f"counter ladder skipped: {_ct7}")
    rows = [
        *([_counter_warn_header] if _is_counter_ct else []),
        f"🏷 <b>{_e(badge)}</b>",''')

E(D0, "P5-CAPTION-TP", '''        *[f"🏁 TP{i+1}: {_price(level)} • {weight:.0f}%" for i, (level, weight) in enumerate(zip((candidate.metadata.get('target_ladder') or {}).get('targets', [candidate.tp1, candidate.tp2]), (candidate.metadata.get('target_ladder') or {}).get('weights', [50, 30, 20])))],''',
  '''        *[f"🏁 TP{i+1}: {_price(level)} • {weight:.0f}%" for i, (level, weight) in enumerate(zip(_ct_tg, _ct_wt))],''')

# ═══════════════════════════════════════════════════════════════════════
# D0 · LAW-11 : فیتِ داینامیک آخر هرگز خطِ روی‌همِ فیت‌شده‌ها را دو بار نکشد
# ═══════════════════════════════════════════════════════════════════════
E(D0, "LAW11-DYN-DEDUPE", '''                fit = _fit_channel_line(_fdf, candidate.direction)
                if fit:''',
  '''                fit = _fit_channel_line(_fdf, candidate.direction)
                # 14-Aban LAW-11 (Gemini-4): a second engine may not paint an edge
                # that the pattern painter already drew — the dynamic fit is
                # dropped when it lands within 0.6 ATR of a drawn line of the
                # same side (the two used to run in separate loops and overlap).
                if fit:
                    try:
                        _fx11 = float(count)
                        _fy11 = float(fit["a"]["price"]) + float(fit["slope"]) * (
                            _fx11 - float(fit["a"]["index"]))
                        _fside11 = ("HIGH" if str(candidate.direction).upper() == "LONG"
                                    else "LOW")
                        _ftol11 = 0.6 * float((frame["high"] - frame["low"]).tail(14).mean())
                        for _pp11 in (_draw_pats or []):
                            for _ll11 in (_pp11.get("lines") or []):
                                if (str(_ll11.get("side") or "").upper() not in
                                        (_fside11, "UPPER" if _fside11 == "HIGH" else "LOWER")):
                                    continue
                                if abs(float(_line_y_cal(_ll11, int(count))) - _fy11) <= _ftol11:
                                    raise StopIteration
                    except StopIteration:
                        fit = None
                    except Exception:
                        pass
                if fit:''')

# ═══════════════════════════════════════════════════════════════════════
# D3 · LAW-06 : تارگت اسپات — در نبود سقف/کف ساختاری، تایم بالاتر
# ═══════════════════════════════════════════════════════════════════════
E(D3, "LAW06-HTF-FALLBACK", '''                else:
                    box_target = _structural_high_above(d, close, floor_idx=_floor)
                    if box_target:
                        box_target = box_target * 1.01  # «کمی بالاترش»''',
  '''                else:
                    box_target = _structural_high_above(d, close, floor_idx=_floor)
                    if box_target:
                        box_target = box_target * 1.01  # «کمی بالاترش»
                # ── 14-Aban LAW-06 (Gemini-4 audit): no structural ceiling/floor
                # in THIS timeframe's window → the next HIGHER timeframe's first
                # valid structural level becomes the box target.
                if not box_target:
                    try:
                        _order06 = list(SPOT_TRIGGERS)
                        _i06 = _order06.index(tf)
                        for _htf06 in _order06[_i06 + 1:]:
                            _hdf06 = frames.get(_htf06)
                            if _hdf06 is None or len(_hdf06) < 45:
                                continue
                            _hd06 = _sane_ohlcv(_hdf06.reset_index(drop=True))
                            _hd06 = _hd06.tail(_spot_count(_htf06)).reset_index(drop=True)
                            if str(hit.get("side") or "").upper() == "LOW":
                                _bt06 = _structural_low_below(
                                    _hd06, close, lookback=len(_hd06) - 1)
                                box_target = _bt06 * 0.99 if _bt06 else None
                            else:
                                _bt06 = _structural_high_above(
                                    _hd06, close, lookback=len(_hd06) - 1)
                                box_target = _bt06 * 1.01 if _bt06 else None
                            if box_target:
                                break
                    except Exception as _htf06e:
                        print(f"htf box target skipped: {_htf06e}")''')

# ═══════════════════════════════════════════════════════════════════════
# D4 · LAW-07 : حذف وتوی ماهیت — هر دو ضلع مجاز، خلاف ماهیت = پرریسک
# ═══════════════════════════════════════════════════════════════════════
E(D4, "LAW07-BOTH-EDGES", '''_EDGE_RULES.update({
    "WEDGE_RISING": {"lower": "SHORT"},
    "WEDGE_FALLING": {"upper": "LONG"},
    "TRIANGLE_ASCENDING": {"upper": "LONG"},
    "TRIANGLE_DESCENDING": {"lower": "SHORT"},
    "CHANNEL_ASCENDING": {"upper": "LONG"},
    "CHANNEL_DESCENDING": {"lower": "SHORT"},
    "FLAG_BULL": {"upper": "LONG"},
    "FLAG_BEAR": {"lower": "SHORT"},
})''',
  '''# ── 14-Aban LAW-07 (his law 13: «به هر سمتی شکست و کلوز داد، پوزیشن همان سمت
# تایید میشه»): the NATURE VETO is lifted — every shape trades BOTH edges.
# A break against the pattern's nature is still minted, but it is flagged as a
# counter-nature trade (metadata counter_doctrine / counter_trend_trade) and
# carried by the 2-target, R:R 1:1.5, risk-banner ladder downstream.
_EDGE_RULES.update({
    "WEDGE_RISING": {"upper": "LONG", "lower": "SHORT"},
    "WEDGE_FALLING": {"upper": "LONG", "lower": "SHORT"},
    "TRIANGLE_ASCENDING": {"upper": "LONG", "lower": "SHORT"},
    "TRIANGLE_DESCENDING": {"upper": "LONG", "lower": "SHORT"},
    "CHANNEL_ASCENDING": {"upper": "LONG", "lower": "SHORT"},
    "CHANNEL_DESCENDING": {"upper": "LONG", "lower": "SHORT"},
    "FLAG_BULL": {"upper": "LONG", "lower": "SHORT"},
    "FLAG_BEAR": {"upper": "LONG", "lower": "SHORT"},
})''')

E(D4, "LAW07-FLAG", '''            "counter_doctrine": bool(_counter54),
            "doctrine_direction": (_DOCTRINE_DIRECTION.get(str(pattern).upper())
                                   if _counter54 else None),''',
  '''            "counter_doctrine": bool(_counter54),
            # 14-Aban LAW-07: an explicit alias the message layer reads
            "counter_trend_trade": bool(_counter54),
            "doctrine_direction": (_DOCTRINE_DIRECTION.get(str(pattern).upper())
                                   if _counter54 else None),''')

# ═══════════════════════════════════════════════════════════════════════
# D5 · LAW-08 : ALBROX هم pure-break است (ناحیه هرگز تایید را عقب نمی‌اندازد)
# ═══════════════════════════════════════════════════════════════════════
E(D5, "LAW08-PURE-A", '''    _pure_break_setup = str(getattr(candidate, "setup_code", "") or "").upper() in {
        "TECHCLASSIC", "TLBREAK"}''',
  '''    # 14-Aban LAW-08 (Gemini-4): ALBROX belongs here too — its zone lane may
    # never hold the line-break confirmation hostage.
    _pure_break_setup = str(getattr(candidate, "setup_code", "") or "").upper() in {
        "TECHCLASSIC", "TLBREAK", "ALBROX"}''')

E(D5, "LAW08-PURE-B", '''    _is_pure_break_setup = str(getattr(candidate, "setup_code", "") or "").upper() in {"TLBREAK", "TECHCLASSIC"}''',
  '''    # 14-Aban LAW-08: ALBROX joins the pure-break family (line close confirms).
    _is_pure_break_setup = str(getattr(candidate, "setup_code", "") or "").upper() in {
        "TLBREAK", "TECHCLASSIC", "ALBROX"}''')

# ═══════════════════════════════════════════════════════════════════════
# D5 · LAW-09 : کلوزِ هم‌جهت با بدنهٔ ≥ ۰٫۲۰ ATR = تایید فوری (بدون تاخیر)
# ═══════════════════════════════════════════════════════════════════════
E(D5, "LAW09-FAST-CLOSE", '''                if _lower_tf and _at_line40:
                    _ok62, _cndl = _r62_vbc(_r, _prev_row, candidate.direction, _edge_t, _f_atr)
                    if not _ok62:
                        candidate.metadata["last_fakeout_candle"] = f"{str(_bar_ts)[:16]} {_cndl}"
                        _prev_row = _r
                        continue''',
  '''                if _lower_tf and _at_line40:
                    _ok62, _cndl = _r62_vbc(_r, _prev_row, candidate.direction, _edge_t, _f_atr)
                    if not _ok62:
                        # ── 14-Aban LAW-09 (Gemini-4): the fake-out veto only
                        # guards bars AT the line. A same-direction close with a
                        # real body (>= 0.20 ATR) beyond the edge is a
                        # confirmation on its own — the candle-pattern test no
                        # longer delays the signal.
                        _bdy09 = abs(float(_r["close"]) - float(_r["open"])) / max(float(_f_atr), 1e-12)
                        _sgn09 = (float(_r["close"]) - float(_edge_t)) * (
                            1.0 if str(candidate.direction).upper() == "LONG" else -1.0)
                        if _bdy09 >= 0.20 and _sgn09 > 0:
                            _ok62 = True
                        else:
                            candidate.metadata["last_fakeout_candle"] = f"{str(_bar_ts)[:16]} {_cndl}"
                            _prev_row = _r
                            continue''')

# ═══════════════════════════════════════════════════════════════════════
def main() -> int:
    cache: dict[Path, str] = {}
    ok, bad = 0, []
    for path, tag, old, new in EDITS:
        txt = cache.get(path) or path.read_text(encoding="utf-8")
        n = txt.count(old)
        if n != 1:
            bad.append(f"{tag}: anchor count={n} in {path.name}")
            continue
        cache[path] = txt.replace(old, new, 1)
        ok += 1
        print(f"  ok  {tag:<22} {path.name}")
    for path, txt in cache.items():
        path.write_text(txt, encoding="utf-8")
    print(f"\n{ok} patch(es) applied, {len(bad)} failed")
    for b in bad:
        print("  FAIL", b)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
