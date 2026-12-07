# جدول کامل همه الگوریتم‌ها — با سود و روش (بدون نتیجه‌گیری)

> تاریخ: 2026-12-07 · این سند به‌خواست مالک فقط «جدول + توضیح روش» است. هیچ برنده/بازنده‌ای معرفی نمی‌شود.
> هر عدد با منبع‌اش برچسب خورده؛ هر کجا من چیزی را غلط فهمیدم/اجرا کردم صریحاً نوشته شده.
> منبع‌ها: شاخه‌های ریپو `arena/*` (همان‌طوری در 2026-12-07 خواندم) + اجرای مستقیم من روی سالِ مالک.

## ۰) آنچه در کامیت‌های دیگر بود و من قبلاً نمی‌دیدم/کار نکردم

| شاخه | فایلِ مهم | محتوا |
|---|---|---|
| `arena/07c88103-trade-mcp` | `champions-offline/` (اسکریپت‌ها+نتایج) | کیت Champions شما |
| `arena/c731f5dd`, `arena/f81b6b27` | `research/champions_upgrade/results_*.json` | آرشیو نتایج تست روی دادهٔ شما/مرجع (train/oos/۲۰۲۴/ریسک/پیرامید-honest) |
| `arena/2fa1e0cd` (=c2e734fa)، `arena/a1574c8f` (=eda8c090)، `arena/5607d66c` | `reports/paper_live/*.json` | **گزارش‌های زندهٔ استودیو شما** (تیک‌های XAUUSD_i, ~۳۲۲–۳۶۸ هزار تیک، ~۱۳ روز) |
| `arena/c65e541c` | `research/waves_audit/results/*.json`, `time_stats_2025.json` | امواج/اعداد گرد ۴ ساله + آمار ساعتی ۲۰۲۵ |
| `arena/6c1b4674` | `datasets/3month.csv` | **بیت‌بیت همان دادهٔ سال شماست** (۱۰۷٬۹۹۹ ردیف مشترک، close دقیقاً یکسان) — دادهٔ مستقل دوم نیست |
| `arena/c731f5dd` | `reports/research/kronos-*.json`, `xauusd-saved-summary-inference.json` | نتیجهٔ شما روی کولب (Kronos) + بازنگریِ ۴۶ حالت آفلاین |

**نتیجهٔ بررسی من از `3month.csv` vs سال شما (۲۰۲۶-۱۲-۰۷):** هر ۱۰۷٬۹۹۹ ردیف مشترک از نظر close/open **دقیقاً یکسان‌اند** → این «دادهٔ الپاری دوم» نیست؛ همان برش آگوست–دسامبر فایل شماست.

## ۱) Champions (موتور H1 Donchian50 London + M5 Impulse، ورsion تست: snapshot = «legacy accounting»)

**هشدار حساب‌داری که من از آن بی‌خبر بودم:** دو روشِ ثبتِ سود هرم وجود دارد:
- **Legacy (آنچه کیت من اجرا کرد):** بچه‌های هرم رویِ همان پولِ مادر ثبت می‌شوند ⇒ سود هرمِ اوتلِ-واقعی بالا نشان داده می‌شود؛ «سود هرم‌شده‌ها: ۴٬۳۵۲$» نمونه‌اش است.
- **TRUE (ثبتِ honest، خودِ شما نوشته‌اید):** هر لگ با ورودیِ خودش حساب می‌شود ⇒ هرم عملاً ناپدید می‌شود.

### الف) سالِ خودِ شما (Exness-فرمت `xauusd_m1_year.csv`, ۳۵۱٬۸۶۵ کندل، ۲۰۲۵-۱۲-۰۴→۲۰۲۶-۱۲-۰۴، سرمایه ۱۰۰۰، ریسک ۱.۵٪، کمیسیون ۷$/لات)

| شماره | معامله | net_after $ | PF | DD $ | WR | منبع |
|---|---|---|---|---|---|---|
| baseline (legacy) | 190 | **+365.37** | 1.216 | 362.19 | 41.6 | اجرای من (این نوبت، کش: `/tmp/champions_year_cache_2026.json`) — همان عددِ خودتان (`results_x10_user.json`) |
| pyramid_1r (LEGACY accounting) | 191 | **+3,256.66** | 2.163 | 351.02 | 41.9 | اجرای من؛ **دقیقاً همان عددِ خودتان** — ولی LEGACY است |
| pyramid_1r (TRUE legs accounting) | 191 | **+270.56** | 1.152 | 390.94 | 32.5 | **خودتان، 2026-12-05** (`results_x10_user.json`) — هرم دیگر سود نمی‌دهد |
| pyr1r_legs10_true | 193 | +254.47 | 1.141 | 438.77 | 30.6 | همان‌جا |
| pyramid_1r_true، risk 0.75% | 191 | +1,607.99 | 1.930 | 173.82 | 41.9 | `results_risk_user.json` (ریسک فقط اندازهٔ پوزیشن را عوض می‌کند، منطق نه) |
| pyramid_1r_true، risk 1.0% | 191 | +2,263.36 | 2.143 | 177.76 | 〃 | 〃 |
| pyramid_1r_true، risk 2.0% | 191 | +3,976.09 | 1.983 | 516.72 | 〃 | 〃 |

