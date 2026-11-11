# نتایج آزمون‌های مستقل — ورودی کنترل‌شده، نه Golden

پروب‌ها مستقیم توابع baseline را بدون تغییر محصول صدا می‌زنند؛ socket با `safety/sitecustomize.py` مسدود بود. FAIL یعنی نقض انتظار همین fixture/قرارداد، نه اثبات شکست همه مسیرهای runtime. دو مورد نیازمند تفسیر: `positive out-of-window anchor` نشان می‌دهد `edge_is_valid` اطلاعات window ندارد، نه اینکه ثابت شود کل pipeline هر anchor را می‌پذیرد؛ `frame anchor exclude outside` ممکن است sentinel عمدی برای viewport باشد نه ریشه قطعی رسم غلط. در `zero price` expected=True نماینده عدم fallback بود، اما API دوحالته نمی‌تواند «رد صریح» را نشان دهد؛ فقط نتیجه False=انتخاب مسیر non-log مشاهده است و assertion به تنهایی rejection را اندازه نمی‌گیرد. در `out-of-frame timestamp clamping` PASS به معنی درست بودن clamp نیست، فقط عملکرد فعلی ازپیش انتظاررفته است.

## probe_results.json

### log price roundtrip — PASS
- INPUT: `"ln/exp encoded as base10 renderer; p=0.00001"`
- EXPECTED: `1e-05`
- ACTUAL: `1e-05`
- FAILURE REASON: —

### line scaling invariance — PASS
- INPUT: `"same ln slope, p scaled 100x"`
- EXPECTED: `100.0`
- ACTUAL: `100.0`
- FAILURE REASON: —

### invalid finite slope gate — FAIL
- INPUT: `"edge with NaN slope and two anchors"`
- EXPECTED: `false`
- ACTUAL: `true`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### negative index anchor — PASS
- INPUT: `"edge with index -1 and 2"`
- EXPECTED: `false`
- ACTUAL: `false`
- FAILURE REASON: —

### positive out-of-window anchor — FAIL
- INPUT: `"anchors 2 and 200, data length 100; edge_is_valid lacks window input"`
- EXPECTED: `false`
- ACTUAL: `true`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### touch clustering — PASS
- INPUT: `"index 1,2,10 with dedup_bars=3"`
- EXPECTED: `2`
- ACTUAL: `2`
- FAILURE REASON: —

### adjacent-run touch clustering — FAIL
- INPUT: `"high touches consecutive bars 1..8, tolerance 0.28 ATR"`
- EXPECTED: `1`
- ACTUAL: `2`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### body normal below resistance — FAIL
- INPUT: `"linear resistance 10, candle body 8.8..9.1 under line"`
- EXPECTED: `0`
- ACTUAL: `1`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### wick touches resistance — FAIL
- INPUT: `"linear resistance 10, wick [8.8,10.1], body under"`
- EXPECTED: `1`
- ACTUAL: `0`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### log line body crossing uses correct coefficients — FAIL
- INPUT: `"base10 horizontal log line at 10, body under"`
- EXPECTED: `0`
- ACTUAL: `1`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### pivot confirmation prefix — PASS
- INPUT: `"i=2 high, right=2, only bars through i+1"`
- EXPECTED: `false`
- ACTUAL: `false`
- FAILURE REASON: —

### pivot confirmation after right bars — PASS
- INPUT: `"i=2 high, right=2, bars through i+2"`
- EXPECTED: `true`
- ACTUAL: `true`
- FAILURE REASON: —

### causal pivot timestamp — PASS
- INPUT: `"pivot at index 2 with right=2"`
- EXPECTED: `"2026-01-01T16:00:00"`
- ACTUAL: `"2026-01-01T16:00:00"`
- FAILURE REASON: —

### pair dict touch provenance — FAIL
- INPUT: `"serialized dictionary with 3 points per side"`
- EXPECTED: `3`
- ACTUAL: `0`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### rectangle classification dict anchors — FAIL
- INPUT: `"two horizontal lines each 3 anchor timestamps"`
- EXPECTED: `"RECTANGLE"`
- ACTUAL: `"CHANNEL_FLAT"`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### non-overlap — PASS
- INPUT: `"upper pts 5..20 lower 70..90"`
- EXPECTED: `false`
- ACTUAL: `false`
- FAILURE REASON: —

### out-of-frame timestamp clamping — PASS
- INPUT: `"one point 100 days before view"`
- EXPECTED: `0`
- ACTUAL: `0`
- FAILURE REASON: —

### frame anchor exclude outside — FAIL
- INPUT: `"pattern one off-frame and one at row10"`
- EXPECTED: `[10]`
- ACTUAL: `[0, 10]`
- FAILURE REASON: Observed result differs from stated contract/expectation.

### falling wedge — PASS
- INPUT: `"linear price upper 160-.3x lower 100-.1x"`
- EXPECTED: `"WEDGE_FALLING"`
- ACTUAL: `"WEDGE_FALLING"`
- FAILURE REASON: —

### ascending triangle — PASS
- INPUT: `"upper 130 lower 90+.2x"`
- EXPECTED: `"TRIANGLE_ASCENDING"`
- ACTUAL: `"TRIANGLE_ASCENDING"`
- FAILURE REASON: —

### symmetric triangle — PASS
- INPUT: `"upper 130-.1x lower 90+.1x"`
- EXPECTED: `"TRIANGLE_SYMMETRICAL"`
- ACTUAL: `"TRIANGLE_SYMMETRICAL"`
- FAILURE REASON: —

