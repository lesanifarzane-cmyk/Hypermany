# VIVA 04:46 — GPT Audit Package — 2026-11-17

> **Branch:** `audit/gpt-0446-20261117` @ `1ae34fb` (ancestor `fef23bb` → 3 fix commits)  
> **Hash:** `B8666AF36B6CB4F9` (download/open key in INDEX.html)  
> **Live data:** Bybit/Ourbit via `data.fetcher.get_klines` 2026-11-17 01:16 UTC — 26/26 PASS  
> **Laws enforced:** floor 90, ceiling OPEN (90+structure+context 20/10), solid lines only, single precise pattern per chart (11 patterns + 3 singles)

## 1) What's in this folder (file links for GPT)

All paths relative to repo root — GPT can fetch via raw GitHub URL:

```
docs/audits/2026-11-17-0446/INDEX.html                          — gallery + metrics table (26 charts with PNG+JSON links)
docs/audits/2026-11-17-0446/CHART_INDEX.json                   — 26 entries: symbol, TF, candles, price, status
docs/audits/2026-11-17-0446/AUDIT_REPORT_2026_11_17.md          — file:line before→after audit (10 rows)
docs/audits/2026-11-17-0446/COMMIT_DIFF_fef23bb..1ae34fb.patch  — unified diff of all 3 commits (6 files, 36+/18-)
docs/audits/2026-11-17-0446/SPOT/SPOT_4H_BTCUSDT_20261117.png     — SPOT 4h 300c 64856.0
docs/audits/2026-11-17-0446/SPOT/SPOT_8H_ETHUSDT_20261117.png     — SPOT 8h 320c 1819.63
docs/audits/2026-11-17-0446/SPOT/SPOT_12H_SOLUSDT_20261117.png    — SPOT 12h 300c 71.52
docs/audits/2026-11-17-0446/SPOT/SPOT_1D_AVAXUSDT_20261117.png    — SPOT 1d 300c 7.114
docs/audits/2026-11-17-0446/SPOT/SPOT_3D_BTCUSDT_20261117.png     — SPOT 3d 300c 64130.6
docs/audits/2026-11-17-0446/SPOT/SPOT_1W_BTCUSDT_20261117.png     — SPOT 1w 142c 65309.8
docs/audits/2026-11-17-0446/SETUPS/SETUP_Pinwall_BTCUSDT_*.png    — PINWALL 4H/12H/1D/1W (4)
docs/audits/2026-11-17-0446/SETUPS/SETUP_Pinwall_Quality_ETHUSDT_*.png — PINWALL_QUALITY 4H/12H/1D/1W (4)
docs/audits/2026-11-17-0446/SETUPS/SETUP_ALBROX_SOLUSDT_*.png     — ALBROX 4H/12H/1D/1W (4)
docs/audits/2026-11-17-0446/SETUPS/SETUP_TL_Break_AVAXUSDT_*.png  — TL_BREAK 4H/12H/1D/1W (4)
docs/audits/2026-11-17-0446/SETUPS/SETUP_Techno_Classic_LINKUSDT_*.png — TECH_CLASSIC 4H/12H/1D/1W (4)
```

Each PNG has a sibling JSON with same basename (candles, price, duplicates, signal_id).

### Direct chart links (raw, GPT-fetchable after push)

Base: `https://raw.githubusercontent.com/lesanifarzane-cmyk/Zaramonad1/audit/gpt-0446-20261117/docs/audits/2026-11-17-0446/`

