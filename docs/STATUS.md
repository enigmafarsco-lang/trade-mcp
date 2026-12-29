# Engine status (branch arena/29e34e8b-trade-mcp)

Gate used by all reviews: out-of-sample profit factor > 1.15 in most walk-forward windows,
under realistic spread and session assumptions, on at least two data feeds.

| engine | status | evidence |
|---|---|---|
| ema_scalp (M5) | **Not approved** | OOS PF < 1.15 on both feeds (validation_v3.md) |
| rsi2 (M15) | **Not approved** | flipped-sign PF 1.16 (no directional edge, validation.md); exits do not help |
| vwap_ema (M5) | **Not approved** | realistic variants PF 0.92 to 1.10; unseen segment PF 0.80 to 1.10 (validation_v2.md) |
| momentum (M5) | **Not approved** | OOS PF < 1.15 with and without gradient filter (validation_v3.md) |
| asian_sweep (M15) | **Not approved** | 10 to 15 OOS trades; full-sample PF 0.57 to 1.02 depending on stop (too few trades to judge) |
| smoothed gradient filter | **Not approved** | small in-sample PF gain on momentum (1.01 to 1.09); no OOS gain above gate |
| gradient_engine (M1, standalone, level cross) | **Not approved** | OOS PF 0.87 to 1.14 per window, 0/4 windows > 1.15 (validation_v4.md) |
| tick mid-gradient (standalone, real bid/ask) | **Not approved** | OOS net -249, PF 0.77, beats 58% of random runs vs 95% gate (tick_gradient_test.md) |

Nothing here should be merged to `main` or used live. Demo use also needs approval.
These are "did not meet the gate" results, not proof that no edge exists on any data.
The review's word "falsified" is stronger than the evidence; vwap_ema still has a
positive result on feed B under the plain assumptions (PF 1.14).

Data limits: about 3.5 to 4 months, two feeds that differ from each other, and a spread
matrix that is an assumption. No 12-month or tick-level data is available in this sandbox.

Measured on tick data (Nov 1 to Dec 20 2026, UTC): median bid-ask spread about 0.5 price
units, not 0.25. Gradient-engine tests use 0.50.
