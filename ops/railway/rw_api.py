#!/usr/bin/env python3
"""Railway read-only inspector (R62-ARENA ops) — prints NO secret values.

Runs inside GitHub Actions (the Arena sandbox has no route to Railway) or on
any machine with network access. Auth, in priority order:
  RAILWAY_TOKEN      project token  → header  Project-Access-Token
  RAILWAY_API_TOKEN  account/team   → header  Authorization: Bearer

Usage:
  python ops/railway/rw_api.py access     # project, env, services, deploys, volumes
  python ops/railway/rw_api.py usage      # CPU / RAM / network per service, 7 days
  python ops/railway/rw_api.py ids        # prints PROJECT_ID ENV_ID (for scripts)
Every GraphQL error is printed (message only) and never aborts the report,
so a schema drift shows up in the log instead of hiding the rest.
"""
import datetime as _dt
import json
import os
import sys
import urllib.request

API = "https://backboard.railway.com/graphql/v2"


def _headers():
    h = {"Content-Type": "application/json", "User-Agent": "viva-ops/1.0"}
    pt = os.getenv("RAILWAY_TOKEN", "").strip()
    at = os.getenv("RAILWAY_API_TOKEN", "").strip()
    if pt:
        h["Project-Access-Token"] = pt
    elif at:
        h["Authorization"] = f"Bearer {at}"
    else:
        sys.exit("no RAILWAY_TOKEN / RAILWAY_API_TOKEN in env")
    return h


