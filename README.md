# trade-mcp

**MetaTrader 5 ↔ OpenCode (و هر کلاینت MCP دیگر) — بدون پایتون ویندوزی و بدون دردسر Wine.**

یک سرور MCP پایتونی که روی لینوکس اجرا می‌شود، از طریق یک سوکت TCP با یک اکسپرت MQL5
داخل خود متاتریدر حرف می‌زند و ابزارهای آماده‌ی تحلیل، ریسک و اجرای سفارش را به مدل می‌دهد.

```
        Ubuntu / Linux (native)                        Wine یا Windows (هر جا که MT5 هست)
┌───────────────────────────────┐            ┌──────────────────────────────────────┐
│  OpenCode (مدل AI)            │            │  MetaTrader 5                        │
│        │  MCP (stdio)         │            │    └── TradeMCPConnector.mq5  (EA)   │
│  trade-mcp server             │  TCP/JSON  │          ↕ Market Watch / OrderSend   │
│    ├── analysis (indicator)   │◄──────────►│  broker feed (XAUUSD, ...)           │
│    ├── risk / position size   │ 8787       │                                      │
│    └── journal (SQLite)       │            │                                      │
└───────────────────────────────┘            └──────────────────────────────────────┘
```

## چرا این ساختار؟ (پاسخ به مشکل Wine)

پکیج رسمی `MetaTrader5` برای پایتون یک DLL ویندوزی را صدا می‌زند؛ برای همین مجبور می‌شوی
پایتون را هم زیر Wine ببری و بعد با نسخه‌ی Wine، مسیر فایل‌ها، پورت‌ها و کرش‌های ترمینال
بجنگی. این پروژه آن وابستگی را حذف می‌کند:

| بخش | کجا اجرا می‌شود | چرا |
|---|---|---|
| پایتون، MCP، تحلیل، ژورنال | لینوکس بومی | سریع، قابل دیباگ، قابل تست |
| دسترسی به بازار و `OrderSend` | داخل خود ترمینال MT5 (هر جا که هست) | تنها جایی که API متاتریدر وجود دارد |
| ارتباط دو طرف | سوکت TCP + JSON خط‌به‌خط | پایدار، بدون WebRequest/whitelist، بدون DLL |

`WebRequest` لازم نیست (پس نیازی به لیست سفید URL نیست) و `Socket*` در MQL5 نیازی به
اجازه‌ی اضافی ندارد.

## چه چیزی داخلش هست

```
trade-mcp/
├── src/trade_mcp/
│   ├── server.py        # ۱۸ ابزار MCP + ۲ پرامپت آماده
│   ├── analysis.py      # تحلیل مولتی‌تایم‌فریم + سناریوی قیمت‌خورده
│   ├── indicators.py    # EMA/RSI/ATR/ADX/Bollinger/Donchian/Swing (بدون numpy)
│   ├── risk.py          # حجم بر اساس ریسک، اعتبارسنجی سفارش، گاردها
│   ├── execution.py     # جریان دو مرحله‌ای: propose → تأیید انسان → اجرا
│   ├── store.py         # ژورنال SQLite (پیشنهادها، معاملات، یادداشت‌ها)
│   └── bridge/          # سرور سوکت + کلاینت + بک‌اند mock
├── mt5-connector/
│   └── TradeMCPConnector.mq5   # اکسپرت متاتریدر
├── docs/                # نصب، OpenCode، معماری، پروتکل + گزارش ممیزی استاپ امیر
├── scripts/amir_stop_loss_auditor.py   # موتور تشخیصی ۶۰-فیچر استاپ/تایمزون/پیوت
├── scripts/optimized_sl_engine.py      # موتور استاپ مستقل V2.1 (فراکتال تأییدشده علّی + دو سقف)
├── scripts/portfolio_risk_engine_v3.py # موتور ریسک پورتفولیو V3 (بدون Hard SL، ماتریس ۵۴تایی)
├── scripts/basket_auditor.py           # ممیزی تشخیصی سبدهای Amir (بدون سیگنال/استاپ)
├── scripts/entry_shadow_replay.py      # فیچرهای علّی ورود + Cohort + Walk-Forward
├── scripts/amir_optimized_risk_engine.py       # موتور سبد/TP/Tail ارسالی کاربر (منطق verbatim)
├── scripts/amir_optimized_engine_backtest.py   # ریپلی علّی آن روی دیتای Amir + Optimized
├── scripts/independent_exit_engine.py        # ۴ فاز مستقل خروج + شبکهٔ ۳۴٬۵۶۰ ترکیبه (رد)
├── docs/INDEPENDENT-EXIT-ENGINE-FA.md       # نتیجهٔ صادقانهٔ مستقل خروج
├── forward_test/                           # PREREGISTRATION v1.0 (STOP) + v2.0 (shadow 5/5)
└── docs/FORWARD-TEST-PREREG-FA.md          # گزارش پیش‌ثبت، هش‌ها و حكم توقف
├── ReportHistory-amir.csv + history/   # دیتای واقعی ۳٬۱۵۶ معامله + کندل M1 (Sep–Dec 2026)
├── results/             # خروجی CSV/JSON کامل ممیزی و بک‌تست استاپ (تک‌تک معاملات)
├── examples/opencode.jsonc
└── tests/               # ۱۰۴ تست، کامل آفلاین
```

