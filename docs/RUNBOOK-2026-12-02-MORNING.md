# چک‌لیستِ اجرایی صبح ۲۰۲۶-۱۲-۰۲ (برای مالک، روی همان ماشین — گام‌به‌گام)

> همهٔ دستورها **فقط خواندنی** هستند مگر آن‌که صراحتاً بنویسد «مالک اجرا می‌کند» و «سیستمی».
> هیچ‌چیز deploy/merge/restart/order نمی‌کند. موتور/Demo/Studio/لайв دست‌نخورده‌اند.
> بعد از هر گام، خروجی را بفرست تا تصمیم بعدی گرفته شود. git pull اول از همه:
>
> ```bash
> cd /media/joshua/SATA500/Trade/trade-mcp && git pull origin arena/eda8c090-trade-mcp && git log --oneline -3
> ```

## گام ۰ — سلامت شاخه و فریز (۱ دقیقه)
```bash
cd /media/joshua/SATA500/Trade/trade-mcp
PYTHONPATH=src python3 -m pytest tests/test_gold_momentum_death_stage.py -q   # باید همه pass بشود
ls ~/trade-mcp-freeze-20261202/logs/*.jsonl | wc -l                           # انتظار ≈ 228 فایل
```
- چه چیزی می‌خواهم: خروجی هر دو. «همان پاس سابق» یا هر خطای جدید.

## گام ۱ — تطبیق ریپلی↔ژورنال طلا (§17-2، نسخهٔ فیلترشده §17-6)
```bash
PYTHONPATH=src python3 scripts/audit_gold_replay_match.py \
  --logs-dir ~/trade-mcp-freeze-20261202/logs \
  --journal ~/trade-mcp-live/logs/gold_demo_v5_trades.jsonl \
  --arms S_OLD,CSE3_ATR6 --engine M5_EMA_PULLBACK_PRO 2>&1 | tee /tmp/gold_match2.txt
```
(اگر خطای «هیچ ردیفی باقی نماند» دیدی یا فیلد engine چیز دیگری بود، ۳ خط اولِ یکی از ردیف‌های ژورنال را بفرست تا فلتر درست شود — بدون آن همان ۲۰٫۸٪ می‌آید که گمراه‌کننده است.)
- هدف: آیا ریپلی اصلاً ژورنال طلا را بازتولید می‌کند؟ اگر match rate پایین بود، **هیچ A/B طلایی معتبر نیست** و تصمیم‌های طلا فقط با shadow زنده + Copy Report گرفته می‌شود.
- برایم بفرست: `/tmp/gold_match.txt` کامل (حاوی قیمت/زمان‌های معامله است؛ هیچ شناسهٔ حساب/تیکت ندارد — با خیال راحت پیست کن).
- انتظار من: چیزی نمی‌دانم — همین عدم‌اطمینان دلیل گام است.

## گام ۲ — اجرای armها روی فریز (§17-3 §17-6) — **یک‌بار اجرا؛ بدون تنظیم**
```bash
PYTHONPATH=src python3 scripts/audit_m1_slope_examples.py \
  --logs-dir ~/trade-mcp-freeze-20261202/logs \
  --symbols XAUUSD_i US30_i NAS100_i \
  --arms S_OLD AR1_E MS_EXIT MS_BANK MS_VETO MS_ALL --trade-table 2>&1 | tee /tmp/ms_arms2.txt
```
(`--trade-table` جدول ردیف‌به‌ردیف معامله‌به‌معامله با Σ هر روز را می‌دهد. MS_* همگی رد شده‌اند؛ AR1_E فقط «اشاره» است — حکمش با دادهٔ تازه بعد از ۱۲-۰۲ است.)
- هدف: سهمِ جدأ هر مؤلفهٔ گارد (خروج لُسر / برداشت سود / وتو) نسبت به مبنای S_OLD.
- **گیت‌های قفل‌شده (بدون استثنا):** ۱۱-۲۶ و ۱۱-۲۷ نباید بدتر شوند؛ ۱۲-۰۱ نباید بدتر شود؛ فقط یک‌بار اجرا؛ هر نتیجه (حتی مثبت) فقط شواهد است — تا موتور default-OFF + walk-forward + Copy Report + «بلهٔ صریح»، هیچ arm سیم نمی‌شود. MS_BANK مشکوک‌ترین است (درس TSLOPE / روز ترند ۱۱-۲۷).
- برایم بفرست: `/tmp/ms_arms.txt` کامل.