> **جملهٔ خودتان روی `results_x10_user.json`:** «The legacy +3256.66 was almost entirely the entry-accounting artifact … Neither pyramid nor x10 adds value on this year once money is counted honestly.» — یعنی عددی که من به‌عنوان «بهبود» گزارش کردم، در دفترِ honest شما قبلاً مردود بوده. این همان «تو حتی پیرامید رو درست متوجه نشدی» است.

### ب) شکست train/OOS روی دادهٔ مرجع خودتان (آرشیو `arena/c731f5dd`)

| واریانت | train (net, PF, n) | OOS (net, PF, DD) | منبع |
|---|---|---|---|
| baseline | −55.85, 0.947, 96 | **+518.54, 1.718, 207.16**, 79 | `results_train.json` / `results_oos.json` / `results_consolidated.json` |
| pyramid_1r (legacy) | +232.1, 1.293, 96 | **+1,542.0, 2.666**, 79 | 〃 |
| pyramid_05r | +50.7, 1.091 | +695.0, 1.917, 179.23 | 〃 |
| pyramid15r | — | +1,306.3, 2.418, 264 | 〃 |
| pyramid1r_arm12 | — | +1,527.9, 2.593, 199 | 〃 |
| pyramid1r_frac05 | — | +1,048.5, 2.235, 224 | 〃 |
| nocap_pyramid1r | — | +1,890.7, 2.343, 229 | 〃 |
| nocap_pyr1r_arm12 | — | +1,923.4, 2.239, 251 | 〃 |
| adx_no_cap | +21.3, 1.048 | +434.0, 1.466, 220 | 〃 |
| trail_arm12 | −17.0, 0.997 | +504.9, 1.689, 203 | 〃 |
| adx_cap45 / adx_min15 / giveback / never_green / time_stop / cooldown / fast_cut_off | train همگی منفی یا خنثی (−3 تا −93، PF≤1.05) | OOS ثبت نشده | 〃 |
| chand25/20/30, arm15, arm12_chand25, nocap_arm12(+chand25/30), nocap_pyramid1r | train2: chand25 −68.2, chand20 −39.5, chand30 −81.0, arm15 −11.2, arm12_chand25 −43.8, **nocap_arm12 +133.2, nocap_arm12_chand25 +197.5**, nocap_arm12_chand30 ثبت‌شده | chand OOS ثبت نشده | `results_train2.json` (train2) |

**Honest accounting (train / OOS):**
| هرم honest | train | OOS | منبع |
|---|---|---|---|
| pyramid_1r_true | −68.4, 0.935, 96 | +632.1, 1.848, 219.2, 79 | `results_legs_true2_train.json` / `results_legs_true2_oos.json` |
| pyr1r_legs5_true | — | +682.9, 1.988, 216.27 | 〃 |
| pyr1r_legs10_true | −91.4, 0.887 | +761.4, 2.168, 207.63 | 〃 |
| kids_x3 (موتور مادر/بچهٔ honest) | −312.8, 0.754, 160 | +818.3, 1.694, 308.33, 147 | `results_kids_train.json` / `results_kids_oos.json` |
| kids_x3 (استاپ اختصاصی بچه) | −289.7, 0.765 | +501.6, 1.402, 277.36 | `results_kids_ownstop_train.json` / `results_kids_ownstop_oos.json` |
| kids_x10 | −416.7, 0.699 | +323.1, 1.198, 378.0 | train/oos 〃 |
| pyr1r_sess717 (M5 فقط 07–17 UTC) | +239.7, 1.303 | +914.4, 2.244, 156.05 | `results_regime_train.json` / `results_regime_oos.json` |
| pyr1r_er30 | −3.3, 1.012 | +657.2, 2.194, 181 | 〃 |
| pyr1r_chop62 | +248.5, 1.318 | +1,296.7, 2.410, 197 | 〃 |
| pyr1r_xexit / pyr1r_xsame | +180.8 (xsame) | xexit: +1,542.0 (بدون تغییر)؛ xsame: +1,520.3 | `results_xsame_train.json`, `results_xexit_oos3.json` |

