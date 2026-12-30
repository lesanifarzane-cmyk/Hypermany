"""VIVA webapp round 2 (owner 2026-12-27):
- stats anchor moved to the calibration go-live (2026-12-27 05:00 Tehran)
- VIP VSM lane: owner's symbols only, stats separate from VSM
- /viva/api/macro: static FOMC calendar (next meeting, last decision,
  asset-class impact analysis) — zero live fetching
- page structure: VIP + macro bottom keys, position detail view,
  session Tehran times, non-overlapping header pills
"""
from __future__ import annotations


def _app(monkeypatch, enabled=True):
    from flask import Flask
    import viva_live

    monkeypatch.setenv("VIVA_WEB_ENABLED", "1" if enabled else "0")
    monkeypatch.setenv("VIVA_WEB_TOKEN", "sekret-token")
    monkeypatch.setenv("HYPERMANY_LIVE_PRICE_NET", "0")
    viva_live._CACHE.clear(); viva_live._CACHE.update({"live_at": 0.0, "live_data": None,
                             "static_at": 0.0, "static_data": None})
    viva_live._PRICE_CACHE.update({"at": 0.0, "map": {}})
    app = Flask(__name__)
    return app, viva_live.install_viva_live(app)


def test_anchor_is_calibration_morning():
    import viva_live

    # 2026-12-27 05:00 Asia/Tehran = 01:30 UTC
    # Owner 2026-12-28: overall anchor moved to the system start
    # (2026-12-26 04:30 Tehran = 01:00 UTC); per-day quality now lives in
    # the rolling 06:00-Tehran windows (test_viva_daily_windows_20261228).
    assert viva_live._anchor_ms() == 1798246800000
    assert "۲۶ دسامبر ۲۰۲۶" in viva_live._ANCHOR_LABEL


def test_macro_endpoint_shape_and_auth(monkeypatch):
    app, installed = _app(monkeypatch)
    assert installed is True
    c = app.test_client()
    assert c.get("/viva/api/macro").status_code == 401
    c.post("/viva/login", data={"key": "sekret-token"})
    r = c.get("/viva/api/macro")
    assert r.status_code == 200
    d = r.get_json()
    nxt = d["next_meeting"]
    assert nxt["decision"] == "2027-01-27"
    assert nxt["tehran"] == "۲۲:۳۰"
    assert nxt["decision_iso_utc"] == "2027-01-27T19:00:00Z"
    assert len(d["meetings"]) == 9
    strat = [m for m in d["meetings"] if m["is_strategy"]]
    assert len(strat) == 1 and strat[0]["decision"] == "2027-10-27"
    lm = d["last_meeting"]
    assert lm["range"] == "4.00–4.25%"
    assert "افزایش" in lm["decision_fa"]
    assets = {a["asset"] for a in d["analysis"]}
    assert len(assets) == 5
    assert any("کریپتو" in a for a in assets)


def test_macro_404_when_disabled(monkeypatch):
    app, installed = _app(monkeypatch, enabled=False)
    assert installed is False
    assert app.test_client().get("/viva/api/macro").status_code == 404


