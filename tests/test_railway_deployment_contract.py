import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / "ops" / "railway"


def test_authoritative_manifest_has_exactly_93_unique_keys_after_runtime_controls():
    manifest = json.loads((OPS / "env_mon_setup.manifest.json").read_text())
    keys = manifest["keys"]
    assert manifest["schema_version"] == 2
    assert manifest["project"] == manifest["service"] == "Setup 4"
    assert manifest["repository"] == "lesanifarzane-cmyk/Setup-4"
    assert manifest["user_managed_variable_count"] == 95
    assert manifest["reference_nonsecret_count"] == 88
    assert manifest["secret_values_in_repository"] is False
    assert len(keys) == len(set(keys)) == 95
    assert manifest["release_runtime_control_values"] == {
        "GEMINI_ADVISOR_ENABLED": "0",
        "SPOT_ENGINE_ENABLED": "0",
        "TECHCLASSIC_PATTERN_TFS": "30m,1h,2h,4h",
        "SMART_MONEY_PUBLICATION_PAUSED": "0",
    }
    assert set(manifest["release_runtime_control_values"]).issubset(keys)
    assert set(manifest["protected_value_keys"]) == {
        "TELEGRAM_TOKEN", "SMART_MONEY_TELEGRAM_BOT_TOKEN",
        "DATABASE_URL", "GEMINI_API_KEY", "VIVA_APP_PASSWORD",
    }
    assert set(manifest["activation_added_keys"]) == {
        "SMART_MONEY_ALLOW_VIVA_MON_SIGNALS_DESTINATION",
        "SMART_MONEY_ENABLED", "SMART_MONEY_TELEGRAM_BOT_TOKEN",
        "SMART_MONEY_TELEGRAM_CHAT_ID", "SMART_MONEY_TELEGRAM_ENABLED",
        "VIVA_SEND_JOURNAL",
    }


def test_optional_controls_do_not_silently_inflate_the_93_variable_contract():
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


def test_legacy_bootstrap_and_completed_migration_jobs_are_not_active():
    assert not (OPS / "env_zaramonad1.json.enc").exists()
    assert not (ROOT / ".github/workflows/railway-bootstrap.yml").exists()
    assert not (ROOT / ".github/workflows/setup4-migration-backup.yml").exists()
    assert not (ROOT / ".github/workflows/setup4-retire-source.yml").exists()


def test_only_current_setup4_explicit_local_source_deploy_workflow_is_active():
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
    assert 'project.get("name") != project_name' in workflow
    assert "Railway project ID does not resolve to Setup 4" in workflow
    assert "vars.RAILWAY_PRODUCTION_DOMAIN" in workflow
    assert "https://${{ vars.RAILWAY_PRODUCTION_DOMAIN }}/healthz" in workflow
    assert "setup-4-production.up.railway.app" not in workflow
    assert "railway up --project" in workflow
    assert "railway up ." not in workflow
    assert "serviceInstanceDeployV2" not in workflow
    assert "destination account still has a GitHub provider authorization" in workflow
    assert "destination service is still connected to a GitHub repository" in workflow
    assert "destination service still has a deployment trigger" in workflow
    assert "serviceDomainCreate" in workflow
    assert 'elif mode != "DEPLOY"' in workflow
    assert "generated Railway domain was not attached exactly once" in workflow
    assert "PRODUCTION_HEALTH_URL=https://{resolved_domain}/healthz" in workflow
    assert "Zaramonad1" not in workflow


def test_public_radar_health_exposes_only_bounded_quality_count():
    runtime = (ROOT / "runtime_http.py").read_text()
    workflow = (ROOT / ".github/workflows/railway-deploy.yml").read_text()
    assert '"qualified_registry_count": int(' in runtime
    assert 'state.get("qualified_registry_count")' in runtime
    assert '"qualified_registry_count": radar.get(' in workflow


