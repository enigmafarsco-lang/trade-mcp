"""Diagnostics v2 on 2026-07-01 .. 2026-12-27 (UTC): exit management and entry filters, one variant at a time.

    .venv/bin/python scripts/diagnose_v2_2026h2.py

Variants (same data, measured spread, sl 1.5 ATR, rr 2 unless stated):
  A baseline          defaults (must reproduce reports/diagnostics_2026H2.md)
  B breakeven 1.0R    stop -> entry + spread once MFE >= 1R
  C trail 1 ATR       after MFE >= 1R, stop trails best price by 1 ATR (never loosens)
  D filters           review presets: ema_scalp gap 0.35 ATR + body >= 1.5 spread;
                      vwap_ema anchor 22:00 UTC, session 07-17 UTC, no entries 21:00-22:30
  E filters + BE      D plus breakeven 1R
  F stop entry        entry on a stop order beyond the signal bar's high/low (no fill otherwise)
Gradient M1 is excluded (review: not run as a standalone engine).

Stability is a fixed-config check (no in-sample selection): OOS-style PF per ~30-day block of H2.
Outputs reports/diagnostics_v2.md and data/diag/v2_<variant>_<engine>.csv (gitignored).
"""

from __future__ import annotations

import csv
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from diagnose_2026h2 import H2_END, H2_START, loss_class, session, stats, utc  # noqa: E402
from validate_engines import fmt_pf  # noqa: E402

from trade_mcp.engines import Options, backtest, load_m1_csv  # noqa: E402

ENGINES = {"ema_scalp": "M5", "rsi2": "M15", "vwap_ema": "M5", "momentum": "M5"}

FILTERS = {
    "ema_scalp": {"min_ema_gap_atr": 0.35, "min_body_spread": 1.5},
    "vwap_ema": {"vwap_anchor_hour": 22, "session_utc": (7, 17), "block_rollover": True},
    "rsi2": {},
    "momentum": {},
}
VARIANTS = {
    "A baseline": lambda e: {},
    "B breakeven 1R": lambda e: {"breakeven_r": 1.0},
    "C trail 1 ATR": lambda e: {"trail_atr": 1.0, "trail_start_r": 1.0},
    "D filters": lambda e: dict(FILTERS[e]),
    "E filters + BE": lambda e: {**FILTERS[e], "breakeven_r": 1.0},
    "F stop entry": lambda e: {"entry": "stop"},
}


def run(m1, engine, variant_opts):
    tf = ENGINES[engine]
    extra = {}
    sess = variant_opts.get("session_utc")
    res = backtest(m1, engine, tf, sl_atr=1.5, rr=2.0, spread=0.25,
                   opts=Options(spread_model="measured", **variant_opts))
    return [t for t in res.trades if H2_START <= t.entry_ts < H2_END], extra, sess


def block_pfs(trades):
    blocks = []
    width = 30 * 86400
    for k in range(6):
        lo = H2_START + k * width
        hi = H2_START + (k + 1) * width if k < 5 else H2_END
        pnls = [t.pnl for t in trades if lo <= t.entry_ts < hi]
        gw = sum(p for p in pnls if p > 0)
        gl = -sum(p for p in pnls if p <= 0)
        blocks.append((len(pnls), gw / gl if gl else float("inf")))
    return blocks


CLAIMS = """## Review claims checked against this data

| claim (review) | result here | verdict |
|---|---|---|
| Breakeven at +1R turns EV from -10R to +12.5R (PF 1.18) on a 100-trade example | ema_scalp PF 0.99 -> 0.96; rsi2 0.85 -> 0.85; momentum 0.94 -> 0.96; vwap_ema 0.95 -> 1.00. Reversal-after-+1R losses fall from 307 to 8, but trade count rises about 30% (ema 1815 -> 2370) because trades close earlier and free later signals. The review's math keeps the trade population fixed; the engine does not. | Not reproduced |
| Stop entry (buy above signal high) removes the 50% "wrong from entry" losses | ema_scalp 583 -> 558 (-4%); momentum 688 -> 642; vwap_ema 233 -> 202. Only rsi2 drops a lot (134 -> 70), and it has only 208 trades. | Not reproduced |
| Entry filters remove noise losses | ema_scalp filters D: wrong-from-entry losses 583 -> 372, but PF 0.99 -> 0.94 and win rate 35.9% -> 34.4%: they remove winners too. vwap_ema filters D are negative (PF 0.93). | Partly: fewer losses, no better edge |
| vwap_ema with anchor 22:00, session 07-17, rollover block and breakeven (E) is profitable | PF 1.07, net +78 on 259 trades. Blocks of about 40 trades: 2/6 above 1.15. The variant was picked after seeing H2, so this is in-sample. | Not evidence yet |
| Rollover spread is about 3x normal | Measured medians: rollover 0.74 vs London 0.57 (1.3x); p90 1.25 vs 0.80 (1.6x). | Overstated |
| Rollover entries (20:59 signal, 21:00 fill) | Fixed this run (entry bar also checked). Baseline changed by 3 trades on ema_scalp. | Fixed |
| Gradient M1 has spread above 30% of ATR | Mean spread/ATR 0.33 confirmed (spread_cost / ATR). Gradient excluded from v2. | Confirmed; engine dropped from v2 |

**Selection caveat**: the v2 variants were chosen after reading the H2 diagnostics, so H2 is no longer an out-of-sample period for these choices. Any improvement here must be confirmed on new data (for example the 2025 companion dataset) before it counts.
"""


