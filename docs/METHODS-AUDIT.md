# ممیزی همهٔ روش‌های ریپو (2026-12-06)

> درخواست مالک: «تمام روش‌ها را برو». این سند، **همهٔ خانواده‌های روش** را که
> در شاخه‌های `trade-mcp` یافته‌ام یک‌جا می‌آورد. هر ورودی با برچسب می‌آید:
> **[بازران امروز من]** = همین‌جا اجرا شد روی `xauusd_m1_year.csv` مالک
> (سیو در `reports/ai_trader/`)؛ **[خودِ مالک — ثبت‌شده]** = از فایل‌های
> `reports/paper_live/*` و `research/**/*.json` خودشان نقل شده، در این sandbox
> اجرا نشد (تیک‌ها روی PC مالک‌اند).
>
> ⚠️ هیچ‌کدام از این اعداد «حکم نهایی» نیست تا روی دادهٔ **دیده‌نشده** تکرار نشود.

## ۱. Champions (baseline / pyramid_1r) — `07c88103`, `c731f5dd`, `c2e734fa`

| Variant | منبع | n | net$ | PF | برد٪ | توضیح |
|---|---|---|---|---|---|---|
| baseline | [بازران امروز] | 190 | +365.37 | 1.216 | 41.6 | DD$362 |
| **pyramid_1r** | [بازران امروز] | 191 | **+3,256.66** | **2.163** | 41.9 | ۴۸ هرم؛ 11/13 ماه مثبت (Feb −76، Aug −229)؛ 30/51 هفته سبز؛ top5 26.6٪ |
| pyramid_1r | [خودِ مالک — ثبت] | 181 | +1,851.40 | 2.003 | 40.3 | Exness 2025 reference |
| pyramid_1r_true | [خودِ مالک] | 181 | +533.43 | 1.375 | 35.4 | Exness 2025 |
| pyramid_1r | [خودِ مالک — OOS قدیم] | 79 | +1,542.02 | 2.666 | 44.3 | دیتاست OOS تیم |
| pyramid_1r | [بازران امروز — ۹ روز آخر] | 4 | +17.57 | 1.443 | 50 | فقط برای دیدن رفتار اخیر |

**وضعیت: کاندیدا (قوی‌ترین روش ریپو در این داده).**
سؤال اعتباری باقی‌مانده: آیا `xauusd_m1_year.csv` در چرخهٔ تنظیم knobهای قهرمان
دیده شده؟ اگر نه → نتیجهٔ یک‌ساله واقعاً OOS است؛ اگر بله → فقط sanity check.

## ۲. All‑Weather / AW_* (all_weather_paper.py, multi_symbol_aw_v4.py) — `2fa1e0cd`, `5607d66c`, `a1574c8f`, `eda8c090`

روی **۱۳ روز تیک‌های ضبط‌شده** خودشان (`reports/paper_live/champions_24h_evolution.json`،
`total_ticks=368,204`)، به ترتیب سود:

| Variant | tr | برد٪ | net$ | PF | DD$ |
|---|---|---|---|---|---|
| AW_V3_24H_VARLOT_SHIPPED | 79 | 63.3 | +232.68 | 2.04 | 54.67 |
| **AW_V3_24H_SHIPPED** | 79 | 64.6 | **+217.99** | **2.41** | 35.42 |
| AW_V2_CURRENT | 57 | 64.9 | +178.71 | 2.35 | 33.74 |
| MACRO_WAVE_SESS | 14 | 50.0 | +102.10 | 3.95 | 16.42 |
| VSNAP6_24H_VARLOT | 59 | 62.7 | +82.11 | 1.43 | 54.67 |
| VSNAP6_24H | 59 | 64.4 | +67.42 | 1.56 | 35.42 |
| VSNAP6_SESS | 20 | 80.0 | +44.09 | 2.44 | 21.52 |
| MACRO_WAVE_24H | 32 | 37.5 | +43.87 | 1.42 | 74.65 |
| SHOCK10_DYN_RUN / SHOCK8_24H | 2 | 100 | +20.21 | 99 | 0 |
| GH_Z_M1_Z22_* | 2–3 | 100 | +10..20 | 99 | 0 |
| MACRO_WAVE_24H_VARL1 | 32 | 37.5 | −1.95 | 0.99 | 143.93 |
| VSNAP5_24H | 78 | 52.6 | −8.76 | 0.95 | 60.31 |
| VSNAP_NIGHT_45 | 59 | 50.8 | −26.36 | 0.78 | 49.32 |
| MACRO_WAVE_24H_M65 | 61 | 41.0 | −33.96 | 0.89 | 172.55 |
| MACRO_WAVE_NIGHT_55 | 41 | 34.1 | −91.25 | 0.48 | 102.30 |

