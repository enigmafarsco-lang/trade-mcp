#!/usr/bin/env python3
"""چگالی زمانی معاملات مادر: ساعت ورود و روز هفته، جدا برای سودده/ضررده.

برای هر ساعت ۰ تا ۲۳ و هر روز هفته، تعداد معاملات مادرِ سرانجام‌سودده و
سرانجام‌ضررده و درصد هرکدام از کل گروه خودش لیست می‌شود؛ همچنین برای
هر گروه، کوچک‌ترین مجموعه‌ی ساعت‌ها/روزهایی که به ۸۰٪ آن گروه می‌رسد
چاپ می‌شود. ساعت و روز از زمان ورود معامله و با همان ساعتِ داخل فایل
(UTC) خوانده می‌شود؛ با --tz-offset-hours می‌شود آن را جابه‌جا کرد.

اجرا:
    python3 scripts/mother_time_density.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def load_data(a):
    if a.mt5_csv:
        csv_path = Path(a.mt5_csv).expanduser()
        bars, spreads, idx = cna.load_bars(csv_path)
        spec = cor.load_spec(csv_path, None)
        stt = csv_path.stat()
        return bars, spec, f"{csv_path.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", str(csv_path)
    if a.tick_file:
        tf = Path(a.tick_file).expanduser()
        bars, spreads, _m = cor.load_s1_ticks([tf])
        spec = cor.load_spec(tf, None)
        stt = tf.stat()
        return bars, spec, f"{tf.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", f"tick file {tf.name}"
    ld = Path(a.logs_dir).expanduser()
    files = sorted(ld.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
    if not files:
        raise SystemExit(f"No s1_ticks_{a.symbol}_*.jsonl in {ld}")
    bars, spreads, _m = cor.load_s1_ticks(files)
    spec = cor.load_spec(files[0], None)
    sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
    return bars, spec, sig, f"{len(files)} tick-log files in {ld}"


def pct(n, d):
    return round(100.0 * n / d, 1) if d else 0.0


def concentration(rows, key, count_key, total, threshold=80.0):
    out = []
    cum = 0
    for r in sorted(rows, key=lambda z: z[count_key], reverse=True):
        if r[count_key] <= 0:
            continue
        cum += r[count_key]
        out.append({"bucket": r[key], "n": r[count_key], "cum_pct": pct(cum, total)})
        if pct(cum, total) >= threshold:
            break
    return out


def main():
    ap = argparse.ArgumentParser(description="Mother trade time density by hour/weekday (ORDERS=0)")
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
    ap.add_argument("--tz-offset-hours", type=float, default=0.0,
                    help="shift entry timestamps before hour/weekday extraction")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    if sum(bool(x) for x in (a.mt5_csv, a.logs_dir, a.tick_file)) != 1:
        raise SystemExit("give exactly one of --mt5-csv, --logs-dir or --tick-file")
    bars, spec, data_sig, source = load_data(a)
    print(f"{len(bars):,} M1 bars loaded ({source})", file=sys.stderr)

    trades = {}
    if not a.no_cache:
        trades = cna.trades_from_cache(data_sig, a.variants, Path(a.cache))
        for v in trades:
            print(f"  {v}: {len(trades[v])} trades from studio cache", file=sys.stderr)
    missing = [v for v in a.variants if v not in trades]
    if missing:
        # trades_by_replay needs spreads/idx only through the replay engine inputs
        if a.mt5_csv:
            _bars, spreads, _idx = cna.load_bars(Path(a.mt5_csv).expanduser())
        elif a.tick_file:
            _bars, spreads, _m = cor.load_s1_ticks([Path(a.tick_file).expanduser()])
        else:
            ld = Path(a.logs_dir).expanduser()
            files = sorted(ld.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
            _bars, spreads, _m = cor.load_s1_ticks(files)
        trades.update(cna.trades_by_replay(bars, spreads, spec, missing, a))

    report = {"source": source, "tz_offset_hours": a.tz_offset_hours, "variants": {}}
    for name in a.variants:
        trs = sorted(trades.get(name, []), key=lambda t: t["opened_at"])
        total = len(trs)
        won = [t for t in trs if t["net_after_cost_usd"] > 0]
        lost = [t for t in trs if t["net_after_cost_usd"] <= 0]

        bar_counts = {"hour": [0] * 24, "weekday": [0] * 7}
        for b in bars:
            dt = datetime.fromtimestamp(float(b[0]) + a.tz_offset_hours * 3600,
                                        tz=timezone.utc)
            bar_counts["hour"][dt.hour] += 1
            bar_counts["weekday"][dt.weekday()] += 1

        def bucket_rows(kind):
            rows = []
            keys = range(24) if kind == "hour" else range(7)
            for k in keys:
                def sel(t):
                    dt = datetime.fromtimestamp(float(t["opened_at"]) + a.tz_offset_hours * 3600,
                                                tz=timezone.utc)
                    return (dt.hour if kind == "hour" else dt.weekday()) == k
                wn = sum(1 for t in won if sel(t))
                ln = sum(1 for t in lost if sel(t))
                rows.append({"bucket": k if kind == "hour" else WEEKDAYS[k],
                             "bar_n": bar_counts[kind][k],
                             "bar_pct_of_bars": pct(bar_counts[kind][k], len(bars)),
                             "won_n": wn, "won_pct_of_won": pct(wn, len(won)),
                             "lost_n": ln, "lost_pct_of_lost": pct(ln, len(lost)),
                             "total_n": wn + ln, "total_pct_of_all": pct(wn + ln, total),
                             "won_share_in_bucket_pct": pct(wn, wn + ln)})
            return rows

        hours = bucket_rows("hour")
        days = bucket_rows("weekday")
        conc = {
            "won_hours_to_80": concentration(hours, "bucket", "won_n", len(won)),
            "lost_hours_to_80": concentration(hours, "bucket", "lost_n", len(lost)),
            "won_weekdays_to_80": concentration(days, "bucket", "won_n", len(won)),
            "lost_weekdays_to_80": concentration(days, "bucket", "lost_n", len(lost)),
        }
        report["variants"][name] = {"trades": total, "won": len(won), "lost": len(lost),
                                    "hours": hours, "weekdays": days, "concentration_80": conc}

        print(f"\n===== {name}: {total} mother trades | won {len(won)} | lost {len(lost)} "
              f"| entry time = file time (UTC{'+offset' if a.tz_offset_hours else ''}) =====")
        print("-- by entry hour --")
        print(f"  {'hour':>4} {'barN':>7} {'bar%':>6} {'wonN':>5} {'won%':>6} {'lostN':>5} {'lost%':>6} {'allN':>5} {'all%':>6} {'wonShare%':>9}")
        for r in hours:
            print(f"  {r['bucket']:>4} {r['bar_n']:>7} {r['bar_pct_of_bars']:>6.1f} {r['won_n']:>5} {r['won_pct_of_won']:>6.1f} "
                  f"{r['lost_n']:>5} {r['lost_pct_of_lost']:>6.1f} {r['total_n']:>5} "
                  f"{r['total_pct_of_all']:>6.1f} {r['won_share_in_bucket_pct']:>9.1f}")
        print("-- by entry weekday --")
        print(f"  {'day':>4} {'barN':>7} {'bar%':>6} {'wonN':>5} {'won%':>6} {'lostN':>5} {'lost%':>6} {'allN':>5} {'all%':>6} {'wonShare%':>9}")
        for r in days:
            print(f"  {r['bucket']:>4} {r['bar_n']:>7} {r['bar_pct_of_bars']:>6.1f} {r['won_n']:>5} {r['won_pct_of_won']:>6.1f} "
                  f"{r['lost_n']:>5} {r['lost_pct_of_lost']:>6.1f} {r['total_n']:>5} "
                  f"{r['total_pct_of_all']:>6.1f} {r['won_share_in_bucket_pct']:>9.1f}")
        print("-- smallest buckets reaching 80% of each group --")
        for k, v in conc.items():
            print(f"  {k}: {v}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
