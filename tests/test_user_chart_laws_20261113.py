undefined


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
