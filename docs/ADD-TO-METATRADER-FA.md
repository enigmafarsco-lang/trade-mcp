# چه چیزی به متاتریدر اضافه کنم تا خروجی بدهد

پاسخ کوتاه: **یک فایل.** `mt5-connector/TradeMCPFile.mq5` را در متاتریدر کامپایل کن و روی یک چارت بینداز. نه سوکت لازم دارد، نه WebRequest، نه خطای 4014.

این همان چیزی است که در شاخه‌های `arena/c731f5dd` و `arena/f81b6b27` نوشته شده بود و اینجا آورده شده — از صفر نساخته‌ام.

---

## گام ۱ — فایل را پیدا کن (۱ دقیقه)

در همین ریپو، مسیر:

```
mt5-connector/TradeMCPFile.mq5
```

---

## گام ۲ — در متاتریدر کپی و کامپایل کن (۳ دقیقه)

1. در متاتریدر: `Ctrl+Shift+D` → پنجرهٔ **Data Folder** باز می‌شود.
2. برو به `MQL5\Experts\` و `TradeMCPFile.mq5` را همان‌جا کپی کن.
3. در متاتریدر `F4` بزن (MetaEditor باز می‌شود).
4. از پنل Navigator فایل `Experts\TradeMCPFile.mq5` را باز کن.
5. `F7` بزن (Compile). باید بنویسد `0 errors, 0 warnings`.
6. در متاتریدر به تب **Navigator → Expert Advisors** برگرد و `TradeMCPFile` را روی **هر چارت** (طلا یا هر نماد) بکش.
7. در پنجرهٔ باز شده، **Allow Algo Trading** را تیک بزن → OK.
8. دکمهٔ **Algo Trading** بالای متاتریدر باید **سبز** باشد.

همین. هیچ تنظیم سوکتی، هیچ `common.ini`، هیچ پورت.

### چطور مطمئن شوم EA کار می‌کند؟

در Data Folder برو به:

```
MQL5\Files\trade-mcp\status.json
```

اگر فایل هست و هر ۱ ثانیه به‌روز می‌شود، EA زنده است. داخلش `"alive":true` و `"trade_allowed":true` باید باشد.

اگر نبود، در متاتریدر تب **Experts** (پایین، کنار Journal) را ببین — پیام `[trade-mcp] 1.00 started` باید آنجا باشد.

---

## گام ۳ — به پایتون بگو از این مسیر بخواند (۱ دقیقه)

```bash
cd ~/trade-mcp
pip install -e .
export TRADE_MCP_BACKEND=file
export TRADE_MCP_FILES_DIR="/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/MQL5/Files"
```

مسیر بالا از خروجی `ls` خودت است.

> نام متغیرها با پیشوند `TRADE_MCP_` است. `BACKEND=file` به‌تنهایی هیچ کاری نمی‌کند — این را اول اشتباه نوشته بودم و در `config.py` هم `file` بی‌صدا به `bridge` تبدیل می‌شد. هر دو درست شد.

> نکته: Wine prefix تو زیر `~/.wine` نیست، روی درایو `/media/joshua/Linux/Trade/MT5/prefix` است.
> `discover_files_dirs()` هم `/media` را می‌گردد، ولی صریح دادن مطمئن‌تر است.

تست اتصال:

```bash
trade-mcp doctor
```

باید `ea_connected: true` و `transport: file` ببینی.

---

## گام ۴ — خروجی بگیر (دستور اصلی)

### الف) همهٔ معاملات بسته‌شده → CSV

```bash
trade-mcp export --out ~/lat-audit/trades --days 365
```

می‌سازد:

- `deals.csv` — هر Deal یک ردیف (خام)
- `trades.csv` — هر **پوزیشن** یک ردیف (ورود + خروج به هم چسبیده، سود واقعی)

سپس:

```bash
python3 scripts/trade_audit.py --csv ~/lat-audit/trades/trades.csv
```

### ب) با اندازه‌گیری MFE/MAE (گیت ۵ — حد ضرر)

```bash
trade-mcp export --out ~/lat-audit/trades --days 365 --ticks
```

این بار برای هر معامله، از تیک‌های همان بازه زمانی حساب می‌کند:

- `mfe_points` — بیشترین حرکت **به نفع** تو (پتانسیلی که گرفتی یا از دست دادی)
- `mae_points` — بیشترین حرکت **به ضرر** تو (منفی = چقدر رفته بود زیر آب)

**این همان عددی است که تا حالا نداشتیم.** با آن می‌شود جواب داد «حد ضرر اثر دارد یا نه» — نه با حدس.

> ⚠️ کند است. هر معامله یک درخواست تیک می‌خواهد. اگر ۵۰۰ معامله داری، چند دقیقه طول می‌کشد. و اگر بازه‌ای تیک نداشته باشد (چارت آن نماد را باز نکرده باشی و متاتریدر دانلود نکرده باشد) آن خانه **خالی** می‌ماند — عدد صفر نمی‌گذارم چون «اندازه‌گیری‌نشده» با «صفر» فرق دارد.

### ج) کل تاریخچه تیک یک نماد (برای موج/اسپرد)

```bash
trade-mcp ticks --symbol XAUUSD_i --from 2026-11-01 --to 2026-11-10 \
                --out ~/lat-audit/ticks
