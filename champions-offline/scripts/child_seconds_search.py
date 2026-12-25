#!/usr/bin/env python3
"""جستجوی روش/پارامتر فرزند ثانیه‌ای روی معامله‌های واقعی کاربر — ORDERS=0.

به خواسته‌ی کاربر: به‌جای یک کانفیگ ثابت، شبکه‌ای از روش‌ها روی مادرهای
واقعی trades.json و تیک‌های gold-second آزموده می‌شود:

  * زمان فرزند X: 1,2,3,5,8,12 ثانیه بعد از ورود
  * شرط سود شناور مادر در لحظه‌ی X: 0, 0.3, 0.5, 0.8, 1.0, 1.5, 2.0 دلار
  * خروج فرزند: با مادر | استاپ مستقل 0.5 / 1.0 / 1.5 دلار
  * اندازه: پیش‌فرض ۲ لگ (۰٫۱ لات هر لگ، ‎$۱۰ به‌ازای هر ‎$۱ حرکت)

محافظ در برابر داده‌کاوی (بدون این‌ها «بهترین» روی ۱۰۱ مادر یعنی نویز):
  * نیمه‌بندی زمانی: کانفیگ باید روی هر دو نیمه سودده باشد تا «کاندید» شود.
  * سود بدون بهترین فرزند و تعداد فرزند هر نیمه هم چاپ می‌شود.
  * انتخاب روی یک نیمه و قضاوت روی نیمه‌ی دیگر، هر دو جهت.

فرزند با bid/ask اجرایی قیمت می‌خورد (اسپرد واقعی). جهت مادر از خود فایل
برازش می‌شود (pnl در برابر exit-entry).

اجرا:
    python3 scripts/child_seconds_search.py \
        --tick-file ~/gold-second-ticks-XAUUSD/gold-second-ticks-2026-11-25_to_2026-12-04_9days.jsonl \
        --trades-json ~/gold-second-ticks-XAUUSD/trades.json --out child_search.json
"""
from __future__ import annotations

import argparse
import bisect
import itertools
import json
import statistics as st
import sys
from pathlib import Path

USD_PER_MOVE_PER_LEG = 10.0
X_GRID = [1, 2, 3, 5, 8, 12]
MINP_GRID = [0.0, 0.3, 0.5, 0.8, 1.0, 1.5, 2.0]
EXIT_GRID = ["mother", "stop0.5", "stop1.0", "stop1.5"]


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


def sim_children(moms, ts_l, bid_l, ask_l, mid_l, direction, x_sec, min_profit, exit_mode, legs):
    """moms: prepared mother dicts with t0, t_exit, entry, exit_idx."""
    kids = []
    for m in moms:
        if m["hold"] <= x_sec:
            continue
        i = bisect.bisect_left(ts_l, m["t0"] + x_sec)
        if i >= len(ts_l) or ts_l[i] >= m["t_exit"] or i > m["exit_idx"]:
            continue
        if direction * (mid_l[i] - m["entry"]) < min_profit:
            continue
        entry_exec = ask_l[i] if direction > 0 else bid_l[i]
        j_end = m["exit_idx"]
        exit_exec = bid_l[j_end] if direction > 0 else ask_l[j_end]
        if exit_mode != "mother":
            stop_usd = float(exit_mode[4:])
            stop_px = entry_exec - direction * stop_usd
            for k in range(i, j_end + 1):
                px = bid_l[k] if direction > 0 else ask_l[k]
                if (direction > 0 and px <= stop_px) or (direction < 0 and px >= stop_px):
                    exit_exec = px
                    break
        kids.append({"mother_i": m["i"], "day": m["day"],
                     "pnl": round(direction * (exit_exec - entry_exec) * USD_PER_MOVE_PER_LEG * legs, 2),
                     "mother_pnl": m["pnl"]})
    return kids


def stats(kids):
    tot = round(sum(k["pnl"] for k in kids), 2)
    nets = sorted((k["pnl"] for k in kids), reverse=True)
    return {"n": len(kids), "net": tot,
            "win_pct": round(100.0 * sum(1 for k in kids if k["pnl"] > 0) / len(kids), 1) if kids else 0,
            "best": nets[0] if nets else 0.0, "worst": nets[-1] if nets else 0.0,
            "net_wo_best": round(tot - (nets[0] if nets else 0.0), 2)}


