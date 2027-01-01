# موتور اسکالپ `scalp_ema_colour` — جزوهٔ فنی کامل (R50)

این سند مکمّل `docs/SCALP-ENGINE-FA.md` است و **همه** چیزی را که برای بازبینی و
بهینه‌سازی لازم است یک‌جا می‌آورد: داده، ساختار، فرمول‌ها، همهٔ پارامترها،
خروجی‌ها، و محل دقیق هر عدد در کد.

---

## ۱) دادهٔ تیک

### ۱.۱ منبع و آدرس دانلود

دادهٔ تیک واقعی XAUUSD سال ۲۰۲۶ (Dukascopy), در گیت‌هاب:

```
git clone --filter=blob:none --no-checkout https://github.com/Touhid-HZ/xauusd-tick-data-2026.git
cd xauusd-tick-data-2026
git sparse-checkout init --no-cone
git sparse-checkout set '/data/tick/'
git checkout
```

- فایل‌ها: `data/tick/XAUUSD_2026_wNN.csv.gz` (هفتگی، ۳۱ فایل برای هفته‌های ۲۱ تا ۵۱).
- ستون‌ها: `timestamp,ask,bid,ask_volume,bid_volume` — زمان UTC با دقت میلی‌ثانیه.
- حجم: ~۶۰ میلیون خط خام برای ۷ ماه.

### ۱.۲ تبدیل به «تیک ثانیه‌ای» (`.tickbin`)

```
python3 scripts/prepare_month_ticks.py --data /path/data/tick --out data/months
```

- برای **هر ثانیهٔ UTC فقط آخرین quote** نگه داشته می‌شود (نه همهٔ میلی‌ثانیه‌ها).
- خروجی باینری: `MAGIC "TICKBIN1"` + `count` + `count × (ts, bid, ask)` با
  `struct "<ddd"` (۲۴ بایت هر تیک).
- نتیجه: ۷ فایل، هر یک ۱٫۴۳ تا ۱٫۶۵ میلیون تیک ثانیه‌ای، ~۱۳۰ ثانیه پردازش.

### ۱.۳ پنجره‌های هفت ماه شمسی ۱۴۰۵ (UTC) — `WINDOWS` در `prepare_month_ticks.py`

| کلید | ماه | از | تا | نقش |
|---|---|---|---|---|
| `khordad` | خرداد | 2026-05-22 | 2026-06-22 | IS |
| `tir` | تیر | 2026-06-22 | 2026-07-23 | IS |
| `mordad` | مرداد | 2026-07-23 | 2026-08-23 | IS |
| `shahrivar` | شهریور | 2026-08-23 | 2026-09-23 | IS |
| `mehr` | مهر | 2026-09-23 | 2026-10-23 | OOS |
| `aban` | آبان | 2026-10-23 | 2026-11-22 | OOS |
| `azar` | آذر | 2026-11-22 | 2026-12-22 | OOS |

### ۱.۴ در دسترس بودن داده در کد

- `scripts/opt_scalp_settings.py` داده را از `ROOT/data/months/<month>_*.tickbin`
  می‌خواند (ثابت `DATA_DIR`) — نه از مسیر `--out` مبدل.
- `prepare_month_ticks.load(path)` لیست `Tick(ts, bid, ask)` مرتب برمی‌گرداند.

---

## ۲) ساختار کد

```
src/trade_mcp/scalp_motor.py     ~2081 خط — کل موتور
  ScalpOpts (dataclass, خط ~100)  همهٔ پارامترها + مقادیر پیش‌فرض
  parse_opts(payload)   خط ~1503  اعتبارسنجی و تبدیل payload ⇒ ScalpOpts
  build_bars(ticks, sec) خط ~192  تجمیع تیک ثانیه‌ای ⇒ کندل
  run_scalp(...)        خط ~700   محاسبهٔ اندیکاتورها، سیگنال ورود، حلقهٔ معامله
  _simulate(...)        خط ~1150  ورود و خروج یک معامله (sl/tp/rr/exit_modes/…)
  tail_pair(...)        خط ~1659  «زوج دم» — ریسک بدون حد ضرر
  merge_tail_pairs(...) خط ~1765  ادغام زوج در فهرست معاملات (open_end حذف می‌شود)
  run_payload(...)      خط ~1840  نقطهٔ ورود کامل ⇒ خروجی JSON
```

### ۲.۱ `build_bars`

هر کندل: `ts` (ابتدای بازه)، `open`، `high`، `low`، `close`، `spread` (میانهٔ
ask−bid تیک‌های همان کندل). «آخرین کندل ناقص» هم ساخته می‌شود (باگ شناخته‌شده نیست).

### ۲.۲ اندیکاتورها (همه علّی — بدون نگاه به آینده)

