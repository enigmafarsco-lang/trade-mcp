"""The user's own saved CFAR settings, run EXACTLY as saved -- no optimisation.

Correction round after the user's complaint: Parts A/B/C of the AF research
replaced their selective gates (grad-sum thresholds 1300 / 250 / 1500) with
quantile thresholds and trained weights, which exploded the trade count from
~5/month to thousands and destroyed the selectivity.  This script instead
runs their settings files verbatim (presets/cfar-user/vc-jooon35.json and
vc-jooon4-userday-sep18_nov06.json -- the uploaded jooon/vc files are
identical to these) on all twelve 2026 Dukascopy per-second months:

  vc35_base    MA700/5000 cross, direction = MA1 gradient (lookback 4),
               MA2-gradient align gate (lookback 200), GS1 gate OFF,
               GS4 gate |sum avg grad of MA20| >= 1500 with the saved
               per-chart lookback grad4_lookback=100 (the local-studio
               semantics; the repo engine snapshots ignore that key).
  vc35_lb300   same but GS4 lookback 300 (ma3_grad_lookback in vc35).
  vc4_base     MA850/5000 cross, GS1 acc-move >= 1300 (lookback 4, literal),
               GS4 >= 250 (lookback 20).  On this feed the GS1 series peaks
               at ~294, so the gate never passes: 0 trades (see the scale
               note in docs/shape-user-cfar-months.md).
  vc4_gs1lb200 vc4 with GS1 lookback 200 instead of 4 -- an interpretation
               variant only (it makes the 1300 threshold reachable, the
               scale their studio chart shows); NOT their literal file.

Fills are the studio's own: entry at the cross tick (buy at ask / sell at
bid), exit at the opposite cross tick, lot 0.1, contract 100, commission 0.
Validation: vc35_base on Sep reproduces the earlier literal-studio run
exactly (n=5, PF 20.974, net +1282 at lot 0.1; funnel 446 crosses /
257 align-blocked / 184 GS4-blocked), and 2026-09-18 contains the same
single buy as the user's screenshot day (+$354 here vs +$370.70 on Alpari).

  .venv/bin/python scripts/shape_user_cfar_exact12.py
"""
from __future__ import annotations

import argparse
import json
import pickle
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

MONTHS = [f"2026-{m:02d}" for m in range(1, 13)]
PICKLES = {m: f"/tmp/2026-{m[-2:]}-ticks.pkl" for m in MONTHS}
PICKLES["2026-09"] = "/tmp/sep_ticks.pkl"


def load(path: str):
    rows = pickle.loads(Path(path).read_bytes())
    ts = np.array([float(t.ts) for t in rows])
    bid = np.array([float(t.bid) for t in rows])
    ask = np.array([float(t.ask) for t in rows])
    return ts, bid, ask


def ma(x: np.ndarray, p: int) -> np.ndarray:
    c = np.concatenate(([0.0], np.cumsum(x)))
    out = np.full(len(x), np.nan)
    out[p - 1:] = (c[p:] - c[:-p]) / p
    return out


def grad_sum(mid: np.ndarray, ma_p: int, lookback: int, avg_n: int, sum_p: int) -> np.ndarray:
    """ΔMA(lookback) averaged over avg_n, summed over sum_p (studio semantics)."""
    m = ma(mid, ma_p)
    d = np.zeros(len(mid))
    d[lookback:] = m[lookback:] - m[:-lookback]
    d = np.nan_to_num(d)
    c = np.concatenate(([0.0], np.cumsum(d)))
    ga = np.zeros(len(mid))
    ga[avg_n - 1:] = (c[avg_n:] - c[:-avg_n]) / avg_n
    c2 = np.concatenate(([0.0], np.cumsum(ga)))
    gs = np.full(len(mid), np.nan)
    gs[sum_p - 1:] = c2[sum_p:] - c2[:-sum_p]
    gs[: ma_p - 1 + lookback + avg_n - 1 + sum_p] = np.nan
    return gs


