# Failures & Blockers - 541db445
- FAIL: None in focused 40 tests
- BLOCKED: Full suite 41 collection errors (missing mplfinance, flask, ccxt) - environment not code
- BLOCKED: Live Spot/Perp chart capture - no market data API credentials/network
- BLOCKED: Telegram live send - intentionally not tested (mock only)
- NOT OBSERVED: Individual pattern families in wild - requires live market scan over time (not fabricated)
- Prior audit gaps FIXED in 541db445: classify_direction 0.12-0.22 gap now returns None (was DESCENDING), Railway --encrypt now fail-closed (was dead flag)
