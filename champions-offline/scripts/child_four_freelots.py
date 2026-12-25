#!/usr/bin/env python3
"""چهار فرزند با ضریب لات آزاد — ضریب بزرگ‌تر روی کندل بهتر. ORDERS=0.

مثل اسکن ساختار، ولی ضریب‌های ‎۲x، ‎۳x، ‎۴x، ‎۵x به ترتیب ورود ثابت
نیستند: برای هر چهارتایی کندل، ضریب‌ها طوری چیده می‌شوند که بزرگ‌ترین
ضریب روی قوی‌ترین کندل (بیشترین سود ‎۱x) بنشیند. قانون علّی همان است:
فرزند فقط وقتی مادر در کندل ورودش باز و در سود شناور باشد وارد می‌شود؛
هر چهار فرزند با مادر خارج می‌شوند؛ اسپرد هر فرزند جدا کسر می‌شود.

خروجی: ساختار کاربر (۳،۲۰،۴۰،۶۰) با چیدمان آزاد ضریب‌ها، و ‎۱۰ ساختار
برتر اسکن (کندل‌ها با ضریب اختصاص‌یافته به هر کدام).

اجرا:
    python3 scripts/child_four_freelots.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import heapq
import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

MAX_CANDLE = 220
X_GRID = [1, 2, 3, 5, 7, 10, 15, 20, 25, 30, 40, 50, 60, 75, 100, 125, 150, 200]
USER_CANDLES = [3, 20, 40, 60]
MULT_SET = [5.0, 4.0, 3.0, 2.0]  # descending; assigned to candles by strength


def best_assignment(candles, tot):
    """Assign bigger multipliers to stronger candles (higher 1x total)."""
    order = sorted(candles, key=lambda x: tot.get(x, (0.0, 0))[0], reverse=True)
    return {x: m for x, m in zip(order, MULT_SET)}


def main():
    ap = argparse.ArgumentParser(description="Four children, free lot assignment (ORDERS=0)")
    ap.add_argument("--mt5-csv", default=None)
    ap.add_argument("--logs-dir", default=None)
    ap.add_argument("--tick-file", default=None)
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--variants", nargs="*", default=["baseline"])
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk-pct", type=float, default=1.5)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--cache", default="champions_studio_cache.json")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--min-r", type=float, default=0.0)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    if sum(bool(x) for x in (a.mt5_csv, a.logs_dir, a.tick_file)) != 1:
        raise SystemExit("give exactly one of --mt5-csv, --logs-dir or --tick-file")
    if a.mt5_csv:
        csv_path = Path(a.mt5_csv).expanduser()
        bars, spreads, idx = cna.load_bars(csv_path)
        spec = cor.load_spec(csv_path, None)
        stt = csv_path.stat()
        data_sig = f"{csv_path.resolve()}|{stt.st_size}|{int(stt.st_mtime)}"
        source = str(csv_path)
    elif a.tick_file:
        tf = Path(a.tick_file).expanduser()
        bars, spreads, _m = cor.load_s1_ticks([tf])
        idx = [int(b[0]) for b in bars]
        spec = cor.load_spec(tf, None)
        stt = tf.stat()
        data_sig = f"{tf.resolve()}|{stt.st_size}|{int(stt.st_mtime)}"
        source = f"tick file {tf.name}"
    else:
        ld = Path(a.logs_dir).expanduser()
        files = sorted(ld.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
        if not files:
            raise SystemExit(f"No s1_ticks_{a.symbol}_*.jsonl in {ld}")
        bars, spreads, _m = cor.load_s1_ticks(files)
        idx = [int(b[0]) for b in bars]
        spec = cor.load_spec(files[0], None)
        data_sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
        source = f"{len(files)} tick-log files in {ld}"
    print(f"{len(bars):,} M1 bars loaded ({source})", file=sys.stderr)

    trades = {}
    if not a.no_cache:
        trades = cna.trades_from_cache(data_sig, a.variants, Path(a.cache))
        for v in trades:
            print(f"  {v}: {len(trades[v])} trades from studio cache", file=sys.stderr)
    missing = [v for v in a.variants if v not in trades]
    if missing:
        trades.update(cna.trades_by_replay(bars, spreads, spec, missing, a))

    report = {"source": source, "variants": {}}
    for name in a.variants:
        trs = sorted(trades.get(name, []), key=lambda t: t["opened_at"])
        mothers_net = round(sum(t["net_after_cost_usd"] for t in trs), 2)

        tot = {}  # candle -> (total_usd at 1x, n); causal floating-profit condition
        for tr in trs:
            got = cna.r_path(bars, idx, tr)
            if not got:
                continue
            oi, path = got
            stop = tr["initial_stop_dist_price"]
            vol = tr.get("volume") or 0.0
            mult = (tr["initial_risk_usd"] / (stop * vol)) if vol else 100.0
            for x in range(1, min(len(path) - 1, MAX_CANDLE) + 1):
                if path[x] <= a.min_r:
                    continue
                spread_cost = (spreads[oi + x] if oi + x < len(spreads) else 0.30) * vol * mult
                net = (path[-1] - path[x]) * tr["initial_risk_usd"] - spread_cost
                s, n = tot.get(x, (0.0, 0))
                tot[x] = (s + net, n + 1)

        def evaluate(candles):
            asg = best_assignment(candles, tot)
            kids = [{"candle": x, "mult": asg[x], "n": tot.get(x, (0.0, 0))[1],
                     "usd": round(asg[x] * tot.get(x, (0.0, 0))[0], 2)}
                    for x in sorted(candles)]
            total = round(sum(k["usd"] for k in kids), 2)
            return {"children": kids, "children_total": total,
                    "basket": round(mothers_net + total, 2)}

        user_free = evaluate(USER_CANDLES)

        cand = sorted({x for x in tot if x <= 80} | {x for x in X_GRID if x in tot})
        pos = [x for x in cand if tot[x][0] > 0]
        if len(pos) >= 4:
            cand = pos  # an optimal free-lot structure never needs a negative candle

        def scan_gen():
            for quad in itertools.combinations(cand, 4):
                asg = best_assignment(quad, tot)
                yield (sum(asg[x] * tot[x][0] for x in quad), quad, asg)
        top = []
        for s, q, asg in heapq.nlargest(a.top, scan_gen(), key=lambda t: t[0]):
            top.append({"candles": list(q),
                        "assignment": {str(x): asg[x] for x in q},
                        "children_usd": [round(asg[x] * tot[x][0], 2) for x in q],
                        "ns": [tot[x][1] for x in q],
                        "children_total": round(s, 2),
                        "basket": round(mothers_net + s, 2)})
        report["variants"][name] = {"trades": len(trs), "mothers_net": mothers_net,
                                    "user_candles_free_lots": user_free, "scan_top": top}

        print(f"\n===== {name}: {len(trs)} trades, mothers net {mothers_net:+.2f} =====")
        print(f"-- user candles {USER_CANDLES} with FREE lot assignment --")
        for k in user_free["children"]:
            print(f"   candle {k['candle']:>3}  {k['mult']:.0f}x  n={k['n']:>3}  {k['usd']:>+10.2f}")
        print(f"   TOTAL {user_free['children_total']:+.2f} | basket {user_free['basket']:+.2f}")
        print(f"\n-- free-lot structure scan, top {a.top} (entry order = candle order) --")
        for t in top:
            pairs = ", ".join(f"c{x}:{t['assignment'][str(x)]:.0f}x" for x in t["candles"])
            print(f"  {pairs:<28} each {t['children_usd']}  TOTAL {t['children_total']:+.2f} "
                  f"| basket {t['basket']:+.2f}  n={t['ns']}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
