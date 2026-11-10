"""Regression guards for the immutable chart-geometry rendering law.

These are source-level safety tests: they prevent the renderer from painting
pivot helper markers or silently re-fitting a stored pattern on another TF.
"""
from __future__ import annotations

import ast
from pathlib import Path


SOURCE = Path("bot/messages_v7.py")


def _function_nodes(tree, name):
    return [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    ]


def _calls(node):
    return [
        child for child in ast.walk(node)
        if isinstance(child, ast.Call)
    ]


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
        if _call_name(call) in {"scatter", "plot"}
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "scatter"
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


def test_renderer_refit_gate_is_hard_disabled():
    source = SOURCE.read_text(encoding="utf-8")
    assert "_allow_refit65 = False" in source
    assert 'R65_SPOT_CHART_REFIT", "0"' not in source
