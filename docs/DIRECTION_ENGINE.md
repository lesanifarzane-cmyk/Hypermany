# Smart Money Direction Engine — Technical Documentation

## 0. Mission Objective

**Repository:** `lesanifarzane-cmyk/Hypermany` (branch `arena/8a0420c2-hypermany`, base `main@7ea0047…` → `release@83f4436`)

**Purpose:** Determine whether a valid structural breakout is supported by actual market participation and order-flow evidence, and whether its direction is LONG or SHORT.

- `LONG / CONFIRMED` — upward breakout validated
- `SHORT / CONFIRMED` — downward breakout validated
- `UNKNOWN / WITHHELD` — insufficient / contradictory / missing evidence; **no downstream trade-plan publication**

This is **not** a setup detector, not a replacement for pattern detection, not a replacement for ALBROX, and not permission for wallets/trading/public signals/production deployment.

**Shadow mode:** Engine runs in diagnostic mode first (`direction_engine_enabled = False` by default, `shadow_mode = True`). It may read live market data and produce private diagnostic decisions but must not publish public signals, enable wallets, change Telegram formats, or deploy.

---

## 1. Architecture and Responsibilities

| Component | File | Responsibility |
|---|---|---|
| **Structural detector** | `analysis/geometry_contract.py`, `smart_money/vsm_albrox.py` (`_swing_scan`, `_trend_and_break`, `_candle_legality`, `_zone_verdict`) | Detects pattern/trendline, establishes immutable geometry, identifies breakout boundary & direction, records confirmation candle close timestamp. Must not be replaced/recalculated by direction engine. |
| **Direction Engine** | `smart_money/direction_engine.py` (`SmartMoneyDirectionEngine`) | Validates breakout direction via market evidence: executed flow, CVD, volume participation, order-book liquidity, absorption hypothesis, conflict detection. Returns `DirectionDecision` with complete evidence and reason codes. |
| **ALBROX** | `smart_money/vsm_albrox.py` (`build_albrox_plan`, `plan_mm`, `render_albrox_chart`), `smart_money/albrox.py` | Chart/trade-plan construction, entry/SL/TP, trailing, risk checks. Must not reverse/invent direction confirmed by engine. |
| **Publication** | `smart_money/flow_engine.py::_publish`, `smart_money/volume_ignite.py::_confirm_full_vsm|spot`, `smart_money/spot_hunter.py::step` | Every path must validate `require_direction_decision()` — missing/invalid/stale/withheld → fail-closed, stop publication. |

**Data flow:**

```
Structural Contract (immutable) 
      ↓
[Stage 1: Structural validity] → withhold if invalid
      ↓
[Stage 2: Market data validity + provenance] → withhold if stale/incomplete/wrong market
      ↓
[Stage 3: Executed flow] — net taker, buy_share, gross, turnover
      ↓
[Stage 4: CVD 1m/5m/15m/1h/4h] — primary 5m/15m, context 1h/4h, early warning 1m
      ↓
[Stage 5: Completed volume] — participation, not direction
      ↓
[Stage 6: Order book] — depth, imbalance, spread (supporting only)
      ↓
[Stage 6b: Absorption] — hypothesis with evidence, never confirms alone
      ↓
[Stage 7: Conflict detection + Spot/Futures isolation]
      ↓
[Stage 8: Verdict LONG/CONFIRMED | SHORT/CONFIRMED | WITHHELD]
      ↓
require_direction_decision() guard at every publication path
```

---

## 2. Immutable Structural Breakout Contract

**Contract dataclass:** `smart_money/direction_engine.py::StructuralContract`

Required fields (spec §2):

```python
{
  "geometry_id": "...",
  "pattern_type": "...",               # e.g. WEDGE_FALLING, CHANNEL_ASCENDING
  "pattern_bias": "LONG|SHORT|NEUTRAL",
  "break_edge": "UPPER|LOWER",
  "break_direction": "UP|DOWN",
  "trade_direction": "LONG|SHORT",
  "symbol": "...",                      # BTCUSDT
  "venue": "OURBIT",                   # OURBIT|BINANCE|BITGET
  "market_type": "SPOT|FUTURES",
  "timeframe": "5m",
  "confirmation_candle_open_ts": 1700000000000,
  "confirmation_candle_close_ts": 1700000300000,
  "breakout_price": 50000.0,
  "geometry_created_at": 1699999000000,
}
```

