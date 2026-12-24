#!/usr/bin/env python3
"""Complete read-only source-account snapshot for the Setup 4 migration.

All values stay in the temporary staging tree and are encrypted by the caller.
Stdout and the sanitized manifest contain names/counts/checksums only.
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
EXPECTED_PROJECT_ID = "e2cd7d66-3a11-4b46-857a-f5347cbcd918"
EXPECTED_PROJECT_NAME = "mon.setup"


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
            "User-Agent": "Setup4-pre-migration-backup/1.0",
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


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n")
    os.chmod(path, 0o600)


def edges(connection) -> list[dict]:
    return [(item or {}).get("node") or {}
            for item in ((connection or {}).get("edges") or [])]


def variables(project_id: str, environment_id: str,
              service_id: str | None, *, unrendered: bool) -> dict[str, str]:
    service_decl = "$s:String"
    extra = ",unrendered:true" if unrendered else ""
    query = (
        "query($p:String!,$e:String!," + service_decl + "){variables("
        "projectId:$p,environmentId:$e,serviceId:$s" + extra + ")}"
    )
    result = gql(query, {"p": project_id, "e": environment_id,
                         "s": service_id}).get("variables")
    if not isinstance(result, dict):
        raise RuntimeError("variables query did not return an object")
    return {str(key): "" if value is None else str(value)
            for key, value in result.items()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    root = Path(args.output).resolve()
    raw = root / "raw"
    reports = root / "reports"
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)

    me = gql("""query { me { id name email githubUsername githubProviderId
      providerAuths { edges { node { id provider email isAuthEnabled metadata userId } } }
      workspaces { id name projects { edges { node { id name } } } } } }""").get("me") or {}
    projects = [project for workspace in (me.get("workspaces") or [])
                for project in edges((workspace or {}).get("projects"))]
    if not any(project.get("id") == EXPECTED_PROJECT_ID
               and project.get("name") == EXPECTED_PROJECT_NAME
               for project in projects):
        raise RuntimeError("source account/project identity gate failed")
    dump(raw / "railway-account.json", me)

    project = gql("""query($p:String!){project(id:$p){id name createdAt workspaceId
      environments{edges{node{id name}}}
      volumes{edges{node{id name projectId}}}
      services{edges{node{id name createdAt icon
        serviceInstances{edges{node{environmentId source{repo image}
          latestDeployment{id status createdAt updatedAt deploymentStopped
            staticUrl canRedeploy canRollback meta}}}}}}}}}""",
                  {"p": EXPECTED_PROJECT_ID}).get("project") or {}
    if (project.get("id") != EXPECTED_PROJECT_ID
            or project.get("name") != EXPECTED_PROJECT_NAME):
        raise RuntimeError("exact project identity gate failed")
    dump(raw / "project.json", project)

    environments = edges(project.get("environments"))
    services = edges(project.get("services"))
    inventory: list[dict] = []
    prod_db_path = ""
    for environment in environments:
        environment_id = str(environment.get("id") or "")
        environment_name = str(environment.get("name") or "")
        shared_user = variables(EXPECTED_PROJECT_ID, environment_id, None,
                                unrendered=True)
        shared_resolved = variables(EXPECTED_PROJECT_ID, environment_id, None,
                                    unrendered=False)
        dump(raw / f"variables--{environment_name}--shared--unrendered.json",
             shared_user)
        dump(raw / f"variables--{environment_name}--shared--resolved.json",
             shared_resolved)
        for service in services:
            instances = [node for node in edges(service.get("serviceInstances"))
                         if node.get("environmentId") == environment_id]
            if not instances:
                continue
            service_id = str(service.get("id") or "")
            service_name = str(service.get("name") or "")
            user = variables(EXPECTED_PROJECT_ID, environment_id, service_id,
                             unrendered=True)
            resolved = variables(EXPECTED_PROJECT_ID, environment_id, service_id,
                                 unrendered=False)
            stem = f"{environment_name}--{service_name}"
            dump(raw / f"variables--{stem}--unrendered.json", user)
            dump(raw / f"variables--{stem}--resolved.json", resolved)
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
                           {"e": environment_id, "s": service_id}).get(
                               "serviceInstance") or {}
            dump(raw / f"service-instance--{stem}.json", instance)
            triggers = gql("""query($p:String!,$e:String!,$s:String!){deploymentTriggers(
              projectId:$p,environmentId:$e,serviceId:$s,first:100){edges{node{id
              projectId environmentId serviceId provider repository branch
              baseEnvironmentOverrideId validCheckSuites checkSuites}}}}""",
                           {"p": EXPECTED_PROJECT_ID, "e": environment_id,
                            "s": service_id}).get("deploymentTriggers") or {}
            dump(raw / f"deployment-triggers--{stem}.json", triggers)
            inventory.append({
                "environment_id": environment_id,
                "environment": environment_name,
                "service_id": service_id,
                "service": service_name,
                "user_variable_count": len(user),
                "resolved_variable_count": len(resolved),
                "latest_deployment": (instance.get("latestDeployment") or {}).get("id"),
                "latest_status": (instance.get("latestDeployment") or {}).get("status"),
                "trigger_count": len(edges(triggers)),
            })
            if (environment_name.lower() == "production"
                    and service_name == EXPECTED_PROJECT_NAME
                    and resolved.get("DATABASE_URL")):
                prod_db_path = str(
                    raw / f"variables--{stem}--resolved.json")
        history = gql("""query($p:String!,$e:String!){deployments(first:100,input:{
          projectId:$p,environmentId:$e}){edges{node{id status createdAt updatedAt
          deploymentStopped environmentId serviceId staticUrl canRedeploy canRollback meta}}}}""",
                      {"p": EXPECTED_PROJECT_ID,
                       "e": environment_id}).get("deployments") or {}
        dump(raw / f"deployments--{environment_name}.json", history)

    tokens = gql("""query($p:String!){projectTokens(projectId:$p,first:100){
      edges{node{id name environmentId}}}}""",
                 {"p": EXPECTED_PROJECT_ID}).get("projectTokens") or {}
    dump(raw / "project-token-metadata.json", tokens)

    hmac_key = secrets.token_bytes(32)
    fingerprints = {}
    for path in sorted(raw.glob("variables--*--unrendered.json")):
        values = json.loads(path.read_text())
        fingerprints[path.name] = {
            key: {
                "hmac_sha256": hmac.new(hmac_key, str(value).encode(),
                                         hashlib.sha256).hexdigest(),
                "length": len(str(value)),
                "empty": str(value) == "",
            }
            for key, value in sorted(values.items())
        }
    dump(raw / "variable-fingerprint-key.json",
         {"hex": hmac_key.hex()})
    dump(reports / "variable-fingerprints.json", fingerprints)
    manifest = {
        "contract": "SETUP4_COMPLETE_PRE_MIGRATION_BACKUP_V1",
        "source_project_id": EXPECTED_PROJECT_ID,
        "source_project": EXPECTED_PROJECT_NAME,
        "environment_count": len(environments),
        "service_count": len(services),
        "volume_count": len(edges(project.get("volumes"))),
        "inventory": inventory,
        "provider_auth_count": len(edges(me.get("providerAuths"))),
        "project_token_count": len(edges(tokens)),
        "production_database_variable_file": Path(prod_db_path).name,
        "value_material_in_manifest": False,
    }
    if not prod_db_path:
        raise RuntimeError("production DATABASE_URL was not captured")
    dump(reports / "manifest-sanitized.json", manifest)
    print("backup_inventory=PASS")
    print(f"environments={len(environments)} services={len(services)} "
          f"volumes={manifest['volume_count']} pairs={len(inventory)}")
    for item in inventory:
        print(f"pair={item['environment']}/{item['service']} "
              f"user_variables={item['user_variable_count']} "
              f"resolved_variables={item['resolved_variable_count']} "
              f"status={item['latest_status']}")


if __name__ == "__main__":
    main()
