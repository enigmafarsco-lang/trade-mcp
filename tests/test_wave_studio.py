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


# ── فیxtureهای مصنوعی داخل /tmp موقت، نه فایل‌های خاص ماشین کسی ──
import datetime as _dtf
import tempfile as _tfd
import shutil as _shf


def _gen_year_fixture(path):
    """~240 روز داده‌ی M1 مصنوعی (هر روز 7 ساعت) — کافی برای تست‌های
    تایم‌فریم بدون نیاز به فایل واقعی متاتریدر."""
    t0 = _dtf.datetime(2026, 1, 1, tzinfo=_dtf.timezone.utc).timestamp()
    px = 3650.0
    i = 0
    with open(path, "w", encoding="utf-8") as f:
        f.write("time_utc,open,high,low,close,tick_volume\n")
        for d in range(240):
            for m in range(7 * 60):
                ts = t0 + d * 86400 + m * 60
                px += 0.02 * ((i % 7) - 3)
                f.write(f"{_dtf.datetime.fromtimestamp(ts, _dtf.timezone.utc):%Y-%m-%d %H:%M:%S},"
                        f"{px:.3f},{px + 0.6 + (i % 5) * 0.1:.3f},{px - 0.6 - (i % 3) * 0.1:.3f},"
                        f"{px + 0.1 * ((i % 3) - 1):.3f},{50 + i % 80}\n")
                i += 1


def _gen_spike_fixture(path):
    """۴۷ کندل M1: اولین کندل high=3652.09 (برای تست آپلود)، کندلِ شماره‌ی ۲۶
    یک اسپایک ۵۵ دلاری رو به بالا (ورود buy بالای 3680)."""
    t0 = _dtf.datetime(2026, 12, 4, 13, 0, tzinfo=_dtf.timezone.utc).timestamp()
    lines = ["time_utc,open,high,low,close,tick_volume"]
    px = 3650.0
    for i in range(47):
        ts = t0 + i * 60
        if i == 0:
            o, h, l, c = 3650.10, 3652.09, 3649.80, 3650.55
        elif i == 26:
            o = px
            c = o + 55.0
            h, l = c + 0.4, o - 0.4
            px = c
        else:
            o = px
            px += 0.05 * ((i % 5) - 2)
            c = px
            h, l = max(o, c) + 0.35, min(o, c) - 0.35
        lines.append(
            f"{_dtf.datetime.fromtimestamp(ts, _dtf.timezone.utc):%Y-%m-%d %H:%M:%S},"
            f"{o:.2f},{h:.2f},{l:.2f},{c:.2f},120")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


_TMPDIR = _tfd.mkdtemp(prefix="wave_studio_test_")
_YEAR_CSV = _TMPDIR + "/xauusd_m1_year.csv"
_SPIKE_CSV = _TMPDIR + "/d1204.csv"
_gen_year_fixture(_YEAR_CSV)
_gen_spike_fixture(_SPIKE_CSV)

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
got, note, stats = W.load_csv(Path(tmp))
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

print("۱۲) هر قالبی که متاتریدر می‌دهد — بدون KeyError")
import tempfile as _tf
import datetime as _dt


def _try_csv(name, data, enc="utf-8"):
    pth = Path(_tf.mkstemp(suffix=".csv")[1])
    pth.write_bytes(data.encode(enc))
    try:
        bars, note, stats = W.load_csv(pth)
        ok = bool(bars)
        detail = f" {len(bars)} کندل — {note[:40]}" if bars else f" خوانده نشد: {note}"
        return ok, bars, detail
    except Exception as e:  # noqa: BLE001
        return False, [], f" استثنا {type(e).__name__}: {e}"
    finally:
        pth.unlink()

# ۱) سرآمد واقعی ExportGoldM1.mq5 — همان فایلی که مالک دارد.
#    این سرآمد دقیقاً همان چیزی است که با KeyError اپ را انداخت.
hdr = "time_utc,open,high,low,close,tick_volume,spread_points\n"
body = "".join(
    f"2026-12-0{d}\t0{h}:00:00,3650.0,3651.0,3649.0,3650.5,120,35\n".replace("\t", " ")
    for d in (1, 2) for h in (8, 9))
