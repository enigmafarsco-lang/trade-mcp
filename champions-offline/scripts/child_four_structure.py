#!/usr/bin/env python3
"""چهار فرزند: ساختار کاربر (۳،۲۰،۴۰،۶۰) + اسکن ساختار بهتر. ORDERS=0.

قانون علّی (بدون نگاه به آینده): هر فرزند فقط وقتی وارد می‌شود که مادر
در کندل ورودِ همان فرزند هنوز باز و در سود شناور باشد (اطلاعات همان
لحظه). اینکه معامله در نهایت برنده یا بازنده شده هیچ‌جا استفاده
نمی‌شود. هر چهار فرزند هم‌جهت با مادرند و با خروج مادر بسته می‌شوند؛
اسپرد ورود هر فرزند جدا کسر می‌شود.

  ساختار کاربر: کندل‌های ۳، ۲۰، ۴۰، ۶۰ با حجم‌های پلکانی ‎۲x، ‎۳x، ‎۴x، ‎۵x.
  اسکن ساختار: همه‌ی چهارتایی‌های کندلی (X1<X2<X3<X4) با همان حجم‌های
  پلکانی، مرتب‌شده بر اساس جمع چهار فرزند — تا جای بهتر فرزندها از روی
  آمار خوانده شود.

اجرا:
    python3 scripts/child_four_structure.py --mt5-csv "$CSV" --variants baseline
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
MULTS = [2.0, 3.0, 4.0, 5.0]


def main():
    ap = argparse.ArgumentParser(description="Four children: user structure + better-structure scan (ORDERS=0)")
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

        tot = {}  # candle -> (total_usd at 1x, n); causal: floating > min_r at that candle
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

        def C(x, m):
            s, n = tot.get(x, (0.0, 0))
            return round(m * s, 2), n

        def evaluate(candles, mults):
            kids = [C(x, m) for x, m in zip(candles, mults)]
            total = round(sum(v for v, _n in kids), 2)
            return {"candles": candles, "children": [
                        {"candle": x, "mult": m, "n": n, "usd": v}
                        for x, m, (v, n) in zip(candles, mults, kids)],
                    "children_total": total, "basket": round(mothers_net + total, 2)}

        user_struct = evaluate(USER_CANDLES, MULTS)

        cand = sorted({x for x in tot if x <= 80} | {x for x in X_GRID if x in tot})
        def scan_gen():
            for quad in itertools.combinations(cand, 4):
                yield (sum(m * tot[x][0] for m, x in zip(MULTS, quad)), quad)
        top = [{"candles": list(q), "children_total": round(s, 2),
                "basket": round(mothers_net + s, 2),
                "children_usd": [round(m * tot[x][0], 2) for m, x in zip(MULTS, q)],
                "ns": [tot[x][1] for x in q]}
               for s, q in heapq.nlargest(a.top, scan_gen())]
        report["variants"][name] = {"trades": len(trs), "mothers_net": mothers_net,
                                    "user_structure": user_struct, "scan_top": top}

        print(f"\n===== {name}: {len(trs)} trades, mothers net {mothers_net:+.2f} =====")
        print(f"-- user structure: candles {USER_CANDLES}, lots {MULTS} --")
        for k in user_struct["children"]:
            print(f"   child @ candle {k['candle']:>3}  {k['mult']:.0f}x  n={k['n']:>3}  {k['usd']:>+10.2f}")
        print(f"   TOTAL {user_struct['children_total']:+.2f} | basket {user_struct['basket']:+.2f}")
        print(f"\n-- better-structure scan (lots 2x,3x,4x,5x in entry order), top {a.top} --")
        print(f"  {'candles':<22} {'child $ each':<38} {'total $':>11} {'basket $':>11}")
        for t in top:
            print(f"  {str(t['candles']):<22} {str(t['children_usd']):<38} "
                  f"{t['children_total']:>+11.2f} {t['basket']:>+11.2f}   n={t['ns']}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
