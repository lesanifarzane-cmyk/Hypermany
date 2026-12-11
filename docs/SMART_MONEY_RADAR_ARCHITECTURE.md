# VIVA Smart Money Radar — Architecture and Review Contract

**Status:** pre-deployment implementation. Feature and Telegram publication are off by default. No production deployment, Telegram message, Supabase migration, service, replica, volume, or paid resource has been created by this rollout.

## 1. Boundary and non-goals

Smart Money Radar is a logically isolated, read-only observer inside the existing Railway process. It:

- reads only official, public Hyperliquid endpoints;
- never signs, places, cancels, or amends an order;
- never accepts or stores a private key;
- never imports VIVA signal routing or mutates the existing confirmation template;
- never publishes to an active VIVA destination; the sole allowed target is the explicitly retired VIVA Moon Signals channel after its legacy publisher is proven off;
- cannot block scanner startup or enter the scanner supervision/restart loop.

`combined_service.py` starts it behind `SMART_MONEY_ENABLED`. All parsing/config/runtime errors are caught at that boundary. The scanner and `/healthz` start normally if Radar is disabled, blocked, or failed.

## 2. Data flow

```text
Daily fixed-source candidate hints + optional pinned addresses
          |
          +-- vault-address/leader exclusion
          +-- broad source-only pool (bounded to <=120)
          +-- one-call documented userFills candidate screen
          +-- full official verification of screen survivors only
          +-- atomic <=30 registry rotation
          |
          +-- bounded REST bootstrap/history/reconciliation
          |     userFillsByTime + userFunding
          |     clearinghouseState + spotClearinghouseState
          |     spotMeta (cached)
          |
          +-- ranking (all registry wallets)
          |     30D/90D net realized PnL, win rate, profit factor,
          |     drawdown, consistency, duration, leverage/risk,
          |     sample size, freshness, completeness, alt activity
          |
          +-- top <=10 unique users (official per-IP WS constraint)
                one reused WebSocket connection
                userFills subscriptions
                         |
                  bounded in-memory queue
                         |
                startPosition transition verifier
                         |
          one DB transaction: fill dedup + event + next position
                         |
                  durable Telegram outbox
                         |
       current VIVA bot + retired Moon channel only
       (independent Radar credential env, gate, and template)
```

The initial WebSocket `isSnapshot:true` payload is ignored for event creation. It can never manufacture a live event. REST reconciliation is the recovery authority after queue overflow, reconnect, restart, state mismatch, or a missed interval. Registry wallets outside the top-10 stream receive one bounded cursor poll per hour by default; those coherent post-baseline transitions retain the full lifecycle and outbox contract, while crash/reconnect recovery remains separately labelled and is not published by default.

## 3. Official Hyperliquid API inventory

Base URLs are fail-closed to exactly:

- `wss://api.hyperliquid.xyz/ws`
- `https://api.hyperliquid.xyz/info`

| Transport | Official operation | Purpose | Local policy |
|---|---|---|---|
| WS | `userFills` subscription | Live fills for selected wallets | One reused connection, <=10 unique users |
| REST info | `userFills` | One-call candidate activity screen | official `aggregateByTime=true`; loose candidate gate only, never a final metric |
| REST info | `userFillsByTime` | Initial 95-day bounded history and recovery | official `aggregateByTime=true` (coherent order transitions), inclusive cursor boundary, stable dedup, page cap |
| REST info | `userFunding` | Net realized accounting including funding | Timestamp/tail-ID dedup, page cap |
| REST info | `clearinghouseState` | Perpetual position snapshot | Bootstrap/reconciliation; documented weight 2 |
| REST info | `spotClearinghouseState` | Spot balance snapshot | Bootstrap/reconciliation |
| REST info | `spotMeta` | Map official `@index` spot IDs | Process cache |
| REST info | `portfolio` | Available for bounded validation/audit | Implemented, not polled by the runtime |

The local default budget is 600 request-weight/minute, below the documented aggregate allowance. Discovery and full-registry refresh share one serialized maintenance lane, and background discovery reserves 20% (capped at 120 weight/minute) for foreground lifecycle reconciliation. Discovery first builds and deterministically screens a broad source-only pool (normally twice the full-verification limit, always capped at 120). Each wallet without reusable evidence receives one documented aggregated `userFills` call. That cheap screen applies deliberately loose activity, diversity, exit-sample, freshness, parse-coherence, and internal `startPosition`-chain gates; its counts are candidate hints, never ranking facts. A full 2,000-row recent response is right-censored, so low activity/diversity in that subset is advisory rather than a hard rejection. The shortlist reserves one quarter of its seats for these capped-uncertain wallets, preventing a recent BTC-heavy regime from hiding an otherwise eligible 95-day altcoin record. Screen evidence is persisted and can be reused for seven days. Only shortlisted wallets consume bounded 95-day fill/funding verification. Complete candidate states then advance incrementally from persisted verified-through cursors and tail IDs. Incomplete/page-capped candidates are retained as ineligible evidence and are not full-history polled again for 30 days. HTTP 429/5xx and transport retries are bounded with backoff. It is not a promise that unrelated processes sharing the same IP consume zero weight. Reconnect uses exponential backoff with jitter; no connection-per-wallet and no aggressive reconnect are used.

