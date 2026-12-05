#!/usr/bin/env python3
"""تست آفلاین tick_feed و ticks_probe. بدون MT5."""
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import tick_feed as T  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}  {'' if cond else detail}")
    if not cond:
        FAILS.append(name)


print("۱) فهرست مجاز فقط یک ابزار دارد")
check("فقط get_chart_ticks_history", T.ALLOWED_TICK_TOOLS == frozenset({"get_chart_ticks_history"}))

print("۲) ابزار غیرمجاز رد شود")
class FakeClient:
    def __init__(self): self.calls = []
    def call_tool(self, n, a): self.calls.append(n); return {"structuredContent": {}}

f = object.__new__(T.ReadOnlyTickFeed)
f.symbol = "X"
f.client = FakeClient()
f.tool_calls = {k: 0 for k in T.ALLOWED_TICK_TOOLS}
for bad in ("trade_send_market_order", "write_file", "get_chart_history", "terminal_get_info"):
    try:
        f._call(bad, {})
        check(f"رد می‌شود: {bad}", False, "اجرا شد!")
    except Exception as e:
        check(f"رد می‌شود: {bad}", "unsafe_operation_excluded" in str(e), str(e))

print("۳) استخراج تیک از شکل‌های مختلف")
cases = [
    ({"ticks": [{"a": 1}]}, 1),
    ({"data": [{"a": 1}, {"a": 2}]}, 2),
    ({"result": {"ticks": [{"a": 1}]}}, 1),
    ([{"a": 1}], 1),
    ({}, 0),
    (None, 0),
]
for raw, want in cases:
    got = len(T.extract_ticks(raw))
    check(f"{str(raw)[:40]:<42s} → {want}", got == want, f"got {got}")

print("۴) زمان تیک")
check("isoformat", T.tick_time({"time": "2026-12-05T10:00:00"}) is not None)
check("epoch ثانیه", T.tick_time({"time": 1764936000}) is not None)
check("ms → ثانیه", abs((T.tick_time({"time_msc": 1764936000000}) or 0) - 1764936000) < 1)
check("بدون زمان → None", T.tick_time({}) is None)

print("۵) قیمت تیک")
check("bid/ask", T.tick_price({"bid": 1.0, "ask": 1.2}) == (1.0, 1.2))
check("فقط bid", T.tick_price({"bid": 2.0}) == (2.0, 2.0))
check("price", T.tick_price({"price": 5.0}) == (5.0, 5.0))
check("خالی → None", T.tick_price({}) is None)

print("۶) ticks_probe قابل import باشد")
import ticks_probe  # noqa: E402
check("main موجود", hasattr(ticks_probe, "main"))
check("call_ticks موجود", hasattr(ticks_probe, "call_ticks"))

print()
if FAILS:
    print(f"✗ {len(FAILS)} شکست: {', '.join(FAILS)}")
    sys.exit(1)
print("✓ همه پاس")
