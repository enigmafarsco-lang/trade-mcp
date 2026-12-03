# علت پیدا شد: کد از یک دیسک دیگر خوانده می‌شود

## ۱) دقیقاً چه خبر است

خروجی تشخیص تو یک خط طلایی داشت:

```
trade_mcp.__file__ = /media/joshua/SATA500/Trade/trade-mcp/src/trade_mcp/__init__.py
```

یعنی هر بار که راننده اجرا می‌شود، پایتون کد را از **کلون گیت روی دیسک SATA**
می‌خواند، نه از `~/trade-mcp-live/src/`. و آن کلون قدیمی است:

```
آخرین تغییر: 2026-12-02 18:52
peak_favorable = نیست
```

**پس:** هر فایلی که در `trade-mcp-live` کپی کردیم، هیچ‌وقت اجرا نشد.
و آن کلون روی SATA همان چیزی است که تو گفته بودی **به آن دست نزنیم**.

---

## ۲) راه‌حل: venv را به پوشه‌ی خودش وصل کن

به‌جای تغییر آن کلون، به پایتون می‌گوییم از `~/trade-mcp-live` بخواند:

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/f0d3e0ea6346c741683ed6881d3dc29d9a2e2474" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/fix_live_import.sh'

bash scripts/fix_live_import.sh
```

این اسکریپت:

| کار | نتیجه |
|---|---|
| کد نو را در `~/trade-mcp-live/src/` می‌ریزد | ✓ |
| `pip install -e . --no-deps` در همان venv | مسیر import عوض می‌شود |
| اگر کپی نصب‌شده‌ای سایه اندازد، **جابه‌جا** می‌کند (پاک نمی‌کند) | ✓ |
| **خودش تست می‌کند** و فقط اگر موفق بود می‌گوید | ✓ |
| به کلون SATA دست نمی‌زند | ✓ |
| هیچ پروسه‌ای را kill نمی‌کند | ✓ |

روی یک کپی از درخت تست شد، خروجی موفق:

```
pth: __editable__.trade_mcp-0.2.0.pth -> /tmp/sim2/trade-mcp-live/src
3) تست قطعی
  مسیر import: /tmp/sim2/trade-mcp-live/src/trade_mcp/__init__.py
    peak_favorable     ✓ هست
    stop_at_entry      ✓ هست
    atr_at_entry       ✓ هست
  ✓✓ موفق: کد نو دقیقاً از ~/trade-mcp-live اجرا می‌شود.
```

---

## ۳) اگر خواستی خودت ببینی چه کار می‌کند

قبل از اجرا، این را ببین که چه چیزی نصب است:

```bash
ls ~/trade-mcp-live/.venv/lib/python*/site-packages/ | grep -i "trade\|editable"
```

اگر `__editable__.trade_mcp-*.pth` دیدی، محتوایش مسیر را نشان می‌دهد:

```bash
cat ~/trade-mcp-live/.venv/lib/python*/site-packages/__editable__.trade_mcp-*.pth
```

باید بعد از اجرای اسکریپت بگوید:
```
/home/joshua/trade-mcp-live/src
```

---

## ۴) بعد از موفقیت

فقط تست را دوباره بزن:

```bash
cd ~/trade-mcp-live
.venv/bin/python -c "from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E; import inspect; print('peak_favorable' in inspect.getsource(E._close_basket))"
```

**`True`** ⇒ کد درست است. حالا راننده را بالا بیاور:

```bash
.venv/bin/python scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback --record
.venv/bin/python scripts/daytrade_gold_demo_live.py --risk-mult 1 --model v5_m5_pullback --record --execute-demo
```

و بعد از اولین کلوز (حدود ۱۶ دقیقه):

```bash
tail -1 ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl | grep -c peak_favorable
```

`1` = تمام. حالا ۲ روز بگذار کار کند.

---

## ۵) نکته‌ی مهم برای آینده

مشکلی که این همه وقت گرفت، این نبود که کد قدیمی است. این بود که
**سه نسخه‌ی مختلف کد روی سیستم تو بود** و هیچ‌کدام نمی‌گفت کدام اجرا می‌شود:

```
~/trade-mcp/                      (نسخه‌ای که ما تحلیل کردیم)
~/trade-mcp-live/                 (نسخه‌ای که فکر می‌کردیم اجرا می‌شود)
/media/joshua/SATA500/Trade/...   (نسخه‌ای که واقعاً اجرا می‌شد)
~/lat-audit/                      (نسخه‌ای که تحلیل با آن اجرا می‌شد)
```

**پس قانون از این به بعد:** هر بار شک کردی کد چه نسخه‌ای است،
`diagnose_live_import.py` را بزن. یک خط می‌گوید کدام فایل اجرا می‌شود — بدون حدس.

---

## ۶) جمع‌بندی عددی

| | |
|---|---|
| حساب کاغذی | **۸۳۹.۲۳−** روی ۷۱۸ معامله |
| استاپ‌ها | ۳۷۳ معامله، **۰.۸٪** برد |
| کاری که تا حالا جواب نداد | پهن‌ترکردن استاپ (+۷.۰۸)، دقیق‌تر پر شدن (+۸۸.۲۹)، حذف موتور (+۴۸۴.۵۴) |
| کاری که در جریان است | فعال‌کردن `peak_favorable` |
| زمان لازم بعد از فعال‌شدن | **۲ روز** (~۱۰۰ استاپ جدید) |
| چیزی که آن روز می‌فهمیم | ورود بد است یا خروج — و اولی فیلتر می‌خواهد، دومی trailing |
