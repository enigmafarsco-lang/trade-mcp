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
    sign = "+" if value >= 0 else "−"
    return f"{sign}${abs(value):,.2f}"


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
    ap.add_argument("--keep", type=int, default=2,
                    help="how many of the trained groups survive (rest is dropped)")
    ap.add_argument("--train", type=int, default=2,
                    help="number of leading months used to LEARN the filter (default 2)")
    ap.add_argument("--rule", choices=("quintile", "monotone", "cells"), default="quintile",
                    help="cells = sign of avgG × |avgG| vs the month's average |avgG|")
    ap.add_argument("--ref", choices=("month", "trailing"), default="trailing",
                    help="cells rule only: month-wide average (ex-post) or the running "
                         "average since the month start (no look-ahead)")
    ap.add_argument("--use-slope", action="store_true",
                    help="cells rule: also split by the slope direction (8 cells)")
    ap.add_argument("--table-only", action="store_true", help="print nothing but the table")
    ap.add_argument("--detail", action="store_true", help="also print the long per-model tables")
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
        if not args.table_only:
            print(f"… {month}: bars from {kind}, gradient ticks {month_ticks_map[month][3]} "
                  f"({len(month_ticks_map[month][0]):,})", file=sys.stderr)

    # one continuous run over every month (the session VWAP/sigma resets daily anyway),
    # then the trades are bucketed by their own date.
    all_bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(all_bars, {})
    if not args.table_only:
        print(f"… run: {basket.count_bars(all_bars):,} bars · {len(trades)} baskets", file=sys.stderr)

    rows: list[dict[str, Any]] = []
    per_month: list[dict[str, Any]] = []
    features: dict[str, Any] = {}
    for month in sorted(month_rows_map):
        month_trades = [t for t in trades if str(t["date"])[:7] == month]
        ts, bid, ask, tick_kind = month_ticks_map[month]
        feats = basket_gradient.report(month_trades, ts, bid, ask, grad_params)
        rel = basket_gradient.month_relative_features(
            month_trades, ts, bid, ask, {**grad_params, "ref": args.ref})
        base = basket.summary(month_trades)
        per_month.append({"month": month, "source": sources_used[month], "baskets": base["baskets"],
                          "win_rate": base["win_rate"], "net": round(base["net"], 2),
                          "pf": base["pf"],
                          "drawdown": round(basket._drawdown([t["pnl"] for t in month_trades]), 2)})
        for trade, feat, cell in zip(month_trades, feats["rows"], rel["rows"]):
            rows.append({"date": trade["date"], "pnl": float(trade["pnl"]),
                         "legs": trade.get("legs", 1), "dir": trade.get("dir"),
                         "slope": feat.get("slope"), "grad": feat.get("grad"),
                         "sign": cell.get("sign"), "abs_rel": cell.get("abs_rel"),
                         "slope_sign": cell.get("slope_sign")})
        features[month] = {"by_sign": feats["by_sign"], "matrix": feats["matrix"],
                           "slope_quintiles": feats["slope_quintiles"], "corr": feats["corr"]}

    # ---- learn the filter on the first N months, then one comparison table ----
    rule_fa = {"quintile": "پنجکی (لات از سود گروه، ضررده‌ها حذف)",
               "monotone": "یکنوا (شیب منفی‌تر = لات بیشتر)",
               "cells": "خانه‌های گرادیان نسبت به میانگین ماه"}
    plan = ali_filter.plan_train(rows, {"k": args.k, "max_lot": args.max_lot,
                                        "min_wr": args.min_wr, "rule": args.rule,
                                        "use_slope": args.use_slope,
                                        "keep": args.keep, "train_count": args.train})
    out: dict[str, Any] = {"params": grad_params, "months": per_month,
                           "features": features, "filter": plan}
    cfg = plan["config"]
    if not args.table_only:
        print(f"\n## فیلتر آموزش‌دیده روی {cfg['train_count']} ماه اول "
              f"({', '.join(plan['train_months'])}) · قاعده {rule_fa[args.rule]}\n")
        head = "| گروه | سبد (آموزش) | برد٪ | خالص | میانگین | لات |" if args.rule == "cells" \
            else "| گروه (شیب گرادیان) | سبد (آموزش) | برد٪ | خالص | میانگین | لات |"
        print(head)
        print("|---|---|---|---|---|---|")
        for c in plan["cells"]:
            lot = f"{c['lot']:.2f}" if c["lot"] > 0 else "**حذف**"
            name = (c.get("key") or "").replace("|", " · ") if args.rule == "cells" \
                else f"{c['slope_from']:+.5f} → {c['slope_to']:+.5f}"
            print(f"| {name} | {c['n']} | {c['win_rate']:.1f}% | "
                  f"{fmt_money(c['net'])} | {fmt_money(c['avg'])} | {lot} |")

    def cell(stats: dict[str, Any]) -> str:
        return (f"{stats['n']} سبد · {fmt_money(stats['net'])} · {stats['win_rate']:.1f}٪ · "
                f"میانگین {fmt_money(stats.get('avg'))} · PF {pf_text(stats.get('profit_factor'))}")

    print("\n## جدول مقایسه‌ای — یک مدل، سه حالت\n")
    print("| ماه | فاز | مدل بهینه بدون فیلتر (لات ۰٫۱) | فیلتر با لات ثابت ۰٫۱ | فیلتر با لات متغیر |")
    print("|---|---|---|---|---|")
    for m in plan["monthly"]:
        phase = "آموزش" if m["phase"] == "train" else "**تست**"
        print(f"| {m['month']} | {phase} | {cell(m['base'])} | {cell(m['fixed'])} | {cell(m['var'])} |")
    t = plan["total"]
    for phase, label in (("train", "جمع آموزش"), ("test", "**جمع تست**")):
        ph = (plan.get("phases") or {}).get(phase) or {}
        if ph:
            print(f"| {label} | — | {cell(ph['base'])} | {cell(ph['fixed'])} | **{cell(ph['var'])}** |")
    print(f"| **کل** | — | {cell(t['base'])} | {cell(t['fixed'])} | **{cell(t['var'])}** |")
    print(f"| افت / حذف | — | {fmt_money(t['base']['drawdown'])} | "
          f"{fmt_money(t['fixed']['drawdown'])} | {fmt_money(t['var']['drawdown'])} / "
          f"{t['var'].get('dropped', 0)} سبد · میانگین لات {t['var'].get('avg_lot', 0):.2f} |")

    if args.detail:
        print("\n## منبع هر ماه\n")
        print("| ماه | منبع | سبد | برد٪ | خالص | PF | افت |")
        print("|---|---|---|---|---|---|---|")
        for m in per_month:
            print(f"| {m['month']} | {m['source']} | {m['baskets']} | {m['win_rate']:.1f}% | "
                  f"{fmt_money(m['net'])} | {pf_text(m['pf'])} | {fmt_money(m['drawdown'])} |")

    if args.json:
        Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n(json: {args.json})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
