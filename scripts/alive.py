#!/usr/bin/env python3
"""آیا راننده زنده است و ردیف سالم جمع می‌کند؟   python3 ./scripts/alive.py

فقط می‌خواند. ORDERS=0.

نام فایل عمداً کوتاه است: ترمینال تو هر نام فایلی را که مسیر نداشته باشد
به لینک تبدیل می‌کند، پس همیشه با `./scripts/` صدا بزن.

نسخه‌ی ۲ — دو ایراد نسخه‌ی اول رفع شده:

  * قدیمی/سالم قبلاً فقط از وجود کلید `stop_initial` می‌آمد، پس ردیفی که
    `close_open(eof_seg)` می‌نویسد و ردیفی که کلید ندارد هر دو «قدیمی»
    شمرده می‌شدند. حالا سه‌حالته است: سالم / کهنه / ناشناخته.

  * زمان‌ها با ساعت محلی مقایسه می‌شدند (`closed_at` گاهی UTC است، گاهی
    epoch) و «پس از استارت» بی‌معنی می‌شد. حالا فقط epoch و رشته‌ی UTC با
    یک لنگر زمانی چک می‌شود؛ هرچه قابل تفسیر نبود، ناشناخته می‌ماند.

و مهم‌تر: اگر فایل لاگ خیلی مانده، اول همان را می‌گوید — ردیفی که راننده‌ی
تازه نوشته باشد ولی mtime لاگ یازده دقیقه عقب باشد، یعنی مقایسه دارد روی
داده‌ی کهنه انجام می‌شود، نه روی کد کهنه.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import time
from datetime import datetime, timezone

LIVE = pathlib.Path.home() / "trade-mcp-live"
LOG = LIVE / "logs" / "multi_symbol_aw_v5_trades.jsonl"
NEED = 30
# پنجره‌ی «تازه»: ردیفی که خیلی قبل از استارت راننده نوشته شده نمی‌تواند
# درباره‌ی کدِ همین پروسه حرفی بزند، حتی اگر مهر زمانی‌اش آینده باشد.
RECENT_S = 3600
STALE_LOG_S = 600


def drivers() -> list[tuple[str, str, str]]:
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


def to_epoch(v) -> float | None:
    """فقط اگر مطمئنیم. epoch (ثانیه یا میلی‌ثانیه) یا رشته‌ی ISO با Z/offset."""
    if isinstance(v, (int, float)):
        f = float(v)
        if f > 1e12:
            f /= 1000.0
        return f if 1_000_000_000 <= f <= 4_000_000_000 else None
    if isinstance(v, str) and v.strip():
        s = v.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def classify(r: dict) -> str:
    if r.get("stop_initial") is not None:
        return "clean"
    if r.get("stop_at_entry") is not None or r.get("avg_entry") is not None:
        return "stale"
    return "unknown"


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

    mtime = LOG.stat().st_mtime
    now = time.time()
    print(f"  آخرین نوشتن: {time.strftime('%H:%M:%S', time.localtime(mtime))}"
          f"   (الان {time.strftime('%H:%M:%S', time.localtime(now))})")
    print(f"  اختلاف با ساعت راننده: {(now-mtime)/60:.0f} دقیقه")

    # آیا راننده دارد روی فایل دیگری می‌نویسد؟ این تناقض را مستقیم حل می‌کند.
    recent = []
    for f in sorted(LOG.parent.glob("*.jsonl")):
        try:
            m = f.stat().st_mtime
        except OSError:
            continue
        if now - m <= 3600:
            recent.append((m, f))
    if recent:
        print()
        print("== فایل‌های تازه‌ی همین ساعت ==")
        for m, f in sorted(recent, reverse=True)[:8]:
            ago = (now - m) / 60
            tag = "  ← لاگی که تحلیل می‌خواند" if f == LOG else ""
            print(f"  {ago:5.0f} دقیقه پیش  {f.name}{tag}")

    offenders: list[tuple[float, str, str, str]] = []
    counts = {"clean": 0, "stale": 0, "unknown": 0}
    since = {"clean": 0, "stale": 0, "unknown": 0}
    start_epoch = now - up if up else None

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
        kind = classify(r)
        counts[kind] += 1
        ts = to_epoch(r.get("closed_at") or r.get("closed_utc"))
        if start_epoch and ts is not None:
            # هم بعد از استارت، هم در ساعت گذشته. مهر زمانیِ آینده (ساعت محلی
            # که UTC خوانده شده) نباید ردیفِ روز قبل را «تازه» جا بزند.
            if ts >= start_epoch - 5 and ts <= now + 60:
                since[kind] += 1
                if kind != "clean":
                    offenders.append((ts, kind, str(r.get("symbol") or "?"),
                                      str(r.get("exit_reason") or r.get("reason") or "?")))

    print()
    print("== ردیف ==")
    print(f"  کل تاریخچه:  سالم {counts['clean']}   کهنه {counts['stale']}   ناشناخته {counts['unknown']}")
    if up:
        print(f"  عمر راننده: {up/60:.0f} دقیقه")
        print(f"  پس از استارت: سالم {since['clean']}   کهنه {since['stale']}   ناشناخته {since['unknown']}")
    else:
        print("  عمر راننده نامعلوم — زمان‌بندی «پس از استارت» قابل محاسبه نیست.")

    print()
    print("== حکم ==")

    # ۱) اول از همه: آیا مقایسه روی داده‌ی تازه است؟
    if (now - mtime) > STALE_LOG_S and (up or 0) > STALE_LOG_S:
        print(f"  ⚠ لاگ {(now-mtime)/60:.0f} دقیقه است دست نخورده، در حالی که راننده زنده است.")
        print("    ⇒ «پس از استارت» از روی همان ردیف‌های کهنه حساب شده و به کد کهنه ربطی ندارد.")
        print("    ⇒ قبل از هر تصمیمی، فایل تازه را پیدا کنیم:")
        print()
        print("      ls -lt ~/trade-mcp-live/logs/*.jsonl | head -5")
        print()
        print("    فایلی که بالای این لیست است، همان است که راننده می‌نویسد.")
        if counts["clean"]:
            print(f"    (تاریخچه {counts['clean']} ردیف سالم دارد ⇒ کد سالم لود شده است.)")
        elif since["stale"]:
            print(f"    (ولی {since['stale']} ردیف کهنه هم هست که با همین فایل قابل توضیح نیست.)")
        return 0

    # شاهد مستقیم و بی‌واسطه: آیا آخرین ردیفِ لاگ stop_initial دارد؟
    last_kind = "?"
    try:
        for line in reversed(LOG.read_text(encoding="utf-8", errors="replace").splitlines()):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            r = json.loads(line)
            if isinstance(r, dict) and r.get("event") in (None, "TRADE_CLOSED"):
                last_kind = classify(r)
                break
    except Exception:
        pass
    print()
    print(f"  آخرین ردیف لاگ: {last_kind}"
          + ("   ⇒ کد نو دارد می‌نویسد ✓" if last_kind == "clean" else
             "   ⇒ کد نو ندارد ✗" if last_kind == "stale" else ""))

    # اگر همین حالا ردیف سالم تولید شده، هیچ «کهنه‌ی» مشکوکی حکم را عوض نمی‌کند.
    if since["clean"] or last_kind == "clean":
        print()
        print(f"  ✓✓ راننده دارد ردیف سالم می‌نویسد"
              f" ({since['clean']} ردیف از استارت به این‌سو).")
        print("     کد نو در حافظه است. فقط صبر لازم است — چیزی را نبند.")
        if since["clean"] + counts["clean"] < NEED:
            left = NEED - counts["clean"]
            print(f"     {left} ردیف سالم دیگر لازم است (۴.۲ در ساعت ≈ {left/4.2:.1f} ساعت).")
        return 0

    # ۲) آیا ردیفی پس از استارت، کهنه نوشته شد؟
    if since["stale"] or since["unknown"]:
        if offenders:
            print()
            for ts, kind, sym, reason in offenders[:5]:
                stamp = time.strftime("%H:%M:%S", time.localtime(ts))
                print(f"    {stamp}  {sym}  {reason}  ({kind})")
        print(f"  ✗ {since['stale']} ردیف پس از استارت راننده بسته شد ولی stop_initial ندارد.")
        print("    ⇒ کد نو در حافظه‌ی این پروسه نیست. صبر کردن فایده ندارد.")
        print("    ⇒ راننده را ببند، verify_live_fixes.sh را بزن، دوباره استارت کن.")
        return 0

    if since["clean"] + since["stale"] + since["unknown"] > 0 and (now - mtime) > STALE_LOG_S:
        print("  ⚠ ردیف «تازه» شمرده شد ولی خود فایل دست‌نخورده است — مهر زمانی‌ها")
        print("    با ساعت این ماشین نمی‌خوانند. به «پس از استارت» اعتماد نکن و")
        print("    به‌جایش آخرین خط لاگ را با چشم ببین.")
        return 0

    if counts["clean"] >= NEED:
        print(f"  ✓✓ {counts['clean']} ردیف سالم — تحلیل پهنای استاپ حالا معنی دارد.")
        return 0

    if up and up < 900:
        print(f"  ~ راننده {up/60:.0f} دقیقه است بالا آمده. هنوز وقت بستن نبوده.")
        print(f"  {NEED-counts['clean']} ردیف سالم لازم است. بعد از ۷ ساعت برگرد.")
        return 0

    if since["clean"] == 0 and (up or 0) > 7200:
        print("  ⚠ دو ساعت گذشته و یک ردیف هم بسته نشده — بازار یا راننده را چک کن.")
        return 0

    if since["clean"]:
        rate = (since["clean"] + since["stale"] + since["unknown"]) / max((up or 3600) / 3600, 0.25)
        left = NEED - counts["clean"]
        print(f"  ✓ راننده دارد ردیف می‌بندد: {rate:.1f} در ساعت")
        print(f"  {left} ردیف سالم مانده ≈ {left/max(rate,0.5):.1f} ساعت")
    else:
        print("  ✓ راننده زنده است، ولی هنوز ردیفِ تازه‌ای نبسته.")
        if counts["clean"]:
            print(f"    تاریخچه {counts['clean']} ردیف سالم دارد ⇒ کد سالم لود می‌شود.")
        print("    صبر کن — این حالت طبیعی است.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
