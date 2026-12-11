"""Owner-locked recovery of the accepted 30 Nov Spot engine and hard gates."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import subprocess
from types import SimpleNamespace

import numpy as np
import pandas as pd


DEPLOY_SOURCE = "2223e277b53ad4b3b29cf02f321feda668b5d789"
# Immutable provenance of the accepted baseline; the incident regression below
# permits only the explicitly enumerated function-level macro deltas.
ENGINE_BLOB = "5f79b0a519799cfd23aa69408a51dcb8dadb80f9"
ADAPTER_BLOB = "46ae6c2543b94826c0ff458b13ed7c99a3c77877"
ROOT = Path(__file__).parents[1]


def _panel_frame(*, local_low=96.0, local_high=104.0) -> pd.DataFrame:
    n = 100
    low = np.full(n, 94.0)
    high = np.full(n, 106.0)
    low[0], high[0] = 90.0, 110.0
    low[20:61], high[20:61] = local_low, local_high
    close = (low + high) / 2.0
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="4h"),
        "open": close, "high": high, "low": low, "close": close,
        "volume": np.full(n, 1_000.0),
    })


def _pair(high=103.0, low=97.0, family="WEDGE_FALLING") -> dict:
    def line(side, level):
        return {
            "side": side, "x0": 20, "x1": 60,
            "slope": 0.0, "intercept": float(level),
            "touch_indices": [20, 40, 60],
        }
    return {
        "type": family, "law_slug": family, "shape": "converging",
        "x0": 20, "x1": 60,
        "lines": [line("HIGH", high), line("LOW", low)],
        "spot_geometry_contract": "ELEVEN_3_PLUS_2_WICK_V1",
    }


def _top_level_hashes(source: str) -> dict[str, str]:
    tree = ast.parse(source)
    lines = source.splitlines()
    return {
        node.name: hashlib.sha256(
            "\n".join(lines[node.lineno - 1:node.end_lineno]).encode()).hexdigest()
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def test_30_nov_engine_adapter_stay_exact_outside_reviewed_macro_surgery():
    """Preserve source 2223 except the named, incident-proven macro seam."""
    expected = {
        "analysis/engine_spot.py": (
            ENGINE_BLOB, {"best_pattern", "analyze"},
            {"_spot_pair_overlap_ratio"}),
        "analysis/spot_adapter.py": (
            ADAPTER_BLOB,
            {"analysis_to_render_pattern", "detect_spot_macro_patterns"}, set()),
    }
    for path, (baseline_blob, allowed_changed, allowed_added) in expected.items():
        assert subprocess.check_output(
            ["git", "rev-parse", f"{DEPLOY_SOURCE}:{path}"],
            cwd=ROOT, text=True).strip() == baseline_blob
        baseline = subprocess.check_output(
            ["git", "show", f"{DEPLOY_SOURCE}:{path}"], cwd=ROOT, text=True)
        current = (ROOT / path).read_text()
        old, new = _top_level_hashes(baseline), _top_level_hashes(current)
        changed = {name for name in old.keys() & new.keys()
                   if old[name] != new[name]}
        assert changed == allowed_changed
        assert set(new) - set(old) == allowed_added
        assert set(old) - set(new) == set()


def test_known_fil_and_ena_tapes_keep_the_accepted_two_edge_engine_outputs():
    from analysis.spot_adapter import detect_spot_principal

    fil = pd.read_csv(ROOT / "experiments/ourbit_tapes/ourbit_FILUSDT_3d.csv")
    fil_command = detect_spot_principal(fil, "3d")
    assert fil_command["type"] == "CHANNEL_DESCENDING"
    assert len(fil_command["lines"]) == 2

    ena = pd.read_csv(ROOT / "experiments/ourbit_tapes/ourbit_ENAUSDT_1d.csv")
    ena_command = detect_spot_principal(ena, "1d")
    assert ena_command["type"] == "WEDGE_FALLING"
    assert len(ena_command["lines"]) == 2


def test_public_composition_requires_tape_60_and_band_40_or_less():
    from analysis.spot_pattern_engine import _spot_public_composition_metrics

    accepted = _spot_public_composition_metrics(_pair(), _panel_frame(), 0)
    assert accepted["allowed"] is True
    assert accepted["tape_fraction"] >= 0.60
    assert accepted["band_fraction"] <= 0.40

    wide = _spot_public_composition_metrics(
        _pair(high=108.0, low=92.0), _panel_frame(), 0)
    assert wide["allowed"] is False
    assert wide["reason"] == "SPOT_PATTERN_BAND_OVER_LIMIT"

    # The gate consumes exact final limits; an enormous target-induced viewport
    # must fail closed before allocation because the tape has been squashed.
    squashed = _spot_public_composition_metrics(
        _pair(), _panel_frame(), 0, viewport=(1.0, 10_000.0))
    assert squashed["allowed"] is False
    assert squashed["reason"] == "SPOT_TAPE_UNDER_60_PERCENT"


def test_rejected_pair_is_suppressed_before_figure_not_downgraded(monkeypatch):
    from analysis import spot_adapter
    from analysis import spot_pattern_engine as renderer

    frame = _panel_frame()
    command = _pair(high=108.0, low=92.0)
    monkeypatch.setattr(
        spot_adapter, "validate_spot_public_geometry",
        lambda *args, **kwargs: SimpleNamespace(allowed=True, reason="OK"))
    monkeypatch.setattr(
        renderer.plt, "subplots",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("composition reject allocated a figure")))
    candidate = SimpleNamespace(
        symbol="WIDEUSDT", trigger_timeframe="4h", status="INITIAL",
        direction="LONG", signal_id="VIVA-SPOT-RESTORE-PROOF",
        metadata={
            "chart_view_tf": "4h", "exchange": "OURBIT",
            "render_patterns": [command], "pattern_type": command["type"],
            "spot_alert_stage": "INITIAL",
            "public_code": "VIVA-SPOT-RESTORE-PROOF",
        },
    )
    assert renderer.render_cryptocove_spot_chart(frame, candidate, False) == b""
