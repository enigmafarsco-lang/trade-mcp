#!/usr/bin/env python3
"""Build complete per-leg / per-basket / monthly trade tables from frozen v2.0 runs.

Ground truth comes from the frozen harness itself via its optional `trace` hook;
curve hashes are asserted equal to the committed final_*_v2.json reports.
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forward_test_harness as h1  # noqa: E402
import forward_test_harness_v2 as h2  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent
OUT = HERE / "tables_v2"
COST = fc2.COST_USD_PER_LOT
PIP, USD_PIP_LOT = fc2.PIP, fc2.USD_PIP_LOT


def ts_iso(sec: int | float) -> str:
    return datetime.fromtimestamp(int(sec), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def ts_month(sec: int | float) -> str:
    return datetime.fromtimestamp(int(sec), tz=timezone.utc).strftime("%Y-%m")


def reconstruct(ds: str, arm: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    fc2.verify_lock_v2(auto_create=False)
    feed = h1.load_shadow_feed(DATA_DIR, ds)
    cands = feed["candidates"]
    ts = feed["m1_ts"]
    entry_s = cands["entry_s"].to_numpy(dtype=np.int64)
    close_s = cands["close_s"].to_numpy(dtype=np.int64)
    close_bar = {k: int(np.searchsorted(ts, int(close_s[k]), side="right") - 1)
                 for k in range(len(cands))}
    q99 = json.loads((HERE / "envelope_v2.json").read_text(
        encoding="utf-8"))["datasets"][ds]["f1"][arm]["float_dd_q99"]
    trace: dict[str, Any] = {}
    rep = h2.run_v2(feed, arm, mc_float_dd_q99=q99, trace=trace)
    committed = json.loads((HERE / "runs_v2" / f"{ds}_{arm}" / f"final_{arm}_v2.json").read_text(
        encoding="utf-8"))
    assert rep["curve_hash"] == committed["curve_hash"], (ds, arm, "curve hash mismatch")

    sampler = h2.ArmASampler() if arm == "A" else None
    basket_meta: dict[int, dict[str, Any]] = {}
    leg_meta: dict[int, dict[str, Any]] = {}
    for op in trace["opens"]:
        k = int(op["cand_k"])
        bid = int(op["basket_id"])
        cand = cands.iloc[k]
        vol = float(cand["volume"])
        side = str(cand["type"]).upper()
        if bid not in basket_meta:
            delta = sampler.sample_delta() if sampler else fc2.FROZEN_V2["arm_B"]["delta_pips"]
            basket_meta[bid] = {"direction": side, "delta_pips": float(delta),
                                "open_s": int(op["time_s"]), "legs": []}
        assert basket_meta[bid]["direction"] == side
        basket_meta[bid]["legs"].append(k)
        leg_meta[k] = {
            "ticket": int(op["ticket"]), "side": side, "volume": vol,
            "entry_price": float(cand["open_price"]), "entry_s": int(entry_s[k]),
            "basket_id": bid,
        }

    legs_rows: list[dict[str, Any]] = []
    basket_rows: list[dict[str, Any]] = []
    eq = 0.0
    for ce in trace["closes"]:
        bid = int(ce["basket_id"])
        C = int(ce["time_s"])
        why = str(ce["why"])
        pnl = float(ce["pnl"])
        leg_pnls = [float(x) for x in ce["leg_pnls"]]
        nat_pnls = [float(x) for x in ce["nat_pnl"]]
        bar_C = int(np.searchsorted(ts, C, side="left"))
        ks = basket_meta[bid]["legs"]
        nat_cut = bar_C + 1 if why == "Natural_Exit" else bar_C
        nat = [k for k in ks if close_bar[k] < nat_cut]
        nat.sort(key=lambda k: (close_bar[k], leg_meta[k]["ticket"]))
        rem = [k for k in ks if k not in set(nat)]
        assert len(nat) == len(nat_pnls), (ds, arm, bid, len(nat), len(nat_pnls))
        assert abs(sum(nat_pnls) - sum(leg_pnls[:len(nat)])) < 0.01 * len(nat) + 0.02, (ds, arm, bid, why)
        assert nat_pnls == [round(x, 2) for x in nat_pnls]
        for k, lp in zip(nat, nat_pnls, strict=True):
            expected = round(float(cands.iloc[k]["native_pnl"])
                             - COST * leg_meta[k]["volume"], 2)
            assert abs(expected - lp) < 0.03, (ds, arm, bid, k, expected, lp)
        assert len(nat) + len(rem) == len(leg_pnls)
        assert abs(sum(leg_pnls) - pnl) <= 0.01 * len(leg_pnls) + 0.02
        vwap_rem = (sum(leg_meta[k]["entry_price"] * leg_meta[k]["volume"] for k in rem)
                    / sum(leg_meta[k]["volume"] for k in rem)) if rem else 0.0
        for k, lp in list(zip(nat, nat_pnls, strict=True)) + list(
                zip(rem, leg_pnls[len(nat):], strict=True)):
            m = leg_meta[k]
            sign = 1.0 if m["side"] == "BUY" else -1.0
            cost = COST * m["volume"]
            gross = lp + cost
            eff_exit = m["entry_price"] + sign * gross * PIP / (USD_PIP_LOT * m["volume"])
            exit_s = int(close_s[k]) if k in nat else C
            legs_rows.append({
                "dataset": ds, "arm": arm, "basket_id": bid, "leg_ticket": m["ticket"],
                "side": m["side"], "volume": m["volume"],
                "entry_ts": m["entry_s"], "entry_time_utc": ts_iso(m["entry_s"]),
                "entry_month": ts_month(m["entry_s"]),
                "exit_ts": exit_s, "exit_time_utc": ts_iso(exit_s),
                "exit_month": ts_month(exit_s),
                "close_reason": "Natural_Exit" if k in nat else why,
                "delta_pips": round(basket_meta[bid]["delta_pips"], 2),
                "basket_vwap_at_close": round(vwap_rem, 5),
                "entry_price": m["entry_price"], "exit_price_effective": round(eff_exit, 5),
                "gross_pnl_usd": round(gross, 2), "cost_usd": round(cost, 2),
                "net_pnl_usd": round(lp, 2), "result": "WIN" if lp > 0 else "LOSS",
                "config_hash": fc2.HASH_V2,
            })
        gp = sum(x for x in leg_pnls if x > 0)
        gl = sum(-x for x in leg_pnls if x < 0)
        eq = round(eq + pnl, 2)
        basket_rows.append({
            "dataset": ds, "arm": arm, "basket_id": bid,
            "direction": basket_meta[bid]["direction"], "n_legs": len(ks),
            "n_natural_exits": len(nat), "delta_pips": round(basket_meta[bid]["delta_pips"], 2),
            "basket_vwap_at_close": round(vwap_rem, 5),
            "open_ts": basket_meta[bid]["open_s"],
            "open_time_utc": ts_iso(basket_meta[bid]["open_s"]),
            "close_ts": C, "close_time_utc": ts_iso(C), "month": ts_month(C),
            "close_reason": why,
            "gross_profit_usd": round(gp, 2), "gross_loss_usd": round(gl, 2),
            "net_pnl_usd": round(pnl, 2), "equity_after_usd": eq,
            "result": "WIN" if pnl > 0 else "LOSS",
            "config_hash": fc2.HASH_V2,
        })

    assert len(legs_rows) == rep["n_closed_legs"]
    assert len(basket_rows) == rep["n_baskets"]
    tol = 0.005 * len(legs_rows) + 0.05
    assert abs(sum(r["net_pnl_usd"] for r in legs_rows) - rep["net"]) <= tol
    assert abs(sum(r["net_pnl_usd"] for r in basket_rows) - rep["net"]) <= 0.005 * len(basket_rows) + 0.05
    return legs_rows, basket_rows


def stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pnls = [r["net_pnl_usd"] for r in rows]
    gp = sum(x for x in pnls if x > 0)
    gl = sum(-x for x in pnls if x < 0)
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    peak, dd, eq = 0.0, 0.0, 0.0
    for x in pnls:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {
        "n": len(rows), "n_wins": len(wins), "n_losses": len(losses),
        "wr_pct": round(100 * len(wins) / len(rows), 2) if rows else 0.0,
        "gross_profit_usd": round(gp, 2), "gross_loss_usd": round(gl, 2),
        "net_usd": round(sum(pnls), 2), "pf": round(gp / gl, 2) if gl > 0 else 99.0,
        "expectancy_usd": round(sum(pnls) / len(rows), 2) if rows else 0.0,
        "avg_win_usd": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss_usd": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "best_usd": round(max(pnls), 2) if pnls else 0.0,
        "worst_usd": round(min(pnls), 2) if pnls else 0.0,
        "maxdd_closed_usd": round(dd, 2),
    }


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    all_legs: list[dict[str, Any]] = []
    all_baskets: list[dict[str, Any]] = []
    summary: list[dict[str, Any]] = []
    monthly: list[dict[str, Any]] = []
    for ds in ("gs", "amir"):
        for arm in ("A", "B"):
            legs, baskets = reconstruct(ds, arm)
            all_legs.extend(legs)
            all_baskets.extend(baskets)
            summary.append({"dataset": ds, "arm": arm, "level": "LEGS", **stats(legs)})
            summary.append({"dataset": ds, "arm": arm, "level": "BASKETS", **stats(baskets)})
            months = sorted({r["exit_month"] for r in legs} | {r["month"] for r in baskets})
            for m in months:
                ml = [r for r in legs if r["exit_month"] == m]
                mb = [r for r in baskets if r["month"] == m]
                sl, sb = stats(ml), stats(mb)
                peak, dd, eq = 0.0, 0.0, 0.0
                for r in sorted(mb, key=lambda x: x["close_ts"]):
                    eq += r["net_pnl_usd"]
                    peak = max(peak, eq)
                    dd = max(dd, peak - eq)
                monthly.append({
                    "dataset": ds, "arm": arm, "month": m,
                    "n_baskets": sb["n"], "n_legs": sl["n"],
                    "net_usd": sb["net_usd"],
                    "pf_baskets": sb["pf"], "pf_legs": sl["pf"],
                    "wr_basket_pct": sb["wr_pct"], "wr_leg_pct": sl["wr_pct"],
                    "gross_profit_usd": sb["gross_profit_usd"],
                    "gross_loss_usd": sb["gross_loss_usd"],
                    "expectancy_basket_usd": sb["expectancy_usd"],
                    "best_basket_usd": sb["best_usd"], "worst_basket_usd": sb["worst_usd"],
                    "maxdd_closed_usd": round(dd, 2),
                })
    write_csv(OUT / "trades_legs_v2.csv", all_legs)
    write_csv(OUT / "trades_baskets_v2.csv", all_baskets)
    write_csv(OUT / "summary_stats_v2.csv", summary)
    write_csv(OUT / "monthly_stats_v2.csv", monthly)
    (OUT / "summary_stats_v2.json").write_text(
        json.dumps({"summary": summary, "monthly": monthly}, indent=2) + "\n", encoding="utf-8")
    print(f"legs={len(all_legs)} baskets={len(all_baskets)} monthly_rows={len(monthly)}")
    for r in summary:
        print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
