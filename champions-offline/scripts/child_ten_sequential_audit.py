#!/usr/bin/env python3
"""حسابرسی جلو‌رونده‌ی ده فرزند + نسخه‌ی ترتیبیِ توقف بعد از اولین شکست.

دو چیز جدا چک می‌شود:

۱) علّی بودن تصمیم ورود: برای هر معامله و هر کندلِ انتخاب‌شده، سود
شناور فقط از بسته‌شدنِ همان کندل حساب می‌شود (بدون نتیجه‌ی نهایی).
تصمیم‌ها یک بار دیگر فقط با داده‌ی تا همان کندل بازسازی و با اجرای
اصلی مقایسه می‌شوند.

۲) ترتیبی بودن: در نسخه‌ی مستقل، هر فرزند جدا چک می‌شود. در نسخه‌ی
ترتیبی، فرزندها به ترتیب کندل جلو می‌روند؛ اولین کندلِ انتخاب‌شده‌ای
که مادر در آن بسته شده یا در سود شناور نباشد، همان‌جا متوقف می‌شود و
هیچ فرزند بعدی‌ای برای آن مادر باز نمی‌شود — حتی اگر بعداً دوباره به
سود برگردد.

خروج همه‌ی فرزندها با مادر است؛ اسپرد هر فرزند جدا کسر می‌شود. ستون
«مادرِ سرانجام‌برنده/بازنده» فقط کنترل پسینیِ حسابرسی است و در تصمیم
ورود هیچ نقشی ندارد.

اجرا:
    python3 scripts/child_ten_sequential_audit.py --mt5-csv "$CSV" --variants baseline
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
    ap = argparse.ArgumentParser(description="Forward-only audit + sequential ten children (ORDERS=0)")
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

        # Precompute each mother's floating-R path once.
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
                         "sgn": 1.0 if tr["side"] == "buy" else -1.0, "stop": stop})

        def spread_cost(m, x):
            j = m["oi"] + x
            return (spreads[j] if j < len(spreads) else 0.30) * m["vol"] * m["conv"]

        def child_net_1x(m, x):
            return (m["path"][-1] - m["path"][x]) * m["tr"]["initial_risk_usd"] - spread_cost(m, x)

        # Independent 1x totals, entry strictly before the mother's exit point.
        tot = {}
        for m in moms:
            last = len(m["path"]) - 1  # final exit point; children must enter before it
            for x in range(1, min(last, MAX_CANDLE + 1)):
                if m["path"][x] <= a.min_r:
                    continue
                s, n = tot.get(x, (0.0, 0))
                tot[x] = (s + child_net_1x(m, x), n + 1)
        ranked = sorted(tot.items(), key=lambda kv: kv[1][0], reverse=True)
        chosen = [(x, s, n) for x, (s, n) in ranked[:CHILD_COUNT]]
        assignment = {x: mm for (x, _s, _n), mm in zip(chosen, MULTIPLIERS_BY_STRENGTH)}
        candles_sorted = sorted(assignment)

        rows = {x: {"candle": x, "mult": assignment[x], "open": 0, "in_profit": 0,
                    "independent_entries": 0, "sequential_entries": 0,
                    "blocked_but_profitable": 0,
                    "independent_usd": 0.0, "sequential_usd": 0.0}
                for x in candles_sorted}
        prefix_checked = 0
        prefix_mismatch = 0
        audit_final = {"independent": {"won_mother": [0, 0.0], "lost_mother": [0, 0.0]},
                       "sequential": {"won_mother": [0, 0.0], "lost_mother": [0, 0.0]}}

        for m in moms:
            path = m["path"]
            last = len(path) - 1
            blocked = False
            for x in candles_sorted:
                row = rows[x]
                is_open = x < last
                in_profit = False
                if is_open:
                    row["open"] += 1
                    # Prefix-only rebuild of the same decision: bars up to candle x only.
                    prefix_r = m["sgn"] * (bars[m["oi"] + x][4] - m["tr"]["entry"]) / m["stop"]
                    prefix_checked += 1
                    if abs(prefix_r - path[x]) > 1e-9 or (prefix_r > a.min_r) != (path[x] > a.min_r):
                        prefix_mismatch += 1
                    in_profit = path[x] > a.min_r
                    if in_profit:
                        row["in_profit"] += 1
                independent = bool(is_open and in_profit)
                if independent:
                    usd = assignment[x] * child_net_1x(m, x)
                    row["independent_entries"] += 1
                    row["independent_usd"] += usd
                    key = "won_mother" if m["tr"]["net_after_cost_usd"] > 0 else "lost_mother"
                    audit_final["independent"][key][0] += 1
                    audit_final["independent"][key][1] += usd
                sequential = False
                if blocked:
                    if independent:
                        row["blocked_but_profitable"] += 1
                elif independent:
                    sequential = True
                else:
                    blocked = True  # first failed selected candle stops this mother
                if sequential:
                    usd = assignment[x] * child_net_1x(m, x)
                    row["sequential_entries"] += 1
                    row["sequential_usd"] += usd
                    key = "won_mother" if m["tr"]["net_after_cost_usd"] > 0 else "lost_mother"
                    audit_final["sequential"][key][0] += 1
                    audit_final["sequential"][key][1] += usd

        for row in rows.values():
            row["independent_usd"] = round(row["independent_usd"], 2)
            row["sequential_usd"] = round(row["sequential_usd"], 2)
        indep_total = round(sum(r["independent_usd"] for r in rows.values()), 2)
        seq_total = round(sum(r["sequential_usd"] for r in rows.values()), 2)
        for mode in audit_final:
            for key in audit_final[mode]:
                audit_final[mode][key][1] = round(audit_final[mode][key][1], 2)

        report["variants"][name] = {
            "trades": len(trs), "mothers_net": mothers_net,
            "multipliers_by_strength": MULTIPLIERS_BY_STRENGTH,
            "rows": [rows[x] for x in candles_sorted],
            "independent_total": indep_total,
            "independent_basket": round(mothers_net + indep_total, 2),
            "sequential_total": seq_total,
            "sequential_basket": round(mothers_net + seq_total, 2),
            "prefix_checked": prefix_checked, "prefix_mismatch": prefix_mismatch,
            "audit_by_final_mother_outcome_only_for_check": audit_final,
        }

        print(f"\n===== {name}: {len(trs)} trades, mothers net {mothers_net:+.2f} =====")
        print(f"prefix-only decision rebuild: checked {prefix_checked}, mismatches {prefix_mismatch}")
        print(f"  {'candle':>6} {'mult':>5} {'open':>5} {'inProfit':>8} {'indepN':>7} {'seqN':>5} "
              f"{'blocked':>7} {'indep $':>11} {'seq $':>11}")
        for x in candles_sorted:
            r = rows[x]
            print(f"  {x:>6} {r['mult']:>4.0f}x {r['open']:>5} {r['in_profit']:>8} "
                  f"{r['independent_entries']:>7} {r['sequential_entries']:>5} "
                  f"{r['blocked_but_profitable']:>7} {r['independent_usd']:>+11.2f} {r['sequential_usd']:>+11.2f}")
        print(f"  INDEPENDENT total {indep_total:+.2f} | basket {mothers_net + indep_total:+.2f}")
        print(f"  SEQUENTIAL  total {seq_total:+.2f} | basket {mothers_net + seq_total:+.2f}")
        af = audit_final
        print(f"  audit-only split of entered children by final mother outcome: "
              f"independent won {af['independent']['won_mother']} / lost {af['independent']['lost_mother']}; "
              f"sequential won {af['sequential']['won_mother']} / lost {af['sequential']['lost_mother']}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
