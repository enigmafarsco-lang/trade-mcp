#!/usr/bin/env python3
"""«فیلتر علی» research report — month by month, on whatever months are on disk.

    python scripts/ali_filter_report.py                      # every history/<YYYY-MM>
    python scripts/ali_filter_report.py --months 2026-09 2026-10 2026-11 2026-12
    python scripts/ali_filter_report.py --mode both --k 5 --max-lot 0.15 --json out.json

For every month it prefers the real ticks (``history/<month>/ticks.csv.gz``) and falls
back to the 1-minute chart file (``chart_1m.csv.gz``, see ``trade_mcp.chart_bars``), so a
month that only kept its minute chart still runs. The basket engine is run per month
(the session VWAP/sigma resets at the UTC day change, so months are independent), then:

* the MA2 gradient at every entry is sampled (`trade_mcp.basket_gradient`),
* «فیلتر علی» turns the slope into a lot per group (`trade_mcp.ali_filter`),
* the month-by-month table compares the flat 0.1-lot baseline with the filter, in both
  ``walkforward`` (schedule learnt from earlier months only) and ``insample`` mode.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import ali_filter, basket_gradient, chart_bars  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402


def month_sources(history: Path, months: list[str] | None) -> list[tuple[str, Path, Path | None]]:
    out: list[tuple[str, Path, Path | None]] = []
    for month_dir in sorted(history.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]")):
        month = month_dir.name
        if months and month not in months:
            continue
        ticks = month_dir / "ticks.csv.gz"
        chart = chart_bars.chart_csv_for(month_dir)
        if ticks.exists() or chart is not None:
            out.append((month, month_dir, ticks if ticks.exists() else None))
    return out


def month_rows(month_dir: Path, ticks_path: Path | None, prefer_bars: bool = False):
    """Minute rows for one month: chart_1m.csv.gz when present, else the ticks file."""
    chart = chart_bars.chart_csv_for(month_dir)
    if chart is not None and (prefer_bars or ticks_path is None):
        return chart_bars._read_chart_csv(chart), "bars"
    if ticks_path is not None:
        return chart_bars.rows_from_ticks(ticks_path), "ticks"
    if chart is not None:
        return chart_bars._read_chart_csv(chart), "bars"
    raise SystemExit(f"{month_dir}: neither ticks.csv.gz nor chart_1m.csv.gz")


def month_ticks(month_dir: Path, ticks_path: Path | None, rows, prefer_bars: bool = False):
    """A tick series for the gradient: the real ticks when they exist."""
    if ticks_path is not None and not prefer_bars:
        ts, bid, ask = basket.load_points([str(ticks_path)])
        return ts, bid, ask, "ticks"
    ts, bid, ask = chart_bars.synthetic_ticks(chart_bars.build_bars(rows))
    return ts, bid, ask, "synthetic"


def fmt_money(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:+,.2f}$"


def pf_text(value: float | None) -> str:
    if value is None:
        return "∞"
    if value > 99:
        return "∞"
    return f"{value:.2f}"


def stats_cells(stats: dict[str, Any]) -> str:
    return (f"{stats['n']} | {stats['win_rate']:.1f}% | {fmt_money(stats['net'])} | "
            f"{pf_text(stats.get('profit_factor'))} | {fmt_money(stats.get('drawdown'))}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Ali filter research (month by month)")
    ap.add_argument("--history", default=str(ROOT / "history"))
    ap.add_argument("--months", nargs="*", default=None)
    ap.add_argument("--ma2", type=int, default=1000)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=5000, help="gradient averaging window in ticks")
    ap.add_argument("--slope", type=int, default=100, help="slope length in ticks")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--max-lot", type=float, default=0.15)
    ap.add_argument("--min-wr", type=float, default=0.0)
    ap.add_argument("--mode", choices=("walkforward", "insample", "both"), default="both")
    ap.add_argument("--rule", choices=("quintile", "monotone"), default="quintile")
    ap.add_argument("--source", choices=("auto", "bars"), default="auto",
                    help="auto = ticks when available; bars = force the chart_1m path")
    ap.add_argument("--json", default=None, help="write the full result to this file")
    args = ap.parse_args()

    history = Path(args.history)
    sources = month_sources(history, args.months)
    if not sources:
        raise SystemExit(f"no months found under {history}")

    grad_params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg, "slope_n": args.slope}
    prefer_bars = args.source == "bars"
    rows_all: list[tuple[int, float, float, float, float, float]] = []
    month_rows_map: dict[str, list] = {}
    month_ticks_map: dict[str, Any] = {}
    sources_used: dict[str, str] = {}
    for month, month_dir, ticks_path in sources:
        rows, kind = month_rows(month_dir, ticks_path, prefer_bars)
        month_rows_map[month] = rows
        rows_all.extend(rows)
        month_ticks_map[month] = month_ticks(month_dir, ticks_path, rows, prefer_bars)
        sources_used[month] = f"{kind}/{month_ticks_map[month][3]}"
        print(f"… {month}: bars from {kind}, gradient ticks {month_ticks_map[month][3]} "
              f"({len(month_ticks_map[month][0]):,})", file=sys.stderr)

    # one continuous run over every month (the session VWAP/sigma resets daily anyway),
    # then the trades are bucketed by their own date.
    all_bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(all_bars, {})
    print(f"… run: {basket.count_bars(all_bars):,} bars · {len(trades)} baskets", file=sys.stderr)

    rows: list[dict[str, Any]] = []
    per_month: list[dict[str, Any]] = []
    features: dict[str, Any] = {}
    for month in sorted(month_rows_map):
        month_trades = [t for t in trades if str(t["date"])[:7] == month]
        ts, bid, ask, tick_kind = month_ticks_map[month]
        feats = basket_gradient.report(month_trades, ts, bid, ask, grad_params)
        base = basket.summary(month_trades)
        per_month.append({"month": month, "source": sources_used[month], "baskets": base["baskets"],
                          "win_rate": base["win_rate"], "net": round(base["net"], 2),
                          "pf": base["pf"],
                          "drawdown": round(basket._drawdown([t["pnl"] for t in month_trades]), 2)})
        for trade, feat in zip(month_trades, feats["rows"]):
            rows.append({"date": trade["date"], "pnl": float(trade["pnl"]),
                         "legs": trade.get("legs", 1), "dir": trade.get("dir"),
                         "slope": feat.get("slope"), "grad": feat.get("grad")})
        features[month] = {"by_sign": feats["by_sign"], "matrix": feats["matrix"],
                           "slope_quintiles": feats["slope_quintiles"], "corr": feats["corr"]}

    print("\n## ماه‌به‌ماه — خط پایه (لات ۰٫۱)\n")
    print("| ماه | منبع (بار/تیک گرادیان) | سبد | برد٪ | خالص | PF | حداکثر افت |")
    print("|---|---|---|---|---|---|---|")
    for m in per_month:
        print(f"| {m['month']} | {m['source']} | {m['baskets']} | {m['win_rate']:.1f}% | "
              f"{fmt_money(m['net'])} | {pf_text(m['pf'])} | {fmt_money(m['drawdown'])} |")
    total = basket.summary([{"pnl": r["pnl"], "mae": 0.0} for r in rows])
    signs = [{"pnl": r["pnl"], "mae": 0.0} for r in rows]
    print(f"| **کل** | — | {len(rows)} | {total['win_rate']:.1f}% | {fmt_money(total['net'])} | "
          f"{pf_text(total['pf'])} | {fmt_money(basket._drawdown([s['pnl'] for s in signs]))} |")

    out: dict[str, Any] = {"params": grad_params, "months": per_month, "features": features}
    modes = ("walkforward", "insample") if args.mode == "both" else (args.mode,)
    for mode in modes:
        plan = ali_filter.plan(rows, {"k": args.k, "max_lot": args.max_lot,
                                      "min_wr": args.min_wr, "mode": mode, "rule": args.rule})
        out[mode] = plan
        label = ("بی‌نگاه به آینده (walk-forward)" if mode == "walkforward" else "درون‌نمونه (بهینه)")
        label += " · قاعده " + ("پنجکی (لات از سود گروه)" if args.rule == "quintile" else "یکنوا (شیب منفی‌تر = لات بیشتر)")
        print(f"\n## فیلتر علی — {label}\n")
        print("| ماه | سبد پایه | خالص پایه | سبد علی | برد٪ علی | خالص علی | خالص هم‌مقیاس | PF علی | افت علی | حذف‌شده | میانگین لات |")
        print("|---|---|---|---|---|---|---|---|---|---|---|")
        for m in plan["monthly"]:
            b, a = m["base"], m["ali"]
            nrm_m = m.get("ali_norm") or {}
            print(f"| {m['month']} | {b['n']} | {fmt_money(b['net'])} | {a['n']} | "
                  f"{a['win_rate']:.1f}% | {fmt_money(a['net'])} | {fmt_money(nrm_m.get('net'))} | "
                  f"{pf_text(a.get('profit_factor'))} | "
                  f"{fmt_money(a['drawdown'])} | {a['dropped']} | {a['avg_lot']:.2f} |")
        b, a = plan["base"], plan["ali"]
        nrm = plan.get("ali_norm", {})
        print(f"| **کل** | {b['n']} | {fmt_money(b['net'])} | {a['n']} | {a['win_rate']:.1f}% | "
              f"{fmt_money(a['net'])} | {fmt_money(nrm.get('net'))} | {pf_text(a.get('profit_factor'))} | "
              f"{fmt_money(a['drawdown'])} | {a['dropped']} | {a['avg_lot']:.2f} |")
        if nrm:
            print(f"\nهم‌مقیاس (میانگین لات = {args.k and '0.1'} و ضریب {nrm.get('lot_factor')}): "
                  f"سبد {nrm['n']} · برد {nrm['win_rate']:.1f}% · خالص {fmt_money(nrm['net'])} "
                  f"(پایه {fmt_money(b['net'])}) · PF {pf_text(nrm.get('profit_factor'))} "
                  f"(پایه {pf_text(b.get('profit_factor'))}) · افت {fmt_money(nrm.get('drawdown'))} "
                  f"(پایه {fmt_money(b.get('drawdown'))})")
        if plan["cells"]:
            print("\n| گروه (شیب گرادیان) | سبد | برد٪ | خالص @۰٫۱ | میانگین | لات |")
            print("|---|---|---|---|---|---|")
            for c in plan["cells"]:
                lot = f"{c['lot']:.2f}" if c["lot"] > 0 else "**حذف**"
                print(f"| {c['slope_from']:+.5f} → {c['slope_to']:+.5f} | {c['n']} | "
                      f"{c['win_rate']:.1f}% | {fmt_money(c['net'])} | {fmt_money(c['avg'])} | {lot} |")

    if args.json:
        Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n(json: {args.json})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
