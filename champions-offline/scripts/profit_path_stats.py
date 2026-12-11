#!/usr/bin/env python3
"""آمار مسیر سود لحظه‌ای معاملات قهرمان روی کندل M1 — read-only, ORDERS=0.

برای هر معامله، سود شناور کندل‌به‌کندل (از ورود تا خروج) ساخته می‌شود و
بعد سود نهایی تجزیه می‌شود به سهم هر بازه‌ی کندلی:

  * برنده‌ها: از هر ۱۰۰ دلار سود نهایی، چند دلار تا پایان کندل ۵ / ۱۰ / ۲۰
    و... ساخته شده؟ کدام بازه بیشترین سهم را دارد؟ منفی بودن یک بازه یعنی
    در آن بازه سود پس داده شده.
  * بازنده‌ها: ضرر در کدام بازه‌ها انباشته شده؟
  * معامله در کدام کندل به ‎۵۰٪ و ‎۹۰٪ سود نهایی‌اش رسیده؟ (میانه روی
    برنده‌ها) و بیشترین سود شناور (MFE) در کدام کندل بوده و چقدر از آن تا
    خروج پس داده شده؟
  * منحنی سود شناور: در کندل k، میانه‌ی سود شناور (R) معامله‌های هنوز باز.

کندل ۰ = کندل ورود؛ کندل k یعنی بسته‌شدن kاُمین کندل M1 بعد از ورود.
سودها «سود قیمتی» هستند (قبل از کمیسیون) تا جمع سهم‌ها دقیقاً ‎۱۰۰٪ شود.

اجرا:
    python3 scripts/profit_path_stats.py --mt5-csv "$CSV" --variants baseline
    python3 scripts/profit_path_stats.py --tick-file ...jsonl --variants baseline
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

BUCKETS = [(0, 0, "کندل ورود"), (1, 5, "۱ تا ۵"), (6, 10, "۶ تا ۱۰"),
           (11, 20, "۱۱ تا ۲۰"), (21, 30, "۲۱ تا ۳۰"), (31, 50, "۳۱ تا ۵۰"),
           (51, 100, "۵۱ تا ۱۰۰"), (101, 10 ** 9, "۱۰۱ به بعد")]
KGRID = [1, 2, 3, 5, 10, 15, 20, 30, 50, 75, 100, 150, 200]


def bucket_of(k: int) -> int:
    for i, (lo, hi, _name) in enumerate(BUCKETS):
        if lo <= k <= hi:
            return i
    return len(BUCKETS) - 1


def med(v):
    return round(st.median(v), 1) if v else None


def main():
    ap = argparse.ArgumentParser(description="Floating-profit path statistics (ORDERS=0)")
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
        paths = []  # (won, usd_path, risk)
        skipped = 0
        for tr in trs:
            got = cna.r_path(bars, idx, tr)
            if not got:
                skipped += 1
                continue
            _oi, path = got
            risk = tr.get("initial_risk_usd") or 0.0
            if not risk:
                skipped += 1
                continue
            paths.append((tr["net_after_cost_usd"] > 0, [p * risk for p in path], path))
        wins = [p for p in paths if p[0]]
        losses = [p for p in paths if not p[0]]

        def bucket_table(group):
            tot_final = sum(p[1][-1] for p in group)
            sums = [0.0] * len(BUCKETS)
            for _won, usd, _rp in group:
                for k in range(len(usd)):
                    d = usd[k] - (usd[k - 1] if k else 0.0)
                    sums[bucket_of(k)] += d
            rows = []
            cum = 0.0
            for (lo, hi, bname), s in zip(BUCKETS, sums):
                share = (100.0 * s / tot_final) if tot_final else 0.0
                cum += share
                rows.append({"bucket": bname, "usd": round(s, 2),
                             "share_pct": round(share, 1), "cum_share_pct": round(cum, 1)})
            return tot_final, rows

        win_tot, win_rows = bucket_table(wins)
        los_tot, los_rows = bucket_table(losses)

        def reach(group, frac, winner=True):
            out = []
            for _won, usd, _rp in group:
                final = usd[-1]
                if winner and final <= 0:
                    continue
                if not winner and final >= 0:
                    continue
                target = frac * final
                for k, v in enumerate(usd):
                    if (winner and v >= target) or (not winner and v <= target):
                        out.append(k)
                        break
            return out

        def extreme_candle(group, winner=True):
            out, give = [], []
            for _won, usd, _rp in group:
                if winner:
                    m = max(usd); k = usd.index(m)
                    if m > 0:
                        out.append(k)
                        give.append(100.0 * (m - usd[-1]) / m)
                else:
                    m = min(usd); k = usd.index(m)
                    if m < 0:
                        out.append(k)
            return out, give

        wk_mfe, wk_give = extreme_candle(wins, True)
        lk_mae, _g = extreme_candle(losses, False)

        curve = []
        for k in KGRID:
            alive_all = [rp[k] for _w, _u, rp in paths if len(rp) - 1 >= k]
            if not alive_all:
                continue
            alive_w = [rp[k] for w, _u, rp in paths if w and len(rp) - 1 >= k]
            alive_l = [rp[k] for w, _u, rp in paths if not w and len(rp) - 1 >= k]
            curve.append({"candle": k, "open_trades": len(alive_all),
                          "median_R_all": round(st.median(alive_all), 2),
                          "median_R_winners": round(st.median(alive_w), 2) if alive_w else None,
                          "median_R_losers": round(st.median(alive_l), 2) if alive_l else None})

        r50, r90 = reach(wins, 0.5), reach(wins, 0.9)
        v = {"trades": len(trs), "skipped": skipped,
             "winners": len(wins), "losers": len(losses),
             "winners_final_price_profit_usd": round(win_tot, 2),
             "losers_final_price_profit_usd": round(los_tot, 2),
             "winner_bucket_shares": win_rows, "loser_bucket_shares": los_rows,
             "winner_reach_50_candle_median": med(r50),
             "winner_reach_90_candle_median": med(r90),
             "loser_reach_90_loss_candle_median": med(reach(losses, 0.9, winner=False)),
             "winner_mfe_candle_median": med(wk_mfe),
             "winner_giveback_pct_median": med(wk_give),
             "loser_mae_candle_median": med(lk_mae),
             "floating_curve": curve}
        report["variants"][name] = v

        print(f"\n===== {name}: {len(trs)} trades ({len(wins)} winners, {len(losses)} losers) =====")
        print(f"\n-- winners: where the final profit was built (total price profit ${win_tot:,.2f}) --")
        print(f"  {'candle range':<12} {'$ built':>10} {'share %':>8} {'cumulative %':>12}")
        for r in win_rows:
            print(f"  {r['bucket']:<12} {r['usd']:>+10.2f} {r['share_pct']:>8.1f} {r['cum_share_pct']:>12.1f}")
        print(f"\n-- losers: where the loss piled up (total price result ${los_tot:,.2f}) --")
        print(f"  {'candle range':<12} {'$ built':>10} {'share %':>8} {'cumulative %':>12}")
        for r in los_rows:
            print(f"  {r['bucket']:<12} {r['usd']:>+10.2f} {r['share_pct']:>8.1f} {r['cum_share_pct']:>12.1f}")
        print(f"\n-- key candles (median over trades) --")
        print(f"  winners reach 50% of final profit at candle : {med(r50)}")
        print(f"  winners reach 90% of final profit at candle : {med(r90)}")
        print(f"  winners' max floating (MFE) at candle       : {v['winner_mfe_candle_median']}"
          + (f"  (median give-back to exit: {v['winner_giveback_pct_median']}% of MFE)" if wk_give else ""))
        print(f"  losers reach 90% of final loss at candle    : {v['loser_reach_90_loss_candle_median']}")
        print(f"  losers' worst floating (MAE) at candle      : {v['loser_mae_candle_median']}")
        print(f"\n-- floating profit curve (median R of trades still open) --")
        print(f"  {'candle':>6} {'open':>5} {'all':>7} {'winners':>8} {'losers':>7}")
        for c in curve:
            print(f"  {c['candle']:>6} {c['open_trades']:>5} {c['median_R_all']:>7.2f} "
                  f"{(c['median_R_winners'] if c['median_R_winners'] is not None else float('nan')):>8.2f} "
                  f"{(c['median_R_losers'] if c['median_R_losers'] is not None else float('nan')):>7.2f}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
