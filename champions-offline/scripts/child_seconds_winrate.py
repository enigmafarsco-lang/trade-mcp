#!/usr/bin/env python3
"""اسکن زمان شروع فرزند با معیار وین‌ریت — روی معامله‌های واقعی کاربر. ORDERS=0.

خواسته‌ی کاربر: روی همه‌ی معاملات، یک «زمان شروع فرزند» (ثانیه بعد از ورود
مادر) پیدا کن که اگر فرزند آن لحظه باز شود، در ‎۹۰٪ معامله‌هایی که مادر در
آن لحظه در سود است، فرزند سودده بسته شود.

روش: برای هر X از شبکه‌ی زمانی (۰٫۵ تا ۳۰ ثانیه) و هر آستانه‌ی سود شناور
(۰، ۰٫۳، ۰٫۵، ۱٫۰ دلار):
  * مادرهایی که در X زنده‌اند و سود شناورشان (mid نسبت به entry) از آستانه
    بالاتر است انتخاب می‌شوند.
  * فرزند هم‌جهت (۲ لگ، هر لگ ۰٫۱ لات) با ask/bid اجرایی همان لحظه باز و
    با خروج مادر بسته می‌شود (اسپرد واقعی خورده می‌شود).
  * وین‌ریت، خالص، میانگین برد/باخت و بدترین فرزند گزارش می‌شود.

محافظ‌ها (چون اسکن روی ۱۰۱ مادر یعنی ده‌ها مقایسه و ‎۹۰٪ شانسی راحت ساخته
می‌شود):
  * هر ردیف n خودش را دارد؛ ردیف‌های کم‌نمونه جدا علامت می‌خورند.
  * «کاندید» فقط وقتی اعلام می‌شود که: ‎win% >= 90 روی کل، خالص > ۰، و روی
    هر دو نیمه‌ی زمانی ‎win% >= 75 با حداقل ۴ فرزند در هر نیمه.
  * منحنی کامل زمانی (آستانه‌ی ۰) چاپ می‌شود تا کاربر کل شکل را ببیند، نه
    فقط نقطه‌ی منتخب را.

اجرا:
    python3 scripts/child_seconds_winrate.py \
        --tick-file ~/gold-second-ticks-XAUUSD/gold-second-ticks-2026-11-25_to_2026-12-04_9days.jsonl \
        --trades-json ~/gold-second-ticks-XAUUSD/trades.json --out child_winrate.json
"""
from __future__ import annotations

import argparse
import bisect
import json
import statistics as st
import sys
from pathlib import Path

USD_PER_MOVE_PER_LEG = 10.0
X_GRID = [0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30]
MINP_GRID = [0.0, 0.3, 0.5, 1.0]


def load_ticks(path: Path):
    ts_l, bid_l, ask_l = [], [], []
    with path.open() as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
                ts = float(r.get("ts", r.get("t"))); bid = float(r.get("bid", r.get("b"))); ask = float(r.get("ask", r.get("a")))
            except (ValueError, TypeError, AttributeError):
                continue
            if ts <= 0 or bid <= 0 or ask <= 0 or ask < bid:
                continue
            ts_l.append(ts); bid_l.append(bid); ask_l.append(ask)
    order = sorted(range(len(ts_l)), key=lambda i: ts_l[i])
    ts_l = [ts_l[i] for i in order]; bid_l = [bid_l[i] for i in order]; ask_l = [ask_l[i] for i in order]
    mid_l = [(b + a) / 2 for b, a in zip(bid_l, ask_l)]
    return ts_l, bid_l, ask_l, mid_l


def scan_one(moms, ts_l, bid_l, ask_l, mid_l, direction, x_sec, min_profit, legs):
    kids = []
    for m in moms:
        if m["hold"] <= x_sec:
            continue
        i = bisect.bisect_left(ts_l, m["t0"] + x_sec)
        if i >= len(ts_l) or ts_l[i] >= m["t_exit"] or i > m["exit_idx"]:
            continue
        if direction * (mid_l[i] - m["entry"]) <= min_profit:
            continue
        entry_exec = ask_l[i] if direction > 0 else bid_l[i]
        exit_exec = bid_l[m["exit_idx"]] if direction > 0 else ask_l[m["exit_idx"]]
        kids.append({"mother_i": m["i"], "day": m["day"],
                     "pnl": round(direction * (exit_exec - entry_exec) * USD_PER_MOVE_PER_LEG * legs, 2)})
    return kids


def wstats(kids):
    n = len(kids)
    if not n:
        return {"n": 0, "win_pct": 0.0, "net": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "worst": 0.0}
    wins = [k["pnl"] for k in kids if k["pnl"] > 0]
    losses = [k["pnl"] for k in kids if k["pnl"] <= 0]
    return {"n": n, "win_pct": round(100.0 * len(wins) / n, 1),
            "net": round(sum(k["pnl"] for k in kids), 2),
            "avg_win": round(st.mean(wins), 2) if wins else 0.0,
            "avg_loss": round(st.mean(losses), 2) if losses else 0.0,
            "worst": min(k["pnl"] for k in kids)}


