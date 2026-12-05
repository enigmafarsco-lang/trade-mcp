#!/usr/bin/env python3
"""Equivalence proof for the production pyramid port. ORDERS=0.

Checks, on a real reference slice:
  A) port with enable_m5_pyramid=False  ==  base ChampionsPaperEngine  (byte-identical trades)
  B) port with enable_m5_pyramid=True   ==  lab pyramid_1r             (byte-identical trades)

Usage: python3 test_port_equivalence.py [path/to/M1.csv.gz]
"""
from __future__ import annotations
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parent
sys.path.insert(0, str(KIT / "snapshot" / "src"))
sys.path.insert(0, str(KIT))
sys.path.insert(0, str(HERE))

from replay import replay, SPEC  # noqa: E402
from trade_mcp.champions_paper_engine import ChampionsPaperEngine  # noqa: E402
from lab_engine import LabChampions  # noqa: E402
from run_offline_test import load_m1_any  # noqa: E402
from pyramid_champions import PyramidChampionsEngine  # noqa: E402

DATA = Path(sys.argv[1]) if len(sys.argv) > 1 else KIT / "data" / "XAUUSDm_M1_2025.csv.gz"

# A 92-day slice in 2025 H2 (where OOS pyramid waves were concentrated).
START, END = 1754006400.0, 1761955200.0  # 2025-08-01 .. 2025-11-01 UTC


def trade_key(t):
    return (t["engine"], t["side"], round(float(t["entry"]), 4), round(float(t["exit"]), 4),
            round(float(t["volume"]), 4), int(t.get("legs_count", 1)),
            round(float(t["net_pnl_usd"]), 4), str(t.get("exit_reason")),
            round(float(t["opened_at"]), 1), round(float(t["closed_at"]), 1))


def main():
    kw = dict(spec=SPEC, enable_accel_engines=False, risk_pct=1.5,
              min_h1_atr=5.0, initial_capital_usd=1000.0)
    print(f"loading {DATA.name} ...", flush=True)
    bars, spreads, _ = load_m1_any(DATA, 0.30)
    sel = [i for i, b in enumerate(bars) if START <= b[0] < END]
    bars = bars[sel[0]:sel[-1] + 1]
    spreads = spreads[sel[0]:sel[-1] + 1]
    print(f"window bars={len(bars)}; running 4 variants ...", flush=True)

    def run(name, factory):
        import time
        t0 = time.time()
        res = replay(bars, spreads, engine_factory=factory, commission_per_lot=7.0)
        print(f"  {name}: {len(res.trades)} trades in {time.time()-t0:.1f}s", flush=True)
        return res

    base = run("base", lambda: ChampionsPaperEngine(**kw))
    off = run("port-off", lambda: PyramidChampionsEngine(**kw, enable_m5_pyramid=False))
    lab = run("lab-pyr1r", lambda: LabChampions(**kw, lab_pyr_step_r=1.0, lab_pyr_frac=1.0, lab_pyr_max_legs=3))
    on = run("port-on", lambda: PyramidChampionsEngine(**kw, enable_m5_pyramid=True))

    bk = [trade_key(t) for t in base.trades]
    ok = [trade_key(t) for t in off.trades]
    lk = [trade_key(t) for t in lab.trades]
    nk = [trade_key(t) for t in on.trades]

    pyr_lab = sum(1 for t in lab.trades if int(t.get("legs_count", 1)) > 1)
    pyr_on = sum(1 for t in on.trades if int(t.get("legs_count", 1)) > 1)
    print(f"base trades={len(bk)}  port-off={len(ok)}  lab-pyr={len(lk)} (pyramided {pyr_lab})  "
          f"port-on={len(nk)} (pyramided {pyr_on})")

    a_pass = bk == ok
    b_pass = lk == nk
    print(f"A) port-off == base      : {'PASS' if a_pass else 'FAIL'}")
    print(f"B) port-on  == lab pyr1r : {'PASS' if b_pass else 'FAIL'}")
    if not a_pass:
        for i, (x, y) in enumerate(zip(bk, ok)):
            if x != y:
                print("  first off-diff idx", i, "\n   base:", x, "\n   off :", y); break
    if not b_pass:
        for i, (x, y) in enumerate(zip(lk, nk)):
            if x != y:
                print("  first on-diff idx", i, "\n   lab :", x, "\n   port:", y); break
    if pyr_on == 0:
        print("WARNING: no pyramided trades in this slice — pyramid path not exercised; widen the window.")
    ok_all = a_pass and b_pass and pyr_on > 0
    print("RESULT:", "PASS" if ok_all else "FAIL")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
