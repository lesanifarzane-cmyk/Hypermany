"""Regression tests for the user-approved chart and geometry laws."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MSG = open(os.path.join(ROOT, "bot", "messages_v7.py"), encoding="utf-8").read()
SPOT = open(os.path.join(ROOT, "analysis", "spot_pattern_engine.py"), encoding="utf-8").read()
MAIN = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()


def test_confirm_grade_tool_is_not_drawn_for_preconfirmation_ready():
    assert "_cfm73 = bool(confirmed)" in MSG
    assert "_cfm73 = bool(confirmed or preconfirm_tool)" not in MSG
    assert "if _cfm73 and not _is_spot:" in MSG


def test_spot_measured_move_boxes_are_confirmation_only():
    assert "if not is_breakdown and confirmed:" in SPOT
    assert "elif is_breakdown and confirmed:" in SPOT
    assert "or 'TOUCH' in stage or 'NEAR_BREAK' in stage" not in SPOT


def test_tool_anchor_is_frozen_to_first_confirmation_live_candle():
    assert 'or getattr(candidate, "confirmed_at", "")' in MSG
    assert 'md.get("tool_anchor_ts")' in MSG
    assert '_anchor_md["tool_anchor_ts"] = str(_anchor_ts)' in MAIN
    assert 'tool_start = int(_zone_left_edge(tool_end, tool_start, span=count))' not in MSG


def test_png_encoder_never_quantizes_to_8_bit_palette(monkeypatch):
    import bot.messages_v7 as messages
    monkeypatch.setenv("VIVA_PNG_PALETTE", "1")
    sample = b"true-color-png-bytes"
    assert messages._encode_png(sample) == sample
    assert 'convert("P"' not in MSG and "convert('P'" not in MSG


def test_spot_smart_zoom_has_no_fixed_220_bar_cap():
    assert "n_total - start_idx) > 220" not in SPOT
    assert "tail(min(n_total, 60))" not in SPOT


def test_renderer_has_no_point_only_refit_fallback():
    assert '_refit_viva_points(frame, _sd9)' not in MSG
    assert 'np.polyfit(xs_, ys_, 1)' not in MSG


def test_pattern_engine_has_no_polyfit_fallback_and_id_ignores_window_length():
    engine = open(os.path.join(ROOT, "analysis", "pattern_engine.py"), encoding="utf-8").read()
    fit = engine.split("def fit_edge_line", 1)[1].split("# ── edge scan", 1)[0]
    assert "np.polyfit" not in fit and "_np.polyfit" not in fit
    identity = engine.split("def pattern_id_for", 1)[1].split("def lifecycle_observe", 1)[0]
    assert "parts.append(str(int(n)))" not in identity
    assert "timestamp" in identity and "price" in identity


def test_lifecycle_does_not_expire_valid_patterns_on_quiet_scans():
    engine = open(os.path.join(ROOT, "analysis", "pattern_engine.py"), encoding="utf-8").read()
    tick = engine.split("def _lifecycle_scan_tick", 1)[1].split("def dedupe_events", 1)[0]
    assert "no_recent_touch" not in tick
    assert "excessive_age" not in tick


def test_pattern_classifier_excludes_pennants_and_generic_triangle_bucket():
    law = open(os.path.join(ROOT, "analysis", "pattern_law.py"), encoding="utf-8").read()
    assert 'return "PENNANT_BULL"' not in law and 'return "PENNANT_BEAR"' not in law
    assert 'return "FLAG_BULL"' not in law and 'return "FLAG_BEAR"' not in law
    assert 'return "TRIANGLE"' not in law
    assert 'return "NONE"' in law
