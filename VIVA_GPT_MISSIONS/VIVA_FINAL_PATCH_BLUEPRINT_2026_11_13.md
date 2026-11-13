# VIVA — FINAL PATCH BLUEPRINT — 2026-11-13

**Branch:** main — Baseline `4d63590` — **READ-ONLY, no source changes**  
**Time:** 2026-11-13T15:26:58.089588Z  
**Status:** `READ_ONLY_AUDIT_COMPLETE — NO SOURCE CHANGES`

> This blueprint is **documentation only**. No code, no migration, no deploy was executed. All P0-P3 are unexecuted proposals with rollback.

---

## Priority Order & Dependencies

```
P0 (blockers, data-loss) ──► must be first, no dependency
  │
  ├─► P1 (lifecycle & identity) — depends on P0's is_lifecycle_active() fix
  │
  ├─► P2 (geometry & classification) — depends on P1's stable identity
  │
  └─► P3 (persistence optimization, OFF/ON) — depends on P0+P1, no source rewrite
```

---

## P0 — Correctness & Data-Loss Blockers (do first)

### P0-1 — Expiry / License / Active-Chain Inconsistency
- **File:** `database/candidate_store.py:331 _live_candidates_for_symbol_tf`, `624 get_active_candidates`, `667 open_chains_for`
- **Defect:** 3 functions disagree on `expires_at`. `get_active_candidates` (cache, no TTL) returns candidate, `open_chains_for` (TTL) says slot free → duplicate alert, license miscount. `cleanup_candidates` deletes without `telegram_purged_at` check.
- **Change:** Introduce `is_lifecycle_active(candidate)` = `status IN (EDUCATIONAL,APPROACHING) AND lifecycle_state NOT IN (terminal) AND not TF-expired (bars) AND not calendar-expired (7d)`. Remove `expires_at>?` from active filters; keep `expires_at` only as advisory. Add TF-aware: `bars = (now - created_at)/tf_duration; expire if bars > MAX_BARS[tf]`.
- **Risk:** License count transiently higher (correctly, not over-counting). Rollback: restore `expires_at>?`.
- **Migration:** None (code only) + add column `expiry_reason TEXT` for observability (unexecuted).
- **Tests:** 1,2,13,4 (see decision matrix)
- **Affects:** Both Spot & Perp

### P0-2 — Telegram Cleanup Before Deletion
- **File:** `database/candidate_store.py:744 cleanup_candidates`, `785 get_telegram_cleanup_candidates`, `809 mark_candidate_telegram_purged`
- **Defect:** `cleanup_candidates` DELETEs by `updated_at` without checking `telegram_purged_at` → orphaned Telegram messages.
- **Change:** `DELETE ... WHERE telegram_purged_at<>'' OR updated_at < now-48h (documented timeout)`. `mark` only on verified Telegram success, not on attempt.
- **Risk:** Retains payload 1-48h longer — safe. Rollback: remove check.
- **Migration:** None
- **Tests:** 14,15
- **Affects:** Both

### P0-3 — bot_kv Backend Coupling
- **File:** `database/candidate_store.py:42 _use_pg`, `database/bot_kv.py:25 import _use_pg, _connection`
- **Defect:** `CANDIDATE_DB_BACKEND=sqlite` moves **both** to SQLite → loses durable Telegram idempotency.
- **Change:** New `database/_shared_pg.py` with `shared_use_pg()`, `candidate_use_pg()` (checks `VIVA_CANDIDATE_BACKEND`), `bot_kv_use_pg()` (defaults durable). Centralize, no scattered checks.
- **Risk:** If bug, bot_kv lost — test with sqlite. Rollback: revert import to candidate_store.
- **Migration:** None
- **Tests:** 16,18
- **Affects:** Both

