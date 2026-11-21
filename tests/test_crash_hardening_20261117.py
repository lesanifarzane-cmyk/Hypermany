"""Crash-only guards added after the 2026-11-17 Railway incident.

These tests intentionally avoid chart/geometry policy.  They freeze process
liveness, bounded memory receipts and idempotent background workers.
"""
from __future__ import annotations

import importlib
import threading

import pytest


def test_redacted_integer_env_falls_back_without_echo(monkeypatch, caplog):
    from config import env_int

    monkeypatch.setenv("FREE_ANALYSIS_LIMIT", "*****")
    with caplog.at_level("ERROR"):
        assert env_int("FREE_ANALYSIS_LIMIT", 3, minimum=0, maximum=100) == 3
    assert "FREE_ANALYSIS_LIMIT" in caplog.text
    assert "*****" not in caplog.text


def test_membership_import_survives_redacted_limit(monkeypatch):
    from bot import membership

    monkeypatch.setenv("FREE_ANALYSIS_LIMIT", "*****")
    reloaded = importlib.reload(membership)
    assert reloaded.FREE_ANALYSIS_LIMIT == 3
    monkeypatch.delenv("FREE_ANALYSIS_LIMIT", raising=False)
    importlib.reload(membership)


def test_configured_scan_limits_use_safe_parser():
    source = open("main.py", encoding="utf-8").read()
    assert 'env_int("VIVA_WATCH_PER_SCAN"' in source
    assert 'env_int("SPOT_SYMBOL_LIMIT"' in source
    assert 'int(os.getenv("VIVA_WATCH_PER_SCAN"' not in source
    assert 'int(os.getenv("SPOT_SYMBOL_LIMIT"' not in source


def test_long_running_scanner_failure_requests_clean_process_restart(monkeypatch):
    import combined_service

    calls = {"scanner": 0, "exit": [], "sleep": []}

    def broken_runtime():
        calls["scanner"] += 1
        raise RuntimeError("runtime worker failed")

    ticks = iter((100.0, 161.0))
    monkeypatch.setattr(combined_service, "scanner_main", broken_runtime)
    monkeypatch.setattr(combined_service.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(
        combined_service.time, "sleep", lambda seconds: calls["sleep"].append(seconds)
    )

    def clean_exit(code):
        calls["exit"].append(code)
        raise SystemExit(code)

    monkeypatch.setattr(combined_service.os, "_exit", clean_exit)
    with pytest.raises(SystemExit):
        combined_service._run_scanner()

    assert calls == {"scanner": 1, "exit": [1], "sleep": []}


def test_main_background_worker_is_singleton_per_process():
    import main

    name = "test-crash-hardening-singleton"
    release = threading.Event()
    started = threading.Event()

    def worker():
        started.set()
        release.wait(2)

    with main._BACKGROUND_THREADS_LOCK:
        main._BACKGROUND_THREADS.pop(name, None)
    first = main._start_background_once(name, worker)
    assert started.wait(1)
    second = main._start_background_once(name, worker)
    assert second is first
    release.set()
    first.join(2)
    with main._BACKGROUND_THREADS_LOCK:
        main._BACKGROUND_THREADS.pop(name, None)


def test_telegram_listener_is_singleton_per_process(monkeypatch):
    from bot import commands

    release = threading.Event()
    started = threading.Event()
    menu_calls = []

    def listener():
        started.set()
        release.wait(2)

    monkeypatch.setattr(commands, "command_listener", listener)
    monkeypatch.setattr(commands, "register_bot_menu", lambda: menu_calls.append(1))
    commands._COMMAND_LISTENER_THREAD = None

    first = commands.start_command_listener()
    assert started.wait(1)
    second = commands.start_command_listener()
    assert second is first
    assert menu_calls == [1]
    release.set()
    first.join(2)
    commands._COMMAND_LISTENER_THREAD = None


def test_chart_dpi_is_hard_capped_below_the_measured_oom_peak(monkeypatch):
    from analysis.render_contract import chart_render_dpi

    monkeypatch.setenv("CHART_DPI", "240")
    assert chart_render_dpi("CHART_DPI") == 144
    monkeypatch.setenv("CHART_DPI", "120")
    assert chart_render_dpi("CHART_DPI") == 120
    monkeypatch.setenv("CHART_DPI", "*****")
    assert chart_render_dpi("CHART_DPI") == 144

    setup_source = open("bot/messages_v7.py", encoding="utf-8").read()
    spot_source = open("tools/render_spot_cryptocove.py", encoding="utf-8").read()
    assert 'dpi=chart_render_dpi("CHART_DPI")' in setup_source
    assert 'dpi=chart_render_dpi("SPOT_CHART_DPI")' in spot_source
    assert "figsize=(16, 9), dpi=240" not in spot_source


def test_combined_service_keeps_scanner_import_lazy_and_enables_fatal_diagnostics():
    source = open("combined_service.py", encoding="utf-8").read()
    assert "scanner_main = None" in source
    assert "def _load_scanner():" in source
    assert "faulthandler.enable(all_threads=True)" in source
    assert "from main import main as scanner_main" not in source


def test_telegram_photo_receipts_are_bounded(monkeypatch):
    from bot import messages_v7

    monkeypatch.setattr(messages_v7, "_LAST_PHOTO_FILE_MAX", 3)
    messages_v7._LAST_PHOTO_FILE.clear()
    for message_id in range(1, 6):
        messages_v7._remember_photo_file(message_id, f"file-{message_id}")
    assert list(messages_v7._LAST_PHOTO_FILE) == [3, 4, 5]
    messages_v7._LAST_PHOTO_FILE.clear()
