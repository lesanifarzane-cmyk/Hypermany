# CALIB-BASELINE-20261227 — exact settings backup (owner request, 2026-12-27)

Full snapshot of production settings **before** the 2026-12-27 calibration
round. Captured from the live code at production
`555cb18b7c7301a48baea65fe2586a76fed6f52c` (nonce 70) — see `settings.json`
for every value (money management, leverage, entry split, emergency-exit
law, scorer/ignite thresholds, ALBROX plan scope).

## How to restore (if calibration worsens results)

Owner: just say the backup name — **CALIB-BASELINE-20261227** — and the
restore is:

1. **Code restore (exact):** redeploy production commit
   `555cb18b7c7301a48baea65fe2586a76fed6f52c` (it is tagged
   `deploy/production-555cb18…`). This brings back every pre-calibration
   behaviour byte-for-byte.
2. **Value restore (surgical):** copy the values from `settings.json` back
   into `smart_money/position_money.py`, `smart_money/vsm_albrox.py`,
   `smart_money/flow_engine.py`, `smart_money/volume_ignite.py` — only the
   constants named there changed.

## What the calibration round changed (nonce 71, staged)

- Entry: second entry point (e2, 60/40 two-zone) **removed** → single entry
  at the refined structural point; wide-stop plans (>10%) rejected per TF.
- Money: flat $100 @20× replaced by 24h-volume tiers ($20@10× / $40@12× /
  $50@15× / $70@20×) shrunk by a fixed **$10 risk budget** over the stop
  distance — risk per trade is capped whatever the coin.
- ALBROX quality: targets are now **trigger-TF only** (HTF zones/swings no
  longer enter the ladder); pivots/zones/trendlines render only from the
  trigger timeframe.
- Exits: new triple-confirmed 1m flow exit (book + executed trades +
  volume surge all against, in profit, pre-TP1) and a SCALP time-stop
  (6h without a TP hit or ≥0.5% progress → close).
- Spot unchanged: flat $100 margin, no leverage (owner law).

Baseline results context (owner-reported 2026-12-27): 19 registered
positions, 12 wins / 7 losses; the 5 sampled losers risked $52–$262 per
trade because margin was fixed while stop distances varied 2.6%–7.5% at
20× — the flaw the risk-budget sizing removes.
