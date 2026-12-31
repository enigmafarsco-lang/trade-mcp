# گزارش باگ‌یابی برنچ `arena/0c39abab-trade-mcp`

بررسی commit آخر برنچ: `f97bdbf` (zip دیباگ) و کد واقعی زیر آن (`2c629f4` = R40).
همهٔ موارد زیر **با اجرای واقعی کد** روی همین تری تأیید شده‌اند، نه فقط با خواندن.

> یادآوری روش: فایل `debug-trade-mcp-engine.zip` در آخرین کامیت، یک داشبورد audit قدیمی برای
> `src/trade_mcp/motors.py` با `treeSha=bea7e82` است. آن audit به برنچ اعمال **نشده**؛ من تک‌تک
> یافته‌هایش را دوباره تست کردم و سپس کد جدید R37–R40 (اسکالپ) را هم بررسی کردم.

---

## ۰) حکم دربارهٔ خودِ `debug-trade-mcp-engine.zip` (پاسخ مستقیم به سؤال)

zip را کامل خواندم (۱۶ یافته + ۲ repro + پچ) و **هر ادعایش را با اجرا سنجیدم**. خلاصه:

| موضوع | حکم |
|---|---|
| ۶ مورد ruff (F821/F841) | **درست** — عیناً بازتولید شد: `Found 77 errors`، و همان ۶ خط در همان شماره‌خط‌ها |
| `peak_pnl` بحرانی | **درست** — بازتولید شد (معاملهٔ دوم با `trail_usd` در ۱ ثانیه بسته می‌شود) |
| پچ `motors-fixes.patch` | **اعمال‌شدنی و درست** — `git apply` بدون خطا، و بعدش بازتولید `peak_pnl` واقعاً اصلاح می‌شود (dur 1s → 1230s)؛ `ruff` صفر |
| `hindsight-hold-extension` / `ex-post-day-gate` / `grid-legs-*` | **درست** (با خواندن کد + اجرا تأیید شد) |
| `arbitration-same-second-hole` | **درست** (`entry_ts < exit_ts` بازهٔ صفر/لمسی را نمی‌بیند) |
| `v2-ribbon-adx-not-wilder`، `v2-ema-seed-first-value`، `v2-commission-not-per-lot` | **درست** (کمیسیون: تنها موتوری است که `* lot` ندارد) |
| `strategy-rsi-band-dead-zones` | **درست** — با RSI=100 واقعاً `votes.rsi=0` و `confidence=25%` می‌شود |
| `acc-move-equal-is-down` (پس‌گرفته) | **درست** — خودش هم گفته بود باگ نیست؛ گارد بیرونی جلوی شاخه را می‌گیرد |
| `prev-v-read-before-bind` | **تا حدی درست** — ruff F821 واقعی است، ولی با ۳۴۰ حالت ورودی **هیچ‌وقت** اجرا نمی‌شود (شاخه فقط وقتی `prev_sign≠0` است و آن هم یعنی `prev_v` قبلاً bind شده). اثر عملی صفر است؛ صرفاً lint است |
| `dead-hold-config` («تنظیمات UI بی‌اثرند») | **نادرست/گمراه‌کننده** — فقط دو متغیر محلی `u4_hold_lb`/`win_lb` مرده‌اند؛ خودِ کلیدهای `u4_hold_ma_win`/`win_hold_ma_win` به `_m1_slope(...)` می‌روند و اثر دارند (با تغییر `win_hold_ma_win` خروجی عوض شد: `+9588` → `+29176`) |
| `live-candles-hard-limit` («ready همیشه False») | **نادرست** — با ۴۰۱ کندل و حذف آخرین کندل، ۴۰۰ کندل بسته می‌ماند که EMA200 را گرم می‌کند: `technical.ready=True`. فقط با بروکری که <۲۵۰ کندل بدهد `insufficient_warmup` می‌شود. بخش درستش فقط `raise` روی کندل اضافه است |
| **پوشش (scope)** | zip **فقط `motors.py` (+۲ فایل engines) را دید** و هیچ‌چیز از کد جدید R33–R40 (`scalp_motor.py`، `scalp_basket.py`، `candle_replay.html`) را ندید |

روی هم: خودِ audit **کم‌وبیش درست** است و پچش هم بی‌ضرر و مؤثر است، ولی **ناقص** است — پایین‌تر
مواردی که ندیده و مواردی که اشتباه گفته آمده. مهم‌ترین چیزی که zip ندید: **۵ موتور هنوز کرش می‌کنند**
(بند ۱ و ۱۷ پایین‌تر) و **پچ آن‌ها را حل نمی‌کند**.

---

## ۱) `motors.py` — ماژول `pro_trend_starter` وجود ندارد ⇒ سه موتور کرش می‌کنند (بحرانی)

`src/trade_mcp/motors.py:1311` و `:1551`:

```python
from trade_mcp.pro_trend_starter import ProTrendStarterConfig, H1TrendDetector, TrendState
```

هیچ فایلی با این نام در مخزن نیست (نه در main نه در این برنچ؛ هیچ‌وقت هم کامیت نشده).
نتیجهٔ اجرا (تأییدشده):

```
pro_trend_m1     CRASH: ModuleNotFoundError: No module named 'trade_mcp.pro_trend_starter'
pro_trend_q75    CRASH: ModuleNotFoundError: No module named 'trade_mcp.pro_trend_starter'
compound_ptq_u4  CRASH: ModuleNotFoundError: No module named 'trade_mcp.pro_trend_starter'
```

