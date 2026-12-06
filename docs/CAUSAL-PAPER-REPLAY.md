# چرخهٔ paper آفلاین و علّی برای Gold/XAUUSD

این مسیر برای پژوهش روی فایل محلی ساخته شده است، نه برای اتصال جدید به MT5 و نه
برای ارسال سفارش. در این مرحله **OpenCode در scope نیست**؛ تابع تصمیم‌گیری با
`decision_fn` تصمیم مدل فعلی را دریافت می‌کند و فقط همان تصمیم ثبت‌شده را روی
دادهٔ بعدی ارزیابی می‌کند.

ماژول اصلی:

```text
src/trade_mcp/causal_replay.py
scripts/run_causal_paper_replay.py
```

## قرارداد علّی

برای هر چرخه:

1. یک `cutoff` از خود داده انتخاب می‌شود.
2. callback مدل فقط context ساخته‌شده از رکوردهای قبل یا مساوی cutoff را می‌بیند.
3. مدل `buy`، `sell` یا `wait`، حد ضرر، هدف، horizon، حجم و نسخهٔ skill را برمی‌گرداند.
   مدل entry price نمی‌فرستد؛ entry باید بعداً از رکورد بعدی خوانده شود.
4. بعد از ثبت تصمیم، اولین tick بعدی با ask برای buy و bid برای sell به‌عنوان entry
   paper استفاده می‌شود. در M1، اولین bar بعدی با open استفاده می‌شود.
5. فقط پس از entry رکوردهای بعدی برای خروج خوانده می‌شوند.
6. تا بسته‌شدن یا censor شدن همان paper position، چرخهٔ دیگری شروع نمی‌شود.
7. خلاصهٔ outcomeهای قبلی، که تا cutoff معلوم بوده‌اند، به context چرخهٔ بعدی
   داده می‌شود تا مدل بتواند skill/پارامتر را ارزیابی کند؛ outcomeهای آینده هرگز در
   تصمیم جاری نیستند.

گزارش همیشه این پرچم‌ها را نگه می‌دارد:

```json
{
  "execution_authorized": false,
  "profitability_proven": false,
  "source": {"synthetic_rows_generated_by_replay": false, "bid_ask_guessed": false},
  "protocol": {
    "future_hidden_during_decision": true,
    "future_read_after_decision_only": true,
    "live_orders": false
  }
}
```

## تفاوت tick و M1

### tick

CSV/JSON/JSONL باید برای هر ردیف timestamp واقعی، `bid` و `ask` داشته باشد. loader:

- ترتیب را الزام می‌کند؛ sort یا deduplicate نمی‌کند؛
- timestamp بدون timezone را رد می‌کند؛
- quote جدید یا spread جدید اختراع نمی‌کند؛
- entry و خروج را روی quote مشاهده‌شده ثبت می‌کند؛ اگر بین دو quote جهش رخ دهد،
  قیمت stop/target به‌صورت مصنوعی جایگزین نمی‌شود.

این مسیر برای tickهای ثانیه‌ای ۸ تا ۹ روزهٔ کاربر، در صورت کامل و مرتب‌بودن فایل،
مبنای دقیق‌تر است.

نمونهٔ JSONL:

```json
{"time_ms": 1790000000000, "bid": 3350.12, "ask": 3350.32}
{"time_ms": 1790000001000, "bid": 3350.15, "ask": 3350.35}
```

### M1

M1 حداقل به `time` یا `timestamp` واقعی و `open`, `high`, `low`, `close` نیاز دارد.
`spread` اگر در فایل هست حفظ می‌شود، اما از آن ask مصنوعی ساخته نمی‌شود. اگر
`bid` و `ask` واقعیِ open نیز موجود باشند، برای entry استفاده می‌شوند؛ در غیر این
صورت entry با `open` و با برچسب `next_m1_bar_open_no_bid_ask` ثبت می‌شود.

در یک کندل M1 که هم stop و هم target لمس شده باشد، ترتیب intrabar معلوم نیست و
نتیجه `ambiguous_intrabar_path` می‌شود؛ موتور حدس نمی‌زند. خروج M1 با OHLC
`bar_bound_not_intrabar_quote` است و نباید با fill دقیق tick اشتباه شود. برای
نتیجهٔ quote-based، tick را بر M1 مقدم بدانید.

### قالب‌های CSV و timezone

loader همان شکل‌های ممیزی‌شدهٔ Gold branchها را می‌پذیرد: CSV دارای header مانند
`time,open,high,low,close,tick_volume` یا export متاتریدر با
`<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>`؛ headerهای دارای BOM و delimiter
تب/semicolon هم خوانده می‌شوند. CSV بدون header در شکل
`timestamp,open,high,low,close[,volume]`، شکل انتخابی
`epoch,iso,open,high,low,close[,volume]`، و شکل `date,time,open,high,low,close`
نیز فقط وقتی تشخیص آن قطعی باشد پذیرفته می‌شود.

