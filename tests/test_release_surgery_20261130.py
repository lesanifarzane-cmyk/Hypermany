"""Regression-first acceptance for the final multi-part release surgery.

These tests intentionally exercise publication boundaries rather than detector
heuristics: one chart/caption snapshot, semantic announce routing, immutable
12-candle tools, exact Spot boxes, Macro budget admission and PINWALL geometry
persistence.
"""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from analysis.models import SignalCandidate


def _candidate(*, setup: str = "PINVAL", metadata=None) -> SignalCandidate:
    return SignalCandidate(
        signal_id=f"SURGERY-{setup}-1",
        symbol="TAOUSDT",
        style="SWING",
        setup_code=setup,
        setup_name=setup,
        strategy_fa="آزمون جراحی انتشار",
        direction="SHORT",
        score=9,
        status="CONFIRMED",
        entry_zone_bottom=185.0,
        entry_zone_top=186.0,
        planned_entry=185.0,
        sl=192.0,
        tp1=179.0,
        tp2=167.0,
        rr_tp1=1.0,
        rr_tp2=2.5,
        bias="BEARISH",
        trigger_timeframe="1h",
        created_at="2026-11-27T02:00:00+00:00",
        confirmed_at="2026-11-27T02:30:24+00:00",
        metadata=dict(metadata or {}),
    )


def test_stage_artifact_persists_the_exact_chart_price_snapshot():
    from bot.stage_artifacts import render_once

    store = {}
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-26 16:00", periods=2, freq="4h"),
        "open": [180.0, 187.0], "high": [188.0, 191.0],
        "low": [179.0, 186.0], "close": [187.0, 189.9],
        "volume": [1000.0, 1200.0],
    })

    def get_json(key, default=None):
        return store.get(key, default)

    def set_json(key, value):
        store[key] = value
        return True

    _png, _file_id, record = render_once(
        "TAO-SNAPSHOT", "confirmation", frame, lambda _frame: b"png",
        chart_tf="4h", evidence={"stage": "confirmation"},
        kv_get=get_json, kv_set=set_json,
    )
    assert record["frame_last_close"] == pytest.approx(189.9)
    assert record["publication_snapshot"]["live_price"] == pytest.approx(189.9)
    assert record["publication_snapshot"]["frame_last_ts"] == record["frame_last_ts"]


def test_confirmed_caption_uses_artifact_price_once_and_never_reprobes_ticker(monkeypatch):
    import bot.messages_v7 as messages

    candidate = _candidate(metadata={
        "public_code": "VIVA-PINWALL-K987761",
        "target_ladder": {
            "targets": [179.0, 173.0, 167.0],
            "weights": [60.0, 20.0, 20.0],
        },
    })
    monkeypatch.setattr(messages, "_stage_record", lambda *_a, **_k: {
        "stage": "confirmation",
        "frame_last_close": 189.9,
        "publication_snapshot": {"live_price": 189.9},
    })
    probes = {"n": 0}

    def forbidden_ticker(_candidate, chart_df=None):
        probes["n"] += 1
        return 183.62

    monkeypatch.setattr(messages, "_live_price_for_message", forbidden_ticker)
    caption = messages._confirmed_chart_caption(candidate, publication_stage="confirmation")
    assert messages._price(189.9) in caption
    assert messages._price(183.62) not in caption
    assert probes["n"] == 0

    # An uploaded legacy receipt may lack the additive close.  Unknown is safer
    # than silently pairing that old chart with a fresh send-time ticker.
    monkeypatch.setattr(messages, "_stage_record", lambda *_a, **_k: {
        "stage": "confirmation", "file_id": "legacy-file",
    })
    legacy_caption = messages._confirmed_chart_caption(
        candidate, publication_stage="confirmation")
    assert "اسنپ‌شات چارت در دسترس نبود" in legacy_caption
    assert messages._price(183.62) not in legacy_caption
    assert probes["n"] == 0


