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

---

## CORRECTION: broker time offset was wrong for Sep–Oct (supersedes earlier numbers)

The broker server clock follows US DST. It is **UTC+3 until 2026-10-31 and UTC+2 from 2026-11-02**.
Earlier runs used a single +2 offset for the whole period. That misaligned every September–October
trade by one hour, so the following earlier results are **superseded**:

- the "loser path analysis" rebound rejection (5/257, 1.9%, `test_rebound_rule.py`);
- the old trader-entry basket runs and the old global grid (TRAIN picks and their TRAIN numbers);
- the exit-rule search that reported "no rule found".

Fix: `load_trades.broker_to_utc_epoch` (DST-aware). Verified by `check_offset.py`: the median
|tick mid − broker entry| is 0.13–0.15 points in every month. The old +2 offset gave 9–13 points in Sep–Oct.
The engine (fa14e785) runs read ticks directly and were not affected.

### Loss exit: rebound off the trough (now real, but partial)

Rule (buy; sell mirrored): track the trough (lowest bid since entry); close when price ≥ trough + R
while the basket is in loss.

Time-window test (`validate_rebound_rule.py`, 257 losing singles, cyclic-shift null):

| R | match ±120 s | null ±120 s | Sep–Oct | Nov–Dec |
|---|---|---|---|---|
| 15 | 61 | 25 | 48 | 13 |
| 16 | 72 | 37 | 49 | 23 |
| 17 | 76 | 47 | 45 | 31 |
| 18 | 75 | 50 | 47 | 28 |
| 19 | 65 | 44 | 37 | 28 |

Price test (`validate_rebound_price.py`, real close within 0.5 pt of trough+R, vs null):
R=17 real 24 vs null 6; R=18 19 vs 5; R=19 24 vs 8; R=15 22 vs 11. The lift is in both halves.
Conclusion: about 10% of the losing exits follow a ~15–19 pt rebound off the trough. The
remaining losers are not explained by this rule.

### Corrected basket runs (trader entries, Sep–Dec ticks, 1 entry per side)

| variant | closed | open at end | net closed | net incl. open | PF | win % | worst floating | exits target/cap/rebound |
|---|---|---|---|---|---|---|---|---|
| hold, 9 lvl (no exit) | 426 | 1 | +60,273 | −224,883 | ∞ | 100 | −411,572 | 426/0/0 (invalid) |
| cap 9 | 1142 | 0 | −4,662 | −4,662 | 0.955 | 98.4 | −6,706 | 1124/18/0 |
| cap 6 | 1159 | 0 | −7,502 | −7,502 | 0.837 | 94.1 | −1,009 | 1091/68/0 |
| cap 4 | 1198 | 0 | −3,751 | −3,751 | 0.838 | 86.8 | −295 | 1040/158/0 |
| rebound 15, 9 lvl | 1132 | 0 | −31,564 | −31,564 | 0.769 | 98.7 | −46,749 | 1117/0/0 |
| rebound 17, 9 lvl | 1131 | 0 | −26,255 | −26,255 | 0.804 | 98.8 | −46,749 | 1117/0/0 |
| rebound 19, 9 lvl | 1129 | 0 | −43,694 | −43,694 | 0.714 | 98.8 | −46,749 | 1116/0/0 |
| rebound 17 + cap 9 | 1142 | 0 | −4,662 | −4,662 | 0.955 | 98.4 | −6,706 | 1124/18/0 (cap binds first) |

The rebound exit is not profitable on its own in this basket model. Its losers are too deep.
Add spacing is not the cause: the trader's adds sit a median of 5.0 points from the previous entry
(4–5 pt mode), matching step 5. The gap is in when the losing basket is closed.

### Corrected global grid (trader entries, 192 points)

`results/global_search.json`. TRAIN = 2026-09-01…10-31, TEST = 11-01…12-20 (UTC). Net includes open floating P&L. Risk limit −8,110.

- Configs positive in both halves: 10. Of these, within the risk limit in both halves: **1**.
- That one config is step 5, target 3, mult 2, 9 levels, cap on: TRAIN +2,448 (PF 1.13, worst −6,706), TEST +10,928 (PF 1.91, worst −6,513). Its TRAIN fell from +15,304 (the wrong-offset run) to +2,448.
- The TRAIN-selected config (step 8, target 8, mult 1.5, 9 levels, no cap) gives TRAIN +11,765, but **TEST −21,279 incl. open floating, risk breached**. Selection by TRAIN does not hold.
- 95 of 192 negative on TEST; 148 of 192 negative on TRAIN.

Verdict: no configuration is robust on two months. The single both-halves winner is sensitive to a one-hour
offset error and is not a result to trade on. The loss-exit problem is partly solved (rebound, ~10% of losers) but the
basket is still net negative when all losers are modelled.

### Not done in this pass

