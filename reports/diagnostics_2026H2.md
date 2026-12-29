# 2026-07-01 .. 2026-12-27 (UTC): diagnostics

Data: 2026 Dukascopy ticks -> M1 mid (data/m1). Default config per engine: sl 1.5 ATR, rr 2, spread measured (London 0.57, NY 0.61, Asia 0.71, rollover 0.74; 0.25 in the secondary table). Trades counted by entry time.

## 0. Known problems and limits per test (state at this run)

- **Spread**: ask-bid of Dukascopy quotes, not broker spread. The review's 0.20-0.30 matrix is below the measured medians (0.57-0.74). Spread is subtracted flat per trade; no slippage (slippage 0 in all rows below).
- **Price**: M1 mid (open/high/low/close of (bid+ask)/2). Entry at next bar open, exit at stop/target touch on bar high/low (stop first when both hit in one bar). No intrabar order.
- **ema_scalp**: default has no gap filter and no body-vs-spread filter. Stops hit 64% of trades; the 36% win rate is close to break-even for rr 2 after spread. 2 of 6 windows pass.
- **rsi2**: only 374 trades in 6 months (about 2 a day), so OOS windows have 27-46 trades each. One window PF 1.81 and another 0.56: the PF is very noisy here. The default has no RSI exit; IS picked SMA5 exit in one window.
- **vwap_ema**: the CSV has no volume, so VWAP is an unweighted typical-price mean. The review's fixed 22:00 UTC anchor, the 07-16 session, the stretch filter and EMA200 bias are options in code but NOT applied in these runs (default anchor 00:00). Results here are the plain engine.
- **momentum**: default static ROC threshold. The adaptive 90th-percentile threshold and the Sortino comparison (15% rule) are NOT built yet, so no decision on that yet.
- **gradient_engine**: no session filter, Q70 level-cross threshold. Trades are the most frequent (about 420 per month) and the spread is 0.33 of ATR on average, so it bleeds in every month.
- **Common**: 6 walk-forward windows only (gate needs 4 of 6). The walk-forward runs on H2 only, so IS windows are 60 days inside H2 and warm-up for indicators is partial. The rollover block is applied at signal time, so a signal at 20:59 can still enter at 21:00 (seen as rollover-21h entries).
- **Not built yet from the second request**: purged K-fold for rsi2, RSI exit-level plateau 65-80, permutation test p<0.01, WFE >= 0.5, friction test, MAE/Calmar for ema_scalp, adaptive vs static momentum by Sortino.

## 1. Per month, default config, measured spread

### ema_scalp (M5)

| month | trades | win% | avg win | avg loss | PF | net | max DD | expectancy/trade |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2026-07 | 305 | 36.7 | 13.45 | -8.03 | 0.97 | -42.36 | 230.85 | -0.139 |
| 2026-08 | 297 | 36.4 | 15.47 | -8.52 | 1.04 | 60.25 | 185.52 | 0.203 |
| 2026-09 | 338 | 37.0 | 14.26 | -8.56 | 0.98 | -41.60 | 303.26 | -0.123 |
| 2026-10 | 320 | 34.1 | 12.05 | -6.85 | 0.91 | -131.60 | 275.81 | -0.411 |
| 2026-11 | 305 | 34.8 | 16.76 | -8.79 | 1.02 | 27.80 | 214.37 | 0.091 |
| 2026-12 | 253 | 36.0 | 14.70 | -8.32 | 0.99 | -10.24 | 189.91 | -0.040 |
| **H2 total** | 1818 | 35.8 | 14.42 | -8.16 | 0.99 | -137.76 | 479.55 | -0.076 |

Exits: stop 1167, target 650, end_of_data 1. Mean hold 13.8 bars. Gross move 1026.71 vs spread+slippage 1164.47 (price units, summed over trades). Longest losing streak 21.

### rsi2 (M15)

