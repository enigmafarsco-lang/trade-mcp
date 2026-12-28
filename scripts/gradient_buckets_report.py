#!/usr/bin/env python3
"""Buckets of baskets by the MA2 gradient *relative to the month itself*.

    python scripts/gradient_buckets_report.py                       # every month on disk
    python scripts/gradient_buckets_report.py --ma2 200 --g2 4 --avg 1000 --slope 100

For every basket the average MA2 gradient (`avgG`) is sampled at the entry tick and
compared with the **average of `avgG` over that same month**, so the question is not
"how big is the gradient" but "is it above or below what this month usually does".
Each entry lands in one of four cells (above/below the month mean × slope up/down), and
the report shows count, win rate and net per cell — per month and pooled — plus how many
months each cell was profitable, which is the only thing that says if it is repeatable.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import ali_filter_report as rep  # noqa: E402  (shares the month/tick loading helpers)
from trade_mcp import basket_gradient, chart_bars  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402

CELLS4 = [("pos", "strong"), ("pos", "weak"), ("neg", "strong"), ("neg", "weak")]
CELL_LABEL = {
    ("pos", "strong"): "مثبت · قوی‌تر از میانگین |G| ماه",
    ("pos", "weak"): "مثبت · ضعیف‌تر از میانگین |G| ماه",
    ("neg", "strong"): "منفی · قوی‌تر از میانگین |G| ماه",
    ("neg", "weak"): "منفی · ضعیف‌تر از میانگین |G| ماه",
}


def money(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{'+' if v >= 0 else '−'}${abs(v):,.2f}"


def cell_text(n: int, wr: float, net: float) -> str:
    if not n:
        return "—"
    return f"{n} سبد · {wr:.1f}٪ · {money(net)}"


def main() -> int:
    ap = argparse.ArgumentParser(description="gradient buckets relative to each month")
    ap.add_argument("--history", default=str(ROOT / "history"))
    ap.add_argument("--months", nargs="*", default=None)
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    ap.add_argument("--source", choices=("auto", "bars"), default="auto")
    args = ap.parse_args()

    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg, "slope_n": args.slope}
    sources = rep.month_sources(Path(args.history), args.months)
    if not sources:
        raise SystemExit("no months found")
    rows_all: list[tuple] = []
    month_rows: dict[str, list] = {}
    month_ticks: dict[str, Any] = {}
    for month, month_dir, ticks_path in sources:
        rows, kind = rep.month_rows(month_dir, ticks_path, args.source == "bars")
        month_rows[month] = rows
        rows_all.extend(rows)
        month_ticks[month] = rep.month_ticks(month_dir, ticks_path, rows, args.source == "bars")
        print(f"… {month}: bars {kind} · gradient ticks {month_ticks[month][3]}", file=sys.stderr)

    bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(bars, {})
    months = sorted(month_rows)
    print(f"… {basket.count_bars(bars):,} bars · {len(trades)} baskets\n", file=sys.stderr)

    feats: dict[str, list[dict[str, Any]]] = {}
    means: dict[str, float] = {}
    for month in months:
        ts, bid, ask, _kind = month_ticks[month]
        f = basket_gradient.month_relative_features(trades, ts, bid, ask, params)
        feats[month] = [r for r in f["rows"] if r["month"] == month]
        means[month] = f["month_mean"].get(month, 0.0)

    print(f"## تقسیم‌بندی سبدها نسبت به میانگین گرادیان همان ماه "
          f"(MA2 {args.ma2} · G {args.g2} · میان‌گیری {args.avg} · شیب {args.slope})\n")
    print("| ماه | میانگین avgG ماه | میانگین |avgG| ماه | سبد | برد٪ | خالص |")
    print("|---|---|---|---|---|---|")
    for month in months:
        pnls = [r["pnl"] for r in feats[month]]
        st = basket_gradient.bucket_stats(pnls)
        abs_mean = feats[month][0]["abs_mean"] if feats[month] else 0.0
        print(f"| {month} | {means[month]:+.6f} | {abs_mean:.6f} | {st['n']} | {st['win_rate']:.1f}% | {money(st['net'])} |")

    def table(cells, label_key) -> None:
        head = "| دسته | " + " | ".join(months) + " | کل | ماه‌های سودده |"
        print("\n" + head)
        print("|" + "---|" * (len(months) + 3))
        for key in cells:
            picked = {m: [r for r in feats[m] if label_key(r) == key] for m in months}
            allp = [r["pnl"] for m in months for r in picked[m]]
            st = basket_gradient.bucket_stats(allp)
            good = sum(1 for m in months if picked[m] and sum(r["pnl"] for r in picked[m]) > 0)
            with_data = sum(1 for m in months if picked[m])
            cells_txt = []
            for m in months:
                stats = basket_gradient.bucket_stats([r["pnl"] for r in picked[m]])
                cells_txt.append(cell_text(stats["n"], stats["win_rate"], stats["net"]))
            print(f"| {CELL_LABEL.get(key, label_text(key))} | " + " | ".join(cells_txt)
                  + f" | {cell_text(st['n'], st['win_rate'], st['net'])} | {good} از {with_data} |")

    def label_text(key):
        return key if isinstance(key, str) else " / ".join(key)

    print("\n### چهار خانه: علامت گرادیان × قدرت آن نسبت به میانگین همان ماه\n")
    table(CELLS4, lambda r: (r["sign"], r["abs_rel"]))

    triples = [(s, rel, sl) for s in ("pos", "neg") for rel in ("strong", "weak")
               for sl in ("up", "down")]
    print("\n### با جهت شیب هم (هشت خانه)\n")
    table(triples, lambda r: (r["sign"], r["abs_rel"], r["slope_sign"]))

    print("\n### سبدهای سودده و ضررده در هر خانه (کل ماه‌ها)\n")
    print("| دسته | برنده | بازنده | برد٪ | سود برنده‌ها | ضرر بازنده‌ها | خالص |")
    print("|---|---|---|---|---|---|---|")
    for key in CELLS4:
        picked = [r["pnl"] for m in months for r in feats[m]
                  if (r["sign"], r["abs_rel"]) == key]
        wins = [p for p in picked if p > 0]
        losses = [p for p in picked if p <= 0]
        st = basket_gradient.bucket_stats(picked)
        print(f"| {CELL_LABEL[key]} | {len(wins)} | {len(losses)} | {st['win_rate']:.1f}% | "
              f"{money(sum(wins))} | {money(-sum(losses))} | {money(st['net'])} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
