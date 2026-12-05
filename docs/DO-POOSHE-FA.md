# دو پوشه — و یک هشدار که دروغ می‌گفت

تاریخ: ۲۰۲۶-۱۲-۰۴

## چرا `bash scripts/...` کار نکرد

```
cd ~/trade-mcp-live
bash scripts/restart_live_drivers.sh --exclude AUDJPY_i US30_i
bash: scripts/restart_live_drivers.sh: No such file or directory
```

**`~/lat-audit` و `~/trade-mcp-live` دو پوشه‌ی جدا هستند.**

هر چیزی که در `lat-audit` دانلود کردی، در `trade-mcp-live` **وجود ندارد**.
راننده از `trade-mcp-live` اجرا می‌شود، پس اسکریپت‌ها باید آن‌جا هم باشند.

## راه‌حل: یک اسکریپت همگام‌سازی

```
cd ~/lat-audit; rm -f a.tgz; curl -sSLo a.tgz --retry 3 https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/209e518151e0ef49eb4218587b780a24612f9162; tar -xzf a.tgz --strip-components=1; bash sync_live.sh
```

اول **فقط نشان می‌دهد** چه چیزی عوض می‌شود. هیچ چیزی کپی نمی‌شود.

بعد:
```
bash sync_live.sh --apply
```

با بکاپ در `~/trade-mcp-live-backup-<تاریخ>`.

**چه چیزی کپی می‌شود:** `scripts/*.py`, `scripts/*.sh`, `src/trade_mcp/*.py`, `docs/*.md`
**چه چیزی دست نمی‌خورد:** `logs/`, `reports/`, `.venv/`, `a.tgz`

## و آن هشدار قرمز که دیدی، دروغ بود

```
★ این پروسه‌ها کد قدیمی را در حافظه دارند (شروع‌شده قبل از تعمیر).
```

ولی سه خط پایین‌تر:

```
ردیف‌های دارای peak_favorable: 170
```

**۱۷۰ ردیف فیلد را دارد.** یعنی تعمیر در همان پروسه‌ی در حال اجرا **فعال است**.
آن هشدار همیشه چاپ می‌شد، بی‌توجه به واقعیت.

**یک هشدار که همیشه روشن است، هشدار نیست — نویز است.**

حالا:
```
→ فیلد نوشته می‌شود. تعمیر peak_favorable در حال اجراست؛
  برای همین ری‌استارت نکن.
```

## پس ری‌استارت لازم است یا نه؟

**برای `peak_favorable`: نه.** نوشته می‌شود.

**برای `--exclude`: بله.** پرچم در کد پروسه‌ی در حال اجرا نیست (پروسه ۱۲:۰۸ شروع شد، پرچم بعداً نوشته شد).

## و یک تصمیم که مال توست

ری‌استارت یعنی:
- هر معامله‌ی باز قطع می‌شود
- راننده تازه بالا می‌آید
- `--exclude` اعمال می‌شود

**دو ساعت وقت داری.** اگر ری‌استارت می‌کنی، باید ببینی:
```
[exclude] 2 نماد برداشته شد: AUDJPY_i, US30_i
```

اگر ندیدی، پرچم اعمال نشده.

## ترتیب دقیق

**۱.** همگام‌سازی و بررسی:
```
cd ~/lat-audit
bash sync_live.sh
bash sync_live.sh --apply
cd ~/trade-mcp-live
grep -c exclude scripts/restart_live_drivers.sh
```
باید عددی بزرگ‌تر از صفر بدهد.

**۲.** ری‌استارت (فقط اگر می‌خواهی `--exclude` امشب فعال شود):
```
bash scripts/restart_live_drivers.sh --stop
bash scripts/restart_live_drivers.sh --exclude AUDJPY_i US30_i
```

**۳.** اگر نمی‌خواهی ری‌استارت کنی، **همین هم اشکالی ندارد.** ۹ روز داده
داری، و آن داده با همان ۲۱ نماد ساخته شده.

## و آن چیزی که هیچ ری‌استارتی عوضش نمی‌کند

```
حذف AUDJPY_i و US30_i → -227.54 به -58.16
```

سه برش، هر سه `★`. **این جواب است، ولی سود نیست — کمتر باخت است.**
