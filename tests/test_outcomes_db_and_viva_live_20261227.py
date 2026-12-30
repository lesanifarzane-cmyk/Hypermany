"""Owner 2026-12-27 round 2 regressions:

1. Durable outcomes: the JSONL log dies with the Railway container on
   every redeploy (position states in Postgres/KV survive), which made
   bot stats lose almost every CLOSE (``closed = 1`` conspiracy: file
   only held post-boot events).  Records are now mirrored to
   ``sm_outcome_events`` and merged/deduplicated on load.
2. Bot open-position lists follow the 2026-12-26 04:30 Tehran anchor
   (pre-law >48h positions no longer listed).
3. VIVA live dashboard (``viva_live``): disabled by default (zero
   routes, zero cost), token-gated when ``VIVA_WEB_ENABLED=1``; the
   state payload mirrors the bot numbers and live position states.
"""
from __future__ import annotations

import time

import pytest


@pytest.fixture()
def _outcome_env(tmp_path, monkeypatch):
    from smart_money import outcome_log

    monkeypatch.setenv("HYPERMANY_OUTCOME_DB", "1")
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "cand.sqlite"))
    jsonl = tmp_path / "outcomes.jsonl"
    monkeypatch.setenv("HYPERMANY_OUTCOME_LOG", str(jsonl))
    outcome_log._OUTCOME_DB_STATE.update({"ready": False, "failed_at": 0.0})
    yield jsonl
    outcome_log._OUTCOME_DB_STATE.update({"ready": False, "failed_at": 0.0})


# ── 1. durable outcomes ─────────────────────────────────────────────────

def test_outcomes_survive_jsonl_loss_and_dedup(_outcome_env):
    from smart_money.outcome_log import load_outcomes, record_outcome
    jsonl = _outcome_env
    assert record_outcome(lane="ignite_vsm", symbol="MOVEUSDT",
                          direction="LONG", event="OPEN", entry=100.0,
                          code="VIVA-HYMY-I0000003", ts_ms=1767315600000)
    assert record_outcome(lane="ignite_vsm", symbol="MOVEUSDT",
                          direction="LONG", event="CLOSE", entry=100.0,
                          exit_price=110.0, reason="CLOSED_TP3",
                          code="VIVA-HYMY-I0000003", ts_ms=1767315900000,
                          extra={"pnl_usd": 21.5,
                                 "hits": ["TP1", "TP2", "TP3"]})
    rows = load_outcomes(since_ms=0)
    assert len(rows) == 2  # JSONL + DB merged, no duplicates
    jsonl.unlink()  # simulate a Railway redeploy: container file dies
    rows2 = load_outcomes(since_ms=0)
    assert len(rows2) == 2
    close = [r for r in rows2 if r["event"] == "CLOSE"][0]
    assert close["extra"]["pnl_usd"] == 21.5
    assert close["extra"]["hits"] == ["TP1", "TP2", "TP3"]


def test_cohort_counts_closes_from_db_across_redeploy(_outcome_env):
    from smart_money.outcome_log import (VSM_LANES, cohort_stats,
                                         load_outcomes, record_outcome)
    base = 1767315600000
    for i in range(3):
        record_outcome(lane="scorer", symbol=f"S{i}USDT", direction="LONG",
                       event="OPEN", entry=10.0, code=f"C{i}",
                       ts_ms=base + i * 1000)
        record_outcome(lane="scorer", symbol=f"S{i}USDT", direction="LONG",
                       event="CLOSE", entry=10.0, exit_price=11.0,
                       reason="CLOSED_TP3", code=f"C{i}",
                       ts_ms=base + 500_000 + i * 1000,
                       extra={"pnl_usd": 12.0})
    _outcome_env.unlink()
    st = cohort_stats(load_outcomes(since_ms=0), lanes=VSM_LANES)
    assert st["total"] == 3 and st["closed"] == 3 and st["open"] == 0
    assert st["net"] == 36.0 and st["winrate"] == 100.0


# ── 2. bot open lists anchor filter ─────────────────────────────────────