## ممیزی استاپ‌های امیر (Diagnostic Engine)

برای راستی‌آزمایی فرضیات برنچ‌های قبلی روی دیتای واقعی (`ReportHistory-amir.csv` + `history/`):

```bash
pip install pandas numpy
python3 scripts/amir_stop_loss_auditor.py                 # گزارش کامل فارسی
python3 scripts/amir_stop_loss_auditor.py --mode mock     # تست ساختگی
python3 scripts/amir_stop_loss_auditor.py --out-dir results
```

نتیجهٔ خلاصه: **۰/۳٬۱۵۶ معامله دارای S/L** (خروج ۷۹٫۹٪ سبدی هم‌زمان)، آفست بروکر **UTC+3 (سپ–اکت) / UTC+2 (نو–دس)** با تطابق **۱۰۰٪ ماهانه**، و **۰ مورد Stop Hunt واقعی**.
جزئیات و جداول: [docs/AMIR-STOP-LOSS-AUDIT-FA.md](docs/AMIR-STOP-LOSS-AUDIT-FA.md).

موتور استاپ مستقل ۳ لایه (پیوت M15 علّی + سقف ریسک کالیبره + استاپ زمانی ۴۵ دقیقه):

```bash
python3 scripts/optimized_sl_engine.py --calibrate
python3 scripts/optimized_sl_engine.py --max-risk 170 --time-limit 45 --spread-pips 3
```

نتیجهٔ علّی V1: سقف ۶۵ پیپ ۶۴٪ معاملات را قطع می‌کند (PF=1.56)؛ سقف کالیبرهٔ ۱۷۰ پیپ → PF=3.06. عدد PF=22.28 فراکتال V1 ناشی از باگ «استاپ سمت اشتباه» در ۳۴٫۹٪ معاملات بود.
**V2.1 (فراکتال تأییدشدهٔ سمت‌درست + سقف ۱۷۰/۳۰۰ + ۴۵ دقیقه): PF=0.89 → آمادهٔ لایو نیست.**
جزئیات: [docs/OPTIMIZED-SL-ENGINE-FA.md](docs/OPTIMIZED-SL-ENGINE-FA.md) و [docs/OPTIMIZED-SL-ENGINE-V2.1-FA.md](docs/OPTIMIZED-SL-ENGINE-V2.1-FA.md).

