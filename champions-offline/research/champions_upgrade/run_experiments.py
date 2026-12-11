"""Run champion upgrade experiments on real gold M1 data. Research only, ORDERS=0.

Usage:
  PYTHONPATH=snapshot/src:. python3 run_experiments.py --start 2025-01-01 --end 2025-07-01 --out results_train.json
"""
from __future__ import annotations
import argparse, json, time
from datetime import datetime, timezone
from pathlib import Path
from replay import load_m1, replay, SPEC
from trade_mcp.champions_paper_engine import ChampionsPaperEngine
from lab_engine import LabChampions

BASE_KW = dict(spec=SPEC, enable_accel_engines=False, risk_pct=1.5, min_h1_atr=5.0,
               initial_capital_usd=1000.0)

# name -> lab knobs (empty = pristine base engine)
VARIANTS: dict[str, dict] = {
    "baseline":        {},
    "adx_no_cap":      {"lab_h1_adx_max": None},
    "adx_cap45":       {"lab_h1_adx_max": 45.0},
    "adx_min15":       {"lab_h1_adx_min": 15.0},
    "trail_buf030":    {"lab_trail_buf": 0.30},
    "trail_buf050":    {"lab_trail_buf": 0.50},
    "trail_arm12":     {"lab_trail_arm_r": 1.2},
    "giveback_10":     {"lab_giveback_atr": 1.0, "lab_giveback_min_peak_r": 0.0},
    "giveback_06":     {"lab_giveback_atr": 0.6, "lab_giveback_min_peak_r": 0.0},
    "never_green_2":   {"lab_never_green_bars": 2, "lab_never_green_max_r": 0.10},
    "never_green_3":   {"lab_never_green_bars": 3, "lab_never_green_max_r": 0.10},
    "time_stop_12":    {"lab_time_stop_bars": 12},
    "time_stop_6":     {"lab_time_stop_bars": 6},
    "cooldown_1":      {"lab_cooldown_bars": 1},
    "cooldown_2":      {"lab_cooldown_bars": 2},
    "fast_cut_off":    {"lab_fast_cut": False},
    "pyramid_1r":      {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3},
    "pyramid_05r":     {"lab_pyr_step_r": 0.5, "lab_pyr_frac": 0.5, "lab_pyr_max_legs": 3},
    # --- batch 4: daily-loss circuit breaker on top of pyramid_1r (range-market guard) ---
    "pyr1r_dll15":     {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_daily_loss_pct": 1.5},
    "pyr1r_dll2":      {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_daily_loss_pct": 2.0},
    "pyr1r_dll3":      {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_daily_loss_pct": 3.0},
    # consecutive-loss pause (targets range months with long losing streaks, e.g. Aug)
    "pyr1r_cl3":       {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_consec_loss_n": 3, "lab_consec_pause_hours": 24.0},
    "pyr1r_cl4":       {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_consec_loss_n": 4, "lab_consec_pause_hours": 36.0},
    "pyr1r_cl3_48":    {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_consec_loss_n": 3, "lab_consec_pause_hours": 48.0},
    # --- batch 5: literature-grounded regime vetoes on top of pyramid_1r ---
    # Kaufman ER(24) on closed H1 >= 0.30 (Kaufman convention; veto, both engines)
    "pyr1r_er30":      {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_regime_er_min": 0.30},
    # Choppiness Index(14) on closed H1 <= 61.8 (stand down above; veto, both engines)
    "pyr1r_chop62":    {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_chop_max": 61.8},
    # M5 entries only 07-17 UTC (London open -> NY overlap end; cut thin NY afternoon)
    "pyr1r_sess717":   {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_m5_sess_start": 7, "lab_m5_sess_end": 17},
    # --- batch 6: M5-only (H1 veto). Spread hypothesis TESTED & REFUTED: on the same
    # Exness path, spread 0.16->0.40 left H1 ~flat (-1.3%) while M5 fell -5.6%. H1 is
    # spread-robust; its Alpari weakness is period-specific. Kept as a lab tool, NOT recommended.
    "pyr1r_m5only":    {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_disable_h1": True},
    # --- batch 7: cross-engine early exit. User observation: a big outer trade was
    # losing while an inner trade (the OTHER engine, not a pyramid child) won.
    # Honest prospective form: a fresh opposite-side entry closes the other engine's
    # open position ONLY while it is underwater. No hindsight deletion of losers.
    "pyr1r_xexit":     {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_xexit": True},
    # Same-direction handover: the observed loser-outer/winner-inner pairs are ALL
    # same-direction (wide-stop engine stopped on a pullback while the tight engine
    # caught a small move inside the span). This cuts the underwater outer when the
    # other engine re-confirms its direction. Risk: aborts big H1 trend rides.
    "pyr1r_xsame":     {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_xsame": True},
    # --- batch 2: chandelier trail + combinations of the two winning knobs ---
    "chand25":         {"lab_trail_mode": "chandelier", "lab_chandelier_atr": 2.5},
    "chand20":         {"lab_trail_mode": "chandelier", "lab_chandelier_atr": 2.0},
    "chand30":         {"lab_trail_mode": "chandelier", "lab_chandelier_atr": 3.0},
    "arm15":           {"lab_trail_arm_r": 1.5},
    "arm12_chand25":   {"lab_trail_arm_r": 1.2, "lab_trail_mode": "chandelier", "lab_chandelier_atr": 2.5},
    "nocap_arm12":     {"lab_h1_adx_max": None, "lab_trail_arm_r": 1.2},
    "nocap_chand25":   {"lab_h1_adx_max": None, "lab_trail_mode": "chandelier", "lab_chandelier_atr": 2.5},
    "nocap_arm12_chand25": {"lab_h1_adx_max": None, "lab_trail_arm_r": 1.2, "lab_trail_mode": "chandelier", "lab_chandelier_atr": 2.5},
    "nocap_arm12_chand30": {"lab_h1_adx_max": None, "lab_trail_arm_r": 1.2, "lab_trail_mode": "chandelier", "lab_chandelier_atr": 3.0},
    # --- batch 3: pyramid combinations (the two strongest ideas together) ---
    "nocap_pyramid1r":     {"lab_h1_adx_max": None, "lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3},
    "pyramid1r_arm12":     {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_trail_arm_r": 1.2},
    "nocap_pyr1r_arm12":   {"lab_h1_adx_max": None, "lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_trail_arm_r": 1.2},
    "pyramid15r":          {"lab_pyr_step_r": 1.5, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3},
    "pyramid1r_frac05":    {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 0.5, "lab_pyr_max_legs": 4},
    # --- batch 8: deeper pyramid (user asked: the x3 trades are all winners; what if x10?) ---
    "pyr1r_legs5":     {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 5},
    "pyr1r_legs10":    {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 10},
    # Honest-money versions: realize the volume-weighted P&L of each pyramid leg instead
    # of marking every added leg at the original entry (which overstates profit).
    "pyramid_1r_true": {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 3, "lab_pyr_true_pnl": True},
    "pyr1r_legs5_true": {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 5, "lab_pyr_true_pnl": True},
    "pyr1r_legs10_true": {"lab_pyr_step_r": 1.0, "lab_pyr_frac": 1.0, "lab_pyr_max_legs": 10, "lab_pyr_true_pnl": True},
    # --- batch 9: SEPARATE children inside the mother (the user's actual design) ---
    # Mother unchanged; when she is in profit by >= 1R * k, child k opens as a SEPARATE
    # same-direction trade with its OWN entry and a 1R stop from that entry. Children
    # close when the mother closes (any reason) or at their own stop. Honest by
    # construction: each child is marked at its own entry, never the mother's.
    # kids_x3 = mother + up to 2 children; kids_x10 = mother + up to 9 children.
    "kids_x3":         {"lab_kids_max": 2},
    "kids_x10":        {"lab_kids_max": 9},
    # own-1R-stop children (whipsaw evidence; NOT recommended)
    "kids_x3_ownstop":  {"lab_kids_max": 2, "lab_kids_stop_mode": "own1r"},
    "kids_x10_ownstop": {"lab_kids_max": 9, "lab_kids_stop_mode": "own1r"},
}


def run_variant(name, knobs, bars, spreads, start, end, commission, path="direction"):
    if knobs:
        factory = lambda: LabChampions(**BASE_KW, **knobs)
    else:
        factory = lambda: ChampionsPaperEngine(**BASE_KW)
    t0 = time.time()
    res = replay(bars, spreads, engine_factory=factory, start_ts=start, end_ts=end,
                 commission_per_lot=commission, path_convention=path)
    return {"variant": name, "knobs": knobs, "elapsed_s": round(time.time() - t0, 1),
            "summary": res.summary, "silence": res.silence,
            "trades": res.trades, "fingerprint": res.fingerprint}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="research/champions_upgrade/data/XAUUSDm_M1_2025.csv.gz")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--path", default="direction", choices=["direction", "favorable_first"])
    args = ap.parse_args()

    bars, spreads = load_m1(args.data)
    start = int(datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    end = int(datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    names = args.only or list(VARIANTS)
    results = []
    for name in names:
        r = run_variant(name, VARIANTS[name], bars, spreads, start, end, args.commission, args.path)
        results.append(r)
        s = r["summary"]
        print(f"{name:16s} n={s.get('trades',0):3d} net_after={s.get('net_after_cost_usd',0):8.2f} "
              f"pf={s.get('pf')} wr={s.get('win_rate_pct')} expR={s.get('expectancy_r')} "
              f"dd={s.get('max_dd_usd_after')} top5={s.get('top5_share_of_gross_profit')} "
              f"({r['elapsed_s']}s)", flush=True)
        Path(args.out).write_text(json.dumps(results, indent=1))
    print("DONE ->", args.out, flush=True)


if __name__ == "__main__":
    main()
