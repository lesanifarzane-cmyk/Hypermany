#!/usr/bin/env python3
"""Identity-locked, read-only snapshot of the current Setup 4 Railway target.

Secret values are written only below --output with mode 0600. Stdout contains
counts and immutable identities, never values. The caller must encrypt and
remove the staging tree before uploading any artifact.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import urllib.error
import urllib.request

API = "https://backboard.railway.com/graphql/v2"


def gql(query: str, variables: dict | None = None) -> dict:
    token = os.environ.get("RAILWAY_API_TOKEN", "").strip()
    if not token:
        raise RuntimeError("RAILWAY_API_TOKEN is required")
    request = urllib.request.Request(
        API,
        data=json.dumps({"query": query, "variables": variables or {}}).encode(),
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "User-Agent": "setup4-current-migration-backup/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except Exception:
            raise RuntimeError(f"Railway API HTTP {exc.code}") from None
    errors = body.get("errors") or []
    if errors:
        raise RuntimeError(" | ".join(
            str((item or {}).get("message") or "GraphQL error")[:300]
            for item in errors[:3]))
    return body.get("data") or {}


def edges(connection) -> list[dict]:
    return [(edge or {}).get("node") or {}
            for edge in ((connection or {}).get("edges") or [])]


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def variable_map(project_id: str, environment_id: str,
                 service_id: str | None, *, unrendered: bool) -> dict[str, str]:
    extra = ",unrendered:true" if unrendered else ""
    query = ("query($p:String!,$e:String!,$s:String){variables("
             "projectId:$p,environmentId:$e,serviceId:$s" + extra + ")}")
    values = gql(query, {"p": project_id, "e": environment_id,
                         "s": service_id}).get("variables")
    if not isinstance(values, dict):
        raise RuntimeError("variables query did not return an object")
    return {str(key): "" if value is None else str(value)
            for key, value in values.items()}


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--manifest", default="ops/railway/env_mon_setup.manifest.json")
    args = parser.parse_args()

    project_id = required("RAILWAY_PROJECT_ID")
    environment_id = required("RAILWAY_ENVIRONMENT_ID")
    service_id = required("RAILWAY_SERVICE_ID")
    expected_project = os.environ.get("RAILWAY_PROJECT_NAME", "Setup 4").strip()
    expected_environment = os.environ.get("RAILWAY_ENVIRONMENT_NAME", "production").strip()
    expected_service = os.environ.get("RAILWAY_SERVICE_NAME", "Setup 4").strip()

    root = Path(args.output).resolve()
    raw = root / "raw"
    reports = root / "reports"
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    expected_keys = set(manifest.get("keys") or [])
    expected_count = int(manifest.get("user_managed_variable_count") or 0)
    if expected_count <= 0 or len(expected_keys) != expected_count:
        raise RuntimeError("repository variable manifest count/key contract is inconsistent")

    account = gql("""query { me { id name
      workspaces { id name projects { edges { node { id name } } } } } }""").get("me") or {}
    owned = [project for workspace in (account.get("workspaces") or [])
             for project in edges((workspace or {}).get("projects"))]
    if not any(project.get("id") == project_id
               and project.get("name") == expected_project for project in owned):
        raise RuntimeError("source account/project identity gate failed")
    dump(raw / "account-inventory.json", account)

    project = gql("""query($p:String!){project(id:$p){id name createdAt workspaceId
      environments{edges{node{id name}}}
      volumes{edges{node{id name projectId}}}
      services{edges{node{id name createdAt icon
        serviceInstances{edges{node{environmentId source{repo image}
          latestDeployment{id status createdAt updatedAt deploymentStopped
            staticUrl canRedeploy canRollback meta}}}}}}}}}""",
                  {"p": project_id}).get("project") or {}
    if project.get("id") != project_id or project.get("name") != expected_project:
        raise RuntimeError("exact project identity gate failed")
    environments = edges(project.get("environments"))
    services = edges(project.get("services"))
    environment = next((row for row in environments
                        if row.get("id") == environment_id
                        and row.get("name") == expected_environment), None)
    service = next((row for row in services
                    if row.get("id") == service_id
                    and row.get("name") == expected_service), None)
    if not environment or not service:
        raise RuntimeError("environment/service identity gate failed")
    dump(raw / "project.json", project)

    instance = gql("""query($e:String!,$s:String!){serviceInstance(
      environmentId:$e,serviceId:$s){id environmentId serviceId serviceName
      source{repo image} builder buildCommand startCommand rootDirectory
      dockerfilePath railwayConfigFile numReplicas region sleepApplication
      cronSchedule watchPatterns restartPolicyType restartPolicyMaxRetries
      healthcheckType healthcheckPath healthcheckCommand healthcheckTimeout
      overlapSeconds drainingSeconds preDeployCommand preDeployTimeoutSeconds
      upstreamUrl ipv6EgressEnabled domains{serviceDomains{id domain}
      customDomains{id domain}} latestDeployment{id status createdAt updatedAt
      deploymentStopped staticUrl canRedeploy canRollback meta}}}""",
                   {"e": environment_id, "s": service_id}).get("serviceInstance") or {}
    if (instance.get("environmentId") != environment_id
            or instance.get("serviceId") != service_id
            or instance.get("serviceName") != expected_service):
        raise RuntimeError("service instance identity gate failed")
    dump(raw / "service-instance.json", instance)

    user_values = variable_map(project_id, environment_id, service_id,
                               unrendered=True)
    resolved_values = variable_map(project_id, environment_id, service_id,
                                   unrendered=False)
    if set(user_values) != expected_keys or len(user_values) != expected_count:
        missing = sorted(expected_keys - set(user_values))
        extra = sorted(set(user_values) - expected_keys)
        raise RuntimeError(f"variable contract mismatch missing={missing} extra={extra}")
    for key in manifest.get("protected_value_keys") or []:
        if not str(resolved_values.get(key) or ""):
            raise RuntimeError(f"protected variable {key} is empty")
    dump(raw / "variables-production-service-unrendered.json", user_values)
    dump(raw / "variables-production-service-resolved.json", resolved_values)
    dump(raw / "variables-production-shared-unrendered.json",
         variable_map(project_id, environment_id, None, unrendered=True))
    dump(raw / "variables-production-shared-resolved.json",
         variable_map(project_id, environment_id, None, unrendered=False))

    triggers = gql("""query($p:String!,$e:String!,$s:String!){deploymentTriggers(
      projectId:$p,environmentId:$e,serviceId:$s,first:100){edges{node{id
      projectId environmentId serviceId provider repository branch
      baseEnvironmentOverrideId validCheckSuites checkSuites}}}}""",
                   {"p": project_id, "e": environment_id,
                    "s": service_id}).get("deploymentTriggers") or {}
    dump(raw / "deployment-triggers.json", triggers)

    deployments = gql("""query($p:String!,$e:String!){deployments(first:100,input:{
      projectId:$p,environmentId:$e}){edges{node{id status createdAt updatedAt
      deploymentStopped environmentId serviceId staticUrl canRedeploy canRollback meta}}}}""",
                      {"p": project_id,
                       "e": environment_id}).get("deployments") or {}
    dump(raw / "deployments-production.json", deployments)

    token_metadata = gql("""query($p:String!){projectTokens(projectId:$p,first:100){
      edges{node{id name environmentId}}}}""",
                         {"p": project_id}).get("projectTokens") or {}
    dump(raw / "project-token-metadata.json", token_metadata)

    hmac_key = secrets.token_bytes(32)
    fingerprints = {
        key: {
            "hmac_sha256": hmac.new(hmac_key, value.encode(),
                                     hashlib.sha256).hexdigest(),
            "length": len(value),
            "empty": value == "",
        }
        for key, value in sorted(user_values.items())
    }
    dump(raw / "variable-fingerprint-key.json", {"hex": hmac_key.hex()})
    dump(reports / "variable-fingerprints.json", fingerprints)

    result = {
        "contract": "SETUP4_CURRENT_SECURE_MIGRATION_BACKUP_V1",
        "source_project_id": project_id,
        "source_project": expected_project,
        "source_environment_id": environment_id,
        "source_environment": expected_environment,
        "source_service_id": service_id,
        "source_service": expected_service,
        "user_variable_count": len(user_values),
        "resolved_variable_count": len(resolved_values),
        "protected_values_present": True,
        "volume_count": len(edges(project.get("volumes"))),
        "trigger_count": len(edges(triggers)),
        "deployment_count_captured": len(edges(deployments)),
        "latest_deployment_id": (instance.get("latestDeployment") or {}).get("id"),
        "latest_deployment_status": (instance.get("latestDeployment") or {}).get("status"),
        "source_repository": (instance.get("source") or {}).get("repo"),
        "source_image": (instance.get("source") or {}).get("image"),
        "value_material_in_manifest": False,
    }
    dump(reports / "manifest-sanitized.json", result)
    print("current_migration_backup_inventory=PASS")
    print(f"project={expected_project} environment={expected_environment} "
          f"service={expected_service} variables={len(user_values)} "
          f"volumes={result['volume_count']} triggers={result['trigger_count']} "
          f"latest_status={result['latest_deployment_status']}")


if __name__ == "__main__":
    main()
