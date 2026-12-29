# vwap_ema: stricter validation (v2)

Assumptions: spread matrix (07-17 0.25, 17-22 0.30, 22-07 0.50), rollover 21:00-22:30 UTC blocked,
all unverified against broker data. Spread is per trade at entry bar hour. Not financial advice.

## 1. Full-sample metrics per variant

| feed | variant | trades | win % | net | PF | max DD |
|---|---|---:|---:|---:|---:|---:|
| feed A | A. plain (00:00 anchor, flat 0.25) | 406 | 38.67 | 367.61 | 1.19 | 158.7 |
| feed A | B. anchor 22:00 UTC | 408 | 34.07 | -24.14 | 0.99 | 187.53 |
| feed A | C. B + rollover block + session spread | 405 | 34.32 | -70.72 | 0.97 | 220.01 |
| feed A | D. C + EMA200(M15) bias | 281 | 35.59 | -19.96 | 0.99 | 256.88 |
| feed B | A. plain (00:00 anchor, flat 0.25) | 447 | 36.91 | 288.03 | 1.14 | 123.3 |
| feed B | B. anchor 22:00 UTC | 445 | 35.51 | 195.80 | 1.10 | 100.17 |
| feed B | C. B + rollover block + session spread | 422 | 36.49 | 185.09 | 1.09 | 105.23 |
| feed B | D. C + EMA200(M15) bias | 287 | 34.84 | -116.69 | 0.92 | 158.68 |

## 2. Walk-forward, 60 days train / 20 days test, step 20 (review protocol)

Note: the sample spans about 110 days, so there are only 2 OOS windows. The '>60% of windows' rule cannot be meaningfully tested here.

### feed A - A. plain (00:00 anchor, flat 0.25)

| test start | params | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-16 | 2.0 x 1.5 | 1.22 | 0.94 | 69 | -21.76 |
| 2026-11-05 | 1.75 x 1.5 | 1.23 | 1.72 | 60 | 194.96 |

### feed A - D. C + EMA200(M15) bias

| test start | params | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-16 | 2.0 x 3.0 | 1.14 | 0.80 | 34 | -47.74 |
| 2026-11-05 | 1.0 x 2.0 | 1.04 | 0.76 | 77 | -72.41 |

### feed B - A. plain (00:00 anchor, flat 0.25)

| test start | params | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-31 | 2.0 x 1.5 | 1.15 | 1.16 | 62 | 50.17 |
| 2026-11-20 | 2.0 x 1.5 | 1.15 | 1.66 | 73 | 287.62 |

### feed B - D. C + EMA200(M15) bias

| test start | params | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-31 | 1.0 x 2.0 | 1.08 | 0.63 | 76 | -104.63 |
| 2026-11-20 | 2.5 x 3.0 | 1.10 | 0.57 | 40 | -226.94 |

## 3. Unseen segment: feed B from 2026-12-05 (after the original analysis window), fixed params 1.5 x 2.0

| variant | trades | win % | net | PF |
|---|---:|---:|---:|---:|
| A. plain (00:00 anchor, flat 0.25) | 68 | 32.35 | -48.26 | 0.88 |
| B. anchor 22:00 UTC | 62 | 37.10 | 33.50 | 1.10 |
| C. B + rollover block + session spread | 62 | 37.10 | 24.55 | 1.07 |
| D. C + EMA200(M15) bias | 44 | 31.82 | -55.21 | 0.80 |

