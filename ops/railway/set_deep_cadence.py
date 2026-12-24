#!/usr/bin/env python3
"""Guarded production-only update for the two deep-scan cadence variables.

This is intentionally not a generic variable editor. It can change exactly
TIER_DEEP_MINUTES and TIER_SPOT_DEEP_MINUTES to 15, with skipDeploys=true,
a full identity/name-set check, and a post-write proof that every unrelated
variable and the latest deployment stayed unchanged.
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
CONFIRMATION = "SET-DEEP-CADENCE-15"
UPDATES = {
    "TIER_DEEP_MINUTES": "15",
    "TIER_SPOT_DEEP_MINUTES": "15",
}
_ALLOWED_PRIOR = {"15", "60"}
# Railway's variables query returns the 93 user-managed keys plus these
# platform-injected runtime identities. They are not part of the mutable
# collection/manifest, but their exact names and values are still frozen in the
# pre/post comparison so no broad ``RAILWAY_*`` exemption can hide drift.
RAILWAY_INJECTED_KEYS = {
    "RAILWAY_ENVIRONMENT",
    "RAILWAY_ENVIRONMENT_ID",
    "RAILWAY_ENVIRONMENT_NAME",
    "RAILWAY_PRIVATE_DOMAIN",
    "RAILWAY_PROJECT_ID",
    "RAILWAY_PROJECT_NAME",
    "RAILWAY_PUBLIC_DOMAIN",
    "RAILWAY_SERVICE_ID",
    "RAILWAY_SERVICE_SETUP_4_URL",
    "RAILWAY_SERVICE_NAME",
    "RAILWAY_STATIC_URL",
}
_VARS_QUERY = (
    "query($p:String!,$e:String!,$s:String){variables("
    "projectId:$p,environmentId:$e,serviceId:$s)}"
)
_DEPLOY_QUERY = (
    "query($e:String!,$s:String!){serviceInstance("
    "environmentId:$e,serviceId:$s){latestDeployment{id status createdAt}}}"
)


def _must(data, errors, label: str):
    if errors:
        raise SystemExit(f"{label} failed: {' | '.join(errors[:3])}")
    if data is None:
        raise SystemExit(f"{label} returned no data")
    return data


def _emit_proof_outputs(deployment_id: str, mode: str) -> None:
    """Expose only non-secret proof fields to the enclosing Actions step."""
    path = os.getenv("GITHUB_OUTPUT", "").strip()
    if not path:
        return
    safe_id = str(deployment_id or "").replace("\n", "")
    safe_mode = str(mode or "").replace("\n", "")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"cadence_deployment_id={safe_id}\n")
        handle.write(f"cadence_mode={safe_mode}\n")


def _read_variables(project_id: str, environment_id: str,
                    service_id: str) -> dict[str, str]:
    data, errors = rw_api.gql(
        _VARS_QUERY,
        {"p": project_id, "e": environment_id, "s": service_id},
        account=True,
    )
    values = _must(data, errors, "variable read").get("variables")
    if not isinstance(values, dict) or not values:
        raise SystemExit("variable read returned an empty/non-object collection")
    return {str(key): str(value) for key, value in values.items()}


def _latest_deployment(environment_id: str, service_id: str) -> dict:
    data, errors = rw_api.gql(
        _DEPLOY_QUERY, {"e": environment_id, "s": service_id}, account=True)
    instance = _must(data, errors, "deployment identity read").get("serviceInstance") or {}
    return dict(instance.get("latestDeployment") or {})


def _resolve_exact_target() -> tuple[str, str, str]:
    project_id, environment_id = rw_api.ids(EXPECTED_ENVIRONMENT)
    if not project_id or not environment_id:
        raise SystemExit("production project/environment did not resolve")
    query = (
        "query($id:String!){project(id:$id){id name "
        "environments{edges{node{id name}}} services{edges{node{id name}}}}}"
    )
    data, errors = rw_api.gql(query, {"id": project_id}, account=True)
    project = _must(data, errors, "target inventory").get("project") or {}
    if project.get("name") != EXPECTED_PROJECT:
        raise SystemExit("refusing cadence update: project is not Setup 4")
    environments = [edge.get("node") or {}
                    for edge in (project.get("environments") or {}).get("edges") or []]
    matches = [env for env in environments
               if env.get("id") == environment_id
               and env.get("name") == EXPECTED_ENVIRONMENT]
    if len(matches) != 1:
        raise SystemExit("refusing cadence update: environment is not exact production")
    services = [edge.get("node") or {}
                for edge in (project.get("services") or {}).get("edges") or []]
    matches = [service for service in services
               if service.get("name") == EXPECTED_SERVICE]
    if len(matches) != 1 or not matches[0].get("id"):
        raise SystemExit("refusing cadence update: Setup 4 service did not resolve uniquely")
    return str(project_id), str(environment_id), str(matches[0]["id"])


def main() -> int:
    if os.getenv("RAILWAY_CADENCE_CONFIRM", "") != CONFIRMATION:
        raise SystemExit(f"exact confirmation {CONFIRMATION} is required")
    if os.getenv("GITHUB_ACTIONS") and os.getenv("GITHUB_REF_NAME") != "release":
        raise SystemExit("production cadence update is release-branch only")
    if not os.getenv("RAILWAY_API_TOKEN", "").strip():
        raise SystemExit("RAILWAY_API_TOKEN is required for the guarded mutation")

    project_id, environment_id, service_id = _resolve_exact_target()
    before = _read_variables(project_id, environment_id, service_id)
    manifest = json.loads(
        Path(__file__).with_name("env_mon_setup.manifest.json").read_text(encoding="utf-8"))
    expected_names = set(manifest.get("keys") or [])
    expected_count = int(manifest.get("user_managed_variable_count") or 0)
    actual_names = set(before)
    allowed_name_sets = {
        frozenset(expected_names),
        frozenset(expected_names | RAILWAY_INJECTED_KEYS),
    }
    if (len(expected_names) != expected_count
            or frozenset(actual_names) not in allowed_name_sets):
        missing = ",".join(sorted(expected_names - actual_names)) or "-"
        extra = ",".join(sorted(actual_names - expected_names)) or "-"
        raise SystemExit(
            "refusing cadence update: production variable names no longer match "
            f"the exact {expected_count}-key user manifest plus the exact Railway runtime allowlist; "
            f"actual_count={len(actual_names)}; missing={missing}; extra={extra}")
    for key in UPDATES:
        if before.get(key) not in _ALLOWED_PRIOR:
            raise SystemExit(
                f"refusing cadence update: {key} has unexpected prior value")

    deployment_before = _latest_deployment(environment_id, service_id)
    if not deployment_before.get("id"):
        raise SystemExit("refusing cadence update: active deployment identity is empty")
    if all(before.get(key) == value for key, value in UPDATES.items()):
        _emit_proof_outputs(str(deployment_before["id"]), "already-15")
        print(f"cadence already 15/15; identity and {expected_count}-key manifest verified; no mutation")
        return 0

    mutation = (
        "mutation($i:VariableCollectionUpsertInput!){"
        "variableCollectionUpsert(input:$i)}"
    )
    data, errors = rw_api.gql(
        mutation,
        {"i": {
            "projectId": project_id,
            "environmentId": environment_id,
            "serviceId": service_id,
            "replace": False,
            "skipDeploys": True,
            "variables": UPDATES,
        }},
        account=True,
    )
    result = _must(data, errors, "cadence mutation").get("variableCollectionUpsert")
    if result is not True:
        raise SystemExit("cadence mutation was not acknowledged")

    after = _read_variables(project_id, environment_id, service_id)
    if set(after) != set(before) or len(after) != len(before):
        raise SystemExit("post-write proof failed: variable name set/count changed")
    unrelated = set(before) - set(UPDATES)
    if any(after.get(key) != before.get(key) for key in unrelated):
        raise SystemExit("post-write proof failed: an unrelated variable changed")
    if any(after.get(key) != value for key, value in UPDATES.items()):
        raise SystemExit("post-write proof failed: cadence is not exactly 15/15")

    deployment_after = _latest_deployment(environment_id, service_id)
    if deployment_after.get("id") != deployment_before.get("id"):
        raise SystemExit("post-write proof failed: skipDeploys did not preserve deployment id")
    _emit_proof_outputs(str(deployment_after.get("id") or ""), "updated")
    print("validated target: Setup 4/production")
    print("TIER_DEEP_MINUTES: 60/15-compatible prior -> 15")
    print("TIER_SPOT_DEEP_MINUTES: 60/15-compatible prior -> 15")
    print(f"{expected_count} user variables and exact Railway runtime keys preserved; "
          "unrelated values unchanged; deployment id unchanged")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
