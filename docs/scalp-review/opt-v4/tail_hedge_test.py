#!/usr/bin/env python3
"""آزمون ایدهٔ کاربر: «زوج دمِ مخالف» در لحظهٔ تقاطع باز نشود؛ با همان شرطِ ورودِ سبد
(نخستین ورودیِ سبدِ بعدی، که بعد از تقاطع در جهت مخالف است) باز شود ولی لاتش بزرگ‌تر باشد.

سه حالت:
  A) خام: لگ دم تا بسته‌شدن زوج باز می‌ماند (بدون سقف/استپ) ⇒ شناور کنترل‌نشده.
  B) با ریسک: لگ دم از همان لحظهٔ ورودِ زوج استاپ سبد (`basket_sl_atr`) را دارد؛
     اگر شناور از حد بگذرد، زوج + دم همان کندل بسته می‌شوند.
  C) فقط زیان‌گیری: لگ دم در تقاطع بسته می‌شود ولی «زوج» با شرط ورودِ سبد بعد باز می‌شود
     و مستقل با استپ خودش (basket_sl_atr) مدیریت می‌شود.

اجرا: ENGINE_ROOT=/tmp/rt/engine python3 tail_hedge_test.py '<over json>' [mult ...]
"""
from __future__ import annotations
import json, os, sys, subprocess
from concurrent.futures import ThreadPoolExecutor

MONTHS = ["khordad", "tir", "mordad", "shahrivar", "mehr", "aban", "azar"]
BASE = {"leg_rules": ["colour"] * 6, "arm_lo": 0.6, "m1_tangle_atr": 0.3, "max_basket_bars": 20,
        "max_legs": 6, "lots": [0.02] * 6, "gap_bars": [0, 0, 0, 0, 0],
        "burst_intra": True, "entry_burst": 4, "entry_decay": 0.25, "burst_window": 12,
        "basket_sl_atr": 2.2}

_W = r'''
import json, sys
ENGINE = sys.argv[3]
sys.path.insert(0, ENGINE + "/src"); sys.path.insert(0, ENGINE + "/scripts")
import engine_eval as E
from trade_mcp import scalp_motor as sm
import importlib
B = importlib.import_module("trade_mcp." + sys.argv[4])
month = sys.argv[2]; over = json.loads(sys.argv[1])
ticks = E.month_ticks(month); m2 = sm.build_bars(ticks, 120)
o = sm.parse_opts(E.payload_for({}))
r = B.run_b3(m2, o, B.parse_b3(over), ticks=ticks)
closes = [b.close for b in m2]
ef = sm.ema(closes, o.ema_fast); es = sm.ema(closes, o.ema_slow)
colour = [0 if (ef[i] is None or es[i] is None) else (1 if ef[i] > es[i] else -1) for i in range(len(m2))]
atr = sm.atr(m2, o.atr_period)
print("RESULT " + json.dumps({"month": month, "legs": r["legs"], "colour": colour,
                              "closes": closes, "atr": atr}, ensure_ascii=False))
'''


def one(over, month, module="scalp_m1_basket5"):
    eng = os.environ.get("ENGINE_ROOT", "/tmp/rt/engine")
    p = subprocess.run([sys.executable, "-c", _W, json.dumps({**BASE, **over}), month, eng, module],
                       capture_output=True, text=True, timeout=900)
    for ln in p.stdout.splitlines():
        if ln.startswith("RESULT "):
            return json.loads(ln[7:])
    raise RuntimeError(p.stderr[-1000:])


def load_all(over, module):
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = {m: ex.submit(one, over, m, module) for m in MONTHS}
        return {m: f.result() for m, f in futs.items()}


def _pair(px, entry, side, lot):
    return (px - entry) * side * lot * 100.0


