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
