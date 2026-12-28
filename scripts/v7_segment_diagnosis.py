#!/usr/bin/env python3
"""Reproduce the user-supplied t1bask1.txt segment under V3 and tight ladders.

Diagnostic only: this file is NOT used to tune parameters on our engine.
Usage: python3 scripts/v7_segment_diagnosis.py /path/to/t1bask1.txt
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

import forward_test.v4_basket_engine as E  # noqa: E402
from forward_test.v4_basket_engine import run_v4_basket_engine  # noqa: E402
from trade_mcp.v3_48h_engine import run_v3_48h_segments  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v7_slope" / "segment_diagnosis.json"


def read_objs(path: Path):
    s = path.read_text(encoding="utf-8")
    dec = json.JSONDecoder()
    i, objs = 0, []
    while i < len(s):
        while i < len(s) and s[i].isspace():
            i += 1
        if i >= len(s):
            break
        o, i = dec.raw_decode(s, i)
        objs.append(o)
    return objs


def main():
    p = Path(sys.argv[1])
    objs = read_objs(p)
    o = objs[0]
    rows = [(x["ts"], x["bid"], x["ask"]) for x in o["quotes"]]
    res = {"file": p.name, "selection": o["selection"], "quote_count": len(rows),
           "base": {}, "ladder": {}}
    for arm in ("A", "B"):
        r = run_v3_48h_segments(rows, arm=arm, lot=0.01)
        res["base"][arm] = {"summary": r["summary"], "baskets": r["baskets"], "legs": r["legs"]}
        print("BASE", arm, r["summary"]["n_baskets"], "baskets", r["summary"]["n_legs"],
              "legs", "net", r["summary"]["net_usd"], flush=True)
    orig_cd = E.V4_CONFIG["pyramid_mechanism"]["cooldown_sec"]
    try:
        for cd in (300, 120, 60):
            E.V4_CONFIG["pyramid_mechanism"]["cooldown_sec"] = cd
            for step in (2, 3, 5):
                cfg = {"id": f"SEG_CD{cd}_S{step}", "step_pips": step, "max_legs": 19,
                       "lot_mult": 1.0, "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": False}
                for arm in ("A", "B"):
                    r = run_v4_basket_engine(rows, arm=arm, lot=0.01, cfg=cfg)
                    s = r["summary"]
                    key = f"cd{cd}_s{step}_{arm}"
                    res["ladder"][key] = {"summary": s, "gate_reasons": dict(r["gate_reasons"]),
                                          "baskets": r["baskets"]}
                    print(key, "legs", s["n_legs"], "depth", s["legs_per_basket"],
                          "net", round(s["net_usd"], 2), "PF", s["pf_legs"],
                          "float", round(s["worst_floating_open"], 2), ">48h", s["n_gt48h"], flush=True)
    finally:
        E.V4_CONFIG["pyramid_mechanism"]["cooldown_sec"] = orig_cd
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(res), encoding="utf-8")
    print("WROTE", OUT)


if __name__ == "__main__":
    main()
