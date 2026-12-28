"""VIVA webapp upgrade 2026-12-27 (owner): PWA install shell (manifest,
service worker, brand icons), logout, and live-price enrichment on the
state cards.  All asset routes are static-only — no data, and the service
worker never caches API responses."""
from __future__ import annotations

import json

import pytest

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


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
    installed = viva_live.install_viva_live(app)
    return app, installed


def test_pwa_assets_registered_and_served(monkeypatch):
    app, installed = _app(monkeypatch)
    assert installed is True
    c = app.test_client()

    mf = c.get("/viva/manifest.webmanifest")
    assert mf.status_code == 200
    assert "application/manifest+json" in mf.headers["Content-Type"]
    data = json.loads(mf.get_data(as_text=True))
    assert data["start_url"] == "/viva/"
    assert data["scope"] == "/viva/"
    assert data["display"] == "standalone"
    assert "VIVA-MON" in data["name"]
    sizes = {i["sizes"] for i in data["icons"]}
    assert sizes == {"192x192", "512x512"}

    sw = c.get("/viva/sw.js")
    assert sw.status_code == 200
    assert "javascript" in sw.headers["Content-Type"]
    assert sw.headers.get("Service-Worker-Allowed") == "/viva/"
    body = sw.get_data(as_text=True)
    assert "viva-static-v1" in body
    # API/page traffic must never be served from cache: the worker only
    # intercepts the static asset list.
    assert "/viva/api/state" not in body

    for path in ("/viva/logo.png", "/viva/icon-192.png", "/viva/icon-512.png",
                 "/viva/apple-touch-icon.png", "/viva/favicon.png"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert r.get_data()[:8] == PNG_MAGIC, path


def test_pwa_assets_absent_when_disabled(monkeypatch):
    app, installed = _app(monkeypatch, enabled=False)
    assert installed is False
    c = app.test_client()
    assert c.get("/viva/manifest.webmanifest").status_code == 404
    assert c.get("/viva/sw.js").status_code == 404
    assert c.get("/viva/logo.png").status_code == 404


def test_page_has_brand_bottomnav_and_views(monkeypatch):
    app, _ = _app(monkeypatch)
    c = app.test_client()
    c.post("/viva/login", data={"key": "sekret-token"})
    page = c.get("/viva/").get_data(as_text=True)
    for needle in ("VIVA-MON", "VAHID LESANI", "bottomnav", "manifest.webmanifest",
                   "فیوچرز VSM", "اسپات VSMS", "سشن‌ها", "تنظیمات",
                   "بیوگرافی سازنده", "serviceWorker", "نصب اپلیکیشن"):
        assert needle in page, needle


def test_logout_clears_cookie(monkeypatch):
    app, _ = _app(monkeypatch)
    c = app.test_client()
    login = c.post("/viva/login", data={"key": "sekret-token"})
    assert "viva_key" in (login.headers.get("Set-Cookie") or "")
    out = c.post("/viva/logout")
    assert out.status_code == 303
    assert "/viva" in out.headers.get("Location", "")
    cookie = out.headers.get("Set-Cookie") or ""
    assert "viva_key=" in cookie and ("Expires=Thu, 01 Jan 1970" in cookie
                                      or "Max-Age=0" in cookie or "viva_key=;" in cookie)


def _seed_open(monkeypatch, symbol="BTCUSDT", entry=100.0, direction="LONG"):
    import database.bot_kv as kv
    import smart_money.outcome_log as ol

    monkeypatch.setattr(ol, "load_outcomes", lambda **kw: [])
    base = symbol[:-4] if symbol.endswith("USDT") else symbol
    state = {"status": "OPEN", "lane": "scorer", "symbol": symbol,
             "direction": direction, "entry": entry, "sl": entry * 0.97,
             "tp1": entry * 1.03, "tp2": entry * 1.06, "tp3": entry * 1.10,
             "hits": [], "opened_at_ms": 1_700_000_000_000,
             "chat_id": "-1001", "text_msg_id": 42}
    kv_data = {"sm_flow:pos_index": ["VIVA-HYMY-V0000042"],
               f"sm_flow:pos:VIVA-HYMY-V0000042": state}
    monkeypatch.setattr(kv, "get_json", lambda k, d=None: kv_data.get(k, d))
    return base


def test_state_live_price_enrichment_and_optout(monkeypatch):
    import smart_money.card_text as ct

    calls = []

    def fake_price(sym, **kw):
        calls.append(sym)
        return 110.0

    monkeypatch.setattr(ct, "fetch_live_price", fake_price)
    _seed_open(monkeypatch)
    app, _ = _app(monkeypatch)
    c = app.test_client()
    c.post("/viva/login", data={"key": "sekret-token"})

    d = c.get("/viva/api/state").get_json()
    card = d["open_futures"][0]
    assert card["price"] == 110.0
    assert card["move_pct"] == 10.0          # LONG, +10% from entry
    assert calls == ["BTCUSDT"]
    # second build inside the cache window: no new venue fetch
    c.get("/viva/api/state")
    assert calls == ["BTCUSDT"]

    d0 = c.get("/viva/api/state?price=0").get_json()
    card0 = d0["open_futures"][0]
    assert card0["price"] == 0.0 and card0["move_pct"] is None


def test_state_live_price_short_move(monkeypatch):
    import smart_money.card_text as ct

    monkeypatch.setattr(ct, "fetch_live_price", lambda s, **kw: 95.0)
    _seed_open(monkeypatch, symbol="ETHUSDT", entry=100.0, direction="SHORT")
    app, _ = _app(monkeypatch)
    c = app.test_client()
    c.post("/viva/login", data={"key": "sekret-token"})
    d = c.get("/viva/api/state").get_json()
    card = d["open_futures"][0]
    assert card["price"] == 95.0
    assert card["move_pct"] == 5.0           # SHORT favourable when down
