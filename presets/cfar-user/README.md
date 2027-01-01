# ستینگ‌های واقعی کاربر (CFAR) — دانلود، بارگذاری، اجرا

این پوشه ستینگ‌هایی است که کاربر با عکس استودیو فرستاد (تب «معاملات CFAR»):

| فایل | چیست |
|---|---|
| `vc-jooon4-userday-sep18_nov06.json` | عین فایل آپلودشدهٔ کاربر (`vc-jooon4`) — MA850/5000، جمع گرادیان 1300 (acc)، گیت MA4‏250، CFAR1 ‏8000/5/1.4، CFAR2 ‏100/0/10، لات 0.1 |
| `settings-cfar-vcjooon4-only.json` | همان ستینگ، ولی فقط تب CFAR روشن (بقیهٔ استریم‌ها خاموش) — برای بارگذاری در اپ |
| `vc-jooon35.json` | عین آپلود دوم کاربر — MA700/5000، گیت MA4‏1500، هم‌جهت روشن |
| `settings-cfar-vcjooon35-only.json` | همان، فقط تب CFAR روشن |
| `jooon-cross.json` | عین آپلود `jooon` — تب کراس MA850/3500 (تب CFAR ندارد) |
| `settings-cross-jooon850-3500-only.json` | همان، فقط تب کراس روشن |

روزهای مرجع عکس‌ها (تیک خام Alpari روی لپ‌تاپ کاربر):
- **2026-09-18**: ‏۴ معامله، ۳ برد/۱ باخت، خالص +$459.20، **PF 34.52** (با خانوادهٔ vc-jooon4)
- **2026-11-06**: ‏۴ معامله، ۴/۰، خالص +$763.90، **PF بی‌نهایت**
- 2026-12-01: ‏۵ معامله، ۵/۰، خالص +$341.80، PF بی‌نهایت

## اجرا در اپ

```bash
# اگر پوشهٔ trade-mcp از قبل هست، داخل همان clone نکن (خطای already exists)؛
# کنارش یک پوشهٔ تازه بگیر:
cd ~
git clone -b arena/fa14e785-trade-mcp https://github.com/enigmafarsco-lang/trade-mcp.git trade-mcp-work
cd trade-mcp-work
ls scripts/candle_replay_studio.py
python3 scripts/candle_replay_studio.py --host 127.0.0.1 --port 8765
# مرورگر: http://127.0.0.1:8765  ← تب «توضیحات» ← «بارگذاری ستینگ» ←
# presets/cfar-user/settings-cfar-vcjooon4-only.json ← تب «معاملات CFAR» ← «معامله»
```

## بازپخش خط‌فرمانی روی فایل روز (بدون اپ، معامله‌به‌معامله)

```bash
python3 scripts/shape_user_cfar.py \
  --settings presets/cfar-user/vc-jooon4-userday-sep18_nov06.json \
  --ticks /path/to/2026-09-18.tick.jsonl.gz

python3 scripts/shape_user_cfar.py \
  --settings presets/cfar-user/settings-cfar-vcjooon4-only.json \
  --warmup /path/to/2026-09-17.tick.jsonl.gz \
  --ticks /path/to/2026-09-18.tick.jsonl.gz \
  --out-json /tmp/user_cfar_2026-09-18.json
```

نکتهٔ گرم‌کردن: MA کند ۵۰۰۰ تیک است؛ اگر در اپ فقط فایل همان روز را بارگذاری
می‌کنی، گرم‌شدن داخل همان روز انجام می‌شود. اگر در عکسِ استودیو چند روز با هم
بارگذاری شده بود، `--warmup` (یا بارگذاری چندروزه در اپ) همان اثر را دارد.

توضیح کامل همهٔ روش‌ها، از جمله این‌که در موتور فعلی CFAR1/CFAR2 نمایشی‌اند و
مکانیک تب CFAR همان کراس+گیت‌های جمع گرادیان است:
[`../../docs/METHODS-CATALOG-FA.md`](../../docs/METHODS-CATALOG-FA.md)