این سه، موتورهای **first-class** رابط کاربری‌اند (`candle_replay.html:2041` و `:2060`، هر دو
`enabled:true`) به‌علاوهٔ `pro_trend_m1`. از بدتر: `run_motors` فقط `_RUNNERS.get(mtype)` را چک
می‌کند و استثنای داخل runner را نمی‌گیرد، پس `/api/motors` با **HTTP 500** می‌خوابد
(`scripts/candle_replay_studio.py:1045` بدون try/except) و چون این موتورها `priority:0` دارند،
هر بار که تیک‌شان روشن باشد کل اجرای تب موتورها می‌شکند.
تست‌ها این را نمی‌گیرند چون `tests/test_motors.py` هیچ‌وقت این تایپ‌ها را اجرا نمی‌کند.

**اصلاح:** یا ماژول گمشده را اضافه/بازیابی کنید، یا قبل از اجرا خطای کنترل‌شده در `run_motors`
برگردانید (`base["error"] = "pro_trend_starter missing"` مثل بقیهٔ موارد) و `/api/motors` را
به ۴۰۰/۵۰۰ تمیز تبدیل کنید تا یک موتور خراب بقیهٔ موتورها را نبرد.

---

## ۲) تریلینگ‌استاپ (`peak_pnl`) بین معامله‌ها لو می‌رود (بحرانی، بازتولید شد)

`src/trade_mcp/motors.py:494` داخل `try_enter`:

```python
def try_enter(i, side0):
    nonlocal open_pos, side, entry_price, armed_side, arm_fail, _entry_atr, _be_armed, _bars_held
    ...
    peak_pnl = 0.0        # ← local؛ nonlocal نیست ⇒ peak_pnl بیرونی هرگز صفر نمی‌شود
```

بازتولید واقعی با موج سینوسی و `trail_usd=20`:

```
sell entry 2029.49 exit 1970.41 trail_usd  dur=1230s  net=+5908.52
buy  entry 1970.70 exit 1970.51 trail_usd  dur=1s     net=-18.63
sell entry 2029.50 exit 2029.68 trail_usd  dur=1s     net=-18.62
buy  entry 1970.71 exit 1970.52 trail_usd  dur=1s     net=-18.62
...   (همهٔ معاملات بعدی در همان ۱ ثانیه بسته می‌شوند)
```

پیک سود معاملهٔ اول به همهٔ معامله‌های بعدی ارث می‌رسد ⇒ هر معامله جدید در تیک بعد با
`trail_usd` بسته می‌شود. هر عدد win_rate/PF/net که با `trail_usd` ساخته شده بی‌اعتبار است.
ruff هم همین را می‌گیرد: `F841 Local variable peak_pnl ... motors.py:494`.

**اصلاح:** `peak_pnl` را به `nonlocal` اضافه کنید.

---

## ۳) نگاه به آینده (look-ahead) در موتورهای سبد `motors.py` (بحرانی)

### ۳-الف) `_run_pro_trend_m1` — خروج بر اساس نتیجهٔ نهایی معامله انتخاب می‌شود
`motors.py:1697-1710` (و هم‌شکل در `_run_compound_ptq_u4` در `:1817-1826` و `:1907-1922`):

```python
if bp < 0 and wait_min > 0 and i1 < n - 1:
    end_i = min(n - 1, i1 + wait_min)
    chosen = end_i
    for k in range(i1 + 1, end_i + 1):
        if pk >= tp_usd: chosen = k; break
```
یعنی «چون این معامله در پایان منفی شد، برو در آیندهٔ up-to-`wait_min` اولین جایی که سود به
`tp_usd` رسید را به‌عنوان خروج بردار». این همیشه فقط مسیر بازنده‌ها را نجات می‌دهد ⇒
PF/win_rate سیستماتیک خوش‌بینانه.

### ۳-ب) `_run_pro_trend_m1` — `cur_legs` هرگز بعد از بسته‌شدن سبد ریست نمی‌شود (`motors.py:1676-1683`)
`cur_legs.append(e_px)` و `baskets.setdefault((i_out, d), []).append((ts, e_px, len(cur_legs)))`
بدون هیچ `cur_legs.clear()` بعد از `i_out`؛ ریست فقط در سه شرطِ `d == 0`، تغییر `cur_dir` و
`reset_hours` رخ می‌دهد. پس بعد از اولین سبد، لگ‌های سبد بعدی هم به همان `cur_legs` اضافه
می‌شوند ⇒ `leg_n` و `max_legs` بین سبدها سرریز می‌کند و سبدهای بعدی خیلی زودتر به سقف
`max_legs` می‌رسند و ورودی‌هایشان را از دست می‌دهند. (خروجی معامله/سود اشتباه نمی‌شود ولی
تعداد لگ و مبنای `max_legs` غلط است.)
**اصلاح:** بعد از ثبت `i_out`، `cur_legs` و `started` را برای سبد بعدی ریست کنید.

### ۳-ج) `_run_compound_ptq_u4` — پله‌های گرید با دانستن اندیس خروج ساخته می‌شوند
`motors.py:1889-1899`:
```python
for k in range(i0 + 1, i1, 10):      # i1 از جست‌وجوی آینده آمده
    ...
bp1 = sum(d * (ex1 - lp) * (lot_base * contract_value) for _, lp in legs)  # lots نادیده
```
پله‌ها تا `i1` (که خودش با نگاه به آینده انتخاب شده) ساخته می‌شوند و `bp1` اندازهٔ لات هر پله
(`lots`) را در تصمیم `bp1 > 0` حساب نمی‌کند، ولی PnL نهایی با `lots` درست حساب می‌شود ⇒
تصمیم و حسابداری ناسازگار.

