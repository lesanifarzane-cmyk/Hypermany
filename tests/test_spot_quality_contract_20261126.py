"""Locked acceptance contract for the Spot-only quality surgery.

The visual evidence was frozen before production code changed in
``tests/fixtures/spot_quality_20261126``.  These tests intentionally describe
fail-closed behaviour: a missing/ambiguous edge produces no public geometry.
"""
from __future__ import annotations

from io import BytesIO
import hashlib
import json
import math
from pathlib import Path

import pandas as pd
import pytest
from PIL import Image

from analysis import engine_spot, spot_adapter, spot_engine


FIXTURES = Path(__file__).parent / "fixtures" / "spot_quality_20261126"


def _frame(n: int = 100) -> pd.DataFrame:
    ts = pd.date_range("2026-01-01", periods=n, freq="4h", tz="UTC")
    return pd.DataFrame({
        "timestamp": ts,
        "open": [100.0] * n,
        "high": [110.0] * n,
        "low": [90.0] * n,
        "close": [100.0] * n,
        "volume": [1_000.0] * n,
    })


def _line(side: str, touches, *, anchor_price=None, x0=None, x1=80):
    side = side.upper()
    price = float(anchor_price if anchor_price is not None else (110.0 if side == "HIGH" else 90.0))
    touches = list(touches)
    first, last = touches[0], touches[-1]
    return {
        "side": side,
        "log_fit": True,
        "log_slope": 0.0,
        "log_intercept": math.log10(price),
        "slope": 0.0,
        "intercept": price,
        "x0": int(first if x0 is None else x0),
        "x1": int(x1),
        "points": [
            {"index": int(first), "ts": str(pd.Timestamp("2026-01-01", tz="UTC") + pd.Timedelta(hours=4 * first)),
             "timestamp": str(pd.Timestamp("2026-01-01", tz="UTC") + pd.Timedelta(hours=4 * first)),
             "price": price, "anchor_role": "DEFINING"},
            {"index": int(last), "ts": str(pd.Timestamp("2026-01-01", tz="UTC") + pd.Timedelta(hours=4 * last)),
             "timestamp": str(pd.Timestamp("2026-01-01", tz="UTC") + pd.Timedelta(hours=4 * last)),
             "price": price, "anchor_role": "DEFINING"},
        ],
        "touch_indices": touches,
        "touch_count": len(touches),
        "exact_anchor_pair": True,
        "spot_dedicated_line": True,
    }


def _pattern(upper_touches=(10, 30, 60), lower_touches=(15, 55), *, slug="RECTANGLE_BULLISH"):
    return {
        "type": slug,
        "law_slug": slug,
        "shape": "parallel",
        "lines": [_line("HIGH", upper_touches), _line("LOW", lower_touches)],
        "law_valid": True,
        "spot_complete_structure": True,
        "spot_dedicated_engine": True,
        "geometry_owner": "SPOT_ENGINE",
        "engine_geometry": True,
        "trade_geometry": True,
        "x0": 15,
        "x1": 80,
    }


def _verdict(pattern, frame=None):
    fn = getattr(spot_adapter, "validate_spot_public_geometry", None)
    assert callable(fn), "Spot must expose one fail-closed public-geometry validator"
    return fn(pattern, frame if frame is not None else _frame())


def test_visual_fixture_manifest_freezes_all_twenty_user_images():
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["contract"] == "SPOT_QUALITY_VISUAL_FIXTURES_V1"
    assert manifest["count"] == 20
    assert {x["role"] for x in manifest["files"]} == {
        "cryptocove_reference", "rejected_current", "channel_evidence"
    }
    assert sum(x["role"] == "cryptocove_reference" for x in manifest["files"]) == 5
    assert sum(x["role"] == "rejected_current" for x in manifest["files"]) == 12
    assert sum(x["role"] == "channel_evidence" for x in manifest["files"]) == 3
    for item in manifest["files"]:
        path = FIXTURES / item["file"]
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
        with Image.open(path) as image:
            assert [image.width, image.height] == [item["width"], item["height"]]


