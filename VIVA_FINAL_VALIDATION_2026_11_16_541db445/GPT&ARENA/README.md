# GPT&ARENA — Live Charts with Real Market Data — 541db445

**Date:** 2026-11-16 14:22 UTC | **Branch:** validation/evidence-2026-11-16-541db445 | **Base:** 541db445
**Data Source:** KuCoin public API /market/candles (real live market, no mock)
**Renderer:** analysis/spot_pattern_engine.py render_cryptocove_spot_chart (log scale, Smart Zoom, 220 DPI)

## Contents

- **SPOT/** — 6 charts, one per timeframe (4H, 8H, 12H, 1D, 3D, 1W) — each with real KuCoin data, logarithmic, LONG-only
- **SETUPS/** — 20 charts, 4 per setup × 5 setups:
  - Pinwall (WEDGE_FALLING) — BTC 4H/1D/12H/1W
  - Pinwall_Quality (TRIANGLE_ASCENDING) — ETH 4H/1D/12H/1W
  - ALBROX (CHANNEL_ASCENDING) — SOL 4H/1D/12H/1W
  - TL_Break (TRENDLINE_ASCENDING) — AVAX 4H/1D/12H/1W
  - Techno_Classic (TRIANGLE_SYMMETRICAL) — LINK 4H/1D/12H/1W

Total: 26 PNGs + 26 JSON metadata + CHART_INDEX.json

## Verification

Each PNG: 3520×1980, 220 DPI, log scale, Tehran clock, volume panel, price axis, gradient background
Each JSON: exchange, symbol, timeframe, utc_capture_time, candle_range, setup, pattern, signal_id, data_source, price_range, live_price

All charts are directly viewable on GitHub (PNG renders in browser).