Hyperliquid's documented official API has no public wallet discovery/leaderboard endpoint. The exact fixed files `https://stats-data.hyperliquid.xyz/Mainnet/leaderboard` and `/Mainnet/vaults` are therefore used only as untrusted candidate indexes. Their PnL, ROI, volume, rank, positions, and lifecycle data never become Radar facts. Vault addresses and advertised vault leaders are removed. The one-call screen then filters obviously unsuitable wallets without selecting or ranking them; every selected wallet still receives full documented-API recomputation of all final metrics and completeness evidence. Source hashes, screen outcomes, every verification outcome, and the selected registry are persisted. A failed or empty run is audited but cannot erase a healthy registry. Optional `SMART_MONEY_WALLETS` entries are pinned public addresses, not a substitute for verification of discovered rankings.

Altcoin-focus evidence is deliberately crypto-only. Native non-BTC/ETH perps and officially resolved spot pairs may count. Colon-prefixed HIP-3/builder markets can represent equities, indices, commodities, or other synthetic exposures, and the fill payload has no authoritative asset-class flag; they therefore do **not** count as altcoins. Opaque `@index` spot assets also do not count until `spotMeta` resolves them. This fail-closed rule prevents GOLD, SP500, GOOGL, oil, and similar markets from manufacturing an altcoin-qualified wallet. Persisted analytics carry a semantic version; a classification-version change invalidates incremental/cooldown reuse and forces a clean bounded full rebuild rather than mixing old and new market classes.

## 4. Transition and identity contract

A fill is classifiable only if its official `startPosition` equals the durable signed size for that wallet/asset. Otherwise it is recorded fail-closed and reconciliation is requested.

Supported base transitions:

- `OPEN`: zero -> non-zero
- `INCREASE`: same sign, larger absolute size
- `REDUCE`: same sign, smaller non-zero absolute size
- `CLOSE`: non-zero -> zero
- `REVERSE`: sign changes; one stable event with explicit CLOSE and OPEN legs
- `LIQUIDATION`: label only when the source contains explicit liquidation evidence; its base transition remains recorded

Price-only movement, missing `startPosition`, malformed data, negative SPOT state, initial snapshots, and contradictory position state cannot become a confirmed event.

Stable identities:

- fill: official `tid` first, deterministic wallet/hash/order/time/asset/side/size/price fallback;
- event: wallet + asset + fill + event type + before/after sizes;
- position: `VSM-<ASSET>-<digest>` from wallet + asset + opening fill;
- report: one deterministic ID per Iran-calendar report date.

The position code remains unchanged through INCREASE/REDUCE/CLOSE. REVERSE closes the old accounting leg and creates a new position code.

## 5. Durable ledger and outbox

All tables have the `smart_money_` prefix and reuse the existing PostgreSQL connection pool:

- `smart_money_wallets`: registry, cursors, bounded aggregate analytics, rankings;
- `smart_money_positions`: current durable signed state and reply-chain receipts;
- `smart_money_fills`: stable fill dedup claims;
- `smart_money_events`: immutable lifecycle ledger plus delivery state;
- `smart_money_assets`: first/last ledger activity for new/dormant labels;
- `smart_money_reports`: persist-before-publish daily reports;
- `smart_money_discovery_runs`: immutable source hashes, counts, status, and summary;
- `smart_money_discovery_candidates`: per-run official metrics/completeness evidence and selection decision;
- `smart_money_leases`: singleton ownership across replicas.

The reviewed SQL is in `database/migrations/20261019_smart_money_radar.sql`. Runtime DDL is idempotent, but must not be activated in production before approval. Every PostgreSQL Radar table has row-level security enabled with no PostgREST-facing policy; the ledger remains server-only even though Supabase grants API roles default privileges on newly created `public` tables.

Event persistence, fill dedup, next position state, analytics state, and outbox status commit before Telegram is called. The active in-memory and delivery queues are bounded. Overflow remains an immutable ledger event and is promoted as capacity returns. Delivered terminal records have retention controls.