def test_only_four_spot_trigger_timeframes_remain():
    expected = ("4h", "1d", "3d", "1w")
    assert spot_engine.SPOT_TRIGGERS == expected
    assert tuple(engine_spot.SPOT_TFS) == expected
    from analysis import tiered_scan
    assert tiered_scan.SPOT_GATE_TFS == expected
    assert "8h" not in spot_engine.SPOT_CONFIRM_TF
    assert "12h" not in spot_engine.SPOT_CONFIRM_TF
    main_source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
    assert "_want_tf not in SPOT_TRIGGERS" in main_source


def test_adaptive_windows_reach_beyond_350_without_falling_below_150():
    windows = tuple(getattr(engine_spot, "SPOT_ANALYSIS_WINDOWS", ()))
    assert windows[0] == 150
    assert 350 in windows
    assert max(windows) > 350
    choose = getattr(engine_spot, "spot_analysis_windows", None)
    assert callable(choose)
    assert choose(145) == ()
    assert choose(220) == (150, 210, 220)
    assert choose(500)[-1] > 350


def test_weekly_path_accepts_roughly_two_years_without_weakening_other_tfs():
    choose = engine_spot.spot_analysis_windows
    assert engine_spot.spot_min_analysis_bars("1w") == 90
    assert engine_spot.spot_min_analysis_bars("3d") == 150
    assert choose(89, "1w") == ()
    assert choose(122, "1w") == (90, 120, 122)
    assert choose(122, "1d") == ()
    assert choose(122) == ()  # one-argument compatibility stays conservative


@pytest.mark.parametrize(
    ("relative_path", "tf", "expected_local"),
    [
        ("ourbit_APTUSDT_1w.csv", "1w", False),
        ("ourbit_SANDUSDT_3d.csv", "3d", False),
        ("ourbit_APTUSDT_1d.csv", "1d", True),
    ],
)
def test_real_tapes_publish_only_when_current_local_geometry_survives(
        relative_path, tf, expected_local):
    root = Path(__file__).parents[1]
    frame = pd.read_csv(root / "experiments" / "ourbit_tapes" / relative_path)
    command = spot_adapter.detect_spot_principal(frame, tf)
    if not expected_local:
        assert command is None
        return
    assert command is not None
    assert command["pattern_tf"] == tf
    assert len(command["lines"]) in (1, 2)
    verdict = spot_adapter.validate_spot_public_geometry(command, frame)
    assert verdict.allowed, verdict.reason
    local = spot_adapter.spot_local_geometry_contract(command, frame, tf)
    assert local.allowed, local.reason
    assert command["spot_macro"] is False
    assert command["spot_lane"] == "LIVE"


def test_exact_eleven_pattern_vocabulary_and_three_plus_two_is_accepted():
    families = tuple(getattr(spot_adapter, "SPOT_CANONICAL_PATTERN_FAMILIES", ()))
    assert len(families) == 11
    assert set(families) == {
        "WEDGE_FALLING", "WEDGE_RISING", "TRIANGLE_ASCENDING",
        "TRIANGLE_DESCENDING", "TRIANGLE_SYMMETRICAL",
        "RECTANGLE_BULLISH", "RECTANGLE_BEARISH",
        "CHANNEL_ASCENDING", "CHANNEL_DESCENDING",
        "BROADENING_ASCENDING", "BROADENING_DESCENDING",
    }
    verdict = _verdict(_pattern())
    assert verdict.allowed, verdict.reason


def test_named_pattern_with_two_plus_two_touches_fails_closed():
    verdict = _verdict(_pattern((10, 60), (15, 55)))
    assert not verdict.allowed
    assert verdict.reason == "PATTERN_TOUCH_LAW_3_PLUS_2"


def test_named_pattern_with_missing_second_edge_fails_closed():
    pattern = _pattern()
    pattern["lines"] = pattern["lines"][:1]
    verdict = _verdict(pattern)
    assert not verdict.allowed
    assert verdict.reason == "PATTERN_REQUIRES_TWO_COMPLETE_EDGES"


def test_unknown_or_legacy_family_fails_closed():
    verdict = _verdict(_pattern(slug="FLAG_BULL"))
    assert not verdict.allowed
    assert verdict.reason == "NON_CANONICAL_SPOT_FAMILY"


