#!/usr/bin/env python3
"""آمار ماهانه + خوشه‌های ضرر و ورود دوباره بعد از ضرر. ORDERS=0.

بخش‌ها:
  ۱) ماهانه: معاملات مادر سودده/ضررده در هر ماه ورود، با درصد هرکدام
     از کل گروه خودش و خالص دلاری ماه.
  ۲) زنجیره‌ی ضرر: معاملات بر اساس زمان بازشدن مرتب می‌شوند و هر
     معامله‌ی سودده‌ای که وسط زنجیره بیاید آن را قطع می‌کند؛ طول
     زنجیره‌های ضرر پشت سر هم (۱، ۲، ۳، ۴، ‎۵+) با تعداد زنجیره، تعداد
     معامله و جمع ضرر.
  ۳) ورود بعد از ضرر: برای هر ورود، آخرین معامله‌ای که قبل از آن بسته
     شده پیدا می‌شود. اگر آن معامله ضررده بوده، فاصله‌ی کندلی (M1) از
     بسته‌شدنش تا این ورود حساب می‌شود. جدول آستانه‌های ‎۱۰/۳۰/۵۰/۱۰۰/
     ‎۲۰۰ کندل: چند ورود بعد از ضرر بوده، چندتایش دوباره ضرر شده و
     خالصشان چقدر است.
  ۴) پخش خوشه‌ها: ورودهای ضرردهی که حداکثر ‎۵۰ کندل بعد از بسته‌شدن
     ضرر قبلی آمده‌اند، بر اساس ساعت نسبت به بازشدن لندن و نیویورک.

اجرا:
    python3 scripts/mother_loss_clusters.py --mt5-csv "$CSV" --variants baseline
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
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

SESSIONS = [("London", "Europe/London", time(8, 0)),
            ("NewYork", "America/New_York", time(8, 0))]
THRESHOLDS = [10, 30, 50, 100, 200]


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


def pct(n, d):
    return round(100.0 * n / d, 1) if d else 0.0


def rel_bucket(ts, tz_name, open_time):
    tz = ZoneInfo(tz_name)
    local = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(tz)
    open_dt = datetime(local.year, local.month, local.day,
                       open_time.hour, open_time.minute, tzinfo=tz)
    return int(math.floor((float(ts) - open_dt.timestamp()) / 3600.0))


def gap_bucket(gap):
    if gap is None:
        return "no_prev_closed_loss"
    if gap <= 10:
        return "0-10"
    if gap <= 30:
        return "11-30"
    if gap <= 50:
        return "31-50"
    if gap <= 100:
        return "51-100"
    if gap <= 200:
        return "101-200"
    return ">200"


def main():
    ap = argparse.ArgumentParser(description="Monthly stats + loss clusters / re-entry after loss (ORDERS=0)")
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
            e["_month"] = datetime.fromtimestamp(float(t["opened_at"]), tz=timezone.utc).strftime("%Y-%m")
            trs.append(e)
        trs.sort(key=lambda t: t["opened_at"])
        total = len(trs)
        won = [t for t in trs if t["_won"]]
        lost = [t for t in trs if not t["_won"]]
        mothers_net = round(sum(t["net_after_cost_usd"] for t in trs), 2)

        # ---- monthly -------------------------------------------------
        months = []
        for m in sorted({t["_month"] for t in trs}):
            mt = [t for t in trs if t["_month"] == m]
            mw = sum(1 for t in mt if t["_won"])
            ml = len(mt) - mw
            months.append({"month": m, "won_n": mw, "won_pct_of_won": pct(mw, len(won)),
                           "lost_n": ml, "lost_pct_of_lost": pct(ml, len(lost)),
                           "total_n": len(mt),
                           "net_usd": round(sum(t["net_after_cost_usd"] for t in mt), 2)})

        # ---- loss streaks by ENTRY order; any winning trade breaks it --
        by_close = sorted(trs, key=lambda t: (t["closed_at"], t["opened_at"]))
        cur = 0
        sid = 0
        for t in trs:  # trs is sorted by opened_at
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
        streak_len = {}
        for t in trs:
            if not t["_won"] and t["_streak_pos"] == 1:
                members = [z for z in trs if z.get("_streak_id") == t["_streak_id"]]
                streak_len[t["_streak_id"]] = (len(members),
                                               round(sum(z["net_after_cost_usd"] for z in members), 2))
        streak_rows = []
        for label, lens in [("1", [1]), ("2", [2]), ("3", [3]), ("4", [4]), ("5+", [5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20])]:
            sel = [(l, s) for l, s in streak_len.values() if (l >= 5 if label == "5+" else l == lens[0])]
            if not sel:
                continue
            ntr = sum(l for l, _s in sel)
            streak_rows.append({"streak_length": label, "streaks": len(sel),
                                "losing_trades": ntr, "pct_of_lost": pct(ntr, len(lost)),
                                "loss_usd": round(sum(s for _l, s in sel), 2)})

        # ---- re-entry after previous closed trade --------------------
        closed_sorted = by_close
        closed_times = [float(t["closed_at"]) for t in closed_sorted]
        for t in trs:
            j = bisect.bisect_right(closed_times, float(t["opened_at"])) - 1
            t["_prev_kind"] = "none"
            t["_prev_gap_candles"] = None
            if j >= 0:
                prev = closed_sorted[j]
                if prev is not t:
                    t["_prev_kind"] = "won" if prev["_won"] else "loss"
                    if prev["_won"] is False:
                        t["_prev_gap_candles"] = int(t["_open_idx"] - prev["_close_idx"])
        threshold_rows = []
        for th in THRESHOLDS:
            ent = [t for t in trs if t["_prev_kind"] == "loss"
                   and t["_prev_gap_candles"] is not None and 0 <= t["_prev_gap_candles"] <= th]
            ew = sum(1 for t in ent if t["_won"])
            el = len(ent) - ew
            threshold_rows.append({"within_candles": th, "entries_after_loss": len(ent),
                                   "won_n": ew, "lost_n": el,
                                   "lost_pct_of_entries": pct(el, len(ent)),
                                   "repeat_loss_pct_of_all_lost": pct(el, len(lost)),
                                   "net_usd": round(sum(t["net_after_cost_usd"] for t in ent), 2)})
        gap_rows = []
        for label in ["no_prev_closed_loss", "0-10", "11-30", "31-50", "51-100", "101-200", ">200"]:
            sel = [t for t in lost if gap_bucket(t["_prev_gap_candles"] if t["_prev_kind"] == "loss" else None) == label]
            gap_rows.append({"gap_since_prev_loss_close": label, "losing_trades": len(sel),
                             "pct_of_lost": pct(len(sel), len(lost)),
                             "loss_usd": round(sum(t["net_after_cost_usd"] for t in sel), 2)})

        # ---- session concentration of repeat losses (<=50 candles) ---
        repeat50 = [t for t in lost if t["_prev_kind"] == "loss"
                    and t["_prev_gap_candles"] is not None and 0 <= t["_prev_gap_candles"] <= 50]
        session_rows = {}
        for sname, tz_name, open_time in SESSIONS:
            counts = {}
            for t in repeat50:
                b = rel_bucket(t["opened_at"], tz_name, open_time)
                counts[b] = counts.get(b, 0) + 1
            rows = []
            if counts:
                for b in range(min(counts), max(counts) + 1):
                    n = counts.get(b, 0)
                    rows.append({"hours_from_open": b, "repeat_losses": n,
                                 "pct_of_repeat_losses": pct(n, len(repeat50))})
            session_rows[sname] = rows

        report["variants"][name] = {
            "trades": total, "won": len(won), "lost": len(lost), "mothers_net": mothers_net,
            "monthly": months, "loss_streaks": streak_rows,
            "reentry_thresholds": threshold_rows, "losing_by_gap_bucket": gap_rows,
            "repeat_losses_le50": len(repeat50), "repeat_loss_sessions": session_rows,
        }

        print(f"\n===== {name}: {total} mother trades | won {len(won)} | lost {len(lost)} | mothers net {mothers_net:+.2f} =====")
        print("-- monthly (entry month) --")
        print(f"  {'month':>7} {'wonN':>5} {'won%':>6} {'lostN':>5} {'lost%':>6} {'allN':>5} {'net $':>11}")
        for r in months:
            print(f"  {r['month']:>7} {r['won_n']:>5} {r['won_pct_of_won']:>6.1f} {r['lost_n']:>5} "
                  f"{r['lost_pct_of_lost']:>6.1f} {r['total_n']:>5} {r['net_usd']:>+11.2f}")
        print("-- consecutive loss streaks (by entry order; a winning trade breaks the streak) --")
        print(f"  {'length':>6} {'streaks':>7} {'lostTrades':>10} {'%lost':>6} {'loss $':>11}")
        for r in streak_rows:
            print(f"  {r['streak_length']:>6} {r['streaks']:>7} {r['losing_trades']:>10} "
                  f"{r['pct_of_lost']:>6.1f} {r['loss_usd']:>+11.2f}")
        print("-- entries whose previous closed trade was a loss --")
        print(f"  {'within':>6} {'entries':>7} {'wonN':>5} {'lostN':>5} {'lost%':>6} {'ofAllLost%':>10} {'net $':>11}")
        for r in threshold_rows:
            print(f"  {r['within_candles']:>6} {r['entries_after_loss']:>7} {r['won_n']:>5} {r['lost_n']:>5} "
                  f"{r['lost_pct_of_entries']:>6.1f} {r['repeat_loss_pct_of_all_lost']:>10.1f} {r['net_usd']:>+11.2f}")
        print("-- losing trades by candles since previous loss close --")
        print(f"  {'gap':>20} {'lostTrades':>10} {'%lost':>6} {'loss $':>11}")
        for r in gap_rows:
            print(f"  {r['gap_since_prev_loss_close']:>20} {r['losing_trades']:>10} "
                  f"{r['pct_of_lost']:>6.1f} {r['loss_usd']:>+11.2f}")
        print(f"-- repeat losses (entry <=50 candles after previous loss close): {len(repeat50)} --")
        for sname, rows in session_rows.items():
            print(f"  [{sname} open-relative]")
            for r in rows:
                print(f"    h={r['hours_from_open']:>3}  n={r['repeat_losses']:>3}  {r['pct_of_repeat_losses']:>5.1f}%")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
