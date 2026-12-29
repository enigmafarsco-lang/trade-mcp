# Screenshot engines, default options, 3month.csv (107999 M1 bars)

Smoke/diagnostic run. Not an out-of-sample validation. Defaults are not tuned.

| engine | spread | trades | win% | PF | net | max DD | exits |
|---|---|---:|---:|---:|---:|---:|---|
| color_pullback | measured (2026) | 1345 | 32.2 | 0.83 | -545.31 | 557.43 | signal_exit 24, stop 889, target 432 |
| color_pullback | flat 0.25 | 1324 | 33.9 | 0.97 | -91.65 | 224.35 | signal_exit 29, stop 847, target 448 |
| vwap_cross | measured (2026) | 2709 | 31.0 | 0.80 | -1275.48 | 1335.59 | signal_exit 93, stop 1778, target 838 |
| vwap_cross | flat 0.25 | 2651 | 33.5 | 0.97 | -167.28 | 517.27 | signal_exit 116, stop 1653, target 882 |
| structure_bo | measured (2026) | 2430 | 31.7 | 0.77 | -1322.76 | 1416.76 | stop 1651, target 779 |
| structure_bo | flat 0.25 | 2394 | 33.7 | 0.92 | -436.29 | 591.33 | stop 1587, target 807 |
