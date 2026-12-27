# انتقال Candle Replay Studio از `arena/fa14e785-trade-mcp` + دادهٔ ۷ ماههٔ تیک‌ثانیه

این سند خلاصهٔ خواندن کامل شاخهٔ `arena/fa14e785-trade-mcp` (نوک: `021611f`)،
فایل‌هایی است که روی شاخهٔ فعلی (`arena/97fddb42-trade-mcp`) آورده شدند، و
وضعیت دادهٔ هفت‌ماهه در سندباکس برای کار روی **موتور تیک‌ثانیه**.

## ۱) شاخهٔ `fa14e785` چه کار کرده بود؟

نسبت به `main`، این شاخه ۳۱۳ فایل و حدود ۳۴۵ هزار خط اضافه کرده است:

1. **استودیوی بازپخش کندلی/تیک (هستهٔ اصلی)**
   - `src/trade_mcp/candle_replay.py`: پارس تیک‌های JSONL/CSV/TSV (فشرده و خام)،
     تجمیع به کندل، `replay_tick_stream` (جریان تیک‌ثانیهٔ CFAR/کراس/سرعت)،
     `replay_one_candle`، ماتریس گزارش و بهینه‌ساز، کش باینری تیک و کشف خودکار فایل.
   - `scripts/candle_replay_studio.py` + `src/trade_mcp/web/candle_replay.html`:
     وب‌اپ فقط‌خواندنی (`ORDERS=0`، بدون اتصال به MT5) با تب‌های معامله روی تیک،
     سرعتی، هم‌جهت، کراس، استاپ، CFAR، معاملات CFAR، **موتورها** و توضیحات؛
     فهرست تاریخچهٔ ماهانه (`/api/history`) و اجرای موتورها (`/api/motors`).
   - ابزارهای همراه: `candle_replay_report.py`، `diagnose_alpari_data.py`،
     `download_mt5_days.py` (تبدیل لاگ رکوردر به آرشیو روزانهٔ استاندارد).

2. **موتور تیک‌ثانیه (`src/trade_mcp/motors.py`)**
   - خانواده‌های کراس/CFAR، سرعت، `v2_ribbon`، بسکت امیر، `phase10_amir_gs`،
     `ma3000_h1_be`، `pro_trend_q75` (حالت M1 زمان‌مبنا) و در نوک شاخه
     **`compound_ptq_u4`** (ترکیب PTQ + User4 با توالی لات هرمی/تکرار و فیلترهای
     MA کاملاً causal با پنجرهٔ زمانی M1 برای برابری تراکم تیک).
   - ورودی موتور روی **تیک یک‌ثانیه** نرمال/ری‌سمپل می‌شود (`_resample_1s`)؛
     `run_motors(rows, motors_cfg)` API اصلی تحقیق است.
   - `pro_trend_starter.py` موتور شروع روندی است که `pro_trend_m1`/`compound_ptq_u4`
     موقع اجرا از آن import می‌کنند (وابستگی numpy).

3. **دادهٔ آماده‌سازی یک‌ساله/ماهانه بدون MT5**
   - `scripts/prepare_xau_1s.py`: دانلود هفته‌ای تیک Dukascopy از میرر گیت‌هاب
     (`Touhid-HZ/xauusd-tick-data-YYYY`) و تبدیل به فایل روزانهٔ
     `{"ts","bid","ask"}` با وضوح ۱ ثانیه (آخرین تیک هر ثانیه).
   - `scripts/build_tick_pickles.py`: ساخت pickle ماهانه از CSVهای هفتگی.

4. **آرشیو تاریخچه در ریپو (`history/`)**
   - `2026-06/`: تیک یک‌ثانیه‌ای `XAUUSD_i` الپاری (دادهٔ unseen برای OOS، ۱۷ روز غیرخالی).
   - `2026-09` تا `2026-12/`: کندل ۱ دقیقه، معاملات امیر و بهینه‌شده و تنظیمات؛
     نوامبر/دسامبر علاوه بر آن `ticks.csv.gz` خام هم دارد.

