"""R99q30 — spot chart quality (his 10-20 report) + hourly cadence.

What he reported, in his words:
  «لوگو من در بالای چارت … اندازه و کیفیتش بالا بره … متن اسم خودم و برندم
   فقط جلوش بیاد … چرا بردی روی محور قیمت گذاشتی اونم خیلی کوچیک و بی کیفیت»
  «اطلاعات ورود به پوزیشن هم بیاد روبروی هیستوگرام های حجم»
  «چرا هیستوگرام های اسپات رو از روی چارت جدا کردی»
  «رنگ لیبلها هم تغییر کرده»
  «محور قیمتها همه قیمتها له شده به بالا»
  «پترن کج و داغون بی هویت»
  «فعلا که خشکه باید ساعتی کنیم»

The 2026-11 Spot quality contract supersedes the legacy live path: the
immutable-command renderer in `analysis/spot_pattern_engine.py` is now wired to
publication, while `tools/render_spot_cryptocove.py` remains legacy-only.
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPOT = open(os.path.join(ROOT, "tools", "render_spot_cryptocove.py"),
            encoding="utf-8").read()
QUALITY = open(os.path.join(ROOT, "analysis", "spot_pattern_engine.py"),
               encoding="utf-8").read()
MSG = open(os.path.join(ROOT, "bot", "messages_v7.py"), encoding="utf-8").read()
TIER = open(os.path.join(ROOT, "analysis", "tiered_scan.py"),
            encoding="utf-8").read()
CADENCE = open(os.path.join(ROOT, "analysis", "publication_cadence.py"),
               encoding="utf-8").read()
MAIN = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()


# ── the logo: bigger, sharper, beside the full brand line ──────────────────
def test_the_spot_canvas_prints_at_the_same_oom_safe_setup_resolution():
    # Superseding production evidence: 240 DPI peaked near 703 MB RSS in an
    # otherwise ~98 MB process; Railway allows 1 GB and the live baseline was
    # ~455 MB. Both renderers now share the 144-DPI hard ceiling (2304×1296 for
    # Spot), preserving high-resolution text without a transient OOM kill.
    from analysis.render_contract import SAFE_RENDER_DPI_MAX
    assert SAFE_RENDER_DPI_MAX == 144
    assert 'dpi=chart_render_dpi("SPOT_CHART_DPI")' in SPOT
    assert 'dpi=chart_render_dpi("CHART_DPI")' in MSG
    assert "figsize=(16, 9), dpi=240" not in SPOT


def test_small_header_mark_is_final_rgb_while_centre_watermark_is_unchanged():
    import numpy as np
    from tools import render_spot_cryptocove as renderer

    assert "VAHID LESANI — VIVA SIGNALS PRO" in SPOT
    watermark = np.asarray(renderer._logo_img())
    header = np.asarray(renderer._header_logo_img())
    # The accepted centre watermark keeps its independent full @4x RGBA route.
    assert watermark.ndim == 3 and watermark.shape[2] == 4
    assert watermark.shape[0] > 900
    assert "_w_ax.imshow(_logo_img(), alpha=0.10" in SPOT
    # Only the small mark is prepared before the canvas: exact 81px final RGB,
    # LANCZOS + white composite, with no second interpolation or alpha blend.
    assert header.shape == (81, 77, 3)
    assert header.dtype == np.uint8
    assert np.array_equal(header[0, 0], [255, 255, 255])
    assert np.array_equal(header[-1, -1], [255, 255, 255])
    assert "opaque_header_logo_rgb" in SPOT
    assert "_header_logo_img()" in SPOT
    # Position and rounded physical size are unchanged; the former ~81px slot
    # is now expressed as the exact native 81px raster to avoid a second scale.
    assert "float(_lim.shape[0])" in SPOT and "float(fig.dpi)" in SPOT
    assert "_right30 = 0.982" in SPOT
    assert "fig.add_axes([_lx30, 0.958 - _lh30 / 2.0" in SPOT
    assert 'interpolation="none", resample=False' in SPOT
    assert "frameon=False" in SPOT and "patch.set_visible(False)" in SPOT


def test_the_credit_cannot_land_on_the_price_axis():
    # the panel top moved down to leave a real header band
    assert "top=0.898" in SPOT
    assert "top=0.915" not in SPOT


def test_a_hires_brand_asset_ships():
    p = os.path.join(ROOT, "assets", "vivasignals-logo@4x.png")
    assert os.path.isfile(p)
    from PIL import Image
    with Image.open(p) as im:
        assert im.size[0] >= 900 and im.size[1] >= 900


# ── colours and the histogram ──────────────────────────────────────────────
def test_spot_candles_are_teal_and_red_again():
    assert 'SPOT_UP = "#26A69A"' in SPOT
    assert 'SPOT_DN = "#EF5350"' in SPOT
    assert '"#FFFFFF" if bool(is_up)' not in SPOT       # the white/black drift


def test_the_volume_histogram_lives_in_the_price_panel_and_is_tinted():
    assert "_hgt = 0.088 * d_span" in SPOT             # readable, not tick marks
    assert "facecolor=SPOT_UP if c[i] >= o[i] else SPOT_DN" in SPOT
    assert "#AEB4BC" not in SPOT                       # the grey dashes are gone
    assert "ax.add_patch(Rectangle((i - 0.33, _base)" in SPOT


# ── the price axis ─────────────────────────────────────────────────────────
def test_price_ticks_are_round_on_a_log_axis():
    from tools.render_spot_cryptocove import _log_ticks
    ticks, dec = _log_ticks(0.40, 12.9)
    assert len(ticks) >= 6
    assert dec == 1
    # every label is a round mantissa, never 12.59 / 2.51
    assert all(abs(t - round(t, dec)) < 1e-9 for t in ticks)
    assert 0.4 in ticks and 10.0 in ticks
    # a narrow high-price window falls back to a linear round step
    t2, d2 = _log_ticks(380, 680)
    assert len(t2) >= 6 and d2 == 0 and 400.0 in t2


# ── the pattern must sit on its pivots and project honestly ────────────────
def test_a_solid_edge_spans_pivots_and_remains_solid_through_live_plus_six():
    assert "_solid_boundary = projection_solid_end(float(n - 1), _projection_terminal)" in SPOT
    assert "max(float(_last_t), float(_first_i + 1), _solid_boundary)" in SPOT
    assert "if _projection_terminal > _span_end" in SPOT
    # the old collapse-to-one-bar form is gone
    assert "max(_last_t, int(getattr(ln, \"first_index\", x_from)))" not in SPOT


# ── entry / stop / targets beside the volume ──────────────────────────────
def test_the_trade_strip_exists_and_is_opt_in():
    assert "def render(df: pd.DataFrame, a: dict, path: str = None, symbol: str = \"\"," in SPOT
    assert "trade: dict = None" in SPOT
    assert "uid: str = \"\"" in SPOT          # R99q31b unique id
    assert "TRADE BOX" in SPOT
    for tag in ('"ENTRY"', '"STOP"', 'f"TP{_i30 + 1}"'):
        assert tag in SPOT
    assert "_by30 = 0.096" in SPOT       # sits on the panel floor, clear of the axis
    # R99q35 (his 10-20: «جدول ورود و خروج و تی‌پی‌ها پایین چارت روی جایی که
    # فلش زدم قرار بگیره»): the box is COMPACT and lives INSIDE the panel's own
    # bottom-right corner, anchored to the measured price ladder — never in a
    # white gutter and never over a candle.
    assert "_bx30 = float(_ladder_x0) - 0.008 - _box_w30" in SPOT
    assert "_box_w30 = max(0.060, min(0.086, _room30))" in SPOT    # one small box


def test_the_candidate_supplies_the_strip():
    assert "trade=_trade30 or None" in MSG
    assert '"stop": float(getattr(candidate, "sl", 0) or 0)' in MSG
    assert "target_ladder" in MSG


# ── hourly cadence (superseding five-slot contract) ───────────────────────
def test_the_hourly_cap_is_fixed_at_five_and_uses_atomic_mutation():
    assert "NORMAL_PUBLICATIONS_PER_HOUR = 5" in CADENCE
    assert "mutate_json" in CADENCE
    assert 'frozenset({"alert", "confirmation"})' in CADENCE
    assert "publication_score(subject)" in CADENCE
    assert "score >= SCORE10_BYPASS" in CADENCE


def test_the_scan_retires_stacked_legacy_quotas():
    assert "reserve_publication(cand, \"alert\")" in MAIN
    assert "reserve_publication(candidate, \"confirmation\")" in MAIN
    assert "_tier99j.hourly_pace_ok(" not in MAIN
    assert "_tier99j.session_licence_ok(" not in MAIN
    assert "_tier99j.weekly_licence_ok(" not in MAIN


def test_the_old_ten_slot_helper_is_not_a_futures_publication_boundary():
    # Kept as backward-compatible historical API, but production futures has no
    # call site. Spot remains outside this surgery.
    assert "def hourly_pace_ok(" in TIER
    assert "hourly_pace_ok(" not in MAIN
    assert "hourly_pace_incr(" not in MAIN


# ── R99q31b: geometry of the spot chrome ───────────────────────────────────
def test_the_credit_and_approved_watermark_stay_inside_the_frame():
    """Lock the accepted small header mark plus translucent centre watermark."""
    assert "float(_lim.shape[0])" in SPOT and "float(fig.dpi)" in SPOT
    assert "_right30 = 0.982" in SPOT
    assert "_lx30 = _right30 - _lw30" in SPOT
    assert "fig.add_axes([_lx30, 0.958 - _lh30 / 2.0" in SPOT
    assert "ax.inset_axes([0.40, 0.30, 0.20, 0.38]" in SPOT
    assert 'alpha=0.10, interpolation="lanczos", resample=True' in SPOT
    assert "0.990 - _lw30" not in SPOT


def test_the_panel_leaves_a_column_for_the_trade_box():
    """R99q33g: the panel is back near its old reach — «حاشیه چارت پشت قیمت
    رو سریع به حالت قبلی برگردون» + «این جا رو به چارت اضافه کن». The dead
    white column of R99q31b (0.826) is gone, but a narrow strip remains for
    the trade box AND the live price tag (never over the candles)."""
    # R99q35: the dead white column is GONE — the panel runs to the canvas
    # edge and the price ladder is printed inside it (his 10-20).
    assert "right=SPOT_PANEL_RIGHT" in SPOT
    assert "right=0.870" not in SPOT
    assert "right=0.826" not in SPOT            # the dead column is retired
    assert "right=0.952" not in SPOT            # and the edge-cramped one too


def test_the_unique_id_is_drawn_and_sits_clear_of_the_time_axis():
    assert 'f"ID  {uid}"' in SPOT
    # 2026-10-28 user law: footer/UID move slightly lower so they remain
    # separated from the time-axis labels.
    assert 'fig.text(0.020, 0.026, f"ID  {uid}"' in SPOT
    assert 'uid=str((candidate.metadata or {}).get("public_code")' in MSG
