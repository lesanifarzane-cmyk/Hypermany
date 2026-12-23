# 🧭 هندآف سشن ۲۰۲۶-۱۲-۲۲ (مهاجرت venue منحصربه‌فرد به اوربیت)

> هندآف الگوب شده جدید است (جدا از هندآف‌های ۲۰۲۶-۱۲-۱۹ و ۲۰۲۶-۱۲-۲۲ حجم تکمیل‌شده).
> فایل قوانین: **`docs/RULES_VIVA_HYPERMANY_FA.md`** (بخش ۶۳ افزوده شد).
> مالک: وحید لسانی — پروژه VIVA SIGNALS PRO / Hypermany.

---

## ۱. کاری که انجام شد — فقط اوربیت

### ۱.۱ حجم تکمیل‌شده (`smart_money/volume_ignite.py` + `runtime.py`)
- Lane **VSM حذف شد**؛ ticker/klines/deals فقط **SPOT** و **INNOV**.
- `_ourbit_spot_klines`: `sym[:-4] + "_USDT"` (مثل `EVAAUSDT` → `EVAA_USDT`)
  و `1m→Min1 … 2h/4h→Hour4`.
- قرارداد ذیل کار تنها اوربیت است؛ توضیحات مربوط به Gate/Bitget/Binance/Bybit
  به‌روز شد.

### ۱.۲ موتور جریان سفارشات فیوچرز (VSM / Flow) — حذف سیم‌کشی در ۲۰۲۶-۱۲-۲۲ و بازگشت ۲۰۲۶-۱۲-۲۳
> **۲۰۲۶-۱۲-۲۳ (اصلاح مالک):** VSM **حذف نشد** — `_maybe_start_futures_flow` دوباره
> سیم‌کشی شد. گارد برخورد چت → پیک یک‌باری kv-guarded → `FlowEngineWorker` با
> `fetch_ourbit_futures_metadata` + جهان خالص کریپتو (دامنه‌ taxonomy + خلوص اسپات).
> مسیر سیم‌کشی ۲۰۲۶-۱۲-۲۲ (`reason=owner_direction_ourbit_only` + dead-code) **لغو شد.**
- عمق سفارشات Ourbit futures وجود ندارد؛ دفتر صادقانه خالی و گیت‌های عمق رد می‌شوند.
- مسیر ۲۰۲۶-۱۲-۲۲: `_maybe_start_futures_flow` به stub کاهش یافت؛ import های FlowEngineWorker حذف شدند (لغو‌شده).

### ۱.۳ Spot Hunter (`smart_money/spot_hunter.py` + `data/ourbit_spot.py` + `runtime.py`)
- **Gate/Bitget/Binance Stage حذف شد**؛ حالا یک مرحله اوربیت: خلوص → اعتبار
  (`get_ourbit_spot_credibility`) → واچ‌لیست → `ob_pool` rank → top-24 →
  klines/deals/depth.
- `score_binance_candidate` کامل حذف شد؛ `score_ourbit_candidate` تنها مسیر امتیازدهی است
  (ترجیح: EXPLOSIVE > progressive COMPRESSION (BOTTOM_ACCUM v2) > single-spike > SURGE).
- `get_ourbit_spot_credibility()`: shape
  `{BASE: {rank:0, market_cap:0.0, volume_24h, name, tags, trading_status:"TRADING", source:"ourbit"}}`؛
  ttl 21600؛ کلید کش `ourbit_spot_credibility`.
- تابع‌های حذف‌شده در `data/ourbit_spot.py`:
  `get_binance_spot_24h_tickers`، `get_binance_spot_rolling_tickers`،
  `get_binance_spot_klines`، `get_binance_spot_product_meta`،
  `get_credible_spot_metadata`، `get_gate_spot_tickers/klines/deals/depth`،
  `get_bitget_spot_tickers/klines/deals/depth`.
  (`get_mexc_spot_base_set`/`get_binance_spot_base_set`/`BINANCE_DATA_BASE` برای
  **انحصاری** نوآوری حفظ شدند.)