5. **تحقیق‌های تجربی (در این انتقال نیامده‌اند، روی `fa14e785` مانده‌اند)**
   - فازهای ۱۰ تا ۴۸ (`scripts/phase*.py` و `amir_*.py`)، خانوادهٔ `shape_*`
     (atlas/موتورهای CFAR/گرادیان/رژیم ساعتی و…)، گزارش کامل امیر، و سیستم
     `champions-offline/` (واردشده از `arena/9bbc2e2a`). این‌ها آزمایش‌های روی
     داده بودند، نه خودِ اپ استودیو؛ برای کار موتور تیک‌ثانیه هستهٔ بند ۱ و ۲ کافی است.

6. **پریست‌ها و تست‌ها**: پوشهٔ `presets/` (تنظیمات CFAR و موتورها) و تست‌های
   `test_candle_replay*.py`، `test_motors.py`، `test_prepare_xau_1s.py`،
   `test_download_mt5_days.py`، `test_settings_presets.py`، `test_studio_history_index.py`.

## ۲) در این شاخه چه آورده شد؟

فایل‌های بالا (بند ۱، ۲، ۳، ۴، ۶) عیناً از `fa14e785` روی این شاخه کپی شدند
(هم‌پوشانی با تغییرات این شاخه نسبت به `main` صفر بود؛ شاخه عوض نشده است).

دو اصلاح کوچکِ لازم هنگام انتقال:

- `tests/test_studio_history_index.py`: حذف assert مربوط به تب «واریانس/انحراف
  معیار» (`paneVarSd`) که در خودِ `fa14` با کامیت `fb294ed` حذف شده بود ولی
  تستش مانده و در نوک `fa14` هم fail می‌شد.
- `pyproject.toml`: افزودن `numpy>=1.26` به extrasـِ `dev`؛ چون
  `motors._run_pro_trend_m1` (و در نتیجه `compound_ptq_u4` و `pro_trend_q75`
  در حالت M1) موقع اجرا `pro_trend_starter` را import می‌کند و آن numpy می‌خواهد.
  خودِ سرور/صفحهٔ استودیو و هستهٔ MCP همچنان stdlib-only هستند.

تست‌ها (در `.venv` با pytest و numpy):

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest \
  tests/test_candle_replay.py tests/test_candle_replay_studio_server.py \
  tests/test_motors.py tests/test_prepare_xau_1s.py \
  tests/test_download_mt5_days.py tests/test_settings_presets.py \
  tests/test_studio_history_index.py -q