Delivery semantics are **at least once**, not exactly once. A process can die after Telegram accepted a message but before its receipt committed. Stable visible IDs make such ambiguity auditable; the implementation does not make an impossible exactly-once claim.

## 6. Reply-chain and Telegram isolation

The Radar formatter is standalone (`smart_money/formatting.py`). It does not import `bot/messages_v7.py`; it only mirrors the VIVA confirmation visual grammar:

- strong confirmation-style title and immutable code;
- compact symbol/market/direction and wallet/rank rows;
- `━━━━━━━━━━━━━━━━━━━━` major section rules;
- explicit entry/update facts;
- VIVAMON-Labs-Pro signature.

OPEN starts a chain. INCREASE, REDUCE, CLOSE, and later updates reply to the preceding delivered event. REVERSE replies to the old chain and starts the new position chain at its own message. If a recovery leg was intentionally not published, the next live event replies to the nearest delivered ancestor.

Every message states that it is a public-wallet observation, not a signal or proof of future intent. Horizon labels are estimates:

- `SCALP` or `SWING` from validated historical duration/sample quality;
- `SPOT HOLD` for spot;
- confidence is high/medium/low and the evidence basis is printed.

Telegram publishing reuses the **same current VIVA bot**, while retaining an independent Radar credential variable, feature gate, formatter, and outbox. Activation proves `SMART_MONEY_TELEGRAM_BOT_TOKEN == TELEGRAM_TOKEN`; requires the exact retired `CHAT_ID_VIVA_SIGNALS` destination; requires `SMART_MONEY_ALLOW_RETIRED_MOON_DESTINATION=1`; and requires `VIVA_SEND_JOURNAL` to be explicitly false so the old publisher cannot share that channel. In delivery policy, an explicit false is a global hard-off for every setup family (including Spot and legacy/unknown families), rather than only a cost-saver-profile preference. Before an outbox worker starts, read-only `getMe`, `getChat`, and `getChatMember` calls prove exact channel identity and bot post permission—no probe message is sent. Any mismatch fails Radar in isolation. With `SMART_MONEY_TELEGRAM_ENABLED=0`, ledger events are persisted with a non-publish status and no test/live message is sent.

## 7. Ranking contract

Eligibility requires:

- complete enough data;
- minimum valid closed-trade sample (default 20);
- positive net realized PnL in both 30D and 90D;
- 90D profit factor >=1;
- fresh activity (default hard low-confidence threshold: 14 days);
- default altcoin activity ratio >=55%;
- default >=3 unique altcoins in 90D.

Score weights (no single metric dominates):

| Component | Weight |
|---|---:|
| sample confidence | 14% |
| positive 30D/90D net PnL quality | 12% |
| 30D/90D win rate | 12% |
| profit factor | 14% |
| weekly consistency | 14% |
| drawdown quality | 10% |
| leverage/risk quality | 7% |
| largest-profit concentration | 5% |
| altcoin focus | 4% |
| freshness | 5% |
| duration evidence | 3% |

Hyperliquid's official realized exit legs (REDUCE/CLOSE/REVERSE) are the auditable sample unit for win rate and minimum-sample sufficiency, because a wallet need not flatten between decisions. A bounded history that starts inside an open position leaves cycle duration unknown but does not invalidate official in-window `closedPnl`, fee, asset, and exit cashflow. Full-flatten cycles remain separate duration/legacy evidence. Page caps, transport failures, parse/order contradictions, and `startPosition` mismatches remain blocking. Partial reductions recognize `closedPnl - fee` on their actual day. Funding is included in net realized PnL but excluded from trade profit-factor legs. Realized and unrealized values remain separate.

"New asset" means new relative to this durable ledger, not a claim about listing date. Dormant awakening is emitted only when the ledger's prior asset activity exceeds `SMART_MONEY_DORMANT_ASSET_DAYS` (default 21). The official API does not provide a trustworthy universal listing/discovery timestamp.

## 8. Daily report

At or after `SMART_MONEY_REPORT_HOUR_IRAN` (default 09:00), one deterministic report per Iran date is persisted. It contains:

- valid ranking rows;
- open-position count;
- daily lifecycle changes;
- 30D realized net and current unrealized values as separate fields;
- registry/live/low-confidence lifecycle counts;
- last valid data freshness.

A restart later in the day still creates the missing report; report ID dedup prevents a second report.

## 9. Environment variables

### Required only when Radar is approved for activation

- `SMART_MONEY_ENABLED=1`
- existing durable `DATABASE_URL`
- daily discovery is on by default; `SMART_MONEY_WALLETS` is optional for reviewed pinned public addresses

### Required only when Telegram publication is activated

