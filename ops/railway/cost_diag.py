#!/usr/bin/env python3
"""Temporary read-only Railway cost/runtime diagnostic.

This file is intentionally used only from an isolated diagnostic branch.  It
prints resource samples, deployment identities and allow-listed runtime log
lines; it never reads or prints service variables.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import re

try:  # runnable both as a script and as a module
    from rw_api import _edges, gql, ids
except ImportError:  # pragma: no cover
    from ops.railway.rw_api import _edges, gql, ids

UTC = dt.timezone.utc
# Railway usage rates (Hobby/Pro baseline, USD): $20 per vCPU-month,
# $10 per GB-RAM-month, 730 h per month.  Railway bills memory as
# max(provisioned-limit, used), so a 1 GB limit costs ~$10/mo even when the
# process only touches ~0.5 GB — the limit is itself a cost lever.
CPU_HOURLY = 20.0 / 730.0
RAM_GB_HOURLY = 10.0 / 730.0
DISK_GB_HOURLY = 0.15 / 730.0
EGRESS_GB = 0.05
SAMPLE_SECONDS = 3600


def iso(ts: int | float) -> str:
    return dt.datetime.fromtimestamp(int(ts), UTC).isoformat().replace("+00:00", "Z")


def service_names(pid: str) -> dict[str, str]:
    data, errors = gql(
        "query($id:String!){project(id:$id){services{edges{node{id name}}}}}",
        {"id": pid},
    )
    for error in errors:
        print("GQL_SERVICE_ERROR", error)
    return {str(x.get("id")): str(x.get("name")) for x in _edges(
        ((data or {}).get("project") or {}).get("services"))}


def metrics(pid: str, eid: str):
    start = (dt.datetime.now(UTC) - dt.timedelta(hours=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = """query($p:String!,$e:String!,$s:DateTime!){
      metrics(projectId:$p, environmentId:$e, startDate:$s,
              sampleRateSeconds:3600, groupBy:[SERVICE_ID],
              measurements:[CPU_USAGE,MEMORY_USAGE_GB,NETWORK_TX_GB,
                            NETWORK_RX_GB,DISK_USAGE_GB]){
        measurement tags{serviceId} values{ts value}
      }}"""
    data, errors = gql(query, {"p": pid, "e": eid, "s": start})
    for error in errors:
        print("GQL_METRIC_ERROR", error)
    return list((data or {}).get("metrics") or [])


def window_cost(rows, start: dt.datetime, end: dt.datetime) -> dict:
    out = collections.defaultdict(float)
    samples = collections.Counter()
    for row in rows:
        measurement = str(row.get("measurement") or "")
        sid = str((row.get("tags") or {}).get("serviceId") or "<missing>")
        for point in row.get("values") or []:
            when = dt.datetime.fromtimestamp(int(point["ts"]), UTC)
            if not start <= when < end:
                continue
            value = float(point.get("value") or 0.0)
            samples[(sid, measurement)] += 1
            if measurement == "CPU_USAGE":
                out[(sid, "cpu")] += value * CPU_HOURLY
            elif measurement == "MEMORY_USAGE_GB":
                out[(sid, "ram")] += value * RAM_GB_HOURLY
            elif measurement == "NETWORK_TX_GB":
                out[(sid, "egress")] += value * EGRESS_GB
            elif measurement == "DISK_USAGE_GB":
                out[(sid, "disk")] += value * DISK_GB_HOURLY
    out[("*", "total")] = sum(v for (sid, kind), v in out.items()
                                  if sid != "*" and kind in {"cpu", "ram", "egress", "disk"})
    return dict(out), samples


def print_metrics(pid: str, eid: str):
    names = service_names(pid)
    rows = metrics(pid, eid)
    print("== RAW HOURLY RESOURCE SAMPLES (last 60h)")
    for row in rows:
        sid = str((row.get("tags") or {}).get("serviceId") or "<missing>")
        name = names.get(sid, "<orphan-or-untagged>")
        measurement = str(row.get("measurement") or "")
        points = sorted(row.get("values") or [], key=lambda p: int(p["ts"]))
        print(f"SERIES|{name}|{sid}|{measurement}|n={len(points)}")
        for point in points:
            print(f"POINT|{name}|{sid}|{measurement}|{iso(point['ts'])}|{float(point.get('value') or 0):.9f}")

    now = dt.datetime.now(UTC)
    windows = [
        ("last_24h", now - dt.timedelta(hours=24), now),
        ("since_2026-11-25_14:30Z", dt.datetime(2026, 11, 25, 14, 30, tzinfo=UTC), now),
        ("since_2026-11-25_18:00Z", dt.datetime(2026, 11, 25, 18, 0, tzinfo=UTC), now),
        ("tehran_2026-11-26", dt.datetime(2026, 11, 25, 20, 30, tzinfo=UTC),
         dt.datetime(2026, 11, 26, 20, 30, tzinfo=UTC)),
        ("utc_2026-11-26", dt.datetime(2026, 11, 26, tzinfo=UTC),
         dt.datetime(2026, 11, 27, tzinfo=UTC)),
    ]
    print("== COST INTEGRATION")
    print("PRICING|cpu_vcpu_month=20|ram_gb_month=10|egress_gb=0.05|disk_gb_month=0.15|month_hours=730")
    for label, start, end in windows:
        costs, counts = window_cost(rows, start, min(end, now))
        print(f"WINDOW|{label}|{start.isoformat()}|{min(end, now).isoformat()}|total=${costs.get(('*','total'),0):.6f}")
        sids = sorted({sid for sid, kind in costs if sid != "*"})
        for sid in sids:
            name = names.get(sid, "<orphan-or-untagged>")
            print("COST|{}|{}|{}|cpu=${:.6f}|ram=${:.6f}|egress=${:.6f}|disk=${:.6f}".format(
                label, name, sid, costs.get((sid, "cpu"), 0.0),
                costs.get((sid, "ram"), 0.0), costs.get((sid, "egress"), 0.0),
                costs.get((sid, "disk"), 0.0)))


def deployments_and_logs(pid: str, eid: str):
    query = """query($p:String!,$e:String!){
      deployments(first:30,input:{projectId:$p,environmentId:$e}){
        edges{node{id status createdAt}}
      }}"""
    data, errors = gql(query, {"p": pid, "e": eid})
    for error in errors:
        print("GQL_DEPLOY_ERROR", error)
    nodes = [x.get("node") or {} for x in (((data or {}).get("deployments") or {}).get("edges") or [])]
    print("== DEPLOYMENTS")
    for node in nodes:
        print("DEPLOY|{}|{}|{}".format(node.get("createdAt"), node.get("status"), node.get("id")))
    successful = next((node for node in nodes if node.get("status") == "SUCCESS"), None)
    if not successful:
        return
    log_data, log_errors = gql(
        "query($id:String!){deploymentLogs(deploymentId:$id,limit:5000){timestamp message severity}}",
        {"id": successful["id"]},
    )
    for error in log_errors:
        print("GQL_LOG_ERROR", error)
    logs = list((log_data or {}).get("deploymentLogs") or [])
    print(f"== LATEST SUCCESS LOG SUMMARY deployment={successful['id']} lines={len(logs)}")
    keys = (
        "scan", "Scan", "SCANNER", "scanner", "monitor", "Monitor", "spot", "Spot", "SPOT",
        "discovery", "Discovery", "DISCOVERY", "error", "Error", "ERROR", "warning", "Warning",
        "killed", "Killed", "memory", "Memory", "restart", "Restart", "boot", "Boot",
        "CONFIRM_REJECT", "DEAD_GATE", "funnel", "elapsed", "seconds", "scanned",
    )
    tally = collections.Counter()
    selected = []
    for row in logs:
        msg = str(row.get("message") or "").replace("\n", " ")
        if not any(k in msg for k in keys):
            continue
        # Remove URL-like strings and long opaque strings before output.
        safe = re.sub(r"https?://\S+", "<url>", msg)
        safe = re.sub(r"\b[A-Za-z0-9_=-]{48,}\b", "<opaque>", safe)
        normalized = re.sub(r"\b\d+(?:\.\d+)?\b", "#", safe)
        normalized = re.sub(r"\s+", " ", normalized).strip()[:180]
        tally[normalized] += 1
        selected.append((row.get("timestamp"), row.get("severity"), safe[:240]))
    print("-- normalized repeated lines --")
    for msg, count in tally.most_common(80):
        print(f"LOG_TALLY|{count}|{msg}")
    print("-- chronological allow-listed tail --")
    for when, severity, msg in selected[-240:]:
        print(f"LOG|{when}|{severity}|{msg}")


def main():
    pid, eid = ids()
    if not pid or not eid:
        raise SystemExit("project/environment identity unresolved")
    print(f"IDENTITY|project={pid}|environment={eid}")
    print_metrics(pid, eid)
    deployments_and_logs(pid, eid)


if __name__ == "__main__":
    main()
