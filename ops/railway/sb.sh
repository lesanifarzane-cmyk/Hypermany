#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# VIVA — Railway SANDBOX helper (agent GPT commands)
#
# The sandbox is a READ-ONLY observation rig that mirrors production's
# configuration but can never post to the production Telegram chats and never
# writes a trade.
#
#   project      : Zaramonad1            1721e1bc-dd41-4058-a1f8-75da9248e174
#   PRODUCTION   : env 7f21636c-…  svc 75094eb7-…  branch main
#   SANDBOX      : env d82aac68-…  svc dea345cd-…  branch test/surgical-fix-2026-11-08
#   sandbox URL  : https://zaramonad1-sandbox-sandbox.up.railway.app
#
# The account token is read from ~/.railway_token (chmod 600). It is NEVER
# printed and NEVER committed.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

TOKEN_FILE="${RAILWAY_TOKEN_FILE:-$HOME/.railway_token}"
HERE="$(cd "$(dirname "$0")" && pwd)"
[[ -r "$TOKEN_FILE" ]] || { echo "missing $TOKEN_FILE"; exit 1; }
export RAILWAY_TOKEN="$(cat "$TOKEN_FILE")"

WS="cc2e7b1d-883b-43ac-b4a9-9ff267ab22ac"
PRJ="1721e1bc-dd41-4058-a1f8-75da9248e174"
ENV_PROD="7f21636c-9bcc-4830-85d8-aa6747b43fce"
SVC_PROD="75094eb7-5a77-4e8d-9d6c-69bd345b07b3"
ENV_SBX="d82aac68-a885-45ac-aa78-63eb7fc7c781"
SVC_SBX="dea345cd-1bc5-47df-861c-a0839f28b701"
BRANCH="test/surgical-fix-2026-11-08"
SBX_URL="https://zaramonad1-sandbox-sandbox.up.railway.app"

gql() {  # gql <query> [json-vars]
  local q="$1" v="${2:-{\}}"
  curl -sS -H "Authorization: Bearer $RAILWAY_TOKEN" \
       -H "Content-Type: application/json" \
       -H "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36" \
       -d "$(python3 -c 'import json,sys;print(json.dumps({"query":sys.argv[1],"variables":json.loads(sys.argv[2])}))' "$q" "$v")" \
       https://backboard.railway.app/graphql/v2
}

case "${1:-help}" in

  # ── the two things an agent must never confuse ───────────────────────────
  prod-id)
    echo "$ENV_PROD $SVC_PROD" ;;
  sandbox-id)
    echo "$ENV_SBX $SVC_SBX" ;;

  # ── status ──────────────────────────────────────────────────────────────
  status)
    echo "=== PRODUCTION ==="
    gql "query(\$e:String!){ environment(id:\$e){ name serviceInstances{ edges{ node{
      serviceName latestDeployment{ id status createdAt meta } } } } } }" \
      "{\"e\":\"$ENV_PROD\"}" \
    | python3 "$HERE/sb_fmt.py" prod
    echo "=== SANDBOX ==="
    gql "query(\$e:String!){ environment(id:\$e){ name serviceInstances{ edges{ node{
      serviceName startCommand healthcheckPath numReplicas
      latestDeployment{ id status createdAt meta } } } } } }" \
      "{\"e\":\"$ENV_SBX\"}" \
    | python3 "$HERE/sb_fmt.py" sandbox
    ;;

  # ── variable NAMES (values are never printed) ───────────────────────────
  vars)
    local_env="${2:-$ENV_SBX}"
    gql "query(\$e:String!){ environment(id:\$e){ variables{ edges{ node{ name } } } } }" \
      "{\"e\":\"$local_env\"}" \
    | python3 -c 'import json,sys;d=json.load(sys.stdin)["data"]["environment"]