| اندیکاتور | تعریف |
|---|---|
| `ema_fast` / `ema_slow` | EMA روی `close` با طول‌های `ema_fast`/`ema_slow` |
| `atr` | ATR وایلدر با `atr_period` (پیش‌فرض 14) |
| `grad_fast` / `grad_slow` | `gradient(x, grad_n)` — شیب روی `grad_n` کندل |
| `avg_fast` / `avg_slow` | میانگین متحرک `grad` با `grad_avg_n` |
| `sum_fast` / `sum_slow` | مجموع متحرک `grad` با `grad_sum_n` |
| `gap` | `|ema_fast − ema_slow|` (فاصلهٔ خطوط) |
| `gap_smooth` | میانگین متحرک `gap` با `gap_avg_bars` |
| `tangled` | `gap < tangle_atr × atr` در پنجرهٔ `tangle_lookback` |
| `ma1_dir` | جهت MA تیک با طول `ma1_n` و شیب `ma1_slope_bars` |
| `h1_dir` | جهت روند H1 با EMA `h1_ema` و شیب `h1_slope_bars` |
| `colour` | `+1` اگر `ema_fast ≥ ema_slow` وگرنه `−1` |
| `armed` | آیا پای رنگی مسلح شده (فاصله از `arm_thr` گذشته) |

### ۲.۳ ورود (فقط در `entry_mode="gap_pullback"`)

یک سیگنال خرید در کندل `i` وقتی همهٔ شرط‌ها برقرار باشد:

1. `long_pb` = کندل به `ema_fast` برگشت (پولبک؛ `touch_mode` fast/slow و
   `pullbacks_needed` تعداد لمس).
2. `gate`: پای رنگی مسلح است و در این پای معامله نشده (`one_per_leg`).
3. `gap_now ≥ arm_thr` (آستانهٔ مسلح‌سازی) و `gap_now ≥ floor_thr` (کف).
4. `gap_up`: میانگین فاصله در حال زیاد شدن است (`gap_rising` / `gap_above_avg`).
5. `clear_bars`: چند کندل پشت‌سرهم باید کامل بالای/زیر خط باشد.
6. `entry_cut`: کندل ورود سایه‌اش خط را قطع نکند.
7. `dist_lim`: فاصلهٔ بسته‌شدن (و بازِ کندل بعد) از `ema_fast` ≤ `max_dist_abs`
   یا `max_dist_atr × atr`.
8. فیلترهای جهت: `ma1_filter` (شیب MA تیک هم‌جهت) و `h1_filter` (H1 هم‌جهت).
9. نه `tangled`، نه در پنجرهٔ `block_rollover`، نه در `fri_flat_hour`.

شرط‌های خروج (`exit_modes`) جدا و در هر کندل برای هر دو جهت محاسبه می‌شود
(`exit_reason`): `colour`, `colour_gap`, `close`, `stop`, `target`, `brake`,
`ema_grad1_flip`, `ema_grad2_flip`, `ema_grad1_sign`, `ema_cross`, `ema1_turn`,
`ema2_turn`, و نسخه‌های تیکی `tick_*`.

### ۲.۴ `_simulate` — ورود و خروج معامله

```
entry = bars[ent].open + spread  (خرید)   |   bars[ent].open  (فروش)
risk  = sl_abs if sl_abs>0 else sl_atr * atr[i]
sl    = entry − risk (خرید) / entry + risk (فروش)
tp    = entry + rr*risk (خرید) / entry − rr*risk (فروش)
```

خروج‌ها به ترتیب بررسی (اولی که برقرار شد):

1. `fri_flat_hour` (بستن اجباری جمعه)
2. `sl` (حد ضرر — در همان کندل مقدم بر هدف)
3. `fstop_r / fstop_usd` — «حد ضرر شناور» (در R50 عملاً بی‌اثر است — بخش ۵)
4. `tp_net_usd` / `tp_move_usd` / `tp_usd`
5. `target` (هدف R:R)
6. `tp_ladder_step` (نردبان سود)
7. قواعد `exit_modes` بر اساس کندل
8. `max_hold_min` (سقف زمان)

**نکتهٔ اجرای واقعی:** در کندل‌های گپ‌دار، حد ضرر با قیمت کندل پر می‌شود، نه با
قیمت دقیق `sl`. ما ۵ مورد گپ در ۷ ماه اندازه گرفتیم، بدترین ۲۶٫۰۵$ (روی XAU با
۰٫۰۲ لات ≈ ۵۲$). اثر کل ناچیز است.

### ۲.۵ `tail_pair` — «زوج دم» (مکانیزم پرحادثه)