**2024 (`results_2024.json`, legacy):** baseline −40.34 (0.958) · pyramid_1r **+502.5 (1.997)** · pyramid_05r +60.9 · pyramid15r +431.5 · pyramid1r_frac05 +317.8.

**`results_regime_user.json`:** ثبت‌شده ولی ساختارش با بقیه فرق دارد (تفکیک رژیم روی دادهٔ شما؛ تفسیر نشده).

## ۲) استودیو شما — تیک‌های زنده/کاغذی XAUUSD_i (~۱۳ روز، ۲۰۲۶-۱۱-۱۳→۲۶؛ هر فایل `orders_submitted: 0`)

منبع: `reports/paper_live/*.json` در `arena/2fa1e0cd` (همان فایل‌ها در c2e734fa تکرار شده‌اند)، `arena/a1574c8f` (=eda8c090)، `arena/5607d66c` — **همان رکوردها هستند، نه داده‌های مستقل**. ایندکس `champions_24h_evolution.json`: ۳۶۸٬۲۰۴ تیک، ۱۳ فایل `s1_ticks_*.jsonl`.

| الگوریتم | معامله | سود $ | PF | DD $ | WR | منبع |
|---|---|---|---|---|---|---|
| AW_V2_CURRENT | 57 | **+178.71** | 2.35 | 33.74 | 64.9 | champions_24h_evolution (13d) |
| AW_V3_24H_SHIPPED (default) | 79 | **+217.99** | 2.41 | 35.42 | 64.6 | 〃 |
| AW_V3_24H_VARLOT_SHIPPED | 79 | +232.68 | 2.04 | 54.67 | 63.3 | 〃 |
| AW_V3_CLEAN_SESS (سبد) | 39 | **+179.35** | **3.75** | 25.40 | 71.8 | 〃 (portfolios) |
| AW_V3_24H_UNLOCKED (سبد) | 96 | +144.45 | 1.64 | 42.36 | 57.3 | 〃 |
| AW_V3_24H_PRO_VARLOT (سبد) | 96 | +119.80 | 1.29 | 104.26 | 56.2 | 〃 |
| MACRO_WAVE_SESS | 14 | +102.10 | 3.95 | 16.42 | 50.0 | 〃 (n کوچک) |
| MACRO_WAVE_24H | 32 | +43.87 | 1.42 | 74.65 | 37.5 | 〃 |
| MACRO_WAVE_24H_VARL1 | 32 | −1.95 | 0.99 | 143.93 | 37.5 | 〃 |
| MACRO_WAVE_24H_M65 | 61 | −33.96 | 0.89 | 172.55 | 41.0 | 〃 |
| MACRO_WAVE_NIGHT_55 | 41 | −91.25 | 0.48 | 102.30 | 34.1 | 〃 (شب افت شدید) |
| VSNAP6_SESS | 20 | +44.09 | 2.44 | 21.52 | 80.0 | 〃 |
| VSNAP6_24H | 59 | +67.42 | 1.56 | 35.42 | 64.4 | 〃 |
| VSNAP6_24H_VARLOT | 59 | +82.11 | 1.43 | 54.67 | 62.7 | 〃 |
| VSNAP_SHOCK_6 | 18 | +37.57 | 2.23 | 21.52 | 77.8 | `fast_snap_lab.json` |
| VSNAP_30S_SESS | 45 | −86.97 | 0.38 | 101.27 | 44.4 | 〃 |
| VSNAP_30S_24H | 110 | −165.90 | 0.45 | 180.20 | 49.1 | 〃 |
| VTOP_SWEEP_SNAP | 30 | −99.31 | 0.25 | 111.51 | 43.3 | 〃 |
| MICRO_PB_7 | 55 | −120.97 | 0.48 | 123.35 | 49.1 | 〃 |
| ACCEL_SCALP_15S | 19 | −41.98 | 0.42 | 64.14 | 21.1 | 〃 |
| AW_V2_CURRENT | 55 | +171.97 | 2.33 | 31.18 | 63.6 | `quant_accel_sweep.json` |
| RB_V3_RISKCAP_1L (بهترین accel) | 25 | +6.09 | 1.11 | 33.21 | 72.0 | 〃 |
| RB_03_ACCEL_VARLOT (بهترین شب) | 25 | +5.57 | 1.07 | 47.16 | 72.0 | 〃 |
| RB_V3_RFSTACK_SESS | 25 | −12.00 | 0.80 | 35.77 | 60.0 | 〃 |
| VSNAP5_24H | 78 | −8.76 | 0.95 | 60.31 | 52.6 | champions_24h_evolution |
| VSNAP_NIGHT_45 | 59 | −26.36 | 0.78 | 49.32 | 50.8 | 〃 |
| SHOCK10_DYN_RUN / SHOCK8_DYN_24H | 2 | +20.21 | 99 | 0 | 100 | 〃 (n=۲) |
| GH_Z_M1_Z22_24H / _L03_24H / _NIGHT_PLUS | 3/3/2 | +12.95 / +19.43 / +10.24 | 99 | 0 | 100 | 〃 (n کوچک) |
| tick_accel_live (Burst) | 11 | **−7.41** | **0.03** | 7.41 | 9.1 | `tick_accel_live.json` (۱ برد از ۱۱) |
| s1_v24_gold_rip55 | 24 موج | −12.03 | 0.303 | 13.19 | 25.0 | `s1_v24_gold_rip55.json` |
| s1_v24_safe_rip4 | 43 موج | −15.46 | 0.58 | 17.47 | 37.2 | `s1_v24_safe_rip4.json` |
| s1_dual_radar_live / dual_radar_dyn_live | 0 موج / 0 هشدار | 0 | — | 0 | — | رادار در حالت SLEEP |
| all_weather_live_r2x (ریسک ۲×، 804 دقیقه) | 18 | −42.76 | 0.64 | 95.74 | 61.1 | ریپورت زنده |
| all_weather_live_varlot (804 دقیقه) | 18 | −24.86 | ~0.6 | 27.67 | 61.1 | 〃 |
| champions_paper_live (زنده، 1 معامله بسته) | 1 | −6.36 | — | 9.54 | 0 | 〃 |
| multi_ticks_recorder (NAS100/US30/GER40/WTI/XAGUSD/USDJPY/BTC) | — | فقط ثبت تیک | — | — | — | recorder؛ BTC ۶۲٬۷۹۲ تیک |

