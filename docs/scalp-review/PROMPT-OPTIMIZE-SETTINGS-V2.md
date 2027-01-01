# پرامت آماده برای بهینه‌سازی درست (نسخهٔ ۲) — موتور اسکالپ

متن زیر را کامل کپی کن و به چت کدنویس بده. خودبسنده است: آدرس داده، کل کد، ایرادهای
بهینه‌سازی قبلی، دستور کار و معیارهای پذیرش در آن هست.

---

## نقش و مأموریت

تو یک مهندس کمّی هستی که روی موتور اسکالپ `scalp_ema_colour` کار می‌کند (ریپو:
`enigmafarsco-lang/trade-mcp`). مأموریت این مرحله **دو هدف هم‌زمان** است:

1. **ضرر شناور** («زیانِ بازِ بسته‌نشده») کم و کنترل‌شده شود؛
2. **خودِ موتور — بدون «زوج دم» (`tail_pair`) — سودآور و بهینه باشد.**

هیچ عدد، هیچ ادعای سودی و هیچ «بهبود»ی را از بستهٔ قبلی قبول نکن. خودت از صفر
اندازه‌گیری کن و برای هر عدد، خطِ کد و فایلِ خروجی را نشان بده.

## داده — آدرس دقیق

دادهٔ تیک واقعی XAUUSD سال ۲۰۲۶ (Dukascopy، اسپرد واقعی، UTC):

```
git clone --filter=blob:none --no-checkout https://github.com/Touhid-HZ/xauusd-tick-data-2026.git
cd xauusd-tick-data-2026
git sparse-checkout init --no-cone
git sparse-checkout set '/data/tick/'
git checkout
```

فایل‌ها: `data/tick/XAUUSD_2026_wNN.csv.gz` (هفتگی)، ستون‌ها:
`timestamp,ask,bid,ask_volume,bid_volume` — زمان UTC.

تبدیل به «تیک ثانیه‌ای» (فقط آخرین quote هر ثانیه، باینری سریع):

```
python3 scripts/prepare_month_ticks.py --data <path>/data/tick --out data/months
```

مرزهای هفت ماه شمسی ۱۴۰۵ که اسکریپت می‌سازد (UTC):

| ماه | از | تا | نقش |
|---|---|---|---|
| خرداد | 2026-05-22 | 2026-06-22 | IS |
| تیر | 2026-06-22 | 2026-07-23 | IS |
| مرداد | 2026-07-23 | 2026-08-23 | IS |
| شهریور | 2026-08-23 | 2026-09-23 | IS |
| مهر | 2026-09-23 | 2026-10-23 | OOS |
| آبان | 2026-10-23 | 2026-11-22 | OOS |
| آذر | 2026-11-22 | 2026-12-22 | OOS |

## کد موتور — فایل‌ها و خطوط مهم

- `src/trade_mcp/scalp_motor.py` (نسخهٔ R50، ~۲۰۸۱ خط):
  - `ScalpOpts` + `parse_opts` (خط ~1503): همهٔ پارامترها و بازه‌های مجاز.
  - `build_bars` (خط ~192): تیک ثانیه‌ای ⇒ کندل ۱۲۰ ثانیه‌ای.
  - `run_scalp` (خط ~700–۱۱۰۰): منطق ورود («فاصله/پولبک خطوط EMA»، فیلترهای MA1/H1)،
    سیگنال، و حلقهٔ شبیه‌سازی معامله.
  - `_simulate` (خط ~1150): ورود/خروج؛ حد ضرر `sl_atr`, هدف `rr`, `exit_modes`,
    `fstop_r/fstop_usd`, `max_hold_min`, `brake_sec`, `tp_ladder_step`, اسپرد.
  - `tail_pair` (خط ~1659): «زوج دم» — در هر تقاطع EMA، اگر آخرین معاملهٔ موتور در
    ضرر بود، یک معاملهٔ عکس با لات = لات آن + `lot_add` باز می‌کند. **بدون حد ضرر و
    بدون حد سود**؛ فقط در تقاطع بعدی، اگر مجموع دو لگ مثبت بود، بسته می‌شود.
  - `merge_tail_pairs` (خط ~1765): لگ‌های زوج را داخل فهرست معاملات می‌ریزد، اما
    زوج‌های `reason="open_end"` (بازمانده تا پایان داده) را **کاملاً کنار می‌گذارد**.
  - `run_payload` (خط ~1840): خروجی کامل + `summary` + `tail_pair` + `basket`.