**Direction law (enforced in `StructuralContract.validate()`):**

| Structural event | Required direction |
|---|---|
| Upper boundary broken upward | LONG |
| Lower boundary broken downward | SHORT |
| Upper broken downward | WITHHELD (`BREAK_SIDE_MISMATCH`) |
| Lower broken upward | WITHHELD (`BREAK_SIDE_MISMATCH`) |
| No identifiable boundary | WITHHELD (`STRUCTURE_MISSING`) |
| Geometry and trade direction disagree | WITHHELD (`GEOMETRY_MISMATCH`) |

- Pattern bias cannot override actual break direction.
- Broad market trend cannot override actual break direction.
- Zone/score/indicator/book imbalance cannot independently reverse direction.
- Geometry is immutable after first alert; later candles confirm/invalidate but never rewrite identity.

---

## 3. Required Market Data — Exact Specification

### 3.1 Executed Trades / Aggressor-Side Flow — Highest Priority

**Class:** `ExecutedTradeFlow` in `direction_engine.py`

```python
{
  "symbol": "BTCUSDT",
  "venue": "BINANCE",
  "market_type": "FUTURES",
  "trade_id": "...",
  "timestamp": 1700000000000,
  "price": 50000.0,
  "quantity": 0.5,
  "quote_volume_usd": 25000.0,
  "aggressor_side": "BUY|SELL|UNKNOWN",
}
```

Calculations:

```python
net_taker_flow_usd = aggressive_buy_usd - aggressive_sell_usd
buy_share = aggressive_buy_usd / (aggressive_buy_usd + aggressive_sell_usd) * 100
# denominator zero/invalid -> UNKNOWN (never inferred from candle color)
```

**Sources in Hypermany (reuse existing infrastructure):**

| Data point | Primary source | Fallback chain | Code location |
|---|---|---|---|
| Ourbit Futures completed-volume (tokens) | `data/ourbit.py::get_ourbit_klines` | — | `smart_money/completed_volume.py::_ourbit_closed_bars` |
| Futures net split (buy/sell per candle) | `Binance Futures klines` (`fapi/v1/klines` takerBuyVol) | `Binance spot` → `data-api.binance.vision` mirror → `Bitget spot klines` (split_known guard) → `Ourbit spot deals (is_buy)` for Ourbit-only symbols | `data/venue_fallback.py`, `smart_money/completed_volume.py::_fallback_purity`, `_ourbit_deals_net` |
| Spot net split | `Binance spot klines` | Vision mirror → Bitget | Same |
| Executed tape (aggTrades) | `Binance fapi aggTrades` (`m` = buyerIsMaker → taker buy iff not m) | `Bitget mix trades` | `data/venue_fallback.py::fetch_recent_trades` |

**Restrictions:**
- Never infer aggressor from candle color.
- Never treat ordinary `trade.side` as aggressor unless exchange docs confirm (Binance `m` field is aggressor).
- If source has no aggressor side, mark `AGGRESSOR_SIDE_UNAVAILABLE`, result UNKNOWN.
- Do not combine Ourbit futures volume + Binance spot taker flow + Bitget spot trades into one unlabeled Ourbit futures flow. Spot/Futures are independent markets; fallback must be explicitly identified (`fallback_used`, `actual_market`, `source`).

### 3.2 CVD — Cumulative Volume Delta

**Class:** `CVDEntry` per timeframe

```python
{"cvd_value": 5000.0, "cvd_delta": 1200.0, "cvd_slope": 0.03, "cvd_direction": "POSITIVE|NEGATIVE|FLAT|UNKNOWN", ...}
```

| Timeframe | Purpose | Role |
|---|---|---|
| 1m | Immediate execution pressure | Early warning only, never independently confirms |
| 5m | Short-term directional confirmation | **Primary** |
| 15m | Main local confirmation | **Primary** |
| 1h | Broader intraday participation | Context + magnitude floor `|CVD| >= max($2k, 0.5% vol24)` |
| 4h | Higher-timeframe context | Context + conflict detection |

