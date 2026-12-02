# حادثه‌ی خرابی NTFS — ۲۰۲۶‑۱۱‑۳۰ (ثبت کامل: علائم، ریشه، بازیابی، پیشگیری)

## خلاصه
پارتیشن `/dev/sda1` (مانت روی `/media/joshua/SATA500`، درایور کرنل `ntfs3`، مونت‌شده read-write از لینوکس) در حالی‌که همان‌جا ریپوی زنده‌ی استودیو اجرا می‌شد و ویندوز Fast Startup/هیبرنیشن روی همان دیسک فعال بود، **خرابی متادیتا در MFT** گرفت. دو فایل حیاتی گزارش زنده غیرقابل‌دسترس شدند:

- `reports/paper_live/gold_demo_v5_live.json`
- `reports/paper_live/multi_symbol_aw_v5_live.json`

## علائم
```
ls -l  →  -?????????  gold_demo_v5_live.json
cp/lstat/open → [Errno 22] Invalid argument
git/GitHub Desktop → lstat(...): Invalid argument / "Unable to process path"
dmesg    → ntfs3: sda1: MFT: r=1cf7e, expect seq=5c instead of 5b!
           ntfs3: sda1: MFT: r=1cf3b, expect seq=2d3 instead of 2d2!   (هر ~۲ ثانیه تکرار)
findmnt  → /dev/sda1 ntfs3 rw,nosuid,nodev,relatime,...,windows_names
```

## چه چیزی از بین رفت / چه چیزی ماند
| دسته | وضعیت |
|---|---|
| `reports/paper_live/gold_demo_v5_live.json` (امروز) | **از‌دست‌رفته** — نه از دیسک خوانده می‌شود نه در گیت بود؛ وضعیت امروز طلا فقط از روی **History خودِ MT5** قابل تطبیق است |
| `reports/paper_live/multi_symbol_aw_v5_live.json` (امروز) | **از‌دست‌رفته** در reports؛ ولی اسنپ‌شات‌های سالم در `logs/studio_state/` (مهر 19:17) و دو فایل `.tmp` معلق (۱۰:۲۲ و ۱۳:۴۳) نجات یافت |
| `logs/s1_ticks_*.jsonl` (۵۴۲ MB، تیک‌های ۱ ثانیه‌ای) | **سالم و خواندنی** |
| `logs/gold_demo_v5_orders.jsonl`، `logs/gold_demo_v5_trades.jsonl`، `logs/multi_symbol_aw_v5_trades.jsonl` | **سالم** — در کپی جدید محفوظ شد |
| `reports/analysis/2026-11-30_1630-1715/` (۷۶٬۵۴۰ ردیف تیک ۱۶:۳۰–۱۷:۱۵) | **سالم** — export موفق، روی `arena/eda8c090` (exporter v3 = `534ac92`) |
| دفتر سفارشات/بالانس MT5 (حساب دمو 53291684) | **سالم** — منبع حقیقت |
| بقیه‌ی فایل‌های paper_live | کپی و تأیید شد (دو فایلِ خراب استثناء) |

## علت ریشه‌ای (به‌احتمال زیاد — قابل‌اثبات قطعی نیست)
موتور `ntfs3` روی لینوکس یک فایل‌سیستم NTFS را که ویندوز با Fast Startup/هیبرنیشن **dirty** گذاشته بود read-write گرفت؛ خاموشی ناگهانی قبلی روی همین دیسک هم رخ داده بود (قطع برق گزارش‌شده). رکوردهای MFT با seq-number ناهماهنگ شدند؛ نتیجه: ورودی‌های دایرکتوری دو فایل خراب شد و برای همیشه از این دیسک خواندنی نشد.

## اقدامات بازیابی (انجام‌شده — ۲۰۲۶‑۱۱‑۳۰ ~۱۹:۴۵)
1. استودیو با `Ctrl+C` متوقف شد؛ هیچ پردازه‌ای دیگر به آن فایلها دست نزد.
2. نجات داده: کپی فقط‌خواندنی کل ریپو به `~/trade-mcp-live` روی ext4 (به‌جز `./logs` و `./.git`؛ دو فایل خراب با `--ignore-failed-read` رد شدند — هیچ‌چیز دیگری از دست نرفت).
3. کپی `logs/studio_state/gold_demo_v5_live.json` و `multi_symbol_aw_v5_live.json` (مهر ۱۹:۱۷ — تازه‌ترین state سالم) به مسیر جدید `~/trade-mcp-live/logs/studio_state/`.
4. کپی ژورنال‌های `*_trades.jsonl` و `gold_demo_v5_orders.jsonl` به `~/trade-mcp-live/logs/`.
5. seed چندنمادی در `reports/paper_live/` از اسنپ‌شات صبح (۱۰:۲۲) — صرفاً برای سازگاری؛ `_read_latest_snapshot` خودش تازه‌ترین (۱۹:۱۷) را از `studio_state` انتخاب می‌کند.
6. راه‌اندازی از ext4: ابتدا `--read-only` (داشبورد بدون سفارش)، بعد لانچ کامل: `python3 scripts/run_trading_studio.py --port 8795` — ورکرهای `gold_demo` و `multi_paper` در حال اجرا (pid 121137/121151)، balance دقیقاً مطابق MT5 ($1,798.87)، گزارشها با مهر اکنون نوشته می‌شوند.

## کارهای باقی‌مانده (واجب)
1. **تعمیر NTFS**: اول `umount` (پس از بستن Chrome/ترمینال‌های داخل مونت — `fuser -vm /media/joshua/SATA500`)، بعد `sudo ntfsfix /dev/sda1`؛ مرهم واقعی فقط از ویندوز: `chkdsk /f <بازه>`.
2. **خاموش کردن Fast Startup ویندوز** (Control Panel → Power Options → Choose what power buttons do): ریشه‌ی تکرار این خرابی.
3. **انتقال دائمی**: اجرای استودیو دیگر روی NTFS انجام نشود؛ `~/trade-mcp-live` روی ext4 معیار است. NTFS فقط برای آرشیو (و پس از تعمیر) استفاده شود.
4. **ریشه‌ی دیسک `/` ۹۳٪ پر است** — لاگ‌ها از این به بعد در ext4 ساخته و هر روز rsync شوند؛ حجم را پایش کنید.
5. **بکاپ دوره‌ای**: `scripts/backup_live_reports.sh` (همان برنچ) — کپی `logs/studio_state/` + `reports/paper_live/*.json` + ژورنال‌ها به یک دایرکتوری بکاپ با تاریخ، که در crontab روزانه قرار بگیرد.

## درس‌های فنی
- NTFS + `ntfs3` + اجرای لایو = ترکیب ممنوع؛ نوشتن اتمیک (tmp+rename) هم دایرکتوری را نجات نمی‌دهد وقتی خودِ inode خراب است — همان `write_resilient_json` روی reports خراب ماند و صرفاً به `logs/studio_state/` افتاد (که همین امروز save jan شد).
- `_read_latest_snapshot` + fallback به `studio_state` دقیقاً برای همین طراحی شده بود — اهمیت تستهای power-loss (`test_corrupted_snapshot_after_power_loss_never_crashes_state`, `test_fallback_state_dir_when_reports_dir_corrupted`, `test_intraday_trades_survive_power_outage_restart`) را نشان داد.
- ریپلی آفلاین (Replay در استودیو) اما تطابق دقیقی با کارت زنده داشت (+$229) — برای تطبیق P&L امروز همچنان سریع‌ترین مرجع، History MT5 است.
