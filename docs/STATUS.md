# Engine status (branch arena/29e34e8b-trade-mcp)

Gate used by all reviews: out-of-sample profit factor > 1.15 in most walk-forward windows,
under realistic spread and session assumptions, on at least two data feeds.

| engine | status | evidence |
|---|---|---|
| ema_scalp (M5) | **Not approved** | OOS PF < 1.15 on both feeds (validation_v3.md) |
| rsi2 (M15) | **Not approved** | flipped-sign PF 1.16 (no directional edge, validation.md); exits do not help |
| vwap_ema (M5) | **Not approved** | realistic variants PF 0.92 to 1.10; unseen segment PF 0.80 to 1.10 (validation_v2.md) |
| momentum (M5) | **Not approved** | OOS PF < 1.15 with and without gradient filter (validation_v3.md) |
| asian_sweep (M15) | **Not approved** | 10 to 15 OOS trades; full-sample PF 0.57 to 1.02 depending on stop (too few trades to judge) |
| smoothed gradient filter | **Not approved** | small in-sample PF gain on momentum (1.01 to 1.09); no OOS gain above gate |
| gradient_engine (M1, standalone, level cross) | **Not approved** | OOS PF 0.87 to 1.14 per window, 0/4 windows > 1.15 (validation_v4.md) |
| tick mid-gradient (standalone, real bid/ask) | **Not approved** | OOS net -249, PF 0.77, beats 58% of random runs vs 95% gate (tick_gradient_test.md) |

Nothing here should be merged to `main` or used live. Demo use also needs approval.
These are "did not meet the gate" results, not proof that no edge exists on any data.
The review's word "falsified" is stronger than the evidence; vwap_ema still has a
positive result on feed B under the plain assumptions (PF 1.14).

Data limits: about 3.5 to 4 months, two feeds that differ from each other, and a spread
matrix that is an assumption. No 12-month or tick-level data is available in this sandbox.

Measured on tick data (Nov 1 to Dec 20 2026, UTC): median bid-ask spread about 0.5 price
units, not 0.25. Gradient-engine tests use 0.50.

## 12-month data (2026, Dukascopy XAUUSD ticks)

Source: repo `Touhid-HZ/xauusd-tick-data-2026` (52 weekly CSV.gz, 752 MB), fetched through the GitHub
blobs API, the same way the `cc3aafdc` branch fetched its files. Coverage 2026-01-01 to 2026-12-27 UTC.
Built by `scripts/build_tick_dataset.py` into `data/` (gitignored): 97,015,475 ticks (equal to the
source's own count), 348,978 M1 mid bars, 12 monthly tick CSVs.

Measured spread (median ask-bid, `scripts/spread_stats.py`, `reports/spread_stats_2026.md`):
London 0.57, NY/overlap 0.61, Asia 0.71, rollover 0.74. The review's matrix (London/NY 0.20-0.30,
Asia 0.45-0.60) is below these medians. Dukascopy quotes are not broker quotes, so real broker spread may differ.

12-month walk-forward (`scripts/validate_12m.py`, `reports/validation_12m.md`, 60d IS / 20d OOS, 15 windows):

| spread | engine | OOS net | windows PF > 1.15 | gate (> 60%) |
|---|---|---:|---:|---|
| flat 0.25 | ema_scalp M5 | -218.65 | 3/15 | FAIL |
| flat 0.25 | rsi2 M15 | -189.20 | 5/15 | FAIL |
| flat 0.25 | vwap_ema M5 | +297.65 | 3/15 | FAIL |
| flat 0.25 | momentum M5 | +691.37 | 4/15 | FAIL |
| flat 0.25 | gradient_engine M1 | -651.51 | 2/15 | FAIL |
| measured | ema_scalp M5 | -1037.98 | 3/15 | FAIL |
| measured | rsi2 M15 | -389.67 | 4/15 | FAIL |
| measured | vwap_ema M5 | -119.53 | 2/15 | FAIL |
| measured | momentum M5 | -238.81 | 1/15 | FAIL |
| measured | gradient_engine M1 | -2006.67 | 0/15 | FAIL |

No engine passes the live-demo gate on 12 months of data. This is research, not a profitability claim.

## Diagnostics, 2026-07-01 to 2026-12-27

`scripts/diagnose_2026h2.py` -> `reports/diagnostics_2026H2.md`: per-month stats, loss classes, win/luck tests,
6-window walk-forward gate (measured and flat spread). Trade CSVs are in data/diag (gitignored).
Result: no engine passes the gate on H2. Mean trade pnl is negative for all five; sign-flip p-values are 0.6 to 1.0.

## Diagnostics v2 (exit management and entry filters), 2026 H2

