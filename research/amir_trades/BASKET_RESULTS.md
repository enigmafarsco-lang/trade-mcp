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

## Exit-rule analysis (real positions)

Confirmed:
- Take-profit at **+5 points** from the entry (singles) and from the weighted average (groups). Single positions spike at exactly +5 pts (215 positions, against ~50 in each neighbouring bin). Market-closed groups cluster at +3…+7 pts (68 of 202 in that band; median +4.7).

Not explained (losing exits, 257 singles and some groups):
- Hold time is spread out (median ~200 min, no time rule).
- Losses are spread from −1 to −15 points (no fixed stop).
- Rejected: opposite-side open within 60 s / 5 min / 30 min (same base rate as winners); same-side target-hit within 5 min or 30 min (0 coupling); a fixed points stop; a batch-close rule on any group.

## Global grid search (192 points, exhaustive; step ∈ {3,5,8,10}, target ∈ {3,5,8}, multiplier ∈ {1.5,2}, levels ∈ {3,4,6,9}, cap exit on/off)

Split by time: TRAIN = baskets opened Sep–Oct, TEST = Nov–Dec. Selection on TRAIN only: net including open floating P&L, among configs whose worst floating loss stays within amir's real max drawdown (−8,110). Full table: `results/global_search.json` (trader entries) and `results/global_search_engine.json` (engine entries).

| Entry source | Chosen on TRAIN | TRAIN net | TEST net | TEST PF |
|---|---|---|---|---|
| trader | step 5, target 8, mult 2, 9 levels, cap exit | +15,488 | **−26,214** | 0.78 |
| engine vc35 | step 3, target 8, mult 2, 6 levels, cap exit | +1,053 (n=10) | **−2,078** (n=18) | 0.30 |

- Trader entries: 96 of 192 configs are negative on TEST. Only 2 configs are profitable in both halves within the risk limit: step 5 / target 3 / mult 2 / 9 levels / cap (TEST net +10,928, PF 1.91, worst −6,513) and step 3 / target 8 / mult 2 / 9 levels / cap (TEST +5,948, PF 1.04).
- Engine entries: 74 configs are profitable in both halves within the risk limit, but the samples are 10 and 18 trades. That is too few to rank configurations reliably.
- A train-best selection does **not** hold on TEST in either case. Any config picked from this grid is fitted to the in-sample period, so these results are not evidence of a robust edge.

## Loser path analysis (tick paths, 257 losing singles)

- Median drawdown before close: **−24.5 pts** (MAE). Median close: **−6 pts**. Losers were held a median of 198 min; winners 27 min.
- **71 of 257 losers touched +5 pts before they closed.** A +5 target was available and was not taken. Winners by contrast close at +5 (confirmed).
- Exit level tracks drawdown depth (corr 0.90) and hold time (corr −0.73). Long holds (> 6 h) exit at a median −21 pts.
- Rebound rule (close at first tick that rebounds R points off the trough): R = 1…40 tested; best match 5 of 257 (1.9 %). **Rejected.**
- Earlier rejects (see above): reversal, same-side target sweep, fixed stop, batch closes, time rule.

Conclusion: the winning side is a rule (+5 target). The losing side is not reproduced by any price or time rule tested here. The pattern (holding through +5, long holds, exits near breakeven after deep drawdowns) is consistent with discretionary closes. This cannot be decided from prices alone.