**اصلاح:** شبیه‌سازی باید تیک‌به‌تیک و علّی باشد (پله‌ها در حین عبور قیمت ساخته شوند، خروج
فقط با وضعیت تا همان تیک). هر «نجات باخت» و «تمدید برد» را حذف یا علّی کنید.

---

## ۴) گیتِ روز، انتخاب **پسینی** است (`motors.py:2087-2099`) (بحرانی/بالا)

`_day_gate_stats` آمار **کل** روز (range, eff, crosses) را می‌سازد و `run_motors` معامله‌ها را
بعد از تولید فیلتر می‌کند:

```python
day = datetime.fromtimestamp(t["entry_ts"], ...).date().isoformat()
if _passes_day_gate(gate_stats.get(day), params): filtered.append(t)
```
یعنی معامله‌های صبح با آمار عصر همان روز رد/قبول می‌شوند. docstring خودش می‌گوید
«ex-post day selection» ولی خروجی در UI با برچسب عملکرد موتور نشان داده می‌شود.
همچنین `day_blocked` فقط یک شمارندهٔ جدا است و اثرش در summary پنهان است.

**اصلاح:** گیت را آنلاین کنید (فقط آمار تا لحظهٔ ورود) یا به‌عنوان گزارش تحلیلی جدا با برچسب
«پسینی» نشان دهید و از summary کم نکنید.

---

## ۵) ادغام funnel در چند سگمنت غلط است (`motors.py:2077-2083`) (متوسط)

```python
for k, v in f.items():
    if k.endswith("_max"): funnel[k] = max(funnel.get(k, 0), v)
    else:                  funnel[k] = funnel.get(k, 0) + v
```
`max_depth` و `max_float_dd` (در `_run_amir_basket` تعریف شده‌اند، `motors.py:972`) به `_max`
ختم نمی‌شوند ⇒ بین سگمنت‌ها **جمع** می‌شوند. تست واقعی:

```
{'baskets': 3, 'max_depth': 15, 'max_float_dd': 300.0, 'entered': 9}   # به‌جای max_depth=5, max_float_dd=100
```

**اصلاح:** کلیدهای max را با نام صریح (`*_max`) بگذارید یا مجموعه‌ای از کلیدهای max نگه دارید.

---

## ۶) `_blocked_by_higher` هم‌پوشانی هم‌ثانیه/لمسی را نمی‌بیند (`motors.py:1994`) (متوسط)

```python
if trade["entry_ts"] < ht["exit_ts"] and ht["entry_ts"] < trade["exit_ts"]:
```
تست واقعی:
```
zero-length trade vs overlapping higher -> False
touching at 101                          -> False
```
چون `_resample_1s` داده را به یک تیک در ثانیه فشرده می‌کند، خروج و ورود در همان ثانیه رخ
می‌دهند و آرِبیتِراسیون (اولویت موتورها و شمارش `blocked`) بی‌اثر می‌شود.
**اصلاح:** از `<=` استفاده کنید و برای بازهٔ صفر قانون صریح بگذارید.

---

## ۷) `_acc_series_mode(mode="zero")` خواندن متغیر قبل از bind (`motors.py:128-141`) (متوسط)

```python
if mode == "zero":
    ref = None
    prev_sign = 0
    for i, v in enumerate(gs):
        ...
        if sgn != 0 and prev_sign != 0 and sgn != prev_sign:
            ref = prev_v          # ← اگر v[0] یکتا و sign تغییر، prev_v تعریف نشده
        ...
        prev_v = v
```
اگر اولین مقدار غیرNone دو بار sign عوض نکند مشکلی نیست، ولی اگر `prev_sign` از قبل set شده
باشد و `prev_v` هنوز bind نشده، `UnboundLocalError` می‌دهد. ruff هم `F821 Undefined name prev_v`
را می‌دهد. **اصلاح:** `prev_v = None` قبل از حلقه و `if prev_v is not None` در شرط.

---

## ۸) موتور `v2_ribbon`: ADX/ATR با SMA ساده و EMA با seed غلط (`motors.py:805-835`) (بالا)

- `atr = sma(tr, adx_p)` و `adx = sma(dx, adx_p)` — میانگین ساده، نه Wilder/RMA؛ `dx` قبل از
  گرم‌شدن `0.0` می‌گیرد و همین صفرها وارد میانگین ADX می‌شوند (`dx = [0.0] * nb`).
- `ema()` محلی با `out = [vals[0]] * len(vals)` seed می‌شود، در حالی که `indicators.ema` در همین
  مخزن با SMA(period) seed می‌کند.
این ADX ورودی دروازهٔ رژیم است (`adx > 25 and h > 0.52 ⇒ TREND`)، پس نتیجهٔ رژیم و
سیگنال‌های TREND/SINUSOIDAL/NOISE با استاندارد و با تب تحلیل همین مخزن یکی نیست.
**اصلاح:** از `indicators.atr` / `indicators.adx` استفاده کنید یا فرمول Wilder را پیاده کنید؛
مقادیر را قبل از گرم‌شدن `None` بدهید.

---

## ۹) کمیسیون `v2_ribbon` در لات ضرب نمی‌شود (`motors.py:766`) (متوسط)

