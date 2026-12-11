"""
Dedicated Pattern & Trendline Engine for SPOT and Macro Charts.
Calibrated 100% to Authentic VIVA SIGNALS PRO Standards:
1. Strict G1 Law (Chart = Trade):
   Renders the EXACT geometry, pattern type, and pivot anchors detected by the trading engine
   (TRIANGLE_ASCENDING, TRIANGLE_SYMMETRICAL, FLAG_BULL, FLAG_BEAR, WEDGE, TRENDLINE, etc.).
   Zero disconnected OLS hallucinations.
2. Live Market Centric Zoom:
   Frames from the actual pattern origin (first anchor point), eliminating stale months-old candles.
   The active live structure fills the full width of the canvas.
3. Maximum Canvas Utilization (Tight Margins):
   Left & Right borders minimized via subplots_adjust, dedicating >92% of space to candles.
4. Crisp High-Resolution Rendering:
   DPI increased to 180 for razor-sharp TradingView aesthetics.
5. Exact Tehran Clock & Single Clean Price Tag:
   Displays precise Tehran date and time under youngest candle.
   Clean, single-value live price pill on the price axis without colliding labels.
6. Honest Directional Measured Move:
   Bullish breakouts show upward green target box.
   Bearish breakdowns show downward breakdown guide (never a fantasy long box on a breakdown alert!).
"""
from __future__ import annotations
import os
import io
import math
from functools import lru_cache
from datetime import datetime
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as patches
import matplotlib.image as mpimg
from matplotlib.ticker import FuncFormatter, LogLocator, MaxNLocator, FixedLocator

from analysis.render_contract import (
    STRUCTURE_LINE_WIDTH, chart_render_dpi, projection_solid_end,
)
from analysis.spot_adapter import SPOT_PUBLIC_GEOMETRY_CONTRACTS


# The clean transparent 4× mark is the approved chart asset.  The older
# ``logo-master`` source contains its generator signature in a corner and made
# the small Telegram header look dirty after downsampling.
SPOT_MASTER_LOGO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "assets", "vivasignals-logo@4x.png")

# APT reference contract measured directly from Ref.png (2304×1296):
# gradient panel x=37..2294 and y=132..1187.  These normalized edges reproduce
# that exact price-panel footprint; the right-side price labels remain inside
# the gradient instead of stealing chart width.
SPOT_PRICE_AXIS_RIGHT = 0.9955
SPOT_PRICE_PANEL_BOTTOM = 0.084
# Owner 2026-12-02: «کیفیت لوگو باید درست بشه و بالا بره» — the whole credit
# block (mark + brand line) moves ~2 cm in from the right edge and the mark is
# drawn bigger and sharper: 2 cm on the 40 cm canvas is 0.05 of the width.
# one trace line per (symbol, tf, reason) per process: the 2026-12-02 log showed
# the SAME rejection printed 37 times, which is pure log/CPU churn.
_BAND_LAW_TRACED: set = set()

# Fail-closed public composition contract.  These are measured on the exact
# log-price panel selected for publication, before a figure is allocated:
# - the accepted 27 Nov owner contract gives the visible tape (candles plus its
#   small 4%/5% breathing margins) AT LEAST 60% of that panel; a far target is
#   clipped rather than shrinking real price history into a thin strip;
# - the widest two-edge separation is at most 40%, matching the measured
#   35–40% reference channels.  A rejected pair is never downgraded by the
#   renderer because geometry ownership remains detector-side.
SPOT_TAPE_MIN_FRACTION = 0.60
# Compatibility name retained for imports from the intervening 4 Dec build.
SPOT_CANDLE_CLUSTER_MAX_FRACTION = SPOT_TAPE_MIN_FRACTION
SPOT_PATTERN_BAND_MAX_FRACTION = 0.40
SPOT_CHANNEL_RECTANGLE_BAND_MAX_FRACTION = 0.40

SPOT_HEADER_RIGHT = 0.926
SPOT_HEADER_AXIS_GAP_CM = 0.0  # retained as a compatibility name; no forced gap
SPOT_HEADER_LOGO_WIDTH = 0.042
SPOT_HEADER_LOGO_HEIGHT = 0.078
SPOT_HEADER_LOGO_Y = 0.917
SPOT_HEADER_LOGO_MAX_PX = 220   # real-pixel ceiling for the downscale
SPOT_HEADER_TEXT_GAP = 0.015
SPOT_PRICE_LABEL_PAD_POINTS = -34.0
SPOT_LIVE_PILL_AXES_X = 0.968

# Owner 2026-12-04: these are physical PNG distances, not screenshot guesses.
# The production source is 16×9 inches at the shared 144-DPI ceiling.  The live
# wick must sit at least 2 cm above the time axis and 2.5–3 cm left of the price
# axis on both short-term and macro canvases.
SPOT_FIG_WIDTH_IN = 16.0
SPOT_FIG_HEIGHT_IN = 9.0
SPOT_PRICE_PANEL_TOP = 0.898
SPOT_LIVE_TIME_GAP_MIN_CM = 2.0
SPOT_LIVE_PRICE_GAP_MIN_CM = 2.5
SPOT_LIVE_PRICE_GAP_MAX_CM = 3.0
SPOT_LIVE_PRICE_GAP_TARGET_CM = 2.75
SPOT_FUTURE_DRAW_FRACTION = 0.96

# Confirmed position details occupy the empty future strip inside the same
# gradient panel, opposite the integrated volume histogram.
SPOT_TRADE_CARD_WIDTH = 0.086
SPOT_TRADE_CARD_X = SPOT_PRICE_AXIS_RIGHT - SPOT_TRADE_CARD_WIDTH
SPOT_TRADE_CARD_Y = 0.102
SPOT_TRADE_CARD_ROW_HEIGHT = 0.0172


SPOT_LOGO_MASTER_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "assets", "vivasignals-logo-master.png")


_SPOT_TIP_FRACTION = None      # measured once from the asset's alpha, cached


def _spot_watermark_image():
    """Load the native approved raster for the large centre watermark.

    Deliberately not cached: the full-resolution array is needed only while one
    serialized chart is rendered and can be released with its closed figure.
    The small header mark has its own cached, output-sized pipeline below.
    """
    return mpimg.imread(SPOT_MASTER_LOGO_PATH)


def _spot_logo_tip_fraction() -> float:
    """Vertical centre of the mark's LEFT sharp tip, as a fraction of its height.

    Owner 2026-12-03 («نام من و برند دقیقا باید مقابل نوک تیز کناری لوگو
    باشه»): the brand line must face that tip exactly, so the tip is MEASURED
    from the alpha channel of the real asset instead of being assumed to be the
    middle of the bounding box.
    """
    global _SPOT_TIP_FRACTION
    if _SPOT_TIP_FRACTION is not None:
        return _SPOT_TIP_FRACTION
    try:
        import numpy as np
        from PIL import Image as _Image
        source = SPOT_LOGO_MASTER_PATH if os.path.isfile(SPOT_LOGO_MASTER_PATH) \
            else SPOT_MASTER_LOGO_PATH
        alpha = np.asarray(_Image.open(source).convert("RGBA"))[..., 3]
        solid = alpha > 60
        cols = np.where(solid.any(axis=0))[0]
        tip_col = int(cols.min())
        rows = np.where(solid[:, tip_col:tip_col + 3].any(axis=1))[0]
        tip = float(rows.mean()) / float(alpha.shape[0])
        _SPOT_TIP_FRACTION = tip
    except Exception:
        _SPOT_TIP_FRACTION = 0.5
    return _SPOT_TIP_FRACTION


@lru_cache(maxsize=1)
def _spot_logo_image():
    """Header mark at the highest real resolution the canvas can show.

    Owner 2026-12-02 («کیفیت لوگو باید درست بشه و بالا بره»): the @4x asset is
    downsampled *once*, with PIL Lanczos in two steps, to the exact pixel box it
    will occupy (≈97 px) and the result is what matplotlib imshow receives — so
    the backend never resamples it again. Falls back to the approved @4x file.

    Owner 2026-12-03 («لوگو هم شفاف بشه و از گل‌آلود بودن در بیاد»): the asset's
    fully transparent pixels still carried a DARK OLIVE colour (measured mean
    RGB 36/30/19), so every edge pixel that Lanczos blended with them came out
    muddy — the mark read as a blurry gold blob. Each transparent pixel now
    inherits the nearest real colour (alpha-weighted flood through the image),
    so downscaling mixes gold with gold. The sharpen pass is also gentler
    (percent 90, threshold 3) because the previous 140/2 amplified exactly that
    edge noise.
    """
    try:
        from io import BytesIO
        from PIL import Image, ImageEnhance, ImageFilter
        source = SPOT_LOGO_MASTER_PATH if os.path.isfile(SPOT_LOGO_MASTER_PATH) \
            else SPOT_MASTER_LOGO_PATH
        src = Image.open(source).convert("RGBA")
        alpha0 = src.split()[3].point(lambda v: 255 if v > 8 else 0)
        box = alpha0.getbbox()
        if box:
            src = src.crop(box)
        # ── de-veil: transparent pixels take their neighbours' real colour ──
        try:
            import numpy as _np
            arr = _np.asarray(src).astype(_np.float32)
            rgb, alpha = arr[..., :3].copy(), arr[..., 3]
            todo = alpha < 250
            if todo.any():
                known = _np.where((alpha >= 250)[..., None], rgb, 0.0)
                weight = (alpha >= 250).astype(_np.float32)
                for _ in range(12):          # alpha-weighted colour diffusion
                    if not todo.any():
                        break
                    acc = _np.zeros_like(rgb)
                    wsum = _np.zeros_like(weight)
                    for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1),
                                   (1, 1), (1, -1), (-1, 1), (-1, -1)):
                        acc += _np.roll(_np.roll(known, dy, axis=0), dx, axis=1)
                        wsum += _np.roll(_np.roll(weight, dy, axis=0), dx, axis=1)
                    fill = wsum > 0
                    got = acc[fill] / wsum[fill][:, None]
                    rgb[fill] = got
                    known = _np.where(fill[..., None], rgb, known)
                    weight = _np.where(fill, 1.0, weight)
                    todo = todo & ~fill
            src = Image.fromarray(
                _np.dstack([_np.clip(rgb, 0, 255), alpha]).astype(_np.uint8),
                mode="RGBA")
        except Exception:
            pass
        dpi = chart_render_dpi("SPOT_CHART_DPI")
        tw = max(8, int(round(SPOT_HEADER_LOGO_WIDTH * 16.0 * dpi)))
        th = max(8, int(round(SPOT_HEADER_LOGO_HEIGHT * 9.0 * dpi)))
        cap = SPOT_HEADER_LOGO_MAX_PX
        scale = min(tw / src.width, th / src.height, cap / max(src.width, src.height))
        new = (max(1, int(round(src.width * scale))),
               max(1, int(round(src.height * scale))))
        # ONE Lanczos step, then a TIGHT unsharp mask. Tested against the
        # alternatives: a two-step "image ladder" plus a wide 1.0-radius mask
        # (percent 140/90) softens the gold facets and leaves a halo, which is
        # exactly the «گل‌آلود» look he rejected. Radius 0.6 / percent 160 /
        # threshold 0 keeps the facet separation without the halo.
        mark = src.resize(new, Image.LANCZOS)
        rgb = mark.convert("RGB").filter(
            ImageFilter.UnsharpMask(radius=0.6, percent=160, threshold=0))
        rgb = ImageEnhance.Contrast(rgb).enhance(1.10)
        rgb = ImageEnhance.Color(rgb).enhance(1.06)
        mark = Image.merge("RGBA", (*rgb.split(), mark.split()[3]))
        buf = BytesIO()
        mark.save(buf, format="PNG")
        buf.seek(0)
        return mpimg.imread(buf)
    except Exception:
        return mpimg.imread(SPOT_MASTER_LOGO_PATH)


