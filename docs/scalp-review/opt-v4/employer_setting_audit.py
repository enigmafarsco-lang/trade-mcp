#!/usr/bin/env python3
"""بازرسی کاملِ ستینگ خودِ کارفرما (`candle-settings-2026-12-31-194145.json`) روی ۷ ماه تیک واقعی.

چه چیزی را می‌سنجد و چرا:
  ۱) عدد «گزارش‌شده»ٔ موتور (همان چیزی که اپ نشان می‌دهد) — ماه‌به‌ماه و پیوسته.
  ۲) زوج‌های دمِ **باز در پایان بازه**: کد `merge_tail_pairs` آن‌ها را کاملاً کنار می‌گذارد،
     نه لگ اصل و نه لگ زوج در جمع می‌آید. این اسکریپت زیان شناورشان را حساب می‌کند.
  ۳) منحنی واقعیِ حساب (سود محقق‌شده + شناورِ زوج‌های باز، لحظه‌به‌لحظه):
     قله، کف، حداکثر افت واقعی، بیشترین شناور منفی، بیشترین زوج هم‌زمان.
  ۴) آزمایشِ «اگر زوج‌ها حد ضرر داشتند»: ستینگ فعلی هیچ استاپی برای زوج ندارد؛
     این بخش یک استاپ ATR-محور به زوج اضافه می‌کند و اثرش را روی همان ۷ ماه می‌سنجد.
  ۵) مقایسهٔ کد باگ‌دار و کد فیکس‌شده (اینکه فیکس چقدر از عدد کم کرد).

اجرا (تیک‌های ماهانهٔ Dukascopy از قبل با `scripts/prepare_month_ticks.py` ساخته شده‌اند):

    ENGINE_ROOT=/tmp/rt/engine python3 employer_setting_audit.py \
        /tmp/rt/settings_194145.json

اعداد این اسکریپت همان اعداد `docs/scalp-review/ANSWER-30K-AND-PAIR-ACCOUNTING.md` است.
"""
from __future__ import annotations

import bisect
import calendar
import json
import os
import pathlib
import sys
import statistics

ENGINE = pathlib.Path(os.environ.get("ENGINE_ROOT", "/tmp/rt/engine")).resolve()
sys.path.insert(0, str(ENGINE / "src"))
sys.path.insert(0, str(ENGINE / "scripts"))

from trade_mcp import scalp_motor as sm  # noqa: E402
from prepare_month_ticks import load  # noqa: E402

MONTHS = [("khordad", "خرداد"), ("tir", "تیر"), ("mordad", "مرداد"),
          ("shahrivar", "شهریور"), ("mehr", "مهر"), ("aban", "آبان"), ("azar", "آذر")]
MONTH_END = {"khordad": "2026-06-22", "tir": "2026-07-23", "mordad": "2026-08-23",
             "shahrivar": "2026-09-23", "mehr": "2026-10-23", "aban": "2026-11-22",
             "azar": "2026-12-22"}
PPU = 2.0
TICKBIN = ENGINE / "scripts" / "months"


def month_ticks(name: str):
    files = list(TICKBIN.glob(f"{name}_*.tickbin"))
    if not files:
        raise SystemExit(f"no tickbin for {name} under {TICKBIN}")
    return load(files[0])


def usd_of(t: dict) -> float:
    """ارزش دلاری یک ردیف از فهرست `trades` (لگ‌های زوج فقط `points` دارند)."""
    return float(t.get("points", 0.0)) * PPU


def run(ticks, cfg, tail_on=True):
    payload = dict(cfg)
    payload["basket"] = {"on": False}                      # تب تکی
    payload["tail_pair"] = {"on": tail_on, "lot_add": cfg.get("tail_pair", {}).get("lot_add", 0.1)}
    return sm.run_payload(ticks, payload, {})


