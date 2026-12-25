# Six-month test of the user's CFAR-tab profiles (Jul–Dec 2026)

Question from the user: "I tested this CFAR technique selectively on some
days over the past six months; every month has days of this kind — if you
don't have that, you messed up." So this run is per-day (Jul–Dec 2026,
Dukascopy 1s ticks), not full-month only, and it also fixes a settings
interpretation error found while reading the saved profiles verbatim.

## The interpretation error (found in the saved JSONs)

The saved `cfar_settings` carry per-chart gradient lookbacks the repo engine
ignores:

- `ma3_grad_lookback` — vc-jooon4: **200**, vc-jooon35: **300**
- `grad4_lookback` — vc-jooon4: **20**, vc-jooon35: **100**
- `cfar1_grad_lookback` / `cfar2_grad_lookback`: 4

Testing GS1 (the grad-sum gate) at lookback = `ma3_grad_lookback` is the
interpretation that makes vc-jooon4 trade at all: at lookback 4 the GS1
accumulation gate (thr 1300) is unreachable on tick data (0 trades), at
lookback 200 it behaves like the user's tab. On 2026-09-18 (Dukascopy 1s)
vc4@lb200 gives buy 4357.505 → 4391.535 (+$340.30) plus a −$93.40 whipsaw —
the big screenshot trade is there; the small Alpari trades (+95.00/−13.70/
+7.20) are feed/sampling differences, not reproduced trade-for-trade here.

The studio «موتورها» tab defaults were corrected to the verbatim profile
values (`gs_lb` 4→200, `gs4_lb` 4→20 for vc4).

## Full-month results (Dukascopy 1s, lot 0.1, $100/$1)

| Month | vc35 (verbatim) | vc4 @ GS1 lb200 (`ma3_grad_lookback`) |
|---|---|---|
| 2026-07 | n=3, PF ∞, +312.10 | n=13, PF 1.576, +299.80 |
| 2026-08 | n=13, PF 0.040, −1303.20 | n=32, PF 1.707, +1211.20 |
| 2026-09 | n=5, PF 20.974, +1282.34 | n=24, PF 2.271, +1044.96 |
| 2026-10 | n=5, PF 0.486, −202.47 | n=16, PF 1.808, +473.47 |
| 2026-11 | n=13, PF 0.548, −506.35 | n=25, PF 0.793, −359.56 |
| 2026-12 (partial) | n=5, PF 0.312, −270.53 | n=16, PF 0.899, −118.35 |

vc35 variant with align lookback = `ma3_grad_lookback` (300 instead of the
saved `ma_exit_grad_lookback` 200): Oct flips to PF 1.22 (+34.55, n=4), but
Aug is byte-identical (−1303.20) and Nov/Dec stay negative — not the rescue.

## Per-day: every month has the user's kind of day

Best days per month (vc4 @ lb200 unless noted):

- Jul: 07-16 +307.20 (PF ∞), 07-06 +242.30 (∞)
- Aug: 08-28 +784.30 (PF 4.72), 08-25 +497.80 (∞), 08-20 +350.20 (5.82)
- Sep: vc35 09-11 +512.94 (∞), 09-16 +479.60 (∞), 09-18 +354.00 (∞); vc4 09-30 +310.90 (∞)
- Oct: 10-02 +496.80 (∞), 10-14 +141.95 (∞)
- Nov: 11-24 +562.70 (∞), 11-09 +487.23 (∞)
- Dec: 12-09 +779.70 (**PF 56.69**, 3 trades)

Directional-day aggregates (|net move| ≥ 45% of range, range ≥ $40):
vc4@lb200 is positive on directional days in Jul (+179.90), Aug (+899.10),
Sep (+397.63); Oct is carried by its big-range days (+638.75) while
directional days net −251.90; Nov directional −108.74 (but best days above
are large); Dec directional −54.77 with 12-09 alone at +779.70.

## Honest summary

1. The user's claim holds at the day level: with the correct per-chart
   lookback (`ma3_grad_lookback`), vc-jooon4 has explosive trend days in
   **every** month Jul–Dec on Dukascopy data too — and 4 of 6 full months
   are profitable (PF 1.58–2.27) before any day-type gating.
2. Full-month PF is still dragged by losing days (Nov 0.793, Dec 0.899);
   the user's selective day testing is exactly the missing regime filter.
   That gate is the next thing to build inside the Motors tab — not by
   changing the motor's settings.
3. vc-jooon35 verbatim does **not** survive Aug/Nov/Dec on Dukascopy
   (PF 0.04/0.55/0.31); on the user's Alpari feed it produced the Sep/Nov
   screenshot days. Feed difference or a still-missing piece of his
   uncommitted CFAR combination — unresolved here, not hidden.
4. Exact Alpari-day reproduction (2026-09-18 PF 34.52 / 2026-11-06 PF ∞)
   still needs his local tick files; Dukascopy twins are close (same big
   trade, ±$30) but not identical.

Reproduce: `scripts/shape_six_months.py` (needs the month pickles in /tmp;
see docs/shape-user-cfar-months.md for how they are built).
