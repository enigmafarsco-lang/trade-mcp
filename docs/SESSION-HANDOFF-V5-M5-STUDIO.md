# گزارش کامل و Handoff پروژه — All-Weather V5 + M5 Candle Trend Trading Studio

این سند سابقهٔ مدل‌ها و نتایج است؛ شاخه و دستورهای اجرای قدیمی آن برای به‌روزرسانی امروز نیستند. راهنمای نسخهٔ اصلاح‌شده در ویندوز: [Studio V5 — Windows CMD](STUDIO-V5-WINDOWS-CMD-FA.md).

> **هدف این فایل:** انتقال کامل و دقیق وضعیت پروژه، معماری، نتایج واقعی روی تیک‌های ۱ ثانیه‌ای، مدل‌های فعال، فایل‌های کلیدی و نکات فنی به چت بعدی.
> در چت جدید کافی است بگویید: `فایل docs/SESSION-HANDOFF-V5-M5-STUDIO.md را بخوان و از همین‌جا ادامه بده.`

---

## ۱) وضعیت گیت و محیط اجرا (State Snapshot)

- **Repository:** `enigmafarsco-lang/trade-mcp`
- **Branch:** `arena/a1574c8f-trade-mcp`
- **Last Feature Commit before this report:** `60f3640`
- **User Machine Path:** `/media/joshua/SATA500/Trade/trade-mcp` (پارتیشن NTFS/exFAT — نکته مهم I/O در بخش ۶)
- **Broker / Account:** Alpari MT5 **DEMO-ONLY** (`XAUUSD_i` live demo execution; بقیه ۲۱ نماد کاملاً Paper + ثبت تیک ۱ ثانیه‌ای با `ORDERS=0`)
- **Python Compatibility:** باید با **Python 3.10+** سازگار بماند (بدون backslash داخل `{...}` در f-string).

---

## ۲) قوانین و ترجیحات قطعی کاربر (Standing User Rules)

1. **زبان پاسخ:** همیشه به **فارسی** پاسخ بده.
2. **حفظ کامل همه مدل‌ها:** هیچ مدلی را حذف یا غیرفعال نکن؛ همیشه **پرسودترین مدل اثبات‌شده** را روی حالت `default` بگذار و بقیه مدل‌ها را در منوهای انتخاب نگه دار تا کاربر هر زمان خواست سوییچ کند.
3. **اعتبارسنجی علمی و علی (Strictly Causal):** هیچ استراتژی جدیدی را بر اساس حدس یا داده مصنوعی روی پیش‌فرض نگذار. سندباکس فایل‌های تیک زنده کاربر (`logs/s1_ticks_*.jsonl`) را ندارد؛ هر تغییر استراتژی باید با اسکریپت‌های فقط-خواندنی (`ORDERS=0`) روی تیک‌های ۱ ثانیه‌ای واقعیِ سیستم کاربر تست و اثبات شود.
4. **ایمنی MT5 Demo:** اجرای لایو روی طلا (`daytrade_gold_demo_live.py`) دارای گارد سخت Demo-Only است (`assert_demo_account` حساب Real را قاطعانه رد می‌کند). اسکریپت‌های `daytrade_multi_symbol_live.py` و همه اسکریپت‌های `audit_*.py` و `scan_*.py` اکیداً `ORDERS=0` هستند.

---

## ۳) معماری فعلی سیستم و ۷ مدل قابل انتخاب

سیستم از **Trading Studio** (`http://127.0.0.1:8795`) دو ورکر مجزا + ابزار نمودار/Replay را مدیریت می‌کند:
- **Gold MT5 Demo (`XAUUSD_i`)**: اجرای زنده روی حساب دمو + ثبت تیک ۱ ثانیه‌ای (`scripts/daytrade_gold_demo_live.py`) — دارای منوی انتخاب ریسک (`1x / 2x`) و منوی انتخاب مدل (`#goldModelSelect` با ۵ مدل).
- **All 21 Non-Gold Symbols (Paper + 1s Tick Recorder, `ORDERS=0`)**: پایش و معامله کاغذی + ضبط تیک ۲۱ نماد آلپاری (جمعاً ۲۲ نماد با طلا) (`scripts/daytrade_multi_symbol_live.py`) — دارای منوی انتخاب مدل (`#multiModelSelect` با ۷ مدل).
- **PnL Curves → V5 Paper Replay**: بازپخش تیک‌های ضبط‌شده واقعی با انتخاب ریسک (`1x / 2x`) و انتخاب هر ۷ مدل (`#replayModelSelect`).

