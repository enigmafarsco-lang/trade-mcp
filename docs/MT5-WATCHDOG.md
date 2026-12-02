# واچداگ متاتریدر — ری‌اپن خودکار MT5 و ثبت وضعیت

> مشکل: بعضی سحرها **متاتریدر خودش بسته می‌شود** و هیچ‌چیز دوباره بازش نمی‌کند؛ تا صبح، طلای دمو روی Alpari بدون قیمت/سفارش می‌ماند.
> راه‌حل: `scripts/mt5_watchdog.py` — هر `--interval` ثانیه سلامت ترمینال را چک می‌کند؛ اگر بعد از `--fail-after` چکِ ناموفق متوالی، ترمینال واقعاً بالا نیامده بود، خودش `terminal64.exe` را دوباره اجرا می‌کند و منتظر برگشتن سلامت می‌ماند. وضعیت در `logs/mt5_watchdog_status.json` ثبت می‌شود.

**چه کارهایی نمی‌کند (مهم):** هیچ سفارشی نمی‌فرستد، هیچ پوزشنی را نمی‌بندد/تغییر نمی‌دهد، Studio را ری‌استارت نمی‌کند، تنظیمات MT5 را دسته‌کاری نمی‌کند. فقط ترمینال را بالا می‌آورد.

**پیش‌نیاز صادقانه:** watchdog نمی‌تواند بفهمد *چرا* هر شب می‌بندد. اول یک نگاه به اماکن زیر بینداز:
- پوشهٔ `logs` کنار `terminal64.exe` یعنی `/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/logs/` (همان پوشه‌ای که جولای/شهریور را دیدی؛ احتمالاً `2026MMDD.log`ها). آخرین سطر قبل از خاموشی، معمولاً علتش را لو می‌دهد: «update», «crash», یا «terminal is going to be closed».
- در خود MT5: `Tools → Options → Expert Advisors` و `Help → Check for Updates` — اگر **Auto Update** روشن است، بین معامله‌ها ساعت ۶ صبح ممکن است خودش را آپدیت و ری‌استارت کند! خاموشش کن (بعد از اطمینان).
- اگر کل دستگاه لینوکس سحرها Suspend/Sleep می‌رود، همه‌چیز (از جمله Wine) فریز می‌شود — با `systemctl status sleep.target` یا تنظیمات پاور چک کن. چه بسا علت اصلی همان باشد و watchdog فقط تسکین علامت است.

## نصب (روی دستگاه تو)

```bash
cd /media/joshua/SATA500/Trade/trade-mcp && git pull   # یا همان git show ... > ~/trade-mcp-live/scripts/mt5_watchdog.py

# اگر ~/trade-mcp-live را همگام می‌کنی:
cp ~/trade-mcp-live/scripts/mt5_watchdog.py ~/trade-mcp-live/scripts/   # فقط اگر کپی لازم بود
```

## اول تست خشک (هیچی اجرا نمی‌شود)

```bash
cd ~/trade-mcp-live
python3 scripts/mt5_watchdog.py --once --dry-run --health-cmd "exit 1" --fail-after 1
# باید بگوید: dry_run: would run: WINEPREFIX=... terminal64.exe — و terminal64.exe را اجرا نمی‌کند
```

## تست واقعی — حتماً وقتی FLAT هستی (پوزشن باز صفر)

۱. با MT5 باز: `python3 scripts/mt5_watchdog.py --once` → باید `state: ok` بنویسد.
۲. MT5 را دستی ببند، دوباره `python3 scripts/mt5_watchdog.py --once --fail-after 1 --wait-healthy 120` → باید ظرف ~۲ دقیقه MT5 دوباره باز شود و `state: ok` شود. (پوزشن‌ها روی سرور Alpari می‌مانند؛ چیزی از دست نمی‌رود.)

## اجرای روزمره (یکی را انتخاب کن)

```bash
# الف) دیمن ساده در پس‌زمینه
cd ~/trade-mcp-live && nohup python3 scripts/mt5_watchdog.py >> logs/mt5_watchdog.out 2>&1 &

# ب) cron — هر دقیقه یک چک (با قفل تا هم‌زمانی ندهد)
* * * * * cd /home/joshua/trade-mcp-live && flock -n /tmp/mt5wd.lock python3 scripts/mt5_watchdog.py --once >> logs/mt5_watchdog.out 2>&1
```

## وضعیت‌ها (`logs/mt5_watchdog_status.json`)

| state | معنی | اقدام تو |
|---|---|---|
| `ok` | ترمینال سالم است | هیچ |
| `down` | چک ناموفق (شمارش در consecutive_failures) | صبر؛ watchdog خودش تلاش می‌کند |
| `relaunched` / `ok` بعد از relaunch | ترمینال دوباره بالا آمد | اگر ربات نزیست، یک نگاه به MT5 بینداز |
| `failed` | بعد از relaunch هنوز ناسالم است | **انسان لازم دارد**: لاگین منقضی؟ AutoTrading خاموش؟ اکسپرت لازم است دوباره روی چارت سوار شود؟ |
| `guard_hold` | سه ری‌اپن امروز انجام شده یا cooldown فعال است | دستی بررسی کن؛ کرش-لوپ نداریم |
| `dry_run` | فقط تست | — |

## پارامترها (پیش‌فرض‌ها)

`--interval 60` ثانیه بین چک‌ها · `--fail-after 3` (≈۳ دقیقه قطع بودن قبل از relaunch) · `--wait-healthy 300` منتظر برگشت سلامت بعد از relaunch · `--cooldown 600` حداقل فاصله بین relaunchها · `--max-relaunches 3` در هر روز UTC · `--launch-cmd "..."` اگر نحوهٔ اجرای تو فرق دارد عوض کن · `--health-cmd` / `--health-http` اگر چک پیش‌فرض (`pgrep terminal64.exe`) برایت دقیق نبود.

> ⚠️ درایو `/media/joshua/Linux` باید همیشه mount باشد و prefix سالم بماند؛ وگرنه watchdog فقط «failed» ثبت می‌کند.
> ⚠️ watchdog **جای** بررسی این‌که چرا MT5 می‌خوابد را نمی‌گیرد — اول علت را پیدا کن؛ این ابزار فقط تضمین می‌کند «سحرها MT5 بسته نمی‌ماند».