- epoch عددی در ستون `time`/`timestamp` ثانیه و در `time_ms`/`time_msc`
  میلی‌ثانیه است؛ این قرارداد از نام field می‌آید، نه از مقدار حدس‌زده‌شده.
- timestamp متنیِ دارای `Z` یا offset استفاده می‌شود. timestamp بی‌منطقه، از
  جملهٔ broker wall-clock متاتریدر، پیش‌فرضاً رد می‌شود.
- نامی مثل `time_utc` به‌تنهایی اثبات UTC نیست. فقط پس از بررسی metadata منبع،
  timezone را صریح بدهید؛ برای نمونه `--naive-timezone +02:00` یا
  `--naive-timezone Europe/Helsinki`. اگر timezone/DST یا semantics بروکر معلوم
  نیست، loader باید متوقف شود و نباید replay اجرا شود.
- برای archive چندتکه، `--data` می‌تواند directory باشد. فقط فایل‌های مطابق
  `--file-pattern` خوانده می‌شوند؛ segmentها بر اساس نخستین timestamp مرتب
  می‌شوند، overlap/duplicate رد می‌شود و هیچ rowی deduplicate نمی‌شود.

مثال بررسی/اجرا، بدون تعیین timezone ناشناخته:

```bash
# epoch/offsetدار یا tick JSONL — بدون تفسیر wall-clock
.venv/bin/python scripts/paper_session.py init \
  --data data/xauusd_m1_year.csv --mode m1

# فقط بعد از تأیید broker timezone در metadata/اکسپورت:
.venv/bin/python scripts/paper_session.py init \
  --data data/xauusd_m1_year.csv --mode m1 \
  --naive-timezone Europe/Helsinki

# tick archiveهای چندفایلی؛ pattern را به نام واقعی archive محدود کن
.venv/bin/python scripts/paper_session.py init \
  --data logs --file-pattern 's1_ticks_XAUUSD_i_*.jsonl' --mode tick
```

قرارداد loader در state session ذخیره می‌شود و در `next`/`decide` باید عیناً
حفظ شود؛ بنابراین تغییر ناخواستهٔ timezone یا glob وسط replay ممکن نیست.

### ساعت بازار و فاصله‌های بدون رکورد

فاصلهٔ زمانی بین دو ردیف M1 را نباید به‌عنوان «کندل گمشدهٔ قابل‌پرکردن» دید.
در فایل سه‌ماههٔ پیوست، از خود timestampها این الگوها دیده می‌شود:

- در `15` مورد فاصله از جمعه به یکشنبه رسیده و هیچ ردیف شنبه وجود ندارد؛ این
  الگوی تعطیلی آخرهفته است.
- در `64` مورد فاصله در همان روز رخ داده؛ الگوی پرتکرار UTC از `21:54` تا
  `23:05` است، با چند بازهٔ متفاوت (`20:54` تا `22:05` و دو بازهٔ کوتاه‌تر).
- این‌ها در `context.observed_market_gaps` و
  `report.source.market_gap_audit` ثبت می‌شوند. هیچ bar بینشان ساخته نمی‌شود.

این مشاهده با تعطیلی روزانه و شنبه/یکشنبهٔ نماد Alpari سازگار است، اما ساعت دقیق
به نماد، timezone سرور و DST بروکر وابسته است؛ بنابراین کد این الگوی مشاهده‌شده
را به‌عنوان تقویم universal برای همهٔ حساب‌های Alpari hardcode نمی‌کند. تا وقتی
metadata session خود نماد تأیید نشده، هر عبور از gap در fill M1، gap-through
stop/target یا horizon به‌صورت `unresolved` باقی می‌ماند، نه سود یا زیان ساختگی.

## context مدل

پیش‌فرض، بعد از warm-up سه‌ساعته، contextهای بستهٔ ۵، ۱۵، ۶۰ و ۱۸۰ دقیقه‌ای را
از lookback سه‌ساعته می‌سازد. کندل در حال تشکیل یا bucket ناقص M1 وارد context
نمی‌شود. هر window شامل OHLC مشتق‌شده از رکورد واقعی، تعداد رکورد، زمان اولین و
آخرین مشاهده و آمار جهت/range است.

این resampling با ابزارهای Gold branchها یکی نیست: اینجا boundary و prefix در
خود replay enforce می‌شود و callback به کل آرشیو دسترسی ندارد. منطق‌های
`TickMomentum` و `tick_cash_replay` شاخه‌های دیگر به‌عنوان مرجع ممیزی بررسی شدند،
اما برای این loop جدید به‌صورت خودکار reuse نشده‌اند؛ آن‌ها یا signal-only
هستند یا فرض‌های cash/next-quote خاص خود را دارند.