### P0-4 — Polyfit Fallback Publishing
- **File:** `analysis/pattern_engine.py:383 fit_edge_line, 420 polyfit fallback`
- **Defect:** `fit_edge_line` first tries `fit_validated_line`, if None → fallback with `np.polyfit(xs,ys,1)` on `recent=pts[-6:]`drop-one → can publish fallback geometry as CONFIRMED.
- **Change:** Add `is_fallback` flag to `ValidatedLine`; `scan_edges` must reject fallback from becoming CONFIRMED without second human-reviewed confirmation. Log fallback usage.
- **Risk:** Fewer patterns published (correctly). Rollback: allow fallback again.
- **Migration:** None
- **Tests:** 8,10,11
- **Affects:** Perp (Spot uses different fitter)

### P0-5 — _ns() Drops Evidence
- **File:** `analysis/render_kit.py:741 _ns(d,_fi,_li)`
- **Defect:** Returns `SimpleNamespace(slope, first_index, last_index, price_at)` — drops `points`, `touches`, `timestamps` → `pattern_law.pair_metrics` reads `points` → 0 → rectangle 2+2 fails.
- **Change:** Forward `points=d.get('points',()), touches=d.get('touches',()), timestamps=...` in SimpleNamespace.
- **Risk:** Classification changes (correctly). Rollback: revert _ns.
- **Migration:** None
- **Tests:** 12
- **Affects:** Both (via render_kit → pattern_law)

---

## P1 — Lifecycle & Identity

### P1-1 — Stable Pattern Identity
- **File:** `analysis/pattern_engine.py:504 pattern_id_for`, `analysis/spot_engine.py:371 spot_pattern_fingerprint`
- **Defect:** Includes `n` (window length), gap relative, no symbol, no absolute timestamp. Slide → new ID; cross-symbol collision.
- **Change:** New ID = `SHA1(symbol+market+pattern_tf+pattern_family+sorted(pivot_timestamps))` — stable, unique, timestamp-based. Keep alias table `pattern_id_aliases(old_id→new_id)` for 2 weeks.
- **Risk:** All IDs change — alias mitigates. Rollback: keep old hash as alias.
- **Migration:** `CREATE TABLE pattern_id_aliases (old_id TEXT PRIMARY KEY, new_id TEXT)` — **UNEXECUTED**
- **Tests:** 1,2,3,6,7
- **Affects:** Both (Perp primary, Spot already better)

### P1-2 — Durable Lifecycle Registry
- **File:** `analysis/pattern_engine.py:493 _LIFECYCLE`, `574 _lifecycle_scan_tick`
- **Defect:** RAM Dict, scan-count expiry (quiet 60 → EXPIRED even if structure valid).
- **Change:** Persist to `pattern_lifecycles` table (pattern_id PK, state, created_at, updated_at, last_scan_seq, meta JSONB). Replace scan-count with closed-candle progression + TF-aware structural rules. State machine: DISCOVERED→MONITORING→EDGE_NEAR→EDGE_TOUCH→BREAK_PENDING→BREAK_CLOSED→CONFIRMATION_PENDING→CONFIRMED + terminals.
- **Risk:** DB load. Rollback: fallback to RAM with longer quiet (120).
- **Migration:** `CREATE TABLE pattern_lifecycles ...` — **UNEXECUTED**
- **Tests:** 4,5,9,11
- **Affects:** Both

### P1-3 — Central VIVA_FULL_PERSISTENCE Switch
- **File:** `config.py` (new) + `database/candidate_store.py`
- **Defect:** No central switch; scattered `CANDIDATE_DB_BACKEND` checks.
- **Change:** `VIVA_FULL_PERSISTENCE = os.getenv('VIVA_FULL_PERSISTENCE','0')=='1'` — centralized. OFF keeps 18/25 fields, ON keeps 25/25. No rewrites to switch.
- **Risk:** None. Rollback: unset var.
- **Migration:** None (env var only)
- **Tests:** 17,18
- **Affects:** Both

---

## P2 — Geometry & Classification

