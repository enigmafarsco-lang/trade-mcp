#!/usr/bin/env python3
"""جدول نقاط ورود فرزند — برای هر کندل ورود X جدا. read-only, ORDERS=0.

پارامتر آماری (تعریف کاربر): نقطه‌ی ورود فرزند متغیر است. برای هر X:

  «اگر تا کندل X مادر هنوز باز بود و در سود بود (سود شناور > ۰)، فرزند
   هم‌جهت با مادر، با همان لات، در بسته‌شدن کندل X وارد می‌شود و با
   خروج مادر بسته می‌شود.»

برای هر X جدول می‌دهد: چند مادر در آن نقطه باز و در سود بودند، و فرزند
از آن نقطه تا خروج مادر در مجموع/به‌طور میانگین چقدر ساخته (دلار قیمتی
منهای اسپرد ورود فرزند). هیچ شرط خلاف روندی نیست؛ فرزند همیشه هم‌جهت
مادر است.

اجرا:
    python3 scripts/child_entry_points.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

X_GRID = [1, 2, 3, 5, 7, 10, 15, 20, 25, 30, 40, 50, 60, 75, 100, 125, 150, 200]


def main():
    ap = argparse.ArgumentParser(description="Child entry-point statistics table (ORDERS=0)")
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
    ap.add_argument("--min-r", type=float, default=0.0,
                    help="minimum floating R at candle X (default 0 = any profit)")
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

    report = {"source": source, "min_r": a.min_r, "variants": {}}
    for name in a.variants:
        trs = sorted(trades.get(name, []), key=lambda t: t["opened_at"])
        prepared = []
        for tr in trs:
            got = cna.r_path(bars, idx, tr)
            if not got:
                continue
            oi, path = got
            prepared.append((tr, oi, path))

        rows = []
        for x in X_GRID:
            n_open = 0
            child_nets, child_rs = [], []
            for tr, oi, path in prepared:
                if len(path) - 1 <= x:
                    continue  # mother already closed by candle X
                n_open += 1
                if path[x] <= a.min_r:
                    continue  # mother not in profit at candle X
                stop = tr["initial_stop_dist_price"]
                vol = tr.get("volume") or 0.0
                mult = (tr["initial_risk_usd"] / (stop * vol)) if vol else 100.0
                spread_cost = (spreads[oi + x] if oi + x < len(spreads) else 0.30) * vol * mult
                child_r = path[-1] - path[x]
                child_nets.append(child_r * tr["initial_risk_usd"] - spread_cost)
                child_rs.append(child_r)
            if child_nets:
                rows.append({"x": x, "mothers_open": n_open, "mothers_in_profit": len(child_nets),
                             "child_total_usd": round(sum(child_nets), 2),
                             "child_avg_usd": round(st.mean(child_nets), 2),
                             "child_median_usd": round(st.median(child_nets), 2),
                             "child_avg_R": round(st.mean(child_rs), 3),
                             "child_best_usd": round(max(child_nets), 2),
                             "child_worst_usd": round(min(child_nets), 2)})
            else:
                rows.append({"x": x, "mothers_open": n_open, "mothers_in_profit": 0,
                             "child_total_usd": 0.0, "child_avg_usd": 0.0,
                             "child_median_usd": 0.0, "child_avg_R": 0.0,
                             "child_best_usd": 0.0, "child_worst_usd": 0.0})
        report["variants"][name] = {"trades": len(trs), "rows": rows}

        print(f"\n===== {name}: {len(trs)} trades | child entry-point table "
              f"(mother open & floating > {a.min_r}R at candle X) =====")
        print(f"  {'entry candle':>12} {'open':>5} {'in profit':>9} {'child total $':>13} "
              f"{'avg $':>8} {'median $':>9} {'avg R':>7} {'best $':>8} {'worst $':>8}")
        for r in rows:
            print(f"  {r['x']:>12} {r['mothers_open']:>5} {r['mothers_in_profit']:>9} "
                  f"{r['child_total_usd']:>+13.2f} {r['child_avg_usd']:>+8.2f} "
                  f"{r['child_median_usd']:>+9.2f} {r['child_avg_R']:>+7.3f} "
                  f"{r['child_best_usd']:>+8.2f} {r['child_worst_usd']:>+8.2f}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