| month | trades | win% | avg win | avg loss | PF | net | max DD | expectancy/trade |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2026-07 | 68 | 27.9 | 25.17 | -13.39 | 0.73 | -177.73 | 231.84 | -2.614 |
| 2026-08 | 67 | 37.3 | 27.08 | -13.27 | 1.22 | 119.84 | 102.46 | 1.789 |
| 2026-09 | 65 | 32.3 | 23.48 | -13.46 | 0.83 | -99.09 | 184.30 | -1.525 |
| 2026-10 | 62 | 32.3 | 20.10 | -11.01 | 0.87 | -60.53 | 154.15 | -0.976 |
| 2026-11 | 62 | 37.1 | 26.30 | -16.63 | 0.93 | -43.42 | 158.00 | -0.700 |
| 2026-12 | 50 | 26.0 | 22.64 | -13.94 | 0.57 | -221.39 | 301.13 | -4.428 |
| **H2 total** | 374 | 32.4 | 24.38 | -13.57 | 0.86 | -482.33 | 538.50 | -1.290 |

Exits: stop 252, target 121, end_of_data 1. Mean hold 12.4 bars. Gross move -242.22 vs spread+slippage 240.11 (price units, summed over trades). Longest losing streak 10.

### vwap_ema (M5)

| month | trades | win% | avg win | avg loss | PF | net | max DD | expectancy/trade |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2026-07 | 111 | 28.8 | 12.17 | -7.19 | 0.69 | -178.08 | 239.59 | -1.604 |
| 2026-08 | 102 | 38.2 | 13.91 | -8.45 | 1.02 | 10.26 | 108.89 | 0.101 |
| 2026-09 | 109 | 36.7 | 13.29 | -7.72 | 1.00 | -0.99 | 79.12 | -0.009 |
| 2026-10 | 126 | 34.1 | 12.60 | -6.97 | 0.94 | -36.43 | 121.86 | -0.289 |
| 2026-11 | 109 | 36.7 | 16.11 | -8.52 | 1.10 | 56.37 | 119.51 | 0.517 |
| 2026-12 | 107 | 34.6 | 15.44 | -8.42 | 0.97 | -17.99 | 121.82 | -0.168 |
| **H2 total** | 664 | 34.8 | 13.94 | -7.82 | 0.95 | -166.87 | 303.95 | -0.251 |

Exits: stop 433, target 231. Mean hold 10.9 bars. Gross move 270.55 vs spread+slippage 437.42 (price units, summed over trades). Longest losing streak 12.

### momentum (M5)

| month | trades | win% | avg win | avg loss | PF | net | max DD | expectancy/trade |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2026-07 | 344 | 34.0 | 14.15 | -8.28 | 0.88 | -224.10 | 341.23 | -0.651 |
| 2026-08 | 382 | 33.5 | 15.69 | -8.70 | 0.91 | -201.63 | 300.29 | -0.528 |
| 2026-09 | 368 | 36.7 | 14.50 | -8.73 | 0.96 | -76.98 | 213.35 | -0.209 |
| 2026-10 | 350 | 31.4 | 12.69 | -7.25 | 0.80 | -344.44 | 493.01 | -0.984 |
| 2026-11 | 341 | 34.6 | 16.88 | -9.15 | 0.98 | -49.59 | 266.13 | -0.145 |
| 2026-12 | 316 | 37.3 | 15.47 | -8.40 | 1.10 | 163.12 | 154.13 | 0.516 |
| **H2 total** | 2101 | 34.6 | 14.92 | -8.41 | 0.94 | -733.63 | 1021.12 | -0.349 |

Exits: stop 1375, target 725, end_of_data 1. Mean hold 13.7 bars. Gross move 612.65 vs spread+slippage 1346.28 (price units, summed over trades). Longest losing streak 14.

### gradient_engine (M1)

| month | trades | win% | avg win | avg loss | PF | net | max DD | expectancy/trade |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2026-07 | 455 | 35.6 | 5.81 | -3.97 | 0.81 | -222.71 | 245.63 | -0.489 |
| 2026-08 | 414 | 35.7 | 6.56 | -4.22 | 0.87 | -150.56 | 226.10 | -0.364 |
| 2026-09 | 448 | 32.6 | 6.51 | -4.12 | 0.76 | -293.99 | 327.59 | -0.656 |
| 2026-10 | 464 | 33.4 | 4.90 | -3.53 | 0.70 | -331.07 | 353.55 | -0.714 |
| 2026-11 | 405 | 35.1 | 7.08 | -4.36 | 0.88 | -142.79 | 203.23 | -0.353 |
| 2026-12 | 355 | 34.4 | 6.26 | -4.19 | 0.78 | -211.82 | 234.43 | -0.597 |
| **H2 total** | 2541 | 34.4 | 6.16 | -4.05 | 0.80 | -1352.94 | 1396.88 | -0.532 |

