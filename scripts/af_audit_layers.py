"""Audit of the previous work's later layers (loss blockers, loss clusters,
hours/regime weighting) with executable fills.

Runs the original scripts unchanged, except that their simulator
(shape_motor_pf.simulate_pf and the early-exit helper) is replaced by one that
fills on the next tick at ask/bid and checks stops on every tick.  Selection of
blockers/hours still happens inside their own code, on their fit months, now
with executable PnL.  ``--sim original`` reproduces the published numbers.

Needs the shape_conv_motors.py outputs (all stages) in --work and the npz tick
arrays of scripts/af_common.py --convert.

  .venv/bin/python scripts/af_audit_layers.py --stage autopsy --sim exec
  (stages: autopsy -> models -> regime; regime reads the autopsy output)
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import af_common as afc  # noqa: E402

SCRIPTS = {"autopsy": "shape_loss_autopsy", "models": "shape_loss_models", "regime": "shape_regime_hours"}
MONTHS = {"sep": "2026-09", "oct": "2026-10", "nov": "2026-11", "dec": "2026-12"}
STEP = 10


def signature(mid_s) -> tuple:
    return (len(mid_s), round(mid_s[0], 6), round(mid_s[1000], 6), round(mid_s[-1], 6))


def month_table() -> dict:
    table = {}
    for key in MONTHS.values():
        m = afc.load_month(key)
        table[signature(m.mid[::STEP].tolist())] = m
    return table


def exec_simulator(table: dict):
    def simulate_pf(fires, mid_s, direction, scale, hold_mult, sl_mult, trail_mult, cost=0.30):
        m = table[signature(mid_s)]
        hold = max(1, int(round(hold_mult * scale / STEP))) * STEP
        trades, busy_until = [], -1
        for f in fires:
            j = f["j"]
            if j < busy_until or j >= len(mid_s) - 1:
                continue
            i = j * STEP                                   # signal tick
            e = i + 1
            if e >= len(m) or m.seg_end[i] == i or m.seg_end[e] - e < afc.MIN_LEFT:
                continue
            rng = f["rng"] or 0.0
            k, price, reason = afc.exit_index(
                m, e, direction, sl_mult * rng if (sl_mult and rng > 0) else None, None,
                trail_mult * rng if (trail_mult and rng > 0) else None, hold)
            entry = float(m.ask[e] if direction > 0 else m.bid[e])
            exit_j = -(-k // STEP)
            trades.append({"entry_j": j, "exit_j": exit_j, "entry": entry, "exit": price,
                           "pnl": round(direction * (price - entry), 2), "reason": reason})
            busy_until = exit_j
        return trades

    def apply_early_exit(trades, mid_s, direction, delta_samp, thr_mult):
        m = table[signature(mid_s)]
        out = []
        for t in trades:
            k = t["entry_j"] + delta_samp
            if k < t["exit_j"] and k < len(mid_s):
                rng = t.get("rng") or 0.0
                if rng > 0 and direction * (mid_s[k] - t["entry"]) < -thr_mult * rng:
                    i = min(k * STEP, len(m) - 1)
                    px = float(m.bid[i] if direction > 0 else m.ask[i])
                    out.append({**t, "exit_j": k, "exit": px,
                                "pnl": round(direction * (px - t["entry"]), 2), "reason": "EARLY"})
                    continue
            out.append(t)
        return out

    return simulate_pf, apply_early_exit


def patch(module, replacements: dict, seen: set) -> int:
    """Swap functions by name in the module and every script module it loaded."""
    if id(module) in seen:
        return 0
    seen.add(id(module))
    count = 0
    for name, value in list(vars(module).items()):
        if name in replacements and callable(value):
            setattr(module, name, replacements[name])
            count += 1
        elif isinstance(value, types.ModuleType) and getattr(value, "__file__", "") and \
                str(ROOT / "scripts") in str(value.__file__):
            count += patch(value, replacements, seen)
    return count


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", choices=list(SCRIPTS), required=True)
    ap.add_argument("--sim", choices=["original", "exec"], default="exec")
    ap.add_argument("--work", default="/tmp/audit")
    ap.add_argument("--ticks", default="sep=/tmp/sep_ticks.pkl,oct=/tmp/2026-10-ticks.pkl,"
                                       "nov=/tmp/2026-11-ticks.pkl,dec=/tmp/2026-12-ticks.pkl")
    args = ap.parse_args(argv)
    work = Path(args.work)
    mod = load(SCRIPTS[args.stage])
    if args.sim == "exec":
        sim, early = exec_simulator(month_table())
        n = patch(mod, {"simulate_pf": sim, "apply_early_exit": early}, set())
        print(f"[audit] replaced {n} simulator references", flush=True)
    out = work / f"layers_{args.stage}_{args.sim}.json"
    cli = ["--rows-pkl", str(work / "conv_rows.pkl"), "--motors-json", str(work / "conv_motors.json"),
           "--conv-json", str(work / "shape_conv_motors.json"), "--out-json", str(out),
           "--out-md", str(work / f"layers_{args.stage}_{args.sim}.md")]
    if args.stage == "autopsy":
        cli += ["--ticks"] + args.ticks.split(",")
    elif args.stage == "regime":
        cli += ["--ticks", args.ticks, "--autopsy-json", str(work / f"layers_autopsy_{args.sim}.json")]
    mod.main(cli)
    books = json.loads(out.read_text())["books"]
    for lab, b in books.items():
        print(f"[{args.stage}/{args.sim}] {lab}: " + " -> ".join(
            f"n={b[k]['n']} PF={b[k]['pf']:.3f} net={b[k]['net']:.0f}" for k in ("before", "after")),
            flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
