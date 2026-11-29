"""Acceptance laws for the clarified futures position-tool time geometry.

The timeframe step is temporal only.  A TP/initial-stop wick inside the tool's
horizontal span never changes timeframe; once the first fully closed candle is
outside the right edge *and the position remains open*, a 1H tool may render
exactly once on 2H.  The display keeps the same number of candle columns, uses
the 2H bucket containing confirmation, and never changes the exact Entry price.
"""
from __future__ import annotations

import pandas as pd
import pytest

from analysis.models import SignalCandidate
from analysis.position_tool import (NEW_TOOL_FORWARD_BARS, TOOL_FORWARD_BARS,
                                    ensure_tool_time_anchors, tool_time_anchors,
                                    tool_width_bars)
from bot.messages_v7 import (_lifecycle_chart_frame, _lifecycle_view_plan,
                             _position_tool_x_bounds)


CONFIRMED = pd.Timestamp("2026-11-28 10:35:00")
ENTRY = 100.125


def _candidate(*, setup: str = "TECHCLASSIC", market: str = "FUTURES",
               trigger_tf: str = "1h", width: float = 10.0) -> SignalCandidate:
    candidate = SignalCandidate(
        signal_id=f"TEMP-{setup}-{trigger_tf}", symbol="BTCUSDT", style="DAYTRADE",
        setup_code=setup, setup_name=setup, strategy_fa=setup,
        direction="LONG", score=10, status="CONFIRMED",
        entry_zone_bottom=ENTRY, entry_zone_top=ENTRY, planned_entry=ENTRY,
        sl=95.0, tp1=105.0, tp2=115.0, rr_tp1=1.0, rr_tp2=3.0,
        bias="BULLISH", trigger_timeframe=trigger_tf,
        confirmed_at=CONFIRMED.isoformat(),
        metadata={
            "market": market,
            "tool_width_bars": width,
            "target_ladder": {
                "targets": [105.0, 110.0, 115.0],
                "weights": [60.0, 20.0, 20.0],
                "hit_index": 0,
                "closed": False,
            },
        },
    )
    ensure_tool_time_anchors(candidate)
    return candidate


def _closed_frame(*hours: int, high: float = 102.0, low: float = 99.0):
    return pd.DataFrame([
        {"timestamp": CONFIRMED.normalize() + pd.Timedelta(hours=hour),
         "open": 101.0, "high": high, "low": low, "close": 101.0,
         "volume": 1000.0}
        for hour in hours
    ])


def test_new_tool_mint_is_twelve_candles_while_legacy_backfill_stays_four_and_half():
    from analysis.quality_engine import freeze_confirmed_snapshot

    def unanchored():
        candidate = _candidate(width=10)
        for key in ("tool_width_bars", "tool_width_origin", "tool_entry_ts",
                    "tool_anchor_ts", "tool_right_ts", "tool_confirmation_ts",
                    "tool_geometry_schema", "confirmed_snapshot"):
            candidate.metadata.pop(key, None)
        return candidate

    new_tool = unanchored()
    entry_before = new_tool.planned_entry
    snap = freeze_confirmed_snapshot(new_tool, new_position_tool=True)
    assert snap["tool_width_bars"] == pytest.approx(NEW_TOOL_FORWARD_BARS)
    assert snap["tool_width_origin"] == "NEW_POSITION_12_CANDLES"
    assert tool_width_bars(new_tool) == pytest.approx(12.0)
    assert new_tool.planned_entry == pytest.approx(entry_before)

    legacy = unanchored()
    legacy_snap = freeze_confirmed_snapshot(legacy)
    assert legacy_snap["tool_width_bars"] == pytest.approx(TOOL_FORWARD_BARS)
    assert "tool_width_origin" not in legacy_snap
    assert tool_width_bars(legacy) == pytest.approx(4.5)


def test_confirmation_minute_anchors_base_bucket_and_keeps_exact_entry():
    candidate = _candidate(width=10)
    left, right = tool_time_anchors(candidate)
    assert left == pd.Timestamp("2026-11-28 10:00:00")
    assert right == pd.Timestamp("2026-11-28 20:00:00")
    assert tool_width_bars(candidate) == pytest.approx(10.0)
    assert candidate.planned_entry == pytest.approx(ENTRY)


def test_2h_projection_uses_confirmation_bucket_and_keeps_ten_columns():
    candidate = _candidate(width=10)
    candidate.metadata["chart_view_tf"] = "2h"
    index = pd.date_range("2026-11-28 00:00:00", periods=20, freq="2h")
    x0, x1 = _position_tool_x_bounds(candidate, index)
    # 10:35 belongs to the 10:00–12:00 2H bucket (index 5).  The left edge is
    # the bucket boundary, half a candle before its center, so that candle is
    # wholly inside the tool rather than cut in half.
    assert x0 == pytest.approx(4.5)
    assert x0 < 5.0 < x1
    assert x1 - x0 == pytest.approx(10.0)
    assert candidate.planned_entry == pytest.approx(ENTRY)