def test_defining_anchor_must_be_exact_standard_wick_tip_not_body():
    pattern = _pattern()
    pattern["lines"][0] = _line("HIGH", (10, 30, 60), anchor_price=105.0)
    verdict = _verdict(pattern)
    assert not verdict.allowed
    assert verdict.reason == "ANCHOR_NOT_STANDARD_WICK_TIP"


def test_unreasonable_edge_length_difference_fails_closed():
    verdict = _verdict(_pattern((10, 30, 70), (65, 70)))
    assert not verdict.allowed
    assert verdict.reason == "EDGE_EVIDENCE_SPAN_IMBALANCE"


def test_single_trendline_is_allowed_only_after_more_than_three_real_touches():
    good = {
        "type": "TRENDLINE", "law_slug": "TRENDLINE",
        "trendline_direction": "HORIZONTAL",
        "shape": "single", "lines": [_line("HIGH", (10, 25, 45, 70))],
        "spot_dedicated_engine": True, "geometry_owner": "SPOT_ENGINE",
        "engine_geometry": True, "trade_geometry": True, "x0": 10, "x1": 80,
    }
    verdict = _verdict(good)
    assert verdict.allowed, verdict.reason
    bad = dict(good, lines=[_line("HIGH", (10, 35, 70))])
    verdict = _verdict(bad)
    assert not verdict.allowed
    assert verdict.reason == "SINGLE_LINE_REQUIRES_MORE_THAN_3_TOUCHES"


def test_detector_order_is_eleven_patterns_then_single_line_then_silence(monkeypatch):
    calls = []
    monkeypatch.setattr(engine_spot, "analyze", lambda frame, tf: calls.append("patterns") or None)
    single = getattr(engine_spot, "best_single_trendline", None)
    assert callable(single)
    monkeypatch.setattr(engine_spot, "best_single_trendline",
                        lambda frame, tf: calls.append("single") or None)
    assert spot_adapter.detect_spot_patterns(_frame(180), "4h") == []
    assert calls == ["patterns", "single"]


def test_best_timeframe_selection_uses_geometry_quality_not_target_path():
    choose = getattr(spot_engine, "select_best_spot_timeframe", None)
    assert callable(choose)
    weak_long_path = {
        "symbol": "BTCUSDT", "tf": "4h", "path_pct": 80.0,
        "pattern_commands": [_pattern((10, 30, 60), (15, 55))],
    }
    strong_short_path = {
        "symbol": "BTCUSDT", "tf": "1d", "path_pct": 5.0,
        "pattern_commands": [_pattern((5, 20, 35, 50, 75), (10, 30, 55, 70))],
    }
    # geometry quality still decides WHICH geometry wins per timeframe, but the
    # 4h and 1d lanes are separate products (2026-12-03): the short-timeframe
    # chart is no longer replaced by the daily one.
    chosen = choose([weak_long_path, strong_short_path])
    assert set(row["tf"] for row in chosen) == {"4h", "1d"}


def test_same_symbol_owner_is_cross_timeframe_and_cross_window():
    key = getattr(spot_engine, "spot_symbol_owner_key", None)
    assert callable(key)
    assert key("btcusdt", "4h", "window-150") == key("BTCUSDT", "1d", "window-420")


def test_geometry_owner_persists_each_fingerprint_across_rounds(monkeypatch):
    import main
    from database import bot_kv

    store = {}
    monkeypatch.setattr(bot_kv, "get_json",
                        lambda key, default=None: store.get(key, default))

    def set_json(key, value):
        store[key] = value
        return True

    monkeypatch.setattr(bot_kv, "set_json", set_json)
    assert main._spot_geometry_owner_allows(
        "BTCUSDT", "4h", "CHANNEL_DESCENDING", "geometry-a")
    assert main._spot_geometry_owner_commit(
        "BTCUSDT", "4h", "CHANNEL_DESCENDING", "geometry-a")
    assert main._spot_geometry_owner_allows(
        "btcusdt", "4h", "CHANNEL_DESCENDING", "geometry-a")
    # Distinct Symbol+TF+fingerprint seats are independent.
    assert main._spot_geometry_owner_allows(
        "BTCUSDT", "1d", "CHANNEL_DESCENDING", "geometry-b")
    assert main._spot_geometry_owner_allows(
        "BTCUSDT", "4h", "WEDGE_FALLING", "geometry-c")
    assert main._spot_geometry_owner_commit(
        "BTCUSDT", "4h", "WEDGE_FALLING", "geometry-c")
    main._spot_geometry_owner_clear(
        "BTCUSDT", "4h", geometry_id="geometry-a")
    assert main._spot_geometry_owner_allows(
        "BTCUSDT", "4h", "CHANNEL_DESCENDING", "geometry-a")
    assert not main._spot_geometry_owner_allows(
        "BTCUSDT", "4h", "CHANNEL_DESCENDING", "geometry-c")


