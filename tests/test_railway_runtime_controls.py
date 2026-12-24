import json
from pathlib import Path

import pytest

from ops.railway import set_release_runtime_controls as controls


ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / "ops" / "railway"
EXPECTED_VALUES = {
    "GEMINI_ADVISOR_ENABLED": "0",
    "SPOT_ENGINE_ENABLED": "0",
    "TECHCLASSIC_PATTERN_TFS": "30m,1h,2h,4h",
    "SMART_MONEY_PUBLICATION_PAUSED": "0",
}


def test_release_runtime_controls_are_part_of_the_exact_95_key_manifest():
    manifest = json.loads((OPS / "env_mon_setup.manifest.json").read_text())
    keys = set(manifest["keys"])
    assert manifest["user_managed_variable_count"] == 95
    assert manifest["reference_nonsecret_count"] == 88
    assert len(keys) == 95
    assert manifest["release_runtime_control_values"] == EXPECTED_VALUES
    assert set(EXPECTED_VALUES).issubset(keys)
    assert not (set(EXPECTED_VALUES) & set(manifest["protected_value_keys"]))
    assert controls._manifest() == (keys, keys - set(EXPECTED_VALUES))


def test_exact_target_resolution_binds_project_environment_and_service(monkeypatch):
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "project-1")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "environment-1")
    monkeypatch.setenv("RAILWAY_SERVICE_ID", "service-1")

    def fake_gql(query, variables=None, account=False):
        assert account is True
        assert "project(id:$id)" in query
        assert variables == {"id": "project-1"}
        return {"project": {
            "id": "project-1",
            "name": "Setup 4",
            "environments": {"edges": [
                {"node": {"id": "environment-1", "name": "production"}},
            ]},
            "services": {"edges": [
                {"node": {"id": "service-1", "name": "Setup 4"}},
            ]},
        }}, []

    monkeypatch.setattr(controls.rw_api, "gql", fake_gql)
    assert controls._resolve_exact_target() == (
        "project-1", "environment-1", "service-1")


def test_exact_target_resolution_rejects_wrong_environment(monkeypatch):
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "project-1")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "environment-1")
    monkeypatch.setenv("RAILWAY_SERVICE_ID", "service-1")
    monkeypatch.setattr(
        controls.rw_api, "gql",
        lambda *_args, **_kwargs: ({"project": {
            "id": "project-1",
            "name": "Setup 4",
            "environments": {"edges": [
                {"node": {"id": "environment-1", "name": "staging"}},
            ]},
            "services": {"edges": [
                {"node": {"id": "service-1", "name": "Setup 4"}},
            ]},
        }}, []))
    with pytest.raises(SystemExit, match="exact production"):
        controls._resolve_exact_target()


def test_guarded_update_adds_only_three_controls_and_preserves_deployment(
        monkeypatch, tmp_path):
    _final, legacy = controls._manifest()
    before = {key: f"unchanged-{key}" for key in legacy}
    after = {**before, **EXPECTED_VALUES}
    reads = iter((before, after))
    calls = []

    monkeypatch.setenv("RAILWAY_RUNTIME_CONTROLS_CONFIRM", controls.CONFIRMATION)
    monkeypatch.setenv("RAILWAY_API_TOKEN", "account-token")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REF_NAME", "release")
    proof_output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(proof_output))
    monkeypatch.setattr(
        controls, "_resolve_exact_target",
        lambda: ("project-1", "environment-1", "service-1"))
    monkeypatch.setattr(controls, "_read_variables", lambda *_args: next(reads))
    monkeypatch.setattr(
        controls, "_latest_deployment",
        lambda *_args: {"id": "deployment-1", "status": "SUCCESS"})

    def fake_gql(query, variables=None, account=False):
        calls.append((query, variables, account))
        return {"variableCollectionUpsert": True}, []

    monkeypatch.setattr(controls.rw_api, "gql", fake_gql)
    assert controls.main() == 0

    assert len(calls) == 1 and calls[0][2] is True
    payload = calls[0][1]["i"]
    assert payload["projectId"] == "project-1"
    assert payload["environmentId"] == "environment-1"
    assert payload["serviceId"] == "service-1"
    assert payload["variables"] == EXPECTED_VALUES
    assert payload["replace"] is False
    assert payload["skipDeploys"] is True
    assert {key: after[key] for key in legacy} == before
    proof = proof_output.read_text()
    assert "runtime_controls_deployment_id=deployment-1" in proof
    assert "runtime_controls_variable_count=95" in proof
    assert "runtime_controls_mode=updated" in proof


