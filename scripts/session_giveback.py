#!/usr/bin/env python3
"""سود جلسه: اوج می‌گیرد و برمی‌گردد؟

    sh ./sessiongive --logs-dir ~/trade-mcp-live/logs

فقط می‌خواند. ORDERS=0.

مشاهده: هر بار امروز لایو باز شد، حدود نیم ساعت بعد به +۳۰ دلار رسید و
بعد برگشت. سؤال: این یک الگوی روزانه است یا تصادف سه اجرا؟

این با «giveback» در سطح *معامله* فرق دارد — آن یکی بسته شد. این یکی
در سطح *جلسه* است: اگر سود جمعی روز به اوج رسید و برگشت، قاعده‌ی
«وقتی سود جلسه به X رسید، برای امروز بس کن» می‌تواند کمک کند.

ولی دو هشدار که اسکریپت خودش می‌گوید:
  ۱) با ۵ روز، هر آستانه‌ای که انتخاب کنیم به همان ۵ روز fit شده است.
  ۲) سه اجرای امروز یک روزند، نه سه مشاهده. شمارش جلسه ≠ شمارش روز.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.1"


def num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def pick(r, keys):
    for k in keys:
        if r.get(k) is not None:
            return r[k]
    return None


def load(logs: Path) -> list[dict]:
    rows, seen = [], set()
    for f in sorted(logs.glob("*trades*.jsonl")):
        for line in f.open(encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if not isinstance(r, dict) or r.get("event") not in (None, "TRADE_CLOSED"):
                continue
            c = num(pick(r, ("closed_at",)))
            sym = pick(r, ("symbol",))
            if not c or not sym:
                continue
            key = (str(sym), round(c, 3), round(num(pick(r, ("net_pnl_usd",))), 4))
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "symbol": str(sym),
                "closed": c,
                "pnl": num(pick(r, ("net_pnl_usd",))),
                "date": datetime.fromtimestamp(c, tz=timezone.utc).strftime("%Y-%m-%d"),
            })
    rows.sort(key=lambda r: r["closed"])
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="session profit giveback (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    args = ap.parse_args()

    rows = load(args.logs_dir)
    if len(rows) < 30:
        print("معامله‌ی کافی نیست.", file=sys.stderr)
        return 2

    by_day: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_day[r["date"]].append(r)

    print("=" * 84)
    print(f"SESSION GIVEBACK  —  سود جلسه اوج می‌گیرد و برمی‌گردد؟   [v{SCRIPT_VERSION}]")
    print("=" * 84)
    print(f"  {len(rows)} معامله روی {len(by_day)} روز")
    print()
    print(f"  {'روز':12s} {'معامله':>6s} {'پایان':>9s} {'اوج':>9s} {'کف':>9s}"
          f" {'برگشت از اوج':>13s} {'%':>6s}")
    print("  " + "-" * 74)

    days = []
    for d in sorted(by_day):
        rs = by_day[d]
        cum, cur, peak, trough = [], 0.0, 0.0, 0.0
        for r in rs:
            cur += r["pnl"]
            cum.append(cur)
            peak = max(peak, cur)
            trough = min(trough, cur)
        final = cum[-1]
        give = peak - final
        pct = (100.0 * give / peak) if peak > 0 else None
        name = d if len(d) <= 10 else d[:10]
        pcts = f"{pct:5.0f}%" if pct is not None else "   —"
        print(f"  {name:12s} {len(rs):>6d} {final:>+9.2f} {peak:>+9.2f} {trough:>+9.2f}"
              f" {give:>13.2f} {pcts:>6s}")
        days.append({"date": d, "n": len(rs), "final": final, "peak": peak,
                     "trough": trough, "give": give, "cum": cum})

    print()
    peaks = [d["peak"] for d in days]
    gives = [d["give"] for d in days]
    pos_peak = [d for d in days if d["peak"] > 0]
    print(f"  روزهایی که به اوج مثبت رسیدند: {len(pos_peak)} از {len(days)}")
    if pos_peak:
        print(f"  میانه‌ی اوج: {statistics.median(d['peak'] for d in pos_peak):+.2f}"
              f"   میانه‌ی برگشت: {statistics.median(d['give'] for d in pos_peak):.2f}")
        gave_most = [d for d in pos_peak if d["give"] > 0.5 * d["peak"]]
        print(f"  روزهایی که بیش از نیمی از اوج را برگرداندند: {len(gave_most)}"
              f" از {len(pos_peak)}")

    # ── آیا قاعده‌ی «در X بس کن» کمک می‌کرد؟ ──
    print()
    print("=" * 84)
    print("قاعده: «وقتی سود جمعی روز به X رسید، بقیه‌ی آن روز را معامله نکن»")
    print("=" * 84)
    base = sum(d["final"] for d in days)
    print(f"  پایه (بدون قاعده): {base:+.2f} روی {len(days)} روز")
    print()
    print(f"  {'قاعده':>8s} {'نتیجه':>10s} {'تفاوت':>10s} {'روزهای فعال':>13s} {'کمک/ضرر':>12s}")
    print("  " + "-" * 60)
    results = []
    for x in (10, 20, 30, 40, 50, 75, 100):
        total = 0.0
        helped = hurt = 0
        active = 0
        for d in days:
            got, stopped = 0.0, False
            for p in d["cum"]:
                if stopped:
                    break
                got = p
                if p >= x:
                    stopped = True
            if any(p >= x for p in d["cum"]):
                active += 1
            total += got
            if got > d["final"] + 1e-9:
                helped += 1
            elif got < d["final"] - 1e-9:
                hurt += 1
        results.append((x, total, total - base, helped, hurt))
        print(f"  {x:>8d} {total:>+10.2f} {total-base:>+10.2f}"
              f" {active:>7d}/{len(days):<5d} {helped:>5d}/{hurt:<5d}")

    print()
    best = max(results, key=lambda t: t[2])
    print(f"  بهترین آستانه روی همین داده: {best[0]}  ({best[2]:+.2f})")
    print()
    print("  ⚠ این عدد **فیت‌شده** روی همین روزهاست. آستانه‌ای که این‌جا")
    print(f"    بهترین است، روی {len(days)} روز انتخاب شده. فردا ممکن است")
    print("    بدترین باشد. این یک الگو نیست، یک برازش است.")

    # ── تقسیم زمانی: آیا آستانه در نیمه‌ی دوم هم کار می‌کند؟ ──
    if len(days) >= 4:
        print()
        print("=" * 84)
        print("آزمون واقعی: آستانه را روی نیمه‌ی اول انتخاب کن، در نیمه‌ی دوم امتحان کن")
        print("=" * 84)
        half = len(days) // 2
        d1, d2 = days[:half], days[half:]

        def run(dayset, x):
            t = 0.0
            for d in dayset:
                got, stopped = 0.0, False
                for p in d["cum"]:
                    if stopped:
                        break
                    got = p
                    if p >= x:
                        stopped = True
                t += got
            return t

        base1 = sum(d["final"] for d in d1)
        base2 = sum(d["final"] for d in d2)
        best1 = max((run(d1, x) - base1, x) for x in (10, 20, 30, 40, 50, 75, 100))
        print(f"  نیمه‌ی اول  ({len(d1)} روز): بهترین آستانه = {best1[1]}, تفاوت {best1[0]:+.2f}")
        if best1[1] == 0:
            print("  ⓘ بهترین آستانه با تفاوت ۰ — هیچ آستانه‌ای در نیمه‌ی اول کمک نکرد.")
            print("    پس چیزی برای انتقال به نیمه‌ی دوم نیست.")
        else:
            got2 = run(d2, best1[1]) - base2
            print(f"  نیمه‌ی دوم ({len(d2)} روز): همان آستانه {best1[1]} → تفاوت {got2:+.2f}")
            if got2 > 0:
                print()
                print("  ✓ در نیمه‌ی دوم هم کمک کرد. یک علامت است.")
            else:
                print()
                print("  ✗ در نیمه‌ی دوم کمک نکرد. آستانه‌ی نیمه‌ی اول برازش بود.")

    print()
    print("  ⓘ «جلسه» و «روز» یکی نیستند. سه ری‌استارت امروز = سه جلسه،")
    print("    ولی یک روز. قاعده‌ای که روی جلسه بسته می‌شود، در یک روز")
    print("    بهتر از قاعده‌ای است که روی روز بسته می‌شود — ولی شمارش")
    print("    جلسه، تعداد مشاهدات را الکی زیاد می‌کند.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
