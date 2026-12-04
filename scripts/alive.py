#!/usr/bin/env python3
"""آیا راننده زنده است و ردیف سالم جمع می‌کند؟   python3 ./scripts/alive.py

فقط می‌خواند. ORDERS=0.

نام فایل عمداً کوتاه و بی‌نقطه است: ترمینال تو هر نام فایلی را که
مسیر نداشته باشد به لینک تبدیل می‌کند، پس همیشه با `./scripts/` صدا بزن.

سه چیز را از هم جدا می‌داند:
  ۱) راننده زنده و دارد ردیف می‌بندد               → فقط صبر
  ۲) راننده زنده ولی ردیفِ پس از استارت بدون stop_initial → کد نو در حافظه نیست
  ۳) راننده مرده
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import time

LIVE = pathlib.Path.home() / "trade-mcp-live"
LOG = LIVE / "logs" / "multi_symbol_aw_v5_trades.jsonl"
NEED = 30


def drivers() -> list[tuple[str, str, str]]:
    """(pid, etime, args) برای پروسه‌های واقعی راننده — نه این اسکریپت."""
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid,etime,args", "--no-headers"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return []
    found = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, etime, args = parts
        if "python" not in args.split()[0]:
            continue
        if "daytrade_multi_symbol_live" not in args and "daytrade_gold_demo_live" not in args:
            continue
        found.append((pid, etime, args))
    return found


def uptime_seconds(pid: str) -> float | None:
    try:
        with open(f"/proc/{pid}/stat") as fh:
            start_ticks = int(fh.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/uptime") as fh:
            up = float(fh.read().split()[0])
        return up - start_ticks / os.sysconf("SC_CLK_TCK")
    except Exception:
        return None


def main() -> int:
    print("== راننده ==")
    ds = drivers()
    if ds:
        for pid, et, args in ds:
            print(f"  {pid}  {et}  {args[:110]}")
    else:
        print("  ✗ هیچ راننده‌ای زنده نیست.")

    pid = ds[0][0] if ds else ""
    up = uptime_seconds(pid) if pid else None

    print()
    print("== لاگ ==")
    if not LOG.exists():
        print(f"  ✗ لاگ نیست: {LOG}")
        return 0
    age = time.time() - LOG.stat().st_mtime
    stamp = time.strftime("%H:%M:%S", time.localtime(LOG.stat().st_mtime))
    now = time.strftime("%H:%M:%S")
    print(f"  آخرین نوشتن: {stamp}   (الان {now})")
    if age > 900 and (up or 0) > 900:
        print(f"  ⚠ {age/60:.0f} دقیقه است چیزی نوشته نشده.")

    start_epoch = time.time() - up if up else None
    clean = legacy = clean_since = legacy_since = 0
    for line in LOG.open(encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if not isinstance(r, dict) or r.get("event") not in (None, "TRADE_CLOSED"):
            continue
        if r.get("avg_entry") is None and r.get("stop_initial") is None:
            continue
        ok = r.get("stop_initial") is not None
        clean += ok
        legacy += not ok

        ts = r.get("closed_at") or r.get("closed_utc") or 0
        try:
            ts = float(ts)
        except (TypeError, ValueError):
            ts = 0.0
        if ts > 1e12:
            ts /= 1000.0
        if start_epoch and ts >= start_epoch - 5:
            clean_since += ok
            legacy_since += not ok

    print()
    print("== ردیف ==")
    print(f"  کل تاریخچه:  سالم (stop_initial) {clean}   قدیمی {legacy}")
    if up:
        print(f"  عمر راننده: {up/60:.0f} دقیقه")
        print(f"  پس از استارت: سالم {clean_since}   قدیمی {legacy_since}")

    print()
    print("== حکم ==")

    if legacy_since:
        print(f"  ✗ {legacy_since} ردیف پس از استارت راننده بسته شد ولی stop_initial ندارد.")
        print("    ⇒ کد نو در حافظه‌ی این پروسه نیست. صبر کردن فایده ندارد.")
        print("    ⇒ راننده را ببند، verify_live_fixes.sh را بزن، دوباره استارت کن.")
        return 0

    if clean >= NEED:
        print(f"  ✓✓ {clean} ردیف سالم — تحلیل پهنای استاپ حالا معنی دارد.")
        return 0

    if up and up < 900:
        print(f"  ~ راننده {up/60:.0f} دقیقه است بالا آمده. هنوز وقت بستن نبوده.")
        print(f"  {NEED-clean} ردیف سالم لازم است. بعد از ۷ ساعت برگرد و همین را بزن.")
        return 0

    if clean_since == 0 and (up or 0) > 7200:
        print("  ⚠ دو ساعت گذشته و یک ردیف هم بسته نشده — بازار یا راننده را چک کن.")
        return 0

    if clean_since:
        rate = (clean_since + legacy_since) / max((up or 3600) / 3600, 0.25)
        left = NEED - clean
        print(f"  ✓ راننده دارد ردیف می‌بندد: {rate:.1f} در ساعت")
        print(f"  {left} ردیف سالم مانده ≈ {left/max(rate,0.5):.1f} ساعت")
    else:
        print("  ✓ راننده زنده و کد نو در حافظه است، ولی هنوز معامله‌ای نبسته.")
        print("    صبر کن — این حالت طبیعی است.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
