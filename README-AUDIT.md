# بررسی الگوریتم و آزمون آفلاین — این شاخه

این شاخه فقط یک چیز اضافه می‌کند: یک بازبینی مستقل از الگوریتم‌های معاملاتیِ
`arena/2fa1e0cd-trade-mcp` و یک ابزار آفلاینِ فقط‌خواندنی که همان سبک
«سوار شدن روی موج شتاب‌دار M1 / تیک ثانیه‌ای» را روی دادهٔ خودتان می‌آزماید.

| فایل | چیست |
|---|---|
| [`docs/ALGORITHM-AUDIT-FA.md`](docs/ALGORITHM-AUDIT-FA.md) | گزارش کامل: ۱۰ ایراد با مسیر فایل و خط، باگ «تشخیص شتاب»، باگ قانون خروج، مسیر دقیق لاگ‌ها، و جدول آزمون‌ها |
| [`scripts/audit_owner_tick_wave.py`](scripts/audit_owner_tick_wave.py) | آزمون آفلاینِ سبک شما روی `logs/s1_ticks_<SYM>_<DATE>.jsonl` — تقسیم پنجره بر اساس **زمان**، هدف ۱/۲ دلار، تا ۲۰ پوزیشن هم‌زمان، اسپرد و تأخیر واقعی |
| [`tests/test_audit_owner_tick_wave.py`](tests/test_audit_owner_tick_wave.py) | ۲۸ تست hermetic: باگ «حرکت خطی = شتاب»، خواندن `.jsonl.gz`، سشن جدا برای هر فایل، `--diag`، `--inspect`، و بلوک `engine vs style` |
| [`scripts/replay_journal_on_ticks.py`](scripts/replay_journal_on_ticks.py) | همان معامله‌های ضبط‌شدهٔ ژورنال را روی تیک‌های همان لحظه با استاپ ۱.۵/۲/۳ برابر دوباره اجرا می‌کند. زیر ۳۰ ردیف سالم گزارش نمی‌دهد |
| [`tests/test_replay_journal_on_ticks.py`](tests/test_replay_journal_on_ticks.py) | ۱۴ تست: قانون «استاپ پهن‌تر روی معاملهٔ برنده هیچ‌وقت بهتر نمی‌شود»، رد کردن `horizon` با استاپ پهن‌تر، و اینکه تیکِ ناهم‌جهان با ژورنال باید هشدار بدهد |
| [`scripts/brief_report.py`](scripts/brief_report.py) | **شروع از اینجا.** همهٔ ابزارها را در یک پاس اجرا می‌کند و یک فایل کوتاه `arena-0128583f/report.txt` می‌سازد که فقط باید کپی شود |
| [`tests/test_brief_report.py`](tests/test_brief_report.py) | ۶ تست: گزارش نباید در `logs/` بنویسد، نباید نتیجهٔ منفی را «بهترین» بنامد، و یک بخش خراب نباید کل گزارش را از بین ببرد |
| [`scripts/find_logs.py`](scripts/find_logs.py) | کل دیسک را بر اساس نام فایل می‌گردد و می‌گوید لاگ‌ها کجا هستند، کدام ژورنال قابل‌استفاده است، و کدام فایل‌ها هم‌نام با حجم متفاوت‌اند |
| [`scripts/research_wave_literature.py`](scripts/research_wave_literature.py) | چهار آزمون پژوهشی روی تیک‌ها: نقشهٔ رژیم در چند افق زمانی، هزینهٔ اسپرد در شتاب، منوی خروج روی همان ورودها، و نردبان هم‌زمانی با سنجهٔ net/DD |
| [`tests/test_research_wave_literature.py`](tests/test_research_wave_literature.py) | ۱۱ تست: ابزار باید بتواند «رد» بگوید، نمونهٔ کوچک را نتیجه نخواند، و روند همیشه-برگشتی را ببیند |
| [`docs/COMMITS-LOGS-RESEARCH-FA.md`](docs/COMMITS-LOGS-RESEARCH-FA.md) | بررسی ۳۶۳ کامیت، محل دقیق لاگ‌ها با شاهد کد، و چهار ادعای روش در آینهٔ ادبیات با ارجاع |
| [`docs/NEXT-ON-YOUR-MACHINE-FA.md`](docs/NEXT-ON-YOUR-MACHINE-FA.md) | برنامهٔ اجرا روی ماشین خودتان با دادهٔ واقعی: کدام دستور، چه انتظاری، و از چه عددی به بعد آزمون بی‌اعتبار است |
| `--journal` داخل ابزار | بلوک `engine vs style`: جمع P&L موتور روی همان نماد در همان پنجرهٔ زمانی. اول تعداد معامله، بعد دلار |

