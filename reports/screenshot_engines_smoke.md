# Screenshot engines, 3month.csv (107999 M1 bars)

Diagnostic runs, not an out-of-sample validation. Each row changes one setting from the default.

| engine | variant | spread | trades | win% | PF | net | max DD | exits |
|---|---|---|---:|---:|---:|---:|---:|---|
| color_pullback | default (stop entry, EMA20 exit) | measured 2026 | 1263 | 27.6 | 0.72 | -775.47 | 782.47 | signal_exit 266, stop 665, target 332 |
| color_pullback | default (stop entry, EMA20 exit) | flat 0.25 | 1240 | 30.1 | 0.90 | -247.52 | 259.72 | signal_exit 302, stop 586, target 352 |
| color_pullback | next-open entry | measured 2026 | 1523 | 28.2 | 0.77 | -715.53 | 729.99 | signal_exit 446, stop 669, target 408 |
| color_pullback | next-open entry | flat 0.25 | 1516 | 29.7 | 0.93 | -202.62 | 276.51 | signal_exit 488, stop 607, target 421 |
| color_pullback | colour-flip exit | measured 2026 | 1166 | 30.5 | 0.79 | -594.36 | 599.25 | signal_exit 18, stop 792, target 356 |
| color_pullback | colour-flip exit | flat 0.25 | 1130 | 33.4 | 0.96 | -104.51 | 177.35 | signal_exit 21, stop 733, target 376 |
| color_pullback | High 2 (2nd pullback) | measured 2026 | 830 | 27.9 | 0.76 | -438.25 | 474.22 | signal_exit 191, stop 419, target 220 |
| color_pullback | High 2 (2nd pullback) | flat 0.25 | 815 | 30.1 | 0.93 | -108.40 | 148.80 | signal_exit 219, stop 364, target 232 |
| vwap_cross | default (VWAP 22:00 anchor, close-through exit) | measured 2026 | 2709 | 31.0 | 0.80 | -1275.48 | 1335.59 | signal_exit 93, stop 1778, target 838 |
| vwap_cross | default (VWAP 22:00 anchor, close-through exit) | flat 0.25 | 2651 | 33.5 | 0.97 | -167.28 | 517.27 | signal_exit 116, stop 1653, target 882 |
| structure_bo | default (stop entry, EMA20 exit, all patterns) | measured 2026 | 2505 | 28.2 | 0.62 | -2187.47 | 2225.97 | signal_exit 287, stop 1555, target 663 |
| structure_bo | default (stop entry, EMA20 exit, all patterns) | flat 0.25 | 2454 | 31.3 | 0.79 | -1038.01 | 1109.31 | signal_exit 334, stop 1407, target 713 |
| structure_bo | next-open entry | measured 2026 | 3288 | 29.6 | 0.72 | -1900.58 | 1938.25 | signal_exit 722, stop 1694, target 872 |
| structure_bo | next-open entry | flat 0.25 | 3262 | 32.6 | 0.89 | -684.53 | 747.81 | signal_exit 782, stop 1573, target 907 |
| structure_bo | no DB/DT | measured 2026 | 2173 | 29.6 | 0.62 | -1846.75 | 1881.39 | signal_exit 213, stop 1355, target 605 |
| structure_bo | no DB/DT | flat 0.25 | 2132 | 32.6 | 0.80 | -882.71 | 963.05 | signal_exit 251, stop 1233, target 648 |
| structure_bo | no wedge | measured 2026 | 2495 | 28.3 | 0.62 | -2159.62 | 2198.12 | signal_exit 283, stop 1549, target 663 |
| structure_bo | no wedge | flat 0.25 | 2444 | 31.5 | 0.80 | -1012.44 | 1083.74 | signal_exit 330, stop 1401, target 713 |
| structure_bo | no BCH filter | measured 2026 | 2536 | 28.0 | 0.61 | -2220.03 | 2252.54 | signal_exit 310, stop 1562, target 664 |
| structure_bo | no BCH filter | flat 0.25 | 2485 | 31.1 | 0.79 | -1058.01 | 1128.47 | signal_exit 361, stop 1411, target 713 |
| structure_bo | no ioi | measured 2026 | 2296 | 29.0 | 0.63 | -1936.00 | 1966.90 | signal_exit 235, stop 1436, target 625 |
| structure_bo | no ioi | flat 0.25 | 2249 | 32.1 | 0.81 | -869.98 | 952.58 | signal_exit 279, stop 1298, target 672 |
| structure_bo | no measured-move target | measured 2026 | 2499 | 25.5 | 0.63 | -2180.93 | 2217.66 | signal_exit 287, stop 1604, target 608 |
| structure_bo | no measured-move target | flat 0.25 | 2452 | 28.6 | 0.79 | -1075.96 | 1161.42 | signal_exit 332, stop 1460, target 660 |
| structure_bo | colour-flip exit | measured 2026 | 2398 | 29.0 | 0.67 | -1933.43 | 2000.15 | stop 1697, target 701 |
| structure_bo | colour-flip exit | flat 0.25 | 2342 | 32.5 | 0.85 | -778.81 | 878.73 | stop 1579, target 763 |
