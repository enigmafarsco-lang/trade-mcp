# Diagnostics v2: exit management and entry filters, 2026-07-01 .. 2026-12-27 (UTC)

Same data and spread as reports/diagnostics_2026H2.md (measured session medians). One change at a time, except D/E which apply the review's presets. sl 1.5 ATR, rr 2. Gradient M1 excluded.

Win% counts only pnl > 0, so a breakeven exit at 0 looks like a loss there. Judge breakeven by PF and expectancy.

Loss columns: stops that never reached +0.5R (`wrong from entry`), stops that reached +1R before reversing (`reversal after +1R`), and managed stops (breakeven/trailing exits, which should be about 0 pnl).

## ema_scalp (M5)

| variant | trades | win% | PF | net | max DD | expectancy | wrong from entry (n / loss) | reversal after +1R (n / loss) | managed stops (n / pnl) | target | block PF (6x30d) |
|---|---:|---:|---:|---:|---:|---:|---|---|---|---:|---|
| A baseline | 1815 | 35.9 | 0.99 | -118.80 | 468.39 | -0.065 | 583 / -4738.4 | 307 / -2518.8 | 0 / 0.00 | 650 | 0/6 >1.15 (0.94, 1.11, 0.93, 0.91, 1.04, 0.99) |
| B breakeven 1R | 2370 | 26.0 | 0.96 | -410.28 | 866.85 | -0.173 | 774 / -6090.5 | 8 / -67.4 | 601 / 0.00 | 615 | 0/6 >1.15 (0.93, 0.98, 0.82, 0.87, 1.06, 1.08) |
| C trail 1 ATR | 2745 | 51.1 | 0.93 | -713.16 | 1014.82 | -0.260 | 900 / -7045.7 | 8 / -67.4 | 1040 / 4786.98 | 363 | 0/6 >1.15 (0.87, 0.98, 0.82, 0.91, 1.02, 1.01) |
| D filters | 1165 | 34.4 | 0.94 | -344.80 | 521.70 | -0.296 | 372 / -2973.4 | 203 / -1704.6 | 0 / 0.00 | 400 | 1/6 >1.15 (0.91, 1.07, 0.85, 0.73, 1.23, 0.82) |
| E filters + BE | 1339 | 25.6 | 0.97 | -179.39 | 439.90 | -0.134 | 425 / -3364.0 | 4 / -37.7 | 344 / 0.00 | 342 | 1/6 >1.15 (1.01, 1.15, 0.84, 0.73, 1.26, 0.78) |
| F stop entry | 1698 | 34.8 | 0.93 | -603.46 | 780.73 | -0.355 | 558 / -4519.7 | 269 / -2174.5 | 0 / 0.00 | 590 | 0/6 >1.15 (0.96, 0.98, 0.89, 0.77, 1.01, 0.97) |

## rsi2 (M15)

| variant | trades | win% | PF | net | max DD | expectancy | wrong from entry (n / loss) | reversal after +1R (n / loss) | managed stops (n / pnl) | target | block PF (6x30d) |
|---|---:|---:|---:|---:|---:|---:|---|---|---|---:|---|
| A baseline | 373 | 32.2 | 0.85 | -498.33 | 554.51 | -1.336 | 134 / -1874.5 | 50 / -640.9 | 0 / 0.00 | 120 | 1/6 >1.15 (0.71, 1.26, 0.84, 0.64, 1.12, 0.56) |
| B breakeven 1R | 413 | 24.5 | 0.85 | -441.85 | 467.63 | -1.070 | 142 / -1966.0 | 1 / -12.0 | 94 / 0.00 | 101 | 2/6 >1.15 (0.67, 1.27, 0.82, 0.50, 1.17, 0.71) |
| C trail 1 ATR | 438 | 47.5 | 0.90 | -305.50 | 475.45 | -0.697 | 151 / -2061.2 | 1 / -12.0 | 142 / 1151.55 | 66 | 1/6 >1.15 (0.91, 1.39, 0.90, 0.59, 0.89, 0.78) |
| D filters | 373 | 32.2 | 0.85 | -498.33 | 554.51 | -1.336 | 134 / -1874.5 | 50 / -640.9 | 0 / 0.00 | 120 | 1/6 >1.15 (0.71, 1.26, 0.84, 0.64, 1.12, 0.56) |
| E filters + BE | 413 | 24.5 | 0.85 | -441.85 | 467.63 | -1.070 | 142 / -1966.0 | 1 / -12.0 | 94 / 0.00 | 101 | 2/6 >1.15 (0.67, 1.27, 0.82, 0.50, 1.17, 0.71) |
| F stop entry | 208 | 35.6 | 1.03 | 58.36 | 287.34 | 0.281 | 70 / -946.1 | 29 / -330.0 | 0 / 0.00 | 74 | 3/6 >1.15 (0.69, 1.66, 1.26, 0.58, 0.76, 1.48) |

