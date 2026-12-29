"""Run the screenshot engines on a local M1 CSV. Smoke/diagnostic only; no tuning here.

    .venv/bin/python scripts/run_screenshot_engines.py datasets/3month.csv
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.engines import load_m1_csv  # noqa: E402
from trade_mcp.screenshot_engine import ENGINES, ScreenOpts, run_screen_engine  # noqa: E402


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "datasets" / "3month.csv"
    m1 = load_m1_csv(path)
    lines = [f"# Screenshot engines, default options, {path.name} ({len(m1)} M1 bars)", "",
             "Smoke/diagnostic run. Not an out-of-sample validation. Defaults are not tuned.", "",
             "| engine | spread | trades | win% | PF | net | max DD | exits |", "|---|---|---:|---:|---:|---:|---:|---|"]
    for eng in ENGINES:
        for label, model, flat in (("measured (2026)", "measured", 0.0), ("flat 0.25", "flat", 0.25)):
            res = run_screen_engine(m1, ScreenOpts(engine=eng, spread_model=model, flat_spread=flat))
            s = res.summary()
            reasons = {}
            for t in res.trades:
                reasons[t.reason] = reasons.get(t.reason, 0) + 1
            exits = ", ".join(f"{k} {v}" for k, v in sorted(reasons.items()))
            pf = s["profit_factor"]
            lines.append(f"| {eng} | {label} | {s['trades']} | {s['win_rate']:.1f} | {pf:.2f} | {s['net_points']:.2f} | "
                         f"{s['max_drawdown_points']:.2f} | {exits} |")
    out = ROOT / "reports" / "screenshot_engines_smoke.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
