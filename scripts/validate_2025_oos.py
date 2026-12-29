"""Blind out-of-sample check on calendar 2025: the exact H2-2026 configurations, no parameter changes.

    .venv/bin/python scripts/validate_2025_oos.py

Configurations (identical to reports/diagnostics_v2.md and v3):
  ema_scalp  A defaults | D review filters | D + breakeven 1R
  rsi2       A defaults
  vwap_ema   A defaults | D review filters | D + breakeven 1R
  momentum   A defaults
Primary spread: measured25 (2025 session medians). Declared before the run, not chosen by result.
Secondary: flat 0.25 (review figure) and measured (2026 medians).
Decision rule (from the user): PASS needs PF > 1.10 over the year AND at least 7 of 12 months with positive net.
ARCHIVE needs PF < 1.00. Anything in between is not approved.
Outputs reports/validation_2025_OOS.md. Trade CSVs go to data/diag (gitignored).
"""

from __future__ import annotations

import csv
import pathlib
import sys
from collections import defaultdict
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from diagnose_2026h2 import stats  # noqa: E402
from diagnose_v2_2026h2 import FILTERS  # noqa: E402
from validate_engines import fmt_pf  # noqa: E402

from trade_mcp.engines import Options, backtest, load_m1_csv  # noqa: E402

CONFIGS = [
    ("ema_scalp", "M5", "A defaults", {}),
    ("ema_scalp", "M5", "D review filters", dict(FILTERS["ema_scalp"])),
    ("ema_scalp", "M5", "D + BE 1R", {**FILTERS["ema_scalp"], "breakeven_r": 1.0}),
    ("rsi2", "M15", "A defaults", {}),
    ("vwap_ema", "M5", "A defaults", {}),
    ("vwap_ema", "M5", "D review filters", dict(FILTERS["vwap_ema"])),
    ("vwap_ema", "M5", "D + BE 1R", {**FILTERS["vwap_ema"], "breakeven_r": 1.0}),
    ("momentum", "M5", "A defaults", {}),
]
SPREADS = [("measured25 (2025 medians, primary)", "measured25", 0.0),
           ("flat 0.25 (review figure)", "flat", 0.25),
           ("measured (2026 medians)", "measured", 0.0)]


def monthly(trades):
    m = defaultdict(float)
    for t in trades:
        m[datetime.fromtimestamp(t.entry_ts, tz=timezone.utc).strftime("%Y-%m")] += t.pnl
    return dict(sorted(m.items()))


def verdict(pf, pos_months):
    if pf > 1.10 and pos_months >= 7:
        return "PASS (eligible for demo)"
    if pf < 1.00:
        return "ARCHIVE"
    return "not approved"


def main() -> None:
    m1 = load_m1_csv(ROOT / "data" / "m1" / "XAUUSD_2025_M1_mid.csv")
    out_dir = ROOT / "data" / "diag"
    out_dir.mkdir(parents=True, exist_ok=True)
    L = [
        "# Blind out-of-sample test on calendar 2025 (UTC)",
        "",
        "Same configurations as the H2-2026 diagnostics; no parameter was changed after seeing 2025.",
        "Decision rule: PASS needs PF > 1.10 and at least 7 of 12 months positive. ARCHIVE needs PF < 1.00.",
        "",
    ]
    summary = []
    for sp_label, sp_model, flat in SPREADS:
        L += [f"## Spread: {sp_label}", "",
              "| engine | config | trades | win% | PF | net | max DD | expectancy | positive months | verdict |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---|"]
        for engine, tf, label, extra in CONFIGS:
            res = backtest(m1, engine, tf, sl_atr=1.5, rr=2.0, spread=flat,
                           opts=Options(spread_model=sp_model, **extra))
            tr = res.trades
            s = stats(tr)
            months = monthly(tr)
            pos = sum(1 for v in months.values() if v > 0)
            v = verdict(s["pf"], pos) if s["n"] else "no trades"
            L.append(f"| {engine} | {label} | {s['n']} | {s['win%']:.1f} | {fmt_pf(s['pf'])} | {s['net']:.2f} | "
                     f"{s['max_dd']:.2f} | {s['expect']:.3f} | {pos}/{len(months)} | {v} |")
            if sp_model == "measured25":
                summary.append((engine, label, s["pf"], s["net"], pos, v))
                with open(out_dir / f"oos2025_{engine}_{label.split()[0]}_{label.split()[-1]}.csv", "w",
                          newline="", encoding="utf-8") as fh:
                    w = csv.writer(fh)
                    w.writerow(["side", "entry_utc", "entry", "exit", "reason", "pnl", "sl0", "mfe", "atr"])
                    for t in tr:
                        w.writerow([t.side, datetime.fromtimestamp(t.entry_ts, tz=timezone.utc).isoformat(), t.entry,
                                    t.exit, t.reason, t.pnl, t.sl, t.mfe, t.atr])
        L.append("")

    L += ["## Monthly net, primary spread (measured25)", ""]
    for engine, tf, label, extra in CONFIGS:
        res = backtest(m1, engine, tf, sl_atr=1.5, rr=2.0, spread=0.0,
                       opts=Options(spread_model="measured25", **extra))
        months = monthly(res.trades)
        L.append(f"- **{engine} / {label}**: " + ", ".join(f"{k[5:]} {v:+.1f}" for k, v in months.items()))
    L.append("")

    L += ["## Summary (primary spread)", "", "| engine | config | PF | net | positive months | verdict |",
          "|---|---|---:|---:|---:|---|"]
    for engine, label, pf, net, pos, v in summary:
        L.append(f"| {engine} | {label} | {fmt_pf(pf)} | {net:.2f} | {pos}/12 | {v} |")
    L.append("")
    out = ROOT / "reports" / "validation_2025_OOS.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