```python
comm = float(params.get("commission", 0.0))          # همهٔ موتورهای دیگر: * lot
```
در `_run_cross_family`, `_run_cfar_diff`, `_run_speed` همه `comm = ... * lot` هستند. اینجا نه.
با `lot=0.1` و `commission=7` هفت دلار به‌جای ۰٫۷ کسر می‌شود.

---

## ۱۰) `_run_v2_ribbon`: ستون PnL فایل CSV خوانده ولی دور ریخته می‌شود (`motors.py:1116`) (کم)

`csv_pnl = float(r[12].replace(" ", ""))` هیچ‌جا استفاده نمی‌شود (ruff: F841). هیچ سنجه‌ای از
اختلاف PnL بازسازی‌شده با گزارش بروکر report نمی‌شود. **اصلاح:** در خروجی هر معامله
`csv_net_usd` بگذارید و یک reconciliation در funnel گزارش کنید.

---

## ۱۱) پیکربندی مرده: `u4_hold_lb` / `win_lb` (`motors.py:1868,1870`) (متوسط)

`u4_hold_lb = max(1, u4_hold_ma // 3)` و `win_lb = max(1, win_ma // 3)` ساخته می‌شوند ولی هیچ‌جا
خوانده نمی‌شوند؛ `_m1_slope` خودش `lb = max(1, wm // 3)` را از نو می‌سازد (ruff: F841 ×۲).

**تصحیح مهم نسبت به zip:** audit نوشته «کاربر در UI مقدار `u4_hold_ma_win`/`win_hold_ma_win` را عوض
می‌کند و خروجی با هر عددی یکی است» — این **غلط** است. خودِ کلیدها به `_m1_slope(ts, u4_hold_ma)` و
`_m1_slope(ts, win_ma)` پاس می‌شوند (`motors.py:1903` و `:1914`) و اثر دارند؛ با اجرای واقعی،
`win_hold_ma_win=50000` نتیجهٔ `+9,588` و `win_hold_ma_win=600` نتیجهٔ `+29,176` داد.
تنها دو متغیر محلی `*_lb` مرده‌اند، نه پیکربندی.

---

## ۱۲) `summarize`: تایپ ناسازگار `pf="inf"` و شمارش سربه‌سر به‌عنوان باخت (`motors.py:212-220`) (متوسط)

```python
pf = "inf" if gl == 0 and gp > 0 else (round(gp / gl, 3) if gl > 0 else None)
wins = sum(1 for p in pnls if p > 0)      # p == 0 در win_rate مثل باخت حساب می‌شود
```
`pf` گاهی رشته است، گاهی عدد، گاهی None؛ مصرف‌کنندهٔ JSON/JS که روی عدد حساب می‌کند می‌شکند.
**اصلاح:** `pf` عدد یا None، و `breakeven` کلید جداگانه.

---

## ۱۳) موتور `pro_trend_q75` / `compound_ptq_u4`: تمدید خروج فقط برای بردها (`motors.py:1819,1913`) (بحرانی — بخشی از ۳)

```python
if bp_win > 0 and ptq_wh_s > 0 and win_ma > 0:      # ← تصمیم با نتیجهٔ نهایی معامله
```
همان الگوریتم «اگر برد بود، به آینده نگاه کن و دیرتر ببند». فقط مسیر برد را طولانی‌تر
می‌کند ⇒ PF و net و max_dd سیستماتیک خوش‌بینانه.

---

# بخش دوم — کد جدید R37–R40 (اسکالپ) که در آن zip audit **نبود**

## ۱۴) سبد: «تور ایمنی رنگ» خروج‌های ۸ تا ۱۳ را بازنویسی می‌کند و با پیش‌فرض سرور ناسازگار است (بالا)

`src/trade_mcp/scalp_basket.py:174`:

```python
if b.exit_mode != "colour" and b.close_on_colour and colour[j] == -side:
    exit_reason, close_bar = "colour", j
    break
```

و `close_on_colour` در `parse_basket` (`:295`) پیش‌فرض **True** است
(`bool(payload.get("close_on_colour", True))`) و در `BasketOpts` هم `True` (`:41`).

یعنی هر کلاینتی که `exit_mode="ema_grad1_sign"` بفرستد ولی `close_on_colour` را نفرستد،
خروج واقعی‌اش **رنگ** می‌شود نه قاعدهٔ ۱۰. تست واقعی روی دادهٔ مصنوعی (۹٬۹۹۹ کندل M2):

```
exit_mode=ema_grad1_sign, close_on_colour=True  → reasons={'colour': 42, 'open_end': 1}      net=+402,148
exit_mode=ema_grad1_sign, close_on_colour=False → reasons={'ema_grad1_sign': 42, 'open_end':1} net=+343,537
```

اختلاف ~۱۷٪ در خالص و **۰٪** از خروج‌ها با قاعدهٔ انتخابی. مستندات R38 می‌گویند
«هر ۱۸۸ خروج `ema_grad1_sign_exit` است» و فقط با پیلودی که پنل می‌فرستد
(`close_on_colour: String(sVal('scBkExitMode')||'slope')==='colour'` در HTML:2438 ⇒ `false`)
درست است. اما:
- پیش‌فرض `parse_basket` و `BasketOpts` با آن پیلود **ناسازگار** است؛
- هر اسکریپت/API که فقط `exit_mode` را بفرستد بی‌صدا قاعدهٔ رنگ+حد ضرر قدیمی را اجرا می‌کند؛
- تست‌های `tests/test_scalp_basket.py` همگی صریح `close_on_colour=False` می‌دهند، پس این
  ناسازگاری هیچ‌جا پوشش ندارد.

