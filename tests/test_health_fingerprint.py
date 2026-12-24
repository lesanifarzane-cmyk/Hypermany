"""r27b: /health must expose the boot fingerprint (boot_sha/boot_at) so every
Railway deploy is verifiable from the public surface — «تأیید هر دیپلوی»."""
from __future__ import annotations

import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_health_carries_boot_fingerprint(monkeypatch):
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "f895da7deadbeef1234")
    monkeypatch.setenv("TIER_DEEP_MINUTES", "15")
    monkeypatch.setenv("TIER_SPOT_DEEP_MINUTES", "15")
    import runtime_http as dash
    dash = importlib.reload(dash)          # env is read once at module boot
    client = dash.app.test_client()
    r = client.get("/health")
    assert r.status_code == 200
    body = r.get_json()
    assert body["boot_sha"].startswith("f895da7")
    assert body["boot_at"] and "T" in body["boot_at"]
    # legacy keys intact (Railway healthcheck + old clients)
    assert body["status"] == "ok" and body["confirmed_only"] is True
    assert "version" in body and "scanner_alive" in body
    assert body["runtime_controls"] == {
        "tier_deep_minutes": 15,
        "tier_spot_deep_minutes": 15,
    }
    assert body["diag"]["database"] == {
        "status": "ok",
        "durable": False,  # local tests use SQLite; production must be Postgres
    }

    # Railway probes the constant-time endpoint; diagnostics stay on /health.
    light = client.get("/healthz")
    assert light.status_code == 200
    light_body = light.get_json()
    assert light_body["boot_sha"] == body["boot_sha"]
    assert light_body["runtime_controls"] == body["runtime_controls"]
    assert "diag" not in light_body


def test_unrequested_results_dashboard_and_apis_are_not_served():
    import runtime_http as service

    client = service.app.test_client()
    for path in ("/", "/api/summary", "/api/signals", "/api/strategies",
                 "/api/backtest", "/app", "/app/api/state"):
        assert client.get(path).status_code == 404, path


def test_boot_sha_falls_back_without_env(monkeypatch):
    monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA", raising=False)
    monkeypatch.delenv("COMMIT_SHA", raising=False)
    import runtime_http as dash
    dash = importlib.reload(dash)
    assert isinstance(dash._BOOT_SHA, str) and len(dash._BOOT_SHA) >= 7
