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
    assert railway["deploy"]["healthcheckPath"] == "/healthz"


def test_snapshot_tool_never_embeds_a_production_database_url():
    source = (ROOT / "tools/alert_snapshot.py").read_text()
    assert 'os.getenv("DATABASE_URL"' in source
    assert "postgresql://" not in source
    assert "postgres://" not in source


def test_unrequested_results_dashboard_is_deleted_from_all_service_wiring():
    combined = (ROOT / "combined_service.py").read_text()
    render = (ROOT / "render.yaml").read_text()
    assert not (ROOT / "dashboard" / "app.py").exists()
    assert "from runtime_http import app" in combined
    assert "dashboard.app" not in combined
    assert "viva-signal-dashboard" not in render
    assert "dashboard.app:app" not in render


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


def test_deep_cadence_mutation_is_specific_identity_bound_and_non_deploying():
    workflow = (ROOT / ".github/workflows/railway-ops.yml").read_text()
    script = (OPS / "set_deep_cadence.py").read_text()
    assert "set-deep-cadence-15 requires exact confirmation SET-DEEP-CADENCE-15" in workflow
    assert 'GITHUB_REF_NAME" = "release"' in workflow
    assert 'EXPECTED_PROJECT = "mon.setup"' in script
    assert 'EXPECTED_ENVIRONMENT = "production"' in script
    assert 'EXPECTED_SERVICE = "mon.setup"' in script
    assert script.count('"TIER_DEEP_MINUTES": "15"') == 1
    assert script.count('"TIER_SPOT_DEEP_MINUTES": "15"') == 1
    assert '"replace": False' in script
    assert '"skipDeploys": True' in script
    assert "set(after) != set(before) or len(after) != len(before)" in script
    assert '"RAILWAY_SERVICE_MON_SETUP_URL"' in script
    assert 'startswith("RAILWAY_")' not in script  # no broad prefix exemption
    assert 'deployment_after.get("id") != deployment_before.get("id")' in script
    assert "serviceInstanceDeploy" not in script


def test_deep_cadence_guard_changes_only_the_two_allowlisted_values(monkeypatch, tmp_path):
    from ops.railway import set_deep_cadence as cadence

    names = json.loads((OPS / "env_mon_setup.manifest.json").read_text())["keys"]
    before = {name: f"same-{name}" for name in names}
    before.update({name: f"runtime-{name}" for name in cadence.RAILWAY_INJECTED_KEYS})
    before.update({"TIER_DEEP_MINUTES": "60", "TIER_SPOT_DEEP_MINUTES": "60"})
    after = dict(before)
    after.update(cadence.UPDATES)
    reads = iter((before, after))
    calls = []

    monkeypatch.setenv("RAILWAY_CADENCE_CONFIRM", cadence.CONFIRMATION)
    monkeypatch.setenv("RAILWAY_API_TOKEN", "account-token")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REF_NAME", "release")
    proof_output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(proof_output))
    monkeypatch.setattr(cadence, "_resolve_exact_target",
                        lambda: ("project-1", "env-prod", "service-1"))
    monkeypatch.setattr(cadence, "_read_variables", lambda *_args: next(reads))
    monkeypatch.setattr(cadence, "_latest_deployment",
                        lambda *_args: {"id": "deploy-1", "status": "SUCCESS"})

    def fake_gql(query, variables=None, account=False):
        calls.append((query, variables, account))
        return {"variableCollectionUpsert": True}, []

    monkeypatch.setattr(cadence.rw_api, "gql", fake_gql)
    assert cadence.main() == 0
    assert len(calls) == 1 and calls[0][2] is True
    payload = calls[0][1]["i"]
    assert payload["variables"] == cadence.UPDATES
    assert payload["replace"] is False and payload["skipDeploys"] is True
    proof = proof_output.read_text()
    assert "cadence_deployment_id=deploy-1" in proof
    assert "cadence_mode=updated" in proof


