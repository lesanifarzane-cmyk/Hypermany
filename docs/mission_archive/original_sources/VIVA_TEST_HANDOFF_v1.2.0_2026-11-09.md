# VIVA SIGNALS PRO — TEST-ONLY HANDOFF
**Rules version:** 1.2.0  
**Date:** 2026-11-09  
**Repository:** `lesanifarzane-cmyk/Zaramonad1`

## Operating boundary
- This is a test-only effort. No push, merge, or Production deployment is authorized until the owner explicitly says so.
- Do not modify Production service, environment variables, databases, Telegram channels, or deployed configuration.
- Work from a verified base SHA in an isolated test branch/workspace.
- Prepare no more than three final logical commits. Group roughly ten validated patches per commit where coherent; never include unverified work to meet a count.

## Highest-priority architecture rule
The trigger timeframe owns every chart object. MTF analysis may compare structures and select the cleanest eligible trigger timeframe, but must not import higher/lower timeframe zones, trendlines, or pattern anchors into the selected chart. Every rendered zone, line, and pattern must carry `owner_tf`, and rendering must enforce `owner_tf == chart_tf`.

## Required pipeline
1. Fetch/cache OHLCV separately per timeframe.
2. Detect valid pivots separately per timeframe.
3. Generate and classify candidate patterns/trendlines independently per timeframe.
4. Compare geometry quality and structural completeness across timeframes.
5. Select the eligible trigger timeframe for the signal.
6. Freeze timeframe identity and geometry in the signal snapshot.
7. Calibrate pivots, anchors, history length, horizontal zoom, vertical scale, and tool placement together.
8. Render only trigger-timeframe-owned objects.
9. Run setup-specific entry rules and prompt touch monitoring.
10. Publish chart first, then matching full message; preserve signal ID and reply chain.

## Chart lifecycle
- Approaching/pre-alert: analysis only; no Long/Short execution tool and no empty Entry/Stop/TP panel.
- Final alert: draw complete position tool, Entry/Stop/TP, live price and live date/time labels. It means entry is pending, not already filled.
- First valid entry touch: trigger the setup's confirmation pipeline immediately, subject to that setup's explicitly documented rules. Do not wait for unrelated candle closes.
- Confirmation/results: preserve original geometry/timeframe snapshot; refresh live price/candle/frame only.

## Zones and geometry
- OB/FVG/IFVG/Breaker/Flip/BOS/Demand/Supply/Limit/Flag Limit and setup-specific POIs are detected/refined on the exact chart timeframe only.
- Patterns and trendlines use pivots from the same timeframe only.
- Respect valid wicks; reject anomalous isolated spikes with documented robust rules.
- No pivot dots, fake fallback lines, foreign-timeframe lines, or oversized imported boxes.
- Dynamic history: minimum 90 candles, no fixed maximum; include enough pre-pattern context.
- Smart framing must keep candles and tools readable and inside the panel without changing visual identity.

## Message and explanation consistency
- Explanation labels come from the same canonical detection object as chart drawing.
- A Falling Wedge must not be described as a channel; a channel must not be described as a triangle.
- One chart render per signal stage, reused across all destinations.
- Persistent idempotency and timeout reconciliation prevent duplicate messages.
- Required image first, matching full text immediately after; no text-only fallback after photo failure.

## Non-regression locks
Do not change chart template, dimensions, colors, fonts, grid, volume panel, logo, watermark, signature, Telegram templates, signal IDs, reply chains, channels, TP count, or money-management rules without explicit approval. Gold footer mark removal is already resolved; do not revisit.

## Evidence required
Every acceptance report must include raw OHLCV source, symbol, market, timeframe, UTC range, candle count, dataset hash, code SHA, pivots/anchors/metrics, zone metadata, PNG, and event timestamps. Unit-test pass counts alone are insufficient.

## Owner clarification gates
Before changing confirmation behavior, reconcile whether each setup requires intrabar first-touch or a close/retest sequence. Before allowing an MTF-selected timeframe to replace the initial trigger timeframe, reconcile the existing signal lifecycle and owner intent.

## Current status
- Rules checklist version 1.2.0 created.
- Test clone/workspace has not yet been established in the local runtime; outbound GitHub DNS is unavailable there. Do not claim code has been cloned or tested.
- No repository files have been pushed, no commits created remotely, and no Railway/Production changes made.
- Push authorization: **NOT GRANTED**.


## Inherited project locks and prior audit context (preserved from checklist v1.1)
- Spot executable alerts are LONG only; bearish scenarios are analysis/explanation only.
- Setup logic remains isolated: PINWALL prioritizes zones but valid line/pattern breaks are allowed; ALBROX prioritizes trendline breaks with valid zone confirmation also allowed; TECHCLASSIC uses its own geometry and must not gain an unapproved zone entry gate; TLBREAK uses its own breakout line without imposed Supply/Demand; PINWALL QUALITY enriches PINWALL rather than becoming a parallel veto engine.
- Preserve chart watermark, small top logo, signature, brand assets, message templates, signal IDs, reply chains, channels, TP count, and money management. The solved gold footer mark is out of scope.
- Existing checklist v1.1 audit entries about Spot renderer fallback, candle clamps, pivot scatter, shared setup routing, confirmation gates/cadence, runtime log evidence, Railway variable audit, and unresolved trendline-extension conflict remain in the master JSON and must be resolved with fresh source/runtime evidence.
- Existing Railway evidence in v1.1 was a point-in-time observation; re-check current Production SHA/status before any future release. Never infer current state from old docs.

## Current access limitation (must be resolved before code patches)
The GitHub API confirms repository access and push permission, but a local `git clone` attempt in this execution runtime failed because `github.com` DNS could not be resolved. Railway's sandbox feature is also unavailable in this workspace (Priority Boarding / CHAT_SANDBOX disabled, and no sandbox execution endpoint exposed here). Therefore no genuine local checkout, code execution, or regression test has yet been performed. This is an environment blocker, not a reason to claim the code was tested. The next work step is to obtain an isolated coding VM/workspace with network-enabled GitHub checkout, then continue from the verified Production base SHA.
