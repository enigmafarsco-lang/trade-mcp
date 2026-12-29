# XAUUSD engines: validation (offline)

Data: `3month.csv`, 107,999 M1 bars, 2026-08-17 to 2026-12-04 UTC. Spread 0.25 per trade unless stated.
Not financial advice. Not a live-trading result. Sample is short (~14 weeks).

## 1. Walk-forward (28d train / 14d test, rolling 14d)

### ema_scalp (M5)

| window (test start) | params sl x rr | IS PF | IS n | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|---:|
| 2026-09-14 | 2.25 x 2.0 | 1.40 | 127 | 0.90 | 74 | -57.56 |
| 2026-09-28 | 2.0 x 2.5 | 1.17 | 142 | 0.88 | 67 | -60.38 |
| 2026-10-12 | 1.5 x 2.5 | 1.14 | 247 | 0.78 | 118 | -129.71 |
| 2026-10-26 | 1.25 x 1.5 | 1.07 | 432 | 0.94 | 238 | -52.43 |
| 2026-11-09 | 2.5 x 2.0 | 0.99 | 92 | 1.18 | 68 | 112.21 |

Pooled OOS: 565 trades, net -187.87. WFE (mean OOS / mean IS per-trade Sharpe) = -0.54.

### rsi2 (M15)

| window (test start) | params sl x rr | IS PF | IS n | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|---:|
| 2026-09-14 | 2.25 x 2.0 | 2.19 | 35 | 0.90 | 17 | -24.66 |
| 2026-09-28 | 1.0 x 3.0 | 1.32 | 61 | 0.25 | 42 | -220.52 |
| 2026-10-12 | 2.5 x 1.5 | 0.86 | 41 | 1.93 | 21 | 143.09 |
| 2026-10-26 | 2.5 x 1.5 | 1.12 | 36 | 1.10 | 19 | 25.05 |
| 2026-11-09 | 1.25 x 3.0 | 1.51 | 51 | 2.05 | 27 | 202.91 |

Pooled OOS: 126 trades, net 125.87. WFE (mean OOS / mean IS per-trade Sharpe) = -0.04.

### vwap_ema (M5)

| window (test start) | params sl x rr | IS PF | IS n | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|---:|
| 2026-09-14 | 2.0 x 1.5 | 1.09 | 89 | 1.34 | 46 | 82.53 |
| 2026-09-28 | 2.0 x 1.5 | 1.26 | 90 | 1.80 | 44 | 134.00 |
| 2026-10-12 | 1.5 x 2.0 | 1.67 | 105 | 0.90 | 55 | -22.88 |
| 2026-10-26 | 1.75 x 2.0 | 1.48 | 96 | 0.81 | 42 | -48.19 |
| 2026-11-09 | 1.75 x 1.5 | 1.01 | 111 | 1.56 | 43 | 110.93 |

Pooled OOS: 230 trades, net 256.40. WFE (mean OOS / mean IS per-trade Sharpe) = 0.84.

### momentum (M5)

| window (test start) | params sl x rr | IS PF | IS n | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|---:|
| 2026-09-14 | 1.75 x 2.5 | 1.38 | 186 | 0.92 | 103 | -55.71 |
| 2026-09-28 | 1.75 x 3.0 | 1.16 | 175 | 1.05 | 79 | 23.79 |
| 2026-10-12 | 2.5 x 2.5 | 1.37 | 114 | 0.63 | 31 | -108.91 |
| 2026-10-26 | 2.25 x 2.5 | 1.03 | 115 | 1.11 | 51 | 49.69 |
| 2026-11-09 | 2.25 x 2.0 | 1.19 | 124 | 1.58 | 75 | 321.93 |

Pooled OOS: 339 trades, net 230.79. WFE (mean OOS / mean IS per-trade Sharpe) = 0.07.

### Summary

| engine | TF | OOS trades | OOS net | WFE |
|---|---|---:|---:|---:|
| ema_scalp | M5 | 565 | -187.87 | -0.54 |
| rsi2 | M15 | 126 | 125.87 | -0.04 |
| vwap_ema | M5 | 230 | 256.4 | 0.84 |
| momentum | M5 | 339 | 230.79 | 0.07 |

## 2. Falsification (full sample, default configs)