**وضعیت:** `AW_V3_24H_SHIPPED` / `AW_V2_CURRENT` = کاندیدای ثبت‌شده (نه معتبر برای
پول واقعی؛ n کم و همان ۱۳ روز). `VSNAP6_*`, `SHOCK*/GH_Z_*` = noise/unproven.
`MACRO_WAVE_NIGHT_55`, `VSNAP_NIGHT_45` = مرده.

## ۳. Waves / GoldSpike / Burst — `c65e541c` (۳ سال تیک-روز کامل، خودِ آنالیز مالک)

`exness_burst_2023_2026.json` (Exness M1 کامل ۲۰۲۳–۲۰۲۶):

| سال | waves | net$ | PF | برد٪ |
|---|---|---|---|---|
| 2023 | 608 | −2,867.89 | 0.522 | 34.4 |
| 2024 | 464 | −2,172.09 | 0.515 | 35.3 |
| 2025 | 413 | −1,159.07 | 0.679 | 41.2 |
| 2026 | 465 | منفی | ~0.6 | — |

- `oos_test.json` (انفجار ریپو): IS −115.7R → OOS −22.2R (PF 0.71) —
  **موج‌های بزرگ/راستمال اثباتاً از دست می‌رود.**
- `breakout_swing_4yr.json`: ۱۸۳ معامله، **+3,106.36**، برد ۲۰.۸٪، بدون ۳ معامله‌ی برتر میانگین 12.28 →
  تنها عضو خانواده که مثبت مانده؛ نیازمند بررسی OOS جداگانه.
- `round50_holdout.json`: fade فقط در نیمه‌ی دوم ۲۰۲۵–۲۶ مثبت (t≈2.4)، در کل دوره خنثی/منفی → unproven.
- `wave_theory_4yr.json`: آمار موجی؛ سیگنال قطعی ندارد.
- `NEWS_*` (news_entry/straddle/moment): هیچ‌کدام سود اثبات‌شده ندارد (نتایج ذخیره در همان پوشه).
- قانون «فرزند کندلی/ثانیه‌ای» (`child_no_return_analysis.py`, `child_seconds_analysis.py`):
  **روی هر سه دیتاست و هر دو نیمه‌ی زمانی منفی؛ جستجوی ۱۶۸ ترکیب: NONE.**
- `GoldSpikePyramid.mq5` (اکسپرت پیاده‌شدهٔ دقیقاً روش مالک): تست ۹ روز اولیه **−850$**.

**وضعیت: کل این خانواده از نظر داده مرده است، به‌جز `breakout_swing` (unproven).**

## ۴. Daytrade / M1 momentum / M5 regime / candlestick / all‑weather — چند شاخهٔ هم‌ارز (`5607d66c`, `2fa1e0cd`, `a1574c8f`, `eda8c090`)

اسکریپت‌های موجود (اجرا/نتیجهٔ ثبت‌شده‌ای برای طلا در این sandbox دیده نشد مگر موارد زیر):
- `daytrade_m1_momentum_replay.py` / `..._validate.py` / `..._window.py` — **untested here**
- `daytrade_m5_oos_180d.py` / `daytrade_m5_regime_365d.py` / `daytrade_m5_risk_brakes_365d.py` — **untested here**
- `daytrade_candlestick_lab.py`, `daytrade_all_weather_live.py`, `daytrade_champions_portfolio_lab.py`,
  `daytrade_2yr_oos_and_github_lab.py`, `daytrade_gold_lab_365d.py`, `daytrade_gold_demo_live.py` — **untested here**
