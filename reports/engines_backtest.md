# XAUUSD engine backtest (offline)

Data: `3month.csv` - 107,999 M1 bars, UTC 1786964400 to 1796393880. Spread charged per trade: 0.25.
Fill: next bar open. Stop first if both touched in one bar. ATR(14) stop 1.5x, target 2R.
Not financial advice. Not a live-trading result.

## All-hours, default timeframe per engine

| engine | TF | trades | win % | net pts | avg pts | PF | max DD pts |
|---|---|---:|---:|---:|---:|---:|---:|
| ema_scalp | M5 | 1137 | 35.36 | 351.5 | 0.309 | 1.06 | 310.51 |
| rsi2 | M15 | 229 | 37.55 | 182.15 | 0.795 | 1.094 | 260.0 |
| vwap_ema | M5 | 406 | 38.67 | 367.61 | 0.905 | 1.194 | 158.7 |
| momentum | M5 | 1264 | 34.57 | 167.58 | 0.133 | 1.025 | 343.33 |

## Monthly breakdown

### ema_scalp (M5) by entry month

| month | trades | win % | net pts |
|---|---:|---:|---:|
| 2026-08 | 138 | 39.1 | 258.3 |
| 2026-09 | 336 | 36.9 | 106.19 |
| 2026-10 | 308 | 32.8 | -119.64 |
| 2026-11 | 307 | 33.9 | 90.79 |
| 2026-12 | 48 | 39.6 | 15.86 |

### rsi2 (M15) by entry month

| month | trades | win % | net pts |
|---|---:|---:|---:|
| 2026-08 | 23 | 47.8 | 137.37 |
| 2026-09 | 64 | 32.8 | -60.15 |
| 2026-10 | 65 | 36.9 | 57.33 |
| 2026-11 | 64 | 39.1 | 40.89 |
| 2026-12 | 13 | 38.5 | 6.71 |

### vwap_ema (M5) by entry month

| month | trades | win % | net pts |
|---|---:|---:|---:|
| 2026-08 | 51 | 39.2 | 31.15 |
| 2026-09 | 112 | 36.6 | 34.28 |
| 2026-10 | 118 | 39.0 | 96.22 |
| 2026-11 | 108 | 38.9 | 146.51 |
| 2026-12 | 17 | 47.1 | 59.45 |

### momentum (M5) by entry month

| month | trades | win % | net pts |
|---|---:|---:|---:|
| 2026-08 | 171 | 33.3 | 42.64 |
| 2026-09 | 355 | 36.3 | 86.36 |
| 2026-10 | 338 | 31.7 | -187.02 |
| 2026-11 | 323 | 35.3 | 149.68 |
| 2026-12 | 77 | 39.0 | 75.92 |

## London + New York session only (07:00-20:00 UTC)

| engine | TF | trades | win % | net pts | PF |
|---|---|---:|---:|---:|---:|
| ema_scalp | M5 | 701 | 34.24 | 66.47 | 1.017 |
| rsi2 | M15 | 141 | 37.59 | 95.12 | 1.078 |
| vwap_ema | M5 | 171 | 36.26 | 78.34 | 1.087 |
| momentum | M5 | 783 | 34.1 | 68.65 | 1.016 |
