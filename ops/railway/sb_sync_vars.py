#!/usr/bin/env python3
"""VIVA — re-sync the Railway SANDBOX variables from PRODUCTION.

Reads production's variables (name → value) through the Railway GraphQL
`variables` query and writes them into the sandbox service, then re-applies
the sandbox safety overrides so the sandbox can NEVER post to the production
Telegram chats and NEVER writes a trade.

    python3 ops/railway/sb_sync_vars.py            # dry run (prints the diff)
    python3 ops/railway/sb_sync_vars.py --apply    # actually write

The account token is read from ~/.railway_token (chmod 600) — never printed,
never committed.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys

TOKEN_FILE = pathlib.Path(os.environ.get("RAILWAY_TOKEN_FILE",
                                         pathlib.Path.home() / ".railway_token"))
URL = "https://backboard.railway.app/graphql/v2"

PRJ = "1721e1bc-dd41-4058-a1f8-75da9248e174"
ENV_PROD = "7f21636c-9bcc-4830-85d8-aa6747b43fce"
SVC_PROD = "75094eb7-5a77-4e8d-9d6c-69bd345b07b3"
ENV_SBX = "d82aac68-a885-45ac-aa78-63eb7fc7c781"
SVC_SBX = "dea345cd-1bc5-47df-861c-a0839f28b701"

SECRET_DIR = pathlib.Path.home() / ".viva_secrets"


def token() -> str:
    if not TOKEN_FILE.exists():
        sys.exit(f"missing token file {TOKEN_FILE}")
    return TOKEN_FILE.read_text(encoding="utf-8").strip()


def gql(query: str, variables: dict | None = None) -> dict:
    body = json.dumps({"query": query, "variables": variables or {}})
    out = subprocess.run(
        ["curl", "-sS", "-H", f"Authorization: Bearer {token()}",
         "-H", "Content-Type: application/json",
         "-H", "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "Chrome/124 Safari/537.36",
         "-d", body, URL],
        capture_output=True, text=True, timeout=90)
    try:
        data = json.loads(out.stdout)
    except Exception:
        return {"errors": [{"message": out.stdout[:300]}]}
    if data.get("errors"):
        return data
    return data


VARS_Q = ("query($p:String!,$e:String!,$s:String){ variables("
          "projectId:$p, environmentId:$e, serviceId:$s) }")


def read_vars(env: str, svc: str) -> dict:
    r = gql(VARS_Q, {"p": PRJ, "e": env, "s": svc})
    if r.get("errors"):
        sys.exit(f"read failed: {r['errors']}")
    return (r.get("data") or {}).get("variables") or {}


def safety_overrides(prod: dict) -> dict:
    """The sandbox may never publish to production and may never trade."""
    ov = {
        "VIVA_SANDBOX_MODE": "1",
        "VIVA_SANDBOX_ENV": "sandbox",
        "VIVA_SANDBOX_READONLY": "1",
        "VIVA_SANDBOX_NO_TRADES": "1",
        "DRY_RUN": "1",
        "VIVA_DRY_RUN": "1",
        "TELEGRAM_ENABLED": "false",
        "VIVA_TELEGRAM_ENABLED": "false",
        "SEND_ENABLED": "false",
        "VIVA_PREBREAK_ENABLED": "false",
        "VIVA_SPOT_CHAIN_CHARTS": "false",
    }
    for k in prod:
        if k.startswith("CHAT_ID"):
            ov[k] = "0"
    return ov


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true",
                    help="write to Railway (default: dry run)")
    args = ap.parse_args()

    prod = read_vars(ENV_PROD, SVC_PROD)
    if not prod:
        sys.exit("production variables came back empty — aborting")
    sbx = read_vars(ENV_SBX, SVC_SBX)
    payload = dict(prod)
    payload.update(safety_overrides(prod))

    SECRET_DIR.mkdir(parents=True, exist_ok=True)
    p = SECRET_DIR / "sandbox_vars.json"
    p.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    os.chmod(p, 0o600)

    changed = {k: (sbx.get(k), v) for k, v in payload.items() if sbx.get(k) != v}
    added = [k for k in payload if k not in sbx]
    removed = [k for k in sbx if k not in payload]
    print(f"production vars : {len(prod)}")
    print(f"sandbox vars    : {len(sbx)}")
    print(f"would change    : {len(changed)}  (new: {len(added)}, drop: {len(removed)})")
    for k, (old, new) in sorted(changed.items()):
        if k.startswith(("CHAT_ID", "TELEGRAM", "DRY_RUN", "VIVA_SANDBOX",
                         "SEND_", "VIVA_PREBREAK", "VIVA_SPOT_CHAIN")):
            print(f"   [safety] {k}: {old!r} -> {new!r}")
    if removed:
        print("   [drop]", ", ".join(sorted(removed)))
    if not args.apply:
        print("\nDRY RUN — nothing written. Re-run with --apply to write.")
        return 0

    r = gql("mutation($i:VariableCollectionUpsertInput!){ variableCollectionUpsert(input:$i) }",
            {"i": {"projectId": PRJ, "environmentId": ENV_SBX, "serviceId": SVC_SBX,
                   "variables": payload, "replace": True, "skipDeploys": True}})
    if r.get("errors"):
        sys.exit(f"write failed: {r['errors']}")
    check = read_vars(ENV_SBX, SVC_SBX)
    print(f"\nwritten. sandbox now has {len(check)} vars.")
    prod_after = read_vars(ENV_PROD, SVC_PROD)
    same = prod_after == prod
    print(f"production unchanged: {same}")
    if not same:
        sys.exit("WARNING: production variables changed unexpectedly!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
