"""Owner 2026-12-26: the public Telegram bot reflects the CURRENT project
(lanes VSM/VSMS + Innovation), with real open-position/outcome data, and
the Railway-leak fixes (bounded token maps, listener backoff hooks,
outcome-log size cap)."""
from __future__ import annotations

import pytest


class _Capture:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []
        self.edited: list[tuple] = []
        self.api: list[tuple[str, object]] = []


@pytest.fixture()
def bot(monkeypatch):
    import bot.commands as bc
    import database.bot_kv as kv

    cap = _Capture()
    monkeypatch.setattr(
        bc, "send_message",
        lambda text, chat_id, reply_markup=None: cap.sent.append(
            (text, reply_markup)) or {"ok": True})
    monkeypatch.setattr(
        bc, "edit_message",
        lambda chat_id, message_id, text, reply_markup=None:
            cap.edited.append((text, reply_markup)) or {"ok": True})
    monkeypatch.setattr(
        bc, "api_call",
        lambda method, params=None, files=None: cap.api.append(
            (method, params)) or {"ok": True})

    store: dict[str, object] = {}
    monkeypatch.setattr(kv, "get_json",
                        lambda key, default=None: store.get(key, default))
    return bc, cap, store


def _seed_open_positions(store):
    store["sm_flow:pos_index"] = ["C1", "C2"]
    store["sm_flow:pos:C1"] = {
        "status": "OPEN", "symbol": "JTOUSDT", "direction": "LONG",
        "entry": 0.0455, "lane": "ignite_vsm"}
    store["sm_flow:pos:C2"] = {
        "status": "CLOSED_TP3", "symbol": "AAAUSDT", "direction": "SHORT",
        "entry": 100.0, "lane": "scorer"}
    store["sm_spot_hunter:state_v1"] = {
        "cooldowns": {"UNI": {"code": "VIVA-HYMY-S0001", "ts": 123}},
        "last_diag": {"rejects": {"pool_credible": 42, "pool_too_new": 7}},
    }


def test_reply_keyboard_has_laws_and_lane_perf(bot):
    bc, _, _ = bot
    kb = bc.reply_menu_keyboard()
    texts = [b["text"] for row in kb["keyboard"] for b in row]
    assert "📜 قوانین ستاپ‌ها" in texts
    assert "📈 عملکرد لاین‌ها" in texts


def test_inline_menu_has_laws_and_perf_callbacks(bot):
    bc, _, _ = bot
    cbs = [b.get("callback_data") for row in bc.main_menu_keyboard()["inline_keyboard"]
           for b in row]
    assert "laws" in cbs and "lanes_perf" in cbs


def test_handle_laws_sends_current_project_laws(bot):
    bc, cap, _ = bot
    bc.handle_laws("999")
    assert cap.sent
    text = cap.sent[-1][0]
    assert "VSM" in text and "VSMS" in text
    assert "۷۰٪" in text
    assert "LAWS_AND_REQUIREMENTS.md" in text


def test_smart_open_lines_reads_real_kv_state(bot):
    bc, _, store = bot
    _seed_open_positions(store)
    lines = bc._smart_open_lines()
    joined = "\n".join(lines)
    assert "JTOUSDT" in joined and "VSM · Ignite" in joined
    assert "AAAUSDT" not in joined  # closed positions never listed
    assert "UNI" in joined  # spot-hunter recent line


def test_handle_status_includes_smart_block(bot):
    bc, cap, store = bot
    _seed_open_positions(store)
    bc.handle_status("999", 1)
    text = cap.sent[-1][0]
    assert "لاین‌های Smart Money" in text
    assert "JTOUSDT" in text
    assert "pool_credible ×42" in text


def test_handle_setups_falls_back_to_smart_opens(bot, monkeypatch):
    bc, cap, store = bot
    _seed_open_positions(store)
    import database.candidate_store as cs
    monkeypatch.setattr(cs, "get_active_candidates", lambda *a, **k: [])
    bc.handle_setups("999")
    text = cap.sent[-1][0]
    assert "پوزیشن‌های باز لاین‌ها" in text
    assert "JTOUSDT" in text


def test_register_bot_menu_includes_laws_and_perf(bot):
    bc, cap, _ = bot
    bc.register_bot_menu()
    params = dict(cap.api)["setMyCommands"]
    cmds = [c["command"] for c in params["commands"]]
    assert "laws" in cmds and "perf" in cmds


def test_quick_reply_text_routes_to_laws(bot):
    bc, cap, _ = bot
    bc.handle_message({
        "text": "📜 قوانین ستاپ‌ها",
        "chat": {"id": 999},
        "from": {"id": 5, "username": "owner"},
    })
    assert cap.sent and "قوانین ستاپ‌های فعلی" in cap.sent[-1][0]


def test_token_maps_are_bounded(bot):
    bc, _, _ = bot
    for i in range(600):
        bc._remember_tokens(bc._setup_tokens, f"chat{i}", {"su_x": 1})
    assert len(bc._setup_tokens) <= 512


def test_outcome_log_trims_when_oversized(tmp_path, monkeypatch):
    # Railway hygiene: the append-only outcome log must stay bounded.
    import smart_money.outcome_log as ol
    path = tmp_path / "outcomes.jsonl"
    monkeypatch.setenv("HYPERMANY_OUTCOME_LOG", str(path))
    monkeypatch.setattr(ol, "_MAX_LOG_BYTES", 400)
    monkeypatch.setattr(ol, "_KEEP_TAIL_LINES", 5)
    for i in range(30):
        assert ol.record_outcome(
            lane="scorer", symbol=f"S{i}USDT", direction="LONG",
            event="OPEN", entry=100.0, ts_ms=1_800_000_000_000 + i)
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) <= 6
    assert '"S29USDT"' in lines[-1]