**V3 (موتور ریسک پورتفولیو بدون Hard SL: توقف زمانی مشروط + سقف دراو سبد + سقف هم‌زمان):**
```bash
python3 scripts/portfolio_risk_engine_v3.py --time 45 --loss-threshold 40 --cap 3000 --max-concurrent 10
python3 scripts/portfolio_risk_engine_v3.py --matrix --out-dir results/v3
```
نتیجهٔ صادقانه: بهترینِ ۵۴ ترکیب `PF=1.22 / +$14,414` و پیکربندی پیش‌بینی‌شده `PF=0.92 / -$5,167` — **هیچ‌کدام از Amir بدون S/L (`PF=1.91 / +$53,066`) بهتر نیست**؛ فیلتر Layer-4 و اتصال لایو اجرا نشدند.
جزئیات: [docs/PORTFOLIO-RISK-ENGINE-V3-FA.md](docs/PORTFOLIO-RISK-ENGINE-V3-FA.md).

**فاز تشخیصی بعدی (هر دو روش آزمایش شد):**
```bash
python3 scripts/basket_auditor.py        # ۱٬۲۳۵ سبد، ۱۰۰٪ تک‌جهته، ۹۸٫۱٪ برنده، خروج در +$9.5 شناور (AUC=0.977)
python3 scripts/entry_shadow_replay.py   # Cohort + Walk-Forward؛ F1: +$54,946 / PF 2.13 / ۴/۴ ماه >1.66
```
سبدهای Amir **برداشت سود تک‌جهته**اند (نه حد ضرر)؛ تنها فیلتر ورود معتبر `~H1_aligned & n_same_dir_open>=1` است، با برتری متواضع و بدون مجوز لایو.
جزئیات: [docs/BASKET-AUDIT-FA.md](docs/BASKET-AUDIT-FA.md) و [docs/ENTRY-SHADOW-REPLAY-FA.md](docs/ENTRY-SHADOW-REPLAY-FA.md).

**تست موتور OptimizedRiskEngine ارسالی روی هر دو دیتا (Amir ۳٬۱۵۶ + GS-confirmed ۱٬۳۲۹):**
```bash
python3 scripts/amir_optimized_engine_backtest.py --sensitivity
```
Tail SL و پارامتر مردهٔ DD cap در هر دو دیتا مخرب/غیرفعال؛ Basket TP فقط روی کتاب بدون فیلتر Amir برنده است و با ورودی بهینهٔ GS معکوس می‌شود؛ تنها ترکیب پایدار `validated_f1` + خروج طبیعی است.
جزئیات: [docs/AMIR-OPTIMIZED-ENGINE-FA.md](docs/AMIR-OPTIMIZED-ENGINE-FA.md).

## نصب سریع (۵ دقیقه)

```bash
git clone https://github.com/enigmafarsco-lang/trade-mcp.git
cd trade-mcp
ls pyproject.toml        # باید وجود داشته باشد؛ اگر نبود: git pull origin main

python3 -m venv .venv
.venv/bin/pip install -e .

# ۱) تست بدون متاتریدر (داده‌ی ساختگی):
.venv/bin/trade-mcp --mock doctor
.venv/bin/trade-mcp --mock serve        # همین را OpenCode اجرا می‌کند

# ۲) اتصال واقعی به MT5:
cp .env.example .env                    # و مقادیر را تنظیم کن
.venv/bin/trade-mcp doctor              # منتظر اتصال EA می‌ماند
```

> اگر `pip install -e .` گفت *"does not appear to be a Python project"* یعنی کلون قدیمی
> است: `git checkout main && git pull` و دوباره نصب کن.