- `scripts/opt_scalp_settings.py`: اسکریپت بهینه‌سازی مرحله‌ای (baseline/sweep/pick/
  eliminate/descend/final/walkforward/verify).
- `scripts/prepare_month_ticks.py`: تبدیل دادهٔ خام به `.tickbin`.
- `docs/SCALP-ENGINE-FA.md`: توضیح کامل موتور و تاریخ نسخه‌ها.

### کلیدهای ستینگ (پارامترهای اسکالپ)

مجموعهٔ کامل کلیدها که در `payload` می‌آید:

```
seconds, ema_fast, ema_slow, touch_mode, pullbacks_needed, tangle_atr, tangle_lookback,
min_gap_atr, cross_lookback, widen_bars, widen_atr, retreat_frac, entry_mode, widen_abs,
gap_abs, gap_atr, min_gap_abs, one_per_leg, gap_avg_bars, gap_rising, clear_bars,
require_pullback, gap_above_avg, max_dist_abs, max_dist_atr, ma1_filter, ma1_n,
ma1_slope_bars, h1_filter, h1_mode, h1_ema, h1_slope_bars, fstop_r, fstop_usd,
lot, usd_per_price_unit, contract_size, brake_sec, brake_min_bars, max_hold_min,
fri_flat_hour, tp_usd, tp_ladder_step, tp_ladder_avg_bars, tick_exits, tp_net_usd,
tp_move_usd, commission_usd, reentry_lock, reentry_wait_bars, colour_min_atr,
tick_ma1_n, tick_g1_n, tick_g1_avg_n, tick_ma2_n, tick_g2_n, tick_g2_avg_n,
sl_atr, sl_abs, rr, exit_mode, exit_modes, spread_mode, flat_spread, block_rollover,
tail_pair{on, lot_add}, grad_n, grad_avg_n, grad_sum_n, basket{on}
```

## ایرادهایی که بهینه‌سازی قبلی داشت (باید اصلاح شوند)

1. **معیار سود، زیان شناور را صفر می‌بیند.** `merge_tail_pairs` زوج‌های
   `open_end` را از جمع حذف می‌کند؛ `net_usd` و `max_drawdown` هر دو آن را
   نمی‌بینند. روی ۷ ماه پیوسته، ۲۴ زوج باز با **−۱۴۷٬۹۶۲.۶۷$** شناور رها
   می‌شوند در حالی که `net_usd` عدد `+128,567.21$` را نشان می‌دهد. جمع واقعی
   `−19,395.46$` است (خط پایه: `−18,032.74$`).
2. **کل سود از زوج‌دم است، نه موتور.** با `tail_pair.on=false` ستینگ «بهینه»
   می‌دهد **−5,776.37$** (PF 0.707) و خط پایه **−1,141.56$** (PF 0.904).
3. **معیار بهینه‌سازی همان `net_usd` الکی بود**، پس بهینه‌ساز دقیقاً به‌سوی
   پارامترهایی رفت که زوج باز بیشتری جا بگذارند (`rr=0.1`، `sl_atr=6`،
   `lot_add=0.15`) — یعنی سوراخ حسابداری را «بهینه» کرد.
4. **`r` لگ اصل در `merge_tail_pairs` بازنویسی نمی‌شود** ⇒ `avg_r` منفی
   (`−0.0146`) در حالی که مجموع دلاری مثبت است.
5. **`walkforward` با خط پایهٔ همان ماه مقایسه می‌کند**، نه با ستینگ نهایی؛ پس
   نمی‌گوید ستینگ نهایی روی ماه بعد بهتر است یا نه.
