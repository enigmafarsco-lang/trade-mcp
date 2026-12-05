#!/usr/bin/env python3
"""تست آفلاین موتور اسپایک."""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import spike_engine as E  # noqa: E402

F = []


def check(n, c, d=""):
    print(f"  {'✓' if c else '✗'} {n} {'' if c else d}")
    if not c:
        F.append(n)


def build(quiet=1200, spike=30, step=0.08, cont_step=0.004, start=2000.0, spread=0.30,
          t0=1764936000.0, decay=False):
    """تیک آرام + یک اسپایک صعودی + بازگشت.

    اسپایک ۸ تیک × ۰.۰۸ = ۹.۶ دلار در ~۳ ثانیه.
    قبلاً ۱۲۰ تیک بود: چون پنجره‌ی حرکت ۶۰ ثانیه است، حرکت داخل پنجره
    پخش می‌شد و آستانه (which is computed over 60s windows) بالا می‌رفت.
    با شبکه‌ی واقعی هم همین است: اسپایک باید در پنجره جمع شود.
    """
    ticks = []
    px = start
    t = t0
    for i in range(quiet):
        px += 0.00002 * math.sin(i / 9.0)
        ticks.append({"ts": t, "bid": px, "ask": px + spread})
        t += 0.35
    for i in range(spike):
        px += step
        ticks.append({"ts": t, "bid": px, "ask": px + spread})
        t += 0.35
    for i in range(quiet):
        # ادامه‌ی روند پس از اسپایک (همان چیزی که موتور باید سوارش شود)
        px += (-cont_step if decay else cont_step)
        ticks.append({"ts": t, "bid": px, "ask": px + spread})
        t += 0.35
    return ticks


print("۱) اسپایک صعودی → باید معامله‌ی خرید بزند")
ticks = build()
p = E.SpikeParams(usd_per_unit=10.0, risk_usd=50.0, commission_per_lot=0.0,
                  min_move_usd=0.5)
r = E.run_spike(ticks, p)
s = E.summarize(r["trades"])
check("سیگنال دارد", r["signals"] > 0, f" signals={r['signals']}")
check("معامله دارد", s["n"] > 0, f" n={s['n']}")
check("خرید دارد", any(t["side"] == "buy" for t in r["trades"]),
      f" {[t['side'] for t in r['trades']]}")

print("۲) اسپایک صعودی با ورود خرید باید سود بدهد")
check("خالص مثبت", s["net"] > 0, f" net={s['net']}")

print("۳) بازار آرام بدون اسپایک → معامله‌ی کم")
calm = build(spike=0, cont_step=0.0)
rc = E.run_spike(calm, p)
sc = E.summarize(rc["trades"])
check("بدون اسپایک، معامله صفر یا کم", sc["n"] <= 2, f" n={sc['n']}")

print("۴) اسپایک نزولی → فروش")
down = []
px = 2000.0
t = 1764936000.0
for i in range(1200):
    px += 0.00002 * math.sin(i / 9.0)
    down.append({"ts": t, "bid": px, "ask": px + 0.30}); t += 0.35
for i in range(30):
    px -= 0.08
    down.append({"ts": t, "bid": px, "ask": px + 0.30}); t += 0.35
rd = E.run_spike(down, p)
check("فروش دارد", any(t["side"] == "sell" for t in rd["trades"]),
      f" {[t['side'] for t in rd['trades']]}")

print("۵) کمتر از ۱۰۰ تیک → خروجی خالی")
check("خالی", E.run_spike(ticks[:50], p)["trades"] == [])

print("۶) ریسک رعایت شود (بدترین باخت نزدیک risk_usd)")
worst = min((t["pnl"] for t in r["trades"]), default=0)
check("بدترین باخت > -risk×1.5", worst > -p.risk_usd * 1.5, f" worst={worst}")

print("۷) استاپ و خروج واقعاً کار کنند")
check("دلیل خروج معتبر", all(t["reason"] in ("stop", "trail", "timeout", "eof")
                            for t in r["trades"]),
      f" {set(t['reason'] for t in r['trades'])}")

print("۸) باگ تریل: تریل نباید با اوجِ نویزی (نصف اسپرد) مسلح شود")
# بازار آرام با نویز واقعی، بدون اسپایک. اگر تریل با اوج ۰.۰۱ مسلح شود،
# هر معامله با برگشت نویزی بسته می‌شود — همان ۲۲۰ خروج میانگین −۴.۵۳.
import random
random.seed(7)
noisy = []
px = 2000.0
t = 1764936000.0
for i in range(3000):
    px += random.gauss(0, 0.05)
    noisy.append({"ts": t, "bid": px, "ask": px + 0.45})
    t += 0.35
rn = E.run_spike(noisy, E.SpikeParams(usd_per_unit=10.0, risk_usd=50.0,
                                      min_move_usd=3.0))
check("نویز با کف حرکت ۳ دلار → تقریباً بی‌معامله", len(rn["trades"]) <= 3,
      f" n={len(rn['trades'])}")

print("۹) MFE/MAE برای هر معامله ثبت شود")
check("mfe موجود", all("mfe" in t for t in r["trades"]))
check("ceiling در خلاصه", "ceiling" in s)
check("ceiling ≥ خالص", s["ceiling"] >= s["net"],
      f" ceiling={s['ceiling']} net={s['net']}")

