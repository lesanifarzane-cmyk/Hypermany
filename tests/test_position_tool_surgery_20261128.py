"""Regression proof for the shared futures Long/Short tool surgery.

Reference incident: BLURUSDT · 2H · SWING · LONG · TECHCLASSIC · T725899.
The renderer used the newest candle count for both horizontal edges and painted
profit from the legacy scalar TP field.  The later temporal clarification also
forbids price-only escape and any 2H→4H step.  These tests lock the shared
cross-setup contract.
"""
from __future__ import annotations

import pandas as pd
import pytest

from analysis.models import SignalCandidate
from analysis.position_tool import (TOOL_FORWARD_BARS, ensure_tool_time_anchors,
                                    tool_time_anchors)
from bot.messages_v7 import (_capture_render_plan, _final_stop_guard,
                             _lifecycle_view_plan, _position_tool_x_bounds,
                             _render_ladder_plan, _restore_render_plan,
                             _tool_band)


ENTRY = 0.01058
STOP = 0.0068371560000000005
TARGETS = [0.013699036666666668, 0.016818073333333336, 0.01993711]
WEIGHTS = [60.0, 20.0, 20.0]
ENTRY_TS = pd.Timestamp("2026-11-25 16:00:00")
RIGHT_TS = pd.Timestamp("2026-11-26 01:00:00")  # 4.5 × 2H, frozen once


def _blur(setup="TECHCLASSIC"):
    cand = SignalCandidate(
        signal_id=f"viva-BLUR-SW-{setup}-11251648-29F4",
        symbol="BLURUSDT", style="SWING", setup_code=setup,
        setup_name=setup, strategy_fa=setup, direction="LONG", score=10,
        status="CONFIRMED", entry_zone_bottom=ENTRY, entry_zone_top=ENTRY,
        planned_entry=ENTRY, sl=STOP, tp1=TARGETS[0], tp2=TARGETS[-1],
        rr_tp1=5 / 6, rr_tp2=2.5, bias="BULLISH", trigger_timeframe="2h",
        confirmed_at=ENTRY_TS.isoformat(),
        metadata={
            "tool_entry_ts": ENTRY_TS.isoformat(),
            "target_ladder": {"targets": list(TARGETS),
                              "weights": list(WEIGHTS), "hit_index": 0},
            "confirmed_snapshot": {
                "entry": ENTRY, "sl": STOP, "tp1": TARGETS[0],
                "tp2": TARGETS[-1], "targets": list(TARGETS),
                "weights": list(WEIGHTS), "snapshot_phase": "CONFIRMED",
                "tool_entry_ts": ENTRY_TS.isoformat(),
                "trigger_timeframe": "2h", "direction": "LONG",
            },
        },
    )
    return cand


def _row(ts, close=0.0090, high=0.0092, low=0.0088):
    return {"timestamp": pd.Timestamp(ts), "open": close, "high": high,
            "low": low, "close": close, "volume": 1000.0}


def test_blur_has_three_equal_explicit_render_targets():
    targets, weights = _render_ladder_plan(_blur())
    assert targets == pytest.approx(TARGETS)
    assert weights == pytest.approx(WEIGHTS)
    steps = [targets[0] - ENTRY, targets[1] - targets[0],
             targets[2] - targets[1]]
    assert max(steps) - min(steps) < 1e-12


def test_a_declared_two_target_plan_fails_closed_instead_of_painting_two_tps():
    cand = _blur()
    cand.metadata.pop("confirmed_snapshot")
    cand.metadata["target_ladder"] = {
        "targets": [TARGETS[0], TARGETS[-1]], "weights": [60, 40]
    }
    assert _render_ladder_plan(cand) == ([], [])


def test_scalar_legacy_fallback_still_materializes_three_equal_sections():
    cand = _blur()
    cand.metadata = {"tool_entry_ts": ENTRY_TS.isoformat()}
    targets, weights = _render_ladder_plan(cand)
    assert targets == pytest.approx([
        ENTRY + (TARGETS[-1] - ENTRY) / 3,
        ENTRY + 2 * (TARGETS[-1] - ENTRY) / 3,
        TARGETS[-1],
    ])
    assert weights == pytest.approx(WEIGHTS)


def test_render_geometry_restore_cannot_overwrite_the_execution_plan():
    cand = _blur()
    guard = _capture_render_plan(cand)

    # Reproduce the stale render_identity payload that used to win *inside*
    # generate_chart after the stage's canonical-plan validation had passed.
    cand.planned_entry = 0.0090
    cand.sl = 0.0070
    cand.tp1 = 0.0110
    cand.tp2 = 0.0130
    cand.metadata["target_ladder"] = {
        "targets": [0.0110, 0.0130], "weights": [60, 40]
    }
    cand.metadata["confirmed_snapshot"] = {
        "entry": 0.0090, "sl": 0.0070, "targets": [0.0110, 0.0130]
    }
    cand.metadata["tool_entry_ts"] = "2030-01-01T00:00:00"

    _restore_render_plan(cand, guard)
    assert cand.planned_entry == pytest.approx(ENTRY)
    assert cand.sl == pytest.approx(STOP)
    targets, weights = _render_ladder_plan(cand)
    assert targets == pytest.approx(TARGETS)
    assert weights == pytest.approx(WEIGHTS)
    assert tool_time_anchors(cand)[0] == ENTRY_TS