Exits: stop 1666, target 875. Mean hold 12.4 bars. Gross move 277.46 vs spread+slippage 1630.40 (price units, summed over trades). Longest losing streak 16.

## 2. H2 total with flat 0.25 spread (review's optimistic figure)

| engine | trades | win% | avg win | avg loss | PF | net | max DD | expectancy |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ema_scalp | 1832 | 35.7 | 14.83 | -7.77 | 1.06 | 543.22 | 278.92 | 0.297 |
| rsi2 | 378 | 32.0 | 24.72 | -13.13 | 0.89 | -382.14 | 501.47 | -1.011 |
| vwap_ema | 677 | 34.6 | 14.30 | -7.40 | 1.02 | 68.40 | 224.52 | 0.101 |
| momentum | 2126 | 34.4 | 15.34 | -7.99 | 1.01 | 60.52 | 474.17 | 0.028 |
| gradient_engine | 2582 | 34.7 | 6.52 | -3.66 | 0.95 | -323.20 | 487.99 | -0.125 |

## 3. Losing trades: why they lost (default config, measured spread)

### ema_scalp: 1167 losing of 1818

| class | count | share of losses | total loss | mean ATR at entry | mean spread/ATR | sessions |
|---|---:|---:|---:|---:|---:|---|
| stop: wrong from entry (MFE < 0.5R) | 585 | 50.1% | -4750.74 | 4.99 | 0.14 | Asia 22-07 233, NY 13-21 185, London 07-13 165, rollover 21h 2 |
| stop after reaching +1R (reversal) | 307 | 26.3% | -2518.81 | 5.05 | 0.14 | Asia 22-07 117, NY 13-21 100, London 07-13 90 |
| stop: noise after 0.5-1R move | 275 | 23.6% | -2256.45 | 5.04 | 0.14 | Asia 22-07 106, NY 13-21 97, London 07-13 72 |

Spread/ATR of winners 0.14 vs losers 0.14.

### rsi2: 253 losing of 374

| class | count | share of losses | total loss | mean ATR at entry | mean spread/ATR | sessions |
|---|---:|---:|---:|---:|---:|---|
| stop: wrong from entry (MFE < 0.5R) | 133 | 52.6% | -1863.30 | 8.91 | 0.08 | Asia 22-07 51, NY 13-21 50, London 07-13 32 |
| stop: noise after 0.5-1R move | 68 | 26.9% | -909.69 | 8.49 | 0.08 | Asia 22-07 32, NY 13-21 20, London 07-13 16 |
| stop after reaching +1R (reversal) | 51 | 20.2% | -653.31 | 8.11 | 0.08 | Asia 22-07 22, NY 13-21 18, London 07-13 11 |
| open at data end | 1 | 0.4% | -5.69 | 6.14 | 0.12 | Asia 22-07 1 |

Spread/ATR of winners 0.08 vs losers 0.08.

### vwap_ema: 433 losing of 664

| class | count | share of losses | total loss | mean ATR at entry | mean spread/ATR | sessions |
|---|---:|---:|---:|---:|---:|---|
| stop: wrong from entry (MFE < 0.5R) | 232 | 53.6% | -1820.79 | 4.80 | 0.15 | Asia 22-07 124, London 07-13 60, NY 13-21 48 |
| stop after reaching +1R (reversal) | 112 | 25.9% | -833.78 | 4.52 | 0.16 | Asia 22-07 68, London 07-13 25, NY 13-21 19 |
| stop: noise after 0.5-1R move | 89 | 20.6% | -733.21 | 5.06 | 0.14 | Asia 22-07 47, London 07-13 25, NY 13-21 17 |

Spread/ATR of winners 0.15 vs losers 0.15.

### momentum: 1375 losing of 2101

