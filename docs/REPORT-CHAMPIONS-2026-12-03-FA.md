# گزارش جامع — الگوریتم قهرمان، ممیزی گیت، اپ نمایشگر و راهنمای لاگ‌ها

**تاریخ:** ۲۰۲۶-۱۲-۰۳ · **شاخه‌ی کار:** `arena/4dab924f-trade-mcp` · **آخرین کامیت:** `503bab6`
**این سند جایگزین نسخه‌ی قبلی گزارش است و شاملِ لینک‌ها، کد، راهنمای لاگ و همه‌ی نتایج است.**

---

## فهرست

1. [لینک‌های دانلود و گیت](#۱-لینکهای-دانلود-و-گیت)
2. [وضعیت شاخه‌ها و کامیت‌های کلیدی](#۲-وضعیت-شاخهها-و-کامیتهای-کلیدی)
3. [اپ نمایشگر — گزارش کامل](#۳-اپ-نمایشگر--گزارش-کامل)
4. [خواندن لاگ‌ها روی کامپیوتر](#۴-خواندن-لاگها-روی-کامپیوتر)
5. [خواندن لاگ‌ها از متاتریدر](#۵-خواندن-لاگها-از-متاتریدر)
6. [تست‌های انجام‌شده روی داده‌ی واقعی](#۶-تستهای-انجامشده-روی-دادهی-واقعی)
7. [باگ‌های موتور قهرمان](#۷-باگهای-موتور-قهرمان)
8. [برنامه‌ی اصلاح](#۸-برنامهی-اصلاح)

---

## ۱) لینک‌های دانلود و گیت

### ۱-۱) دانلود کل کد (tarball — سریع‌ترین راه)

| چه چیزی | لینک |
| :--- | :--- |
| **این شاخه + گزارش + اپ نمایشگر** | `https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/503bab6068d3c57d83fb8ffa9270928aec2aa8a0` |
| نسخه‌ی اپ نمایشگر (تگ‌شده) | `https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/78de9191f6390b6ddaa04b56d6eb645f02be79f2` |
| **کد الگوریتم قهرمان (آخرین)** | `https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/819757de68e021786d0fea1ef0374c311a28bf86` |
| **شاخه‌ی ممیزی (آخرین)** | `https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/094035bf802035061db02e2408378170a56afe85` |

نصب:

```bash
mkdir -p ~/trade-mcp-viewer-v2 && cd ~/trade-mcp-viewer-v2
curl -sSLo a.tgz "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/503bab6068d3c57d83fb8ffa9270928aec2aa8a0"
tar -xzf a.tgz --strip-components=1
python3 scripts/champions_viewer.py --port 8112
```

### ۱-۲) شاخه‌ها روی گیت‌هاب

| شاخه | لینک درخت | لینک آخرین کامیت |
| :--- | :--- | :--- |
| `arena/4dab924f-trade-mcp` (کار فعلی) | `https://github.com/enigmafarsco-lang/trade-mcp/tree/arena/4dab924f-trade-mcp` | `https://github.com/enigmafarsco-lang/trade-mcp/commit/503bab6` |
| `arena/5607d66c-trade-mcp` (کد قهرمان) | `.../tree/arena/5607d66c-trade-mcp` | `.../commit/819757d` |
| `arena/2fa1e0cd-trade-mcp` (ممیزی) | `.../tree/arena/2fa1e0cd-trade-mcp` | `.../commit/094035b` |
| `arena/1d5093ca-trade-mcp` | `.../tree/arena/1d5093ca-trade-mcp` | — |
| `arena/a1574c8f-trade-mcp` | `.../tree/arena/a1574c8f-trade-mcp` | — |
| `arena/d653402f-trade-mcp` | `.../tree/arena/d653402f-trade-mcp` | — |
| `arena/eda8c090-trade-mcp` | `.../tree/arena/eda8c090-trade-mcp` | — |
| `arena/f81b6b27-trade-mcp` | `.../tree/arena/f81b6b27-trade-mcp` | — |
| `main` | `.../tree/main` | `.../commit/fe4407a` |

### ۱-۳) مقایسه‌ی شاخه‌ها (مهم‌ترین لینک تشخیصی)

```
https://github.com/enigmafarsco-lang/trade-mcp/compare/5607d66c...2fa1e0cd
```

نسخه‌ی متنی همان مقایسه برای فایل‌های اصلی:

```bash
git fetch origin '+refs/heads/*:refs/remotes/origin/*'
git diff --stat origin/arena/5607d66c-trade-mcp origin/arena/2fa1e0cd-trade-mcp
```

خروجی واقعی:

| فایل | تغییر |
| :--- | :--- |
| `src/trade_mcp/m5_candle_trend_engine.py` | +۲۵۳ |
| `src/trade_mcp/all_weather_paper.py` | +۲۶۲ |
| `src/trade_mcp/multi_symbol_aw_v4.py` | +۳۸ |
| `src/trade_mcp/champions_paper_engine.py` | **۰** |
| `scripts/daytrade_champions_paper_live.py` | **۰** |
| `tests/test_champions_paper_live.py` | **۰** |

جمع‌بندی فنی: اسناد ممیزی `2fa1e0cd` موتورِ لایوِ `m5_candle_trend_engine.py` (استک `V5 + M5 Pullback Pro`) را نقد می‌کنند و `ChampionsPaperEngine` دست‌نخورده مانده — یعنی آن ممیزی می‌تواند برای همان الگوریتم لایو کامل درست باشد، ولی درباره‌ی این فایل چیزی اثبات نکرده است.

### ۱-۴) فایل‌های خام (raw) روی گیت‌هاب

```
# الگوریتم قهرمان
https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/arena/5607d66c-trade-mcp/src/trade_mcp/champions_paper_engine.py

# راننده‌ی لایو قهرمان
https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/arena/5607d66c-trade-mcp/scripts/daytrade_champions_paper_live.py

# آزمایشگاه پورتفوی/سایزینگ
https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/arena/5607d66c-trade-mcp/scripts/daytrade_champions_portfolio_lab.py

# موتور لایو که ممیزی شد
https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/arena/2fa1e0cd-trade-mcp/src/trade_mcp/m5_candle_trend_engine.py

# اپ نمایشگر (این شاخه)
https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/arena/4dab924f-trade-mcp/scripts/champions_viewer.py

# همین گزارش
https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/arena/4dab924f-trade-mcp/docs/REPORT-CHAMPIONS-2026-12-03-FA.md
```

### ۱-۵) کامیت‌های سازنده‌ی قهرمان

| هش کامل | لینک | محتوا |
| :--- | :--- | :--- |
| `b689f0dd58dcf33013dff446cf2b0a0637c7673a` | `.../commit/b689f0d` | لات‌سایز داینامیک + پورتفوی `M5+H1` + ممیزی ۵ ساله |
| `b08a1387fe6afd94c73247dc030eb924e68e9b11` | `.../commit/b08a138` | فوروارد-تسترِ لایو قهرمان (۲ موتور، `ORDERS=0`) |

### ۱-۶) کامیت‌های کلیدی زنجیره‌ی ممیزی

| هش | لینک | محتوا |
| :--- | :--- | :--- |
| `47ccabd2c01538246b004576b8bd165b319d26f7` | `.../commit/47ccabd` | کلیدهای تأخیر ورود/خروج + `docs/ENTRY-EXIT-LATENCY-FA.md` |
| `f07786bc402e59d87c4048edc60acee56c6fa9af` | `.../commit/f07786b` | رد شدن `give-back exit` |
| `643a4fc0e7c08fa600163401850797c345189b89` | `.../commit/643a4fc` | کشف باگ `stop_at_entry` |
| `ef1d7c310e4dd30e30c21a30b45312557852ecec` | `.../commit/ef1d7c3` | رفع آن با ثبت `stop_initial` |
| `1417569e90290dcf6012701a9b338b771a0b221f` | `.../commit/1417569` | آمار R فقط از ردیف‌های سالم |
| `094035bf802035061db02e2408378170a56afe85` | `.../commit/094035b` | آخرین: نسخه‌گذاری گزارش‌ها |

### ۱-۷) اسناد کلیدی ممیزی (خواندنی)

```
docs/ENTRY-EXIT-LATENCY-FA.md   ← سه شکایت شما و محل دقیق در کد
docs/BUG-STOP-INITIAL-FA.md     ← باگ استاپ اولیه، با اثبات عددی
docs/HOKM-GIVEBACK-FA.md        ← رد شدن قاعده‌ی give-back
docs/DO-JAM-FA.md               ← توزیع دوقله‌ای peak و ابطال حکم «استاپ باریک»
docs/KAR-DOROST-FA.md           ← «کار درست همین حالا»
docs/HOKM-PAYDAR-FA.md          ← شکست واک-فوروارد نمادی
docs/LOSING-HOURS-AND-SYMBOLS-FA.md
docs/CHAND-SAAT-FA.md           ← زمان لازم برای ۳۰ ردیف سالم
docs/DOOSTI-DADE-FA.md
```

همه در: `https://github.com/enigmafarsco-lang/trade-mcp/tree/arena/2fa1e0cd-trade-mcp/docs`

---

## ۲) وضعیت شاخه‌ها و کامیت‌های کلیدی

```
main                       fe4407a  (Merge PR #2)
arena/1d5093ca             شاخه‌ی قدیمی
arena/5607d66c   819757d   ← کد قهرمان + آزمایشگاه‌ها (۱۴ کامیت بالای b08a138)
arena/2fa1e0cd   094035b   ← ۴۰ کامیت ممیزی و اصلاح موتور لایو
arena/a1574c8f             شاخه‌ی جانبی
arena/d653402f             شاخه‌ی جانبی
arena/eda8c090             شاخه‌ی جانبی
arena/f81b6b27             شاخه‌ی جانبی
arena/4dab924f   503bab6   ← این شاخه: اپ نمایشگر + همین گزارش
```

### کامیت‌های این شاخه

| هش | توضیح |
| :--- | :--- |
| `8ae5ef38c0b307cc207b4a5e2ee3164ef1d02bde` | نسخه‌ی اول نمایشگر + دکمه‌ی Shutdown |
| `893b369` | نمایش خطا در صورت شکست `/api/data` |
| `c35ba35` | درج مستقیم `RAW_DATA` در HTML (رفع گیر روی `Loading...`) |
| `78de9191f6390b6ddaa04b56d6eb645f02be79f2` | افزودن تگِ جاافتاده‌ی `<button id="shutdown-btn">` |
| `503bab6068d3c57d83fb8ffa9270928aec2aa8a0` | همین گزارش |

---

## ۳) اپ نمایشگر — گزارش کامل

**فایل:** `scripts/champions_viewer.py` · ۵۳۵ خط · فقط کتابخانه‌ی استاندارد پایتون (بدون pip)

### ۳-۱) چه می‌کند

| قابلیت | جزئیات |
| :--- | :--- |
| نمودار کندلی | Canvas خالص، بدون CDN و بدون اینترنت |
| تایم‌فریم | M1 / M5 / M15 / H1 (بازنمونه‌گیری از M1 یا از تیک) |
| زوم | اسکرول ماوس، دکمه‌های `Zoom +` / `Zoom -` / `Reset` |
| پن | درگ با ماوس |
| معاملات | نشانگر ورود (سبز/قرمز) و خروج + خط اتصال + برچسب سود/زیان |
| منبع داده | داده‌ی شبیه‌سازی‌شده‌ی آفلاین طلا (پیش‌فرض) یا `--ticks <فایل.jsonl>` |
| خروجی گرفتن از پورت | دکمه‌ی قرمز **Shutdown** → `POST /api/shutdown` |

### ۳-۲) اجرا

```bash
cd ~/trade-mcp-viewer-v2
python3 scripts/champions_viewer.py --port 8112                 # داده‌ی شبیه‌سازی
python3 scripts/champions_viewer.py --port 8112 --ticks ~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_2026-12-02.jsonl
# مرورگر: http://127.0.0.1:8112
```

پورت پیش‌فرض `8055` است؛ برای اینکه با Studio تداخل نکند همیشه `--port 8112` (یا هر پورت آزاد دیگر) بدهید.

### ۳-۳) ساختار کد

| خط | بخش |
| :---: | :--- |
| ۲۴ | `generate_offline_gold_data()` — تولید کندل و معامله‌ی نمونه‌ی قطعی |
| ۸۴ | `load_ticks_jsonl()` — خواندن `s1_ticks_*.jsonl` و تبدیل به M1 |
| ۱۱۲ | `HTML_PAGE` — کل رابط کاربری (Canvas + JS) |
| ۱۶۷–۱۷۵ | دکمه‌های تایم‌فریم، زوم و `<button id="shutdown-btn">` |
| ۴۴۶ | `fetch('/api/shutdown', {method:'POST'})` |
| ۴۷۵ | `const RAW_DATA = __INLINE_DATA__;` — داده مستقیم در HTML تزریق می‌شود |
| ۴۹۸ | `do_GET` → `/` و `/api/data` |
| ۵۱۲ | `do_POST` → `/api/shutdown` (پاسخ می‌دهد و سرور را می‌بندد) |

### ۳-۴) چهار باگی که در مسیر ساخت رفع شد

| مشکل | علت | رفع |
| :--- | :--- | :--- |
| صفحه روی `Loading...` گیر می‌کرد | `fetch('/api/data')` و وابستگی به شبکه | درج مستقیم `RAW_DATA` در HTML (`c35ba35`) |
| خطای بی‌صدا | شکست fetch بدون پیام | نمایش پیام خطا (`893b369`) |
| صفحه کاملاً سفید | `document.getElementById('shutdown-btn').onclick` روی تگِ ناموجود ⇒ `TypeError` که کل اسکریپت را متوقف می‌کند | افزودن تگ دکمه (`78de919`) |
| تست بدون مرورگر | — | `curl -s http://127.0.0.1:8112/ \| grep -c Shutdown` باید `1` بدهد |

**درس قابل تعمیم:** هر `getElementById(...)` بدون بررسی `null` می‌تواند کل اپ را بی‌صدا از کار بیندازد؛ یک تست `grep` روی HTML خروجی این را می‌گیرد.

---

## ۴) خواندن لاگ‌ها روی کامپیوتر

### ۴-۱) لاگ تیک‌های خودمان (منبع تست‌ها)

مسیرها:

```
~/trade-mcp-live/logs/s1_ticks_<SYMBOL>_<YYYY-MM-DD>.jsonl
/media/joshua/SATA500/Trade/trade-mcp/logs/s1_ticks_<SYMBOL>_<YYYY-MM-DD>.jsonl
```

نام‌گذاری: `SYMBOL` با پسوند بروکر (مثل `XAUUSD_i`, `EURUSD_i`, `GER40_i`, `BITCOIN_i`).

قالب: هر خط یک JSON مستقل. کلیدهای نمونه:

```json
{"ts": 1764691200.123, "bid": 3712.45, "ask": 3712.75}
```

اگر کلیدها کوتاه باشند (`t`, `b`, `a`) همان معنا را دارند — کدهای بازپخش هر دو حالت را می‌خوانند.

دستورهای روزمره:

```bash
# فهرست و بازه‌ی هر نماد
ls -1 ~/trade-mcp-live/logs/s1_ticks_*.jsonl | sed 's/.*s1_ticks_//;s/_2026.*//' | sort -u
wc -l ~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_*.jsonl | tail -1

# اولین و آخرین تیک (تبدیل به زمان خوانا)
head -1 FILE | jq -r '.ts' | xargs -I{} date -u -d @{} +"%F %T"
tail -1 FILE | jq -r '.ts' | xargs -I{} date -u -d @{} +"%F %T"

# تبدیل به CSV برای اکسل
jq -r '[.ts,.bid,.ask]|@csv' FILE > out.csv

# دنبال‌کردن زنده
tail -f ~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_$(date -u +%F).jsonl
```

### ۴-۲) ژورنال معاملات

```
~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl     ← معاملات لایو/پیپر
~/trade-mcp-live/logs/champions_paper_live.json           ← وضعیت موتور قهرمان
reports/paper_live/*.json                                  ← گزارش‌های دوره‌ای
```

فیلدهای مهم هر ردیف ژورنال: `entry`, `exit`, `net_pnl_usd`, `exit_reason`, `opened_at`, `closed_at`, `initial_stop_dist_price`, `stop_initial`, `stop_final`, `peak_favorable`.

**نکته‌ی حیاتی:** فیلد سود، `net_pnl_usd` است نه `pnl_usd`. خواندن فیلد اشتباه باعث می‌شود درصد برد صفر چاپ شود (این خطا در یکی از گزارش‌های من رخ داد و در بخش ۶ تصحیح شده است).

```bash
# خلاصه‌ی سریع
jq -r '[.closed_utc, .engine, .net_pnl_usd, .exit_reason]|@tsv' multi_symbol_aw_v5_trades.jsonl | tail -20

# جمع سود و درصد برد
jq -s '{n:length, wins:[.[]|select(.net_pnl_usd>0)]|length,
        net:([.[].net_pnl_usd]|add)}' multi_symbol_aw_v5_trades.jsonl
```

### ۴-۳) بررسی سلامت لاگ قبل از هر تست

```bash
f=~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_2026-12-02.jsonl
echo "خطوط: $(wc -l < $f)"
head -1 $f | jq .        # ساختار
awk 'END{print "آخرین ts:", $0}' $f | head -c 200
# فاصله‌ی زمانی بزرگ = گپ فید (علت سکوت موتور)
```

قاعده: اگر میانه‌ی فاصله‌ی تیک‌ها بیش از چند ثانیه شد یا بازه‌ی فایل کمتر از ۴ ساعت بود، نتیجه‌ی بازپخش قابل اعتماد نیست.

---

## ۵) خواندن لاگ‌ها از متاتریدر

### ۵-۱) مسیرها

**ویندوز:**

```
C:\Users\<user>\AppData\Roaming\MetaQuotes\Terminal\<INSTANCE_ID>\logs\YYYYMMDD.log    ← ژورنال ترمینال
C:\Users\<user>\AppData\Roaming\MetaQuotes\Terminal\<INSTANCE_ID>\MQL5\Logs\YYYYMMDD.log ← لاگ اکسپرت‌ها
C:\Users\<user>\AppData\Roaming\MetaQuotes\Terminal\<INSTANCE_ID>\tester\logs\        ← استراتژی تستر
C:\Users\<user>\AppData\Roaming\MetaQuotes\Terminal\<INSTANCE_ID>\bases\<Server>\history\<SYMBOL>\*.hcc
```

**لینوکس (Wine):**

```
~/.wine/drive_c/users/<user>/AppData/Roaming/MetaQuotes/Terminal/<INSTANCE_ID>/logs/
```

ساده‌ترین راه پیدا کردنش: در متاتریدر **File → Open Data Folder** (پوشه‌ی داده باز می‌شود، سپس `logs/`).

### ۵-۲) پنجره‌های داخل ترمینال

| تب | چه چیزی نشان می‌دهد |
| :--- | :--- |
| **Journal** (Toolbox) | اتصال، ورود، خطاهای ترمینال |
| **Experts** | `Print()` اکسپرت‌ها — همان چیزی که راننده‌ی ما می‌نویسد |
| **Trade** | سفارش‌ها و فیل‌ها (برای ما `ORDERS=0` است، خالی می‌ماند) |

### ۵-۳) گرفتن تاریخچه‌ی کندل به CSV (برای تست چندساله)

1. `Tools → History Center` (کلید `F2`)
2. نماد (`XAUUSD_i`) و تایم‌فریم (`M5`) را انتخاب کنید و **Request** بزنید تا دانلود شود
3. `Export` → فرمت CSV
4. خروجی معمولاً: `Date,Time,Open,High,Low,Close,Volume,TickVolume`

### ۵-۴) گرفتن CSV از روی چارت

روی چارت → راست‌کلیک → `Save As` → یا `File → Save As` → فرمت `.csv` (بارهای چارت) یا `.html`.

### ۵-۵) خواندن همان CSV در تست ما

```bash
# تبدیل CSV متاتریدر به فرمت بازپخش ما
python3 - <<'PY'
import csv, json
src = "XAUUSD_i_M5.csv"
out = "m5_bars.jsonl"
with open(src, newline="", encoding="utf-8", errors="ignore") as f, open(out, "w") as w:
    for row in csv.reader(f):
        if not row or not row[0][:4].isdigit():
            continue                      # سرستون‌ها و خطوط تبلیغاتی
        d, t, o, h, l, c = row[0], row[1], row[2], row[3], row[4], row[5]
        ts = int(__import__("datetime").datetime.strptime(f"{d} {t}", "%Y.%m.%d %H:%M").replace(
            tzinfo=__import__("datetime").timezone.utc).timestamp())
        w.write(json.dumps({"ts": ts, "o": float(o), "h": float(h),
                            "l": float(l), "c": float(c)}) + "\n")
print("ok")
PY
```

توجه: ساعت CSV متاتریدر معمولاً **ساعت سرور بروکر** است، نه UTC. اگر بروکر `GMT+2/+3` باشد، سشن لندن ۰۸–۱۶ UTC در CSV می‌شود ۱۰–۱۸ — قبل از هر تست باید آفست را یک‌بار با مقایسه‌ی زمان تیک زنده تأیید کنید.

### ۵-۶) رمزگشایی لاگ متاتریدر

```bash
tail -n 100 ~/.wine/drive_c/users/*/AppData/Roaming/MetaQuotes/Terminal/*/logs/$(date +%Y%m%d).log
grep -i "error\|failed\|disconnect" .../logs/*.log | tail -30
```

---

## ۶) تست‌های انجام‌شده روی داده‌ی واقعی

### ۶-۱) روش مشترک همه‌ی تست‌ها

- موتور: `ChampionsPaperEngine(enable_accel_engines=False, risk_pct=1.5, min_h1_atr=5.0)`
- کندل‌سازی M5/M15/H1 از تیک‌ها (یا از کندل‌های MT5)
- هر کندل با چهار قیمت `O/L/H/C` به موتور تیک داده می‌شود
- اسپرد: اختلاف ask/bid همان لحظه (یا ثابت در تست کندلی)
- کارمزد/سواپ: صفر (مدل نشده)

### ۶-۲) مادر + فرزند روی ۲۸ فایل تیک طلا

قاعده‌ی فرزند: اگر بعد از N کندل M5 مادر **در سود** بود، فرزند با همان حجم باز می‌شود.

| سناریو | سود مادر | فرزند بسته‌شده | برد | سود فرزند | جمع |
| :--- | ---: | ---: | ---: | ---: | ---: |
| پایه | `37.60` | ۰ | — | `0.00` | **`37.60`** |
| ۲ کندل — همراه مادر | `37.88` | ۰ (باز ماند) | — | `0.00` | `37.88` |
| ۲ کندل — Strict | `37.95` | ۱ | ۱ | `+5.70` | `43.65` |
| ۳ کندل — همراه مادر | `38.84` | ۰ | — | `0.00` | `38.84` |
| ۳ کندل — Strict | `39.48` | ۱ | ۱ | `+4.31` | `43.79` |
| ۴ کندل — همراه مادر | `38.82` | ۰ | — | `0.00` | `38.82` |
| ۴ کندل — Strict | `38.05` | ۱ | ۱ | `+5.30` | `43.35` |

**اعتبار:** فقط ۱ معامله‌ی فرزند بسته شد ⇒ از نظر آماری بی‌معنی. صفر در ستون «فرزند» یعنی «باز مانده»، نه «بی‌سود».

### ۶-۳) مادر + فرزند روی ۱ سال (MT5، تکه‌های ۳ روزه)

| سناریو | فرزند | برد | سود فرزند | جمع |
| :--- | ---: | ---: | ---: | ---: |
| پایه | ۰ | — | `0.00` | `838.77` |
| ۲ کندل — همراه مادر | ۱۰۶ | ۴۴ | `−314.80` | `523.97` |
| ۲ کندل — Strict | ۱۱۲ | ۲۲ | `−682.32` | `156.45` |
| ۳ کندل — همراه مادر | ۹۰ | ۳۲ | `−225.35` | `613.42` |
| ۳ کندل — Strict | ۹۴ | ۱۷ | `−607.52` | `231.25` |
| ۴ کندل — همراه مادر | ۷۹ | ۳۲ | `−48.85` | `789.92` |
| ۴ کندل — Strict | ۸۲ | ۱۷ | `−526.39` | `312.38` |
| ۵ کندل — همراه مادر | ۶۲ | ۲۳ | `−1.83` | `829.62` |
| ۵ کندل — Strict | ۶۶ | ۱۵ | `−350.03` | `481.42` |
| ۶ کندل — همراه مادر | ۵۱ | ۲۴ | **`+203.24`** | **`1034.69`** |
| ۶ کندل — Strict | ۵۶ | ۲۰ | `−171.63` | `659.82` |

**تفسیر:** `Strict` (استاپ ۶ دلاری + سیو ۵۰٪ سود) در همه‌ی تأخیرها ضرر داد — با حجم ۰.۰۳–۰.۰۵ لات، ۶ دلار فقط ۱.۲–۲ دلار نوسان قیمت است. تنها حالت سودده `۶ کندل / همراه مادر` است و آن هم تک‌مسیره؛ پایه در دو اجرا `838.77` و `831.45` شد که نشان‌دهنده‌ی نویز اجراست.

### ۶-۴) بستن اجباری پس از N کندل

| قانون | معاملات | سود | دراوداون |
| :--- | ---: | ---: | ---: |
| پایه | ۱۸۳ | **`838.04`** | `20.4%` |
| ۲ کندل (۱۰ دقیقه) | ۲۶۷ | `678.71` | **`8.4%`** |
| ۳ کندل (۱۵ دقیقه) | ۲۶۴ | `624.53` | `9.9%` |
| ۴ کندل (۲۰ دقیقه) | ۲۶۰ | `689.71` | `10.7%` |
| ۶ کندل (۳۰ دقیقه) | ۲۵۶ | `395.79` | `12.9%` |

**تصحیح:** ستون «درصد برد» در آن اجرا نامعتبر بود (خواندن `pnl_usd` به‌جای `net_pnl_usd`). باید دوباره با فیلد درست اجرا شود. ستون‌های سود و دراوداون از `summary()` آمده‌اند و معتبرند.

### ۶-۵) خروج با کاهش شتاب سود

| قانون | معاملات | سود | دراوداون |
| :--- | ---: | ---: | ---: |
| پایه | ۱۸۳ | `782.52` | `21.8%` |
| `delta ≤ 0` | ۲۵۴ | `645.15` | `11.8%` |
| `delta ≤ 0.25×` | ۲۵۶ | `636.47` | `11.8%` |
| `delta ≤ 0.50×` | ۲۵۸ | **`752.60`** | **`12.5%`** |

**عدم تناقض با `HOKM-GIVEBACK-FA.md`:** آن سند قاعده‌ای را رد کرد که فقط با `peak ≥ 0.8 ATR` مسلح می‌شد (بازنده‌ها peak = ۰.۱۴R داشتند و هرگز فعال نمی‌شد). این‌جا قاعده از اولین سود فعال است و معیارش افت شتاب است، نه افت از سقف.

### ۶-۶) چرا این اعداد هنوز تصمیم‌ساز نیستند

1. **دلار بازپخش ≠ دلار لایو** — خودِ ممیزی تا ۳۷ برابر اختلاف نشان داد. متر قابل مقایسه **R** است.
2. اسپرد ثابت فرض شده؛ کمیسیون/سواپ صفر.
3. یک مسیر قیمت، بدون تقسیم زمانی و بدون `permutation null` ⇒ تفاوت ۱۰–۲۵٪ نویز است.
4. معاملات باز در پایان لاگ با سود شناور یا صفر شمرده می‌شوند.
5. نمادهای صفر-معامله در میانگین‌ها اثر می‌گذارند (خطایی که در `HOKM-GIVEBACK-FA.md` اعتراف و اصلاح شد).

---

## ۷) باگ‌های موتور قهرمان

از خواندن `origin/arena/5607d66c-trade-mcp:src/trade_mcp/champions_paper_engine.py`:

| # | ایراد | خط | اثر |
| :--- | :--- | :---: | :--- |
| A | گیت گرم‌شدن `h1 >= 25` است ولی فیلتر H4 به ۵۰ کندل H4 = **۲۰۰ کندل H1** نیاز دارد ⇒ `htf_h4_unavailable` | ۳۸۴ / ۵۳۹ | سکوت موتور روی لاگ‌های ۴–۸ روزه — همان چیزی که ۱۶ نماد را صفر-معامله کرد |
| B | پس از بستن در همان کندل، ورود مجدد فوراً مجاز است (بدون کول‌داون) | ۵۷۲ | churn: خروج با bid، ورود با ask |
| C | تریل فقط روی **بستن کندل** جابه‌جا می‌شود؛ مسیر تیک استاپ را بالا نمی‌برد | ۵۱۳–۵۲۸ | یک کندل M5 عقب‌نشینی بی‌دفاع |
| D | `best_px` درون‌کندلی آپدیت می‌شود ولی استاپ H1 فقط در بستِ کندل اعمال می‌شود | ۶۹۰–۷۰۰ | حالت مختلط دو تایم‌فریم |
| E | گیت‌های ناهماهنگ: M5=۳۵، H1=۵۵، H4=۲۰۰ | ۳۸۴ / ۴۰۶ | دوره‌های مرده، بدون لاگ دلیل |
| F | گزارش: `pf = 99` به‌جای `None`، بدون `peak_R`/MFE/MAE/دلیل سکوت | ۸۹۰–۹۲۸ | همان دسته خطایی که R را باد کرد |

**نکته‌ی مثبت:** `initial_stop_dist_price` از ابتدا ذخیره می‌شود ⇒ باگ `stop_at_entry` این‌جا وجود ندارد و R قابل محاسبه‌ی درست است.

---

## ۸) برنامه‌ی اصلاح

| مرحله | کار | معیار پایان |
| :--- | :--- | :--- |
| ۱ | هارنس بازپخش قطعی با هش ورودی و خروجی JSON ثابت | یک دستور، همان عدد، هر بار |
| ۲ | فقط ابزار (صفر تغییر رفتار): `stop_initial`, `peak_R`, `MFE/MAE`, `exit_reason`, `silent_bars_by_reason` | گزارش «چرا سکوت کردم» برای ۲۲ نماد |
| ۳ | همه‌ی اعداد به R، هر نماد، تقسیم زمانی ۸/۴ ماه + permutation null | جدول پذیرش/رد |
| ۴ | اصلاح یکی‌یکی A→B→C→D/E پشت کلید پیش‌فرض-خاموش | رفتار بدون تغییر تا روشن‌شدن |
| ۵ | روشن‌کردن کلید فقط با برتری بیرون‌نمونه و چند-نمادی | تصمیم مستند، وگرنه خاموش |

**اولویت اول:** ایراد **A** — تا وقتی موتور روی بخش بزرگی از دیتا معامله نمی‌کند، هیچ‌کدام از جدول‌های بخش ۶ قابل تعمیم نیست.

---

### پیوست: نسخه‌های دقیق تست‌شده

```
موتور قهرمان : origin/arena/5607d66c-trade-mcp @ 819757de68e021786d0fea1ef0374c311a28bf86
ممیزی        : origin/arena/2fa1e0cd-trade-mcp  @ 094035bf802035061db02e2408378170a56afe85
اپ نمایشگر   : origin/arena/4dab924f-trade-mcp  @ 78de9191f6390b6ddaa04b56d6eb645f02be79f2
همین گزارش   : 503bab6068d3c57d83fb8ffa9270928aec2aa8a0
```