### P2-1 — Preserve Evidence + Channel/Rectangle Strict Geometry (CORRECTION 2026-11-13)
- **File:** `analysis/render_kit.py:741 _ns` + `pattern_law.pair_metrics` + `pattern_engine.py:383,420` + `viva_tlbreak.py`
- **Defect:** Common window not guaranteed; parallelism/width-stability/horizontal-slope tolerances not mathematically defined; _ns drops evidence; polyfit fallback violates channel rule 10.
- **Change:**
  - **Channel:** Enforce 10 strict requirements (independent pivots, 3 touches/boundary, common interval, same-direction slopes + parallelism tolerance, positive stable width, reject converging/diverging as channel, distinguish asc/desc/horizontal, consistent penetration, no one-pivot/polyfit). Define `PARALLEL_EPS` (e.g., ATR-normalized slope diff), `WIDTH_CV_MAX`, `HORIZONTAL_SLOPE_MAX`.
  - **Rectangle:** Enforce upper/lower separately validated, ~horizontal, 2+2 touches, positive stable range, shared interval. Reject sideways appearance, triangles/wedges/sloped channels as rectangles. Rectangular Flag → via rectangle rules, no new family.
  - **Pivot:** Require absolute timestamp + exact high/low + type + confirmation + TF + stable ref; no index-only identity; min separation; ATR-normalized touch tolerance; residual/penetration limits. Document all thresholds — do not label invented as user-approved.
  - Preserve _ns points/touches/timestamps forward (P0-5) and common-interval check before classify.
- **Risk:** Classification changes (correctly) — ensure thresholds justified. Rollback: revert _ns / keep old tolerances.
- **Tests:** 12 + new geometry cases (asc/desc/horizontal channels, valid rectangle, rectangular flag as rectangle, pennant/converging/diverging/sloped rejected, insufficient pivots, unstable width — all PROPOSED_NOT_IMPLEMENTED until executed)
- **Affects:** Both

### P2-2 — Consolidate Classifiers + Exclude Pennant / Keep Rectangular Flag via Rectangle (CORRECTION 2026-11-13)
- **File:** `pattern_law.py`, `viva_geometry.py`, `patterns16.py`, `pattern_engine.py`, `render_kit.py`, `VIVA_11_*` ref library
- **Defect:** Duplicate authorities (13 vs 16 patterns); previous blanket Flags/Pennants exclusion would incorrectly exclude rectangular flag consolidations.
- **Change:** One canonical per market: `pattern_law.classify_pair` for Spot, `pattern_engine.classify_shape` for Perp; deprecate `viva_geometry`/`patterns16`. **Authoritative inventory:** 8 families + 3 trendlines =11; **Pennants EXCLUDED** (converging triangular); **Rectangular Flags NOT EXCLUDED** — recognized as Rectangle via P2-1 rectangle rules, not new family. Remap Broadening Channels → Expanding Wedges.
- **Risk:** Medium — ensure not called; ensure no new family created. Rollback: keep duplicates.
- **Tests:** 20 + rectangular-flag-as-rectangle positive, pennant rejected negative
- **Affects:** Both

### P2-3 — Smart Chart Zoom and Framing (CORRECTION 2026-11-13 — USER_APPROVED)
- **File:** `analysis/render_kit.py`, `tools/render_*.py`, `candidate_store.snapshot` + new framing logic
- **Defect:** Fixed candle-count window, not structural.
- **Change:** Mandatory order: pivots → boundaries → start/end timestamps → full price range → historical window → price-axis bounds/margins → render exact validated geometry. Zoom derived from pivots/boundaries/candles/context, not arbitrary fixed window. Ensure all anchors/boundaries visible, no clipping, same geometry/price scale as engine. Preserve visual identity absolutely.
- **Risk:** Low — new framing logic, must not change template/colors/fonts/axes. Rollback: restore fixed window.
- **Tests:** Geometry framing cases (all pivots+boundaries visible, no clip, breakout visible)
- **Affects:** Both

