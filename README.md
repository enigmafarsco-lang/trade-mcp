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
│   ├── server.py        # ۱۹ ابزار MCP + ۲ پرامپت آماده
│   ├── ai_cycle.py      # قرارداد advisory قبلی برای تصمیم OpenCode (بدون اجرای سفارش)
│   ├── causal_replay.py # replay علّی paper روی tick/M1 محلی، بدون live/OpenCode
│   ├── analysis.py      # تحلیل مولتی‌تایم‌فریم + سناریوی قیمت‌خورده
│   ├── indicators.py    # EMA/RSI/ATR/ADX/Bollinger/Donchian/Swing (بدون numpy)
│   ├── risk.py          # حجم بر اساس ریسک، اعتبارسنجی سفارش، گاردها
│   ├── execution.py     # جریان دو مرحله‌ای: propose → تأیید انسان → اجرا
│   ├── store.py         # ژورنال SQLite (پیشنهادها، معاملات، یادداشت‌ها)
│   └── bridge/          # سرور سوکت + کلاینت + بک‌اند mock
├── mt5-connector/
│   └── TradeMCPConnector.mq5   # اکسپرت متاتریدر
├── docs/                # نصب، OpenCode، معماری، پروتکل
├── examples/opencode.jsonc
└── tests/               # ۴۹ تست، کامل آفلاین
```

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

برای چرخه‌ای که OpenCode جهت و پارامترهای پیشنهادی را انتخاب کند، Agent محلی
`.opencode/agent/trade-cycle.md` و ابزار `trade_ai_trade_cycle` را استفاده کن.
چرخه ابتدا شواهد قطعی و قیمت بروکر را می‌گیرد، سپس مدل `buy`/`sell`/`wait` و
حد ضرر، هدف، ریسک، confidence و تایم‌فریم اجرا را پیشنهاد می‌دهد؛ فراخوانی دوم
همان تصمیم را با گاردهای قطعی اعتبارسنجی می‌کند. این ابزار **فقط خواندنی** است و
proposal یا سفارش نمی‌سازد. راهنمای کامل تحقیق ۱۱ skill و نمونهٔ چرخه در
[docs/AI-CYCLE.md](docs/AI-CYCLE.md) است.

یا مستقیم:

> «طلا را در M15 و H1 و H4 بررسی کن، سناریوی معاملاتی با حد ضرر و دو هدف بده و
> حجم را بر اساس ۰.۵٪ ریسک حساب حساب کن.»

## پژوهش paper آفلاین و علّی Gold/XAUUSD

فعلاً مسیر درست آزمایش، فایل محلی tick یا M1 است؛ نه دیدن live MT5 و نه ورود به
OpenCode. `src/trade_mcp/causal_replay.py` برای هر cutoff فقط prefix گذشته را به
callback مدل می‌دهد، سپس entry را از quote/bar بعدی می‌خواند و بعد از ثبت تصمیم
رکوردهای آینده را ترتیبی برای SL/TP/horizon مصرف می‌کند. entry price، bid/ask،
spread و timestamp حدس زده نمی‌شوند. نتیجهٔ M1 اگر هر دو سطح در یک کندل لمس شوند
ambiguous می‌ماند و tick برای fill دقیق‌تر است.

راهنمای پروتکل و schema داده: [docs/CAUSAL-PAPER-REPLAY.md](docs/CAUSAL-PAPER-REPLAY.md).

loader CSVهای MT5/Alpari و archiveهای JSONL را با schema واقعی می‌خواند، اما
timestamp متنیِ broker wall-clock را بدون قرارداد صریح timezone قبول نمی‌کند؛ حتی
نام `time_utc` به‌تنهایی UTC محسوب نمی‌شود. برای archive چندتکه، directory و
`--file-pattern` وجود دارد و overlap/duplicate رد می‌شود. تعطیلی‌های روزانه و
فاصلهٔ جمعه تا یکشنبه نیز به‌عنوان gap مشاهده‌شده ثبت می‌شوند؛ bar بین آن‌ها
ساخته نمی‌شود و fill عبوری unresolved می‌ماند. پیش از تعیین timezone واقعی، فقط
loader را با داده بررسی کنید و replay را اجرا نکنید.

```bash
# فقط دادهٔ محلی؛ این command هیچ MT5، OpenCode یا order API را صدا نمی‌زند.
.venv/bin/python scripts/paper_session.py init \
  --data data/xauusd_ticks.jsonl --state logs/xauusd-paper-session.json --mode tick

