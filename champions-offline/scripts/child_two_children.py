#!/usr/bin/env python3
"""تست دو فرزند — فرزند اول کندل ۱، فرزند دوم با فاصله. ORDERS=0.

ساختار (تعریف کاربر): مادر ‎۱x؛ فرزند اول در کندل ۱، فرزند دوم در
کندل ۵ (با فاصله از اولی). هر فرزند فقط وقتی وارد می‌شود که مادر در
کندل ورودش هنوز باز و در سود باشد؛ هم‌جهت با مادر، خروج با مادر،
اسپرد ورود هر فرزند جدا کسر می‌شود.

حالت‌های لات که گزارش می‌شوند:
  S1: فرزند اول ‎۱x، فرزند دوم ‎۲x
  S2: جابه‌جایی لات‌ها — اول ‎۲x، دوم ‎۱x
  S3: به‌جای ‎۱x در فرزند اول ‎۳x — اول ‎۳x، دوم ‎۲x
  S4: به‌جای ‎۱x در فرزند دوم ‎۳x — اول ‎۲x، دوم ‎۳x

به‌علاوه «جدول فاصله»: فرزند اول ثابت در کندل ۱، کندل ورود فرزند دوم
از روی شبکه‌ی کندلی اسکن می‌شود تا فاصله از روی آمار خوانده شود.
برای هر حالت: سود فرزند اول تنها، سود فرزند دوم تنها، جمع، و سبد
(مادرها + دو فرزند).

اجرا:
    python3 scripts/child_two_children.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

X_GRID = [1, 2, 3, 5, 7, 10, 15, 20, 25, 30, 40, 50, 60, 75, 100, 125, 150, 200]
SCENARIOS = [("S1", 1.0, 2.0), ("S2", 2.0, 1.0), ("S3", 3.0, 2.0), ("S4", 2.0, 3.0)]


def main():
    ap = argparse.ArgumentParser(description="Two children: child1 candle 1, child2 later (ORDERS=0)")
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
    ap.add_argument("--x1", type=int, default=1, help="child1 entry candle")
    ap.add_argument("--x2", type=int, default=5, help="child2 entry candle")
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

    report = {"source": source, "x1": a.x1, "x2": a.x2, "variants": {}}
    for name in a.variants:
        trs = sorted(trades.get(name, []), key=lambda t: t["opened_at"])
        mothers_net = round(sum(t["net_after_cost_usd"] for t in trs), 2)

        per_x = {x: [] for x in X_GRID}  # child net at 1x lot per entry candle
        for tr in trs:
            got = cna.r_path(bars, idx, tr)
            if not got:
                continue
            oi, path = got
            stop = tr["initial_stop_dist_price"]
            vol = tr.get("volume") or 0.0
            mult = (tr["initial_risk_usd"] / (stop * vol)) if vol else 100.0
            for x in X_GRID:
                if len(path) - 1 <= x or path[x] <= a.min_r:
                    continue
                spread_cost = (spreads[oi + x] if oi + x < len(spreads) else 0.30) * vol * mult
                per_x[x].append((path[-1] - path[x]) * tr["initial_risk_usd"] - spread_cost)

        def tot(x):
            return round(sum(per_x.get(x, [])), 2), len(per_x.get(x, []))

        c1_1x, n1 = tot(a.x1)
        fixed = []
        for sname, m1, m2 in SCENARIOS:
            c2_1x, n2 = tot(a.x2)
            c1, c2 = round(m1 * c1_1x, 2), round(m2 * c2_1x, 2)
            fixed.append({"scenario": sname, "child1_mult": m1, "child2_mult": m2,
                          "n1": n1, "child1_usd": c1, "n2": n2, "child2_usd": c2,
                          "combined_usd": round(c1 + c2, 2),
                          "basket_usd": round(mothers_net + c1 + c2, 2)})
        gap_rows = []
        for x2 in X_GRID:
            if x2 <= a.x1:
                continue
            c2_1x, n2 = tot(x2)
            row = {"x2": x2, "gap": x2 - a.x1, "n2": n2, "child2_1x_usd": c2_1x}
            for sname, m1, m2 in SCENARIOS:
                row[f"combined_{sname}"] = round(m1 * c1_1x + m2 * c2_1x, 2)
            gap_rows.append(row)
        report["variants"][name] = {"trades": len(trs), "mothers_net": mothers_net,
                                    "fixed_scenarios": fixed, "gap_scan": gap_rows}

        print(f"\n===== {name}: {len(trs)} trades, mothers net {mothers_net:+.2f} | "
              f"child1 @ candle {a.x1} (n={n1}, at 1x: {c1_1x:+.2f}), child2 @ candle {a.x2} =====")
        print(f"  {'case':<5} {'lots':>7} {'child1 $':>10} {'child2 $':>10} {'combined $':>11} {'basket $':>10}")
        for f in fixed:
            print(f"  {f['scenario']:<5} {f['child1_mult']:.0f}x/{f['child2_mult']:.0f}x    "
                  f"{f['child1_usd']:>+10.2f} {f['child2_usd']:>+10.2f} "
                  f"{f['combined_usd']:>+11.2f} {f['basket_usd']:>+10.2f}")
        print(f"\n  -- gap scan: child1 fixed @ candle {a.x1}; child2 entry candle varies --")
        print(f"  {'X2':>4} {'gap':>4} {'n2':>4} {'child2@1x $':>12} {'S1 comb':>10} {'S2 comb':>10} "
              f"{'S3 comb':>10} {'S4 comb':>10}")
        for r in gap_rows:
            print(f"  {r['x2']:>4} {r['gap']:>4} {r['n2']:>4} {r['child2_1x_usd']:>+12.2f} "
                  f"{r['combined_S1']:>+10.2f} {r['combined_S2']:>+10.2f} "
                  f"{r['combined_S3']:>+10.2f} {r['combined_S4']:>+10.2f}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