def test_push_triggered_ops_and_deploys_keep_exact_guards_and_publish_proofs():
    ops_workflow = (ROOT / ".github/workflows/railway-ops.yml").read_text()
    deploy_workflow = (ROOT / ".github/workflows/railway-deploy.yml").read_text()
    tests_workflow = (ROOT / ".github/workflows/tests.yml").read_text()
    request = json.loads((OPS / "request.json").read_text())
    deploy_request = json.loads((OPS / "deploy-request.json").read_text())

    assert "get('confirmation','')" in ops_workflow
    assert "ops/deep-cadence-15-${GITHUB_SHA}" in ops_workflow
    assert request["action"] in {"access", "set-deep-cadence-15"}
    if request["action"] == "set-deep-cadence-15":
        assert request["confirmation"] == "SET-DEEP-CADENCE-15"
    else:
        assert request.get("confirmation", "") == ""

    assert deploy_request["action"] == "deploy-production"
    assert deploy_request["confirmation"] in {"inspect", "DEPLOY"}
    if deploy_request["confirmation"] == "DEPLOY":
        assert len(deploy_request["base_sha"]) == 40
        assert "github.event.before" in deploy_workflow
        assert "base\" = \"$parent" in deploy_workflow
        assert "deploy/production-started-${GITHUB_SHA}" in deploy_workflow
    assert 'paths: ["ops/railway/deploy-request.json"]' in deploy_workflow
    assert "ci/release-${GITHUB_SHA}" in deploy_workflow
    assert "runtime_controls" in deploy_workflow
    assert "tier_deep_minutes" in deploy_workflow
    assert "results_panel=removed" in deploy_workflow
    assert 'for path in ("/", "/api/summary", "/api/signals"' in deploy_workflow
    assert "deploy/production-${GITHUB_SHA}" in deploy_workflow
    assert "ci/release-${GITHUB_SHA}" in tests_workflow


def test_backup_scopes_pg_dump_to_the_app_owned_public_schema():
    script = (OPS / "ops.sh").read_text()
    assert script.count('pg_dump "$DBURL" --no-owner --no-privileges --schema=public') == 2
    assert 'pg_dump "$DBURL" --no-owner --no-privileges -Fc' not in script


def test_sandbox_stop_is_exact_identity_bound_and_cannot_target_production():
    workflow = (ROOT / ".github/workflows/railway-ops.yml").read_text()
    script = (OPS / "ops.sh").read_text()
    assert "STOP-MON-SETUP-SANDBOX" in workflow
    assert "stop-sandbox requires exact confirmation" in workflow
    assert '"trail_stop"' not in workflow  # unrelated runtime controls stay out
    assert 'access sandbox' in script
    assert 'environment_name" = "sandbox"' in script
    assert '^- mon\\.setup-sandbox  id=' in script
    assert '^- mon\\.setup  id=' in script
    assert '[ "$sandbox_id" != "$production_id" ]' in script
    assert 'sandbox already has no deployment; nothing to stop' in script
    assert 'railway down --service "$sandbox_id" --environment "$environment_id" --yes' in script
    assert 'railway down --service "$production_id"' not in script
    assert 'railway down --service "mon.setup"' not in script


def test_account_inspector_resolves_workspace_project_and_exact_environment(monkeypatch):
    from ops.railway import rw_api

    monkeypatch.setenv("RAILWAY_API_TOKEN", "account-token")
    monkeypatch.delenv("RAILWAY_TOKEN", raising=False)
    monkeypatch.delenv("RAILWAY_PROJECT_ID", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    monkeypatch.setenv("RAILWAY_PROJECT_NAME", "mon.setup")

    def fake_gql(query, variables=None, account=False):
        if "projectToken" in query:
            return {"projectToken": None}, []
        assert account is True
        assert "me { workspaces" in query
        return {
            "me": {"workspaces": [{"projects": {"edges": [{"node": {
                "id": "project-1", "name": "mon.setup",
                "environments": {"edges": [
                    {"node": {"id": "env-prod", "name": "production"}},
                    {"node": {"id": "env-sandbox", "name": "sandbox"}},
                ]},
            }}]}}]}
        }, []

    monkeypatch.setattr(rw_api, "gql", fake_gql)
    assert rw_api.ids("sandbox") == ("project-1", "env-sandbox")
    assert rw_api.ids("production") == ("project-1", "env-prod")


def test_named_environment_uses_account_scope_when_both_tokens_exist(monkeypatch):
    from ops.railway import rw_api

    monkeypatch.setenv("RAILWAY_TOKEN", "production-project-token")
    monkeypatch.setenv("RAILWAY_API_TOKEN", "account-token")
    monkeypatch.delenv("RAILWAY_PROJECT_ID", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    seen = []

    def fake_gql(query, variables=None, account=False):
        seen.append((query, account))
        if "projectToken" in query:
            return {"projectToken": {
                "projectId": "project-1", "environmentId": "env-prod"}}, []
        assert account is True
        return {"project": {
            "id": "project-1", "name": "mon.setup",
            "environments": {"edges": [
                {"node": {"id": "env-prod", "name": "production"}},
                {"node": {"id": "env-sandbox", "name": "sandbox"}},
            ]},
        }}, []

    monkeypatch.setattr(rw_api, "gql", fake_gql)
    assert rw_api.ids("sandbox") == ("project-1", "env-sandbox")
    assert seen[-1][1] is True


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