### لیست کامل ۷ مدل قابل انتخاب (`src/trade_mcp/multi_symbol_aw_v4.py`)

| شناسه مدل (`id`) | وضعیت | رفتار روی طلا (`XAUUSD_i`) | رفتار روی غیرکریپتو (شاخص‌ها، نقره، نفت، FX، ETF) | رفتار روی کریپتو (`BITCOIN_i`, `ETHEREUM_i`) |
|---|---|---|---|---|
| **`v5_m5_pullback`** | **DEFAULT (پرسدترین)** | `V5 Pure` + `M5_EMA_PULLBACK_PRO` | `V5 Pure` + `M5_EMA_PULLBACK_PRO` | فقط `V5 Pure` (برای جلوگیری از ضرر `-$44.67` کریپتو در M5 Pullback) |
| **`v5_m5_supertrend`** | قابل انتخاب | `V5 Pure` + `M5_SUPERTREND_FLIP` | `V5 Pure` + `M5_SUPERTREND_FLIP` | فقط `V5 Pure` |
| **`m5_pullback_only`** | قابل انتخاب | فقط `M5_EMA_PULLBACK_PRO` (بدون شوک ۶۰ ثانیه‌ای `VSNAP6`) | فقط `M5_EMA_PULLBACK_PRO` | فقط `M5_EMA_PULLBACK_PRO` |
| **`m5_supertrend_only`** | قابل انتخاب | فقط `M5_SUPERTREND_FLIP` (چرخشی خالص) | فقط `M5_SUPERTREND_FLIP` | فقط `M5_SUPERTREND_FLIP` |
| **`v5_pure`** | حفظ‌شده | `SHOCK10 + VSNAP6 + MACRO_WAVE + ZSCORE_MR` | `V5 Pure` | `V5 Pure` |
| **`v5_crypto_wave`** | حفظ‌شده | `V5 Pure` | `V5 Pure` | `V5 Pure + CryptoWaveEngine` |
| **`v5_med_wave_all`** | حفظ‌شده | `V5 Pure` | `V5 Pure + CryptoWaveEngine` | `V5 Pure + CryptoWaveEngine` |

- **نکته هماهنگی موتورها:** وقتی `M5CandleTrendEngine` پوزیشن باز دارد، موتورهای پایه `V5` معامله تکراری باز نمی‌کنند و برعکس (`external_has_open`).
- **پیش‌گرم‌سازی فوری در شروع زنده:** `M5CandleTrendEngine.seed_m1_bars()` ۲۰۰ کندل بسته M1 را از MT5 می‌گیرد و ~۴۰ کندل بسته M5 می‌سازد، بنابراین از **ثانیه اول استارت** آماده معامله است (بدون نیاز به ۱۰۵ دقیقه صبر).
- **سایزینگ و ایمنی طلا:** `M5CandleTrendEngine` با فرمول ATR Risk-Parity (`target_sl_usd = $5.60 * risk_mult`) حجم را تنظیم می‌کند و روی طلا سقف ایمنی لات (`0.06 * risk_mult` برای Pullback و `0.05 * risk_mult` برای Supertrend) دارد تا در ATR خیلی پایین حجم بیش از حد باز نشود.

---

## ۴) خلاصه نتایج اثبات‌شده روی ۲.۴۱ میلیون تیک واقعی Alpari

### الف) `v5_pure` (مدل کلاسیک V5 روی ۲.۳۳ میلیون تیک واقعی)
- **طلا `XAUUSD_i`:** `71` معامله (`47W/24L`, `66.2% WR`), `PF 2.03`, **`+$147.01`**, `MaxDD $33.34` (`R/DD 4.41`)
- **غیرطلا (غیرکریپتو):** `23` معامله، **`+$25.87`** (`NAS100_i +$17.61`, `XAGUSD_i +$3.88`, `GER40_i +$2.97`, `US30_i +$1.43`, `US500_i -$0.03`)
- **مجموع خالص:** **`+$172.88`**
- **نقطه ضعف مشاهده‌شده در لایو (`2026-11-30`):** هیچ موتور روندگیر کندلی M5 ندارد؛ در روندهای آرام ۱۵–۶۰ دقیقه‌ای (مثل صعود `3642 -> 3652` طلا و صعود نزدک) می‌خوابد، و در ریزش ناگهانی شدوی کف `14:07:30` موتور `VSNAP6` سرِ کف `3642.94` فروش زد و در ۱۵ ثانیه `-$12.12` استاپ خورد.

