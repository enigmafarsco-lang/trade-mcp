#!/usr/bin/env python3
"""سود/زیان روی لاگ‌ها با قاعده‌ی ساده — و همه‌ی انتخاب‌ها از روزهای *قبل*.

    sh ./simple

فقط می‌خواند. ORDERS=0.

قاعده:
  هر روز صبح، از معاملاتِ تا دیروز:
    ۱) نمادی که جمعش منفی‌ترین است را بردار (تا ۳ نماد)
    ۲) ساعتی که جمعش منفی‌ترین است را بردار (تا ۲ ساعت)
  بعد فقط امروز را با همان قاعده حساب کن.
  تا زمانی که ۵ روز گذشته نباشد، هیچ حذفی انجام نمی‌شود.

این «از آینده چیزی نمی‌داند» را واقعاً رعایت می‌کند: انتخاب از قبل از
روز انجام می‌شود، نه از همان روز.

و گزینه‌ی --oracle هم دارد: همان قاعده ولی با نگاه به همان روز.
آن عدد سقف است، نه انتظار. برای مقایسه چاپ می‌شود تا تفاوت دیده شود.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.2"
WARMUP_DAYS = 1   # یک روز کافی است: انتخاب از *دیروز* انجام می‌شود، نه از امروز
MAX_BAD_SYMBOLS = 3
MAX_BAD_HOURS = 2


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


def load(logs: Path):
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
            c, sym = num(pick(r, ("closed_at",))), pick(r, ("symbol",))
            if not c or not sym:
                continue
            key = (str(sym), round(c, 3), round(num(pick(r, ("net_pnl_usd",))), 4))
            if key in seen:
                continue
            seen.add(key)
            dt = datetime.fromtimestamp(c, tz=timezone.utc)
            rows.append({"sym": str(sym), "t": c, "pnl": num(pick(r, ("net_pnl_usd",))),
                         "day": dt.strftime("%Y-%m-%d"), "hour": dt.hour})
    rows.sort(key=lambda r: r["t"])
    return rows


def worst(items):
    """(کلید، جمع) با منفی‌ترین جمع."""
    agg = defaultdict(float)
    for k, v in items:
        agg[k] += v
    ranked = sorted(agg.items(), key=lambda kv: kv[1])
    return [k for k, v in ranked if v < 0]


def run(rows, oracle=False, drop_sym=True, drop_hour=True):
    days = sorted({r["day"] for r in rows})
    kept_total = 0.0
    dropped_total = 0.0
    log = []
    for i, d in enumerate(days):
        today = [r for r in rows if r["day"] == d]
        if len(days) - i <= 0:
            continue
        if oracle:
            hist = today
        else:
            if i < WARMUP_DAYS:
                bad_s, bad_h = [], []
                kept = today
            else:
                hist = [r for r in rows if r["day"] < d]
                bad_s = worst([(r["sym"], r["pnl"]) for r in hist])[:MAX_BAD_SYMBOLS] if drop_sym else []
                bad_h = worst([(r["hour"], r["pnl"]) for r in hist])[:MAX_BAD_HOURS] if drop_hour else []
                kept = [r for r in today if r["sym"] not in bad_s and r["hour"] not in bad_h]
                dropped = [r for r in today if r["sym"] in bad_s or r["hour"] in bad_h]
                dropped_total += sum(r["pnl"] for r in dropped)
                log.append((d, len(today), len(kept), sum(r["pnl"] for r in kept), bad_s, bad_h,
                        sum(r["pnl"] for r in today)))
                kept_total += sum(r["pnl"] for r in kept)
                continue
        if not oracle:
            kept_total += sum(r["pnl"] for r in kept)
            log.append((d, len(today), len(kept), sum(r["pnl"] for r in kept), [], [],
                        sum(r["pnl"] for r in today)))
        else:
            bad_s = worst([(r["sym"], r["pnl"]) for r in hist])[:MAX_BAD_SYMBOLS] if drop_sym else []
            bad_h = worst([(r["hour"], r["pnl"]) for r in hist])[:MAX_BAD_HOURS] if drop_hour else []
            kept = [r for r in today if r["sym"] not in bad_s and r["hour"] not in bad_h]
            dropped = [r for r in today if r["sym"] in bad_s or r["hour"] in bad_h]
            dropped_total += sum(r["pnl"] for r in dropped)
            kept_total += sum(r["pnl"] for r in kept)
            log.append((d, len(today), len(kept), sum(r["pnl"] for r in kept), bad_s, bad_h,
                        sum(r["pnl"] for r in today)))
    return kept_total, dropped_total, log


def main() -> int:
    ap = argparse.ArgumentParser(description="simple causal replay (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    args = ap.parse_args()

    rows = load(args.logs_dir)
    if len(rows) < 50:
        print("معامله‌ی کافی نیست.", file=sys.stderr)
        return 2

    days = sorted({r["day"] for r in rows})
    base = sum(r["pnl"] for r in rows)

    print("=" * 88)
    print(f"SIMPLE  —  با قاعده‌ی ساده، بدون نگاه به آینده   [v{SCRIPT_VERSION}]")
    print("=" * 88)
    print(f"  {len(rows)} معامله روی {len(days)} روز")
    print(f"  حذف از روز دوم شروع می‌شود: انتخاب‌ها فقط از روزهای *قبل* می‌آیند")
    print(f"  حداکثر {MAX_BAD_SYMBOLS} نماد بد و {MAX_BAD_HOURS} ساعت بد، انتخاب‌شده از روزهای قبل")
    print()

    k1, d1, log1 = run(rows, oracle=False)
    k2, d2, log2 = run(rows, oracle=True)
    k3, d3, _ = run(rows, oracle=False, drop_sym=True, drop_hour=False)
    k4, d4, _ = run(rows, oracle=False, drop_sym=False, drop_hour=True)

    print(f"  {'روز':12s} {'معامله':>7s} {'نگه‌داشته':>10s} {'سود/ضرر':>11s}  {'نمادهای حذف‌شده':30s}")
    print("  " + "-" * 84)
    for d, n, nk, pnl, bs, bh, _base in log1:
        bs_s = ",".join(bs) if bs else "—"
        print(f"  {d:12s} {n:>7d} {nk:>10d} {pnl:>+11.2f}  {bs_s[:30]:30s}")

    print()
    print("=" * 88)
    print("  نتیجه")
    print("=" * 88)
    print(f"  پایه (بدون هیچ حذفی)          {base:>+10.2f}  روی {len(rows)} معامله")
    print()
    print(f"  قاعده‌ی درست (از روزهای قبل):  {k1:>+10.2f}")
    print(f"       نماد بد حذف شود          {k3:>+10.2f}")
    print(f"       ساعت بد حذف شود          {k4:>+10.2f}")
    print(f"  سقف با نگاه به آینده:          {k2:>+10.2f}   ← این عدد به درد نمی‌خورد")
    print()
    applied = [l for l in log1 if l[4] or l[5]]
    applied_n = len(applied)
    gap = k2 - k1
    print(f"  فاصله‌ی بین «واقعی» و «آرزو»: {gap:+.2f}")
    if gap > 50:
        print("  ⚠ قاعده‌ی «از روزهای قبل» بخشی از چیزی که با نگاه به آینده")
        print("    به‌دست می‌آید را از دست می‌دهد. این طبیعی است، نه یک باگ.")
    print()
    print(f"  قاعده فقط در {applied_n} روز از {len(days)} روز اجرا شد.")
    if applied_n:
        app_base = sum(l[6] for l in applied)
        app_rule = sum(l[3] for l in applied)
        print(f"    روی همان روزها:  پایه {app_base:+.2f}  →  با قاعده {app_rule:+.2f}"
              f"  ({app_rule-app_base:+.2f})")
        pos = sum(1 for l in applied if l[3] > 0)
        print(f"    از این {applied_n} روز، {pos} روز مثبت شد.")
        print("  ⓘ کل عدد پایه با «همان روزها» فرق دارد، چون روزهای اجرا‌نشده")
        print("    هم در جمع پایه هستند.")
    kept_n = sum(l[2] for l in log1)
    print(f"  با قاعده: {kept_n} معامله از {len(rows)}")
    if kept_n:
        print(f"  هر معامله: {k1/kept_n:+.2f}")
    print()
    if applied_n <= 4:
        print(f"  ⚠ این عدد روی {applied_n} روز ساخته شده. با {applied_n} روز،")
        print("    «قاعده» و «شانس» قابل تفکیک نیستند. این عدد یک نتیجه نیست،")
        print("    یک مشاهده است.")
    print("  ⓘ انتخاب «بدترین نماد» از تاریخچه، وقتی تاریخچه کوتاه است، همان")
    print("    دو نمادی را برمی‌دارد که همه می‌دانند. این لبه نیست — این همان")
    print("    حذف نماد است، فقط خودکار.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