| class | count | share of losses | total loss | mean ATR at entry | mean spread/ATR | sessions |
|---|---:|---:|---:|---:|---:|---|
| stop: wrong from entry (MFE < 0.5R) | 689 | 50.1% | -5766.41 | 5.15 | 0.14 | Asia 22-07 270, NY 13-21 228, London 07-13 191 |
| stop after reaching +1R (reversal) | 377 | 27.4% | -3192.91 | 5.22 | 0.14 | Asia 22-07 142, NY 13-21 121, London 07-13 114 |
| stop: noise after 0.5-1R move | 309 | 22.5% | -2608.47 | 5.20 | 0.14 | Asia 22-07 134, NY 13-21 104, London 07-13 71 |

Spread/ATR of winners 0.14 vs losers 0.14.

### gradient_engine: 1666 losing of 2541

| class | count | share of losses | total loss | mean ATR at entry | mean spread/ATR | sessions |
|---|---:|---:|---:|---:|---:|---|
| stop: wrong from entry (MFE < 0.5R) | 851 | 51.1% | -3472.21 | 2.29 | 0.33 | Asia 22-07 362, NY 13-21 266, London 07-13 223 |
| stop after reaching +1R (reversal) | 431 | 25.9% | -1709.56 | 2.22 | 0.33 | Asia 22-07 166, NY 13-21 143, London 07-13 122 |
| stop: noise after 0.5-1R move | 384 | 23.0% | -1563.68 | 2.29 | 0.33 | Asia 22-07 151, NY 13-21 132, London 07-13 101 |

Spread/ATR of winners 0.33 vs losers 0.33.

## 4. Winning trades: normal or luck?

Luck tests per engine (default config, measured spread): sign-flip p-value for mean trade pnl (p < 0.05 means the mean is unlikely under random sign), and 95% bootstrap CI for the mean. Also the share of winners in months where that engine lost money.

| engine | trades | mean pnl | 95% CI (bootstrap) | sign-flip p | winners in losing months | winner classes |
|---|---:|---:|---|---:|---:|---|
| ema_scalp | 1818 | -0.076 | [-0.602, 0.447] | 0.612 | 437/651 | target hit: 650; rule exit in profit (>= 0.25R net): 1 |
| rsi2 | 374 | -1.290 | [-3.111, 0.565] | 0.908 | 96/121 | target hit: 121 |
| vwap_ema | 664 | -0.251 | [-1.042, 0.595] | 0.718 | 152/231 | target hit: 231 |
| momentum | 2101 | -0.349 | [-0.839, 0.171] | 0.913 | 608/726 | target hit: 725; rule exit in profit (>= 0.25R net): 1 |
| gradient_engine | 2541 | -0.532 | [-0.742, -0.336] | 1.000 | 875/875 | target hit: 875 |

## 5. Walk-forward gate on H2 (60d IS / 20d OOS, step 20d, grid as in validate_12m)

Gate: OOS PF > 1.15 in more than 60% of windows. With 6 windows this means at least 4.

### spread: measured