ns=sorted(e["node"]["name"] for e in d["variables"]["edges"])
print(len(ns),"variables:"); print(" ".join(ns))'
    ;;

  # ── sandbox health ──────────────────────────────────────────────────────
  health)
    curl -sS -m 25 "$SBX_URL/health" | python3 -m json.tool | head -n 40 ;;

  # ── sandbox logs ────────────────────────────────────────────────────────
  logs)
    gql "query(\$e:String!){ environment(id:\$e){ deployments(first:3){ edges{ node{
      id status createdAt logs } } } } }" "{\"e\":\"$ENV_SBX\"}" \
    | python3 -c 'import json,sys
d=json.load(sys.stdin)["data"]["environment"]["deployments"]["edges"]
for x in d: print("---", x["node"]["status"], x["node"]["createdAt"], "---"); print((x["node"].get("logs") or "")[-4000:])'
    ;;

  # ── DEPLOY THE SANDBOX at a commit (the safe deploy) ─────────────────────
  #   ./sb.sh deploy-sandbox <commitSha>
  deploy-sandbox)
    sha="${2:?usage: sb.sh deploy-sandbox <commitSha>}"
    gql "mutation(\$s:String!,\$e:String!,\$c:String!){ serviceInstanceDeployV2(
         serviceId:\$s, environmentId:\$e, commitSha:\$c) }" \
      "{\"s\":\"$SVC_SBX\",\"e\":\"$ENV_SBX\",\"c\":\"$sha\"}" \
    | python3 -c 'import json,sys;d=json.load(sys.stdin)
print("sandbox deployment:", d.get("data",{}).get("serviceInstanceDeployV2") or d.get("errors"))'
    ;;

  # ── DANGER: production deploy. Requires the explicit word ALLOW-PROD. ───
  deploy-prod)
    [[ "${2:-}" == "ALLOW-PROD" ]] || { echo "refused: pass ALLOW-PROD to deploy production"; exit 3; }
    sha="${3:?usage: sb.sh deploy-prod ALLOW-PROD <commitSha>}"
    gql "mutation(\$s:String!,\$e:String!,\$c:String!){ serviceInstanceDeployV2(
         serviceId:\$s, environmentId:\$e, commitSha:\$c) }" \
      "{\"s\":\"$SVC_PROD\",\"e\":\"$ENV_PROD\",\"c\":\"$sha\"}" \
    | python3 -c 'import json,sys;d=json.load(sys.stdin)
print("PRODUCTION deployment:", d.get("data",{}).get("serviceInstanceDeployV2") or d.get("errors"))'
    ;;

  # ── re-sync the sandbox variables from production ───────────────────────
  sync-vars)
    python3 "$(dirname "$0")/sb_sync_vars.py" ;;

  # ── the trigger that makes Railway follow the test branch ───────────────
  retrigger)
    gql "mutation(\$i:DeploymentTriggerCreateInput!){ deploymentTriggerCreate(input:\$i){
      id provider branch repository environmentId serviceId } }" \
      "{\"i\":{\"projectId\":\"$PRJ\",\"environmentId\":\"$ENV_SBX\",\"serviceId\":\"$SVC_SBX\",
               \"provider\":\"github\",\"repository\":\"lesanifarzane-cmyk/Zaramonad1\",
               \"branch\":\"$BRANCH\",\"checkSuites\":false,\"rootDirectory\":\"/\"}}" \
    | python3 -c 'import json,sys;print(json.load(sys.stdin))'
    ;;

  *)
    cat <<'USAGE'
VIVA Railway sandbox helper

  sb.sh status                     both environments + deployments
  sb.sh vars [envId]               variable NAMES only (values never printed)
  sb.sh health                     sandbox /health JSON
  sb.sh logs                       sandbox deployment logs
  sb.sh sync-vars                  re-copy production variables into the sandbox
  sb.sh retrigger                  (re)create the test-branch deployment trigger
  sb.sh deploy-sandbox <sha>       deploy the SANDBOX at a commit      ← safe
  sb.sh deploy-prod ALLOW-PROD <sha>  deploy PRODUCTION                ← guarded

  sb.sh prod-id | sandbox-id       the ids, for scripts
USAGE
    ;;
esac