| engine | TF | strategy net | strategy PF | null: random timing, same count & sides, mean net | null p-value (net) | sign-flipped PF |
|---|---|---:|---:|---:|---:|---:|
| ema_scalp | M5 | 351.50 | 1.06 | -40.76 | 0.194 | 0.84 |
| rsi2 | M15 | 182.15 | 1.09 | 97.90 | 0.388 | 1.16 |
| vwap_ema | M5 | 367.61 | 1.19 | -97.48 | 0.050 | 0.83 |
| momentum | M5 | 167.58 | 1.02 | -174.09 | 0.199 | 0.90 |

Null: the same number of entries and the same long/short mix, placed at random bars, with identical stop/target/spread rules.
Sign flip: every signal reversed. If the flipped version is also profitable, the edge is not directional and the test is suspicious.

## 3. Execution friction (1 extra bar of delay + 0.10 slippage per side)

| engine | TF | base PF | stressed PF | base net | stressed net | stressed trades |
|---|---|---:|---:|---:|---:|---:|
| ema_scalp | M5 | 1.06 | 1.00 | 351.50 | 10.29 | 1034 |
| rsi2 | M15 | 1.09 | 1.08 | 182.15 | 166.02 | 232 |
| vwap_ema | M5 | 1.19 | 1.06 | 367.61 | 105.35 | 390 |
| momentum | M5 | 1.02 | 0.97 | 167.58 | -171.65 | 1208 |

## 4. rsi2 exit alternatives and RSI-level plateau (M15, full sample)

| exit | trades | win % | net | PF | max DD |
|---|---:|---:|---:|---:|---:|
| baseline: stop/target only | 229 | 37.55 | 182.15 | 1.094 | 260.0 |
| time stop 8 bars | 285 | 44.91 | -54.28 | 0.967 | 283.17 |
| exit SMA5 (close) | 321 | 61.68 | 0.64 | 1.001 | 158.28 |
| exit RSI2 65 (short at 35) | 315 | 61.27 | 0.36 | 1.0 | 175.66 |
| exit RSI2 70 (short at 30) | 307 | 58.96 | -143.87 | 0.893 | 217.54 |
| exit RSI2 72 (short at 28) | 306 | 59.8 | -60.57 | 0.955 | 175.99 |
| exit RSI2 75 (short at 25) | 304 | 59.21 | -45.74 | 0.968 | 166.32 |
| exit RSI2 80 (short at 20) | 296 | 56.08 | -61.15 | 0.96 | 207.05 |

## 5. Refinement variants (full sample, plain = no filter)

| label | engine | TF | trades | win % | net | PF | max DD |
|---|---|---|---:|---:|---:|---:|---:|
| plain | vwap_ema | M5 | 406 | 38.67 | 367.61 | 1.194 | 158.7 |
| session 07-16 UTC | vwap_ema | M5 | 130 | 38.46 | 145.99 | 1.236 | 67.83 |
| stretch <= 2.5 ATR | vwap_ema | M5 | 404 | 38.61 | 365.87 | 1.194 | 152.19 |
| EMA200 bias M15 | vwap_ema | M5 | 277 | 40.07 | 311.69 | 1.253 | 75.03 |
| EMA200 bias H1 | vwap_ema | M5 | 260 | 38.85 | 205.8 | 1.173 | 70.74 |
| all three (07-16, 2.5 ATR, EMA200 H1) | vwap_ema | M5 | 77 | 37.66 | 70.21 | 1.189 | 53.75 |
| plain | ema_scalp | M5 | 1137 | 35.36 | 351.5 | 1.06 | 310.51 |
| EMA gap > 0.35 ATR | ema_scalp | M5 | 760 | 35.66 | 387.65 | 1.101 | 298.13 |
| body >= 1.5 spread | ema_scalp | M5 | 1126 | 35.44 | 371.81 | 1.064 | 317.49 |
| buy/sell-stop entry at signal bar extreme | ema_scalp | M5 | 1066 | 34.52 | 13.57 | 1.002 | 385.4 |
| plain | momentum | M5 | 1264 | 34.57 | 167.58 | 1.025 | 343.33 |
| normalised ROC/ATR >= 1.5 | momentum | M5 | 1296 | 34.41 | 284.45 | 1.042 | 293.63 |
| plain | rsi2 | M15 | 229 | 37.55 | 182.15 | 1.094 | 260.0 |

