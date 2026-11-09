#!/usr/bin/env python3
"""Format the Railway environment JSON that `sb.sh status` pipes in."""
import json
import sys

mode = sys.argv[1] if len(sys.argv) > 1 else "prod"
data = json.load(sys.stdin)
env = (data.get("data") or {}).get("environment") or {}
print(f"  env id  : {env.get('id')}")
print(f"  env name: {env.get('name')}")
for edge in (env.get("serviceInstances") or {}).get("edges", []):
    n = edge["node"]
    ld = n.get("latestDeployment") or {}
    m = ld.get("meta") or {}
    name = n.get("serviceName")
    print(f"  service : {name}")
    print(f"  deploy  : {ld.get('status')}  {ld.get('createdAt')}")
    print(f"  id      : {ld.get('id')}")
    print(f"  branch  : {m.get('branch')}")
    print(f"  sha     : {str(m.get('commitHash'))[:12]}")
    if mode == "sandbox":
        print(f"  start   : {n.get('startCommand')}")
        print(f"  health  : {n.get('healthcheckPath')} (timeout {n.get('healthcheckTimeout')})")
        print(f"  replicas: {n.get('numReplicas')}")