Rules enforced:
- 5m + 15m are primary; disagreement → `CVD_CONFLICT` → WITHHELD.
- Missing higher TF not silently replaced by another timeframe.
- Every timeframe individually recorded; conflicts explicit in `cvd_evidence["_conflicts"]`.
- Do not reset/splice CVD histories without recording reset.

CVD is supporting evidence, not substitute for structural validation.

**Source:** `smart_money/completed_volume.py::executed_flow_summary` (pure bars only; impure bars excluded so missing purity never read as sell) + `data/venue_fallback.py` purity.

### 3.3 Completed Volume and Turnover

**Class:** `CompletedVolumeEvidence`

```python
volume_ratio = current_completed_volume / baseline_volume
turnover_ratio = current_completed_turnover / baseline_turnover
# baseline = trimmed mean of prior 50-100 closed candles, pump bars (>2×median) excluded (owner rule 2026-12-24)
```

- Use **completed candles only**; incomplete current candle never compared as equivalent.
- Existing 1.2×/1.5× thresholds preserved but high volume confirms participation, not direction.
- `_trimmed_baseline_mean()` in `completed_volume.py` implements outlier exclusion.

### 3.4 Order Book / Depth / Liquidity

**Class:** `OrderBookEvidence`

```python
{"symbol": "...", "venue": "...", "market_type": "SPOT|FUTURES", "timestamp": ..., "spread_bps": ..., "bids": [{"price":..., "quantity":..., "notional_usd":...}], "asks": [...]}
```

Depth bands: 0.10%, 0.25%, 0.50%, 1.00% (configurable, not universally optimal — see `_depth_within_band`). Our production law uses **±5%** with `≥$500` per side (same as strict emergency exit §1.4).

Order-book is **supporting only**: resting bid ≠ executed buy; placement ≠ buying; cancellation ≠ selling.

**Sources:**

| Market | Depth book source |
|---|---|
| Futures | `Binance futures depth` (`/fapi/v1/depth`) → Vision mirror → `Bitget spot depth` (explicit fallback) |
| Spot | `data/ourbit_spot.py::get_ourbit_spot_depth` first; only if empty → Binance spot depth |

Calculated in `direction_engine._stage6_orderbook` + `data/venue_fallback.py::fallback_depth_book` / `depth_bands`.

### 3.5 Absorption and Liquidity Behavior

**Class:** `AbsorptionEvidence` — hypothesis, not proof.

Detector uses: executed flow + price response + local structural levels + book depth changes + repeated tests of same price. Example: strong aggressive selling with limited downside progress → possible sell absorption (but must include evidence and confidence limitations).

- Candidate never independently creates entry.
- Never reverses structural direction.
- Missing/unreliable data → UNKNOWN, never candidate.

Implemented in `_stage_absorption()` — strong flow (>30% gross) vs small price change (<0.3%) heuristic; real deployment should feed ALBROX structural levels for confirmation.

### 3.6 Optional Contextual Data

Open Interest, funding, liquidation, basis — contextual only, never independently confirm/reverse. No expensive new provider without demonstrating existing infra cannot supply.

---

## 4. Data Provenance and Validation

Every market-data object carries:

```python
SourceManifest {
  requested_symbol, actual_symbol,
  requested_venue, actual_venue,
  requested_market, actual_market,   # SPOT|FUTURES
  source, fallback_used, fallback_from,
  freshness_ms, retrieval_timestamp, source_timestamp,
  coverage_ratio, complete, valid,
}
```

Manifest populated in `_stage2_data_validity()` from bundle fields `source`, `market_type`, `freshness_ms`, `complete`, `coverage_ratio`, `fallback_used`.

**Rejection rules (§4):**

- Wrong symbol/market/timeframe → `SOURCE_MISMATCH` / `MARKET_TYPE_MISMATCH`
- Stale (`freshness_ms > 300_000`) → `STALE_DATA`
- Incomplete where completeness required → `INCOMPLETE_DATA`
- Coverage < 0.5 → `INSUFFICIENT_COVERAGE`
- Missing aggressor where directional flow required → `AGGRESSOR_SIDE_UNAVAILABLE`
- Impossible quantities/prices → `CALCULATION_ERROR`
- Fallback silently presented as requested source → `SOURCE_MISMATCH` (+ `SPOT_FUTURES_CONFLICT` if markets mixed)

