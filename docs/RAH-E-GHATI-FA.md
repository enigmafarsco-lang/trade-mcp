# راه قطعی — بدون جنگ با pip

## ۱) چه شد

`pip install -e .` اجرا شد، ولی این خط را نوشت:

```
pth: __editable__.trade_mcp-0.2.0.pth -> /media/joshua/SATA500/Trade/trade-mcp/src
```

یعنی pip هم مسیر SATA را انتخاب کرد. علتش تقریباً مطمئناً این است که یکی از
اجزای پروژه در `trade-mcp-live` (مثل `pyproject.toml` یا `src/`) **سم‌لینک**
به آن کلون است. pip مسیر واقعی مقصد را می‌نویسد، نه مسیر پوشه‌ی زنده.

**پس جنگیدن با pip بی‌فایده است.** یک فایل `.pth` را خودمان می‌نویسیم.

---

## ۲) راه قطعی: یک فایل، یک خط

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/0f21228b49d2e4479501512c9868e126770eb218" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/force_live_path.sh'

bash scripts/force_live_path.sh
```

هش کامل: `0f21228b49d2e4479501512c9868e126770eb218`

این اسکریپت:

| کار | چرا |
|---|---|
| از `.pth`های موجود بکاپ می‌گیرد | قابل برگشت |
| `zzz_live_trade_mcp_src.pth` را با مسیر `~/trade-mcp-live/src` می‌نویسد | پایتون آن را در هر اجرا می‌خواند |
| اگر کپی واقعی نصب‌شده‌ای سایه اندازد، **جابه‌جا** می‌کند | وگرنه بر `.pth` اولویت دارد |
| **مسیر واقعی import را چاپ می‌کند** | نه حدس |

روی یک venv که `.pth` آن به جای دیگری اشاره می‌کرد تست شد:

```
قبل  : None                              (هیچ کدی)
بعد  : /tmp/fp2/trade-mcp-live/src/trade_mcp/__init__.py
       peak_favorable     ✓ هست
       stop_at_entry      ✓ هست
       atr_at_entry       ✓ هست
       ✓✓ موفق
```

---

## ۳) چطور دستی هم می‌شود (اگر خواستی خودت ببینی)

فقط یک خط است:

```bash
SP=$(~/trade-mcp-live/.venv/bin/python -c "import sysconfig;print(sysconfig.get_paths()['purelib'])")
echo "$HOME/trade-mcp-live/src" > "$SP/zzz_live_trade_mcp_src.pth"
~/trade-mcp-live/.venv/bin/python -c "import trade_mcp; print(trade_mcp.__file__)"
```

باید چاپ کند:
```
/home/joshua/trade-mcp-live/src/trade_mcp/__init__.py
```

اگر چاپ کرد، تمام است. **این همان کاری است که اسکریپت می‌کند.**

---

## ۴) و اگر می‌خواهی بدانی سم‌لینک کدام بود

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/0f21228b49d2e4479501512c9868e126770eb218" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/check_symlinks.sh'
bash scripts/check_symlinks.sh
```

بخش ۱ هر سم‌لینک را با مقصدش نشان می‌دهد. اگر مثلاً `pyproject.toml` سم‌لینک بود،
این را می‌بینی:

```
★ سم‌لینک: pyproject.toml
    -> /media/joshua/SATA500/Trade/trade-mcp/pyproject.toml
```

**برای اطلاعات است، نه برای اقدام فوری.** راه بخش ۲ بدون رفع سم‌لینک هم کار می‌کند،
چون `.pth` را مستقیم می‌نویسیم.

---

## ۵) دستور با هش کامل

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/0f21228b49d2e4479501512c9868e126770eb218" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/force_live_path.sh' '*/scripts/check_symlinks.sh'
```

اگر ۴۰۴ داد یعنی هش ناقص است؛ از هش بالا استفاده کن.

---

## ۶) بعد از موفقیت

```bash
cd ~/trade-mcp-live
.venv/bin/python scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback --record
```

بعد از اولین کلوز (میانه ۱۶ دقیقه):

```bash
tail -1 ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl | grep -c peak_favorable
```

`1` = تمام. بعد **۲ روز** بگذار کار کند، بعد گزارش بگیر.

---

## ۷) خلاصه‌ی عددی وضعیت

| | |
|---|---|
| حساب کاغذی | **۸۳۹.۲۳−** روی ۷۱۸ معامله |
| استاپ‌ها | ۳۷۳ معامله، **۰.۸٪** برد |
| رد شده | استاپ پهن‌تر (+۷.۰۸)، پر شدن دقیق‌تر (+۸۸.۲۹)، حذف موتور (+۴۸۴.۵۴) |
| منتظر | فعال‌شدن `peak_favorable` |
| زمان لازم | **۲ روز** ≈ ۱۰۰ استاپ جدید |
| بعد از آن | ورود بد (⇒ فیلتر) یا خروج بد (⇒ trailing) — با عدد |