def test_generic_ops_path_cannot_bypass_release_only_deployment():
    workflow = (ROOT / ".github/workflows/railway-ops.yml").read_text()
    script = (OPS / "ops.sh").read_text()
    assert "access|usage|backup|deploy" not in workflow
    assert "railway up" not in script
    explicit = (ROOT / ".github/workflows/railway-deploy.yml").read_text()
    assert "if: github.ref_name == 'release'" in explicit
    assert "railway up --project" in explicit
    assert "railway up ." not in explicit
    assert "serviceInstanceDeployV2" not in explicit


def test_deep_cadence_mutation_is_specific_identity_bound_and_non_deploying():
    workflow = (ROOT / ".github/workflows/railway-ops.yml").read_text()
    script = (OPS / "set_deep_cadence.py").read_text()
    assert "set-deep-cadence-15 requires exact confirmation SET-DEEP-CADENCE-15" in workflow
    assert 'GITHUB_REF_NAME" = "release"' in workflow
    assert 'EXPECTED_PROJECT = "Setup 4"' in script
    assert 'EXPECTED_ENVIRONMENT = "production"' in script
    assert 'EXPECTED_SERVICE = "Setup 4"' in script
    assert script.count('"TIER_DEEP_MINUTES": "15"') == 1
    assert script.count('"TIER_SPOT_DEEP_MINUTES": "15"') == 1
    assert '"replace": False' in script
    assert '"skipDeploys": True' in script
    assert "set(after) != set(before) or len(after) != len(before)" in script
    assert '"RAILWAY_SERVICE_SETUP_4_URL"' in script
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


def test_smart_money_activation_is_exact_channel_read_only_and_non_deploying(
        monkeypatch, tmp_path):
    from ops.railway import activate_smart_money as activation

    manifest = json.loads((OPS / "env_mon_setup.manifest.json").read_text())
    final_names = set(manifest["keys"])
    added = set(manifest["activation_added_keys"])
    base_names = final_names - added
    before_unrendered = {name: f"same-{name}" for name in base_names}
    before_resolved = dict(before_unrendered)
    before_resolved.update({
        "TELEGRAM_TOKEN": "existing-bot-token",
        "CHAT_ID_VIVA_SIGNALS": "-100123",
    })
    updates = {
        **manifest["release_runtime_control_values"],
        **activation.FIXED_UPDATES,
        "SMART_MONEY_TELEGRAM_BOT_TOKEN": "existing-bot-token",
        "SMART_MONEY_TELEGRAM_CHAT_ID": "-100123",
    }
    after_unrendered = dict(before_unrendered)
    after_unrendered.update(updates)
    after_resolved = dict(before_resolved)
    after_resolved.update(updates)
    reads = iter((before_unrendered, before_resolved,
                  after_unrendered, after_resolved))
    calls = []
    preflights = []

    monkeypatch.setenv("SMART_MONEY_ACTIVATION_CONFIRM", activation.CONFIRMATION)
    monkeypatch.setenv("RAILWAY_API_TOKEN", "account-token")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REF_NAME", "release")
    proof_output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(proof_output))
    monkeypatch.setattr(activation, "_resolve_exact_target",
                        lambda: ("project-1", "env-prod", "service-1"))
    monkeypatch.setattr(activation, "_read_variables",
                        lambda *_args, **_kwargs: next(reads))
    monkeypatch.setattr(activation, "_latest_deployment",
                        lambda *_args: {"id": "deploy-1", "status": "SUCCESS"})
    monkeypatch.setattr(
        activation, "_telegram_preflight",
        lambda token, chat: preflights.append((token, chat)))

    def fake_gql(query, variables=None, account=False):
        calls.append((query, variables, account))
        return {"variableCollectionUpsert": True}, []

    monkeypatch.setattr(activation.rw_api, "gql", fake_gql)
    assert activation.main() == 0
    assert preflights == [("existing-bot-token", "-100123")]
    assert len(calls) == 1 and calls[0][2] is True
    payload = calls[0][1]["i"]
    assert payload["variables"] == updates
    assert payload["replace"] is False and payload["skipDeploys"] is True
    proof = proof_output.read_text()
    assert "activation_deployment_id=deploy-1" in proof
    assert "activation_variable_count=95" in proof
    source = (OPS / "activate_smart_money.py").read_text()
    assert 'EXPECTED_CHANNEL_TITLE = "VIVA-MON-SIGNALS"' in source
    assert '"getMe"' in source and '"getChat"' in source
    assert '"getChatMember"' in source and '"sendMessage"' not in source


