# Blind out-of-sample test on calendar 2025 (UTC)

Same configurations as the H2-2026 diagnostics; no parameter was changed after seeing 2025.
Decision rule: PASS needs PF > 1.10 and at least 7 of 12 months positive. ARCHIVE needs PF < 1.00.

## Spread: measured25 (2025 medians, primary)

| engine | config | trades | win% | PF | net | max DD | expectancy | positive months | verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| ema_scalp | A defaults | 3641 | 34.6 | 0.91 | -1154.13 | 1273.42 | -0.317 | 3/12 | ARCHIVE |
| ema_scalp | D review filters | 2198 | 34.0 | 0.88 | -1027.44 | 1086.44 | -0.467 | 1/12 | ARCHIVE |
| ema_scalp | D + BE 1R | 2508 | 23.4 | 0.79 | -1601.68 | 1637.07 | -0.639 | 0/12 | ARCHIVE |
| rsi2 | A defaults | 734 | 35.3 | 0.95 | -235.22 | 516.37 | -0.320 | 5/12 | ARCHIVE |
| vwap_ema | A defaults | 1361 | 34.1 | 0.88 | -562.34 | 853.03 | -0.413 | 4/12 | ARCHIVE |
| vwap_ema | D review filters | 522 | 29.7 | 0.80 | -399.58 | 514.80 | -0.765 | 4/12 | ARCHIVE |
| vwap_ema | D + BE 1R | 608 | 21.4 | 0.82 | -291.44 | 464.91 | -0.479 | 1/12 | ARCHIVE |
| momentum | A defaults | 3683 | 33.6 | 0.87 | -2076.19 | 2175.22 | -0.564 | 0/12 | ARCHIVE |

## Spread: flat 0.25 (review figure)

| engine | config | trades | win% | PF | net | max DD | expectancy | positive months | verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| ema_scalp | A defaults | 3686 | 34.5 | 1.00 | -33.87 | 454.24 | -0.009 | 5/12 | ARCHIVE |
| ema_scalp | D review filters | 2473 | 33.6 | 0.95 | -458.39 | 593.12 | -0.185 | 5/12 | ARCHIVE |
| ema_scalp | D + BE 1R | 2809 | 24.6 | 0.88 | -905.26 | 1018.77 | -0.322 | 2/12 | ARCHIVE |
| rsi2 | A defaults | 741 | 35.5 | 1.01 | 59.58 | 454.88 | 0.080 | 6/12 | not approved |
| vwap_ema | A defaults | 1376 | 34.1 | 0.98 | -70.51 | 442.88 | -0.051 | 5/12 | ARCHIVE |
| vwap_ema | D review filters | 522 | 29.7 | 0.88 | -234.10 | 394.66 | -0.448 | 5/12 | ARCHIVE |
| vwap_ema | D + BE 1R | 606 | 22.1 | 0.94 | -90.45 | 352.75 | -0.149 | 3/12 | ARCHIVE |
| momentum | A defaults | 3742 | 33.6 | 0.94 | -905.15 | 1055.69 | -0.242 | 2/12 | ARCHIVE |

## Spread: measured (2026 medians)

| engine | config | trades | win% | PF | net | max DD | expectancy | positive months | verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| ema_scalp | A defaults | 3641 | 34.6 | 0.90 | -1332.26 | 1413.59 | -0.366 | 2/12 | ARCHIVE |
| ema_scalp | D review filters | 2153 | 34.0 | 0.87 | -1117.36 | 1170.44 | -0.519 | 1/12 | ARCHIVE |
| ema_scalp | D + BE 1R | 2459 | 23.4 | 0.78 | -1654.12 | 1688.47 | -0.673 | 0/12 | ARCHIVE |
| rsi2 | A defaults | 734 | 35.3 | 0.94 | -272.19 | 522.73 | -0.371 | 5/12 | ARCHIVE |
| vwap_ema | A defaults | 1361 | 34.1 | 0.87 | -644.10 | 917.84 | -0.473 | 4/12 | ARCHIVE |
| vwap_ema | D review filters | 522 | 29.7 | 0.80 | -409.34 | 521.50 | -0.784 | 4/12 | ARCHIVE |
| vwap_ema | D + BE 1R | 608 | 21.4 | 0.81 | -299.49 | 470.40 | -0.493 | 1/12 | ARCHIVE |
| momentum | A defaults | 3683 | 33.6 | 0.86 | -2253.64 | 2348.70 | -0.612 | 0/12 | ARCHIVE |

## Monthly net, primary spread (measured25)

- **ema_scalp / A defaults**: 01 -41.5, 02 -152.2, 03 -218.7, 04 -45.6, 05 +15.5, 06 -161.0, 07 -176.2, 08 -345.3, 09 +34.3, 10 +306.4, 11 -242.0, 12 -127.9
- **ema_scalp / D review filters**: 01 -3.2, 02 -30.2, 03 -210.3, 04 -62.8, 05 +33.9, 06 -82.7, 07 -125.8, 08 -181.3, 09 -82.5, 10 -42.0, 11 -132.6, 12 -107.8
- **ema_scalp / D + BE 1R**: 01 -77.0, 02 -61.4, 03 -162.7, 04 -93.4, 05 -0.6, 06 -83.7, 07 -245.1, 08 -157.8, 09 -173.7, 10 -255.7, 11 -201.9, 12 -88.6
- **rsi2 / A defaults**: 01 -38.3, 02 -29.1, 03 +55.2, 04 +20.9, 05 -62.1, 06 +25.7, 07 -79.9, 08 -2.1, 09 +64.6, 10 -45.8, 11 +12.3, 12 -156.5
- **vwap_ema / A defaults**: 01 -53.4, 02 -46.8, 03 -81.9, 04 -63.2, 05 -62.4, 06 +23.6, 07 -116.6, 08 -239.5, 09 +14.8, 10 -90.7, 11 +17.7, 12 +136.2
- **vwap_ema / D review filters**: 01 -28.6, 02 -82.6, 03 -34.6, 04 -104.8, 05 +11.6, 06 -41.6, 07 +2.9, 08 -155.3, 09 -17.0, 10 +36.1, 11 +22.9, 12 -8.6
- **vwap_ema / D + BE 1R**: 01 -44.0, 02 -58.4, 03 -5.9, 04 -138.2, 05 -20.4, 06 -22.7, 07 -26.9, 08 -57.4, 09 -42.0, 10 -5.7, 11 +152.1, 12 -21.9
- **momentum / A defaults**: 01 -58.0, 02 -121.5, 03 -237.1, 04 -273.5, 05 -98.4, 06 -115.4, 07 -238.0, 08 -209.5, 09 -191.5, 10 -103.3, 11 -332.3, 12 -97.6

## Summary (primary spread)

| engine | config | PF | net | positive months | verdict |
|---|---|---:|---:|---:|---|
| ema_scalp | A defaults | 0.91 | -1154.13 | 3/12 | ARCHIVE |
| ema_scalp | D review filters | 0.88 | -1027.44 | 1/12 | ARCHIVE |
| ema_scalp | D + BE 1R | 0.79 | -1601.68 | 0/12 | ARCHIVE |
| rsi2 | A defaults | 0.95 | -235.22 | 5/12 | ARCHIVE |
| vwap_ema | A defaults | 0.88 | -562.34 | 4/12 | ARCHIVE |
| vwap_ema | D review filters | 0.80 | -399.58 | 4/12 | ARCHIVE |
| vwap_ema | D + BE 1R | 0.82 | -291.44 | 1/12 | ARCHIVE |
| momentum | A defaults | 0.87 | -2076.19 | 0/12 | ARCHIVE |

