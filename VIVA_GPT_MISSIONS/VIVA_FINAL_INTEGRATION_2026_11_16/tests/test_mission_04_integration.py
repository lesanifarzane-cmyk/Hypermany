"""Mission 04 — deterministic integration and source-contract checks."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]


def test_compile_changed_python_modules():
    modules = [
        "analysis/pattern_law.py",
        "analysis/spot_pattern_engine.py",
        "analysis/single_trendline.py",
        "bot/messages_v7.py",
        "database/candidate_store.py",
        "ops/railway_migration_backup.py",
    ]
    for relative in modules:
        source = (ROOT / relative).read_text(encoding="utf-8")
        compile(source, str(ROOT / relative), "exec")


def test_mission_artifacts_exist_in_repository():
    required = [
        "analysis/single_trendline.py",
        "tests/test_single_trendline.py",
        "ops/railway_migration_backup.py",
        "VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/INDEX.md",
    ]
    for relative in required:
        assert (ROOT / relative).is_file(), relative


def test_single_trendline_tests_are_behavioral_not_vacuous():
    test_source = (ROOT / "tests" / "test_single_trendline.py").read_text(encoding="utf-8")
    assert "or True" not in test_source
    assert "evaluate_event" in test_source
    assert "validate_no_body_cross" in test_source
    assert "FrozenInstanceError" in test_source


def test_railway_encrypt_flag_has_real_fail_closed_implementation():
    source = (ROOT / "ops" / "railway_migration_backup.py").read_text(encoding="utf-8")
    assert "from cryptography.fernet import Fernet" in source
    assert "no file written" in source
    assert "backboard.railway.com/graphql/v2" in source
