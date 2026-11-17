"""All active Spot confirmation lanes keep the full structural tape."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_spot_confirm_and_long_horizon_lanes_do_not_tail_fixed_count():
    source = (ROOT / "analysis" / "spot_engine.py").read_text(encoding="utf-8")
    assert ".tail(_spot_count(" not in source
    assert "len(pat_df) < 90" in source
    assert "len(d) < 90" in source
