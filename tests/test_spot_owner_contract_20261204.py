"""Owner acceptance regressions from the 4 Dec Telegram/PNG evidence.

These tests are intentionally about the public boundary, not detector scores:
one owner gets one strongest real stage before any figure allocation, historical
market facts prohibit backfilled INITIAL/TOUCH alerts, and PNG spacing is
measured in physical pixels at the production DPI.
"""
from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from PIL import Image


@pytest.fixture()
def isolated_kv(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "spot-owner.db"))
    from database import bot_kv

    bot_kv._reset_cache()
    yield bot_kv
    bot_kv._reset_cache()


def _warning(stage: str) -> dict:
    return {
        "stage": stage,
        "symbol": "PRLUSDT",
        "tf": "4h",
        "side": "HIGH",
        "pattern": "WEDGE_FALLING",
        "pattern_fa": "گوه نزولی",
        "rule_fa": "دو ضلع معتبر",
        "close": 0.019,
        "edge": 0.0191,
        "atr": 0.0004,
        "distance_pct": 0.53,
        "vol_ratio": 1.0,
        "spot_pattern_id": "prl-4h-telegram-20261204",
        "spot_lane": "LIVE",
        "spot_macro": False,
        "chain_code": "VIVA-SPOT-Y519946",
        "bar_ts": "2026-12-04T08:36:00Z",
        "detected_at": "2026-12-04T08:36:12Z",
        "pattern_commands": [{
            "type": "WEDGE_FALLING",
            "shape": "converging",
            "spot_geometry_quality": 50.0,
            "lines": [
                {"side": "HIGH", "x0": 10, "x1": 80,
                 "slope": -0.00001, "intercept": 0.020,
                 "touch_indices": [10, 40, 80]},
                {"side": "LOW", "x0": 12, "x1": 78,
                 "slope": 0.000005, "intercept": 0.017,
                 "touch_indices": [12, 42, 78]},
            ],
        }],
    }


def test_exact_prl_three_message_replay_plans_one_pre_render_stage():
    """The INITIAL/TOUCH/NEAR_BREAK screenshot burst becomes one allocation."""
    import main
    from analysis.spot_engine import (
        select_strongest_spot_scan_items, spot_domino_stage,
    )

    replay = [_warning("INITIAL"), _warning("TOUCH"), _warning("NEAR_BREAK")]
    warnings, confirmations = select_strongest_spot_scan_items(replay, [])
    assert confirmations == []
    assert [row["stage"] for row in warnings] == ["NEAR_BREAK"]

    allocations = []
    for item, semantic_stage in main._spot_warning_publication_plan(warnings):
        # This is the exact call boundary immediately before claim/render.
        allocations.append((item["chain_code"], semantic_stage,
                            spot_domino_stage(item)))
    assert allocations == [(
        "VIVA-SPOT-Y519946", "break_watch", "break_watch")]


def test_superseded_warning_is_blocked_before_stage_chart_allocation(
        isolated_kv, monkeypatch):
    import main
    import bot.messages_v7 as messages
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage,
    )

    stronger = spot_chain_claim_stage(
        "PRLUSDT", "4h", "LIVE", "prl-4h-telegram-20261204",
        "break_watch", public_code="VIVA-SPOT-Y519946",
        event_at="2026-12-04T08:36:12Z")
    assert stronger["acquired"]
    assert spot_chain_commit_stage(
        "PRLUSDT", "4h", "LIVE", "prl-4h-telegram-20261204",
        "break_watch", stronger["code"], token=stronger["token"],
        photo_mid=1201, text_mid=1202)

    monkeypatch.setattr(messages, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(
        messages, "_stage_chart",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("superseded warning allocated a figure")))
    initial = _warning("INITIAL")
    outcome = main._spot_publish_domino_alert_stage(
        initial, {"PRLUSDT": {}}, "initial")
    assert outcome["ok"] is False
    assert outcome["reason"] == "SUPERSEDED_BY_STRONGER_STAGE"