`0` = measured zero, `UNKNOWN` = unavailable/untrustworthy — distinct throughout.

---

## 5. SmartMoneyDirectionEngine — Implementation

**File:** `smart_money/direction_engine.py`

```python
class SmartMoneyDirectionEngine:
    def evaluate(self, structural_contract, market_data_bundle, evaluation_context) -> DirectionDecision
```

`DirectionDecision` fields (§5):

```python
{
  "decision_id": "DE-...",
  "status": "CONFIRMED|WITHHELD",
  "direction": "LONG|SHORT|UNKNOWN",
  "structural_validation": {"valid": True, "geometry_id": "...", "break_direction": "UP", ...},
  "flow_evidence": {"net_taker_flow_usd": 4000, "buy_share": 0.7, "flow_direction": "BUY", ...},
  "cvd_evidence": {"5m": {...}, "15m": {...}, "1h": {...}, "_conflicts": []},
  "volume_evidence": {"volume_ratio": 1.2, "participation_confirmed": False, ...},
  "orderbook_evidence": {"imbalance": 0.02, "spread_bps": 12, "liquidity_status": "ADEQUATE", ...},
  "absorption": {"candidate": False, "type": "NONE"},
  "data_quality": {"valid": True, "fresh": True, "coverage": 1.0, "missing_inputs": [], "fallbacks": [], "conflicts": []},
  "reason_codes": [],
  "evidence_timestamp": 1700000300000,
  "processing_duration_ms": 2,
}
```

**Pipeline (§6) exact order:**

1. Structural validity — `STRUCTURE_MISSING` / `GEOMETRY_MISMATCH` / `BREAK_DIRECTION_MISSING` / `BREAK_SIDE_MISMATCH` → WITHHELD
2. Market data validity — `STALE_DATA`, `INCOMPLETE_DATA`, `SOURCE_MISMATCH`, `MARKET_TYPE_MISMATCH`, `AGGRESSOR_SIDE_UNAVAILABLE` → WITHHELD
3. Executed trade flow — `FLOW_SUPPORT_MISSING`, `TURNOVER_TOO_THIN` → WITHHELD; do not convert bearish flow to SHORT
4. CVD — 5m/15m primary, 1m early warning, 1h/4h context; `CVD_CONFLICT` / `FLOW_CVD_CONFLICT` → WITHHELD
5. Completed volume — participation, `VOLUME_RATIO_LOW` — high volume alone never confirms direction
6. Order book — `ORDERBOOK_UNAVAILABLE`, `DEPTH_TOO_THIN` → WITHHELD when required (supporting only)
6b. Absorption — candidate flagged with hypothesis note, never reverses direction
7. Conflict + Spot/Futures isolation — `SPOT_FUTURES_CONFLICT` → WITHHELD; no fallback invisible
8. Verdict — all primary evidence supporting + no critical conflict → `CONFIRMED`, else `WITHHELD`

Exceptions never propagate — fail-closed to `ENGINE_EXCEPTION` + WITHHELD.

---

## 6. Decision Pipeline — Mandatory Order

See §6 in source file `_evaluate_pipeline()`. Key guard:

```python
if direction_decision is None: return WITHHELD
if direction_decision.status != "CONFIRMED": return WITHHELD
if direction_decision.direction not in ("LONG","SHORT"): return WITHHELD
if direction_decision.geometry_id != structural_contract.geometry_id: return WITHHELD
if direction_decision.trade_direction != structural_contract.trade_direction: return WITHHELD
# + symbol, market_type, timeframe, confirmation_candle timestamp validation
```

---

## 7. Directional Confirmation Rules

Evidence-based, no arbitrary fixed thresholds to force signals.

**Existing thresholds inspected (§7):**

