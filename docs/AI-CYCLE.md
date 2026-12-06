# چرخهٔ تصمیم‌گیری با OpenCode و ۱۱ Skill

## نتیجهٔ بررسی شاخه‌ها

همهٔ شاخه‌های قابل مشاهدهٔ GitHub بررسی شدند. نسخه‌ای که عبارت «۱۱ مهارت»
را واقعاً دارد، شاخهٔ `arena/07c88103-trade-mcp` و ادامه‌های آن است؛ اضافه‌شدن
اولیه در commit `7ddb83d` با عنوان `Expand Day Trader coverage and bundle upstream
skills` انجام شده است. همین محتوا در `arena/2fa1e0cd-trade-mcp`,
`arena/c2e734fa-trade-mcp` و چند شاخهٔ تحقیق/Studio بعدی هم باقی مانده است.
منبع در مسیر زیر است:

```text
third_party/day-trader-skill/upstream/
```

۱۱ پوشهٔ آن این‌ها هستند:

```text
trader-scanner    trader-news       trader-entry
trader-exit       trader-timemachine trader-risk
trader-budget     trader-broker     trader-alerts
trader-analyst    trader-pelosi
```

این‌ها **۱۱ مدل هوش مصنوعی نیستند**. هر پوشه یک `SKILL.md` (دستورالعمل برای
مدل/Agent) و معمولاً یک اسکریپت Python استاندارد دارد. مدل زبانی آن‌ها را به
ترتیب orchestrate می‌کند و اسکریپت‌ها بیشتر کار دریافت داده و محاسبه را انجام
می‌دهند. آن نسخه برای سهام آمریکا ساخته شده است: NYSE، Yahoo/SEC، گزارش درآمد،
افشای کنگره و Alpaca/IBKR. بنابراین اجرای مستقیم آن روی XAUUSD و MT5 درست نیست
و وجود PASS در تست‌های آن مجوز معامله نیست.

شاخه‌های دیگر عمدتاً یکی از این موارد بودند: پل MCP و مستندات OpenCode، ابزارهای
تحقیق/Replay روی تیک و M1، Studioهای آفلاین و آزمایش basket/pyramid. گزارش‌های
آن‌ها برای فهم خطاهای بک‌تست مفیدند، اما «۱۱ مدل AI برای تعیین پارامتر» ارائه
نمی‌کنند. نتیجهٔ مهم تحقیق این است که OpenCode باید نقش تصمیم‌گیرندهٔ تفسیری را
داشته باشد، نه اینکه محاسبهٔ قیمت، حجم یا گارد ریسک به متن مدل سپرده شود.

## چیزی که در این شاخه اضافه شده است

ابزار MCP جدید `ai_trade_cycle` یک قرارداد محدود برای همین کار است:

1. بدون `action` فراخوانی می‌شود و تحلیل قطعی تازهٔ M15/H1/H4، قیمت بروکر،
   رأی تایم‌فریم‌ها، ATR/ADX، سطوح و سناریوی پایه را برمی‌گرداند.
2. OpenCode از شواهد تصمیم می‌گیرد: `buy`، `sell` یا `wait`؛ و برای buy/sell
   پارامترهای `stop_loss`، `take_profit`، `risk_percent`، `confidence`،
   `strategy` و `execution_timeframe` را انتخاب می‌کند.
3. ابزار دوباره با همان تصمیم فراخوانی می‌شود. قیمت ورود را از `ask`/`bid`
   زندهٔ بروکر می‌خواند، حجم را از tick value و فاصلهٔ استاپ محاسبه می‌کند و
   `risk.validate_order` را اجرا می‌کند.
4. خروجی فقط یک نتیجهٔ **خواندنی و advisory** است. این ابزار proposal نمی‌سازد
   و `OrderSend` ندارد. اگر طرح معتبر بود و کاربر پیش‌نویس خواست، OpenCode باید
   جداگانه `propose_order` را صدا بزند. `confirm_proposal` فقط بعد از تأیید صریح
   انسان برای همان proposal مجاز است.

فیلدهای مهم خروجی:

- `plan_valid`: پارامترهای طرح از نظر سمت قیمت، حجم، اسپرد، مارجین و سقف ریسک
  معتبرند یا نه؛