### ب) آزمایشگاه R:R برای `CryptoWaveEngine` (رد شده به عنوان Default)
- هر ۸ نسخه (`audit_wave_rr_lab.py` روی ۲.۳۳ میلیون تیک) روی کریپتو (`-$3.69` تا `-$37.40`), غیرطلا (`-$16.21` تا `-$112.05`), و طلا (`-$54.79`) ضررده بودند چون بریک‌اوت تیکی ۵ و ۱۵ دقیقه‌ای بالای ۸۲٪ فیک‌اوت می‌خورد. بنابراین فقط به عنوان مدل اختیاری (`v5_crypto_wave`, `v5_med_wave_all`) حفظ شد.

### ج) آزمایشگاه ۱۰ مدل کندلی `M3 / M5 / M15` (`scripts/audit_candle_trend_models.py` روی ۲,۴۱۴,۴۲۳ تیک واقعی، ۱۶ نماد، ۱۰.۵۳ ثانیه)

| مدل | کل نمادها (همه روزها) | طلا (همه روزها) | غیرطلا (همه روزها) | غیرطلا (فقط `2026-11-30`) |
|---|---|---|---|---|
| **`5_M5_EMA_PULLBACK_PRO`** | `110t, 54.5% WR, PF 1.32, +$79.40` (**بدون کریپتو: `+$124.07`**) | **`26t, 73.1% WR, PF 2.19, +$43.45`** (امروز `2W/0L +$6.02`) | `84t, PF 1.17, +$35.95` (**بدون کریپتو: `+$80.62`** = ۳.۱ برابر `v5_pure`!) | `20t, PF 1.29, +$13.50` |
| **`1_M5_SUPERTREND_FLIP`** | `57t, 57.9% WR, PF 1.37, +$34.56` | `16t, 62.5% WR, -$1.90` (امروز `1W/0L +$4.21`) | **`41t, 56.1% WR, PF 1.58, +$36.46, DD $20.28`** | **`12t, 75% WR, R:R 4.41, PF 13.22, +$41.44, DD $2.19`** |
| **`8_M5_SUPERTREND_PURE`** | `50t, 62.0% WR, PF 1.47, +$37.77` | `13t, 61.5% WR, PF 1.11, +$2.47` | `37t, 62.2% WR, PF 1.62, +$35.30` | `12t, 75% WR, PF 4.86, +$25.33` |
| بقیه ۷ مدل (`FAST`, `DONCHIAN`, `M15`, `M3`, `EMA_CROSS`, `ADX`, `MTF`) | همگی منفی یا سربه‌سر (`-$1.78` تا `-$87.46`) | — | همگی منفی (`-$12.32` تا `-$65.28`) | — |

#### جزئیات نمادبه‌نماد `5_M5_EMA_PULLBACK_PRO` (همه روزهای ضبط‌شده):
- `XAUUSD_i`: **`+$43.45`** (`19W/7L, 73.1% WR, PF 2.19, MaxDD $17.44`)
- `NAS100_i`: **`+$32.89`** (`8W/4L, 66.7% WR, PF 2.44, MaxDD $5.96`)
- `US500_i`: **`+$21.20`** (`3W/2L, 60.0% WR, PF 2.78`)
- `US30_i`: **`+$16.94`** (`6W/4L, 60.0% WR, PF 1.84`)
- `XAGUSD_i`: **`+$13.64`** (`6W/6L, 50.0% WR, PF 1.56`)
- `USDJPY_i`: **`+$12.01`** (`2W/1L, 66.7% WR, PF 3.22`)
- `GBPJPY_i`: `+$2.82`, `GER40_i`: `+$1.12` (امروز `+$9.73`), `EURJPY_i`: `+$0.80`
- ضررها: `BITCOIN_i (-$38.01)` و `ETHEREUM_i (-$6.66)` (در مدل هیبریدی `v5_m5_pullback` خودکار حذف شدند)، `WTI_i (-$9.30)`، `GBPUSD_i (-$6.14)`، `CRUDEF7_i (-$2.86)`، `AUDJPY_i (-$2.50)`.

