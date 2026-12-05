# تأیید که هر دو اصلاح نشست

دستور `cp` هیچ خروجی نمی‌دهد، پس «خطا نداد» را نباید تأیید حساب کرد.
این اسکریپت سه چیز را واقعاً چک می‌کند.

## یک دستور

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/bd538d437a3231a4bd9e31235b1d24d1abdef7a1" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/verify_live_fixes.sh'

bash scripts/verify_live_fixes.sh
```

## چه چک می‌کند

| بخش | چه می‌گوید |
|---|---|
| ۱ | آیا فایل روی دیسک `stop_initial` و `eof_seg` دارد |
| ۲ | آیا **کدی که پایتون import می‌کند** هم دارد (نه یک نسخه‌ی دیگر) |
| ۳ | یک معامله می‌سازد و `stop_initial` را از ردیف می‌خواند |

## خروجی موفق

```
  import: /home/joshua/trade-mcp-live/src/trade_mcp/__init__.py
  زیر trade-mcp-live: ✓
  stop_initial در _close_basket: ✓
  stop_initial در _open_position: ✓

  stop_initial   : 3693.6
  stop_at_entry  : 3693.6

  ✓✓ درست — stop_initial = استاپی که گذاشته شد (3693.60)
  ✓✓ هر دو اصلاح سر جایشان هستند.
```

روی یک کپی از درخت زنده تست شد و همین خروجی را داد.

## اگر بخش ۳ عدد غلط داد

`stop_initial` باید **۳۶۹۳.۶** باشد (ورود ۳۷۰۰، ATR ۴.۰، استاپ ۱.۶ ATR).
اگر این نبود، فایل قدیمی است — دستور `cp` را دوباره بزن.

## بعد

```bash
cd ~/trade-mcp-live
.venv/bin/python scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback --record
```

و ترمینال دوم:
```bash
cd ~/trade-mcp-live
.venv/bin/python scripts/daytrade_gold_demo_live.py --risk-mult 1 --model v5_m5_pullback --record --execute-demo
```

**از این به بعد `Ctrl+C` پوزیشن باز را نمی‌خورد:** با دلیل `eof_seg` ردیف می‌شود
و در لاگ می‌نشیند.