**اصلاح:** وقتی `exit_mode` یکی از ۸ تا ۱۳ است، پیش‌فرض `close_on_colour` را `False` کنید
(یا حداقل در `parse_basket` از `exit_mode` مشتق کنید)، نه اینکه `True` ثابت بماند.

## ۱۵) R39: سقف ۵۰۰۰ معامله در پاسخ `/api/scalp` هنوز هست (کم/متوسط)

`src/trade_mcp/scalp_motor.py:1772`:

```python
"trades": res["trades"][-5000:],
```

کامیت R39 («هیچ سبد/معامله‌ای در جدول‌ها پنهان نمی‌شود») سقف `basket_block(limit=None)` و
`slice(0,2000)` جدول را برداشت، اما این سقف ۵۰۰۰ در پاسخ سرور باقی مانده. جدول اپ همهٔ
`j.trades` را رندر می‌کند و می‌گوید «همهٔ N معامله نشان داده شد»، در حالی که برای اجرای
بزرگ‌تر از ۵۰۰۰ معامله فقط ۵۰۰۰ تای آخر آمده است. (تست‌های R39 فقط روی سبد این را چک
کرده‌اند.)

## ۱۶) نکتهٔ اندازه‌گیری: اعداد مستندشدهٔ R38 روی «کد اپ» است نه API خام (متوسط)

اسکریپت‌های اندازه‌گیری (`scripts/scalp_basket_compare.py`، `scalp_basket_sweep.py`) با
`BasketOpts(...)` خام (بدون `close_on_colour`) می‌سنجند ⇒ `close_on_colour=True` پیش‌فرض
⇒ اعداد مستندشده با آنچه `/api/scalp` برای یک کلاینت سادهٔ API می‌دهد یکی نیست. اگر R38/R40
را «قرارداد API» می‌دانید، این را باید در `parse_basket`/`BasketOpts` یکدست کنید (بند ۱۴).

---

## چیزهایی که بررسی شد و **باگ نبود**

- `motors.py:91` (`_acc_move_series` «برابری = نزولی»): گارد بیرونی `v != prev` باعث می‌شود
  شاخه هرگز در حالت برابری اجرا نشود — تأیید شد و درست است (خودِ داشبورد هم پس گرفته بود).
- `\\"` داخل تمپلیت‌لیترال‌های `candle_replay.html:2486-2487`: یک بک‌اسلش + کوتیشن است
  (مجاز در JS و خروجی HTML درست) — با `new Function` تست شد و درست رندر می‌شود.
- `PAGE_BUILD='R39'` با `BUILD="R39"` در `scalp_motor.py` یکی است.

---

## ۱۷) `_run_pro_trend_m1`: `cur_legs` هرگز ریست نمی‌شود ⇒ `max_legs` سقفِ کلِ دیتاست می‌شود (**zip ندید**) (بالا)

`motors.py:1619-1683`. `cur_legs` فقط در سه حالت `[]` می‌شود: `d == 0`، تغییر `cur_dir`، و
`reset_hours`؛ بعد از بسته‌شدن سبد هیچ `clear()` نیست. نتیجهٔ اجرای واقعی:

```
max_legs 3  -> trades 3   (entered 3)
max_legs 6  -> trades 6   (entered 6)
max_legs 50 -> trades 50  (entered 50)    روی ۶٬۰۰۰ کندل با چندین روند
```

یعنی `max_legs` به‌جای «سقف لگ در هر سبد»، سقف کل معاملات دیتاست می‌شود. همین ساختار در
`_run_pro_trend_q75` (`motors.py:1372-1427`) هم هست.

---

## ۱۸) `run_motors` استثنای runner را نمی‌گیرد و `funnel["error"]` رشته‌ای را جمع می‌کند (**zip ندید**) (بالا)

دو باگ به‌هم‌پیوسته در `run_motors` (`motors.py:2070-2085`):

1. `runner(seg, params, cv)` بدون try/except صدا زده می‌شود؛ پس هر استثنا (مثل `ModuleNotFoundError`
   بند ۱) کل اجرای `/api/motors` را ۵۰۰ می‌کند، نه فقط همان موتور را.
2. حلقهٔ ادغام funnel:
   ```python
   if k.endswith("_max"): funnel[k] = max(...)
   else:                  funnel[k] = funnel.get(k, 0) + v
   ```
   موتورهایی مثل `phase10_amir_gs` و `ma3000_h1_be` در نبود CSV این را برمی‌گردانند:
   `{"signals": 0, "entered": 0, "error": "CSV not found: ..."}` ⇒ `funnel["error"] = 0 + "..."` ⇒
   `TypeError: unsupported operand type(s) for +: 'int' and 'str'`.
   تأییدشده: هر دو موتور (با یا بدون `seam_reset_ts`) کرش می‌کنند.
   `max_depth` و `max_float_dd` هم چون `_max` ندارند جمع می‌شوند (بند ۵).

**اصلاح:** runner را در try/except بگیرید و در `base["error"]` بنویسید؛ در ادغام فقط مقادیر عددی را
هندل کنید و `error` را جدا نگه دارید.

---

## ۱۹) جمع‌بندی: zip چه دید و چه ندید