**نکتهٔ «دیروز» (۲۰۲۶-۱۱-۲۶):** همه‌چیز منفی بود (AW_V2_CURRENT −23.08، AW_V3_24H_SHIPPED −2.72، MACRO_WAVE_SESS −4.96، VSNAP6_SESS −5.73 …). این نوسان عادیِ همین کوتاه‌مدت است، نه تناقض با جدول کلی.

**بهترین‌های ثبت‌شدهٔ خودِ جاروب‌کننده (`quant_accel_sweep.json`):** `best_accel=RB_V3_RISKCAP_1L` · `best_z=GH_Z_M1_Z22_24H` · `best_box=QR_BOX30_NIGHT` · `best_accel_night=RB_03_ACCEL_VARLOT`.

## ۳) امواج/اعداد گرد/شتاب (شاخهٔ `arena/c65e541c`، ۴ سال، از METHODS-AUDIT)

| مورد | نتیجه | منبع |
|---|---|---|
| fade (round50) در ۲۰۲۵–۲۶ | در همهٔ بازه‌ها منفی (t بین −2.4 و −5.9) | `round50_holdout.json` |
| continuation 15m ۲۰۲۵–۲۶ | +0.394، t=2.39 (فقط رژیم این سال؛ t کل‌دوره 1.58) | 〃 |
| موج/اسپایک/شتاب/child | منفی در همهٔ سال‌ها | `wave_*`, `child_no_return_*`, `exness_burst_*` |
| gold_spike_backtest_result.json | **فایل ۰ بایتی** | 〃 |

## ۴) ستون «با هوش مصنوعی» — فقط همان جایی که واقعاً اجرا شده

هیچ لایهٔ AI روی AW_*/MACRO_WAVE_*/VSNAP*/موج/… **اجرا نشده** (دادهٔ per-trade آن‌ها در ریپو نیست؛ فقط خلاصه‌ها هستند). برای Champions فقط دو آزمایشِ ثبت‌شدهٔ قبلی اجرا شد:

