#!/usr/bin/env bash
# R62-ARENA Railway ops — access | usage | backup | migration-backup |
# runtime-audit | set-deep-cadence-15
# Deploys are intentionally excluded; use the release-only guarded workflow.
# The migrated destination has one exact production service named Setup 4 and
# no GitHub provider, repository source, deployment trigger, or sandbox.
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
if [ "$ACTION" != "set-deep-cadence-15" ] && [ "$ACTION" != "migration-backup" ]; then
  command -v railway >/dev/null || npm i -g @railway/cli >/dev/null 2>&1
  railway --version
fi

services() {
  python3 "$HERE/rw_api.py" access \
    | sed -n 's/^- \(.*\)  id=.*/\1/p'
}

case "$ACTION" in
  access)
    python3 "$HERE/rw_api.py" access
    echo; echo "== variable NAMES per service (values never printed)"
    while IFS= read -r s; do
      [ -n "$s" ] || continue
      echo "- $s:"
      railway variables --service "$s" --json 2>/dev/null \
        | python3 -c 'import json,sys; d=json.load(sys.stdin); print("   ", " · ".join(sorted(d)))' \
        || echo "    (cannot read variables of $s)"
    done < <(services)
    ;;
  usage)
    python3 "$HERE/rw_api.py" usage
    # Hourly cost diagnostic: per-hour CPU/RAM/egress/disk with a $ integration,
    # the deployment list and a normalized, secret-free runtime log tally.
    if [ -f "$HERE/cost_diag.py" ]; then
      echo
      python3 "$HERE/cost_diag.py" || echo "(cost diag unavailable)"
    fi
    ;;
  runtime-audit)
    # Read-only, allowlisted scanner controls only. Secret/chat/database values
    # are never selected and therefore can never reach the job log.
    while IFS= read -r s; do
      [ "$s" = "Setup 4" ] || continue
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
print("== SAFE RUNTIME CONTROL VALUES: Setup 4/production")
for k in keys:
    print(f"{k}={d[k] if k in d else '<unset -> code default>'}")
PY
      rm -f "$tmp"
    done < <(services)
    ;;
  set-deep-cadence-15)
    # Deliberately specific: not a generic variable editor. The Python guard
    # resolves Setup 4/production, verifies the complete reviewed key set,
    # changes only the two cadence keys with skipDeploys=true, then proves that
    # unrelated values and the active deployment identity did not move.
    python3 "$HERE/set_deep_cadence.py"
    ;;
  migration-backup)
    : "${SETUP4_MIGRATION_PASSPHRASE:?SETUP4_MIGRATION_PASSPHRASE is required}"
    WORK="$(mktemp -d)"
    PLAIN=""
    cleanup_migration_backup() {
      [ -z "$PLAIN" ] || shred -u "$PLAIN" 2>/dev/null || rm -f "$PLAIN"
      rm -rf "$WORK"
    }
    trap cleanup_migration_backup EXIT
    chmod 700 "$WORK"
    STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
    OUT="${BACKUP_OUT:-$PWD/backup-out}"
    mkdir -p "$OUT" "$WORK/stage/source" "$WORK/stage/database"
    chmod 700 "$OUT"
    python3 "$HERE/setup4_current_migration_backup.py" --output "$WORK/stage"
    git archive --format=tar.gz --output="$WORK/stage/source/release-tree.tar.gz" HEAD
    git rev-parse HEAD > "$WORK/stage/source/release-sha.txt"
    VAR_FILE="$WORK/stage/raw/variables-production-service-resolved.json"
    DBURL="$(python3 - "$VAR_FILE" <<'PY'
import json,sys
print(json.load(open(sys.argv[1])).get("DATABASE_URL", ""))
PY
)"
    [ -n "$DBURL" ] || { echo "::error::DATABASE_URL not captured"; exit 3; }
    mask "$DBURL"
    if ! command -v pg_dump >/dev/null || [ "$(pg_dump --version | grep -oE '[0-9]+' | head -1)" -lt 17 ]; then
      sudo install -d /usr/share/postgresql-common/pgdg
      sudo curl -fsSo /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc
      echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(lsb_release -cs)-pgdg main" \
        | sudo tee /etc/apt/sources.list.d/pgdg.list >/dev/null
      sudo apt-get -qq update
      sudo apt-get -qq install -y postgresql-client-17 >/dev/null
      export PATH="/usr/lib/postgresql/17/bin:$PATH"
    fi
    # RLS-enabled Radar tables allow only viva_app with USING(true); enabling
    # row security here reads exactly what the app role may read, without bypass.
    pg_dump "$DBURL" --schema=public --format=custom --compress=9 \
      --enable-row-security --no-owner --no-privileges --file "$WORK/stage/database/supabase-public.pgdump"
    pg_dump "$DBURL" --schema=public --schema-only --format=plain \
      --no-owner --no-privileges --file "$WORK/stage/database/supabase-public-schema.sql"
    pg_restore --list "$WORK/stage/database/supabase-public.pgdump" >/dev/null
    find "$WORK/stage" -type f -exec chmod 600 {} +
    (cd "$WORK/stage" && find . -type f -print0 | sort -z \
      | xargs -0 sha256sum > reports/SHA256SUMS)
    PLAIN="$WORK/setup4-current-$STAMP.tar.gz"
    tar -C "$WORK" -czf "$PLAIN" stage
    TARGET="$OUT/setup4-current-secure-migration-$STAMP.tar.gz.gpg"
    gpg --batch --yes --pinentry-mode loopback \
      --passphrase "$SETUP4_MIGRATION_PASSPHRASE" --symmetric \
      --cipher-algo AES256 --output "$TARGET" "$PLAIN"
    sha256sum "$TARGET" > "$OUT/SHA256SUMS"
    gpg --batch --quiet --pinentry-mode loopback \
      --passphrase "$SETUP4_MIGRATION_PASSPHRASE" --decrypt "$TARGET" \
      | tar tzf - >/dev/null
    echo "migration_backup=PASS encrypted_artifacts=1 plaintext_artifacts=0"
    ;;
  backup)
    : "${BACKUP_PASSPHRASE:?BACKUP_PASSPHRASE secret is required for backup}"
    mask "$BACKUP_PASSPHRASE"
    STAMP="$(date -u +%Y%m%d-%H%M%S)"
    WORK="$(mktemp -d)"; OUT="${BACKUP_OUT:-$PWD/backup-out}"; mkdir -p "$OUT"
    echo "== project snapshot"; python3 "$HERE/rw_api.py" access > "$WORK/project.txt" || true
    DBURL=""
    while IFS= read -r s; do
      [ -n "$s" ] || continue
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
    done < <(services)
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
