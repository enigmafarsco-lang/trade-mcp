# تست آفلاین روی کامپیوتر خودتان (ویندوز + متاتریدر ۵ الپاری)

این پوشه یک **کیت تست آفلاین** است: داده‌ی یک سال گذشته‌ی طلای الپاری را از متاتریدر خودتان می‌خواند، الگوریتم قهرمان (baseline) و ارتقای تأییدشده (pyramid_1r) را روی آن بازپخش می‌کند، و یک بلوک نتیجه چاپ می‌کند که شما کپی می‌کنید و به چت برمی‌گردانید.

> **مهم — امنیت:** این کیت فقط **خواندنی** است. هیچ سفارشی نمی‌فرستد، هیچ لاگینی نمی‌خواهد، به اینترنت وصل نمی‌شود (به‌جز دانلود اولیه‌ی فایل‌ها). `ORDERS=0`. فقط تاریخچه‌ی قیمت را از متاتریدر کپی می‌کند.
>
> **شفاف‌سازی:** من نمی‌توانم مستقیم وارد کامپیوتر شما شوم. این کیت + دستورهای زیر دقیقاً همان کاری را می‌کنند که خواستید: فایل‌ها را روی کامپیوتر شما می‌آورند، تست را روی داده‌ی خودتان اجرا می‌کنند، و نتیجه را چاپ می‌کنند.

---

## لینوکس — یک دستور که خودش همه‌کار را می‌کند (روش پیشنهادی)

اگر روی لینوکس هستید و لاگ‌ها در `~/trade-mcp-live/logs` هستند، این بلوک را یک‌جا در ترمینال بزنید. خودش پوشه می‌سازد، دانلود می‌کند، روی لاگ‌های ضبط‌شده تست می‌زند، یک سال داده را تست می‌کند، و `report.txt` را چاپ می‌کند:

```bash
cd ~/lat-audit
rm -rf champions-offline && mkdir -p champions-offline
cd champions-offline
curl -sSLo a.tgz --retry 3 "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/refs/heads/arena/c731f5dd-trade-mcp"
tar -xzf a.tgz --strip-components=1 --wildcards '*/scripts/champions_offline_report.py' '*/research/champions_upgrade/*'
rm -f a.tgz
python3 scripts/champions_offline_report.py --logs-dir ~/trade-mcp-live/logs --symbol XAUUSD_i --year-reference
echo
echo "================= این فایل را کپی کن ================="
cat report.txt
```

- **بخش ۱ و ۲:** روی تیک‌های ضبط‌شده‌ی خودتان (`s1_ticks_XAUUSD_i_*.jsonl`). اگر کمتر از ~۹ روز باشد، هشدار گرم‌شدن می‌دهد (موتور M5 و هرم فعال نمی‌شوند) — این طبیعی است.
- **بخش ۳ (یک سال):** با `--year-reference` سال مرجع عمومی دانلود می‌شود و برچسب می‌خورد که **داده‌ی الپاری شما نیست**. برای داده‌ی خود الپاری: `ExportGoldM1.mq5` را در متاتریدر اجرا کنید (یک‌بار)، فایل `xauusd_m1_year.csv` در `MQL5/Files` ساخته می‌شود؛ بعد همین دستور را با `--mt5-csv /path/to/xauusd_m1_year.csv` دوباره بزنید (یا فایل را کنار کیت کپی کنید تا خودکار پیدا شود).
- تست یک‌ساله چند دقیقه طول می‌کشد (بسته به CPU)؛ پیشرفت روی stderr چاپ می‌شود و گزارش در پایان.
- فقط خواندن. `ORDERS=0`. هیچ توکن/لاگینی نمی‌خواهد.
- اگر نماد طلای شما فرق دارد: `--symbol XAUUSD` یا هر نامی که در لاگ‌ها هست.

---

## پیش‌نیازها (روش ویندوز — پایین)

