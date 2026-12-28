#!/usr/bin/env python3
"""Print the optimised counter-trend basket report in the terminal (no browser).

One command, no clicking: finds the 1-second tick files, builds the exact same
minute bars as the research lab, runs the section-29 engine with
``DEFAULT_SETTINGS`` and prints the summary + month-by-month table.

    .venv/bin/python scripts/countertrend_report.py
    .venv/bin/python scripts/countertrend_report.py --from 2026-06-01 --to 2026-12-20
    .venv/bin/python scripts/countertrend_report.py --repeat 100      # determinism check
    .venv/bin/python scripts/countertrend_report.py --dir /path/to/day/files
    .venv/bin/python scripts/countertrend_report.py --json /tmp/basket.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import countertrend_basket as basket  # noqa: E402
from trade_mcp.candle_replay import discover_local_tick_files  # noqa: E402

TICK_GLOBS = ("*.jsonl.gz", "*.jsonl", "*.ndjson", "*.ndjson.gz", "*.csv", "*.tsv")
CANDIDATE_DIRS = (
    ROOT / "data" / "xau_1s_2026-06_12" / "XAUUSD_duka",
    ROOT / "data" / "xau_1s_2026-06_12",
    ROOT / "data",
)


def _files_in(folder: Path) -> list[Path]:
    found: list[Path] = []
    for pattern in TICK_GLOBS:
        found.extend(folder.rglob(pattern))
    return sorted({item for item in found if item.is_file()})


def find_tick_files(explicit: Path | None) -> tuple[list[Path], str]:
    if explicit is not None:
        folder = explicit.expanduser().resolve()
        files = [folder] if folder.is_file() else _files_in(folder)
        return files, str(folder)
    for folder in CANDIDATE_DIRS:
        if folder.is_dir():
            files = _files_in(folder)
            if files:
                return files, str(folder)
    discovered = discover_local_tick_files(home=Path.home(), symbol=None)
    if discovered:
        return list(discovered), "auto-discovery"
    return [], "not found"


def _money(value: float) -> str:
    return f"{value:+,.0f}"


def print_table(rows: list[dict], total: dict) -> None:
    head = ("ماه", "سبد", "برد٪", "سود ناخالص", "ضرر ناخالص", "خالص", "PF",
            "حاشیه٪", "میانگین برد", "میانگین ضرر", "بدترین شناور", "میانگین شناور",
            "بدترین روز", "افت ماه")
    print(" | ".join(head))
    print("-" * 132)
    for row in rows:
        print(" | ".join((
            row["month"], str(row["baskets"]), f"{row['win_rate']:.1f}",
            _money(row["gross_win"]), f"-{row['gross_loss']:,.0f}", _money(row["net"]),
            f"{row['pf']:.2f}", f"{row['margin']:.1f}", _money(row["avg_win"]),
            f"{row['avg_loss']:,.0f}", f"{row['worst_mae']:,.0f}", f"{row['avg_mae']:,.0f}",
            _money(row["worst_day"]), f"{row['max_drawdown']:,.0f}",
        )))
    print("-" * 132)
    print(" | ".join((
        "کل", str(total["baskets"]), f"{total['win_rate']:.1f}",
        _money(total["gross_win"]), f"-{total['gross_loss']:,.0f}", _money(total["net"]),
        f"{total['pf']:.2f}", f"{total['net'] / total['gross_win'] * 100:.1f}"
        if total["gross_win"] else "0.0", _money(total["avg_win"]),
        f"{total['avg_loss']:,.0f}", f"{total['worst_mae']:,.0f}",
        f"{total['avg_mae']:,.0f}", "-", f"{total['max_drawdown']:,.0f}",
    )))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="dfrom", default=None, help="first UTC day, e.g. 2026-06-01")
    parser.add_argument("--to", dest="dto", default=None, help="last UTC day, e.g. 2026-12-20")
    parser.add_argument("--dir", dest="folder", type=Path, default=None,
                        help="folder with the 1s tick files (default: auto-find)")
    parser.add_argument("--repeat", type=int, default=1,
                        help="run the engine N times over the same bars (determinism check)")
    parser.add_argument("--json", dest="json_path", type=Path, default=None,
                        help="also write the full report as JSON")
    parser.add_argument("--quiet", action="store_true", help="only print the final table")
    args = parser.parse_args()

    files, where = find_tick_files(args.folder)
    if not files:
        print("فایل تیک پیدا نشد. با --dir مسیر پوشهٔ فایل‌های روزانه را بده;\n"
              "مثال: --dir data/xau_1s_2026-06_12/XAUUSD_duka", file=sys.stderr)
        return 2
    if not args.quiet:
        print(f"داده: {len(files):,} فایل از {where}")

    started = time.time()
    ts, bid, ask = basket.load_points(files, dfrom=args.dfrom, dto=args.dto)
    if ts.size == 0:
        print("هیچ تیکی در این بازه نبود.", file=sys.stderr)
        return 2
    dated = all(basket._DAY_IN_NAME.search(item.name) for item in files)
    bars = basket.minute_bars(ts, bid, ask,
                              dfrom=None if dated else args.dfrom,
                              dto=None if dated else args.dto)
    load_seconds = time.time() - started
    bars_with_data = basket.count_bars(bars)
    if not args.quiet:
        print(f"تیک: {len(ts):,} · کندل: {bars_with_data:,} از {len(bars['C']):,} دقیقهٔ پیوسته · "
              f"بازه: {bars['day'][0]}..{bars['day'][-1]} · خواندن+بارسازی {load_seconds:.0f} ثانیه")

    runs: list[dict] = []
    trades: list[dict] = []
    for index in range(max(1, args.repeat)):
        tick = time.time()
        trades = basket.simulate(bars, basket.DEFAULT_SETTINGS)
        run = basket.summary(trades)
        runs.append(run)
        if args.repeat > 1 and not args.quiet:
            print(f"اجرای {index + 1}/{args.repeat}: PF {run['pf']:.3f} · n {run['baskets']} · "
                  f"خالص {run['net']:+.2f} · {time.time() - tick:.2f}s")

    report_data = basket.report(trades, basket.DEFAULT_SETTINGS)
    total = report_data["summary"]
    if args.repeat > 1:
        nets = [run["net"] for run in runs]
        pfs = [run["pf"] for run in runs]
        identical = len({round(value, 2) for value in nets}) == 1
        print(f"\nتکرار {args.repeat} بار → خالص یکسان: {identical} · "
              f"PF min/median/max: {min(pfs):.3f}/{statistics.median(pfs):.3f}/{max(pfs):.3f} · "
              f"خالص {min(nets):+.2f}..{max(nets):+.2f}")

    print()
    print(f"خلاصه: PF {total['pf']:.3f} · {total['baskets']} سبد · خالص {total['net']:+.2f} · "
          f"برد {total['win_rate']:.1f}% · حداکثر افت {total['max_drawdown']:,.0f} · "
          f"بدترین شناور {total['worst_mae']:,.0f}")
    print()
    print_table(report_data["monthly"], total)
    print()
    reference = [row for row in report_data["reference"] if row["status"] != "extra"]
    if reference:
        matched = [row["month"] for row in reference if row["status"] == "match"]
        print(f"هم‌خوانی با سند: {len(matched)} از {len(reference)} ماه"
              + (f" ({', '.join(matched)})" if matched else ""))
        for row in reference:
            if row["status"] == "match":
                continue
            ref = row["reference"] or {}
            got = row["actual"] or {}
            if row["status"] == "missing":
                print(f"  {row['month']}: در اجرا نیست — سند: {ref['baskets']} سبد · {ref['net']:+.2f}")
            else:
                print(f"  {row['month']}: اپ {got['baskets']} سبد · {got['net']:+.2f} · PF {got['pf']:.2f}"
                      f" ≠ سند {ref['baskets']} سبد · {ref['net']:+.2f} · PF {ref['pf']:.2f}"
                      " → فید یا بازهٔ متفاوت")
    print()
    print(f"خروج: {report_data['exits']}")
    print(f"لگ: {report_data['legs']}")
    print("سفارش=۰ · ORDERS=0 · ستینگ: بخش ۲۹ (بدون هج)")

    if args.json_path is not None:
        payload = dict(report_data, ticks=int(len(ts)), bars=bars_with_data,
                       first_day=bars["day"][0], last_day=bars["day"][-1],
                       source_dir=where, source_files=len(files), trades=trades)
        args.json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"JSON: {args.json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