def test_shared_legacy_variant_cannot_move_techclassic_to_tlbreak_board(monkeypatch):
    import bot.messages_v7 as messages

    monkeypatch.setattr(messages, "CHAT_ID_SWING_SHORT", "short")
    monkeypatch.setattr(messages, "CHAT_ID_SWING_MID", "mid")
    monkeypatch.setattr(messages, "CHAT_ID_SWING_LONG", "long")
    legacy_shared = _candidate(
        setup="TECHCLASSIC", metadata={"strategy_variant": "VIVA_TLBREAK"})
    native_tc = _candidate(
        setup="TECHCLASSIC", metadata={"strategy_variant": "TECHCLASSIC_NATIVE"})
    assert messages._candidate_announce_channel(legacy_shared) == "long"
    assert messages._candidate_announce_channel(native_tc) == "long"
    assert messages._setup_announce_channel("TLBREAK") == "mid"


def test_new_position_tool_is_exactly_twelve_buckets_and_legacy_ten_is_unchanged():
    from analysis.position_tool import (NEW_TOOL_FORWARD_BARS,
                                        initialize_new_tool_time_anchors,
                                        tool_time_anchors, tool_width_bars)

    new = _candidate(metadata={})
    left, right = initialize_new_tool_time_anchors(new)
    assert NEW_TOOL_FORWARD_BARS == pytest.approx(12.0)
    assert tool_width_bars(new) == pytest.approx(12.0)
    assert new.metadata["tool_width_origin"] == "NEW_POSITION_12_CANDLES"
    assert (right - left) / pd.Timedelta(hours=1) == pytest.approx(12.0)
    # Exact confirmation minute is retained while the rectangle starts on its
    # native 1H projection bucket.
    assert pd.Timestamp(new.metadata["tool_confirmation_ts"]).minute == 30
    assert pd.Timestamp(new.metadata["tool_entry_ts"]).minute == 0

    legacy = _candidate(metadata={
        "tool_width_bars": 10.0,
        "tool_confirmation_ts": "2026-11-27T02:30:24+00:00",
    })
    old_left, old_right = tool_time_anchors(legacy, persist=True)
    assert tool_width_bars(legacy) == pytest.approx(10.0)
    assert (old_right - old_left) / pd.Timedelta(hours=1) == pytest.approx(10.0)


@pytest.mark.parametrize("bars", [40, 100, 200, 420, 1000])
def test_spot_target_box_is_exactly_sixteen_candles_at_every_zoom(bars):
    from analysis.spot_pattern_engine import (_spot_plain_box_geometry,
                                               _spot_target_box_bars)

    assert _spot_target_box_bars(bars) == 16
    x0, x1, bottom, top = _spot_plain_box_geometry(bars, 100.0, 125.0)
    assert x1 - x0 == pytest.approx(16.0)
    assert (bottom, top) == (100.0, 125.0)


def test_live_and_macro_budgets_are_two_independent_full_wallets(monkeypatch):
    from analysis import spot_engine
    from database import bot_kv

    store = {}
    monkeypatch.setattr(bot_kv, "get_json",
                        lambda key, default=None: store.get(key, default))
    monkeypatch.setattr(bot_kv, "set_json",
                        lambda key, value: store.__setitem__(key, value) or True)
    live_cap = spot_engine.SPOT_LIVE_CHART_DAILY_CAP
    macro_cap = spot_engine.SPOT_MACRO_CHART_DAILY_CAP
    assert 1 <= live_cap <= 10
    assert 1 <= macro_cap <= 10

    for _ in range(live_cap):
        assert spot_engine.spot_chart_budget_available("LIVE")
        spot_engine.spot_chart_budget_commit("LIVE")
    assert not spot_engine.spot_chart_budget_available("LIVE")
    assert spot_engine.spot_chart_budget_available("MACRO")
    assert spot_engine.spot_chart_budget_slots_left("LIVE") == 0
    assert spot_engine.spot_chart_budget_slots_left("MACRO") == macro_cap

    for _ in range(macro_cap):
        assert spot_engine.spot_chart_budget_available("MACRO")
        spot_engine.spot_chart_budget_commit("MACRO")
    assert not spot_engine.spot_chart_budget_available("MACRO")
    assert spot_engine.spot_chart_budget_slots_left() == 0


