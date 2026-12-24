#!/usr/bin/env python3
"""Apply the exact release runtime controls to Setup 4/production.

This is deliberately limited to three non-secret values. It validates the
project/environment/service identity and exact pre/post variable-name sets,
merges only the allowlisted keys with skipDeploys=true, and proves that all
unrelated values plus the active deployment identity remain unchanged.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from ops.railway import rw_api

EXPECTED_PROJECT = "Setup 4"
EXPECTED_ENVIRONMENT = "production"
EXPECTED_SERVICE = "Setup 4"
CONFIRMATION = "SET-RELEASE-RUNTIME-CONTROLS"
CONTROL_VALUES = {
    "GEMINI_ADVISOR_ENABLED": "0",
    "SPOT_ENGINE_ENABLED": "0",
    "TECHCLASSIC_PATTERN_TFS": "30m,1h,2h,4h",
    "SMART_MONEY_PUBLICATION_PAUSED": "0",
}

_PROJECT_QUERY = (
    "query($id:String!){project(id:$id){id name "
    "environments{edges{node{id name}}} services{edges{node{id name}}}}}"
)
_VARIABLES_QUERY = (
    "query($p:String!,$e:String!,$s:String){variables("
    "projectId:$p,environmentId:$e,serviceId:$s,unrendered:true)}"
)
_DEPLOYMENT_QUERY = (
    "query($e:String!,$s:String!){serviceInstance("
    "environmentId:$e,serviceId:$s){latestDeployment{id status createdAt}}}"
)
_MUTATION = (
    "mutation($i:VariableCollectionUpsertInput!){"
    "variableCollectionUpsert(input:$i)}"
)


def _must(data, errors, label: str):
    if errors:
        raise SystemExit(f"{label} failed: {' | '.join(errors[:3])}")
    if data is None:
        raise SystemExit(f"{label} returned no data")
    return data


def _manifest() -> tuple[set[str], set[str]]:
    path = _ROOT / "ops" / "railway" / "env_mon_setup.manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    expected_keys = set(manifest.get("keys") or [])
    values = manifest.get("release_runtime_control_values") or {}
    expected_count = int(manifest.get("user_managed_variable_count") or 0)
    if (values != CONTROL_VALUES
            or expected_count != 95
            or len(expected_keys) != expected_count
            or not set(CONTROL_VALUES).issubset(expected_keys)):
        raise SystemExit("refusing runtime-control update: reviewed 95-key manifest is inconsistent")
    return expected_keys, expected_keys - set(CONTROL_VALUES)


def _resolve_exact_target() -> tuple[str, str, str]:
    project_id = os.getenv("RAILWAY_PROJECT_ID", "").strip()
    environment_id = os.getenv("RAILWAY_ENVIRONMENT_ID", "").strip()
    service_id = os.getenv("RAILWAY_SERVICE_ID", "").strip()
    if not all((project_id, environment_id, service_id)):
        raise SystemExit("refusing runtime-control update: Railway identity variables are incomplete")

    data, errors = rw_api.gql(_PROJECT_QUERY, {"id": project_id}, account=True)
    project = (_must(data, errors, "target inventory").get("project") or {})
    if project.get("id") != project_id or project.get("name") != EXPECTED_PROJECT:
        raise SystemExit("refusing runtime-control update: project is not exact Setup 4")

    environments = [edge.get("node") or {}
                    for edge in (project.get("environments") or {}).get("edges") or []]
    if sum(node.get("id") == environment_id
           and node.get("name") == EXPECTED_ENVIRONMENT
           for node in environments) != 1:
        raise SystemExit("refusing runtime-control update: environment is not exact production")

    services = [edge.get("node") or {}
                for edge in (project.get("services") or {}).get("edges") or []]
    if sum(node.get("id") == service_id
           and node.get("name") == EXPECTED_SERVICE
           for node in services) != 1:
        raise SystemExit("refusing runtime-control update: service is not exact Setup 4")
    if sum(node.get("name") == EXPECTED_SERVICE for node in services) != 1:
        raise SystemExit("refusing runtime-control update: Setup 4 service is not unique")
    return project_id, environment_id, service_id


def _read_variables(project_id: str, environment_id: str,
                    service_id: str) -> dict[str, str]:
    data, errors = rw_api.gql(
        _VARIABLES_QUERY,
        {"p": project_id, "e": environment_id, "s": service_id},
        account=True,
    )
    values = _must(data, errors, "variable read").get("variables")
    if not isinstance(values, dict) or not values:
        raise SystemExit("variable read returned an empty/non-object collection")
    return {str(key): str(value) for key, value in values.items()}


def _latest_deployment(environment_id: str, service_id: str) -> dict:
    data, errors = rw_api.gql(
        _DEPLOYMENT_QUERY, {"e": environment_id, "s": service_id}, account=True)
    instance = _must(data, errors, "deployment identity read").get("serviceInstance") or {}
    return dict(instance.get("latestDeployment") or {})


def _emit(deployment_id: str, count: int, mode: str) -> None:
    path = os.getenv("GITHUB_OUTPUT", "").strip()
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"runtime_controls_deployment_id={deployment_id}\n")
        handle.write(f"runtime_controls_variable_count={int(count)}\n")
        handle.write(f"runtime_controls_mode={mode}\n")


def main() -> int:
    if os.getenv("RAILWAY_RUNTIME_CONTROLS_CONFIRM", "") != CONFIRMATION:
        raise SystemExit(f"exact confirmation {CONFIRMATION} is required")
    if os.getenv("GITHUB_ACTIONS") and os.getenv("GITHUB_REF_NAME") != "release":
        raise SystemExit("runtime-control update is release-branch only")
    if not os.getenv("RAILWAY_API_TOKEN", "").strip():
        raise SystemExit("RAILWAY_API_TOKEN is required for the guarded mutation")

    final_keys, legacy_keys = _manifest()
    project_id, environment_id, service_id = _resolve_exact_target()
    before = _read_variables(project_id, environment_id, service_id)
    actual_keys = set(before)
    if actual_keys not in (legacy_keys, final_keys):
        missing = ",".join(sorted(final_keys - actual_keys)) or "-"
        extra = ",".join(sorted(actual_keys - final_keys)) or "-"
        raise SystemExit(
            "refusing runtime-control update: variable names do not match the "
            f"exact legacy/final manifest; actual_count={len(actual_keys)} "
            f"missing={missing} extra={extra}")

    deployment_before = _latest_deployment(environment_id, service_id)
    deployment_id = str(deployment_before.get("id") or "")
    if not deployment_id and not (
            actual_keys == final_keys
            and all(before.get(key) == value for key, value in CONTROL_VALUES.items())):
        # First release onto a never-deployed service: a no-op is safe only
        # when the exact final variables are already present.
        raise SystemExit("refusing runtime-control update: active deployment identity is empty")

    already_exact = (
        actual_keys == final_keys
        and all(before.get(key) == value for key, value in CONTROL_VALUES.items())
    )
    if already_exact:
        after = before
        mode = "already-exact"
    else:
        data, errors = rw_api.gql(
            _MUTATION,
            {"i": {
                "projectId": project_id,
                "environmentId": environment_id,
                "serviceId": service_id,
                "replace": False,
                "skipDeploys": True,
                "variables": CONTROL_VALUES,
            }},
            account=True,
        )
        result = _must(data, errors, "runtime-control mutation").get(
            "variableCollectionUpsert")
        if result is not True:
            raise SystemExit("runtime-control mutation was not acknowledged")
        after = _read_variables(project_id, environment_id, service_id)
        mode = "updated"

    if set(after) != final_keys or len(after) != 95:
        raise SystemExit("post-write proof failed: final variable name set is not exact")
    if any(after.get(key) != value for key, value in CONTROL_VALUES.items()):
        raise SystemExit("post-write proof failed: release runtime controls are not exact")
    unrelated = set(before) - set(CONTROL_VALUES)
    if any(after.get(key) != before.get(key) for key in unrelated):
        raise SystemExit("post-write proof failed: an unrelated variable changed")

    deployment_after = _latest_deployment(environment_id, service_id)
    if str(deployment_after.get("id") or "") != deployment_id:
        raise SystemExit("post-write proof failed: skipDeploys changed the deployment identity")

    _emit(deployment_id, len(after), mode)
    print("runtime_controls=exact")
    print("target=Setup 4/production")
    print("SPOT_ENGINE_ENABLED=0 GEMINI_ADVISOR_ENABLED=0")
    print("TECHCLASSIC_PATTERN_TFS=30m,1h,2h,4h")
    print("variables=93 unrelated_values=unchanged skip_deploys=true deployment_id_unchanged=true")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