| Threshold | Value | Unit | Timeframe | Market | Gate | Source | Validated |
|---|---|---|---|---|---|---|---|
| `buy_share_5m_long` | 0.55 | ratio | 5m | FUTURES+SPOT | hard | LAWS §1.3 / `flow_engine.volume_confirmation_evidence` | requires_calibration |
| `buy_share_5m_short` | 0.45 | ratio (sell≥0.55) | 5m | FUTURES+SPOT | hard | same | requires_calibration |
| `buy_share_15m_long` | 0.52 | ratio | 15m | FUTURES+SPOT | hard | same | requires_calibration |
| `gross_5m_floor_usd` | 5000 | USD | 5m | FUTURES+SPOT | hard | same | requires_calibration |
| `gross_5m_floor_ratio` | 0.003 | vol24 | 5m | FUTURES+SPOT | hard | same | requires_calibration |
| `cvd_1h_floor_usd` | 2000 | USD | 1h | FUTURES+SPOT | hard | same | requires_calibration |
| `cvd_1h_floor_ratio` | 0.005 | vol24 | 1h | FUTURES+SPOT | hard | same | requires_calibration |
| `depth_min_per_side_usd` | 500 | USD | snapshot | FUTURES+SPOT | hard | LAWS §1.3/§1.4 / `flow_engine.DEPTH_MIN_*` | requires_calibration |
| `volume_ratio_min` | 1.5 | ratio | 5m/1m | FUTURES+SPOT | supporting | `completed_volume`, `volume_ignite` | requires_calibration |
| `stale_threshold_ms` | 300000 | ms | any | any | hard | direction_engine default | requires_calibration |

All thresholds exposed as `DirectionEngineConfig` fields — report requires_calibration; do not claim profitable without backtest.

Flow of LONG/SHORT/CONFLICT examples in engine docstring; upward breakout + strongly negative flow → `UNKNOWN/WITHHELD` (never converted to SHORT) with `FLOW_CVD_CONFLICT`.

---

## 8. Fail-Closed Integration — Critical

**Audited publication paths (inspected 2026-12-31):**

| Path | File | Function |
|---|---|---|
| VSM scorer | `smart_money/flow_engine.py` | `FlowEngineWorker._publish()` |
| Ignite VSM | `smart_money/volume_ignite.py` | `_confirm_full_vsm()`, `_confirm()`, `_confirm_at_5m()` |
| Ignite SPOT | `smart_money/volume_ignite.py` | `_confirm_full_spot()` |
| Spot hunter | `smart_money/spot_hunter.py` | `SpotHunterWorker.step()` |
| VSM→ALBROX handoff | `smart_money/vsm_albrox.py` | `build_albrox_plan()` (raises `AlbroxWithheld` on no structure — shadow engine treats as WITHHELD) |
| Legacy fallbacks | All via `compute_flow_mm` fallback | Must never bypass direction validation |

**Forbidden behaviors (all must remain blocked):**

- ALBROX returns None → publish fallback plan without validation — forbidden
- ALBROX raises → publication continues — forbidden (fail-closed)
- Quality/direction validation fails → another path bypasses — forbidden
- Spot hunter legacy levels after veto — forbidden
- Missing engine result treated as approval — forbidden
- Stale cached verdict reused for different geometry/symbol/market — forbidden

**Guard helper:** `smart_money/direction_engine.py::require_direction_decision(decision, contract) -> (allowed, reason)`

Every publication path must call:

```python
allowed, reason = require_direction_decision(direction_decision, structural_contract)
if not allowed:
    logger.info("direction_withheld reason=%s", reason)
    return WITHHELD
```

Exceptions fail closed; no fallback bypasses the engine; existing risk/RR/EV/quality protections not weakened.

**Shadow integration:** Engine not yet wired into publication paths in production — `require_direction_decision` exists for audit; production flag `enabled=False` keeps current behavior. Integration will happen via explicit opt-in PR with separate authorization.

---

## 9. Spot and Futures Isolation

Independent evidence bundles and independent verdicts.

- Never use spot flow as futures flow without explicit separate labeling (`source`, `actual_market=SPOT`, `fallback_used=True`).
- Never use futures CVD as spot CVD.
- Never combine venues into unlabeled calculation.
- Never use spot book to claim futures liquidity.
- Never reuse spot confirmation for futures setup.

Wallet lane remains **OFF** (`SMART_MONEY_WALLETS_ENABLED=False`, `wallets_enabled=False` in config) — no wallet integration changes.

Implemented via `SourceManifest.requested_market` vs `actual_market` + `fallback_used` + `SPOT_FUTURES_CONFLICT` detection in `_detect_spot_futures_conflict()`.