| # | مورد | شدت | zip دید؟ |
|---|---|---|---|
| ۱ | `pro_trend_starter` گم‌شده ⇒ ۳ موتور کرش، `/api/motors` ۵۰۰ | بحرانی | ❌ |
| ۲ | `peak_pnl` nonlocal | بحرانی | ✅ + پچ درست |
| ۳/۴/۱۳ | گیت روز پسینی، نجات باخت، تمدید برد، پله‌های گرید | بحرانی | ✅ (بدون پچ) |
| ۱۷ | `cur_legs` ریست نمی‌شود ⇒ `max_legs` سقف کل دیتاست | بالا | ❌ |
| ۱۸ | runner بدون try/except + `funnel["error"]` جمع‌شدنی ⇒ کرش `phase10`/`ma3000` | بالا | ❌ |
| ۱۴ | تورِ ایمنی رنگ + ناسازگاری `close_on_colour` در سبد | بالا | ❌ |
| ۵ | `max_depth`/`max_float_dd` جمع می‌شوند | متوسط | ❌ |
| ۱۵ | سقف `trades[-5000:]` در `/api/scalp` | متوسط | ❌ |
| ۱۶ | ناسازگاری اعداد R38 با API خام | متوسط | ❌ |
| — | کل کد R33–R40 (اسکالپ: موتور، سبد، HTML) | — | ❌ |

و دو مورد خودِ zip اشتباه بود: `dead-hold-config` (کلیدها اثر دارند) و `live-candles-hard-limit`
(با ۴۰۱ کندل `technical.ready=True` است؛ فقط `raise` روی کندل اضافه واقعی است).

---

## اولویت پیشنهادی

1. **بند ۱ و ۱۸** (ماژول گمشده + نبود try/except ⇒ کرش ۵۰۰ روی `/api/motors`).
2. **بند ۲** (`peak_pnl` nonlocal) — zip پچش را دارد و درست است، اعمالش کنید.
3. **بندهای ۳ و ۴ و ۱۳** (نگاه به آینده: گیت روز، نجات باخت، تمدید برد) — اعتبار عددها.
4. **بند ۱۷ و ۱۴** (سقف `max_legs` و ناسازگاری `close_on_colour`).
5. بقیه (۵ تا ۱۲، ۱۵ و ۱۶) تمیزکاری دقت و گزارش‌اند.

> ابزار: `ruff --select F,E9` روی `src/trade_mcp/motors.py` → `F821 prev_v` + ۵ مورد `F841`
> (`peak_pnl`, `csv_pnl`, `u4_hold_lb`, `win_lb`). با `ruff --select F,B,E7,PLE src/` → `Found 77 errors`
> که عیناً همان عدد zip است؛ و `pytest tests/` → `1548 passed, 6 skipped` (یک failure فقط به‌خاطر
> نبود `.git` در سندباکس: `test_colab_notebooks`).

---

# بازبینی مجدد روی `cebd602` (پس از R41–R43) — ۲۰۲۶/۱۲/۳۱

برنچ از `f97bdbf` جلو رفته و سه راند تازه خورده: `d6177a9` (R41)، `bc22b78` (R42)، `cebd602` (R43)
(به‌علاوهٔ merge `d5ebc07`). تری تازه با `git archive` روی همین HEAD در `/tmp/branch2` ساخته شد و
**همهٔ ۱۸ یافتهٔ کد + حکم zip دوباره با اجرا سنجیده شد**، نه با تکیه بر گزارش قبلی.

## ۰) دامنهٔ تغییر R41–R43

`git diff --stat f97bdbf cebd602` فقط ۳ فایل است:

| فایل | تغییر |
|---|---|
| `src/trade_mcp/web/candle_replay.html` | +۱۸۹ / −۵۴ |
| `tests/test_spike_tab.py` | +۱۵۷ / −۲۳ (۵ تست تازه) |
| `docs/SCALP-ENGINE-FA.md` | مستندات |

`motors.py`، `scalp_motor.py`، `scalp_basket.py`، `engines/live.py`، `engines/strategy.py` **بایت‌به‌بایت بدون تغییر** (md5 یکسان).
نتیجهٔ فوری: **هیچ‌کدام از ۱۹ بند گزارش قبلی رفع نشده‌اند.**

## ۱) جدول وضعیت هر ۱۹ بند روی HEAD جدید

