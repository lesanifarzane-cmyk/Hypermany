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
    monkeypatch.setattr(kv, "get_json_fresh",
                        lambda key, default=None: memory.get(key, default))
    monkeypatch.setattr(kv, "set_json",
                        lambda key, value: memory.__setitem__(key, value))

    def mutate(key, updater, default=None):
        value = updater(memory.get(key, default))
        memory[key] = value
        return value

    monkeypatch.setattr(kv, "mutate_json", mutate)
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


def test_geometry_owner_allows_independent_sibling_fingerprints(monkeypatch):
    import main

    memory = _memory_kv(monkeypatch)
    key_a = "SPOT_SYMBOL_OWNER|ETHUSDT|TF|4H|G|geometry-a"
    key_b = "SPOT_SYMBOL_OWNER|ETHUSDT|TF|4H|G|geometry-b"
    assert main._spot_geometry_owner_commit(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")
    assert memory["spot_geometry_owner"][key_a]["geometry_id"] == "geometry-a"
    assert main._spot_geometry_owner_allows(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-a")
    assert main._spot_geometry_owner_allows(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b")
    assert main._spot_geometry_owner_commit(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b")
    assert memory["spot_geometry_owner"][key_b]["geometry_id"] == "geometry-b"

    main._spot_geometry_owner_clear(
        "ETHUSDT", "4h", geometry_id="geometry-a")
    assert key_a not in memory["spot_geometry_owner"]
    assert memory["spot_geometry_owner"][key_b]["geometry_id"] == "geometry-b"


def test_legacy_owner_does_not_suppress_new_exact_geometry_rows(monkeypatch):
    import main

    legacy_key = "SPOT_SYMBOL_OWNER|ETHUSDT"
    exact_a = legacy_key + "|TF|4H|G|geometry-a"
    exact_b = legacy_key + "|TF|4H|G|geometry-b"
    memory = _memory_kv(monkeypatch, {
        "spot_geometry_owner": {legacy_key: {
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
    assert memory["spot_geometry_owner"][exact_a]["geometry_id"] == "geometry-a"
    # The rolling legacy row remains readable/auditable but owns no new sibling.
    assert "geometry_id" not in memory["spot_geometry_owner"][legacy_key]

    assert main._spot_geometry_owner_allows(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b")
    assert main._spot_geometry_owner_commit(
        "ETHUSDT", "4h", "WEDGE_FALLING", "geometry-b")
    assert memory["spot_geometry_owner"][exact_b]["geometry_id"] == "geometry-b"


def test_independent_chain_claims_commit_two_siblings_on_same_symbol_tf(monkeypatch):
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage, spot_chain_snapshot,
    )

    _memory_kv(monkeypatch)
    claim_a = spot_chain_claim_stage(
        "ETHUSDT", "4h", "LIVE", "geometry-a", "initial",
        public_code="VIVA-SPOT-Y111111", independent_geometry=True)
    claim_b = spot_chain_claim_stage(
        "ETHUSDT", "4h", "LIVE", "geometry-b", "initial",
        public_code="VIVA-SPOT-Y222222", independent_geometry=True)
    assert claim_a["acquired"] and claim_b["acquired"]
    assert claim_a["key"] != claim_b["key"]

    assert spot_chain_commit_stage(
        "ETHUSDT", "4h", "LIVE", "geometry-a", "initial",
        "VIVA-SPOT-Y111111", token=claim_a["token"],
        photo_mid=101, text_mid=102)
    assert spot_chain_commit_stage(
        "ETHUSDT", "4h", "LIVE", "geometry-b", "initial",
        "VIVA-SPOT-Y222222", token=claim_b["token"],
        photo_mid=201, text_mid=202)
    book_a = spot_chain_snapshot("ETHUSDT", "4h", "LIVE", "geometry-a")
    book_b = spot_chain_snapshot("ETHUSDT", "4h", "LIVE", "geometry-b")
    assert book_a["code"] == "VIVA-SPOT-Y111111" and book_a["initial"] == 102
    assert book_b["code"] == "VIVA-SPOT-Y222222" and book_b["initial"] == 202


def test_terminal_lookup_never_falls_back_to_sibling_geometry(monkeypatch):
    from analysis.spot_terminal import current_chain_code, current_chain_is_terminal

    _memory_kv(monkeypatch, {
        "spot_chain|ETHUSDT|4H": {
            "code": "VIVA-SPOT-Y111111", "geometry_id": "geometry-a"},
        "spot_chain|ETHUSDT|4H|G|geometry-b": {
            "code": "VIVA-SPOT-Y222222", "geometry_id": "geometry-b"},
        "spot_terminal|ETHUSDT|4H|VIVA-SPOT-Y111111": {
            "terminal": "CONFIRMED"},
    })
    assert current_chain_code(
        "ETHUSDT", "4h", geometry_id="geometry-a") == "VIVA-SPOT-Y111111"
    assert current_chain_is_terminal(
        "ETHUSDT", "4h", geometry_id="geometry-a")
    assert current_chain_code(
        "ETHUSDT", "4h", geometry_id="geometry-b") == "VIVA-SPOT-Y222222"
    assert not current_chain_is_terminal(
        "ETHUSDT", "4h", geometry_id="geometry-b")
    assert current_chain_code("ETHUSDT", "4h", geometry_id="geometry-c") == ""
    assert not current_chain_is_terminal(
        "ETHUSDT", "4h", geometry_id="geometry-c")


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
def test_chain_binder_detaches_mismatched_or_legacy_reply_target(stored_geometry):
    from analysis.spot_engine import spot_chain_bind_geometry

    old_chain = {
        "code": "VIVA-SPOT-Y111111", "ts": time.time(),
        "mid": 44, "first": 44, "head": 44, "n": 1,
        "s1": 44, "charts": 1,
    }
    if stored_geometry:
        old_chain["geometry_id"] = stored_geometry
    rotated, changed = spot_chain_bind_geometry(old_chain, "geometry-b")
    assert changed is True
    assert rotated == {"geometry_id": "geometry-b"}

def test_stage_commit_does_not_overwrite_a_concurrently_replaced_code(
        monkeypatch, tmp_path):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "replace.db"))
    from database import bot_kv
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage,
    )
    bot_kv._reset_cache()
    claim = spot_chain_claim_stage(
        "ETHUSDT", "4h", "LIVE", "geometry-a", "initial",
        public_code="VIVA-SPOT-Y111111")
    assert claim["acquired"]

    def replace(raw):
        value = dict(raw or {})
        value["code"] = "VIVA-SPOT-Y999999"
        value["pending"] = {}
        return value

    bot_kv.mutate_json(claim["key"], replace, {})
    assert spot_chain_commit_stage(
        "ETHUSDT", "4h", "LIVE", "geometry-a", "initial",
        "VIVA-SPOT-Y111111", token=claim["token"],
        photo_mid=501, text_mid=502) == {}
    final = bot_kv.get_json_fresh(claim["key"], {})
    assert final["code"] == "VIVA-SPOT-Y999999"
    assert not final.get("initial")

def test_hit_sender_rejects_missing_initial_chain_and_missing_chart(monkeypatch):
    import bot.messages_v7 as messages

    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "spot-test")
    monkeypatch.setattr(messages, "_publication_score_gate",
                        lambda *args, **kwargs: True)
    pos = {
        "symbol": "ETHUSDT", "tf": "4h", "code": "VIVA-SPOT-Y111111",
        "spot_pattern_id": "geometry-a", "entry": 100.0, "stop": 95.0,
        "targets": [105.0, 110.0, 115.0], "weights": [60, 20, 20],
        "pattern": "WEDGE_FALLING", "render_patterns": [],
    }
    hit = {"kind": "tp1", "index": 1, "level": 105.0,
           "price": 105.0, "gain_pct": 5.0}
    assert messages.send_spot_hit(pos, hit) == 0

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
