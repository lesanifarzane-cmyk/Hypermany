#!/usr/bin/env bash
# R62-ARENA Railway ops — access | usage | backup | runtime-audit |
# set-deep-cadence-15 | stop-sandbox
# Deploys are intentionally excluded; use the release-only guarded workflow.
# stop-sandbox removes only the deployment whose authenticated inventory maps
# to the exact service name mon.setup-sandbox; production is identity-guarded.
# Runs in GitHub Actions (.github/workflows/railway-ops.yml) or locally:
#   export RAILWAY_TOKEN=<project token>   # never commit it
#   bash ops/railway/ops.sh access
# SECURITY: prints names/status only. Variable VALUES and DB URLs are masked
# (GitHub ::add-mask::) and only ever leave the runner inside an AES-256
# encrypted archive (backup) protected by BACKUP_PASSPHRASE.
set -euo pipefail
ACTION="${1:-access}"
SERVICE="${2:-${RAILWAY_SERVICE:-}}"
HERE="$(cd "$(dirname "$0")" && pwd)"
mask() { [ -n "${GITHUB_ACTIONS:-}" ] && [ -n "$1" ] && echo "::add-mask::$1" || true; }

# The fixed cadence mutation uses the account GraphQL API directly and must not
# depend on an unrelated npm/CLI install. All other ops actions use Railway CLI.
if [ "$ACTION" != "set-deep-cadence-15" ]; then
  command -v railway >/dev/null || npm i -g @railway/cli >/dev/null 2>&1
  railway --version
fi

services() { python3 "$HERE/rw_api.py" access | sed -n 's/^- \([^ ]*\)  id=.*/\1/p'; }

case "$ACTION" in
  access)
    python3 "$HERE/rw_api.py" access
    echo; echo "== variable NAMES per service (values never printed)"
    for s in $(services); do
      echo "- $s:"
      railway variables --service "$s" --json 2>/dev/null \
        | python3 -c 'import json,sys; d=json.load(sys.stdin); print("   ", " · ".join(sorted(d)))' \
        || echo "    (cannot read variables of $s)"
    done
    ;;
  usage)
    python3 "$HERE/rw_api.py" usage
    if [ -f "$HERE/cost_diag.py" ]; then
      echo
      python3 "$HERE/cost_diag.py"
    fi
    ;;
  runtime-audit)
    # Read-only, allowlisted scanner controls only. Secret/chat/database values
    # are never selected and therefore can never reach the job log.
    for s in $(services); do
      [ "$s" = "mon.setup" ] || continue
      tmp="$(mktemp)"
      railway variables --service "$s" --json > "$tmp" 2>/dev/null
      python3 - "$tmp" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
keys = [
 "APP_VERSION", "WATCHLIST_MAX_SYMBOLS", "WATCHLIST_PREFILTER_SYMBOLS",
 "WATCHLIST_TOP_TURNOVER", "WATCHLIST_TOP_RELATIVE_VOLUME",
 "WATCHLIST_ALLOWED_ASSET_CLASSES", "WATCHLIST_MAX_FOREX_SYMBOLS",
 "WATCHLIST_MAX_TRADFI_SYMBOLS", "SPOT_SYMBOL_LIMIT",
 "FULL_SCAN_MINUTES", "MONITOR_MINUTES", "MONITOR_OFFSET_MINUTE",
 "VIVA_WATCH_PER_SCAN", "VIVA_MAX_SIGNALS_PER_DAY",
 "TIER_DEEP_MINUTES", "TIER_GUARD_ENABLED", "TIER_GUARD_SECONDS",
 "TIER_DEEP_BURST_MINUTES", "TIER_DEEP_BURST_MIN_HITS",
 "TIER_DEEP_BURST_WINDOW_MINUTES", "TIER_SPOT_DEEP_MINUTES",
 "ALBROX_ENABLED", "PINVAL_ENABLED", "VIVA_TLBREAK_ENABLED",
 "EXPERIMENTAL_TLBREAK_ENABLED", "TECHCLASSIC_ENABLED",
 "CORE_V7_SETUPS_ENABLED", "PINWALL_QUALITY_ENABLED",
 "PINWALL_QUALITY_MIN_SCORE", "SKIP_DEAD_GATE_CANDIDATES",
 "VIVA_SETUP_CANDLE_MIN", "VIVA_CANDLE_MIN", "VIVA_SPOT_CANDLE_MIN",
 "VIVA_SETUP_WEEKLY_LICENCE", "MAX_SIGNALS_PER_SYMBOL_TRIGGER",
 "VIVA_MAX_CONCURRENT_POSITIONS", "VIVA_PREBREAK_ENABLED",
 "VIVA_PREBREAK_EVERY_MIN", "VIVA_PREBREAK_MAX_PER_CYCLE",
 "VIVA_PREBREAK_DAILY_CAP", "VIVA_SCORE10_WINDOW_ENABLED",
 "VIVA_SCORE10_WINDOW_TZ", "VIVA_SCORE10_WINDOW_START_HOUR",
 "VIVA_SCORE10_WINDOW_END_HOUR", "DATA_PROVIDER", "OURBIT_BASE_URL",
 "OURBIT_MIN_REQUEST_INTERVAL", "OURBIT_TIMEOUT_SECONDS",
 "OUTBOX_RETRY_BASE_SECONDS", "OUTBOX_RETRY_MAX_SECONDS",
 "OUTBOX_RETRY_MAX_ATTEMPTS"
]
print("== SAFE RUNTIME CONTROL VALUES: mon.setup/production")
for k in keys:
    print(f"{k}={d[k] if k in d else '<unset -> code default>'}")
