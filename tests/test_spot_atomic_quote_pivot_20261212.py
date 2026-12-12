"""Regression for the CCUSDT/Y854564 atomic Spot snapshot pivot artifact.

The stored event quote is a zero-volume receipt row, not a completed bar. It
must stay visible as the live price while never confirming a standard pivot.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pandas as pd
import pytest

import bot.messages_v7 as B7
from analysis.spot_adapter import (
    spot_local_geometry_contract,
    validate_spot_public_geometry,
)
from analysis.spot_engine import build_spot_alert_candidate


_FIXTURES = (Path(__file__).parent / "fixtures"
             / "spot_atomic_quote_20261212")
_EVENT_AT = "2026-12-10T19:46:16+00:00"
_EVENT_PRICE = 0.06902
_SIGNAL_ID = "VIVA-SPOT-Y854564"


def _frame() -> pd.DataFrame:
    payload = json.loads((_FIXTURES / "ccusdt_4h_atomic_frame.json").read_text())
    frame = pd.DataFrame(payload["data"], columns=payload["columns"])
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    for column in ("open", "high", "low", "close", "volume", "turnover"):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def _candidate() -> B7.SignalCandidate:
    pattern = json.loads(
        (_FIXTURES / "ccusdt_4h_alert_pattern.json").read_text())
    item = {
        "symbol": "CCUSDT",
        "tf": "4h",
        "stage": "TOUCH",
        "side": "LOW",
        "pattern": "TRIANGLE_ASCENDING",
        "close": _EVENT_PRICE,
        "edge": 0.06917994698064409,
        "atr": 0.001,
        "pattern_commands": [pattern],
        "spot_pattern_id": "06de916492a0834e",
        "market": {
            "venue": "BYBIT_SPOT",
            "market_category": "spot",
            "symbol": "CCUSDT",
        },
        "detected_at": _EVENT_AT,
        "bar_ts": "2026-12-10T19:46:16",
    }
    candidate = build_spot_alert_candidate(item)
    candidate.signal_id = _SIGNAL_ID
    candidate.metadata["public_code"] = _SIGNAL_ID
    candidate.metadata.update({
        "chart_snapshot_schema": "ATOMIC_EVENT_QUOTE_V2",
        "chart_snapshot_price": _EVENT_PRICE,
        "chart_snapshot_at": _EVENT_AT,
        "chart_snapshot_source": "SPOT_REALTIME_TICKER",
    })
    return candidate


def test_atomic_quote_is_not_a_pivot_confirmation_candle():
    frame = _frame()
    pattern = json.loads(
        (_FIXTURES / "ccusdt_4h_alert_pattern.json").read_text())
    candidate = _candidate()

    assert len(frame) == 421
    assert float(frame["volume"].iloc[-1]) == 0.0
    assert pd.to_datetime(frame["timestamp"].iloc[-1], utc=True) == \
        pd.Timestamp(_EVENT_AT)
    # Public geometry remains strict on real candles. The quote row alone makes
    # pivot 418 appear confirmed and exposes the stale lower-edge evidence.
    assert validate_spot_public_geometry(pattern, frame).reason == \
        "EXTENSION_PIVOT_IGNORED"
    closed = frame.iloc[:-1].reset_index(drop=True)
    assert validate_spot_public_geometry(pattern, closed).allowed
    # Current-price/local checks still see the event quote and remain LIVE.
    assert spot_local_geometry_contract(pattern, frame, "4h").allowed

    # The renderer strips only a verified atomic receipt row from the public
    # pivot replay; the alert-owned pattern itself is not repaired or refit.
    assert candidate.metadata["render_patterns"] == [pattern]
    view = B7._spot_alert_view(candidate, frame, "4h")
    assert view is not None
    assert view["x1"] == len(frame) - 1
    from analysis.render_kit import line_y
    lower = next(line for line in pattern["lines"] if line["side"] == "LOW")
    assert view["level"] == pytest.approx(line_y(lower, len(frame) - 1))


def test_atomic_quote_marker_and_local_macro_gates_fail_closed():
    frame = _frame()
    candidate = _candidate()

    wrong_price = copy.deepcopy(candidate)
    wrong_price.metadata["chart_snapshot_price"] = _EVENT_PRICE + 0.0001
    assert B7._spot_alert_view(wrong_price, frame, "4h") is None

    unmarked = copy.deepcopy(candidate)
    unmarked.metadata.pop("chart_snapshot_schema", None)
    assert B7._spot_alert_view(unmarked, frame, "4h") is None

    macro = copy.deepcopy(candidate)
    macro.metadata["spot_macro"] = True
    assert B7._spot_alert_view(macro, frame, "4h") is None

    macro_lane = copy.deepcopy(candidate)
    macro_lane.metadata["spot_lane"] = "MACRO"
    assert B7._spot_alert_view(macro_lane, frame, "4h") is None


def test_full_spot_chart_path_keeps_atomic_row_and_does_not_redetect(monkeypatch):
    frame = _frame()
    candidate = _candidate()
    seen = {}

    def fake_render(render_frame, view, path=None, symbol="", stage="",
                    title="", trade=None, uid=""):
        seen.update({
            "rows": len(render_frame),
            "last_timestamp": pd.Timestamp(render_frame["timestamp"].iloc[-1]),
            "level": view["level"],
            "symbol": symbol,
            "stage": stage,
        })
        return b"PNG" * 400

    from tools import render_spot_cryptocove
    monkeypatch.setattr(render_spot_cryptocove, "render", fake_render)
    monkeypatch.setattr(B7, "_chart_cache_get", lambda _key: None)
    monkeypatch.setattr(B7, "_chart_cache_set", lambda _key, _value: None)
    monkeypatch.setattr(
        "analysis.engine_spot.analyze",
        lambda *_args, **_kwargs: pytest.fail("Spot chart redetected geometry"),
    )

    output = B7.generate_chart(frame, candidate, immutable_frame=True)

    assert output == b"PNG" * 400
    assert seen["rows"] == 421
    assert pd.to_datetime(seen["last_timestamp"], utc=True) == \
        pd.Timestamp(_EVENT_AT)
    assert seen["symbol"] == "CCUSDT"
    assert seen["stage"] == "TOUCH"