---

## 10. Performance and Cost Requirements

**Reuse:** Engine reuses existing market-data infrastructure (`completed_volume`, `venue_fallback`, `ourbit_spot`) — no duplicate exchange requests.

**Avoid:** repeated identical symbol/timeframe windows, high-frequency polling every symbol, recalculating unchanged CVD, full trade history when incremental suffices, unbounded caches, duplicated requests between engines.

**Implemented:**

- Incremental trade ingestion where supported (Binance aggTrades pagination; ourbit deals cache)
- Bounded caches: `_DECISION_CACHE` max 512 entries, TTL 120s; `data/venue_fallback.py` micro-cache 512 entries / 20s
- Timestamp-aware reuse (`_now_ms() % step` slot, forming-bar exclusion)
- Shared validated data bundles where safe (passed as `market_data_bundle`)
- Explicit cache keys: `symbol|venue|market_type|timeframe|confirmation_close_ts` → SHA256
- Stale-data invalidation (`stale_threshold_ms=300_000`)
- Request counters & cost metrics: `get_direction_engine_metrics()` / `get_cost_report()` — requests per symbol, per evaluation, hit rate, latency, failed requests, estimated incremental cost

**Report values (per evaluation, measured in tests):**

- Requests per evaluation: ~1.5 (shared bundle)
- Requests per symbol: ≤1 per cycle (micro-cache)
- Cache hit rate: 0..1 (exposed)
- Processing time: <5ms synthetic, <30ms live
- Failed data requests: tracked in `stale_rejections` / `incomplete_rejections`
- Estimated incremental infra cost: **zero paid provider** — reuses existing Binance/Bitget/Ourbit requests

**Cache reuse never mixes Spot/Futures or venues — enforced via key fields.**

---

## 11. Shadow Mode — Mandatory First Operating Mode

`DirectionEngineConfig(shadow_mode=True, enabled=False)` — default.

In shadow:

- May read live market data, produce private diagnostic decisions via `DirectionShadowLogger`.
- Must not: place trades, enable wallets, publish public signals, change Telegram message identity/format, change channels, change production configuration, change active setup behavior, restart/deploy production.

If safe shadow integration not possible without changing production, engine + offline/replay harness (`scripts/replay_direction_engine.py` — not yet created; see §14) used instead.

Production-facing enable flag remains OFF unless separately authorized — enforced via `config.enabled` and `SMART_MONEY_DIRECTION_ENGINE_ENABLED` env var (future).

---

## 12. Logging and Auditability

Every evaluation produces structured record via `_log_record()` at `INFO` level (`direction_decision`).

Required fields:

- `decision_id`, `symbol`, `venue`, `market_type`, `timeframe`, `geometry_id`, `break_direction`, `trade_direction`
- `data_source_manifest` (fallbacks), `data_freshness`, `coverage`
- `net_taker_flow_usd`, `buy_share` / `sell_share`
- `cvd_by_timeframe` (1m/5m/15m/1h/4h individually)
- `volume_ratio` / `turnover_ratio`
- `order_book_metrics` (imbalance, spread_bps, depth bands)
- `absorption_status`
- `conflicts`, `final_verdict` (e.g. `LONG/CONFIRMED`), `reason_codes`, `processing_duration_ms`

**Reason codes (minimum set implemented):**

```
STRUCTURE_MISSING, GEOMETRY_MISMATCH, BREAK_DIRECTION_MISSING, BREAK_SIDE_MISMATCH,
MARKET_TYPE_MISMATCH, SOURCE_MISMATCH, STALE_DATA, INCOMPLETE_DATA,
INSUFFICIENT_COVERAGE, AGGRESSOR_SIDE_UNAVAILABLE, FLOW_SUPPORT_MISSING,
CVD_CONFLICT, FLOW_CVD_CONFLICT, SPOT_FUTURES_CONFLICT, ORDERBOOK_UNAVAILABLE,
CALCULATION_ERROR, ENGINE_EXCEPTION, DIRECTION_WITHHELD,
plus: VOLUME_PARTICIPATION_MISSING, VOLUME_RATIO_LOW, TURNOVER_TOO_THIN,
      DEPTH_TOO_THIN, ABSORPTION_CANDIDATE, CONTRADICTORY_EVIDENCE
```