def acc_move(gs: np.ndarray) -> np.ndarray:
    """|GS - GS at last turning point| («جمع شونده» semantics)."""
    out = np.full(len(gs), np.nan)
    ref: float | None = None
    refd = 0
    prev: float | None = None
    for i, v in enumerate(gs.tolist()):
        if np.isnan(v):
            continue
        if prev is not None and v != prev:
            d = 1 if v > prev else -1
            if refd != 0 and d != refd:
                ref = prev
            refd = d
        if ref is None:
            ref = v
        out[i] = abs(v - ref)
        prev = v
    return out


def simulate(ts, bid, ask, *, ma1_p, ma2_p, align, gs1, gs4):
    """gs1/gs4: None or (lookback, avg_n, sum_points, threshold, acc)."""
    mid = (bid + ask) / 2.0
    n = len(mid)
    m1, m2 = ma(mid, ma1_p), ma(mid, ma2_p)
    s = np.nan_to_num(np.sign(m1 - m2))
    nz = np.nonzero(s != 0)[0]
    cross_idx = nz[np.nonzero(np.diff(s[nz]) != 0)[0] + 1].tolist() if len(nz) > 1 else []
    gs1v = None
    if gs1:
        lb, avg, sp, _thr, acc = gs1
        g = grad_sum(mid, ma1_p, lb, avg, sp)
        gs1v = acc_move(g) if acc else np.abs(g)
    gs4v = None
    if gs4:
        lb, avg, sp, _thr, acc = gs4
        g = grad_sum(mid, 20, lb, avg, sp)
        gs4v = acc_move(g) if acc else np.abs(g)
    funnel = {"crosses": len(cross_idx), "blocked_align": 0, "blocked_gs1": 0,
              "blocked_gs4": 0, "entered": 0}
    trades: list[dict] = []
    open_pos: int | None = None
    side: str | None = None
    entry_price = 0.0

    def close(i: int, reason: str) -> None:
        nonlocal open_pos, side
        xp = bid[i] if side == "buy" else ask[i]
        move = (xp - entry_price) * (1 if side == "buy" else -1)
        assert open_pos is not None and side is not None
        trades.append({"entry_ts": float(ts[open_pos]), "exit_ts": float(ts[i]),
                       "side": side, "entry": float(entry_price), "exit": float(xp),
                       "reason": reason, "net_usd": round(float(move * 100.0 * 0.1), 4)})
        open_pos = None
        side = None

    for i in cross_idx:
        if open_pos is not None:
            close(i, "ma_cross")
        if i < 4 or np.isnan(m1[i - 4]):
            continue
        g1 = m1[i] - m1[i - 4]
        if g1 == 0:
            continue
        if align:
            gx = m2[i] - m2[i - 200] if i >= 200 and not np.isnan(m2[i - 200]) else None
            if gx is None or gx == 0 or (g1 > 0) != (gx > 0):
                funnel["blocked_align"] += 1
                continue
        if gs1v is not None:
            v = gs1v[i]
            if np.isnan(v) or v < gs1[3]:
                funnel["blocked_gs1"] += 1
                continue
        if gs4v is not None:
            v = gs4v[i]
            if np.isnan(v) or v < gs4[3]:
                funnel["blocked_gs4"] += 1
                continue
        side = "buy" if g1 > 0 else "sell"
        entry_price = float(ask[i] if side == "buy" else bid[i])
        open_pos = i
        funnel["entered"] += 1
    if open_pos is not None:
        close(n - 1, "data_end")
    return trades, funnel


def stats(trades: list[dict]) -> dict:
    pnls = np.array([t["net_usd"] for t in trades], float)
    gp = float(pnls[pnls > 0].sum()) if len(pnls) else 0.0
    gl = float(-pnls[pnls < 0].sum()) if len(pnls) else 0.0
    return {"n": int(len(pnls)), "wins": int((pnls > 0).sum()) if len(pnls) else 0,
            "pf": round(gp / gl, 3) if gl > 0 else ("infinite" if gp > 0 else 0.0),
            "net": round(float(pnls.sum()), 2) if len(pnls) else 0.0}


