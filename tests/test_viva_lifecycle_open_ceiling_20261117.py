"""Pattern lifecycle has no fixed age ceiling."""
from analysis import pattern_engine as pe


def test_long_structure_is_not_expired_by_age_or_scan_silence():
    pe.lifecycle_reset()
    pe.lifecycle_observe("long-lived-structure", "MONITORING", meta={"span": 900})
    for _ in range(1000):
        pe._lifecycle_scan_tick()
    rec = pe.lifecycle_get("long-lived-structure")
    assert rec is not None
    assert rec["state"] == "MONITORING"
