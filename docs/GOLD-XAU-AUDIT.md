# ممیزی مسیرهای Gold/XAU در branchهای توسعه‌یافته

این سند نتیجهٔ ممیزی read-only refهای remote است. وجود skill یا agent به‌تنهایی
مدل مستقل یا شواهد سودآوری نیست؛ طبقه‌بندی زیر بر اساس source، replay و قرارداد
اجرایی انجام شده است.

## تفکیک سه لایه

### ۱) upstream skillها

`third_party/day-trader-skill/upstream/` (revision ثبت‌شده در branch توسعه) مجموعهٔ
skillهای عمومی day-trader است و fixtures اصلی آن روی سهام/ETF و داده‌های عمومی
ساخته شده‌اند. این نتیجه فقط دربارهٔ subtree upstream است؛ نباید به کدهای
project-specific Gold تعمیم داده شود.

### ۲) agent و runner پروژه

در `origin/arena/07c88103-trade-mcp` و ادامه‌های آن:

- `agent.py` فقط entrypoint است؛ منطق runner در `src/trade_mcp/runner.py` است.
- `src/trade_mcp/agents.py` مدل OpenAI-compatible/OpenCode و fallback تحلیل
  deterministic را برای runnerهای online دارد.
- `paper.py` یک ledger محلی paper با lock/atomic JSON، یک پوزیشن، SL/TP و loss
  latch است؛ broker یا MT5 را import نمی‌کند.
- `tick_momentum.py` علاوه بر `TickMomentum.observe` مسیر proposal/confirmation
  واقعی هم دارد؛ بنابراین کل فایل برای replay آفلاین امن نیست و فقط signal logic
  آن قابل مطالعه است.

این مسیرها برای paper-live یا broker-aware operation نوشته شده‌اند و به دادهٔ
زنده، quote تازه، account/economics یا guardهای اجرایی متکی می‌شوند. در loop
فعلی عمداً هیچ‌کدام از آن‌ها فراخوانی نمی‌شوند.

### ۳) engine و replayهای Gold/XAU

کدهای project-specific که در refهای توسعه دیده و برای قرارداد جدید مقایسه شدند:

- `m1_momentum.py` و `m5_candle_trend_engine.py`: موتورهای M1/M5 با فیلترهای
  timeframe بالاتر و exitهای rule-based؛ برای closed-bar و warm-up باید با دقت
  استفاده شوند.
- `gold_lab.py`, `gold_lab_2yr.py`, `daytrade_paper.py` و
  `champions_paper_engine.py`: آزمایشگاه‌ها/موتورهای paper مخصوص XAU؛ نتایج آن‌ها
  به داده، spread، contract economics و فرض‌های replay همان branch محدود است.
- `tick_replay.py`: signal replay است و به‌تنهایی fill یا PnL broker را ثابت
  نمی‌کند.
- `tick_cash_replay.py`: سناریوی fixed-lot و next-quote با thresholdهای gross
  است؛ `net_pnl` و اعتبار broker را عمداً ثابت نمی‌کند و باید با no-lookahead
  boundary آن جداگانه خوانده شود.
- `scripts/walkforward.py` و ابزارهای `0128583f` برای walk-forward و audit
  مفیدند، اما loader/replayهای قدیمی قراردادهای متفاوتی دارند و مستقیماً به
  چرخهٔ مدل فعلی وصل نشده‌اند.

## اصولی که حفظ شد

از docs و تست‌های این مسیرها، این موارد برای replay جدید پذیرفته شد:

1. cutoff باید صریح باشد.
2. کندل بسته و context فقط از prefix ساخته شود؛ کندل در حال تشکیل حذف شود.
3. entry از رکورد مشاهده‌شدهٔ بعدی بیاید، نه از قیمت ساختگی مدل.
4. tick buy با ask و خروج buy با bid (و برای sell برعکس) محاسبه شود.
5. در M1، اگر OHLC ترتیب stop/target را نشان نمی‌دهد، outcome ambiguous بماند.
6. position باز پایان archive سانسور شود، نه اینکه به سود/زیان ساختگی تبدیل شود.
7. contract size، currency، spread، commission و conversion بدون metadata معتبر
   حدس زده نشوند.
8. هیچ replay result به‌تنهایی profitability proof نیست.

## انتخاب پیاده‌سازی در branch فعلی

`src/trade_mcp/causal_replay.py` یک مسیر کوچک‌تر و مستقل است که:

- فقط فایل محلی tick یا M1 را می‌خواند؛
- ترتیب را الزام می‌کند و sort/deduplicate/fill نمی‌کند؛
- context بستهٔ ۵، ۱۵، ۶۰ و ۱۸۰ دقیقه‌ای را از prefix می‌سازد؛
- callback مدل فعلی را قبل از خواندن آینده فراخوانی می‌کند؛
- یک paper position را تا خروج/سانسور جلو می‌برد؛
- نتیجهٔ قبلی را به چرخهٔ بعدی می‌دهد؛
- `execution_authorized=false` و `profitability_proven=false` را حفظ می‌کند؛
- هیچ import از OpenCode، MT5 order API یا network ندارد.

این انتخاب به معنی تأیید هیچ‌یک از engineهای Gold یا ادعای سوددهی آن‌ها نیست.
فایل واقعی tick/M1 روی host کاربر موجود است؛ تا زمانی که فایل canonical به
workspace اجرای این branch attach/copy نشود، replay نتیجهٔ واقعی تولید نمی‌کند.