| engine | window (IS end) | IS-chosen params | IS PF | OOS PF | OOS n | OOS net | verdict |
|---|---|---|---:|---:|---:|---:|---|
| ema_scalp | 2026-08-30 | 1.5 x 2.0 | 1.01 | 0.90 | 236 | -140.38 | loss |
| ema_scalp | 2026-09-19 | 2.0 x 1.5 | 1.05 | 0.89 | 180 | -115.30 | loss |
| ema_scalp | 2026-10-09 | 2.0 x 1.5 | 1.06 | 0.86 | 137 | -100.12 | loss |
| ema_scalp | 2026-10-29 | 2.0 x 1.5 | 0.93 | 0.87 | 188 | -156.71 | loss |
| ema_scalp | 2026-11-18 | 1.5 x 2.0 | 0.91 | 1.16 | 185 | 185.18 | pass |
| ema_scalp | 2026-12-08 | 2.0 x 2.0 | 0.99 | 1.18 | 126 | 142.40 | pass |
| **ema_scalp total** | | | | | | | **2/6 pass -> GATE FAIL** |
| rsi2 | 2026-08-30 | 2.0 x 2.0 x none | 1.08 | 1.75 | 27 | 194.08 | pass |
| rsi2 | 2026-09-19 | 2.0 x 2.0 x none | 1.42 | 0.54 | 32 | -182.51 | loss |
| rsi2 | 2026-10-09 | 2.0 x 2.0 x none | 1.04 | 1.08 | 37 | 24.54 | marginal |
| rsi2 | 2026-10-29 | 2.0 x 2.0 x none | 0.89 | 1.44 | 33 | 145.62 | pass |
| rsi2 | 2026-11-18 | 2.0 x 2.0 x none | 0.99 | 0.96 | 35 | -19.12 | loss |
| rsi2 | 2026-12-08 | 2.0 x 1.0 x sma5 | 1.21 | 0.55 | 45 | -101.73 | loss |
| **rsi2 total** | | | | | | | **2/6 pass -> GATE FAIL** |
| vwap_ema | 2026-08-30 | 2.0 x 1.0 | 1.25 | 1.06 | 77 | 23.84 | marginal |
| vwap_ema | 2026-09-19 | 2.0 x 1.0 | 1.23 | 0.83 | 71 | -59.44 | loss |
| vwap_ema | 2026-10-09 | 2.0 x 1.5 | 1.08 | 1.06 | 65 | 20.66 | marginal |
| vwap_ema | 2026-10-29 | 2.0 x 1.5 | 1.08 | 0.84 | 65 | -62.91 | loss |
| vwap_ema | 2026-11-18 | 2.0 x 1.5 | 0.96 | 1.38 | 61 | 151.49 | pass |
| vwap_ema | 2026-12-08 | 2.0 x 1.5 | 1.10 | 1.15 | 64 | 57.69 | pass |
| **vwap_ema total** | | | | | | | **2/6 pass -> GATE FAIL** |
| momentum | 2026-08-30 | 2.0 x 2.0 | 0.97 | 1.14 | 155 | 163.52 | marginal |
| momentum | 2026-09-19 | 2.0 x 2.0 | 1.08 | 0.91 | 141 | -88.96 | loss |
| momentum | 2026-10-09 | 2.0 x 2.0 | 1.03 | 0.74 | 133 | -224.51 | loss |
| momentum | 2026-10-29 | 2.0 x 2.0 | 0.95 | 1.06 | 142 | 62.77 | marginal |
| momentum | 2026-11-18 | 2.0 x 2.0 | 0.90 | 1.21 | 151 | 264.85 | pass |
| momentum | 2026-12-08 | 2.0 x 2.0 | 1.02 | 1.12 | 125 | 104.58 | marginal |
| **momentum total** | | | | | | | **1/6 pass -> GATE FAIL** |
| gradient_engine | 2026-08-30 | 1.5 x 1.5 x True | 0.84 | 0.78 | 298 | -159.14 | loss |
| gradient_engine | 2026-09-19 | 2.0 x 2.0 x True | 0.87 | 0.69 | 295 | -269.50 | loss |
| gradient_engine | 2026-10-09 | 2.0 x 1.5 x True | 0.85 | 0.77 | 292 | -155.10 | loss |
| gradient_engine | 2026-10-29 | 2.0 x 1.5 x True | 0.77 | 0.87 | 278 | -96.39 | loss |
| gradient_engine | 2026-11-18 | 2.0 x 2.0 x False | 0.78 | 0.83 | 246 | -173.94 | loss |
| gradient_engine | 2026-12-08 | 2.0 x 1.5 x True | 0.83 | 0.73 | 257 | -200.63 | loss |
| **gradient_engine total** | | | | | | | **0/6 pass -> GATE FAIL** |

### spread: flat