def test_bot_open_lines_filter_pre_anchor_positions(monkeypatch):
    import database.bot_kv as kv
    import bot.commands as bc

    anchor = bc._stats_since_ms()
    fut_states = {
        "sm_flow:pos_index": ["OLD1", "NEW1"],
        "sm_flow:pos:OLD1": {"status": "OPEN", "lane": "scorer",
                             "symbol": "OLDUSDT", "direction": "LONG",
                             "entry": 1.0, "opened_at_ms": anchor - 60_000,
                             "chat_id": "-1001111111111", "text_msg_id": 5},
        "sm_flow:pos:NEW1": {"status": "OPEN", "lane": "scorer",
                             "symbol": "NEWUSDT", "direction": "LONG",
                             "entry": 2.0, "opened_at_ms": anchor + 60_000,
                             "chat_id": "-1001111111111", "text_msg_id": 6},
    }
    monkeypatch.setattr(kv, "get_json",
                        lambda k, d=None: fut_states.get(k, d))
    lines = bc._lane_open_lines("VSM")
    joined = "\n".join(lines)
    assert "NEW1" in joined and "OLD1" not in joined

    spot_state = {"cooldowns": {
        "OLD": {"status": "OPEN", "ts": anchor - 3_600_000,
                "code": "VIVA-HYMY-S0000099", "entry": 1.0, "price": 1.0,
                "msg_id": 7, "chat_id": "-1002222222222"},
        "NEW": {"status": "OPEN", "ts": anchor + 3_600_000,
                "code": "VIVA-HYMY-S0000100", "entry": 2.0, "price": 2.0,
                "msg_id": 8, "chat_id": "-1002222222222"},
    }}
    monkeypatch.setattr(kv, "get_json",
                        lambda k, d=None: spot_state if k.endswith("state_v1") else d)
    lines = bc._lane_open_lines("VSMS")
    joined = "\n".join(lines)
    assert "VIVA-HYMY-S0000100" in joined
    assert "VIVA-HYMY-S0000099" not in joined


# ── 3. viva live dashboard ──────────────────────────────────────────────

def _viva_app(monkeypatch, enabled=True):
    from flask import Flask
    import viva_live

    monkeypatch.setenv("VIVA_WEB_ENABLED", "1" if enabled else "0")
    monkeypatch.setenv("VIVA_WEB_TOKEN", "sekret-token")
    # cache isolation: never inherit another test's snapshot in-process
    viva_live._CACHE.clear(); viva_live._CACHE.update({"live_at": 0.0, "live_data": None,
                             "static_at": 0.0, "static_data": None})
    viva_live._PRICE_CACHE.update({"at": 0.0, "map": {}})
    app = Flask(__name__)
    installed = viva_live.install_viva_live(app)
    return app, installed


def test_viva_live_disabled_by_default(monkeypatch):
    app, installed = _viva_app(monkeypatch, enabled=False)
    assert installed is False
    assert app.test_client().get("/viva/api/state").status_code == 404
    assert app.test_client().get("/").status_code == 404


