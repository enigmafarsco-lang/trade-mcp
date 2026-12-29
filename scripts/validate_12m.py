"""12-month walk-forward (60-day IS / 20-day OOS, step 20 days) on the 2026 tick-built M1 data.

    .venv/bin/python scripts/validate_12m.py [--out reports/validation_12m.md]

Per window: pick the IS-best params (max PF, >=50 IS trades) over a small grid, run them once on OOS.
Two spread models: flat 0.25 (the review's optimistic figure) and measured (2026 session medians).
Gate (review): OOS PF > 1.15 in more than 60% of windows.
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
IS_DAYS, OOS_DAYS, STEP_DAYS = 60, 20, 20

# engine -> (tf, list of option variants); sl x rr is always in the grid
ENGINE_SPECS = {
    "ema_scalp": ("M5", [{}]),
    "rsi2": ("M15", [{"rsi2_exit": "none"}, {"rsi2_exit": "level"}, {"rsi2_exit": "sma5"}, {"rsi2_exit": "time", "time_stop_bars": 8}]),
    "vwap_ema": ("M5", [{}]),
    "momentum": ("M5", [{}]),
    "gradient_engine": ("M1", [{"grad_exit": False}, {"grad_exit": True}]),
}
SLS = (1.0, 1.5, 2.0)
RRS = (1.0, 1.5, 2.0)


def day(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def run(seg, eng, tf, sl, rr, spread_model, spread, variant):
    opts = Options(spread_model=spread_model, **variant)
    return backtest(seg, eng, tf, sl_atr=sl, rr=rr, spread=spread, opts=opts)


def walk(bars, eng, tf, variants, spread_model, spread):
    ts_all = [b.ts for b in bars]
    first, last = bars[0].ts, bars[-1].ts
    rows = []
    start = first
    grid = list(itertools.product(SLS, RRS, variants))
    while start + (IS_DAYS + OOS_DAYS) * DAY <= last + DAY:
        is_lo, is_hi = start, start + IS_DAYS * DAY
        oos_hi = is_hi + OOS_DAYS * DAY
        seg = bars[bisect.bisect_left(ts_all, is_lo): bisect.bisect_left(ts_all, oos_hi)]
        best = None
        for sl, rr, var in grid:
            r = run(seg, eng, tf, sl, rr, spread_model, spread, var)
            m = metrics([t for t in r.trades if is_lo <= t.entry_ts < is_hi])
            if m["n"] >= 50 and (best is None or m["pf"] > best[0]["pf"]):
                best = (m, sl, rr, var)
        if best is None:
            rows.append((day(is_hi), "no params with >=50 IS trades", None, None, 0, 0.0))
        else:
            _, sl, rr, var = best
            r = run(seg, eng, tf, sl, rr, spread_model, spread, var)
            oos = metrics([t for t in r.trades if is_hi <= t.entry_ts < oos_hi])
            label = f"{sl} x {rr} x {var.get('rsi2_exit', var.get('grad_exit', ''))}".rstrip(" x")
            rows.append((day(is_hi), label, best[0]["pf"], oos["pf"], oos["n"], oos["net"]))
        start += STEP_DAYS * DAY
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "reports" / "validation_12m.md"))
    ap.add_argument("--m1", default=str(ROOT / "data" / "m1" / "XAUUSD_2026_M1_mid.csv"))
    args = ap.parse_args()
    m1 = load_m1_csv(args.m1)
    L = [
        "# 12-month walk-forward: 60-day IS / 20-day OOS, step 20 days",
        "",
        f"Data: 2026 Dukascopy ticks -> M1 mid (data/m1, {len(m1)} bars, {day(m1[0].ts)} to {day(m1[-1].ts)} UTC).",
        "Grid per window: sl_atr {1,1.5,2} x rr {1,1.5,2} x engine variants. Pick max IS PF (>=50 IS trades), run once on OOS.",
        "Gate (review): OOS PF > 1.15 in more than 60% of windows.",
        "",
    ]
    summary = []
    for spread_model, spread in (("flat", 0.25), ("measured", 0.0)):
        label = "flat 0.25" if spread_model == "flat" else "measured session medians"
        for eng, (tf, variants) in ENGINE_SPECS.items():
            rows = walk(m1, eng, tf, variants, spread_model, spread)
            pfs = [r[3] for r in rows if r[3] is not None]
            passed = sum(1 for p in pfs if p > 1.15)
            net = round(sum(r[5] for r in rows), 2)
            oos_n = sum(r[4] for r in rows)
            ok = len(pfs) and passed / len(pfs) > 0.60
            summary.append((label, eng, tf, oos_n, net, f"{passed}/{len(pfs)}", "PASS" if ok else "FAIL"))
            L += [f"## {eng} ({tf}) - {label}", "",
                  "| IS end | IS-chosen params | IS PF | OOS PF | OOS n | OOS net |", "|---|---|---:|---:|---:|---:|"]
            for d, lab, ispf, oospf, n, nt in rows:
                L.append(f"| {d} | {lab} | {fmt_pf(ispf) if ispf is not None else '-'} | {fmt_pf(oospf) if oospf is not None else '-'} | {n} | {nt:.2f} |")
            L.append("")
            print(eng, label, passed, len(pfs), net, flush=True)
    L += ["## Summary (gate: OOS PF > 1.15 in more than 60% of windows)", "",
          "| spread | engine | tf | OOS trades | OOS net | windows > 1.15 | gate |", "|---|---|---|---:|---:|---:|---|"]
    for label, eng, tf, n, net, wins, g in summary:
        L.append(f"| {label} | {eng} | {tf} | {n} | {net} | {wins} | {g} |")
    text = "\n".join(L) + "\n"
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text[-1500:])


if __name__ == "__main__":
    main()
