#!/usr/bin/env python3
"""Parity check: app basket engine vs research lab, on the same 1-second ticks.

Reads the Dukascopy day files twice — once through the app loader
(``trade_mcp.countertrend_basket``) and once through the research lab
(``scripts/winner_pattern_basket_lab.py``) — then compares bars, baskets and
trade-by-trade P/L. If this prints ``identical trades: True`` the studio tab
"سبد خلاف‌روند (بهینه)" reproduces the document numbers exactly.

    .venv/bin/python scripts/countertrend_parity_check.py --from 2026-06-01 --to 2026-12-20
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import winner_pattern_basket_lab as lab  # noqa: E402

from trade_mcp import countertrend_basket as basket  # noqa: E402

LAB_SETTINGS = dict(
    lab.FINAL, max_entry_z=1.65, step=2.5, delta=1.0, maxlegs=6, stop_steps=6,
    k_sigma=2.0, time_stop=300, recover=True, recover_thr=-100.0,
    skip_hours=(0, 1, 2, 3, 4, 5, 12, 13),
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="dfrom", default="2026-06-01")
    parser.add_argument("--to", dest="dto", default="2026-12-20")
    parser.add_argument("--dir", dest="tick_dir", type=Path,
                        default=ROOT / "data" / "xau_1s_2026-06_12" / "XAUUSD_duka")
    args = parser.parse_args()

    files = sorted(args.tick_dir.glob("XAUUSD_duka_*.jsonl.gz"))
    if not files:
        print(f"no day files under {args.tick_dir}", file=sys.stderr)
        return 2

    ts, bid, ask = basket.load_points(files, dfrom=args.dfrom, dto=args.dto)
    dated = all(basket._DAY_IN_NAME.search(item.name) for item in files)
    app_bars = basket.minute_bars(ts, bid, ask,
                                  dfrom=None if dated else args.dfrom,
                                  dto=None if dated else args.dto)
    app_trades = basket.simulate(app_bars, basket.DEFAULT_SETTINGS)

    lab_bars = lab.prepare(args.dfrom, args.dto)
    lab_trades = lab.simulate_pattern(lab_bars, **LAB_SETTINGS)

    bars_match = {
        name: np.allclose(app_bars[name], lab_bars[name], equal_nan=True)
        for name in ("C", "H", "L", "vwap", "sigma")
    }
    bars_match["hours"] = np.array_equal(app_bars["hours"], lab_bars["hours"])
    app_stats = basket.summary(app_trades)
    lab_stats = lab.stats(lab_trades)
    app_key = sorted((t["date"], t["hour"], round(t["pnl"], 2)) for t in app_trades)
    lab_key = sorted((t["date"], t["hour"], round(t["pnl"], 2)) for t in lab_trades)

    print(f"window {args.dfrom}..{args.dto} · ticks {ts.size:,} · day files {len(files)}")
    print(f"bar parity: {bars_match} · m0 equal: {app_bars['m0'] == lab_bars['m0']}")
    print(f"app: PF={app_stats['pf']:.3f} n={app_stats['baskets']} "
          f"net={app_stats['net']:+.2f} WR={app_stats['win_rate']:.1f}% "
          f"DD={app_stats['max_drawdown']:.0f}")
    print(f"lab: PF={lab_stats[0]:.3f} n={lab_stats[1]} net={lab_stats[2]:+.2f} "
          f"WR={lab_stats[3]:.1f}%")
    same = app_key == lab_key
    print(f"identical trades: {same} (app {len(app_key)}, lab {len(lab_key)})")
    return 0 if same and all(bars_match.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
