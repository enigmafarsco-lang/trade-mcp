#!/usr/bin/env python3
"""ده فرزند با ضریب ‎۲x تا ‎۱۰x — چیدمان از روی قوی‌ترین کندل‌ها. ORDERS=0.

مادر ‎۱x است (مثلاً ‎۰٫۰۱ لات) و حجم هر فرزند فقط ضریبی از مادر است:
فرزند ‎۲x یعنی دو برابر مادر، ‎۱۰x یعنی ده برابر مادر. ده کندلِ دارای
بیشترین سود فرزندِ ‎۱x انتخاب می‌شوند و ضریب‌ها از روی قدرت کندل چیده
می‌شوند: قوی‌ترین کندل ‎۱۰x، بعدی ‎۱۰x (سقف بازه برای فرزند دهم)، بعد
‎۹x، ‎۸x، ... تا ‎۲x.

قانون علّی: هر فرزند فقط وقتی وارد می‌شود که مادر در کندل ورودِ همان
فرزند باز و در سود شناور باشد؛ نتیجه‌ی نهایی معامله استفاده نمی‌شود.
همه‌ی فرزندها هم‌جهت با مادرند و با خروج مادر بسته می‌شوند؛ اسپرد ورود
هر فرزند جدا کسر می‌شود.

اجرا:
    python3 scripts/child_ten_children.py --mt5-csv "$CSV" --variants baseline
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
CHILD_COUNT = 10
# assigned to candles ranked by 1x strength, strongest first
MULTIPLIERS_BY_STRENGTH = [10.0, 10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0]


def main():
    ap = argparse.ArgumentParser(description="Ten children, multipliers 2x..10x (ORDERS=0)")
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

        ranked = sorted(tot.items(), key=lambda kv: kv[1][0], reverse=True)
        chosen = [(x, s, n) for x, (s, n) in ranked[:CHILD_COUNT]]
        assignment = {x: m for (x, _s, _n), m in zip(chosen, MULTIPLIERS_BY_STRENGTH)}
        children = []
        for x, s, n in sorted(chosen):  # chronological in the table
            m = assignment[x]
            children.append({"candle": x, "mult": m, "n": n,
                             "usd_1x": round(s, 2), "usd": round(m * s, 2)})
        total = round(sum(k["usd"] for k in children), 2)
        basket = round(mothers_net + total, 2)
        report["variants"][name] = {
            "trades": len(trs), "mothers_net": mothers_net,
            "multipliers_by_strength": MULTIPLIERS_BY_STRENGTH,
            "children": children, "children_total": total, "basket": basket,
            "top_candles_1x": [{"candle": x, "n": n, "usd_1x": round(s, 2)}
                               for x, (s, n) in ranked[:25]],
        }

        print(f"\n===== {name}: {len(trs)} trades, mothers net {mothers_net:+.2f} =====")
        print("-- ten children (mother 1x; child lot = multiplier x mother) --")
        print(f"  {'candle':>6} {'mult':>5} {'n':>4} {'1x $':>11} {'child $':>11}")
        for k in children:
            print(f"  {k['candle']:>6} {k['mult']:>4.0f}x {k['n']:>4} "
                  f"{k['usd_1x']:>+11.2f} {k['usd']:>+11.2f}")
        print(f"  TOTAL children {total:+.2f} | basket {basket:+.2f}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
