"""Minimal production HTTP surface for Railway health checks.

The scanner is a Telegram/runtime service, not a public results website.  This
module deliberately exposes only liveness and bounded scheduler diagnostics.
There is no root page, strategy table, signal feed, or results API.
"""
from __future__ import annotations

import os
import time

from flask import Flask, jsonify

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


def _safe_minutes(name: str, default: int = 15) -> int:
    try:
        return max(1, int(str(os.getenv(name, default) or default).strip()))
    except (TypeError, ValueError):
        return default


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
    }


@app.route("/healthz")
def healthz():
    """Railway probe: liveness and non-secret release controls only."""
    status, payload = _health_core()
    return jsonify(payload), (200 if status == "ok" else 503)


@app.route("/health")
def health():
    """Bounded scheduler diagnostics; never expose trading results or signals."""
    status, payload = _health_core()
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
    payload["diag"] = diag
    return jsonify(payload), (200 if status == "ok" else 503)


if __name__ == "__main__":
    port = _safe_minutes("PORT", _safe_minutes("DASHBOARD_PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