```

می‌سازد `s1_ticks_XAUUSD_i_20261101.jsonl` با هر تیک دوطرفه. برای ۹ روز، این چیزی است که لازم بود.

> اگر برای بازه‌ای تیک خالی برگشت: در متاتریدر یک چارت از آن نماد باز کن و با Page Up به عقب برو تا دانلود کند، بعد دوباره اجرا کن.

---

## یک بلوک کامل کپی‌پیست

```bash
cd ~/trade-mcp
pip install -e .
export TRADE_MCP_BACKEND=file
trade-mcp doctor
trade-mcp export --out ~/lat-audit/trades --days 365 --ticks
python3 scripts/trade_audit.py --csv ~/lat-audit/trades/trades.csv
trade-mcp ticks --symbol XAUUSD_i --from 2026-11-01 --to 2026-11-10 --out ~/lat-audit/ticks
```

قبل از اجرا: گام ۲ (کامپایل EA) باید انجام شده باشد.

---

## چه چیزهایی داخل EA هست (خروجی‌ها)

| دستور | چه می‌دهد |
|---|---|
| `ping` | زنده‌بودن |
| `terminal_info` | نسخه، build، مسیر داده |
| `account_info` | بالانس، اکوییتی، لوریج |
| `symbols_list` | همهٔ نمادها |
| `symbol_info` | اسپرد، digits، contract size |
| `rates` | کندل‌ها (M1 تا MN) |
| `tick` | تیک لحظه‌ای (فقط همین لحظه) |
| **`ticks_history`** | **تیک‌های یک بازه — این را اضافه کردم** |
| `positions` | پوزیشن‌های باز |
| `orders` | سفارش‌های در انتظار |
| `history_deals` | معاملات بسته‌شده |
| `calc_order` | محاسبهٔ مارجین/کمیسیون قبل از ورود |
| `trade_open/modify/close` | اجرای معامله (پیش‌فرض روشن؛ اگر نمی‌خواهی، `InpAllowTrading=false`) |

---

## تفاوت با نسخهٔ سوکتی

`mt5-connector/TradeMCPConnector.mq5` همان کار را با سوکت می‌کند. اگر آن روی سیستم تو خطای `4014` می‌دهد (یعنی MT5 اجازهٔ اتصال سوکت به `127.0.0.1` را نمی‌دهد و لیست سفیدش رمزنگاری‌شده است)، **همان را رها کن و از `TradeMCPFile.mq5` استفاده کن**. این نسخه از فایل استفاده می‌کند و MT5 همیشه اجازهٔ خواندن/نوشتن در `MQL5\Files` خودش را می‌دهد — تحت واین هم مثل ویندوز.

هر دو یک پروتکل JSON دارند، پس بقیهٔ کد پایتون فرقی نمی‌کند.

---

## اگر گیر کردی

| نشانه | علت | راه‌حل |
|---|---|---|
| `no status.json yet` | EA روی چارت نیست | گام ۲ را دوباره انجام بده |
| `status.json` هست ولی کهنه | Algo Trading خاموش | دکمهٔ سبز بالای متاتریدر |
| `0 errors` ولی EA نمی‌آید | فایل در `Experts` نیست | Data Folder را چک کن |
| `ticks_history` خالی | تیک دانلود نشده | چارت نماد را باز کن و عقب برو |
| `truncated: true` | سقف تیک | `--limit` را بالا ببر یا `--chunk` را کم کن |
