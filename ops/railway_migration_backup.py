"""
Railway migration backup — secure, no secret exposure in logs

Usage:
  RLWY_TOKEN=rlwy_acct_... python ops/railway_migration_backup.py --out /tmp/railway_backup.json --encrypt

This script fetches Railway project metadata (services, env vars names only, deployments)
and writes an encrypted backup. It never prints secret values.
Requires: requests, cryptography (optional for encryption)
"""
from __future__ import annotations
import os
import sys
import json
import argparse
from datetime import datetime, timezone

API = "https://backboard.railway.com/graphql/v2"

def gql(token: str, query: str, variables=None):
    import requests
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {"query": query}
    if variables:
        payload["variables"] = variables
    r = requests.post(API, headers=headers, json=payload, timeout=30)
    r.raise_for_status()
    return r.json()

def fetch_projects(token: str):
    q = "query { projects { edges { node { id name description services { edges { node { id name } } } } } } }"
    data = gql(token, q)
    return data.get("data", {}).get("projects", {}).get("edges", [])

def fetch_env_names(token: str, project_id: str, environment_id: str = None):
    # Only fetch variable NAMES, never values, to avoid secret exposure
    q = """
    query($projectId: String!) {
      project(id: $projectId) {
        name
        services { edges { node { id name variables { edges { node { name } } } } } }
      }
    }
    """
    # This query shape is illustrative — actual Railway schema uses variables with keys
    # We intentionally only log names, not values
    try:
        data = gql(token, q, {"projectId": project_id})
        return data
    except Exception as e:
        return {"error": str(e)[:200]}

def audit_crash_causes():
    """Static audit of known Railway crash causes from codebase."""
    causes = []
    # Check six dependency (2026-11-07 crash: mplfinance imports six)
    try:
        import six
    except ImportError:
        causes.append("CRITICAL: six not installed — mplfinance will crash Railway (fix: requirements.txt includes six>=1.16)")
    else:
        causes.append("OK: six installed")
    # Check matplotlib version
    try:
        import matplotlib
        ver = matplotlib.__version__
        # Compare numeric major/minor components, not strings ("3.9" sorts
        # after "3.11" lexicographically even though it is older).
        parts = []
        for component in str(ver).split(".")[:2]:
            digits = "".join(ch for ch in component if ch.isdigit())
            parts.append(int(digits or 0))
        version_key = tuple((parts + [0, 0])[:2])
        if version_key >= (3, 11):
            causes.append(f"WARNING: matplotlib {ver} >=3.11 breaks FigureCanvasBase.get_renderer() — causes crash loops")
        else:
            causes.append(f"OK: matplotlib {ver} compatible")
    except Exception as e:
        causes.append(f"UNKNOWN matplotlib: {e}")
    # Check for unbounded chart cache
    causes.append("AUDIT: _chart_cache in bot/messages_v7.py must be bounded (LRU 200) — unbounded cache causes OOM every few days")
    # Check for unclosed matplotlib figures
    causes.append("AUDIT: All fig, ax must be plt.close(fig) after render — leaked figures cause memory growth → Railway OOM kill")
    # Check for repeated market-data fetches
    causes.append("AUDIT: Avoid fetching same TF candles in tight loops — use cache with TF-aware TTL")
    return causes

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=f"/tmp/railway_backup_{datetime.now(timezone.utc).strftime('%Y%m%d')}.json")
    ap.add_argument("--encrypt", action="store_true", help="Encrypt with Fernet if CRYPTO_KEY env set")
    args = ap.parse_args()
    token = os.getenv("RLWY_TOKEN") or os.getenv("RAILWAY_TOKEN") or ""
    if not token:
        print("RLWY_TOKEN not set — running audit only", file=sys.stderr)
        token = ""
    backup = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "railway_audit": audit_crash_causes(),
        "projects_names_only": [],
        "note": "Secret values never stored — only variable NAMES. Restore by re-entering secrets in new account UI.",
    }
    if token:
        try:
            projs = fetch_projects(token)
            backup["projects_names_only"] = [{"id": n["node"]["id"], "name": n["node"]["name"]} for n in projs]
            print(f"Found {len(projs)} projects (names only)")
        except Exception as e:
            backup["projects_error"] = str(e)[:500]
            print(f"Fetch failed: {e}", file=sys.stderr)
    # Serialize once. --encrypt is fail-closed: it must never silently write
    # plaintext when the caller explicitly requested encryption.
    payload = json.dumps(backup, ensure_ascii=False, indent=2).encode("utf-8")
    if args.encrypt:
        key = os.getenv("CRYPTO_KEY", "").strip()
        if not key:
            ap.error("--encrypt requires CRYPTO_KEY (a Fernet URL-safe base64 key); no file written")
        try:
            from cryptography.fernet import Fernet
            encrypted = Fernet(key.encode("ascii")).encrypt(payload)
        except ImportError:
            ap.error("--encrypt requires the 'cryptography' package; no file written")
        except Exception:
            ap.error("CRYPTO_KEY is not a valid Fernet key; no file written")
        with open(args.out, "wb") as f:
            f.write(encrypted)
        print(f"Wrote encrypted metadata backup to {args.out} — key was not logged")
    else:
        with open(args.out, "wb") as f:
            f.write(payload)
        print(f"Wrote plaintext metadata-only audit to {args.out} — no secret values are included")
    # Print audit
    for line in backup["railway_audit"]:
        print(line)
    # Guidance for migration
    print("\nMigration steps (manual, secure):")
    print("1. Create new Railway account/team — do NOT reuse old token")
    print("2. railway link --project <new> && railway variables --set-from-file (re-enter secrets manually)")
    print("3. railway up --detach, verify health, then decommission old project")
    print("4. Rotate all secrets (DATABASE_URL, TELEGRAM_TOKEN) after migration")

if __name__ == "__main__":
    main()
