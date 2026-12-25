#!/usr/bin/env python3
"""چگالی معاملات مادر نسبت به بازشدن سشن‌ها — با ساعت تابستانی.

جدول ساعتِ ثابت UTC برای سشن‌ها درست نیست: بازشدن لندن در UTC بین
فصل‌ها ۰۷ یا ۰۸ است و بازشدن نیویورک ۱۲ یا ۱۳. این اسکریپت هر معامله
را نسبت به بازشدن همان سشن به وقت محلی می‌سنجد:

  لندن: 08:00 به وقت Europe/London
  نیویورک: 08:00 به وقت America/New_York

برای هر سشن، سطل‌ها «چند ساعت بعد از بازشدن سشن» هستند (عدد منفی یعنی
چند ساعت قبل از بازشدن همان سشن در همان روز محلی). برای هر سطل: تعداد
معاملات مادرِ سرانجام‌سودده و سرانجام‌ضررده و درصد هرکدام از کل گروه
خودش، کل معاملات، و سهم سودده داخل همان سطل.

اجرا:
    python3 scripts/mother_session_density.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

SESSIONS = [
    ("London", "Europe/London", time(8, 0)),
    ("NewYork", "America/New_York", time(8, 0)),
]


def load_data(a):
    if a.mt5_csv:
        csv_path = Path(a.mt5_csv).expanduser()
        bars, spreads, idx = cna.load_bars(csv_path)
        spec = cor.load_spec(csv_path, None)
        stt = csv_path.stat()
        return bars, spreads, spec, f"{csv_path.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", str(csv_path)
    if a.tick_file:
        tf = Path(a.tick_file).expanduser()
        bars, spreads, _m = cor.load_s1_ticks([tf])
        spec = cor.load_spec(tf, None)
        stt = tf.stat()
        return bars, spreads, spec, f"{tf.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", f"tick file {tf.name}"
    ld = Path(a.logs_dir).expanduser()
    files = sorted(ld.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
    if not files:
        raise SystemExit(f"No s1_ticks_{a.symbol}_*.jsonl in {ld}")
    bars, spreads, _m = cor.load_s1_ticks(files)
    spec = cor.load_spec(files[0], None)
    sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
    return bars, spreads, spec, sig, f"{len(files)} tick-log files in {ld}"


def pct(n, d):
    return round(100.0 * n / d, 1) if d else 0.0


def rel_bucket(ts, tz_name, open_time):
    tz = ZoneInfo(tz_name)
    local = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(tz)
    open_dt = datetime(local.year, local.month, local.day,
                       open_time.hour, open_time.minute, tzinfo=tz)
    return int(math.floor((float(ts) - open_dt.timestamp()) / 3600.0)), int(open_dt.astimezone(timezone.utc).hour)


def main():
    ap = argparse.ArgumentParser(description="Mother density relative to session opens, DST-aware (ORDERS=0)")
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
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    if sum(bool(x) for x in (a.mt5_csv, a.logs_dir, a.tick_file)) != 1:
        raise SystemExit("give exactly one of --mt5-csv, --logs-dir or --tick-file")
    bars, spreads, spec, data_sig, source = load_data(a)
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
        total = len(trs)
        won = [t for t in trs if t["net_after_cost_usd"] > 0]
        lost = [t for t in trs if t["net_after_cost_usd"] <= 0]
        variant_report = {"trades": total, "won": len(won), "lost": len(lost), "sessions": {}}

        print(f"\n===== {name}: {total} mother trades | won {len(won)} | lost {len(lost)} =====")
        for sname, tz_name, open_time in SESSIONS:
            open_utc_hours = {}
            def bucket_of(t):
                b, oh = rel_bucket(t["opened_at"], tz_name, open_time)
                open_utc_hours[oh] = open_utc_hours.get(oh, 0) + 1
                return b
            all_buckets = [bucket_of(t) for t in trs]
            # second pass is cheap and keeps the code readable
            wb = {}
            lb = {}
            for t in won:
                b, _oh = rel_bucket(t["opened_at"], tz_name, open_time)
                wb[b] = wb.get(b, 0) + 1
            for t in lost:
                b, _oh = rel_bucket(t["opened_at"], tz_name, open_time)
                lb[b] = lb.get(b, 0) + 1
            lo, hi = min(all_buckets), max(all_buckets)
            rows = []
            for b in range(lo, hi + 1):
                wn, ln = wb.get(b, 0), lb.get(b, 0)
                rows.append({"hours_from_open": b, "won_n": wn,
                             "won_pct_of_won": pct(wn, len(won)),
                             "lost_n": ln, "lost_pct_of_lost": pct(ln, len(lost)),
                             "total_n": wn + ln, "total_pct_of_all": pct(wn + ln, total),
                             "won_share_in_bucket_pct": pct(wn, wn + ln)})
            variant_report["sessions"][sname] = {
                "tz": tz_name, "open_local": open_time.strftime("%H:%M"),
                "open_utc_hours_seen": open_utc_hours, "rows": rows}

            print(f"-- hours relative to {sname} open ({open_time.strftime('%H:%M')} {tz_name}); "
                  f"that open is {sorted(open_utc_hours)} UTC depending on season --")
            print(f"  {'hFromOpen':>9} {'wonN':>5} {'won%':>6} {'lostN':>5} {'lost%':>6} {'allN':>5} {'all%':>6} {'wonShare%':>9}")
            for r in rows:
                print(f"  {r['hours_from_open']:>9} {r['won_n']:>5} {r['won_pct_of_won']:>6.1f} "
                      f"{r['lost_n']:>5} {r['lost_pct_of_lost']:>6.1f} {r['total_n']:>5} "
                      f"{r['total_pct_of_all']:>6.1f} {r['won_share_in_bucket_pct']:>9.1f}")
        report["variants"][name] = variant_report

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