---

## ۵) نقشه فایل‌های کلیدی (Key Files Map)

### هسته استراتژی و اجرا (`src/trade_mcp/`)
- `src/trade_mcp/m5_candle_trend_engine.py`: موتور جدید `M5CandleTrendEngine` (`M5_EMA_PULLBACK_PRO` و `M5_SUPERTREND_FLIP`، Anti-Climax، ATR Risk-Parity، M1->M5 seeding، سازگار با MT5 Demo و Paper).
- `src/trade_mcp/all_weather_paper.py`: `AllWeatherPaperSuite` (`COMBO_AW_V5_24H`) با پشتیبانی از `wave_model` (`v5_pure`, `v5_m5_pullback`, `v5_m5_supertrend`, `m5_pullback_only`, `m5_supertrend_only`).
- `src/trade_mcp/multi_symbol_aw_v4.py`: `AlpariSymbolSpec` (۲۲ نماد)، `WAVE_MODEL_CHOICES` (۷ مدل)، `GOLD_MODEL_CHOICES` (۵ مدل)، `DEFAULT_WAVE_MODEL = "v5_m5_pullback"`، و `NormalizedAllWeatherV5`.
- `src/trade_mcp/aw_demo_executor.py`: آداپتور Demo-Only طلا برای MT5؛ شامل مدیریت تمیز `DEMO_ALREADY_CLOSED` وقتی یکی از دو تیکتِ `VSNAP6` زودتر توسط SL بروکر بسته شده باشد (رفع خطای کاذب `CLOSE_ERROR`).
- `src/trade_mcp/crypto_wave_engine.py`: `CryptoWaveEngine` با بهینه‌سازی O(log N) (`bisect_right`, 11.7× سریع‌تر)، حفظ‌شده و قابل انتخاب.
- `src/trade_mcp/fast_snap_engines.py`, `s1_velocity_surfer.py`, `s1_impulse_audit.py`, `quant_github_accel_lab.py`: ۴ زیرموتور کلاسیک V5 (`VSNAP6`, `SHOCK10`, `MACRO_WAVE`, `ZSCORE_MR`).
- `src/trade_mcp/studio_app.py`: سرور HTTP استودیو بدون وابستگی خارجی؛ `write_resilient_json()` مقاوم در برابر خطاهای NTFS، API کنترل `start_gold`/`start_multi` با `--model`، و `/api/pnl_curve?mode=replay&model=...`.
- `src/trade_mcp/web/studio.html`: رابط کاربری کامل استودیو با `#goldModelSelect`, `#multiModelSelect`, `#replayModelSelect`, `V5 Radar`, `Box-Select Zoom`, `Copy Report`.

### اسکریپت‌های اجرایی و آزمایشگاهی (`scripts/`)
- `scripts/run_trading_studio.py`: اجرای Trading Studio روی پورت `8795`.
- `scripts/daytrade_gold_demo_live.py`: اجرای زنده MT5 Demo طلا (`--execute-demo --risk-mult 2.0 --model v5_m5_pullback --record`).
- `scripts/daytrade_multi_symbol_live.py`: اجرای زنده Paper و ضبط تیک ۲۱ نماد (`--preset all --model v5_m5_pullback --record`, `ORDERS=0`).
- `scripts/audit_candle_trend_models.py`: آزمایشگاه سریع ۱۰ ثانیه‌ای ۱۰ مدل کندلی M3/M5/M15 روی کل تیک‌های واقعی (`ORDERS=0`).
- `scripts/audit_wave_rr_lab.py`, `scripts/audit_today_missed_trends.py`, `scripts/scan_all_alpari_v5.py`: ابزارهای تشخیص و اسکن فقط-خواندنی.

### تست‌ها (`tests/`)
- `tests/test_studio_app.py`, `tests/test_multi_symbol_aw_v4.py`, `tests/test_aw_demo_executor.py`, `tests/test_all_weather_paper.py` — **۴۵/۴۵ تست سبز** + `ruff` بدون خطا + سازگاری کامل AST با Python 3.10.

---

