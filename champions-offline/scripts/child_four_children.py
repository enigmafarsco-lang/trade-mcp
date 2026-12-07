#!/usr/bin/env python3
"""تست چهار فرزند روی برنده‌ی تست دو فرزند — read-only, ORDERS=0.

ساختار (تعریف کاربر): مادر ‎۱x؛ هر سه/چهار معامله با مادر خارج می‌شوند.
  فرزند اول: کندل ۲، حجم ‎۲x
  فرزند دوم: کندل ۵، حجم ‎۳x
  فرزند سوم: بین اولی و دومی (کندل ۳ یا ۴)، حجم ‎۴x
  فرزند چهارم: یکی یا دو کندل بعد از دومی (کندل ۶ یا ۷)، حجم ‎۵x

هر فرزند فقط وقتی وارد می‌شود که مادر در کندل ورودش باز و در سود باشد؛
هم‌جهت با مادر، اسپرد ورود هر فرزند جدا کسر می‌شود. چهار حالت
(سوم ∈ {۳,۴} × چهارم ∈ {۶,۷}) گزارش می‌شود: هر فرزند جدا، جمع چهار
فرزند، و سبد (مادرها + فرزندها)، در کنار مرجع دوفرزندی (اول+دوم).

اجرا:
    python3 scripts/child_four_children.py --mt5-csv "$CSV" --variants baseline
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

MAX_CANDLE = 220


def main():
    ap = argparse.ArgumentParser(description="Four children test (ORDERS=0)")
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

        # child net at 1x for EVERY candle (exit with mother)
        tot = {}  # candle -> (total_usd, n)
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

        def C(x, mult):
            s, n = tot.get(x, (0.0, 0))
            return round(mult * s, 2), n

        base_two = round(C(2, 2.0)[0] + C(5, 3.0)[0], 2)
        cases = []
        for x3 in (3, 4):
            for x4 in (6, 7):
                c1, n1 = C(2, 2.0)
                c2, n2 = C(5, 3.0)
                c3, n3 = C(x3, 4.0)
                c4, n4 = C(x4, 5.0)
                total = round(c1 + c2 + c3 + c4, 2)
                cases.append({"child3_candle": x3, "child4_candle": x4,
                              "child1_c2_2x": c1, "n1": n1,
                              "child3_4x": c3, "n3": n3,
                              "child2_c5_3x": c2, "n2": n2,
                              "child4_5x": c4, "n4": n4,
                              "children_total": total,
                              "basket": round(mothers_net + total, 2),
                              "added_by_3rd_4th": round(total - base_two, 2)})
        report["variants"][name] = {"trades": len(trs), "mothers_net": mothers_net,
                                    "two_children_c1c2": base_two, "cases": cases}

        print(f"\n===== {name}: {len(trs)} trades, mothers net {mothers_net:+.2f} | "
              f"two-children reference (c1@2 2x + c2@5 3x): {base_two:+.2f} =====")
        print(f"  {'case':<14} {'child1@2 2x':>12} {'child3 4x':>11} {'child2@5 3x':>12} "
              f"{'child4 5x':>11} {'total $':>11} {'basket $':>11} {'added 3+4':>10}")
        for cs in cases:
            label = f"c3@{cs['child3_candle']}, c4@{cs['child4_candle']}"
            print(f"  {label:<14} {cs['child1_c2_2x']:>+12.2f} {cs['child3_4x']:>+11.2f} "
                  f"{cs['child2_c5_3x']:>+12.2f} {cs['child4_5x']:>+11.2f} "
                  f"{cs['children_total']:>+11.2f} {cs['basket']:>+11.2f} "
                  f"{cs['added_by_3rd_4th']:>+10.2f}")
        print(f"  (n: child1 {cases[0]['n1']}, child2 {cases[0]['n2']}, "
              f"child3 {[cs['n3'] for cs in cases]}, child4 {[cs['n4'] for cs in cases]})")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