def test_quality_first_default_caps_new_spot_charts_at_ten_or_less():
    cap = int(getattr(spot_engine, "SPOT_NEW_CHART_DAILY_CAP", 0))
    assert 1 <= cap <= 10


def test_daily_cap_scheduler_places_confirmations_before_warnings():
    schedule = getattr(spot_engine, "prioritize_spot_chart_items", None)
    assert callable(schedule)
    confirm = {"symbol": "CONFIRM", "stage": "CONFIRM",
               "pattern_commands": [_pattern()]}
    warning = {"symbol": "WARNING", "stage": "TOUCH",
               "pattern_commands": [_pattern()]}
    assert schedule([confirm], [warning], slots=1) == [confirm]
    assert schedule([confirm], [warning], slots=2) == [confirm, warning]


def test_ticker_warning_lane_freezes_a_required_live_chart():
    source = (Path(__file__).parents[1] / "analysis" / "line_watch.py").read_text(
        encoding="utf-8")
    assert "live_snapshot=True" in source
    assert "send_spot_alert(" in source
    assert "required_lifecycle=True" in source
    assert "chart blocked: detector-owned shape missing" in source
    assert '"4h", "1d", "3d", "1w"' in source


def test_public_spot_chart_path_uses_restored_preparallel_renderer():
    source = (Path(__file__).parents[1] / "bot" / "messages_v7.py").read_text(
        encoding="utf-8")
    start = source.index("    if _is_spot:", source.index("def generate_chart("))
    end = source.index("    # Always initialize chart-only price-axis tags", start)
    branch = source[start:end]
    assert "from tools.render_spot_cryptocove import" in branch
    assert "render as _rs2" in branch
    assert "_spot_alert_view(candidate, df, _tf2)" in branch
    assert "render_cryptocove_spot_chart as _render_spot_quality" not in branch
    assert 'return b""' in branch

def test_spot_renderer_uses_clean_high_res_logo_and_readable_plain_box():
    from analysis import spot_pattern_engine as renderer
    logo = Path(getattr(renderer, "SPOT_MASTER_LOGO_PATH", ""))
    assert logo.name == "vivasignals-logo@4x.png"
    assert logo.is_file()
    geom = getattr(renderer, "_spot_plain_box_geometry", None)
    assert callable(geom)
    box = geom(200, 100.0, 125.0)
    assert 16 <= box[1] - box[0] <= 24
    assert box[2:] == (100.0, 125.0)
    assert renderer._spot_plain_box_geometry(100, 100.0, 125.0)[1] - \
        renderer._spot_plain_box_geometry(100, 100.0, 125.0)[0] >= 16


def test_confirmed_position_card_uses_canonical_three_target_ladder():
    from types import SimpleNamespace
    from analysis.spot_pattern_engine import _spot_trade_rows

    candidate = SimpleNamespace(
        status="CONFIRMED", direction="LONG", planned_entry=100.0, sl=94.0,
        tp1=108.0, tp2=130.0,
        metadata={"target_ladder": {"targets": [108.0, 116.0, 130.0]}},
    )
    side, rows = _spot_trade_rows(candidate, confirmed=False)
    assert side == "LONG"
    assert [(label, value) for label, value, _ in rows] == [
        ("ENTRY", 100.0), ("STOP", 94.0),
        ("TP1", 108.0), ("TP2", 116.0), ("TP3", 130.0),
    ]