## vwap_ema (M5)

| variant | trades | win% | PF | net | max DD | expectancy | wrong from entry (n / loss) | reversal after +1R (n / loss) | managed stops (n / pnl) | target | block PF (6x30d) |
|---|---:|---:|---:|---:|---:|---:|---|---|---|---:|---|
| A baseline | 664 | 34.6 | 0.95 | -182.33 | 319.42 | -0.275 | 233 / -1826.8 | 112 / -833.8 | 0 / 0.00 | 230 | 0/6 >1.15 (0.66, 1.06, 0.99, 0.97, 1.08, 0.93) |
| B breakeven 1R | 764 | 27.0 | 1.00 | 1.29 | 164.72 | 0.002 | 261 / -2009.0 | 2 / -12.3 | 190 / 0.00 | 206 | 0/6 >1.15 (1.02, 0.99, 0.85, 1.10, 1.01, 1.03) |
| C trail 1 ATR | 782 | 52.4 | 1.02 | 45.64 | 140.30 | 0.058 | 264 / -2037.0 | 2 / -12.3 | 288 / 1234.33 | 122 | 0/6 >1.15 (0.98, 1.04, 0.87, 1.07, 1.05, 1.07) |
| D filters | 227 | 33.9 | 0.93 | -89.88 | 188.59 | -0.396 | 73 / -608.3 | 41 / -304.7 | 0 / 0.00 | 77 | 2/6 >1.15 (1.30, 0.76, 0.79, 1.43, 0.67, 0.91) |
| E filters + BE | 259 | 28.6 | 1.07 | 78.16 | 163.34 | 0.302 | 85 / -702.0 | 0 / 0.0 | 59 / 0.00 | 74 | 2/6 >1.15 (1.74, 0.79, 1.07, 2.18, 0.57, 1.05) |
| F stop entry | 601 | 35.6 | 0.97 | -88.82 | 199.03 | -0.148 | 202 / -1604.5 | 92 / -681.7 | 0 / 0.00 | 214 | 1/6 >1.15 (0.78, 1.07, 1.11, 0.95, 1.23, 0.75) |

## momentum (M5)

