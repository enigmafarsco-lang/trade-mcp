# پرامت کامل بهینه‌سازی (V4) — استپ ورود، لات متغیر/نجات‌دهنده، و استپ‌های لازم

> این سند را عیناً به مدل/ابزار مقصد بدهید. خودبسنده است: داده، کد، قراردادها،
> معیارها و **روش اجرا بدون گیر کردن در محیط لوکال** همه در آن آمده است.
> نسخهٔ قبلی: `docs/scalp-review/PROMPT-OPTIMIZE-M1-BASKET.md`.

---

## ۰) هدف در یک پاراگراف

موتور اسکالپ XAUUSD با کندل M2 (۱۲۰ ثانیه) شرط ورود و جهت را می‌دهد؛ کندل M1
(۶۰ ثانیه، از تیک واقعی) فقط **لحظهٔ شروع** را تأیید می‌کند؛ سبد چندلگی با
**استپ‌های کندشونده** باز می‌شود و هر لگ با قاعدهٔ خروج خودش بسته می‌شود.
کار شما: **پیدا کردن روش استپ (stop) و استپ‌های لازم برای باز شدن معاملات،
و استفاده از لات‌های متغیر و نجات‌دهنده (مثلاً در بازهٔ ۰٫۰۶ تا ۰٫۰۱) و
بهینه‌سازی‌های دیگر** — بدون فیت کردن عدد روی یک ماه.

قاعدهٔ طلایی: **هدف، یافتن «رفتار» است نه «عدد»**. هر عددی که پیشنهاد می‌کنید
باید هم‌زمان روی ۴ ماه IS و ۳ ماه OOS جواب بدهد؛ اگر فقط یک ماه را خوب کرد،
آن را رد کنید.

---

## ۱) داده — دانلود و ساخت

منبع: `https://github.com/Touhid-HZ/xauusd-tick-data-2026.git`
(تیک واقعی Dukascopy XAUUSD 2026؛ فایل‌ها `data/tick/XAUUSD_2026_wNN.csv.gz`
با سرتیتر `timestamp,ask,bid,ask_volume,bid_volume` و زمان UTC؛ هفته‌های ۲۱…۵۱
پنجرهٔ خرداد→آذر ۱۴۰۵ را می‌پوشانند).

```bash
git clone --filter=blob:none --no-checkout https://github.com/Touhid-HZ/xauusd-tick-data-2026.git
cd xauusd-tick-data-2026
git sparse-checkout init --no-cone
git sparse-checkout set '/data/tick/XAUUSD_2026_w2*.csv.gz' '/data/tick/XAUUSD_2026_w3*.csv.gz' \
  '/data/tick/XAUUSD_2026_w4*.csv.gz' '/data/tick/XAUUSD_2026_w5*.csv.gz'
git checkout
```
نکته‌ها: `sparse-checkout set` بدون `--no-cone` و بدون `/` اولیه کار نمی‌کند.

سپس در ریشهٔ مخزن کد:

```bash
python3 scripts/prepare_month_ticks.py --data /path/data/tick --out data/months
```
۷ فایل `data/months/<month>_YYYYMMDD-YYYYMMDD.tickbin` ساخته می‌شود:

| ماه | بازهٔ UTC |
|---|---|
| khordad  | 2026-05-22 → 2026-06-22 |
| tir      | 2026-06-22 → 2026-07-23 |
| mordad   | 2026-07-23 → 2026-08-23 |
| shahrivar| 2026-08-23 → 2026-09-23 |
| mehr     | 2026-09-23 → 2026-10-23 |
| aban     | 2026-10-23 → 2026-11-22 |
| azar     | 2026-11-22 → 2026-12-22 |

**IS** = خرداد، تیر، مرداد، شهریور · **OOS** = مهر، آبان، آذر.
ماه‌ها را در حافظه نگه ندارید: `engine_eval.month_ticks(m)` + `engine_eval.free_months()`
بعد از هر ماه (هر ماه ≈ ۳۶۰ مگابایت رم، ۲ هسته در محیط ما).

---

## ۲) فایل‌هایی که لازم دارید

از همین مخزن (`docs/scalp-review/`):