اگر `doctor` همه‌چیز را `[ OK ]` داد، آماده‌ای. اگر نه، بخش
[عیب‌یابی](docs/SETUP-LINUX-MT5.md#عیبیابی) را ببین.

## اکسپرت را در متاتریدر نصب کن

1. فایل `mt5-connector/TradeMCPConnector.mq5` را در
   `MQL5/Experts/` ترمینال (از منوی MT5: `File → Open Data Folder`) کپی کن.
2. در MetaEditor کلید `F7` (Compile) — باید بدون خطا کامپایل شود.
3. در MT5 یک چارت باز کن و از پنجره‌ی Navigator اکسپرت را روی چارت بکش.
4. تیک **Allow Algo Trading** را بزن (در تنظیمات اکسپرت و دکمه‌ی AutoTrading در نوار ابزار).
5. تب **Experts** باید بنویسد: `[trade-mcp] connected to 127.0.0.1:8787`.

جزئیات و مشکلات رایج: [docs/SETUP-LINUX-MT5.md](docs/SETUP-LINUX-MT5.md).

## وصل کردن به OpenCode

```bash
# خودکار (فرمت درست نسخه‌ی نصب‌شده را خودش می‌نویسد):
opencode mcp add trade --env TRADE_MCP_ALLOW_TRADING=false \
  -- /مسیر/کامل/trade-mcp/.venv/bin/trade-mcp serve

opencode mcp list          # باید trade را connected ببینی
```

یا دستی در `opencode.json` پروژه (نمونه‌ی کامل: [examples/opencode.jsonc](examples/opencode.jsonc)):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "trade": {
      "type": "local",
      "command": ["/home/USER/trade-mcp/.venv/bin/trade-mcp", "serve"],
      "environment": {
        "TRADE_MCP_ALLOW_TRADING": "false",
        "TRADE_MCP_SYMBOL": "XAUUSD"
      }
    }
  }
}
```

> نسخه‌های جدید OpenCode نام سرورها را زیر `mcp.servers` می‌خواهند. هر دو شکل در
> [docs/OPENCODE.md](docs/OPENCODE.md) آمده است.

در OpenCode:

```
/trade:gold_session_briefing XAUUSD
```

یا مستقیم:

> «طلا را در M15 و H1 و H4 بررسی کن، سناریوی معاملاتی با حد ضرر و دو هدف بده و
> حجم را بر اساس ۰.۵٪ ریسک حساب حساب کن.»

## ابزارهایی که مدل در اختیار دارد

| ابزار | کار |
|---|---|
| `mt5_status` | اتصال EA، ترمینال، حساب، گاردهای فعال |
| `account_info` | بالانس، اکوییتی، مارجین آزاد، اهرم |
| `find_symbol` | پیدا کردن نام دقیق نماد در بروکر (`XAUUSD.a`, `XAUUSDm`, …) |
| `symbol_spec` | مشخصات قرارداد: دیجیت، تیک‌ولیو، حجم min/max/step، اسپرد، استاپ‌لِوِل |
| `get_candles` | کندل‌های OHLC به شکل فشرده |
| `market_snapshot` | خوانش اندیکاتورها در چند تایم‌فریم |
| `analyze_market` | بسته‌ی کامل شواهد + سناریوی ورود/استاپ/دو هدف/RR/اطمینان/حجم |
| `position_size` | محاسبه‌ی حجم از ریسک و فاصله‌ی استاپ |
| `list_positions` | پوزیشن‌های باز و سفارش‌های معلق |
| `trade_history` | آمار معاملات بسته‌شده: وین‌ریت، پروفیت‌فاکتور، انتظار ریاضی |
| `risk_report` | ریسک فعلی، بدترین حالت اگر همه‌ی استاپ‌ها بخورند، تمرکز نماد |
| `propose_order` | **مرحله ۱**: ساخت و اعتبارسنجی پیشنهاد (هیچ سفارشی ارسال نمی‌شود) |
| `propose_manage_position` | **مرحله ۱**: پیشنهاد بستن/جابه‌جایی استاپ (گسترده‌کردن استاپ ممنوع) |
| `confirm_proposal` | **مرحله ۲**: ارسال به بروکر — فقط بعد از تأیید صریح انسان |
| `list_proposals` | تاریخچه‌ی پیشنهادها و سرنوشتشان |
| `cancel_proposal` | لغو پیشنهاد |
| `journal_add` / `journal_list` | یادداشت و ژورنال محلی |

## ایمنی: چرا دو مرحله‌ای؟

پیش‌فرض `TRADE_MCP_ALLOW_TRADING=false` است. در این حالت مدل می‌تواند تحلیل کند و
پیشنهاد بسازد، ولی `confirm_proposal` صریحاً رد می‌کند. حتی با روشن‌بودن مجوز:

- سقف حجم (`TRADE_MCP_MAX_LOT`)، سقف ریسک (`TRADE_MCP_MAX_RISK_PERCENT`)،
  سقف تعداد پوزیشن، سقف اسپرد، لیست نمادهای مجاز و کف/سقف حجم بروکر چک می‌شوند؛
- اگر قیمت بیش از ۱R از لحظه‌ی پیشنهاد حرکت کرده باشد، اجرا رد می‌شود؛
- پیشنهاد بعد از `TRADE_MCP_PROPOSAL_TTL` ثانیه منقضی می‌شود؛
- گسترده‌کردن حد ضرر (افزایش ریسک) مسدود است.

هیچ‌کدام از این‌ها جای مدیریت ریسک انسانی را نمی‌گیرد. اول روی **حساب دمو** تست کن.

## تست

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest        # ۴۱ تست، بدون نیاز به MT5 و اینترنت
```