def test_position_card_is_hidden_before_confirmation_and_fallback_does_not_invent_tp2():
    from types import SimpleNamespace
    from analysis.spot_pattern_engine import _spot_trade_rows

    candidate = SimpleNamespace(
        status="TOUCH", direction="SHORT", planned_entry=100.0, sl=106.0,
        tp1=92.0, tp2=80.0, metadata={},
    )
    assert _spot_trade_rows(candidate, confirmed=False) == ("", [])
    side, rows = _spot_trade_rows(candidate, confirmed=True)
    assert side == "SHORT"
    assert [(label, value) for label, value, _ in rows] == [
        ("ENTRY", 100.0), ("STOP", 106.0),
        ("TP1", 92.0), ("TP3", 80.0),
    ]


def test_confirmed_box_height_reaches_the_same_immutable_tp3_as_the_card():
    from types import SimpleNamespace
    from analysis.spot_pattern_engine import (
        _spot_geometry_measured_target,
        _spot_long_box_ceiling, _spot_short_box_floor)

    geometry = {"lines": [
        {"side": "HIGH", "slope": 0.0, "intercept": 120.0,
         "x0": 10, "x1": 90},
        {"side": "LOW", "slope": 0.0, "intercept": 100.0,
         "x0": 20, "x1": 90},
    ]}
    assert _spot_geometry_measured_target(geometry, 120.0, "LONG") == 140.0
    assert _spot_geometry_measured_target(geometry, 100.0, "SHORT") == 80.0

    long = SimpleNamespace(
        status="CONFIRMED", tp1=110.0, tp2=140.0,
        metadata={"spot_box_top": 106.0,
                  "target_ladder": {"targets": [112.0, 125.0, 140.0]}},
    )
    assert _spot_long_box_ceiling(
        long.metadata, {"target_price": 130.0}, long, False, 100.0) == 140.0

    # Before confirmation the private ladder cannot leak into the warning;
    # detector-owned measured geometry still prevents a tiny nearby-pivot box.
    long.status = "TOUCH"
    assert _spot_long_box_ceiling(
        long.metadata, {"target_price": 130.0}, long, False, 100.0) == 130.0

    short = SimpleNamespace(
        status="CONFIRMED", tp1=91.0, tp2=72.0,
        metadata={"spot_box_bottom": 94.0,
                  "target_ladder": {"targets": [91.0, 82.0, 72.0]}},
    )
    assert _spot_short_box_floor(
        short.metadata, {"target_price": 80.0}, short, False, 100.0) == 72.0


def test_target_envelope_shows_full_target_and_caps_candles_at_60pct():
    from analysis.spot_pattern_engine import (
        _spot_candle_view_bounds, _spot_target_view_bound,
    )

    lower, clipped = _spot_target_view_bound(90.0, 110.0, 10.0, "SHORT")
    assert clipped is False
    _, upper = _spot_candle_view_bounds(90.0, 110.0)
    visible_fraction = math.log(110.0 / 90.0) / math.log(upper / lower)
    assert visible_fraction <= 0.60
    assert lower == pytest.approx(10.0 * 0.90)

    # The real 3-day destination remains fully visible; target clipping was the
    # inverse of the owner's maximum-60% candle-cluster contract.
    lower, clipped = _spot_target_view_bound(0.034, 1.0, 0.009, "SHORT")
    assert clipped is False
    assert lower == pytest.approx(0.009 * 0.90)


def test_trade_card_fits_inside_future_strip_opposite_integrated_volume():
    from analysis import spot_pattern_engine as renderer
    card_height = (5 * renderer.SPOT_TRADE_CARD_ROW_HEIGHT + 0.022)
    assert renderer.SPOT_TRADE_CARD_X + renderer.SPOT_TRADE_CARD_WIDTH == \
        pytest.approx(renderer.SPOT_PRICE_AXIS_RIGHT)
    assert renderer.SPOT_TRADE_CARD_Y > renderer.SPOT_PRICE_PANEL_BOTTOM
    assert renderer.SPOT_TRADE_CARD_Y + card_height < 0.25