def test_macro_scheduler_keeps_both_complete_lanes_and_separate_allowances():
    from analysis import spot_engine

    def item(symbol, quality, macro=False):
        return {
            "symbol": symbol, "tf": "1d", "stage": "CONFIRM",
            "spot_macro": macro,
            "pattern_commands": [{"spot_macro": macro,
                                  "spot_geometry_quality": quality}],
        }

    live = [item(f"LIVE{i}", 100.0 - i) for i in range(5)]
    macro = [item(f"MACRO{i}", 20.0 - i, True) for i in range(3)]
    ordered = spot_engine.prioritize_spot_macro_items(live + macro)
    assert all(row["spot_macro"] for row in ordered[:len(macro)])
    assert set(map(id, ordered)) == set(map(id, live + macro))
    assert [row["symbol"] for row in ordered[len(macro):]] == \
        [row["symbol"] for row in live]

    # A scalar preview allowance applies once to EACH owner, not to a shared
    # pool: one LIVE and one MACRO survive even when slots=1.
    scheduled = spot_engine.prioritize_spot_chart_items(
        [live[0], macro[0]], [], slots=1)
    assert set(map(id, scheduled)) == {id(live[0]), id(macro[0])}


def test_pinwall_zone_only_and_native_pattern_ownership_survive_confirmation_restore():
    from analysis.quality_engine import (apply_confirmed_snapshot,
                                         freeze_confirmed_snapshot)

    zone = {
        "kind": "SUPPLY", "bottom": 188.0, "top": 192.0,
        "bias": "SUPPLY", "source": "PINVAL_DETECTOR", "tf": "1h",
        "ts0": "2026-11-26T20:00:00+00:00", "x0": 80,
        "setup_owned": True, "pin_authorizing": True,
    }
    pattern = {
        "type": "TRENDLINE", "law_slug": "TRENDLINE",
        "geometry_owner": "PINVAL_NATIVE_ASSOCIATION", "pinval_owned": True,
        "lines": [{"side": "HIGH", "slope": -0.1, "intercept": 200.0,
                   "points": [{"ts": "2026-11-20T00:00:00+00:00", "price": 200.0},
                              {"ts": "2026-11-25T00:00:00+00:00", "price": 194.0}]}],
    }
    for owned_pattern in (None, pattern):
        metadata = {
            "target_ladder": {"targets": [179.0, 173.0, 167.0],
                              "weights": [60.0, 20.0, 20.0]},
            "pin_authorizing_zone": dict(zone),
            "pin_zone_bias": "SUPPLY",
            "pin_zone_source": "PINVAL_DETECTOR",
            "pin_zone_locked": True,
            "pin_setup_owned_zones": True,
            "pin_render_contract_locked": True,
            "pinval_render_contract": "SETUP_OWNED_NATIVE_V2",
            "pinval_detected_pattern": owned_pattern,
            "render_patterns": [owned_pattern] if owned_pattern else [],
            "render_zones": [dict(zone)],
        }
        candidate = _candidate(metadata=metadata)
        freeze_confirmed_snapshot(candidate, new_position_tool=True)
        candidate.metadata["pinval_detected_pattern"] = {"type": "FOREIGN_REFIT"}
        candidate.metadata["pinval_render_contract"] = "MUTATED"
        candidate.metadata["render_patterns"] = [{"type": "FOREIGN_REFIT"}]
        assert apply_confirmed_snapshot(candidate)
        assert candidate.metadata["pinval_render_contract"] == \
            "SETUP_OWNED_NATIVE_V2"
        assert candidate.metadata["pinval_detected_pattern"] == owned_pattern
        assert candidate.metadata["render_patterns"] == \
            ([owned_pattern] if owned_pattern else [])


def test_albrox_edges_use_the_same_uniform_reference_stroke_as_other_setups():
    from bot.messages_v7 import _setup_pattern_line_style

    base = _setup_pattern_line_style("PINVAL", "HIGH", "#F23645")
    albrox_high = _setup_pattern_line_style("ALBROX", "HIGH", "#F23645")
    albrox_low = _setup_pattern_line_style("ALBROX", "LOW", "#089981")
    assert base == ("#F23645", 2.20)
    assert albrox_high == ("#F23645", 2.20)
    assert albrox_low == ("#089981", 2.20)


def test_albrox_setup_framing_has_the_ninety_floor_and_no_six_hundred_cap():
    from bot.messages_v7 import _SETUP_CANDLE_MIN, _setup_chart_count

    candidate = _candidate(setup="ALBROX", metadata={
        "viva_pattern": "CHANNEL_DESCENDING",
        "pattern_span": 120,
    })
    frame = pd.DataFrame({"close": range(750)})
    assert _SETUP_CANDLE_MIN == 90
    assert _setup_chart_count(candidate, "1h", 700, frame) == 700