- `execution_ready`: علاوه بر اعتبار طرح، کلید اجرای معامله روشن است یا نه؛
- `issues` و `plan_blockers`: دلیل دقیق رد شدن؛
- `parameters`: ورود استفاده‌شده، استاپ، هدف، R، حجم، ریسک نقدی و مارجین؛
- `execution_authorized: false`: این فیلد عمداً در تمام پاسخ‌های چرخه ثابت است.

`TRADE_MCP_ALLOW_TRADING=false` باعث می‌شود طرح برای تحقیق قابل بررسی باشد، اما
`execution_ready` و تأیید واقعی را خاموش نگه می‌دارد. این کلید را برای یک چرخهٔ
آزمایشی روشن نکنید.

## استفاده در OpenCode

این checkout یک Agent محلی در
`.opencode/agent/trade-cycle.md` دارد. یا همین جریان را در چت OpenCode اجرا کنید:

```text
1. trade_mt5_status
2. trade_ai_trade_cycle(symbol="XAUUSD", timeframes="M15,H1,H4", bars=400)
3. تفسیر شواهد و انتخاب buy/sell/wait
4. trade_ai_trade_cycle با پارامترهای انتخاب‌شده
5. فقط اگر کاربر خواست: trade_propose_order
6. هرگز در این Agent: trade_confirm_proposal
```

کانفیگ محافظه‌کارانهٔ MCP:

```jsonc
{
  "mcp": {
    "servers": {
      "trade": {
        "type": "local",
        "command": ["/ABSOLUTE/PATH/trade-mcp/.venv/bin/trade-mcp", "serve"],
        "cwd": "/ABSOLUTE/PATH/trade-mcp",
        "codemode": false,
        "environment": {
          "TRADE_MCP_ALLOW_TRADING": "false",
          "TRADE_MCP_SYMBOL": "XAUUSD",
          "TRADE_MCP_TIMEFRAMES": "M15,H1,H4",
          "TRADE_MCP_MAX_RISK_PERCENT": "1.0",
          "TRADE_MCP_MAX_LOT": "0.10"
        }
      }
    }
  }
}
```

نام ابزار در OpenCode معمولاً با نام سرور prefix می‌شود؛ با سرور `trade`،
`ai_trade_cycle` به شکل `trade_ai_trade_cycle` دیده می‌شود. Agent محلی فقط
دستورالعمل گردش کار است؛ به‌تنهایی هیچ کلید مدل یا مجوز بروکر ایجاد نمی‌کند.

## مرز کار AI و کد قطعی

| بخش | مسئول |
|---|---|
| تفسیر شواهد، انتخاب جهت، سبک و پارامترهای پیشنهادی | OpenCode/مدل |
| OHLC، اندیکاتورها، قیمت ورود واقعی و مشخصات نماد | MT5/EA و کد قطعی |
| حجم از ریسک و tick value | `risk.py` |
| سقف لات، ریسک، اسپرد، پوزیشن و سمت SL/TP | `risk.validate_order` |
| proposal، TTL و بررسی جابه‌جایی قیمت | `execution.py` |
| ارسال سفارش | فقط `confirm_proposal` بعد از تأیید انسان |

مدل نمی‌تواند با انتخاب `risk_percent` بزرگ‌تر از سقف، حذف استاپ، یا ادعای
confidence بالا گاردها را دور بزند. confidence احتمال برد کالیبره‌شده نیست؛ فقط
یک ورودی برای انضباط چرخه است.

## چه چیزهایی عمداً هنوز انجام نمی‌شوند

- این تغییر یک حلقهٔ زمان‌بندی‌شدهٔ خودکار یا اجرای بدون انسان اضافه نمی‌کند.
- Time Machine/بک‌تست تاریخی کامل هنوز وجود ندارد؛ شبیه‌سازی upstream سهام را
  نباید برای طلا معتبر فرض کرد.
- خبر، SEC، Pelosi و Scanner سهام آمریکا برای XAUUSD به‌صورت مصنوعی فعال نشده‌اند.
- هیچ API مستقیم LLM داخل Python اضافه نشده است؛ OpenCode همان کلاینت مدل شماست.
- نتیجهٔ معتبر بودن طرح، ادعای سودآوری یا توصیهٔ مالی نیست. ابتدا فقط روی mock و
  سپس روی حساب دمو با دادهٔ واقعی و گزارش قابل تکرار بررسی کنید.