def gql(query, variables=None, account=False):
    h = _headers()
    if account:
        at = os.getenv("RAILWAY_API_TOKEN", "").strip()
        if not at:
            return None, ["(skipped: RAILWAY_API_TOKEN not set)"]
        h.pop("Project-Access-Token", None)
        h["Authorization"] = f"Bearer {at}"
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(API, data=body, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            out = json.loads(r.read().decode())
    except Exception as exc:  # network / HTTP
        return None, [f"HTTP: {type(exc).__name__}: {str(exc)[:200]}"]
    errs = [str(e.get("message", e))[:300] for e in (out.get("errors") or [])]
    return out.get("data"), errs


def _pick_environment(project, requested_name="", default_id=""):
    """Resolve one environment by exact name, never by list position."""
    envs = _edges((project or {}).get("environments"))
    wanted = str(requested_name or "").strip().lower()
    if wanted:
        return next((env for env in envs
                     if str(env.get("name") or "").strip().lower() == wanted), None)
    if default_id:
        found = next((env for env in envs if env.get("id") == default_id), None)
        if found:
            return found
    return next((env for env in envs
                 if str(env.get("name") or "").strip().lower() == "production"), None)


def ids(environment_name=""):
    requested = str(environment_name or os.getenv(
        "RAILWAY_ENVIRONMENT_NAME", "")).strip()
    explicit_pid = os.getenv("RAILWAY_PROJECT_ID", "").strip()
    explicit_eid = os.getenv("RAILWAY_ENVIRONMENT_ID", "").strip()
    if explicit_pid and explicit_eid and not requested:
        return explicit_pid, explicit_eid

    # Project-token mode gives the linked project/environment directly.  An
    # An explicit environment name is resolved from the authenticated project's
    # inventory rather than accidentally reusing the token's default environment.
    # token's production environment.
    d, e = gql("query { projectToken { projectId environmentId } }")
    token = (d or {}).get("projectToken") or {}
    token_pid = str(token.get("projectId") or explicit_pid or "")
    token_eid = str(token.get("environmentId") or explicit_eid or "")
    if token_pid:
        if not requested:
            return token_pid, token_eid
        project_data, project_errors = gql(
            "query($id:String!){project(id:$id){id name environments{edges{node{id name}}}}}",
            {"id": token_pid}, account=bool(os.getenv("RAILWAY_API_TOKEN", "").strip()))
        project = (project_data or {}).get("project") or {}
        env = _pick_environment(project, requested, token_eid)
        if env and env.get("id"):
            return token_pid, env["id"]
        print(f"environment lookup failed: project={project.get('name') or token_pid} "
              f"requested={requested} errors={project_errors}")
        return None, None

    # Account-token mode: Railway's current schema exposes owned projects under
    # me.workspaces[].projects.  The old top-level projects query returns an
    # empty list for this account and must not be used as a source of truth.
    at = os.getenv("RAILWAY_API_TOKEN", "").strip()
    if at:
        dp, ep = gql(
            "query { me { workspaces { id name projects { edges { node { id name "
            "environments { edges { node { id name } } } } } } } } }",
            account=True)
        projs = []
        for workspace in (((dp or {}).get("me") or {}).get("workspaces") or []):
            projs.extend(_edges((workspace or {}).get("projects")))
        want = os.getenv("RAILWAY_PROJECT_NAME", "").strip().lower()
        if not want and explicit_pid:
            pick = next((project for project in projs
                         if project.get("id") == explicit_pid), None)
        else:
            pick = next((project for project in projs
                         if want and str(project.get("name") or "").lower() == want), None)
        if pick is None and len(projs) == 1:
            pick = projs[0]
        if pick:
            env = _pick_environment(pick, requested or "production", explicit_eid)
            if pick.get("id") and env and env.get("id"):
                print(f"(account mode: project={pick.get('name')} "
                      f"environment={env.get('name')})")
                return pick["id"], env["id"]
        print("account project/environment lookup failed:", ep)
        return None, None
    print("projectToken lookup failed:", e)
    return None, None


def _edges(x):
    return [n.get("node") for n in ((x or {}).get("edges") or [])]


def access(environment_name=""):
    pid, eid = ids(environment_name)
    print(f"project_id={pid}\nenvironment_id={eid}")
    if not pid:
        return 1
    # 10-11 v2: minimal field set (the v1 query 400s on the current
    # schema — one of startCommand/numReplicas/region/sleepApplication/
    # cronSchedule/volumeInstances no longer exists there).
    q = """query($id:String!){ project(id:$id){ name createdAt
          environments{ edges{ node{ id name } } }
          services{ edges{ node{ id name
              serviceInstances{ edges{ node{ environmentId
                  latestDeployment{ id status createdAt } } } } } } } } }"""
    d, e = gql(q, {"id": pid})
    for m in e:
        print("  gql:", m)
    p = (d or {}).get("project") or {}
    print(f"\n== project: {p.get('name')}  (created {p.get('createdAt')})")
    envs = {n["id"]: n["name"] for n in _edges(p.get("environments"))}
    print(f"environment_name={envs.get(eid, '')}")
    print("environments:", ", ".join(f"{v}" + (" *" if k == eid else "") for k, v in envs.items()))
    print("\n== services")
    for s in _edges(p.get("services")):
        _shown = False
        for si in _edges(s.get("serviceInstances")):
            if eid and si.get("environmentId") != eid:
                continue
            ld = si.get("latestDeployment") or {}
            print(f"- {s['name']}  id={s['id']}\n"
                  f"    last deploy: {ld.get('status')} @ {ld.get('createdAt')} "
                  f"deployment_id={ld.get('id')}")
            _shown = True
        if not _shown:
            print(f"- {s['name']}  id={s['id']}  (no instance in this env)")
    return 0


def usage(days=7):
    pid, eid = ids()
    if not pid:
        return 1
    start = (_dt.datetime.utcnow() - _dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = """query($p:String!,$e:String!,$s:DateTime!){
        metrics(projectId:$p, environmentId:$e, startDate:$s, sampleRateSeconds:3600,
                groupBy:[SERVICE_ID],
                measurements:[CPU_USAGE, MEMORY_USAGE_GB, NETWORK_TX_GB, NETWORK_RX_GB, DISK_USAGE_GB]){
          measurement tags{ serviceId } values{ ts value } } }"""
    d, e = gql(q, {"p": pid, "e": eid, "s": start})
    for m in e:
        print("  gql:", m)
    names = {}
    d2, _ = gql("query($id:String!){ project(id:$id){ services{ edges{ node{ id name } } } } }", {"id": pid})
    for s in _edges(((d2 or {}).get("project") or {}).get("services")):
        names[s["id"]] = s["name"]
    print(f"== usage last {days}d (hourly samples)")
    rows = {}
    for r in (d or {}).get("metrics") or []:
        sid = ((r.get("tags") or {}).get("serviceId")) or "?"
        vals = [float(v.get("value") or 0) for v in (r.get("values") or [])]
        if not vals:
            continue
        rows.setdefault(names.get(sid, sid), {})[r["measurement"]] = (
            sum(vals) / len(vals), max(vals), vals[-1], len(vals))
    for svc, ms in rows.items():
        print(f"- {svc}")
        for m, (avg, mx, last, n) in sorted(ms.items()):
            print(f"    {m:16s} avg={avg:.3f} max={mx:.3f} last={last:.3f} (n={n})")
    # per-day CPU/RAM trend (the «مصرف چند روز اخیر بالا رفته» question)
    print("\n== daily trend (avg per day)")
    for r in (d or {}).get("metrics") or []:
        if r["measurement"] not in ("CPU_USAGE", "MEMORY_USAGE_GB"):
            continue
        sid = ((r.get("tags") or {}).get("serviceId")) or "?"
        by_day = {}
        for v in r.get("values") or []:
            day = _dt.datetime.utcfromtimestamp(int(v["ts"])).strftime("%m-%d")
            by_day.setdefault(day, []).append(float(v.get("value") or 0))
        line = " ".join(f"{k}:{sum(x)/len(x):.2f}" for k, x in sorted(by_day.items()))
        print(f"- {names.get(sid, sid)} {r['measurement']}: {line}")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:] or ["access"]
    cmd = args[0]
    environment_name = args[1] if len(args) > 1 else ""
    if cmd == "ids":
        p, e = ids(environment_name)
        print(p or "", e or "")
        sys.exit(0 if p else 1)
    if cmd == "access":
        sys.exit(access(environment_name))
    if cmd == "usage":
        sys.exit(usage())
    sys.exit(access(environment_name))
