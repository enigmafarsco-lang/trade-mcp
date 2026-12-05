#!/usr/bin/env python3
"""تست آفلاین استودیوی موج — با داده‌ی ساختگی، بدون شبکه."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import wave_studio as W  # noqa: E402

F = []


def check(n, c, d=""):
    print(f"  {'✓' if c else '✗'} {n} {'' if c else d}")
    if not c:
        F.append(n)


print("۱) داده‌ی ساختگی ساخته شود")
bars = W.demo_bars(days=5)
check("کندل دارد", len(bars) > 1000, f" {len(bars)}")
check("مرتب است", all(bars[i]["ts"] < bars[i + 1]["ts"] for i in range(len(bars) - 1)))
check("high ≥ low", all(b["h"] >= b["l"] for b in bars))

print("۲) زیگزاگ: روی داده‌ی مصنوعیِ کنترل‌شده موج پیدا کند")
# اسپایک واقعی: ۱۰ دلار در ۳ کندل (~۳ دقیقه)، نه ۱۰ دلار در ۲۰ کندل.
# نسخه‌ی اول تست ۱۰ دلار را در ۲۰ دقیقه پخش می‌کرد؛ با آستانه‌ی ۱ دلار
# زیگزاگ هر دقیقه یک پیوت می‌خورد و آن را یک پا می‌دید. تست را با
# واقعیتِ چیزی که می‌سنجیم هم‌خوان کردم، نه با الگوریتم.
mk = []
px = 2000.0
t = 1764936000.0
for i in range(120):
    px += 0.01 * ((i % 5) - 2)
    mk.append({"ts": t + i * 60, "o": px, "h": px + 0.05, "l": px - 0.05, "c": px, "v": 1.0})
for i in range(3):
    px += 3.4
    mk.append({"ts": t + (120 + i) * 60, "o": px, "h": px + 0.05, "l": px - 0.05, "c": px, "v": 1.0})
for i in range(120):
    px += 0.01 * ((i % 5) - 2)
    mk.append({"ts": t + (123 + i) * 60, "o": px, "h": px + 0.05, "l": px - 0.05, "c": px, "v": 1.0})
r = W.find_waves(mk, mult=4.0, window=60.0, min_move=1.0)
big = [w for w in r["waves"] if abs(w["move"]) > 5]
check("موج بزرگ پیدا شد", len(big) >= 1, f" موج‌ها {len(r['waves'])}")
check("جهتش صعودی", any(w["side"] == "up" for w in big),
      f" {[w['side'] for w in big]}")
check("مدتش چند دقیقه است نه کل روز", big and all(w["dur"] <= 600 for w in big),
      f" {[w['dur'] for w in big]}")

print("۳) روز بی‌موج باید صفر بدهد — نه اینکه روند روز را ببلعد")
quiet = []
px = 2000.0
t = 1764936000.0
for i in range(720):
    px += 0.02 * (1 if i % 2 else -1)
    quiet.append({"ts": t + i * 60, "o": px, "h": px + 0.03, "l": px - 0.03, "c": px, "v": 1.0})
rq = W.find_waves(quiet, mult=4.0, window=60.0, min_move=5.0)
check("روز آرام با کف ۵ دلار: صفر موج", len(rq["waves"]) == 0, f" {len(rq['waves'])}")

print("۴) BUG: معامله‌ای که تا انتهای داده باز می‌ماند نباید خطا بدهد")
# این باگ هر انتخاب بزرگ‌تر از ~۱۰۰۰ کندل را ۵۰۰ می‌کرد
st = W.Studio(mult=4.0, window=60.0, min_move=1.0)
st.bars = bars
try:
    d = st.selection(bars[0]["ts"], bars[-1]["ts"])
    ok = True
    detail = f" کندل {d['bars']} معامله {len(d['trades'])}"
except Exception as e:  # noqa: BLE001
    ok = False
    detail = f" {type(e).__name__}: {e}"
check("انتخاب کل داده بدون خطا", ok, detail)
check("همه معامله‌ها exit_ts دارند", ok and all(
    isinstance(t["exit_ts"], (int, float)) for t in d["trades"]))
check("exit_ts داخل بازه است", ok and all(
    bars[0]["ts"] <= t["exit_ts"] <= bars[-1]["ts"] for t in d["trades"]))

print("۵) انتخاب فقط داده‌ی همان بازه را بدهد")
mid = bars[len(bars) // 2]
a, b = mid["ts"], mid["ts"] + 1800
d2 = st.selection(a, b)
check("همه کندل‌ها داخل بازه", all(
    a <= float(ln.split(",")[0]) <= b for ln in d2["csv"].split("\n")[1:] if ln))
check("تعداد ردیف = کندل", len([ln for ln in d2["csv"].split("\n")[1:] if ln]) == d2["bars"],
      f" {len([ln for ln in d2['csv'].split(chr(10))[1:] if ln])} vs {d2['bars']}")
check("سرآمد CSV درست", d2["csv"].startswith("ts,iso,open,high,low,close,volume"))
check("همه موج‌ها داخل بازه", all(
    a <= w["start_ts"] and w["end_ts"] <= b for w in d2["waves"]))

print("۶) بازه‌ی خالی خطا ندهد")
d3 = st.selection(bars[0]["ts"] - 10000, bars[0]["ts"] - 5000)
check("صفر کندل", d3["bars"] == 0)
check("CSV فقط سرآمد", d3["csv"].count("\n") == 0)

print("۷) قابل تکرار باشد (کش همان جواب را بدهد)")
w1 = st.waves()
w2 = st.waves()
check("همان تعداد موج", len(w1["waves"]) == len(w2["waves"]))
t1 = st.trades()
t2 = st.trades()
check("همان تعداد معامله", len(t1) == len(t2))
check("همان خالص", sum(x["pnl"] for x in t1) == sum(x["pnl"] for x in t2))

print("۸) meta و bounds")
m = st.meta()
check("bars درست", m["bars"] == len(bars))
check("from/to درست", m["from"] == bars[0]["ts"] and m["to"] == bars[-1]["ts"])
check("نسخه دارد", bool(m["version"]))

print("۹) CSV متاتریدر خوانده شود (با سرآمد و با تاریخ/ساعت جدا)")
import tempfile
csv_text = ("<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\n"
            "2026.12.03\t08:00:00\t3650.10\t3650.90\t3649.80\t3650.55\t120\n"
            "2026.12.03\t08:01:00\t3650.55\t3651.20\t3650.40\t3651.00\t98\n"
            "2026.12.03\t08:02:00\t3651.00\t3651.10\t3649.00\t3649.60\t150\n")
with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as fh:
    fh.write(csv_text)
    tmp = fh.name
got, note = W.load_csv(Path(tmp))
check("۳ کندل خوانده شد", len(got) == 3, f" {len(got)} — {note}")
if len(got) == 3:
    check("open درست", abs(got[0]["o"] - 3650.10) < 1e-6, f" {got[0]['o']}")
    check("close درست", abs(got[2]["c"] - 3649.60) < 1e-6, f" {got[2]['c']}")
    check("high/low جابه‌جا نشده", got[0]["h"] >= got[0]["l"] and got[0]["h"] == 3650.90)
    import datetime as _dt
    iso = _dt.datetime.fromtimestamp(got[0]["ts"], _dt.timezone.utc)
    check("زمان درست و UTC", iso.strftime("%Y-%m-%d %H:%M") == "2026-12-03 08:00",
          f" {iso}")
Path(tmp).unlink()

print("۱۰) تیک → کندل")
ticks = [{"ts": 1764936000.0 + i * 0.5, "bid": 2000.0 + i * 0.01,
          "ask": 2000.3 + i * 0.01} for i in range(600)]
tb = W.ticks_to_bars(ticks, 60)
# ۶۰۰ تیک با فاصله‌ی ۰.۵ ثانیه = ۳۰۰ ثانیه = ۵ کندل یک‌دقیقه‌ای.
# نسخه‌ی اول تست ۱۰ می‌خواست — انتظار غلط بود، کد درست.
check("۵ کندل یک‌دقیقه‌ای", len(tb) == 5, f" {len(tb)}")
check("حجم جمع می‌شود", sum(b["v"] for b in tb) == 600)
check("close آخرین تیک است", abs(tb[-1]["c"] - (2000.0 + 599 * 0.01 + 0.15)) < 1e-6)

print("۱۱) JSONL تیک خوانده شود")
jl = "\n".join(
    '{"time_ms":"2026-12-04T07:00:%02d.000","bid":2000.0,"ask":2000.3}' % i
    for i in range(5))
with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as fh:
    fh.write(jl)
    tmp2 = fh.name
jt = W.load_jsonl_ticks(Path(tmp2))
check("۵ تیک", len(jt) == 5, f" {len(jt)}")
check("زمان‌ها صعودی", all(jt[i]["ts"] <= jt[i + 1]["ts"] for i in range(4)))
Path(tmp2).unlink()

print("۱۲) main قابل import")
check("main موجود", hasattr(W, "main"))

print()
if F:
    print(f"✗ {len(F)} شکست: {', '.join(F)}")
    sys.exit(1)
print("✓ همه پاس")
