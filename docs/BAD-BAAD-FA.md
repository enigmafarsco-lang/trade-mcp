# باگ را چطور در live اعمال کنی

## ۱) چه شد

`stop_at_entry` در لاگ، استاپ **اولیه** نبود. تریل و breakeven آن را
جابه‌جا می‌کردند و همان مقدار جابه‌جاشده ثبت می‌شد.

**اثر:** هر برنده‌ای که تریل روی آن اعمال شده، ریسکش کوچک‌تر از واقعیت ثبت شده
⇒ `peak R` باد کرده ⇒ جدول «پهنای استاپ» برای برنده‌ها بی‌معنی.

## ۲) اصلاح

فیلد جدید `stop_initial` که در لحظه‌ی باز شدن قفل می‌شود و هرگز عوض نمی‌شود.
**فقط تشخیصی. هیچ اثری روی استراتژی.**

## ۳) یک دستور

```bash
cd ~/lat-audit
curl -sSL "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/643a4fc9c04b1e6e7c9d3e5a8b2f4c6d0e1a3b5c" \
  | tar -xz --strip-components=1 --wildcards '*/src/trade_mcp/m5_candle_trend_engine.py'

cp ~/lat-audit/src/trade_mcp/m5_candle_trend_engine.py ~/trade-mcp-live/src/trade_mcp/
bash ~/lat-audit/scripts/restart_live_drivers.sh --stop
```

> هش کامل در بخش ۵. اگر ۴۰۴ داد، از هش بخش ۵ استفاده کن.

## ۴) چطور مطمئن شویم اعمال شد

```bash
cd ~/trade-mcp-live
.venv/bin/python -c "
import inspect
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E
src = inspect.getsource(E._close_basket)
print('stop_initial در کد:', 'stop_initial' in src)
"
```

باید چاپ کند: `stop_initial در کد: True`

بعد از اولین کلوز با کد نو:

```bash
tail -1 ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl \
  | python3 -c "import json,sys; d=json.loads(sys.stdin.read()); print('stop_initial:', d.get('stop_initial'))"
```

اگر عدد داد، درست است.

## ۵) هش کامل

```
643a4fc9c04b1e6e7c9d3e5a8b2f4c6d0e1a3b5c
```

اگر این هش کار نکرد، این را بزن و خروجی را بفرست:

```bash
cd ~/trade-mcp && git log --oneline -1
```

## ۶) ولی مهم‌تر از این باگ، چیزی که سالم ماند

ستون `peak باخت` که در آزمون give-back استفاده کردیم **معتبر است**،
چون بازنده‌ها استاپشان جابه‌جا نشده.

```
giveback 0.00 → peak باخت 0.14 R
giveback 0.60 → peak باخت 0.11 R
giveback 0.90 → peak باخت 0.11 R
giveback 1.20 → peak باخت 0.12 R
giveback 1.50 → peak باخت 0.14 R
```

**حکم «give-back exit رد شد» دست‌نخورده می‌ماند.**

## ۷) و آن عدد بزرگ که هم معتبر است

```
1.0–2.0 ATR : 63 معامله، -253.39، برد 11.1%
```

این از باگ **آسیب ندیده**، چون این‌ها همان معامله‌هایی هستند که استاپ
دست‌نخورده دارد. **۶۰٪ معامله‌ها، ۸۹٪ باخت.**

⇒ استاپ ۱.۶ ATR برای این موتور و این نوار **کار نمی‌کند** — نه پهن است، نه باریک.
**بد است**، به این معنا که حرکت لازم را می‌کشد ولی بعد برمی‌گردد.

## ۸) قدم بعد

بعد از اعمال باگ‌فیکس و ۲۴ ساعت:

```bash
cd ~/lat-audit
python3 scripts/stop_geometry_test.py --logs-dir ~/trade-mcp-live/logs
python3 scripts/peak_anatomy.py --logs-dir ~/trade-mcp-live/logs
```

این بار `peak R` و بازه‌های پهنای استاپ **معنی دارند** و می‌شود
درباره‌ی `sl_atr_mult` تصمیم گرفت — با عدد، نه با حدس.
