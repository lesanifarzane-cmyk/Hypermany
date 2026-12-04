"""Historical R99q28 session helpers plus their production retirement.

The helper module remains backward-compatible for diagnostics. Futures
publication no longer consults its scan window or licence book: the atomic
five-per-setup hourly cadence supersedes both, while Spot stays untouched.
"""
import os
import sys
from datetime import datetime, timezone

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis import trading_sessions as ts  # noqa: E402


def _at(h, m=0):
    return datetime(2026, 10, 19, h, m, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("VIVA_SESSION_LICENCES", "VIVA_SESSION_SCAN_GATE",
              "VIVA_SESSION_PREROLL_MIN", "VIVA_SESSION_TOKYO_LICENCE",
              "VIVA_SESSION_LONDON_LICENCE", "VIVA_SESSION_NEWYORK_LICENCE"):
        monkeypatch.delenv(k, raising=False)
    yield


def test_the_three_sessions_exist_with_his_counts():
    assert ts.session_licence_cap("TOKYO") == 10
    assert ts.session_licence_cap("LONDON") == 15
    assert ts.session_licence_cap("NEWYORK") == 15


def test_session_counts_are_env_tunable(monkeypatch):
    monkeypatch.setenv("VIVA_SESSION_TOKYO_LICENCE", "4")
    assert ts.session_licence_cap("TOKYO") == 4


def test_the_pre_roll_opens_discovery_early():
    # Tokyo is 00:00–09:00; the 15-minute pre-roll opens at 23:45
    assert ts.in_scan_window(_at(23, 50)) is True
    assert ts.current_session(_at(23, 50)) == "TOKYO"
    assert ts.in_scan_window(_at(23, 30)) is False


def test_between_sessions_discovery_is_paused_but_not_the_monitor():
    """21:30–23:45 UTC has no session: discovery pauses. The monitor loop is a
    different function and is deliberately not gated here."""
    assert ts.in_scan_window(_at(22)) is False
    assert ts.current_session(_at(22)) is None


def test_the_newest_session_wins_the_overlap():
    # 13:00 UTC: London (07–16) AND New York (12–21) are both open
    assert ts.current_session(_at(13)) == "NEWYORK"
    # 08:00: Tokyo (00–09) and London (07–16) overlap → London
    assert ts.current_session(_at(8)) == "LONDON"


def test_the_scan_gate_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("VIVA_SESSION_SCAN_GATE", "0")
    assert ts.in_scan_window(_at(22)) is True


def test_licences_stop_at_the_cap_and_the_count_is_per_setup(monkeypatch):
    store = {}

    class _KV:
        def get_json(self, k, d=None):
            return store.get(k, d)

        def set_json(self, k, v):
            store[k] = v

    monkeypatch.setattr(ts, "_kv", lambda: _KV())
    now = _at(3)                                   # Tokyo
    for i in range(10):
        assert ts.session_licence_ok("TLBREAK", now) is True
        ts.session_licence_incr("TLBREAK", now)
    assert ts.session_licence_ok("TLBREAK", now) is False
    # another setup has its own book
    assert ts.session_licence_ok("PINVAL", now) is True


def test_disabling_the_rule_restores_the_old_behaviour(monkeypatch):
    monkeypatch.setenv("VIVA_SESSION_LICENCES", "0")
    assert ts.session_licence_ok("TLBREAK", _at(22)) is True


def test_a_kv_failure_never_silences_the_bot(monkeypatch):
    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(ts, "_kv", _boom)
    assert ts.session_licence_ok("TLBREAK", _at(3)) is True


def test_main_retires_session_gates_and_keeps_spot_policy_untouched():
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "session_licence_ok(" not in src
    assert "session_licence_incr(" not in src
    assert "in_scan_window()" not in src
    assert "VIVA_SPOT_UNLIMITED" in src
    # The only surviving weekly wallet call belongs to the unchanged Spot lane.
    assert src.count("weekly_licence_ok(") == 1


def test_futures_uses_the_atomic_five_slot_cadence_in_both_publication_paths():
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "_candidate_cadence_reservation = reserve_publication(" in src
    assert "candidate, \"alert\")" in src
    assert "_send_confirmed_with_cadence(" in src
    assert "reserve_publication(candidate, \"confirmation\")" in src
    assert "_tier99j.hourly_pace_ok(" not in src
    assert "_tier99j.weekly_licence_ok(" not in src


def test_sessions_enabled_is_public():
    assert ts.sessions_enabled() is True
    os.environ["VIVA_SESSION_LICENCES"] = "0"
    try:
        assert ts.sessions_enabled() is False
    finally:
        del os.environ["VIVA_SESSION_LICENCES"]