PY
      rm -f "$tmp"
    done
    ;;
  set-deep-cadence-15)
    # Deliberately specific: not a generic variable editor. The Python guard
    # resolves mon.setup/production, verifies the complete 84-key name set,
    # changes only the two cadence keys with skipDeploys=true, then proves that
    # unrelated values and the active deployment identity did not move.
    python3 "$HERE/set_deep_cadence.py"
    ;;
  stop-sandbox)
    # Destructive but reversible: remove the active sandbox deployment while
    # retaining the service/config for a later explicit redeploy.  Never accept
    # a caller-supplied service name or ID at this boundary.
    : "${RAILWAY_STOP_CONFIRM:?RAILWAY_STOP_CONFIRM is required}"
    [ "$RAILWAY_STOP_CONFIRM" = "STOP-MON-SETUP-SANDBOX" ] || {
      echo "refusing stop: confirmation must be STOP-MON-SETUP-SANDBOX"; exit 2;
    }
    # Resolve the SANDBOX environment explicitly.  The default inspector target
    # is production; reusing that ID here previously made the command point at
    # the wrong environment even though the service-name guard looked correct.
    inventory="$(python3 "$HERE/rw_api.py" access sandbox)"
    sandbox_id="$(sed -n 's/^- mon\.setup-sandbox  id=\([^ ]*\).*/\1/p' <<<"$inventory")"
    production_id="$(sed -n 's/^- mon\.setup  id=\([^ ]*\).*/\1/p' <<<"$inventory")"
    environment_id="$(sed -n 's/^environment_id=//p' <<<"$inventory" | head -1)"
    environment_name="$(sed -n 's/^environment_name=//p' <<<"$inventory" | head -1)"
    sandbox_deployment_id="$(sed -n '/^- mon\.setup-sandbox  id=/{n;s/.*deployment_id=//p;q;}' <<<"$inventory")"
    [ "$(grep -c '^- mon\.setup-sandbox  id=' <<<"$inventory")" -eq 1 ] || {
      echo "refusing stop: exact sandbox service did not resolve uniquely"; exit 3;
    }
    [ "$(grep -c '^- mon\.setup  id=' <<<"$inventory")" -eq 1 ] || {
      echo "refusing stop: production identity did not resolve uniquely"; exit 3;
    }
    [ -n "$sandbox_id" ] && [ -n "$production_id" ] \
      && [ -n "$environment_id" ] && [ "$environment_name" = "sandbox" ] \
      && [ "$sandbox_id" != "$production_id" ] || {
      echo "refusing stop: service/environment identity guard failed"; exit 3;
    }
    echo "validated target: mon.setup-sandbox id=$sandbox_id environment=$environment_name/$environment_id"
    echo "protected production: mon.setup id=$production_id"
    if [ -z "$sandbox_deployment_id" ] || [ "$sandbox_deployment_id" = "None" ]; then
      echo "sandbox already has no deployment; nothing to stop"
      exit 0
    fi
    echo "validated sandbox deployment: $sandbox_deployment_id"
    railway down --service "$sandbox_id" --environment "$environment_id" --yes
    echo "sandbox deployment removed; mon.setup production was not targeted"
    ;;
  backup)
    : "${BACKUP_PASSPHRASE:?BACKUP_PASSPHRASE secret is required for backup}"
    mask "$BACKUP_PASSPHRASE"
    STAMP="$(date -u +%Y%m%d-%H%M%S)"
    WORK="$(mktemp -d)"; OUT="${BACKUP_OUT:-$PWD/backup-out}"; mkdir -p "$OUT"
    echo "== project snapshot"; python3 "$HERE/rw_api.py" access > "$WORK/project.txt" || true
    DBURL=""
    for s in $(services); do
      railway variables --service "$s" --json > "$WORK/vars-$s.json" 2>/dev/null || continue
      # mask every value before anything else can echo it
      python3 - "$WORK/vars-$s.json" <<'PY' | while read -r v; do mask "$v"; done