- `SMART_MONEY_TELEGRAM_ENABLED=1`
- `SMART_MONEY_TELEGRAM_BOT_TOKEN` (must equal current `TELEGRAM_TOKEN`)
- `SMART_MONEY_TELEGRAM_CHAT_ID` (must equal retired `CHAT_ID_VIVA_SIGNALS`)
- `SMART_MONEY_ALLOW_RETIRED_MOON_DESTINATION=1`
- `VIVA_SEND_JOURNAL=0` explicitly (absence is not accepted as proof)

### Optional bounded controls (code defaults; not added to the protected 84-variable manifest)

- `SMART_MONEY_REGISTRY_LIMIT` (30, max 30)
- `SMART_MONEY_LIVE_WALLET_LIMIT` (10, max 10)
- `SMART_MONEY_DISCOVERY_ENABLED` (1)
- `SMART_MONEY_DISCOVERY_CANDIDATE_LIMIT` (60, max 120)
- `SMART_MONEY_DISCOVERY_INTERVAL_HOURS` (24, min 12)
- `SMART_MONEY_QUEUE_SIZE` (256)
- `SMART_MONEY_RECONCILE_SECONDS` (300; live top-10 snapshots/recovery)
- `SMART_MONEY_REGISTRY_POLL_SECONDS` (3600, min 900; one-page cursor poll for non-WS wallets)
- `SMART_MONEY_RANKING_INTERVAL_HOURS` (24)
- `SMART_MONEY_REPORT_HOUR_IRAN` (9)
- `SMART_MONEY_REST_WEIGHT_PER_MINUTE` (600, max 1000)
- `SMART_MONEY_REST_MAX_PAGES` (5)
- `SMART_MONEY_RECONNECT_BASE_SECONDS` (1)
- `SMART_MONEY_RECONNECT_MAX_SECONDS` (60)
- `SMART_MONEY_DELIVERY_MAX_ATTEMPTS` (8)
- `SMART_MONEY_EVENT_RETENTION_DAYS` (120)
- `SMART_MONEY_FILL_RETENTION_DAYS` (14)
- `SMART_MONEY_DORMANT_ASSET_DAYS` (21)
- `SMART_MONEY_MIN_CLOSED_TRADES` (20)
- `SMART_MONEY_MIN_ALTCOIN_RATIO` (0.55)
- `SMART_MONEY_MIN_UNIQUE_ALTCOINS` (3)
- `SMART_MONEY_PUBLISH_RECOVERED` (0)

Endpoint override names exist only for deterministic test/config parsing and activation rejects non-official values:

- `SMART_MONEY_HYPERLIQUID_WS_URL`
- `SMART_MONEY_HYPERLIQUID_INFO_URL`

## 10. Observability and resource policy

`/healthz` remains constant-time and scanner-owned. The cached `/health` diagnostic adds only non-secret Radar status: phase, running/lease state, wallet count, queue depth, recovery drops, last reconciliation, and counters. Wallet addresses, token, chat ID, DB URL, event payloads, and errors are not exposed.

No extra Railway service, replica, Redis, database, volume, cron service, or paid API is introduced. One daemon runtime, one reused WebSocket, bounded worker threads, and the existing DB pool are used. Actual CPU/RAM/network/storage impact is intentionally not claimed until an approved production canary provides before/after Railway metrics.

## 11. Activation sequence

1. Complete focused/full regressions and review the additive migration; take the existing DB backup required by operations policy.
2. Run bounded discovery and inspect every officially verified selection (up to 30; never pad the registry to a target count), plus retained completeness evidence; reject every capped or contradictory candidate.
3. Prove the existing VIVA bot is an administrator able to post in the exact retired VIVA Moon Signals channel; explicitly set `VIVA_SEND_JOURNAL=0` and confirm the legacy journal publisher is off.
4. Deploy code with `SMART_MONEY_ENABLED=0` and Telegram off.
5. Confirm scanner confirmation timing, monitor cadence, `/healthz`, CPU/RAM, DB pool, and logs are unchanged.
6. Apply/allow the isolated schema and enable Radar with Telegram still off.
7. Observe a bounded canary and reconcile ledger versus official REST snapshots; compare Railway resource metrics against the pre-rollout baseline.
8. Enable Radar Telegram only after destination/permission preflight passes. Never send a permission-test message to an active or wrong destination.

## 12. Rollback

Immediate rollback is `SMART_MONEY_TELEGRAM_ENABLED=0`, then `SMART_MONEY_ENABLED=0`. This stops publication and monitoring without touching scanner paths. Roll back the code deployment to the previously approved SHA if necessary. Do not drop `smart_money_*` tables during operational rollback; preserving them keeps dedup/cursors/audit history. Table removal, service deletion, volume deletion, or data deletion requires separate approval.
