# مسیر درست شد — حالا راننده‌ها را از نو بالا بیاور

`True` گرفتی. یعنی **هر پروسه‌ی پایتونی که الآن از نو شروع شود** کد درست را می‌خواند.

## ۱) نکته‌ای که ممکن است از دست برود

راننده‌ای که در ترمینال بالاست، کد را **در حافظه** دارد. عوض‌کردن فایل روی دیسک
آن پروسه را تغییر نمی‌دهد. تا آن راننده بسته و باز نشود، هر معامله‌ای که ببندد
ردیفش `peak_favorable` ندارد.

پس دو کار:

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/3bfa24e7993a39a7fe67e57d41e3d16d9b78eec1" \
  | tar -xz --strip-components=1 --wildcards '*/scripts/restart_live_drivers.sh'

bash scripts/restart_live_drivers.sh           # فقط گزارش
bash scripts/restart_live_drivers.sh --stop    # بستن راننده‌ها
```

**بدون `--stop` هیچ پروسه‌ای بسته نمی‌شود** — می‌توانی اول فقط نگاه کنی.

## ۲) بعد در دو ترمینال جدا

```bash
cd ~/trade-mcp-live
.venv/bin/python scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback --record
```

```bash
cd ~/trade-mcp-live
.venv/bin/python scripts/daytrade_gold_demo_live.py --risk-mult 1 --model v5_m5_pullback --record --execute-demo
```

## ۳) اولین تایید واقعی (~۱۶ دقیقه)

```bash
tail -1 ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl | grep -c peak_favorable
```

`1` = از این لحظه داده‌ی واقعی داری.

## ۴) بعد ۲ روز

| ردیف استاپ | زمان |
|---|---|
| ۵۰ | ~۱.۱ روز |
| ۱۰۰ | ~۲.۱ روز |
| ۲۰۰ | ~۴.۳ روز |

## ۵) چه سوالی جواب می‌گیرد

با `peak_favorable` و `stop_at_entry`، هر استاپ یکی از این سه است:

| حالت | معنی | اقدام |
|---|---|---|
| `peak` ≈ ۰ | قیمت هیچ‌وقت جلو نرفت | **ورود بد** ⇒ فیلتر ورود |
| `peak` بزرگ ولی برگشت | سود بود و دادیم رفت | **خروج بد** ⇒ trailing / BE |
| `peak` متوسط، استاپ خورد | نوسان معمولی | شاید حد ضرر یا اندازه |

**تا امروز این سوال جواب نداشت، چون `peak` ذخیره نمی‌شد. ۰٪ پوشش.** از این به بعد دارد.

## ۶) وضعیت عددی (بدون تغییر)

| | |
|---|---|
| کاغذی | **۸۳۹.۲۳−** / ۷۱۸ معامله |
| استاپ | ۳۷۳ معامله، برد **۰.۸٪** |
| رد شد | استاپ پهن‌تر (+۷.۰۸) · پر شدن (+۸۸.۲۹) · حذف موتور (+۴۸۴.۵۴) |
