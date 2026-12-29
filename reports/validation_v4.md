# validation v4: gradient_engine (M1), walk-forward 60d/20d

Spread 0.5 per trade (median measured on ticks). Entry: smoothed gradient (SMA20 -> G4 -> SMA20, price units)
crosses above +Q70(|G|) or below -Q70(|G|) of the previous 500 bars. Exit: stop/target, or gradient back through zero if grad_exit.
Gate: OOS PF > 1.15. Only 2 OOS windows per feed.

## feed A

| test start | IS-chosen sl x rr x grad_exit | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-16 | 3.0 x 1.5 x False | 0.97 | 0.91 | 219 | -79.14 |
| 2026-11-05 | 3.0 x 2.0 x False | 0.97 | 1.00 | 186 | 4.89 |

## feed B

| test start | IS-chosen sl x rr x grad_exit | IS PF | OOS PF | OOS n | OOS net |
|---|---|---:|---:|---:|---:|
| 2026-10-31 | 3.0 x 2.0 x False | 0.92 | 1.14 | 211 | 124.71 |
| 2026-11-20 | 3.0 x 2.0 x False | 0.96 | 0.87 | 209 | -155.86 |

## Summary (gate: OOS PF > 1.15)

| feed | OOS trades | OOS net | windows > 1.15 |
|---|---:|---:|---:|
| feed A | 405 | -74.25 | 0/2 |
| feed B | 420 | -31.15 | 0/2 |

