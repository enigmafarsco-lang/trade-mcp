#!/usr/bin/env python3
"""زوم روی زنجیره‌های ضرر مادر + شعاع استراحت بعد از ۳ ضرر پشت سر هم.

مبنا فقط معاملات مادرِ baseline است، نه فرزندها. زنجیره با ترتیب
بازشدن حساب می‌شود و هر معامله‌ی سودده آن را قطع می‌کند. برای هر
زنجیره‌ای که طولش حداقل ۳ است، «تریگر» بسته‌شدن سومین ضرر زنجیره
است. بعد اندازه گرفته می‌شود:

  - طول دقیق هر زنجیره و فهرست زنجیره‌های ‎۳+؛
  - از بسته‌شدن سومین ضرر تا ورود بعدی و تا اولین ورود سودده بعدی
    چند کندل M1 فاصله است؛
  - اگر بعد از تریگر تا K کندل هیچ ورود جدیدی گرفته نشود، چند ورود
    حذف می‌شود، چندتای آن‌ها سودده/ضررده بوده و خالص حذف‌شده‌ها
    چقدر است (حذفِ خالصِ منفی یعنی استراحت آن‌قدر کندلی ضرر کم کرده).

این آمار روی فهرست معاملات baseline است و بازپخش دوباره‌ی انجین نیست.

اجرا:
    python3 scripts/mother_loss_streak_cooldown.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

COOLDOWNS = [0, 50, 100, 150, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000]
GAP_BUCKETS = [(0, 50), (51, 100), (101, 200), (201, 300), (301, 500),
               (501, 750), (751, 1000), (1001, 1500), (1501, 2000), (2001, 10 ** 9)]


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


def ts_str(ts):
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def main():
    ap = argparse.ArgumentParser(description="Loss-streak zoom + cooldown radius after 3 losses (ORDERS=0)")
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
            trs.append(e)
        trs.sort(key=lambda t: t["opened_at"])
        total = len(trs)
        lost_n = sum(1 for t in trs if not t["_won"])
        mothers_net = round(sum(t["net_after_cost_usd"] for t in trs), 2)

        # entry-order loss streaks; a winner breaks the streak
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
        for ms in members.values():
            ssum = round(sum(z["net_after_cost_usd"] for z in ms), 2)
            for z in ms:
                z["_streak_len"] = len(ms)
                z["_streak_sum"] = ssum

        exact_rows = []
        for length in sorted({len(ms) for ms in members.values()}):
            sel = [ms for ms in members.values() if len(ms) == length]
            ntr = sum(len(ms) for ms in sel)
            exact_rows.append({"length": length, "streaks": len(sel), "losing_trades": ntr,
                               "pct_of_lost": pct(ntr, lost_n),
                               "loss_usd": round(sum(ms[0]["_streak_sum"] for ms in sel), 2)})

        triggers = []
        for ms in members.values():
            if len(ms) >= a.trigger_n:
                trig = ms[a.trigger_n - 1]
                after = [t for t in trs if t["_open_idx"] > trig["_close_idx"]]
                next_any = after[0] if after else None
                next_won = next((t for t in after if t["_won"]), None)
                before_won = []
                for t in after:
                    if t["_won"]:
                        break
                    before_won.append(t)
                triggers.append({
                    "streak_id": ms[0]["_streak_id"], "streak_length": len(ms),
                    "streak_loss_usd": ms[0]["_streak_sum"],
                    "first3_loss_usd": round(sum(z["net_after_cost_usd"] for z in ms[:a.trigger_n]), 2),
                    "start_open": ts_str(ms[0]["opened_at"]),
                    "trigger_open": ts_str(trig["opened_at"]),
                    "trigger_close": ts_str(trig["closed_at"]),
                    "_trigger_close_idx": trig["_close_idx"],
                    "gap_to_next_entry": (next_any["_open_idx"] - trig["_close_idx"]) if next_any else None,
                    "gap_to_next_winner": (next_won["_open_idx"] - trig["_close_idx"]) if next_won else None,
                    "losers_before_next_winner": len(before_won),
                    "net_before_next_winner_usd": round(sum(z["net_after_cost_usd"] for z in before_won), 2),
                })

        gap_rows = []
        cum = 0
        for lo, hi in GAP_BUCKETS:
            sel = [t for t in triggers if t["gap_to_next_winner"] is not None and lo <= t["gap_to_next_winner"] <= hi]
            cum += len(sel)
            gap_rows.append({"gap_candles": f"{lo}-{hi if hi < 10**8 else '+'}",
                             "triggers": len(sel), "pct_of_triggers": pct(len(sel), len(triggers)),
                             "cum_pct": pct(cum, len(triggers))})
        no_winner = sum(1 for t in triggers if t["gap_to_next_winner"] is None)
        gap_rows.append({"gap_candles": "no_winner_after", "triggers": no_winner,
                         "pct_of_triggers": pct(no_winner, len(triggers)),
                         "cum_pct": pct(cum + no_winner, len(triggers))})

        cool_rows = []
        trig_idxs = [t["_trigger_close_idx"] for t in triggers]
        for k in COOLDOWNS:
            skipped = []
            for t in trs:
                if any(0 < t["_open_idx"] - ci <= k for ci in trig_idxs):
                    skipped.append(t)
            sw = [t for t in skipped if t["_won"]]
            sl = [t for t in skipped if not t["_won"]]
            snet = round(sum(t["net_after_cost_usd"] for t in skipped), 2)
            cool_rows.append({"cooldown_candles": k, "skipped_entries": len(skipped),
                              "skipped_won_n": len(sw), "skipped_won_usd": round(sum(t["net_after_cost_usd"] for t in sw), 2),
                              "skipped_lost_n": len(sl), "skipped_lost_usd": round(sum(t["net_after_cost_usd"] for t in sl), 2),
                              "skipped_net_usd": snet,
                              "mothers_net_if_removed": round(mothers_net - snet, 2)})

        for t in triggers:
            t.pop("_trigger_close_idx", None)
        report["variants"][name] = {"trades": total, "lost": lost_n, "mothers_net": mothers_net,
                                    "exact_streak_lengths": exact_rows, "triggers": triggers,
                                    "gap_to_next_winner": gap_rows, "cooldown_scan": cool_rows}

        print(f"\n===== {name}: {total} mother trades (baseline only, no children) | lost {lost_n} | mothers net {mothers_net:+.2f} =====")
        print("-- exact loss-streak lengths (entry order; winner breaks) --")
        print(f"  {'length':>6} {'streaks':>7} {'lostTrades':>10} {'%lost':>6} {'loss $':>11}")
        for r in exact_rows:
            print(f"  {r['length']:>6} {r['streaks']:>7} {r['losing_trades']:>10} {r['pct_of_lost']:>6.1f} {r['loss_usd']:>+11.2f}")
        print(f"-- streaks reaching {a.trigger_n} losses: {len(triggers)} (trigger = close of the {a.trigger_n}rd loss) --")
        print(f"  {'#':>3} {'start':>16} {'triggerClose':>16} {'len':>3} {'streak $':>10} {'gapNext':>8} {'gapWinner':>9} {'losersBeforeWinner':>18} {'netBeforeWinner $':>17}")
        for i, t in enumerate(triggers, 1):
            print(f"  {i:>3} {t['start_open']:>16} {t['trigger_close']:>16} {t['streak_length']:>3} "
                  f"{t['streak_loss_usd']:>+10.2f} {str(t['gap_to_next_entry']):>8} {str(t['gap_to_next_winner']):>9} "
                  f"{t['losers_before_next_winner']:>18} {t['net_before_next_winner_usd']:>+17.2f}")
        print("-- candles from trigger close to the next winning entry --")
        print(f"  {'gap':>14} {'triggers':>8} {'%':>6} {'cum%':>6}")
        for r in gap_rows:
            print(f"  {r['gap_candles']:>14} {r['triggers']:>8} {r['pct_of_triggers']:>6.1f} {r['cum_pct']:>6.1f}")
        print("-- cooldown scan: skip entries within K candles after a trigger close --")
        print(f"  {'K':>5} {'skipped':>7} {'wonN':>5} {'won $':>10} {'lostN':>5} {'lost $':>10} {'skippedNet $':>12} {'netIfRemoved $':>14}")
        for r in cool_rows:
            print(f"  {r['cooldown_candles']:>5} {r['skipped_entries']:>7} {r['skipped_won_n']:>5} "
                  f"{r['skipped_won_usd']:>+10.2f} {r['skipped_lost_n']:>5} {r['skipped_lost_usd']:>+10.2f} "
                  f"{r['skipped_net_usd']:>+12.2f} {r['mothers_net_if_removed']:>+14.2f}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