def _seed(monkeypatch, vip_symbols):
    import database.bot_kv as kv
    import smart_money.outcome_log as ol
    import smart_money.vip_symbols as vs

    monkeypatch.setattr(vs, "VIP_SYMBOLS", tuple(vip_symbols))
    anchor = 1798335000000
    rows = []
    for sym, code in (("BTCUSDT", "VIVA-HYMY-V0001001"),
                      ("SOLUSDT", "VIVA-HYMY-V0001002")):
        # Owner tag separation (2026-12-29 evening): BTC is opened AS
        # VIP (OPEN extra.vip + tracked-state flag); SOL stays a plain
        # normal-lane position -- routing follows the TAG, not symbol.
        _tag = {"vip": True} if sym == "BTCUSDT" and "BTC" in vip_symbols else {}
        rows.append({"lane": "scorer", "symbol": sym, "direction": "LONG",
                     "event": "OPEN", "code": code, "ts_ms": anchor + 1000,
                     "extra": dict(_tag)})
        rows.append({"lane": "scorer", "symbol": sym, "direction": "LONG",
                     "event": "CLOSE", "code": code, "reason": "CLOSED_TP3",
                     "pnl_pct": 10.0, "ts_ms": anchor + 2000,
                     "extra": {"pnl_usd": 50.0, "hits": ["TP1"]}})
    monkeypatch.setattr(ol, "load_outcomes", lambda **kw: list(rows))

    def _pos(sym, code):
        return {"status": "OPEN", "lane": "scorer", "symbol": sym,
                "direction": "LONG", "entry": 100.0, "sl": 97.0,
                "tp1": 103.0, "tp2": 106.0, "tp3": 110.0, "hits": [],
                "vip": sym == "BTCUSDT" and "BTC" in vip_symbols,
                "opened_at_ms": anchor + 500, "chat_id": "-1001",
                "text_msg_id": 42, "code": code}

    kv_data = {
        "sm_flow:pos_index": ["VIVA-HYMY-V0001001", "VIVA-HYMY-V0001002"],
        "sm_flow:pos:VIVA-HYMY-V0001001": _pos("BTCUSDT", "VIVA-HYMY-V0001001"),
        "sm_flow:pos:VIVA-HYMY-V0001002": _pos("SOLUSDT", "VIVA-HYMY-V0001002"),
    }
    monkeypatch.setattr(kv, "get_json", lambda k, d=None: kv_data.get(k, d))


def test_vip_filtering_open_and_stats(monkeypatch):
    _seed(monkeypatch, ("BTC",))
    app, _ = _app(monkeypatch)
    c = app.test_client()
    c.post("/viva/login", data={"key": "sekret-token"})
    d = c.get("/viva/api/state").get_json()
    assert d["vip_symbols"] == ["BTC"]
    assert [x["symbol"] for x in d["open_vip"]] == ["BTCUSDT"]
    # Tag-based (2026-12-29 evening): the VIP-tagged BTC leaves the
    # regular futures list; only untagged SOL remains there.
    assert [x["symbol"] for x in d["open_futures"]] == ["SOLUSDT"]
    assert d["stats_anchor_vip"]["total"] == 1
    assert d["stats_anchor"]["vsm"]["total"] == 1
    assert [r["symbol"] for r in d["recent_vip_closed"]] == ["BTCUSDT"]


def test_vip_empty_until_owner_list(monkeypatch):
    _seed(monkeypatch, ())
    app, _ = _app(monkeypatch)
    c = app.test_client()
    c.post("/viva/login", data={"key": "sekret-token"})
    d = c.get("/viva/api/state").get_json()
    assert d["vip_symbols"] == []
    assert d["open_vip"] == []
    assert d["stats_anchor_vip"] is None
    assert d["recent_vip_closed"] == []


def test_page_round2_markers(monkeypatch):
    app, _ = _app(monkeypatch)
    c = app.test_client()
    c.post("/viva/login", data={"key": "sekret-token"})
    page = c.get("/viva/").get_data(as_text=True)
    for needle in ("VIP VSM", "اقتصاد کلان", "pos-back", "openPosition",
                   "به وقت تهران", "۱۱:۳۰ تا ۲۰:۳۰", "۱۶:۳۰ تا ۰۰:۳۰",
                   "macro-cd", "جلسه بعدی فدرال رزرو",
                   "grid-template-columns:1fr 1fr",
                   'data-go="vip"', 'data-go="macro"'):
        assert needle in page, needle
    # bottom nav must NOT carry sessions/settings anymore
    nav = page.split('id="bottomnav"', 1)[1].split("</nav>", 1)[0]
    assert 'data-go="sessions"' not in nav
    assert 'data-go="settings"' not in nav
    assert 'data-go="vip"' in nav and 'data-go="macro"' in nav
