"""The public Railway domain cannot amplify deep DB/KV diagnostics."""
from __future__ import annotations


def test_health_diagnostics_are_sampled_once_per_ttl(monkeypatch):
    import runtime_http as service

    calls = {"n": 0}

    def sample():
        calls["n"] += 1
        return {
            "database": {"status": "ok", "durable": True},
            "runtime_cost_guard": {"status": "ok"},
            "scheduler": {"stage": "loop"},
        }

    monkeypatch.setattr(service, "_fresh_diagnostics", sample)
    monkeypatch.setattr(service, "_diag_cache_seconds", lambda: 60)
    with service._DIAG_CACHE_LOCK:
        service._DIAG_CACHE.update({
            "at": 0.0, "value": None, "refreshes": 0, "hits": 0,
        })

    client = service.app.test_client()
    first = client.get("/health")
    second = client.get("/health")
    third = client.get("/health")
    assert calls["n"] == 1
    assert first.headers["X-Viva-Health-Cache"] == "MISS"
    assert second.headers["X-Viva-Health-Cache"] == "HIT"
    assert third.headers["X-Viva-Health-Cache"] == "HIT"
    assert "max-age=15" in first.headers["Cache-Control"]
    assert third.get_json()["http_cost_guard"]["deep_diag_refreshes"] == 1


def test_railway_liveness_never_touches_deep_diagnostics(monkeypatch):
    import runtime_http as service

    monkeypatch.setattr(
        service, "_fresh_diagnostics",
        lambda: (_ for _ in ()).throw(AssertionError("healthz must stay O(1)")),
    )
    response = service.app.test_client().get("/healthz")
    assert response.status_code in {200, 503}
    assert "diag" not in response.get_json()


def test_public_surface_has_no_results_or_signal_feed():
    import runtime_http as service

    rules = {rule.rule for rule in service.app.url_map.iter_rules()}
    assert rules <= {"/static/<path:filename>", "/health", "/healthz"}
    client = service.app.test_client()
    for path in ("/", "/api/signals", "/api/results", "/app"):
        assert client.get(path).status_code == 404
