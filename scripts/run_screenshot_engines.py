"""Diagnostic runs of the screenshot engines on a local M1 CSV: default plus one-change ablations. No tuning here.

    .venv/bin/python scripts/run_screenshot_engines.py datasets/3month.csv
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.engines import load_m1_csv  # noqa: E402
from trade_mcp.screenshot_engine import ScreenOpts, run_screen_engine  # noqa: E402

# (engine, label, overrides). Each row changes one thing relative to the default.
ROWS = [
    ("color_pullback", "default (next-open, colour-flip exit)", {}),
    ("color_pullback", "stop entry", {"entry_mode": "stop"}),
    ("color_pullback", "EMA20 close exit", {"exit_mode": "ema20"}),
    ("color_pullback", "stop + EMA20 exit (earlier default)", {"entry_mode": "stop", "exit_mode": "ema20"}),
    ("color_pullback", "no signal exit (stop/target only)", {"exit_mode": "none"}),
    ("color_pullback", "High 2 (2nd pullback)", {"high2": True}),
    ("vwap_cross", "default (VWAP 22:00 anchor, close-through exit)", {}),
    ("structure_bo", "default (next-open, colour-flip exit, all patterns)", {}),
    ("structure_bo", "stop entry", {"entry_mode": "stop"}),
    ("structure_bo", "EMA20 close exit", {"exit_mode": "ema20"}),
    ("structure_bo", "no signal exit (stop/target only)", {"exit_mode": "none"}),
    ("structure_bo", "no DB/DT", {"use_db": False}),
    ("structure_bo", "no wedge", {"use_wedge": False}),
    ("structure_bo", "no BCH filter", {"use_bch": False}),
    ("structure_bo", "no ioi", {"use_ioi": False}),
    ("structure_bo", "no measured-move target", {"use_mm": False}),
]
SPREADS = (("measured 2026", "measured", 0.0), ("flat 0.25", "flat", 0.25))


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "datasets" / "3month.csv"
    m1 = load_m1_csv(path)
    lines = [
        f"# Screenshot engines, {path.name} ({len(m1)} M1 bars)",
        "",
        "Diagnostic runs, not an out-of-sample validation. Each row changes one setting from the default.",
        "",
        "| engine | variant | spread | trades | win% | PF | net | max DD | exits |",
        "|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for eng, label, extra in ROWS:
        for sp_label, model, flat in SPREADS:
            res = run_screen_engine(m1, ScreenOpts(engine=eng, spread_model=model, flat_spread=flat, **extra))
            s = res.summary()
            reasons: dict[str, int] = {}
            for t in res.trades:
                reasons[t.reason] = reasons.get(t.reason, 0) + 1
            exits = ", ".join(f"{k} {v}" for k, v in sorted(reasons.items()))
            pf = s["profit_factor"]
            lines.append(
                f"| {eng} | {label} | {sp_label} | {s['trades']} | {s['win_rate']:.1f} | {pf:.2f} | "
                f"{s['net_points']:.2f} | {s['max_drawdown_points']:.2f} | {exits} |"
            )
    out = ROOT / "reports" / "screenshot_engine_diag.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
