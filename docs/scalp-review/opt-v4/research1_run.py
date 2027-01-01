#!/usr/bin/env python3
"""«تحقیق شماره ۱» — اجرای واقعی فازهای A/B/C پرامت V4 روی موتور اصلی (R55) و تیک واقعی.

پرامت `optimized-trading-prompt-v4.zip` (و کپی یکسانش `-v4-3`) چهار فاز خواسته است:
  A) استپ باز شدن لگ‌های بعدی (بدون تغییر لات)
  B) لات متغیر / نجات‌دهنده
  C) استپ‌های خروج / نجات
  D) گزارش اجباری

قراردادها (همان پرامت):
  IS = خرداد..شهریور · OOS = مهر..آذر · روزهای معاملاتی ≥ ۱۲۶ (خط پایه ۱۵۷)
  · OOS ≥ ۰ · `open_end` فقط از آخرین سبد ماه · قضاوت بدون زوج دم
  · «امتیاز» = خالص$ هفت‌ماهه (بدون فیت یک ماه)

اجرا:
    ENGINE_ROOT=/path/to/engine python3 research1_run.py phaseA
    ENGINE_ROOT=/path/to/engine python3 research1_run.py phaseB "<best json>"
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

MONTHS = ["khordad", "tir", "mordad", "shahrivar", "mehr", "aban", "azar"]
IS, OOS = MONTHS[:4], MONTHS[4:]
JSONL = os.environ.get("JSONL", "/tmp/rt/research1.jsonl")

# ── نقطهٔ شروع: کاندید R55 (چگالی ورود تابع سن روند) = بهترین کاندید تأییدشده
BASE = {
    "leg_rules": ["colour"] * 6, "arm_lo": 0.6, "m1_tangle_atr": 0.3,
    "max_basket_bars": 20, "max_legs": 6, "lots": [0.02] * 6,
    "gap_bars": [0, 0, 0, 0, 0],
    "burst_intra": True, "entry_burst": 4, "entry_decay": 0.25, "burst_window": 12,
}

_W = r'''
import json, sys, importlib
ENGINE = sys.argv[3]
sys.path.insert(0, ENGINE + "/src"); sys.path.insert(0, ENGINE + "/scripts")
import engine_eval as E
from trade_mcp import scalp_motor as sm
B = importlib.import_module("trade_mcp." + sys.argv[4])
job = json.loads(sys.argv[1]); month = sys.argv[2]
ticks = E.month_ticks(month); m2 = sm.build_bars(ticks, 120)
o = sm.parse_opts(E.payload_for({}))
r = B.run_b3(m2, o, B.parse_b3(job["over"]), ticks=ticks)
lb = r["baskets"][-1] if r["baskets"] else None
print("RESULT " + json.dumps({
    "month": month, "summary": r["summary"],
    "legs": [[x["exit_ts"], x["usd"], x["tail_pair_last"], x["reason"], x["exit_bar"], x["leg_index"],
              x.get("tail_mode", False)] for x in r["legs"]],
    "last_basket": {"n_legs": lb["n_legs"], "reasons": lb["reasons"]} if lb else None,
    "n_bars": len(m2),
}, ensure_ascii=False))
'''


def _one(over: dict, month: str, engine: str, module: str) -> dict:
    p = subprocess.run([sys.executable, "-c", _W, json.dumps({"over": {**BASE, **over}}),
                        month, engine, module], capture_output=True, text=True, timeout=900)
    for ln in p.stdout.splitlines():
        if ln.startswith("RESULT "):
            return json.loads(ln[7:])
    raise RuntimeError(p.stdout[-1200:] + p.stderr[-1200:])


def metrics(per: dict[str, dict]) -> dict:
    legs = [l for m in MONTHS for l in per[m]["legs"]]
    legs.sort(key=lambda x: (x[0], x[5]))
    cum = peak = dd = 0.0
    for x in legs:
        cum += x[1]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    days = len({int(l[0] // 86400) for l in legs})
    net = round(sum(l[1] for l in legs), 2)
    tail = [l for l in legs if l[2] or (len(l) > 6 and l[6])]
    nt = [l for l in legs if not (l[2] or (len(l) > 6 and l[6]))]
    gp = sum(l[1] for l in legs if l[1] > 0)
    gl = -sum(l[1] for l in legs if l[1] <= 0)
    open_end = sum(1 for l in legs if l[3] == "open_end")
    # فقط لگ‌های «سبد آخر ماه» در مرز داده اجازهٔ open_end دارند
    open_end_in_last = 0
    for m in MONTHS:
        lb = per[m]["last_basket"]
        if lb and all(x == "open_end" for x in lb["reasons"]):
            open_end_in_last += lb["n_legs"]
    open_end_ok = (open_end == open_end_in_last)
    monthly = {m: per[m]["summary"]["net_usd"] for m in MONTHS}
    return dict(net=net, is_=round(sum(monthly[m] for m in IS), 2),
                oos=round(sum(monthly[m] for m in OOS), 2), trades=len(legs),
                pf=round(gp / gl, 3) if gl else None, days=days,
                mdd=round(dd, 2), worst_month=round(min(monthly.values()), 2),
                worst_month_name=min(monthly, key=lambda k: monthly[k]),
                open_end=open_end, open_end_months=1 if open_end_ok else 0,
                tail_n=len(tail), tail=round(sum(l[1] for l in tail), 2),
                nt_n=len(nt), nt=round(sum(l[1] for l in nt), 2),
                tail_mode_n=sum(1 for l in legs if len(l) > 6 and l[6]),
                monthly={m: round(v, 0) for m, v in monthly.items()})


def evaluate(over: dict, module: str = "scalp_m1_basket5", engine: str | None = None) -> dict:
    engine = engine or os.environ.get("ENGINE_ROOT", "/tmp/rt/engine")
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = {m: ex.submit(_one, over, m, engine, module) for m in MONTHS}
        per = {m: f.result() for m, f in futs.items()}
    return metrics(per)


def accept(r: dict) -> tuple[bool, list[str]]:
    why = []
    if not (r["oos"] >= 0):
        why.append("OOS<0")
    if not (r["is_"] > 0):
        why.append("IS<=0")
    if not (r["days"] >= 126):
        why.append("days<126")
    if r["open_end"] > 0 and r["open_end_months"] == 0:
        why.append("open_end_outside_last_basket")
    if r["trades"] < 60:
        why.append("trades<60")
    return (not why), why


PHASE_A = {
    "base (b4 w12 gap0)": {},
    "gap=[1,3,6,9,12]": {"gap_bars": [1, 3, 6, 9, 12]},
    "gap=[1,2,4,8,16]": {"gap_bars": [1, 2, 4, 8, 16]},
    "gap=[2,4,8,12,16]": {"gap_bars": [2, 4, 8, 12, 16]},
    "widen_atr=0": {"widen_atr": 0.0},
    "widen_atr=0.5": {"widen_atr": 0.5},
    "space_atr=0": {"space_atr": 0.0},
    "space_atr=1.0": {"space_atr": 1.0},
    "max_run_atr=0": {"max_run_atr": 0.0},
    "max_run_atr=2.5": {"max_run_atr": 2.5},
    "max_basket_bars=12": {"max_basket_bars": 12},
    "max_basket_bars=40": {"max_basket_bars": 40},
    "profit_gate=False": {"profit_gate": False},
    "m1_leg_trigger=False": {"m1_leg_trigger": False},
    "max_legs=3": {"max_legs": 3},
    "max_legs=4": {"max_legs": 4},
    "max_legs=8": {"max_legs": 8},
    "one_basket_per_leg=False": {"one_basket_per_leg": False},
    "rearm_bars=3": {"rearm_bars": 3},
    "burst_need_fl=True": {"burst_need_fl": True},
}

PHASE_B = [
    ("flat 0.02 (base)", {}),
    ("flat 0.01", {"lot_mode": "flat", "lots": [0.01] * 6}),
    ("flat 0.03", {"lot_mode": "flat", "lots": [0.03] * 6}),
    ("ladder 0.06→0.01", {"lot_mode": "ladder", "lot_min": 0.01, "lot_max": 0.06, "lot_step": 0.01}),
    ("ladder 0.04→0.01", {"lot_mode": "ladder", "lot_min": 0.01, "lot_max": 0.04, "lot_step": 0.01,
                          "lots": [0.04, 0.03, 0.02, 0.01, 0.01, 0.01]}),
    ("rescue (lot_max 0.06, gain 0.15)", {"lot_mode": "rescue", "lot_min": 0.01, "lot_max": 0.06,
                                          "lot_step": 0.01, "rescue_min_gain_atr": 0.15}),
    ("rescue + profit_gate=False", {"lot_mode": "rescue", "lot_min": 0.01, "lot_max": 0.06,
                                    "lot_step": 0.01, "rescue_min_gain_atr": 0.15,
                                    "profit_gate": False}),
    ("rescue lot_max 0.04", {"lot_mode": "rescue", "lot_min": 0.01, "lot_max": 0.04,
                             "lot_step": 0.01, "rescue_min_gain_atr": 0.15}),
]

PHASE_C = [
    ("basket_sl off (base)", {}),
    ("basket_sl_atr=1.0", {"basket_sl_atr": 1.0}),
    ("basket_sl_atr=1.5", {"basket_sl_atr": 1.5}),
    ("basket_sl_atr=2.0", {"basket_sl_atr": 2.0}),
    ("basket_sl_atr=3.0", {"basket_sl_atr": 3.0}),
    ("leg_rules colour+trail_atr(1.5) برای ۲+", {"leg_rules": ["colour", "trail_atr", "trail_atr",
                                                              "trail_atr", "trail_atr", "trail_atr"]}),
    ("leg_rules colour+lock_atr(2.5) برای ۲+", {"leg_rules": ["colour", "lock_atr", "lock_atr",
                                                             "lock_atr", "lock_atr", "lock_atr"]}),
    ("leg_rules colour+time_stop(12) برای ۲+", {"leg_rules": ["colour", "time_stop", "time_stop",
                                                              "time_stop", "time_stop", "time_stop"]}),
]


def set_base(over: dict) -> None:
    """نقطهٔ شروع را عوض می‌کند (برای اجرای همان فازها از مبنای R52 پرامت)."""
    global BASE
    BASE = {**BASE, **over}


def run_phase(name: str, items, out_jsonl: str = JSONL) -> None:
    print(f"=== {name} ===", flush=True)
    hdr = (f"{'config':40s}{'7mo':>9s}{'IS':>9s}{'OOS':>9s}{'tr':>7s}{'pf':>7s}"
           f"{'days':>6s}{'MDD':>8s}{'tailfree':>10s}{'oe':>4s}  verdict")
    print(hdr, flush=True)
    for key, over in items:
        if isinstance(over, tuple):      # (base, extra)
            over = {**over[0], **over[1]}
        try:
            r = evaluate(over)
        except Exception as exc:          # noqa: BLE001
            print(f"{key:40s}  ERROR {type(exc).__name__}: {str(exc)[:80]}", flush=True)
            continue
        ok, why = accept(r)
        print(f"{key:40s}{r['net']:>9,.0f}{r['is_']:>9,.0f}{r['oos']:>9,.0f}"
              f"{r['trades']:>7d}{r['pf']:>7.3f}{r['days']:>6d}{r['mdd']:>8,.0f}"
              f"{r['nt']:>10,.0f}{r['open_end']:>4d}  "
              f"{'PASS' if ok else 'FAIL ' + ','.join(why)}", flush=True)
        with open(out_jsonl, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"phase": name, "key": key, "over": over, **r},
                                ensure_ascii=False) + "\n")


if __name__ == "__main__":
    if os.environ.get("BASE_OVERRIDE"):
        set_base(json.loads(os.environ["BASE_OVERRIDE"]))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "phaseA"
    if cmd == "phaseA":
        run_phase("A", list(PHASE_A.items()))
    elif cmd == "phaseB":
        base = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
        run_phase("B", [(k, (base, ov)) for k, ov in PHASE_B])
    elif cmd == "phaseC":
        base = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
        run_phase("C", [(k, (base, ov)) for k, ov in PHASE_C])
    elif cmd == "one":
        over = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
        print(json.dumps(evaluate(over), ensure_ascii=False))
    else:
        raise SystemExit("phaseA | phaseB <base> | phaseC <base> | one <over>")
