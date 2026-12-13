# Hypermany — mission register

Project name: **Hypermany** (Latin). The repository name changes to Hypermany only
after the Railway backup is complete and the current Railway service is shut down.

## Part 1 — Full deploy of the new project (current mission)

1. Setup deep scan is OFF now. Code default is OFF (`SETUP_DEEP_SCAN_ENABLED`, default `0`).
2. Spot deep scan stays OFF (`SPOT_ENGINE_ENABLED=0`, off since the previous night). Keep it off.
3. Push and deploy the project after tests pass.
4. After deploy, run consumption control. No wasted resources.
5. Radar Telegram sends stay paused (kill switch `SMART_MONEY_PUBLICATION_PAUSED`).
6. Do not roll back or break the Railway optimisation (`4e3d9e6`).
7. Symbol scope: Ourbit only, crypto only, gold/silver/oil only if the tokenised version is listed on Ourbit. Stocks, ETFs and indices are excluded. Bybit is not used by Radar code.
8. Spot names not on Ourbit use Hyperliquid spot candles.
9. Radar per-wallet tracking every 15 minutes (replacement for the broad deep scan) is the next build item. The broad scan is not re-enabled.

## Part 2 — Migration (after Part 1 is complete, on the owner's order)

10. Update the backup from last night's Railway backup where needed.
11. Migrate to the new Railway account tomorrow, on the owner's order only.
12. Before the repo rename: full backup complete, current Railway service shut down, all access from the current Railway account secured. After that, no deploy may happen until migration is done.
13. New Railway account: keep the token stored, do not use it, and leave the new account empty until migration.
14. New Railway account: no online production, no web app, no background consumption. Deep scans for setups and spot must not run. Telegram sends off. No unnecessary queries and no unnecessary writes to Supabase.

## Standing constraints

- Consumption is the top priority. Supabase data transfer on 2026-12-13 reached about 20 GB, which is not justified. The new method is being tested on Hyperliquid positions.
- Setup and spot signals keep the existing 15/15 cadence in code, but the setup deep scan is OFF by owner order.
- Publication stays fail-closed until the gate passes.