| engine | window (IS end) | IS-chosen params | IS PF | OOS PF | OOS n | OOS net | verdict |
|---|---|---|---:|---:|---:|---:|---|
| ema_scalp | 2026-08-30 | 1.5 x 2.0 | 1.09 | 0.95 | 236 | -69.38 | loss |
| ema_scalp | 2026-09-19 | 2.0 x 1.5 | 1.13 | 0.96 | 179 | -38.80 | loss |
| ema_scalp | 2026-10-09 | 2.0 x 1.5 | 1.13 | 0.93 | 138 | -51.74 | loss |
| ema_scalp | 2026-10-29 | 1.5 x 1.5 | 1.01 | 0.95 | 263 | -60.48 | loss |
| ema_scalp | 2026-11-18 | 1.5 x 2.0 | 0.99 | 1.25 | 186 | 274.68 | pass |
| ema_scalp | 2026-12-08 | 1.5 x 2.0 | 1.06 | 1.06 | 188 | 58.14 | marginal |
| **ema_scalp total** | | | | | | | **1/6 pass -> GATE FAIL** |
| rsi2 | 2026-08-30 | 2.0 x 2.0 x none | 1.12 | 1.81 | 27 | 205.09 | pass |
| rsi2 | 2026-09-19 | 2.0 x 2.0 x none | 1.47 | 0.56 | 32 | -171.10 | loss |
| rsi2 | 2026-10-09 | 2.0 x 2.0 x none | 1.07 | 1.20 | 38 | 59.53 | pass |
| rsi2 | 2026-10-29 | 2.0 x 2.0 x none | 0.94 | 1.43 | 34 | 145.16 | pass |
| rsi2 | 2026-11-18 | 2.0 x 2.0 x none | 1.03 | 0.91 | 35 | -48.10 | loss |
| rsi2 | 2026-12-08 | 2.0 x 1.0 x sma5 | 1.29 | 0.56 | 46 | -106.81 | loss |
| **rsi2 total** | | | | | | | **3/6 pass -> GATE FAIL** |
| vwap_ema | 2026-08-30 | 2.0 x 1.0 | 1.28 | 1.12 | 78 | 45.47 | marginal |
| vwap_ema | 2026-09-19 | 2.0 x 1.0 | 1.22 | 0.99 | 73 | -1.85 | loss |
| vwap_ema | 2026-10-09 | 1.5 x 2.0 | 1.13 | 0.96 | 81 | -14.41 | loss |
| vwap_ema | 2026-10-29 | 2.0 x 1.5 | 1.20 | 0.92 | 66 | -29.88 | loss |
| vwap_ema | 2026-11-18 | 2.0 x 1.5 | 1.08 | 1.46 | 61 | 177.23 | pass |
| vwap_ema | 2026-12-08 | 2.0 x 1.5 | 1.20 | 1.23 | 64 | 83.79 | pass |
| **vwap_ema total** | | | | | | | **2/6 pass -> GATE FAIL** |
| momentum | 2026-08-30 | 2.0 x 2.0 | 1.04 | 1.19 | 156 | 212.48 | pass |
| momentum | 2026-09-19 | 2.0 x 2.0 | 1.13 | 0.98 | 142 | -20.71 | loss |
| momentum | 2026-10-09 | 2.0 x 2.0 | 1.08 | 0.79 | 133 | -171.69 | loss |
| momentum | 2026-10-29 | 2.0 x 2.0 | 1.01 | 1.13 | 143 | 124.87 | marginal |
| momentum | 2026-11-18 | 2.0 x 2.0 | 0.96 | 1.27 | 153 | 331.12 | pass |
| momentum | 2026-12-08 | 2.0 x 2.0 | 1.08 | 1.16 | 125 | 130.28 | pass |
| **momentum total** | | | | | | | **3/6 pass -> GATE FAIL** |
| gradient_engine | 2026-08-30 | 1.5 x 1.5 x True | 1.01 | 0.92 | 302 | -56.42 | loss |
| gradient_engine | 2026-09-19 | 2.0 x 2.0 x True | 0.98 | 0.82 | 299 | -143.31 | loss |
| gradient_engine | 2026-10-09 | 2.0 x 1.5 x True | 0.98 | 0.94 | 298 | -37.54 | loss |
| gradient_engine | 2026-10-29 | 2.0 x 1.5 x True | 0.91 | 1.02 | 282 | 12.73 | marginal |
| gradient_engine | 2026-11-18 | 2.0 x 1.5 x True | 0.91 | 1.00 | 274 | 0.64 | marginal |
| gradient_engine | 2026-12-08 | 2.0 x 1.0 x True | 0.98 | 0.75 | 261 | -158.76 | loss |
| **gradient_engine total** | | | | | | | **0/6 pass -> GATE FAIL** |