def test_confirmation_outranks_near_break_in_the_same_owner_scan():
    from analysis.spot_engine import select_strongest_spot_scan_items

    warning = _warning("NEAR_BREAK")
    confirmation = SimpleNamespace(
        symbol="PRLUSDT", trigger_timeframe="4h", status="CONFIRMED",
        metadata={
            "spot_alert_stage": "CONFIRM",
            "spot_lane": "LIVE", "spot_macro": False,
            "spot_pattern_id": warning["spot_pattern_id"],
            "render_patterns": warning["pattern_commands"],
        },
    )
    warnings, confirmations = select_strongest_spot_scan_items(
        [warning], [confirmation])
    assert warnings == []
    assert confirmations == [confirmation]


def _history_frame() -> pd.DataFrame:
    n = 64
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-10-01", periods=n, freq="4h"),
        "open": np.full(n, 100.0),
        "high": np.full(n, 102.0),
        "low": np.full(n, 98.0),
        "close": np.full(n, 100.0),
        "volume": np.full(n, 1_000.0),
    })


def _history_pattern() -> dict:
    return {
        "type": "WEDGE_FALLING", "shape": "converging", "spot_macro": True,
        "x0": 5, "x1": 20,
        "lines": [
            {"side": "HIGH", "x0": 5, "x1": 20, "slope": 0.0,
             "intercept": 105.0, "touch_indices": [5, 12, 20]},
            {"side": "LOW", "x0": 6, "x1": 19, "slope": 0.0,
             "intercept": 95.0, "touch_indices": [6, 13, 19]},
        ],
    }


def test_initial_is_ineligible_after_a_real_post_formation_touch():
    from analysis.spot_engine import spot_stage_history_eligibility

    frame = _history_frame()
    frame.loc[35, "high"] = 105.0  # real upper-rail touch after formation
    pattern = _history_pattern()
    pattern["lines"][0]["touch_indices"].append(35)
    pattern["lines"][0]["live_contact_indices"] = [35]
    decision = spot_stage_history_eligibility(
        pattern, frame, atr=2.0, current_stage="MACRO_INSIDE")
    assert decision["allowed"] is False
    assert decision["reason"] == "INITIAL_AFTER_REAL_TOUCH"
    assert decision["prior_touch"] is True


def test_touch_is_ineligible_after_prior_near_break_or_break():
    from analysis.spot_engine import spot_stage_history_eligibility

    near_frame = _history_frame()
    near_frame.loc[34, "close"] = 104.2  # <= 0.60 ATR from upper rail
    near = spot_stage_history_eligibility(
        _history_pattern(), near_frame, atr=2.0, current_stage="TOUCH")
    assert near["allowed"] is False
    assert near["reason"] == "TOUCH_AFTER_NEAR_OR_BREAK"
    assert near["prior_near_break"] is True

    broken_frame = _history_frame()
    broken_frame.loc[34, ["open", "high", "low", "close"]] = [104, 107, 103, 106]
    broken = spot_stage_history_eligibility(
        _history_pattern(), broken_frame, atr=2.0, current_stage="TOUCH")
    assert broken["allowed"] is False
    assert broken["prior_break"] is True


def test_near_break_is_real_progression_after_touch_but_not_after_break():
    from analysis.spot_engine import spot_stage_history_eligibility

    touched = _history_frame()
    touched.loc[35, "high"] = 105.0
    allowed = spot_stage_history_eligibility(
        _history_pattern(), touched, atr=2.0, current_stage="NEAR_BREAK")
    assert allowed["allowed"] is True

    broken = _history_frame()
    broken.loc[35, ["open", "high", "low", "close"]] = [104, 107, 103, 106]
    rejected = spot_stage_history_eligibility(
        _history_pattern(), broken, atr=2.0, current_stage="NEAR_BREAK")
    assert rejected["allowed"] is False
    assert rejected["reason"] == "NEAR_AFTER_REAL_BREAK"