| # | بند | وضعیت روی `cebd602` | شاهد این دور |
|---|---|---|---|
| ۰ | حکم zip | **پابرجا** | همان ۶ خط ruff، پچ همچنان `git apply` می‌شود؛ zip هنوز R33–R43 را ندیده |
| ۱ | نبود `pro_trend_starter` | ❌ پابرجا | `run_motors` روی `pro_trend_m1`/`pro_trend_q75`/`compound_ptq_u4` → `ModuleNotFoundError` |
| ۲ | `peak_pnl` بدون `nonlocal` | ❌ پابرجا | `_run_cross_family` (خط ۴۸۸–۴۹۴): معاملهٔ اول ۱۲۳۰s، بعدی‌ها `dur=1s` |
| ۳ | نگاه به آینده | ❌ پابرجا | خطوط ۱۶۸۷–۱۷۰۰ دست‌نخورده |
| ۴ | گیت روز پس‌نگر | ❌ پابرجا | خطوط ۲۰۸۹–۲۱۰۰ |
| ۵ | جمع‌شدن `max_depth`/`max_float_dd` | ❌ پابرجا | ادغام سه بخش → `max_depth=15, max_float_dd=300.0` (به‌جای ۵ و ۱۰۰) |
| ۶ | `_blocked_by_higher` با `<` سخت | ❌ پابرجا | خط ۱۹۹۴ |
| ۷ | `prev_v` | ❌ پابرجا (فقط lint) | ۱۹٫۶۰۷ ورودی فاز‌شده، صفر استثنا |
| ۸ | ADX/ATR غیر‌وایلدر + seed EMA در v2_ribbon | ❌ پابرجا | خطوط ۸۰۰–۸۴۰ |
| ۹ | کمیسیون بدون `* lot` | ❌ پابرجا | خط ۷۶۶ |
| ۱۰ | `csv_pnl` بی‌مصرف | ❌ پابرجا | تنها ارجاع: خط ۱۱۱۶ |
| ۱۱ | `u4_hold_lb`/`win_lb` مرده | ❌ پابرجا | الان خطوط ۱۷۴۸ و ۱۸۶۸ |
| ۱۲ | `pf="inf"` | ❌ پابرجا | خط ۲۱۶ |
| ۱۳ | تمدید نگهداری فقط روی برد | ❌ پابرجا | ۱۸۱۲–۱۸۳۰ و ۱۹۰۶–۱۹۲۶ |
| ۱۴ | `close_on_colour` پیش‌فرض True + تور ایمنی رنگ | ❌ پابرجا | A/B تازه: **+۴۰۲٬۱۴۸٫۹۵** (reason `colour`×42) در برابر **+۳۴۳٬۵۳۷٫۰۳** (`ema_grad1_sign`×42) |
| ۱۵ | `trades[-5000:]` | ❌ پابرجا | `scalp_motor.py:1772` |
| ۱۷ | `cur_legs` هرگز پاک نمی‌شود → `max_legs` = سقف کل دیتاست | ❌ پابرجا | `max_legs` ۳/۶/۵۰ → تعداد معامله ۳/۶/۵۰ |
| ۱۸ | نبود try/except در `run_motors` | ❌ پابرجا | اجرای ترکیبی `[speed, pro_trend_q75]` کل درخواست را می‌کشد؛ `phase10_amir_gs`/`ma3000_h1_be` هنوز `TypeError: int + str` |

تست و لینت این دور: `pytest` → **۱۵۴۴ passed, 6 skipped** (۵ تست بیشتر از قبل، همه سبز)؛
`ruff --select F,E9 src/trade_mcp/motors.py` → **۶ خطا** (بی‌تغییر)؛ `ruff --select F,B,E7,PLE src/` → **۷۷**.

## ۲) سطح HTML/JS راندهای R41–R43 (تازه، در گزارش قبلی نبود)

کارهای مثبت و **تأییدشده**:

- سینتکس کل جاوااسکریپت با `node --check` روی هر سه `<script>` **سالم** است (بر خلاف ظاهر عجیب
  `${...}` و `*` داخل دیف؛ آن خطوط template-literal و ضرب معمولی‌اند). ۴۶۳ `id` و **هیچ `id` تکراری**.
- `scEnabled` («فعال‌سازی موتور اسکالپ») کامل حذف شد و **هیچ ارجاع مرده‌ای ندارد**؛ جایش دو تیک مستقل
  `scOnSingle` / `scOnBasket` آمد (`scSingleOn()`/`scBasketOn()`، خطوط ۲۴۲۱–۲۴۲۲) — نگرانی قبلی منقضی شد.
- `scEngineRes` + `scEngineOff` اضافه شد تا با خاموش‌بودن تب «تکی» نتایج موتور پنهان شود (R43).
- زوم چرخ موس روی `tickChart`/`speedChart`/`indChart` بازنویسی شد و به نشانگر موس لنگر شد؛
  `syncZoomAll` حالا هر دو بوم را می‌کشد (R43). `hoverOn` هم واقعاً `hover` را null می‌کند.
- `PAGE_BUILD='R39'` با `BUILD='R39'` سرور **هم‌خوان** است (هشدار نسخهٔ کهنه نمی‌دهد).
- `scBkExit2On`/`scBkExit2Guard` درست به `slope_guard` نگاشت می‌شوند (۰ = خاموش) و «خروج ۱» هم به
  `close_on_last_negative`/`last_neg_bars`. `fixed_on` هم به‌صورت `lots` تک‌عددی اثر واقعی دارد.
- `scR38Apply()` در ابتدای پنل اجرا می‌شود و `scOnBasket` را روشن می‌کند، پس `basketPayload().on`
  پیش‌فرض true است و سبد واقعاً با پیش‌فرض `ema_grad1_sign` کار می‌کند. خطای JS در بارگذاری نیست.

## ۳) باگ‌های **تازه‌یافته** (معرفی‌شده در R41–R43) — این‌ها در گزارش قبلی نبودند

### ۳-۱) تیک «خروج ۲ — گارد شیب» با پیش‌فرض‌های خودِ R41 **بی‌اثر** است 🔴

`scBkExit2On` تیک‌خورده و `scBkExit2Guard=1` است، ولی `scalp_basket.py` گارد شیب را **فقط** وقتی
`exit_mode == "slope"` اعمال می‌کند (خط ۱۴۷–۱۵۲، داخل همان `if`). `<select id="scBkExitMode">` در خط ۲۲۴
`ema_grad1_sign` را `selected` کرده و `scDefaultBasket()` هم `scBkExitMode='ema_grad1_sign'` می‌گذارد.
پس در تنظیم پیش‌فرض کاربر یک تیک روشن می‌بیند که **هیچ کدی نمی‌خواندش**.

اندازه‌گیری (۴۰۰۰ کندل، `close_on_colour=False`، `lots=0.07,0.06,0.05`):

