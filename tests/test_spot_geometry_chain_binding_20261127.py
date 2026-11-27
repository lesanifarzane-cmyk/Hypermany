"""Spot reply chains are immutable-geometry journeys, never symbol-only threads."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest


def _memory_kv(monkeypatch, initial=None):
    import database.bot_kv as kv

    memory = dict(initial or {})
    monkeypatch.setattr(kv, "get_json",
                        lambda key, default=None: memory.get(key, default))
    monkeypatch.setattr(kv, "set_json",
                        lambda key, value: memory.__setitem__(key, value))
    return memory


def _item(geometry_id="geometry-a"):
    pattern = {
        "type": "WEDGE_FALLING", "shape": "converging",
        "lines": [
            {"side": "HIGH", "points": [
                {"ts": "2026-11-01", "price": 104.0},
                {"ts": "2026-11-20", "price": 101.0},
            ]},
            {"side": "LOW", "points": [
                {"ts": "2026-11-02", "price": 94.0},
                {"ts": "2026-11-19", "price": 97.0},
            ]},
        ],
    }
    return {
        "symbol": "ETHUSDT", "tf": "4h", "pattern": "WEDGE_FALLING",
        "pattern_fa": "کنج نزولی", "rule_fa": "قانون", "stage": "TOUCH",
        "side": "HIGH", "entry": 100.0, "sl": 95.0,
        "targets": [105.0, 110.0, 115.0], "edge": 100.0, "close": 100.0,
        "atr": 2.0, "distance_pct": 0.0, "vol_ratio": 1.0,
        "pattern_commands": [pattern], "spot_pattern_id": geometry_id,
        "detected_at": "2026-11-27T12:00:00+00:00",
    }


def test_chain_binding_rotates_occupied_legacy_or_different_geometry():
    from analysis.spot_engine import spot_chain_bind_geometry as bind

    clean, rotated = bind({}, "geometry-a")
    assert clean == {"geometry_id": "geometry-a"} and not rotated

    same, rotated = bind({"geometry_id": "geometry-a", "code": "OLD",
                          "mid": 44, "s1": 44}, "GEOMETRY-A")
    assert not rotated and same["code"] == "OLD" and same["mid"] == 44

    replaced, rotated = bind({"geometry_id": "geometry-a", "code": "OLD",
                              "mid": 44, "s1": 44}, "geometry-b")
    assert rotated and replaced == {"geometry_id": "geometry-b"}

    migrated, rotated = bind({"code": "LEGACY", "mid": 11}, "geometry-a")
    assert rotated and migrated == {"geometry_id": "geometry-a"}

    chart_only, rotated = bind(
        {"chart_stages": ["TOUCH"], "s1p": time.time()}, "geometry-a")
    assert rotated and chart_only == {"geometry_id": "geometry-a"}


def test_confirm_builder_reuses_public_code_only_for_matching_geometry(monkeypatch):
    from analysis import spot_engine

    memory = _memory_kv(monkeypatch, {
        "spot_chain|ETHUSDT|4H": {
            "code": "VIVA-SPOT-Y111111", "geometry_id": "geometry-a",
            "mid": 55, "ts": time.time(),
        }
    })
    monkeypatch.setattr(spot_engine, "_next_spot_public_code",
                        lambda: "VIVA-SPOT-Y222222")

    same = spot_engine.build_spot_candidate(_item("geometry-a"))
    assert same.metadata["public_code"] == "VIVA-SPOT-Y111111"
    assert same.metadata["spot_chain_one_id"] is True

    changed = spot_engine.build_spot_candidate(_item("geometry-b"))
    assert changed.metadata["public_code"] == "VIVA-SPOT-Y222222"
    assert changed.metadata["spot_chain_one_id"] is False
    assert memory["spot_chain|ETHUSDT|4H"]["code"] == "VIVA-SPOT-Y111111"


def test_geometry_owner_rejects_same_family_with_different_fingerprint(monkeypatch):
    import main

    memory = _memory_kv(monkeypatch)
    assert main._spot_geometry_owner_commit(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")
    owner = memory["spot_geometry_owner"]["SPOT_SYMBOL_OWNER|ETHUSDT"]
    assert owner["geometry_id"] == "geometry-a"
    assert main._spot_geometry_owner_allows(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")
    assert not main._spot_geometry_owner_allows(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b")
    assert not main._spot_geometry_owner_commit(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b")


def test_legacy_owner_and_chain_can_upgrade_without_reusing_their_reply(monkeypatch):
    import main

    key = "SPOT_SYMBOL_OWNER|ETHUSDT"
    memory = _memory_kv(monkeypatch, {
        "spot_geometry_owner": {key: {
            "tf": "4h", "pattern": "WEDGE_FALLING", "ts": time.time(),
        }},
        "spot_chain|ETHUSDT|4H": {
            "code": "VIVA-SPOT-Y111111", "mid": 44, "ts": time.time(),
        },
    })
    assert main._spot_geometry_owner_allows(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")
    assert main._spot_geometry_owner_commit(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")
    assert memory["spot_geometry_owner"][key]["geometry_id"] == "geometry-a"

    # With no owner row, a fingerprinted provisional chain remains strict;
    # an occupied legacy chain is allowed through only so its sender can rotate.
    memory["spot_geometry_owner"] = {}
    assert main._spot_geometry_owner_allows(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")
    memory["spot_chain|ETHUSDT|4H"]["geometry_id"] = "geometry-b"
    assert not main._spot_geometry_owner_allows(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")


def test_alert_reply_target_is_namespaced_and_validated_by_geometry(monkeypatch):
    import main
    from bot.messages_v7 import _spot_alert_mid_key

    old_key = _spot_alert_mid_key("ETHUSDT", "4h", "WEDGE_FALLING",
                                  "geometry-a")
    new_key = _spot_alert_mid_key("ETHUSDT", "4h", "WEDGE_FALLING",
                                  "geometry-b")
    assert old_key != new_key
    _memory_kv(monkeypatch, {
        old_key: {"mid": 44, "geometry_id": "geometry-a",
                  "code": "VIVA-SPOT-Y111111"},
        new_key: {"mid": 88, "geometry_id": "geometry-b",
                  "code": "VIVA-SPOT-Y222222"},
    })
    assert main._spot_alert_mid_kv(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")["mid"] == 44
    assert main._spot_alert_mid_kv(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b")["mid"] == 88
    assert main._spot_alert_mid_kv(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b",
        "VIVA-SPOT-Y222222")["mid"] == 88
    assert main._spot_alert_mid_kv(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b",
        "VIVA-SPOT-Y999999") == {}
    assert main._spot_alert_mid_kv(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-c") == {}


@pytest.mark.parametrize("stored_geometry", ["geometry-a", None])
def test_sender_detaches_mismatched_or_legacy_reply_target(
        monkeypatch, stored_geometry):
    import bot.messages_v7 as messages
    import analysis.spot_terminal as terminal

    key = "spot_chain|ETHUSDT|4H"
    old_chain = {
        "code": "VIVA-SPOT-Y111111", "ts": time.time(),
        "mid": 44, "first": 44, "head": 44, "last_text": 0, "n": 1,
        "s1": 44, "charts": 1, "chart_stages": ["TOUCH"],
    }
    if stored_geometry:
        old_chain["geometry_id"] = stored_geometry
    memory = _memory_kv(monkeypatch, {key: old_chain})
    calls = []

    def fake_chart(*args, **kwargs):
        calls.append(kwargs)
        return 501, 502

    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "spot-test")
    monkeypatch.setattr(messages, "_publication_score_gate",
                        lambda *args, **kwargs: True)
    monkeypatch.setattr(messages, "_post_chart_then_text", fake_chart)
    monkeypatch.setattr(terminal, "current_chain_is_terminal",
                        lambda *args, **kwargs: False)

    item = _item("geometry-b")
    item["_journey_slot"] = "s1"
    mid = messages.send_spot_alert(item, chart=b"png")
    assert mid == 502
    assert calls and calls[0].get("reply_to") is None
    assert memory[key]["geometry_id"] == "geometry-b"
    assert memory[key]["code"] != "VIVA-SPOT-Y111111"
    assert memory[key]["first"] == 502 and memory[key]["s1"] == 502
    alert_key = messages._spot_alert_mid_key(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b")
    assert memory[alert_key]["code"] == memory[key]["code"]


def test_sender_does_not_update_a_concurrently_replaced_public_code(monkeypatch):
    import bot.messages_v7 as messages
    import analysis.spot_terminal as terminal

    key = "spot_chain|ETHUSDT|4H"
    alert_key = messages._spot_alert_mid_key(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")
    memory = _memory_kv(monkeypatch, {
        key: {"code": "VIVA-SPOT-Y111111", "geometry_id": "geometry-a",
              "ts": time.time(), "mid": 44, "first": 44, "head": 44,
              "n": 1, "s1": 44, "charts": 1},
        alert_key: {"mid": 44, "geometry_id": "geometry-a",
                    "code": "VIVA-SPOT-Y111111"},
    })

    def replace_during_send(*args, **kwargs):
        memory[key] = {
            "code": "VIVA-SPOT-Y999999", "geometry_id": "geometry-a",
            "ts": time.time(), "mid": 777, "first": 777, "head": 777,
            "n": 5, "s1": 777, "charts": 1,
        }
        return 501, 502

    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "spot-test")
    monkeypatch.setattr(messages, "_publication_score_gate",
                        lambda *args, **kwargs: True)
    monkeypatch.setattr(messages, "_post_chart_then_text", replace_during_send)
    monkeypatch.setattr(terminal, "current_chain_is_terminal",
                        lambda *args, **kwargs: False)

    item = _item("geometry-a")
    item["_journey_slot"] = "s2"
    assert messages.send_spot_alert(item, chart=b"png") == 502
    assert memory[key]["code"] == "VIVA-SPOT-Y999999"
    assert memory[key]["mid"] == 777 and memory[key]["s1"] == 777
    assert "s2" not in memory[key]
    assert memory[alert_key]["mid"] == 44
    assert memory[alert_key]["code"] == "VIVA-SPOT-Y111111"


def test_hit_sender_creates_an_exact_identity_when_chain_is_missing(monkeypatch):
    import bot.messages_v7 as messages

    key = "spot_chain|ETHUSDT|4H"
    memory = _memory_kv(monkeypatch)
    replies = []

    def fake_message(text, chat, **kwargs):
        replies.append(kwargs)
        return 601

    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "spot-test")
    monkeypatch.setattr(messages, "_publication_score_gate",
                        lambda *args, **kwargs: True)
    monkeypatch.setattr(messages, "send_message", fake_message)
    pos = {
        "symbol": "ETHUSDT", "tf": "4h", "code": "VIVA-SPOT-Y111111",
        "spot_pattern_id": "geometry-a", "entry": 100.0, "stop": 95.0,
        "targets": [105.0, 110.0, 115.0], "weights": [60, 20, 20],
        "pattern": "WEDGE_FALLING", "render_patterns": [],
    }
    hit = {"kind": "tp1", "index": 1, "level": 105.0,
           "price": 105.0, "gain_pct": 5.0}
    assert messages.send_spot_hit(pos, hit) == 601
    assert replies
    assert memory[key]["geometry_id"] == "geometry-a"
    assert memory[key]["code"] == "VIVA-SPOT-Y111111"
    assert memory[key]["mid"] == 601


def test_line_watch_geometry_change_resets_edge_journey_even_if_level_is_near(monkeypatch):
    from analysis import line_watch

    key = "ETHUSDT|4h|HIGH"
    memory = _memory_kv(monkeypatch, {
        "line_watch": {key: {
            "symbol": "ETHUSDT", "tf": "4h", "market": "SPOT",
            "level": 100.0, "side": "HIGH", "stage": "TOUCH",
            "pattern": "WEDGE_FALLING", "geometry_id": "geometry-a",
            "ts": time.time(), "last_state": "near",
            "last_alert_ts": time.time(), "last_alert_kind": "TOUCH",
            "j1": 10.0, "j1p": 10.0, "j2": 20.0, "j2p": 20.0,
        }}
    })
    line_watch.upsert(
        "ETHUSDT", "4h", 100.1, side="HIGH", stage="TOUCH",
        pattern="WEDGE_FALLING", geometry_id="geometry-b")
    edge = memory["line_watch"][key]
    assert edge["geometry_id"] == "geometry-b"
    assert edge["last_state"] == "" and edge["last_alert_kind"] == ""
    assert edge["last_alert_ts"] == 0.0
    assert edge["j1"] == edge["j1p"] == edge["j2"] == edge["j2p"] == 0.0


def test_confirmation_book_rotates_mismatched_chain_before_writing_s4(monkeypatch):
    import main

    key = "spot_chain|ETHUSDT|4H"
    memory = _memory_kv(monkeypatch, {
        key: {"code": "VIVA-SPOT-Y111111", "geometry_id": "geometry-a",
              "mid": 44, "first": 44, "head": 44, "s1": 44, "charts": 1},
    })
    result = main._spot_journey_book(
        "ETHUSDT", "4h", slot="s4", chart=True, mid=99, alert_mid=0,
        geometry_id="geometry-b", public_code="VIVA-SPOT-Y222222")
    assert result["geometry_id"] == "geometry-b"
    assert result["code"] == "VIVA-SPOT-Y222222"
    assert result["s4"] == 99 and result["confirm"] == 99
    assert result.get("s1") is None and result.get("first") is None
    assert memory[key] == result


def test_confirmation_book_cannot_overwrite_newer_code_on_same_geometry(monkeypatch):
    import main

    key = "spot_chain|ETHUSDT|4H"
    current = {
        "code": "VIVA-SPOT-Y999999", "geometry_id": "geometry-a",
        "mid": 777, "first": 777, "head": 777, "s1": 777, "charts": 1,
    }
    memory = _memory_kv(monkeypatch, {key: dict(current)})
    result = main._spot_journey_book(
        "ETHUSDT", "4h", slot="s4", chart=True, mid=99,
        geometry_id="geometry-a", public_code="VIVA-SPOT-Y111111")
    assert result == {}
    assert memory[key] == current


def test_stale_confirmation_cannot_open_position_after_ledger_rejection(monkeypatch):
    import main

    key = "spot_chain|ETHUSDT|4H"
    memory = _memory_kv(monkeypatch, {
        key: {"code": "VIVA-SPOT-Y999999", "geometry_id": "geometry-a",
              "mid": 777, "first": 777, "head": 777, "s1": 777,
              "charts": 1},
    })
    candidate = SimpleNamespace(
        symbol="ETHUSDT", trigger_timeframe="4h",
        signal_id="VIVA-SPOT-Y111111", planned_entry=100.0, sl=95.0,
        metadata={
            "public_code": "VIVA-SPOT-Y111111",
            "spot_pattern_id": "geometry-a",
            "pattern_type": "WEDGE_FALLING",
            "target_ladder": {"targets": [105.0, 110.0, 115.0]},
        },
    )
    main._spot_confirm_book(candidate, 99)
    assert memory[key]["code"] == "VIVA-SPOT-Y999999"
    assert memory.get("spot_positions", {}) == {}
