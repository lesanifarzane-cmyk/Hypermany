"""Minimal production HTTP surface for Railway health checks.

The scanner is a Telegram/runtime service, not a public results website.  This
module deliberately exposes only liveness and bounded scheduler diagnostics.
There is no root page, strategy table, signal feed, or results API.
"""
from __future__ import annotations

import os
import threading
import time

from flask import Flask, jsonify, make_response

from config import CONFIRMED_POSITION_CAP, get_settings


SETTINGS = get_settings()
app = Flask(__name__)

# Public deploy fingerprint. Railway injects RAILWAY_GIT_COMMIT_SHA.
_BOOT_SHA = ((os.getenv("RAILWAY_GIT_COMMIT_SHA")
              or os.getenv("COMMIT_SHA") or "")[:12])
if not _BOOT_SHA:
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "BUILD_INFO"), encoding="utf-8") as build_file:
            _BOOT_SHA = build_file.read().strip()[:12] or "unknown"
    except Exception:
        _BOOT_SHA = "unknown"
_BOOT_AT = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
_BOOT_EPOCH = time.time()


def _process_diag() -> dict:
    """Constant-time process telemetry (owner 2026-12-21 RAM audit).

    Railway's only rising metric was RAM; this block makes the answer visible
    from /health forever: current/peak RSS plus the LIVE thread-name inventory
    (bounded), so any extra engine or leak shows up as a name or a growth line.
    """
    proc: dict = {
        "uptime_s": int(time.time() - _BOOT_EPOCH),
        "threads": int(threading.active_count()),
        "thread_names": sorted({str(th.name or "?")
                                for th in threading.enumerate()})[:48],
    }
    try:
        with open("/proc/self/status", encoding="utf-8") as status_file:
            for line in status_file:
                if line.startswith("VmRSS:"):
                    proc["rss_mb"] = round(int(line.split()[1]) / 1024.0, 1)
                elif line.startswith("VmHWM:"):
                    proc["peak_rss_mb"] = round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        try:
            import resource
            proc["peak_rss_mb"] = round(
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
        except Exception:
            pass
    return proc

# ``/health`` is public only for bounded release diagnostics.  Without a
# cache, an internet scanner could turn every GET into one PostgreSQL probe and
# two KV reads.  The lightweight Railway liveness path remains uncached and
# constant-time; deep diagnostics are sampled at most once per minute no matter
# how many requests reach the public domain.
_DIAG_CACHE_LOCK = threading.RLock()
_DIAG_CACHE = {"at": 0.0, "value": None, "refreshes": 0, "hits": 0}


def _safe_minutes(name: str, default: int = 15) -> int:
    try:
        return max(1, int(str(os.getenv(name, default) or default).strip()))
    except (TypeError, ValueError):
        return default


def _diag_cache_seconds() -> int:
    try:
        return max(15, min(300, int(str(os.getenv(
            "HEALTH_DIAG_CACHE_SECONDS", "60") or "60").strip())))
    except (TypeError, ValueError):
        return 60


def _health_core() -> tuple[str, dict]:
    """Constant-time process liveness with no DB, venue, or result-table I/O."""
    scanner = app.config.get("VIVA_SCANNER_THREAD")
    scanner_alive = scanner.is_alive() if scanner is not None else None
    status = "ok" if scanner_alive is not False else "degraded"
    return status, {
        "status": status,
        "version": SETTINGS.version,
        "confirmed_only": True,
        "scanner_alive": scanner_alive,
        "boot_sha": _BOOT_SHA,
        "boot_at": _BOOT_AT,
        "runtime_controls": {
            "tier_deep_minutes": _safe_minutes("TIER_DEEP_MINUTES"),
            "tier_spot_deep_minutes": _safe_minutes("TIER_SPOT_DEEP_MINUTES"),
        },
        # Public proof of the two different capacities: three WATCH journeys
        # may unfold, but at most two confirmed pre-TP1 positions can survive
        # the repository boundary. A stale env value of three is clamped.
        "execution_contract": {
            "preconfirm_chains_per_symbol_setup_tf": int(
                getattr(SETTINGS, "preconfirm_chains_per_symbol_setup_tf", 3)),
            "confirmed_positions_per_symbol_trigger_setup": CONFIRMED_POSITION_CAP,
            "effective_global_confirmed_position_cap": min(
                _safe_minutes("VIVA_MAX_CONCURRENT_POSITIONS",
                              CONFIRMED_POSITION_CAP),
                CONFIRMED_POSITION_CAP),
        },
        # Owner 2026-12-21: RAM is the only rising Railway metric — keep the
        # live thread inventory and RSS on /health so nothing extra can run
        # unnoticed and no leak can grow silently.
        "process": _process_diag(),
    }


@app.route("/healthz")
def healthz():
    """Railway probe: liveness and non-secret release controls only."""
    status, payload = _health_core()
    return jsonify(payload), (200 if status == "ok" else 503)


def _fresh_diagnostics() -> dict:
    """One bounded deep sample; callers must go through the TTL cache below."""
    diag: dict = {}
    try:
        from runtime_cost_guard import snapshot as _cost_guard_snapshot
        diag["runtime_cost_guard"] = _cost_guard_snapshot()
    except Exception as exc:
        diag["runtime_cost_guard"] = {"status": "unknown", "error": str(exc)[:80]}
    try:
        from database.candidate_store import _connection, _use_pg

        durable = bool(_use_pg())
        with _connection() as connection:
            probe = connection.execute("SELECT 1 AS ok").fetchone()
        diag["database"] = {
            "status": "ok" if probe is not None else "error",
            "durable": durable,
        }
    except Exception:
        # Public diagnostics expose only the bounded verdict, never a URL,
        # credential, driver message, host, or query result.
        diag["database"] = {"status": "error", "durable": False}
    try:
        radar = app.config.get("SMART_MONEY_RUNTIME")
        if radar is None:
            diag["smart_money_radar"] = dict(
                app.config.get("SMART_MONEY_STARTUP_STATUS") or {
                    "enabled": False, "running": False, "phase": "DISABLED"})
        else:
            state = radar.snapshot()
            diag["smart_money_radar"] = {
                "enabled": bool(state.get("enabled")),
                "running": bool(state.get("running")),
                "lease_owner": bool(state.get("lease_owner")),
                "phase": state.get("phase"),
                "registry_count": int(state.get("registry_count") or 0),
                "qualified_registry_count": int(
                    state.get("qualified_registry_count") or 0),
                "tier_a_count": int(state.get("tier_a_count") or 0),
                "tier_b_count": int(state.get("tier_b_count") or 0),
                "diamond_count": int(state.get("diamond_count") or 0),
                "gold_count": int(state.get("gold_count") or 0),
                "silver_count": int(state.get("silver_count") or 0),
                "live_wallet_count": len(state.get("live_wallets") or []),
                "telegram_enabled": bool(state.get("telegram_enabled")),
                "publication_paused": bool(state.get("publication_paused")),
                "telegram_destination_verified": bool(
                    state.get("telegram_destination_verified")),
                "telegram_publication_ready": bool(
                    state.get("telegram_publication_ready")),
                "publication_canary_started_ms": int(
                    state.get("publication_canary_started_ms") or 0),
                "queue_depth": int(state.get("queue_depth") or 0),
                "dropped_to_recovery": int(state.get("dropped_to_recovery") or 0),
                "last_reconcile_ms": int(state.get("last_reconcile_ms") or 0),
                "last_registry_poll_ms": int(
                    state.get("last_registry_poll_ms") or 0),
                "last_discovery_ms": int(state.get("last_discovery_ms") or 0),
                "counters": dict(state.get("counters") or {}),
            }
    except Exception:
        diag["smart_money_radar"] = {
            "enabled": True, "running": False, "phase": "STATUS_ERROR"}
    try:
        from database.bot_kv import get_json

        heartbeat = get_json("scanner_heartbeat", {}) or {}
        scan_stats = heartbeat.get("scan_stats") or {}
        monitor_stats = heartbeat.get("monitor_stats") or {}
        spot_stats = heartbeat.get("spot_stats") or {}
        diag["scheduler"] = {
            "when": heartbeat.get("when"),
            "stage": heartbeat.get("stage"),
            "scans": heartbeat.get("scans"),
            "monitors": heartbeat.get("monitors"),
            "spot_runs": heartbeat.get("spot_runs"),
            "last_scan": heartbeat.get("last_scan"),
            "last_monitor": heartbeat.get("last_monitor"),
            "last_spot": heartbeat.get("last_spot"),
            "discovery_running": heartbeat.get("discovery_running"),
            "spot_running": heartbeat.get("spot_running"),
            "scan_errors": scan_stats.get("errors"),
            "monitor_errors": monitor_stats.get("errors"),
            "spot_errors": spot_stats.get("errors"),
        }
        spot_lane = get_json("spot_lane_status", {}) or {}
        lane_stats = spot_lane.get("stats") or {}
        diag["spot_lane"] = {
            "at": spot_lane.get("at"),
            "reason": spot_lane.get("reason"),
            "errors": lane_stats.get("errors"),
        }
    except Exception as exc:
        # Diagnostics are fail-open. Railway liveness depends only on the core.
        diag["scheduler"] = {"error": str(exc)[:120]}
    return diag


def _cached_diagnostics() -> tuple[dict, bool]:
    now = time.monotonic()
    with _DIAG_CACHE_LOCK:
        cached = _DIAG_CACHE.get("value")
        if cached is not None and now - float(_DIAG_CACHE.get("at") or 0) \
                < _diag_cache_seconds():
            _DIAG_CACHE["hits"] = int(_DIAG_CACHE.get("hits") or 0) + 1
            return dict(cached), True
        fresh = _fresh_diagnostics()
        _DIAG_CACHE.update({
            "at": now,
            "value": dict(fresh),
            "refreshes": int(_DIAG_CACHE.get("refreshes") or 0) + 1,
        })
        return fresh, False


@app.route("/health")
def health():
    """Bounded scheduler diagnostics; never expose trading results or signals."""
    status, payload = _health_core()
    diag, cache_hit = _cached_diagnostics()
    payload["diag"] = diag
    payload["http_cost_guard"] = {
        "deep_diag_cache_seconds": _diag_cache_seconds(),
        "deep_diag_cache_hit": cache_hit,
        "deep_diag_refreshes": int(_DIAG_CACHE.get("refreshes") or 0),
    }
    response = make_response(jsonify(payload), 200 if status == "ok" else 503)
    response.headers["Cache-Control"] = "public, max-age=15, stale-if-error=60"
    response.headers["X-Viva-Health-Cache"] = "HIT" if cache_hit else "MISS"
    return response


# Owner 2026-12-27: optional VIVA live dashboard.  Same process/service
# (zero marginal Railway cost), registered ONLY when VIVA_WEB_ENABLED=1
# and VIVA_WEB_TOKEN is set; any wiring failure must never affect /health.
try:
    from viva_live import install_viva_live

    install_viva_live(app)
except Exception:
    pass

if __name__ == "__main__":
    port = _safe_minutes("PORT", _safe_minutes("DASHBOARD_PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