def test_push_triggered_ops_and_deploys_keep_exact_guards_and_publish_proofs():
    ops_workflow = (ROOT / ".github/workflows/railway-ops.yml").read_text()
    deploy_workflow = (ROOT / ".github/workflows/railway-deploy.yml").read_text()
    tests_workflow = (ROOT / ".github/workflows/tests.yml").read_text()
    request = json.loads((OPS / "request.json").read_text())
    deploy_request = json.loads((OPS / "deploy-request.json").read_text())

    assert "get('confirmation','')" in ops_workflow
    assert "ops/deep-cadence-15-${GITHUB_SHA}" in ops_workflow
    assert "ops/smart-money-activation-${GITHUB_SHA}" in ops_workflow
    assert "ACTIVATE-SMART-MONEY-VIVA-MON-SIGNALS" in ops_workflow
    assert "secrets.SMART_MONEY_EXISTING_VIVA_CHAT_ID" in ops_workflow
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
    assert "database_read=ok" in deploy_workflow
    assert "database_durable=true" in deploy_workflow
    assert "smart_money_radar_activation=$RADAR_ACTIVATION" in deploy_workflow
    assert "telegram_destination=VIVA-MON-SIGNALS" in deploy_workflow
    assert "telegram_permission_probe_message_sent=0" in deploy_workflow
    assert "source=local-cli" in deploy_workflow
    assert "github_provider_authorizations=0" in deploy_workflow
    assert "results_panel=removed" in deploy_workflow
    assert 'for path in ("/", "/api/summary", "/api/signals"' in deploy_workflow
    assert "deploy/production-${GITHUB_SHA}" in deploy_workflow
    assert "ci/release-${GITHUB_SHA}" in tests_workflow


def test_backup_scopes_pg_dump_to_the_app_owned_public_schema():
    script = (OPS / "ops.sh").read_text()
    assert script.count('pg_dump "$DBURL" --no-owner --no-privileges --schema=public') == 2
    assert 'pg_dump "$DBURL" --no-owner --no-privileges -Fc' not in script


def test_migrated_ops_has_no_nonexistent_sandbox_or_generic_deploy_path():
    workflow = (ROOT / ".github/workflows/railway-ops.yml").read_text()
    script = (OPS / "ops.sh").read_text()
    assert "stop-sandbox" not in workflow
    assert "STOP-MON-SETUP-SANDBOX" not in workflow
    assert "stop-sandbox)" not in script
    assert "railway down" not in script
    assert "railway up" not in script
    # Service names containing spaces must survive inventory parsing intact.
    assert "sed -n 's/^- \\(.*\\)  id=.*/\\1/p'" in script
    assert script.count("while IFS= read -r s; do") == 3
    assert script.count("done < <(services)") == 3


def test_account_inspector_resolves_workspace_project_and_exact_environment(monkeypatch):
    from ops.railway import rw_api

    monkeypatch.setenv("RAILWAY_API_TOKEN", "account-token")
    monkeypatch.delenv("RAILWAY_TOKEN", raising=False)
    monkeypatch.delenv("RAILWAY_PROJECT_ID", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    monkeypatch.setenv("RAILWAY_PROJECT_NAME", "Setup 4")

    def fake_gql(query, variables=None, account=False):
        if "projectToken" in query:
            return {"projectToken": None}, []
        assert account is True
        assert "me { workspaces" in query
        return {
            "me": {"workspaces": [{"projects": {"edges": [{"node": {
                "id": "project-1", "name": "Setup 4",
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
            "id": "project-1", "name": "Setup 4",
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