def hedge_month(raw, mult, mode, bsl):
    legs = raw["legs"]; colour = raw["colour"]; closes = raw["closes"]; atr = raw["atr"]
    n = len(closes)
    entry_bars = sorted({x["bar"] for x in legs if x["leg_index"] == 0})
    leg0 = {x["bar"]: x for x in legs if x["leg_index"] == 0}
    base_total = sum(x["usd"] for x in legs)
    new_total = base_total
    detail = []
    for x in legs:
        if not (x["tail_pair_last"] and x["reason"] == "tail_cross"):
            continue
        side = 1 if x["side"] == "long" else -1
        ci = x["exit_bar"]
        nxt = next((b for b in entry_bars if b > ci), None)
        if nxt is None or nxt >= n - 1:
            continue
        hleg = leg0[nxt]
        hedge_side = 1 if hleg["side"] == "long" else -1
        hpx = hleg["entry"]; hlot = round(x["lot"] * mult, 4)
        stop_lvl = None
        if mode in ("B", "C") and bsl > 0 and atr[nxt]:
            # استپ روی زیانِ زوج: هر کندل، شناور <= -bsl*ATR*لات کل*100
            stop_lvl = -bsl * atr[nxt] * (x["lot"] + hlot) * 100.0
        pair = None
        for j in range(nxt + 1, n):
            px = closes[j]
            tp = _pair(px, x["entry"], side, x["lot"])
            hp = _pair(px, hpx, hedge_side, hlot)
            if mode == "C":
                # دم در تقاطع بسته شده؛ فقط زوجِ مستقل با استپ خودش
                if stop_lvl is not None and hp <= stop_lvl:
                    pair = (j, x["usd"] + hp, "hedge_sl"); break
                if colour[j] and colour[j - 1] and colour[j] != colour[j - 1] and hp > 0:
                    pair = (j, x["usd"] + hp, "pair_profit"); break
                continue
            if stop_lvl is not None and (tp + hp) <= stop_lvl:
                pair = (j, tp + hp, "pair_sl"); break
            if colour[j] and colour[j - 1] and colour[j] != colour[j - 1] and tp + hp > 0:
                pair = (j, tp + hp, "pair_profit"); break
        if pair is None:
            px = closes[n - 1]
            tp = _pair(px, x["entry"], side, x["lot"])
            hp = _pair(px, hpx, hedge_side, hlot)
            pair = (n - 1, x["usd"] + hp if mode == "C" else tp + hp, "open_end")
        new_total += pair[1] - x["usd"]
        detail.append(dict(usd=pair[1], base=x["usd"], reason=pair[2], bars=pair[0] - nxt, lot=hlot))
    return new_total, detail


if __name__ == "__main__":
    over = json.loads(sys.argv[1]); mults = [float(v) for v in sys.argv[2:]] or [1.5]
    mod = os.environ.get("MODULE", "scalp_m1_basket5")
    raw = load_all(over, mod)
    base_total = sum(sum(x["usd"] for x in raw[m]["legs"]) for m in MONTHS)
    n_tc = sum(1 for m in MONTHS for x in raw[m]["legs"]
               if x["tail_pair_last"] and x["reason"] == "tail_cross")
    bsl = float(over.get("basket_sl_atr", BASE["basket_sl_atr"]))
    print(f"BASE: {base_total:,.0f}$ · لگ‌های دم در تقاطع: {n_tc} · basket_sl_atr={bsl}")
    for mode in ("A", "B", "C"):
        for mult in mults:
            per = {}; alld = []
            for m in MONTHS:
                t, det = hedge_month(raw[m], mult, mode, bsl)
                per[m] = round(t, 2); alld += det
            from collections import Counter
            rc = Counter(d["reason"] for d in alld)
            ru = {}
            for d in alld:
                ru[d["reason"]] = ru.get(d["reason"], 0) + d["usd"]
            print(f"[{mode}] mult={mult}: 7mo={sum(per.values()):,.0f} IS={sum(per[m] for m in MONTHS[:4]):,.0f} "
                  f"OOS={sum(per[m] for m in MONTHS[4:]):,.0f} · زوج: {dict(rc)} · "
                  f"دلار: { {k: round(v) for k, v in ru.items()} }", flush=True)


