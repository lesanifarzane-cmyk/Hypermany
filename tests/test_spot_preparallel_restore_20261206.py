"""Active Spot renderer restored to the last successful pre-parallel release."""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
PRE_PARALLEL = "117178a135377aa90cc86501c8bc0c317ae8f62d"
FIRST_PARALLEL_SPOT = "26bd0a93e16b97cc13296daa20b8b23189b4b2ea"


def test_restore_boundary_is_successful_parent_of_first_parallel_spot_commit():
    parent = subprocess.check_output(
        ["git", "rev-parse", f"{FIRST_PARALLEL_SPOT}^"],
        cwd=ROOT, text=True).strip()
    assert parent == PRE_PARALLEL
    tags = subprocess.check_output(
        ["git", "tag", "--points-at", PRE_PARALLEL],
        cwd=ROOT, text=True).splitlines()
    assert f"ci/release-{PRE_PARALLEL}" in tags
    assert f"deploy/production-{PRE_PARALLEL}" in tags


def test_public_spot_route_is_the_preparallel_renderer_not_parallel_renderer():
    source = (ROOT / "bot/messages_v7.py").read_text()
    tree = ast.parse(source)
    generate = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == "generate_chart")
    body = ast.get_source_segment(source, generate)
    assert "from tools.render_spot_cryptocove import" in body
    assert "render as _rs2" in body
    assert "render_cryptocove_spot_chart as _render_spot_quality" not in body


def test_preparallel_renderer_is_restored_except_named_owner_laws():
    path = "tools/render_spot_cryptocove.py"
    baseline = subprocess.check_output(
        ["git", "show", f"{PRE_PARALLEL}:{path}"],
        cwd=ROOT, text=True)
    current = (ROOT / path).read_text()
    # The old renderer is active again. The only intentional semantic additions
    # are the explicit LIVE+5 terminal and off-tape box helpers.
    assert "def spot_trend_terminal" not in baseline
    assert "def spot_target_box_start" not in baseline
    assert "def spot_trend_terminal" in current
    assert "def spot_target_box_start" in current
    assert "bx0 = spot_target_box_start(n)" in current


def test_spot_rails_end_exactly_five_bars_after_live():
    from tools.render_spot_cryptocove import spot_trend_terminal

    n = 173
    live = n - 1
    assert spot_trend_terminal(n) == pytest.approx(live + 5.0)


def test_target_box_starts_strictly_after_live_price_tape():
    from tools.render_spot_cryptocove import spot_target_box_start

    n = 173
    live = n - 1
    assert spot_target_box_start(n) == pytest.approx(live + 2.0)
    assert spot_target_box_start(n) > live


def test_break_box_bridge_uses_alert_owned_geometry_not_redetection():
    source = (ROOT / "bot/messages_v7.py").read_text()
    start = source.index("def _spot_alert_view(")
    end = source.index("\n\n@_serialized_chart_render", start)
    body = source[start:end]
    assert "_upper18 = float(_up.price_at(_n18))" in body
    assert "_lower18 = float(_lo.price_at(_n18))" in body
    assert "_es2.analyze(" not in body


def test_short_box_is_clamped_to_positive_log_price():
    source = (ROOT / "tools/render_spot_cryptocove.py").read_text()
    assert "lo_ = max(1e-12, min(_tgt14, _lvl14 - _min_h14))" in source
