# کد زنده را چطور به‌روز کنم — گام به گام

نسخه: `8a28c20` · اسکریپت: `scripts/prepare_live_update.sh`

---

## ۱) وضعیت دقیق، از خروجی خودت

```
استودیو            : ~/lat-audit/.venv  →  scripts/run_trading_studio.py
راننده ۱ (چند نمادی): ~/trade-mcp-live/scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback
راننده ۲ (طلا)      : ~/trade-mcp-live/scripts/daytrade_gold_demo_live.py --model v5_m5_pullback --execute-demo
```

**نکته‌ی مهم:** هر دو راننده `--model v5_m5_pullback` هستند، یعنی **همه‌ی معاملات از موتور M5
می‌آیند** — همان موتوری که فیلد `peak_favorable` را می‌نویسد. پس فقط یک فایل مهم نیست،
ولی همان یک فایل هم دقیقاً همان است که کم است.

```
کد در ~/trade-mcp-live/  :  peak_favorable = 0   ← قدیمی
کد در ~/lat-audit/       :  peak_favorable = 1   ← نو
ژورنال‌های زنده          :  peak_favorable = 0
```

**پس: کد نو هست، ولی راننده‌ها با کد قدیمی اجرا شده‌اند.**

---

## ۲) کاری که **نباید** بکنی

- ❌ فایل را دستی کپی نکن فقط برای `m5_candle_trend_engine.py`. کد باید هم‌نسخه باشد،
  وگرنه یک تابع از نسخه‌ی نو با کلاسی از نسخه‌ی قدیم کار می‌کند و خطاهای عجیب می‌دهد.
- ❌ داخل `~/trade-mcp-live/` عملیات گیت نکن (اگر مخزن گیت است).
- ❌ پوشه‌ی `logs/` را جابه‌جا نکن. ژورنال‌ها فقط اضافه می‌شوند؛ دست نزن.

---

## ۳) اسکریپتی که آماده‌سازی می‌کند (هیچ چیزی را عوض نمی‌کند)

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/8a28c20e21ac6a454e97f5410addfbdd8a9efa22" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/prepare_live_update.sh'
bash scripts/prepare_live_update.sh
```

این اسکریپت چهار کار می‌کند و **متوقف می‌شود**:

1. اگر پوشه‌ی زنده یک مخزن گیت باشد، اسکریپت **اجرا نمی‌شود** و به تو می‌گوید.
2. از `src/` و `scripts/` نسخه‌ی زنده بکاپ می‌گیرد (بدون `logs/`).
3. کد نو را در `~/trade-mcp-live-new/` می‌ریزد و **تأیید می‌کند** هر سه فیلد را دارد.
4. تفاوت‌ها را نشان می‌دهد و می‌گوید چند فایل عوض می‌شود.

**و هیچ‌کدام از این‌ها را نمی‌کند:** جایگزینی در محل زنده، kill کردن پروسه.

---

## ۴) بعد از دیدن خروجی، خودت این چهار خط را بزن

```bash
# ۱) استودیو و هر دو راننده را متوقف کن (Ctrl+C در ترمینال‌هایشان)
#    اگر با Ctrl+C نشد:
pkill -f daytrade_multi_symbol_live.py
pkill -f daytrade_gold_demo_live.py
pkill -f run_trading_studio.py

# ۲) کد نو را روی کد زنده بریز (بکاپ از قبل گرفته شده)
cp -a ~/trade-mcp-live-new/src/trade_mcp/. ~/trade-mcp-live/src/trade_mcp/
cp -a ~/trade-mcp-live-new/scripts/. ~/trade-mcp-live/scripts/

# ۳) همان دستور قبلی را دوباره اجرا کن
cd ~/trade-mcp-live
.venv/bin/python scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback --record
.venv/bin/python scripts/daytrade_gold_demo_live.py --risk-mult 1 --model v5_m5_pullback --record --execute-demo
```

**۴) یک معامله‌ی جدید ببین:**

```bash
tail -1 ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl | grep -c peak_favorable
```

`1` = موفق. `0` = کد هنوز قدیمی است، برنگرد.

---

## ۵) اگر خراب شد

بکاپ با تاریخ در `~/trade-mcp-live-backup-YYYYMMDD-HHMM/` است:

```bash
cp -a ~/trade-mcp-live-backup-*/src/trade_mcp/. ~/trade-mcp-live/src/trade_mcp/
```

---

## ۶) و بعد از آن چه؟

**۲ روز صبر کن.** چرا: الان ۳۷۳ معامله‌ی استاپ داریم ولی نمی‌دانیم کدام‌شان اول سبز
شدند و برگشتند. با `peak_favorable`:

- اگر بیشتر استاپ‌ها **از اول سبز نشده‌اند** ⇒ مشکل **ورود** است.
- اگر **سبز شده و برگشته‌اند** ⇒ مشکل **خروج** است.

و آن دو، دو راه‌حل کاملاً متفاوت دارند. **این تنها راهی است که جواب قطعی می‌دهد.**

تا آن موقع، عدد فعلی: **۸۳۹.۲۳− کاغذی**، با ۳۷۳ استاپ که نرخ بردشان **۰.۸٪** است.
