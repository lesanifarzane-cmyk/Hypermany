"""Regression coverage for the 2026-11-13 user-approved VIVA laws."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_perp_edge_fit_has_no_polyfit_fallback_and_keeps_structural_adapter():
    source = read("analysis/pattern_engine.py")
    fit = source.split("def fit_edge_line", 1)[1].split("def _structural_refine", 1)[0]
    assert "np.polyfit(" not in fit
    assert "def _structural_refine(" in source
    assert "return pattern, \"\"" in source


def test_pattern_identity_and_lifecycle_ignore_window_or_scan_silence():
    source = read("analysis/pattern_engine.py")
    identity = source.split("def pattern_id_for", 1)[1].split("def lifecycle_observe", 1)[0]
    tick = source.split("def _lifecycle_scan_tick", 1)[1].split("def dedupe_events", 1)[0]
    assert "parts.append(str(int(n)))" not in identity
    assert "no_recent_touch" not in tick
    assert "excessive_age" not in tick


def test_candidate_cleanup_requires_verified_telegram_receipt_for_resolved_rows():
    source = read("database/candidate_store.py")
    cleanup = source.split("def cleanup_candidates", 1)[1].split("def get_resolved_candidates", 1)[0]
    assert "COALESCE(telegram_purged_at,'')<>''" in cleanup
    mark = source.split("def mark_candidate_telegram_purged", 1)[1].split("def delete_candidate", 1)[0]
    delete = source.split("def delete_candidate", 1)[1].split("def _cluster_dupe_rows", 1)[0]
    assert "if not verified" in mark
    assert "COALESCE(telegram_purged_at,'')<>''" in delete
    assert "expires_at>?" not in source.split("def _live_candidates_for_symbol_tf", 1)[1].split("def find_similar", 1)[0]
    assert "expires_at>?" not in source.split("def open_chains_for", 1)[1].split("def candidate_status", 1)[0]


def test_renderer_forwards_pivot_evidence_to_pattern_law():
    source = read("analysis/render_kit.py")
    assert "points=_points8" in source
    assert "touches=_touches8" in source
    assert "timestamps=_timestamps8" in source


def test_spot_renderer_never_refits_legacy_points_or_caps_window_at_220():
    source = read("analysis/spot_pattern_engine.py")
    assert "np.polyfit(x_pts, log_ys, 1)" not in source
    assert "(n_total - start_idx) > 220" not in source
    assert "color=_side_color, linewidth=2.0" in source
    assert "linestyle=(0, (5, 3))" not in source


def test_perpetual_chart_uses_truecolor_and_confirmation_only_tools():
    source = read("bot/messages_v7.py")
    assert 'convert("P"' not in source and "convert('P'" not in source
    assert "_cfm73 = bool(confirmed)" in source
    assert "_spot8_box = bool(_spot8 and confirmed)" in source
    assert "linewidth=2.0" in source
    painter = source.split("_SOLID_PAST_LIVE36 = 5.0", 1)[1].split("_px8, _xs8", 1)[0]
    assert "linestyle=(0, (5, 3))" not in painter
    assert "color=CHART_THEME[\"supply\"] if _is_upper8 else CHART_THEME[\"demand\"]" in source
    assert "up=\"#FFFFFF\", down=\"#111111\"" not in source


def test_authoritative_pattern_law_excludes_pennant_and_flag_families():
    source = read("analysis/pattern_law.py")
    classify = source.split("def classify_pair", 1)[1]
    assert '"PENNANT_BULL"' not in classify
    assert '"PENNANT_BEAR"' not in classify
    assert 'return "FLAG_BULL"' not in classify
    assert 'return "FLAG_BEAR"' not in classify
    assert 'return "TRIANGLE"' not in classify
