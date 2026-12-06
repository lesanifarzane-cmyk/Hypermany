"""Owner-locked recovery of the accepted 30 Nov Spot engine and hard gates."""
from __future__ import annotations

from pathlib import Path
import subprocess
from types import SimpleNamespace

import numpy as np
import pandas as pd


DEPLOY_SOURCE = "2223e277b53ad4b3b29cf02f321feda668b5d789"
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


def test_local_techclassic_contract_intentionally_supersedes_30_nov_blobs():
    from analysis import engine_spot, spot_adapter

    assert spot_adapter.SPOT_LOCAL_GEOMETRY_CONTRACT == \
        "SPOT_LOCAL_TECHCLASSIC_V1"
    assert engine_spot.SPOT_LOCAL_EVIDENCE_TARGET_BARS == {
        "4h": 110, "1d": 50, "3d": 45, "1w": 30}
    for path, retired_blob in zip(
            ("analysis/engine_spot.py", "analysis/spot_adapter.py"),
            (ENGINE_BLOB, ADAPTER_BLOB)):
        current = subprocess.check_output(
            ["git", "hash-object", path], cwd=ROOT, text=True).strip()
        assert current != retired_blob


def test_known_fil_and_ena_tapes_keep_complete_local_two_edge_outputs():
    from analysis.spot_adapter import (
        detect_spot_principal, spot_local_geometry_contract,
    )

    cases = (
        ("ourbit_FILUSDT_3d.csv", "3d", "BROADENING_ASCENDING"),
        ("ourbit_ENAUSDT_1d.csv", "1d", "WEDGE_FALLING"),
    )
    for filename, tf, expected in cases:
        frame = pd.read_csv(ROOT / "experiments" / "ourbit_tapes" / filename)
        command = detect_spot_principal(frame, tf)
        assert command["type"] == expected
        assert len(command["lines"]) == 2
        assert command["spot_macro"] is False
        assert spot_local_geometry_contract(command, frame, tf).allowed


def test_public_composition_accepts_only_cluster_60_and_band_40_or_less():
    from analysis.spot_pattern_engine import _spot_public_composition_metrics

    accepted = _spot_public_composition_metrics(_pair(), _panel_frame(), 0)
    assert accepted["allowed"] is True
    assert accepted["cluster_fraction"] <= 0.60
    assert accepted["band_fraction"] <= 0.40

    wide = _spot_public_composition_metrics(
        _pair(high=108.0, low=92.0), _panel_frame(), 0)
    assert wide["allowed"] is False
    assert wide["reason"] == "SPOT_PATTERN_BAND_OVER_LIMIT"

    # The gate consumes the exact final y-limits; a renderer regression that
    # returns to a tight 89..111 viewport must fail closed before allocation.
    tall = _spot_public_composition_metrics(
        _pair(), _panel_frame(), 0, viewport=(89.0, 111.0))
    assert tall["allowed"] is False
    assert tall["reason"] == "SPOT_CANDLE_CLUSTER_OVER_60_PERCENT"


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