| فایل | نقش |
|---|---|
| `opt-v4/scalp_m1_basket4.py` | **کد اصلی این دور**: خروج مستقل هر لگ + لات متغیر/نجات‌دهنده + `basket_sl_atr` |
| `opt-v3/scalp_m1_basket3.py` | نسخهٔ قبل (موتور خروج هر لگ) — برای مقایسه |
| `opt-v3/scalp_m1_basket2.py` | `arm_m2`, `m1_triggers`, `m1_trigger_on_m2`, `m1_index_rows`, `_at` — **basket4 به آن import می‌کند** |
| `opt-v3/scalp_m1_basket.py` | `build_m1` (ساخت کندل M1 از تیک) + `run_m1_basket` |
| `opt-v3/scalp_motor-R51-m1-trigger.patch` | پچ موتور (فیلتر `_m1_ok` روی سیگنال M2) |
| `opt-v4/settings-v4.json` | ستینگ پایهٔ V4 (لات نردبانی ۰.۰۶→۰.۰۱) |
| `tests` | `test_m1_basket_trigger.py`, `test_m1_basket_exits.py` |
| `ENTRY-EXIT-ANATOMY.md` | آناتومی دقیق ورود/استپ/خروج با خط کد |
| `M1-TRIGGER-V2-RESULT.md` | نتایج R52 (ورود و استپ) |

از خود موتور: `src/trade_mcp/scalp_motor.py` (نسخهٔ **اصلی** که در ریپو هست)
+ پچ R51.

---

## ۳) مشخصات موتوری که بهینه می‌شود

### ۳.۱ کندل‌ها و اندیکاتورها
- `build_bars(ticks, seconds)` → کندل‌های OHLC + `spread` میانگین واقعی.
  `seconds=120` (M2) و `60` (M1).
- EMA (`ema(values,n)`), ATR(14) (`atr(bars,n)`), `h1_direction(bars, ema=21, slope=31)`,
  `gradient`, `rolling`.
- کندل ناقص آخر حذف می‌شود؛ ترتیب تیک‌ها باید صعودی باشد.

### ۳.۲ ورود (تعریف فعلی V3/V4)
1. **مسلح‌سازی M2** (`arm_m2`): `|EMA10−EMA20| ≥ arm_lo` **و** `H1` هم‌جهت **و**
   بستهٔ کندل هم‌جهت آن‌طرف `EMA20` → `arm[i] ∈ {0,±1}`.
2. **تریگر M1** (`m1_triggers` روی M1، سپس `m1_trigger_on_m2`): هر کندل M1 داخل
   آن M2 می‌تواند تریگر بدهد؛ شرط = `|EMA10−EMA20| ≥ m1_tangle_atr × ATR(14)`
   (درهم‌تنگی تریگر نمی‌دهد) و بستهٔ کندل M1 هم‌جهت آن‌طرف هر دو خط.
3. `arm[i] == trig[i]` ⇒ سیگنال؛ **ورود روی بازِ کندل M2 بعدی** با `open + spread`
   (خرید) / `open` (فروش).
4. قید `one_basket_per_leg`: بعد از بسته‌شدن سبد، تا رنگ عوض نشده سبد جدید در
   همان جهت باز نمی‌شود.

### ۳.۳ استپ لگ‌های بعدی (کندشونده) — این را باید بهینه کنید
هر لگ جدید باید **هر شش** شرط را رد کند:
| # | کلید | پیش‌فرض | معنی |
|---|---|---|---|
| ۱ | `gap_bars` | `(1,3,6)` | حداقل فاصلهٔ کندلی از لگ قبل، کندشونده |
| ۲ | `widen_atr` | `0.25` | فاصلهٔ خطوط از لگ قبل بازتر شده باشد |
| ۳ | `space_atr` | `0.6` | قیمت از ورود لگ قبل این‌قدر جلو رفته باشد |
| ۴ | `max_run_atr` | `4.0` | اگر از ورود لگ اول بیش از این رفته، لگ جدید نه |
| ۵ | `max_basket_bars` | `20` | عمر سبد |
| ۶ | `profit_gate` | `True` | همهٔ لگ‌های قبلی در سود شناور باشند |
به‌علاوه `trig[j] == side` (تریگر M1 همان لحظه) و `j+1 < n`.

