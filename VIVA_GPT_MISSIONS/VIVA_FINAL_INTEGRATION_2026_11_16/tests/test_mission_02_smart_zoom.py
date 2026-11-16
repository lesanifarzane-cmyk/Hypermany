"""Mission 02 — Smart-zoom geometry and bounded fallback contract."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
SOURCE = ROOT / "analysis" / "spot_pattern_engine.py"


def _source():
    return SOURCE.read_text(encoding="utf-8")


def test_anchor_based_zoom_preserves_earliest_validated_pivot():
    text = _source()
    assert "earliest_pts = _spot_earliest_inframe" in text
    assert "first_pt_idx - 14" in text
    assert "frame = df_clean.iloc[start_idx:]" in text


def test_no_fixed_45_or_220_candle_clamp():
    text = _source()
    assert "start_idx = max(45," not in text
    assert "n_total > 220" not in text
    # The 60-candle fallback applies only when the chart has no usable anchor.
    assert "if not all_points or earliest_pts is None:" in text
    assert "start_idx = max(0, n_total - min(n_total, 60))" in text


def test_line_geometry_is_not_refitted_with_polyfit():
    text = _source().lower()
    assert "np.polyfit(" not in text
    assert "numpy.polyfit(" not in text
    assert "anchor" in text