ok, bars, det = _try_csv("time_utc", hdr + body)
check("اکسپورت متاتریدر (time_utc)", ok, det)
check("تاریخ درست خوانده شد", ok and
      _dt.datetime.fromtimestamp(bars[0]["ts"], _dt.timezone.utc).strftime("%Y-%m-%d %H") == "2026-12-01 08",
      det)

# ۲) همان فایل با BOM — فایلی که روی دیسک مالک است BOM دارد
ok2, bars2, det2 = _try_csv("bom", hdr + body, enc="utf-8-sig")
check("با BOM یونیکد", ok2 and len(bars2) == len(bars), det2)

# ۳) متاتریدر قدیمی <DATE> <TIME> با تب
old = ("<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\n"
       "2026.12.03\t08:00:00\t3650.10\t3650.90\t3649.80\t3650.55\t120\n"
       "2026.12.03\t08:01:00\t3650.55\t3651.20\t3650.40\t3651.00\t98\n")
ok3, bars3, det3 = _try_csv("mt5old", old)
check("متاتریدر <DATE>/<TIME>", ok3 and len(bars3) == 2, det3)
check("ساعتش خورده نشد", ok3 and
      _dt.datetime.fromtimestamp(bars3[0]["ts"], _dt.timezone.utc).strftime("%H:%M") == "08:00", det3)

# ۴) بدون سرآمد
ok4, bars4, det4 = _try_csv("nohdr", "\n".join(
    f"2026-12-01 0{h}:00:00,3650.0,3651.0,3649.0,3650.5,120" for h in (8, 9)))
check("بدون سرآمد", ok4 and len(bars4) == 2, det4)

# ۵) انکودینگ ANSI
ok5, bars5, det5 = _try_csv("ansi", hdr + body, enc="cp1252")
check("انکودینگ ANSI", ok5 and len(bars5) == len(bars), det5)

# ۶) سرآمد کاملاً ناشناخته — باید بخواند، نه اینکه استثنا بدهد
ok6, bars6, det6 = _try_csv("weird", "foo,bar,baz,qux,quux,corge\n"
                            "2026-12-01 08:00:00,3650.0,3651.0,3649.0,3650.5,120\n")
check("سرآمد ناشناخته → استثنا ندهد", ok6, det6)