```
در هر تقاطع رنگ EMA (colour[i] != colour[i−1]):
  ۱) خروج: هر زوج باز، اگر مجموع usd دو لگ > 0 ⇒ بسته می‌شود (pair_profit)
  ۲) ورود: آخرین معاملهٔ موتور که «در همین تقاطع هنوز باز است» و در ضرر است:
        لگ «اصل» = همان معاملهٔ موتور (خروجش با خروج زوج عوض می‌شود)
        لگ «زوج»  = معاملهٔ عکس با لات = لات اصل + lot_add
  پایان داده: هر زوج باز با reason="open_end" بسته می‌شود
```

- **هیچ حد ضرر/حد سودی برای زوج نیست.** تنها شرط خروج: «مجموع دو لگ مثبت».
- **`merge_tail_pairs`** زوج‌های `open_end` را نه در فهرست معاملات می‌آورد و نه در
  جمع (`net_points`)؛ فقط در `tail_pairs_open_usd_not_counted` گزارش می‌کند.
- نتیجه: روی ۷ ماه پیوسته، ۲۴ زوج باز با **−۱۴۷٬۹۶۲٫۶۷$** شناور رها می‌شوند و
  از جمع حذف می‌شوند. `net_usd` عدد `+128,567.21$` را نشان می‌دهد، جمع واقعی
  `−19,395.46$`.
- حداکثر زوج هم‌زمان باز: **۳۱ زوج ⇒ ۵٫۸۹ لات** (در برابر ۰٫۰۲ لات اسمی).
- توزیع: میانگین سود زوج بسته‌شده ≈ ۲۰$ در برابر میانگین زیان زوج باز ≈ ۶٬۱۰۰$.

---

## ۳) همهٔ پارامترها (`ScalpOpts` / `parse_opts`)

| گروه | کلیدها | بازهٔ مجاز |
|---|---|---|
| تایم‌فریم | `seconds` | 10…3600 (پیش‌فرض 120) |
| میانگین‌ها | `ema_fast`, `ema_slow` | 2…500 / 2…1000 (10/20) |
| لمس/پولبک | `touch_mode` (fast/slow), `pullbacks_needed` | 1…5 |
| گره‌خوردگی | `tangle_atr` (0…5), `tangle_lookback` (2…200) | 0.1 / 7 |
| فاصله | `min_gap_atr`, `gap_abs`, `gap_atr`, `min_gap_abs`, `gap_avg_bars`, `gap_above_avg`, `gap_rising` | 0.5 / 0.6 / 0 / 0.5 / 5 / True / False |
| تأخیر تقاطع | `cross_lookback` | 0…500 (6) |
| فیلتر ورود | `clear_bars` (0…50), `require_pullback`, `entry_mode` (gap_pullback/pullback/widen), `one_per_leg`, `max_dist_abs`, `max_dist_atr` | |
| MA1 تیکی | `ma1_filter`, `ma1_n` (2…200000), `ma1_slope_bars` (1…100) | True / 202 / 4 |
| H1 | `h1_filter`, `h1_mode` (aligned/…), `h1_ema`, `h1_slope_bars` | True / aligned / 21 / 31 |
| حد ضرر/هدف | `sl_atr` (0.05…50), `sl_abs`, `rr` (0.1…20) | 8.4 / 0 / 0.2 |
| خروج | `exit_mode`, `exit_modes` (لیست), `colour_min_atr` | ["stop","target"] |
| حد ضرر شناور | `fstop_r` (0…20), `fstop_usd` | 0 / 0 |
| سایر خروج‌ها | `brake_sec`, `brake_min_bars`, `max_hold_min`, `fri_flat_hour`, `reentry_lock`, `reentry_wait_bars`, `widen_bars`, `widen_atr`, `retreat_frac`, `widen_abs` | |
| هدف‌های جایگزین | `tp_usd`, `tp_ladder_step`, `tp_ladder_avg_bars`, `tick_exits`, `tp_net_usd`, `tp_move_usd` | |
| هزینه | `spread_mode` (measured/flat), `flat_spread`, `commission_usd` | measured / 0.25 / 0 |
| حجم | `lot`, `usd_per_price_unit`, `contract_size` | 0.02 / 2 / 100 |
| نردبان تیکی | `tick_ma1_n`, `tick_g1_n`, `tick_g1_avg_n`, `tick_ma2_n`, `tick_g2_n`, `tick_g2_avg_n` | 300/4/500/1000/4/1000 |
| گرادیان | `grad_n`, `grad_avg_n`, `grad_sum_n` | 4 / 500 / 500 |
| زوج دم | `tail_pair{on, lot_add}` | True / 0.1 (در بهینه‌شده 0.15) |
| سبد | `basket{on, …}` | False |
| ساعت/بلوک | `block_rollover` | True |

---

## ۴) خروجی `run_payload` — کلیدها