def _spot_header_credit_positions(fig_width_inches: float) -> tuple[float, float]:
    """Return ``(logo_left, brand_text_right)`` in figure coordinates."""
    del fig_width_inches  # layout is figure-normalized and aspect-calibrated
    logo_left = SPOT_HEADER_RIGHT - SPOT_HEADER_LOGO_WIDTH
    brand_right = logo_left - SPOT_HEADER_TEXT_GAP
    return float(logo_left), float(brand_right)


def _spot_draw_live_time_tag(fig, price_ax, volume_ax, n: int, text: str):
    """Draw the black Tehran tag on the time axis at the newest candle."""
    del volume_ax
    try:
        pixel_x = price_ax.transData.transform(
            (max(0, int(n) - 1), float(price_ax.get_ylim()[0])))[0]
        figure_x = float(fig.transFigure.inverted().transform((pixel_x, 0))[0])
        figure_x = max(0.62, min(0.91, figure_x))
    except Exception:
        figure_x = 0.826
    clean = str(text or "").replace("LIVE:", "").replace("(Tehran)", "").strip()
    return fig.text(
        figure_x, 0.052, f" {clean} ",
        color='#FFFFFF', fontsize=8.2, fontweight='bold',
        ha='right', va='center', clip_on=False,
        bbox=dict(boxstyle='round,pad=0.26', facecolor='#000000',
                  edgecolor='none', linewidth=0.0),
        zorder=20,
    )


def _spot_target_box_bars(n: int) -> int:
    """Exact CryptoCove measured-move width: sixteen candle columns.

    The detector window may grow for macro geometry, but target-box width is a
    visual contract and must not stretch with that history depth.
    """
    _ = n
    return 16


def _spot_plain_box_geometry(n: int, entry: float, target: float) -> tuple[float, float, float, float]:
    """Plain CryptoCove rectangle with no arrow, midline or internal text."""
    start = float(max(0, int(n) - 1))
    end = start + float(_spot_target_box_bars(n))
    return start, end, float(entry), float(target)


def spot_public_spacing_plan(n: int, live_low: float, y_min: float,
                             y_max: float, *, dpi: int = None,
                             tape_low: float = None,
                             tape_high: float = None) -> dict:
    """Return x/y limits and exact production-PNG spacing diagnostics.

    Pixel distances follow the same normalized panel bounds used by matplotlib.
    Horizontal space is fixed to 2.75 cm (inside the required 2.5–3 cm band).
    When the live wick needs more floor room, the viewport first expands; at the
    accepted 60% tape limit it shifts downward and clips more of a far bullish
    target instead of violating either physical spacing or tape readability.
    """
    render_dpi = int(dpi or chart_render_dpi("SPOT_CHART_DPI"))
    count = max(2, int(n or 0))
    live_x = float(count - 1)
    x_left = -1.0
    panel_width_px = ((SPOT_PRICE_AXIS_RIGHT - 0.016)
                      * SPOT_FIG_WIDTH_IN * render_dpi)
    panel_height_px = ((SPOT_PRICE_PANEL_TOP - SPOT_PRICE_PANEL_BOTTOM)
                       * SPOT_FIG_HEIGHT_IN * render_dpi)
    price_gap_px = (SPOT_LIVE_PRICE_GAP_TARGET_CM / 2.54) * render_dpi
    x_fraction = price_gap_px / max(panel_width_px, 1.0)
    # fraction = (right-live)/(right-left), solved exactly for right.
    x_right = (live_x - x_fraction * x_left) / max(1e-9, 1.0 - x_fraction)

    lower = max(float(y_min), 1e-12)
    upper = max(float(y_max), lower * (1.0 + 1e-9))
    wick = max(float(live_low), lower * (1.0 + 1e-12))
    min_time_px = (SPOT_LIVE_TIME_GAP_MIN_CM / 2.54) * render_dpi
    y_fraction = min(0.49, min_time_px / max(panel_height_px, 1.0))
    current_fraction = math.log(wick / lower) / max(math.log(upper / lower), 1e-12)
    if current_fraction + 1e-12 < y_fraction:
        # log(wick/lower) / log(upper/lower) = y_fraction
        log_lower = ((math.log(wick) - y_fraction * math.log(upper))
                     / max(1e-9, 1.0 - y_fraction))
        wanted_lower = min(lower, math.exp(log_lower) * (1.0 - 1e-12))

        # The 2 cm floor gap and the 60% tape floor are simultaneous laws.  If
        # adding empty space below would exceed the allowed total log span,
        # preserve that span and shift the viewport down (clipping only more of
        # a far upper target).  Never shift below the visible tape high.
        if tape_low is not None and tape_high is not None:
            natural_low, natural_high = _spot_candle_view_bounds(
                float(tape_low), float(tape_high))
            max_panel_log = math.log(natural_high / natural_low) / \
                SPOT_TAPE_MIN_FRACTION
            if math.log(upper / wanted_lower) > max_panel_log + 1e-12:
                required_lower = wick / math.exp(y_fraction * max_panel_log)
                shifted_lower = min(lower, required_lower) * (1.0 - 1e-12)
                shifted_upper = shifted_lower * math.exp(max_panel_log)
                raw_high = float(tape_high)
                if shifted_upper < raw_high:
                    shifted_upper = raw_high
                    shifted_lower = shifted_upper / math.exp(max_panel_log)
                lower, upper = shifted_lower, min(upper, shifted_upper)
            else:
                lower = wanted_lower
        else:
            lower = wanted_lower
    time_fraction = math.log(wick / lower) / max(math.log(upper / lower), 1e-12)
    time_gap_px = panel_height_px * time_fraction
    actual_price_gap_px = panel_width_px * (
        (x_right - live_x) / max(x_right - x_left, 1e-12))
    return {
        "x_left": float(x_left), "x_right": float(x_right),
        "y_min": float(lower), "y_max": float(upper),
        "live_x": float(live_x), "live_low": float(wick),
        "dpi": render_dpi,
        "png_width_px": int(round(SPOT_FIG_WIDTH_IN * render_dpi)),
        "png_height_px": int(round(SPOT_FIG_HEIGHT_IN * render_dpi)),
        "price_gap_px": float(actual_price_gap_px),
        "time_gap_px": float(time_gap_px),
        "price_gap_cm": float(actual_price_gap_px / render_dpi * 2.54),
        "time_gap_cm": float(time_gap_px / render_dpi * 2.54),
    }


def _spot_projection_display_x(values, n: int, x_right: float,
                               logical_horizon: float):
    """Map the future tail into the physical 2.75 cm strip.

    Historical candle coordinates stay untouched.  Callers drawing an equation
    must evaluate that equation on the returned DISPLAY coordinates as well;
    evaluating y on the old logical x while compressing x alone creates the
    visible post-live kink from the 5 Dec incident.
    """
    scalar = np.isscalar(values)
    xs = np.asarray([values] if scalar else values, dtype=float)
    live = float(max(0, int(n) - 1))
    horizon = max(1.0, float(logical_horizon))
    display_end = live + max(0.0, float(x_right) - live) * SPOT_FUTURE_DRAW_FRACTION
    mapped = xs.copy()
    future_mask = mapped > live
    mapped[future_mask] = live + np.minimum(
        (mapped[future_mask] - live) / horizon, 1.0) * (display_end - live)
    return float(mapped[0]) if scalar else mapped


def _spot_projected_line_xy(values, *, slope: float, intercept: float,
                            n: int, x_right: float,
                            logical_horizon: float):
    """One continuous log-linear rail on its actual display coordinates."""
    draw_x = _spot_projection_display_x(
        values, n, x_right, logical_horizon)
    draw_values = np.asarray([draw_x] if np.isscalar(draw_x) else draw_x,
                             dtype=float)
    draw_y = 10.0 ** (float(slope) * draw_values + float(intercept))
    if np.isscalar(draw_x):
        return float(draw_x), float(draw_y[0])
    return draw_values, draw_y


def _spot_candle_view_bounds(data_low: float, data_high: float,
                             max_fraction: float = SPOT_TAPE_MIN_FRACTION
                             ) -> tuple[float, float]:
    """Natural owner-approved tape bounds; never manufacture empty log space.

    ``max_fraction`` is retained only for call compatibility with the rejected
    4 Dec implementation.  The accepted contract controls far targets in
    :func:`_spot_target_view_bound`; a target may not alter this base view.
    """
    _ = max_fraction
    low = max(float(data_low) * 0.96, 1e-12)
    high = max(float(data_high) * 1.05, low * (1.0 + 1e-9))
    return low, high


