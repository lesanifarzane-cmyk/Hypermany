"""Regression locks for the first-Azar production audit surgery."""
from __future__ import annotations

import copy
import os

import pandas as pd

from analysis.models import SignalCandidate


def _candidate(signal_id="VIVA-TECHCLASSIC-T211057"):
    cand = SignalCandidate(
        signal_id=signal_id,
        symbol="VELVETUSDT",
        style="SCALP",
        setup_code="TECHCLASSIC",
        setup_name="TechClassic",
        strategy_fa="تکنوکلاسیک",
        direction="SHORT",
        score=9,
        status="CONFIRMED",
        entry_zone_bottom=0.0597,
        entry_zone_top=0.0599,
        planned_entry=0.05981,
        sl=0.06188182,
        tp1=0.05808348333333334,
        tp2=0.05463045000000001,
        rr_tp1=1.0,
        rr_tp2=2.5,
        bias="BEAR",
        trigger_timeframe="15m",
    )
    targets = [0.05808348333333334, 0.056356966666666675,
               0.05463045000000001]
    cand.metadata = {
        "public_code": signal_id,
        "target_ladder": {"targets": list(targets), "weights": [60, 20, 20]},
        "confirmed_snapshot": {
            "entry": cand.planned_entry,
            "sl": cand.sl,
            "tp1": targets[0],
            "tp2": targets[-1],
            "targets": list(targets),
            "weights": [60, 20, 20],
            "snapshot_phase": "CONFIRMED",
        },
        "render_patterns": [{"type": "WEDGE", "lines": []}],
    }
    return cand


def _frame():
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-11-21 12:00", periods=16, freq="15min"),
        "open": [0.0600] * 16,
        "high": [0.0605] * 16,
        "low": [0.0550] * 16,
        "close": [0.0590] * 16,
        "volume": [10.0] * 16,
    })


def test_chart_cache_identity_changes_with_the_frozen_three_target_plan():
    import bot.messages_v7 as messages

    cand = _candidate()
    before = messages._chart_cache_key(_frame(), cand, True)
    changed = copy.deepcopy(cand)
    changed.metadata["confirmed_snapshot"]["targets"][1] = 0.0564
    changed.metadata["target_ladder"]["targets"][1] = 0.0564
    after = messages._chart_cache_key(_frame(), changed, True)
    assert before != after
    assert before[-2] != after[-2]  # material-plan/evidence digest


def test_render_ladder_uses_snapshot_and_keeps_three_60_20_20_legs():
    import bot.messages_v7 as messages

    cand = _candidate()
    # Mutable metadata is deliberately stale; immutable confirmation must win.
    cand.metadata["target_ladder"] = {"targets": [0.058, 0.054],
                                      "weights": [80, 20]}
    targets, weights = messages._render_ladder_plan(cand)
    assert targets == cand.metadata["confirmed_snapshot"]["targets"]
    assert weights == [60.0, 20.0, 20.0]


def test_zone_diet_is_two_above_plus_two_below_not_two_total():
    import bot.messages_v7 as messages

    zones = [
        {"bottom": 101.0, "top": 102.0, "id": "a1"},
        {"bottom": 103.0, "top": 105.0, "id": "a2"},
        {"bottom": 108.0, "top": 109.0, "id": "a3"},
        {"bottom": 98.0, "top": 99.0, "id": "b1"},
        {"bottom": 95.0, "top": 97.0, "id": "b2"},
        {"bottom": 91.0, "top": 92.0, "id": "b3"},
    ]
    selected = messages._select_render_zones(zones, 100.0, per_side=2)
    ids = {z["id"] for z in selected}
    assert len(selected) == 4
    assert len([z for z in selected if z["bottom"] >= 100.0]) == 2
    assert len([z for z in selected if z["top"] <= 100.0]) == 2
    assert ids == {"a1", "a2", "b1", "b2"}


def test_chart_photo_is_standalone_while_text_owns_reply_and_button(monkeypatch):
    import bot.messages_v7 as messages

    seen = {}

    def photo(file_id, chat, **kwargs):
        seen["photo"] = kwargs
        return 501

    def text(body, chat, **kwargs):
        seen["text"] = kwargs
        return 502

    monkeypatch.setattr(messages, "_send_photo_file_id", photo)
    monkeypatch.setattr(messages, "send_message", text)
    markup = {"inline_keyboard": [[{"text": "result", "url": "https://t.me/x/1"}]]}
    assert messages._post_chart_then_text(
        None, "body", "-1001", reply_to=77, reply_markup=markup,
        label="chart", file_id="FILE") == (501, 502)
    assert seen["photo"] == {"label": "chart"}
    assert seen["text"]["reply_to_message_id"] == 77
    assert seen["text"]["reply_markup"] == markup


def test_atomic_terminal_marker_keeps_first_receipt_and_blocks_current_chain(
        monkeypatch, tmp_path):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "terminal.db"))

    import database.bot_kv as kv
    kv._reset_cache()
    kv._TABLE_READY["done"] = False

    key = "spot_terminal|MAGMAUSDT|4H|VIVA-SPOT-Y558770"
    assert kv.put_json_if_absent(key, {"terminal": "CONFIRMED", "message_id": 1})
    assert kv.put_json_if_absent(key, {"terminal": "CONFIRMED", "message_id": 2})
    assert kv.get_json_fresh(key)["message_id"] == 1

    kv.set_json("spot_chain|MAGMAUSDT|4H", {"code": "VIVA-SPOT-Y558770"})
    from analysis.spot_terminal import current_chain_is_terminal, mark_terminal
    assert mark_terminal("MAGMAUSDT", "4h", "VIVA-SPOT-Y558770", message_id=3)
    assert current_chain_is_terminal("MAGMAUSDT", "4h") is True
    assert current_chain_is_terminal("MAGMAUSDT", "1d") is False


def test_spot_target_box_is_wide_capped_and_has_no_arrow():
    from tools import render_spot_cryptocove as renderer

    assert renderer.SPOT_TARGET_BOX_MIN_BARS >= 10
    assert 0.25 <= renderer.SPOT_TARGET_BOX_MAX_PANEL_FRAC <= 0.40
    src = open("tools/render_spot_cryptocove.py", encoding="utf-8").read()
    block = src.split("if box_drawn:", 1)[1].split("# ── 7)", 1)[0]
    assert "SPOT_TARGET_BOX_MIN_BARS" in block
    assert "ax.annotate" not in block


def test_default_deep_cadence_is_fifteen_without_touching_fast_monitors(monkeypatch):
    import analysis.tiered_scan as tiered

    for name in ("TIER_DEEP_MINUTES", "FULL_SCAN_MINUTES",
                 "TIER_SPOT_DEEP_MINUTES", "SPOT_SCAN_MINUTES"):
        monkeypatch.delenv(name, raising=False)

    class EmptyKV:
        @staticmethod
        def get_json(_key, default=None):
            return default

    monkeypatch.setattr(tiered, "_kv", lambda: EmptyKV)
    assert tiered.deep_minutes() == 15
    assert tiered.spot_deep_minutes() == 15
