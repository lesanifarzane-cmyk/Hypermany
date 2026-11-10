"""Regression guards for immutable chart geometry and alert retention."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

from analysis.quality_engine import apply_alert_snapshot, freeze_alert_snapshot
from tools.render_spot_cryptocove import spot_box_anchor_index, spot_window_count
import pandas as pd


SOURCE = Path("bot/messages_v7.py")


def _function_nodes(tree, name):
    return [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    ]


def _calls(node):
    return [child for child in ast.walk(node) if isinstance(child, ast.Call)]


def _call_name(call):
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def test_final_chart_does_not_paint_pivot_helper_markers():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    funcs = _function_nodes(tree, "generate_chart")
    assert funcs, "generate_chart must remain the chart entry point"
    calls = [call for fn in funcs for call in _calls(fn)]
    assert not [
        call for call in calls
        if isinstance(call.func, ast.Attribute) and call.func.attr == "scatter"
    ], "temporary pivot/anchor scatter markers must not remain on final charts"


def test_final_chart_never_refits_stored_geometry_per_timeframe():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    funcs = _function_nodes(tree, "generate_chart")
    assert funcs
    calls = [call for fn in funcs for call in _calls(fn)]
    assert not [
        call for call in calls
        if _call_name(call) in {"_refit_viva_points", "detect_patterns"}
    ], "render path must use stored geometry, not detector/refit fallbacks"
    source = SOURCE.read_text(encoding="utf-8")
    assert "_allow_refit65 = False" in source


def test_primary_structural_line_weights_respect_1_8pt_floor():
    source = SOURCE.read_text(encoding="utf-8")
    assert "_pat.setdefault(\"_lw36\", 1.8 if _faint_major8 else (" in source
    assert "_lw9, _al9 = 1.8, (0.72 if _far9 else 0.95)" in source


def test_first_alert_geometry_snapshot_is_deep_frozen_and_reapplied():
    candidate = SimpleNamespace(
        metadata={
            "render_patterns": [{"type": "WEDGE_FALLING", "lines": [{"side": "HIGH"}]}],
            "chart_view_tf": "4h",
            "pattern_frame_bars": 220,
            "selected_anchor_points": [{"index": 12, "price": 1.25}],
        },
        setup_code="PINVAL",
        trigger_timeframe="4h",
        symbol="BTCUSDT",
        signal_id="PINVAL-BTC-001",
    )
    frozen = freeze_alert_snapshot(candidate)
    assert candidate.metadata["snapshot_locked"] is True
    assert frozen["render_patterns"][0]["type"] == "WEDGE_FALLING"

    candidate.metadata["render_patterns"][0]["type"] = "RECTANGLE"
    candidate.metadata["chart_view_tf"] = "1d"
    assert apply_alert_snapshot(candidate) is True
    assert candidate.metadata["render_patterns"][0]["type"] == "WEDGE_FALLING"
    assert candidate.metadata["chart_view_tf"] == "4h"


def test_spot_crypto_cove_renderer_does_not_leave_pivot_dots():
    spot_source = Path("tools/render_spot_cryptocove.py").read_text(encoding="utf-8")
    tree = ast.parse(spot_source)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert not [
        node for node in calls
        if isinstance(node.func, ast.Attribute) and node.func.attr == "scatter"
    ], "Spot pattern touch/pivot markers must not remain on the final chart"


def test_first_detailed_alert_retention_function_never_deletes_original_package():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    funcs = _function_nodes(tree, "purge_candidate_alert_posts")
    assert funcs
    calls = [_call_name(call) for call in _calls(funcs[0])]
    assert "delete_message" not in calls
    assert "delete_messages" not in calls


def test_spot_window_has_160_bar_floor_and_expands_for_major_structure():
    assert spot_window_count("4h", 150, 220) >= 160
    # A long pattern needs more room than the floor; the renderer may expand.
    assert spot_window_count("1w", 20, 320) > 160


def test_spot_target_box_anchors_to_exact_trigger_candle_not_latest_bar():
    df = pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2026-11-09T00:00:00Z",
            "2026-11-09T04:00:00Z",
            "2026-11-09T08:00:00Z",
        ], utc=True)
    })
    index, fallback = spot_box_anchor_index(
        df, {"tool_entry_ts": "2026-11-09T04:00:00Z"}, x_from=0
    )
    assert index == 1
    assert fallback is False


def test_spot_target_box_uses_visible_safe_fallback_when_trigger_timestamp_missing():
    df = pd.DataFrame({"timestamp": pd.to_datetime([
        "2026-11-09T00:00:00Z", "2026-11-09T04:00:00Z"
    ], utc=True)})
    index, fallback = spot_box_anchor_index(df, {"tool_entry_ts": "missing"}, x_from=1)
    assert index == 1
    assert fallback is True

def test_techclassic_public_identity_is_not_mislabeled_as_tlbreak():
    source = Path("analysis/pattern_engine.py").read_text(encoding="utf-8")
    assert '"public_code": generate_viva_public_code(setup_code, style)' in source
    assert '"public_code": generate_viva_public_code("TLBREAK", style)' not in source

def test_alert_snapshot_survives_future_candidate_absorbs():
    source = Path("database/candidate_store.py").read_text(encoding="utf-8")
    assert '"alert_snapshot"' in source
    assert '"chart_view_tf"' in source
    assert '"tool_entry_ts"' in source


def test_first_detailed_alert_freezes_snapshot_after_chart_package():
    source = Path("main.py").read_text(encoding="utf-8")
    educate = _function_nodes(ast.parse(source), "_educate")
    assert educate
    calls = [_call_name(call) for call in _calls(educate[0])]
    assert "send_educational_setup" in calls
    assert "freeze_alert_snapshot" in calls
    assert "education_chart_message_id" in source
