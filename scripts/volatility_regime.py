#!/usr/bin/env python3
"""Per symbol, per month: realised volatility, spread and PnL side by side.

Purpose: test the "fixed stop-loss vs changing noise" hypothesis with numbers.

A hard-coded stop (in points) means the stop is *not* a fixed distance in
volatility units: in a month where the M1 range doubles, the same stop sits at
half the ATR distance, so the same noise knocks it out.  If that is what hurts,
the monthly PnL should fall as ATR rises.

Reads the tick files (``data_ticks/``) and the monthly PnL from
``out/ticks_6m.json``; writes ``out/VOL-REGIME-FA.md``.

    PYTHONPATH=src python3 scripts/volatility_regime.py \
        --data-dir data_ticks --json out/ticks_6m.json --md out/VOL-REGIME-FA.md
"""
from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

LONDON = ZoneInfo("Europe/London")


def _last_sunday(year: int, month: int) -> date:
    day = date(year, month, 31)
    while day.month != month or day.weekday() != 6:
        day -= timedelta(days=1)
    return day


def _eu_dst(day: date) -> bool:
    return _last_sunday(day.year, 3) <= day < _last_sunday(day.year, 10)


def _safe(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _broker(ts: float, mode: str) -> datetime:
    day = datetime.fromtimestamp(ts, tz=timezone.utc).date()
    offset = 2 if (mode != "eet_dst" or not _eu_dst(day)) else 3
    return datetime.fromtimestamp(ts + offset * 3600, tz=timezone.utc)


def _iter_ticks(path: Path) -> Iterator[tuple[float, float, float]]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:  # type: ignore[operator]
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                ts = float(row.get("ts") or (float(row.get("time_msc") or 0.0) / 1000.0))
                bid = float(row["bid"])
                ask = float(row["ask"])
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if ts <= 0 or bid <= 0 or ask <= 0 or ask < bid:
                continue
            yield ts, bid, ask


def scan(data_dir: Path, symbol: str, mode: str) -> dict[str, Any]:
    folder = data_dir / _safe(symbol)
    files = sorted(set(folder.glob("*.jsonl.gz")) | set(folder.glob("*.jsonl"))) if folder.is_dir() else []
    spans: dict[str, list[float]] = defaultdict(list)      # month -> minute ranges
    spreads: dict[str, list[float]] = defaultdict(list)    # month -> spread per tick
    ticks: dict[str, int] = defaultdict(int)
    days: dict[str, set[str]] = defaultdict(set)

    for path in files:
        cur_min: int | None = None
        hi = lo = 0.0
        month_of_minute: str | None = None
        step_spreads: list[float] = []

        def close_minute() -> None:
            nonlocal hi, lo, month_of_minute, step_spreads
            if month_of_minute and hi > 0 and lo > 0 and hi >= lo:
                spans[month_of_minute].append(hi - lo)
                if step_spreads:
                    spreads[month_of_minute].append(statistics.median(step_spreads))
            step_spreads = []

        for ts, bid, ask in _iter_ticks(path):
            mid = 0.5 * (bid + ask)
            minute = int(ts // 60) * 60
            month = _broker(minute, mode).strftime("%Y-%m")
            days[month].add(_broker(ts, mode).strftime("%Y-%m-%d"))
            ticks[month] += 1
            if cur_min is None:
                cur_min, hi, lo, month_of_minute = minute, mid, mid, month
            elif minute != cur_min:
                close_minute()
                cur_min, hi, lo, month_of_minute = minute, mid, mid, month
            else:
                hi = max(hi, mid)
                lo = min(lo, mid)
            step_spreads.append(ask - bid)
        close_minute()

    rows = []
    for month in sorted(spans):
        if not spans[month]:
            continue
        atr = statistics.median(spans[month])
        p90 = sorted(spans[month])[int(0.9 * (len(spans[month]) - 1))]
        spread = statistics.median(spreads[month]) if spreads[month] else 0.0
        rows.append({
            "month": month,
            "days": len(days[month]),
            "ticks": ticks[month],
            "m1_atr_median": round(atr, 4),
            "m1_range_p90": round(p90, 4),
            "spread_median": round(spread, 4),
            "spread_over_atr_pct": round(100 * spread / atr, 1) if atr else 0.0,
        })
    return {"symbol": symbol, "months": rows}


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    if sx == 0 or sy == 0:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return cov / (sx * sy)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", default="data_ticks")
    parser.add_argument("--json", default="out/ticks_6m.json")
    parser.add_argument("--symbols", nargs="+", default=["NAS100_i", "MICRON TECH CFD_i", "CRUDEF7_i"])
    parser.add_argument("--md", default="out/VOL-REGIME-FA.md")
    args = parser.parse_args(argv)

    pnl: dict[str, dict[str, dict[str, float]]] = {}
    shift = "eet_dst"
    json_path = Path(args.json).expanduser()
    if json_path.exists():
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        shift = str(payload.get("shift_mode") or "eet_dst")
        for sym in payload.get("symbols") or []:
            if not sym.get("ok"):
                continue
            pnl[sym["symbol"]] = {
                str(m["month"]): {"net": float(m["net"]), "n": int(m["n"]), "win": float(m["win"])}
                for m in sym.get("months") or []
            }

    results = []
    for symbol in args.symbols:
        print(f"[SCAN] {symbol} ...", file=sys.stderr, flush=True)
        results.append(scan(Path(args.data_dir).expanduser(), symbol, shift))

    lines = [
        "# نوسان و اسپرد در برابر سود — ماه‌به‌ماه",
        "",
        "ATR از خود تیک‌ها ساخته شده (میانهٔ دامنهٔ هر دقیقه، به واحد قیمت). اگر حد ضرر "
        "ثابت باشد، `ATR` بالا یعنی حد ضرر نسبت به نویز تنگ‌تر است. ستون `PnL` از همان "
        "اجرای تیک می‌آید.",
        "",
    ]
    for result in results:
        symbol = result["symbol"]
        atrs = [m["m1_atr_median"] for m in result["months"]]
        base = statistics.median(atrs) if atrs else 0.0
        rows = []
        xs, ys = [], []
        for month in result["months"]:
            trade = (pnl.get(symbol) or {}).get(month["month"])
            ratio = month["m1_atr_median"] / base if base else 0.0
            rows.append([
                month["month"], month["days"], f"{month['ticks']:,}",
                f"{month['m1_atr_median']:.2f}", f"{month['m1_range_p90']:.2f}",
                f"{ratio:.2f}×", f"{month['spread_median']:.2f}",
                f"{month['spread_over_atr_pct']:.1f}%",
                (f"{trade['net']:+,.2f}" if trade else "—"),
                (f"{trade['n']}" if trade else "—"),
            ])
            if trade:
                xs.append(ratio)
                ys.append(trade["net"])
        corr = _pearson(xs, ys)
        lines += [f"## {symbol}", ""]
        if atrs:
            lines += [f"میانهٔ ATR شش‌ماهه: **{base:.2f}** | دامنهٔ تغییر ماه‌به‌ماه: "
                      f"{min(atrs):.2f} تا {max(atrs):.2f} "
                      f"({(max(atrs) / min(atrs) - 1) * 100:.0f}٪ اختلاف)", ""]
        lines += ["| ماه | روز | تیک | ATR (نقطه) | دامنهٔ p90 | ATR نسبی | اسپرد | اسپرد/ATR | خالص $ | معامله |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
        lines += [""]
        if corr is not None:
            lines += [f"همبستگی (ATR نسبی × خالص ماهانه): **{corr:+.2f}** "
                      f"({len(xs)} ماه)", ""]
        if len(atrs) > 1:
            lines += [f"حد ضرر ثابت یعنی فاصلهٔ حد ضرر در واحد ATR بین "
                      f"{min(atrs)/max(atrs):.2f}× و ۱٫۰۰× تغییر می‌کند — همان ضرر، "
                      f"در ماه پرنوسان با نویز کمتری لمس می‌شود.", ""]

    text = "\n".join(lines)
    print(text)
    path = Path(args.md).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(f"[INFO] {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
