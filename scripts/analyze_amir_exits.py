#!/usr/bin/env python3
"""
Empirical analysis of Amir's real trade exits in ReportHistory-amir.csv (Sep-Dec 2026).
Pure Python stdlib.
"""
import csv
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

CSV_PATH = Path("ReportHistory-amir.csv")


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * (p / 100.0)
    f, c = math.floor(k), math.ceil(k)
    return s[f] if f == c else s[f] * (c - k) + s[c] * (k - f)


def parse_trades():
    trades = []
    with CSV_PATH.open("r", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f)
        for r in reader:
            if len(r) < 13:
                continue
            if not any(r[0].startswith(p) for p in ("2026.09.", "2026.10.", "2026.11.", "2026.12.")):
                continue
            side = r[3].strip().lower()
            if side not in ("buy", "sell"):
                continue
            offset = -3 * 3600 if r[0].startswith(("2026.09.", "2026.10.")) else -2 * 3600
            try:
                t_in = datetime.strptime(r[0].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() + offset
                t_out = datetime.strptime(r[8].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() + offset
                lot = float(r[4].replace(" ", ""))
                p_in = float(r[5].replace(" ", ""))
                sl = float(r[6].replace(" ", "")) if r[6].strip() else 0.0
                tp = float(r[7].replace(" ", "")) if r[7].strip() else 0.0
                p_out = float(r[9].replace(" ", ""))
                pnl = float(r[12].replace(" ", ""))
            except Exception:
                continue
            dur_s = max(0.0, t_out - t_in)
            pnl_per_001 = pnl / (lot / 0.01) if lot > 0 else 0.0
            d = 1 if side == "buy" else -1
            pts = d * (p_out - p_in)
            trades.append({
                "t_in": t_in, "t_out": t_out, "dur_s": dur_s,
                "side": side, "lot": lot, "p_in": p_in, "p_out": p_out,
                "sl": sl, "tp": tp, "pnl": pnl, "pnl_001": pnl_per_001, "pts": pts,
                "hour_out": datetime.fromtimestamp(t_out, tz=timezone.utc).hour,
            })
    trades.sort(key=lambda x: x["t_out"])
    return trades


def main():
    trades = parse_trades()
    n = len(trades)
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    print(f"Total Sep-Dec trades: {n} | Wins: {len(wins)} ({len(wins)/n*100:.1f}%) | Losses: {len(losses)}")
    print(f"Trades with SL column != 0: {sum(1 for t in trades if t['sl'] != 0)} | TP != 0: {sum(1 for t in trades if t['tp'] != 0)}")

    print("\n--- [1] Holding Time (seconds) ---")
    for label, grp in [("ALL", trades), ("WINS", wins), ("LOSSES", losses)]:
        durs = [t["dur_s"] for t in grp]
        print(f"  {label:<6}: P10={pct(durs,10):7.0f}s  P25={pct(durs,25):7.0f}s  P50={pct(durs,50):7.0f}s  P75={pct(durs,75):7.0f}s  P90={pct(durs,90):7.0f}s  P99={pct(durs,99):8.0f}s")

    print("\n--- [2] Price Move in Trade Direction (USD/oz = $/0.01 lot) ---")
    for label, grp in [("WINS", wins), ("LOSSES", losses)]:
        pts = [t["pts"] for t in grp]
        print(f"  {label:<6}: P10={pct(pts,10):+7.2f}  P25={pct(pts,25):+7.2f}  P50={pct(pts,50):+7.2f}  P75={pct(pts,75):+7.2f}  P90={pct(pts,90):+7.2f}  P99={pct(pts,99):+7.2f}")

    print("\n--- [3] Basket / Cluster Closing (gap to nearest other close) ---")
    out_times = [t["t_out"] for t in trades]
    gaps = []
    for i in range(n):
        g = min(
            (out_times[i] - out_times[i - 1]) if i > 0 else 1e9,
            (out_times[i + 1] - out_times[i]) if i < n - 1 else 1e9,
        )
        gaps.append(g)
    for thr in (0, 5, 15, 30, 60, 300):
        cnt = sum(1 for g in gaps if g <= thr)
        print(f"  Closed within {thr:>3}s of another trade: {cnt:>4} ({cnt/n*100:5.1f}%)")

    # Concurrent open trades at exit time
    events = []
    for t in trades:
        events.append((t["t_in"], 1))
        events.append((t["t_out"], -1))
    # Count how many trades are open just before each t_out
    in_times = sorted(t["t_in"] for t in trades)
    open_at_exit = []
    import bisect
    for i, t in enumerate(trades):
        started = bisect.bisect_right(in_times, t["t_out"])
        closed = i
        open_at_exit.append(max(1, started - closed))
    print("\n--- [4] Concurrent Open Positions at Exit ---")
    print(f"  P25={pct(open_at_exit,25):.0f}  P50={pct(open_at_exit,50):.0f}  P75={pct(open_at_exit,75):.0f}  P90={pct(open_at_exit,90):.0f}  Max={max(open_at_exit)}")
    print(f"  Single trade open at exit: {sum(1 for c in open_at_exit if c == 1)} ({sum(1 for c in open_at_exit if c == 1)/n*100:.1f}%)")

    print("\n--- [5] Top Exit Hours (UTC) ---")
    hc = Counter(t["hour_out"] for t in trades)
    for h, c in hc.most_common(8):
        print(f"  {h:02d}:00 UTC -> {c:>4} exits ({c/n*100:4.1f}%)")


if __name__ == "__main__":
    main()