# تصمیم را مدل فعلی بعد از دیدن context ثبت می‌کند؛ outcome و context بعدی برمی‌گردد.
.venv/bin/python scripts/paper_session.py decide \
  --data data/xauusd_ticks.jsonl --state logs/xauusd-paper-session.json \
  --decision-json '{"action":"wait","skill_version":"gold-v0"}'
```

دادهٔ واقعی کاربر روی host او موجود است؛ تا وقتی فایل canonical به workspace
اجرای این branch attach/copy نشود، هیچ cycle یا نتیجهٔ سود/زیان واقعی ثبت نشده
است. حالت batch با `run_causal_paper_replay.py` فقط برای تصمیم‌هایی است
که قبلاً، بدون نگاه‌کردن به آینده، ثبت شده‌اند.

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
| `ai_trade_cycle` | چرخهٔ دو فراخوانی برای انتخاب AI جهت/پارامتر و اعتبارسنجی read-only |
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
.venv/bin/python -m pytest        # ۴۹ تست، بدون نیاز به MT5 و اینترنت
```

## مستندات

| فایل | محتوا |
|---|---|
| [docs/SETUP-LINUX-MT5.md](docs/SETUP-LINUX-MT5.md) | نصب MT5 روی Wine/ویندوز، نصب EA، عیب‌یابی سوکت |
| [docs/OPENCODE.md](docs/OPENCODE.md) | کانفیگ OpenCode، اجازه‌ها، نمونه گفتگو |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | تصمیم‌های طراحی و لایه‌بندی |
| [docs/GOLD-XAU-AUDIT.md](docs/GOLD-XAU-AUDIT.md) | تفکیک skill/agent/engineهای Gold/XAU در branchها |
| [docs/CAUSAL-PAPER-REPLAY.md](docs/CAUSAL-PAPER-REPLAY.md) | replay علّی محلی، schema داده و no-lookahead |
| [docs/PROTOCOL.md](docs/PROTOCOL.md) | پروتکل سوکت: دستورها و شکل پیام‌ها |

## وضعیت پروژه

- [x] لایه‌ی اتصال + ۱۹ ابزار MCP + پرامپت‌های آماده
- [x] قرارداد چرخهٔ OpenCode برای انتخاب advisory جهت/پارامتر و اعتبارسنجی قطعی
- [x] تحلیل مولتی‌تایم‌فریم، سناریوساز، محاسبه‌ی ریسک و حجم
- [x] جریان دو مرحله‌ای سفارش با ژورنال SQLite
- [x] بک‌اند ساختگی (mock) برای توسعه بدون متاتریدر
- [x] اسکلت replay paper علّی روی tick/M1 محلی با no-lookahead و outcome audit
- [ ] اجرای replay روی دادهٔ واقعی tick/M1 کاربر و walk-forward چندبازه‌ای
- [ ] پشتیبانی از چند حساب/چند ترمینال همزمان

---

<details>
<summary><b>English summary</b></summary>

`trade-mcp` is an MCP server for MetaTrader 5 that runs entirely on native Linux.
The Windows-only part (market access + `OrderSend`) stays inside an MQL5 Expert
Advisor; Python talks to it over a newline-delimited JSON socket, so there is no
Windows Python, no `MetaTrader5` pip package and no DLL mess under Wine.

* 19 MCP tools: account/symbol data, candles, multi-timeframe analysis with a
  priced scenario, an OpenCode-driven read-only decision cycle, position sizing,
  risk report, trade history, and a two-step
  order flow (`propose_order` → human confirms → `confirm_proposal`).
* Hard guard rails: trading off by default, max lot / max risk / max positions /
  max spread / symbol allow-list, 1R price-drift check, proposal expiry,
  stop-widening refused.
* `--mock` backend and 49 offline tests so you can develop without MetaTrader.
* Works with OpenCode, Claude Desktop or any MCP client over stdio.

Quick start: `python3 -m venv .venv && .venv/bin/pip install -e . && .venv/bin/trade-mcp --mock doctor`

Not financial advice. Test on a demo account first.

</details>