def monthly_table(over, mult, mode="B", mod="scalp_m1_basket5"):
    """جدول ماه‌به‌ماه کامل برای حالت B (لگ دم نگه داشته می‌شود + زوج با شرط ورود سبد بعد)."""
    raw = load_all(over, mod)
    bsl = float(over.get("basket_sl_atr", BASE["basket_sl_atr"]))
    tot_all = []
    print(f"\n=== حالت {mode} · mult={mult} · basket_sl_atr={bsl} ===")
    print("| ماه | معامله | برد/باخت | نرخ برد٪ | سود ناخالص | ضرر ناخالص | خالص$ | PF | میانگین R | MDD | روز | open_end |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for m in MONTHS:
        legs = raw[m]["legs"]
        new_legs = [dict(x) for x in legs]
        base_total = sum(x["usd"] for x in legs)
        # تبدیل لگ‌های دم: usd جدید + زوج‌ها
        closes = raw[m]["closes"]; colour = raw[m]["colour"]; atr = raw[m]["atr"]; n = len(closes)
        entry_bars = sorted({x["bar"] for x in legs if x["leg_index"] == 0})
        leg0 = {x["bar"]: x for x in legs if x["leg_index"] == 0}
        new_total = base_total
        extra = []
        tail_rows = []
        for x in legs:
            if not (x["tail_pair_last"] and x["reason"] == "tail_cross"):
                continue
            side = 1 if x["side"] == "long" else -1
            ci = x["exit_bar"]
            nxt = next((b for b in entry_bars if b > ci), None)
            if nxt is None or nxt >= n - 1:
                continue
            hleg = leg0[nxt]
            hedge_side = 1 if hleg["side"] == "long" else -1
            hpx = hleg["entry"]; hlot = round(x["lot"] * mult, 4)
            stop_lvl = -bsl * atr[nxt] * (x["lot"] + hlot) * 100.0 if (bsl > 0 and atr[nxt]) else None
            pair = None
            for j in range(nxt + 1, n):
                px = closes[j]
                tp = _pair(px, x["entry"], side, x["lot"])
                hp = _pair(px, hpx, hedge_side, hlot)
                if stop_lvl is not None and (tp + hp) <= stop_lvl:
                    pair = (j, tp + hp, "pair_sl"); break
                if colour[j] and colour[j - 1] and colour[j] != colour[j - 1] and tp + hp > 0:
                    pair = (j, tp + hp, "pair_profit"); break
            if pair is None:
                px = closes[n - 1]
                pair = (n - 1, _pair(px, x["entry"], side, x["lot"]) + _pair(px, hpx, hedge_side, hlot), "open_end")
            new_total += pair[1] - x["usd"]
            tail_rows.append((x, pair, hlot, nxt))
            extra.append((pair[1], pair[2], pair[0]))
        # آمار: لگ‌ها به‌جز دُم‌ها + زوج‌ها (هر زوج یک سطر با دلار pair)
        rows = []
        tail_ids = {id(t[0]) for t in tail_rows}
        for x in legs:
            if id(x) in tail_ids:
                continue
            rows.append((x["usd"], x["exit_bar"], x["exit_ts"]))
        for (x, pair, hlot, nxt) in tail_rows:
            rows.append((pair[1], pair[0], raw[m].get("ts", [0])[min(pair[0], n - 1)] if raw[m].get("ts") else 0))
        rows.sort(key=lambda r: (r[1], r[0]))
        usd = [r[0] for r in rows]
        w = sum(1 for u in usd if u > 0); l = len(usd) - w
        gp = sum(u for u in usd if u > 0); gl = -sum(u for u in usd if u <= 0)
        net = sum(usd)
        cum = peak = dd = 0.0
        for u in usd:
            cum += u; peak = max(peak, cum); dd = max(dd, peak - cum)
        days = len({int(x["exit_ts"] // 86400) for x in legs})
        oe = sum(1 for (x, p, h, nb) in tail_rows if p[2] == "open_end")
        tot_all += rows
        print(f"| {m} | {len(rows)} | {w}/{l} | {100*w/len(rows):.1f} | {gp:,.0f} | {gl:,.0f} | {net:,.0f} | "
              f"{gp/gl if gl else 0:.3f} | {net/len(rows):.2f} | {dd:,.0f} | {days} | {oe} |")
    usd = [r[0] for r in sorted(tot_all, key=lambda r: r[1])]
    w = sum(1 for u in usd if u > 0); gp = sum(u for u in usd if u > 0); gl = -sum(u for u in usd if u <= 0)
    cum = peak = dd = 0.0
    for u in usd:
        cum += u; peak = max(peak, cum); dd = max(dd, peak - cum)
    print(f"**جمع {len(usd)} معامله · برد {w} ({100*w/len(usd):.1f}%) · خالص {sum(usd):,.0f}$ · PF {gp/gl:.3f} · "
          f"میانگین R {sum(usd)/len(usd):.2f} · MDD زنجیره‌ای {dd:,.0f}$**")