| آزمون | بازهٔ تأیید (۲۰۲۶-۰۷→۱۲) | نتیجهٔ ثبت‌شده | منبع |
|---|---|---|---|
| Exp1: AI ماهانه از ۱۲ کاندیدای شما (PF≥1.2, n≥10, net>0 در ۲ ماه قبل) | AI +2,364.71$ (115t, ۶/۶ ماه +) در برابر pyramid_1r ایستا +1,660.61$ | net بهتر، **اما DD ≈ $608 (≈1.73× بنچمارک) > سقف ۱.۲۵×** ⇒ طبق قاعدهٔ ثبت‌شده **پذیرفته نشد** | `docs/EXP1-EXP2-RESULTS.md` |
| Exp2: AI ساعت‌های بد selection را مسدود کند | در ۱۰ واریانت هیچ ساعتی شرط نداشت؛ فقط adx_no_cap و nocap_arm12_chand25 ساعت 13 را بستند و **هر دو بدتر** شدند | **بهبود: ندارد** | 〃 |

لایهٔ AI روی الگوریتم‌های بخش ۲ **قابل ادعا نیست** تا وقتی trade-log خام آن‌ها موجود/استخراج نشود.

## ۵) روش دقیق (برای چک‌کردن توسط شما/AIهای دیگر)

**فرمول‌ها:** `net = Σ net_after_cost_usd` (بعد از کمیسیون 7$/لات) · `PF = Σ سود / |Σ زیان|` · `DD = افت از اوج equity تجمعی (به ترتیب زمان بسته‌شدن)` · `WR = تعداد برد / کل`.

**داده‌ها:**
- سال شما: `xauusd_m1_year.csv` — ۳۵۱٬۸۶۵ کندل M1، ۲۰۲۵-۱۲-۰۴ ۱۴:۱۹ → ۲۰۲۶-۱۲-۰۴ ۱۴:۱۸، spread میانه ۰.۴۰$، contract ۱۰۰ (XAUUSD_i).
- `3month.csv` (شاخهٔ 6c1b4674): زیرمجموعهٔ کپی‌شدهٔ همان فایل (آگوست→دسامبر) — **دادهٔ مستقل دوم نیست**.
- تیک‌های استودیو: `s1_ticks_XAUUSD_i_*.jsonl` — **داخل ریپو commit نشده‌اند**؛ گزارش‌های بالا از آن‌ها تولید شده‌اند (۱۳ فایل، ۳۶۸٬۲۰۴ تیک).

**بازاجرای دقیقِ جدول «سال شما»:**
```bash
git clone <repo> && cd trade-mcp && git fetch origin arena/07c88103-trade-mcp
mkdir -p /tmp/kit && git archive FETCH_HEAD | tar -x -C /tmp/kit
cd /tmp/kit/champions-offline && python3 scripts/champions_offline_report.py --no-logs \
  --mt5-csv /path/to/xauusd_m1_year.csv --variants baseline pyramid_1r ... --breakdown monthly --out report.txt
python3 scripts/exp_adaptive_eval.py --cache champions_year_cache.json   # Exp1/Exp2 (قانون‌های ثبت‌شده)
```
**بازاجرای جدول AI:** همان کش + `scripts/exp_adaptive_eval.py` (هیچ قاعده‌ای پس از دیدن اعداد عوض نشده).

**راست‌آزمایی منابع آرشیوی:** هر فایلِ `results_*.json` را مستقیم با `git show <branch>:research/champions_upgrade/<file>.json` ببینید — اعداد این سند مستقیماً از آن‌ها رونویسی شده‌اند (من آن‌ها را بازمحاسبه نکردم).

## ۶) چیزهایی که قطعاً نباید از این سند برداشت شود

- «+۳٬۲۵۶$ pyramid» **عددِ زندهٔ قابل ترید نیست**: LEGACY accounting است؛ در دفترِ honest شما همان سال **+۲۷۰$** بود (و baseline +۳۶۵$).
- «AW_* سودده‌اند» قابل تعمیم به سال نیست: پنجره ~۱۳ روز و همان بازارِ خودتان بوده؛ «دیروز» همه منفی بود.
- هیچ‌کدام از این‌ها دربارهٔ ۲۰۲۷ حکم نمی‌کند؛ تأییدِ نهایی فقط با paper روبه‌جلو + kill-switch است.
- Kronos روی کولب شما: MAE بدتر از «no-change» در همهٔ افق‌ها (نسبت‌ها 1.38 / 1.89 / 3.17 در ۱۵/۳۰/۶۰ دقیقه) — یعنی برای «۱۵ دقیقهٔ بعد» هیچ سیگنالی نداده است. این حرفِ فایلِ خودتان است (`kronos-multi-origin-user-result-sanitized.json`).
- بازنگریِ ۴۶ حالتِ آفلاین شما: **۰ حالت سودِ grossِ مثبت** شناخته‌شده، ۱۳ حالت صفر (بدون ورود)، ۲۱ حالت منفی (`xauusd-saved-summary-inference.json`).
