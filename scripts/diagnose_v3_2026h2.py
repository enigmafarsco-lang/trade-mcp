"""Diagnostics v3 on 2026-07-01 .. 2026-12-27 (UTC): isolate the EXIT effect and test a re-entry cooldown.

    .venv/bin/python scripts/diagnose_v3_2026h2.py

1. Fixed-population test: take the full-year entries of a base variant (A = defaults, D = review filters),
   then re-run ONLY the exits (breakeven 1R, trailing 1 ATR after 1R) with those same signal bars fed in
   through sig_override. Every base signal sits after the previous base trade's exit, and managed exits are
   earlier, so no signal is skipped. The script asserts the entry count is unchanged.
2. Cooldown test (population changes by design): breakeven 1R with a 6-bar same-direction cooldown after a
   breakeven exit, compared with breakeven without cooldown.
Outputs reports/diagnostics_v3.md. Same caveat as v2: variants were chosen after H2 was seen.

Note on win%: a breakeven exit at exactly 0 pnl counts as a non-win in `win%` (pnl > 0 only). That lowers win% without any loss, so judge breakeven by PF and expectancy, not by win%.

"""

from __future__ import annotations

import bisect
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from diagnose_2026h2 import H2_END, H2_START, stats  # noqa: E402
from diagnose_v2_2026h2 import ENGINES, FILTERS  # noqa: E402
from validate_engines import fmt_pf  # noqa: E402

from trade_mcp.engines import Options, backtest, load_m1_csv, resample  # noqa: E402


def base_opts(engine: str, filters: bool) -> dict:
    return dict(FILTERS[engine]) if filters else {}


def fixed_population(m1, engine, tf, base_trades, extra_opts, filters_opts):
    tf_bars = resample(m1, tf)
    ts = [b.ts for b in tf_bars]
    sig = [0] * len(tf_bars)
    for t in base_trades:
        i = bisect.bisect_left(ts, t.sig_ts)
        assert i < len(ts) and ts[i] == t.sig_ts, "signal bar not found"
        sig[i] = 1 if t.side == "long" else -1
    return backtest(m1, engine, tf, sl_atr=1.5, rr=2.0, spread=0.25, sig_override=sig,
                    opts=Options(spread_model="measured", **{**filters_opts, **extra_opts}))


def h2(trades):
    return [t for t in trades if H2_START <= t.entry_ts < H2_END]


def main() -> None:
    m1 = load_m1_csv(ROOT / "data" / "m1" / "XAUUSD_2026_M1_mid.csv")
    L = [
        "# Diagnostics v3: exit effect at fixed population, and re-entry cooldown (2026-07-01 .. 2026-12-27 UTC)",
        "",
        "Measured spread. sl 1.5 ATR, rr 2. Same caveat as v2: variants were chosen after H2 was seen.",
        "Win% counts only pnl > 0, so a breakeven exit at 0 looks like a loss there. Judge breakeven by PF and expectancy.",
        "",
        "## 1. Fixed-population exit test",
        "",
        "Same entries for base and exit variant (asserted). Only the exit differs, so PF/net change is due to the exit alone.",
        "",
        "| engine | base | exit | entries (same?) | trades | win% | PF | net | max DD | expectancy |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    exits = {
        "none": {},
        "BE 1R": {"breakeven_r": 1.0},
        "trail 1 ATR after 1R": {"trail_atr": 1.0, "trail_start_r": 1.0},
    }
    for engine, tf in ENGINES.items():
        for filters, bname in ((False, "A defaults"), (True, "D filters")):
            fo = base_opts(engine, filters)
            base_full = backtest(m1, engine, tf, sl_atr=1.5, rr=2.0, spread=0.25,
                                 opts=Options(spread_model="measured", **fo)).trades
            for ename, eo in exits.items():
                if ename == "none":
                    trades = base_full
                    same = "base"
                else:
                    res = fixed_population(m1, engine, tf, base_full, eo, fo)
                    same = "yes" if len(res.trades) == len(base_full) else f"NO ({len(res.trades)} vs {len(base_full)})"
                    trades = res.trades
                    assert len(res.trades) == len(base_full), f"{engine} {bname} {ename}: population changed"
                st = stats(h2(trades))
                L.append(f"| {engine} | {bname} | {ename} | {same} | {st['n']} | {st['win%']:.1f} | "
                         f"{fmt_pf(st['pf'])} | {st['net']:.2f} | {st['max_dd']:.2f} | {st['expect']:.3f} |")
    L.append("")
    L += [
        "## 2. Cooldown after breakeven (population changes by design)",
        "",
        "| engine | variant | trades | win% | PF | net | max DD | expectancy |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for engine in ("ema_scalp", "vwap_ema"):
        tf = ENGINES[engine]
        fo = FILTERS[engine]
        for label, extra in (
            ("E: filters + BE", {"breakeven_r": 1.0}),
            ("E + cooldown 6 bars", {"breakeven_r": 1.0, "be_cooldown_bars": 6}),
            ("E + cooldown 12 bars", {"breakeven_r": 1.0, "be_cooldown_bars": 12}),
        ):
            res = backtest(m1, engine, tf, sl_atr=1.5, rr=2.0, spread=0.25,
                           opts=Options(spread_model="measured", **{**fo, **extra}))
            s = stats(h2(res.trades))
            L.append(f"| {engine} | {label} | {s['n']} | {s['win%']:.1f} | {fmt_pf(s['pf'])} | {s['net']:.2f} | "
                     f"{s['max_dd']:.2f} | {s['expect']:.3f} |")
    L.append("")
    out = ROOT / "reports" / "diagnostics_v3.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
