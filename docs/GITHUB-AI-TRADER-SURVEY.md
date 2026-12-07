# سوروی GitHub: AI Traderها — چه چیزی واقعاً جواب می‌دهد؟ (2026-12-07)

> درخواست مالک بود: «سوروی تردهایی که هوش مصنوعی در آن‌ها صفرشده». این سند جمع‌بندی
> سوروی عمومی GitHub/وب است. هیچ‌کدام از این‌ها «اثبات سودآوری» نیست؛ معیار این سند:
> آیا ریپو بک‌تست/فوروارد + هزینه دارد یا نه؟ و آیا نتیجهٔ خارج‌از‌نمونه مثبت است؟

## ۱) دسته‌بندی کلی (به‌ترتیب از مُهم به بحثیل)

### الف) اتوماسیون اجرا + dry-run (نه «هوش مصنوعی» به معنای استدلال)
- **freqtrade** (Python، بسیار فعال) — بات کریپتو روی CCXT، dry-run واقعی، بک‌تست سالم با هزینهٔ صریح، هایپرآپتیمیزم + UI. اما: کریپتو-محور؛ بیشتر استراتژی‌های اشتراکی **بیش‌فیتِ منحنی هستند**؛ مجوز کلید API = مسئولیت امنیتی ([freqtrade — vibetrading.fun](https://vibetrading.fun/blog/top-ai-trading-github-projects-2026)).
- **Microsoft Qlib** (44k★, MIT) — پلتفرم کامل ML کمی (دیتا، مدل، بک‌تست، پورتفولیو) — ابزار تحقیق است، نه سرویس معاملاتی آماده ([ReinforcementLearner list](https://reinforcementlearner.substack.com/p/open-source-github-repos-for-building)).
- **OpenBB** — ترمینال داده + لایهٔ LLM، بدون اجرا.

### ب) مولتی-ایجنت LLM (تحلیل، نه اجرا)
- **virattt/ai-hedge-fund** (60k+★, MIT) — ۱۴ شخصیت سرمایه‌گذار + ۵ تحلیل‌گر → Portfolio Manager. **هیچ سفارشی اجرا نمی‌کند**؛ صریحاً «آموزشی»؛ بک‌تست‌ها با bugهای شناخته‌شده و بدون look-ahead protection قابل اعتماد نیستند؛ look-ahead (آگاهی مدل از آینده) در آن‌ها رایج است ([GitHub](https://github.com/virattt/ai-hedge-fund), [Miraheze wiki](https://ai.miraheze.org/wiki/AI_Hedge_Fund), [Pinggy 2026](https://pinggy.io/blog/best_ai_trading_agents/)).
- **TauricResearch/TradingAgents** (85k★, Apache-2.0, v0.2.4) — یتیم‌خانهٔ Bull/Bear و تیم ریسک → Portfolio Manager؛ اجرا روی **exachange شبیه‌سازی‌شده**، نه بروکر؛ خودش صریح می‌گوید عملکرد به مدل/temperature/کیفیت داده می‌بندد و برای تحقیق است؛ هر تحلیل چند دقیقه طول می‌کشد (نه HFT) ([GitHub](https://github.com/TauricResearch/TradingAgents), [AgentBreaking](https://agentbreaking.com/blog/tradingagents-multi-agent-llm-trading/)).
- **EricJi-coder/QuantAgents** — TradingAgents + QuantDinger، **paper-only** با $100k شبیه‌سازی‌شده، `paper_only` hard guard و kill-switch خودکار روی هر پاسخ غیر-paper؛ بازپخش/بک‌تست با ledger جدا ([GitHub](https://github.com/EricJi-coder/QuantAgents)).

### ج) ایجنت‌های مستقل که پول واقعی/کاغذی دارند (شواهد میدانی)
- **tiramisuice/ai-trader** — «آرنای ۱۰ ایجنت» US/TW، فصل‌به‌فصل، هزینهٔ واقعی. نتیجهٔ فصل ۳ (۲۰۲۶-۱۰-۲۰ →): بهترین عامل +7.5% دربرابر SPY +2.0% — یعنی **بیش‌تر عوامل از بنچمارک عقب‌ترند**؛ فصل ۲ با bugای خراب شد ولی مکانیزم ثبت هزینه درست است ([GitHub](https://github.com/tiramisuice/ai-trader)).
- **Alpha Arena (Nof1)** — شش مدل با $10k واقعی در Hyperliquid: Qwen3-Max +23% و DeepSeek V3.1 +5% در ۱۷ روز؛ **Sonnet 4.5 −33%، Grok 4 −48%، Gemini 2.5 Pro −55%، GPT-5 −63%**. جمع‌بندی خود Nof1: «انتظار نداشتیم هیچ‌کدام خوب عمل کنند؛ موفقیت‌های اولیه احتمالاً شانسی بوده». بنیان‌گذار: «LLMها دادهٔ سری‌زمانی عددی را خوب پردازش نمی‌کنند» ([Eva Koroleva 2026-10-31](https://xmarva.github.io/blog/2026/ai-crypto-trading/)).
- **مستقل، شش سال بایننس، OOS چندماهه**: گرادیان‌بوست پرسیسن ۵۳.۹% (که بعد از هزینه، زیان می‌دهد)؛ ۸۰۰ استراتژی بک‌تست‌شده؛ هیچ تنظیم برندهٔ تکرارپذیری یافت نشد؛ نتیجه: **LLM backtestløgn می‌گوید** — مبالغه در READMEها «فرضیهٔ شروع» است نه اثبات (همان منبع).

### د) طلا/XAUUSD به‌طور خاص — مهم‌ترین بخش برای این پروژه
- **sohailkakar60/gold-trading-bot** (MT5، ML): بک‌تست ۵پنجرهٔ Walk-Forward: PF **0.95**؛ فینال آزمون دیده‌نشده: PF **1.05**، فاصله اطمینان ۹۵٪ شامل صفر → **هیچ «بُرندهٔ قابل‌اتکایی» پیدا نشد**. هدف بود PF≥1.3. دمو روی demo account واقعی اجرا شد، کارکرد Body بی‌نقص بود ولی Brain سودآور نبود ([GitHub](https://github.com/sohailkakar60/gold-trading-bot)).
- **murtazamahboob/gold-trading-agent-xauusd** (gradient boosting + HMM regime، بسیار شبیه معماری ما): گزارش صادقانه: ۳ از ۶ پنجرهٔ walk-forward مثبت (هدف: ≥۷۰٪)؛ یک پنجره ۰-از-۱۶ (PF=0)؛ **ثبات پارامتر: شکست** (تغییر threshold ±۲۰٪ → PF از ۱.۲۴ به ۰.۰) → بهترین حالتش «research-grade» است نه «قابل معامله» ([GitHub](https://github.com/murtazamahboob/gold-trading-agent-xauusd)).
- **kennycornellius-collab/DRL-XAUUSD-Bot** (SAC): بعد از شش دورِ بهینه‌سازی، هیچ کانفیگ OOS سودی نداد؛ stdacross seeds مکرر mean را می‌پوشاند؛ خریدوجهل/هج به‌عنوان بنچمارک شکست ([GitHub](https://github.com/kennycornellius-collab/DRL-XAUUSD-Bot)).

## ۲) نتایج صادقانه برای ما

1. **هیچ ریپوی طلا/XAUUSD‌ای با PF>۱.۳ واقعی و تکرارپذیر روی داده‌های دیده‌نشده وجود ندارد.** هر سه نمونهٔ طلا بالا صریح می‌گویند «لبهٔ قابل‌اتکایی پیدا نشد».
2. **LLM به‌عنوان تصمیم‌گیرندهٔ مستقیم معامله** در تنها نمونهٔ با پول واقعی (Alpha Arena) و تنها نمونهٔ با هزینهٔ کامل آرنا (tiramisuice) — اکثراً **زیان** داده‌اند.
3. الگویی که «کار می‌کند» (به‌معنی مهندسی، نه به‌معنی سود قطعی): **paper-only + kill-switch + dry-run + ledger جدا + بک‌تست با هزینه + walk-forward چند‌پنجره‌ای + گزارش صادقانه** — در QuantAgents و gold-trading-agent-xauusd و freqtrade این‌ها جمع شده‌اند.
4. نگاه معماری: **meta-controller روی استراتژی‌های موجود** (همان کاری که Exp1/Exp2 انجام می‌دهد: انتخاب کاندیدا به‌جای تولید سیگنال) با فلسفهٔ FinRL-Trading (ماژول‌های swap-پذیر با وزن یکپارچه) هم‌خوان است؛ نه با «LLM تصمیم می‌گیرد بخرد/بفروشد».

## ۳) ربط مستقیم به پروژهٔ ما (OpenCode 24/7 paper)

| الگو | کجا دیده می‌شود | تصمیم |
|---|---|---|
| paper + hard kill-switch | QuantAgents, freqtrade dry-run | ✅ اجباری برای ما |
| ledger تفکیک‌شده برای حالت‌های متفاوت | QuantAgents | ✅ همان paper=true |
| مدل‌سازی صریح هزینه | freqtrade, tiramisuice | ✅ انجام شد |
| walk-forward چند پنجره | gold-trading-agent | ✅ Exp1/Exp2 ولی با ⚠️ confirmation تداخل دارد |
| LLM direct decision | Alpha Arena, MAHORAGA, ai-auto-trading | ❌ برای ما ممنوع |
| meta-controller روی کاندیدهای ثبت‌شده | نزدیک‌ترین معادل: FinRL-Trading modularity | ✅ همان Exp1/Exp2 |
| read-only observation وقتی داده ناقص | ai-auto-trading (auto-degrade guard) | ✅ الهام برای OpenCode |
| multi-agent debate (bull/bear) | TradingAgents, ai-hedge-fund | ⚠️ فقط به‌عنوان «تحلیلگر»، نه جانشین قواعد |

**نتیجه:** سوروی، نقطهٔ روش ما را تأیید می‌کند: هستهٔ قاعده‌محور + لایهٔ انتخاب ограничен (meta-controller) + paper-only + kill-switch. هیچ‌جا **LLM سیگنال خرید/فروش مستقیم نداده که پایدار سودده باشد**، و پروژه‌های برندهٔ آنلاین اکثراً همان «harness خوب + هزینهٔ واقعی + گزارش صادقانه» را دارند — نه هوش بیشتر.

**منابع (2026-12-07):**
- [freqtrade / landscape — vibetrading.fun](https://vibetrading.fun/blog/top-ai-trading-github-projects-2026)
- [Eva Koroleva — AI crypto trading bots](https://xmarva.github.io/blog/2026/ai-crypto-trading/)
- [pinggy.io — Best AI Trading Agents 2026](https://pinggy.io/blog/best_ai_trading_agents/)
- [virattt/ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) · [TradingAgents](https://github.com/TauricResearch/TradingAgents) · [QuantAgents](https://github.com/EricJi-coder/QuantAgents) · [tiramisuice/ai-trader](https://github.com/tiramisuice/ai-trader)
- [gold-trading-bot (MT5)](https://github.com/sohailkakar60/gold-trading-bot) · [gold-trading-agent-xauusd](https://github.com/murtazamahboob/gold-trading-agent-xauusd) · [DRL-XAUUSD-Bot](https://github.com/kennycornellius-collab/DRL-XAUUSD-Bot)
