#!/usr/bin/env python3
"""قانون فرزندِ ثانیه‌ای روی معامله‌های واقعی کاربر — read-only, ORDERS=0.

قانون (تعریف خود کاربر، ۲۰۲۶-۱۲-۰۶):
  X ثانیه بعد از ورود مادر، اگر مادر هنوز باز بود و سود شناورش (حرکت قیمت
  به نفع مادر) >= min-profit دلار بود، فرزند هم‌جهت با child-legs لگ باز کن
  (هر لگ ۰٫۱ لات = ‎$۱۰ به ازای هر ‎$۱ حرکت)؛ خروج فرزند = خروج مادر.

مادرها از trades.json واقعی سیستم تیک‌ثانیه‌ای خوانده می‌شوند (همان فایلی
که کنار خروجی gold-second-ticks است) و قیمت لحظه‌ی X و خروج از فایل تیک
{ts,bid,ask} گرفته می‌شود: فرزند با ask می‌خرد / با bid می‌فروشد (برعکس
برای sell) تا اسپرد واقعی خورده شود. جهت مادر از خود فایل برازش می‌شود
(علامت pnl در برابر exit-entry) و مبنای قیمت entry/exit با تیک لحظه‌ی
ورود/خروج اعتبارسنجی و چاپ می‌شود.

اجرا:
    python3 scripts/child_seconds_analysis.py \
        --tick-file ~/gold-second-ticks-XAUUSD/gold-second-ticks-2026-11-25_to_2026-12-04_9days.jsonl \
        --trades-json ~/gold-second-ticks-XAUUSD/trades.json \
        --x-sec 5 --min-profit-usd 1.0 --child-legs 2 --out child_seconds.json
"""
from __future__ import annotations

import argparse
import bisect
import json
import statistics as st
import sys
from pathlib import Path

USD_PER_MOVE_PER_LEG = 10.0  # 0.1 lot gold: $10 per $1.00 move


def load_ticks(path: Path):
    ts_l, bid_l, ask_l = [], [], []
    skipped = 0
    with path.open() as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
                ts = float(r.get("ts", r.get("t")))
                bid = float(r.get("bid", r.get("b")))
                ask = float(r.get("ask", r.get("a")))
            except (ValueError, TypeError, AttributeError):
                skipped += 1
                continue
            if ts <= 0 or bid <= 0 or ask <= 0 or ask < bid:
                skipped += 1
                continue
            ts_l.append(ts); bid_l.append(bid); ask_l.append(ask)
    order = sorted(range(len(ts_l)), key=lambda i: ts_l[i])
    ts_l = [ts_l[i] for i in order]; bid_l = [bid_l[i] for i in order]; ask_l = [ask_l[i] for i in order]
    mid_l = [(b + a) / 2 for b, a in zip(bid_l, ask_l)]
    return ts_l, bid_l, ask_l, mid_l, skipped


def first_ge(ts_l, t):
    i = bisect.bisect_left(ts_l, t)
    return i if i < len(ts_l) else None


def last_le(ts_l, t):
    i = bisect.bisect_right(ts_l, t) - 1
    return i if i >= 0 else None


