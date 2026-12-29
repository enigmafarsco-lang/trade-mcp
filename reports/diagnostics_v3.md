# Diagnostics v3: exit effect at fixed population, and re-entry cooldown (2026-07-01 .. 2026-12-27 UTC)

Measured spread. sl 1.5 ATR, rr 2. Same caveat as v2: variants were chosen after H2 was seen.
Win% counts only pnl > 0, so a breakeven exit at 0 looks like a loss there. Judge breakeven by PF and expectancy.

## 1. Fixed-population exit test

Same entries for base and exit variant (asserted). Only the exit differs, so PF/net change is due to the exit alone.

| engine | base | exit | entries (same?) | trades | win% | PF | net | max DD | expectancy |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| ema_scalp | A defaults | none | base | 1815 | 35.9 | 0.99 | -118.80 | 468.39 | -0.065 |
| ema_scalp | A defaults | BE 1R | yes | 1815 | 25.9 | 0.98 | -150.20 | 439.42 | -0.083 |
| ema_scalp | A defaults | trail 1 ATR after 1R | yes | 1815 | 52.5 | 0.98 | -145.61 | 413.77 | -0.080 |
| ema_scalp | D filters | none | base | 1165 | 34.4 | 0.94 | -344.80 | 521.70 | -0.296 |
| ema_scalp | D filters | BE 1R | yes | 1165 | 25.8 | 0.97 | -115.47 | 377.75 | -0.099 |
| ema_scalp | D filters | trail 1 ATR after 1R | yes | 1165 | 51.5 | 0.98 | -89.80 | 340.66 | -0.077 |
| rsi2 | A defaults | none | base | 373 | 32.2 | 0.85 | -498.33 | 554.51 | -1.336 |
| rsi2 | A defaults | BE 1R | yes | 373 | 23.1 | 0.77 | -643.79 | 669.57 | -1.726 |
| rsi2 | A defaults | trail 1 ATR after 1R | yes | 373 | 45.3 | 0.78 | -619.89 | 652.27 | -1.662 |
| rsi2 | D filters | none | base | 373 | 32.2 | 0.85 | -498.33 | 554.51 | -1.336 |
| rsi2 | D filters | BE 1R | yes | 373 | 23.1 | 0.77 | -643.79 | 669.57 | -1.726 |
| rsi2 | D filters | trail 1 ATR after 1R | yes | 373 | 45.3 | 0.78 | -619.89 | 652.27 | -1.662 |
| vwap_ema | A defaults | none | base | 664 | 34.6 | 0.95 | -182.33 | 319.42 | -0.275 |
| vwap_ema | A defaults | BE 1R | yes | 664 | 26.1 | 0.96 | -102.75 | 249.62 | -0.155 |
| vwap_ema | A defaults | trail 1 ATR after 1R | yes | 664 | 51.4 | 0.95 | -116.48 | 249.42 | -0.175 |
| vwap_ema | D filters | none | base | 227 | 33.9 | 0.93 | -89.88 | 188.59 | -0.396 |
| vwap_ema | D filters | BE 1R | yes | 227 | 29.1 | 1.08 | 77.17 | 101.70 | 0.340 |
| vwap_ema | D filters | trail 1 ATR after 1R | yes | 227 | 52.0 | 1.00 | -3.22 | 135.38 | -0.014 |
| momentum | A defaults | none | base | 2099 | 34.5 | 0.94 | -735.90 | 1023.39 | -0.351 |
| momentum | A defaults | BE 1R | yes | 2099 | 25.5 | 0.97 | -283.94 | 652.13 | -0.135 |
| momentum | A defaults | trail 1 ATR after 1R | yes | 2099 | 52.3 | 0.98 | -186.37 | 527.67 | -0.089 |
| momentum | D filters | none | base | 2099 | 34.5 | 0.94 | -735.90 | 1023.39 | -0.351 |
| momentum | D filters | BE 1R | yes | 2099 | 25.5 | 0.97 | -283.94 | 652.13 | -0.135 |
| momentum | D filters | trail 1 ATR after 1R | yes | 2099 | 52.3 | 0.98 | -186.37 | 527.67 | -0.089 |

## 2. Cooldown after breakeven (population changes by design)

| engine | variant | trades | win% | PF | net | max DD | expectancy |
|---|---|---:|---:|---:|---:|---:|---:|
| ema_scalp | E: filters + BE | 1339 | 25.6 | 0.97 | -179.39 | 439.90 | -0.134 |
| ema_scalp | E + cooldown 6 bars | 1253 | 25.9 | 0.98 | -78.25 | 320.51 | -0.062 |
| ema_scalp | E + cooldown 12 bars | 1207 | 26.3 | 1.00 | -7.53 | 280.02 | -0.006 |
| vwap_ema | E: filters + BE | 259 | 28.6 | 1.07 | 78.16 | 163.34 | 0.302 |
| vwap_ema | E + cooldown 6 bars | 254 | 28.3 | 1.06 | 60.72 | 178.99 | 0.239 |
| vwap_ema | E + cooldown 12 bars | 251 | 28.3 | 1.05 | 50.02 | 178.99 | 0.199 |

