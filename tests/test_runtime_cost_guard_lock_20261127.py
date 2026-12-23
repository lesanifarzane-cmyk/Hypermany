"""Hard locks preventing a repeat of the Railway full-book cost incident."""
from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _candidate_book_call_owners():
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    owners = []

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.functions = []

        def visit_FunctionDef(self, node):
            self.functions.append(node.name)
            self.generic_visit(node)
            self.functions.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            target = node.func
            if isinstance(target, ast.Name) and target.id == "_monitor_candidates_batched":
                owners.append((self.functions[-1] if self.functions else "<module>",
                               node.lineno))
            self.generic_visit(node)

    Visitor().visit(tree)
    return owners


def test_ci_lock_full_candidate_book_has_exactly_one_owner():
    """Any second call site fails the complete CI suite before deployment."""
    owners = _candidate_book_call_owners()
    assert len(owners) == 1, owners
    assert owners[0][0] == "_candidate_monitor_loop", owners


def test_runtime_lock_rejects_scheduled_or_unknown_owner():
    import runtime_cost_guard as guard

    assert guard.candidate_book_owner_allowed(
        thread_name="viva-candidate-monitor", test_mode=False)
    assert not guard.candidate_book_owner_allowed(
        thread_name="viva-scheduled-monitor", test_mode=False)
    assert not guard.candidate_book_owner_allowed(
        thread_name="MainThread", test_mode=False)
    assert guard.candidate_book_owner_allowed(
        thread_name="MainThread", test_mode=True)


def test_owner_violation_is_a_rate_limited_visible_breach(monkeypatch):
    import runtime_cost_guard as guard

    guard._reset_for_tests()
    monkeypatch.setenv("RUNTIME_COST_GUARD_ALERT_COOLDOWN_SECONDS", "3600")
    one = guard.register_candidate_owner_violation(
        thread_name="viva-scheduled-monitor", now_mono=10.0,
        now_utc=datetime(2026, 11, 27, tzinfo=timezone.utc))
    two = guard.register_candidate_owner_violation(
        thread_name="viva-scheduled-monitor", now_mono=20.0,
        now_utc=datetime(2026, 11, 27, tzinfo=timezone.utc))

    assert one["status"] == "breach" and one["alert_due"] is True
    assert one["reason"] == "SECOND_CANDIDATE_BOOK_OWNER_BLOCKED"
    assert two["owner_violations"] == 2 and two["alert_due"] is False
    assert guard.snapshot()["last_owner_thread"] == "viva-scheduled-monitor"


def test_kline_alarm_uses_normalized_fifteen_minute_window(monkeypatch):
    import runtime_cost_guard as guard

    guard._reset_for_tests()
    monkeypatch.setenv("RUNTIME_COST_GUARD_KLINE_15M_MAX", "1281")
    start = datetime(2026, 11, 27, 0, 0, tzinfo=timezone.utc)
    warm = guard.observe_kline_calls(100, now_mono=100.0, now_utc=start)
    high = guard.observe_kline_calls(1500, now_mono=1000.0, now_utc=start)
    recovered = guard.observe_kline_calls(1600, now_mono=1900.0, now_utc=start)

    assert warm["status"] == "warming" and warm["sample_complete"] is False
    assert high["status"] == "breach" and high["alert_due"] is True
    assert high["normalized_kline_calls_15m"] == 1400.0
    assert recovered["status"] == "ok" and recovered["state_changed"] is True
    assert recovered["normalized_kline_calls_15m"] == 100.0


def test_cache_thrash_alarm_covers_evictions_and_repeated_cold_fetches(monkeypatch):
    import runtime_cost_guard as guard

    guard._reset_for_tests()
    monkeypatch.setenv("RUNTIME_COST_GUARD_TAPE_EVICTION_15M_MAX", "4")
    monkeypatch.setenv("RUNTIME_COST_GUARD_COLD_FETCH_15M_MAX", "384")
    guard.observe_runtime_metrics(
        0, tape_cold_fetches=0, tape_evictions=0,
        quality_hold_count=500, now_mono=0.0)
    breach = guard.observe_runtime_metrics(
        100, tape_cold_fetches=500, tape_evictions=10,
        quality_hold_count=500, tape_entries=640, tape_cap=640,
        now_mono=900.0)
    recovered = guard.observe_runtime_metrics(
        150, tape_cold_fetches=510, tape_evictions=10,
        quality_hold_count=505, tape_entries=750, tape_cap=896,
        now_mono=1800.0)

    assert breach["status"] == "breach"
    assert "TAPE_EVICTION_RATE_ABOVE_GUARD" in breach["reasons"]
    assert "COLD_FETCH_RATE_ABOVE_GUARD" in breach["reasons"]
    assert breach["normalized_tape_evictions_15m"] == 10.0
    assert recovered["status"] == "ok"
    assert recovered["normalized_cold_fetches_15m"] == 10.0


def test_quality_hold_absolute_and_growth_alarms(monkeypatch):
    import runtime_cost_guard as guard

    guard._reset_for_tests()
    monkeypatch.setenv("RUNTIME_COST_GUARD_QUALITY_HOLD_MAX", "700")
    monkeypatch.setenv(
        "RUNTIME_COST_GUARD_QUALITY_HOLD_GROWTH_15M_MAX", "48")
    guard.observe_runtime_metrics(
        0, tape_cold_fetches=0, tape_evictions=0,
        quality_hold_count=500, now_mono=10.0)
    growth = guard.observe_runtime_metrics(
        100, tape_cold_fetches=0, tape_evictions=0,
        quality_hold_count=560, now_mono=910.0)
    assert growth["status"] == "breach"
    assert growth["normalized_quality_hold_growth_15m"] == 60.0
    assert "QUALITY_HOLD_GROWTH_ABOVE_GUARD" in growth["reasons"]

    guard._reset_for_tests()
    absolute = guard.observe_runtime_metrics(
        0, quality_hold_count=701, now_mono=10.0)
    assert absolute["status"] == "breach"
    assert "QUALITY_HOLD_COUNT_ABOVE_GUARD" in absolute["reasons"]


def test_active_status_count_is_payload_hint_only(monkeypatch):
    from database import candidate_store

    monkeypatch.setattr(candidate_store, "_active_payload_snapshot", lambda: [
        '{"status":"QUALITY_HOLD","metadata":{"blob":"x"}}',
        '{"status":"QUALITY_HOLD","metadata":{"blob":"y"}}',
        '{"status":"EDUCATIONAL","metadata":{"blob":"z"}}',
    ])
    assert candidate_store.active_candidate_status_counts() == {
        "QUALITY_HOLD": 2, "EDUCATIONAL": 1, "TOTAL": 3,
    }


def test_default_tape_cap_covers_measured_multilane_working_set():
    from data import fetcher

    # The containment observation had 751 distinct keys. This fails CI if a
    # future edit restores the old cyclic 640-entry cap.
    assert fetcher._TAPE_MAX_TAPES >= 800


def test_cost_guard_is_exposed_only_on_bounded_diagnostic_health():
    import runtime_http

    client = runtime_http.app.test_client()
    full = client.get("/health").get_json()
    light = client.get("/healthz").get_json()
    assert full["diag"]["runtime_cost_guard"]["status"] in {
        "warming", "ok", "breach", "unknown"
    }
    assert "diag" not in light


def test_spot_trigger_contract_remains_exactly_four():
    from analysis.spot_engine import SPOT_TRIGGERS

    assert SPOT_TRIGGERS == ("4h", "1d", "3d", "1w")