```

## ۳) دادهٔ ۷ ماه گذشته در سندباکس (تیک‌ثانیه)

بازهٔ هفت‌ماههٔ ژوئن تا دسامبر ۲۰۲۶ — همان «7M»ای که در کامیت پریتی استودیو
(`821e6be`) به آن اشاره شده (ژوئنِ unseen + ژوئیه تا دسامبر):

| محل | فید | ساعت | محتوا |
|---|---|---|---|
| `data/xau_1s_2026-06_12/XAUUSD_duka/` | Dukascopy `XAUUSD_duka` | UTC واقعی | فایل روزانهٔ یک‌ثانیه‌ای، ۱۷۴ روز |
| `data/xau_1s_2026-06_12/by_month/YYYY-MM/` | لینک نمادین به همان فایل‌ها | — | برش ماهانه برای بارگذاری سبک در استودیو |
| `history/2026-06/` (کامیت‌شده) | Alpari `XAUUSD_i` | ساعت نمودار بروکر | تیک یک‌ثانیه‌ای ژوئن، OOS |
| `history/2026-09..12/` (کامیت‌شده) | Alpari | ساعت نمودار | کندل M1 + معاملات + تیک خام نوامبر/دسامبر |

جزئیات دادهٔ ساخته‌شدهٔ سندباکس (`MANIFEST.json` کنار داده‌ها هم هست):

- بازهٔ UTC: `2026-06-01T00:00:00` تا `2026-12-20T23:59:59`، مجموع **۱۰٬۲۶۲٬۸۰۵ ردیف**
  در ۱۷۴ فایل روزانه (حدود ۶۴ مگابایت فشرده). اسپرد نمونه: میانگین ۰٫۶۶۳، میانه ۰٫۶۱۰ دلار.
- تعداد ردیف ماهانه: ژوئن ۱٬۵۹۳٬۲۶۹ · ژوئیه ۱٬۵۹۳٬۱۸۸ · اوت ۱٬۳۹۱٬۳۳۵ ·
  سپتامبر ۱٬۴۹۵٬۴۶۸ · اکتبر ۱٬۴۶۲٬۴۷۳ · نوامبر ۱٬۶۳۷٬۰۶۴ · دسامبر (۱ تا ۲۰) ۱٬۰۹۰٬۰۰۸.
- ۲۱ تا ۲۷ دسامبر هنوز در میرر منتشر نشده بود (درخت گیت‌هاب ۲۰۲۶ در چک سندباکس
  در ۲۰۲۶-۱۲-۲۷ تا `w51` می‌رسید و `w52` خطای 404 می‌داد)؛ با انتشار `w52`
  همان دستور زیر ادامهٔ دسامبر را هم می‌سازد.
- این پوشه زیر `data/` است که در `.gitignore` هست: در سندباکس می‌ماند و کامیت
  نمی‌شود. کش هفتگی خام در `~/xau_duka_cache` (خارج ریپو) است.

بازسازی روی هر ماشینی (بدون MT5):

```bash
python3 scripts/prepare_xau_1s.py --from 2026-06-01 --to 2026-12-20 \
  --resolution 1 --out-dir data/xau_1s_2026-06_12
```

> ⚠️ **دو فید/دو ساعت را در یک اجرا قاطی نکنید:** `XAUUSD_duka` ساعت UTC و
> `XAUUSD_i` ساعت نمودار بروکر (UTC+2/+3) دارد و اسپردشان هم فرق می‌کند.
> اعداد موتور روی Dukascopy با عدد الپاری `fa14` قابل مقایسهٔ مستقیم نیستند؛
> برای عدد دقیق بروکری از `history/` و `--symbol XAUUSD_i` استفاده کنید.

## ۴) اجرای استودیو و موتور تیک‌ثانیه

استودیو (فقط‌خواندنی، `ORDERS=0`) — یک ماه را یک‌جا باز کنید، نه هر ۷ ماه را:

```bash
# دادهٔ تیک‌ثانیهٔ دسامبر ۲۰۲۶ (Dukascopy، UTC):
python3 scripts/candle_replay_studio.py --host 0.0.0.0 --port 8765 \
  --tick-dir data/xau_1s_2026-06_12/by_month/2026-12 \
  --symbol XAUUSD_duka --max-ticks 3000000

# یا تیک ژوئن الپاری (OOS):
python3 scripts/candle_replay_studio.py --host 0.0.0.0 --port 8765 \
  --tick-dir history/2026-06 --symbol XAUUSD_i --max-ticks 3000000
```

مستقیم با پایتون (برای تحقیق روی موتور، بدون وب):

```python
import sys; sys.path.insert(0, "src")
from pathlib import Path
from trade_mcp.candle_replay import discover_local_tick_files, load_local_tick_files
from trade_mcp.motors import run_motors

files = discover_local_tick_files(
    Path.home(),
    extra_dirs=[Path("data/xau_1s_2026-06_12/by_month/2026-12")],
    symbol="XAUUSD_duka",
)
ticks = load_local_tick_files(files, max_ticks=3_000_000)
rows = [(t.ts, t.bid, t.ask) for t in ticks]          # موتور روی تیک‌ثانیه کار می‌کند
res = run_motors(rows, [{"id": "compound_ptq_u4", "type": "compound_ptq_u4",
                          "enabled": True, "params": {"lot": 0.01}}])