## مستندات

| فایل | محتوا |
|---|---|
| [docs/SETUP-LINUX-MT5.md](docs/SETUP-LINUX-MT5.md) | نصب MT5 روی Wine/ویندوز، نصب EA، عیب‌یابی سوکت |
| [docs/OPENCODE.md](docs/OPENCODE.md) | کانفیگ OpenCode، اجازه‌ها، نمونه گفتگو |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | تصمیم‌های طراحی و لایه‌بندی |
| [docs/BACKTEST-6M-TICKS-FA.md](docs/BACKTEST-6M-TICKS-FA.md) | بک‌تست ۶ ماهه روی ۴۶ میلیون تیک واقعی XAUUSD |
| [docs/V3-ENGINE-EVALUATION-FA.md](docs/V3-ENGINE-EVALUATION-FA.md) | ارزیابی صادقانهٔ موتور تحقیقاتی v3.0 روی تیک واقعی |
| [docs/ABANDONED-BASKET-RESCUE-FA.md](docs/ABANDONED-BASKET-RESCUE-FA.md) | آزمون تایم‌استاپ شرطی سبدهای متروک روی ۴۶M تیک |
| [docs/V2-ENGINE-STUDIO-TAB-FA.md](docs/V2-ENGINE-STUDIO-TAB-FA.md) | ادغام موتور قفل‌شده v2.0 در تب معاملاتی جدید استودیو |
| [docs/V2-STUDIO-FA.md](docs/V2-STUDIO-FA.md) | استودیوی اختصاصی FROZEN_V2 (همهٔ آمار فقط از موتور بهینه، ORDERS=0) |
| [docs/V2-PAPER-MT5-FA.md](docs/V2-PAPER-MT5-FA.md) | اتصال مستقل MT5 و کاغذی‌سازی FROZEN_V2 روی دو حساب دمو |
| [docs/V2-ENGINE-SIMPLE-FA.md](docs/V2-ENGINE-SIMPLE-FA.md) | موتور معاملاتی v2.0 — توضیح کامل و ساده |
| [docs/SYMBOL-SCREENING-FA.md](docs/SYMBOL-SCREENING-FA.md) | غربالگری فاز ۱ شش نماد فارکس روی دادهٔ دانلودشده به sandbox |
| [docs/SYMBOL-SCREENING-ALL-FA.md](docs/SYMBOL-SCREENING-ALL-FA.md) | گزارش ۲۸ نماد فارکس + تست استحکام split/اسلیپیج/δ |
| [docs/V2-LONG-HOLD-DIAGNOSTIC-FA.md](docs/V2-LONG-HOLD-DIAGNOSTIC-FA.md) | تشخیص علّی سبدهای >۲۴ ساعت (ناهماهنگی H1/H4، فقط خواندنی) |
| [docs/V2-ENTRY-FILTER-7M-FA.md](docs/V2-ENTRY-FILTER-7M-FA.md) | جدول کامل قبل/بعد فیلتر ورودی H4 روی ۷ ماه تیک واقعی |
| [docs/V2-48H-CAP-PREREG-FA.md](docs/V2-48H-CAP-PREREG-FA.md) | پیش‌ثبت مستقل آزمون تضمین حداکثر ۴۸ ساعت |
| [docs/V2-48H-CAP-REPORT-FA.md](docs/V2-48H-CAP-REPORT-FA.md) | راه تضمین ≤۴۸ ساعت + جدول کامل قبل/بعد ۷ ماهه |
| [docs/V3-48H-CAP-PREREG-FA.md](docs/V3-48H-CAP-PREREG-FA.md) | پیش‌ثبت رسمی موتور مستقل `V3-48H-CAP` (`d3739833…`) |
| [docs/V3-48H-CAP-VALIDATION-FA.md](docs/V3-48H-CAP-VALIDATION-FA.md) | نتایج دو فوروارد مستقل V3 (No-Go برای پیپر) |
| [docs/V3-48H-CAP-7M-COMPARISON-FA.md](docs/V3-48H-CAP-7M-COMPARISON-FA.md) | مقایسهٔ ماه‌به‌ماه ۷ ماههٔ پیوسته (`FROZEN_V2` ← `V3-48H-CAP`) |
| [docs/V3-48H-CAP-STUDIO-FA.md](docs/V3-48H-CAP-STUDIO-FA.md) | ارتقای موتور فعال استودیو (`frozen_v2_gold`) به ≤۴۸ ساعت |
| [docs/V3-48H-CAP-TIME-AUDIT-FA.md](docs/V3-48H-CAP-TIME-AUDIT-FA.md) | ممیزی ساعت UTC، تیکِ ثانیه و تبدیل کندل→تیک |
| [docs/V4-BASKET-PREREG-FA.md](docs/V4-BASKET-PREREG-FA.md) | پیش‌ثبت پژوهش سبدسازی V4 |
| [docs/V4-BASKET-RESEARCH-FA.md](docs/V4-BASKET-RESEARCH-FA.md) | نتیجهٔ V4 (عمق ↑ ولی OOS No-Go) |
| [docs/V5-STEP-TUNING-PREREG-FA.md](docs/V5-STEP-TUNING-PREREG-FA.md) | پیش‌ثبت تنظیم تجربی فاصلهٔ پله V5 |
| [docs/V5-STEP-TUNING-REPORT-FA.md](docs/V5-STEP-TUNING-REPORT-FA.md) | گزارش تصحیح‌شدهٔ V5 (Walk-forward، OOS month ۱۰–۱۲) |
| [docs/V6-CONDITIONAL-BASKET-PREREG-FA.md](docs/V6-CONDITIONAL-BASKET-PREREG-FA.md) | پیش‌ثبت الگوی ورود + سبدسازی مشروط V6 |
| [docs/V6-CONDITIONAL-BASKET-REPORT-FA.md](docs/V6-CONDITIONAL-BASKET-REPORT-FA.md) | اسکن ۱۳۰ الگوی علّی و آزمون سبد مشروط |
| [docs/MONTHLY-COMPARISON-ALL-RESEARCH-FA.md](docs/MONTHLY-COMPARISON-ALL-RESEARCH-FA.md) | **جدول مقایسهٔ کامل ماه‌به‌ماه (ماه ۰۶–۱۲، دو بازو) برای پژوهش‌های V3–V6** |
| [docs/V7-SLOPE-LADDER-PREREG-FA.md](docs/V7-SLOPE-LADDER-PREREG-FA.md) | پیش‌ثبت فرضیهٔ «شیب تند پیش از ترمز» (`b06701cb…`) |
| [docs/V7-SLOPE-LADDER-REPORT-FA.md](docs/V7-SLOPE-LADDER-REPORT-FA.md) | بازتولید مورد `t1bask1.txt` + جدول کامل ماه‌به‌ماه ۱۳ پیکربندی، OOS Pass=False |
| [docs/V8-SLOPE-EXIT-PREREG-FA.md](docs/V8-SLOPE-EXIT-PREREG-FA.md) | پیش‌ثبت بازطراحی خروج سبد (`e3b39723…`) |
| [docs/V8-SLOPE-EXIT-REPORT-FA.md](docs/V8-SLOPE-EXIT-REPORT-FA.md) | خروج سبد + تشخیص علّی سبد ۴۱ month ۱۱، جدول کامل ماه‌به‌ماه |
| [docs/V9-ALIGNED-SLOPE-PREREG-FA.md](docs/V9-ALIGNED-SLOPE-PREREG-FA.md) | پیش‌ثبت گیت شیب هم‌جهت (`50f9b3b8…`) |
| [docs/V9-ALIGNED-SLOPE-REPORT-FA.md](docs/V9-ALIGNED-SLOPE-REPORT-FA.md) | جدول کامل ماه‌به‌ماه V9، OOS Pass=False |
| [docs/V10-PRO-LADDER-PREREG-FA.md](docs/V10-PRO-LADDER-PREREG-FA.md) | پیش‌ثبت سبدسازی هم‌جهت با روند (`9b4274f4…`) |
| [docs/V10-PRO-LADDER-REPORT-FA.md](docs/V10-PRO-LADDER-REPORT-FA.md) | جدول کامل ماه‌به‌ماه V10 (PRO vs COUNTER)، OOS Pass=False |
| [docs/FINAL-7M-BASELINE-VS-SLOPE-FA.md](docs/FINAL-7M-BASELINE-VS-SLOPE-FA.md) | **مقایسهٔ نهایی ۷ ماهه: مبنای بهینه V3 در برابر الگوی شیب تند، با همهٔ پارامترها** |
| [docs/PROTOCOL.md](docs/PROTOCOL.md) | پروتکل سوکت: دستورها و شکل پیام‌ها |