پنج حالت‌این ابزار که «۰ معامله» را از «سبک بد» جدا می‌کنند: `density` (تیک به‌قدر کافی هست؟)، `holes`/`gap_in_window` (حفرهٔ ضبط)، `--diag` (چرا هر پنجره رد شد)، `--inspect` (ژورنال پوشش دارد؟) و `exit 2` (داده نیامده).

## اجرا روی دادهٔ خودتان (فقط‌خواندنی، ORDERS=0)

```bash
cd ~/trade-mcp-live
# یک روز، یک نماد، هدف ۱ و ۲ دلار، ۱ و ۶ پوزیشن هم‌زمان
python3 /path/to/scripts/audit_owner_tick_wave.py \
    --logs-dir logs --symbol XAUUSD_i --day 20261202 \
    --targets 1 2 --max-positions 6

# ۸ روز، با تقسیم سشن بر فایل و توضیح هر پنجرهٔ رد‌شده
python3 /path/to/scripts/audit_owner_tick_wave.py \
    --logs-dir logs --symbol XAUUSD_i \
    --day 20261126 20261127 20261128 20261129 20261130 20261201 20261202 20261203 20261204 \
    --targets 1 2 --max-positions 6 --per-file --diag --json /tmp/out.json

# فقط ببین ژورنال‌ها چقدر پوشش دارند (قبل از هر تحلیل پهنای استاپ)
python3 /path/to/scripts/audit_owner_tick_wave.py --logs-dir logs --inspect

# سبک در برابر موتور فعلی، در همان پنجرهٔ زمانی
python3 /path/to/scripts/audit_owner_tick_wave.py \
    --logs-dir logs --symbol XAUUSD_i --day 20261202 --targets 1 \
    --journal logs/multi_symbol_aw_v5_trades.jsonl
```

**قبل از هر نتیجه‌گیری، خط `density` را بخوان.** اگر پنجره به‌طور میانگین
کمتر از `--min-quotes` quote داشته باشد، ابزار هشدار می‌دهد و جدول همه‌صفر
می‌شود — ‏«۰ معامله» آنجا یعنی داده پراکنده است، نه اینکه سبک بد است.
حفره‌های ضبط (`holes > 3s`) هم پنجره را با دلیل `gap_in_window` رد می‌کنند.

هیچ چیز در `logs/` یا `reports/` نوشته نمی‌شود. خروجی متنی به stdout است.
برای هر نماد و هر روز یک اجرا بگذارید؛ برای انتخاب آستانه، نصف روزها را
train و نصف دیگر را **یک‌بار** validate کنید.

## دستاورد اصلی گزارش

1. `scripts/daytrade_tick_accel_paper.py` شتاب را با تقسیم پنجره **بر تعداد**
   tick تشخیص می‌دهد، نه بر زمان؛ روی حرکت کاملاً یکنواخت هم سیگنال می‌دهد.
2. قانون خروج (هدف ۰.۵$ / استاپ ۶$ / timeout ۲۰s) در ۱۱ معاملهٔ ثبت‌شده ۱۰ بار
   `max_hold_timeout` خورد — هدف دست‌نیافتنی، استاپ صفر بار فعال.
3. «۲–۲۰ معاملهٔ هم‌زمان» در آن کد وجود ندارد (`open_pos` یک شیء است).
4. روی tape ساختگی با موج پایدار، سبک شما **سودده** است؛ روی tape نویزی با
   همان الگوریتم **ضررده**. پس مسئله، تشخیص موج است نه خودِ سبک.

**هیچ سفارش، deploy یا تغییری در نصب زنده انجام نشد.** مستند فوق شرح کامل
مدل‌های داده، محدودیت‌ها و مسیر لاگ‌ها را دارد.
