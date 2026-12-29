# Gold (XAUUSD) rule engines

Four rule-based engines, offline backtester, and the Pine Script version.

| file | what |
|---|---|
| `src/trade_mcp/engines.py` | engines, M1 CSV loader, resampler, backtester (pure Python, uses `indicators.py`) |
| `scripts/run_engines.py` | runs all engines on `datasets/3month.csv`, writes `reports/engines_backtest.md` |
| `tests/test_engines.py` | causality, resampling, next-open fill, stop-first rule, real-CSV checks |
| `pine/xauusd_multi_engine.pine` | Pine Script v5 engine with a 4-way selector (TradingView) |
| `datasets/3month.csv` | 107,999 M1 XAUUSD bars, 2026-08-17 to 2026-12-04 (UTC); audit in `3month.audit.json` |

## Engines

1. `ema_scalp` (M5): EMA10 vs EMA20 trend; pullback to EMA10 and close back on the trend side.
2. `rsi2` (M15): close vs SMA200; buy when RSI(2) < 10, sell when RSI(2) > 90.
3. `vwap_ema` (M5): close crosses VWAP while on the EMA20 side.
4. `momentum` (M5): ROC(10) above +/-0.15% with EMA20 side filter.

## Execution model (backtester)

- Signal on closed bar `i`, fill at open of bar `i+1`. Signals are causal (tested).
- Stop = 1.5 x ATR(14); target = 2 x stop distance. One position at a time.
- Stop wins when both are touched in the same bar (pessimistic).
- Flat spread cost per trade: 0.25 (25 points, XAUUSD). The CSV has no spread column.
- VWAP is session-anchored with each bar weighted 1, because the CSV has no volume.

## Run

```bash
.venv/bin/python -m pytest tests/test_engines.py
.venv/bin/python scripts/run_engines.py
```

## Limits

- Results are for a single ~3.5-month window. They are not evidence of a profitable edge.
- Pine and Python fill differently: Pine enters on the signal bar's close. Expect differences.
- Not tested in TradingView (no access from the sandbox). Compile it there before use.
- Not financial advice. Test on a demo account first.

## Refinements (`Options`, all OFF by default)

| option | engine | effect |
|---|---|---|
| `session_utc=(7,16)` | all | signal bar must be in the window |
| `max_vwap_stretch_atr` | vwap_ema | block if \|close - VWAP\| > x ATR |
| `ema200_tf="M15"/"H1"` | vwap_ema | long only above, short only below the EMA200 of the last completed HTF bar |
| `min_ema_gap_atr` | ema_scalp | block if \|EMA10 - EMA20\| <= x ATR |
| `min_body_spread` | all | trigger body must be >= x spread |
| `entry="stop"` | all | fill at signal bar high (long) / low (short) if touched next bar |
| `rsi2_exit` = level / sma5 / time | rsi2 | discretionary exits instead of the static target |
| `momentum_norm` | momentum | threshold on (close - close[k]) / ATR instead of % ROC |
| `delay_bars`, `slippage` | all | execution friction stress |

## Validation (`scripts/validate_engines.py` -> `reports/validation.md`)

Run it with `.venv/bin/python scripts/validate_engines.py` (about one minute, offline).

Headline results on the 3.5-month sample:

- **Walk-forward** (28d train / 14d test, 5 windows): only `vwap_ema` has positive pooled OOS (+256 over 230 trades, 3 of 5 windows positive). `ema_scalp` is negative OOS (-188). `rsi2` and `momentum` are positive but their in-sample to out-of-sample efficiency is near zero, so the OOS result looks like noise.
- **Falsification:** no engine reaches p < 0.01 against random timing. `vwap_ema` is closest (p = 0.05). Sign-flipped `vwap_ema` has PF 0.83, so its edge is directional. `rsi2` flipped still has PF 1.16, which suggests its edge is not directional.
- **Friction** (1 bar delay + 0.10 slippage per side): `vwap_ema` PF 1.19 -> 1.06. `momentum` falls to 0.97 and `ema_scalp` to 1.00.
- **rsi2 exits:** the static 2R target beats every alternative tested (time stop, SMA5, RSI level 65 to 80). The RSI-level sweep is not a plateau (70 gives -144, 65 gives +0.4), so it is not a robust parameter region.
- **Refinements:** EMA200(M15) bias improves vwap_ema PF to 1.25. Session 07-16 gives PF 1.24 with fewer trades. Stacking all three vwap filters lowers net to +70. The stop-entry for ema_scalp collapses its net to +14. Normalised momentum gives about 1,296 trades, not the 150-250 the proposal predicted. These variants were picked on the full sample, so they are subject to selection bias.