### ۱.۴ قیمت لایو کارت (`smart_money/card_text.py`)
- Step 1: Ourbit Futures (`get_ourbit_tickers`). Step 2: **Ourbit Spot**
  (`get_ourbit_spot_symbols`، تطابق نماد با variants). Bybit fallback حذف شد.

### ۱.۵ رفع regression: انباشت تدریجی پیوسته (v2)
- حذف stage Binance، منطق «انباشت تدریجی پیوسته» (v2) را هم حذف کرد. این سشن آن را
  **مجدداً و روی pipelineِ اوربیت re-wired** می‌کند:
  - ۳ کندل سبز متوالی (close ≥ open) با حجم ≥ base_vol × 1.3 داخل بازهٔ فشرده
    (`max high − min low ≤ 12%`)؛
  - flag `progressive` و `squeeze` (سقف‌های نزولی: آخرین سقف کمتر از سقف قبل)؛
  - `persistent` ≥ ۳ با دو bonus.
- منبع: config (`accum_progressive_bars/buy_share/vol_ratio/compression_range_pct`) و
  تست `test_bottom_accum_v2_progressive_compression_squeeze`.
- **هشدار شفاف:** پیاده‌سازی دقیق v2 پیش از مهاجرت در گیت حذفِ فایل از دست رفت
  (این فایل‌ها در git untracked بودند — هیچ مسیر Git برای بازگردانی ندارند).
  این بازسازی بر اساس قرارداد تست و نام‌های config صورت گرفته، نه بر اساس کد اصلی؛
  مالک باید با الگوی واقعی مطابقت دهد.

## ۲. تصمیم‌ها (قوانین)

- `docs/RULES_VIVA_HYPERMANY_FA.md` §۶۳ افزوده شد: venue **اوربیت-فقط** — اسپات،
  فیوچرز، کارت قیمت لایو، VSM/flow و حجم تکمیل‌شده. هیچ جایگزین خارجی زنده نیست
  (نه «Fallback»).
- VSM در `flow_engine.py` به‌عنوان dead-code باقی ماند؛ هر صدازنی ازruntime کلاً خارج شد.

## ۳. وضعیت تست‌ها (سبز)

- `tests/test_phase2_spot_hunter.py`: **45 passed** (بازنویسی به شکل اوربیت-فقط).
- `tests/test_volume_ignite.py`: **23 passed** (تست Gate/Bitget حذف؛ lane VSM → SPOT).
- `tests/test_live_price_render_contract.py`: **9 passed** (Bybit → Ourbit Spot).
- `tests/test_futures_flow_engine.py` (11) + `test_golden_signal_and_dedup.py` + `test_smart_money_radar.py` + `test_position_money_20261222.py` (13) + `test_vsm_albrox_handoff.py` + `test_phase3_ourbit_innovation.py` + `test_volume_ignite.py` (29): سبز.
- تست‌های تست‌شده و مشهور به flaky/git-state (دست نگرفته): `test_r99q33_axis_tags` (flaky، network retry)، `test_spot_preparallel_restore_20261206.py` و `test_spot_restore_allowlist_*.py`.

## ۴. پس از استقرار باید انجام شود

- هندآف `docs/SESSION_HANDOFF_20261222_OURBIT_ONLY_FA.md` (این فایل) و
  WORKLOG.md به‌روز می‌شوند هنوز **پوش نشده‌اند**؛ PR روی شاخهٔ
  `arena/8a0420c2-hypermany` ایجاد شود، merge/deploy با grant جدا انجام می‌شود.
- بخش باز شناسایی‌شده: `VSM/flow` در runtime هنوز `/health` counterهای
  `futures_flow_*` را نادیده می‌گیرد (stub فقط لاگ می‌زند).
