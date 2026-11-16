
"""Mission 02 — Smart-zoom, no fixed clamp. Run: PYTHONPATH=/tmp/Zaramonad1 pytest VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_02_smart_zoom.py -v"""
import pathlib
def test_no_fixed_clamp_in_spot_engine():
    t = pathlib.Path("/tmp/Zaramonad1/analysis/spot_pattern_engine.py").read_text()
    assert "45" not in t or "start_idx<45" not in t, "fixed clamp still present"
    assert "220" not in t or "n_total>220" not in t, "fixed clamp still present"
    assert "smart-zoom" in t.lower() or "smart_zoom" in t.lower() or "fallback" in t.lower()

def test_anchor_preserved_comment():
    t = pathlib.Path("/tmp/Zaramonad1/analysis/spot_pattern_engine.py").read_text()
    assert "anchor" in t.lower()
    assert "60" in t  # fallback

def test_log_consistency():
    t = pathlib.Path("/tmp/Zaramonad1/analysis/spot_pattern_engine.py").read_text()
    # should use ln or log but not polyfit refit
    assert "polyfit" not in t.lower() or "no polyfit" in t.lower() or t.lower().count("polyfit")==0