## ۶) نکات فنی مهم و دام‌هایی که نباید تکرار شوند (Gotchas)

1. **خطای NTFS (`[Errno 22]`) روی سیستم کاربر (`/media/joshua/SATA500`):** بعد از قطعی برق، `os.replace` با فایل‌های `.tmp` و `os.chmod` روی `reports/paper_live/` می‌تواند `OSError [Errno 22]` بدهد. همیشه برای نوشتن JSON از `write_resilient_json()` در `studio_app.py` استفاده شود.
2. **محیط تست در سندباکس:** از `.venv/bin/pytest` و `.venv/bin/ruff` و `.venv/bin/python` استفاده شود. تست `tests/test_all_weather_paper.py` حدود ۳۰ ثانیه زمان می‌برد؛ جداگانه یا با timeout بالای ۱۲۰ ثانیه اجرا شود.
3. **`load_deduplicated_symbol_segments()`** در `scripts/audit_multi_symbol_waves.py` یک **۲-تاپل** `(segs, stats_dict)` برمی‌گرداند (نه ۳-تاپل) و نام فایل‌های دارای فاصله مثل `SOXX ETF CFD_i` به `SOXX_ETF_CFD_i` تبدیل شده‌اند که باید مجدد نگاشت شوند.
4. **لات در `NormalizedAllWeatherV5`:** در `daytrade_multi_symbol_live.py` و `studio_app.py` ضریب `risk_mult` داخل `lot_scale` گنجانده شده و `risk_multiplier=1.0` پاس داده می‌شود؛ به همین دلیل برای `M5CandleTrendEngine` پارامتر جداگانه **`m5_risk_multiplier=risk_mult`** اضافه شده است.
5. **عدم تکرار خطای `CryptoWaveEngine`:** شکست‌های ۵/۱۵ دقیقه‌ای تیکی بدون کندل بسته روی آلپاری فیک‌اوت شدید دارند.
6. **تست روی ۲۱ نماد + طلا:** در `daytrade_gold_demo_live.py` مسیر `--report-file` حتماً باید داخل `reports/` یا `logs/` باشد (گارد `_ensure_in_reports_or_logs`).

---

## ۷) دستورات آماده برای سیستم کاربر

```bash
# ۱) گرفتن آخرین نسخه و اجرای Trading Studio
git pull origin arena/a1574c8f-trade-mcp
python3 scripts/run_trading_studio.py --port 8795
# سپس در مرورگر: Ctrl + Shift + R

# ۲) اجرای آزمایشگاه ۱۰ مدل کندلی M3/M5/M15 روی کل تیک‌های واقعی (بدون سفارش، ~۱۰ ثانیه)
python3 scripts/audit_candle_trend_models.py
```

---

## ۸) پیشنهاد کارهای بعدی در چت جدید (Next Steps)

1. **بررسی عملکرد واقعیِ `v5_m5_pullback` در لایو و در تب `PnL Curves → Replay`:** مقایسه مستقیم سود/دراودان `v5_m5_pullback` در برابر `m5_pullback_only` و `v5_m5_supertrend` روی تیک‌های روزهای جدید.
2. **بهینه‌سازی احتمالی فیلتر نمادها در `M5_EMA_PULLBACK_PRO`:** اگر پس از جمع‌آوری تیک‌های بیشتر `WTI_i` یا `GBPUSD_i` همچنان در M5 Pullback ضعیف بودند، بررسی کنیم آیا `M5_SUPERTREND_FLIP` روی آن‌ها بهتر عمل می‌کند یا خیر.
3. **استراتژی اختصاصی کریپتو (`BITCOIN_i`, `ETHEREUM_i`):** چون کریپتو در هر دو مدل `CryptoWave` و `M5 Pullback` روی آلپاری نوسانِ شدودار و اسپرد بالا دارد، در صورت تمایل کاربر می‌توان روی تیک‌های چندروزه BTC/ETH مدل اختصاصی (مثلاً تایم‌فریم بالاتر M15/M30 یا Mean-Reversion با حد ضرر عریض‌تر) تست کرد.
4. **پایش اجرای زنده `M5_EMA_PULLBACK_PRO` روی MT5 Demo طلا:** بررسی کیفیت پر شدن سفارش‌ها، اسلیپیج، و تریلینگ SL روی حساب دمو آلپاری.
