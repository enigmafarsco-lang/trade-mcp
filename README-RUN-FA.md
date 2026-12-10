# پوشهٔ اجرای شاخهٔ `arena/965dc88e-trade-mcp`

این پوشه یک کلون کامل از شاخه است، به‌اضافهٔ ماژول‌های موتور V5
(`src/trade_mcp/m1_momentum.py`, `multi_symbol_aw_v4.py`, …) که در خود شاخه نیستند
و از شاخهٔ `arena/2fa1e0cd-trade-mcp` گرفته شده‌اند. بدون این ماژول‌ها
`scripts/backtest_v5_csv.py` با `ModuleNotFoundError` متوقف می‌شود.

## ۱) داده را اینجا بگذار

```
data/NAS100_i_m1_6m.csv          + data/NAS100_i_m1_6m.spec.json
data/MICRON TECH CFD_i_m1_6m.csv + data/MICRON TECH CFD_i_m1_6m.spec.json
data/CRUDEF7_i_m1_6m.csv         + data/CRUDEF7_i_m1_6m.spec.json
```

فایل کوچک‌تر از ۵ کیلوبایت خودکار رد می‌شود (خروجی ۶۹ بایتی CRUDEF7 فقط هدر است).

## ۲) اجرا

فقط پایتون ۳٫۱۰ یا بالاتر لازم است؛ موتور V5 و اسکریپت‌ها به numpy/pandas نیاز ندارند.

```bash
./run_6m.sh
```

خروجی‌ها:

- `out/report_6m.md` — جدول ماه‌به‌ماه هر نماد: سود ماه، ضرر ماه، خالص، PF
  + جدول ساعتی و نمودار.
- `out/svg/hourly_<SYMBOL>.svg` — هیستوگرام ساعتی برنده/بازنده + خالص دلاری.
- `out/v5_6m.json` — رکورد کامل معاملات برای بازبینی.
- `out/monthly_<SYMBOL>.csv` — جدول ماهانهٔ خام.

## ۳) محدودیت

ریپلی از کندل M1 تیک ۵ ثانیه‌ای می‌سازد؛ موتور زنده تیک‌محور است.
بنابراین این اجرا **تقریب** است و عددهای آن تا اعتبارسنجی با تیک واقعی،
مبنای تخصیص سرمایه نیست. جزئیات: `docs/SIX-MONTH-AUDIT-FA.md`.