def main():
    ap = argparse.ArgumentParser(description="Seconds child-rule method search (ORDERS=0)")
    ap.add_argument("--tick-file", required=True)
    ap.add_argument("--trades-json", required=True)
    ap.add_argument("--child-legs", type=float, default=2.0)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    raw = json.loads(Path(a.trades_json).expanduser().read_text())
    agree_long = sum(1 for m in raw if (m["exit"] - m["entry"]) * m["pnl"] > 0)
    agree_short = sum(1 for m in raw if (m["exit"] - m["entry"]) * m["pnl"] < 0)
    direction = 1 if agree_long >= agree_short else -1
    print(f"{len(raw)} mothers; direction {'BUY' if direction > 0 else 'SELL'} "
          f"(agree long {agree_long} / short {agree_short})", file=sys.stderr)

    ts_l, bid_l, ask_l, mid_l = load_ticks(Path(a.tick_file).expanduser())
    if not ts_l:
        raise SystemExit("no usable ticks")
    spreads = [ak - b for b, ak in zip(bid_l, ask_l)]
    print(f"{len(ts_l):,} ticks; median spread {st.median(spreads):.2f}", file=sys.stderr)

    moms = []
    for i, m in enumerate(sorted(raw, key=lambda r: r["entry_ts"])):
        t0 = m["entry_ts"]; t_exit = t0 + m["hold_sec"]
        xi = bisect.bisect_right(ts_l, t_exit) - 1
        if xi < 0:
            continue
        moms.append({"i": i, "day": m["day"], "t0": t0, "t_exit": t_exit,
                     "entry": m["entry"], "pnl": m["pnl"], "hold": m["hold_sec"],
                     "exit_idx": xi})
    half = len(moms) // 2
    halves = {"first": moms[:half], "second": moms[half:]}
    mothers_net = round(sum(m["pnl"] for m in moms), 2)

    results = []
    for x, mp, ex in itertools.product(X_GRID, MINP_GRID, EXIT_GRID):
        full = sim_children(moms, ts_l, bid_l, ask_l, mid_l, direction, x, mp, ex, a.child_legs)
        h1 = [k for k in full if k["mother_i"] < half]
        h2 = [k for k in full if k["mother_i"] >= half]
        s_full, s1, s2 = stats(full), stats(h1), stats(h2)
        results.append({"x": x, "min_profit": mp, "exit": ex,
                        "full": s_full, "first": s1, "second": s2})

    # candidates: positive in BOTH halves, at least 3 children in each
    cands = [r for r in results if r["first"]["net"] > 0 and r["second"]["net"] > 0
             and r["first"]["n"] >= 3 and r["second"]["n"] >= 3]
    cands.sort(key=lambda r: r["full"]["net"], reverse=True)

    # split-half selection both directions (best on train -> judge on test)
    split = {}
    for train_name, test_name in (("first", "second"), ("second", "first")):
        best = max(results, key=lambda r: r[train_name]["net"])
        split[f"{train_name}->{test_name}"] = {
            "config": {"x": best["x"], "min_profit": best["min_profit"], "exit": best["exit"]},
            "train": best[train_name], "test": best[test_name]}

    print(f"\nmothers net {mothers_net:+.2f} | {len(results)} configs searched")
    print(f"\n== split-half selection (best on train, judged on test) ==")
    for d, s in split.items():
        print(f"  {d}: cfg x={s['config']['x']}s minP={s['config']['min_profit']} exit={s['config']['exit']} "
              f"train {s['train']['net']:+.2f} (n={s['train']['n']}) -> TEST {s['test']['net']:+.2f} (n={s['test']['n']}, "
              f"worst {s['test']['worst']:+.2f}, w/o best {s['test']['net_wo_best']:+.2f})")
    print(f"\n== candidates: positive in BOTH halves, >=3 children each ==")
    if not cands:
        print("  NONE — no method/parameter combo survived both halves.")
    for r in cands[:10]:
        print(f"  x={r['x']}s minP={r['min_profit']} exit={r['exit']}: full {r['full']['net']:+.2f} "
              f"(n={r['full']['n']}, win {r['full']['win_pct']}%, worst {r['full']['worst']:+.2f}, "
              f"w/o best {r['full']['net_wo_best']:+.2f}) | H1 {r['first']['net']:+.2f} (n={r['first']['n']}) "
              f"H2 {r['second']['net']:+.2f} (n={r['second']['n']})")
    print("\nnote: a candidate here is a HYPOTHESIS, not proof — it must survive "
          "fresh days of ticks before any size increase.")

    if a.out:
        Path(a.out).write_text(json.dumps(
            {"mothers": len(moms), "mothers_net": mothers_net,
             "direction": "BUY" if direction > 0 else "SELL",
             "split_half_selection": split,
             "candidates_both_halves": cands, "all_configs": results},
            ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"wrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