### ۳.۴ خروج (هر لگ مستقل)
قاعده‌ها (`leg_rules`، نردبان به‌ازای هر لگ): `colour` (تقاطع EMA10/20 — فعلاً برنده)،
`ema2_close`، `trail_atr`، `tp_atr`، `sl_atr`، `grad_flip`، `m1_colour`،
`lock_atr` (+`lock_arm_atr`)، `time_stop` (+`time_stop_bars`)، و `tail_cross`
برای آخرین لگ سبد چندلگی.
`tail_requires_pair=True`: استثنای زوج دم فقط برای سبد ≥۲ لگ؛ سبد تک‌لگی با نردبان.
`reason="basket_end"`: وقتی لگ آخر با تقاطع بسته شد، هر لگ باز دیگر همان لحظه بسته
می‌شود (وگرنه تا آخر ماه باز می‌ماند و سود مصنوعی می‌سازد — تلهٔ R53).

### ۳.۵ لات متغیر / نجات‌دهنده (R54 — این را بهینه کنید)
`lot_mode`:
- `"flat"` — لات ثابت `lots[k]`؛
- `"ladder"` — نردبان نزولی `LADDER_R54 = (0.06,0.05,0.04,0.03,0.02,0.01)` و بعد ۰.۰۱؛
- `"rescue"` — **لات نجات‌دهنده**: اگر سبد زیر آب است،
  ```
  BE   = Σ(entry_k × lot_k) / Σ lot_k
  fl   = Σ side×(price − entry_k)×lot_k×100
  lot_k = round_to_step( −fl / (|BE − price| × 100), lot_step )
  lot_k = clamp(lot_k, lot_min, lot_max)
  ```
  اگر `|BE−price| < rescue_min_gain_atr×ATR` یا `fl ≥ 0` ⇒ `lot_min`.
  **قید مهم:** اگر برای جبران لازم باشد لات از `lot_max` بیشتر شود، لگ جدید
  **باز نمی‌شود** (سبد سنگین‌تر نمی‌شود، با قاعدهٔ خودش بسته می‌شود).
- `lot_min=0.01، lot_max=0.06، lot_step=0.01` (بازهٔ خواستهٔ کاربر: ۰٫۰۶ تا ۰٫۰۱).

### ۳.۶ استپ کل سبد
`basket_sl_atr`: اگر زیان شناور کل سبد `≤ −basket_sl_atr × ATR × Σlot × 100`، همهٔ
لگ‌ها همان کندل با `reason="basket_sl"` بسته می‌شوند. (۰ = خاموش)

### ۳.۷ مدل پول و هزینه
- هر ۱$ حرکت قیمت با ۱ لات = ۱۰۰$ ⇒ `usd = pts × lot × 100`.
- خرید روی `open + spread` وارد می‌شود، فروش روی `open`؛ خروج خرید `close`،
  فروش `close + spread`. `spread_mode="measured"` و اگر داده اسپرد نداشت
  (`any(b.spread>1e-9 for b in m2[:50])` = False) از `flat_spread`.
- کمیسیون صفر (کاربر گفت commission=0).

---

## ۴) قراردادهای سنجش (اینها را زیر پا نگذارید)

1. **ملاک: روز بسته‌شدن معامله** (`exit_ts // 86400`).
2. **سود صادقانه** = `net_usd` محقق‌شده + `tail_pairs_open_usd_not_counted`
   (در ماژول‌های basket4 هیچ لگ بازی نمی‌ماند به‌جز آخرین سبد ماه ⇒ `open_end ≤ 1`).
3. **قضاوت سبد بدون زوج دم** (`summary_no_tail`): لگ‌های غیرآخر جدا از زوج دم.
4. **روزهای معاملاتی نباید بیش از ۲۰٪ کم شود**: خط پایه ≈ ۱۵۷ روز ⇒ حداقل **۱۲۶**.
5. **OOS باید ≥ ۰ باشد** برای هر کاندیدی که پیشنهاد می‌شود.
6. **`open_end ≤ 1`** (تست `test_basket_closes_other_open_legs`).
7. ستینگ‌ها باید `sm.parse_opts(payload)` را بدون خطا رد کنند (بازه‌ها در §۳).
8. هیچ تنظیمی از `src/trade_mcp/motors.py` (شبکه/PTQ) — بیرون از دامنه.

---