def _spot_target_view_bound(data_low: float, data_high: float,
                            target: float, direction: str) -> tuple[float, bool]:
    """Fit an honest target while preserving >=60% of the log-price canvas.

    A wide historical tape can show a nearby target in full.  A genuinely far
    destination is still reported, but only its off-canvas remainder is clipped
    so real candles never collapse into the empty 2–20× price space seen in the
    incident charts.  This is the owner-accepted 9b3 contract.
    """
    lo = max(float(data_low) * 0.96, 1e-12)
    hi = max(float(data_high) * 1.05, lo * (1.0 + 1e-9))
    raw_target = max(float(target), 1e-12)
    data_span = max(math.log(hi / lo), 1e-9)
    max_total_span = data_span / SPOT_TAPE_MIN_FRACTION
    if str(direction or "").upper() in {"DOWN", "SHORT", "BEAR"}:
        wanted = min(lo, raw_target * 0.90)
        floor = hi / math.exp(max_total_span)
        return max(wanted, floor), bool(wanted < floor)
    wanted = max(hi, raw_target * 1.07)
    ceiling = lo * math.exp(max_total_span)
    return min(wanted, ceiling), bool(wanted > ceiling)


def _spot_price_label(value: float) -> str:
    v = float(value)
    if v >= 1000:
        return f"{v:,.2f}"
    if v >= 10:
        return f"{v:,.3f}".rstrip("0").rstrip(".")
    if v >= 0.1:
        return f"{v:.4f}".rstrip("0").rstrip(".")
    if v >= 0.01:
        return f"{v:.5f}".rstrip("0").rstrip(".")
    return f"{v:.6f}".rstrip("0").rstrip(".")


def _spot_positive_price(value) -> float:
    try:
        out = float(value or 0.0)
        return out if math.isfinite(out) and out > 0 else 0.0
    except Exception:
        return 0.0


def _spot_confirmed(candidate, confirmed: bool) -> bool:
    status = str(getattr(candidate, "status", "") or "").upper()
    return bool(confirmed) or status.split(".")[-1] == "CONFIRMED"


def _spot_command_price(line: dict, x: float) -> float:
    try:
        if (line.get("log_fit") and line.get("log_slope") is not None
                and line.get("log_intercept") is not None):
            return _spot_positive_price(
                10.0 ** (float(line["log_slope"]) * float(x)
                         + float(line["log_intercept"])))
        if line.get("slope") is not None and line.get("intercept") is not None:
            return _spot_positive_price(
                float(line["slope"]) * float(x) + float(line["intercept"]))
    except Exception:
        pass
    return 0.0


def _spot_public_composition_metrics(pattern: dict, frame: pd.DataFrame,
                                     start_idx: int = 0, *, viewport=None,
                                     drawn_lines=None) -> dict:
    """Measure candles and exact drawn geometry against the final log viewport.

    ``viewport`` is the renderer's final ``(y_min, y_max)``.  ``drawn_lines``
    may supply the translated detector equations through their real projected
    terminals.  Neither path trims, refits, or converts a rejected pair into a
    single rail.
    """
    result = {
        "allowed": False, "reason": "SPOT_COMPOSITION_UNMEASURABLE",
        "tape_fraction": None, "cluster_fraction": None,
        "band_fraction": None,
        "tape_floor": SPOT_TAPE_MIN_FRACTION,
        # Compatibility field: consumers written during the rejected ceiling
        # implementation still parse this key; its value is now the floor.
        "cluster_cap": SPOT_TAPE_MIN_FRACTION,
        "band_cap": SPOT_PATTERN_BAND_MAX_FRACTION,
    }
    try:
        if frame is None or len(frame) < 2 or not isinstance(pattern, dict):
            return result
        n = int(len(frame))
        visible_start = max(0, min(n - 2, int(start_idx or 0)))
        visible = frame.iloc[visible_start:]
        cluster_low = float(visible["low"].astype(float).min())
        cluster_high = float(visible["high"].astype(float).max())
        if not (cluster_high > cluster_low > 0):
            return result

        tape_low, tape_high = _spot_candle_view_bounds(
            cluster_low, cluster_high)
        if viewport is None:
            panel_low, panel_high = tape_low, tape_high
        else:
            panel_low, panel_high = [float(value) for value in viewport]
        if not (panel_high > panel_low > 0
                and panel_low <= cluster_low and panel_high >= cluster_high):
            result["reason"] = "SPOT_FINAL_VIEWPORT_DOES_NOT_CONTAIN_CANDLES"
            return result
        panel_log = math.log(panel_high / panel_low)
        if not math.isfinite(panel_log) or panel_log <= 0:
            return result
        raw_cluster_fraction = math.log(cluster_high / cluster_low) / panel_log
        # The accepted 60% law includes the small framing margins used by the
        # original renderer.  It is a FLOOR: too much empty log space fails.
        tape_fraction = min(1.0, math.log(tape_high / tape_low) / panel_log)

        command_lines = [line for line in (pattern.get("lines") or [])
                         if isinstance(line, dict)]
        lines = [line for line in (drawn_lines or command_lines)
                 if isinstance(line, dict)]
        evidence = [int(value) for line in command_lines
                    for value in (line.get("touch_indices") or [])
                    if 0 <= int(value) < n]
        x0 = int(pattern.get("x0") if pattern.get("x0") is not None
                 else (min(evidence) if evidence else visible_start))
        x1 = int(pattern.get("x1") if pattern.get("x1") is not None
                 else (max(evidence) if evidence else n - 1))
        x0 = max(visible_start, min(n - 1, x0))
        x1 = max(x0, min(n - 1, x1))

        family = str(pattern.get("law_slug") or pattern.get("type") or "").upper()
        band_cap = (SPOT_CHANNEL_RECTANGLE_BAND_MAX_FRACTION
                    if ("CHANNEL" in family or "RECTANGLE" in family)
                    else SPOT_PATTERN_BAND_MAX_FRACTION)
        band_fraction = None
        highs = [line for line in lines
                 if str(line.get("side") or "").upper() == "HIGH"]
        lows = [line for line in lines
                if str(line.get("side") or "").upper() == "LOW"]
        if len(command_lines) >= 2 and not (highs and lows):
            result.update({
                "reason": "SPOT_PATTERN_PAIR_UNMEASURABLE",
                "tape_fraction": float(tape_fraction),
                "cluster_fraction": float(tape_fraction),
                "raw_cluster_fraction": float(raw_cluster_fraction),
                "band_cap": float(band_cap), "panel_log": float(panel_log),
            })
            return result
        if highs and lows:
            if drawn_lines:
                overlap_start = max(float(line.get("x_start", 0.0))
                                    for line in highs + lows)
                overlap_end = min(float(line.get("terminal", n - 1))
                                  for line in highs + lows)
            else:
                overlap_start = max(
                    [float(x0)] + [float(line.get("x0") or x0)
                                   for line in highs + lows])
                overlap_end = min(
                    [float(x1)] + [float(line.get("x1")
                                          if line.get("x1") is not None else x1)
                                   for line in highs + lows])
            if overlap_end <= overlap_start:
                result.update({
                    "reason": "SPOT_PATTERN_EDGES_DO_NOT_OVERLAP",
                    "tape_fraction": float(tape_fraction),
                    "cluster_fraction": float(tape_fraction),
                    "raw_cluster_fraction": float(raw_cluster_fraction),
                    "band_cap": float(band_cap), "panel_log": float(panel_log),
                })
                return result
            widest = 0.0
            for x in np.linspace(overlap_start, overlap_end, 65):
                if drawn_lines:
                    upper = max(10.0 ** (float(line["slope"]) * float(x)
                                         + float(line["intercept"]))
                                for line in highs)
                    lower = min(10.0 ** (float(line["slope"]) * float(x)
                                         + float(line["intercept"]))
                                for line in lows)
                else:
                    upper = max(_spot_command_price(line, float(x))
                                for line in highs)
                    lower_values = [_spot_command_price(line, float(x))
                                    for line in lows]
                    lower_values = [value for value in lower_values if value > 0]
                    lower = min(lower_values) if lower_values else 0.0
                if not (upper > lower > 0):
                    result.update({
                        "reason": "SPOT_PATTERN_EDGE_ORDER_INVALID",
                        "tape_fraction": float(tape_fraction),
                        "cluster_fraction": float(tape_fraction),
                        "raw_cluster_fraction": float(raw_cluster_fraction),
                        "band_cap": float(band_cap), "panel_log": float(panel_log),
                    })
                    return result
                widest = max(widest, math.log(upper / lower))
            band_fraction = widest / panel_log

        reason = "OK"
        allowed = True
        if tape_fraction + 1e-9 < SPOT_TAPE_MIN_FRACTION:
            reason = "SPOT_TAPE_UNDER_60_PERCENT"
            allowed = False
        elif band_fraction is not None and band_fraction > band_cap + 1e-9:
            reason = "SPOT_PATTERN_BAND_OVER_LIMIT"
            allowed = False
        result.update({
            "allowed": allowed, "reason": reason,
            "tape_fraction": float(tape_fraction),
            "cluster_fraction": float(tape_fraction),
            "raw_cluster_fraction": float(raw_cluster_fraction),
            "band_fraction": (float(band_fraction)
                              if band_fraction is not None else None),
            "band_cap": float(band_cap), "panel_log": float(panel_log),
            "viewport_low": float(panel_low), "viewport_high": float(panel_high),
            "x0": int(x0), "x1": int(x1),
        })
        return result
    except Exception as exc:
        result["reason"] = f"SPOT_COMPOSITION_ERROR:{type(exc).__name__}"
        return result


def _spot_geometry_measured_target(pattern: dict, reference_level: float,
                                   direction: str) -> float:
    """Plain measured move from the exact two-edge command at its live end."""
    try:
        lines = [line for line in ((pattern or {}).get("lines") or [])
                 if isinstance(line, dict)]
        highs = [line for line in lines
                 if str(line.get("side") or "").upper() == "HIGH"]
        lows = [line for line in lines
                if str(line.get("side") or "").upper() == "LOW"]
        if not highs or not lows:
            return 0.0
        all_lines = highs + lows
        overlap_start = max(float(line.get("x0") or 0.0) for line in all_lines)
        overlap_end = min(float(line.get("x1") or overlap_start)
                          for line in all_lines)
        x = max(overlap_start, overlap_end)
        high = max(_spot_command_price(line, x) for line in highs)
        low_values = [_spot_command_price(line, x) for line in lows]
        low_values = [value for value in low_values if value > 0]
        low = min(low_values) if low_values else 0.0
        if not (high > low > 0):
            return 0.0
        width = high - low
        ref = _spot_positive_price(reference_level)
        if ref <= 0:
            return 0.0
        if str(direction or "").upper() in {"DOWN", "SHORT", "BEAR"}:
            arithmetic = ref - width
            if arithmetic > ref * 0.05:
                return arithmetic
            # A linear move can cross zero on a broad log chart.  Its ratio
            # mirror remains positive and is capped only against absurd data.
            ratio = min(4.0, max(1.005, high / low))
            return ref / ratio
        return ref + width
    except Exception:
        return 0.0