def main():
    ap = argparse.ArgumentParser(description="Seconds-scale child rule on real trades (ORDERS=0)")
    ap.add_argument("--tick-file", required=True)
    ap.add_argument("--trades-json", required=True)
    ap.add_argument("--x-sec", type=float, default=5.0)
    ap.add_argument("--min-profit-usd", type=float, default=1.0)
    ap.add_argument("--child-legs", type=float, default=2.0)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    mothers = json.loads(Path(a.trades_json).expanduser().read_text())
    print(f"{len(mothers)} mothers from {a.trades_json}", file=sys.stderr)
    # direction fit from the file itself: does pnl grow with (exit-entry)?
    agree_long = sum(1 for m in mothers if (m["exit"] - m["entry"]) * m["pnl"] > 0)
    agree_short = sum(1 for m in mothers if (m["exit"] - m["entry"]) * m["pnl"] < 0)
    direction = 1 if agree_long >= agree_short else -1
    print(f"direction fit: long agrees {agree_long}, short agrees {agree_short} "
          f"-> mothers treated as {'BUY' if direction > 0 else 'SELL'}", file=sys.stderr)
    # bookkeeping check: recorded pnl vs (exit-entry)*legs*$10
    errs = [abs(m["pnl"] - direction * (m["exit"] - m["entry"]) * m["legs"] * USD_PER_MOVE_PER_LEG)
            for m in mothers]
    print(f"pnl recompute: median |err| ${st.median(errs):.2f} (legs*10 $/move basis)", file=sys.stderr)

    ts_l, bid_l, ask_l, mid_l, skipped = load_ticks(Path(a.tick_file).expanduser())
    if not ts_l:
        raise SystemExit("no usable ticks")
    spreads = [ak - b for b, ak in zip(bid_l, ask_l)]
    print(f"{len(ts_l):,} ticks loaded, skipped {skipped}, "
          f"median spread {st.median(spreads):.2f}", file=sys.stderr)

    # price-basis validation: recorded entry/exit vs mid at those moments
    e_err, x_err = [], []
    for m in mothers:
        i = first_ge(ts_l, m["entry_ts"])
        if i is not None:
            e_err.append(abs(m["entry"] - mid_l[i]))
        j = last_le(ts_l, m["entry_ts"] + m["hold_sec"])
        if j is not None:
            x_err.append(abs(m["exit"] - mid_l[j]))
    if e_err:
        print(f"entry vs tick-mid at entry_ts: median |diff| {st.median(e_err):.2f}", file=sys.stderr)
    if x_err:
        print(f"exit vs tick-mid at exit time: median |diff| {st.median(x_err):.2f}", file=sys.stderr)

    children = []
    funnel = {"mothers": len(mothers), "alive_at_x": 0, "no_tick_before_exit": 0,
              "profit_condition_met": 0}
    for m in mothers:
        t0 = m["entry_ts"]; t_exit = t0 + m["hold_sec"]
        if m["hold_sec"] <= a.x_sec:
            continue
        funnel["alive_at_x"] += 1
        i = first_ge(ts_l, t0 + a.x_sec)
        if i is None or ts_l[i] >= t_exit:
            funnel["no_tick_before_exit"] += 1
            continue
        profit_move = direction * (mid_l[i] - m["entry"])
        if profit_move < a.min_profit_usd:
            continue
        funnel["profit_condition_met"] += 1
        j = last_le(ts_l, t_exit)
        if j is None or j <= i:
            continue
        entry_exec = ask_l[i] if direction > 0 else bid_l[i]
        exit_exec = bid_l[j] if direction > 0 else ask_l[j]
        child_pnl = direction * (exit_exec - entry_exec) * USD_PER_MOVE_PER_LEG * a.child_legs
        children.append({"day": m["day"], "entry_ts": t0, "mother_pnl": round(m["pnl"], 2),
                         "mother_legs": m["legs"], "mother_hold_sec": round(m["hold_sec"], 1),
                         "profit_move_at_x": round(profit_move, 2),
                         "child_pnl": round(child_pnl, 2)})

    tot = round(sum(c["child_pnl"] for c in children), 2)
    mothers_all = round(sum(m["pnl"] for m in mothers), 2)
    wins = [c for c in children if c["child_pnl"] > 0]
    by_day = {}
    for c in children:
        by_day[c["day"]] = round(by_day.get(c["day"], 0.0) + c["child_pnl"], 2)
    report = {"rule": {"x_sec": a.x_sec, "min_profit_usd": a.min_profit_usd,
                       "child_legs": a.child_legs, "exit": "with mother"},
              "direction": "BUY" if direction > 0 else "SELL",
              "funnel": funnel, "children_net": tot,
              "children_n": len(children),
              "children_win_pct": round(100.0 * len(wins) / len(children), 1) if children else 0,
              "best_child": max((c["child_pnl"] for c in children), default=0.0),
              "worst_child": min((c["child_pnl"] for c in children), default=0.0),
              "mothers_net_all": mothers_all,
              "basket_mothers_plus_children": round(mothers_all + tot, 2),
              "children_by_day": by_day, "children": children}
    print(f"\nfunnel: {funnel}")
    print(f"children: n={len(children)} net {tot:+.2f} win% {report['children_win_pct']} "
          f"best {report['best_child']:+.2f} worst {report['worst_child']:+.2f}")
    print(f"mothers all: {mothers_all:+.2f} | basket with children: {report['basket_mothers_plus_children']:+.2f}")
    print(f"children by day: {by_day}")
    for c in children:
        print(f"  {c['day']} hold {c['mother_hold_sec']:>5}s legs {c['mother_legs']} "
              f"move@x {c['profit_move_at_x']:+.2f} mother {c['mother_pnl']:+.2f} child {c['child_pnl']:+.2f}")
    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
