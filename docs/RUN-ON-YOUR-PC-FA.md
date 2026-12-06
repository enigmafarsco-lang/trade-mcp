# دستور اجرا روی کامپیوتر خودت — کپی کن، نتیجه را برگردان

> این فایل را فقط دنبال کن. هر بلوک را **عیناً** کپی کن.
> هیچ سفارشی به بروکر نمی‌رود. ORDERS=0. فقط فایل‌های خودت را می‌خواند.
>
> نسخهٔ ثابت‌شده در کامیت: **`efb92dd`**

---

## اول: حساب قبلی من را پس می‌گیرم

در پیام قبل گفتم «۱۰۰ به ۷۰۰۰ با یک معامله ممکن نیست». **آن غلط بود.**

۱۰ پا × ۰.۱ لات = **۱ لات = ۱۰۰ اونس**. و با پله‌پله:

| پله | موجودی | حرکت | سود |
|---|---|---|---|
| ۱ | ۱۰۰$ | ۳$ | +۷۵$ |
| ۲ | ۱۷۵$ | ۶$ | +۲۶۲$ |
| ۳ | ۴۳۸$ | ۱۰$ | +۱٬۰۹۴$ |
| ۴ | ۱٬۵۳۱$ | ۱۵$ | +۵٬۷۴۲$ → **۷٬۲۷۳$** |

**با اهرم ۱:۲۰۰۰ و compounding، حساب جواب می‌دهد.** حرف تو از نظر ریاضی
درست است.

---

## قدم ۰ — پایتون داری؟

**مک:** ترمینال را باز کن (Spotlight → `Terminal`).
**ویندوز:** `PowerShell` را باز کن.

```bash
python3 --version
```

اگر `Python 3.8` یا بالاتر نشان داد، خوب است.
اگر خطا داد، در ویندوز این را بزن: `python --version`
و در همهٔ دستورهای پایین، `python3` را با `python` عوض کن.

---

## قدم ۱ — پوشه بساز و فایل را بگیر

### مک / لینوکس

```bash
mkdir -p ~/Desktop/gold-test/logs
cd ~/Desktop/gold-test
curl -sSLo stack.py "https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/efb92dd8f06548aedccf42cd8fcb42db7377e30e/research/waves_audit/paper_momentum_stack.py"
ls -l stack.py
```

**باید ببینی:** یک خط با `stack.py` و حجمی حدود ۲۰ کیلوبایت.
اگر نوشت `404` یا فایل صفر بود، بگو — لینک را عوض کن.

### ویندوز (PowerShell)

```powershell
New-Item -ItemType Directory -Force -Path "$HOME\Desktop\gold-test\logs"
Set-Location "$HOME\Desktop\gold-test"
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/efb92dd8f06548aedccf42cd8fcb42db7377e30e/research/waves_audit/paper_momentum_stack.py" -OutFile stack.py
Get-Item stack.py
```

---

## قدم ۲ — چک کن فایل سالم است (بدون هیچ داده‌ای)

```bash
cd ~/Desktop/gold-test
python3 stack.py --self-test
```

**باید ببینی:**

```
self-test: 40000 tick خوانده شد، 0 خط رد شد
self-test: 5 رویداد، موجودی پایانی 348.81
self-test: OK — فایل‌خوان و موتور کار می‌کنند
```

اگر این را دیدی، فایل سالم است و می‌تواند دادهٔ واقعی بخواند.
اگر خطا داد، **اینجا را برگردان** — بقیهٔ دستورها را نزن.

---

## قدم ۳ — تیک‌های خودت را کپی کن

اگر لاگ‌های تیک روی این کامپیوتر هستند:

```bash
cp ~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_*.jsonl ~/Desktop/gold-test/logs/ 2>/dev/null
cp ~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_*.jsonl.gz ~/Desktop/gold-test/logs/ 2>/dev/null
ls -lh ~/Desktop/gold-test/logs/ | head -20
```

اگر آن پوشه را نداری، هر جایی که فایل‌های `s1_ticks_...` هستند را پیدا کن:

```bash
find ~ -name "s1_ticks_*" -type f 2>/dev/null | head -20
```

بعد مسیرشان را در دستور قدم ۴ بگذار.

**اگر هیچ فایلی نداری،** این را بزن و خروجی را برگردان:

```bash
echo "NO TICKS" && ls ~/trade-mcp-live 2>/dev/null; find ~ -name "*.jsonl*" 2>/dev/null | head -5
```

---

## قدم ۴ — اجرا: روش خودت، با لات ثابت ۰.۱

```bash
cd ~/Desktop/gold-test
python3 stack.py --dir ./logs --symbol XAUUSD_i \
    --equity 100 --lot 0.1 --max-legs 10 \
    --json out_core.json
```

