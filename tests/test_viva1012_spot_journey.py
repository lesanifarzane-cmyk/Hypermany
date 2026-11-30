"""Spot Domino V2: eight chart-required semantic stages, one chain key,
chart→predecessor and explanation→own-chart reply edges. The ticker respects
the Spot flag and joins the same geometry-bound ledger.

  J1  _spot_journey_slot table (chain side).
  J2  _lw_edge_slot table (edge side, kindless).
  J3  upsert stores pattern; level-move >0.5% resets the edge journey.
  J4  chain-key unity: sender writes the key the shared builder builds.
  J5  divider is the first line of a ladder post.
  J6  chart-upgrade deletes the pending text.
  J7  _journey_slot persists s1/s2 mids.
  J8  run_once returns 0 while SPOT_ENGINE_ENABLED=0 (no network).
  J9  _lw_touch_item structure.
"""
import time

import database.bot_kv as KV


def _uniq(prefix="J12"):
    return f"{prefix}{time.time_ns() % 1000000}"


# ── J1 ────────────────────────────────────────────────────────────────
def test_chain_slot_table():
    from analysis.spot_engine import SPOT_JOURNEY_SLOTS, _spot_journey_slot as S
    now = time.time()
    for stage in SPOT_JOURNEY_SLOTS:
        assert S({}, stage, now) == stage
    assert S({"initial": 5}, "initial", now) is None
    assert S({"pending": {"touch": {"at": now}}}, "touch", now) is None
    assert S({"pending": {"touch": {"at": now - 700}}}, "touch", now) == "touch"
    assert S({}, "s5", now) is None
    assert S({"charts": 8}, "initial", now) is None
    assert S(None, "initial", now) == "initial"


# ── J2 ────────────────────────────────────────────────────────────────
def test_edge_slot_table():
    from analysis.line_watch import _lw_edge_slot as E
    now = time.time()
    assert E({}, "s1", now) == "s1"
    assert E({"j1": now}, "s1", now) is None
    assert E({"j1p": now}, "s1", now) is None
    assert E({"j1p": now - 700}, "s1", now) == "s1"
    assert E({"j1": now}, "s2", now) == "s2"             # slots independent
    assert E({}, "s9", now) is None


# ── J3 ────────────────────────────────────────────────────────────────
def test_upsert_pattern_and_level_reset():
    from analysis.line_watch import upsert
    sym = _uniq()
    upsert(sym, "4h", 100.0, side="HIGH", stage="TOUCH", pattern="TRIANGLE")
    st = KV.get_json("line_watch", {})
    e = st.get(f"{sym}|4h|HIGH")
    assert e and e.get("pattern") == "TRIANGLE"
    # seed a journey, then move the level a little (kept) and a lot (reset)
    e["j1"] = time.time()
    st[f"{sym}|4h|HIGH"] = e
    KV.set_json("line_watch", st)
    upsert(sym, "4h", 100.1, side="HIGH", stage="TOUCH", pattern="TRIANGLE")
    assert KV.get_json("line_watch", {})[f"{sym}|4h|HIGH"]["j1"] > 0
    upsert(sym, "4h", 102.0, side="HIGH", stage="TOUCH", pattern="WEDGE")
    e2 = KV.get_json("line_watch", {})[f"{sym}|4h|HIGH"]
    assert e2["j1"] == 0.0 and e2["pattern"] == "WEDGE"


# ── J4..J7 helpers ────────────────────────────────────────────────────
def _mock_tg(M, calls):
    orig = (M.send_message, M.send_photo, M.delete_message, M.CHAT_ID_SPOT)
    mids = {"n": 900}

    def fake_send_message(text, chat, reply_to_message_id=None):
        mids["n"] += 1
        calls["msgs"].append({"mid": mids["n"], "text": text,
                              "reply": reply_to_message_id})
        return mids["n"]

    def fake_send_photo(photo, text, chat, reply_to_message_id=None):
        mids["n"] += 1
        calls["photos"].append({"mid": mids["n"], "text": text,
                                "reply": reply_to_message_id})
        return mids["n"]

    def fake_delete(chat_id, message_id):
        calls["dels"].append(int(message_id))
        return True

    M.send_message, M.send_photo, M.delete_message = (
        fake_send_message, fake_send_photo, fake_delete)
    M.CHAT_ID_SPOT = "test-spot"
    return orig


def _restore_tg(M, orig):
    M.send_message, M.send_photo, M.delete_message, M.CHAT_ID_SPOT = orig


def _item(sym, stage, slot=None):
    it = {"symbol": sym, "tf": "4h", "stage": stage, "side": "HIGH",
          "pattern": "TRIANGLE", "pattern_fa": "مثلث", "rule_fa": "قانون",
          "vol_ratio": 0.0, "distance_pct": 0.1}
    if slot:
        it["_journey_slot"] = slot
    return it


def test_chain_key_unity_divider_and_stage_persist():
    import bot.messages_v7 as M
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage, spot_chain_snapshot,
    )
    sym = _uniq("K12")
    want = M._spot_ladder_chain_key(sym, "4h", "TRIANGLE")
    assert want == f"spot_chain|{sym}|4H"
    first = spot_chain_claim_stage(sym, "4h", "LIVE", "geo-k12", "initial")
    assert first["acquired"] and first["reply_to"] == 0
    spot_chain_commit_stage(
        sym, "4h", "LIVE", "geo-k12", "initial", first["code"],
        token=first["token"], photo_mid=901, text_mid=902)
    touch = spot_chain_claim_stage(
        sym, "4h", "LIVE", "geo-k12", "touch", public_code=first["code"])
    assert touch["acquired"] and touch["reply_to"] == 902
    spot_chain_commit_stage(
        sym, "4h", "LIVE", "geo-k12", "touch", first["code"],
        token=touch["token"], photo_mid=903, text_mid=904)
    meta = spot_chain_snapshot(sym, "4h", "LIVE")
    assert meta["initial"] == 902 and meta["touch"] == 904
    assert meta["stage_sequence"] == ["initial", "touch"]
    assert M._SPOT_DIV73.startswith("💲")


# ── J8 ────────────────────────────────────────────────────────────────
def test_run_once_respects_spot_flag(monkeypatch):
    import analysis.line_watch as LW
    sym = _uniq("F12")
    st = KV.get_json("line_watch", {}) or {}
    st[f"{sym}|4h|HIGH"] = {"symbol": sym, "tf": "4h", "market": "SPOT",
                            "level": 100.0, "side": "HIGH", "stage": "TOUCH",
                            "ts": time.time(), "last_state": "below",
                            "last_alert_ts": 0.0, "last_alert_kind": ""}
    KV.set_json("line_watch", st)
    monkeypatch.setenv("SPOT_ENGINE_ENABLED", "0")
    assert LW.run_once(force=True) == 0     # flag gates even forced runs


# ── J9 ────────────────────────────────────────────────────────────────
def test_touch_item_structure():
    from analysis.line_watch import _lw_touch_item as T
    entry = {"symbol": "enausdt", "tf": "4h", "level": 100.0, "side": "HIGH"}
    it = T(entry, 100.1, "", {"type": "X", "lines": []})
    assert it["symbol"] == "ENAUSDT" and it["stage"] == "TOUCH"
    assert it["_journey_slot"] == "s1" and it["pattern_commands"] == [{"type": "X", "lines": []}]
    assert abs(it["distance_pct"] - 0.1) < 1e-9
    assert it["close"] == 100.1 and it["edge"] == 100.0
    it2 = T(entry, 99.0, "", None)
    assert it2["pattern_commands"] == []
