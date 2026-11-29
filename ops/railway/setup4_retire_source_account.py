#!/usr/bin/env python3
"""Irreversibly retire the exact legacy Railway account after backup proof.

The script refuses to operate unless the account owns exactly the expected
single project and exactly one enabled GitHub provider authorization.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

API = "https://backboard.railway.com/graphql/v2"
PROJECT_ID = "e2cd7d66-3a11-4b46-857a-f5347cbcd918"
PROJECT_NAME = "mon.setup"
CONFIRMATION = "RETIRE-OLD-RAILWAY-FOR-SETUP4"


def gql(query: str, variables: dict | None = None, *, allow_auth_loss=False):
    token = os.environ.get("RAILWAY_API_TOKEN", "").strip()
    request = urllib.request.Request(
        API,
        data=json.dumps({"query": query, "variables": variables or {}}).encode(),
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "User-Agent": "Setup4-source-retirement/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except Exception:
            if allow_auth_loss:
                return None, [f"HTTP {exc.code}"]
            raise RuntimeError(f"Railway API HTTP {exc.code}") from None
    errors = body.get("errors") or []
    if errors and not allow_auth_loss:
        raise RuntimeError(" | ".join(
            str((item or {}).get("message") or "GraphQL error")[:300]
            for item in errors[:3]))
    return body.get("data") or {}, [str((item or {}).get("message") or "")
                                    for item in errors]


def edges(connection) -> list[dict]:
    return [(item or {}).get("node") or {}
            for item in ((connection or {}).get("edges") or [])]


def main() -> None:
    if os.environ.get("SETUP4_RETIRE_CONFIRM", "") != CONFIRMATION:
        raise SystemExit("exact retirement confirmation is absent")
    if not os.environ.get("RAILWAY_API_TOKEN", "").strip():
        raise SystemExit("RAILWAY_API_TOKEN is absent")

    before, _ = gql("""query { me { id name email githubUsername githubProviderId
      providerAuths { edges { node { id provider isAuthEnabled userId } } }
      workspaces { id name projects { edges { node { id name } } } } } }""")
    me = before.get("me") or {}
    projects = [project for workspace in (me.get("workspaces") or [])
                for project in edges((workspace or {}).get("projects"))]
    if [(project.get("id"), project.get("name")) for project in projects] != [
            (PROJECT_ID, PROJECT_NAME)]:
        raise RuntimeError("refusing retirement: account does not own exactly mon.setup")
    auths = edges(me.get("providerAuths"))
    github_auths = [auth for auth in auths
                    if str(auth.get("provider") or "").lower() == "github"]
    if len(auths) != 1 or len(github_auths) != 1 \
            or not github_auths[0].get("isAuthEnabled"):
        raise RuntimeError("refusing retirement: exact GitHub authorization not found")

    project_data, _ = gql("""query($p:String!){project(id:$p){id name
      environments{edges{node{id name}}}
      services{edges{node{id name serviceInstances{edges{node{environmentId
        latestDeployment{id status deploymentStopped}}}}}}}}}""", {"p": PROJECT_ID})
    project = project_data.get("project") or {}
    if project.get("id") != PROJECT_ID or project.get("name") != PROJECT_NAME:
        raise RuntimeError("project identity changed before retirement")
    environments = edges(project.get("environments"))
    services = edges(project.get("services"))

    stopped = []
    deleted_triggers = []
    for service in services:
        service_id = str(service.get("id") or "")
        for instance in edges(service.get("serviceInstances")):
            latest = instance.get("latestDeployment") or {}
            deployment_id = str(latest.get("id") or "")
            status = str(latest.get("status") or "").upper()
            if deployment_id and status not in {"REMOVED", "STOPPED"}:
                result, _ = gql("mutation($id:String!){deploymentStop(id:$id)}",
                                {"id": deployment_id})
                if result.get("deploymentStop") is not True:
                    raise RuntimeError("deployment stop did not return true")
                stopped.append(deployment_id)
        for environment in environments:
            environment_id = str(environment.get("id") or "")
            result, _ = gql("""query($p:String!,$e:String!,$s:String!){
              deploymentTriggers(projectId:$p,environmentId:$e,serviceId:$s,
              first:100){edges{node{id}}}}""",
                            {"p": PROJECT_ID, "e": environment_id,
                             "s": service_id})
            for trigger in edges(result.get("deploymentTriggers")):
                trigger_id = str(trigger.get("id") or "")
                deleted, _ = gql(
                    "mutation($id:String!){deploymentTriggerDelete(id:$id)}",
                    {"id": trigger_id})
                if deleted.get("deploymentTriggerDelete") is not True:
                    raise RuntimeError("deployment trigger deletion failed")
                deleted_triggers.append(trigger_id)

    disconnected = []
    for service in services:
        service_id = str(service.get("id") or "")
        result, _ = gql("""mutation($id:String!){serviceDisconnect(id:$id){id name}}""",
                        {"id": service_id})
        node = result.get("serviceDisconnect") or {}
        if node.get("id") != service_id:
            raise RuntimeError("service source disconnect failed")
        disconnected.append(service_id)

    removed, _ = gql("mutation($id:String!){projectDelete(id:$id)}",
                     {"id": PROJECT_ID})
    if removed.get("projectDelete") is not True:
        raise RuntimeError("project deletion failed")

    github_auth_id = str(github_auths[0].get("id") or "")
    detached, _ = gql("mutation($id:String!){providerAuthRemove(id:$id)}",
                      {"id": github_auth_id})
    if detached.get("providerAuthRemove") is not True:
        raise RuntimeError("GitHub provider authorization removal failed")

    clean, _ = gql("""query { me { id providerAuths { edges { node { id provider } } }
      workspaces { projects { edges { node { id name } } } } } }""")
    clean_me = clean.get("me") or {}
    remaining_projects = [node for workspace in (clean_me.get("workspaces") or [])
                          for node in edges((workspace or {}).get("projects"))]
    remaining_auths = edges(clean_me.get("providerAuths"))
    if remaining_projects or remaining_auths:
        raise RuntimeError("source account was not empty after cleanup")

    deleted, _ = gql("mutation{userDelete}")
    if deleted.get("userDelete") is not True:
        raise RuntimeError("source user deletion failed")
    post_data, post_errors = gql("query{me{id}}", allow_auth_loss=True)
    account_inaccessible = bool(post_errors or not (post_data or {}).get("me"))

    proof = {
        "contract": "SETUP4_SOURCE_ACCOUNT_RETIREMENT_V1",
        "retired_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source_account_hash": hashlib.sha256(
            str(me.get("id") or "").encode()).hexdigest(),
        "project_deleted": True,
        "project_id_hash": hashlib.sha256(PROJECT_ID.encode()).hexdigest(),
        "deployments_stopped": len(stopped),
        "deployment_triggers_deleted": len(deleted_triggers),
        "services_disconnected": len(disconnected),
        "github_provider_authorizations_removed": 1,
        "remaining_projects_before_user_delete": 0,
        "remaining_provider_authorizations_before_user_delete": 0,
        "source_user_deleted": True,
        "source_token_no_longer_resolves": account_inaccessible,
        "secret_values_in_proof": False,
    }
    output = Path(os.environ.get("SETUP4_RETIRE_PROOF", "source-retirement-proof.json"))
    output.write_text(json.dumps(proof, indent=2) + "\n")
    os.chmod(output, 0o600)
    print("source_retirement=PASS")
    print("project_deleted=true services_disconnected=" + str(len(disconnected)))
    print("github_provider_authorizations_removed=1 source_user_deleted=true")
    print("source_token_no_longer_resolves=" + str(account_inaccessible).lower())
    if not account_inaccessible:
        raise RuntimeError("source account token still resolves after userDelete")


if __name__ == "__main__":
    main()
