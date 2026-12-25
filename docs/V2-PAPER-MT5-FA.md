# FROZEN_V2 — اتصال مستقل MT5 و کاغذی‌سازی دو حساب دمو

این مجموعه **کاملاً تازه و جدا** از اپ قهرمان ساخته شده است: نه از اکسپرت، نه از
پوشهٔ `trade-mcp/`، نه از `state.json`/`layout.json` و نه از magicهای قهرمان
استفاده می‌کند. فقط برای `frozen_v2_gold` (Arm A / Arm B، هش
`a4b312c6780d`) است.

## حساب‌های دموی معرفی‌شده

| بازو | Login | سرور | نوع | ارز | اهرم | موجودی | Magic | مسیر state |
|---|---|---|---|---|---|---|---|---|
| Arm A (ICDF) | `53362907` | Alpari-MT5-Demo | Standard / دمو | USD | 1:500 | $10,000.00 | `20261207` | `state_v2_paper/arm_A/` |
| Arm B (TP50) | `53362912` | Alpari-MT5-Demo | Standard / دمو | USD | 1:500 | $10,000.00 | `20261212` | `state_v2_paper/arm_B/` |

هر حساب باید در **یک ترمینال MT5 جداگانه** لاگین باشد (MT5 در هر لحظه فقط یک
حساب فعال دارد). بنابراین دو پوشهٔ `MQL5/Files` جداگانه هم خواهیم داشت.

## نصب اکسپرت اختصاصی (روی هر دو ترمینال)

1. `mt5-connector/FrozenV2EA.mq5` را به `MQL5/Experts/` هر ترمینال کپی و در
   MetaEditor با `F7` کامپایل کن.
2. آن را روی چارت `XAUUSD_i` (یا نماد طلای بروکرت) بکش، **Algo Trading** را
   روشن کن و در ورودی‌های اکسپرت بگذار:
   - `InpDir = frozen_v2` (پوشهٔ اختصاصی؛ هیچ تداخلی با `trade-mcp` ندارد)
   - `InpSymbol = XAUUSD_i`
   - `InpDemoOnly = true` (گارد سخت: حساب واقعی را رد می‌کند)
   - `InpExpectedLogin = 53362907` در ترمینال Arm A و `53362912` در Arm B
   - `InpMagic = 20261207` در Arm A و `20261212` در Arm B
   - `InpAllowTrading = false` در مرحلهٔ preflight / dry-run؛ فقط برای اجرای
     سفارش دمو آن را `true` کن.
3. مسیر `MQL5/Files` هر ترمینال را از `File → Open Data Folder` بگیر. اکسپرت
   در subfolder `frozen_v2/` خودش `in/`, `out/` و `status.json` می‌سازد.

## اجرا

```bash
# 1) فقط بررسی اتصال، لاگین، دمو بودن، نماد و بالانس (هیچ سفارشی)
python3 scripts/run_v2_paper.py \
  --files-dir-a "/مسیر/ترمینال-A/MQL5/Files" \
  --files-dir-b "/مسیر/ترمینال-B/MQL5/Files" \
  --verify-only

# 2) مشاهدهٔ زندهٔ تیک‌ها و ثبت سفارش‌هایی که می‌فرستاد (ORDERS=0، پیش‌فرض)
python3 scripts/run_v2_paper.py \
  --files-dir-a "/مسیر/ترمینال-A/MQL5/Files" \
  --files-dir-b "/مسیر/ترمینال-B/MQL5/Files" \
  --warmup-csv history/2026-11/ticks.csv.gz --warmup-ticks 12000

# 3) اجرای کاغذی واقعی روی دو حساب دمو (پس از InpAllowTrading=true در هر دو EA)
python3 scripts/run_v2_paper.py \
  --files-dir-a "/مسیر/ترمینال-A/MQL5/Files" \
  --files-dir-b "/مسیر/ترمینال-B/MQL5/Files" \
  --warmup-csv history/2026-11/ticks.csv.gz --warmup-ticks 12000 --execute
```

اگر نماد بروکرت `XAUUSD_i` نیست، `--symbol XAUUSD` بده. بدون `--warmup-csv`
موتور حدود ۲۰۶۴ تیک ۱ ثانیه‌ای (~۳۵ دقیقه) فقط مشاهده می‌کند تا پنجره‌های
تیک‌محور GS پر شوند، سپس شروع به ثبت سفارش می‌کند. وضعیت هر بازو در
`state_v2_paper/arm_{A,B}/` ذخیره می‌شود: `ticks_1s.csv` (برای بازسازی دقیق
حالت موتور پس از راه‌اندازی مجدد)، `journal.jsonl` (نقشهٔ leg → ticket بروکر)
و `state.json`.

```bash
python3 scripts/run_v2_paper.py --report          # وضعیت و معیار عبور کاغذی
python3 scripts/run_v2_paper.py --flatten --execute   # بستن اضطراری فقط magicهای خودمان
```

## قوانین ایمنی و عبور

- گارد دمو در **هر دو طرف** (پایتون و MQL5)؛ حساب واقعی به‌هیچ‌وجه پذیرفته
  نیست. اتصال به `InpAllowTrading=false` یا لاگین متفاوت، دستور را رد می‌کند.
- اکسپرت فقط `InpSymbol` و `InpMagic` خودش را معامله می‌کند، **بدون SL/TP**
  (دقیقاً مطابق FROZEN_V2)، و به پوزیشن‌های سایر magicها دست نمی‌زند.
- معیار کاغذی یخ‌زده: حداقل ۴ هفته (حداکثر ۸)، `PF_legs ≥ 1.50`،
  `MaxDD_closed ≤ $8,000`، و `verdict=RUNNING`.
- **LIVE (حساب واقعی) تا تکمیل دو پاس فوروارد مستقل و دستور صریح کاربر ممنوع
  است.**