def test_viva_live_auth_and_state(monkeypatch, _outcome_env):
    import database.bot_kv as kv
    import viva_live
    from smart_money.outcome_log import record_outcome

    anchor = viva_live._anchor_ms()
    record_outcome(lane="ignite_vsm", symbol="MOVEUSDT", direction="LONG",
                   event="OPEN", entry=100.0, code="VIVA-HYMY-I0000007",
                   ts_ms=anchor + 60_000)
    record_outcome(lane="ignite_vsm", symbol="MOVEUSDT", direction="LONG",
                   event="CLOSE", entry=100.0, exit_price=110.0,
                   reason="CLOSED_TP3", code="VIVA-HYMY-I0000007",
                   ts_ms=anchor + 3_600_000,
                   extra={"pnl_usd": 21.5, "hits": ["TP1", "TP2", "TP3"]})
    # VIP-tagged pair (owner 2026-12-29 evening): stats must route by
    # the OPEN tag only -- into VIP stats, never the regular lanes.
    record_outcome(lane="scorer", symbol="SOLUSDT", direction="LONG",
                   event="OPEN", entry=100.0, code="VIVA-HYMY-V0000999",
                   ts_ms=anchor + 120_000, extra={"vip": True})
    record_outcome(lane="scorer", symbol="SOLUSDT", direction="LONG",
                   event="CLOSE", entry=100.0, exit_price=115.0,
                   reason="CLOSED_TP3", code="VIVA-HYMY-V0000999",
                   ts_ms=anchor + 7_200_000,
                   extra={"pnl_usd": 31.0, "hits": ["TP1", "TP2", "TP3"]})
    now = int(time.time() * 1000)
    kv_data = {
        "sm_flow:pos_index": ["VIVA-HYMY-V0000011", "VIVA-HYMY-V0000012"],
        "sm_flow:pos:VIVA-HYMY-V0000011": {
            "status": "OPEN", "lane": "scorer", "symbol": "BTCUSDT",
            "direction": "LONG", "entry": 65000.0, "sl": 63000.0,
            "tp1": 67000.0, "tp2": 69000.0, "tp3": 72000.0,
            "hits": [["TP1", 67010.0]], "opened_at_ms": now - 3_600_000,
            "chat_id": "-1001111111111", "text_msg_id": 42},
        # VIP-tagged futures position (opened as VIP): VIP section only.
        "sm_flow:pos:VIVA-HYMY-V0000012": {
            "status": "OPEN", "lane": "scorer", "symbol": "SOLUSDT",
            "direction": "LONG", "entry": 150.0, "sl": 140.0,
            "tp1": 165.0, "tp2": 180.0, "tp3": 200.0, "vip": True,
            "hits": [], "opened_at_ms": now - 7_200_000,
            "chat_id": "-1001111111111", "text_msg_id": 43},
        "sm_spot_hunter:state_v1": {"cooldowns": {"ETH": {
            "status": "OPEN", "ts": now - 7_200_000,
            "code": "VIVA-HYMY-S0000021", "entry": 3000.0, "sl": 2900.0,
            "tp1": 3100.0, "tp2": 3200.0, "tp3": 3300.0, "hits": [],
            "msg_id": 9, "chat_id": "-1002222222222"},
            # VIP-tagged spot position: VIP spot section only.
            "SOL": {
            "status": "OPEN", "ts": now - 3_600_000, "vip": True,
            "code": "VIVA-HYMY-S0000031", "entry": 150.0, "sl": 140.0,
            "tp1": 165.0, "tp2": 180.0, "tp3": 200.0, "hits": [],
            "msg_id": 10, "chat_id": "-1002222222222"}}},
    }
    monkeypatch.setattr(kv, "get_json", lambda k, d=None: kv_data.get(k, d))
    _outcome_env.unlink(missing_ok=True)  # prove DB-backed state alone

    app, installed = _viva_app(monkeypatch, enabled=True)
    assert installed is True
    client = app.test_client()
    root = client.get("/")
    assert root.status_code == 302 and "/viva" in root.headers.get("Location", "")
    assert client.get("/viva/").status_code == 200
    assert client.get("/viva/api/state").status_code == 401
    assert client.get("/viva").status_code == 200  # login page
    bad = client.post("/viva/login", data={"key": "wrong"})
    assert bad.status_code == 401
    ok = client.post("/viva/login", data={"key": "sekret-token"})
    assert ok.status_code == 200
    assert "viva_key" in (ok.headers.get("Set-Cookie") or "")

    r = client.get("/viva/api/state")
    assert r.status_code == 200
    d = r.get_json()
    assert d["anchor_ms"] == anchor
    assert d["open_futures"][0]["code"] == "VIVA-HYMY-V0000011"
    assert d["open_futures"][0]["hits"] == ["TP1"]
    # Owner VIP separation (2026-12-29 evening): TAG-based, both ways.
    # ETH/BTC positions are untagged legacy (opened in normal lanes
    # before separation) -> they STAY in the regular lists until they
    # close, and never enter VIP sections/stats.
    assert [c["symbol"] for c in d["open_spot"]] == ["ETHUSDT"]
    assert [c["symbol"] for c in d["open_futures"]] == ["BTCUSDT"]
    assert d["open_vip"][0]["code"] == "VIVA-HYMY-V0000012"
    assert d["open_spot_vip"][0]["code"] == "VIVA-HYMY-S0000031"
    # Newest close is the VIP-tagged SOL pair, annotated for routing.
    assert d["recent_closed"][0]["pnl_usd"] == 31.0
    assert d["recent_closed"][0].get("vip") is True
    assert d["recent_closed"][1]["pnl_usd"] == 21.5
    # Regular stats exclude the VIP-tagged pair; VIP stats count only it.
    assert d["stats_anchor"]["vsm"]["closed"] == 1
    assert d["stats_anchor"]["vsm"]["total"] == 1
    assert d["stats_anchor_vip"]["closed"] == 1
    assert d["stats_anchor_vip"]["total"] == 1
    assert d["stats_24h"]["vsm"]["total"] >= 0