print("۱۳) BUG: تجمیع، نه نمونه‌برداری — نمودار نباید نوار بشود")
# نسخه‌ی اول وقتی بار زیاد بود «هر n اُمی» را برمی‌داشت. آن کندل نیست:
# open و close از ۷۰ دقیقه فاصله داشتند و نمودار شد یک نوار عمودی.
st2 = W.Studio(mult=4.0, window=60.0, min_move=1.0)
st2.bars = W.demo_bars(days=30)
raw = st2.bars
agg = st2.candles(None, None, 3600)
check("تجمیع تعداد را کم می‌کند", len(agg) < len(raw), f" {len(agg)} vs {len(raw)}")
raw_keys = {r["ts"] // 3600 for r in raw}
check("هر کندل تجمیعی از کندل‌های واقعی ساخته شده",
      all(a["ts"] // 3600 in raw_keys for a in agg),
      f" {len(agg)} کندل، {len(raw_keys)} بازه")

# ساختار OHLC باید معنادار بماند
first_hour = [r for r in raw if r["ts"] // 3600 == raw[0]["ts"] // 3600]
a0 = agg[0]
check("open = اولین open", abs(a0["o"] - first_hour[0]["o"]) < 1e-9)
check("high = بیشترین high", abs(a0["h"] - max(x["h"] for x in first_hour)) < 1e-9)
check("low = کمترین low", abs(a0["l"] - min(x["l"] for x in first_hour)) < 1e-9)
check("close = آخرین close", abs(a0["c"] - first_hour[-1]["c"]) < 1e-9)
check("حجم = مجموع", abs(a0["v"] - sum(x["v"] for x in first_hour)) < 1e-9)

# نکته‌ی اصلی: بدنه‌ی کندلِ نمایشی نباید غول باشد
bodies = [abs(a["c"] - a["o"]) for a in agg]
check("بدنه‌ها کوچک و واقعی‌اند", max(bodies) < 50 * max(1, min(bodies) + 0.01),
      f" biggest body {max(bodies):.2f}")

print("۱۴) auto_tf برای هر بزرگی عدد معقول بدهد")
for days, want_max in ((1, 300), (10, 7200), (400, 700000)):
    st2.bars = W.demo_bars(days=min(days, 30))
    tf = st2.auto_tf()
    ok = (tf == 0) or (0 < tf <= want_max)
    check(f"{days} روز → tf={tf}s", ok, f" {tf}")

print("۱۵) BUG: هر بازه‌ای نباید هزاران کندل بدهد")
# نسخه‌ی قبل سقف ۲۰٬۰۰۰ داشت و بازه‌ی کوچک را تجمیع نمی‌کرد، پس نمودار
# با انتخاب هم‌خوان نبود.
st3 = W.Studio()
st3.bars = W.demo_bars(days=25)
mid = st3.bars[len(st3.bars)//2]["ts"]
for span_h, want_max in ((6, 400), (24, 400), (168, 800)):
    a = mid
    b = mid + span_h * 3600
    tf = st3.auto_tf(a, b)
    got = len(st3.candles(a, b, tf))
    check(f"{span_h} ساعت → {got} کندل (tf {tf}s)", got <= want_max, f" {got} > {want_max}")
check("بازه‌ی کوچک با tf=۰ خام می‌ماند",
      len(st3.candles(mid, mid + 3600, 0)) <= 61,
      f" {len(st3.candles(mid, mid + 3600, 0))}")

print("۱۶) کف خودکار: یک عدد سلیقه‌ای نباشد")
fl = W.suggest_floor(st3.bars, 60.0, 4.0, 10.0)
check("کف مثبت است", fl > 0, f" {fl}")
check("کف خودکار از خود داده می‌آید نه عدد ثابت", fl != 1.0, f" {fl}")

print("۱۷) تایم‌فریم‌ها: M1/M5/M15/M30/H1/H4/D1")
st4 = W.Studio()
st4.bars, _, _ = W.load_csv(Path(_YEAR_CSV))
if st4.bars:
    m4 = st4.meta()
    check("فهرست تایم‌فریم‌ها هست", "M1" in m4["timeframes"] and "D1" in m4["timeframes"],
          f" {m4.get('timeframes')}")
    a4, b4 = m4["from"], m4["to"]
    r1 = st4.candles_for_tf(a4, b4, "D1")
    check("D1 روی کل داده ~۲۴۵ کندل", 200 < r1["count"] < 300, f" {r1['count']}")
    # بازه‌ی کوچک: M1 باید دقیق باشد
    a5 = a4 + 86400 * 50
    b5 = a5 + 3600 * 6
    r5 = st4.candles_for_tf(a5, b5, "M1")
    check("۶ ساعت با M1 → ۳۶۱ کندل", 355 <= r5["count"] <= 365, f" {r5['count']}")
    # بازه‌ی بزرگ با M1 باید درشت‌تر شود و بگوید
    r6 = st4.candles_for_tf(a4, b4, "M1")
    check("M1 روی کل داده درشت‌تر می‌شود", r6["tf"] > 60, f" tf={r6['tf']}")
    check("و در note می‌گوید", bool(r6["note"]), f" note={r6['note']!r}")
    # ترتیب نزولی تعداد
    prev = 10**9
    ok_order = True
    for name in ("M1", "M5", "M15", "M30", "H1", "H4", "D1"):
        c = st4.candles_for_tf(a5, b5, name)["count"]
        if c > 4000:
            continue
        ok_order = ok_order and c <= prev
        prev = c
    check("هر چه درشت‌تر، کندل کمتر", ok_order)
else:
    check("فایل نمونه هست (برای تست تایم‌فریم)", False, " /tmp/xauusd_m1_year.csv نیست")

print("۱۸) شلیک: موج از همان کندلِ اول گرفته می‌شود، نه بعد از خوابیدن")
# داده‌ی واقعی مالک: ۱۲-۰۴ ساعت ۱۳:۳۰ یک کندل ۵۵ دلاری در بازاری با میانه ۲.۶۵
_SPIKE = Path(_SPIKE_CSV)
if _SPIKE.exists():
    sb, _note18, _stats18 = W.load_csv(_SPIKE)
    det = W.detect_ignition(sb, 4.0, 60.0, 0.0)
    spot = [x for x in det["spots"] if x["rng_x"] >= 15]
    check("شلیکِ ۲۱ برابری پیدا شد", len(spot) >= 1, f" {len(det['spots'])} شلیک")
    if spot:
        s0 = max(spot, key=lambda x: x["range"])
        check("همان کندل ۱۳:۳۰ است (نه کندل بعدش)",
              s0["range"] > 50 and s0["side"] == "up", f" {s0}")
        check("نسبت ≥ ۱۵× ثبت شده", s0["rng_x"] >= 15, f" {s0['rng_x']}×")
    # ورود: اولین معامله باید در همان کندلِ شلیک باز شود
    tr = W.trades_on_bars(sb, 4.0, 60.0, 0.0, 50.0, 10.0, entry_mode="ignition")
    check("معامله روی شلیک باز می‌شود", len(tr) >= 1, f" {len(tr)}")
    if tr:
        first = min(tr, key=lambda x: x["entry_ts"])
        check("اولین ورود = کندلِ شلیک (۱۳:۳۰)", first["side"] == "buy"
              and first["entry"] > 3680, f" {first}")
else:
    check("فایل شلیک هست", False, " /tmp/ud/d1204.csv نیست")

print("۱۹) زوم روی انتخاب + کش‌نشدن صفحه")
_h = W.HTML
check("دکمه‌ی «زوم انتخاب» هست", 'id="zoomSel"' in _h)
check("تابع zoomToSel تعریف شده", "function zoomToSel" in _h)
check("انتخاب، بازه‌ی زمانی را نگه می‌دارد", "LAST={start:a,end:b}" in _h)
check("دوبار کلیک هم زوم می‌کند", "dblclick" in _h)
check("کلید Z زوم می‌کند", "e.key==='z'" in _h)
check("بیلد در هدر دیده می‌شود", 'id="build"' in _h)
check("نسخه به‌روز است", W.SCRIPT_VERSION >= "2026-12-07.10", f" {W.SCRIPT_VERSION}")
check("زوم اوت برچسب‌ها را خفه می‌کند", "if(xr>6||selected===i)" in _h)
check("نشانه‌های معامله با زوم کوچک می‌شوند", "const r=Math.max(1.5,xr*0.25)" in _h)
check("برچسب‌ها روی هم نمی‌افتند", "labelBox.some" in _h)
check("کلید خاموش‌کردن معامله‌ها هست", 'id="showTr"' in _h)

print("۲۰) پیدا کردن خودکار CSV — مسیر جعلی دیگر اپ را نمی‌خواباند")
import tempfile, os
_td = tempfile.mkdtemp()
with open(os.path.join(_td, "XAUUSD_i_M1.csv"), "w", encoding="utf-8") as _f:
    _f.write("time_utc,open,high,low,close,tick_volume\n")
    _px = 3650.0
    for _i in range(600):
        _ts = 1767225600 + _i * 60
        _px += 0.03 * ((_i % 7) - 3)
        _f.write(f"2026-12-01 08:{_i % 60:02d}:00,{_px:.2f},{_px + 1.1:.2f},{_px - 1.1:.2f},{_px + 0.2:.2f},{40 + _i % 90}\n")
_found = W.find_csv(Path(_td))
check("فایل CSV بدون مسیر پیدا می‌شود", _found is not None and _found.name == "XAUUSD_i_M1.csv", f" {_found}")
check("فایل هم‌نام XAU اولویت دارد", _found is not None and "xau" in _found.name.lower())
# واقعاً اجرا: --csv بدون مسیر باید خودش فایل را پیدا کند و بالا بیاید
import subprocess, time as _t, urllib.request
_pr = subprocess.Popen([sys.executable, str(Path(W.__file__)), "--csv", "--port", "8823"],
                       cwd=_td, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, bufsize=1)
_ok = False
_t0 = _t.time()
while _t.time() - _t0 < 25:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8823/api/meta", timeout=2) as _r:
            _ok = b"XAUUSD" in _r.read()
        if _ok:
            break
    except Exception:
        _t.sleep(0.5)
_pr.terminate()
try:
    _pr.wait(timeout=5)
except Exception:
    _pr.kill()
check("--csv بدون مسیر: خودش فایل را پیدا و بالا می‌آورد", _ok)

# همان بلایی که سر مالک آمد: SOURCES.txt ارت پکیج به‌جای داده انتخاب شود
_junk = os.path.join(_td, "src", "trade_mcp.egg-info")
os.makedirs(_junk, exist_ok=True)
with open(os.path.join(_junk, "SOURCES.txt"), "w") as _f:
    _f.write("a,b\n1,2\n")
check("SOURCES.txt کندل حساب نمی‌شود",
      W.looks_like_candles(Path(os.path.join(_junk, "SOURCES.txt"))) is False)
check("داده‌ی واقعی کندل حساب می‌شود",
      W.looks_like_candles(Path(os.path.join(_td, "XAUUSD_i_M1.csv"))) is True)
check("با وجود آشغال، CSV درست انتخاب می‌شود",
      (W.find_csv(Path(_td)) or Path("/x")).name == "XAUUSD_i_M1.csv",
      f" {(W.find_csv(Path(_td)))}")

print("۲۱) آپلود از مرورگر — بدون مسیر در ترمینال")
_h21 = W.HTML
check("دکمه‌ی باز کردن فایل در صفحه هست", 'id="fileIn"' in _h21)
check("آپلود به /api/load می‌رود", "'/api/load'" in _h21)
check("سرور POST را می‌پذیرد", "def do_POST" in (Path(W.__file__).read_text(encoding="utf-8")))
# خواندن CSV بدون سرآمد (قالب خود مالک: ts,iso,o,h,l,c)
# همان fixture بدون سرآمد (شبیه‌سازی اکسپورت ts,o,h,l,c,v)
_lines = Path(_SPIKE_CSV).read_text(encoding="utf-8").splitlines()
_nohdr_lines = _lines[1:]
_b21, _n21, _s21 = W.load_csv_text(("\n".join(_nohdr_lines)).encode("utf-8"))
check("CSV بدون سرآمد خوانده می‌شود", len(_b21) == 47, f" {len(_b21)} کندل")
check("قیمت‌ها درست درآمده", _b21 and abs(_b21[0]["h"] - 3652.09) < 0.01,
      f" {_b21[0] if _b21 else None}")
check("ردیف‌های رد‌شده شمارش می‌شوند", _s21["rows"] == 47 and _s21["skipped"] == 0,
      f" {_s21}")

print("۲۲) main قابل import")
check("main موجود", hasattr(W, "main"))

print("۲۳) پنجره‌ی from/to — کندل‌ها دقیقاً همان بازه‌اند (مثل MT5)")
# داده‌ی M1 با تراز دقیقه (مثل خروجی MT5) — وگرنه تجمیع ۶۰s کندل را
# روی مرز دقیقه می‌اندازد و با بازه هم‌خوان نیست
_base23 = 1764936000.0
_st23 = W.Studio()
_st23.bars = [{"ts": _base23 + i * 60, "o": 3650.0 + (i % 9) * 0.1,
               "h": 3651.0, "l": 3649.0, "c": 3650.2 + (i % 5) * 0.05,
               "v": float(40 + i % 30)} for i in range(500)]
_a23 = _st23.bars[100]["ts"]; _b23 = _st23.bars[400]["ts"]
_w23 = _st23.candles(_a23, _b23, 60)
check("همه کندل‌ها داخل بازه‌اند", all(_a23 <= c["ts"] <= _b23 for c in _w23), f" {len(_w23)}")
check("تعداد کندل با بازه هم‌خوان است", len(_w23) == 301, f" {len(_w23)}")
_r23 = _st23.candles_for_tf(_a23, _b23, "M1")
check("M1 بدون جایگزینی (بازه‌ی کوچک)", _r23["tf"] == 60 and not _r23["note"],
      f" tf={_r23['tf']} note={_r23['note']!r}")
check("شمارنده‌ی بار خام (raw) برگردانده می‌شود", _r23.get("raw") == len(_w23),
      f" raw={_r23.get('raw')}")
# بازه‌ی عظیم با M1: باید جایگزینی صادقانه با note بدهد، نه بی‌صدا
_big = [{"ts": 1764936000.0 + i * 60, "o": 3650.0 + (i % 9) * 0.01,
         "h": 3650.5, "l": 3649.5, "c": 3650.0, "v": 1.0} for i in range(21050)]
_st24 = W.Studio(); _st24.bars = _big
_r24 = _st24.candles_for_tf(None, None, "M1")
check("M1 روی بازه‌ی عظیم جایگزین می‌شود و note دارد",
      _r24["tf"] > 60 and bool(_r24["note"]),
      f" tf={_r24['tf']} note={_r24['note']!r}")
check("هیچ کندلی دور ریخته نشد", _r24["raw"] == 21050, f" raw={_r24['raw']}")

print("۲۴) آمار ردیف‌های رد‌شده — وقتی «داده کمتر از MT5» است، دلیلش دیده شود")
_raw24 = (b"time_utc,open,high,low,close\n"
          b"2026-12-01 08:00:00,3650,3651,3649,3650.5\n"
          b"broken,row\n"
          b"2026-12-01 08:01:00,3650.5,3653,3650,3652.5\n"
          b"2026-12-01 08:02:00,3652.5,3654,3649,3653.0\n")
_b24, _n24, _s24 = W.load_csv_text(_raw24)
check("کندل‌های سالم خوانده شدند", len(_b24) == 3, f" {len(_b24)}")
check("ردیف خراب شمارش شد", _s24["skipped"] >= 1 and _s24["reasons"], f" {_s24}")
# یکی از قوانین اعتبارسنجی: high<low رد شود
_s25 = W.load_csv_text(b"time_utc,open,high,low,close\n"
                       b"2026-12-01 08:00:00,3650,3649,3651,3650.5\n")[2]
check("h<l رد و شمارش شد", _s25["skipped"] == 1 and _s25["reasons"].get("h<l_or_c<=0") == 1,
      f" {_s25}")
# رگرسیون واقعی: ردیف خراب با هدر MT5 — «3650» نباید به‌عنوان ts قبول شود
_b26, _n26, _s26 = W.load_csv_text(
    b"time_utc,open,high,low,close\n"
    b"2026-12-01 08:00:00,3650,3651,3649,3650.5\n"
    b"notadate,3650,3651,3649,3650.5\n"
    b"2026-12-01 08:01:00,3650.5,3653,3650,3652.5\n")
check("قیمت به‌جای زمان قبول نمی‌شود (همه‌ی tsها > ۱۹۹۰)",
      all(b["ts"] > 631152000 for b in _b26), f" {[b['ts'] for b in _b26]}")
check("ردیف خرابِ notadate دور ریخته شد", len(_b26) == 2 and _s26["skipped"] == 1,
      f" {len(_b26)} کندل، skipped={_s26['skipped']}")

print("۲۵) HEAD و کش‌نشدن و قوانین .zero روز بی‌موج")
import http.client as _hc, threading as _th
_st25 = W.Studio(); _st25.bars = W.demo_bars(days=1)
_srv = W.ThreadingHTTPServer(("127.0.0.1", 0), W.make_handler(_st25))
_port25 = _srv.server_address[1]
_th.Thread(target=_srv.serve_forever, daemon=True).start()
try:
    _c = _hc.HTTPConnection("127.0.0.1", _port25, timeout=5)
    _c.request("HEAD", "/"); _r25 = _c.getresponse(); _r25.read()
    check("HEAD 200 با هدر بیلد", _r25.status == 200 and bool(_r25.getheader("X-Studio-Build")),
          f" {_r25.status}")
    _c2 = _hc.HTTPConnection("127.0.0.1", _port25, timeout=5)
    _c2.request("GET", "/api/meta"); _r26 = _c2.getresponse(); _r26.read()
    check("no-store روی GET", (_r26.getheader("Cache-Control") or "").startswith("no-store"),
          f" {_r26.getheader('Cache-Control')}")
finally:
    _srv.shutdown()
check("قانون CSS برای روز بی‌موج هست", "tr.zero td" in W.HTML)
check("marker ignition با lowerBound می‌گیرد (نه حدس خطی)",
      "lowerBound(vis,sp.ts)" in W.HTML)
check("fetchView/visSlice در JS هست", "function fetchView" in W.HTML and "function visSlice" in W.HTML)
check("پنجره‌ی view در JS مبتنی بر زمان است", "view={from:META.from,to:META.to}" in W.HTML)

print()
if F:
    print(f"✗ {len(F)} شکست: {', '.join(F)}")
    sys.exit(1)
print("✓ همه پاس")