> **قاعدهٔ همیشگی:** هر اجرا/پژوهش جدید باید **جدول مقایسهٔ ماه‌به‌ماه کامل** (همهٔ ماه‌ها، هر دو بازو، خالص/لگ/سبد/PF/شناور/>48s) برای مبنا و گزینهٔ جدید ارائه دهد — خلاصهٔ IS/OOS به‌تنهایی کافی نیست.

## وضعیت پروژه

- [x] لایه‌ی اتصال + ۱۸ ابزار MCP + پرامپت‌های آماده
- [x] تحلیل مولتی‌تایم‌فریم، سناریوساز، محاسبه‌ی ریسک و حجم
- [x] جریان دو مرحله‌ای سفارش با ژورنال SQLite
- [x] بک‌اند ساختگی (mock) برای توسعه بدون متاتریدر
- [ ] بک‌تست روی کندل‌های تاریخی (مرحله‌ی بعد)
- [ ] پشتیبانی از چند حساب/چند ترمینال همزمان

---

<details>
<summary><b>English summary</b></summary>

`trade-mcp` is an MCP server for MetaTrader 5 that runs entirely on native Linux.
The Windows-only part (market access + `OrderSend`) stays inside an MQL5 Expert
Advisor; Python talks to it over a newline-delimited JSON socket, so there is no
Windows Python, no `MetaTrader5` pip package and no DLL mess under Wine.

* 18 MCP tools: account/symbol data, candles, multi-timeframe analysis with a
  priced scenario, position sizing, risk report, trade history, and a two-step
  order flow (`propose_order` → human confirms → `confirm_proposal`).
* Hard guard rails: trading off by default, max lot / max risk / max positions /
  max spread / symbol allow-list, 1R price-drift check, proposal expiry,
  stop-widening refused.
* `--mock` backend and 117 offline tests so you can develop without MetaTrader.
* Works with OpenCode, Claude Desktop or any MCP client over stdio.

Quick start: `python3 -m venv .venv && .venv/bin/pip install -e . && .venv/bin/trade-mcp --mock doctor`

Not financial advice. Test on a demo account first.

</details>
