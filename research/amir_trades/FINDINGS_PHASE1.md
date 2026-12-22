# Phase 1 — Reverse-engineering the trader's method (friend "amir", CPTMarkets real account)

Source: `ReportHistory-amir.csv` (copied verbatim). Loader: `load_trades.py`.
Period: 2026-09-11 → 2026-12-16. Symbol: XAUUSD only. Account: hedge.

## Hard facts (verified)
| Metric | Value |
|---|---|
| Closed positions | 3156 (buy 2173 / sell 983) |
| Positions with SL | **0** |
| Positions with TP | 2076 |
| Position win rate | 69.5% |
| Baskets (close second + side + TP) | 1829 (1243 singletons) |
| Basket win rate | **81.5%** |
| Max entries in one basket | 19 |
| Levels per basket | 1692 single-level, 80 two-level, … max 9 |
| Net profit (sum of positions) | 55 686.56 |

## Inferred method
1. **No stop loss.** Every position is held until a TP is hit, or the trader closes manually.
2. **Grid / averaging with volume escalation.** Additional entries are added as price moves
   against the basket. Entries cluster at ~5 price units apart (median), with wide spread
   (0.1 to 76), so the trigger is not a fixed grid. It is more likely signal- or time-driven.
3. **Lot multiplier per level ≈ 2.0** (median, n=275; 182 cases exactly 2.0). A secondary
   cluster at 1.5–1.83 suggests a softer recovery multiplier on some levels.
4. **Basket-level TP.** All members of a basket close in the same second at the same TP.
   TP sits ≈ +5 price units beyond the volume-weighted average entry (median 4.95, n=951),
   so the basket exits at a small profit over break-even of the whole grid.
5. **Base lot grows over time:** 0.01 in Sep–Nov, 0.02–0.04 in Dec. Looks like account-growth scaling.
6. **Both directions.** Buy and sell baskets run in parallel (hedge account). Opening hour is
   spread across the day, with a peak around 03:00–04:00 and 15:00–17:00 server time.
7. **Risk profile.** Most baskets are small (median basket net ≈ +5.6), but the tail is large:
   the worst basket is ≈ −3298 and the best ≈ +6327. The report's max balance DD is 12.97%.
   The large losers are the grid levels that were never recovered.

## Open questions for later phases
- Exact trigger for the first entry and for each add (time? distance? indicator?).
- Exact multiplier rule for the 1.5/1.67/1.83 levels (maybe a reset rule or a cap).
- Whether the TP offset is fixed in points or ATR-scaled.
- Max-level / max-exposure cap (the trader seems to stop adding at 9 levels, but this needs confirming).

## Implications for the replay engine (next phase)
- Model it as a basket: first entry, then adds at distance `d`, lot × multiplier per level,
  basket TP = wavg ± offset, no SL, cap on levels.
- The per-model optimizer bug (local optima) should be handled by a global search
  (e.g., random restarts / grid over the 4–5 basket parameters) rather than local hill-climbing.

## Phase 2 prep — implementation + verification (this commit)

- `basket_strategy.py`: pure-stdlib basket simulator implementing the rules above.
  The entry trigger is a pluggable `signal(i, price)` callable, because the trigger is still unknown.
- `calibrate_from_csv()` measures the parameters from the real history:
  step median 5.0, multiplier median 2.0, target median 4.95, max levels 9.
- Verified against the real account:
  - P&L = sign × (close − open) × lot × **100** (XAUUSD contract). Basket sums match the broker to within 0.04.
  - 1402 of 1829 baskets close with every member exactly at the TP.
  - 534 TP-set positions close 0.5–1 point short of TP. This is consistent with spread on the bid for buys / ask for sells.
  - 1080 positions have no TP. They are singletons that take a steady ~5-point profit (median ≈ +4.8). So the ~5-point target is used in both cases.

## Data limitation (important)

The replay branch `arena/fa14e785-trade-mcp` expects Dukascopy tick files (`*.tick.jsonl.gz`).
Those files are **not** in git, and this sandbox cannot download them (only GitHub, npm, PyPI are reachable).
So the basket method could **not** be replayed on real ticks here. The simulator is verified on synthetic paths and
on the broker's own history. Replaying on ticks needs the Dukascopy files placed locally.