Not validated: the proposed 1-pip slippage and "Sharpe-based WFE" are only approximations here. The walk-forward covers about 14 weeks, which is too short to support any live use.

## Review round 2 (`scripts/validate_v2.py` -> `reports/validation_v2.md`)

New options: `vwap_anchor_hour`, `momentum_trigger="cross"`, `spread_model="session"`,
`block_rollover`. `session_spread()` is an ASSUMPTION from a review, not broker data.

Checks added:
- **MTF lookahead**: `htf_visible_index()` asserts an HTF bar is used only after it closes.
  The existing EMA200 mapping was already causal (an M5 bar at 12:05 uses the 11:45 M15 bar).
  Tests cover this, but the premise of the review's concern did not hold for this code.
- **Second feed**: `datasets/feed_b_chart_1m_2026-09_12.csv.gz` (from branch
  `arena/88d7b44a`, Sep-Dec 2026). Its prices are close to feed A but not identical
  (mean close gap about 4.6). Do not merge the two feeds.

Results (vwap_ema, M5):

| variant | feed A PF | feed B PF | feed B unseen (Dec 5-20) PF |
|---|---:|---:|---:|
| A. plain (00:00 anchor, flat spread) | 1.19 | 1.14 | 0.88 |
| B. anchor 22:00 UTC | 0.99 | 1.10 | 1.10 |
| C. B + rollover block + session spread | 0.97 | 1.09 | 1.07 |
| D. C + EMA200(M15) bias | 0.99 | 0.92 | 0.80 |

- The review's gate (PF > 1.15 and stable out-of-sample in most windows) is **not met** by
  the realistic configurations (B, C, D).
- The EMA200(M15) improvement from the earlier round does not hold once the anchor and
  spread are made realistic, so it looks like a selection effect.
- Momentum with a crossover trigger gives 931 trades but a net of -330. The 1,296 count
  was not stacked positions (the backtester allows one open trade), it was re-entries.
- No 12-month dataset exists in this sandbox or in the repo branches. The two feeds cover
  about 3.5 to 4 months. The requested 60/20 walk-forward has only 2 windows here.

Conclusion: no live or demo approval for vwap_ema on this evidence.


## Status (latest)

All four classic M5/M15 models (ema_scalp, rsi2, vwap_ema, momentum) are **ARCHIVED**: blind 2025 out-of-sample PF
was below 1.00 for every configuration (reports/validation_2025_OOS.md). Gradient M1 was rejected earlier.
The code remains for reference. Do not use these engines for live or demo trading.

## Screenshot engine (`src/trade_mcp/screenshot_engine.py`)

Built from the four uploaded screenshots (afraz.trader M5 chart, investalogy VWAP+EMA, afraz.trader M2 EMA10/EMA20
colour rule, buy-scalp slide). Three engines:

- `color_pullback` (M2): only longs when EMA10 > EMA20, only shorts when below, no trade when the lines are interwoven
  (|EMA10-EMA20| < 0.10 ATR, or two crosses in 10 bars). Entry: candle touches EMA20 and closes back above both lines.
  Exit: colour flip, filled at the next open.
- `vwap_cross` (M5 default): short when a bar closes below VWAP and EMA20; exit when it closes above both.
  The long mirror is an extension (not drawn in the image). VWAP is the project's approximation (typical price, no volume).
- `structure_bo` (M5 chart from a1): break of the last confirmed swing high/low (BO POINT), plus a second entry on
  the retest of the broken level that holds ("2nd buy/sell").
- Common: EMA200 macro bias on M5 (the red line in a1), optional breakeven ("be"), rollover block, next-bar-open fills.

