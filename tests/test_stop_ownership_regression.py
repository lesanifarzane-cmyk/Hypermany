"""Regression: setup-owned stops survive the shared LocalBase adapter.

Production anchor (VIVA-PINWALL-K669621): PINVAL built a SHORT invalidation at
6.9069 (pin high 6.9000 + structural buffer).  The generic 6b10b19 funnel later
replaced it with LocalBase 6.802796 while ``stop_corridor`` still described the
detector plan.  Chart metadata and persisted risk therefore disagreed.
"""
from __future__ import annotations

import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import analysis.setups_v7 as setups
from analysis.execution_integrity_r29 import apply_local_base_stop
from analysis.models import SignalCandidate
from analysis.stop_ownership import claim_setup_stop, owned_stop_contract
from data.fetcher import MarketBundle


ENTRY = 6.715
DETECTOR_STOP = 6.9069
LOCAL_BASE_STOP = 6.802796


def _gt_frame() -> pd.DataFrame:
    rows = []
    ts = pd.date_range("2026-11-21 16:00", periods=40, freq="1h")
    for i, stamp in enumerate(ts):
        rows.append({
            "timestamp": stamp,
            "open": 6.760,
            "high": 6.796,
            "low": 6.735,
            "close": 6.755,
            "volume": 1000.0 + i,
        })
    # The confirmation candle from the production audit.  The immediately
    # preceding compact base owns top=6.796; a 0.10% buffer proposes 6.802796.
    rows[-1].update(open=6.750, high=6.754, low=6.705, close=ENTRY)
    return pd.DataFrame(rows)


def _gt_candidate(metadata=None) -> SignalCandidate:
    return SignalCandidate(
        signal_id="gt-stop-owner-regression",
        symbol="GTUSDT",
        style="SWING",
        setup_code="PINVAL",
        setup_name="PINVAL",
        strategy_fa="پین‌بار نزولی در عرضه",
        direction="SHORT",
        score=9,
        status="EDUCATIONAL",
        entry_zone_bottom=6.729892857,
        entry_zone_top=6.841607143,
        planned_entry=ENTRY,
        sl=DETECTOR_STOP,
        tp1=6.641146666666667,
        tp2=6.49344,
        rr_tp1=0.0,
        rr_tp2=0.0,
        bias="BEARISH",
        trigger_timeframe="1h",
        mandatory_gates={},
        metadata=(metadata or {
            "pinv": 1,
            "pin_shape": "PINBAR",
            "pin_high": 6.9,
            "pin_low": 6.728,
            "stop_corridor": {
                "basis": "SWING_4H",
                "pin_pct": 4.431,
                "final_pct": 4.524,
                "ladder_tf": "4h",
                "ladder_pct": 4.524,
            },
        }),
    )


def test_gt_detector_stop_is_preserved_and_local_base_is_advisory():
    candidate = _gt_candidate()
    claimed = claim_setup_stop(candidate)
    assert claimed["valid"] is True
    assert claimed["owner"] == "PINVAL_DETECTOR"
    assert claimed["policy"] == "PIN_CORRIDOR"

    result = apply_local_base_stop(
        candidate,
        _gt_frame(),
        source_tf="1h",
        base={
            "valid": True,
            "bottom": 6.735,
            "top": 6.796,
            "impulse_low": 6.705,
            "impulse_high": 6.754,
            "source": "GT_PRODUCTION_FIXTURE",
        },
    )

    assert result["valid"] is True and result["preserved"] is True
    assert result["proposed_local_base_stop"] == pytest.approx(LOCAL_BASE_STOP)
    assert candidate.sl == pytest.approx(DETECTOR_STOP)
    assert candidate.metadata["detector_stop"] == pytest.approx(DETECTOR_STOP)
    assert candidate.metadata["stop_policy"] == "PIN_CORRIDOR"
    assert candidate.metadata["stop_owner_preserved"] is True
    assert candidate.metadata["local_base_advisory"]["stop"] == pytest.approx(
        LOCAL_BASE_STOP)
    assert candidate.metadata["local_base_advisory"]["would_replace_stop"] \
        == pytest.approx(LOCAL_BASE_STOP)
    assert "local_base_stop" not in candidate.metadata


def test_legacy_gt_packet_recovers_previous_detector_stop_before_freeze():
    metadata = {
        "pinv": 1,
        "pin_shape": "PINBAR",
        "stop_corridor": {"basis": "SWING_4H", "final_pct": 4.524},
        "stop_policy": "LATEST_LOCAL_BASE",
        "local_base_stop": {
            "valid": True,
            "stop": LOCAL_BASE_STOP,
            "previous_stop": DETECTOR_STOP,
            "boundary": 6.796,
        },
    }
    candidate = _gt_candidate(metadata)
    candidate.sl = LOCAL_BASE_STOP

    contract = owned_stop_contract(candidate)
    assert contract["valid"] is True
    assert contract["source"] == "local_base_stop.previous_stop"
    assert contract["stop"] == pytest.approx(DETECTOR_STOP)

    result = apply_local_base_stop(candidate, _gt_frame(), source_tf="1h")
    assert result["preserved"] is True
    assert candidate.sl == pytest.approx(DETECTOR_STOP)
    assert candidate.metadata["superseded_local_base_stop"]["stop"] \
        == pytest.approx(LOCAL_BASE_STOP)
    assert "local_base_stop" not in candidate.metadata


def test_scan_funnel_keeps_gt_stop_and_does_not_reject_its_wide_corridor(monkeypatch):
    candidate = _gt_candidate()
    bundle = MarketBundle(symbol="GTUSDT", frames={"1h": _gt_frame()}, ticker={})
    monkeypatch.setattr(setups, "_active_detectors", lambda: [lambda _b, _s: candidate])
    setups.drain_sanity_rejects()

    kept = setups.scan_setups(bundle, "SWING")
    rejects = setups.drain_sanity_rejects()

    assert rejects == []
    assert len(kept) == 1
    got = kept[0]
    assert got.sl == pytest.approx(DETECTOR_STOP)
    assert got.metadata["stop_owner"] == "PINVAL_DETECTOR"
    assert got.metadata["stop_owner_policy"] == "PIN_CORRIDOR"
    assert got.metadata["local_base_advisory"]["stop"] == pytest.approx(
        LOCAL_BASE_STOP)