**اعداد کلیدی که باید نگاه کنی:**
- `رویداد` — چند بار سیگنال داد
- `بازده` — چند درصد
- `پاها: میانه` — آیا هرم واقعاً ۱۰ پا شد یا ۱-۲ پا
- `VERDICT` — خط آخر

---

## قدم ۵ — همان کار، ولی با compounding (مثل کاری که کردی)

```bash
python3 stack.py --dir ./logs --symbol XAUUSD_i \
    --equity 100 --compound --risk-pct 20 \
    --json out_compound.json
```

این نسخه، حجم را از موجودی می‌سازد — همان چیزی که ۱۰۰ را ۷۰۰۰ کرد.

---

## قدم ۶ — سه حالت دیگر، برای اینکه بفهمیم کدام قسمت کار می‌کند

```bash
# الف) هدف ۱ اسپرد، نگهداری ۳۰ ثانیه (سریع، کوتاه)
python3 stack.py --dir ./logs --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --k 3 --burst-sec 2 --max-hold-sec 30

# ب) آستانهٔ شتاب بالاتر (فقط انفجارهای واقعی)
python3 stack.py --dir ./logs --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --k 8 --burst-sec 2

# ج) مقاومت ۱ ساعت به‌جای ۴ ساعت (نزدیک‌تر به چیزی که گفتی)
python3 stack.py --dir ./logs --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --resistance-hours 1
```

---

## قدم ۷ — چیزی که بیشتر از همه مهم است

```bash
python3 stack.py --dir ./logs --symbol XAUUSD_i --equity 100 --lot 0.1 \
    --resistance-hours 1 --k 3 --burst-sec 2 --max-hold-sec 240 \
    --json out_final.json
cat out_final.json | head -40
```

`out_final.json` را **کامل** برایم بفرست. در آن هر رویداد با زمان، تعداد پا،
قیمت ورود/خروج، و موجودی بعد از آن هست. با آن می‌توانم بگویم:

- کدام رویدادها همان چیزی بودند که تو دیدی
- چه چیزی در شبیه‌سازی من غایب است
- و آیا آن ۷۰۰۰ دلار قابل تکرار است یا یک بار بود

---

## اگر خطا گرفتی، این را بفرست

```bash
cd ~/Desktop/gold-test
python3 stack.py --self-test 2>&1 | tail -20
head -2 logs/*.jsonl 2>/dev/null | head -6
```

---

## چه چیزی این شبیه‌سازی **ندارد** (صادقانه)

۱. **اسپرد واقعی لحظهٔ خبر.** در فایل‌های تیک، اسپرد همان چیزی است که
   ضبط شده — اگر ضبط‌کننده هر تیک را ذخیره کرده، خوب است. ولی اگر اسپرد
   در لحظهٔ خبر به $۲ رفت و در لاگ $۰.۳ ثبت شد، شبیه‌سازی من خوش‌بین است.

۲. **صف و تأخیر اجرا.** در واقعیت، وقتی ۱۰ پا می‌زنی، پاهای آخر با
   اسلیپیج پر می‌شوند. من اسپرد را می‌دهم ولی اسلیپیج را نه.

۳. **رد شدن سفارش.** اگر بروکر در لحظهٔ خبر سفارش را رد کند یا با
   «قیمت نامعتبر» برگرداند، من آن را نمی‌بینم.

۴. **سواپ و کمیسیون.** مدل نشده.

اگر بعد از دیدن نتیجه گفتی «نه، من این‌طور نمی‌زدم»، بگو چه چیزی فرق
داشت — پارامتر را اضافه می‌کنم.

---

## یک راه کوتاه‌تر، اگر تیک نداری

اگر فایل تیک نداری ولی **اکسپورت M1 از MT5** داری
(`File → Open Data Folder → MQL5/Files` یا `History Center → Export`),
آن CSV را بفرست. با M1 می‌توانم روش را روی **هر دقیقه** شبیه‌سازی کنم —
دقیق‌تر از تیک نیست، ولی از هیچ بهتر است.

---

## دستور یک‌خطی، اگر می‌خواهی همه‌چیز را یک‌جا بزنی

```bash
mkdir -p ~/Desktop/gold-test/logs && cd ~/Desktop/gold-test && \
curl -sSLo stack.py "https://raw.githubusercontent.com/enigmafarsco-lang/trade-mcp/efb92dd8f06548aedccf42cd8fcb42db7377e30e/research/waves_audit/paper_momentum_stack.py" && \
python3 stack.py --self-test && \
cp ~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_* ./logs/ 2>/dev/null; \
python3 stack.py --dir ./logs --symbol XAUUSD_i --equity 100 --lot 0.1 --json out.json
```
