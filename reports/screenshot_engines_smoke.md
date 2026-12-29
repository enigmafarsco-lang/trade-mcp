# Screenshot engines, default options, 3month.csv (107999 M1 bars)

Smoke/diagnostic run. Not an out-of-sample validation. Defaults are not tuned.

| engine | spread | trades | win% | PF | net | max DD | exits |
|---|---|---:|---:|---:|---:|---:|---|
| color_pullback | measured (2026) | 1345 | 32.2 | 0.83 | -545.31 | 557.43 | signal_exit 24, stop 889, target 432 |
| color_pullback | flat 0.25 | 1324 | 33.9 | 0.97 | -91.65 | 224.35 | signal_exit 29, stop 847, target 448 |
| vwap_cross | measured (2026) | 2709 | 31.0 | 0.80 | -1275.48 | 1335.59 | signal_exit 93, stop 1778, target 838 |
| vwap_cross | flat 0.25 | 2651 | 33.5 | 0.97 | -167.28 | 517.27 | signal_exit 116, stop 1653, target 882 |
| structure_bo | measured (2026) | 2266 | 30.0 | 0.75 | -1382.77 | 1415.01 | stop 1587, target 679 |
| structure_bo | flat 0.25 | 2236 | 31.9 | 0.89 | -569.59 | 692.79 | stop 1522, target 714 |
