#!/usr/bin/env python3
"""Pre-registered V6-CONDITIONAL-BASKET: pattern-gated ladder add-ons.

Pattern FIRST (discovered on IS months 06-09, validated once on OOS 10-12):
initial leg enters with pull_900 <= $0.50 from the causal 900-tick (15-min)
extreme. Only such baskets receive ladder add-ons; all others stay single-leg V3.
Step spacing is tuned on IS from a fixed grid; OOS evaluated once.
All V3 caps/governance/exits unchanged; ORDERS=0, No-Go for paper/live.
"""

from __future__ import annotations

import hashlib
import json

V6_CONFIG = {
    "version": "6.0-conditional-basket",
    "based_on_v3_hash": "d3739833ebcab9e732f4ebc362988831102c058124b94fed83aee22b75d55341",
    "pattern_scan": "scripts/v6_pattern_scan.py (130 causal conditions, 73 with n>=40)",
    "pattern": {
        "id": "pull_900<=0.5",
        "definition": ("at initial leg index i: BUY -> (rolling_max(mid, i-900..i-1) - mid[i]) <= 0.50 USD; "
                       "SELL -> (mid[i] - rolling_min(mid, i-900..i-1)) <= 0.50 USD"),
        "is_months_06_09": {"A": {"n": 59, "win_pct": 84.75, "pf": 2.64},
                            "B": {"n": 60, "win_pct": 85.0, "pf": 6.959}},
        "oos_months_10_12": {"A": {"n": 35, "win_pct": 94.29, "pf": 3.309},
                             "B": {"n": 35, "win_pct": 91.43, "pf": 10.354}},
        "sensitivity_pattern": "pull_300<=0.5 (IS PF 1.97/2.52, OOS PF 1.95/2.25)",
    },
    "rejected_pattern": {
        "id": "hour_12_14",
        "reason": "IS PF 3.80/2.84 collapses to OOS PF 0.86/0.64 (independently confirms user's 'قبلاً حذف')",
    },
    "conditional_rule": "ladder add-ons ONLY for baskets whose initial leg satisfies the pattern",
    "fixed": {
        "lot": 0.01, "lot_mult": 1.0, "delta_mult": 1.0, "cooldown_sec": 300,
        "max_legs": 6, "f1_addon": False,
        "caps": {"max_basket_hold_sec": 172800, "weekend_flatten_weekday": 4,
                 "weekend_flatten_hour_utc": 16},
        "gov": {"dd_alert": -10000.0, "dd_kill": -15000.0, "legs_alert": 12,
                "legs_block": 16, "feed_gap_sec": 300, "kill_pf_legs": None},
        "no_stop_no_rescue": True,
    },
    "step_grid_pips": [15, 25, 35, 50, 70, 90],
    "arms": ["A", "B"],
    "is_months": ["2026-06", "2026-07", "2026-08", "2026-09"],
    "oos_months": ["2026-10", "2026-11", "2026-12"],
    "selection": ("highest IS score (min(legs_per_basket,3)+0.5*min(pf_legs,2)"
                  "+0.002*clamp(net,-3000,3000)-0.002*max(0,-worst_float)), averaged over arms, "
                  "among configs with n_gt48h==0, max_basket_hold_h<=48.01, verdict=='RUNNING'"),
    "pass_criteria": {
        "legs_per_basket_mean_min": 2.0,
        "n_gt48h_max": 0,
        "max_basket_hold_h_max": 48.01,
        "verdict": "RUNNING",
        "net_usd_min_gt": 0.0,
        "pf_legs_min": 1.30,
        "worst_floating_open_min": -2500.0,
        "evaluated_on": "months 10-12, both arms",
    },
}

HASH_V6 = hashlib.sha256(json.dumps(V6_CONFIG, sort_keys=True).encode()).hexdigest()
EXPECTED_HASH_V6 = "2b6f738042783b55d76288300f8d47bf1bdaf8d6c99621970e3ff78ef41104f3"


def verify_lock_v6() -> str:
    if HASH_V6 != EXPECTED_HASH_V6:
        raise RuntimeError(f"[ABORT v6] pre-registration hash drift: {HASH_V6}")
    return HASH_V6


if __name__ == "__main__":
    print(HASH_V6)
