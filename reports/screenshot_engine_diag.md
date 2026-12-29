# Screenshot engines, 3month.csv (107999 M1 bars)

Diagnostic runs, not an out-of-sample validation. Each row changes one setting from the default.

| engine | variant | spread | trades | win% | PF | net | max DD | exits |
|---|---|---|---:|---:|---:|---:|---:|---|
| color_pullback | default (next-open, colour-flip exit) | measured 2026 | 1345 | 32.2 | 0.83 | -545.31 | 557.43 | signal_exit 24, stop 889, target 432 |
| color_pullback | default (next-open, colour-flip exit) | flat 0.25 | 1324 | 33.9 | 0.97 | -91.65 | 224.35 | signal_exit 29, stop 847, target 448 |
| color_pullback | stop entry | measured 2026 | 1166 | 30.5 | 0.79 | -594.36 | 599.25 | signal_exit 18, stop 792, target 356 |
| color_pullback | stop entry | flat 0.25 | 1130 | 33.4 | 0.96 | -104.51 | 177.35 | signal_exit 21, stop 733, target 376 |
| color_pullback | EMA20 close exit | measured 2026 | 1523 | 28.2 | 0.77 | -715.53 | 729.99 | signal_exit 446, stop 669, target 408 |
| color_pullback | EMA20 close exit | flat 0.25 | 1516 | 29.7 | 0.93 | -202.62 | 276.51 | signal_exit 488, stop 607, target 421 |
| color_pullback | stop + EMA20 exit (earlier default) | measured 2026 | 1263 | 27.6 | 0.72 | -775.47 | 782.47 | signal_exit 266, stop 665, target 332 |
| color_pullback | stop + EMA20 exit (earlier default) | flat 0.25 | 1240 | 30.1 | 0.90 | -247.52 | 259.72 | signal_exit 302, stop 586, target 352 |
| color_pullback | no signal exit (stop/target only) | measured 2026 | 1345 | 32.6 | 0.83 | -526.32 | 550.27 | stop 907, target 438 |
| color_pullback | no signal exit (stop/target only) | flat 0.25 | 1324 | 34.3 | 0.97 | -77.06 | 232.37 | stop 870, target 454 |
| color_pullback | High 2 (2nd pullback) | measured 2026 | 876 | 32.1 | 0.84 | -333.00 | 369.75 | signal_exit 16, stop 579, target 281 |
| color_pullback | High 2 (2nd pullback) | flat 0.25 | 862 | 34.3 | 1.00 | 7.55 | 87.25 | signal_exit 19, stop 547, target 296 |
| vwap_cross | default (VWAP 22:00 anchor, close-through exit) | measured 2026 | 2709 | 31.0 | 0.80 | -1275.48 | 1335.59 | signal_exit 93, stop 1778, target 838 |
| vwap_cross | default (VWAP 22:00 anchor, close-through exit) | flat 0.25 | 2651 | 33.5 | 0.97 | -167.28 | 517.27 | signal_exit 116, stop 1653, target 882 |
| structure_bo | default (next-open, colour-flip exit, all patterns) | measured 2026 | 3296 | 30.7 | 0.71 | -2005.08 | 2057.71 | signal_exit 645, stop 1842, target 809 |
| structure_bo | default (next-open, colour-flip exit, all patterns) | flat 0.25 | 3261 | 34.5 | 0.88 | -753.89 | 840.53 | signal_exit 684, stop 1731, target 846 |
| structure_bo | stop entry | measured 2026 | 2495 | 28.4 | 0.62 | -2113.37 | 2163.56 | signal_exit 298, stop 1575, target 622 |
| structure_bo | stop entry | flat 0.25 | 2443 | 32.5 | 0.81 | -948.57 | 1031.82 | signal_exit 320, stop 1449, target 674 |
| structure_bo | EMA20 close exit | measured 2026 | 3288 | 29.6 | 0.72 | -1900.58 | 1938.25 | signal_exit 722, stop 1694, target 872 |
| structure_bo | EMA20 close exit | flat 0.25 | 3262 | 32.6 | 0.89 | -684.53 | 747.81 | signal_exit 782, stop 1573, target 907 |
| structure_bo | no signal exit (stop/target only) | measured 2026 | 3034 | 31.3 | 0.77 | -1652.56 | 1732.21 | stop 2075, target 959 |
| structure_bo | no signal exit (stop/target only) | flat 0.25 | 2983 | 33.7 | 0.92 | -496.56 | 624.44 | stop 1979, target 1004 |
| structure_bo | no DB/DT | measured 2026 | 2541 | 30.7 | 0.73 | -1524.55 | 1593.28 | signal_exit 291, stop 1554, target 696 |
| structure_bo | no DB/DT | flat 0.25 | 2506 | 34.1 | 0.90 | -521.73 | 651.98 | signal_exit 310, stop 1470, target 726 |
| structure_bo | no wedge | measured 2026 | 3273 | 30.9 | 0.71 | -1965.68 | 2018.31 | signal_exit 626, stop 1837, target 810 |
| structure_bo | no wedge | flat 0.25 | 3239 | 34.6 | 0.88 | -727.19 | 813.83 | signal_exit 664, stop 1728, target 847 |
| structure_bo | no BCH filter | measured 2026 | 3392 | 30.4 | 0.70 | -2097.11 | 2147.82 | signal_exit 730, stop 1856, target 806 |
| structure_bo | no BCH filter | flat 0.25 | 3356 | 34.5 | 0.87 | -809.32 | 883.94 | signal_exit 771, stop 1742, target 843 |
| structure_bo | no ioi | measured 2026 | 3137 | 31.0 | 0.71 | -1867.69 | 1930.97 | signal_exit 642, stop 1727, target 768 |
| structure_bo | no ioi | flat 0.25 | 3103 | 34.8 | 0.88 | -691.89 | 778.93 | signal_exit 678, stop 1626, target 799 |
| structure_bo | no measured-move target | measured 2026 | 3308 | 29.8 | 0.71 | -2092.87 | 2129.66 | signal_exit 625, stop 1895, target 788 |
| structure_bo | no measured-move target | flat 0.25 | 3284 | 33.3 | 0.86 | -887.70 | 946.04 | signal_exit 657, stop 1794, target 833 |