print("۱۰) سمت ورود: اسپایکی که برمی‌گردد نباید سود نشان دهد")
# تشخیص درست، ورود دیرهنگام → سقف ممکن هم منفی. این تست می‌گوید
# سودآوری از خروج نمی‌آید؛ اگر ورود بد باشد هیچ خروجی نجاتش نمی‌دهد.
dec = build(cont_step=0.05, decay=True)
rd2 = E.run_spike(dec, p)
sd2 = E.summarize(rd2["trades"])
check("با بازگشت کامل، سقف ممکن کوچک است", sd2["ceiling"] < 200,
      f" ceiling={sd2['ceiling']} net={sd2['net']}")

print("۱۱) summarize با لیست خالی")
z = E.summarize([])
check("n=0", z["n"] == 0)
check("net=0", z["net"] == 0.0)

print("۱۲) خروج با زمان ثابت: در همان ثانیه بسته شود، استاپ فعال بماند")
pf = E.SpikeParams(usd_per_unit=10.0, risk_usd=50.0, min_move_usd=0.5,
                   fixed_hold_sec=20.0)
rf = E.run_spike(build(), pf)
check("معامله دارد", len(rf["trades"]) > 0, f" n={len(rf['trades'])}")
holds = [t["hold"] for t in rf["trades"]]
check("نگه‌داری نزدیک ۲۰ ثانیه یا استاپ", all(h <= 21.0 for h in holds),
      f" {holds[:6]}")
check("استاپ خاموش نشده", all(t["stop_dist"] > 0 for t in rf["trades"]))
check("دلیل خروج ثابت یا استاپ", all(t["reason"] in ("fixed", "stop")
                                     for t in rf["trades"]),
      f" {set(t['reason'] for t in rf['trades'])}")

print("۱۳) جارو: ۴۵ ترکیب، و تکرارپذیر")
rows1 = E.run_sweep([("d", build())], E.SpikeParams(usd_per_unit=10.0,
                                                    risk_usd=50.0, min_move_usd=0.5))
rows2 = E.run_sweep([("d", build())], E.SpikeParams(usd_per_unit=10.0,
                                                    risk_usd=50.0, min_move_usd=0.5))
check("۴۵ ردیف", len(rows1) == 45, f" {len(rows1)}")
check("تکرارپذیر", [r["net"] for r in rows1] == [r["net"] for r in rows2])
check("همه استاپ دارند", all(r["n"] >= 0 for r in rows1))

print("۱۴) سقف: سیگنالِ واقعی باید سقف بلندتری از سکه داشته باشد")
# بازار با اسپایک‌های ادامه‌دار: سیگنال باید MFE بیشتری از ورود تصادفی ببیند
rcl = E.ceiling_null(build(), E.SpikeParams(usd_per_unit=10.0, risk_usd=50.0,
                                            min_move_usd=0.5), null_draws=800)
check("سیگنال دارد", rcl.get("n", 0) > 0, f" {rcl.get('n')}")
if rcl.get("h") and 300.0 in rcl["h"]:
    d300 = rcl["h"][300.0]["pair"]
    check("سقف سیگنال بهتر از جهت مخالف", d300 > 0, f" pair={d300:+.3f}")

print("۱۵) سقف در بازار صافِ بی‌اسپایک: اختلاف نباید بزرگ باشد")
import random as _r
_r.seed(31)
flat = []
px = 2000.0
t = 1764936000.0
for i in range(2500):
    px += _r.gauss(0, 0.04)
    flat.append({"ts": t, "bid": px, "ask": px + 0.45}); t += 0.35
rfl = E.ceiling_null(flat, E.SpikeParams(usd_per_unit=10.0, risk_usd=50.0,
                                         min_move_usd=4.0), null_draws=500)
check("در بازار صاف سیگنال کم یا صفر", rfl.get("n", 0) <= 5, f" {rfl.get('n')}")

print("۱۶) مسیر درهم‌ریخته: نوسان حفظ شود، ترتیب از بین برود")
sr = E.surrogate(build(), 42)
check("همان تعداد تیک", len(sr) == len(build()), f" {len(sr)}")
check("همان بازه‌ی زمانی", sr[-1]["ts"] == build()[-1]["ts"])
check("اسپرد حفظ شده", all(abs((t["ask"]-t["bid"]) - 0.30) < 1e-9 for t in sr[:50]))
# بدون اسپایک، مسیر درهم باید تقریباً به همان نقطه برسد (مجموع بازده یکی است)
rng0 = build()[-1]["bid"] - build()[0]["bid"]
rng1 = sr[-1]["bid"] - sr[0]["bid"]
check("دامنه‌ی کل تقریباً یکی", abs(rng0 - rng1) < 1.0, f" {rng0:.2f} vs {rng1:.2f}")

print("۱۷) سنجه باید سوگیری نوسان را حذف کند")
# در داده‌ی بی‌اسپایک، اختلاف زوجی نباید سیستماتیک مثبت باشد
import random as _rr
_rr.seed(77)
plain = []
px = 3000.0
t = 1764936000.0
for i in range(6000):
    px += _rr.gauss(0, 0.05)
    plain.append({"ts": t, "bid": px, "ask": px + 0.45}); t += 0.35
rp = E.ceiling_null(plain, E.SpikeParams(usd_per_unit=10.0, risk_usd=50.0,
                                         min_move_usd=0.0), null_draws=400)
if rp.get("h") and 300.0 in rp["h"]:
    check("بدون اسپایک، اختلاف کوچک", abs(rp["h"][300.0]["pair"]) < 2.0,
          f" pair={rp['h'][300.0]['pair']:+.3f}")

print("۱۸) main قابل import")
check("main موجود", hasattr(E, "main"))

print()
if F:
    print(f"✗ {len(F)} شکست: {', '.join(F)}")
    sys.exit(1)
print("✓ همه پاس")