| variant | trades | win% | PF | net | max DD | expectancy | wrong from entry (n / loss) | reversal after +1R (n / loss) | managed stops (n / pnl) | target | block PF (6x30d) |
|---|---:|---:|---:|---:|---:|---:|---|---|---|---:|---|
| A baseline | 2099 | 34.5 | 0.94 | -735.90 | 1023.39 | -0.351 | 688 / -5760.2 | 377 / -3192.9 | 0 / 0.00 | 724 | 0/6 >1.15 (0.85, 0.94, 0.96, 0.82, 1.00, 1.04) |
| B breakeven 1R | 2603 | 25.8 | 0.96 | -462.33 | 791.18 | -0.178 | 865 / -7130.7 | 8 / -62.8 | 659 / 0.00 | 670 | 0/6 >1.15 (0.99, 1.01, 0.92, 0.71, 1.08, 1.01) |
| C trail 1 ATR | 3037 | 51.7 | 0.95 | -615.82 | 891.81 | -0.203 | 1007 / -8429.0 | 10 / -73.8 | 1162 / 5644.32 | 406 | 0/6 >1.15 (1.02, 1.07, 0.92, 0.79, 0.99, 0.90) |
| D filters | 2099 | 34.5 | 0.94 | -735.90 | 1023.39 | -0.351 | 688 / -5760.2 | 377 / -3192.9 | 0 / 0.00 | 724 | 0/6 >1.15 (0.85, 0.94, 0.96, 0.82, 1.00, 1.04) |
| E filters + BE | 2603 | 25.8 | 0.96 | -462.33 | 791.18 | -0.178 | 865 / -7130.7 | 8 / -62.8 | 659 / 0.00 | 670 | 0/6 >1.15 (0.99, 1.01, 0.92, 0.71, 1.08, 1.01) |
| F stop entry | 1893 | 33.8 | 0.91 | -953.40 | 1360.29 | -0.504 | 642 / -5351.4 | 305 / -2574.7 | 0 / 0.00 | 638 | 0/6 >1.15 (0.76, 0.97, 0.82, 0.76, 1.05, 1.11) |

## Summary: PF and net per variant (H2)

| engine | variant | trades | PF | net | wrong-from-entry n | wrong-from-entry loss |
|---|---|---:|---:|---:|---:|---:|
| ema_scalp | A baseline | 1815 | 0.99 | -118.80 | 583 | -4738.4 |
| ema_scalp | B breakeven 1R | 2370 | 0.96 | -410.28 | 774 | -6090.5 |
| ema_scalp | C trail 1 ATR | 2745 | 0.93 | -713.16 | 900 | -7045.7 |
| ema_scalp | D filters | 1165 | 0.94 | -344.80 | 372 | -2973.4 |
| ema_scalp | E filters + BE | 1339 | 0.97 | -179.39 | 425 | -3364.0 |
| ema_scalp | F stop entry | 1698 | 0.93 | -603.46 | 558 | -4519.7 |
| rsi2 | A baseline | 373 | 0.85 | -498.33 | 134 | -1874.5 |
| rsi2 | B breakeven 1R | 413 | 0.85 | -441.85 | 142 | -1966.0 |
| rsi2 | C trail 1 ATR | 438 | 0.90 | -305.50 | 151 | -2061.2 |
| rsi2 | D filters | 373 | 0.85 | -498.33 | 134 | -1874.5 |
| rsi2 | E filters + BE | 413 | 0.85 | -441.85 | 142 | -1966.0 |
| rsi2 | F stop entry | 208 | 1.03 | 58.36 | 70 | -946.1 |
| vwap_ema | A baseline | 664 | 0.95 | -182.33 | 233 | -1826.8 |
| vwap_ema | B breakeven 1R | 764 | 1.00 | 1.29 | 261 | -2009.0 |
| vwap_ema | C trail 1 ATR | 782 | 1.02 | 45.64 | 264 | -2037.0 |
| vwap_ema | D filters | 227 | 0.93 | -89.88 | 73 | -608.3 |
| vwap_ema | E filters + BE | 259 | 1.07 | 78.16 | 85 | -702.0 |
| vwap_ema | F stop entry | 601 | 0.97 | -88.82 | 202 | -1604.5 |
| momentum | A baseline | 2099 | 0.94 | -735.90 | 688 | -5760.2 |
| momentum | B breakeven 1R | 2603 | 0.96 | -462.33 | 865 | -7130.7 |
| momentum | C trail 1 ATR | 3037 | 0.95 | -615.82 | 1007 | -8429.0 |
| momentum | D filters | 2099 | 0.94 | -735.90 | 688 | -5760.2 |
| momentum | E filters + BE | 2603 | 0.96 | -462.33 | 865 | -7130.7 |
| momentum | F stop entry | 1893 | 0.91 | -953.40 | 642 | -5351.4 |

## Review claims checked against this data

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