1. **ویندوز** (پکیج MetaTrader5 فقط روی ویندوز کار می‌کند).
2. **Python 3.10+** از [python.org/downloads](https://www.python.org/downloads/) — موقع نصب تیک **"Add python.exe to PATH"** را بزنید.
3. **متاتریدر ۵** نصب‌شده و **لاگین‌شده به حساب الپاری** (برای خواندن تاریخچه).

---

## قدم ۱ — فایل‌ها را روی کامپیوتر خود بیاورید

### روش آ (ساده‌تر، با مرورگر)
این لینک را در مرورگر باز کنید (باید به GitHub لاگین باشید و به مخزن دسترسی داشته باشید):

```
https://github.com/enigmafarsco-lang/trade-mcp/archive/refs/heads/arena/c731f5dd-trade-mcp.zip
```

فایل ZIP را دانلود و **Extract** کنید. پوشه‌ای به نام `trade-mcp-arena-c731f5dd-trade-mcp` ساخته می‌شود.

### روش ب (اگر git دارید)
در PowerShell یا cmd:

```bat
git clone --depth 1 --branch arena/c731f5dd-trade-mcp https://github.com/enigmafarsco-lang/trade-mcp.git champions-test
```

### سپس به پوشه‌ی کیت بروید
در PowerShell یا cmd (مسیر را با محل واقعی خود عوض کنید):

```bat
cd trade-mcp-arena-c731f5dd-trade-mcp\research\champions_upgrade
```

---

## قدم ۲ — تست را اجرا کنید

### روش آسان: یک کلیک
فایل **`OFFLINE-TEST.cmd`** را در همان پوشه **دابل‌کلیک** کنید. خودش:
- پکیج‌های لازم را نصب می‌کند،
- یک سال داده‌ی طلا را از متاتریدر می‌خواند،
- تست را اجرا می‌کند و بلوک نتیجه را چاپ می‌کند.

فقط مطمئن شوید متاتریدر باز و لاگین است.

### روش دستی (اگر می‌خواهید کنترل کنید)
در همان پوشه، این سه دستور را به‌ترتیب بزنید:

```bat
python -m pip install MetaTrader5 numpy
python export_mt5_data.py --days 365
python run_offline_test.py --data alpari_gold_m1.csv.gz
```

- دستور دوم فایل `alpari_gold_m1.csv.gz` و `alpari_gold_m1.spec.json` را می‌سازد (مشخصات نماد بروکر شما).
- دستور سوم تست را اجرا می‌کند. **هر واریانت ممکن است چند دقیقه طول بکشد** (یک سال داده ≈ ۳۷۰ هزار کندل). صبر کنید تا تمام شود.

---

## قدم ۳ — نتیجه را کپی کنید و به چت برگردانید

در پایان، چیزی شبیه این چاپ می‌شود:

```
=== CHAMPIONS OFFLINE RESULT v1 (copy ALL lines between the markers) ===
kit=offline-kit-1.0 data=alpari_gold_m1.csv.gz bars=... range=...
spread_usd med=... spec=... contract=... tick_value=...
params capital=1000.0 risk=1.5% commission=7.0 fingerprint=...
baseline           n=... net=... pf=... wr=... dd=... expR=... top5=...
pyramid_1r         n=... net=... pf=... wr=... dd=... expR=... top5=...
delta(pyramid_1r - baseline) net=...
pyramided=... maxvol=... pyramid_net=...
=== END CHAMPIONS OFFLINE RESULT ===
```

**همه‌ی خط‌های بین دو علامت `===` را کپی کنید** و در چت بفرستید. اگر خواستید، فایل `offline_result.json` را هم پیوست کنید (جزئیات کامل هر معامله).

---

## اگر می‌خواهید روی «داده‌ی ضبط‌شده‌ی خودتان» تست کنید

کیت دو نوع داده‌ی ضبط‌شده را می‌پذیرد:

### کندل M1 (CSV)
ستون‌ها: `time_utc` (یا `time`/`datetime`)، `open,high,low,close`، و اختیاری `spread_points` (هر point = 0.001 دلار) یا `spread_usd`. اگر ستون اسپرد نباشد، پیش‌فرض ۰.۳۰ دلار استفاده می‌شود (با `--spread-usd` عوض کنید).

```bat
python run_offline_test.py --data C:\path\to\your_m1.csv
```

### تیک‌های ضبط‌شده (CSV یا JSONL)
ستون‌ها: `time` + `bid` + `ask`. کیت خودش آن‌ها را به کندل M1 تبدیل می‌کند.

```bat
python run_offline_test.py --ticks C:\path\to\your_ticks.csv
```

> اگر فرمت فایل ضبط‌شده‌ی شما فرق دارد، **فقط سطر عنوان (header) + ۳ سطر نمونه** را برایم بفرستید تا یک آداپتور دقیق برایش بنویسم.

---

## خودآزمایی (اختیاری ولی توصیه‌شده)

قبل از تست اصلی، این را بزنید تا مطمئن شوید آزمایشگاه دقیقاً برابر موتور اصلی است:

```bat
python run_offline_test.py --data alpari_gold_m1.csv.gz --check
```

باید چاپ کند: `PRISTINE SELF-TEST: PASS`.

---

## گزینه‌های مفید

| گزینه | کار |
| :--- | :--- |
| `--symbol XAUUSD` | اگر چند نماد طلا دارید، نماد دقیق را بدهید (export) |
| `--terminal "C:\...\terminal64.exe"` | مسیر متاتریدر اگر چند ترمینال دارید (export) |
| `--time-shift-hours -2` | اگر ساعت داده server-time است نه UTC (export) |
| `--commission 0` | کمیسیون هر لات رفت‌وبرگشت؛ الپاری استاندارد شاید ۰ باشد |
| `--variants baseline pyramid_1r pyramid_05r` | واریانت‌های بیشتر |
| `--start 2025-01-01 --end 2025-07-01` | محدود کردن بازه‌ی تست |
| `--spread-usd 0.35` | اسپرد پیش‌فرض اگر فایل ستون اسپرد ندارد |

---

## رفع اشکال

| مشکل | راه‌حل |
| :--- | :--- |
| `Python not found` | Python را نصب کنید و تیک "Add to PATH" را بزنید؛ پنجره را ببندید و دوباره باز کنید |
| `MetaTrader5 package not installed` | `python -m pip install MetaTrader5 numpy` (فقط ویندوز) |
| `MT5 initialize() failed` | متاتریدر را باز و لاگین کنید؛ یا `--terminal` را با مسیر دقیق بدهید |
| `No history downloaded` | در متاتریدر چارت طلای M1 را باز کنید، Tools > Options > Charts > Max bars in chart را زیاد کنید، چارت را به عقب اسکرول کنید تا تاریخچه بار شود، دوباره اجرا کنید |
| ساعت‌ها جابه‌جا به‌نظر می‌رسد | بازه‌ی چاپ‌شده را با چارت مقایسه کنید؛ اگر فرق دارد `--time-shift-hours -2` یا `-3` |
| تست خیلی کند است | طبیعی است؛ یک سال داده چند دقیقه per واریانت. یا `--start/--end` را محدود کنید |

---

## معنی عددها (خلاصه)

- `net`: سود خالص پس از کمیسیون (دلار) روی ۱۰۰۰ دلار سرمایه‌ی مجازی.
- `pf`: profit factor = سود ناخالص ÷ ضرر ناخالص. بالای ۱ یعنی سودده.
- `dd`: بیشترین دراوداون (افت قله‌به‌دره) به دلار.
- `wr`: نرخ برد٪. `expR`: امید ریاضی بر حسب R. `top5`: سهم ۵ معامله‌ی برتر از سود ناخالص.
- `delta`: تفاوت سود pyramid منهای baseline. اگر مثبت و در چند بازه تکرار شود، ارتقا روی داده‌ی **شما** هم کار می‌کند.

> این نتایج **پژوهشی** هستند، نه سیگنال زنده. قبل از روشن‌کردن هر کلیدی در حساب واقعی، روی داده‌ی خودتان و در چند بازه تأیید بگیرید. سواپ شبانه مدل نشده؛ کمیسیون پیش‌فرض ۷ دلار per لات است (با `--commission` تنظیم کنید).