---

## P3 — Persistence Optimization & Future OFF/ON

### P3-1 — Deep vs Lightweight Monitor
- **File:** `main.py` + new `analysis/lightweight_monitor.py`, `analysis/deep_discovery.py`
- **Defect:** Every trigger does deep fit, even for existing candidates.
- **Change:** Lightweight: frozen geometry distance checks, idempotent per closed candle, no refit. Deep: only on new closed candle, reconcile via `alert_lineage_key`.
- **Risk:** New code. Rollback: disable lightweight, use old scan_edges.
- **Migration:** None
- **Tests:** 10
- **Affects:** Both

### P3-2 — Canonical State Machine File
- **File:** `analysis/candidate_lifecycle.py` (new)
- **Defect:** No explicit state machine.
- **Change:** Implement idempotent transitions, terminal protection.
- **Risk:** Low — new file. Rollback: delete file.
- **Tests:** 7,11
- **Affects:** Both

---

## Risk & Rollback Summary

| Priority | Risk if not fixed | Risk if fixed wrong | Rollback |
|---|---|---|---|
| P0 | Data-loss, duplicate alerts, orphaned Telegram | Transient license overcount (correct) | Restore filters / revert imports |
| P1 | Identity churn, lifecycle loss on restart | ID change for all patterns (alias mitigates) | Keep old ID as alias / RAM fallback |
| P2 | Misclassification (rectangle) | Classification shift (correct) | Revert _ns / keep duplicates |
| P3 | Cost, CPU | New code bugs | Disable new monitor |

---

## Schema Changes (all UNEXECUTED)

1. `pattern_lifecycles` — see P1-2 — `DROP TABLE` rollback
2. `pattern_id_aliases` — see P1-1 — `DROP TABLE` rollback
3. `signal_candidates.expiry_reason` — observability — `DROP COLUMN` rollback

**All as files in `migrations/` with rollback notes, not in executable migration directory.**

---

## Tests Required

- **Pure unit:** 1,2,3,6,7,8,10,11,12,13,16 + geometry unit (channels/rectangles + thresholds)
- **Integration:** 4,5,9,15,17,18
- **Restart/recovery:** 9
- **Golden chart/telegram:** 20 — must remain byte-for-byte protected
- **Geometry acceptance (new, PROPOSED_NOT_IMPLEMENTED until executed):** Asc/desc/horizontal channels valid; valid rectangles 2+2/3+3; rectangular flag as rectangle; pennant rejected; converging triangle as channel rejected; diverging wedge as normal channel rejected; sloped channel as rectangle rejected; insufficient pivots rejected; unstable width rejected; invalid timestamps rejected; geometry unchanged after candles; zoom includes all pivots/boundaries

**This audit executed 0 tests** (per No Supabase write) — all 20 are `NOT_RUN` with reason in Decision Matrix.

---

## Unresolved Questions (6)

1. Pivot timestamps for Perp — where stored? spot_engine has ts, pattern_engine has index only — must add absolute timestamp per pivot (USER_APPROVED requirement, threshold values UNRESOLVED).
2. _ns() in other branches — same issue?
3. TF-aware expiry thresholds per TF — needs product decision (proposed: 15m:200, 1h:100, 4h:50, 1d:30 bars)
4. Single trendlines — same lifecycle as patterns or separate?
5. ON mode archival policy — how long to retain terminal history?
6. Symbol in ID — needed or dedupe_key sufficient?
7. Channel parallelism tolerance (PARALLEL_EPS) — what ATR-normalized value? UNRESOLVED — must be mathematically justified, not invented as user-approved.
8. Rectangle horizontal-slope tolerance + width stability (WIDTH_CV_MAX) — thresholds UNRESOLVED.
9. Pivot confirmation / min separation / touch tolerance — values UNRESOLVED.

---

**Status:** `READ_ONLY_AUDIT_COMPLETE — NO SOURCE CHANGES`

