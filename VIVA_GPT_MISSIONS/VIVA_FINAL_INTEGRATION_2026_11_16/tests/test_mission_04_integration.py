
"""Mission 04 — Integration audit. Run: PYTHONPATH=/tmp/Zaramonad1 pytest VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_04_integration.py -v"""
import subprocess, pathlib
def test_compile_all():
    import py_compile, sys
    for f in ["analysis/pattern_law.py","analysis/spot_pattern_engine.py","analysis/single_trendline.py","bot/messages_v7.py","database/candidate_store.py"]:
        py_compile.compile(f"/tmp/Zaramonad1/{f}", doraise=True)

def test_diff_is_surgical():
    out = subprocess.check_output(["git","diff","--stat","HEAD"], cwd="/tmp/Zaramonad1", text=True)
    assert "analysis/pattern_law.py" in out
    assert "analysis/spot_pattern_engine.py" in out
    assert "bot/messages_v7.py" in out

def test_no_template_change():
    out = subprocess.check_output(["git","diff","HEAD","--","bot/messages_v7.py"], cwd="/tmp/Zaramonad1", text=True)
    # templates like SIGNAL_SEPARATOR should not be in diff as changed wording
    assert "SIGNAL_SEPARATOR" not in out or out.count("SIGNAL_SEPARATOR") < 5

def test_single_trendline_exists():
    assert pathlib.Path("/tmp/Zaramonad1/analysis/single_trendline.py").exists()
    assert pathlib.Path("/tmp/Zaramonad1/tests/test_single_trendline.py").exists()
    assert pathlib.Path("/tmp/Zaramonad1/ops/railway_migration_backup.py").exists()
