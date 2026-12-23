"""Resource-audit guarantees (owner 2026-12-21: «هیچ نشتی نباید در منابع
وجود داشته باشه … اگر چیزی دیگر در کار است جلوش گرفته بشه»).

- /health carries a live process block (RSS + bounded thread-name inventory)
  so any extra background engine or memory leak is visible forever.
- The Ourbit kline cache is hard-bounded with expiry-first eviction.
"""
from __future__ import annotations


def test_health_process_diag_reports_threads_and_rss():
    from runtime_http import _health_core

    status, payload = _health_core()
    assert status in {"ok", "degraded"}
    proc = payload["process"]
    assert int(proc["threads"]) >= 1
    assert int(proc["uptime_s"]) >= 0
    names = proc["thread_names"]
    assert isinstance(names, list) and 1 <= len(names) <= 48
    assert len(set(names)) == len(names)  # deduplicated
    assert "rss_mb" in proc or "peak_rss_mb" in proc
    # The block must be constant-time safe on every platform: values numeric.
    for key in ("rss_mb", "peak_rss_mb"):
        if key in proc:
            assert float(proc[key]) > 0


def test_healthz_also_carries_process_block():
    from runtime_http import app

    client = app.test_client()
    resp = client.get("/healthz")
    assert resp.status_code in (200, 503)
    assert "process" in resp.get_json()


def test_ourbit_kline_cache_is_bounded():
    import data.ourbit as ob

    with ob._CACHE_LOCK:
        ob._CACHE.clear()
    for i in range(ob._CACHE_MAX_ENTRIES + 64):
        ob._cache_set(("k", i), {"x": i}, ttl=60_000)
    with ob._CACHE_LOCK:
        assert len(ob._CACHE) <= ob._CACHE_MAX_ENTRIES
        ob._CACHE.clear()


def test_ourbit_cache_evicts_expired_first():
    import time

    import data.ourbit as ob

    with ob._CACHE_LOCK:
        ob._CACHE.clear()
    # Fill with already-expired entries plus one live entry, then overflow.
    for i in range(ob._CACHE_MAX_ENTRIES):
        ob._CACHE[("old", i)] = (time.monotonic() - 1.0, {"x": i})
    ob._cache_set(("live", 1), {"keep": True}, ttl=60_000)
    with ob._CACHE_LOCK:
        assert ("live", 1) in ob._CACHE
        assert len(ob._CACHE) <= ob._CACHE_MAX_ENTRIES
        ob._CACHE.clear()