6. **`worst` در گزارش‌ها = منفیِ MDD است، نه بدترین معامله** (`opt_scalp_settings`
   خط ~۵۹۰).
7. **`fstop_r` (حد ضرر شناور) عملاً بی‌اثر است.** در `_simulate` اگر
   `fstop_dist > risk` باشد، `fs` دورتر از `sl` می‌افتد و چون شرط `sl` اول بررسی
   می‌شود `fs` هرگز فعال نمی‌شود. `fstop_r` باید به `risk` کلیپ شود.
8. **`max_drawdown` در `aggregate` جمع افت ماه‌هاست**، نه بیشینهٔ آن.
9. **`commission_usd=0`** در حالی که با ستینگ «بهینه» حجم معاملات ۳٫۰۹ برابر است؛
   هزینه ۳٫۰۹ برابر شد ولی در معیار دیده نشد.
10. **زوج‌دم هیچ حد ضرری ندارد** و ریسکش نامتقارن است: میانگین سود زوج بسته‌شده
    ~۲۰$ در برابر میانگین زیان زوج باز ~۶٬۱۰۰$؛ در اوج ۳۱ زوج هم‌زمان = ۵٫۸۹ لات.
    با کف‌گذاشتن (`cap_usd=20$`) سودِ ادعایی کاملاً ناپدید می‌شود
    (`+12,444` محقق‌شده ⇒ `−3,381`).

## چه باید بکنی

### گام ۰: پچ صادق‌سازی معیار (قبل از هر جست‌وجو)

- `scripts/opt_scalp_settings.py::run_month`:
  - `net_usd = net_points*ppu + tail_pairs_open_usd_not_counted`
    (= سود واقعی)، و عدد قدیمی را در `net_realized_usd` نگه دار.
  - `floating_usd = tail_pairs_open_usd_not_counted` را اضافه کن.
  - `worst` را از `min(t['points'])*ppu` بخوان، نه از `max_drawdown`.
  - `max_drawdown` را از منحنی سرمایهٔ «شامل شناور» حساب کن.
- `aggregate`: `max_drawdown = max(per_month)` نه `sum`.
- `_simulate`: `if fstop_dist > risk: fstop_dist = risk`.
- تست رگرسیون برای هر سه.

### گام ۱: خط پایهٔ صادقانه

- `baseline` را با ستینگ فعلی کاربر (`tail_pair.lot_add=0.1`؟ خیر: ستینگ
  `settings-optimized-2026-12-31.json` داخل زیپ) روی ۴ ماه IS و ۳ ماه OOS بگیر؛
  «سود واقعی» و `floating_usd` و «تعداد زوج باز» را ثبت کن.

### گام ۲: بهینه‌سازی **موتور تنها** (`tail_pair.on=false`)

- جست‌وجوی خانواده‌به‌خانواده روی IS (۴ ماه):
  - **خروج**: `exit_modes`، `sl_atr`، `rr`، `fstop_r`، `max_hold_min`،
    `tp_ladder_step`، `fri_flat_hour`. (توجه: `fstop_r` تا وقتی به `risk`
    کلیپ نشود بی‌اثر است.)
  - **ورود**: `gap_abs, gap_atr, min_gap_abs, gap_avg_bars, gap_above_avg,
    gap_rising, clear_bars, cross_lookback, tangle_atr, tangle_lookback,
    require_pullback, pullbacks_needed, max_dist_abs, entry_mode, one_per_leg`.
  - **فیلترها**: `ma1_filter, ma1_n, ma1_slope_bars, h1_filter, h1_mode,
    h1_ema, h1_slope_bars`.
  - **تایم‌فریم/هندسه**: `seconds, ema_fast, ema_slow, colour_min_atr`.
  - **هزینه**: `spread_mode=measured` (ثابت)، ولی `commission_usd` را در سناریوی
    جدا ۰/۳/۵ دلار به ازای هر لات تست کن و حاشیهٔ سود را گزارش کن.