| `exit_mode` | `slope_guard=0` | `1` | `20` |
|---|---|---|---|
| `ema_grad1_sign` | ۴۲ سبد / +۷۸۰٫۶۹ | ۴۲ / +۷۸۰٫۶۹ | ۴۲ / +۷۸۰٫۶۹ |
| `slope` | ۱۰۹ سبد / −۱۲۵۴٫۴۶ | ۱ / +۱۰۹۷۳٫۱۱ | ۱ / +۱۰۹۷۳٫۱۱ |

ستون وسط و راست برای `ema_grad1_sign` **دقیقاً یکی** است ⇒ تیک و عدد گارد کاملاً مرده‌اند.

### ۳-۲) `scBkLadOn` / `scBkLadStep` (تب سبدی) ورودی موتور **تکی** را عوض می‌کند 🟠

در `candle_replay.html:2473–2474` یک `syncLad` وجود دارد:
`tp.value = (lad&&lad.checked) ? String(num('scBkLadStep',1)) : '0'`، و `scTpLadderStep` همان ورودی
`tp_ladder_step` **موتور تکی** است (`settingsPayload` → `scalp_motor.py:1577`). یعنی «سبد پله‌ای فعال»
(که اتفاقاً پیش‌فرض خاموش است) درخواست `/api/scalp` را برای تب تکی هم تغییر می‌دهد؛ مستقل‌سازی
R42 («تکی و سبدی مستقل‌اند») فقط در سطح تیک‌ها رعایت شده، نه در سطح payload.

### ۳-۳) چهار فیلد تازهٔ payload در بک‌اند **خوانده نمی‌شوند** 🟡

`basketPayload()` چهار کلید تازه می‌فرستد: `fixed_on`، `fixed_lot`، `ladder_on`، `ladder_step`.
در `scalp_basket.py` هیچ‌کدام در `parse_basket` خوانده نمی‌شوند (grep روی کل `src/trade_mcp` صفر نتیجه
به‌جز `tp_ladder_step` موتور تکی)؛ فقط در `basket_block()["opts"]` پژواک می‌شوند. اثر عملی‌شان تنها
غیرمستقیم است: `fixed_on` چون `lots` را تک‌عددی می‌کند و `ladder_on` چون `scTpLadderStep` را عوض می‌کند.
یعنی API فیلدهایی را می‌پذیرد و بی‌صدا دور می‌ریزد؛ هر مصرف‌کنندهٔ دیگری از `/api/scalp` که
`ladder_on`/`ladder_step` بفرستد انتظار نردبان سبدی دارد و چیزی نمی‌بیند.

(جزئی: `parse_basket` بازهٔ هر لات را `[0.001, 100]` می‌گیرد و HTML `min="0.01"` — این ناهم‌خوانی
بی‌خطر است، فقط UI مقادیر ۰٫۰۰۱–۰٫۰۰۹ را که API قبول دارد نمی‌دهد.)

### ۳-۴) `scApplyBasketPayload` وضعیت را ناقص برمی‌گرداند 🟡

`scApplyBasketPayload` همهٔ فیلدهای سبد را برمی‌گرداند جز: `close_on_colour` (پارامتری نمی‌گیرد؛ باید از
`exit_mode` استنتاج شود)، `scOnSingle` (فقط `scOnBasket` برگردانده می‌شود) و هم‌گام‌سازی `scTpLadderStep`
با `scBkLadOn`. نتیجه: اگر `applyBasket` بعد از بارگذاری تنظیمات صدا زده شود، تیک تب تکی و مقدار
نردبان موتور تکی با هم ناهم‌خوان می‌مانند. (`put('scBkOn', true)` هم همیشه ثابت است.)

### ۳-۵) حذف `scPresetBar` و `scHoverInfo` بدون باقی‌ماندن ارجاع — ✅ سالم

(بررسی شد: `num`/`sVal` روی هیچ id ناموجودی صدا زده نمی‌شود؛ `scBkShowAll` هم در HTML داینامیک
ساخته می‌شود. این مورد باگ نیست و برای همین در فهرست باگ نیامد.)

## ۴) اولویت به‌روزشده

1. **۳-۱** (تیک گارد شیب بی‌اثر با پیش‌فرض رسمی R41) — کاربر تیک روشن می‌بیند و هیچ چیزی اتفاق نمی‌افتد.
2. **بندهای ۱ و ۱۸** (کرش ۵۰۰ روی `/api/motors`).
3. **بند ۲** (`peak_pnl` nonlocal) + **بندهای ۳/۴/۱۳** (نگاه به آینده).
4. **بندهای ۱۴ و ۱۷** (`close_on_colour` و سقف `max_legs`) — عددهای گزارش‌شده به کاربر را متورم می‌کنند.
5. **۳-۲ / ۳-۳ / ۳-۴** (نشت تنظیمات تب سبدی به تکی، ناهم‌خوانی بازهٔ لات، بازیابی ناقص).
6. بقیه (۵–۱۲، ۱۵، ۱۶).

> نکتهٔ متد: این دور همه‌چیز روی تری تازه (`/tmp/branch2`، `git archive` از `cebd602`) و با **اجرا**
> سنجیده شد: `run_motors`، `_run_cross_family`، فاز `_acc_series_mode` (۱۹٬۶۰۷ ورودی)،
> A/B سبد روی seed تازه، `run_basket` برای ۹ ترکیب `exit_mode`×`slope_guard`، `node --check` روی
> کل JS، و `pytest` کامل. نتیجهٔ ۵ تست تازهٔ R41–R43: همه سبز — یعنی این تست‌ها **۳-۱ را نمی‌گیرند**
> (فقط وجود المان «خروج ۲» را چک می‌کنند، نه اثرش).
