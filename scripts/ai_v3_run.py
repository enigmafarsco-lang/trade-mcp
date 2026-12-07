#!/usr/bin/env python3
"""AI(v3) — IN-RUN AI leg/child selection (declared 2026-12-08, before any run).

Why: AI(v1/v2/ML entry-gates) decide AFTER the strategy generated the trades, so they
cannot distinguish variants that share entries (the +157.45 constant column). AI(v3)
acts DURING the run, at every decision point the pyramid/kids design already has:

  Rule (exactly one, no other params):
    A pyramid leg is added only if p_up(current data) favors the position side.
    A kid is born   only if p_up(current data) favors the position side.
    (buy: p_up >= 0.5; sell: p_up <= 0.5)

p_up comes from the pre-registered ML direction model (scripts/ml_dir_gate.py —
trained ONLY on data before 2026-11-04 14:18 UTC; test AUC-level acc 0.515).

NOT changed: entries, stops, targets, sizing, trailing, pyramid step/frac/max_legs,
kids rules — every SL/TP/size decision stays untouched; AI only selects WHETHER the
self-designed leg/child is added.

Safety: the patch is applied to a COPY of lab_engine.py via two exact anchor
replacements; the kit file on disk is never modified.
"""
import sys, json, time, bisect, shutil
from pathlib import Path
from datetime import datetime, timezone
import numpy as np

KIT = Path('/tmp/champions-kit/champions-offline/research/champions_upgrade')
SRC = KIT / 'lab_engine.py'
DST = Path('/tmp/champions-kit/champions-offline/research/champions_upgrade/lab_engine_ai.py')

src = SRC.read_text()
a1 = "                if risk0 > 0 and net_usd >= self.lab_pyr_step_r * risk0 * legs:\n"
a1n = "                ai_ok = (getattr(self, 'ai_gate_ok', None) is None) or self.ai_gate_ok(eval_ts, side)\n                if risk0 > 0 and net_usd >= self.lab_pyr_step_r * risk0 * legs and ai_ok:\n"
a2 = "            if risk0 <= 0 or net_usd < self.lab_kids_step_r * risk0 * k:\n                continue\n"
a2n = a2 + "            if getattr(self, 'ai_gate_ok', None) is not None and not self.ai_gate_ok(ts, side):\n                continue\n"
assert src.count(a1) == 1, f"anchor1 count {src.count(a1)}"
assert src.count(a2) == 1, f"anchor2 count {src.count(a2)}"
DST.write_text(src.replace(a1, a1n).replace(a2, a2n))
print("patched copy written:", DST)

sys.path.insert(0, str(Path(__file__).resolve().parent))          # for ml_dir_gate import
sys.path.insert(0, str(KIT))                                       # lab_engine_ai
sys.path.insert(0, str(KIT / 'snapshot' / 'src'))
sys.path.insert(0, str(KIT / 'snapshot'))
import run_experiments as RE                                        # VARIANTS dict
from run_offline_test import load_m1_any, load_spec
from replay import replay
import lab_engine_ai

# ---- predictions: reuse the pre-registered model exactly (import trains it: ~7s) ----
import importlib
ml_dir_gate = importlib.import_module('ml_dir_gate')  # module-level: trains, prints, saves
PTS = ml_dir_gate.TS.tolist(); PP = ml_dir_gate.p_up.tolist()
def p_up_at(t):
    i = bisect.bisect_right(PTS, t) - 1
    return PP[i] if i >= 0 else 0.5

class LabChampionsAI(lab_engine_ai.LabChampions):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.ai_gate_ok = lambda ts, side: (p_up_at(ts) >= 0.5) if str(side).lower() == 'buy' else (p_up_at(ts) <= 0.5)

YEAR = "/tmp/arena-coding-uploads/xauusd_m1_year.csv"
bars, spreads, _ = load_m1_any(Path(YEAR), 0.30)
end_ts = bars[-1][0]
win_start = end_ts - 30 * 86400.0
warm_start = win_start - 14 * 86400.0
idx = next(i for i, b in enumerate(bars) if b[0] >= warm_start)
bars, spreads = bars[idx:], spreads[idx:]
print(f"win_start {datetime.fromtimestamp(win_start, tz=timezone.utc)}", flush=True)

def has_ai_decisions(v):
    return v.get('lab_pyr_step_r', 0) > 0 or v.get('lab_kids_max', 0) > 0

out = []
t_start = time.time()
for i, (name, knobs) in enumerate(RE.VARIANTS.items()):
    if not has_ai_decisions(knobs):
        continue
    kw = dict(spec=load_spec(Path(YEAR), None), enable_accel_engines=False,
              risk_pct=1.5, min_h1_atr=5.0, initial_capital_usd=1000.0)
    t0 = time.time()
    try:
        res = replay(bars, spreads,
                     engine_factory=lambda: LabChampionsAI(**kw, **knobs),
                     commission_per_lot=7.0)
        tr = [t for t in res.trades if float(t.get('opened_at', 0)) >= win_start]
        netw = round(sum(float(t['net_after_cost_usd']) for t in tr), 2)
        print(f"[{len(out)+1}] {name}: window_trades={len(tr)} window_net={netw} {round(time.time()-t0,1)}s", flush=True)
        out.append({'variant': name, 'trades': tr})
    except Exception as e:
        print(f"[{len(out)+1}] {name}: ERROR {e}", flush=True)
        out.append({'variant': name, 'trades': [], 'error': str(e)})
json.dump({'win_start': win_start, 'results': out},
          open('.arena-artifacts/month_all_ai_v3.json', 'w'), default=str)
print(f"DONE ai_v3 total {round(time.time()-t_start,1)}s")
