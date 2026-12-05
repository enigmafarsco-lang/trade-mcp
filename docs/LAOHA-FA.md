# لاگ‌ها کجا هستند و هر کدام چه دارند

## یک دستور

```bash
cd ~/lat-audit
rm -f a.tgz
curl -sSLo a.tgz --retry 3 --retry-delay 2 "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/2e9102e21b8bdb54cfef61dc873fecd7aed9d86b"
ls -l a.tgz          # باید ~۲.۴ مگابایت باشد
tar -xzf a.tgz --strip-components=1 --wildcards '*/scripts/census.py'
python3 ./scripts/census.py
```

> اگر `gzip: not in gzip format` دیدی، دانلود نشده. `a.tgz` را پاک کن و
> همان `curl` را دوباره بزن. `tar` روی فایل خراب هم خطای گمراه‌کننده می‌دهد.

خودش این پوشه‌ها را می‌گردد — **از جمله دیسک قدیمی**:

```
~/trade-mcp-live/logs
~/trade-mcp-live/reports
~/lat-audit/logs
~/trade-mcp/logs
/media/joshua/SATA500/Trade/trade-mcp/logs      ← تاریخچه‌ی چندروزه
/media/joshua/SATA500/Trade/trade-mcp/reports
```

**تاریخچه‌ی چندروزه روی SATA500 است، نه در home.** home فقط نشست جاری را دارد.
پس تحلیل درست باید هر دو را با هم بخواند.

## چه می‌گوید

برای هر گروه فایل: تعداد، حجم، آخرین نوشتن، بازه‌ی روزها، نمادها،
کلیدهای داخلش، تعداد ردیف، و **چند ردیف `stop_initial` دارد**.

آن عدد آخر مهم‌ترین است: تصمیم می‌گیرد کدام تحلیل قابل اعتماد است.

## فایل‌هایی که انتظار داری

| الگو | چیست | چه دارد | چه اسکریپتی می‌خواندش |
|---|---|---|---|
| `s1_ticks_<نماد>_<روز>.jsonl` | تیک خام | هر خط یک تیک: bid/ask/زمان/حجم | `ab_stop_atr_replay.py`, `ab_giveback_replay.py` |
| `s2_ticks_*.jsonl` | تیک خام کانال دوم | همان | replay |
| `multi_symbol_aw_v5_trades.jsonl` | **ژورنال معاملات** | هر خط یک معامله‌ی بسته: ورود، استاپ اول، استاپ متحرک، ATR، سود، دلیل خروج، peak، مدت | `stop_geometry_test.py`, `peak_anatomy.py`, `hour_anatomy.py` |
| `*_trades.jsonl` | ژورنال مدل دیگر | همان | همان‌ها |
| `*.json` در `reports/` | گزارش نشست | خلاصه، **بازنویسی می‌شود** | — |

## نکته‌های مهم

**۱) `s1_ticks_*` حجم دارد.** هر ۱۴ نماد در روز، هر کدام ده‌ها مگابایت.
این‌ها تیک خام‌اند، نه معامله. برای replay خوب‌اند، برای شمارش سود نه.

**۲) `reports/*.json` تاریخ نمی‌سازد.** هر بار بازنویسی می‌شود.
پس «چند روز پیش چه شد» فقط در `trades.jsonl` هست.

**۳) `trades.jsonl` فقط معامله‌ی بسته‌شده را دارد.**
پوزیشن باز در آن نیست تا بسته شود. اگر ^C بزنی، با کد نو `eof_seg` نوشته می‌شود.

**۴) فقط `trades.jsonl` تاریخ چندروزه دارد.** آن تک فایل، تمام حافظه‌ی سیستم است.

## نمونه‌ی خروجی

```
ژورنال معاملات چندنمادی   (1 فایل، 222K, 900 خط)
  آخرین نوشتن: 2026-12-04 10:50
  چه دارد: هر خط یک معامله‌ی بسته‌شده: ورود، استاپ، سود، دلیل خروج، peak
  می‌خواندش: stop_geometry_test.py, peak_anatomy.py, hour_anatomy.py
  نمادها: AUDJPY_i(304), NAS100_i(303), XAUUSD_i(293)
  کلیدهای رایج: symbol, side, avg_entry, stop_at_entry, atr_at_entry, peak_favorable, net_pnl_usd, exit_reason
  ردیف JSON: 900   با stop_initial: 12 (1.3%)
  بازه: 2026-12-03 … 2026-12-03  (1 روز)
```

## نمونه‌ی خروجی با دو دیسک

```
--------------------------------------------------------------------
  ژورنال معاملات چندنمادی   (2 فایل، 182K, 742 خط)
  چه دارد: هر خط یک معامله‌ی بسته‌شده
        1 فایل  /home/joshua/trade-mcp-live/logs
        1 فایل  /media/joshua/SATA500/Trade/trade-mcp/logs
  ردیف JSON: 742
  با stop_initial: 5 (0.67%)
  بازه: 2026-11-28 … 2026-12-04  (8 روز)
  نمونه:
      181K  /media/.../multi_symbol_aw_v5_trades.jsonl
        1K  /home/.../multi_symbol_aw_v5_trades.jsonl
```

دو فایل **هم‌نام** روی دو دیسک. `stop_geometry_test.py` و `peak_anatomy.py`
هر دو را با هم می‌خوانند (الگوی `*trades*.jsonl`)، پس آرشیو قدیمی خودش
وارد تحلیل می‌شود.

## اگر پوشه‌ی دیگری داری

```bash
python3 ./scripts/census.py --dirs ~/trade-mcp-live/logs /مسیر/دیگر
```

و برای دیدن فایل‌های ناشناخته هم:

```bash
python3 ./scripts/census.py --all
```