- INDEX: `.../INDEX.html`
- SPOT 4H BTC: `.../SPOT/SPOT_4H_BTCUSDT_20261117.png`
- SPOT 12H SOL (user's reference clean single Broadening): `.../SPOT/SPOT_12H_SOLUSDT_20261117.png`
- SETUP ALBROX SOL 1W (was clutter, now single): `.../SETUPS/SETUP_ALBROX_SOLUSDT_1W_20261117.png`
- CHART_INDEX: `.../CHART_INDEX.json`
- AUDIT_REPORT: `.../AUDIT_REPORT_2026_11_17.md`
- COMMIT_DIFF: `.../COMMIT_DIFF_fef23bb..1ae34fb.patch`

## 2) Commit changelog (3 commits on top of fef23bb)

| Commit | Message | Files |
|--------|---------|-------|
| `171da20` | `fix: open ceiling 90+context + solid lines + 3-touch (GEO-004)` | `analysis/engine_spot.py` (SPOT_LOOKBACK None), `bot/messages_v7.py` (VIVA_SETUP_CANDLE_MIN 90, _setup_chart_count floor 90 open), `tools/render_spot_cryptocove.py` (MAX_BARS None, SPOT_WINDOW_CAP retired), `analysis/render_kit.py` (min_touches 2→3, solid) |
| `643c15c` | `fix: single precise pattern per chart (no clutter) — GEO-005` | `analysis/viva_geometry.py` (max_results 6→1, dedup same-slug+6bars→40% overlap), `analysis/render_kit.py` (render_patterns pats[:1]) |
| `1ae34fb` | `fix: single pattern per chart - remove extra ALBROX zones (GEO-005)` | `analysis/setup_engines.py` (ALBROX zones True→False, notes single-pattern-only) |

### Before → After (file:line verbatim)

See `AUDIT_REPORT_2026_11_17.md` §2 table + `COMMIT_DIFF` patch for unified diff.

Key laws:
- **No per-TF ceiling:** `analysis/engine_spot.py:23 SPOT_LOOKBACK {4h:150..1w:50} → None`, `:140 lookback = SPOT_LOOKBACK.get(tf) → None`, `tools/render_spot_cryptocove.py:76 MAX_BARS 420 → None`, `:77 SPOT_WINDOW_CAP 200..300 → retired`, `bot/messages_v7.py:2684 VIVA_SETUP_CANDLE_MIN 120→90`, `:~2737 max(60,min(max(_base,_want),600)) → floor 90, no 600 cap`, `analysis/pattern_engine.py:207 _FIT_WINDOW CANDLE_COUNTS[tf] 140..300 → # RETIRED`
- **Solid only:** `bot/messages_v7.py` + `tools/render_spot*` `linestyle '--' → '-'`
- **Single pattern:** `analysis/viva_geometry.py:556 max_results 1`, dedup `40% overlap any type` (was same-slug+6 bars), `analysis/render_kit.py:1334 pats[:1]`
- **No extra zones:** `analysis/setup_engines.py: ALBROX zones True→False`
- **Blocker:** `bot/messages_v7.py:4501 _drew63 NameError (10× FAIL_RENDER 1D/1W) → 4-line guard`

## 3) Code files GPT must audit (absolute paths in repo)

- `analysis/engine_spot.py` — SPOT engine, lookback retired
- `tools/render_spot_cryptocove.py` — SPOT renderer, MAX_BARS/SPOT_WINDOW_CAP retired
- `bot/messages_v7.py` — VIVA_SETUP_CANDLE_MIN + _setup_chart_count open ceiling + _drew63 fix + solid
- `analysis/render_kit.py` — enrich_render min_touches 3 + single pattern
- `analysis/viva_geometry.py` — fit_patterns max_results 1 + 40% dedup (SOLE pattern engine)
- `analysis/setup_engines.py` — ALBROX zone ownership (no funnel)
- `analysis/pattern_engine.py` — _FIT_WINDOW retired note (ceiling removed)
- `analysis/pattern_law.py` — 11-pattern law (unchanged, preserved)
- `analysis/geometry_law.py` — pivot provenance (unchanged)

## 4) What GPT should audit (acceptance criteria)

1. **Laws satisfied:** floor 90 ✓, ceiling OPEN ✓, solid complete ✓, single precise pattern ✓, no extra/overlap ✓
2. **No new ceiling introduced:** grep `CANDLE_MAX|CANDLE_COUNT|SPOT_LOOKBACK|MAX_BARS.*420|SPOT_WINDOW_CAP|600` → should be 0 or commented
3. **Solid:** grep `linestyle.*--` in render paths → 0 (except comments)
4. **Single pattern:** `viva_geometry.fit_patterns max_results=1` ✓, dedup `0.40` overlap ✓, `render_kit pats[:1]` ✓
5. **Zones:** `setup_engines ALBROX zones False` (single-pattern-only) ✓
6. **Regression:** `_drew63` guard present, no NameError on 1D/1W ✓
7. **Render proof:** 26/26 PASS, each PNG shows ONE clean schematic (SOL 12H broadening is reference), metrics HTML B8666AF36B6CB4F9

## 5) How GPT fetches

```bash
# Via raw GitHub (after push):
curl -L https://raw.githubusercontent.com/lesanifarzane-cmyk/Zaramonad1/audit/gpt-0446-20261117/docs/audits/2026-11-17-0446/INDEX.html | head -20
curl -L https://raw.githubusercontent.com/lesanifarzane-cmyk/Zaramonad1/audit/gpt-0446-20261117/docs/audits/2026-11-17-0446/CHART_INDEX.json | python3 -m json.tool | head -40
curl -L https://raw.githubusercontent.com/lesanifarzane-cmyk/Zaramonad1/audit/gpt-0446-20261117/docs/audits/2026-11-17-0446/COMMIT_DIFF_fef23bb..1ae34fb.patch | head -80
```

## 6) Next step after audit

Fixes will be applied on top of `1ae34fb` per GPT findings — new commits will be `analysis/*` + `bot/messages_v7.py` + `tools/*` only, no Push/Merge/Deploy without approval.