import json,sys
for v in json.load(open(sys.argv[1])).values():
    v=str(v)
    if len(v)>=6: print(v)
PY
      for k in DATABASE_PUBLIC_URL DATABASE_URL; do
        v="$(python3 -c "import json,sys;print(json.load(open('$WORK/vars-$s.json')).get('$k',''))")"
        if [ -n "$v" ] && [ -z "$DBURL" ] && ! grep -q "railway.internal" <<<"$v"; then DBURL="$v"; echo "db source: $s/$k"; fi
      done
      echo "vars saved (encrypted later): $s ($(python3 -c "import json;print(len(json.load(open('$WORK/vars-$s.json'))))" ) keys)"
    done
    if [ -n "$DBURL" ]; then
      mask "$DBURL"
      if ! command -v pg_dump >/dev/null || [ "$(pg_dump --version | grep -oE '[0-9]+' | head -1)" -lt 17 ]; then
        sudo install -d /usr/share/postgresql-common/pgdg
        sudo curl -fsSo /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc
        echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(lsb_release -cs)-pgdg main" | sudo tee /etc/apt/sources.list.d/pgdg.list >/dev/null
        sudo apt-get -qq update && sudo apt-get -qq install -y postgresql-client-17 >/dev/null
        export PATH="/usr/lib/postgresql/17/bin:$PATH"
      fi
      echo "== pg_dump public application schema ($(pg_dump --version))"
      # Supabase's connection role intentionally cannot lock managed auth,
      # storage or realtime schemas.  The application owns public; scope both
      # dumps explicitly so a managed-schema permission cannot abort backups.
      pg_dump "$DBURL" --no-owner --no-privileges --schema=public -Fc -f "$WORK/db.dump"
      pg_dump "$DBURL" --no-owner --no-privileges --schema=public --schema-only -f "$WORK/schema.sql"
      ls -la "$WORK/db.dump" | awk '{print "db.dump bytes:",$5}'
    else
      echo "!! no reachable DATABASE_URL — if the app uses SQLite on a volume, run: railway ssh -s <svc> 'sqlite3 \$DB_PATH .dump' > db.sql"
    fi
    git rev-parse HEAD > "$WORK/git_head.txt" 2>/dev/null || true
    tar -C "$WORK" -czf "$WORK/../viva-railway-$STAMP.tgz" .
    gpg --batch --yes --pinentry-mode loopback --passphrase "$BACKUP_PASSPHRASE" \
        --symmetric --cipher-algo AES256 -o "$OUT/viva-railway-$STAMP.tgz.gpg" "$WORK/../viva-railway-$STAMP.tgz"
    (cd "$OUT" && sha256sum "viva-railway-$STAMP.tgz.gpg" | tee "viva-railway-$STAMP.sha256")
    shred -u "$WORK"/* "$WORK/../viva-railway-$STAMP.tgz" 2>/dev/null || rm -rf "$WORK"
    echo "encrypted backup ready: $OUT/viva-railway-$STAMP.tgz.gpg"
    echo "restore: gpg -d FILE.gpg | tar xz ; pg_restore --no-owner -d \"\$NEW_DATABASE_URL\" db.dump"
    ;;
  *) echo "unknown action $ACTION"; exit 2;;
esac