## ۵) نتیجهٔ فعلی که باید بهترش کنید (نقطهٔ شروع)

ورودی V3/V4 (`arm_lo=0.6, m1_tangle_atr=0.3, max_basket_bars=20,
gap_bars=[1,3,6], widen_atr=0.25, space_atr=0.6, max_run_atr=4.0,
one_basket_per_leg=True, leg_rules=["colour"]*4, lot_mode="flat", lots=0.02`):

| معیار | مقدار |
|---|---|
| ۷ ماه | +۱,۷۰۸$ (با `use_stop` +۱,۷۸۱$) |
| IS | +۱,۴۱۲$ · **OOS +۲۹۶$** |
| معاملات / سبد | ۱,۶۱۸ / ۹۳۵ (میانگین ۱.۷ لگ) |
| PF | 1.115 · نرخ برد ۳۵.۳٪ |
| روز معاملاتی | ۱۵۴ (حداقل مجاز ۱۲۶) |
| بدترین ماه | مهر −۸۵۵$ (PF 0.562) |
| بدون زوج دم | +۸,۲۳۷$ · زوج دم −۶,۴۵۶$ |

**اثر لات (اندازه‌گیری‌شده، خرداد):** `flat 0.02` → ۹۶۸$ · `ladder 0.06→0.01` → **۲,۵۵۰$**
· `rescue` (max_legs=6) → ۴۸۴$ (این نسخهٔ rescue در عمل لگ جدید نمی‌گیرد؛
باید اصلاح/تنظیم شود) · `basket_sl_atr=1.5` → ۱,۱۵۰$.

گرید قاعده‌های خروج (ورودی ثابت، ۷ ماه) — نتیجه: **`colour` برنده است**:
`ema2_close` −۸۱۸$ · `trail_atr 1.5` −۱,۱۲۷$ · `tp 2/sl 1.5` −۱,۵۸۰$ ·
`grad_flip` −۲۴۳$ · `m1_colour` −۵۴$ · `time_stop 12` +۲۴۸$ · `lock_atr 2.5`
+۴۹۹$ (پس از رفع باگ؛ خام +۵,۹۹۴$ که **مصنوعی** بود).

---

## ۶) کاری که باید بکنید (ترتیب پیشنهادی)

### فاز A — استپ‌های باز شدن (بدون تغییر لات)
- `gap_bars` کندشونده: `(1,2,4) (1,3,6) (2,4,8) (2,5,9) (3,8,15)`؛
- آستانه‌های `widen_atr` / `space_atr` / `max_run_atr` / `max_basket_bars`؛
- `profit_gate` روشن/خاموش؛ `m1_leg_trigger` روشن/خاموش؛
- `max_legs` ۲…۸؛ `one_basket_per_leg` و `rearm_bars`.
معیار پذیرش: OOS ≥ ۰، روز ≥ ۱۲۶، `open_end ≤ ۱`.

### فاز B — لات متغیر و نجات‌دهنده
- `lot_mode` = flat/ladder/rescue؛ بازهٔ `lot_min..lot_max` (۰.۰۱…۰.۰۶)؛
- نردبان‌های نزولی و **مقایسه‌شان با ثابت** (هر دو باید با یک ورودی سنجیده شوند)؛
- نسخهٔ «rescue» را طوری تنظیم کنید که واقعاً لگ اضافه کند: `profit_gate=False`,
  `max_legs` ۴…۸، `rescue_min_gain_atr` ۰…۰.۵، `lot_max` ۰.۰۴…۰.۰۶؛
- **هشدار ریسک**: نردبان نزولی وزنی است (۰.۰۶ در لگ اول). هر نتیجه را **همراه با
  حداکثر زیان سبد** (MDD سبد، بدترین ماه) گزارش کنید، نه فقط سود.

### فاز C — استپ‌های خروج/نجات
- `basket_sl_atr` (۰، ۱، ۱.۵، ۲، ۳، ۵) — اثر روی MDD و بدترین ماه؛
- ترکیب `basket_sl_atr` با `lock_atr` و `trail_atr`؛
- پیشنهاد «استپ نجات»: اگر سبد ۲+ لگ دارد و معلوم شد روند شکسته (مثلاً رنگ
  عوض شد یا H1 خلاف شد) سبد کامل بسته شود، حتی پیش از تقاطع.