## گام ۳ — Copy Report طلای Demo (گیتِ CSE3_ATR6)
- زمان: **حداقل ۲۴ ساعت پس از ری‌استارت ۱۲-۰۱ (≈ ۱۷:۴۸ UTC ۲۰۲۶-۱۲-۰۱)** یعنی ۲۰۲۶-۱۲-۰۲ **۱۷:۴۸ UTC** به بعد (یا فرداشب ۴۸ساعته)؛ هرکدام زودتر، با نظر خودت.
- روش: در استودیو، روی پنل/دکمهٔ **Copy Report** کلیک کن و متن را برای من بفرست.
- چه چیزی از آن می‌خواهیم: تعداد معاملات بسته‌شدهٔ طلا بعد از ری‌استارت، Win/Loss، مجموع PnL، «orders_submitted=0»، وضعیت knobها (اگر در گزارش هست)، و اینکه آیا رفتار از ۱۲-۰۱ تغییر کرده یا نه.
- نصب/حذف چیزی ممنوع: تصمیم keep/rollback فقط با این گزارش + «بلهٔ» صریح تو.

## گام ۳٫۵ — decommission دو knob طلا (فقط بعد از flat شدن طلا) — commit b1xxxxx
```bash
cd /media/joshua/SATA500/Trade/trade-mcp && git pull origin arena/eda8c090-trade-mcp
python3 scripts/decommission_gold_knobs.py            # فقط اسکن — ببین کجا تنظیم شده‌اند
python3 scripts/decommission_gold_knobs.py --yes      # اصلاح با پشتیبان خودکار (.decom-<ts>.bak)
python3 scripts/decommission_gold_knobs.py --yes --crontab   # فقط اگر در کرون‌تب هم بود
# سپس استودیو را ری‌استارت کن و تأیید کن:
tr '\0' '\n' < /proc/<studio_pid>/environ | grep TRADE_MCP_GOLD   # باید خالی باشد
```
(تست‌شده روی فیکسچر سناریو؛ هیچ deploy/restartی انجام نمی‌دهد؛ *.py/.md دست‌نخورده می‌مانند؛ /etc هرگز نوشته نمی‌شود.)

## گام ۴ — لایهٔ اختیاری امنیت برق دستگاه (مالک اجرا می‌کند؛ سیستمی)
```bash
# ۴ خط، هرکدام یک دستور جدا:
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-battery-type 'nothing'
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-timeout 0
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-battery-timeout 0
# تأیید:
gsettings get org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type
gsettings get org.gnome.settings-daemon.plugins.power sleep-inactive-battery-type
```
- اثر: GNOME دیگر موقع بیکار بودن نمی‌خوابد (دفاع در عمق؛ suspend از قبل mask است).
- بازگشت: همان دو `set … 'suspend'` و دو `set … 7200/1200` اولیه.
- **من این کار را اجرا نمی‌کنم**؛ فقط تو. اگر جواب «دسکتاپ» است، بیش از این نیازی نیست؛ اگر «لپ‌تاپ» است، به من بگو تا فقط با «بله»ی خودت فایل `/etc/systemd/logind.conf.d/no-suspend.conf` (LidSwitch=ignore) پیشنهاد دقیق بدهم.

## گام ۵ — مشاهدهٔ اختیاری باگ «بازنویسی ردیف‌های بسته در ژورنال طلا» (فقط خواندن)
```bash
wc -l ~/trade-mcp-live/logs/gold_demo_v5_trades.jsonl
tail -n 20 ~/trade-mcp-live/logs/gold_demo_v5_trades.jsonl
```
قبل و بعد از سشن معاملاتی امروز یک بار بگیر؛ هر دو خروجی را برایم بفرست. فایل را هیچ‌کس ویرایش نمی‌کند.

## گام ۶ — ثبت وضعیت طلا (برای خط‌پایه)
از خود استودیو/ژورنال فقط این‌ها را برایم بنویس: تعداد معاملات بسته‌شدهٔ طلا از ری‌استارت (۲۷ یا بیشتر)، مجموع PnL طلا، و اینکه gold sizing روی **1x** مانده یا نه.

---
## ممنوع‌ها (تا «بلهٔ» صریح نباشد، انجام نمی‌شود)
- هیچ deploy/merge/سیم‌کشی armهای MS_* یا TSLOPE در موتور/استودیو/لایو/Demo.
- هیچ تنظیم دوبارهٔ روی فریز (یک‌بار اجرا بس است)؛ هیچ law تازه.
- هیچ تغییر فایل‌های لایو (`~/trade-mcp-live/…`) و config سیستمی به‌جز گام ۴ با دست خودت.
- هیچ commit/PR از اپهای بازبین بیرونی؛ تقسیم کار همان §17 است.
- CSE3_ATR6 keep/rollback فقط بعد از Copy Report و «بله».

## ترتیب تصمیم‌ها بعد از رسیدن خروجی‌ها
1. گام ۱ پایین ⇒ طلا A/B‌پذیر هست یا نه. 2) گام ۲ پایین ⇒ حکم MS_EXIT / MS_BANK / MS_VETO (هرکدام جدا).
3) گام ۳ پایین ⇒ سایهٔ CSE3_ATR6 keep یا rollback. 4) گام ۴/۵/۶ ⇒ نکات عملیاتی فقط ثبت می‌شوند.
