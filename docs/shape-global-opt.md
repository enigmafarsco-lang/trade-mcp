# Global optimization of the user's CFAR motor — is the saved point a local minimum?

User's premise: the saved coefficients act like a cost function; the point
he set may be trapped in a local minimum of a 3-D-shaped landscape, and a
global minimum must be found from that setting. Answer in two rounds.

Method: Differential Evolution (pure python, 2 workers) over the bounded
box around the vc-jooon4 family (ma1 300–1400, ma2 2000–8000, dir_lb 1–20,
exit_lb 40–400, ma4 8–80, gs_lb 60–400, gs_thr 400–3000, gs4_lb 8–250,
gs4_thr 80–2000, gs/gs4 on-off, gs_acc, align/oppose/none, xflip/gradflip;
gs_avg=4, gs_sum=1000 fixed from the profile). Initial population seeded
with the user's vc-jooon4 and vc-jooon35 points. Dukascopy 1s ticks,
lot 0.1, $100/$1. Scripts: `scripts/shape_global_opt.py` (round 1),
`scripts/shape_global_opt2.py` (round 2).

## Round 1 — pooled-PF cost function (fit Sep+Oct, rescore Jul–Oct, test Nov+Dec)

| Candidate | Jul–Oct pooled | worst fit month PF | Nov+Dec test (untouched) |
|---|---|---|---|
| DE winner (ma1=300, ma2=6213, dir_lb=1, exit_lb=40, gs off, gs4 lb68/thr1000, no gate) | n=39, PF 4.246, +4062.66 | 1.209 | **n=25, PF 0.514, −917.80** |
| cand0 (pooled runner-up) | n=48, PF 3.733, +4358.73 | 0.547 | Nov −243.92, Dec −673.88 |
| cand2 | n=52, PF 3.456 | 1.181 | Nov −347.72, Dec −893.22 |
| cand3 | n=22, PF 1.750 | 0.733 | Nov −168.18, Dec +580.66 |
| **user vc-jooon4 (seed)** | Jul +299.80, Aug +583.50, Sep +1044.96, Oct +310.45 (alone, no arbitration) | **1.249** | **n=46, PF 1.021, +70.89** |
| user vc-jooon35 (seed) | Jul +312.10, Aug −1303.20, Sep +1282.34, Oct −202.47 | 0.040 | n=18, PF 0.486, −776.88 |

Findings:

1. **The landscape is multimodal and the saved point is not the global
   fit optimum.** DE found regions with pooled Jul–Oct PF 3.7–4.2 vs the
   saved point's ~1.9. On the fit months alone, the user's coefficients
   are a local minimum.
2. **Those global-fit regions are local in time.** Every high-pooled-PF
   DE candidate collapses on the untouched Nov+Dec test (PF 0.39–0.73
   per month, nets −168…−893). Maximizing pooled PF selects for the
   fit window's accidents.
3. **On cross-month consistency the saved point wins.** Worst fit-month
   PF: vc-jooon4 = 1.249 (every fit month profitable alone), better than
   every DE candidate (best rival 1.209, and that one fails the test).
   The user's hand-set point encodes regime knowledge the pooled cost
   function cannot see.

## Round 2 — consistency cost function (done)

Fitness = 0.6·worst-month PF + 0.4·pooled PF (both capped at 6, Jul–Oct
segmented, trade-count scaled), seeded with vc-jooon4 + round-1 winners,
~14 generations. The round-1 champion (ma1=300, ma2=6019, dir_lb=1,
exit_lb=40, GS1 off, GS4 lb78/thr1059, no align gate) led from gen 1 and
was never displaced (best consistency fitness 2.2194).

Test Nov+Dec (evaluated once, after selection):

| Candidate | Test pooled PF | Test net |
|---|---|---|
| top0 = round-1 champion | 0.447 | −1320.22 (n=33) |
| top1 = round-1 winner | 0.514 | −917.80 (n=25) |
| top2 | 0.415 | −2030.06 (n=46) |
| top3 | 0.416 | −1860.57 (n=50) |
| top4 | 0.487 | −1349.85 (n=41) |
| top5 | 0.684 | −409.26 (n=21) |
| **user vc-jooon4 (seed)** | **1.021** | **+70.89 (n=46)** |

**All six DE candidates fail the test; the user's saved point is the only
survivor.** The DE basin (fast MA1 ≈300–445, slow MA2 ≈4900–6400,
dir_lb=1, GS1 gate OFF, GS4-only gating) is an artifact of the Jul–Oct
window: every Jul–Oct month scores PF>1.2 inside it, yet it collapses in
the Nov–Dec bearish stretch. Even the worst-month consistency fitness
could not see the regime shift, because all four fit months share the
pre-November regime.

Conclusion: the pooled/consistency cost functions were themselves the
local minimum. The saved vc-jooon4 point — GS1 accumulation gate at
ma3_grad_lookback=200, thr 1300 — encodes concept-level regime knowledge
that survives the shift. A meaningful round 3 must put the **concept
inside the fitness**: day-regime gate (directional-efficiency/trend-day
selection) evaluated causally, month-rotation validation (fit on 5 months,
score the worst held-out month), and priority arbitration included —
then search again. The studio tab carries the round-1 DE winner as a
disabled, clearly-labeled observation card (id `de1`).

## Pipeline order in the studio Motors tab (rebuilt per user's concept)

1. **Day-regime gate first** (day_eff_min / day_range_min / day_cross_max:
   directional efficiency, day range, MA850/5000 cross count = sine
   detector) — the user's regime separation, as an ex-post day selector
   (labeled as such; live trading must use prior-days regime).
2. **Motor** with its full settings (saved vc4/vc35 points editable).
3. **Priority arbitration** across motors (higher priority blocks
   opposite overlapping lower-priority trades).
4. Hour weights / loss blockers: next layers, per earlier mandate.

Round-1 caveat: per-month numbers here run each motor alone; the
six-month run with vc35-priority arbitration shifts vc4's Aug/Nov books
(see docs/shape-six-months.md) — arbitration is part of the system, and
round-3 optimization should include the day gate and arbitration inside
the fitness evaluation.
