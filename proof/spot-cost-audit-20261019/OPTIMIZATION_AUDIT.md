# Spot universe and runtime-cost release audit

Release audit date: **2026-10-19 (Asia/Tehran)**

## Verdict

The optimization is implemented in the release code and covered by the production test suite. The release is not claiming a measured post-deployment Railway bill reduction: that can only be established from runtime telemetry after deployment. What is proven here is that the cost-saving paths, guardrails, market boundaries, lifecycle behavior, and no-signal-loss contracts are present and pass their regression tests.

## Implemented contracts

| Area | Implemented behavior | Principal proof |
|---|---|---|
| Exact Spot universe | `SPOT_SYMBOL_LIMIT` is fixed at 100. The scanner calls `current_spot_composition(100)` and fails closed unless exactly 100 validated currencies exist. | `tests/test_spot_exact100_bybit_contract_20261019.py`, `tests/test_round16_onchain_free_priority.py` |
| Real Spot market boundary | Every selected seat must be a live Bybit `category=spot` USDT instrument. Ourbit Hot/Trending is ranking context only; it cannot substitute a futures contract. Spot bundles, deep history, cache identity, and tape routes carry `category="spot"`. | `tests/test_spot_exact100_bybit_contract_20261019.py`, `tests/test_round69_spot_window.py` |
| Fetch reduction without signal loss | Bundle construction fetches only due/base timeframes; canonical tape requests are single-flight and category-scoped; deep daily history is fetched once and tail-refreshed; closed-bar receipts prevent redundant work. | `tests/test_prefetch_cost_gates_20261019.py`, `tests/test_round58_hybrid_superiority.py`, `tests/test_railway_throughput_20261125.py` |
| Fair urgent confirmations | Urgent watches are fingerprint-scoped, every due geometry is processed oldest-first, the six-key starvation cap is gone, and a persisted closed-bar slot prevents a second fetch on an unchanged bar. | `tests/test_round58_hybrid_superiority.py` |
| Independent Spot geometries | Ownership, position, alert-chain, and terminal cleanup keys include the geometry fingerprint. Closing one geometry releases only that geometry and preserves a valid sibling on the same Symbol+TF. | `tests/test_spot_geometry_chain_binding_20261127.py`, `tests/test_r99q25_spot_terminal_cycle.py`, `tests/test_spot_quality_contract_20261126.py` |
| Chart-cost containment | Target progression is text-only and reuses the immutable lifecycle chart. Atomic event-quote rendering preserves detector N rows plus the distinct quote row (`N+1`) rather than re-rendering/trimming away detector history. | `tests/test_spot_domino_20261019.py`, `tests/test_spot_local_techclassic_20261019.py`, `tests/test_atomic_lifecycle_quote_20261201.py` |
| Runtime attribution | Exclusive spans/counters cover scheduler, background loops, detector, Bybit/Ourbit/Telegram network work, renderer, DB, and retries. `/health`-facing samples normalize counters to a 15-minute rate. | `tests/test_runtime_cost_attribution_20261019.py`, `tests/test_runtime_cost_guard_lock_20261127.py` |
| Runtime guardrails | The kline guard default is 1,281 calls per 15 minutes (the code’s predeclared >=60% reduction gate), with cold-fetch, tape-eviction, and quality-hold alarms. These guardrails report/hold safely rather than dropping valid signal paths. | `runtime_cost_guard.py`, `tests/test_runtime_cost_guard_lock_20261127.py` |
| Railway release safety | Destination identity, disconnected source, trigger absence, exact variable manifest, domain uniqueness/creation, exact SHA, and health checks are fail-closed. | `tests/test_railway_deployment_contract.py` |

## Test evidence

### Production suite

Command:

```text
PYTHONPATH=. python -m pytest -q tests
```

Result:

```text
2252 passed, 6 skipped, 21 warnings in 134.81s
EXIT_CODE=0
```

Raw log: `full-pytest.txt`

The 21 warnings are existing pandas deprecation/copy warnings in tests; no test failed.

### Focused release suite

Selection: every modified tracked test plus both newly added release tests.

```text
239 passed in 12.43s
EXIT_CODE=0
```

Raw log: `focused-pytest.txt`

### Static checks

- Python compilation for production packages: PASS
- Railway workflow inline Python parsed with `ast.parse`: PASS
- `git diff --check`: PASS

Raw log: `static-checks.txt`

## Pytest collection boundary

The production suite is the repository’s `tests/` tree. Running bare `pytest` from the repository root also collects duplicated historical audit fixtures under `VIVA_GPT_MISSIONS/`; those archived fixtures depend on standalone files such as `engine_v1_1` and an absolute `/home/user/VIVA_11_Patterns_Mathematical_Design_v1_1.py`, so that indiscriminate archive collection is not a valid release gate. It does not affect the `tests/` result above.

## Release-branch integration

The recovered content commit `cab2de900de6b287c4e2707c2aa88e21b03b52d9` was merged with the then-current remote production release `34eff838b9bba2ae31903bd452976bea6b4888f8` rather than force-pushing over it. This preserves the migrated Railway service/domain safeguards and adds a deploy request bound to that exact previous release SHA.

Final integrated verification:

```text
Focused critical contracts: 146 passed in 3.31s
Production suite: 2252 passed, 6 skipped, 21 warnings in 139.64s
Static/compile/workflow checks: PASS
```

Raw logs: `integration-focused-pytest.txt`, `integration-full-pytest.txt`, and `integration-static-checks.txt`.

## Historical recovery basis

The recovered base contains these two commits:

1. `3db0844807f3d571b6380e5b87cce0d77f7acbb5` — `perf(runtime): stop prefetch waste without signal loss` — 54 files changed.
2. `cee3a1708676d0723d21f2bd11a1f4d2bb1f510b` — `ops: request production deploy of runtime cost fix` — only `ops/railway/deploy-request.json`.

Before this release commit, both local refs `arena/runtime-cost-no-loss-final2-recovered` and `arena/spot-universe-cost-audit-recovery` pointed at `cee3a170...`; no remote was configured and no remote-tracking refs existed.

## No-loss recovery evidence

- Registered worktree: `/home/user/setup4-release-final-20261019`
- Recovery branch: `arena/spot-universe-cost-audit-recovery`
- Pre-repair directory backup: `/home/user/setup4-release-final-20261019-unregistered-backup`
- Tar backup: `/home/user/setup4-release-content-backup-20261019.tar.gz`
- Tar SHA-256: `517301a078468f1638b5a20d6df033c7720589dcb3888b9a5050cc76b0484c58`
- Recovered commit bundle: `/home/user/setup4-runtime-cost-no-loss-cee3a17.bundle`

No destructive reset or blind checkout was used against the dirty release content.
