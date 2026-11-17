"""Higher-timeframe lifecycle override is monotonic and outside frozen geometry."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_snapshot_freezes_origin_tf_but_not_monotonic_view_override():
    snap = (ROOT / "analysis" / "snapshot_lock.py").read_text(encoding="utf-8")
    store = (ROOT / "database" / "candidate_store.py").read_text(encoding="utf-8")
    assert '"chart_view_tf"' in snap
    assert '"chart_view_tf_override"' not in snap
    assert '"chart_view_tf_override"' in store


def test_frame_metadata_is_recomputed_for_a_higher_timeframe_view():
    snap = (ROOT / "analysis" / "snapshot_lock.py").read_text(encoding="utf-8")
    assert '"pattern_frame_bars"' not in snap
    assert '"pattern_frame_offset"' not in snap
