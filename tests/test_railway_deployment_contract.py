import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / "ops" / "railway"


def test_authoritative_manifest_has_exactly_84_unique_keys():
    manifest = json.loads((OPS / "env_mon_setup.manifest.json").read_text())
    keys = manifest["keys"]
    assert manifest["schema_version"] == 2
    assert manifest["project"] == manifest["service"] == "mon.setup"
    assert manifest["repository"] == "lesanifarzane-cmyk/mon.setup"
    assert manifest["user_managed_variable_count"] == 84
    assert manifest["reference_nonsecret_count"] == 80
    assert manifest["secret_values_in_repository"] is False
    assert len(keys) == len(set(keys)) == 84
    assert set(manifest["protected_value_keys"]) == {
        "TELEGRAM_TOKEN", "DATABASE_URL", "GEMINI_API_KEY", "VIVA_APP_PASSWORD",
    }


def test_new_controls_do_not_silently_inflate_the_84_variable_contract():
    manifest = json.loads((OPS / "env_mon_setup.manifest.json").read_text())
    keys = set(manifest["keys"])
    excluded = (
        set(manifest["code_default_controls_not_uploaded"])
        | set(manifest["railway_json_controls_not_uploaded"])
    )
    assert not (keys & excluded)
    railway = json.loads((ROOT / "railway.json").read_text())
    assert railway["deploy"]["overlapSeconds"] == "0"
    assert railway["deploy"]["drainingSeconds"] == "10"


def test_snapshot_tool_never_embeds_a_production_database_url():
    source = (ROOT / "tools/alert_snapshot.py").read_text()
    assert 'os.getenv("DATABASE_URL"' in source
    assert "postgresql://" not in source
    assert "postgres://" not in source


def test_chart_renderer_dependencies_are_complete_in_a_clean_railway_venv():
    requirements = (ROOT / "requirements.txt").read_text()
    assert "mplfinance>=0.12.10b0,<0.13" in requirements
    # mplfinance imports six.moves but its wheel does not declare six.
    assert "six>=1.16,<2" in requirements
    assert "matplotlib>=3.7.0,<3.11" in requirements


def test_legacy_bootstrap_payload_is_not_in_the_active_tree():
    assert not (OPS / "env_zaramonad1.json.enc").exists()
    assert not (ROOT / ".github/workflows/railway-bootstrap.yml").exists()


def test_only_current_mon_setup_explicit_deploy_workflow_is_active():
    for name in (
        "railway-approved-deploy-2026-11-07-pattern-selection.yml",
        "railway-approved-deploy-20261027.yml",
        "railway-approved-deploy-20261028-pattern-geometry.yml",
    ):
        assert not (ROOT / ".github/workflows" / name).exists()
    workflow = (ROOT / ".github/workflows/railway-deploy.yml").read_text()
    assert "vars.RAILWAY_PROJECT_ID" in workflow
    assert "vars.RAILWAY_ENVIRONMENT_ID" in workflow
    assert "vars.RAILWAY_SERVICE_ID" in workflow
    assert 'project.get("name") != "mon.setup"' in workflow
    assert "Railway project ID does not resolve to mon.setup" in workflow
    assert "serviceInstanceDeployV2" in workflow
    assert "Zaramonad1" not in workflow


def test_generic_ops_path_cannot_bypass_release_only_deployment():
    workflow = (ROOT / ".github/workflows/railway-ops.yml").read_text()
    script = (OPS / "ops.sh").read_text()
    assert "access|usage|backup|deploy" not in workflow
    assert "railway up" not in script
    explicit = (ROOT / ".github/workflows/railway-deploy.yml").read_text()
    assert "if: github.ref_name == 'release'" in explicit
    assert "serviceInstanceDeployV2" in explicit


def test_readiness_watcher_is_retired_after_manual_handoff():
    watcher = ROOT / ".github/workflows/railway-readiness-watch.yml"
    assert watcher.exists()
    assert not (ROOT / ".github/workflows/railway-status-watch.yml").exists()
    text = watcher.read_text()
    assert "workflow_dispatch:" in text
    assert "schedule:" not in text
    assert "cron:" not in text
    assert "railway-bootstrap.yml/dispatches" not in text
    assert "--notify-ready" not in text
    assert "Report Railway status without mutating or deploying" in text
