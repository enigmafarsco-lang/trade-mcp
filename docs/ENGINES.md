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
