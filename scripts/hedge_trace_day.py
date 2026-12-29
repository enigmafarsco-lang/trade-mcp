#!/usr/bin/env python3
"""One day, trade by trade: what the filter says, and what the 0.01 hedge did.

The model traced here is «فیلتر + هج ۰٫۰۱» exactly as measured in the docs:

* **nothing is dropped** — every basket trades with the engine's 0.1 lot per leg and the
  engine's own stop/target/recover/time exits,
* the filter only decides **which baskets get a hedge**: the ones whose entry falls outside
  the kept cell (``neg|strong``) get an extra trade,
* that hedge is opened **1 second after the basket entry**, in the **direction of the
  average-gradient slope** (slope > 0 → buy, slope < 0 → sell), with a **fixed 0.01 lot**,
* it is closed at the first tick where the **value of the average gradient moves** by
  ``3 ×`` the month's running mean ``|avgG|`` (the rule chosen on the training months),
  or at the month end if that never happens,
* its cost is the spread only: ``0.30 × 0.01 × 100 = $0.30`` (Alpari Standard, no commission).

    python scripts/hedge_trace_day.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
        --day 2026-10-07
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import basket_gradient, chart_bars, gradient_filter  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402

import ali_grid_report as grid  # noqa: E402
import ali_hedge_report as hedge  # noqa: E402

SPREAD = 0.30
HEDGE_LOT = 0.01
HEDGE_K = 3.0            # grad_delta:3 — the rule chosen on the training months


def clock(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%H:%M:%S")


def money(value: float) -> str:
    return f"{'+' if value >= 0 else '−'}${abs(value):,.2f}"


def main() -> int:
    ap = argparse.ArgumentParser(description="Trace one day of filter + 0.01 hedge")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--day", required=True, help="YYYY-MM-DD")
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    ap.add_argument("--cell", default=gradient_filter.KEEP_CELL)
    args = ap.parse_args()

    month = args.day[:7]
    files = sorted(Path(args.tick_dir).glob(f"*_{month}-*.jsonl.gz"))
    if not files:
        raise SystemExit(f"no tick files for {month} in {args.tick_dir}")
    ts, bid, ask = basket.load_points(files)
    bars = chart_bars.build_bars(grid.bars_to_rows(basket.minute_bars(ts, bid, ask)))
    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg, "slope_n": args.slope}
    avg, slope = basket_gradient.gradient_series(bid, ask, params)
    run_abs = hedge.running_abs(avg)
    mid = np.asarray([(float(b) + float(a)) / 2.0 for b, a in zip(bid, ask)])
    ts_list = [float(x) for x in ts]

    day_trades = [t for t in basket.simulate(bars, {}) if str(t["date"]) == args.day]
    rows = gradient_filter.tag(day_trades, ts, bid, ask, {**params, "ref": "trailing"})

    print(f"## {args.day} — filter `{args.cell}` + 0.01 hedge in the slope's direction\n")
    print("| # | entry | dir | entry px | legs | lot | cell | kept | basket pnl | hedge |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    basket_total = hedge_total = 0.0
    for i, (trade, row) in enumerate(zip(day_trades, rows), start=1):
        idx = bisect_right(ts_list, int(trade["entry_ts"])) - 1
        kept = row["cell"] == args.cell
        side = "buy" if int(trade["dir"]) > 0 else "sell"
        lot = round(0.1 * max(1, int(trade.get("legs") or 1)), 2)
        entry_px = float(mid[idx])
        # the spread-only cost of this basket (engine already charged $3/leg = 0.30 × 0.1 lot)
        pnl = float(trade["pnl"])
        basket_total += pnl
        if kept:
            hedge_txt = "— (kept, no hedge)"
        else:
            i_in = min(idx + 1, len(ts_list) - 1)
            s0 = slope[idx]
            direction = 1 if (s0 == s0 and s0 > 0) else -1
            a0 = avg[idx]
            a0 = None if a0 != a0 else float(a0)
            scale = float(run_abs[idx]) if idx < len(run_abs) else 0.0
            j_end = min(i_in + 21600, len(ts_list) - 1)
            j_out, why = len(ts_list) - 1, "month end"
            if j_end > i_in and a0 is not None and scale > 0:
                seg = np.abs(avg[i_in + 1:j_end + 1] - a0)
                hit = seg >= HEDGE_K * scale
                if hit.any():
                    j_out, why = i_in + 1 + int(np.argmax(hit)), "gradient changed"
            px_in, px_out = float(mid[i_in]), float(mid[j_out])
            hp = direction * (px_out - px_in) * HEDGE_LOT * 100 - SPREAD * HEDGE_LOT * 100
            hedge_total += hp
            hedge_txt = (f"{'buy' if direction > 0 else 'sell'} 0.01 @{clock(ts_list[i_in])} "
                         f"{px_in:,.2f} → {clock(ts_list[j_out])} {px_out:,.2f} "
                         f"({why}) {money(hp)}")
        print(f"| {i} | {clock(trade['entry_ts'])} | {side} | {entry_px:,.2f} | "
              f"{trade.get('legs')} | {lot:.2f} | {row['cell'].replace('|', '·')} | "
              f"{'✅' if kept else '❌'} | {money(pnl)} | {hedge_txt} |")
    print(f"\nbaskets {money(basket_total)} · hedges {money(hedge_total)} · "
          f"day total {money(basket_total + hedge_total)} "
          f"({len(day_trades)} baskets, "
          f"{sum(1 for r in rows if r['cell'] != args.cell)} hedges)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