def _spot_long_box_ceiling(md: dict, pattern: dict, candidate,
                           confirmed: bool, upper_level: float) -> float:
    """Furthest honest bullish destination carried by this exact geometry.

    The old renderer stopped at the nearest overhead pivot, which produced the
    tiny DYDX-style square even when the detector measured a full move and the
    confirmed card carried TP3 much higher.  Geometry target and confirmed TP3
    are immutable inputs, not invented visual padding; the rectangle now ends
    at their furthest valid level so its height agrees with the position card.
    """
    values = [
        _spot_positive_price((md or {}).get("spot_box_top")),
        _spot_positive_price((md or {}).get("spot_box_target")),
        _spot_positive_price((pattern or {}).get("target_price")),
        _spot_geometry_measured_target(
            pattern or {}, upper_level, "LONG"),
    ]
    if _spot_confirmed(candidate, confirmed):
        ladder = ((md or {}).get("target_ladder")
                  if isinstance((md or {}).get("target_ladder"), dict) else {})
        values.extend(_spot_positive_price(value)
                      for value in (ladder.get("targets") or []))
        values.extend((
            _spot_positive_price(getattr(candidate, "tp1", 0.0)),
            _spot_positive_price(getattr(candidate, "tp2", 0.0)),
        ))
    valid = [value for value in values
             if value > float(upper_level) * 1.005]
    return max(valid) if valid else 0.0


def _spot_short_box_floor(md: dict, pattern: dict, candidate,
                          confirmed: bool, lower_level: float) -> float:
    """Mirror of the bullish resolver for a real bearish measured move."""
    values = [
        _spot_positive_price((md or {}).get("spot_box_bottom")),
        _spot_positive_price((md or {}).get("spot_box_target")),
        _spot_positive_price((pattern or {}).get("target_price")),
        _spot_geometry_measured_target(
            pattern or {}, lower_level, "SHORT"),
    ]
    if _spot_confirmed(candidate, confirmed):
        ladder = ((md or {}).get("target_ladder")
                  if isinstance((md or {}).get("target_ladder"), dict) else {})
        values.extend(_spot_positive_price(value)
                      for value in (ladder.get("targets") or []))
        values.extend((
            _spot_positive_price(getattr(candidate, "tp1", 0.0)),
            _spot_positive_price(getattr(candidate, "tp2", 0.0)),
        ))
    valid = [value for value in values
             if 0 < value < float(lower_level) * 0.995]
    return min(valid) if valid else 0.0


def _spot_trade_rows(candidate, confirmed: bool) -> tuple[str, list[tuple[str, float, str]]]:
    """Immutable confirmed trade ladder for the ASTER-style corner card."""
    if not _spot_confirmed(candidate, confirmed):
        return "", []
    md = getattr(candidate, "metadata", None) or {}
    direction = str(getattr(candidate, "direction", "LONG") or "LONG").upper()
    is_short = "SHORT" in direction or direction in {"DOWN", "BEAR", "BEARISH", "SELL"}
    tag = "SHORT" if is_short else "LONG"

    rows: list[tuple[str, float, str]] = []
    entry = _spot_positive_price(getattr(candidate, "planned_entry", 0.0))
    stop = _spot_positive_price(getattr(candidate, "sl", 0.0))
    if entry:
        rows.append(("ENTRY", entry, "#26A69A"))
    if stop:
        rows.append(("STOP", stop, "#EF5350"))

    ladder = md.get("target_ladder") if isinstance(md.get("target_ladder"), dict) else {}
    targets = [_spot_positive_price(value) for value in (ladder.get("targets") or [])]
    targets = [value for value in targets if value]
    if not targets:
        first = _spot_positive_price(getattr(candidate, "tp1", 0.0))
        final = _spot_positive_price(getattr(candidate, "tp2", 0.0))
        if first:
            rows.append(("TP1", first, "#2E7D32"))
        if final and abs(final - first) > max(1e-12, final * 1e-10):
            rows.append(("TP3", final, "#2E7D32"))
        return tag, rows
    for index, value in enumerate(targets[:3], start=1):
        rows.append((f"TP{index}", value, "#2E7D32"))
    return tag, rows


def _spot_draw_trade_card(fig, candidate, confirmed: bool):
    """One compact card in the lower-right future strip, beside volume."""
    tag, rows = _spot_trade_rows(candidate, confirmed)
    if not rows:
        return None
    row_h = SPOT_TRADE_CARD_ROW_HEIGHT
    box_x, box_w, box_y = (SPOT_TRADE_CARD_X, SPOT_TRADE_CARD_WIDTH,
                           SPOT_TRADE_CARD_Y)
    box_h = row_h * len(rows) + 0.022
    card = patches.Rectangle(
        (box_x, box_y), box_w, box_h,
        transform=fig.transFigure, facecolor="#FFFFFF",
        edgecolor="#D8D2C2", linewidth=0.9, alpha=0.96, zorder=13)
    fig.patches.append(card)
    fig.text(box_x + 0.009, box_y + box_h - 0.011,
             f"TRADE  ·  {tag}", fontsize=7.6, fontweight="bold",
             color="#4A4640", ha="left", va="center", zorder=14)
    for row_index, (label, value, color) in enumerate(rows):
        yy = box_y + box_h - 0.027 - row_index * row_h
        fig.patches.append(patches.Rectangle(
            (box_x + 0.007, yy - 0.0065), 0.008, 0.013,
            transform=fig.transFigure, facecolor=color,
            edgecolor="none", zorder=14))
        fig.text(box_x + 0.020, yy, label, fontsize=7.8,
                 fontweight="bold", color=color, ha="left",
                 va="center", zorder=14)
        fig.text(box_x + box_w - 0.008, yy, _spot_price_label(value),
                 fontsize=8.2, fontweight="bold", color="#1F2328",
                 ha="right", va="center", zorder=14)
    return card


def _spot_render_start(frame: pd.DataFrame, pattern: dict,
                       minimum_bars: int = 125,
                       context_fraction: float = 0.10) -> int:
    """Geometry-owned display start with a density floor and no fixed cap.

    Every defining anchor stays visible.  Left context is ten percent of the
    remaining tape (at least fourteen bars), which gives macro structures room
    without forcing a local 150-bar winner to render its entire search tape.
    ``minimum_bars`` is a *floor* on visible density, never a maximum.
    """
    try:
        n = int(len(frame))
        if n <= 0:
            return 0
        floor = max(1, min(n, int(minimum_bars or 125)))
        times = (pd.to_datetime(frame["timestamp"], utc=True)
                 if "timestamp" in frame.columns else None)
        anchors = []
        try:
            _pattern_x0 = int((pattern or {}).get("x0"))
            if 0 <= _pattern_x0 < n:
                anchors.append(_pattern_x0)
        except (TypeError, ValueError):
            pass
        for line in list((pattern or {}).get("lines") or []):
            # Keep every real evidence contact visible.  ``points`` are only
            # the immutable defining pair; a valid third/fourth contact can be
            # earlier and must not disappear merely because a later exact pair
            # defines the same equation.
            try:
                _line_x0 = int(line.get("x0"))
                if 0 <= _line_x0 < n:
                    anchors.append(_line_x0)
            except (TypeError, ValueError):
                pass
            for raw_idx in (line.get("touch_indices") or []):
                try:
                    idx = int(raw_idx)
                except (TypeError, ValueError):
                    continue
                if 0 <= idx < n:
                    anchors.append(idx)
            for point in (line.get("points") or []):
                if not isinstance(point, dict):
                    continue
                mapped = None
                raw_ts = point.get("timestamp") or point.get("ts")
                if raw_ts is not None and times is not None:
                    want = pd.Timestamp(raw_ts)
                    want = (want.tz_localize("UTC") if want.tzinfo is None
                            else want.tz_convert("UTC"))
                    hits = times[times == want]
                    if len(hits):
                        mapped = int(hits.index[0])
                if mapped is None and point.get("index") is not None:
                    idx = int(point["index"])
                    if 0 <= idx < n:
                        mapped = idx
                if mapped is not None:
                    anchors.append(mapped)
        if not anchors:
            return max(0, n - floor)
        earliest = min(anchors)
        context = max(14, int(math.ceil(
            max(0.0, float(context_fraction)) * (n - earliest))))
        geometry_start = max(0, earliest - context)
        return min(geometry_start, max(0, n - floor))
    except Exception:
        return max(0, len(frame) - min(len(frame), 125))


def _spot_minimum_visible_bars(tf: str) -> int:
    """Display density floor by the user's four Spot horizons.

    Daily is deliberately local enough to show an early-October structure near
    live; 3d/1w still expand automatically to every macro evidence contact.
    The values are floors, never caps.
    """
    return {"4h": 125, "1d": 75, "3d": 125, "1w": 100}.get(
        str(tf or "").lower(), 125)


def _spot_context_fraction(tf: str) -> float:
    """Pre-pattern context without drowning the 3-day reference in old bars."""
    return 0.03 if str(tf or "").lower() == "3d" else 0.10