Not implemented: BCH, TR, MM, DB, w, ch, ioi (no definitions in the screenshots). The exit rules on slides 6-7 of the
buy-scalp carousel were not uploaded; the colour-flip exit is an assumption.

Status: unit tests in tests/test_screenshot_engine.py (10). Smoke run on datasets/3month.csv (defaults, not tuned): all three
engines have PF < 1.0 under both measured and flat spreads (reports/screenshot_engines_smoke.md). Not validated.

### Update: ioi, High 2, measured move, stop entry

- `structure_bo`: inside-outside-inside (outside bar i-1 engulfs base i-2; inside bar i sits in i-1). Stop order at the inside
  bar's high (long, EMA colour up) or low (short, colour down). `use_ioi`.
- `structure_bo`: measured-move target for BO breakouts = breakout level + (leg 1 = last swing high - last swing low).
  Used only if it lies beyond the entry; otherwise the rr target applies. `use_mm`. Leg 1 is approximated by the last
  confirmed swing pivots, not the full impulse.
- `color_pullback`: `high2=True` enters only on the 2nd pullback within a colour leg ("High 2"); default enters on every
  qualifying pullback (unchanged).
- `entry_mode="stop"` (variant): stop order at signal high + 0.05 (sell: low - 0.05), valid `stop_valid_bars` bars,
  filled at the trigger or the open if it gaps through. Default stays next-bar-open (project rule).
- Still not implemented: DB/DT (the screenshot has no entry rule, only the 0.5 ATR pattern), BCH, TR-as-label, w, ch.
  Breakeven (be) is in the simulator for all engines via `be_r`.
- Test status: the 10 earlier tests plus 5 new ones (High 2, stop fill, stop expiry, measured-move target, ioi trigger) pass.

### Update: stop entry and EMA20 exit as default; DB/DT, wedge, BCH

Defaults changed on the user's instruction: `entry_mode="stop"` (stop 0.05 beyond the signal bar; reversal patterns 1 point),
`exit_mode="ema20"` (closed bar through EMA20 against the trade, filled at the next open). Earlier settings are still available
as `entry_mode="next_open"` and `exit_mode="colour"`.

- DB/DT (`structure_bo`): two confirmed pivot lows (highs) within 0.5 ATR. The first bull (bear) signal bar within
  `reversal_window` (5) bars after the second pivot is confirmed gets a stop 1 point above its high (below its low).
- Wedge (`structure_bo`): three confirmed pivot lows (highs) with the price stepping monotonically and shrinking legs
  (leg = previous pivot high minus the low). Same entry as DB. This leg definition is my reading of "decreasing momentum".
- BCH (`structure_bo`): after a breakout, counter-trend entries are blocked until the price closes back through the breakout
  level. Operational definition only; the "narrow channel" test from the screenshots is not coded. Blocking is not covered by a
  dedicated unit test.
- Pivot fix: a tie gives one pivot (strict on the left, non-strict on the right). Pivots are now also recorded during the
  ATR warm-up.

Diagnostic (3-month file, one change per row, `reports/screenshot_engines_smoke.md`): the new defaults are worse than the
earlier settings on this sample. color_pullback flat-spread PF 0.90 (stop + EMA20 exit) vs 0.93 (next-open + EMA20) and 0.96
(stop + colour exit). structure_bo PF 0.79 vs 0.89 (next-open) and 0.85 (colour exit). DB/DT, wedge, BCH and MM each change PF
by at most 0.01. No variant reaches the gate. These are in-sample numbers, not validation.

### Update: defaults reverted; corrections

- Defaults are back to `entry_mode="next_open"` and `exit_mode="colour"` (project rule). `stop` and `ema20` remain as variants.
- Correction: in the previous update, the `structure_bo` row labelled "colour-flip exit" was not a colour exit. The structure
  engine had no colour exit, so that row was "no signal exit". The colour-flip exit is now implemented for `structure_bo`.
  The earlier figure "stop + colour exit PF 0.85" for structure_bo is withdrawn.
- Current diagnostic: `reports/screenshot_engine_diag.md` (3-month file, one change per row, in-sample).
