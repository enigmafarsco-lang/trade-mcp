#!/usr/bin/env python3
"""تست منطقه‌ی زمانی: تیک باید همان ساعتی بماند که بروکر گفت.

این تست برای باگ B-29 نوشته شد: `datetime.timestamp()` روی تاریخ بدون
منطقه، منطقه‌ی محلی را فرض می‌کند. روی ماشین کاربر (تهران، +3:30) هر
تیک ۳:۳۰ ساعت عقب می‌افتاد و «۱۲ ساعت اسکن» یک پنجره‌ی دیگر بود.

تست با TZ=Asia/Tehran اجرا می‌شود تا همین اشتباه را بگیرد.
"""
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

F = []


def check(n, c, d=""):
    print(f"  {'✓' if c else '✗'} {n} {'' if c else d}")
    if not c:
        F.append(n)


orig_tz = os.environ.get("TZ")
os.environ["TZ"] = "Asia/Tehran"
time.tzset()

import importlib  # noqa: E402
import tick_feed  # noqa: E402
importlib.reload(tick_feed)

print(f"منطقه‌ی زمانی تست: {datetime.now().astimezone().utcoffset()}")

print("۱) تیک ساعت ۰۷:۰۰ باید ۰۷:۰۰ بماند")
for label, payload in (
    ("time_ms با ms", {"time_ms": "2026-12-04T07:00:00.088"}),
    ("time بدون ms", {"time": "2026-12-04T07:00:00"}),
    ("time با Z", {"time": "2026-12-04T07:00:00Z"}),
):
    v = tick_feed.tick_time(payload)
    got = datetime.fromtimestamp(v, tz=timezone.utc) if v else None
    check(f"{label:<18s} → 07:00", got is not None and got.hour == 7 and got.minute == 0,
          f"شد {got}")

print("۲) میلی‌ثانیه باید حفظ شود")
v = tick_feed.tick_time({"time_ms": "2026-12-04T07:00:00.500"})
got = datetime.fromtimestamp(v, tz=timezone.utc)
check("۰.۵ ثانیه", abs(got.microsecond - 500000) < 1000, f"شد {got.microsecond}")

print("۳) ساعتِ درخواست و ساعتِ تیک باید یکی باشند")
req = datetime(2026, 12, 4, 7, 0, 0)
v = tick_feed.tick_time({"time_ms": "2026-12-04T07:00:00.088"})
check("اختلاف < ۱ ثانیه", abs(v - req.replace(tzinfo=timezone.utc).timestamp()) < 1.0,
      f"{v} vs {req.replace(tzinfo=timezone.utc).timestamp()}")

print("۴) عدد epoch ثانیه دست‌نخورده بماند")
check("epoch ثانیه", tick_feed.tick_time({"time": 1796371200}) == 1796371200.0)
check("epoch ms", abs(tick_feed.tick_time({"time_msc": 1796371200000}) - 1796371200) < 1)

if orig_tz is None:
    del os.environ["TZ"]
else:
    os.environ["TZ"] = orig_tz
time.tzset()

print()
if F:
    print(f"✗ {len(F)} شکست: {', '.join(F)}")
    sys.exit(1)
print("✓ همه پاس")
