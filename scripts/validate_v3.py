"""Walk-forward (60d train / 20d test) for: momentum+gradient, ema_scalp+gradient, asian_sweep.

    .venv/bin/python scripts/validate_v3.py [--out reports/validation_v3.md]

Parameters (sl x rr x gradient threshold) are chosen in-sample by PF (>=20 IS trades).
Gate from the review: OOS PF > 1.15. Spread model: session (ASSUMED matrix), rollover blocked.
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


def day(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def configs():
    grad_small = dict(grad_n1=5, grad_g=2, grad_n2=3)
    out = {}
    for eng, tf, base_grid in (
        ("momentum", "M5", {"thr": [None, 0.05, 0.10, 0.20]}),
        ("ema_scalp", "M5", {"thr": [None, 0.05, 0.10, 0.20]}),
        ("asian_sweep", "M15", {"thr": [None]}),
    ):
        sls, rrs = ((0.75, 1.0, 1.5), (1.0, 1.5, 2.0)) if eng == "asian_sweep" else ((1.0, 1.5, 2.0, 2.5), (1.5, 2.0, 3.0))
        out[eng] = (tf, [
            (sl, rr, thr)
            for sl, rr, thr in itertools.product(sls, rrs, base_grid["thr"])
        ], lambda thr, eng=eng: Options(
            spread_model="session", block_rollover=True,
            grad_thr=thr, **grad_small
        ) if (eng != "asian_sweep") else Options(spread_model="session", block_rollover=True))
    return out


def walk(bars, eng, tf, grid, make_opts, train_days=60, test_days=20):
    ts_all = [b.ts for b in bars]
    first, last = bars[0].ts, bars[-1].ts
    rows = []
    start = first
    while start + (train_days + test_days) * DAY <= last + DAY:
        tr_lo, tr_hi = start, start + train_days * DAY
        te_lo, te_hi = tr_hi, tr_hi + test_days * DAY
        seg = bars[bisect.bisect_left(ts_all, tr_lo): bisect.bisect_left(ts_all, te_hi)]
        best = None
        for sl, rr, thr in grid:
            res = backtest(seg, eng, tf, sl_atr=sl, rr=rr, opts=make_opts(thr))
            m = metrics([t for t in res.trades if tr_lo <= t.entry_ts < tr_hi])
            if m["n"] >= 20 and (best is None or m["pf"] > best[0]["pf"]):
                best = (m, sl, rr, thr)
        if best is None:
            rows.append((tr_lo, te_lo, None))
        else:
            _, sl, rr, thr = best
            res = backtest(seg, eng, tf, sl_atr=sl, rr=rr, opts=make_opts(thr))
            oos = metrics([t for t in res.trades if te_lo <= t.entry_ts < te_hi])
            rows.append((tr_lo, te_lo, (sl, rr, thr, best[0]["pf"], oos)))
        start += test_days * DAY
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "reports" / "validation_v3.md"))
    args = ap.parse_args()
    feeds = {
        "feed A": load_m1_csv(ROOT / "datasets" / "3month.csv"),
        "feed B": load_m1_csv(ROOT / "datasets" / "feed_b_chart_1m_2026-09_12.csv.gz"),
    }
    L = [
        "# validation v3: gradient filter and Asian sweep (walk-forward 60d/20d)",
        "",
        "Gate (review): OOS PF > 1.15. Spread: session matrix (ASSUMED, not broker data), rollover 21:00-22:30 UTC blocked.",
        "Only 2 OOS windows per feed; the window-share rule cannot be meaningfully tested with this sample.",
        "",
    ]
    summary = []
    for eng, (tf, grid, make_opts) in configs().items():
        for fname, bars in feeds.items():
            rows = walk(bars, eng, tf, grid, make_opts)
            L += [f"## {eng} ({tf}) - {fname}", "", "| test start | IS-chosen sl x rr x thr | IS PF | OOS PF | OOS n | OOS net |", "|---|---|---:|---:|---:|---:|"]
            oos_pfs, oos_net, oos_n = [], 0.0, 0
            for _tr_lo, te_lo, res in rows:
                if res is None:
                    L.append(f"| {day(te_lo)} | no params with >=20 IS trades | | | | |")
                    continue
                sl, rr, thr, is_pf, oos = res
                L.append(f"| {day(te_lo)} | {sl} x {rr} x {thr} | {fmt_pf(is_pf)} | {fmt_pf(oos['pf'])} | {oos['n']} | {oos['net']:.2f} |")
                oos_pfs.append(oos["pf"])
                oos_net += oos["net"]
                oos_n += oos["n"]
            pass_n = sum(1 for p in oos_pfs if p > 1.15)
            summary.append((eng, fname, oos_n, round(oos_net, 2), pass_n, len(oos_pfs)))
            L.append("")
    L += ["## Summary (gate: OOS PF > 1.15)", "", "| engine | feed | OOS trades | OOS net | windows > 1.15 |", "|---|---|---:|---:|---:|"]
    for eng, fname, n, net, p, tot in summary:
        L.append(f"| {eng} | {fname} | {n} | {net} | {p}/{tot} |")
    L.append("")
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(L) + "\n"
    out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
