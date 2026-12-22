"""Audit of the previous conv-motor book (the source of the "PF ~2.5" numbers).

Re-runs the SAME motors (same rules, same tuned exit params, same fire times)
and changes ONE thing at a time:

  V0  as published: exits checked on every 10th tick (mid), SL/trailing stop
      filled exactly AT the stop level even if price already jumped past it,
      flat 0.30 cost.
  V1  same, but a breached stop fills at the sampled price that breached it.
  V2  executable: entry on the next tick at ask/bid, stops checked on every
      tick, exits filled at bid/ask of the triggering tick (no extra cost).

Controls:
  * RANDOM entries (same count per motor/month, same direction and exit params)
    through the V0 simulator -- if random entries also score PF > 2, the PF is
    a property of the simulator, not of the motor.
  * the SAME entry moments with the OPPOSITE direction through V0.
  * motor selection re-run with fit months only (the published selection also
    required precision/lift on the Nov and Dec "test" months).
  * arbitration: how often a trade was removed because of a trade that opened
    LATER (information from the future).

Needs the intermediate files of scripts/shape_conv_motors.py (all three stages)
and the npz tick arrays made by scripts/af_common.py --convert.

  .venv/bin/python scripts/af_audit_previous.py --work /tmp/audit --out-json /tmp/audit/audit.json
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pickle
import random
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import af_common as afc  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


sa = _load("shape_atlas")
smt = _load("shape_motor_trading")
smp = _load("shape_motor_pf")
STEP = sa.STEP
MONTH_KEY = {"sep": "2026-09", "oct": "2026-10", "nov": "2026-11", "dec": "2026-12"}
FIT = ("sep", "oct")


def sim_v1(fires, mid_s, direction, scale, p, cost=0.30):
    """simulate_pf with one change: breached stops fill at the breaching sample."""
    hold_samp = max(1, int(round(p["hold_mult"] * scale / STEP)))
    n = len(mid_s)
    trades, busy = [], -1
    for f in fires:
        j = f["j"]
        if j < busy or j >= n - 1:
            continue
        entry = mid_s[j]
        rng = f["rng"] or 0.0
        sl = entry - direction * p["sl_mult"] * rng if (p["sl_mult"] and rng > 0) else None
        exit_j = min(n - 1, j + hold_samp)
        px, reason = mid_s[exit_j], "TIME"
        extreme, trail = entry, None
        for k in range(j + 1, exit_j + 1):
            m = mid_s[k]
            extreme = max(extreme, m) if direction > 0 else min(extreme, m)
            if p["trail_mult"] and rng > 0:
                cand = extreme - direction * p["trail_mult"] * rng
                trail = cand if trail is None else (max(trail, cand) if direction > 0 else min(trail, cand))
            if sl is not None and direction * (m - sl) <= 0:
                exit_j, px, reason = k, m, "SL"
                break
            if trail is not None and direction * (m - trail) <= 0:
                exit_j, px, reason = k, m, "TRAIL"
                break
        trades.append({"entry_j": j, "exit_j": exit_j, "pnl": direction * (px - entry) - cost,
                       "reason": reason})
        busy = exit_j
    return trades


def sim_v2(fires, ticks, direction, scale, p):
    """Every tick, executable prices (month tick index of sample j is j*STEP)."""
    mid, bid, ask = ticks
    hold = max(1, int(round(p["hold_mult"] * scale / STEP))) * STEP
    n = len(mid)
    trades, busy = [], -1
    for f in fires:
        j = f["j"]
        i = j * STEP
        if j < busy or i >= n - 2:
            continue
        e = i + 1
        entry_px = ask[e] if direction > 0 else bid[e]
        ref = mid[i]
        rng = f["rng"] or 0.0
        sl = ref - direction * p["sl_mult"] * rng if (p["sl_mult"] and rng > 0) else None
        end = min(n - 1, i + hold)
        k_exit = max(end, e + 1)
        extreme, trail = ref, None
        for k in range(e + 1, end + 1):
            m = mid[k]
            extreme = max(extreme, m) if direction > 0 else min(extreme, m)
            if p["trail_mult"] and rng > 0:
                cand = extreme - direction * p["trail_mult"] * rng
                trail = cand if trail is None else (max(trail, cand) if direction > 0 else min(trail, cand))
            if (sl is not None and direction * (m - sl) <= 0) or (
                    trail is not None and direction * (m - trail) <= 0):
                k_exit = k
                break
        k_exit = min(k_exit, n - 1)
        exit_px = bid[k_exit] if direction > 0 else ask[k_exit]
        trades.append({"entry_j": j, "exit_j": k_exit // STEP, "pnl": direction * (exit_px - entry_px)})
        busy = k_exit // STEP
    return trades


def pf_of(trades, mult=1.0):
    pnl = np.array([t["pnl"] * mult for t in trades], dtype=float)
    return afc.quick_stats(pnl)


def book(trades_by_motor, rank, dir_of, causal: bool):
    """Priority arbitration like the published one; causal=True only blocks on
    higher-priority trades that are already open when this trade starts."""
    accepted = []
    future_blocked, blocked = [], []
    for lvl in sorted(set(rank.values())):
        cands = [{**t, "motor": nm} for nm, trs in trades_by_motor.items() if rank[nm] == lvl for t in trs]
        cands.sort(key=lambda t: t["entry_j"])
        higher = sorted(accepted, key=lambda a: a["entry_j"])
        for t in cands:
            hits = [a for a in higher if t["entry_j"] < a["exit_j"] and t["exit_j"] > a["entry_j"]
                    and dir_of[a["motor"]] != dir_of[t["motor"]]]
            if causal:
                hits = [a for a in hits if a["entry_j"] <= t["entry_j"]]
            if not hits:
                accepted.append(t)
            else:
                blocked.append(t)
                if all(a["entry_j"] > t["entry_j"] for a in hits):
                    future_blocked.append(t)
    return accepted, blocked, future_blocked


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work", default="/tmp/audit")
    ap.add_argument("--out-json", default="/tmp/audit/audit.json")
    ap.add_argument("--random-reps", type=int, default=5)
    args = ap.parse_args(argv)
    work = Path(args.work)
    payload = pickle.loads((work / "conv_rows.pkl").read_bytes())
    rows_by_scale, mids = payload["rows_by_scale"], payload["mids"]
    motors = json.loads((work / "conv_motors.json").read_text())["motors"]
    summary = json.loads((work / "shape_conv_motors.json").read_text())
    params = {m["name"]: m["pf_params"] for m in summary["per_motor"]}
    lot = {m["name"]: m["lot_mult"] for m in summary["per_motor"]}
    fit_pf = {m["name"]: m["fit_pooled"]["pf"] for m in summary["per_motor"]}
    selected = [n for n in params if fit_pf[n] >= 2.0]
    labs = [lab for lab in payload["labels"]]

    ticks = {}
    for lab in labs:
        d = afc.load_month(MONTH_KEY[lab])
        mid = ((d.bid + d.ask) / 2).tolist()
        ticks[lab] = (mid, d.bid.tolist(), d.ask.tolist())
        assert abs(mids[lab][100] - mid[100 * STEP]) < 1e-9, "sample/tick alignment broken"

    rng = random.Random(7)
    out = {"per_motor": [], "books": {}, "selection": {}, "arbitration": {}}
    trades = {v: {lab: {} for lab in labs} for v in ("v0", "v1", "v2", "flip_v0", "rand_v0", "rand_v2")}
    for m in motors:
        name = m["name"]
        if name not in params:
            continue
        d = smt.motor_direction(m["group"], m["outcome"])
        scale, p = int(m["scale"]), params[name]
        rows = rows_by_scale[scale]
        row = {"name": name, "rule": m["rule"], "direction": d}
        for lab in labs:
            month_rows = [r for r in rows if r["month"] == lab]
            fires = smt.collect_fires(month_rows, m)
            trades["v0"][lab][name] = smp.simulate_pf(fires, mids[lab], d, scale, p["hold_mult"],
                                                      p["sl_mult"], p["trail_mult"], 0.30)
            trades["v1"][lab][name] = sim_v1(fires, mids[lab], d, scale, p)
            trades["v2"][lab][name] = sim_v2(fires, ticks[lab], d, scale, p)
            # same moments, OPPOSITE direction, published simulator
            trades["flip_v0"][lab][name] = smp.simulate_pf(fires, mids[lab], -d, scale, p["hold_mult"],
                                                           p["sl_mult"], p["trail_mult"], 0.30)
            # random-entry control: same count, drawn from all rows of the month
            r0, r2 = [], []
            for _ in range(args.random_reps):
                picks = sorted(rng.sample(month_rows, min(len(fires), len(month_rows))),
                               key=lambda r: r["j"])
                fake = [{"j": r["j"], "rng": r["rng"]} for r in picks]
                r0 += smp.simulate_pf(fake, mids[lab], d, scale, p["hold_mult"], p["sl_mult"],
                                      p["trail_mult"], 0.30)
                r2 += sim_v2(fake, ticks[lab], d, scale, p)
            trades["rand_v0"][lab][name], trades["rand_v2"][lab][name] = r0, r2
            row[lab] = {v: pf_of(trades[v][lab][name]) for v in trades}
        out["per_motor"].append(row)
        print(f"[motor] {name}: " + " ".join(
            f"{lab}:V0={row[lab]['v0']['pf']:.2f}/V1={row[lab]['v1']['pf']:.2f}/"
            f"V2={row[lab]['v2']['pf']:.2f}/RND={row[lab]['rand_v0']['pf']:.2f}" for lab in labs), flush=True)

    # pooled selective book (the published headline) under each variant
    dir_of = {m["name"]: smt.motor_direction(m["group"], m["outcome"]) for m in motors if m["name"] in params}
    tiers = sorted({lot[n] for n in params}, reverse=True)
    rank = {n: tiers.index(lot[n]) for n in params}
    for lab in labs:
        out["books"][lab] = {}
        for v in ("v0", "v1", "v2", "flip_v0", "rand_v0", "rand_v2"):
            by = {n: trades[v][lab][n] for n in selected}
            flip = -1 if v == "flip_v0" else 1
            for causal in (False, True):
                acc, blocked, fut = book(by, rank, {k: flip * x for k, x in dir_of.items()}, causal)
                st = afc.quick_stats(np.array([t["pnl"] * lot[t["motor"]] for t in acc], dtype=float))
                out["books"][lab][f"{v}{'_causal' if causal else ''}"] = st
                if v == "v0" and not causal:
                    pnl_b = [t["pnl"] * lot[t["motor"]] for t in fut]
                    out["arbitration"][lab] = {
                        "trades_kept": len(acc), "blocked": len(blocked), "blocked_by_future": len(fut),
                        "avg_pnl_blocked_by_future": float(np.mean(pnl_b)) if pnl_b else 0.0,
                        "avg_pnl_kept": float(np.mean([t["pnl"] * lot[t["motor"]] for t in acc]))}

    # selection leakage: mine + select with fit months only
    merged = {L: [{**r, "month": "fit"} if r["month"] in FIT else r for r in rows]
              for L, rows in rows_by_scale.items()}
    fit_only_rel = sa.mine_lab_relations(merged, ["fit"])
    fit_only, tier = sa.build_motors(fit_only_rel, merged, ["fit"])
    published = {(m["scale"], m["group"], m["outcome"], m["rule"]) for m in motors}
    chosen = {(m["scale"], m["group"], m["outcome"], m["rule"]) for m in fit_only}
    out["selection"] = {"published": len(published), "fit_only": len(chosen),
                        "published_also_fit_only": len(published & chosen), "fit_only_tier": tier}
    # opposite-direction twins: identical scale/shape/rule with opposite outcomes
    seen = {}
    for m in motors:
        key = (m["scale"], m["group"], m["rule"])
        seen.setdefault(key, []).append(m["name"])
    out["twins"] = [v for v in seen.values() if len(v) > 1]
    Path(args.out_json).write_text(json.dumps(out, indent=1), encoding="utf-8")
    for lab in labs:
        print(f"[book] {lab}: " + " | ".join(f"{k}: PF={v['pf']:.3f} n={v['n']}" for k, v in out["books"][lab].items()))
    print("[selection]", out["selection"])
    print("[arbitration]", out["arbitration"])
    print("[twins]", out["twins"])
    print(f"[write] {args.out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
