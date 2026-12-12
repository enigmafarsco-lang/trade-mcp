#!/usr/bin/env python3
"""مقایسه‌ی چهار حالت روی معاملات مادر baseline. ORDERS=0.

ردیف‌ها:
  ۱) بدون حذف؛
  ۲) حذف ساعت بد: سطل‌های «ساعت نسبت به بازشدن لندن/نیویورک» که
     خالص دلاری‌شان منفی است (با حداقل تعداد معامله) حذف می‌شوند؛
  ۳) حذف زنجیره‌ای: بعد از ۳ ضرر پشت سر هم، از بسته‌شدن سومین ضرر
     تا ‎۳۰۰۰ کندل ورود جدید گرفته نمی‌شود. سه ضرر اول حذف نمی‌شوند؛
  ۴) هر دو حذف با هم (اجتماع دو حذف بالا).

همه‌ی اعداد فقط معاملات مادر baseline هستند، نه فرزندها. فیلترها روی
فهرست معاملات baseline سنجیده می‌شوند؛ بازپخش دوباره‌ی انجین نیست.

اجرا:
    python3 scripts/mother_filters_compare.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import sys
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bad_hours as bh  # noqa: E402
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

SESSIONS = [("London", "Europe/London", time(8, 0)),
            ("NewYork", "America/New_York", time(8, 0))]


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


def rel_bucket(ts, tz_name, open_time):
    tz = ZoneInfo(tz_name)
    local = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(tz)
    open_dt = datetime(local.year, local.month, local.day,
                       open_time.hour, open_time.minute, tzinfo=tz)
    return int(math.floor((float(ts) - open_dt.timestamp()) / 3600.0))


def summarize(kept):
    won = [t for t in kept if t["_won"]]
    lost = [t for t in kept if not t["_won"]]
    return {"kept_trades": len(kept), "won_n": len(won),
            "gross_profit_usd": round(sum(t["net_after_cost_usd"] for t in won), 2),
            "lost_n": len(lost),
            "gross_loss_usd": round(sum(t["net_after_cost_usd"] for t in lost), 2),
            "net_usd": round(sum(t["net_after_cost_usd"] for t in kept), 2)}


def main():
    ap = argparse.ArgumentParser(description="Compare no-filter / bad-hour / loss-chain / both on mothers (ORDERS=0)")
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
    ap.add_argument("--trigger-n", type=int, default=3)
    ap.add_argument("--cooldown", type=int, default=3000)
    ap.add_argument("--min-bucket-n", type=int, default=30,
                    help="کمینه‌ی تعداد مادر در یک پنجره تا بتواند حکم بدهد")
    ap.add_argument("--bad-hour-rule", choices=["count", "dollar"], default="count",
                    help="count: نسبت ضرر/برد + آزمون؛ dollar: قاعده‌ی قدیمی خالص دلاری")
    ap.add_argument("--min-ratio", type=float, default=2.0)
    ap.add_argument("--family-alpha", type=float, default=0.05)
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
        trs = []
        for t in trades.get(name, []):
            e = dict(t)
            e["_open_idx"] = bisect.bisect_left(idx, int(t["opened_at"]))
            e["_close_idx"] = bisect.bisect_right(idx, int(t["closed_at"])) - 1
            e["_won"] = t["net_after_cost_usd"] > 0
            for sname, tz_name, open_time in SESSIONS:
                e[f"_rel_{sname}"] = rel_bucket(t["opened_at"], tz_name, open_time)
            trs.append(e)
        trs.sort(key=lambda t: t["opened_at"])
        mothers_net = round(sum(t["net_after_cost_usd"] for t in trs), 2)

        # bad session-relative buckets: negative dollar net with enough trades
        bad = {}
        bucket_stats = {}
        for sname, _tz, _ot in SESSIONS:
            stats = {}
            for t in trs:
                b = t[f"_rel_{sname}"]
                d = stats.setdefault(b, {"bucket": b, "won_n": 0, "won_usd": 0.0,
                                         "lost_n": 0, "lost_usd": 0.0, "total_n": 0, "net_usd": 0.0})
                d["total_n"] += 1
                d["net_usd"] += t["net_after_cost_usd"]
                if t["_won"]:
                    d["won_n"] += 1
                    d["won_usd"] += t["net_after_cost_usd"]
                else:
                    d["lost_n"] += 1
                    d["lost_usd"] += t["net_after_cost_usd"]
            for d in stats.values():
                for k in ("won_usd", "lost_usd", "net_usd"):
                    d[k] = round(d[k], 2)
                d["loss_profit_ratio"] = (round(abs(d["lost_usd"]) / d["won_usd"], 2)
                                          if d["won_usd"] > 0 else None)
            bucket_stats[sname] = [stats[b] for b in sorted(stats)]

        # ساعت بد: قاعده‌ی پیش‌فرض شمارشی است (نسبت تعداد ضرر/برد + آزمون
        # دوجمله‌ای + بونفرونی) و روی پنجره‌های واقعی نشست، نه سطل دلبخواه.
        # --bad-hour-rule dollar قاعده‌ی قدیمی را برای مقایسه نگه می‌دارد.
        if a.bad_hour_rule == "count" and trs:
            win_total = sum(1 for t in trs if t["_won"])
            counts = {sname: {d["bucket"]: {"won_n": d["won_n"],
                                            "total_n": d["total_n"]}
                              for d in bucket_stats[sname]}
                      for sname, _tz, _ot in SESSIONS}
            window_rows = bh.window_stats(
                counts, baseline_win_rate=win_total / len(trs),
                min_n=a.min_bucket_n, min_ratio=a.min_ratio,
                family_alpha=a.family_alpha)
            bad = {k: set(v) for k, v in bh.bad_buckets_from_windows(window_rows).items()}
            for sname, _tz, _ot in SESSIONS:
                bad.setdefault(sname, set())
        else:
            window_rows = []
            for sname, _tz, _ot in SESSIONS:
                bad[sname] = {d["bucket"] for d in bucket_stats[sname]
                              if d["net_usd"] < 0 and d["total_n"] >= a.min_bucket_n}

        def is_bad_hour(t):
            return any(t[f"_rel_{sname}"] in bad[sname] for sname, _tz, _ot in SESSIONS)

        # loss-chain cooldown: trigger = close of the Nth straight loss (entry order)
        cur = 0
        sid = 0
        for t in trs:
            if not t["_won"]:
                if cur == 0:
                    sid += 1
                cur += 1
                t["_streak_id"] = sid
                t["_streak_pos"] = cur
            else:
                cur = 0
                t["_streak_id"] = 0
                t["_streak_pos"] = 0
        members = {}
        for t in trs:
            if t["_streak_id"]:
                members.setdefault(t["_streak_id"], []).append(t)
        trigger_close_idxs = [ms[a.trigger_n - 1]["_close_idx"]
                              for ms in members.values() if len(ms) >= a.trigger_n]

        def is_chain_skipped(t):
            return any(0 < t["_open_idx"] - ci <= a.cooldown for ci in trigger_close_idxs)

        rows = [
            ("no_filter", summarize(trs)),
            ("bad_hour_only", summarize([t for t in trs if not is_bad_hour(t)])),
            ("chain_only", summarize([t for t in trs if not is_chain_skipped(t)])),
            ("both", summarize([t for t in trs if not is_bad_hour(t) and not is_chain_skipped(t)])),
        ]
        report["variants"][name] = {
            "trades": len(trs), "mothers_net": mothers_net,
            "bad_buckets": {k: sorted(v) for k, v in bad.items()},
            "bucket_stats": bucket_stats,
            "bad_hour_rule": a.bad_hour_rule,
            "bad_hour_windows": [vars(w) for w in window_rows],
            "trigger_n": a.trigger_n, "cooldown": a.cooldown,
            "rows": [{"row": k, **v} for k, v in rows],
        }

        print(f"\n===== {name}: {len(trs)} mother trades (baseline only) | mothers net {mothers_net:+.2f} =====")
        if a.bad_hour_rule == "count":
            print(f"-- bad-hour windows (loss/win >= {a.min_ratio}, n >= {a.min_bucket_n}, "
                  f"p < {a.family_alpha}/{len(window_rows)} tests) --")
            print(f"  {'session':<8}{'window':<12}{'local':<16}{'n':>4}{'W':>4}{'L':>4}"
                  f"{'L/W':>7}{'p':>8}  verdict")
            for w in window_rows:
                lw = "inf" if w.loss_win_ratio is None else f"{w.loss_win_ratio:.2f}"
                print(f"  {w.session:<8}{w.window:<12}"
                      f"{w.local_from + '-' + w.local_to:<16}"
                      f"{w.n:>4}{w.wins:>4}{w.losses:>4}{lw:>7}{w.p_value:>8.4f}  "
                      f"{'BAD' if w.bad else 'ok'}"
                      + (f"  ({w.why})" if w.bad else ""))
            print(f"  -> bad buckets: { {k: sorted(v) for k, v in bad.items()} }")
        else:
            for sname, _tz, _ot in SESSIONS:
                bl = [d for d in bucket_stats[sname] if d["bucket"] in bad[sname]]
                print(f"-- bad {sname}-relative buckets (net<0, n>={a.min_bucket_n}) --")
                print(f"  {'hFromOpen':>9} {'wonN':>5} {'won $':>10} {'lostN':>5} {'lost $':>10} {'net $':>10} {'loss/profit':>11}")
                for d in bl:
                    print(f"  {d['bucket']:>9} {d['won_n']:>5} {d['won_usd']:>+10.2f} {d['lost_n']:>5} "
                          f"{d['lost_usd']:>+10.2f} {d['net_usd']:>+10.2f} {str(d['loss_profit_ratio']):>11}")
        print("-- four rows --")
        print(f"  {'row':<14} {'kept':>5} {'wonN':>5} {'profit $':>11} {'lostN':>5} {'loss $':>11} {'net $':>11}")
        for k, v in rows:
            print(f"  {k:<14} {v['kept_trades']:>5} {v['won_n']:>5} {v['gross_profit_usd']:>+11.2f} "
                  f"{v['lost_n']:>5} {v['gross_loss_usd']:>+11.2f} {v['net_usd']:>+11.2f}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