def boot_ci(trades: list[dict], reps: int = 2000, seed: int = 1) -> list:
    """Day-block bootstrap 95% CI of PF (trades within a day are dependent)."""
    if len(trades) < 2:
        return [0.0, 0.0]
    days: dict[int, list[float]] = {}
    for t in trades:
        days.setdefault(int(t["entry_ts"] // 86400), []).append(t["net_usd"])
    gp = np.array([sum(p for p in v if p > 0) for v in days.values()])
    gl = np.array([-sum(p for p in v if p < 0) for v in days.values()])
    rng = np.random.default_rng(seed)
    pick = rng.integers(0, len(gp), size=(reps, len(gp)))
    pfs = gp[pick].sum(1) / np.maximum(gl[pick].sum(1), 1e-9)
    lo, hi = np.percentile(pfs, [2.5, 97.5])
    return [round(float(lo), 3), round(float(hi), 3)]


VARIANTS = {
    "vc35_base(gs4lb100)": dict(ma1_p=700, ma2_p=5000, align=True, gs1=None,
                                gs4=(100, 4, 1000, 1500, False)),
    "vc35_gs4lb300": dict(ma1_p=700, ma2_p=5000, align=True, gs1=None,
                          gs4=(300, 4, 1000, 1500, False)),
    "vc4_base(gs1lb4)": dict(ma1_p=850, ma2_p=5000, align=False,
                             gs1=(4, 4, 1000, 1300, True), gs4=(20, 4, 1000, 250, False)),
    "vc4_gs1lb200": dict(ma1_p=850, ma2_p=5000, align=False,
                         gs1=(200, 4, 1000, 1300, True), gs4=(20, 4, 1000, 250, False)),
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--months", nargs="*", default=MONTHS)
    ap.add_argument("--out-json", default="docs/results/af_user_exact12.json")
    args = ap.parse_args(argv)
    results: dict = {}
    for key in args.months:
        ts, bid, ask = load(PICKLES[key])
        results[key] = {}
        for name, kw in VARIANTS.items():
            trades, funnel = simulate(ts, bid, ask, **kw)
            st = stats(trades)
            results[key][name] = {**st, "funnel": funnel, "trades": trades}
            print(f"{key} {name}: n={st['n']} PF={st['pf']} net={st['net']:+.0f} "
                  f"funnel={funnel}", flush=True)
        del ts, bid, ask
    pooled: dict = {}
    for name in VARIANTS:
        all_tr = [t for k in args.months for t in results[k][name]["trades"]]
        jan_aug = [t for k in args.months[:8] for t in results[k][name]["trades"]]
        sep_dec = [t for k in args.months[8:] for t in results[k][name]["trades"]]
        pooled[name] = {"12m": {**stats(all_tr), "pf_ci95": boot_ci(all_tr)},
                        "jan_aug": {**stats(jan_aug), "pf_ci95": boot_ci(jan_aug)},
                        "sep_dec": {**stats(sep_dec), "pf_ci95": boot_ci(sep_dec)}}
        print(f"[pooled] {name}: 12m {pooled[name]['12m']} | Jan-Aug {pooled[name]['jan_aug']} "
              f"| Sep-Dec {pooled[name]['sep_dec']}", flush=True)
    out = {"config": {"months": args.months, "lot": 0.1, "contract": 100.0,
                      "note": "user settings verbatim, studio same-tick fills, no optimisation; "
                              "vc4_gs1lb200 is a scale-interpretation variant, not the literal file"},
           "variants": {name: {"monthly": {k: {kk: results[k][name][kk]
                                               for kk in ("n", "wins", "pf", "net", "funnel")}
                                           for k in args.months},
                               "trades": [t for k in args.months
                                          for t in results[k][name]["trades"]]}
                        for name in VARIANTS},
           "pooled": pooled}
    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"[write] {args.out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