def main():
    ap = argparse.ArgumentParser(description="Child start-time scan by win rate (ORDERS=0)")
    ap.add_argument("--tick-file", required=True)
    ap.add_argument("--trades-json", required=True)
    ap.add_argument("--child-legs", type=float, default=2.0)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    raw = json.loads(Path(a.trades_json).expanduser().read_text())
    agree_long = sum(1 for m in raw if (m["exit"] - m["entry"]) * m["pnl"] > 0)
    agree_short = sum(1 for m in raw if (m["exit"] - m["entry"]) * m["pnl"] < 0)
    direction = 1 if agree_long >= agree_short else -1
    ts_l, bid_l, ask_l, mid_l = load_ticks(Path(a.tick_file).expanduser())
    if not ts_l:
        raise SystemExit("no usable ticks")
    spreads = [ak - b for b, ak in zip(bid_l, ask_l)]
    print(f"{len(raw)} mothers, direction {'BUY' if direction > 0 else 'SELL'}; "
          f"{len(ts_l):,} ticks, median spread {st.median(spreads):.2f}", file=sys.stderr)

    moms = []
    for i, m in enumerate(sorted(raw, key=lambda r: r["entry_ts"])):
        t0 = m["entry_ts"]; t_exit = t0 + m["hold_sec"]
        xi = bisect.bisect_right(ts_l, t_exit) - 1
        if xi < 0:
            continue
        moms.append({"i": i, "day": m["day"], "t0": t0, "t_exit": t_exit,
                     "entry": m["entry"], "pnl": m["pnl"], "hold": m["hold_sec"], "exit_idx": xi})
    half = len(moms) // 2

    rows = []
    for x in X_GRID:
        for mp in MINP_GRID:
            kids = scan_one(moms, ts_l, bid_l, ask_l, mid_l, direction, x, mp, a.child_legs)
            s = wstats(kids)
            h1 = wstats([k for k in kids if k["mother_i"] < half])
            h2 = wstats([k for k in kids if k["mother_i"] >= half])
            rows.append({"x": x, "min_profit": mp, "full": s, "first": h1, "second": h2})

    cands = [r for r in rows if r["full"]["win_pct"] >= 90 and r["full"]["net"] > 0
             and r["first"]["n"] >= 4 and r["second"]["n"] >= 4
             and r["first"]["win_pct"] >= 75 and r["second"]["win_pct"] >= 75]
    cands.sort(key=lambda r: (r["full"]["n"], r["full"]["net"]), reverse=True)

    print("\n== time curve (mother in profit > 0 at X, child exits with mother) ==")
    print(f"  {'X(s)':>5} {'n':>4} {'win%':>6} {'net':>9} {'avgW':>7} {'avgL':>7} {'worst':>8}")
    for r in rows:
        if r["min_profit"] != 0.0:
            continue
        s = r["full"]
        print(f"  {r['x']:>5} {s['n']:>4} {s['win_pct']:>6} {s['net']:>+9.2f} "
              f"{s['avg_win']:>+7.2f} {s['avg_loss']:+7.2f} {s['worst']:+8.2f}")
    print("\n== rows with win% >= 90 anywhere (check n and net before believing) ==")
    hot = [r for r in rows if r["full"]["win_pct"] >= 90 and r["full"]["n"] >= 3]
    hot.sort(key=lambda r: r["full"]["win_pct"], reverse=True)
    if not hot:
        print("  none with n>=3")
    for r in hot[:15]:
        s = r["full"]
        print(f"  x={r['x']}s minP={r['min_profit']}: n={s['n']} win% {s['win_pct']} net {s['net']:+.2f} "
              f"avgW {s['avg_win']:+.2f} avgL {s['avg_loss']:+.2f} worst {s['worst']:+.2f} "
              f"| H1 n={r['first']['n']} {r['first']['win_pct']}% H2 n={r['second']['n']} {r['second']['win_pct']}%")
    print("\n== VALIDATED candidates (win%>=90 overall, net>0, both halves win%>=75, >=4 kids/half) ==")
    if not cands:
        print("  NONE — no child start time met the 90% rule with stability on this data.")
    for r in cands:
        s = r["full"]
        print(f"  x={r['x']}s minP={r['min_profit']}: n={s['n']} win% {s['win_pct']} net {s['net']:+.2f} "
              f"worst {s['worst']:+.2f} | H1 {r['first']['win_pct']}% (n={r['first']['n']}) "
              f"H2 {r['second']['win_pct']}% (n={r['second']['n']})")

    if a.out:
        Path(a.out).write_text(json.dumps({"rows": rows, "validated_candidates": cands},
                                          ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"wrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
