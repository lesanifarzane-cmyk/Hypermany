"""Current fixed count versus owner proposal; no assertion that fixed count is compliant."""
from analysis.candle_counts import render_count

def test_4h_map_is_fixed_and_does_not_accept_span():
    assert render_count('4h')==300

def test_minimum_50_and_context_formula_is_not_current_api():
    for span,want in [(40,60),(300,320)]:
        assert max(50,span+20)==want
        assert render_count('4h')!=want