### ascending channel — PASS
- INPUT: `"parallel price edges upper100+.1x lower90+.1x"`
- EXPECTED: `"CHANNEL_ASCENDING"`
- ACTUAL: `"CHANNEL_ASCENDING"`
- FAILURE REASON: —

### divergence not wedge — PASS
- INPUT: `"upper100+.1x lower90-.1x"`
- EXPECTED: `true`
- ACTUAL: `true`
- FAILURE REASON: —

### pivot-only active detector — PASS
- INPUT: `"calling retired detector on synthetic tape"`
- EXPECTED: `[]`
- ACTUAL: `[]`
- FAILURE REASON: —

### flag pole absent — PASS
- INPUT: `"flat synthetic 100 bars, no impulse"`
- EXPECTED: `[]`
- ACTUAL: `[]`
- FAILURE REASON: —

### zero price must not fallback linear — FAIL
- INPUT: `"OHLC low includes zero"`
- EXPECTED: `true`
- ACTUAL: `false`
- FAILURE REASON: Observed result differs from stated contract/expectation.

## probe_extra_results.json

### log_ohlc input 0 — PASS
- INPUT: `"one OHLC bar"`
- EXPECTED: `"rejected"`
- ACTUAL: `"rejected"`
- FAILURE REASON: —

### log_ohlc input -1 — PASS
- INPUT: `"one OHLC bar"`
- EXPECTED: `"rejected"`
- ACTUAL: `"rejected"`
- FAILURE REASON: —

### log_ohlc input nan — PASS
- INPUT: `"one OHLC bar"`
- EXPECTED: `"rejected"`
- ACTUAL: `"rejected"`
- FAILURE REASON: —

### log_ohlc input inf — FAIL
- INPUT: `"one OHLC bar"`
- EXPECTED: `"rejected"`
- ACTUAL: `"accepted"`
- FAILURE REASON: Expected behavior differs from observed.

### window shifts with same fitted line — PASS
- INPUT: `"150 bars vs tail 120; adjusted intercepts"`
- EXPECTED: `"WEDGE_FALLING"`
- ACTUAL: `"WEDGE_FALLING"`
- FAILURE REASON: —

### window shift original — PASS
- INPUT: `"full 150 bars"`
- EXPECTED: `"WEDGE_FALLING"`
- ACTUAL: `"WEDGE_FALLING"`
- FAILURE REASON: —

### detector re-window empirical — OBSERVED
- INPUT: `"synthetic oscillating declining tape, n180 vs lookback120"`
- EXPECTED: `"inspect same structure/anchors"`
- ACTUAL: `{"full": [], "tail": []}`
- FAILURE REASON: Different analysis window is not a viewport-only change; no automatically equivalent result asserted.

## probe_patterns_results.json

### double top / spot — PASS
- INPUT: `"42 deterministic bars"`
- EXPECTED: `"DOUBLE_TOP"`
- ACTUAL: `["DOUBLE_TOP", "DOUBLE_BOTTOM"]`
- FAILURE REASON: —

### double top / common render — FAIL
- INPUT: `"42 deterministic bars"`
- EXPECTED: `"DOUBLE_TOP"`
- ACTUAL: `[]`
- FAILURE REASON: No matching candidate in this controlled example; not proof detector fails universally.

### double bottom / spot — PASS
- INPUT: `"48 deterministic bars"`
- EXPECTED: `"DOUBLE_BOTTOM"`
- ACTUAL: `["DOUBLE_BOTTOM", "DOUBLE_TOP"]`
- FAILURE REASON: —

### double bottom / common render — FAIL
- INPUT: `"48 deterministic bars"`
- EXPECTED: `"DOUBLE_BOTTOM"`
- ACTUAL: `[]`
- FAILURE REASON: No matching candidate in this controlled example; not proof detector fails universally.

### FLAG_BULL — FAIL
- INPUT: `"30 pole + 30 consolidation bars, atr=1"`
- EXPECTED: `"FLAG_BULL"`
- ACTUAL: `[]`
- FAILURE REASON: No matching candidate in this controlled example; not proof detector fails universally.

### PENNANT_BULL — FAIL
- INPUT: `"30 pole + 30 consolidation bars, atr=1"`
- EXPECTED: `"PENNANT_BULL"`
- ACTUAL: `["FLAG_BEAR"]`
- FAILURE REASON: No matching candidate in this controlled example; not proof detector fails universally.

### FLAG_BEAR — FAIL
- INPUT: `"30 pole + 30 consolidation bars, atr=1"`
- EXPECTED: `"FLAG_BEAR"`
- ACTUAL: `[]`
- FAILURE REASON: No matching candidate in this controlled example; not proof detector fails universally.

### PENNANT_BEAR — FAIL
- INPUT: `"30 pole + 30 consolidation bars, atr=1"`
- EXPECTED: `"PENNANT_BEAR"`
- ACTUAL: `["PENNANT_BULL"]`
- FAILURE REASON: No matching candidate in this controlled example; not proof detector fails universally.

## تست‌های موجود repository

`targeted_pytest.log`: با mock دو endpoint و socket block، اجرای گروهی با `--maxfail=1`: **61 passed, 1 failed, 505 warnings**؛ شکست `tests/test_r99q33_axis_tags.py::test_two_near_levels_do_not_stack_on_each_other` در `figs[-1]` به علت ذخیره‌نشدن Figure در آن فراخوانی. علت احتمالی cache/capture از بررسی سابق پشتیبانی می‌شود ولی در همین نوبت با آزمایش مستقل اثبات نشده. پس از شکست، بقیه موارد اجرا نشدند؛ ادعای full suite ممنوع. هیچ assertion یا فایل تست تغییر نکرد.
