"""Stricter validation of vwap_ema after the review: realistic anchor, spread, rollover,
closed-bar MTF, walk-forward 60d train / 20d test, and a second feed as replication.

    .venv/bin/python scripts/validate_v2.py [--out reports/validation_v2.md]

Offline. The session spread matrix is an ASSUMPTION (see engines.session_spread).
"""

from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from validate_engines import fmt_pf, metrics, walk_forward  # noqa: E402

from trade_mcp.engines import Options, backtest, load_m1_csv  # noqa: E402

DAY = 86400


def ts_of(date: str) -> int:
    return int(dt.datetime.fromisoformat(date).replace(tzinfo=dt.timezone.utc).timestamp())


def day(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


VARIANTS = {
    "A. plain (00:00 anchor, flat 0.25)": Options(),
    "B. anchor 22:00 UTC": Options(vwap_anchor_hour=22),
    "C. B + rollover block + session spread": Options(vwap_anchor_hour=22, block_rollover=True, spread_model="session"),
    "D. C + EMA200(M15) bias": Options(vwap_anchor_hour=22, block_rollover=True, spread_model="session", ema200_tf="M15"),
}


def full_row(bars, opts):
    res = backtest(bars, "vwap_ema", "M5", opts=opts)
    m = metrics(res.trades)
    return m


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "reports" / "validation_v2.md"))
    args = ap.parse_args()
    feeds = {
        "feed A (datasets/3month.csv, 2026-08-17..12-04)": load_m1_csv(ROOT / "datasets" / "3month.csv"),
        "feed B (datasets/feed_b_chart_1m_2026-09_12.csv.gz, 2026-09-01..12-20)": load_m1_csv(ROOT / "datasets" / "feed_b_chart_1m_2026-09_12.csv.gz"),
    }
    L = [
        "# vwap_ema: stricter validation (v2)",
        "",
        "Assumptions: spread matrix (07-17 0.25, 17-22 0.30, 22-07 0.50), rollover 21:00-22:30 UTC blocked,",
        "all unverified against broker data. Spread is per trade at entry bar hour. Not financial advice.",
        "",
        "## 1. Full-sample metrics per variant",
        "",
        "| feed | variant | trades | win % | net | PF | max DD |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for fname, bars in feeds.items():
        for vname, opts in VARIANTS.items():
            m = full_row(bars, opts)
            res = backtest(bars, "vwap_ema", "M5", opts=opts).summary()
            L.append(f"| {fname.split(' (')[0]} | {vname} | {m['n']} | {m['win']:.2f} | {m['net']:.2f} | {fmt_pf(m['pf'])} | {res['max_drawdown_points']} |")
    L.append("")

    L += ["## 2. Walk-forward, 60 days train / 20 days test, step 20 (review protocol)", ""]
    L += ["Note: the sample spans about 110 days, so there are only 2 OOS windows. The '>60% of windows' rule cannot be meaningfully tested here.", ""]
    for fname, bars in feeds.items():
        for vname in ("A. plain (00:00 anchor, flat 0.25)", "D. C + EMA200(M15) bias"):
            opts = VARIANTS[vname]
            rows = walk_forward(bars, "vwap_ema", "M5", opts=opts, train_days=60, test_days=20)
            L += [f"### {fname.split(' (')[0]} - {vname}", "", "| test start | params | IS PF | OOS PF | OOS n | OOS net |", "|---|---|---:|---:|---:|---:|"]
            for r in rows:
                if r["params"] is None:
                    L.append(f"| {day(r['window'][1])} | no params with >=20 IS trades | | | | |")
                    continue
                sl, rr = r["params"]
                L.append(f"| {day(r['window'][1])} | {sl} x {rr} | {fmt_pf(r['is']['pf'])} | {fmt_pf(r['oos']['pf'])} | {r['oos']['n']} | {r['oos']['net']:.2f} |")
            L.append("")

    L += ["## 3. Unseen segment: feed B from 2026-12-05 (after the original analysis window), fixed params 1.5 x 2.0", ""]
    L += ["| variant | trades | win % | net | PF |", "|---|---:|---:|---:|---:|"]
    seg_start = ts_of("2026-12-05")
    bars_b = feeds[list(feeds)[1]]
    for vname, opts in VARIANTS.items():
        res = backtest(bars_b, "vwap_ema", "M5", opts=opts)
        m = metrics([t for t in res.trades if t.entry_ts >= seg_start])
        L.append(f"| {vname} | {m['n']} | {m['win']:.2f} | {m['net']:.2f} | {fmt_pf(m['pf'])} |")
    L.append("")

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(L) + "\n"
    out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
