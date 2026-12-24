"""Owner correction: Spot is local-only, TechClassic-strict, and one-chart.

These regressions lock the 19 Oct acceptance boundary before implementation:
all four Spot TFs remain active, no MACRO geometry can reach publication, every
public shape is local/near-live and same-episode, the renderer never re-detects,
one geometry owns one physical chart, and the only chart labels are INSIDE,
FIRST TOUCH, BREAKING, or CLOSED BREAK.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest


def _frame(n: int = 180) -> pd.DataFrame:
    x = np.arange(n, dtype=float)
    close = 100.0 + 0.45 * np.sin(x / 7.0)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="4h"),
        "open": close - 0.15,
        "high": close + 2.0,
        "low": close - 2.0,
        "close": close,
        "volume": np.full(n, 1_000.0),
    })


def _line(side: str, level: float, touches) -> dict:
    touches = list(touches)
    return {
        "side": side,
        "slope": 0.0,
        "intercept": float(level),
        "x0": min(touches),
        "x1": max(touches),
        "touch_indices": touches,
        "touch_count": len(touches),
        "points": [
            {"index": min(touches), "price": float(level)},
            {"index": max(touches), "price": float(level)},
        ],
        "exact_anchor_pair": True,
    }


def _pattern(high=(120, 145, 170), low=(125, 150, 175),
             upper=102.0, lower=98.0) -> dict:
    return {
        "type": "RECTANGLE_BULLISH",
        "law_slug": "RECTANGLE_BULLISH",
        "shape": "box",
        "lines": [
            _line("HIGH", upper, high),
            _line("LOW", lower, low),
        ],
    }


@pytest.fixture()
def isolated_kv(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "spot-local.db"))
    from database import bot_kv

    bot_kv._reset_cache()
    yield bot_kv
    bot_kv._reset_cache()


def test_all_four_timeframes_remain_but_macro_discovery_is_dead(monkeypatch):
    from analysis import spot_adapter, spot_engine

    assert spot_engine.SPOT_TRIGGERS == ("4h", "1d", "3d", "1w")
    principal = _pattern()
    monkeypatch.setattr(spot_adapter, "detect_spot_principal",
                        lambda frame, tf: principal)
    monkeypatch.setattr(
        spot_adapter, "detect_spot_macro_patterns",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("retired MACRO detector was called")))

    assert spot_adapter.detect_spot_patterns(
        _frame(), "1d", include_macro=True) == [principal]

    seen = {}

    def capture(frame, tf, *, include_macro=False):
        seen["include_macro"] = include_macro
        return [principal]

    monkeypatch.setattr(spot_adapter, "detect_spot_patterns", capture)
    assert spot_engine._spot_principal_patterns(_frame(), "1d") == [principal]
    assert seen == {"include_macro": False}


@pytest.mark.parametrize("tf", ["4h", "1d", "3d", "1w"])
def test_local_techclassic_contract_accepts_near_complete_same_episode(tf):
    from analysis.spot_adapter import spot_local_geometry_contract

    verdict = spot_local_geometry_contract(_pattern(), _frame(), tf)
    assert verdict.allowed is True, verdict
    assert verdict.reason == "OK"
    assert verdict.details["contract"] == "SPOT_LOCAL_TECHCLASSIC_V1"


@pytest.mark.parametrize(
    "pattern,reason",
    [
        (_pattern(high=(5, 30, 60), low=(8, 34, 63)),
         "LOCAL_EDGE_STALE"),
        (_pattern(high=(100, 130, 160), low=(10, 40, 70)),
         "EDGES_NOT_SAME_EPISODE"),
        (_pattern(upper=145.0, lower=55.0),
         "GEOMETRY_TOO_FAR_FROM_LIVE"),
        ({"type": "WEDGE_FALLING", "law_slug": "WEDGE_FALLING",
          "shape": "converging", "lines": [_line("HIGH", 102, (100, 130, 160))]},
         "PATTERN_REQUIRES_TWO_COMPLETE_EDGES"),
    ],
)
def test_local_techclassic_contract_silences_old_disjoint_far_or_incomplete(
        pattern, reason):
    from analysis.spot_adapter import spot_local_geometry_contract

    verdict = spot_local_geometry_contract(pattern, _frame(), "4h")
    assert verdict.allowed is False
    assert verdict.reason == reason


def test_selected_incoherent_named_pair_fails_closed_instead_of_downgrade(
        monkeypatch):
    from analysis import engine_spot

    selected = SimpleNamespace()
    monkeypatch.setattr(engine_spot, "best_pattern",
                        lambda *a, **k: selected)
    monkeypatch.setattr(engine_spot, "_spot_selected_pair_reject_reason",
                        lambda *a, **k: "PATTERN_EDGES_TEMPORALLY_DISJOINT")
    monkeypatch.setattr(
        engine_spot, "selected_active_upper_trendline",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("an incomplete named pair was downgraded/refit")))

    assert engine_spot.analyze(_frame(), "4h") is None


def test_public_spot_renderer_never_redetects_or_refits_missing_geometry():
    import bot.messages_v7 as messages

    source = inspect.getsource(messages.generate_chart)
    start = source.index("if _is_spot:")
    stop = source.index("# Always initialize chart-only", start)
    spot_branch = source[start:stop]
    assert "_es2.analyze(" not in spot_branch
    assert "_spot_alert_view(candidate, df, _tf2)" in spot_branch


def test_one_geometry_owns_one_physical_chart_across_lifecycle(isolated_kv):
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage, spot_chain_snapshot,
    )

    first = spot_chain_claim_stage(
        "LOCALUSDT", "4h", "LIVE", "geometry-local-1", "initial",
        public_code="VIVA-SPOT-Y101019", now=1_798_000_000.0,
        event_at="2026-10-19T08:00:00Z")
    assert first["acquired"] is True
    assert first["chart_required"] is True
    assert spot_chain_commit_stage(
        "LOCALUSDT", "4h", "LIVE", "geometry-local-1", "initial",
        first["code"], token=first["token"], photo_mid=101, text_mid=102)

    closed = spot_chain_claim_stage(
        "LOCALUSDT", "4h", "LIVE", "geometry-local-1", "break_close",
        public_code=first["code"], now=1_798_003_600.0,
        event_at="2026-10-19T09:00:00Z")
    assert closed["acquired"] is True
    assert closed["chart_required"] is False
    assert closed["reuse_photo_mid"] == 101
    assert spot_chain_commit_stage(
        "LOCALUSDT", "4h", "LIVE", "geometry-local-1", "break_close",
        first["code"], token=closed["token"],
        photo_mid=closed["reuse_photo_mid"], text_mid=202)

    book = spot_chain_snapshot("LOCALUSDT", "4h", "LIVE")
    assert book["charts"] == 1
    assert book["visual"]["photo"] == 101
    assert book["visual"]["state"] == "INSIDE"
    assert book["nodes"]["break_close"]["photo"] == 101
    assert book["nodes"]["break_close"]["visual_reused"] is True


def test_public_chart_state_vocabulary_is_exactly_the_four_owner_states():
    from analysis.spot_engine import (
        SPOT_PUBLIC_CHART_STATES, spot_public_chart_state,
    )

    assert SPOT_PUBLIC_CHART_STATES == {
        "INSIDE", "FIRST_TOUCH", "BREAKING", "CLOSED_BREAK"}
    samples = [
        ({"stage": "INSIDE"}, "INSIDE"),
        ({"stage": "TOUCH"}, "FIRST_TOUCH"),
        ({"stage": "NEAR_BREAK"}, "BREAKING"),
        ({"stage": "BREAK_UP", "_event_source": "ticker"}, "BREAKING"),
        ({"stage": "BREAK_UP", "_event_source": "closed"}, "CLOSED_BREAK"),
        ({"stage": "CONFIRM"}, "CLOSED_BREAK"),
    ]
    assert {spot_public_chart_state(item) for item, _ in samples} \
        <= SPOT_PUBLIC_CHART_STATES
    for item, expected in samples:
        assert spot_public_chart_state(item) == expected


def test_local_inside_is_a_real_state_and_macro_inside_is_never_emitted():
    from analysis.spot_engine import _atr, _stage_for_pattern

    frame = _frame()
    pattern = _pattern(upper=110.0, lower=90.0)
    state = _stage_for_pattern(pattern, frame, _atr(frame), len(frame) - 1)
    assert state["stage"] == "INSIDE"
    assert state["stage"] != "MACRO_INSIDE"


def test_spot_small_logo_is_surgically_sharp_and_watermark_stays_untouched():
    """Only top-right rasterisation changes; size, position, watermark do not."""
    from tools import render_spot_cryptocove as renderer

    watermark = np.asarray(renderer._logo_img())
    header = np.asarray(renderer._header_logo_img())
    assert watermark.shape == (1148, 1096, 4)
    assert header.shape == (81, 77, 3) and header.dtype == np.uint8
    render_source = inspect.getsource(renderer.render)
    header_source = inspect.getsource(renderer._header_logo_img)
    assert "vivasignals-logo@4x.png" in header_source
    assert "SPOT_HEADER_LOGO_HEIGHT_PX" in header_source
    # Existing top-right anchors remain fixed; the ~81px frame is made exactly
    # 81 native canvas pixels so there is no hidden second resize.
    assert "float(_lim.shape[0])" in render_source
    assert "float(fig.dpi)" in render_source
    assert "_right30 = 0.982" in render_source
    assert "fig.add_axes([_lx30, 0.958 - _lh30 / 2.0" in render_source
    # Header is already final pixels: no canvas resize, blend, frame or padding.
    assert 'interpolation="none", resample=False' in render_source
    assert "frameon=False" in render_source
    assert "patch.set_visible(False)" in render_source
    # The accepted translucent central watermark remains exactly on _logo_img.
    assert "_w_ax.imshow(_logo_img(), alpha=0.10" in render_source


def test_spot_header_logo_matches_one_lanczos_white_composite_byte_for_byte():
    from pathlib import Path
    from PIL import Image
    from tools import render_spot_cryptocove as renderer

    source_path = (Path(renderer.__file__).resolve().parents[1]
                   / "assets" / "vivasignals-logo@4x.png")
    source = Image.open(source_path).convert("RGBA")
    bounds = source.getchannel("A").getbbox()
    if bounds:
        source = source.crop(bounds)
    height = 81
    width = max(1, int(round(source.width * height / source.height)))
    resampling = getattr(Image, "Resampling", Image)
    final_rgba = source.resize((width, height), resampling.LANCZOS)
    white = Image.new("RGBA", final_rgba.size, (255, 255, 255, 255))
    white.alpha_composite(final_rgba)
    expected = np.asarray(white.convert("RGB"), dtype=np.uint8)

    assert np.array_equal(renderer._header_logo_img(), expected)


def test_spot_header_reaches_production_canvas_byte_for_byte(tmp_path, monkeypatch):
    """The prepared 77×81 RGB pixels survive Agg with zero second resample."""
    from PIL import Image
    from tools import render_spot_cryptocove as renderer

    monkeypatch.setenv("SPOT_CHART_DPI", "144")
    output = tmp_path / "spot-header-native-pixels.png"
    result = renderer.render(
        _frame(150),
        {"tf": "4h", "x0": 20, "breakout": {"status": "INSIDE"}},
        path=str(output), symbol="BTCUSDT")
    assert result == str(output)

    canvas = np.asarray(Image.open(output).convert("RGB"))
    expected = renderer._header_logo_img()
    assert canvas.shape == (1296, 2304, 3)
    height, width = canvas.shape[:2]
    mark_h, mark_w = expected.shape[:2]
    # Approved anchors: right edge 0.982 and vertical centre 0.958.
    left = int(round(0.982 * width - mark_w))
    top = int(round(height - (0.958 * height + mark_h / 2.0)))
    assert np.array_equal(canvas[top:top + mark_h, left:left + mark_w],
                          expected)


def test_macro_lane_cannot_claim_or_build_a_rolling_queue_candidate(isolated_kv):
    from analysis.spot_engine import (
        build_spot_candidate, spot_chain_chart_cap, spot_chain_claim_stage,
    )

    assert spot_chain_chart_cap() == 1
    claim = spot_chain_claim_stage(
        "OLDUSDT", "1d", "MACRO", "retired-macro", "initial")
    assert claim["acquired"] is False
    assert claim["reason"] == "SPOT_MACRO_RETIRED"

    command = _pattern()
    command.update({"spot_macro": True, "spot_lane": "MACRO"})
    item = {
        "symbol": "OLDUSDT", "tf": "1d", "entry": 100.0, "sl": 90.0,
        "targets": [110.0, 120.0, 130.0], "pattern_commands": [command],
        "spot_macro": True, "spot_lane": "MACRO",
    }
    assert build_spot_candidate(item) is None


def test_text_progression_reuses_photo_without_uploading_a_second_chart(
        isolated_kv, monkeypatch):
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage, spot_chain_snapshot,
    )
    import bot.messages_v7 as messages

    first = spot_chain_claim_stage(
        "TEXTUSDT", "4h", "LIVE", "geometry-text", "initial",
        public_code="VIVA-SPOT-Y101020", now=1_798_000_000.0,
        event_at="2026-10-19T08:00:00Z")
    assert first["acquired"]
    assert spot_chain_commit_stage(
        "TEXTUSDT", "4h", "LIVE", "geometry-text", "initial",
        first["code"], token=first["token"], photo_mid=301, text_mid=302)
    progression = spot_chain_claim_stage(
        "TEXTUSDT", "4h", "LIVE", "geometry-text", "break_close",
        public_code=first["code"], now=1_798_003_600.0,
        event_at="2026-10-19T09:00:00Z")
    assert progression["acquired"] and progression["chart_required"] is False

    sent = []
    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "-100101020")
    monkeypatch.setattr(messages, "_publication_score_gate",
                        lambda *a, **k: True)
    monkeypatch.setattr(
        messages, "_post_stage_chart_then_text",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("text progression attempted a second chart")))

    def send_text(owner, stage, role, text, chat, reply_to=None, **kwargs):
        sent.append((owner, stage, role, text, chat, reply_to))
        return 402

    monkeypatch.setattr(messages, "_post_stage_text_only", send_text)
    item = {
        "symbol": "TEXTUSDT", "tf": "4h", "stage": "CLOSED_BREAK",
        "side": "HIGH", "pattern": "RECTANGLE_BULLISH",
        "pattern_fa": "مستطیل صعودی", "rule_fa": "هندسه محلی",
        "close": 103.0, "edge": 102.0, "atr": 1.0,
        "distance_pct": 0.9, "vol_ratio": 1.0,
        "spot_pattern_id": "geometry-text", "spot_lane": "LIVE",
        "spot_macro": False, "pattern_commands": [_pattern()],
        "_domino_stage": "break_close", "_domino_claim": progression,
        "chain_code": first["code"],
    }
    mid = messages.send_spot_alert(
        item, None, signal_id=first["code"],
        artifact_stage="spot_break_close")
    assert mid == 402
    assert len(sent) == 1
    assert sent[0][1:3] == ("spot_break_close", "spot")
    assert sent[0][4:] == ("-100101020", 302)
    book = spot_chain_snapshot("TEXTUSDT", "4h", "LIVE")
    assert book["charts"] == 1
    assert book["nodes"]["break_close"]["photo"] == 301
    assert book["nodes"]["break_close"]["text"] == 402


def test_renderer_boundary_rejects_incomplete_or_merged_commands():
    import bot.messages_v7 as messages

    frame = _frame()
    incomplete = _pattern()
    incomplete["lines"] = incomplete["lines"][:1]
    candidate = SimpleNamespace(
        metadata={"market": "SPOT", "spot_lane": "LIVE",
                  "render_patterns": [incomplete]},
        direction="LONG", planned_entry=100.0)
    assert messages._spot_alert_view(candidate, frame, "4h") is None

    candidate.metadata["render_patterns"] = [_pattern(), _pattern()]
    assert messages._spot_alert_view(candidate, frame, "4h") is None