- Engine-entry basket grid was not rerun. Its entries come from the fa14e785 engine on its own tick
  data, so the offset fix does not change them. Earlier engine grid result stands.
- The final integration (engine entries feeding the basket, or basket as a strategy on `replay_tick_stream`)
  is not implemented.

---

## Round 2: all loss-exit variants × full grid (768 points, both entry sources)

Grid = previous 192 × rebound ∈ {none, 15, 17, 19}. Same TRAIN (Sep–Oct) / TEST (Nov–Dec) split, same net-incl-open and risk limit −8,110.
Files: `results/global_search_rebound_trader.json`, `results/global_search_rebound_engine.json`.

**Trader entries (≈1,140 closed baskets per split)**
- both halves positive: 18 of 768; both positive and within risk limit: 5.
- rebound configs: 56 of 576 positive on TEST (none-rebound: 97 of 192).
- TRAIN pick (no rebound, cap off, step 8/target 8/mult 1.5/9 lvl): TRAIN +11,765, **TEST −21,279, risk breached → rejected.**
- Best both-halves, risk-OK config: step 5 / target 3 / mult 2 / 9 lvl / cap on (rebound changes nothing here): TRAIN +2,448 (PF 1.13, worst −6,706), TEST +10,928 (PF 1.91, worst −6,513).
- Lowest-risk both-halves config: step 8 / target 8 / mult 1.5 / 9 lvl / cap on / **rebound 15**: TRAIN +1,178 (PF 1.19, worst −1,750), TEST +2,899 (PF 1.55, worst −1,882). Small edge, two months only.

**Engine entries (fa14e785 vc-jooon35; 10 TRAIN and 18 TEST baskets — too few to rank)**
- both halves positive: 285 of 768; within risk limit: 262 (many are the same basket set, so this is not 262 independent results).
- Best by min(TRAIN, TEST): step 3 / target 8 / mult 2 / 9 lvl / cap on: TRAIN +1,053 (n=10, worst −343), TEST +6,046 (n=18, worst −3,369). Rebound does not change the result.
- TRAIN pick (step 3/target 8/mult 2/6 lvl/cap): TEST −2,078 → rejected.

**Verdict:** No configuration passes out of sample with a robust edge. Candidates that are positive in both halves within risk are all small and rest on 10–20 baskets (engine) or on one 2-month window (trader). Rebound helps the worst-loss tail (worst floating drops from −6.7k to −1.9k in the low-risk trader config) but not the net. The loss-exit problem is partly explained (rebound ≈10% of losers); the basket is not yet a profitable strategy.

---

## PF correction (open-inclusive)

Earlier PF in the result JSON ignored open baskets. Many "PF = ∞" rows (no cap, few levels) had open losing baskets, so PF was overstated. `full_stats` now reports `profit_factor` including open floating P&L and keeps `profit_factor_closed_only`. Existing JSON files still carry the closed-only value; recompute from `gross_profit`, `gross_loss`, `open_floating_usd` where needed.

Best both-halves PF after correction (trader entries, risk OK, ≥30 closed baskets per half):
- step 8 / target 8 / mult 1.5 / 9 lvl / cap / rebound 15: TRAIN PF 1.19 (net +1,178), TEST PF 1.55 (net +2,899).
- step 5 / target 3 / mult 2 / 9 lvl / cap: TRAIN PF 1.13 (net +2,448), TEST PF 1.90 (net +10,928).
Engine entries: none with PF > 1 in both halves with ≥30 baskets.

Raising PF further by searching more would be fitting the same two months again. Not done.

---

## Overfit on Sep–Oct, test on Nov (month 3), Dec as second holdout

`monthly_search.py`: full 768-point grid (trader entries), per-month stats. Selection uses Sep+Oct only; Nov and Dec were not used for choosing. Data: `results/monthly_search_trader.json`.

Selection rules: TRAIN = Sep+Oct combined (PF open-inclusive, risk worst floating ≥ −8,110, ≥30 closed baskets).
- Max TRAIN PF without the finite-PF filter is ∞ for 645 configs. These hold losers without closing them (no closed losses), so PF is meaningless. Nov for the top PF-∞ pick: net −27,278, worst −47,311. Rejected.
- With finite PF only:
  - Best TRAIN PF 1.56 (step 5 / target 8 / mult 2 / 4 lvl / no cap / rebound 19): TRAIN net +5,089. **NOV PF 0.60, net −4,934.** DEC PF 0.71, net −2,096.
  - Second (step 5/t8/m2/6 lvl/rebound 19): TRAIN PF 1.53, net +11,115; **NOV PF 0.60, net −12,157**; DEC net +3,852.
  - Of the top 50 by TRAIN PF, only 1 is positive in Nov.
- Across all 768 configs: 190 of 768 are positive in Nov.

Verdict: in-sample PF doesn't carry to Nov. The overfit pick loses on the first out-of-sample month. No configuration here has an edge that survives Nov.
