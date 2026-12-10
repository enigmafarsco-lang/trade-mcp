#!/usr/bin/env python3
"""Print the short version of ``out/ticks_6m.json`` (per symbol: month + worst hours).

The full Persian report lives in ``out/TICKS-6M-FA.md``; this script exists so the
key tables can be read -- or pasted into a chat -- in a screenful.

    python3 scripts/ticks_summary.py --json out/ticks_6m.json
    python3 scripts/ticks_summary.py --json out/ticks_6m.json --top 7
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _bar(value: float, scale: float, width: int = 18) -> str:
    if scale <= 0:
        return ""
    n = int(round(abs(value) / scale * width))
    return ("█" * min(n, width)).ljust(width)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", default="out/ticks_6m.json")
    parser.add_argument("--top", type=int, default=5)
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.json).expanduser().read_text(encoding="utf-8"))
    symbols = [s for s in payload.get("symbols") or [] if s.get("ok")]
    print(f"label time mode: {payload.get('shift_mode')}  "
          f"min trades/hour: {payload.get('min_trades')}")
    grand_n = sum(int(s["overall"]["n"]) for s in symbols)
    grand_net = sum(float(s["overall"]["net"]) for s in symbols)
    print(f"total: {grand_n} trades, net {grand_net:+.2f}$, "
          f"avg {grand_net/grand_n if grand_n else 0:+.3f}$/trade\n")

    for sym in symbols:
        o = sym["overall"]
        print("=" * 78)
        print(f"{sym['symbol']}   ticks={sym['ticks']:,}   trades={int(o['n'])}   "
              f"win={o['win']:.1f}%   net={o['net']:+.2f}$   PF={o['pf']:.2f}   t={o['t']:+.2f}")
        print("-" * 78)
        print(f"{'month':10s}{'n':>6s}{'win%':>7s}{'net$':>11s}{'avg$':>8s}{'PF':>6s}{'t':>7s}")
        for m in sym["months"]:
            print(f"{m['month']:10s}{int(m['n']):>6d}{m['win']:>7.1f}{m['net']:>11.2f}"
                  f"{m['avg']:>8.2f}{m['pf']:>6.2f}{m['t']:>7.2f}")

        hours = [h for h in sym["hours"] if int(h["n"]) >= int(payload.get("min_trades") or 1)]
        if hours:
            scale = max((abs(h["net"]) for h in hours), default=1.0)
            print(f"\nworst {args.top} hours (Tehran):")
            print(f"{'hour':>5s}{'ET(w/s)':>16s}{'n':>5s}{'win%':>7s}{'net$':>10s}"
                  f"{'avg$':>8s}{'t':>7s}  net")
            for h in hours[:args.top]:
                et = _et_range(int(h["hour"]))
                print(f"{h['hour']:>4d}h{et:>16s}{int(h['n']):>5d}{h['win']:>7.1f}"
                      f"{h['net']:>10.2f}{h['avg']:>8.2f}{h['t']:>7.2f}  {_bar(h['net'], scale)}")

        blocks = sym.get("blocks") or []
        if blocks:
            print(f"\nworst 2-hour blocks (Tehran):")
            for b in blocks[:3]:
                print(f"  {b['from']:02d}:00-{b['to']:02d}:59  n={int(b['n']):>4d}  "
                      f"net={b['net']:>9.2f}$  avg={b['avg']:+.2f}$  t={b['t']:+.2f}")

        worst = sym.get("worst") or {}
        if worst.get("worst"):
            w = worst["worst"]
            print(f"\n-> worst hour: {int(w['hour']):02d}:00 Tehran = {_et_range(int(w['hour']))}, "
                  f"n={int(w['n'])}, net={w['net']:+.2f}$, t={w['t']:+.2f}")
            by_month = worst.get("by_month") or {}
            if by_month:
                print("   by month: " + ", ".join(
                    f"{m}:{v['net']:+.0f}$({v['n']})" for m, v in by_month.items()))
        print()
    return 0


def _et_range(tehran_hour: int) -> str:
    def clock(minutes: int) -> str:
        minutes %= 24 * 60
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    winter = int(round((tehran_hour * 60 - 510) % (24 * 60)))
    summer = int(round((tehran_hour * 60 - 450) % (24 * 60)))
    return f"{clock(winter)}/{clock(summer)}"


if __name__ == "__main__":
    raise SystemExit(main())