def test_guarded_update_is_idempotent_when_values_are_already_exact(
        monkeypatch, tmp_path):
    final, _legacy = controls._manifest()
    before = {key: f"unchanged-{key}" for key in final}
    before.update(EXPECTED_VALUES)
    calls = []

    monkeypatch.setenv("RAILWAY_RUNTIME_CONTROLS_CONFIRM", controls.CONFIRMATION)
    monkeypatch.setenv("RAILWAY_API_TOKEN", "account-token")
    monkeypatch.setenv("GITHUB_REF_NAME", "release")
    monkeypatch.setattr(
        controls, "_resolve_exact_target",
        lambda: ("project-1", "environment-1", "service-1"))
    monkeypatch.setattr(controls, "_read_variables", lambda *_args: dict(before))
    monkeypatch.setattr(
        controls, "_latest_deployment",
        lambda *_args: {"id": "deployment-1", "status": "SUCCESS"})
    monkeypatch.setattr(
        controls.rw_api, "gql",
        lambda *args, **kwargs: calls.append((args, kwargs)) or ({}, []))
    proof_output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(proof_output))

    assert controls.main() == 0
    assert calls == []
    assert "runtime_controls_variable_count=95" in proof_output.read_text()
    assert "runtime_controls_mode=already-exact" in proof_output.read_text()


def test_guard_refuses_unreviewed_variable_sets_before_mutation(monkeypatch):
    _final, legacy = controls._manifest()
    before = {key: f"unchanged-{key}" for key in legacy}
    before["UNREVIEWED_KEY"] = "must-not-be-touched"
    calls = []

    monkeypatch.setenv("RAILWAY_RUNTIME_CONTROLS_CONFIRM", controls.CONFIRMATION)
    monkeypatch.setenv("RAILWAY_API_TOKEN", "account-token")
    monkeypatch.setenv("GITHUB_REF_NAME", "release")
    monkeypatch.setattr(
        controls, "_resolve_exact_target",
        lambda: ("project-1", "environment-1", "service-1"))
    monkeypatch.setattr(controls, "_read_variables", lambda *_args: before)
    monkeypatch.setattr(
        controls.rw_api, "gql",
        lambda *args, **kwargs: calls.append((args, kwargs)) or ({}, []))

    with pytest.raises(SystemExit, match="exact legacy/final manifest"):
        controls.main()
    assert calls == []


def test_deploy_workflow_applies_controls_only_after_exact_destination_preflight():
    workflow = (ROOT / ".github/workflows/railway-deploy.yml").read_text()
    preflight = workflow.index("- name: validate exact disconnected Setup 4 destination")
    apply = workflow.index("- name: apply exact 95-key release runtime controls without deploying")
    upload = workflow.index("- name: upload this exact checkout once without a GitHub provider")
    assert preflight < apply < upload
    assert "if: steps.request.outputs.confirm == 'DEPLOY'" in workflow[apply:upload]
    assert "python3 ops/railway/set_release_runtime_controls.py" in workflow[apply:upload]
    script = (OPS / "set_release_runtime_controls.py").read_text()
    assert '"skipDeploys": True' in script
    assert '"replace": False' in script
    assert "RUNTIME_CONTROL_COUNT" in workflow
    assert "release_runtime_controls=exact" in workflow
