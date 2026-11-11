# Railway variable audit — 2026-10-24

## Authoritative result

- User attachment: **80** unique, nonsecret application variables.
- Protected values added from the rotated private store: **4**.
- Final user-managed Railway collection: **84** unique variables.
- Railway-provided/system variables: not uploaded, replaced, or counted in the
  collection mutation.
- Value-bearing deployment artifact: `env_zaramonad1.json.enc` (AES-256-CBC,
  PBKDF2-SHA256, 250,000 iterations).
- Value-free authoritative key manifest: `env_zaramonad1.manifest.json`.

The encrypted artifact contains 83 entries. `TELEGRAM_TOKEN` is intentionally
injected from the independently configured GitHub Actions secret at runtime,
then a hard guard verifies the final map has exactly 84 keys before the API is
called.

## Four reconciled values

| Key | Attachment | Authoritative | Evidence/impact |
|---|---:|---:|---|
| `EXPERIMENTAL_TLBREAK_ENABLED` | `true` | `false` | The validated lane remains enabled independently by `VIVA_TLBREAK_ENABLED=true`; the legacy experimental switch is not required. |
| `P1234_MIN_ADX` | `0` | `20` | Preserves the promoted ADX guard. `EXPERIMENTAL_P1234_ENABLED=false`, so this does not activate the experimental detector. |
| `PINWALL_QUALITY_ENABLED` | `false` | `true` | Matches the current Settings default and registered quality lane. |
| `PINWALL_QUALITY_MIN_SCORE` | `0` | `60` | Preserves the current calibrated gate rather than disabling quality filtering. |

## Seven later controls without count inflation

Five values in the protected 67-key candidate exactly equal source defaults and
are therefore intentionally omitted from the Railway collection:

| Key | Effective source default |
|---|---:|
| `BOT_KV_CACHE_MAX_ENTRIES` | `4096` |
| `BOT_KV_CACHE_SECONDS` | `900` |
| `CANDIDATE_ACTIVE_CACHE_SECONDS` | `900` |
| `PHANTOM_SWEEP_SECONDS` | `900` |
| `REALTIME_DB_CACHE_SECONDS` | `60` |

The two Railway deployment controls are represented as config-as-code instead
of service variables:

| Former variable | `railway.json` equivalent |
|---|---|
| `RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0` | `deploy.overlapSeconds="0"` |
| `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=10` | `deploy.drainingSeconds="10"` |

This preserves the same runtime/cost behavior while honoring the exact
84-variable reference contract.

## External validation (values not logged)

- Replacement Telegram token: `getMe` succeeded for `viva_analysis_bot`.
- Gemini key: authenticated model listing succeeded.
- Supabase/PostgreSQL URL: read-only connection succeeded; 13 public tables.
- Application password: present and nonempty; plaintext was not printed.

## Source-tree secret remediation

The audit also found a previously rotated Supabase DSN embedded in
`tools/alert_snapshot.py` as two adjacent literals. It was removed from the
current tree; the tool now requires `DATABASE_URL` at runtime and remains
read-only. Exact-value and Python-AST scans find no current or prior protected
value in the deployable tree. The already-rotated literal remains only in older
Git history; no history rewrite or change to the original repository was made.

## Deployment invariants

- Target: `lesanifarzane-cmyk/Zaramonad1` → Railway project/service
  `Zaramonad1`.
- Branch: `release` only.
- Variables: one `variableCollectionUpsert`, `replace=true`,
  `skipDeploys=true`.
- Build: `serviceConnect` is the sole initial deployment trigger; no explicit
  deploy/redeploy mutation follows it.
- Readiness: both core platform stability and absence of an active
  signup/provisioning pause are required before `projectCreate`.
