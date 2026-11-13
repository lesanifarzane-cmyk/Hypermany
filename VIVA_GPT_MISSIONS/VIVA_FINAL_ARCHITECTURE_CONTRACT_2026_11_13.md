# VIVA — FINAL ARCHITECTURE CONTRACT — 2026-11-13

**Repository:** lesanifarzane-cmyk/Zaramonad1  
**Branch:** main (published docs) — Source baseline `4d63590` inspected READ-ONLY  
**Date:** 2026-11-13 — **Authoritative Contract — Supersedes all prior mission summaries**  
**Status:** `READ_ONLY_AUDIT_COMPLETE — NO SOURCE CHANGES`  
**Correction applied:** `AUTHORITATIVE PATTERN INVENTORY & CHANNEL/RECTANGLE GEOMETRY CORRECTION` — 2026-11-13 (in-place update of same 4 files, no 5th version)  
**Previous audit:** `4d63590` (CORRECTED CROSS-AUDIT) + `VIVA_DURABLE_CANDIDATE_LIFECYCLE_AUDIT`

> **Purpose:** Give GPT one complete, internally consistent technical contract so the subsequent surgical implementation misses no decision from project history. This is **NOT** an implementation — all P0-P3 patches remain in the blueprint, unexecuted.

---

## 1. HOW TO READ THIS DOCUMENT

- **USER_APPROVED_REQUIREMENT** — User explicitly approved (must be preserved).
- **VERIFIED_BY_SOURCE** — Proven by exact file:line in baseline `4d63590` (no test execution).
- **VERIFIED_BY_EXECUTED_TEST** — Proven by test that was actually run (none in this audit — see §14).
- **EXISTING_UNVERIFIED** — Code exists but not traced to active production call graph.
- **PROPOSED_NOT_IMPLEMENTED** — Required but not in source (in blueprint only).
- **CONFLICTING_OR_RETRACTED** — Previous claim contradicted by source (explicitly retracted here).

Historical decisions are preserved even when source violates them — violation is flagged, not silently chosen.

---

## 2. CORRECTED ACTIVE INVENTORY (AUTHORITATIVE — Replaces 14-16 assumption)

**Per explicit correction 2026-11-13, the ONLY active inventory is:**

### Pattern families (8)

1. **Channels** — ascending, descending, horizontal (flat) — `CHANNEL_ASCENDING`, `CHANNEL_DESCENDING`, `CHANNEL_FLAT`
2. **Falling Wedges** — `WEDGE_FALLING`
3. **Rising Wedges** — `WEDGE_RISING`
4. **Expanding Wedges** — ascending and descending — `WEDGE_EXPANDING_ASC`, `WEDGE_EXPANDING_DESC` (in code: `BROADENING` family)
5. **Rectangles** — `RECTANGLE` (horizontal)
6. **Ascending Triangles** — `TRIANGLE_ASCENDING`
7. **Descending Triangles** — `TRIANGLE_DESCENDING`
8. **Symmetrical Triangles** — `TRIANGLE_SYMMETRICAL`

### Standalone trendline structures (3)

9. **Ascending Trendlines** — single edge
10. **Descending Trendlines** — single edge
11. **Static / Horizontal Trendlines** — single edge

**Total active structures: 11 (8+3)**

**Explicitly EXCLUDED (do NOT implement):**
- Head & Shoulders / Inverse H&S
- Double Top / Double Bottom
- Pennants (triangle-shaped continuation patterns) — **EXCLUDED**

**Clarification — NOT EXCLUDED (must be recognized via Rectangle geometry):**
- Rectangular Flags / Rectangular consolidations — **NOT EXCLUDED**. Their valid geometry must be recognized as a **rectangular consolidation / range structure** via the approved `RECTANGLE` geometry rules, not as a new pattern family. A blanket exclusion of Flags is forbidden.

**Reconciliation:** Previous ref library claimed 11 patterns with slightly different names (e.g., Broadening Channels vs Expanding Wedges) — now mapped to this list. 13-pattern (`pattern_law.PATTERN_LAW`) and 16-pattern (`patterns16.py`) are **EXISTING_UNVERIFIED** — only the 8+3 above are `USER_APPROVED`. All docs classified with 14-16 must be regenerated with this inventory.

