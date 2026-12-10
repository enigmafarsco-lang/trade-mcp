#!/usr/bin/env python3
"""Risk-normalised wave statistics — the honest way to compare A/B arms.

Net dollars are contaminated by position size: the engine sizes every trade for a
constant dollar risk, so a wider stop means a smaller lot and smaller dollars
without any change in edge.  This script divides each trade's P&L by the risk it
actually carried (stop distance x volume x usd/price) and reports R.

    python scripts/wave_stats.py --arm f0=out/micron_sweep_0.json \
                                 --arm f6=out/micron_sweep_6.json

Per symbol, per arm:
  n                trades
  ریسک میانه $    median risk per trade, from stop_initial (the entry stop) and volume
  SL در ATR        median stop distance expressed in ATR at entry
  میانگین R        mean P&L divided by the risk it carried
  جمع R            sum of R (the whole arm in risk units)
  برد% (R>0)       share of trades that made money
"""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any


def _median(values: list[float]) -> float:
    return statistics.median(values) if values else 0.0


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(p / 100.0 * (len(ordered) - 1)))))
    return ordered[index]



def _engine_rows(
    measured: dict[str, list[float]],
    totals: dict[str, int],
    skipped: dict[str, int],
) -> dict[str, dict[str, Any]]:
    """Per-engine R summary, including engines whose waves carry no stop (n=0)."""
    rows = {
        name: {
            "n": len(measured.get(name, [])),
            "r_sum": round(sum(measured.get(name, [])), 2),
            "total": total,
            "no_risk": skipped.get(name, 0),
        }
        for name, total in totals.items()
    }
    return dict(sorted(rows.items(), key=lambda kv: (-kv[1]["n"], kv[0])))