`scripts/diagnose_v2_2026h2.py` -> `reports/diagnostics_v2.md`. Engine changes: `Options.breakeven_r`,
`Options.trail_atr`, `Options.trail_start_r` (managed stop uses the bar's extreme, applies from the next bar),
rollover block also checks the entry bar, body filter uses the bar's spread under measured/session models
(it used the flat arg, so it did nothing under measured before), `Trade.sl` keeps the initial stop.
Gradient M1 excluded. Result: no variant passes the gate. Breakeven does not reproduce the review's EV claim.
Variants were picked after seeing H2, so H2 is no longer clean out-of-sample.

## Diagnostics v3 (fixed-population exit test, cooldown)

`scripts/diagnose_v3_2026h2.py` -> `reports/diagnostics_v3.md`. Entries are fixed (asserted) when only the exit changes.
Breakeven does not improve PF at fixed population for ema_scalp (0.99 -> 0.98) or rsi2 (0.85 -> 0.77); it helps only
with the review filters on vwap_ema (0.93 -> 1.08, in-sample on H2). A 12-bar cooldown lifts ema_scalp PF to 1.00 but not vwap_ema.
Win% counts only pnl > 0, so breakeven exits at 0 look like losses there; use PF and expectancy.
2025 out-of-sample test (proposed by review, pre-registered thresholds: PF > 1.10 and > 50% profitable months to pass;
PF < 1.00 to archive) is NOT run yet: it needs the 2025 tick data, and the user has not approved downloading it.

## Blind out-of-sample 2025 (decision)

Data: Dukascopy 2025 ticks (repo Touhid-HZ/xauusd-tick-data-2025, 53 weekly files, 71,403,972 ticks, matching the source),
built to data/m1 and data/ticks (gitignored). Config frozen from H2-2026; no parameter changed.
Primary spread: 2025 session medians (declared before the run). Report: reports/validation_2025_OOS.md.

| engine | config | PF 2025 | net | positive months | verdict |
|---|---|---:|---:|---:|---|
| ema_scalp | A defaults | 0.91 | -1154 | 3/12 | ARCHIVE |
| ema_scalp | D filters | 0.88 | -1027 | 1/12 | ARCHIVE |
| ema_scalp | D + BE 1R | 0.79 | -1602 | 0/12 | ARCHIVE |
| rsi2 | A defaults | 0.95 | -235 | 5/12 | ARCHIVE |
| vwap_ema | A defaults | 0.88 | -562 | 4/12 | ARCHIVE |
| vwap_ema | D filters | 0.80 | -400 | 4/12 | ARCHIVE |
| vwap_ema | D + BE 1R | 0.82 | -291 | 1/12 | ARCHIVE |
| momentum | A defaults | 0.87 | -2076 | 0/12 | ARCHIVE |

Decision (user's rule: PF < 1.00 means archive): the four M5 models (ema_scalp, rsi2, vwap_ema, momentum) are
ARCHIVED. Code is kept for history. None is approved for MT5 or demo. The gradient M1 engine was already rejected.
The H2-2026 result for vwap_ema D+BE (PF 1.08) did not hold in 2025.

## Screenshot engine (`src/trade_mcp/screenshot_engine.py`): status

- Status: implemented and unit-tested (19 tests in tests/test_screenshot_engine.py). **Not validated.**
  It does not pass any gate, and no out-of-sample test has been run on it.
- Shapes implemented: EMA10/20 colour pullback (M2), VWAP+EMA cross, BO point and retest, inside-outside-inside, double
  bottom/top, three-push wedge, breakout-channel filter, measured-move target, breakeven, EMA200 macro bias.
- Not implemented: ch as a separate pattern, and the BCH "narrow channel" test. Labels BCH, MM, DB, w, ch, ioi and TR are
  defined only in part by the screenshots; the rest are operational definitions and are listed in docs/ENGINES.md.
- Diagnostic on the 3-month file (reports/screenshot_engine_diag.md), flat 0.25 spread:
  - color_pullback default (next-open, colour exit): PF 0.97, net −92 (1324 trades).
  - structure_bo default: PF 0.88, net −754 (3261 trades). Without a signal exit: PF 0.92.
  - vwap_cross: PF 0.97, net −167.
  - High 2 variant: PF 1.00, net +8. Found by looking at the results, so it is not evidence.
- Not measured: the claim that the EMA20 exit gives back more than 60% of profit, and the claim that a stop fill is at the
  worst price. Both are hypotheses. The stop-entry variant is worse on this sample (PF 0.96 vs 0.97 for color; 0.81 vs 0.88 for structure).
- Next step needed before any further claim: agree a pre-registered test window with the user, and use data not yet seen.
