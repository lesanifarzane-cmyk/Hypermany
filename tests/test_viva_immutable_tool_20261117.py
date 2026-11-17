"""Immutable published-chain and Long/Short tool anchor regression tests."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_absorb_never_reopens_or_clears_a_published_snapshot_on_zone_drift():
    source = _read("database/candidate_store.py")
    start = source.index("def absorb_candidate")
    end = source.find("\ndef ", start + 5)
    body = source[start:end if end >= 0 else None]
    assert "holder.approaching_sent = False" not in body
    assert 'holder.status = "EDUCATIONAL"' not in body
    assert '"confirmed_snapshot"' not in body[body.index("if moved_atr > 0.30"):]


def test_tool_time_anchors_are_in_the_alert_geometry_snapshot():
    source = _read("analysis/snapshot_lock.py")
    assert '"tool_entry_ts"' in source
    assert '"tool_right_ts"' in source


def test_confirmed_tool_right_edge_is_frozen_with_the_plan():
    source = _read("analysis/quality_engine.py")
    start = source.index("CONFIRMED_SNAPSHOT_KEYS")
    end = source.index("\n)", start)
    assert '"tool_right_ts"' in source[start:end]
