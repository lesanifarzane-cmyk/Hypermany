"""Lifecycle registry must not expire valid quiet structures by scan count."""
from analysis import pattern_engine as pe


def test_quiet_scan_does_not_expire_a_live_structure():
    pe.lifecycle_reset()
    pe.lifecycle_observe("quiet-structure", "MONITORING", meta={"span": 40})
    for _ in range(100):
        pe._lifecycle_scan_tick()
    rec = pe.lifecycle_get("quiet-structure")
    assert rec is not None
    assert rec["state"] == "MONITORING"


def test_terminal_lifecycle_cannot_be_reopened_under_same_id():
    pe.lifecycle_reset()
    pe.lifecycle_observe("terminal-structure", "INVALIDATED")
    rec = pe.lifecycle_observe("terminal-structure", "MONITORING")
    assert rec["state"] == "INVALIDATED"
