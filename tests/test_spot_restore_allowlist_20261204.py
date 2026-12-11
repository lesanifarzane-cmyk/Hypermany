"""Function-level provenance allowlist for the 30 Nov Spot restoration.

Detector/adapter function deltas are asserted in test_spot_restore_20261130.
This file proves that every other divergence inside the two Spot
orchestration/renderer modules is explicitly confined to publication lifecycle,
accepted graphics, composition, or the reviewed spacing/history corrections.
"""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import subprocess


ROOT = Path(__file__).parents[1]
DEPLOY_SOURCE = "2223e277b53ad4b3b29cf02f321feda668b5d789"
CURRENT_GRAPHICS = "20b85ba463ca4455e91596407d59da0ef8dc50ac"


def _source(path: str, revision: str | None = None) -> str:
    if revision:
        return subprocess.check_output(
            ["git", "show", f"{revision}:{path}"], cwd=ROOT, text=True)
    return (ROOT / path).read_text()


def _functions(source: str) -> dict[str, str]:
    tree = ast.parse(source)
    lines = source.splitlines()
    result = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            segment = "\n".join(lines[node.lineno - 1:node.end_lineno])
            result[node.name] = hashlib.sha256(segment.encode()).hexdigest()
    return result


def _function_text(source: str, name: str) -> str:
    tree = ast.parse(source)
    lines = source.splitlines()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            return "\n".join(lines[start - 1:node.end_lineno])
    raise KeyError(name)


SPOT_ENGINE_CHANGED = {
    "_best_break_per_tf", "_spot_break_lock_key", "spot_break_lock_check",
    "_spot_budget_counts", "_spot_journey_slot", "build_spot_alert_candidate",
    "build_spot_candidate", "prioritize_spot_chart_items",
    "prioritize_spot_macro_items", "scan_spot_alerts",
    "scan_spot_long_frame_confirms", "select_best_spot_timeframe",
    "spot_alert_check", "spot_alert_commit", "spot_chain_bind_geometry",
    "spot_chain_chart_cap", "spot_chain_chart_commit",
    "spot_chart_budget_available",
    "spot_chart_budget_commit", "spot_chart_budget_slots_left",
    "spot_signals_for", "_spot_principal_patterns", "_stage_for_pattern",
}
SPOT_ENGINE_ADDED = {
    "_ascii_public_code", "_item_geometry_id", "_spot_budget_lane_cap",
    "_spot_chain_index_key", "_spot_chain_kv_key", "_spot_chain_set_index",
    "_spot_chain_storage_key",
    "_spot_day_high_water", "_spot_event_day", "_spot_optional_chart_cap",
    "_spot_pattern_formation_index", "select_strongest_spot_scan_items",
    "spot_chain_abort_stage", "spot_chain_claim_is_active",
    "spot_chain_claim_stage", "spot_chain_commit_stage",
    "spot_chain_predecessor", "spot_chain_snapshot", "spot_chain_stage_mid",
    "spot_domino_stage", "spot_stage_history_eligibility",
    "_spot_chain_visual", "spot_public_chart_state",
}
SPOT_RENDERER_CHANGED = {
    "_spot_draw_live_time_tag", "_spot_logo_image", "_spot_target_view_bound",
    "render_cryptocove_spot_chart",
}
SPOT_RENDERER_ADDED = {
    "_spot_candle_view_bounds", "_spot_final_viewport_plan",
    "_spot_logo_tip_fraction", "_spot_prepare_render_lines",
    "_spot_watermark_image",
    "_spot_projection_display_x", "_spot_projected_line_xy",
    "_spot_public_composition_metrics",
    "spot_public_spacing_plan",
}


def _assert_exact_delta(path: str, changed: set[str], added: set[str]) -> None:
    old = _functions(_source(path, DEPLOY_SOURCE))
    current = _functions(_source(path))
    actual_changed = {
        name for name in old.keys() & current.keys()
        if old[name] != current[name]
    }
    assert actual_changed == changed
    assert set(current) - set(old) == added
    assert set(old) - set(current) == set()


def test_spot_orchestration_deltas_are_only_the_reviewed_allowlist():
    _assert_exact_delta(
        "analysis/spot_engine.py", SPOT_ENGINE_CHANGED, SPOT_ENGINE_ADDED)


def test_spot_renderer_deltas_are_only_graphics_composition_and_spacing():
    _assert_exact_delta(
        "analysis/spot_pattern_engine.py",
        SPOT_RENDERER_CHANGED, SPOT_RENDERER_ADDED)


def test_latest_approved_logo_functions_are_exactly_from_20b85ba():
    path = "analysis/spot_pattern_engine.py"
    current = _source(path)
    approved = _source(path, CURRENT_GRAPHICS)
    for name in ("_spot_logo_tip_fraction", "_spot_logo_image"):
        assert _function_text(current, name) == _function_text(approved, name)