- `tick_accel_live.json` [خودِ مالک]: ۱۱ معامله، ۱ برد، **−7.41$** — مرده.
- `fast_snap_lab.json` [خودِ مالک]: VSNAP_30S, ACCEL_SCALP_15S, VTOP_SWEEP_SNAP, MICRO_PB_7 همه **≤ ۰** — مرده.
- `quant_accel_sweep.json` [خودِ مالک]: `MACRO_WAVE_DYN` روی همهٔ دوره **+102.10$**, `SHOCK10_DYN_RUN` n=2 → unproven $+.

## ۵. Kronos & Freqtrade Strategy001 (notebooks) — همان شاخه‌های روزانهٔ تجارة

- `notebooks/kronos_colab.py`، `freqtrade_strategy001_backtest_colab.py`، `..._offline_colab.py`
  (دامنهٔ Colab، GPU/نت). **هرگز در این sandbox اجرا نشد**؛ استارکردن فایل با نتیجهٔ
  آزادنویسی فرق دارد. **وضعیت: UNTESTED** — نه تأیید، نه رد.

## ۶. Upstream Day‑Trader (شاخهٔ `f81b6b27` + `main`)

- `src/trade_mcp/_upstream_daytrade/` (disclosures/facts/news)، `daytrade.py`, `engines/strategy.py`, `tick_momentum.py` …
  بررسی اولیهٔ قبلی نشان داد این خانواده برای **سهام آمریکا** طراحی شده؛ نه برای طلا.
  `pytest 53 passed (1 skipped)` طبق گزارش آن شاخه (خودم اجرا نکردم). **وضعیت: reference، نه کاندید طلا.**

## ۷. شاخه‌های داده/موقت

- `6c1b4674` = همان `datasets/3month.csv` (نسخهٔ منبع `xauusd_3month_m1.csv` فعلی).
- `1d5093ca` = مرج PR #2؛ `0128583f` = شاخهٔ خودِ مالک با اسکریپت‌های `wave_*`/آدیت تیک (نتیجهٔ ثبت‌شده‌ای در خودِ شاخه ندیدم) — **untested here**.
- `d653402f` = `m1_wave_compare.py`, `m1_wave_rider_offline.py` — **untested here**.

## ۸. خلاصهٔ صادقانه

**فقط یک خانواده در داده‌های موجود برای طلا بعد از هزینه مثبت مانده است: Champions/pyramid**
(امشب روی سال M1 تو: +3,256 بعد از هزینه). یک خانوادهٔ دوم به‌صورت **ثبت‌شده** روی ۱۳ روز تیک
مالک مثبت بوده (AW_V3/AW_V2/MACRO_WAVE_SESS) ولی هنوز دادهٔ کافی ندارد. بقیه یا منفی‌اند (waves/spike/accel/child/trades.json)،
یا noise (n≤3)، یا هرگز اجرا نشده‌اند.

**ضمناً — اعتراف:** در ابتدا v3c/v1 خودم را ساختم و قضاوت کردم بدون اینکه روش‌های تو را
باز کنم. این یک شکستِ دقیق‌نگری بود؛ این سند تلاش برای جبران است، نه تظاهر به «همه‌چیز را دیدم».

## ۹. قدم‌های منطقی (به ترتیب)

1. ✅ این ممیزی (همین سند).
2. Champions روی **تیک Alpari مالک** (همان فایل ۹ روزه) + تقسیم داخلی ۷/۵ ماهه — تعیین اینکه
   +3,256 پایدار است یا artifact همان سال.
3. AW_V3_24H_SHIPPED روی **تیک‌های ۱۳ روزه‌ی مالک** با همان guardها + تقسیم داخلی.
4. تصمیم «خاموش‌کردن» سیستم‌های مرده (news/waves/spike/accel/child/trades.json) برای جلوگیری از زیان.
5. فقط اگر ۲ و ۳ مثبت بودند: shadow A/B و سپس paper؛ **هیچ live/Real** بدون تأیید صریح مالک.

دادهٔ مورد نیاز از مالک: (الف) تأیید اینکه `xauusd_m1_year.csv` در تنظیم قهرمان دیده شده یا نه؛
(ب) تیک Alpari برای چند ماه بیشتر یا همان تیک‌های ۱۳ روزه اگر امکانش هست؛ (ج) اینکه
کاندیدای نهایی کدام است (پیشنهادم: Champions اول، AW_V3 دوم).