### فاز D — گزارش
جدول کامل ماه‌به‌ماه **برای همهٔ کاندیدهای پذیرفته‌شده** (ستون‌ها همان §۷).

---

## ۷) قالب گزارش اجباری (هر بهینه‌سازی)

جدول ماه‌به‌ماه با این ستون‌ها (ملاک: روز بسته‌شدن معامله):

| ماه | معامله | برد/باخت | نرخ برد٪ | سود ناخالص | ضرر ناخالص | خالص$ | PF | میانگین R | MDD | بهترین | بدترین | روز معاملاتی |
|---|---|---|---|---|---|---|---|---|---|---|---|---|

و بعد از جدول: IS، OOS، روزها در برابر ۱۵۷ (درصد)، بدترین ماه، بدون زوج دم،
تعداد `open_end`، و **کدام رفتار** (نه کدام عدد) باعث بهبود شد.

---

## ۸) روش اجرا که در محیط لوکال گیر نمی‌کند

**اصل:** هر (کاندید × ماه) = یک پردازش جدا. یک ماه در حافظه، بعد `free_months()`.
این کار «RAM سقوط‌کرده / کندی / ترجیح مصرف حافظه» را در محیط‌های ۲ هسته‌ای و ۳–۸
گیگابایتی حذف می‌کند.

### ۸.۱ اسکلت اجرا (کارگر تک‌ماه)
```python
# /opt/eval_b4.py
import json, sys
sys.path.insert(0, "src"); sys.path.insert(0, "scripts")
import engine_eval as E
from trade_mcp import scalp_motor as sm
from trade_mcp import scalp_m1_basket4 as B4

def one(job, month):
    ticks = E.month_ticks(month)
    m2 = sm.build_bars(ticks, int(job.get("m2_sec", 120)))
    o = sm.parse_opts(E.payload_for({}))
    r = B4.run_b3(m2, o, B4.parse_b3(job.get("over") or {}), ticks=ticks)
    s = r["summary"]; nt = B4.summary_no_tail(r)
    return {"month": month, "summary": s, "no_tail": nt,
            "days_exit": len({int(x["exit_ts"] // 86400) for x in r["legs"]})}

if __name__ == "__main__":
    print("RESULT " + json.dumps(one(json.loads(sys.argv[1]), sys.argv[2]), ensure_ascii=False))
```
> ماژول ۴ همان API ماژول ۳ را دارد (`parse_b3`, `run_b3`, `summary_no_tail`,
> `run_b2`/`parse_b2` دست‌نخورده)؛ فقط چند کلید لات/استپ اضافه شده است.

### ۸.۲ اجرای موازی و safety
```python
from concurrent.futures import ThreadPoolExecutor
import subprocess, sys, json

def call(job, month):
    p = subprocess.run([sys.executable, "/opt/eval_b4.py", json.dumps(job), month],
                       capture_output=True, text=True, timeout=900)
    for ln in p.stdout.splitlines():
        if ln.startswith("RESULT "):
            return json.loads(ln[7:])
    raise RuntimeError(p.stdout[-1500:] + p.stderr[-1500:])

def run_job(job, months, workers=2):          # workers = تعداد هستهٔ آزاد
    with ThreadPoolExecutor(max_workers=workers) as ex:
        fs = [ex.submit(call, job, m) for m in months]
        return {f.result()["month"]: f.result() for f in fs}
```
- `timeout=900` ثانیه برای هر ماه (اندازه‌گیری ما: ۲–۵ ثانیه برای basket؛ ۱۳۵
  ثانیه برای `run_payload` کامل).
- هیچ‌وقت دو ماه را در یک پردازش نگه ندارید؛ `E.free_months()` بعد از هر ماه.
- اگر ۳ هسته ندارید، `workers=2` بگذارید؛ بیشترش RAM را می‌خورد و swap می‌کند.

### ۸.۳ دمای سرد / ادامه‌پذیری
- نتیجهٔ هر کاندید را **فوراً** به JSONL اضافه کنید (`open(...,"a")`) تا با قطع
  شدن، کار از دست نرود.
- جست‌وجو را به صورت **فهرست خطی کاندیدها** بنویسید، نه حلقهٔ تودرتو؛ هر خط را
  جداگانه اجرا کنید. این‌طور با یک `for` در bash هم می‌شود از سر گرفت.
