"""Open-ceiling chart framing must preserve full pattern anchors."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_spot_chart_does_not_pretruncate_before_pattern_owned_zoom():
    source = (ROOT / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    start = source.index("def generate_chart")
    end = source.index("\ndef ", start + 5)
    body = source[start:end]
    assert "_spot_count" not in body[:body.index("if _is_spot:")]
    assert "Do not truncate the tape here" in body


def test_setup_chart_uses_owner_span_with_ninety_bar_floor_and_no_render_cap():
    source = (ROOT / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    assert "_setup_chart_count(candidate, _chart_tf, 90, df)" in source
    assert "_lookback = min(int(_lookback), _rc_target)" not in source


def test_pattern_enrichment_fits_the_full_trigger_tape():
    source = (ROOT / "analysis" / "render_kit.py").read_text(encoding="utf-8")
    assert "pats = detect_patterns(trigger_df," in source
    assert "detect_patterns(trigger_df.tail(_rw64)" not in source
    assert 'md["pattern_frame_offset"] = 0' in source
