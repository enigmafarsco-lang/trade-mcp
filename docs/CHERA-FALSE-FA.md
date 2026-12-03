# چرا `False` داد، و چرا کپی کافی نبود

خروجی تو:
```
.venv/bin/python -c "... print('peak_favorable' in ... )"
False
```

یعنی **کدی که اجرا می‌شود** همان چیزی نیست که کپی کردیم.

---

## ۱) علت، در یک جمله

`import trade_mcp` از `trade-mcp-live/src/` نمی‌آید، بلکه از جایی می‌آید که
در `sys.path` جلوتر است — معمولاً `site-packages` داخل `.venv` یا یک `src/` دیگر.

تو فایل را در `trade-mcp-live/src/trade_mcp/` عوض کردی. ولی پایتون آن پوشه را
**نمی‌خواند**. مثل این است که کتاب را در قفسه‌ی دیگری بگذاری و بگویی چرا
صفحه عوض نشد.

---

## ۲) چطور قطعی بفهمیم (نه حدس)

یک فایل تشخیص گذاشتم که خودش می‌گوید کدام فایل اجرا می‌شود:

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/fe04c39b238e8c56e64422363c146abed8d5d719" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/diagnose_live_import.py'
```

هش کامل: `fe04c39b238e8c56e64422363c146abed8d5d719`

بعد:

```bash
cd ~/trade-mcp-live
.venv/bin/python ~/lat-audit/scripts/diagnose_live_import.py
```

خروجی شش بخش دارد. مهم‌ترین خط این است:

```
trade_mcp.__file__ = ????
پوشه‌ی ماژول      = ????
داخل trade-mcp-live است؟  بله / ✗ نه
```

- اگر **`✗ نه`** بود: پایتون از جای دیگری می‌خواند. مسیر واقعی را چاپ می‌کند.
- اگر **`بله`** بود ولی فیلد نیست: کپی به فایل درست نرسیده.

و بخش ۵ لیست همه‌ی مسیرهایی را می‌دهد که می‌توانند `trade_mcp` را سایه بیندازند،
با `★` روی آن‌که برنده شد.

---

## ۳) اصلاح، به ترتیب احتمال

بعد از دیدن خروجی، یکی از این سه:

### اگر مسیر واقعی `.../site-packages/trade_mcp` بود

```bash
cd ~/trade-mcp-live
cp -a ~/trade-mcp-live-new/src/trade_mcp/. .venv/lib/python*/site-packages/trade_mcp/
```

### اگر مسیر واقعی `~/trade-mcp/src/trade_mcp` بود (نسخه‌ی دیگری)

```bash
cp -a ~/trade-mcp-live-new/src/trade_mcp/. ~/trade-mcp/src/trade_mcp/
```

### راه تمیزتر (توصیه‌ی من)

به‌جای کپی، پکیج را editable نصب کن تا همیشه از `src/` بخواند:

```bash
cd ~/trade-mcp-live
cp -a ~/trade-mcp-live-new/src/trade_mcp/. src/trade_mcp/     # فایل‌ها را در src بگذار
.venv/bin/pip install -e .                                     # نصب editable
```

بعد از هر تغییر در `src/`، همان لحظه اثر می‌کند و دیگر این مشکل پیش نمی‌آید.

---

## ۴) تست موفقیت (همان دستور قبلی)

```bash
cd ~/trade-mcp-live
.venv/bin/python -c "from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E; import inspect; print('peak_favorable' in inspect.getsource(E._close_basket))"
```

باید `True` بدهد. تا `False` است، راننده را بالا نیاور — چون ۴ ساعت داده‌ی
بی‌فایده جمع می‌کنی و بعد باید از نو شروع کنیم.

---

## ۵) دستور دانلود فایل تشخیص (هش کامل)

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/fe04c39b238e8c56e64422363c146abed8d5d719" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/diagnose_live_import.py'
```

اگر آدرس ۴۰۴ داد، یعنی هش کامل نیست. در این حالت `diagnose_live_import.py` را
از همان تاربال کاملِ بخش ۵ بگیر — یا پیام بده تا دوباره بفرستم.

---

## ۶) خلاصه

| چه شد | چرا |
|---|---|
| فایل‌ها را کپی کردی | ✓ درست |
| `False` داد | پایتون از آن مسیر import نمی‌کند |
| راه حل | پیدا کردن مسیر واقعی با `diagnose_live_import.py`، بعد کپی در **همان** مسیر |

**تا `True` نشود، هیچ داده‌ی جدیدی ارزش ندارد** — چون هر ردیف جدید هم بدون
`peak_favorable` نوشته می‌شود و دوباره صفر روز صبر کرده‌ایم.
