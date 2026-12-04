# لاگ‌ها کجا هستند و هر کدام چه دارند

## یک دستور

```bash
cd ~/lat-audit
curl -sSLo a.tgz --retry 3 "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/8848c4f5ef038619ef042d5c3d07ea7bbcca60e5"
tar -xzf a.tgz --strip-components=1 --wildcards '*/scripts/census.py'
python3 ./scripts/census.py
```

خودش این چهار پوشه را می‌گردد:

```
~/trade-mcp-live/logs
~/trade-mcp-live/reports
~/lat-audit/logs
~/trade-mcp/logs
```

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

## اگر پوشه‌ی دیگری داری

```bash
python3 ./scripts/census.py --dirs ~/trade-mcp-live/logs /مسیر/دیگر
```

و برای دیدن فایل‌های ناشناخته هم:

```bash
python3 ./scripts/census.py --all
```