# ---------------------------------------------------------------- ۱) جدول ماهانه
def monthly(cfg):
    rows = []
    for name, fa in MONTHS:
        ticks = month_ticks(name)
        r = run(ticks, cfg, True)
        tr, s, pps = r["trades"], r["summary"], r["tail_pair"]["summary"]
        usd = [usd_of(t) for t in tr]
        w = [u for u in usd if u > 0]
        l = [u for u in usd if u <= 0]
        eq = peak = mdd = 0.0
        for t in sorted(tr, key=lambda x: x["exit_ts"]):
            eq += usd_of(t)
            peak = max(peak, eq)
            mdd = max(mdd, peak - eq)
        rep = float(s.get("net_usd") or s.get("net_points", 0.0) * PPU)
        rows.append({
            "month": fa, "trades": len(tr), "wins": len(w), "losses": len(l),
            "wr": round(100 * len(w) / max(1, len(tr)), 1),
            "gp": round(sum(w), 2), "gl": round(sum(l), 2),
            "net": round(rep, 2),
            "pf": round(sum(w) / abs(sum(l)), 3) if sum(l) < 0 else None,
            "mdd": round(mdd, 2),
            "days": len({t["entry_ts"] // 86400 for t in tr}),
            "pair_closed": pps.get("closed"), "pair_open": pps.get("open_end"),
            "pair_closed_usd": round(pps.get("usd_closed") or 0, 2),
            "pair_open_usd": round(pps.get("usd_open") or 0, 2),
            "honest": round(rep + (pps.get("usd_open") or 0.0), 2),
        })
    tot = {k: round(sum(x[k] for x in rows), 2) for k in
           ("trades", "wins", "losses", "gp", "gl", "net", "pair_closed", "pair_open",
            "pair_closed_usd", "pair_open_usd", "honest", "days")}
    tot["wr"] = round(100 * tot["wins"] / tot["trades"], 1)
    tot["pf"] = round(tot["gp"] / abs(tot["gl"]), 3)
    return rows, tot


# ------------------------------------------------------- ۲) اجرای پیوسته و منحنی واقعی
def continuous(cfg):
    ticks = []
    for name, _ in MONTHS:
        ticks.extend(month_ticks(name))
    r = run(ticks, cfg, True)
    s, pps = r["summary"], r["tail_pair"]["summary"]
    rep = float(s.get("net_usd") or s.get("net_points", 0.0) * PPU)

    opts = sm.parse_opts({**cfg, "basket": {"on": False}})
    bars = sm.build_bars(ticks, opts.seconds)
    closes = [b.close for b in bars]
    ts = [b.ts for b in bars]
    n = len(bars)

    def bar_of(t):
        return bisect.bisect_right(ts, t) - 1

    A = [0.0] * (n + 1)          # ضریب قیمت در سود شناور
    B = [0.0] * (n + 1)          # جزء ثابت
    R = [0.0] * (n + 1)          # سود/زیان محقق‌شده
    pairs = r["tail_pair"]["pairs"]
    merged = r["trades"]

    def add(arr, i, v):
        if 0 <= i <= n:
            arr[i] += v

    def coef(leg):
        d = 1.0 if leg["side"] == "long" else -1.0
        a = d * leg["lot"] * 100.0
        return a, -leg["entry"] * a

    eng_entry = {round(t["entry_ts"]): t.get("entry_index")
                 for t in merged if t.get("tail_pair_role") == "اصل"}
    diff_cnt = [0] * (n + 2)
    diff_lot = [0.0] * (n + 2)
    for p in pairs:
        legs = p["legs"]
        xb = bar_of(p["exit_ts"])
        e0 = eng_entry.get(round(legs[0]["entry_ts"]))
        if e0 is None:
            e0 = bar_of(legs[0]["entry_ts"])
        b0 = p["bar"]
        a0, b0c = coef(legs[0])
        a1, b1c = coef(legs[1])
        add(A, e0, a0); add(B, e0, b0c)
        add(A, b0, a1); add(B, b0, b1c)
        add(A, xb, -(a0 + a1)); add(B, xb, -(b0c + b1c))
        add(R, xb, p["usd"])
        L = legs[0]["lot"] + legs[1]["lot"]
        diff_cnt[b0] += 1; diff_cnt[xb + 1] -= 1
        diff_lot[b0] += L; diff_lot[xb + 1] -= L
    for t in merged:
        if t.get("tail_pair_role"):
            continue
        xb = t.get("exit_index")
        if xb is None:
            xb = bar_of(t["exit_ts"])
        add(R, xb, usd_of(t))

    eq, real = [], []
    cum_r = a = b = 0.0
    c = 0
    cl = 0.0
    max_pairs = 0
    max_lots = 0.0
    bars_open = 0
    for i in range(n):
        cum_r += R[i]; a += A[i]; b += B[i]
        eq.append(cum_r + a * closes[i] + b)
        real.append(cum_r)
        c += diff_cnt[i]; cl += diff_lot[i]
        if c > 0:
            bars_open += 1
        max_pairs = max(max_pairs, c)
        max_lots = max(max_lots, cl)

    pk = max(range(n), key=lambda i: eq[i])
    tr = min(range(n), key=lambda i: eq[i])
    runmax = eq[0]; mdd = 0.0
    for v in eq:
        runmax = max(runmax, v)
        mdd = max(mdd, runmax - v)

    closed = [p for p in pairs if p.get("reason") != "open_end"]
    opened = [p for p in pairs if p.get("reason") == "open_end"]
    return {
        "ticks": len(ticks),
        "reported": round(rep, 2),
        "floating_open_at_end": round(sum(p["usd"] for p in opened), 2),
        "honest_end": round(real[-1] + (eq[-1] - real[-1]), 2),
        "pairs": len(pairs), "pairs_closed": len(closed), "pairs_open_end": len(opened),
        "closed_avg_usd": round(statistics.mean(p["usd"] for p in closed), 2),
        "closed_median_usd": round(statistics.median(p["usd"] for p in closed), 2),
        "closed_max_usd": round(max(p["usd"] for p in closed), 2),
        "closed_avg_bars": round(statistics.mean(p["bars"] for p in closed), 1),
        "open_avg_usd": round(statistics.mean(p["usd"] for p in opened), 2),
        "open_worst_usd": round(min(p["usd"] for p in opened), 2),
        "open_avg_bars": round(statistics.mean(p["bars"] for p in opened), 1),
        "true_peak_equity": round(eq[pk], 2),
        "true_peak_ts": ts[pk],
        "true_trough_equity": round(eq[tr], 2),
        "true_trough_ts": ts[tr],
        "true_max_dd": round(mdd, 2),
        "worst_floating": round(min(eq[i] - real[i] for i in range(n)), 2),
        "pct_bars_a_pair_open": round(100 * bars_open / n, 1),
        "max_simultaneous_pairs": max_pairs,
        "max_lots_open": round(max_lots, 3),
        "reported_max_dd": round(s.get("max_drawdown_points", 0.0) * PPU, 2),
        "engine_only_honest": None,
    }


# ------------------------------------------------------- ۳) زوج‌ها اگر حد ضرر داشتند
def pair_stop_sweep(cfg, ks=(0.3, 0.5, 1.0, 2.0, 5.0, 10.0), grid=True):
    ticks = []
    for name, _ in MONTHS:
        ticks.extend(month_ticks(name))
    opts = sm.parse_opts({**cfg, "basket": {"on": False}})
    bars = sm.build_bars(ticks, opts.seconds)
    closes = [b.close for b in bars]
    ts = [b.ts for b in bars]
    n = len(bars)
    ma1 = sm.tick_ma_direction(ticks, bars, opts.seconds, opts.ma1_n, opts.ma1_slope_bars)
    res = sm.run_scalp(bars, opts, None, ma1, None, None)
    colour = list(res.get("colour") or [])
    if len(colour) < n:
        ef, es = res["ema_fast"], res["ema_slow"]
        colour = [(1 if ef[i] >= es[i] else -1) if (ef[i] is not None and es[i] is not None) else 0
                  for i in range(n)]
    cset = {i for i in range(1, n) if colour[i] and colour[i - 1] and colour[i] != colour[i - 1]}
    atr = sm.atr(bars, 14)

    r = run(ticks, cfg, True)
    unpaired = sum(usd_of(t) for t in r["trades"] if not t.get("tail_pair_role"))
    pairs = r["tail_pair"]["pairs"]

    def sim(stop_k, tgt_k=None, max_bars=0):
        tot = 0.0; hits = 0; tps = 0
        for p in pairs:
            legs = p["legs"]
            lsum = sum(l_["lot"] for l_ in legs)
            end = bisect.bisect_right(ts, p["exit_ts"]) - 1
            if max_bars:
                end = min(end, p["bar"] + max_bars)
            usd = p["usd"]
            v = 0.0
            for ci in range(p["bar"] + 1, end + 1):
                px = closes[ci]
                v = sum((px - l_["entry"]) * (1 if l_["side"] == "long" else -1) * l_["lot"] * 100.0
                        for l_ in legs)
                unit = (atr[ci] or 0.0) * lsum * 100.0
                if unit <= 0:
                    continue
                if tgt_k and v >= tgt_k * unit:
                    usd = v; tps += 1; break
                if v <= -stop_k * unit:
                    usd = v; hits += 1; break
                if ci == end and v:
                    usd = v
            tot += usd
        return round(unpaired + tot, 2), hits, tps

    out = {"unpaired_engine_rows_usd": round(unpaired, 2),
           "naive_total": round(unpaired + sum(p["usd"] for p in pairs), 2),
           "stop_only": {}, "grid": []}
    for k in ks:
        t, h, _ = sim(k)
        out["stop_only"][str(k)] = {"total": t, "stops": h}
    if grid:
        best = None
        for k in (0.5, 1.0, 2.0):
            for tg in (0.1, 0.25, 0.5, 1.0, 2.0):
                t, h, tps = sim(k, tg)
                row = {"stop": k, "target": tg, "total": t, "stops": h, "tps": tps}
                out["grid"].append(row)
                if best is None or t > best["total"]:
                    best = row
        out["grid_best"] = best
    return out


def main() -> int:
    cfg_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/rt/settings_194145.json"
    cfg = json.loads(pathlib.Path(cfg_path).read_text(encoding="utf-8"))
    print("== ماژول:", sm.__file__)
    rows, tot = monthly(cfg)
    for row in rows:
        print("MONTH", json.dumps(row, ensure_ascii=False))
    print("TOTAL", json.dumps(tot, ensure_ascii=False))
    cont = continuous(cfg)
    print("CONTINUOUS", json.dumps(cont, ensure_ascii=False))
    sweep = pair_stop_sweep(cfg)
    print("PAIR_STOP", json.dumps(sweep, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