def _arm(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("symbols") if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = list(items.values())
    out: dict[str, dict[str, Any]] = {}
    for item in items or []:
        if not isinstance(item, dict) or not item.get("symbol"):
            continue
        usd = float(item.get("usd_per_price_unit") or 1.0)
        risks: list[float] = []
        sl_atr: list[float] = []
        sl_atr_initial: list[float] = []
        sl_atr_final: list[float] = []
        skipped = 0
        rs: list[float] = []
        holds: list[float] = []
        by_engine: dict[str, list[float]] = {}
        engine_total: dict[str, int] = {}
        engine_skipped: dict[str, int] = {}
        volumes: list[float] = []
        for wave in item.get("waves") or []:
            engine = str(wave.get("engine_label") or wave.get("engine") or "?")
            engine_total[engine] = engine_total.get(engine, 0) + 1
            entry = float(wave.get("avg_entry") or 0.0)
            # stop_at_entry is the stop AT CLOSE TIME (trail/BE already moved it).
            # Only stop_initial is the protective distance the trade actually carried.
            stop = float(wave.get("stop_initial") or wave.get("stop_at_entry") or 0.0)
            atr = float(wave.get("atr_at_entry") or 0.0)
            volume = float(wave.get("total_volume") or 0.0)
            pnl = float(wave.get("net_pnl_usd") or 0.0)
            if not entry or not stop or not volume:
                skipped += 1
                engine_skipped[engine] = engine_skipped.get(engine, 0) + 1
                continue
            distance = abs(entry - stop)
            risk = distance * volume * usd
            if risk <= 0:
                continue
            risks.append(risk)
            rs.append(pnl / risk)
            by_engine.setdefault(engine, []).append(pnl / risk)
            volumes.append(volume)
            if atr > 0:
                sl_atr.append(distance / atr)
                for key, bucket in (
                    ("stop_at_entry", sl_atr_initial),
                    ("stop_final", sl_atr_final),
                ):
                    other = float(wave.get(key) or 0.0)
                    if other:
                        bucket.append(abs(entry - other) / atr)
            hold = wave.get("hold_seconds")
            if hold:
                holds.append(float(hold))
        out[str(item["symbol"])] = {
            "n": len(rs),
            "risk_median_usd": round(_median(risks), 2),
            "risk_mean_usd": round(sum(risks) / len(risks), 2) if risks else 0.0,
            "risk_p10_usd": round(_pct(risks, 10), 2),
            "risk_p90_usd": round(_pct(risks, 90), 2),
            "risk_max_usd": round(max(risks), 2) if risks else 0.0,
            "risk_over_1_5x": sum(1 for r in risks if r > 1.5 * _median(risks)) if risks else 0,
            "sl_atr_median": round(_median(sl_atr), 2),
            "sl_atr_initial": round(_median(sl_atr_initial), 2),
            "sl_atr_final": round(_median(sl_atr_final), 2),
            "waves_total": len(item.get("waves") or []),
            "skipped": skipped,
            "r_mean": round(sum(rs) / len(rs), 3) if rs else 0.0,
            "r_sum": round(sum(rs), 2) if rs else 0.0,
            "win_pct": round(100.0 * sum(1 for r in rs if r > 0) / len(rs), 1) if rs else 0.0,
            "volume_median": round(_median(volumes), 3),
            "hold_median_min": round(_median(holds) / 60.0, 1) if holds else 0.0,
            "by_engine": _engine_rows(by_engine, engine_total, engine_skipped),
        }
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arm", action="append", required=True, metavar="LABEL=JSON")
    parser.add_argument("--by-engine", action="store_true",
                        help="also break each symbol down by the engine label that traded it")
    args = parser.parse_args(argv)

    arms: list[tuple[str, dict[str, dict[str, Any]]]] = []
    for item in args.arm:
        label, _, path = item.partition("=")
        if not path:
            parser.error(f"--arm needs LABEL=JSON, got {item!r}")
        arms.append((label, _arm(Path(path).expanduser())))

    symbols: list[str] = []
    for _label, table in arms:
        for symbol in table:
            if symbol not in symbols:
                symbols.append(symbol)

    for symbol in symbols:
        print(f"\n## {symbol}\n")
        print("| معیار | " + " | ".join(label for label, _ in arms) + " |")
        print("|---|" + "---|" * len(arms))

        def row(name: str, key: str, fmt: str) -> None:
            cells = []
            for _label, table in arms:
                item = table.get(symbol)
                cells.append("—" if not item else fmt.format(item[key]))
            print(f"| {name} | " + " | ".join(cells) + " |")

        row("معامله", "n", "{}")
        row("ریسک میانه $", "risk_median_usd", "{:.2f}")
        row("ریسک میانگین $", "risk_mean_usd", "{:.2f}")
        row("ریسک صدک ۱۰ $", "risk_p10_usd", "{:.2f}")
        row("ریسک صدک ۹۰ $", "risk_p90_usd", "{:.2f}")
        row("بیشترین ریسک $", "risk_max_usd", "{:.2f}")
        row("تعداد ریسک > ۱٫۵× میانه", "risk_over_1_5x", "{}")
        row("SL ورود در ATR", "sl_atr_median", "{:.2f}")
        row("SL لحظهٔ بستن در ATR", "sl_atr_initial", "{:.2f}")
        row("SL نهایی (تریلی) در ATR", "sl_atr_final", "{:.2f}")
        row("میانگین R", "r_mean", "{:+.3f}")
        row("جمع R", "r_sum", "{:+.2f}")
        row("برد% (R>0)", "win_pct", "{}%")
        row("حجم میانه (لات)", "volume_median", "{}")
        row("میانهٔ نگه‌داری (دقیقه)", "hold_median_min", "{}")
        covered = []
        for _label, table in arms:
            item = table.get(symbol)
            covered.append("—" if not item else f"{item['n']}/{item['waves_total']}")
        print("| پوشش (قابل‌محاسبه/کل) | " + " | ".join(covered) + " |")

        # Guard against unit bugs: a risk that is orders of magnitude above the median
        # means the wave mixed normalized and native prices (or lots), so R is garbage.
        for label, table in arms:
            item = table.get(symbol)
            if not item or not item["risk_median_usd"]:
                continue
            ratio = item["risk_max_usd"] / item["risk_median_usd"]
            if ratio > 10.0:
                print(f"> هشدار [{label}]: بیشترین ریسک {ratio:.0f}× میانه است — واحد نرمال/نیتیو قاطی شده.")

        if args.by_engine:
            for label, table in arms:
                item = table.get(symbol) or {}
                engines = item.get("by_engine") or {}
                if not engines:
                    continue
                parts = []
                for name, info in engines.items():
                    extra = ""
                    if info.get("no_risk"):
                        extra = f"، {info['no_risk']} بدون ریسک"
                    parts.append(f"`{name}` {info['n']} معامله، جمع R {info['r_sum']:+.2f}{extra}")
                print(f"\n**موتور — {label}:** " + " · ".join(parts))
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
