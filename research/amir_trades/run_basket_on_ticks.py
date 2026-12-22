"""Run the basket method on Dukascopy XAUUSD ticks (Sep-Dec 2026).

Two entry sources (both produce the same basket manager; only the trigger differs):
  trader : the first-entry time/side of amir's real baskets (broker time - 2h = UTC).
  engine : entries from the user's CFAR engine (vc35 per-chart variant), taken from
           the other branch's checkout passed with --engine-src.

Ticks: CSV with columns ts,bid,ask (UTC epoch seconds). Build them once from the
pickles with the other branch's scripts/build_tick_pickles.py (see README notes).

Usage:
  python3 research/amir_trades/run_basket_on_ticks.py --ticks-dir /tmp/ticks_csv --mode trader
  python3 research/amir_trades/run_basket_on_ticks.py --ticks-dir /tmp/ticks_csv --mode engine \
      --engine-src /tmp/fa14e785 --settings presets/cfar-user/vc-jooon35.json
"""
from __future__ import annotations

import argparse
import bisect
import calendar
import importlib.util
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from basket_strategy import BasketParams, full_stats, simulate_quotes  # noqa: E402
from load_trades import broker_to_utc_epoch, group_baskets, load_positions  # noqa: E402

MONTHS = ["2026-09", "2026-10", "2026-11", "2026-12"]
# broker server time -> UTC: see load_trades.broker_to_utc_epoch (DST-aware, +3 then +2)


def load_ticks(ticks_dir: Path):
    ts, quotes = [], []
    for m in MONTHS:
        with open(ticks_dir / f"{m}.csv") as fh:
            next(fh)
            for line in fh:
                a, b, c = line.split(",")
                ts.append(float(a))
                quotes.append((float(b), float(c)))
    return ts, quotes


def events_to_index(ts, events):
    """(utc_epoch, side) -> {tick_index: side}; first tick at/after the event."""
    out = {}
    for t, side in sorted(events):
        i = bisect.bisect_left(ts, t)
        if i < len(ts) and i not in out:
            out[i] = side
    return out


def trader_events(csv_path: Path):
    bk = group_baskets(load_positions(csv_path))
    ev = []
    for members in bk.values():
        first = members[0]
        t = broker_to_utc_epoch(first.open_time)
        ev.append((t, first.side))
    return ev


def engine_events(engine_src: Path, settings: Path, ts, quotes):
    """Run the engine's per-chart CFAR variant month by month; return entry events."""
    src = engine_src / "src"
    scripts = engine_src / "scripts"
    sys.path.insert(0, str(src))
    spec = importlib.util.spec_from_file_location(
        "shape_user_cfar_months", scripts / "shape_user_cfar_months.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cfar = mod.suc.load_cfar_settings(settings)
    events, per_month_trades = [], {}
    for m in MONTHS:
        lo = calendar.timegm(datetime.strptime(m + "-01", "%Y-%m-%d").timetuple())
        y, mo = map(int, m.split("-"))
        hi = calendar.timegm(datetime(y + (mo == 12), 1 if mo == 12 else mo + 1, 1).timetuple())
        rows = [(t, b, a) for t, (b, a) in zip(ts, quotes) if lo - 86400 <= t < hi + 86400]
        trades, _ = mod.simulate_perchart(rows, cfar)
        per_month_trades[m] = trades
        events += [(float(tr["entry_ts"]), tr["side"]) for tr in trades
                   if lo <= float(tr["entry_ts"]) < hi]
    engine_only = [tr for m in MONTHS for tr in per_month_trades[m]]
    return events, engine_only


def by_month(results, ts):
    out = defaultdict(list)
    for r in results:
        m = datetime.fromtimestamp(ts[r.open_index], tz=timezone.utc).strftime("%Y-%m")
        out[m].append(r)
    return {m: full_stats(v) for m, v in sorted(out.items())}


def engine_only_stats(trades):
    pnls = [float(t["net_usd"]) for t in trades]
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    return {"trades": len(pnls), "net": round(sum(pnls), 2), "gross_profit": round(gp, 2),
            "gross_loss": round(-gl, 2),
            "profit_factor": round(gp / gl, 3) if gl > 0 else None,
            "win_rate_pct": round(100 * sum(1 for p in pnls if p > 0) / len(pnls), 2) if pnls else 0.0}


def real_account_stats(csv_path: Path):
    pos = load_positions(csv_path)
    pnls = [p.profit for p in pos]
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    bk = group_baskets(pos)
    bp = [sum(p.profit for p in m) for m in bk.values()]
    bgp = sum(p for p in bp if p > 0)
    bgl = -sum(p for p in bp if p < 0)
    return {"positions": len(pos), "net": round(sum(pnls), 2), "gross_profit": round(gp, 2),
            "gross_loss": round(-gl, 2), "profit_factor": round(gp / gl, 3),
            "baskets": len(bk), "basket_net": round(sum(bp), 2),
            "basket_profit_factor": round(bgp / bgl, 3) if bgl else None,
            "basket_win_rate_pct": round(100 * sum(1 for p in bp if p > 0) / len(bp), 2)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks-dir", required=True, type=Path)
    ap.add_argument("--mode", choices=["trader", "engine"], required=True)
    ap.add_argument("--engine-src", type=Path)
    ap.add_argument("--settings", type=Path, default=Path("presets/cfar-user/vc-jooon35.json"))
    ap.add_argument("--csv", type=Path, default=HERE / "ReportHistory-amir.csv")
    ap.add_argument("--step", type=float, default=5.0)
    ap.add_argument("--target", type=float, default=5.0)
    ap.add_argument("--multiplier", type=float, default=2.0)
    ap.add_argument("--max-levels", type=int, default=9)
    ap.add_argument("--base-lot", type=float, default=0.01)
    ap.add_argument("--cap-exit", action="store_true", help="close at market when the level cap is reached")
    ap.add_argument("--rebound", type=float, default=None, help="close in loss after rebound of R pts off trough")
    ap.add_argument("--out-json", type=Path)
    args = ap.parse_args(argv)

    ts, quotes = load_ticks(args.ticks_dir)
    params = BasketParams(base_lot=args.base_lot, step=args.step, target=args.target,
                          multiplier=args.multiplier, max_levels=args.max_levels,
                          cap_exit=args.cap_exit, rebound_r=args.rebound)
    engine_only = None
    if args.mode == "trader":
        events = trader_events(args.csv)
    else:
        if args.engine_src is None:
            ap.error("--engine-src is required for --mode engine")
        events, engine_only = engine_events(args.engine_src, args.engine_src / args.settings, ts, quotes)

    idx = events_to_index(ts, events)
    signal = lambda i, b, a: idx.get(i)  # noqa: E731
    results = simulate_quotes(quotes, signal, params, one_per_side=True)

    out = {
        "mode": args.mode,
        "params": vars(params),
        "entry_events": len(events),
        "basket_method": full_stats(results),
        "basket_method_by_month": by_month(results, ts),
        "real_account_amir": real_account_stats(args.csv),
    }
    if engine_only is not None:
        out["engine_alone"] = engine_only_stats(engine_only)
    text = json.dumps(out, ensure_ascii=False, indent=2, default=str)
    if args.out_json:
        args.out_json.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
