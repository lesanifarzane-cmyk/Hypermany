"""Local cost-control defaults; these tests make no external calls or writes."""
from __future__ import annotations

import inspect


def test_spot_default_off_returns_before_scan_db_or_network_work(monkeypatch):
    import main
    import analysis.line_watch as line_watch
    from database import bot_kv

    monkeypatch.delenv("SPOT_ENGINE_ENABLED", raising=False)
    assert main._spot_enabled() is False

    def unexpected(*_args, **_kwargs):
        raise AssertionError("disabled Spot lane must not perform work")

    monkeypatch.setattr(main, "_spot_status_write", unexpected)
    monkeypatch.setattr(line_watch, "_ticker_prices", unexpected)
    monkeypatch.setattr(bot_kv, "get_json", unexpected)
    monkeypatch.setattr(bot_kv, "set_json", unexpected)
    monkeypatch.setattr(bot_kv, "mutate_json", unexpected)
    assert main.run_spot_scan() == {
        "symbols": 0, "found": 0, "published": 0,
        "alerts": 0, "errors": 0, "disabled": 1,
    }
    assert main._spot_urgent_recheck() == 0
    assert line_watch.run_once(force=True) == 0


def test_scheduler_skips_spot_thread_until_opted_in():
    import main

    assert "if now >= next_spot and _spot_enabled():" in inspect.getsource(main.main)


def test_spot_can_be_explicitly_reenabled_without_changing_daily_grid(monkeypatch):
    import main
    from analysis.spot_engine import SPOT_TRIGGERS, spot_fetch_limits

    monkeypatch.setenv("SPOT_ENGINE_ENABLED", "1")
    assert main._spot_enabled() is True
    assert SPOT_TRIGGERS == ("4h", "1d", "3d", "1w")
    assert spot_fetch_limits()["1d"] == 800
