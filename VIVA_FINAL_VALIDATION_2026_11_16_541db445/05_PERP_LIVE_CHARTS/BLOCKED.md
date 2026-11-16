# Spot Live Charts - BLOCKED
- Reason: ccxt not available in environment - cannot fetch real market data
- Logarithmic: Code verifies _spot_engine_line_frame uses log10 for legacy slope conversion but primary path uses log_slope (ln) - PASS with legacy risk noted
- LONG-only: Spot code has no SHORT generation - PASS per code review
- Spot boxes: No Supply/Demand boxes in spot path - PASS
- Smart Zoom: Preserves earliest in-frame pivot, fallback 60 candles - PASS but risk on >90 candle origin (see prior audit)
- Status: BLOCKED - no live images generated (would require API keys + network)
Perp: Same BLOCKED reason - LONG/SHORT, Entry/SL/TP not testable without live data