```
ok, build, engine, settings{}, data{}, summary{}, engine_summary{},
tail_pair{on, lot_add, summary{pairs, closed, wins, losses, points, usd,
  usd_closed, usd_open, avg_lot, max_lot, avg_bars, open_end}, pairs[]},
basket, trades[], window{}, bars[][], ema_fast[], ema_slow[], grad_fast[],
grad_slow[], avg_fast[], avg_slow[], sum_fast[], sum_slow[], signals[],
reason[], block_reasons[], arm_thr[], floor[], gap[], gap_smooth[], armed[],
crosses[], chart{}
```

`summary` (کلیدهای مهم):

```
trades, wins, losses, win_rate, net_points, gross_profit, gross_loss,
profit_factor, avg_points, avg_r, max_drawdown_points, avg_bars,
longs, shorts, legs, entries_per_leg, avg_gap_signal, avg_gap_atr,
avg_clear_bars, net_usd, engine_trades, tail_pair_trades,
tail_pairs_open, tail_pairs_closed, tail_pairs_open_usd_not_counted
```

**نکتهٔ حسابداری:** `net_points` فقط معاملات داخل `trades` را جمع می‌زند؛ زوج‌های
`open_end` در `trades` نیستند. سود واقعی = `net_usd + tail_pairs_open_usd_not_counted`.

---

## ۵) باگ‌های شناخته‌شدهٔ R50

| # | شرح | محل | راه‌حل |
|---|---|---|---|
| 1 | زوج‌های `open_end` از جمع حذف می‌شوند ⇒ سود کاغذی | `merge_tail_pairs` خط ~1784 | `net_usd += tail_pairs_open_usd_not_counted` یا بستن اجباری زوج |
| 2 | `fstop_r`/`fstop_usd` بی‌اثر وقتی `fstop_dist > risk` | `_simulate` خط ~1166 | `if fstop_dist > risk: fstop_dist = risk` |
| 3 | `r` لگ اصل در `merge_tail_pairs` بازنویسی نمی‌شود ⇒ `avg_r` منفی | خط ~1797 | بازنویسی `r = pts / risk` |
| 4 | `max_drawdown` در `aggregate` جمع افت ماه‌هاست | `opt_scalp_settings.aggregate` | `max(...)` |
| 5 | `worst` در گزارش = منفیِ MDD است، نه بدترین معامله | `run_month` | `min(points)*ppu` |
| 6 | `walkforward` با خط پایه مقایسه می‌کند، نه با ستینگ نهایی | `cmd_walkforward` | ستینگ ثابت روی ماه بعد |
| 7 | `commission_usd=0` پیش‌فرض (هزینه دیده نمی‌شود) | `BASE_PAYLOAD` | سناریوی ۳/۵ دلاری |

---

## ۶) خط پایه و نتیجهٔ بهینه‌سازی موتور تنها (بدون زوج‌دم)

| بازه | ستینگ فعلی کاربر | ستینگ بهینهٔ موتور-تنها |
|---|---|---|
| ۴ ماه IS | +167.87$ / 702 / PF 1.025 / 86 روز | **+1,288$ / 968 / PF 1.100 / 99 روز** |
| ۳ ماه OOS | −1,309.43$ / 454 / PF 0.769 / 72 روز | **+157$ / 784 / PF 1.016 / 72 روز** |
| ۷ ماه | **−1,141.56$** / 1,156 / PF 0.904 / 158 روز | **+1,444.47$ / 1,752 / PF 1.063 / 171 روز** |

ماه‌به‌ماه (موتور تنها):

| ماه | خط پایه | بهینه |
|---|---|---|
| خرداد | +367 | +1 |
| تیر | −276 | +613 |
| مرداد | +102 | −106 |
| شهریور | −25 | +780 |
| مهر | −965 | +542 |
| آبان | +301 | −418 |
| آذر | −645 | +32 |
| جمع | **−1,142** | **+1,444** |

ستینگ برنده (فقط ۱۱ کلید با پیش‌فرض متفاوت است):

```json
{"seconds": 30, "ema_fast": 4, "cross_lookback": 2, "gap_abs": 1.0,
 "gap_atr": 0.4, "h1_filter": false, "one_per_leg": true,
 "gap_avg_bars": 12, "gap_above_avg": false, "clear_bars": 1, "rr": 1.0,
 "tail_pair": {"on": false}}
```

قیدها: روزها ۱۷۱ ≥ ۱۲۰ ✔ · معاملات ۱٬۷۵۲ ≥ ۹۲۴ ✔ · PF 1.063 ≥ 0.904 ✔ ·
هیچ ماه منفی نبود؟ **۲ ماه منفی (مرداد −۱۰۶$، آبان −۴۱۸$)** ⇒ قید «هیچ ماه
منفی» را رد می‌کند. مقاومت OOS: مثبت ولی کم (+۱۵۷$).