@pytest.mark.parametrize("n,tf", [(125, "4h"), (259, "3d")])
def test_live_candle_png_spacing_is_dpi_measured_for_short_and_macro(n, tf):
    from analysis.render_contract import chart_render_dpi
    from analysis.spot_pattern_engine import spot_public_spacing_plan

    dpi = chart_render_dpi("SPOT_CHART_DPI")
    plan = spot_public_spacing_plan(
        n=n, live_low=99.0, y_min=98.5, y_max=125.0, dpi=dpi)

    # Production PNG dimensions, not screenshot estimation.
    assert plan["png_width_px"] == 16 * dpi
    assert plan["png_height_px"] == 9 * dpi
    assert plan["time_gap_px"] >= 2.0 / 2.54 * dpi - 0.02
    assert 2.5 / 2.54 * dpi <= plan["price_gap_px"] <= 3.0 / 2.54 * dpi
    assert plan["time_gap_cm"] >= 2.0
    assert 2.5 <= plan["price_gap_cm"] <= 3.0


def test_daily_duplicate_requires_real_later_progression(isolated_kv):
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage,
    )

    initial = spot_chain_claim_stage(
        "DAYUSDT", "4h", "LIVE", "geometry-day-a", "initial",
        public_code="VIVA-SPOT-Y400001", now=1_796_387_400.0,
        event_at="2026-12-04T08:00:00Z")
    assert initial["acquired"] is True
    assert spot_chain_commit_stage(
        "DAYUSDT", "4h", "LIVE", "geometry-day-a", "initial",
        initial["code"], token=initial["token"], photo_mid=1101,
        text_mid=1102)

    # A rolling fingerprint cannot remint the same/weak stage that day.
    duplicate = spot_chain_claim_stage(
        "DAYUSDT", "4h", "LIVE", "geometry-day-b", "initial",
        now=1_796_391_000.0, event_at="2026-12-04T09:00:00Z")
    assert duplicate["acquired"] is False
    assert duplicate["reason"] == "NO_DAILY_PROGRESSION"

    # A genuinely stronger state later that day is legal and keeps one chain.
    touch = spot_chain_claim_stage(
        "DAYUSDT", "4h", "LIVE", "geometry-day-a", "touch",
        public_code=initial["code"], now=1_796_394_600.0,
        event_at="2026-12-04T10:00:00Z")
    assert touch["acquired"] is True


def test_rendered_png_keeps_production_pixel_dimensions(monkeypatch):
    """A real 144-DPI render remains 2304×1296 after spacing enforcement."""
    from analysis.spot_pattern_engine import render_cryptocove_spot_chart

    n = 180
    frame = _history_frame()
    frame = pd.concat([frame] * 3, ignore_index=True).iloc[:n].copy()
    frame["timestamp"] = pd.date_range("2026-09-01", periods=n, freq="4h")
    pattern = _history_pattern()
    # Give the renderer a current, immutable two-edge equation on this tape.
    for line in pattern["lines"]:
        level = float(line["intercept"])
        line.update({"x0": 20, "x1": 150,
                     "touch_indices": [20, 80, 150],
                     "points": [
                         {"index": 20, "ts": str(frame["timestamp"].iloc[20]),
                          "price": level},
                         {"index": 150, "ts": str(frame["timestamp"].iloc[150]),
                          "price": level},
                     ]})
    candidate = SimpleNamespace(
        symbol="PNGUSDT", trigger_timeframe="4h", direction="LONG",
        status="INITIAL", signal_id="VIVA-SPOT-Y000001",
        metadata={
            "chart_view_tf": "4h", "exchange": "OURBIT",
            "render_patterns": [pattern], "pattern_type": pattern["type"],
            "spot_alert_stage": "INITIAL", "public_code": "VIVA-SPOT-Y000001",
        },
    )
    png = render_cryptocove_spot_chart(frame, candidate, False)
    assert png.startswith(b"\x89PNG")
    with Image.open(BytesIO(png)) as image:
        assert image.size == (2304, 1296)
