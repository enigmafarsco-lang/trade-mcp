# Basket method on real XAUUSD ticks (Sep–Dec 2026)

Data: Dukascopy 1-second bid/ask (weekly CSV → per-month tick lists, counts as expected: 1,495,468 / 1,462,473 / 1,637,064 / 1,090,008; December is partial, ends 2026-12-20).
Execution: buy at ASK, close at BID; sell at BID, close at ASK. 100 oz per lot. One basket per side (hedge allowed).
Parameters (calibrated from amir's CSV, not tuned): base lot 0.01, add step 5 points, target 5 points beyond weighted average, multiplier 2.0, max 9 levels.

Two entry sources:
- **trader**: the first entry time and side of each of amir's real baskets (broker time − 2 h = UTC; offset chosen by matching entry prices to tick mids, median error 0.32 at +2 h versus ≥1.5 at any other offset).
- **engine**: entries from the user's vc-jooon35 per-chart CFAR engine (`presets/cfar-user/vc-jooon35.json`), run from branch `arena/fa14e785-trade-mcp`.

## Results

| Run | Baskets closed / open at end | Net $ | Gross profit $ | Gross loss $ | PF | Win % | Open floating $ | Worst floating $ |
|---|---|---|---|---|---|---|---|---|
| trader, no cap exit (9 lvl) | 361 / **1** | +46,666 | +46,666 | 0 | ∞ | 100 | **−282,417** | −408,833 |
| trader, cap exit at 9 | 1021 / 0 | −31,305 | +77,986 | −109,291 | 0.714 | 98.1 | 0 | −6,522 |
| trader, cap exit at 6 | 1039 / 0 | −3,937 | +34,012 | −37,949 | 0.896 | 94.6 | 0 | −879 |
| trader, cap exit at 4 | 1074 / 0 | −2,914 | +16,923 | −19,837 | 0.853 | 87.5 | 0 | −295 |
| engine vc35, no cap exit (9 lvl) | 24 / 0 | +3,470 | +3,470 | 0 | ∞ | 100 | 0 | −76,986 |
| engine vc35, cap exit at 6 | 28 / 0 | **+425** | +1,063 | −638 | **1.666** | 96.4 | 0 | −638 |

Engine vc35 alone (its own exits, same 28 entries): net +303, gross +2,274, gross loss −1,971, PF 1.154, win 39.3 %.

Real account (amir, position level, same period): 3,156 positions, net +55,687, gross +113,574, gross loss −57,888, PF 1.962. At basket level: 1,829 baskets, win 81.5 %.

Per-month breakdown of the no-cap run is in `results/trader_hold_cap9.json`.

## How to read this

- The **"no cap exit" row is not a profit.** Its PF of ∞ comes from closing only 361 baskets. One basket opened 2026-09-27 at about 4265 and was still open at the end (9 levels, 5.11 lots, price at 3674). Its floating loss is −282k. Without a loss exit the method has no bounded risk.
- The **cap-exit rows** are the realistic version of the rules. They show the calibrated method is **not profitable on these ticks**: PF 0.71–0.90 for trader entries. The real account's PF of 1.96 is not reproduced.
- The **engine-entry run** (cap 6) is the only positive one (PF 1.67, net +425). It rests on 28 trades, so it is not statistically meaningful.
- Real amir losers close mostly as single positions with no TP, at roughly −10 to −20 points from entry, and hold about 3.8 h. This is a loss-exit behaviour the model does not capture. Losing baskets are 339 of 1829, but most are 1-entry baskets. Only 2 of 1829 real baskets reach 9 levels, and the real maximum simultaneous exposure was 12.1 buy lots and 7.1 sell lots.

## Checks run and rejected

- Opposite-side basket closing at the same second as a loser: 0 of 339 losers (rejected as a loss-exit rule).
- Fixed points stop: losers' adverse distance spreads from −10 to −100 points (rejected).

## Caveats

- Entry trigger in "trader" mode is the trader's own choice, so it is a hindsight-quality entry. Even so, the basket management alone does not reproduce his profit.
- No spread model beyond bid/ask. No swap, no commission.
- Cap-exit variants were chosen to be consistent with the observed loser depth (max 6 levels on real losers). This is a sensitivity study, not an optimised result. A global search (per the local-optimum issue) is still pending.