print(res[0]["summary"])
```

Smoke-test انجام‌شده هنگام انتقال روی دسامبر ۲۰۲۶: بارگذاری ۱٬۰۹۰٬۰۰۸ تیک و
اجرای `compound_ptq_u4` (۵۵ معامله) و `pro_trend_q75` بدون خطا.

## ۵) اجرای سریع روی لپ‌تاپ — پوشهٔ `trade-mcp-vspik`، بستن پورت ۸۷۶۶ و استودیو

این دستور تک‌خطی: پوشه را می‌سازد (دفعهٔ اول کلون می‌کند، دفعات بعد فقط سینک
می‌کند)، اگر روی پورت ۸۷۶۶ چیزی باز باشد می‌بنددش، برنچ این کار
(`arena/97fddb42-trade-mcp`، شامل تب «موتور اسپایک») را روی آخرین کامیت
می‌نشاند و استودیو را با تیک‌های نوامبر+دسامبر الپاری بالا می‌آورد:

```bash
mkdir -p ~/trade-mcp-vspik; fuser -k 8766/tcp 2>/dev/null || true; sleep 1; cd ~/trade-mcp-vspik && (git rev-parse --is-inside-work-tree >/dev/null 2>&1 || git clone -q -b arena/97fddb42-trade-mcp https://github.com/enigmafarsco-lang/trade-mcp.git .) && git fetch -q origin arena/97fddb42-trade-mcp && git reset --hard -q origin/arena/97fddb42-trade-mcp && python3 scripts/candle_replay_studio.py --host 0.0.0.0 --port 8766 --symbol all --tick-dir history/2026-11 --tick-dir history/2026-12 --max-ticks 10000000
```

بعد در مرورگر همان لپ‌تاپ: `http://127.0.0.1:8766` و تب «موتور اسپایک».

نکته‌ها:

- اگر `fuser` نصب نباشد دستور خراب نمی‌شود (`|| true`) ولی پورت بسته نمی‌شود؛
  یا `sudo apt install -y psmisc` بزنید یا لانچر داخل ریپو را اجرا کنید که خودش
  با `ss` پردازهٔ روی پورت را پیدا و می‌بندد: `bash scripts/run_spike_studio.sh`
  (با `PORT=8765` پورت عوض می‌شود).
- `--symbol all` برای این دو پوشه لازم است: فایل‌ها `ticks.csv.gz` هستند و نه
  اسم فایل و نه اسم پوشه نماد دارند؛ با `XAUUSD_i` تعداد فایل پیدا‌شده صفر است
  (تست‌شده). سقف ۱۰ میلیون کافی است: نوامبر+دسامبر روی هم ۲٬۷۲۷٬۰۷۲ تیک خام‌اند.
- `git reset --hard` هر اجرای این دستور، تغییرات محلی پوشهٔ `trade-mcp-vspik`
  را دور می‌ریزد و آن را دقیقاً برنچ می‌کند — برای همین این پوشه، پوشهٔ اجرای
  اسپایک باشد نه پوشهٔ توسعه.
- برای توقف: `Ctrl+C` در همان ترمینال، یا `fuser -k 8766/tcp`.

راهنمای کامل رابط و محدودیت‌ها: [CANDLE-REPLAY-STUDIO-FA.md](CANDLE-REPLAY-STUDIO-FA.md) ·
منبع داده و ساعت‌ها: [GOLD-1Y-TICKS-FA.md](GOLD-1Y-TICKS-FA.md) ·
پارامتر موتورها: [MOTOR-PARAMETERS-VISUAL-GUIDE-FA.md](MOTOR-PARAMETERS-VISUAL-GUIDE-FA.md).
