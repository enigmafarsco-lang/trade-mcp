# استودیوی اختصاصی FROZEN_V2 (تمام آمار فقط از موتور بهینهٔ ما)

**وضعیت:** فقط بازپخش آفلاین · `ORDERS=0` · بدون اتصال بروکر · `FROZEN_V2` تغییرناپذیر (هش `a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa`).

استودیوی جدید **استایل، چیدمان کارت‌ها و ۵ تب** استودیوی `arena/9bbc2e2a-trade-mcp` را حفظ می‌کند، ولی **تمام داده، جداول، نمودارها، خلاصه‌ها و پارامترها** از موتور پیش‌ثبت‌شدهٔ `FROZEN_V2` (Arm A / Arm B) و تیک واقعی خودمان می‌آیند. هیچ اثری از موتورهای قبلی آن برنچ در HTML یا بک‌اند وجود ندارد.

| فایل | نقش |
|---|---|
| `src/trade_mcp/web/studio.html` | همان CSS و ابزار رسم نمودار/زوم، با متن و تب‌های اختصاصی FROZEN_V2 |
| `src/trade_mcp/v2_studio_app.py` | بک‌اند فقط-خواندنی: اجرای `run_frozen_v2_engine` برای Arm A/B و سرو تمام اندپوینت‌ها |
| `scripts/run_v2_studio.py` | راه‌انداز استودیو (`--tick-dir`، `--max-ticks`، `--arm`) |
| `tests/test_v2_studio_app.py` | ۳ تست: پاکی رابط از موتورهای پیشین، بک‌اند بدون سفارش، صحت اندپوینت‌ها |

## ۵ تب (همان ساختار، محتوای FROZEN_V2)
1. **نمودارها و تابلو:** کندل M1…H4 + خط‌های ورود/خروج لگ‌های FROZEN_V2، M1 Slope، تیک ۱ثانیه‌ای، تابلوی Arm A / Arm B، آخرین لگ‌ها، خروجی لاگ و دفتر سبد/لگ.
2. **منحنی سود/زیان:** منحنی تجمعی و میله‌های سود هر لگ، · انتخاب Arm A / Arm B و پنجره‌های روزانه (با همان زوم/Box-select).
3. **آرشیو تیک واقعی:** انتخاب فایل تیک Alpari/Dukascopy و بازهٔ UTC، نمودار READ-ONLY.
4. **گزارش معامله:** با دکمهٔ «Trade Report» روی کندل، تیک‌های ۱ثانیه‌ای ورود→خروج آن لگ به‌همراه MFE/MAE و دلیل بستن (`LIMIT_ARM`).
5. **لاگ و ساعت‌ها:** UTC / تهران / بازهٔ تیک واقعی، لاگ اجرا و جدول رویدادها (بروکر وصل نیست، سفارش صفر است).

## اجرا
```bash
mkdir -p ~/trade-mcp-v2
cd ~/trade-mcp-v2
git fetch -q origin arena/88d7b44a-trade-mcp && git reset --hard -q origin/arena/88d7b44a-trade-mcp
python3 scripts/run_v2_studio.py --host 0.0.0.0 --port 8765 \
  --tick-dir history/2026-11 --tick-dir history/2026-12 \
  --symbol all --max-ticks 10000000
```

اندپوینت‌ها: `/api/state`، `/api/candles`، `/api/ticks`، `/api/pnl_curve`، `/api/motor`، `/api/ledger`، `/api/engine-log`، `/api/trade-report`، `/api/offline_symbols`، `/api/offline_ticks`، `/api/clocks`، `/api/report`، `/api/autostart`. هر درخواست `/api/control` با `403` رد می‌شود.

**نتیجهٔ نمونه (Alpari نوامبر–دسامبر، ۲٬۷۲۷٬۰۷۲ تیک واقعی):**
| بازو | لگ / سبد | خالص $ | PF لگ | WR% | MaxDD $ | بدترین شناور $ |
|---|---|---|---|---|---|---|
| Arm A (ICDF δ) | 163 / 100 | +933.98 | 2.38 | 83.44 | 196.04 | −705.07 |
| Arm B (TP 50p) | 163 / 97 | +831.13 | 2.11 | 82.21 | 195.68 | −705.07 |

Paper شروع نشده؛ Live تا دو فوروارد مستقل ممنوع است.