@pytest.mark.parametrize("event", ["TP1", "TP2", "STOP", "TRAIL_STOP"])
def test_tp_or_stop_inside_horizontal_span_stays_on_trigger_tf(event):
    candidate = _candidate(width=10)
    candidate.metadata.update({"target_event": event,
                               "target_event_at": "2026-11-28 19:00:00"})
    # Even if the fetched tape already contains later candles, the event itself
    # occurred inside the 10:00–20:00 tool span and must stay on Trigger TF.
    frame = _closed_frame(18, 19, 20, 21, high=130.0, low=80.0)
    assert _lifecycle_view_plan(candidate, frame=frame) == ("1h", 0, "")


def test_price_wick_through_tp_or_initial_stop_never_causes_step_up():
    candidate = _candidate(width=10)
    frame = _closed_frame(11, 12, high=130.0, low=80.0)
    assert _lifecycle_view_plan(candidate, frame=frame) == ("1h", 0, "")


def test_first_closed_candle_outside_right_edge_steps_open_position_once():
    candidate = _candidate(width=10)
    frame = _closed_frame(19, 20)  # 20:00 is the first candle outside the edge
    view, escaped, note = _lifecycle_view_plan(candidate, frame=frame)
    assert view == "2h"
    assert escaped == 1
    assert "۲ ساعته" in note
    assert candidate.trigger_timeframe == "1h"


def test_terminal_event_on_first_outside_candle_does_not_step():
    candidate = _candidate(width=10)
    candidate.metadata.update({
        "target_event": "STOP",
        "target_event_at": "2026-11-28 20:00:00",
        "target_ladder": {**candidate.metadata["target_ladder"], "closed": True},
    })
    assert _lifecycle_view_plan(candidate, frame=_closed_frame(19, 20)) == (
        "1h", 0, "")


def test_terminal_event_after_prior_outside_close_keeps_authorized_2h_view():
    candidate = _candidate(width=10)
    candidate.metadata.update({
        "target_event": "STOP",
        "target_event_at": "2026-11-28 21:00:00",
        "target_ladder": {**candidate.metadata["target_ladder"], "closed": True},
    })
    view, escaped, _note = _lifecycle_view_plan(
        candidate, frame=_closed_frame(19, 20, 21))
    assert (view, escaped) == ("2h", 1)  # 20:00 closed while it was still open


def test_forming_outside_candle_cannot_authorize_step(monkeypatch):
    candidate = _candidate(width=10)
    forming_outside = _closed_frame(19, 20)  # API's final row is still forming
    two_hour = pd.DataFrame([
        {"timestamp": pd.Timestamp("2026-11-28 18:00:00"),
         "open": 101.0, "high": 102.0, "low": 99.0, "close": 101.0,
         "volume": 2000.0}
    ])
    calls = []

    def fetch(_symbol, tf, *_args, **_kwargs):
        calls.append(tf)
        return two_hour if tf == "2h" else forming_outside

    monkeypatch.setattr("data.fetcher.get_klines", fetch)
    frame = _lifecycle_chart_frame(candidate, [], allow_higher_tf=True)
    assert frame is forming_outside
    assert calls == ["1h"]
    assert candidate.metadata["chart_view_tf"] == "1h"

    # Once a later forming row exists, 20:00 belongs to the closed prefix and
    # exactly one 2H fetch is authorized.
    closed_then_forming = _closed_frame(19, 20, 21)
    calls.clear()

    def fetch_after(_symbol, tf, *_args, **_kwargs):
        calls.append(tf)
        return two_hour if tf == "2h" else closed_then_forming

    monkeypatch.setattr("data.fetcher.get_klines", fetch_after)
    frame = _lifecycle_chart_frame(candidate, [], allow_higher_tf=True)
    assert frame is two_hour
    assert calls == ["1h", "2h"]
    assert candidate.metadata["chart_view_tf"] == "2h"


def test_no_second_or_third_timeframe_step_exists():
    one_hour = _candidate(width=10)
    frame = _closed_frame(*range(20, 80))
    assert _lifecycle_view_plan(one_hour, frame=frame)[0] == "2h"

    two_hour = _candidate(trigger_tf="2h", width=10)
    assert _lifecycle_view_plan(two_hour, frame=frame) == ("2h", 0, "")


def test_spot_and_non_owned_setups_do_not_enter_this_futures_step_policy():
    spot = _candidate(market="SPOT")
    other = _candidate(setup="OTHER")
    frame = _closed_frame(*range(20, 30))
    assert _lifecycle_view_plan(spot, frame=frame) == ("1h", 0, "")
    assert _lifecycle_view_plan(other, frame=frame) == ("1h", 0, "")
