"""Single-container Railway entry point for scanner + health-only HTTP.

The production service runs exactly one scanner thread and one minimal WSGI
health server. It intentionally serves no dashboard, signal feed, or results
panel.
"""
from __future__ import annotations

import faulthandler
import logging
import os
import threading
import time

from waitress import serve

from config import env_int
from runtime_http import app


LOGGER = logging.getLogger("viva-combined-service")

# Native chart/font/image failures and fatal signals otherwise leave an abrupt
# Railway log with no Python traceback.  This is diagnostic only; it neither
# handles nor suppresses the signal.
try:
    faulthandler.enable(all_threads=True)
except Exception:
    pass

BUILD_TAG = str(os.getenv("RAILWAY_GIT_COMMIT_SHA")
                or os.getenv("COMMIT_SHA") or "local")[:12]

# Import the scanner lazily inside its supervised thread. A deep optional chart
# import must never prevent the web/health process from starting and explaining
# the fault in Railway logs.
scanner_main = None
smart_money_runtime = None


def _load_scanner():
    from main import main as loaded_scanner
    return loaded_scanner


def _run_scanner() -> None:
    """Supervised scanner loop.

    Round-12 incident: one startup exception (a blocked schema migration) killed
    the process on every boot — the dashboard stayed up, so the outage was
    invisible except as silence. The scanner now restarts itself with backoff;
    only a scanner that keeps dying within seconds is allowed to take the
    container down for Railway to rebuild.
    """
    failures = 0
    global scanner_main
    while True:
        # Elapsed-runtime decisions must use a monotonic clock.  Besides being
        # immune to wall-clock jumps, this keeps logging's internal time.time()
        # calls from perturbing deterministic supervision tests.
        started = time.monotonic()
        try:
            if scanner_main is None:
                scanner_main = _load_scanner()
                LOGGER.info("Scanner module loaded")
            scanner_main()
            return
        except BaseException:
            LOGGER.exception("Scanner loop terminated unexpectedly")
            ran_for = time.monotonic() - started
            if ran_for >= 60:
                # main() already created long-lived monitor/listener workers.
                # Calling it again in this process would orphan those workers
                # and duplicate polling, alerts and memory.  A fresh Railway
                # process is the only safe recovery after a runtime failure.
                LOGGER.error(
                    "Scanner stopped after %.1fs — exiting for a clean container restart.",
                    ran_for,
                )
                os._exit(1)
            failures += 1
            if failures >= 5:
                LOGGER.error("Scanner failed %d times in a row right after start — "
                             "restarting the container.", failures)
                os._exit(1)
            delay = min(60, 5 * failures)
            LOGGER.warning("Restarting the scanner thread in %ds (failure %d).", delay, failures)
            time.sleep(delay)


def _start_smart_money_isolated():
    """Start the opt-in public radar without entering the scanner lifecycle."""
    try:
        from smart_money.config import SmartMoneyConfig

        config = SmartMoneyConfig.from_env()
        if not config.enabled:
            app.config["SMART_MONEY_STARTUP_STATUS"] = {
                "enabled": False, "running": False, "phase": "DISABLED"}
            return None
        protected_channels = [
            os.getenv(name, "") for name in (
                "CHAT_ID", "CHAT_ID_SIGNALS", "CHAT_ID_APPROACHING",
                "CHAT_ID_RESULTS", "CHAT_ID_VIVA_SIGNALS", "CHAT_ID_TF_15M_1H",
                "CHAT_ID_SWING_SHORT", "CHAT_ID_TF_2H_4H", "CHAT_ID_SWING_MID",
                "CHAT_ID_TF_1D", "CHAT_ID_SWING_LONG", "CHAT_ID_SPOT",
            )
        ]
        journal_raw = os.getenv("VIVA_SEND_JOURNAL")
        journal_explicitly_disabled = bool(
            journal_raw is not None
            and str(journal_raw).strip().lower() in {
                "0", "false", "off", "no", "disabled"})
        if journal_explicitly_disabled:
            # Validate the effective policy, not just the environment text: the
            # retired channel must be off for global, Spot, and unknown legacy
            # families before Radar can become its sole publisher.
            from bot.delivery_policy import journal_enabled
            journal_explicitly_disabled = all(
                not journal_enabled(subject) for subject in (
                    None,
                    {"source": "SPOTBREAK", "metadata": {"engine": "SPOT"}},
                    {"source": "LEGACY_UNKNOWN"},
                ))
        legacy_destination = os.getenv("CHAT_ID_VIVA_SIGNALS", "").strip()
        # The legacy publisher's destination is deliberately cleared when its
        # journal is retired.  In that state the independently configured Radar
        # destination is the activation candidate; DedicatedTelegramPublisher
        # still proves exact title, channel identity and post permission before
        # discovery or publication workers can start.
        activation_destination = legacy_destination
        if (not activation_destination and journal_explicitly_disabled
                and config.allow_viva_mon_signals_destination):
            activation_destination = config.telegram_chat_id
        errors = config.activation_errors(
            existing_channel_ids=protected_channels,
            viva_mon_signals_chat_id=activation_destination,
            legacy_journal_explicitly_disabled=journal_explicitly_disabled,
            viva_bot_token=os.getenv("TELEGRAM_TOKEN", ""),
        )
        if errors:
            app.config["SMART_MONEY_STARTUP_STATUS"] = {
                "enabled": True, "running": False,
                "phase": "ACTIVATION_BLOCKED"}
            LOGGER.error("Smart Money Radar activation blocked: %s", "; ".join(errors))
            return None
        from smart_money.runtime import SmartMoneyRuntime
        runtime = SmartMoneyRuntime(config)
        runtime.start()
        app.config["SMART_MONEY_STARTUP_STATUS"] = {
            "enabled": True, "running": True, "phase": "STARTING"}
        LOGGER.info(
            "Smart Money Radar started in isolated mode; telegram=%s registry=%d live_cap=%d",
            config.telegram_enabled, len(config.wallets), config.live_wallet_limit)
        return runtime
    except Exception:
        # Optional radar startup can never prevent VIVA scanner/health startup.
        app.config["SMART_MONEY_STARTUP_STATUS"] = {
            "enabled": True, "running": False, "phase": "STARTUP_FAILED"}
        LOGGER.exception("Smart Money Radar startup failed in isolation")
        return None


def main() -> None:
    global smart_money_runtime
    smart_money_runtime = _start_smart_money_isolated()
    if smart_money_runtime is not None:
        app.config["SMART_MONEY_RUNTIME"] = smart_money_runtime
    scanner = threading.Thread(
        target=_run_scanner,
        name="viva-scanner",
        daemon=True,
    )
    scanner.start()
    app.config["VIVA_SCANNER_THREAD"] = scanner
    # Invalid/redacted numeric values must never take down the web process.
    port_default = env_int("DASHBOARD_PORT", 8080, minimum=1, maximum=65535)
    port = env_int("PORT", port_default, minimum=1, maximum=65535)
    threads = env_int("WEB_THREADS", 6, minimum=1, maximum=64)
    print(
        f"🌐 Viva scanner health service listening on 0.0.0.0:{port} "
        f"• scanner thread={scanner.name} • web threads={threads} "
        f"• build={BUILD_TAG}"
    )
    serve(app, host="0.0.0.0", port=port, threads=threads)


if __name__ == "__main__":
    main()