def main() -> None:
    m1 = load_m1_csv(ROOT / "data" / "m1" / "XAUUSD_2026_M1_mid.csv")
    out_dir = ROOT / "data" / "diag"
    out_dir.mkdir(parents=True, exist_ok=True)
    L = [
        "# Diagnostics v2: exit management and entry filters, 2026-07-01 .. 2026-12-27 (UTC)",
        "",
        "Same data and spread as reports/diagnostics_2026H2.md (measured session medians). One change at a time, "
        "except D/E which apply the review's presets. sl 1.5 ATR, rr 2. Gradient M1 excluded.",
        "",
        "Win% counts only pnl > 0, so a breakeven exit at 0 looks like a loss there. Judge breakeven by PF and expectancy.",
        "",
        "Loss columns: stops that never reached +0.5R (`wrong from entry`), stops that reached +1R before reversing "
        "(`reversal after +1R`), and managed stops (breakeven/trailing exits, which should be about 0 pnl).",
        "",
    ]
    summary = []
    for engine in ENGINES:
        L += [f"## {engine} ({ENGINES[engine]})", "",
              "| variant | trades | win% | PF | net | max DD | expectancy | wrong from entry (n / loss) | reversal after +1R (n / loss) | managed stops (n / pnl) | target | block PF (6x30d) |",
              "|---|---:|---:|---:|---:|---:|---:|---|---|---|---:|---|"]
        base_pf = None
        for vname, vfn in VARIANTS.items():
            opts = vfn(engine)
            trades, _, _ = run(m1, engine, opts)
            with open(out_dir / f"v2_{vname.split()[0]}_{engine}.csv", "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["side", "entry_utc", "entry", "exit_utc", "exit", "reason", "pnl", "sl0", "mfe", "atr", "session"])
                for t in trades:
                    w.writerow([t.side, utc(t.entry_ts).isoformat(), t.entry, utc(t.exit_ts).isoformat(), t.exit,
                                t.reason, t.pnl, t.sl, t.mfe, t.atr, session(t.entry_ts)])
            s = stats(trades)
            wrong = [t for t in trades if t.pnl <= 0 and loss_class(t).startswith("stop: wrong")]
            rev = [t for t in trades if t.pnl <= 0 and loss_class(t).startswith("stop after")]
            managed = [t for t in trades if t.reason == "stop_managed"]
            target = sum(1 for t in trades if t.reason == "target")
            blocks = block_pfs(trades)
            good = sum(1 for n, pf in blocks if n >= 20 and pf > 1.15)
            base_pf = s["pf"] if vname.startswith("A") else base_pf
            L.append(
                f"| {vname} | {s['n']} | {s['win%']:.1f} | {fmt_pf(s['pf'])} | {s['net']:.2f} | {s['max_dd']:.2f} | "
                f"{s['expect']:.3f} | {len(wrong)} / {sum(t.pnl for t in wrong):.1f} | "
                f"{len(rev)} / {sum(t.pnl for t in rev):.1f} | {len(managed)} / {sum(t.pnl for t in managed):.2f} | "
                f"{target} | {good}/6 >1.15 ({', '.join(fmt_pf(pf) for _, pf in blocks)}) |"
            )
            summary.append((engine, vname, s["n"], s["pf"], s["net"], len(wrong), sum(t.pnl for t in wrong)))
        L.append("")

    L += ["## Summary: PF and net per variant (H2)", "",
          "| engine | variant | trades | PF | net | wrong-from-entry n | wrong-from-entry loss |",
          "|---|---|---:|---:|---:|---:|---:|"]
    for e, v, n, pf, net, wn, wl in summary:
        L.append(f"| {e} | {v} | {n} | {fmt_pf(pf)} | {net:.2f} | {wn} | {wl:.1f} |")
    L.append("")
    L.append(CLAIMS)
    out = ROOT / "reports" / "diagnostics_v2.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