## اجرای اصلی: تصمیم‌گیری مرحله‌به‌مرحله توسط همین مدل

این روش اصلی مورد نظر پروژه است. داده را کاربر می‌دهد؛ `init` فقط اولین context
گذشته را چاپ می‌کند. مدل فعلی آن را می‌خواند و با `decide` تصمیم paper را ثبت
می‌کند. همان command outcome معامله و context چرخهٔ بعد را چاپ می‌کند. بنابراین
هیچ فایل تصمیم از پیش ساخته‌شده لازم نیست و مدل به آینده دسترسی ندارد.

```bash
# یک‌بار برای هر فایل داده
.venv/bin/python scripts/paper_session.py init \
  --data data/xauusd_ticks.jsonl \
  --state logs/xauusd-paper-session.json \
  --mode tick

# بعد از اینکه مدل فعلی context خروجی را بررسی کرد، تصمیم همان چرخه ثبت می‌شود
.venv/bin/python scripts/paper_session.py decide \
  --data data/xauusd_ticks.jsonl \
  --state logs/xauusd-paper-session.json \
  --decision-json '{"action":"wait","skill_version":"gold-v0"}'
```

در خروجی `decide`، `outcome` معاملهٔ قبلی و `next_context` چرخهٔ بعدی می‌آید.
این دستور با دادهٔ بعدی فقط برای ارزیابی همان تصمیم کار می‌کند؛ سفارش MT5 یا
OpenCode در آن وجود ندارد. اگر session قطع شود، state محلی ادامهٔ همان prefix و
همان input fingerprint را نگه می‌دارد و تغییر فایل داده را رد می‌کند.

داده و state عمداً در `data/` و `logs/` نگه داشته می‌شوند و وارد Git نمی‌شوند.

### حالت batch برای بازپخش تصمیم‌های از قبل ثبت‌شده

برای آزمایش آفلاین یک لیست تصمیم chronological هم ممکن است، اما این حالت مسیر
اصلی تعامل مدل نیست. تصمیم‌ها باید بعد از دیدن context همان چرخه ساخته شده باشند؛
ساختن آن‌ها با نگاه‌کردن به کل آینده، آزمایش را باطل می‌کند.

`decisions.jsonl` نمونه (ثبت `context_sha256` اختیاری ولی برای اتصال تصمیم به
همان prefix توصیه‌شده است):

```json
{"cycle_index": 1, "context_sha256": "sha256-of-the-exact-context", "decision": {"action": "wait", "skill_version": "gold-v0", "rationale": "context is mixed"}}
{"cycle_index": 2, "decision": {"action": "buy", "stop_loss": 3346.8, "take_profit": 3354.2, "horizon_seconds": 900, "volume": 1, "skill_version": "gold-v0"}}
```

اجرای replay:

```bash
.venv/bin/python scripts/run_causal_paper_replay.py \
  --data data/xauusd_ticks.jsonl \
  --decisions data/decisions.jsonl \
  --mode tick \
  --symbol XAUUSD \
  --warmup-minutes 180 \
  --lookback-minutes 180 \
  --max-cycles 100
```

برای فایل M1:

```bash
.venv/bin/python scripts/run_causal_paper_replay.py \
  --data data/xauusd_m1.jsonl \
  --decisions data/decisions.jsonl \
  --mode m1
```

`--cash-multiplier` فقط وقتی مجاز است که مقدار واقعی قرارداد از metadata/دادهٔ
کاربر آمده باشد. بدون آن گزارش `price_pnl` را در واحد قیمت × حجم می‌دهد و ادعای
سود دلاری نمی‌کند. کارمزد، swap، slippage و conversion تاریخی اختراع نمی‌شوند.

## پیش از نتیجه‌گیری

- فایل واقعی tick/M1 روی سیستم کاربر موجود است، اما تا وقتی همان فایل به محیط
  اجرای این branch attach/copy نشود، هیچ cycle یا نتیجهٔ سود/زیان واقعی اجرا نشده
  است؛ تست‌های repository فقط synthetic unit test هستند.
- نتیجهٔ یک روز یا یک آرشیو کوچک evidence سودآوری نیست. باید تصمیم‌ها از قبل
  version شوند، walk-forward روی بازه‌های پی‌درپی اجرا شود، censor و ambiguity
  جدا بمانند و هزینه‌های واقعی قرارداد بعداً با metadata معتبر اضافه شوند.
- مسیر bridge، `propose_order` و `confirm_proposal` این پژوهش را اجرا نمی‌کنند و
  برای paper replay نباید فعال شوند.