> **Authoritative distinction (USER_APPROVED 2026-11-13 — CHANNEL/RECTANGLE CORRECTION):**
> - A **Pennant** is a converging triangular consolidation and is **excluded**.
> - A **Rectangle** is a bounded horizontal consolidation and **remains active**.
> - A **Channel** consists of two approximately parallel boundaries and **remains active**.
> - Do not confuse or merge these structures.
> - Keep 8 active pattern families + 3 standalone trendlines = 11 total. Pennants explicitly excluded. Flags must not be excluded as blanket: rectangular flag structures must be represented through approved Rectangle geometry, not as new family.
> - **All four existing mission documents are updated in place with this correction — no fifth version created — single authoritative reference.**



---

## 3. SUPABASE — ARCHITECTURE & SECURITY AUDIT

### 3.1 Expected env vars (names only — values never printed)
- `DATABASE_URL` — primary Supabase Postgres DSN (postgresql://...). **Expected everywhere** (candidate_store, bot_kv, db.py). `USE_POSTGRES = bool(DATABASE_URL)` (db.py:13).
- `TELEGRAM_TOKEN`, `GEMINI_API_KEY`, `VIVA_APP_PASSWORD` — also required (railway deployment contract, docs).
- **No** `SUPABASE_URL` / `SUPABASE_KEY` / service-role directly — access is via `DATABASE_URL` only.

**Security:** `DATABASE_URL` contains password — **never logged, never in reports**. Verified: no secret in logs, no `DATABASE_URL` in payload (test_railway_deployment_contract.py:51 asserts `b"DATABASE_URL" not in payload`).

### 3.2 Client & connection
- `database/db.py:12 DATABASE_URL = os.environ.get("DATABASE_URL","")` + `USE_POSTGRES`
- `database/db.py:97 _borrow_pg_connection()` → `psycopg2.connect(DATABASE_URL, sslmode=require)` with `idle_in_transaction_session_timeout=120s`
- `database/candidate_store.py:42 _use_pg()` — checks `CANDIDATE_DB_BACKEND==sqlite` else `USE_POSTGRES`
- `database/bot_kv.py:25 from candidate_store import _connection, _use_pg` — **shares same pool**

### 3.3 Tables actually read/written by production
- `signals` (db.py:188, repository_v7) — canonical confirmed signals + immutable snapshots, durable history
- `signal_candidates` (candidate_store.py:235) — active unconfirmed candidates (30KB payload each), with `telegram_purged_at`, `trigger_tf`, `expires_at`
- `bot_kv` (bot_kv.py:88) — alert cooldowns, funnel counters, idempotency
- `signal_symbol_locks`, `signal_telegram_events`, `signal_public_code_registry` (repository_v7.py:193-231) — locks, telegram events
- `market_memory`, `active_signals`, `strategy_stats`, `backtest_*` (db.py) — auxiliary

**Only proposed:** `pattern_lifecycles` (for _LIFECYCLE persistence) — **PROPOSED_NOT_IMPLEMENTED**, in blueprint only.

### 3.4 Real durable restart recovery
- **Candidates:** `signal_candidates` survives restart (Postgres) — but `_LIFECYCLE` RAM (pattern_engine.py:493) does NOT — **PROPOSED_NOT_IMPLEMENTED** for lifecycle.
- **Signals:** `signals` table survives — **VERIFIED_BY_SOURCE** (confirmed_snapshot in payload).
- **bot_kv:** survives via same Postgres — but coupled to `CANDIDATE_DB_BACKEND` (see 3.8).

### 3.5-3.9 Supabase risks
- **No secret exposure** in current source/logs (verified via grep).
- **Connection sharing:** `candidate_store` and `bot_kv` share `_connection`/`_use_pg` (candidate_store.py:42, bot_kv.py:25) — **CRITICAL**: `CANDIDATE_DB_BACKEND=sqlite` moves BOTH to SQLite, losing durable Telegram idempotency.
- **Write frequency:** Every scan writes candidate? No — `add_candidate` only on new, `update_candidate` on material change (>0.20 ATR), plus confirmation loop every 10s — not every scan.
- **Payload size:** ~30KB per active candidate, egress guarded by `_ACTIVE_CACHE` (900s reconcile) and `_KV_CACHE`.

### 3.10-3.12 Summary
- Supabase connected via `DATABASE_URL` — connection proven, **persistence partially implemented** (candidates + signals + bot_kv, but not _LIFECYCLE).
- OFF/ON switch missing (see §4).

---

## 4. OFF/ON PERSISTENCE CONTRACT

### 4.1 Historical requirement
User has free Supabase account, wants economical OFF (lean, ~15c/24h) that can become ON (full) without rewrites.

### 4.2 OFF — economical mode (USER_APPROVED_REQUIREMENT)
**OFF must NOT mean RAM-only.** Minimum restart-critical for every active non-terminal candidate:

| Field | OFF stored? | Notes |
|---|---|---|
| signal_id, dedupe_key, symbol, style, setup_code, direction | ✅ | Identity |
| score, status, lifecycle_state | ✅ | Lifecycle |
| trigger_tf, timeframe, symbol | ✅ | TF/symbol |
| frozen geometry (upper/lower line equations, anchors, pivot timestamps/prices) | ✅ | Immutable snapshot — in payload |
| Long/Short Tool (entry, SL, TP1/2, x, width, placement) | ✅ | Tool — in payload |
| last processed closed candle timestamp | ✅ | For idempotency |
| expiry/invalidation rules, setup licensing | ✅ | Rules — in metadata |
| Telegram message IDs, chat IDs | ✅ | For cleanup — in metadata |
| telegram_purged_at receipt | ✅ | Cleanup receipt |
| Full evidence, repeated scan payloads, large transient analysis | ❌ (reduced) | Omitted in OFF |

Confirmed signals + snapshots + result history: **always durable** (signals table).

After terminal + successful Telegram receipt, large payload may be deleted per retention policy (RESOLVED_RETENTION_HOURS=192, CONFIRMED=48).

**Current source:** OFF stores **full `candidate.to_json()`** (30KB) — not minimal — **VERIFIED_BY_SOURCE** (candidate_store.py:530). So OFF is currently **NOT lean**, just normal persistence. Claim of minimal-state was **CONFLICTING_OR_RETRACTED** — corrected here.

### 4.3 ON — full persistence
**ON must preserve:** full payload + geometry + pivot evidence + snapshot + lifecycle transitions + confirmation evidence + Telegram history + analytical metadata + result linkage. **PROPOSED_NOT_IMPLEMENTED** — no second mode exists.

Switching OFF↔ON must not require rewrites and must not delete confirmed history or active minimal state — **requirement preserved, not yet implemented**.

### 4.4 Field-by-field matrix
- See JSON §4 for 25-field matrix — OFF keeps 18/25, ON keeps 25/25. Current source keeps 25/25 in both (no difference).

---

## 5. CANDIDATE LIFECYCLE — DURABLE STATE MACHINE

### 5.1 Required conceptual flow
`DISCOVERED → MONITORING → APPROACHING → TOUCH / BREAK PENDING → CONFIRMED` or `INVALIDATED / FAILED_BREAK / EXPIRED / SUPERSEDED`

**Rules (all USER_APPROVED):**
- Quiet scan ≠ invalidation
- No expiry after 60 quiet scans while structure valid
- No disappearance before terminal
- No deep refit for registered candidate
- No duplicate for same structure
- New candles may update evidence, not frozen geometry
- Each closed candle idempotent
- Restart must restore
- Terminal cannot return to active
- Expiry timeframe-aware, explicit

### 5.2 Current violation
`_LIFECYCLE` RAM (pattern_engine.py:493) + `_lifecycle_scan_tick()` per scan, expires if `quiet>60` — **violates** quiet≠invalidation.

**Status:** `PROPOSED_NOT_IMPLEMENTED` for durable state machine (new file `analysis/candidate_lifecycle.py` in blueprint).

### 5.3 Retrieval functions reconciliation
- `_live_candidates_for_symbol_tf` (candidate_store.py:331): `AND expires_at>?` — **filters by TTL** — wrong
- `get_active_candidates` (624): **no** `expires_at` filter (cache) — correct per fix, but inconsistent with above
- `open_chains_for` (667): `AND expires_at>?` — **filters by TTL** — wrong, releases license early
- `cleanup_candidates` (744): deletes by `updated_at` **without** checking `telegram_purged_at` — risk
- `get_telegram_cleanup_candidates` (785): uses `created_at/updated_at` + `telegram_purged_at=''` — correct

**Canonical predicate (PROPOSED):** `is_lifecycle_active() = status IN (EDUCATIONAL,APPROACHING) AND lifecycle_state NOT IN (EXPIRED,INVALIDATED,FAILED_BREAK,SUPERSEDED) AND not TF-expired (bars) AND not calendar-expired (7 days)`

### 5.4 Deep vs lightweight
- **Deep discovery:** only on new closed candle or scheduled, reconciles against active lineages via `alert_lineage_key`, no second ID for same structure — **PROPOSED_NOT_IMPLEMENTED**
- **Lightweight monitor:** frozen geometry, distance checks, updates live state only, no refit, idempotent per closed candle — **PROPOSED_NOT_IMPLEMENTED**
- Current `scan_edges` does deep fit every trigger — not separated.

---

## 6. TELEGRAM CLEANUP & DATA RETENTION

**Required order:** `TERMINAL → TELEGRAM_CLOSURE/DELETE → VERIFIED_RECEIPT (telegram_purged_at) → LARGE_PAYLOAD_DELETION`

- Current: `get_telegram_cleanup_candidates` (785) correct, `mark_candidate_telegram_purged` (809) idempotent via `COALESCE(telegram_purged_at,'')=''`, but `cleanup_candidates` (744) **can delete before receipt** — **real defect, P0**.
- Failed Telegram must not be marked as receipt — current code marks after attempt, not after confirmed success — **needs fix: only on success**.
- Preserve: confirmed history, signal IDs, snapshots, telegram IDs, active positions — **VERIFIED_BY_SOURCE** (preserved).
- Never delete confirmed history — **VERIFIED_BY_SOURCE** (cleanup preserves CONFIRMED).

---

## 7. PATTERN ENGINE — IDENTITY & GEOMETRY

### 7.1 Active production call graph (Spot vs Perp)

**Spot (LONG only):**
```
main.py:1397 spot_signals_for → spot_engine.scan_spot_alerts (1571) → viva_tlbreak.fit_validated_line → pattern_engine.classify_shape → spot_pattern_fingerprint (371) → spot_positions_open
main.py:1555 scan_spot_long_frame_confirms → spot_engine → confirm → CONFIRMED
Rendering: analysis/pattern_engine.render via candidate_store snapshot
```

**Perp (LONG/SHORT):**
```
main.py:465 prebreak_candidates → pattern_engine.send_prebreak_alerts
main.py:768 tiered_scan → pattern_engine.scan_edges (646) → fit_edge_line (383) → classify_shape → pattern_id_for (504) → lifecycle_observe (538) → dedupe_events
Chart: tools/render_*.py + render_kit.py
Long/Short Tool: analysis/trade_management.py structural_buffer
```

**Not active:** `engine_spot.py`, `engine_perp.py`, `viva_geometry.py` — **0 calls from main.py** (verified via grep).

### 7.2 Identity
- **Perp:** `pattern_id_for` (504) — parts = `[pattern, pattern_tf]` + `price~gap` + `str(n)` + SHA1 12-char. Includes `n` (window length) — **unstable** on slide. No symbol, no timestamp absolute, gap relative. **Defect.**
- **Spot:** `spot_pattern_fingerprint` (371) — uses `ts/timestamp` + price → **stable**, includes symbol via caller. **Inconsistent** with Perp.

**New design (PROPOSED):** `symbol + market + pattern_tf + pattern_family + sorted(pivot_timestamps)` — stable, cross-symbol unique, timestamp-based. Migration: alias table old→new for 2 weeks.

### 7.3 Geometry
- Upper/lower edges: `fit_edge_line` (383) → `fit_validated_line` (viva_tlbreak) if success, else fallback `np.polyfit` (420) with `recent=pts[-6:]`, drop-one outlier, resid check, piercing guard — **active fallback, P0 defect** (must not publish fallback geometry).
- Requirements: 3 touches for main trendlines — **VERIFIED** via `cfg.min_touches`, `recent[-6:]` check, `cfg.min_touches+1` gate.
- No single-pivot line: **VERIFIED** (gate `len(pts) < min_touches+1 → None`).
- Log-scale: all geometry in log space where chart is log (Spot mandatory), linear for Perp where appropriate — **VERIFIED** via `price = exp(y)` for display.
- Evidence handoff: `_ns()` at `render_kit.py:741` returns `SimpleNamespace(slope, first_index, last_index, price_at)` — **drops `points`/`touches`/`timestamps`** → `pattern_law.pair_metrics` reads `points` → 0 → rectangle 2+2 fails — **P0 defect**.

### 7.4 Classification
- Live authorities: `pattern_engine.classify_shape` (Perp) and `pattern_law.classify_pair` (Spot via render_kit) — **duplicate but active per market**.
- Inactive: `viva_geometry.py`, `patterns16.py` (16-pattern), `pattern_naming.py` — not in call graph.
- Wedge vs channel: similar direction + slope similarity check in `classify_shape` — needs explicit `|m1-m2| < PARALLEL_EPS` vs `m1>0,m2>0` + converging (`dW<0`) — **EXISTING_UNVERIFIED**, needs audit.

---


---

## 8. CHANNEL GEOMETRY — STRICT REQUIREMENTS (USER_APPROVED — AUTHORITATIVE CORRECTION 2026-11-13)

**A channel must be constructed from two independently validated boundaries.**

- **Upper boundary:** Derived from genuine swing-high pivots.
- **Lower boundary:** Derived from genuine swing-low pivots.

**Requirements (all USER_APPROVED_REQUIREMENT):**
1. Each boundary must have independent pivot evidence.
2. Standard acceptance target: at least three valid touches per boundary, subject to approved touch-validation rules.
3. Both boundaries must cover a common time interval.
4. Their slopes must have the same direction and satisfy a mathematically defined parallelism tolerance.
5. Channel width must be positive and sufficiently stable over the common interval.
6. A converging pair must not be classified as a parallel channel merely because both slopes have same sign.
7. A diverging pair must not be classified as a normal channel.
8. Ascending, descending, horizontal channels must be distinguished using slope, width stability, tolerance rules.
9. Wick/body penetration must be evaluated consistently and must not be hidden by arbitrary fitting.
10. No one-pivot edge, arbitrary High-Low connector, adaptive-fit substitute, or polyfit fallback may be accepted as canonical published geometry.

**Current source status:** `pattern_engine.classify_shape` + `viva_tlbreak.fit_validated_line` exist but parallelism tolerance, width-stability test, and common-interval check are **EXISTING_UNVERIFIED** — not proven mathematically defined. `fit_edge_line` fallback (420 polyfit) violates rule 10 — **CONFLICTING_OR_RETRACTED / P0**. Proposed resolution in blueprint P0-4, P2.

---

## 9. RECTANGLE GEOMETRY — STRICT REQUIREMENTS (USER_APPROVED — AUTHORITATIVE CORRECTION 2026-11-13)

**A rectangle requires:**
- Separately validated upper resistance boundary.
- Separately validated lower support boundary.
- Both boundaries approximately horizontal.
- Independent pivot evidence on both boundaries.
- Positive and reasonably stable vertical range.
- Shared evaluation interval.
- Valid touch counts and penetration checks.

**Baseline touch rule:** At least two valid independent touches on each boundary (2+2), with three or more preferred for stronger confidence — **USER_APPROVED_REQUIREMENT**.

**Forbidden misclassifications:**
- Do not classify rectangle merely because price appears visually sideways.
- Do not mistake symmetrical triangle, converging wedge, or channel with material slope for rectangle.
- Rectangular Flag geometry must be recognized through these same rectangle rules; do not create separate unsupported family.

**Current source status:** `pattern_law.classify_pair` implements 2+2 check but `_ns()` (render_kit.py:741) drops `points` → pair_metrics touches 0 → fails — **P0 defect, CONFLICTING_OR_RETRACTED**. Proposed P0-5.

---

## 10. PIVOT IDENTITY AND MATHEMATICAL VALIDATION (USER_APPROVED — AUTHORITATIVE CORRECTION 2026-11-13)

**Every accepted pivot must retain (USER_APPROVED_REQUIREMENT):**
- Absolute candle timestamp
- Exact source candle high or low price
- Pivot type (high/low)
- Confirmation status
- Source timeframe
- Stable reference to original candle

**Rules:**
- Do not use temporary array index as sole pivot identity.
- Use independently confirmed pivots. Prevent repeated/adjacent candles counted as multiple independent touches when they represent one swing.

**Required thresholds to define/document (all PROPOSED_NOT_IMPLEMENTED — must be explicit, mathematically justified, timeframe-aware, tested vs positive/negative examples — do not invent and label user-approved):**
- Pivot confirmation rules
- Minimum pivot separation
- Touch tolerance (preferably ATR-normalized or justified volatility measure)
- Boundary residual/error tolerance
- Maximum permitted penetration
- Parallelism tolerance for channels
- Horizontal-slope tolerance for rectangles
- Width stability and convergence/divergence tests

**Current source status:** Spot `spot_engine` stores `ts`/`price` correctly; Perp `pattern_engine.fit_edge_line` uses array index + gap — **CONFLICTING_OR_RETRACTED** (P1-1). All thresholds above are **UNRESOLVED** — no authoritative values in source.

---

## 11. SMART CHART ZOOM AND FRAMING (USER_APPROVED — AUTHORITATIVE CORRECTION 2026-11-13)

**Mandatory order of operations:**
1. Identify and validate structural pivots
2. Construct and validate both boundaries
3. Determine actual structural start/end timestamps
4. Determine full price range of validated geometry
5. Select appropriate historical candle window
6. Calculate price-axis bounds and visual margins
7. Render exact validated geometry

**Zoom must be derived from:** pattern's actual pivots, boundaries, relevant candles, required visual context.

**Forbidden:** Arbitrary fixed candle-count windows or fixed zoom limits as substitute for structural framing.

**Ensure (USER_APPROVED_REQUIREMENT):**
- All required pivot anchors visible
- Both boundaries visible over common interval
- Pattern neither excessively compressed nor unnecessarily magnified
- Relevant breakout/confirmation candles remain visible
- No boundary/anchor clipped by chart frame
- Chart renderer uses exact same geometry and price scale as detection engine

**Preserved:** Entire chart visual identity — **no change authorized** to template, dimensions, logo, watermark, colors, fonts, axes, volume panel, margins, layout — **VERIFIED_BY_SOURCE**.

**Current source status:** `render_kit.py` + `tools/render_*.py` use fixed window logic — **EXISTING_UNVERIFIED** vs new smart framing — **PROPOSED_NOT_IMPLEMENTED**.

---

## 12. PATTERN CLASSIFICATION & USER REQUIREMENTS (Corrected Inventory)

**Active 8 families + 3 trendlines = 11 structures (see §2).** Historical 11-pattern ref library (VIVA_11_*) is **VERIFIED_BY_SOURCE** for 8/11 but Broadening Channels must be remapped to Expanding Wedges, and Flags/Pennants removed. Golden reference and test inventory must be regenerated with corrected inventory.

---

## 13. SPOT / PERP INDEPENDENCE

- **Spot:** LONG only, bearish for analysis only, TFs 4h/8h, 12h/1D, 3D/weekly, log mandatory, no Spot S/D boxes, Pinwall/PINVAL + Quality as score not veto — **VERIFIED_BY_SOURCE** (spot_engine.py, setups_v7.py).
- **Perp:** Daily cycle, LONG/SHORT independent, lifecycle separate, Long/Short Tool correct — **VERIFIED_BY_SOURCE**.
- Independence: No Spot rule alters Perp — **VERIFIED** via separate engines.

---

## 14. IMMUTABLE SNAPSHOT & LONG/SHORT TOOL

**Invariant:** After first publication for one pattern ID, freeze: pattern identity, family, symbol/timeframe, anchors, line equations, geometry, chart coords, Tool placement/dimensions, Entry/SL/TP, snapshot hash.

- **Current:** `SNAPSHOT_KEYS` + `snapshot_locked` (candidate_store.py:503) + `_published` guard + `confirmed_snapshot` (431) — **VERIFIED_BY_SOURCE** for geometry.
- **Gap:** `x`, `width`, Tool coordinates not proven hashed → need `compute_tool_hash` coverage — **EXISTING_UNVERIFIED**.
- New candles may update lifecycle evidence and TP/SL hit evaluation only — **VERIFIED** via `realtime_monitor`.
- New structure must get new ID — **VERIFIED** via `pattern_id_for` new sig.

---

## 15. CHART & TELEGRAM PROTECTED SURFACES

**Absolutely no change** to: template, dimensions, logo, watermark, colors, fonts, volume, axes, margins, grid, layout, Telegram format, warning text, links, reply chain, signal IDs — **respected, no proposal violates**.

Chart sent before text per signal ID — **VERIFIED** in `telegram_bot.py:618 send_photo then 619 send_message`, divider law in README.

One image reused — **VERIFIED** via `chart_bytes` reused.

---

## 16. RAILWAY COST & RESTRICTIONS

Historical target ~15c/24h. Investigate CPU, repeated scanning, DB writes, rendering, API calls, restart loops.

- **Current cost drivers:** 10s confirmation loop (DB read every cycle), deep scan every trigger, candidate writes per scan — **not measured, needs profiling**.
- **Crash architecture:** `idle_in_transaction_session_timeout=120s`, `lock_timeout=10s`, `_guarded_ddl` retries — **VERIFIED** (candidate_store.py:131, 151).
- **No deployment/env changes** — respected.
- Future monitoring must be lightweight — **PROPOSED**: lightweight monitor per closed candle, not per scan.

---

## 17. HISTORICAL RECONCILIATION SUMMARY

- **Preserved:** All user-approved requirements from VIVA v1.2 IMMUTABLE (2-vs-3 touches, no refit, Spot LONG-only, etc.) — in contract.
- **Conflicting/Retracted:** Previous durable claims (OFF minimal, Telegram safe, bot_kv separated, lifecycle restorable, expiry correct) — now `CONFLICTING_OR_RETRACTED`, corrected to `PROPOSED_NOT_IMPLEMENTED` with evidence.
- **Never label test-verified if NOT_RUN** — all 20 tests in previous audit were NOT_RUN → now `EXISTING_UNVERIFIED`, not `VERIFIED_BY_SOURCE_AND_TEST`.

---

## 18. TEST EVIDENCE STANDARD

- **No test claimed passed unless executed** — this audit executed **0 tests** (per No Supabase write restriction) — all 20 in matrix are `NOT_RUN` with reason.
- Previous audit's `VERIFIED_BY_SOURCE_AND_TEST` for NOT_RUN tests corrected to `VERIFIED_BY_SOURCE`.

---

## 19. COMPLETION RULE

This contract + patch blueprint + decision matrix are complete, consistent, and cross-referenced. No source patch, migration, test with DB write, commit, or push.

### Final Acceptance Tests — Geometry Cases (USER_APPROVED — must be added explicitly)
**Positive (must pass):**
- Ascending, descending, horizontal channels — valid
- Valid rectangles — 2+2 and 3+3
- Rectangular Flag consolidation recognized as rectangle geometry

**Negative (must reject):**
- Pennant rejected (triangular convergence — excluded)
- Converging triangle rejected as channel
- Diverging wedge rejected as normal channel
- Sloped channel rejected as rectangle
- Insufficient independent pivots rejected
- Incorrect/unstable width rejected
- Invalid pivot timestamps/timeframe rejected

**Invariance & Framing:**
- Correct geometry remains unchanged after additional candles
- Zoom and chart framing include all validated pivots and both boundaries

**Labeling rule:** Documents must clearly distinguish USER_APPROVED_REQUIREMENT / VERIFIED_BY_SOURCE / VERIFIED_BY_EXECUTED_TEST / EXISTING_UNVERIFIED / PROPOSED_NOT_IMPLEMENTED / UNRESOLVED. Do not claim test passed unless actually executed. This correction changes documentation/spec only — authorizes no source-code, DB, migration, Supabase, Railway, restart, deployment, commit, or push.


**Status:** `READ_ONLY_AUDIT_COMPLETE — NO SOURCE CHANGES`  
**Correction applied:** `AUTHORITATIVE PATTERN INVENTORY & CHANNEL/RECTANGLE GEOMETRY CORRECTION` — 2026-11-13 (in-place update of same 4 files, no 5th version)

---

## 20. Appendix: Source Evidence Index

- Supabase: `database/db.py:12`, `candidate_store.py:42`, `bot_kv.py:25`
- Lifecycle: `pattern_engine.py:493`, `candidate_store.py:331,624,667,744,785`
- Identity: `pattern_engine.py:504`, `spot_engine.py:371`
- Geometry: `pattern_engine.py:383,420`, `render_kit.py:741`
- Snapshot: `candidate_store.py:503`, `snapshot_lock.py`
- Telegram: `bot/telegram_bot.py:618`, `candidate_store.py:809`
- Channel/Rectangle correction: `pattern_engine.py:383,420` + `render_kit.py:741` + `pattern_law.py` — pivot/geometry thresholds UNRESOLVED