- **گرید را بیش از ~۲۰ کاندید در یک اجرا نکنید**؛ هر دسته را جدا ذخیره کنید.

### ۸.۴ اگر `pytest` نصب نیست
تست‌ها را با یک استاب ساده اجرا کنید:
```python
import sys, types
m = types.ModuleType("pytest"); m.importorskip = lambda name: None
m.skip = lambda msg="": (_ for _ in ()).throw(RuntimeError("SKIP " + msg))
sys.modules["pytest"] = m
```
تست‌های موجود: `docs/scalp-review/test_m1_basket_trigger.py` (۵ تست) و
`test_m1_basket_exits.py` (۶ تست) — هر ۱۱ باید پاس شوند.

### ۸.۵ خطاهای رایج که وقت می‌گیرند (از قبل حل شده‌اند)
| مشکل | راه‌حل |
|---|---|
| `Bar` از `trade_mcp.candle_replay` نیست | `from trade_mcp.scalp_motor import Bar` |
| `opt_scalp_settings.py final --payload` | باید `{"payload":{...}}` باشد؛ و `eval` سوییچ `--payload` ندارد |
| `entry_mode` | فقط `gap_pullback, pullback, widen` |
| `run_payload` ماه‌ها | کلید `best` ندارند؛ لگ‌های legacy ممکن است `"usd"` نداشته باشند ⇒ `.get("usd",0.0)` |
| `sparse-checkout` | `--no-cone` و `/` اولیه |
| کندل M1 خطی | هیچ‌وقت بدون `ticks` استفاده نکنید؛ سری M1 مصنوعی نتایج را باد می‌کند |
| اسپرد اندازه‌گیری‌نشده | گارد `spread_mode=="measured" and any(b.spread>1e-9 ...)` |

---

## ۹) دام‌هایی که باید بشناسید (وگرنه نتیجه‌تان مصنوعی می‌شود)

1. **لگ بازِ قفل‌شده**: هر قاعده‌ای که لگ غیرآخر را بی‌نهایت باز نگه دارد، سود
   مصنوعی می‌سازد (در R53 گرید `lock_atr` خام +۵,۹۹۴$ داد و پس از اصلاح
   `basket_end` به +۴۹۹$ و OOS −۳۵۷ افتاد). **همیشه `open_end ≤ ۱` را چک کنید.**
2. **لات بالا = سود بالا؟** نردبان نزولی با ۰.۰۶ در لگ اول، سود را ۲.۶ برابر می‌کند
   ولی ریسک را هم؛ هر عدد را کنار MDD و بدترین ماه بگذارید.
3. **فیت یک ماه**: در R52 ستینگی که خرداد را به ۱,۲۶۳$ برد، ۶ ماه دیگر جمعاً
   −۱,۴۰۸$ شد. **رد کنید.**
4. **زوج دم**: لگ آخر هر سبد چندلگی تا تقاطع می‌ماند. این ۹۳۵ معامله −۶,۴۵۶$ داده‌اند
   در برابر +۸,۲۳۷$ لگ‌های غیرآخر. هر بهبودی باید «بدون زوج دم» را هم گزارش کند.
5. **نگاه به آینده**: ورود/لگ جدید فقط روی بازِ کندل بعد؛ خروج روی بستهٔ کندل
   یا برخورد قیمت داخل کندل. هیچ شرطی از کندل بسته‌نشده استفاده نکند.

---

## ۱۰) تحویل نهایی

1. JSON کاندیدهای برنده + جدول ماه‌به‌ماه هر کدام (قالب §۷).
2. توضیح **کدام رفتار** بهتر شد (مثلاً «لگ‌های ۳+ فقط با فاصلهٔ ۹ کندل و لات
   نجات‌دهنده، یا استپ سبد ۲ ATR»)، با عدد IS/OOS.
3. یک `test_*.py` برای هر رفتار جدید (حداقل: لگ نجات‌دهنده واقعاً لات > lot_min
   می‌گیرد؛ `basket_sl_atr` همهٔ لگ‌ها را می‌بندد؛ لات همیشه در [lot_min, lot_max]).
4. اگر چیزی بهتر نشد، همین را صریح بگویید و «چرا» را با عدد نشان دهید.
