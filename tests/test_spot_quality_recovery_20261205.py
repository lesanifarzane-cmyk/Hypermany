"""Spot incident recovery: real-tape framing, projection and macro coherence.

These regressions freeze the six production inputs behind the 5 Dec complaint.
They intentionally test public behavior, not screenshot labels injected by a
local harness.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from analysis import spot_adapter
from analysis import spot_pattern_engine as renderer


FIXTURES = Path(__file__).parent / "fixtures" / "spot_recovery_20261205"


def _frame(name: str) -> pd.DataFrame:
    return pd.read_csv(FIXTURES / name)


def _pair_overlap(command: dict) -> float:
    sides = {
        str(line.get("side") or "").upper(): sorted({
            int(i) for i in (line.get("touch_indices") or ())
        })
        for line in (command.get("lines") or ())
    }
    upper, lower = sides["HIGH"], sides["LOW"]
    spans = (max(upper) - min(upper), max(lower) - min(lower))
    overlap = max(0, min(max(upper), max(lower))
                  - max(min(upper), min(lower)))
    return overlap / max(1, min(spans))


def test_real_incident_tapes_are_immutable():
    manifest = json.loads((FIXTURES / "manifest.json").read_text())
    assert manifest["contract"] == "SPOT_QUALITY_RECOVERY_20261205_V1"
    assert len(manifest["files"]) == 6
    for item in manifest["files"]:
        path = FIXTURES / item["file"]
        assert path.stat().st_size == item["bytes"]
        assert sum(1 for _ in path.open()) - 1 == item["rows"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]


@pytest.mark.parametrize("direction,target", [("LONG", 1000.0), ("SHORT", 0.001)])
def test_far_target_clips_before_tape_falls_below_sixty_percent(direction, target):
    low, high = 10.0, 20.0
    bound, clipped = renderer._spot_target_view_bound(low, high, target, direction)
    padded_low, padded_high = low * 0.96, high * 1.05
    viewport = ((padded_low, bound) if direction == "LONG"
                else (bound, padded_high))
    tape_fraction = math.log(padded_high / padded_low) / \
        math.log(viewport[1] / viewport[0])
    assert clipped is True
    assert tape_fraction >= 0.60 - 1e-12
    if direction == "LONG":
        assert bound < target
    else:
        assert bound > target


def test_composition_gate_rejects_a_squashed_tape_not_an_honest_close_view():
    frame = pd.DataFrame({
        "low": [10.0, 11.0, 12.0],
        "high": [12.0, 18.0, 20.0],
        "open": [11.0, 12.0, 13.0],
        "close": [11.5, 13.0, 19.0],
    })
    honest = renderer._spot_public_composition_metrics(
        {"type": "DYNAMIC_ASCENDING", "lines": []}, frame,
        viewport=(9.6, 21.0))
    squashed = renderer._spot_public_composition_metrics(
        {"type": "DYNAMIC_ASCENDING", "lines": []}, frame,
        viewport=(0.01, 10_000.0))
    assert honest["allowed"] is True
    assert honest["tape_fraction"] >= 0.60
    assert squashed["allowed"] is False
    assert squashed["reason"] == "SPOT_TAPE_UNDER_60_PERCENT"
    assert squashed["tape_fraction"] < 0.60


def test_physical_time_gap_does_not_break_the_sixty_percent_tape_floor():
    low, high, live_low = 8.0, 12.0, 8.05
    upper, clipped = renderer._spot_target_view_bound(
        low, high, 40.0, "LONG")
    assert clipped is True
    plan = renderer.spot_public_spacing_plan(
        90, live_low, low * 0.96, upper, dpi=144,
        tape_low=low, tape_high=high)
    tape_fraction = math.log((high * 1.05) / (low * 0.96)) / \
        math.log(plan["y_max"] / plan["y_min"])
    assert plan["time_gap_cm"] >= 2.0 - 1e-9
    assert tape_fraction >= 0.60 - 1e-9


def test_future_projection_keeps_the_same_log_slope_at_the_live_boundary():
    n = 100
    source = np.array([96.0, 98.0, 99.0, 104.0, 110.0, 116.0])
    draw_x, draw_y = renderer._spot_projected_line_xy(
        source, slope=-0.006, intercept=1.0, n=n,
        x_right=107.0, logical_horizon=17.0)
    log_y = np.log10(draw_y)
    slopes = np.diff(log_y) / np.diff(draw_x)
    assert np.all(np.diff(draw_x) > 0)
    assert np.max(np.abs(slopes + 0.006)) < 1e-12


def test_pieverse_macro_chooses_one_temporally_coherent_channel():
    frame = _frame("PIEVERSEUSDT_1d.csv")
    rows = spot_adapter.detect_spot_macro_patterns(frame, "1d")
    assert len(rows) == 1
    command = rows[0]
    assert command["type"] == "CHANNEL_ASCENDING"
    assert len(command["lines"]) == 2
    assert _pair_overlap(command) >= 0.50
    span = int(command["spot_macro_evidence_span"])
    assert int(command["spot_weak_edge_age_bars"]) <= max(30, span // 2)
    assert command["spot_macro_pair_overlap_ratio"] >= 0.50


def test_pippin_macro_never_republishes_the_old_disconnected_lower_rail():
    frame = _frame("PIPPINUSDT_1d.csv")
    # Every available pair either revives the lower rail that ended at source
    # index 512 or fills 64–75% of the natural panel.  Neither may mint a macro
    # journey; the independently valid principal upper-rail fixture remains
    # covered by test_spot_surgery_20261129.
    assert spot_adapter.detect_spot_macro_patterns(frame, "1d") == []