def _map_pattern_title(pat_type: str, pat_name_fa: str = "") -> str:
    pat_upper = str(pat_type or "").upper()
    mapping = {
        "TRIANGLE_ASCENDING": "Ascending Triangle",
        "TRIANGLE_DESCENDING": "Descending Triangle",
        "TRIANGLE_SYMMETRICAL": "Symmetrical Triangle",
        "FLAG_BULL": "Bull Flag",
        "FLAG_BEAR": "Bear Flag",
        "WEDGE_FALLING": "Falling Wedge",
        "WEDGE_RISING": "Rising Wedge",
        "CHANNEL_ASCENDING": "Ascending Channel",
        "CHANNEL_DESCENDING": "Descending Channel",
        "CHANNEL": "Parallel Channel",
        "TRENDLINE": "Major Trendline",
        "HEAD_AND_SHOULDERS": "Head & Shoulders",
        "INVERSE_H_AND_S": "Inverse H&S",
        "DOUBLE_TOP": "Double Top",
        "DOUBLE_BOTTOM": "Double Bottom"
    }
    for k, v in mapping.items():
        if k in pat_upper:
            return v
    if pat_name_fa:
        fa_map = {
            "مثلث صعودی": "Ascending Triangle",
            "مثلث متقارن": "Symmetrical Triangle",
            "مثلث نزولی": "Descending Triangle",
            "پرچم صعودی": "Bull Flag",
            "پرچم نزولی": "Bear Flag",
            "گوه صعودی": "Rising Wedge",
            "گوه نزولی": "Falling Wedge",
            "خط روند اصلی": "Major Trendline",
            "کانال صعودی": "Ascending Channel",
            "کانال نزولی": "Descending Channel"
        }
        for fk, fv in fa_map.items():
            if fk in pat_name_fa:
                return fv
    return pat_upper.replace("_", " ").title() or "Macro Structure"


_SPOT_BOX_TF_MULT = {"4h": 1.25, "1d": 1.75, "3d": 2.50, "1w": 3.00}


def _spot_box_target(upper_level: float, tf: str, ceiling=None) -> float:
    """10-10 (his spot-box law): the green box rides to the NEXT STRUCTURAL
    ceiling; only in virgin ATH air (no ceiling) does the TF-sized fallback
    apply — never a flat 25% for every timeframe. Pure (unit-tested)."""
    try:
        up = float(upper_level)
    except Exception:
        up = 0.0
    try:
        ce = float(ceiling or 0.0)
    except Exception:
        ce = 0.0
    if ce > up * 1.005:
        return ce
    mult = _SPOT_BOX_TF_MULT.get(str(tf or "").lower(), 1.25)
    return up * mult


