#!/usr/bin/env python3
"""از ۱۹ نماد باقی‌مانده، کدام‌ها پول درمی‌آورند؟

    sh ./core --logs-dir ~/trade-mcp-live/logs --exclude AUDJPY_i US30_i

فقط می‌خواند. ORDERS=0.

سؤال: `walk` گفت دو نماد را بردار. برداشتیم، دفتر هنوز -۴۲۷ است.
پس سؤال عوض شد: از آن ۱۹ تا، کدام‌ها ارزش معامله شدن دارند؟

سه چیز:
  ۱) هر نماد جدا: چقدر، چند معامله، روی چند روز
  ۲) پریستِ `proven` که خودت تعریف کرده‌ای (NAS100_i + XAGUSD_i)
  ۳) علامت‌های ثبات: نمادی که در نیمه‌ی اول و دوم هر دو مثبت است
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.2"
PROVEN = ("NAS100_i", "XAGUSD_i")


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
            rows.append({"sym": str(sym), "t": c,
                         "pnl": num(pick(r, ("net_pnl_usd",)))})
    rows.sort(key=lambda r: r["t"])
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="which symbols actually make money (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--exclude", nargs="*", default=[])
    args = ap.parse_args()

    rows = load(args.logs_dir)
    if len(rows) < 50:
        print("معامله‌ی کافی نیست.", file=sys.stderr)
        return 2

    drop = set(args.exclude)
    kept = [r for r in rows if r["sym"] not in drop]
    if not kept:
        print("همه حذف شدند.", file=sys.stderr)
        return 2

    def day(r):
        return datetime.fromtimestamp(r["t"], tz=timezone.utc).strftime("%Y-%m-%d")

    # نیمه‌ها بر اساس *روز*، نه وسط بازه‌ی زمانی.
    # وسط بازه در داده‌ی واقعی غلط بود: چهار روز اول هفته روی هم ۸ معامله
    # داشتند، پس وسط بازه تقریباً آخر هفته می‌افتاد و «نیمه۱» برای ۱۵
    # نماد صفر می‌شد.
    all_days = sorted({day(r) for r in kept})
    cut = all_days[len(all_days) // 2]
    h1_days, h2_days = set(all_days[: len(all_days) // 2]), set(all_days[len(all_days) // 2:])
    t_mid = kept[0]["t"]
    for r in kept:
        if day(r) >= cut:
            t_mid = r["t"]
            break

    print("=" * 86)
    print(f"CORE  —  از این نمادها کدام‌ها پول درمی‌آورند؟   [v{SCRIPT_VERSION}]")
    print("=" * 86)
    if drop:
        print(f"  برداشته شده: {', '.join(sorted(drop))}")
    n1 = sum(1 for r in kept if day(r) in h1_days)
    print(f"  {len(kept)} معامله روی {len(all_days)} روز، {len({r['sym'] for r in kept})} نماد")
    print(f"  نیمه‌ی اول ({len(h1_days)} روز، {n1} معامله): {', '.join(sorted(h1_days))}")
    print(f"  نیمه‌ی دوم ({len(h2_days)} روز، {len(kept)-n1} معامله): {', '.join(sorted(h2_days))}")
    if n1 == 0 or n1 == len(kept):
        print("  ✗ تقسیم نیمه‌ها نامتعادل است — ستون نیمه۱/نیمه۲ را نخوان.")
    print()

    stats = defaultdict(lambda: {"n": 0, "pnl": 0.0, "h1": 0.0, "h2": 0.0,
                                 "days": set(), "pos_days": 0})
    by_sym_day = defaultdict(lambda: defaultdict(float))
    for r in kept:
        s = stats[r["sym"]]
        s["n"] += 1
        s["pnl"] += r["pnl"]
        s["days"].add(day(r))
        if day(r) in h1_days:
            s["h1"] += r["pnl"]
        else:
            s["h2"] += r["pnl"]
        by_sym_day[r["sym"]][day(r)] += r["pnl"]

    for sym, d in by_sym_day.items():
        stats[sym]["pos_days"] = sum(1 for v in d.values() if v > 0)

    order = sorted(stats.items(), key=lambda kv: -kv[1]["pnl"])
    print(f"  {'نماد':22s} {'معامله':>6s} {'جمع':>10s} {'دلار/معامله':>12s}"
          f" {'نیمه۱':>9s} {'نیمه۲':>9s} {'روز+':>6s}")
    print("  " + "-" * 82)
    for sym, s in order:
        per = s["pnl"] / s["n"] if s["n"] else 0.0
        print(f"  {sym:22s} {s['n']:>6d} {s['pnl']:>+10.2f} {per:>+12.2f}"
              f" {s['h1']:>+9.2f} {s['h2']:>+9.2f}"
              f" {s['pos_days']:>3d}/{len(s['days']):<2d}")

    pos = [s for k, s in stats.items() if s["pnl"] > 0]
    both = [k for k, s in stats.items() if s["h1"] > 0 and s["h2"] > 0]
    print()
    print(f"  نمادهای سودده: {len(pos)} از {len(stats)}")
    print(f"  نمادهایی که در هر دو نیمه سودده بودند: {len(both)}")
    if both:
        print(f"    {', '.join(sorted(both))}")

    # ── پریست proven ──
    print()
    print("=" * 86)
    print(f"PROVEN  —  {' + '.join(PROVEN)}  (پریستی که خودت تعریف کرده‌ای)")
    print("=" * 86)
    sub = [r for r in kept if r["sym"] in PROVEN]
    if not sub:
        print("  هیچ معامله‌ای از این دو نماد در داده نیست.")
    else:
        tot = sum(r["pnl"] for r in sub)
        h1 = sum(r["pnl"] for r in sub if day(r) in h1_days)
        h2 = tot - h1
        ds = sorted({day(r) for r in sub})
        dd = defaultdict(float)
        for r in sub:
            dd[day(r)] += r["pnl"]
        posd = sum(1 for v in dd.values() if v > 0)
        print(f"  {len(sub)} معامله  {tot:+.2f}  ({tot/len(sub):+.2f} هر معامله)")
        print(f"  نیمه‌ی اول {h1:+.2f}   نیمه‌ی دوم {h2:+.2f}")
        print(f"  روزهای سودده: {posd} از {len(ds)}")
        missing = [p for p in PROVEN if p not in stats]
        if missing:
            print(f"  ⚠ این‌ها در داده نبودند: {', '.join(missing)}")
        print()
        if tot > 0 and h1 > 0 and h2 > 0:
            print("  ✓ هر دو نیمه مثبت. این اولین چیزی است که این هفته")
            print("    در هر دو نیمه مثبت بوده.")
        elif tot > 0:
            print("  ~ جمع مثبت است ولی هر دو نیمه مثبت نیست — یک نیمه دارد کار را می‌کند.")
        else:
            print("  ✗ منفی است. پریست «proven» روی این داده proven نیست.")

    # ── چند نماد برای مثبت شدن لازم است ──
    print()
    print("=" * 86)
    print("اگر فقط نمادهای سودده را نگه داریم")
    print("=" * 86)
    pos_syms = [k for k, s in stats.items() if s["pnl"] > 0]
    pos_sub = [r for r in kept if r["sym"] in pos_syms]
    if pos_sub:
        tot = sum(r["pnl"] for r in pos_sub)
        h1 = sum(r["pnl"] for r in pos_sub if day(r) in h1_days)
        print(f"  {len(pos_syms)} نماد، {len(pos_sub)} معامله (از {len(kept)})")
        print(f"  جمع {tot:+.2f}   نیمه‌ی اول {h1:+.2f}   نیمه‌ی دوم {tot-h1:+.2f}")
        print()
        print("  ⚠ این انتخاب روی همان داده‌ای است که سنجیده می‌شود —")
        print("    «نمادهای سودده» را از آینده می‌دانیم. عدد بالا سقف است،")
        print("    نه انتظار. اگر فردا همان‌ها ببازند، این عدد دروغ بود.")

    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