- معیار: **`net_usd` صادقانه > 0** با قیدهای زیر. هر کاندید باید:
  1. `days ≥ 80%` خط پایه (≥ ۱۲۰ روز از ۱۵۰ در ۷ ماه، ≥ ۶۸ روز در ۴ ماه IS)؛
  2. `trades ≥ 80%` خط پایه؛
  3. `PF ≥ PF_خط‌پایه`؛
  4. هیچ ماه منفی نباشد؛
  5. `max_drawdown` هر ماه ≤ ۱٫۵× خط پایه.
- جست‌وجوی تصادفی/شبکه‌ای **حداقل ۱۵۰ کاندید** روی IS، و **هیچ نگاهی به OOS تا
  پایان جست‌وجو**.

### گام ۳: اعتبارسنجی بیرون‌نمونه

- ستینگ برنده را روی ۳ ماه OOS (**مهر، آبان، آذر**) اجرا کن؛ شرط:
  `net_usd(OOS) ≥ 105%` خط پایهٔ OOS و **مثبتِ مطلق**.
- **walk-forward درست**: ۶ گام «آموزش روی ماه M ⇒ آزمون روی M+1» ولی این بار
  **ستینگ نهایی ثابت** را روی ماه M+1 بسنج (نه «بهترینِ روی ماه قبل» را) و
  نتیجه را با خط پایهٔ همان ماه مقایسه کن. ≥۴ از ۶ گام باید بهتر باشد.
- ثبات: تغییر هر پارامتر به ±۱۰٪ نباید سود را منفی کند (حساسیت‌سنجی).

### گام ۴: هدف دوم — «ضرر شناور کم»

اگر خواستی زوج‌دم بمانَد (اختیاری، ولی توصیه نمی‌شود):
- حداقل یکی از این دو را اضافه کن:
  (الف) **حد ضرر شناور روی زوج**: اگر `sum(usd legs) <= -cap_usd` یا
      `<= -cap_R * risk_usd`، زوج در همان تقاطع با ضرر بسته شود و **به جمع
      بیاید**؛
  (ب) **بستن اجباری در پایان روز/ماه**: زوج‌های باز با قیمت آخرین کندل بسته و
      سود/زیانشان در همان روز ثبت شود؛ `open_end` نباید از جمع حذف شود.
- معیار: «شناور پایان بازه» (|sum usd_open|) ≤ ۵٪ سود واقعی همان بازه، و
  `open_end ≤ 2` در هر ماه. با کف ۲۰ دلاری، سودِ ادعایی زوج‌دم از بین می‌رود؛
  اگر بعد از کف هنوز سود مثبت بود، آن گاه زوج‌دم را نگه دار، وگرنه خاموش.

### گام ۵: خروجی‌ها

- `reports/scalp-opt2/baseline.json`, `sweep.json`, `final.json` (شامل
  `net_usd` صادقانه, `net_realized_usd`, `floating_usd`, `per_month`),
  `walkforward.json`, `sensitivity.json`, `settings-optimized.json`.
- جدول ماه‌به‌ماه خرداد→آذر با ستون‌های: معامله، برد/باخت، نرخ برد٪، سود ناخالص،
  ضرر ناخالص، خالص$، PF، میانگین R، MDD (شامل شناور)، بهترین/بدترین، روزهای
  معاملاتی، زوج‌های باز و شناور پایان.
- یک فایل `VERDICT.md` که هر عدد را به کد/فایل خروجی ارجاع دهد.

## چیزهایی که مطلقاً ممنوع است

- هر تغییری در `scalp_motor.py` غیر از پچ‌های بند ۰ (به‌ویژه هر «فیلتر جدید» یا
  «قاعدهٔ خروج جدید» که داده را دیده باشد).
- استفاده از OOS برای انتخاب پارامتر.
- گزارش عددی که `tail_pairs_open_usd_not_counted` را شامل نشود.
- گفتن «سود +۱۵۰٪» بدون ذکر «شناورِ حذف‌شده».