def _spot_future_bars(n: int) -> int:
    """Projection tail with room for the target strip and confirmed trade card."""
    try:
        n = int(n)
    except Exception:
        n = 0
    return max(18, min(26, max(n, 0) // 6))


def _spot_engine_line_frame(line_info: dict, start_idx: int, frame_ts=None):
    """Translate the detector equation into the visible frame without refit.

    Spot detection commonly receives a tail view (for example 300 rows) while
    the renderer receives the deeper 460-row bundle.  Numeric indices therefore
    have different origins.  The immutable anchor timestamp supplies the exact
    translation: slope is unchanged and intercept is rebased through the
    detector's own wick-tip point.  Falling back to ``start_idx`` is retained
    only for legacy commands with no absolute timestamp.
    """
    try:
        li = line_info or {}
        s_idx = int(start_idx)
        x0f = int(li.get("x0", 0)) - s_idx
        if (li.get("log_fit") and li.get("log_slope") is not None
                and li.get("log_intercept") is not None):
            s = float(li.get("log_slope"))
            c = float(li.get("log_intercept"))
            points = [p for p in (li.get("points") or []) if isinstance(p, dict)]
            if points and frame_ts is not None:
                # Map one defining point at a time so an out-of-frame first
                # anchor can never be paired with the second anchor's x/price.
                for point in points:
                    mapped_x, mapped_y = _spot_map_pivots(
                        [point], list(frame_ts))
                    if not mapped_x or not mapped_y:
                        continue
                    src_idx = int(point.get("index"))
                    render_idx = int(mapped_x[0])
                    anchor_price = float(mapped_y[0])
                    # Exact coordinate translation, not a fit: the detector's
                    # own slope and defining anchor remain unchanged.
                    c_frame = math.log10(anchor_price) - s * render_idx
                    x0f = render_idx + (int(li.get("x0", src_idx)) - src_idx)
                    return (s, c_frame, x0f)
            return (s, c + s * s_idx, x0f)
        if li.get("slope") is not None and li.get("intercept") is not None:
            s = float(li.get("slope"))
            c = float(li.get("intercept"))
            # linear-space engine line, log-linearized at the frame start
            # (the chart axis is log; downstream box math is log-convention).
            y0 = s * float(s_idx) + c
            y1 = s * float(s_idx + 1) + c
            if y0 > 0 and y1 > 0 and y1 != y0:
                sl = math.log10(y1) - math.log10(y0)
                return (sl, math.log10(y0), x0f)
            if y0 > 0:
                return (0.0, math.log10(y0), x0f)
        return None
    except Exception:
        return None


def _spot_map_pivots(points, frame_ts):
    """10-11 (G2): pivot ts → frame x. Out-of-frame pivots are SKIPPED
    (never snapped to an edge). Pure (unit-tested)."""
    out_x, out_y = [], []
    try:
        ts = list(frame_ts or [])
        n = len(ts)
        if n < 2 or not points:
            return out_x, out_y
        t0 = pd.to_datetime(ts[0])
        t1 = pd.to_datetime(ts[-1])
        bar_sec = abs((t1 - t0).total_seconds()) / max(1, n - 1)
        bar_sec = bar_sec if bar_sec > 0 else 1.0
        for pt in points:
            try:
                pt_dt = pd.to_datetime((pt or {}).get("ts"))
                price = float((pt or {}).get("price"))
            except Exception:
                continue
            diffs = [abs((pd.to_datetime(t) - pt_dt).total_seconds())
                     for t in ts]
            j = int(np.argmin(diffs))
            if diffs[j] > 1.5 * bar_sec:
                continue
            out_x.append(j)
            out_y.append(price)
        return out_x, out_y
    except Exception:
        return out_x, out_y


def _spot_earliest_inframe(point_tses, frame_start, frame_end, bar_sec: float):
    """10-11 (G6): earliest pivot ts inside the frame (+-2 bars tolerance);
    stale/unparsable pivots are ignored so the zoom follows the VISIBLE
    pattern. None when nothing qualifies. Pure (unit-tested)."""
    try:
        t0 = pd.to_datetime(frame_start)
        t1 = pd.to_datetime(frame_end)
        tol = pd.Timedelta(seconds=2 * (float(bar_sec) if float(bar_sec) > 0 else 1.0))
        good = []
        for p in point_tses or []:
            try:
                pt = pd.to_datetime(p.get("ts") if isinstance(p, dict) else p)
            except Exception:
                continue
            if t0 - tol <= pt <= t1 + tol:
                good.append(pt)
        return min(good) if good else None
    except Exception:
        return None


def _spot_is_breakdown(stage: str, direction: str = "LONG") -> bool:
    """10-12 (his ONDO chart: the target box MUST be drawn): a bearish-NAMED
    shape (descending channel, falling wedge) still breaks UP for a LONG —
    the box is skipped ONLY on a real BREAK_DOWN stage (or a SHORT
    direction). Pure (unit-tested)."""
    try:
        if "BREAK_DOWN" in str(stage or "").upper():
            return True
        return str(direction or "LONG").upper() == "SHORT"
    except Exception:
        return False


def _spot_prepare_render_lines(pattern: dict, frame: pd.DataFrame,
                               start_idx: int, future: int) -> list[dict]:
    """Translate immutable detector equations before allocating a figure."""
    prepared = []
    n = int(len(frame))
    for line_info in (pattern.get("lines") or []):
        if not isinstance(line_info, dict):
            continue
        x_pts, _ = _spot_map_pivots(
            line_info.get("points") or [], list(frame["ts_dt"]))
        engine_line = _spot_engine_line_frame(
            line_info, start_idx, frame_ts=list(frame["ts_dt"]))
        if engine_line is None:
            continue
        slope_l, intercept_l, _x0f73 = engine_line
        if 0 <= _x0f73 < n:
            x_start = min([_x0f73] + x_pts) if x_pts else _x0f73
        elif len(x_pts) >= 2 and max(x_pts) > min(x_pts):
            x_start = min(x_pts)
        else:
            continue
        terminal = float(n + int(future) - 4)
        prepared.append({
            "slope": float(slope_l), "intercept": float(intercept_l),
            "side": line_info.get("side"), "x_start": float(x_start),
            "terminal": terminal, "source": line_info,
        })
    return prepared


def _spot_final_viewport_plan(frame: pd.DataFrame, candidate, pattern: dict,
                              prepared_lines: list[dict], tf: str,
                              stage: str, confirmed: bool) -> dict:
    """Compute target geometry and final y-limits without touching matplotlib."""
    highs = frame["high"].astype(float).values
    lows = frame["low"].astype(float).values
    closes = frame["close"].astype(float).values
    n = int(len(frame))
    data_low = float(np.min(lows))
    data_high = float(np.max(highs))
    live_price = float(closes[-1])
    base_low, base_high = _spot_candle_view_bounds(data_low, data_high)
    md = getattr(candidate, "metadata", {}) or {}
    is_breakdown = _spot_is_breakdown(
        stage, getattr(candidate, "direction", "LONG"))
    target_stage = bool(
        confirmed or "BREAK_UP" in stage or "BREAK_DOWN" in stage
        or "TOUCH" in stage or "NEAR_BREAK" in stage)
    plan = {
        "mode": "warning", "is_breakdown": bool(is_breakdown),
        "y_min": float(base_low), "y_max": float(base_high),
        "data_low": data_low, "data_high": data_high,
    }
    if not target_stage:
        return plan

    if not is_breakdown:
        upper_level = live_price * 1.05
        upper_lines = [line for line in prepared_lines
                       if str(line.get("side") or "").upper() == "HIGH"]
        if upper_lines:
            line = upper_lines[0]
            upper_level = float(10.0 ** (
                float(line["slope"]) * (n - 1) + float(line["intercept"])))
        ceiling = _spot_long_box_ceiling(
            md, pattern, candidate, confirmed, upper_level)
        if not (ceiling > upper_level * 1.005):
            try:
                from analysis.spot_engine import _structural_high_above
                structural = _structural_high_above(
                    frame, float(frame["close"].iloc[-1])) or 0.0
                if float(structural) > upper_level * 1.005:
                    ceiling = float(structural) * 1.01
            except Exception:
                pass
        target = _spot_box_target(upper_level, tf, ceiling)
        upper_bound, target_clipped = _spot_target_view_bound(
            data_low, data_high, target, "LONG")
        plan.update({
            "mode": "long", "upper_level": float(upper_level),
            "target": float(target), "target_clipped": bool(target_clipped),
            "visible_target_bound": float(upper_bound),
            "y_min": float(base_low), "y_max": float(upper_bound),
        })
        return plan

    floor = live_price * 0.95
    lower_lines = [line for line in prepared_lines
                   if str(line.get("side") or "").upper() == "LOW"]
    if lower_lines:
        line = lower_lines[0]
        floor = float(10.0 ** (
            float(line["slope"]) * (n - 1) + float(line["intercept"])))
    owned_floor = _spot_short_box_floor(
        md, pattern, candidate, confirmed, floor)
    pattern_height = max(1e-9, data_high - data_low)
    target = owned_floor if owned_floor > 0 else (floor - pattern_height)
    if target >= floor or target <= 0:
        multiplier = max(1.10, float(_SPOT_BOX_TF_MULT.get(tf, 1.25)))
        target = floor / multiplier
    target = max(floor * 0.05, min(target, floor * 0.995))
    lower_bound, target_clipped = _spot_target_view_bound(
        data_low, data_high, target, "SHORT")
    plan.update({
        "mode": "short", "floor": float(floor), "target": float(target),
        "target_clipped": bool(target_clipped),
        "visible_target_bound": float(lower_bound),
        "y_min": float(lower_bound), "y_max": float(base_high),
    })
    return plan


def render_cryptocove_spot_chart(df: pd.DataFrame, candidate, confirmed: bool = False) -> bytes:
    """
    Render the definitive VIVA SIGNALS PRO Spot Chart obedient to Law G1:
    - Renders the exact pattern and lines from candidate metadata (never disconnected hallucinated lines).
    - Intelligent framing anchored at the pattern's true start date.
    - Minimal left and right borders giving maximum canvas to candles.
    - Precise live price pill and Tehran timestamp.
    """
    symbol = str(getattr(candidate, 'symbol', '') or 'UNKNOWN').upper()
    tf = str((getattr(candidate, 'metadata', None) or {}).get('chart_view_tf')
             or getattr(candidate, 'trigger_timeframe', '4h') or '4h').lower()

    if len(df) < 25:
        return b''

    md = getattr(candidate, 'metadata', {}) or {}
    _spot_venue = str(md.get('exchange') or md.get('spot_exchange') or 'OURBIT').upper()
    rp_list = md.get('render_patterns') or []
    stage = str(md.get('spot_alert_stage') or getattr(candidate, 'status', '') or '').upper()
    raw_pat_type = str(md.get('pattern_type') or '')

    # 1. Identify active pattern from candidate. Rejected/missing detector
    # geometry must fail before matplotlib allocates a public figure; the
    # renderer may never redetect or invent a replacement shape.
    primary_pat = rp_list[0] if rp_list else None
    if not isinstance(primary_pat, dict) or not primary_pat:
        return b''
    pat_name_fa = str(primary_pat.get('name_fa') or '')
    pat_type_str = primary_pat.get('type') or raw_pat_type or 'SPOTBREAK'
    pat_title = _map_pattern_title(pat_type_str, pat_name_fa)

    # 2. Validate immutable geometry on the complete tape, then choose display
    # density.  Cropping may never repair, refit or authorize a command.
    df_clean = df.copy().reset_index(drop=True)
    df_clean['ts_dt'] = pd.to_datetime(df_clean['timestamp'])
    _geometry_contract = str((primary_pat or {}).get("spot_geometry_contract") or "")
    _strict_public = _geometry_contract in SPOT_PUBLIC_GEOMETRY_CONTRACTS
    if _strict_public:
        try:
            from analysis.spot_adapter import validate_spot_public_geometry
            _verdict = validate_spot_public_geometry(primary_pat, df_clean)
        except Exception:
            _verdict = None
        if _verdict is None or not _verdict.allowed:
            _reason = str(getattr(_verdict, "reason", "") or
                          "SPOT_RENDER_GEOMETRY_REVALIDATION_FAILED")
            print(f"VIVA_TRACE spot_render_geometry: {_reason}")
            return b""

    n_total = len(df_clean)
    start_idx = _spot_render_start(
        df_clean, primary_pat or {},
        minimum_bars=_spot_minimum_visible_bars(tf),
        context_fraction=_spot_context_fraction(tf))
    frame = df_clean.iloc[start_idx:].copy().reset_index(drop=True)
    n = len(frame)
    if n < 20:
        frame = df_clean.tail(min(n_total, 60)).copy().reset_index(drop=True)
        n = len(frame)

    highs = frame['high'].astype(float).values
    lows = frame['low'].astype(float).values
    opens = frame['open'].astype(float).values
    closes = frame['close'].astype(float).values
    timestamps = frame['ts_dt'].values
    live_price = float(closes[-1])
    future = _spot_future_bars(n)
    drawn_lines = _spot_prepare_render_lines(
        primary_pat or {}, frame, start_idx, future)
    _expected_lines = len((primary_pat or {}).get("lines") or [])
    if (not drawn_lines
            or (_strict_public and len(drawn_lines) != _expected_lines)):
        try:
            from analysis.decision_trace import trace_gate as _trace_gate
            _trace_gate(
                "spot_render_geometry", decision="REJECT",
                reason_code="NO_VALID_GEOMETRY", setup_code="SPOT",
                symbol=str(getattr(candidate, "symbol", "") or ""),
                trigger_tf=str(tf or getattr(candidate, "trigger_timeframe", "") or ""),
            )
        except Exception:
            pass
        print("VIVA_TRACE spot_render_geometry: NO_VALID_GEOMETRY")
        return b""

    _viewport_plan = _spot_final_viewport_plan(
        frame, candidate, primary_pat or {}, drawn_lines, tf, stage, confirmed)
    _spacing = spot_public_spacing_plan(
        n, float(lows[-1]), float(_viewport_plan["y_min"]),
        float(_viewport_plan["y_max"]),
        dpi=chart_render_dpi("SPOT_CHART_DPI"),
        tape_low=float(_viewport_plan["data_low"]),
        tape_high=float(_viewport_plan["data_high"]))
    _viewport_plan["y_min"] = float(_spacing["y_min"])
    _viewport_plan["y_max"] = float(_spacing["y_max"])
    _logical_future_horizon = max(
        float(_spot_target_box_bars(n)),
        max([float(line.get("terminal", n - 1)) - float(n - 1)
             for line in drawn_lines] or [1.0]),
    )
    # Final public composition gate.  It receives the exact y-limits and exact
    # DISPLAY equations that the chart below will use, yet runs before figure
    # allocation.  A rejected pair is suppressed, never trimmed or downgraded.
    _composition_lines = []
    for _line in drawn_lines:
        _shown = dict(_line)
        _shown["terminal"] = _spot_projection_display_x(
            float(_line.get("terminal", n - 1)), n,
            _spacing["x_right"], _logical_future_horizon)
        _composition_lines.append(_shown)
    _composition = _spot_public_composition_metrics(
        primary_pat or {}, df_clean, start_idx=start_idx,
        viewport=(_viewport_plan["y_min"], _viewport_plan["y_max"]),
        drawn_lines=_composition_lines)
    if _strict_public and not _composition.get("allowed"):
        _reason = str(_composition.get("reason") or
                      "SPOT_COMPOSITION_REJECTED")
        _key = (str(getattr(candidate, "symbol", "") or "").upper(),
                str(tf or ""), _reason)
        if _key not in _BAND_LAW_TRACED:
            _BAND_LAW_TRACED.add(_key)
            if len(_BAND_LAW_TRACED) > 512:
                _BAND_LAW_TRACED.clear()
            try:
                from analysis.decision_trace import trace_gate as _trace_comp
                _trace_comp(
                    "spot_public_composition", decision="REJECT",
                    reason_code=_reason, setup_code="SPOT",
                    symbol=str(getattr(candidate, "symbol", "") or ""),
                    trigger_tf=str(tf or ""),
                    input_values={
                        "tape_fraction": _composition.get("tape_fraction"),
                        "tape_floor": _composition.get("tape_floor"),
                        "cluster_fraction": _composition.get("cluster_fraction"),
                        "band_fraction": _composition.get("band_fraction"),
                        "band_cap": _composition.get("band_cap"),
                        "viewport_low": _composition.get("viewport_low"),
                        "viewport_high": _composition.get("viewport_high"),
                    })
            except Exception:
                pass
            print(f"VIVA_TRACE spot_public_composition: {_reason} "
                  f"{str(getattr(candidate, 'symbol', '') or '')}")
        return b""

    # 3. Canvas setup.  The shared 144-DPI ceiling yields the reference's exact
    # 2304×1296 source image without the former 3520×1980 Railway memory spike.
    fig, ax = plt.subplots(
        figsize=(SPOT_FIG_WIDTH_IN, SPOT_FIG_HEIGHT_IN),
        dpi=chart_render_dpi("SPOT_CHART_DPI"))
    fig.patch.set_facecolor("#FFFFFF")
    # Ref.png layout: three-line header, one near-full-width gradient price
    # panel, integrated volume at its floor, then the compact provenance band.
    plt.subplots_adjust(left=0.016, right=SPOT_PRICE_AXIS_RIGHT,
                        top=0.898, bottom=SPOT_PRICE_PANEL_BOTTOM)

    # Authentic Lemon-to-Sky Vertical Gradient
    top_rgb = np.array([253, 244, 159]) / 255.0  # #FDF49F
    bot_rgb = np.array([145, 203, 248]) / 255.0  # #91CBF8
    gradient = np.linspace(top_rgb, bot_rgb, 256).reshape(256, 1, 3)
    ax.imshow(gradient, aspect='auto', extent=[0, 1, 0, 1], origin='upper', zorder=0, transform=ax.transAxes)

    ax.set_yscale('log')
    # R99q28 (his law: «گریدلاین‌های پشت کندل‌ها در اسپات حذف بشه»): no grid at
    # all behind the candles. Price labels on the right axis carry the scale.
    ax.grid(False)

    # 4. Draw Official Viva Signals Watermark in Center
    # The large watermark must use the native 1096×1148 approved asset.  Reusing
    # `_spot_logo_image()` here enlarged a ~97 px HEADER raster by roughly 7×,
    # which produced the reported dotted/jagged diagonals.  This restores the
    # historically healthy full-resolution watermark while leaving the current
    # small Spot header mark and every other chart element untouched.
    logo_path = SPOT_MASTER_LOGO_PATH
    if os.path.isfile(logo_path):
        try:
            mark_ax = ax.inset_axes([0.255, 0.20, 0.49, 0.62], transform=ax.transAxes, zorder=1)
            mark_ax.imshow(_spot_watermark_image(), alpha=0.070,
                           interpolation='lanczos', resample=True)
            mark_ax.set_axis_off()
            mark_ax.patch.set_alpha(0)
        except Exception:
            pass

    # 5. Candlesticks (Emerald & Coral with substantial width)
    # R99q28 (his law: «کندلهای چارتها در اسپات قرمز و سبز خوشرنگ»): a real
    # green/red pair, not the teal TradingView default.
    c_up = '#16A34A'
    c_dn = '#DC2626'
    width = 0.66
    for i in range(n):
        o, c, h, l = opens[i], closes[i], highs[i], lows[i]
        col = c_up if c >= o else c_dn
        ax.plot([i, i], [l, h], color=col, linewidth=1.2, zorder=3)
        rect = patches.Rectangle((i - width/2, min(o, c)), width, max(abs(c - o), 1e-6),
                                 facecolor=col, edgecolor=col, linewidth=0.8, zorder=4)
        ax.add_patch(rect)

    # 6. Draw the exact equations already translated and composition-tested
    # above.  Rendering cannot alter the preflight geometry.
    _rectangle_pattern = "RECTANGLE" in str(pat_type_str or "").upper()
    for line in drawn_lines:
        slope_l = float(line["slope"])
        intercept_l = float(line["intercept"])
        x_start = float(line["x_start"])
        _terminal = float(line["terminal"])
        _solid_end = projection_solid_end(float(n - 1), _terminal)
        xs_solid = np.linspace(x_start, _solid_end, 120)
        _draw_xs_solid, ys_solid = _spot_projected_line_xy(
            xs_solid, slope=slope_l, intercept=intercept_l, n=n,
            x_right=_spacing["x_right"],
            logical_horizon=_logical_future_horizon)
        if not _rectangle_pattern:
            ax.plot(_draw_xs_solid, ys_solid, color='#1F2328',
                    linewidth=STRUCTURE_LINE_WIDTH, zorder=5)
            if _solid_end < _terminal:
                xs_proj = np.linspace(_solid_end, _terminal, 40)
                _draw_xs_proj, ys_proj = _spot_projected_line_xy(
                    xs_proj, slope=slope_l, intercept=intercept_l, n=n,
                    x_right=_spacing["x_right"],
                    logical_horizon=_logical_future_horizon)
                ax.plot(_draw_xs_proj, ys_proj, color='#1F2328',
                        linewidth=STRUCTURE_LINE_WIDTH,
                        linestyle=(0, (5, 3)), alpha=0.70, zorder=5)

    if _rectangle_pattern and len(drawn_lines) >= 2:
        try:
            _rect_high = next(
                line for line in drawn_lines
                if str(line.get('side') or '').upper() == 'HIGH')
            _rect_low = next(
                line for line in drawn_lines
                if str(line.get('side') or '').upper() == 'LOW')
            _rect_x0 = max(float(_rect_high['x_start']),
                           float(_rect_low['x_start']))
            _rect_x1 = min(float(_rect_high['terminal']),
                           float(_rect_low['terminal']))
            _rect_xs = np.linspace(_rect_x0, _rect_x1, 180)
            _rect_draw_xs = _spot_projection_display_x(
                _rect_xs, n, _spacing["x_right"],
                _logical_future_horizon)
            # Evaluate both equations on their actual display x.  Compressing x
            # while retaining logical-x y values bends every rail at LIVE.
            _rect_ya = 10.0 ** (
                float(_rect_high['slope']) * _rect_draw_xs
                + float(_rect_high['intercept']))
            _rect_yb = 10.0 ** (
                float(_rect_low['slope']) * _rect_draw_xs
                + float(_rect_low['intercept']))
            ax.fill_between(
                _rect_draw_xs, np.minimum(_rect_ya, _rect_yb),
                np.maximum(_rect_ya, _rect_yb),
                facecolor='#F3A6B6', edgecolor='none', linewidth=0.0,
                alpha=0.26, zorder=2.35,
            )
        except Exception as _rect_exc:
            print(f"Spot rectangle fill skipped: {_rect_exc}")
            drawn_lines = []

    # No detector-owned line means no pattern line.  A strict two-edge command
    # is indivisible: never publish a half-channel/triangle under its full name.
    _expected_lines = len((primary_pat or {}).get("lines") or [])
    if (not drawn_lines
            or (_strict_public and len(drawn_lines) != _expected_lines)):
        try:
            from analysis.decision_trace import trace_gate as _trace_gate
            _trace_gate(
                "spot_render_geometry", decision="REJECT",
                reason_code="NO_VALID_GEOMETRY", setup_code="SPOT",
                symbol=str(getattr(candidate, "symbol", "") or ""),
                trigger_tf=str(tf or getattr(candidate, "trigger_timeframe", "") or ""),
            )
        except Exception:
            pass
        print("VIVA_TRACE spot_render_geometry: NO_VALID_GEOMETRY")
        plt.close(fig)
        return b""

    # 7. Measured move box.  Geometry and final y-limits come from the same
    # pre-allocation plan used by the composition gate above.
    y_min = float(_viewport_plan["y_min"])
    y_max = float(_viewport_plan["y_max"])
    if _viewport_plan["mode"] == "long":
        upper_level = float(_viewport_plan["upper_level"])
        target_price = float(_viewport_plan["target"])
        delta_p = target_price - upper_level
        pct_gain = (delta_p / max(1e-6, upper_level)) * 100.0
        bx0, bx1, box_bottom, box_top = _spot_plain_box_geometry(
            n, upper_level, target_price)
        _draw_bx0 = _spot_projection_display_x(
            bx0, n, _spacing["x_right"], _logical_future_horizon)
        _draw_bx1 = _spot_projection_display_x(
            bx1, n, _spacing["x_right"], _logical_future_horizon)
        bw = _draw_bx1 - _draw_bx0
        rect_box = patches.Rectangle(
            (_draw_bx0, box_bottom), bw, box_top - box_bottom,
            facecolor='#A8D49B', edgecolor='#388E3C',
            linewidth=1.2, alpha=0.60, zorder=5)
        ax.add_patch(rect_box)
        _target_clipped = bool(_viewport_plan.get("target_clipped"))
        _label_y = (float(_viewport_plan.get("visible_target_bound") or y_max)
                    * 0.995 if _target_clipped else target_price * 1.006)
        ax.text(
            _draw_bx0 + bw * 0.5, _label_y,
            f'{delta_p:.4g} (+{pct_gain:.2f}%)',
            color='#1F2328', fontsize=9.2, fontweight='bold',
            ha='center', va='top' if _target_clipped else 'bottom', zorder=8)
    elif _viewport_plan["mode"] == "short":
        floor = float(_viewport_plan["floor"])
        target_down = float(_viewport_plan["target"])
        delta_down = floor - target_down
        pct_down = (delta_down / max(1e-6, floor)) * 100.0
        bx0, bx1, box_bottom, box_top = _spot_plain_box_geometry(
            n, target_down, floor)
        _draw_bx0 = _spot_projection_display_x(
            bx0, n, _spacing["x_right"], _logical_future_horizon)
        _draw_bx1 = _spot_projection_display_x(
            bx1, n, _spacing["x_right"], _logical_future_horizon)
        bw = _draw_bx1 - _draw_bx0
        rect_down = patches.Rectangle(
            (_draw_bx0, box_bottom), bw, box_top - box_bottom,
            facecolor='#F2B8B5', edgecolor='#C62828',
            linewidth=1.2, alpha=0.60, zorder=5)
        ax.add_patch(rect_down)
        _target_clipped = bool(_viewport_plan.get("target_clipped"))
        _label_y = (float(_viewport_plan.get("visible_target_bound") or y_min)
                    * 1.008 if _target_clipped else target_down * 0.975)
        ax.text(
            _draw_bx0 + bw * 0.5, _label_y,
            f'{delta_down:.4g} (-{pct_down:.2f}%)',
            color='#C62828', fontsize=9.2, fontweight='bold',
            ha='center', va='bottom' if _target_clipped else 'top', zorder=8)

    ax.set_ylim(y_min, y_max)
    ax.set_xlim(float(_spacing["x_left"]), float(_spacing["x_right"]))

    # 7b. Ref.png volume law: the translucent histogram is integrated into the
    # floor of the gradient price panel.  There is no detached white subplot.
    # Heights are computed in log-price space so they are stable on every price
    # scale; the 98th-percentile cap stops one bad volume print flattening all
    # other bars.
    _vx = None  # compatibility handle used by the time-tag/axis code
    try:
        _vol = frame['volume'].astype(float).replace(
            [np.inf, -np.inf], np.nan).fillna(0).values if 'volume' in frame.columns else None
    except Exception:
        _vol = None
    if _vol is not None and len(_vol) == n:
        try:
            _positive = _vol[_vol > 0]
            if len(_positive):
                _cap = max(float(np.nanpercentile(_positive, 98)), 1e-12)
                _log_lo, _log_hi = math.log10(y_min), math.log10(y_max)
                _vbase_log = _log_lo + (_log_hi - _log_lo) * 0.012
                _vroom_log = (_log_hi - _log_lo) * 0.088
                _vratio = np.minimum(_vol, _cap) / _cap
                _vbase = 10.0 ** _vbase_log
                _vheight = np.power(
                    10.0, _vbase_log + _vratio * _vroom_log) - _vbase
                _vcol = ['#16A34A' if closes[i] >= opens[i] else '#DC2626'
                         for i in range(n)]
                ax.bar(range(n), _vheight, bottom=_vbase, color=_vcol,
                       width=0.66, alpha=0.28, edgecolor='none', zorder=2)
        except Exception:
            pass

    # 8. Live Price Guide & Single Distinct Live Price Pill on Axis
    ax.axhline(live_price, color='#000000', linestyle=':', linewidth=1.1, alpha=0.60, zorder=6)
    fmt_live = f'{live_price:,.4g}' if live_price < 10 else f'{live_price:,.2f}'
    # Ref.png keeps the live pill fully inside the full-width gradient, just
    # left of the inset price ladder.  Axis/data blended coordinates preserve
    # that location on every candle count and future-strip width.
    ax.text(SPOT_LIVE_PILL_AXES_X, live_price, f' {fmt_live} ',
            transform=ax.get_yaxis_transform(),
            color='#FFFFFF', fontsize=9.5, fontweight='bold', va='center',
            ha='right', clip_on=False,
            bbox=dict(boxstyle='square,pad=0.25', facecolor='#000000',
                      edgecolor='none', lw=0.0), zorder=9)

    # 9. Tehran Live Clock — a tag on the bottom TIME AXIS under the newest
    # candle.  It must never be painted at x=0 inside the price panel.
    try:
        # Lifecycle Spot artifacts use the exact durable event quote clock.
        # Render wall time is allowed only when no atomic snapshot is present.
        _snapshot_at = str((candidate.metadata or {}).get(
            "chart_snapshot_at") or "")
        if _snapshot_at:
            _clock = pd.Timestamp(_snapshot_at)
            _clock = (_clock.tz_localize("UTC") if _clock.tzinfo is None
                      else _clock.tz_convert("UTC"))
            tehran_now = _clock.tz_convert("Asia/Tehran").strftime(
                "%d %b %Y • %H:%M")
        else:
            tehran_now = datetime.now(ZoneInfo("Asia/Tehran")).strftime(
                "%d %b %Y • %H:%M")
        _spot_draw_live_time_tag(
            fig, ax, _vx, n, f'LIVE: {tehran_now} (Tehran)')
    except Exception:
        pass

    # 10. Reference header: information at the far top-left, approved logo in
    # the far top-right, and the full author line immediately before it.
    sub_title = f'{stage.replace("_", " ")}  •  {pat_title}  •  LOG SCALE'
    fig.text(0.016, 0.972, f'{symbol}  •  {tf.upper()}  •  SPOTBREAK',
             fontsize=14.2, fontweight='bold', color='#1F2328',
             ha='left', va='center')
    fig.text(0.016, 0.948, sub_title, fontsize=9.8, color='#4A4640',
             ha='left', va='center')
    try:
        _change = float(closes[-1] - opens[-1])
        _change_pct = (_change / max(abs(float(opens[-1])), 1e-12)) * 100.0
        _ohlc = (
            f'O {_spot_price_label(opens[-1])}   H {_spot_price_label(highs[-1])}   '
            f'L {_spot_price_label(lows[-1])}   C {_spot_price_label(closes[-1])}   '
            f'{_change:+.4g} ({_change_pct:+.2f}%)  •  {_spot_venue} SPOT')
        fig.text(0.016, 0.927, _ohlc, fontsize=8.2,
                 fontweight='bold', color=c_up if _change >= 0 else c_dn,
                 ha='left', va='center')
    except Exception:
        pass

    BRAND = 'VAHID LESANI — VIVA SIGNALS PRO'
    # Current approved graphic from 20b85ba: measure the real asset's sharp left
    # tip and align the brand's optical centre to it instead of assuming 50%.
    _logo_left, _brand_right = _spot_header_credit_positions(fig.get_figwidth())
    _brand_y = (SPOT_HEADER_LOGO_Y + SPOT_HEADER_LOGO_HEIGHT
                * float(_spot_logo_tip_fraction()))
    try:
        _probe = fig.text(0.5, 0.5, BRAND, fontsize=10.4,
                          fontweight='bold', ha='right', va='center')
        _renderer = fig.canvas.get_renderer()
        _bbox = _probe.get_window_extent(renderer=_renderer)
        _fig_h_px = fig.get_figheight() * fig.dpi
        _glyph_center = (_bbox.y0 + _bbox.y1) / 2.0
        _drawn_center = 0.5 * _fig_h_px
        _brand_y += (_drawn_center - _glyph_center) / _fig_h_px
        _probe.remove()
    except Exception:
        pass
    if os.path.isfile(logo_path):
        try:
            _lg_ax = fig.add_axes(
                [_logo_left, SPOT_HEADER_LOGO_Y, SPOT_HEADER_LOGO_WIDTH,
                 SPOT_HEADER_LOGO_HEIGHT], zorder=10)
            _lg_ax.imshow(_spot_logo_image(), alpha=1.0,
                          interpolation='lanczos', resample=True)
            _lg_ax.axis('off')
            _lg_ax.patch.set_alpha(0)
        except Exception:
            pass
    fig.text(_brand_right, _brand_y, BRAND,
             fontsize=10.4, fontweight='bold', color='#1F2328',
             ha='right', va='center')

    # Confirmed alerts receive one ASTER-style card fed by the immutable
    # target ladder; warning/setup charts intentionally remain uncluttered.
    try:
        _spot_draw_trade_card(fig, candidate, confirmed)
    except Exception:
        pass

    # 11. Bottom-left provenance block, fully outside the gradient panel.
    try:
        _md_id = getattr(candidate, 'metadata', None) or {}
        _uid = str(_md_id.get('public_code') or getattr(candidate, 'signal_id', '') or '')
        if _uid:
            fig.text(0.016, 0.047, f'ID  {_uid}', fontsize=8.6,
                     fontweight='bold', color='#4A4640', ha='left',
                     va='center', zorder=12)
        fig.text(0.016, 0.023,
                 f'{symbol}  •  VIVA  •  SPOT  •  {_spot_venue} SPOT',
                 fontsize=7.9, color='#4A4640', ha='left', va='center',
                 zorder=12)
    except Exception:
        pass

    # 12. Axis Formatting (No Colliding Numbers)
    ax.spines['top'].set_visible(False)
    ax.spines['left'].set_visible(False)
    ax.spines['right'].set_color('#8A857D')
    ax.spines['bottom'].set_color('#8A857D')
    ax.tick_params(axis='x', colors='#4A4640', labelsize=9.5)
    # The price ladder is inset into the gradient exactly like Ref.png; a
    # full-width panel cannot leave these labels outside the canvas.
    ax.tick_params(axis='y', colors='#4A4640', labelsize=9.5,
                   direction='in', pad=SPOT_PRICE_LABEL_PAD_POINTS)
    ax.yaxis.tick_right()
    # R99q28 his law: NO gridlines behind the candles, here or anywhere else.
    ax.grid(False)

    step = max(15, n // 6)
    pos_list = list(range(5, n, step))
    # Reserve the rightmost part of the time axis for the LIVE Tehran tag.  Its
    # width is fixed in pixels, so the equivalent bar span scales with the
    # current frame; no date label may sit behind that tag.
    _live_tag_left = float(n - 1) - 0.18 * float(n + future)
    pos_list = [p for p in pos_list if float(p) < _live_tag_left]
    labels = [pd.to_datetime(timestamps[p]).strftime('%b %d') for p in pos_list]
    ax.set_xticks(pos_list)
    if _vx is not None:
        # R99h TV-style: time labels live under the volume pane, not mid-chart.
        try:
            ax.set_xticks([])
            _vx.set_xticks(pos_list)
            _vx.set_xticklabels(labels, fontsize=9.5, color='#4A4640')
        except Exception:
            ax.set_xticklabels(labels, fontsize=9.5, color='#4A4640')
    else:
        ax.set_xticklabels(labels, fontsize=9.5, color='#4A4640')

    # 10-12 (his axis law: MORE price labels on EVERY spot chart, every TF):
    # LogLocator(subs) density depends on the matplotlib VERSION (proven:
    # sparse {10} on old-mpl, dense on new-mpl for the SAME code) — so
    # sub-1.5-decade views now take EXPLICIT linear-nice ticks (his beloved
    # ONDO density; FixedLocator = identical on every mpl); wider views
    # keep log subs='all'.
    try:
        _lo73a = float(ax.get_ylim()[0])
        _hi73a = float(ax.get_ylim()[1])
        _dec73a = math.log10(_hi73a) - math.log10(_lo73a)
        # version-proof subs census (tick_values itself delegates on
        # new-mpl): pure arithmetic over subs x decades inside the view.
        _in73a = []
        _e073a = int(math.floor(math.log10(_lo73a)))
        _e173a = int(math.ceil(math.log10(_hi73a)))
        for _e73a in range(_e073a - 1, _e173a + 2):
            for _s73a in (1.0, 1.5, 2.0, 3.0, 5.0, 7.0):
                _t73a = _s73a * (10.0 ** _e73a)
                if _lo73a <= _t73a <= _hi73a:
                    _in73a.append(_t73a)
    except Exception:
        _dec73a, _in73a = 99.0, []
    if _dec73a >= 1.5 or len(_in73a) >= 7:
        ax.yaxis.set_major_locator(LogLocator(base=10.0, subs="all", numticks=20))
    else:
        try:
            _lin73a = [t for t in MaxNLocator(nbins=9, min_n_ticks=7).tick_values(_lo73a, _hi73a)
                       if _lo73a <= t <= _hi73a]
        except Exception:
            _lin73a = []
        if len(_lin73a) >= 2:
            ax.yaxis.set_major_locator(FixedLocator(_lin73a))
        elif _in73a:
            ax.yaxis.set_major_locator(FixedLocator(_in73a))
        else:
            ax.yaxis.set_major_locator(LogLocator(base=10.0, subs="all", numticks=20))
    def price_fmt(x, _):
        if x <= 0: return ''
        if abs(x - live_price) / live_price < 0.035:
            return ''  # Hide tick label if too close to live price pill to avoid collision!
        if x >= 1000: return f'{x:,.0f}'
        elif x >= 10: return f'{x:,.1f}'
        elif x >= 1: return f'{x:.2f}'
        elif x >= 0.01: return f'{x:.4f}'
        else: return f'{x:.6f}'
    ax.yaxis.set_major_formatter(FuncFormatter(price_fmt))
    ax.yaxis.set_minor_formatter(FuncFormatter(lambda x, _: ''))

    buf = io.BytesIO()
    plt.savefig(buf, format='png', facecolor='white', edgecolor='none')
    plt.close()
    buf.seek(0)
    return buf.read()
