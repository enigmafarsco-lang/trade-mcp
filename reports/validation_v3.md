# validation v3: gradient filter and Asian sweep (walk-forward 60d/20d)

Gate (review): OOS PF > 1.15. Spread: session matrix (ASSUMED, not broker data), rollover 21:00-22:30 UTC blocked.
Only 2 OOS windows per feed; the window-share rule cannot be meaningfully tested with this sample.

## momentum (M5) - feed A

| test start | IS-chosen sl x rr x thr | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-16 | 1.5 x 2.0 x 0.2 | 1.09 | 0.92 | 173 | -75.13 |
| 2026-11-05 | 1.5 x 2.0 x 0.1 | 1.04 | 1.10 | 201 | 114.89 |

## momentum (M5) - feed B

| test start | IS-chosen sl x rr x thr | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-31 | 1.5 x 1.5 x 0.1 | 0.96 | 1.13 | 262 | 150.15 |
| 2026-11-20 | 1.5 x 3.0 x 0.2 | 1.08 | 1.16 | 166 | 181.91 |

## ema_scalp (M5) - feed A

| test start | IS-chosen sl x rr x thr | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-16 | 2.0 x 1.5 x 0.2 | 1.31 | 0.87 | 104 | -78.25 |
| 2026-11-05 | 1.5 x 3.0 x 0.2 | 1.16 | 1.06 | 93 | 41.12 |

## ema_scalp (M5) - feed B

| test start | IS-chosen sl x rr x thr | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-31 | 2.0 x 2.0 x 0.2 | 1.16 | 1.36 | 87 | 181.78 |
| 2026-11-20 | 2.0 x 3.0 x 0.2 | 1.46 | 0.78 | 73 | -166.71 |

## asian_sweep (M15) - feed A

| test start | IS-chosen sl x rr x thr | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-16 | 0.75 x 1.0 x None | 0.74 | 1.94 | 10 | 16.25 |
| 2026-11-05 | 0.75 x 1.0 x None | 0.91 | 0.54 | 5 | -10.61 |

## asian_sweep (M15) - feed B

| test start | IS-chosen sl x rr x thr | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-31 | 0.75 x 1.5 x None | 0.98 | 2.01 | 3 | 7.02 |
| 2026-11-20 | 1.5 x 2.0 x None | 0.99 | 0.00 | 7 | -104.23 |

## Summary (gate: OOS PF > 1.15)

| engine | feed | OOS trades | OOS net | windows > 1.15 |
|---|---|---:|---:|---:|
| momentum | feed A | 374 | 39.75 | 0/2 |
| momentum | feed B | 428 | 332.06 | 1/2 |
| ema_scalp | feed A | 197 | -37.13 | 0/2 |
| ema_scalp | feed B | 160 | 15.07 | 1/2 |
| asian_sweep | feed A | 15 | 5.64 | 1/2 |
| asian_sweep | feed B | 10 | -97.21 | 1/2 |

