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


def test_engine_and_adapter_are_blob_exact_to_deployed_30_nov_source():
    paths = ("analysis/engine_spot.py", "analysis/spot_adapter.py")
    expected_blobs = (ENGINE_BLOB, ADAPTER_BLOB)
    for path, expected_blob in zip(paths, expected_blobs):
        working = (ROOT / path).read_bytes()
        deployed = subprocess.check_output(
            ["git", "show", f"{DEPLOY_SOURCE}:{path}"], cwd=ROOT)
        actual_blob = subprocess.check_output(
            ["git", "hash-object", path], cwd=ROOT, text=True).strip()
        assert working == deployed
        assert actual_blob == expected_blob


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
