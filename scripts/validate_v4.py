"""gradient_engine on M1: walk-forward 60d/20d, IS-chosen sl x rr x grad_exit, spread 0.50.

    .venv/bin/python scripts/validate_v4.py [--out reports/validation_v4.md]

0.50 is the median spread measured on the tick feed (data/ticks), not the 0.25 assumption.
Gate: OOS PF > 1.15 in most windows.
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import itertools
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from validate_engines import fmt_pf, metrics  # noqa: E402

from trade_mcp.engines import Options, backtest, load_m1_csv  # noqa: E402

DAY = 86400
SPREAD = 0.50


def day(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "reports" / "validation_v4.md"))
    args = ap.parse_args()
    feeds = {
        "feed A": load_m1_csv(ROOT / "datasets" / "3month.csv"),
        "feed B": load_m1_csv(ROOT / "datasets" / "feed_b_chart_1m_2026-09_12.csv.gz"),
    }
    grid = list(itertools.product((1.0, 1.5, 2.0, 3.0), (1.0, 1.5, 2.0), (False, True)))
    L = [
        "# validation v4: gradient_engine (M1), walk-forward 60d/20d",
        "",
        f"Spread {SPREAD} per trade (median measured on ticks). Entry: smoothed gradient (SMA20 -> G4 -> SMA20, price units)",
        "crosses above +Q70(|G|) or below -Q70(|G|) of the previous 500 bars. Exit: stop/target, or gradient back through zero if grad_exit.",
        "Gate: OOS PF > 1.15. Only 2 OOS windows per feed.",
        "",
    ]
    summary = []
    for fname, bars in feeds.items():
        ts_all = [b.ts for b in bars]
        first, last = bars[0].ts, bars[-1].ts
        L += [f"## {fname}", "", "| test start | IS-chosen sl x rr x grad_exit | IS PF | OOS PF | OOS n | OOS net |", "|---|---|---:|---:|---:|---:|"]
        oos_pfs, net, nn = [], 0.0, 0
        start = first
        while start + 80 * DAY <= last + DAY:
            tr_lo, tr_hi, te_hi = start, start + 60 * DAY, start + 80 * DAY
            seg = bars[bisect.bisect_left(ts_all, tr_lo): bisect.bisect_left(ts_all, te_hi)]
            best = None
            for sl, rr, ge in grid:
                r = backtest(seg, "gradient_engine", "M1", sl_atr=sl, rr=rr, spread=SPREAD, opts=Options(grad_exit=ge))
                m = metrics([t for t in r.trades if tr_lo <= t.entry_ts < tr_hi])
                if m["n"] >= 50 and (best is None or m["pf"] > best[0]["pf"]):
                    best = (m, sl, rr, ge)
            if best is None:
                L.append(f"| {day(tr_hi)} | no params with >=50 IS trades | | | | |")
            else:
                _, sl, rr, ge = best
                r = backtest(seg, "gradient_engine", "M1", sl_atr=sl, rr=rr, spread=SPREAD, opts=Options(grad_exit=ge))
                oos = metrics([t for t in r.trades if tr_hi <= t.entry_ts < te_hi])
                L.append(f"| {day(tr_hi)} | {sl} x {rr} x {ge} | {fmt_pf(best[0]['pf'])} | {fmt_pf(oos['pf'])} | {oos['n']} | {oos['net']:.2f} |")
                oos_pfs.append(oos["pf"])
                net += oos["net"]
                nn += oos["n"]
            start += 20 * DAY
        passed = sum(1 for p in oos_pfs if p > 1.15)
        summary.append((fname, nn, round(net, 2), passed, len(oos_pfs)))
        L.append("")
    L += ["## Summary (gate: OOS PF > 1.15)", "", "| feed | OOS trades | OOS net | windows > 1.15 |", "|---|---:|---:|---:|"]
    for fname, n_, net_, p, tot in summary:
        L.append(f"| {fname} | {n_} | {net_} | {p}/{tot} |")
    L.append("")
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(L) + "\n"
    out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
