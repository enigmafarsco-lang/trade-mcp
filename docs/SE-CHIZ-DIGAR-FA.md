# همان سه فایل، یک بار برای همیشه

## ۱) چرا تلاش‌های قبلی شکست خوردند (و تقصیر تو نبود)

| تلاش | چه شد | چرا |
|---|---|---|
| کپی در `trade-mcp-live/src` | بی‌اثر | پایتون آن پوشه را در `sys.path` نداشت |
| `pip install -e .` | `.pth` را به SATA نوشت | pip مسیر ثبت‌شده‌ی قبلی/سم‌لینک را دنبال کرد |
| نوشتن `zzz_....pth` | بی‌اثر | `__editable__*.pth` که pip ساخته بود هم خوانده می‌شد و مسیر SATA را **جلوتر** می‌گذاشت |
| symlink | هیچ سم‌لینکی نبود | مشکل، **نصب ثبت‌شده در venv** بود، نه فایل‌های پروژه |

**جمع:** `__editable__.trade_mcp-0.2.0.pth` حاوی `/media/.../SATA500/.../src` بود
و چون اول الفباست، مسیرش قبل از مسیر ما به `sys.path` اضافه می‌شد. تا آن فایل
سر جایش بود، هر کاری می‌کردیم بی‌اثر بود.

---

## ۲) راه قطعی: اول حذف نصب، بعد مسیر مستقیم

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/bb47bb35d8c34f12eeda72bb3324576a12fecd0b" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/point_venv_at_live.sh'

bash scripts/point_venv_at_live.sh
```

این اسکریپت سه کار می‌کند:

1. `pip uninstall trade-mcp` — **فقط از داخل venv**، هیچ پوشه‌ی کدی دست نمی‌خورد
2. هر بازمانده‌ای (`__editable__*`, `trade_mcp/`, `dist-info`) را **جابه‌جا** می‌کند (پاک نمی‌کند)
3. یک `.pth` ساده به `~/trade-mcp-live/src` می‌نویسد

و **موفقیت را فقط وقتی اعلام می‌کند** که `trade_mcp` از داخل `trade-mcp-live` بیاید.

روی یک venv آلوده تست شد (که هم کپی واقعی داشت و هم `.pth` به SATA):

```
== قبل:  NameError (کد SATA خراب)
Successfully uninstalled trade-mcp-0.2.0
جابه‌جا شد: trade_mcp -> .moved-182354
== بعد:  /tmp/pv/trade-mcp-live/src/trade_mcp/__init__.py
         peak_favorable  ✓ هست
         ✓✓ موفق
```

---

## ۳) اگر خواستی دستی و بی‌اسکریپت

چهار خط، بدون هیچ ابزار اضافه:

```bash
cd ~/trade-mcp-live
.venv/bin/pip uninstall -y trade-mcp
SP=$(.venv/bin/python -c "import sysconfig;print(sysconfig.get_paths()['purelib'])")
rm -f "$SP"/__editable__*trade*mcp*.pth
echo "$HOME/trade-mcp-live/src" > "$SP/aaa_trade_mcp_src.pth"
.venv/bin/python -c "import trade_mcp; print(trade_mcp.__file__)"
```

باید چاپ کند:
```
/home/joshua/trade-mcp-live/src/trade_mcp/__init__.py
```

---

## ۴) تست واقعی (همان دستور قبلی)

```bash
cd ~/trade-mcp-live
.venv/bin/python -c "from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E; import inspect; print('peak_favorable' in inspect.getsource(E._close_basket))"
```

**`True`** ⇒ حالا راننده را بالا بیاور. این بار ردیف‌های جدید `peak_favorable` دارند.

---

## ۵) یک نکته‌ی مهم از خروجی تو

راننده‌ای که بالا آوردی کد **قدیمی** را import می‌کرد، پس هر معامله‌ای که در آن
چند دقیقه باز شد `peak` ندارد. **آن راننده را ببند** و بعد از اجرای بخش ۲ دوباره
بالا بیاور:

```bash
pkill -f daytrade_multi_symbol_live.py
# بعد از موفق‌شدن بخش ۴:
cd ~/trade-mcp-live
.venv/bin/python scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback --record
.venv/bin/python scripts/daytrade_gold_demo_live.py --risk-mult 1 --model v5_m5_pullback --record --execute-demo
```

---

## ۶) بعد از آن: ۲ روز

از لحظه‌ای که `True` گرفتی، شمارش از صفر شروع می‌شود:

| ردیف استاپ لازم | زمان |
|---|---|
| ۵۰ | ~۱.۱ روز |
| ۱۰۰ | ~۲.۱ روز |
| ۲۰۰ | ~۴.۳ روز |

بعد از ۲ روز:

```bash
python3 ~/lat-audit/scripts/audit_ledger.py --logs-dir ~/trade-mcp-live/logs 2>&1 | tee ~/lat-audit/reports/peak.txt
```

و در `STOP ANATOMY` خط `in-trade peak` باید **عدد** بدهد.

---

## ۷) وضعیت عددی، بدون تغییر

| | |
|---|---|
| حساب کاغذی | **۸۳۹.۲۳−** روی ۷۱۸ معامله |
| استاپ‌ها | ۳۷۳ معامله، **۰.۸٪** برد |
| رد شد | استاپ پهن‌تر (+۷.۰۸)، پر شدن دقیق‌تر (+۸۸.۲۹)، حذف موتور (+۴۸۴.۵۴) |
| منتظر | `peak_favorable` — با ۲ روز داده |

**هیچ‌کدام از این کارها سود نساخت. کاری که کرد این بود که نشان داد کدام راه‌ها
جواب نمی‌دهند — و آن هم با عدد، نه با حدس.**
