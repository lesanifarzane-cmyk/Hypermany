"""Regression coverage for the 2026-11-17 VIVA geometry corrections."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_spot_open_ceiling_keeps_the_structure_to_live_interval():
    source = (ROOT / "analysis" / "spot_pattern_engine.py").read_text(encoding="utf-8")
    assert "df_clean.iloc[start_idx:]" in source
    assert "n_total - start_idx) > 220" not in source
    assert "n_total - start_idx) < 45" not in source
    assert "tail(min(n_total, 60))" not in source


def test_spot_perp_edge_fit_has_no_unvalidated_polyfit_fallback():
    source = (ROOT / "analysis" / "pattern_engine.py").read_text(encoding="utf-8")
    start = source.index("def fit_edge_line(")
    end = source.index("\ndef _structural_refine(", start)
    body = source[start:end]
    assert "fit_validated_line(df, side, cfg)" in body
    assert "np.polyfit" not in body and "_np.polyfit" not in body
    assert "return None" in body


def test_albrox_retains_its_setup_owned_zone_layer():
    from analysis.setup_engines import setup_has_zones

    assert setup_has_zones("ALBROX") is True
    assert setup_has_zones("TECHCLASSIC") is False
    assert setup_has_zones("TLBREAK") is False