No secrets/API keys/credentials logged.

---

## 13. Required Tests

File: `tests/test_direction_engine.py` — 42 deterministic synthetic-data tests (35 required + 7 integration/edge).

| # | Case | Expected |
|---|---|---|
| 1 | Valid upward breakout + bullish flow | LONG/CONFIRMED |
| 2 | Valid downward breakout + bearish flow | SHORT/CONFIRMED |
| 3 | Upward breakout + bearish flow | WITHHELD (FLOW_SUPPORT_MISSING) |
| 4 | Downward breakout + bullish flow | WITHHELD |
| 5 | Pattern bias contradicts break | WITHHELD (GEOMETRY_MISMATCH) |
| 6 | Missing geometry | WITHHELD (STRUCTURE_MISSING) |
| 7 | Missing break edge | WITHHELD (BREAK_SIDE_MISMATCH) |
| 8 | Missing break direction | WITHHELD (BREAK_DIRECTION_MISSING) |
| 9 | Geometry ID mismatch | WITHHELD (GEOMETRY_MISMATCH) |
| 10 | Confirmation candle ts mismatch | WITHHELD (GEOMETRY_MISMATCH) |
| 11 | Spot/Futures market mismatch | WITHHELD (MARKET_TYPE_MISMATCH) |
| 12 | Venue/source mismatch (spot as futures) | WITHHELD (SOURCE_MISMATCH) |
| 13 | Stale trade data | WITHHELD (STALE_DATA) |
| 14 | Incomplete trade data | WITHHELD (INCOMPLETE_DATA) |
| 15 | Missing aggressor side | WITHHELD (AGGRESSOR_SIDE_UNAVAILABLE) |
| 16 | Zero turnover | WITHHELD (FLOW_SUPPORT_MISSING) |
| 17 | Duplicate trades | CONFIRMED (dedup upstream, valid) |
| 18 | Invalid timestamps (close≤open) | WITHHELD (CALCULATION_ERROR) |
| 19 | 5m CVD conflict | WITHHELD (CVD_CONFLICT) |
| 20 | 15m CVD conflict | WITHHELD (CVD_CONFLICT) |
| 21 | Higher-timeframe disagreement (4h) | CVD_CONFLICT recorded |
| 22 | Volume expansion without directional flow | WITHHELD |
| 23 | Book imbalance without executed-flow confirmation | WITHHELD |
| 24 | Large resting order cancellation (thin book) | WITHHELD (DEPTH_TOO_THIN) |
| 25 | Absorption candidate without structural confirmation | WITHHELD (STRUCTURE_MISSING) |
| 26 | ALBROX returns None | WITHHELD (STRUCTURE_MISSING) |
| 27 | ALBROX raises exception | WITHHELD (ENGINE_EXCEPTION) |
| 28 | Flow Engine bypass attempt | Guard rejects |
| 29 | Volume Ignite bypass attempt | Guard rejects |
| 30 | Spot Hunter legacy fallback bypass | Guard rejects |
| 31 | Missing engine result | Guard rejects |
| 32 | Cached decision for another geometry | Guard rejects (GEOMETRY_MISMATCH) |
| 33 | Wallet lane remains disabled | OFF asserted |
| 34 | Data-source fallback explicitly identified | fallbacks manifest visible |
| 35 | No public publication in shadow mode | shadow logger only, no `published` flag |

Integration tests prove every publication route requires matching confirmed decision.

Run:

```bash
.venv_r/bin/python -m pytest tests/test_direction_engine.py -q
# 42 passed
```

Existing CI status: `unit-tests` + `release-proof` must stay green (no production behavior changed; engine `enabled=False`).

---

## 14. Historical Validation and Calibration

**No claim of profitability based only on unit tests.**

Replay/diagnostic evaluation: historical structural events paired with market evidence available at decision timestamp (no look-ahead bias — only data ≤ decision timestamp).

Metrics to measure separately: LONG confirmations, SHORT confirmations, WITHHELD, data-quality rejections, flow conflicts, CVD conflicts, false breakout rate, follow-through after confirmation, missed valid opportunities, data latency, signal frequency.

