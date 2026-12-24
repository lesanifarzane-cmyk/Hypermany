#!/usr/bin/env python3
"""Identity-locked Smart Money activation for exact VIVA-MON-SIGNALS.

This is intentionally not a generic variable editor. It adds exactly six
reviewed activation variables and applies the three exact release runtime
controls with skipDeploys=true, derives the duplicate Radar token and chat ID
from the already-provisioned VIVA values, proves every unrelated value
unchanged, and performs only read-only Telegram preflight calls.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from ops.railway import rw_api


CONFIRMATION = "ACTIVATE-SMART-MONEY-VIVA-MON-SIGNALS"
EXPECTED_PROJECT = "Setup 4"
EXPECTED_ENVIRONMENT = "production"
EXPECTED_SERVICE = "Setup 4"
EXPECTED_CHANNEL_TITLE = "VIVA-MON-SIGNALS"
FIXED_UPDATES = {
    "SMART_MONEY_ENABLED": "1",
    "SMART_MONEY_TELEGRAM_ENABLED": "1",
    "SMART_MONEY_ALLOW_VIVA_MON_SIGNALS_DESTINATION": "1",
    "VIVA_SEND_JOURNAL": "0",
}
DERIVED_KEYS = {
    "SMART_MONEY_TELEGRAM_BOT_TOKEN": "TELEGRAM_TOKEN",
    "SMART_MONEY_TELEGRAM_CHAT_ID": "CHAT_ID_VIVA_SIGNALS",
}


def _must(data, errors, label: str):
    if errors:
        raise SystemExit(f"{label} failed: {' | '.join(errors[:3])}")
    if data is None:
        raise SystemExit(f"{label} returned no data")
    return data


def _gql(query: str, variables: dict | None = None) -> dict:
    data, errors = rw_api.gql(query, variables or {}, account=True)
    return _must(data, errors, "Railway API")


def _read_variables(project_id: str, environment_id: str,
                    service_id: str, *, unrendered: bool) -> dict[str, str]:
    suffix = ",unrendered:true" if unrendered else ""
    query = (
        "query($p:String!,$e:String!,$s:String){variables("
        "projectId:$p,environmentId:$e,serviceId:$s" + suffix + ")}"
    )
    values = _gql(query, {
        "p": project_id, "e": environment_id, "s": service_id,
    }).get("variables")
    if not isinstance(values, dict) or not values:
        raise SystemExit("Railway variable read returned an empty/non-object collection")
    return {str(key): "" if value is None else str(value)
            for key, value in values.items()}


def _latest_deployment(environment_id: str, service_id: str) -> dict:
    query = (
        "query($e:String!,$s:String!){serviceInstance("
        "environmentId:$e,serviceId:$s){source{repo image}"
        "latestDeployment{id status createdAt}}}"
    )
    instance = _gql(query, {"e": environment_id, "s": service_id}).get(
        "serviceInstance") or {}
    if str((instance.get("source") or {}).get("repo") or "").strip():
        raise SystemExit("refusing activation: destination regained a repository source")
    return dict(instance.get("latestDeployment") or {})


def _resolve_exact_target() -> tuple[str, str, str]:
    project_id = os.environ.get("RAILWAY_PROJECT_ID", "").strip()
    environment_id = os.environ.get("RAILWAY_ENVIRONMENT_ID", "").strip()
    service_id = os.environ.get("RAILWAY_SERVICE_ID", "").strip()
    if not all((project_id, environment_id, service_id)):
        raise SystemExit("Railway target IDs are incomplete")
    query = (
        "query($id:String!){project(id:$id){id name "
        "environments{edges{node{id name}}} services{edges{node{id name}}}}}"
    )
    project = _gql(query, {"id": project_id}).get("project") or {}
    if project.get("id") != project_id or project.get("name") != EXPECTED_PROJECT:
        raise SystemExit("refusing activation: project is not exact Setup 4")
    environments = [(edge or {}).get("node") or {}
                    for edge in ((project.get("environments") or {}).get("edges") or [])]
    services = [(edge or {}).get("node") or {}
                for edge in ((project.get("services") or {}).get("edges") or [])]
    if len([item for item in environments
            if item.get("id") == environment_id
            and item.get("name") == EXPECTED_ENVIRONMENT]) != 1:
        raise SystemExit("refusing activation: environment is not exact production")
    if len([item for item in services
            if item.get("id") == service_id
            and item.get("name") == EXPECTED_SERVICE]) != 1:
        raise SystemExit("refusing activation: service is not exact Setup 4")
    return project_id, environment_id, service_id


def _telegram_call(token: str, method: str, payload: dict) -> dict:
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json",
                 "User-Agent": "setup4-smart-money-activation/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError,
            TimeoutError, OSError, ValueError) as exc:
        raise SystemExit(
            f"Telegram read-only preflight failed at {method}: {type(exc).__name__}") from None
    if not body.get("ok") or not isinstance(body.get("result"), dict):
        raise SystemExit(f"Telegram read-only preflight rejected {method}")
    return dict(body["result"])


def _telegram_preflight(token: str, chat_id: str) -> None:
    identity = _telegram_call(token, "getMe", {})
    bot_id = int(identity.get("id") or 0)
    if bot_id <= 0 or identity.get("is_bot") is not True:
        raise SystemExit("Telegram bot identity proof failed")
    chat = _telegram_call(token, "getChat", {"chat_id": chat_id})
    if (str(chat.get("id") or "") != chat_id
            or str(chat.get("type") or "") != "channel"
            or str(chat.get("title") or "").strip() != EXPECTED_CHANNEL_TITLE):
        raise SystemExit("Telegram destination is not exact VIVA-MON-SIGNALS")
    membership = _telegram_call(token, "getChatMember", {
        "chat_id": chat_id, "user_id": bot_id,
    })
    status = str(membership.get("status") or "")
    can_post = bool(
        status == "creator"
        or (status == "administrator"
            and membership.get("can_post_messages") is True))
    if not can_post:
        raise SystemExit("current VIVA bot cannot post in VIVA-MON-SIGNALS")


def _emit(deployment_id: str, variable_count: int, mode: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"activation_deployment_id={deployment_id}\n")
        handle.write(f"activation_variable_count={int(variable_count)}\n")
        handle.write(f"activation_mode={mode}\n")
        handle.write(f"activation_channel_title={EXPECTED_CHANNEL_TITLE}\n")


def main() -> int:
    if os.environ.get("SMART_MONEY_ACTIVATION_CONFIRM", "") != CONFIRMATION:
        raise SystemExit(f"exact confirmation {CONFIRMATION} is required")
    if os.environ.get("GITHUB_ACTIONS") and os.environ.get("GITHUB_REF_NAME") != "release":
        raise SystemExit("Smart Money activation is release-branch only")
    if not os.environ.get("RAILWAY_API_TOKEN", "").strip():
        raise SystemExit("RAILWAY_API_TOKEN is required")

    manifest = json.loads(Path(
        "ops/railway/env_mon_setup.manifest.json").read_text(encoding="utf-8"))
    final_keys = set(manifest.get("keys") or [])
    added_keys = set(manifest.get("activation_added_keys") or [])
    expected_added = set(FIXED_UPDATES) | set(DERIVED_KEYS)
    runtime_controls = manifest.get("release_runtime_control_values") or {}
    expected_runtime_controls = {
        "GEMINI_ADVISOR_ENABLED": "0",
        "SPOT_ENGINE_ENABLED": "0",
        "TECHCLASSIC_PATTERN_TFS": "30m,1h,2h,4h",
        "SMART_MONEY_PUBLICATION_PAUSED": "0",
    }
    expected_count = int(manifest.get("user_managed_variable_count") or 0)
    if (added_keys != expected_added or runtime_controls != expected_runtime_controls
            or expected_count != 95 or len(final_keys) != expected_count
            or not added_keys.issubset(final_keys)
            or not set(runtime_controls).issubset(final_keys)):
        raise SystemExit("repository activation manifest is inconsistent")
    base_keys = final_keys - added_keys
    legacy_final_keys = final_keys - set(runtime_controls)
    legacy_base_keys = legacy_final_keys - added_keys

    project_id, environment_id, service_id = _resolve_exact_target()
    before_unrendered = _read_variables(
        project_id, environment_id, service_id, unrendered=True)
    before_resolved = _read_variables(
        project_id, environment_id, service_id, unrendered=False)
    names_before = set(before_unrendered)
    allowed_name_sets = {
        frozenset(base_keys),
        frozenset(final_keys),
        frozenset(legacy_base_keys),
        frozenset(legacy_final_keys),
    }
    if frozenset(names_before) not in allowed_name_sets:
        missing = ",".join(sorted(final_keys - names_before)) or "-"
        extra = ",".join(sorted(names_before - final_keys)) or "-"
        raise SystemExit(
            "refusing activation: variable name set drifted; "
            f"count={len(names_before)} missing={missing} extra={extra}")

    # Railway's rendered variable view may omit service secrets/references even
    # though the identity-locked unrendered collection contains their effective
    # service values. Prefer rendered values, then fall back without logging
    # either value; Telegram itself remains the authority for validity.
    token = str(before_resolved.get("TELEGRAM_TOKEN")
                or before_unrendered.get("TELEGRAM_TOKEN") or "").strip()
    chat_id = str(before_resolved.get("CHAT_ID_VIVA_SIGNALS")
                  or before_unrendered.get("CHAT_ID_VIVA_SIGNALS")
                  or os.environ.get("SMART_MONEY_EXISTING_VIVA_CHAT_ID")
                  or "").strip()
    if not token or not chat_id:
        raise SystemExit(
            "existing VIVA Telegram destination is incomplete; "
            f"token_present={bool(token)} chat_present={bool(chat_id)}")
    _telegram_preflight(token, chat_id)

    updates = dict(runtime_controls)
    updates.update(FIXED_UPDATES)
    updates["SMART_MONEY_TELEGRAM_BOT_TOKEN"] = token
    updates["SMART_MONEY_TELEGRAM_CHAT_ID"] = chat_id
    deployment_before = _latest_deployment(environment_id, service_id)
    deployment_id = str(deployment_before.get("id") or "")
    if not deployment_id:
        raise SystemExit("active deployment identity is empty")

    already = bool(
        names_before == final_keys
        and all(str(before_resolved.get(key) or before_unrendered.get(key) or "") == value
                for key, value in updates.items()))
    if not already:
        mutation = (
            "mutation($i:VariableCollectionUpsertInput!){"
            "variableCollectionUpsert(input:$i)}"
        )
        result = _gql(mutation, {"i": {
            "projectId": project_id,
            "environmentId": environment_id,
            "serviceId": service_id,
            "replace": False,
            "skipDeploys": True,
            "variables": updates,
        }}).get("variableCollectionUpsert")
        if result is not True:
            raise SystemExit("Smart Money variable mutation was not acknowledged")

    after_unrendered = _read_variables(
        project_id, environment_id, service_id, unrendered=True)
    after_resolved = _read_variables(
        project_id, environment_id, service_id, unrendered=False)
    if set(after_unrendered) != final_keys or len(after_unrendered) != expected_count:
        raise SystemExit("post-write proof failed: final variable name set is not exact")
    unrelated_keys = set(before_unrendered) - set(updates)
    if any(after_unrendered.get(key) != before_unrendered.get(key)
           for key in unrelated_keys):
        raise SystemExit("post-write proof failed: an unrelated variable changed")
    effective_after = {
        key: str(after_resolved.get(key) or after_unrendered.get(key) or "")
        for key in updates
    }
    if any(effective_after.get(key) != value for key, value in updates.items()):
        raise SystemExit("post-write proof failed: activation values are not exact")
    deployment_after = _latest_deployment(environment_id, service_id)
    if str(deployment_after.get("id") or "") != deployment_id:
        raise SystemExit("post-write proof failed: skipDeploys changed deployment")

    _emit(deployment_id, len(after_unrendered), "already-active" if already else "updated")
    print("smart_money_activation_preflight=PASS")
    print("target=Setup 4/production channel=VIVA-MON-SIGNALS")
    print("telegram_calls=getMe,getChat,getChatMember sendMessage=0")
    print(f"variables={len(after_unrendered)} unrelated_values=unchanged skip_deploys=true")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
