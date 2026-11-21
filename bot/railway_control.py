"""Admin-only Railway runtime controls. Token is injected as a secret."""
from __future__ import annotations
import os
import re

import requests

URL = "https://backboard.railway.com/graphql/v2"
_ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


def setup_toggle_available() -> bool:
    return all(os.getenv(k) for k in ("RAILWAY_CONTROL_TOKEN", "RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT_ID", "RAILWAY_SERVICE_ID"))


def set_env_values(values: dict) -> bool:
    """Atomically upsert a small validated set of non-secret runtime values."""
    if not setup_toggle_available() or not isinstance(values, dict) or not values:
        return False
    clean = {}
    for raw_key, raw_value in values.items():
        key = str(raw_key or "").strip().upper()
        if not _ENV_KEY.fullmatch(key):
            return False
        value = str(raw_value if raw_value is not None else "").strip()
        if len(value) > 256:
            return False
        clean[key] = value
    headers = {
        "Authorization": "Bearer " + os.environ["RAILWAY_CONTROL_TOKEN"],
        "Content-Type": "application/json",
    }
    query = "mutation($i: VariableCollectionUpsertInput!){variableCollectionUpsert(input:$i)}"
    variables = {"i": {
        "projectId": os.environ["RAILWAY_PROJECT_ID"],
        "environmentId": os.environ["RAILWAY_ENVIRONMENT_ID"],
        "serviceId": os.environ["RAILWAY_SERVICE_ID"],
        "variables": clean,
    }}
    try:
        response = requests.post(
            URL, headers=headers, json={"query": query, "variables": variables},
            timeout=20,
        )
        payload = response.json() if response.ok else {}
        return bool(response.ok and payload.get("data", {}).get("variableCollectionUpsert"))
    except Exception:
        return False


def set_env_flag(key: str, enabled: bool) -> bool:
    return set_env_values({key: "true" if enabled else "false"})