def test_production_v1_render_identity_can_restore_shapes_but_not_delete_plan():
    from analysis.snapshot_lock import lock_render_geometry, snapshot_key

    cand = _blur()
    guard = _capture_render_plan(cand)
    frozen_pattern = [{"type": "RANGE", "ts0": "2026-11-20T00:00:00",
                       "bottom": 0.008, "top": 0.011}]
    store = {snapshot_key(cand.signal_id): {
        "snapshot_version": 1,
        "render_patterns": frozen_pattern,
        "render_zones": [],
        # Exact production defect: old v1 records did not contain a target plan.
    }}
    assert lock_render_geometry(
        cand, kv_get=lambda key: store.get(key),
        kv_set=lambda key, value: store.__setitem__(key, value)) == "RESTORED"
    assert "target_ladder" not in cand.metadata  # reproduced stale-lock deletion

    _restore_render_plan(cand, guard)
    assert cand.metadata["render_patterns"] == frozen_pattern
    targets, weights = _render_ladder_plan(cand)
    assert targets == pytest.approx(TARGETS)
    assert weights == pytest.approx(WEIGHTS)


def test_second_time_anchor_is_stamped_once_and_never_moves():
    cand = _blur()
    cand.metadata.pop("confirmed_snapshot")
    assert "tool_right_ts" not in cand.metadata
    left, right = ensure_tool_time_anchors(cand)
    assert left == ENTRY_TS and right == RIGHT_TS
    first = cand.metadata["tool_right_ts"]

    cand.confirmed_at = "2030-01-01T00:00:00"
    ensure_tool_time_anchors(cand)
    assert cand.metadata["tool_right_ts"] == first


def test_tool_coordinates_do_not_follow_a_later_last_candle_for_any_setup():
    initial_index = pd.date_range(end="2026-11-25 14:00:00", periods=150, freq="2h")
    later_index = pd.date_range(start=initial_index[0], periods=175, freq="2h")
    for setup in ("TECHCLASSIC", "ALBROX", "TLBREAK", "PINVAL"):
        cand = _blur(setup)
        x0_initial, x1_initial = _position_tool_x_bounds(cand, initial_index)
        x0_later, x1_later = _position_tool_x_bounds(cand, later_index)
        # Candle coordinates are centers; -0.5 puts the left boundary before
        # the confirmation bucket so that starting candle is wholly enclosed.
        assert (x0_initial, x1_initial) == pytest.approx((149.5, 154.0))
        # The anchored bucket does not follow an extended tape.
        assert (x0_later, x1_later) == pytest.approx((149.5, 154.0))
        assert x1_later - x0_later == pytest.approx(TOOL_FORWARD_BARS)


def test_display_projection_preserves_candle_count_instead_of_absolute_duration():
    cand = _blur()
    ensure_tool_time_anchors(cand)
    cand.metadata["chart_view_tf"] = "4h"  # projection primitive is generic
    index_4h = pd.date_range(start="2026-11-13 04:00:00", periods=100, freq="4h")
    x0, x1 = _position_tool_x_bounds(cand, index_4h)
    # The accepted 4.5-candle width remains 4.5 display columns; it does not
    # shrink to 2.25 merely because 4H is twice the native 2H duration.
    assert x1 - x0 == pytest.approx(TOOL_FORWARD_BARS)
    left, right = tool_time_anchors(cand)
    assert (left, right) == (ENTRY_TS, RIGHT_TS)


def test_blur_stop_wick_inside_time_span_never_changes_timeframe():
    cand = _blur()
    frame = pd.DataFrame([
        _row(ENTRY_TS + pd.Timedelta(hours=2)),
        # Before the right edge; the wick traverses the frozen first stop.
        _row(ENTRY_TS + pd.Timedelta(hours=4), close=0.00705,
             high=0.00730, low=0.00670),
    ])
    # Price contact is an execution result, not a temporal escape.  Moreover,
    # the clarified ladder contains no 2H→4H transition at all.
    assert _lifecycle_view_plan(cand, frame=frame) == ("2h", 0, "")


def test_2h_trigger_has_no_third_timeframe_even_after_time_edge():
    cand = _blur()
    inside = pd.DataFrame([
        _row(ENTRY_TS + pd.Timedelta(hours=2 * i)) for i in range(1, 5)
    ])
    assert _lifecycle_view_plan(cand, frame=inside)[:2] == ("2h", 0)

    outside = pd.concat([
        inside,
        pd.DataFrame([_row(ENTRY_TS + pd.Timedelta(hours=10))]),
    ], ignore_index=True)
    assert _lifecycle_view_plan(cand, frame=outside) == ("2h", 0, "")


def test_no_candle_evidence_means_no_clock_only_step_up():
    cand = _blur()
    view, escaped, note = _lifecycle_view_plan(
        cand, frame=None, now=ENTRY_TS + pd.Timedelta(days=30))
    assert (view, escaped, note) == ("2h", 0, "")


def test_generic_display_stop_policy_cannot_reclamp_a_frozen_initial_stop():
    guarded = _final_stop_guard(_blur())
    assert guarded.sl == pytest.approx(STOP)
    assert guarded.metadata["confirmed_snapshot"]["sl"] == pytest.approx(STOP)


def test_trailing_stop_cannot_move_the_original_red_tool_band():
    cand = _blur()
    cand.sl = 0.0110
    cand.metadata["original_sl"] = STOP
    cand.metadata["current_trailing_sl"] = 0.0110
    lo, hi = _tool_band(cand)
    assert lo == pytest.approx(STOP)
    assert hi == pytest.approx(TARGETS[-1])


def test_renderer_has_no_live_relative_tool_edges_or_zone_clamp():
    from pathlib import Path

    source = (Path(__file__).parents[1] / "bot" / "messages_v7.py").read_text(
        encoding="utf-8")
    assert "tool_end = count + 4.5" not in source
    assert "_zone_left_edge(tool_end, tool_start" not in source
    assert "tool_start, tool_end = _position_tool_x_bounds(candidate, frame.index)" in source
    assert "ax.hlines(level, tool_start, tool_end" in source
    assert 'label = f"TP{_rank}"' in source
