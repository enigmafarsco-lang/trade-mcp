#!/usr/bin/env python3
"""جدول فرزندهای روی مادرهای سرانجام‌بازنده + تست تأخیر اولین فرزند.

چیدمان ده فرزند همان حسابرسی قبلی است (قوی‌ترین کندل‌ها، ضریب ‎۲x تا
‎۱۰x). این اسکریپت دو جدول می‌دهد:

۱) برای هر کندل انتخاب‌شده: فرزندهای واردشده روی مادرهایی که سرانجام
برنده شدند و روی مادرهایی که سرانجام بازنده شدند (تعداد و $). این
برچسبِ نهایی فقط برای حسابرسی است و در شرط ورود استفاده نمی‌شود.

۲) تأخیر اولین فرزند: هیچ فرزندی قبل از کندل D باز نمی‌شود؛ کندل‌ها و
ضریب‌های بعدی همان قبلی‌اند. هر دو حالت مستقل و ترتیبی گزارش می‌شود
تا دیده شود با عقب‌بردن اولین ورود، بخشِ ضرر با چه نرخی کم می‌شود و
بخشِ سود با چه نرخی.

شرط ورود همچنان علّی است: مادر در کندل ورود باز و در سود شناور باشد؛
همه با مادر خارج می‌شوند؛ اسپرد هر فرزند جدا کسر می‌شود.

اجرا:
    python3 scripts/child_loser_delay.py --mt5-csv "$CSV" --variants baseline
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
MULTIPLIERS_BY_STRENGTH = [10.0, 10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0]
DELAYS = [2, 5, 10, 13, 20, 23, 26, 28, 40, 50, 75, 100, 150, 162, 166, 170, 171]


def load_data(a):
    if a.mt5_csv:
        csv_path = Path(a.mt5_csv).expanduser()
        bars, spreads, idx = cna.load_bars(csv_path)
        spec = cor.load_spec(csv_path, None)
        stt = csv_path.stat()
        return bars, spreads, idx, spec, f"{csv_path.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", str(csv_path)
    if a.tick_file:
        tf = Path(a.tick_file).expanduser()
        bars, spreads, _m = cor.load_s1_ticks([tf])
        idx = [int(b[0]) for b in bars]
        spec = cor.load_spec(tf, None)
        stt = tf.stat()
        return bars, spreads, idx, spec, f"{tf.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", f"tick file {tf.name}"
    ld = Path(a.logs_dir).expanduser()
    files = sorted(ld.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
    if not files:
        raise SystemExit(f"No s1_ticks_{a.symbol}_*.jsonl in {ld}")
    bars, spreads, _m = cor.load_s1_ticks(files)
    idx = [int(b[0]) for b in bars]
    spec = cor.load_spec(files[0], None)
    sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
    return bars, spreads, idx, spec, sig, f"{len(files)} tick-log files in {ld}"


def main():
    ap = argparse.ArgumentParser(description="Loser table + first-child delay scan (ORDERS=0)")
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
    bars, spreads, idx, spec, data_sig, source = load_data(a)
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

        moms = []
        for tr in trs:
            got = cna.r_path(bars, idx, tr)
            if not got:
                continue
            oi, path = got
            stop = tr["initial_stop_dist_price"]
            vol = tr.get("volume") or 0.0
            conv = (tr["initial_risk_usd"] / (stop * vol)) if vol else 100.0
            moms.append({"tr": tr, "oi": oi, "path": path, "vol": vol, "conv": conv,
                         "won_final": tr["net_after_cost_usd"] > 0})

        def child_net_1x(m, x):
            j = m["oi"] + x
            spread_cost = (spreads[j] if j < len(spreads) else 0.30) * m["vol"] * m["conv"]
            return (m["path"][-1] - m["path"][x]) * m["tr"]["initial_risk_usd"] - spread_cost

        tot = {}
        for m in moms:
            last = len(m["path"]) - 1
            for x in range(1, min(last, MAX_CANDLE + 1)):
                if m["path"][x] <= a.min_r:
                    continue
                s, n = tot.get(x, (0.0, 0))
                tot[x] = (s + child_net_1x(m, x), n + 1)
        ranked = sorted(tot.items(), key=lambda kv: kv[1][0], reverse=True)
        chosen = [(x, s, n) for x, (s, n) in ranked[:CHILD_COUNT]]
        assignment = {x: mm for (x, _s, _n), mm in zip(chosen, MULTIPLIERS_BY_STRENGTH)}
        candles_sorted = sorted(assignment)

        def evaluate(delay=0, sequential=False):
            use = [x for x in candles_sorted if x >= delay]
            agg = {"delay": delay, "first_candle": use[0] if use else None,
                   "entries": 0, "won_n": 0, "won_usd": 0.0,
                   "lost_n": 0, "lost_usd": 0.0, "net": 0.0}
            per = {x: {"candle": x, "mult": assignment[x], "won_n": 0, "won_usd": 0.0,
                       "lost_n": 0, "lost_usd": 0.0, "net": 0.0} for x in use}
            for m in moms:
                last = len(m["path"]) - 1
                blocked = False
                for x in use:
                    is_open = x < last
                    in_profit = bool(is_open and m["path"][x] > a.min_r)
                    enter = False
                    if sequential:
                        if blocked:
                            enter = False
                        elif in_profit:
                            enter = True
                        else:
                            blocked = True
                    else:
                        enter = in_profit
                    if not enter:
                        continue
                    usd = assignment[x] * child_net_1x(m, x)
                    agg["entries"] += 1
                    agg["net"] += usd
                    per[x]["net"] += usd
                    if m["won_final"]:
                        agg["won_n"] += 1
                        agg["won_usd"] += usd
                        per[x]["won_n"] += 1
                        per[x]["won_usd"] += usd
                    else:
                        agg["lost_n"] += 1
                        agg["lost_usd"] += usd
                        per[x]["lost_n"] += 1
                        per[x]["lost_usd"] += usd
            for d in (agg, *per.values()):
                for k in ("won_usd", "lost_usd", "net"):
                    d[k] = round(d[k], 2)
            agg["basket"] = round(mothers_net + agg["net"], 2)
            return agg, [per[x] for x in use]

        base_seq_agg, base_seq_per = evaluate(0, sequential=True)
        delay_rows = []
        for d in DELAYS:
            ia, _ = evaluate(d, sequential=False)
            sa, _ = evaluate(d, sequential=True)
            if ia["first_candle"] is None:
                continue
            delay_rows.append({"delay": d, "first_candle": ia["first_candle"],
                               "independent": ia, "sequential": sa})

        report["variants"][name] = {
            "trades": len(trs), "mothers_net": mothers_net,
            "candles": candles_sorted, "assignment": {str(k): v for k, v in assignment.items()},
            "baseline_sequential_by_candle_final_split_audit_only": base_seq_per,
            "baseline_sequential": base_seq_agg,
            "delay_scan": delay_rows,
        }

        print(f"\n===== {name}: {len(trs)} trades, mothers net {mothers_net:+.2f} =====")
        print("-- sequential children split by final mother outcome (audit only) --")
        print(f"  {'candle':>6} {'mult':>5} {'wonN':>5} {'won $':>11} {'lostN':>5} {'lost $':>11} {'net $':>11}")
        for r in base_seq_per:
            print(f"  {r['candle']:>6} {r['mult']:>4.0f}x {r['won_n']:>5} {r['won_usd']:>+11.2f} "
                  f"{r['lost_n']:>5} {r['lost_usd']:>+11.2f} {r['net']:>+11.2f}")
        print(f"  TOTAL entries {base_seq_agg['entries']} | won {base_seq_agg['won_usd']:+.2f} | "
              f"lost {base_seq_agg['lost_usd']:+.2f} | net {base_seq_agg['net']:+.2f} | basket {base_seq_agg['basket']:+.2f}")

        print("\n-- first-child delay scan (sequential) --")
        print(f"  {'delay':>6} {'first':>6} {'entries':>7} {'won $':>11} {'lost $':>11} {'net $':>11} {'basket $':>11}")
        for r in delay_rows:
            s = r["sequential"]
            print(f"  {r['delay']:>6} {r['first_candle']:>6} {s['entries']:>7} {s['won_usd']:>+11.2f} "
                  f"{s['lost_usd']:>+11.2f} {s['net']:>+11.2f} {s['basket']:>+11.2f}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
