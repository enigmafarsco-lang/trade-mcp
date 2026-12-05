#!/usr/bin/env python3
"""تست آفلاین tick_feed.load_ticks و find_spikes."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import tick_feed as T  # noqa: E402

F = []


def check(n, c, d=""):
    print(f"  {'✓' if c else '✗'} {n} {'' if c else d}")
    if not c:
        F.append(n)


def synthetic(seed_quiet=600, spike_ticks=60, spike_step=0.6):
    ticks = []
    px = 2000.0
    t = 1764936000.0
    for i in range(seed_quiet):
        px += 0.01 * ((i % 7) - 3)
        ticks.append({"ts": t + i * 0.5, "bid": px, "ask": px + 0.3})
    for i in range(spike_ticks):
        px += spike_step
        ticks.append({"ts": t + 300 + i * 0.5, "bid": px, "ask": px + 0.3})
    for i in range(seed_quiet):
        px += 0.01 * ((i % 7) - 3)
        ticks.append({"ts": t + 330 + i * 0.5, "bid": px, "ask": px + 0.3})
    return ticks


print("۱) find_spikes اسپایک مصنوعی را پیدا کند")
ticks = synthetic()
sp = T.find_spikes(ticks, window_sec=60.0, min_mult=4.0)
check("حداقل یک اسپایک", len(sp) > 0, f"شد {len(sp)}")
check("حرکت بزرگ دیده شد", any(abs(s["move"]) > 10 for s in sp),
      f"بیشترین {max((abs(s['move']) for s in sp), default=0):.2f}")

print("۲) روی داده‌ی آرام، اسپایک زیاد نبیند")
quiet = [{"ts": 1764936000.0 + i * 0.5, "bid": 2000.0 + 0.01 * (i % 3), "ask": 2000.3}
         for i in range(2000)]
qsp = T.find_spikes(quiet, window_sec=60.0, min_mult=4.0)
check("داده‌ی آرام اسپایک ندارد یا کم دارد", len(qsp) <= 3, f"شد {len(qsp)}")

print("۳) داده‌ی کم → لیست خالی")
check("۴۹ تیک → خالی", T.find_spikes(ticks[:49]) == [])

print("۴) time_ms با میلی‌ثانیه")
v = T.tick_time({"time_ms": "2026-12-04T07:00:00.088"})
check("time_ms شناسایی شود", v is not None, "None شد")

print("۵) load_ticks با فید ساختگی")
class FakeFeed:
    def __init__(self): self.n = 0
    def ticks(self, a, b, limit=0):
        self.n += 1
        t0 = a.timestamp()
        return [{"time_ms": f"{a:%Y-%m-%dT%H:%M:%S}.{i:03d}",
                 "bid": 2000.0 + i * 0.01, "ask": 2000.3 + i * 0.01}
                for i in range(50)]

from datetime import datetime, timedelta
f = FakeFeed()
got = T.load_ticks(f, datetime(2026, 1, 1, 7, 0), datetime(2026, 1, 1, 7, 20), chunk_minutes=5)
check("چهار تیکه‌ی ۵ دقیقه‌ای", f.n == 4, f"شد {f.n}")
check("۲۰۰ تیک", len(got) == 200, f"شد {len(got)}")
check("مرتب است", all(got[i]["ts"] <= got[i + 1]["ts"] for i in range(len(got) - 1)))

print("۶) spike_scan قابل import")
import spike_scan  # noqa: E402
check("main موجود", hasattr(spike_scan, "main"))

print()
if F:
    print(f"✗ {len(F)} شکست: {', '.join(F)}")
    sys.exit(1)
print("✓ همه پاس")