def test_ref_price_panel_and_integrated_volume_match_the_locked_apt_layout(monkeypatch):
    from analysis import spot_pattern_engine as renderer
    from analysis.render_contract import chart_render_dpi

    monkeypatch.delenv("SPOT_CHART_DPI", raising=False)
    source = Path(renderer.__file__).read_text(encoding="utf-8")
    # Ref.png is 2304×1296. Its measured gradient bounds are
    # x=37..2294, y=132..1187 (inclusive, allowing raster rounding).
    assert chart_render_dpi("SPOT_CHART_DPI") == 144
    assert renderer.SPOT_PRICE_AXIS_RIGHT == pytest.approx(0.9955)
    assert renderer.SPOT_PRICE_PANEL_BOTTOM == pytest.approx(0.084)
    assert renderer.SPOT_PRICE_LABEL_PAD_POINTS == pytest.approx(-34.0)
    assert renderer.SPOT_LIVE_PILL_AXES_X == pytest.approx(0.968)
    assert round(16 * 144) == 2304 and round(9 * 144) == 1296
    assert round(0.016 * 2304) == 37
    assert round(renderer.SPOT_PRICE_AXIS_RIGHT * 2304) == 2294
    assert round((1.0 - 0.898) * 1296) == 132
    assert round((1.0 - renderer.SPOT_PRICE_PANEL_BOTTOM) * 1296) == 1187
    assert "_vx = fig.add_axes" not in source
    assert "ax.bar(range(n), _vheight, bottom=_vbase" in source
    assert "_vroom_log = (_log_hi - _log_lo) * 0.088" in source


def test_renderer_rebases_detector_indices_by_absolute_anchor_time_not_window_origin():
    from analysis.spot_pattern_engine import _spot_engine_line_frame
    times = pd.date_range("2026-01-01", periods=220, freq="4h")
    source_index = 40                 # index in a 100-row detector tail
    render_index = 160                # same timestamp in the 220-row render tape
    anchor = 125.0
    slope = -0.001
    line = {
        "log_fit": True, "log_slope": slope,
        "log_intercept": math.log10(anchor) - slope * source_index,
        "x0": source_index,
        "points": [{"index": source_index, "ts": str(times[render_index]),
                    "price": anchor}],
    }
    out_slope, out_intercept, out_x0 = _spot_engine_line_frame(
        line, 0, frame_ts=list(times))
    assert out_x0 == render_index
    assert 10 ** (out_slope * render_index + out_intercept) == pytest.approx(anchor)


def test_renderer_never_pairs_an_offframe_anchor_with_another_anchors_index():
    from analysis.spot_pattern_engine import _spot_engine_line_frame
    times = pd.date_range("2026-01-01", periods=100, freq="4h")
    source_second, render_second = 80, 40
    slope = 0.001
    second_price = 125.0
    line = {
        "log_fit": True, "log_slope": slope,
        "log_intercept": math.log10(second_price) - slope * source_second,
        "x0": 10,
        "points": [
            {"index": 10, "ts": "2025-01-01", "price": 100.0},
            {"index": source_second, "ts": str(times[render_second]),
             "price": second_price},
        ],
    }
    out_slope, out_intercept, out_x0 = _spot_engine_line_frame(
        line, 0, frame_ts=list(times))
    assert out_x0 == render_second + (line["x0"] - source_second)
    assert 10 ** (out_slope * render_second + out_intercept) == \
        pytest.approx(second_price)


def test_malformed_touch_evidence_fails_closed_instead_of_raising():
    pattern = _pattern()
    pattern["lines"][0]["touch_indices"] = [10, "not-an-index", 60]
    verdict = _verdict(pattern)
    assert not verdict.allowed and verdict.reason == "LINE_EVIDENCE_MALFORMED"


def test_true_colour_encoder_never_returns_palette_png():
    from bot.messages_v7 import _encode_png
    source = Image.new("RGB", (24, 24), (12, 101, 211))
    raw = BytesIO()
    source.save(raw, "PNG")
    encoded = _encode_png(raw.getvalue())
    with Image.open(BytesIO(encoded)) as result:
        assert result.mode in {"RGB", "RGBA"}
        assert result.mode != "P"
