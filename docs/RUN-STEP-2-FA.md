# مرحلهٔ ۲ — بعد از اولین اجرای تو

> نسخهٔ جدید: کامیت **`eeb95fe`** · فایل تأیید شد: ۱۷٬۸۵۰ بایت، sha `1efc31a2c1f3`
> ORDERS=0

---

## ۱) سه باگ که خروجی تو نشان داد — و درست شدند

### باگ ۱ — مقاومت زیر قیمت بود

خروجی تو: **۱ رویداد در ۶۶٬۹۸۶ تیک**. یک روز کامل تیک و فقط یک سیگنال؟
این باورنکردنی است — و دلیلش باگ بود، نه بازار.

من مقاومت را از **کل** ۴ ساعت گذشته می‌گرفتم. یعنی وقتی قیمت از سقف رد شده
بود، همان سقف قبلی داخل پنجره می‌ماند و **زیر قیمت فعلی** قرار می‌گرفت.
نتیجه: شرط `price > res` تقریباً همیشه درست بود.

**الآن:** سطح از کندل‌های **قبل** گرفته می‌شود و اگر زیر قیمت باشد، تا
بالای قیمت + اسپرد جابه‌جا می‌شود. یعنی «مقاومت» واقعاً یک سطح است.

### باگ ۲ — `--compound` کار نمی‌کرد

نوشتم `min(lot, cap_lots)`. یعنی حجم هیچ‌وقت بیشتر از `lot` نمی‌شد.
**همین است که دو اجرای تو عدد یکسان دادند** (−۲۶۶٬۳۰ در هر دو).

الآن `cap_lots` مستقیم استفاده می‌شود. با موجودی ۱۰۰ و ۲۰٪ و اهرم ۱:۲۰۰۰،
حجم حدود **۱ لات** می‌شود، نه ۰.۱.

### باگ ۳ — موجودی منفی

گزارش داد `-166` دلار. حساب واقعی در صفر بسته می‌شود، نه منفی.
الآن ضرر تا سقف موجودی محدود می‌شود.

---

## ۲) و یک چیز مهم‌تر: فایل‌های تو دو جا هستند

```
~/gold-test/logs/        ← ۱ فایل XAUUSD  (فقط ۲۰۲۶۱۱۳۰)
~/trade-mcp-freeze-20261202/logs/   ← ۷ فایل XAUUSD و ~۱۵ نماد دیگر
```

دستور قبلی فقط پوشهٔ اول را خواند. **باید پوشهٔ دوم را هم بخوانی.**

---

## قدم ۱ — فایل را به‌روز کن

```bash
cd ~/gold-test
curl -sSLo stack.py "https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/eeb95fe556288faf05372e47fd12f8adb64a318e/research/waves_audit/paper_momentum_stack.py"
ls -l stack.py
```

**باید ببینی:** حجم **۱۷۸۵۰** بایت. اگر عدد دیگری بود، فایل عوض نشده —
`ls -l stack.py` را برگردان.

بعد:

```bash
python3 stack.py --self-test
```

**باید ببینی:** `self-test: OK — فایل‌خوان و موتور کار می‌کنند`

---

## قدم ۲ — همهٔ فایل‌های XAUUSD را کپی کن (از هر دو پوشه)

```bash
mkdir -p ~/gold-test/logs2
cp ~/trade-mcp-freeze-20261202/logs/s1_ticks_XAUUSD_i_*.jsonl ~/gold-test/logs2/ 2>/dev/null
cp ~/gold-test/logs/s1_ticks_XAUUSD_i_*.jsonl ~/gold-test/logs2/ 2>/dev/null
ls -lh ~/gold-test/logs2/ | awk '{print $5, $9}'
```

**باید ۸ فایل ببینی** (یا بیشتر). اگر صفر بود، بگو.

---

## قدم ۳ — اجرا روی ۸ روز، با روش خودت

```bash
cd ~/gold-test
python3 stack.py --dir ./logs2 --symbol XAUUSD_i \
    --equity 100 --lot 0.1 --max-legs 10 \
    --resistance-hours 4 --k 3 --burst-sec 2 --max-hold-sec 240 \
    --json out_A.json
```

**اینجا اعداد کلیدی:**
- `رویداد` — باید خیلی بیشتر از ۱ باشد. اگر ۵-۵۰ بود، درست است.
- `پاها: میانه` — اگر ۱ است، هرم اجرا نمی‌شود. اگر ۳-۵ است، اجرا می‌شود.
- `VERDICT` — خط آخر

---

## قدم ۴ — همان، با compounding واقعی

```bash
python3 stack.py --dir ./logs2 --symbol XAUUSD_i \
    --equity 100 --compound --risk-pct 20 \
    --resistance-hours 4 --k 3 --burst-sec 2 --max-hold-sec 240 \
    --json out_B.json
```

**حواست:** حالا حجم ~۱ لات است. یک رویداد بد با ۵ پا می‌تواند ۱۰۰ دلار را
ببرد. این عمدی است — همان حجمی است که ۷۰۰۰ ساخت.

---

## قدم ۵ — تنظیم دقیق‌تر روی چیزی که گفتی

تو گفتی «مقاومت چند ساعت قبل». سه نسخه:

```bash
# ۱ ساعت
python3 stack.py --dir ./logs2 --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --resistance-hours 1 --json out_C1.json

# ۲ ساعت
python3 stack.py --dir ./logs2 --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --resistance-hours 2 --json out_C2.json

# ۶ ساعت
python3 stack.py --dir ./logs2 --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --resistance-hours 6 --json out_C6.json
```

---

## قدم ۶ — این را هم بزن (مهم‌ترین)

```bash
cd ~/gold-test
python3 stack.py --dir ./logs2 --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --resistance-hours 2 --k 3 --burst-sec 2 --max-hold-sec 240 --json out_FINAL.json > report_FINAL.txt 2>&1
cat report_FINAL.txt
```

بعد این دو فایل را برایم بفرست:
- **`report_FINAL.txt`** (متن کامل)
- **`out_FINAL.json`** (اول ۵۰ خطش هم کافی است)

---

## اگر رویدادها هنوز خیلی کم بودند

```bash
python3 stack.py --dir ./logs2 --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --k 1.5 --burst-sec 1 --resistance-hours 2
```

`--k 1.5` آستانه را پایین می‌آورد. اگر اینجا رویداد زیاد شد و آنجا کم بود،
یعنی آستانهٔ شتاب من سخت‌گیر است — و باید بگویی در واقعیت چه چیزی می‌دیدی
که من نمی‌بینم.

---

## یک چیز که باید بپرسم

خروجی تو `20261130` را خواند و گفت «۱ رویداد». آن روز را یادت هست؟
اگر آن روز معامله کردی، **چند تا** زدی و **چه ساعتی**؟

با آن می‌توانم بفهمم آستانهٔ من کجاست در برابر آستانهٔ تو.
