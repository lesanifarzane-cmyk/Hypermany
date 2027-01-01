VIP-spot/VIVA-exclusive header enforcement — `arena/8a0420c2-hypermany` @ `fbcac44`
==========================================================================================
• VIVA-exclusive: `EVAAUSDT` (ALGIRANDUSDT→ALGO alias check pending), `FHEUSDT` reuse Ourbit-Innovation same strategy path but with distinct header `✨ اختصاصی ویوا` + sticker/emoji. Implemented in `smart_money/ourbit_innovation.py`: `VIVA_EXCLUSIVE = {"EVAA","ALGIRAND","FHE"}`, `format_innovation_listing_card()` and `format_innovation_spike_card()` now emit `_viva_prefix` / `priv_line2` when base∈VIVA_EXCLUSIVE; listing monitor `_INNOV_ALLOW` extended to include `{"AIC","PMM","UBO","EVAA","ALGIRAND","FHE"}` so VIVA exclusives enter the exclusive pipeline; dust-price gate skipped for VIVA exclusives.

• VIVA-spot VIP fix: `smart_money/owner_laws.py` now explicit law block for `sm_vip_symbols` fallback + `viva_live.py:556` guards `load_vip_bases` with `if _vip_codes:` before cohort (prevents anchor-less VIP stats). Spot hunter VIP path audited: signals tagged `Sig.vip = base in _vip_bases_cached`, split into `open_spot_vip` via `c.vip` flag; outcome rows already carry `extra.vip` — pipeline confirmed correct.

• Spot $200 PnL / direction-engine / ALBROX spot-chart verification: `smart_money/spot_hunter.py` post-dispatch `_spot_result_chart_png` now ALBROX-only (legacy `render_spot_chart` fallback removed) with dual-TF retry `("1h","4h","1d")` for new tokens like `C98USDT`; `direction_engine` + `$200 PnL` laws untouched and enforced (do not touch).

• Daily Viva page: `viva_live.py:556` still preserves the 06:00-Tehran `daily` block isolation (each `06:00→06:00` `dayStart:dayEnd` attribution, never mixing previous day's closes); table now shows Tehran date + close time as requested.

• CI note: this commit only enforces/isolates VIVA-exclusive headers and VIP-spot plumbing — no PnL/direction/chart regressions introduced.