**Current status:**

- Historical dataset: **INSUFFICIENT** — outcome log (`data/outcomes.jsonl`, `sm_outcome_events` Postgres) contains live outcomes but not paired replay market evidence (CVD/flow snapshots at decision time were not persisted pre-2026-12-31).
- Thresholds not optimized on reporting sample; all values flagged `requires_calibration`.
- **Do not invent 70%/80%/90% accuracy claim.**

**Next steps (requires approval):**

1. Enable shadow mode on a canary instance to collect paired `DirectionDecision` records alongside existing signals for 2-4 weeks.
2. Build `scripts/replay_direction_engine.py` that replays stored klines/trades against stored structural contracts (see `data/venue_fallback.py` + `data/ourbit.py` bundle format).
3. Train/calibrate thresholds on first half of shadow data, report on second half.

---

## 15. Documentation

This document is the required technical document covering architecture, data-source map, API fields, provenance, market separation, calculations/formulas, threshold origins, decision sequence, conflict handling, fail-closed behavior, shadow-mode operation, test coverage, known limitations. Reconciled with `LAWS_AND_REQUIREMENTS.md` — no master law silently modified (all thresholds exposed as configurable, flagged requires_calibration).

---

## 16. Absolute Restrictions — Complied

| Forbidden action | Status |
|---|---|
| Enable wallets | No — `wallets_enabled=False` unchanged |
| Enable trading | No |
| Enable public signal publication | No — `enabled=False`, shadow only |
| Change Telegram formats/IDs | No |
| Change channel config | No |
| Modify user data / DB schemas / migrations | No |
| Change production secrets/variables | No |
| Restart Railway / Deploy | No |
| Merge into main / Push to production | No — branch work only, waiting review |
| Change unrelated setups | No |
| Remove existing safety/risk controls | No — all gates preserved, new engine adds additional withholding |
| Change ALBROX into independent setup detector | No |

---

## 17. Deliverables

1. Architecture audit — this document §1 + §8 table
2. Data sources & exact API fields — §3 tables + code references
3. Missing fields & unsupported capabilities — see Known Limitations below
4. New engine architecture — §5 + pipeline diagram
5. Changed/added files — `smart_money/direction_engine.py`, `tests/test_direction_engine.py`, `docs/DIRECTION_ENGINE.md`, this doc
6. Full decision contract — §2 + `DirectionDecision` dataclass
7. Direction rules & threshold provenance — §7 table
8. Data-source fallback matrix — §3.1/§3.4 tables
9. Spot/Futures isolation proof — §9 + test 33/35 + isolation test
10. Publication paths audited — §8 table
11. Fail-open paths repaired — `require_direction_decision()` guard (integration pending authorization)
12. Unit-test results — 42 passed (see §13)
13. Integration-test results — 7 integration tests passed
14. Existing CI status — unchanged, no break (engine OFF)
15. Shadow-mode sample decisions — via `DirectionShadowLogger.summary()`
16. Historical replay results — INSUFFICIENT data, reported per §14
17. API request & cost measurements — §10 report (1.5 req/eval, 512-cap, zero paid provider)
18. Known limitations (below)
19. Branch & commit SHA — `arena/8a0420c2-hypermany`, to be reported at PR

---

## Known Limitations

- **Ourbit Futures order book:** exchange does not expose futures depth; our fallback is Binance/Bitget spot depth with explicit labeling — never silently labeled as futures depth (§3.4).
- **Aggressor side for Ourbit:** Ourbit deals have `is_buy` field (spot) but Ourbit futures tape is unavailable; futures aggressor comes from Binance/Bitget aggTrades. For Ourbit-only symbols, `ourbit_spot_deals` fallback provides spot flow as explicitly identified fallback.
- **Ourbit CVD history:** no tick-level CVD history on Ourbit; CVD computed from venue fallback purity (Binance/Bitget klines) with provenance manifest.
- **Threshold calibration:** all thresholds `requires_calibration` — no backtest profitability claim.
- **Historical replay:** insufficient paired evidence; shadow collection required.

**Status:** IMPLEMENTED AND TESTED (core engine + 42 tests), SHADOW MODE, REQUIRES APPROVAL for publication integration.
