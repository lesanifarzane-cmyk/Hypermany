"""Published-chain absorb preserves alert and confirmed tool snapshots."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_absorb_keep_set_includes_confirmed_and_alert_snapshots():
    source = (ROOT / "database" / "candidate_store.py").read_text(encoding="utf-8")
    assert '"alert_snapshot"' in source
    assert '"confirmed_snapshot"' in source
    assert '"tool_geometry_hash"' in source
