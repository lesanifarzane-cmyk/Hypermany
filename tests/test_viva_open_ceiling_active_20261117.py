"""Active production-path open-ceiling regression checks."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_spot_production_scan_does_not_clip_the_bundle_tape():
    source = (ROOT / "analysis" / "spot_engine.py").read_text(encoding="utf-8")
    assert "d.tail(_spot_count(tf))" not in source
    assert "len(df) < 90" in source


def test_spot_renderer_windows_are_pivot_derived_without_fixed_ceiling():
    source = (ROOT / "analysis" / "render_kit.py").read_text(encoding="utf-8")
    assert "def _structure_windows(side: str)" in source
    assert "for w in _structure_windows(side)" in source
    assert "min(180, len(df))" not in source
    assert "for w in (60, 90, 120" not in source


def test_perpetual_detector_keeps_the_complete_bundle_frame():
    source = (ROOT / "analysis" / "pattern_engine.py").read_text(encoding="utf-8")
    assert ".tail(_FIT_WINDOW.get(structure_tf" not in source
    assert ".tail(_FIT_WINDOW.get(tf" not in source
    assert ".tail(_FIT_WINDOW.get(pattern_tf" not in source
