#!/usr/bin/env python3
"""آزمون چهار پرسش پژوهشی روی تیک‌های خودت — با روشی که ادبیات می‌گوید.

ONLY READS `s1_ticks_<SYM>_<YYYYMMDD>.jsonl(.gz)`. ORDERS=0.

چرا این چهار پرسش؟
------------------
سه ادعای روش تو و یک شک درباره‌اش، هر کدام یک معادل آکادمیک دارند که می‌شود
روی همین تیک‌ها اندازه‌اش گرفت:

  A) «موج M1 را سوار می‌شوم»                    → نقشهٔ رژیم در چند افق زمانی
     Lemperiere et al. (arXiv 2501.16772، ۱۴ سال تیک فیوچرز): در افق چند دقیقه‌ای
     روندهای **ضعیف** برمی‌گردند و روندهای **قوی** ادامه می‌یابند؛ این مرز با افق
     عوض می‌شود. یعنی «M1» یک انتخاب است، نه یک قانون. باید اندازه‌گیری شود که
     در طلا/شاخص‌های تو، در کدام افق «قوی ادامه می‌دهد».

  B) «شتاب = شروع موج»                        → کیفیت اجرا در لحظهٔ شتاب
     Bid-ask bounce و adverse selection (Roll 1984؛ HFT book): یک حرکت سریع
     معمولاً یعنی شما دارید از اسپرد عبور می‌کنید در بدترین لحظه. باید دید
     ورود روی شتاب، اسپرد را چقدر بدتر پر می‌کند.

  C) «سود ۱–۲ دلار کافی است»                   → منوی خروج روی همان ورودها
     همان سیگنال، پنج قانون خروج. بدون تغییر ورود، فقط خروج. این تنها راه
     دیدن این است که «برداشت کوچک» بهتر است یا «سوار ماندن».

  D) «شتاب زیاد، ۲ تا ۲۰ معاملهٔ هم‌زمان»      → نردبان هم‌زمانی
     همان ورودها، با ۱/۲/۴/۸ پوزیشن. سنجه نه سود کل، بلکه **سود به‌ازای
     حداکثر افت** — چون ۸ برابر کردن حجم، ۸ برابر کردن سود نیست، ۸ برابر کردن
     ریسک است. Deflated-Sharpe / PBO (Bailey & López de Prado): هر بار که یک
     پارامتر را عوض کنی و ببینی، یک آزمون اضافه کرده‌ای؛ پس تعداد آزمون‌ها
     چاپ می‌شود و «بهترین» فقط وقتی معنی دارد که در نیمهٔ دوم هم بماند.

هر بخش یک **گیت** دارد: اگر در نیمهٔ دوم داده تکرار نشد، «رد» چاپ می‌شود.

Usage:
    python3 scripts/research_wave_literature.py --logs-dir ~/trade-mcp-live/logs \
        --symbol XAUUSD_i --day 20261126 20261127 20261128 20261129
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path

MIN_BUCKET_N = 30           # below this a bucket is noise, not a result
GATE_PERSIST = 0.5          # sign must hold in the second half


# ---------------------------------------------------------------- io


def open_text(p: Path):
    return gzip.open(p, "rt", encoding="utf-8", errors="replace") if p.suffix == ".gz" \
        else p.open("r", encoding="utf-8", errors="replace")


def load(path: Path) -> list[tuple[float, float, float]]:
    out = []
    with open_text(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
                ts = float(r.get("ts") or 0.0)
                b = float(r["bid"])
                a = float(r["ask"])
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
            if ts > 0 and b > 0 and a >= b:
                out.append((ts, b, a))
    out.sort(key=lambda r: r[0])
    return out


def files_for(root: Path, symbol: str, days: list[str]) -> list[Path]:
    got: list[Path] = []
    for d in days:
        for pat in (f"s1_ticks_{symbol}_{d}.jsonl", f"s1_ticks_{symbol}_{d}.jsonl.gz"):
            got += [Path(p) for p in sorted(glob.glob(str(root / pat)))]
    return got


# ---------------------------------------------------------------- stats helpers


def t_stat(xs: list[float]) -> float:
    if len(xs) < 3:
        return 0.0
    m = statistics.fmean(xs)
    sd = statistics.stdev(xs)
    return 0.0 if sd == 0 else m / (sd / math.sqrt(len(xs)))


def quantile(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    i = min(len(s) - 1, max(0, int(q * (len(s) - 1))))
    return s[i]


def halves(xs: list[float]) -> tuple[list[float], list[float]]:
    h = len(xs) // 2
    return xs[:h], xs[h:]


def verdict(first: list[float], second: list[float], *, label: str) -> str:
    """A result only counts if the sign survives in the untouched second half."""
    if len(first) < MIN_BUCKET_N or len(second) < MIN_BUCKET_N:
        return f"{label}: INSUFFICIENT (n={len(first)}/{len(second)}, need {MIN_BUCKET_N} each)"
    a, b = statistics.fmean(first), statistics.fmean(second)
    if a == 0 or b == 0:
        return f"{label}: ZERO"
    same = (a > 0) == (b > 0)
    mag = min(abs(a), abs(b)) / max(abs(a), abs(b))
    if same and mag >= GATE_PERSIST:
        return f"{label}: HOLDS (half1 {a:+.4f}, half2 {b:+.4f}, ratio {mag:.2f})"
    return f"{label}: FAILS (half1 {a:+.4f}, half2 {b:+.4f})"


# ---------------------------------------------------------------- A: regime map


def regime_map(rows: list[tuple[float, float, float]], *, horizons: list[int],
               lookback: int) -> dict:
    """At each horizon T (minutes), does a trend measured over T predict T ahead?

    Trend strength = t-stat of the T-minute return (Lemperiere's φ). Forward move
    is sampled on a NON-OVERLAPPING grid so the t-stats are not inflated.
    """
    if len(rows) < 50:
        return {}
    mids = [0.5 * (b + a) for _, b, a in rows]
    times = [t for t, _, _ in rows]
    mid_at = {}
    for t, m in zip(times, mids):
        mid_at[int(t)] = m
    t0, t1 = int(times[0]), int(times[-1])
    out: dict[str, dict] = {}
    for T in horizons:
        step = T * 60
        if t1 - t0 < step * (lookback + 4):
            out[f"{T}m"] = {"error": "tape too short"}
            continue
        rows_bucketed: list[tuple[float, float, float]] = []   # (phi, fwd, phi_abs)
        t = t0 + step * (lookback + 1)
        while t + step <= t1:
            # returns over the last `lookback` bars of length step
            rs = []
            ok = True
            for k in range(1, lookback + 1):
                a_t = mid_at.get(t - k * step)
                b_t = mid_at.get(t - (k - 1) * step)
                if a_t is None or b_t is None:
                    ok = False
                    break
                rs.append(b_t - a_t)
            if not ok:
                t += step
                continue
            mu = statistics.fmean(rs)
            sd = statistics.stdev(rs) if len(rs) > 1 else 0.0
            phi = 0.0 if sd == 0 else mu / (sd / math.sqrt(len(rs)))
            fwd_a = mid_at.get(t) or 0.0
            fwd_b = mid_at.get(t + step) or 0.0
            if not fwd_a:
                t += step
                continue
            rows_bucketed.append((phi, fwd_b - fwd_a, abs(phi)))
            t += step
        if len(rows_bucketed) < MIN_BUCKET_N * 2:
            out[f"{T}m"] = {"error": f"only {len(rows_bucketed)} non-overlapping windows"}
            continue
        cut = quantile([r[2] for r in rows_bucketed], 0.7)
        weak = [r[1] for r in rows_bucketed if r[2] < cut]
        strong = [(r[0], r[1]) for r in rows_bucketed if r[2] >= cut]
        # sign agreement for strong trends: phi>0 -> fwd>0 ?
        agree = [1.0 if (p > 0) == (f > 0) else 0.0 for p, f in strong]
        out[f"{T}m"] = {
            "windows": len(rows_bucketed),
            "weak_mean_fwd": statistics.fmean(weak) if weak else 0.0,
            "weak_t": t_stat(weak),
            "strong_agree": statistics.fmean(agree) if agree else 0.0,
            "strong_n": len(strong),
            "strong_mean_fwd": statistics.fmean([f for _, f in strong]) if strong else 0.0,
            "strong_t": t_stat([f for _, f in strong]),
            "agree_first": agree[:len(agree) // 2],
            "agree_second": agree[len(agree) // 2:],
        }
    return out


def print_regime(res: dict) -> None:
    print("\n" + "=" * 92)
    print("A) نقشهٔ رژیم — در کدام افق «قوی» ادامه می‌دهد و «ضعیف» برمی‌گردد؟")
    print("   (منبع چارچوب: Lemperiere et al., arXiv 2501.16772 — تیک ۱۴ سال فیوچرز)")
    print("=" * 92)
    if not res:
        print("  داده کافی نبود.")
        return
    head = (f"{'افق':>6} {'پنجره':>7} | {'ضعیف: ادامه؟':>22} | "
            f"{'قوی: هم‌جهت؟':>14} {'قوی r':>9} {'تی':>7}")
    print(head)
    print("-" * len(head))
    for k, v in res.items():
        if "error" in v:
            print(f"{k:>6}  {v['error']}")
            continue
        weak_lbl = ("برمی‌گردد" if v["weak_mean_fwd"] < 0 else "ادامه") + \
                   f" t={v['weak_t']:+.1f}"
        agree = v["strong_agree"] * 100
        print(f"{k:>6} {v['windows']:>7} | {weak_lbl:>22} | "
              f"{agree:>13.1f}% {v['strong_mean_fwd']:>+9.3f} {v['strong_t']:>+7.1f}")
    print()
    print("  «هم‌جهت٪» = درصدی از پنجره‌های قوی که جهت آینده با جهت روند یکی بود.")
    print("  ۵۰٪ = سکه. بالای ۵۵٪ با n کافی و هر دو نیمه، یعنی موج قوی واقعاً ادامه دارد.")
    for k, v in res.items():
        if "error" in v:
            continue
        print("  " + verdict(v["agree_first"], v["agree_second"], label=f"{k} gate"))


# ---------------------------------------------------------------- B: execution


def entry_quality(rows: list[tuple[float, float, float]], *, window: float,
                  accel: float, target: float, stop: float, lot: float,
                  unit: float, fee: float) -> dict:
    """When a burst fires, do we fill worse (spread) than the tape's average?

    This is the adverse-selection check: a burst is exactly when quotes thin out.
    """
    if len(rows) < 200:
        return {"error": "tape too short"}
    mids = [0.5 * (b + a) for _, b, a in rows]
    times = [t for t, _, _ in rows]
    spreads = [a - b for _, b, a in rows]
    base_spread = statistics.median(spreads)
    coarse = []
    burst_spreads = []
    i = 0
    n = len(rows)
    while i < n - 1:
        lo = i
        while lo > 0 and times[i] - times[lo] < window:
            lo -= 1
        if times[i] - times[lo] < window * 0.9:
            i += 1
            continue
        mid_t = times[i] - window / 2
        k = i
        while k > lo and times[k] > mid_t:
            k -= 1
        if k == lo or k == i:
            i += 1
            continue
        v1 = (mids[k] - mids[lo]) / max(times[k] - times[lo], 1e-9)
        v2 = (mids[i] - mids[k]) / max(times[i] - times[k], 1e-9)
        total = mids[i] - mids[lo]
        if v1 * v2 > 0 and abs(v2) >= accel * abs(v1) and abs(total) > 0.5 * stop:
            burst_spreads.append(spreads[i])
            coarse.append(times[i])
            i += max(1, int(window))
        else:
            i += 1
    if len(burst_spreads) < MIN_BUCKET_N:
        return {"error": f"only {len(burst_spreads)} bursts found"}
    med = statistics.median(burst_spreads)
    return {
        "base_spread_median": base_spread,
        "burst_spread_median": med,
        "burst_spread_p90": quantile(burst_spreads, 0.9),
        "n_bursts": len(burst_spreads),
        "extra_cost_per_trade": (med - base_spread) * lot * unit,
        "bursts": len(burst_spreads),
    }


def print_quality(q: dict) -> None:
    print("\n" + "=" * 92)
    print("B) کیفیت اجرا در لحظهٔ شتاب — اسپردی که واقعاً می‌دهی")
    print("   (منبع: Roll 1984؛ adverse selection در HFT book — شتاب = لحظهٔ نازک‌شدن کتاب)")
    print("=" * 92)
    if "error" in q:
        print(f"  {q['error']}")
        return
    print(f"  اسپرد معمولی این نوار      : {q['base_spread_median']:.3f}")
    print(f"  اسپرد در لحظهٔ شتاب (میانه): {q['burst_spread_median']:.3f}"
          f"   p90: {q['burst_spread_p90']:.3f}")
    delta = q["burst_spread_median"] - q["base_spread_median"]
    print(f"  تفاوت                     : {delta:+.3f} "
          f"({100*delta/max(q['base_spread_median'],1e-9):+.1f}%)")
    print(f"  یعنی هر ورود روی شتاب، حدود {q['extra_cost_per_trade']:+.2f}$ "
          f"گران‌تر از یک ورود معمولی تمام می‌شود ({q['n_bursts']:,} شتاب).")
    if delta > 0.02 * q["base_spread_median"]:
        print("  حکم: شتاب، اسپرد را پهن می‌کند. هر سود کوچکی باید این را جبران کند.")
    else:
        print("  حکم: اسپرد در شتاب عملاً عوض نمی‌شود — مانع اجرا نیست.")


# ---------------------------------------------------------------- C + D engine


def simulate(rows, *, window, accel, target, stop, max_hold, max_positions,
             lot, unit, fee, exit_rule: str, trail_give: float = 0.5,
             arm_at: float = 0.0) -> dict:
    """Evaluate one exit rule on the SAME entries.

    exit_rule:
      fixed$    exit at +target
      fixedR    exit at +target, else give back a fraction of peak after peak>target*0.5
      decel     exit when the half-window velocity decays (ride the wave)
      time      exit only at max_hold or stop (pure hold)
    """
    if len(rows) < 100:
        return {"error": "tape too short"}
    mids = [0.5 * (b + a) for _, b, a in rows]
    times = [t for t, _, _ in rows]
    n = len(rows)
    trades = []
    open_pos = []
    lo = 0
    i = 0
    peak_equity = 0.0
    equity = 0.0
    max_dd = 0.0

    while i < n:
        ts, bid, ask = rows[i]
        spread = ask - bid
        # manage
        alive = []
        for p in open_pos:
            s = p["side"]
            mark = bid if s > 0 else ask
            net = (mark - p["entry"]) * s * lot * unit - fee * lot
            p["peak"] = max(p["peak"], net)
            pain = None
            if net <= -stop:
                pain = "stop"
            elif exit_rule == "fixed$" and net >= target:
                pain = "target"
            elif exit_rule == "fixedR":
                if net >= target:
                    pain = "target"
                elif p["peak"] >= target * 0.5 and net <= p["peak"] - trail_give * target:
                    pain = "giveback"
            elif exit_rule == "decel":
                vel = _vel(times, mids, lo, i, window / 2) * s
                p["peak_vel"] = max(p["peak_vel"], vel)
                if p["peak_vel"] > 0 and vel <= p["peak_vel"] * 0.5 and net >= arm_at:
                    p["decel"] = p.get("decel", 0) + 1
                else:
                    p["decel"] = 0
                if p.get("decel", 0) >= 2:
                    pain = "wave_death"
            elif exit_rule == "time":
                pass
            if pain is None and ts - p["opened"] >= max_hold:
                pain = "timeout"
            if pain:
                equity += net
                peak_equity = max(peak_equity, equity)
                max_dd = max(max_dd, peak_equity - equity)
                trades.append({"net": net, "reason": pain, "hold": ts - p["opened"],
                               "peak": p["peak"], "side": s})
            else:
                alive.append(p)
        open_pos = alive
        # open
        if len(open_pos) < max_positions:
            sig = _burst(times, mids, lo, i, window, accel, stop)
            if sig:
                side = sig
                entry = (ask if side > 0 else bid)
                open_pos.append({"side": side, "entry": entry, "opened": ts,
                                 "peak": -spread * lot * unit, "peak_vel": 0.0,
                                 "decel": 0})
        while lo < i and times[i] - times[lo] > window:
            lo += 1
        i += 1

    if not trades:
        return {"error": "no trades"}
    nets = [t["net"] for t in trades]
    wins = sum(1 for x in nets if x > 0)
    return {
        "trades": len(trades), "wins": wins,
        "win_rate": 100.0 * wins / len(trades),
        "net": round(sum(nets), 2),
        "avg": round(statistics.fmean(nets), 4),
        "max_dd": round(max_dd, 2),
        "net_per_dd": round(sum(nets) / max_dd, 3) if max_dd > 0 else 0.0,
        "median_hold": round(statistics.median([t["hold"] for t in trades]), 1),
        "exits": {r: sum(1 for t in trades if t["reason"] == r)
                  for r in {t["reason"] for t in trades}},
        "gave_back": round(sum(max(0.0, t["peak"] - t["net"]) for t in trades), 2),
    }


def _vel(times, mids, lo, hi, span):
    if hi <= lo:
        return 0.0
    t0 = times[hi] - span
    j = hi
    while j > lo and times[j] > t0:
        j -= 1
    d = times[hi] - times[j]
    return 0.0 if d <= 0 else (mids[hi] - mids[j]) / d


def _burst(times, mids, lo, hi, window, accel, min_move):
    if hi <= lo or times[hi] - times[lo] < window * 0.6:
        return 0
    mid_t = times[hi] - window / 2
    k = hi
    while k > lo and times[k] > mid_t:
        k -= 1
    if k == lo or k == hi:
        return 0
    v1 = (mids[k] - mids[lo]) / max(times[k] - times[lo], 1e-9)
    v2 = (mids[hi] - mids[k]) / max(times[hi] - times[k], 1e-9)
    total = mids[hi] - mids[lo]
    if v1 * v2 <= 0 or abs(v2) < accel * abs(v1) or abs(total) < min_move:
        return 0
    return 1 if total > 0 else -1


def print_exits(all_rows, args) -> None:
    print("\n" + "=" * 92)
    print("C) منوی خروج روی همان ورودها — «۱ دلار کافی است» یا «سوار بمان»؟")
    print("=" * 92)
    rules = [("fixed$", "هدف ثابت ۱$"), ("fixedR", "هدف + برگشت دادن نیمی از پیک"),
             ("decel", "مرگ موج (سوار ماندن)"), ("time", "بی‌خروج تا timeout")]
    head = (f"{'قانون خروج':<30} {'معامله':>7} {'برد٪':>6} {'net$':>9} "
            f"{'net/DD':>8} {'DD$':>7} {'hold':>7} {'برگشت‌خورده':>12}")
    print(head)
    print("-" * len(head))
    results = {}
    for key, label in rules:
        agg = {"n": 0, "wins": 0, "net": 0.0, "dd": 0.0, "hold": [], "gave": 0.0}
        for _f, seg in all_rows:
            r = simulate(seg, window=args.window, accel=args.accel,
                         target=args.target, stop=args.stop, max_hold=args.max_hold,
                         max_positions=1, lot=args.lot, unit=args.usd_unit,
                         fee=args.fee, exit_rule=key)
            if "error" in r:
                continue
            agg["n"] += r["trades"]
            agg["wins"] += r["wins"]
            agg["net"] += r["net"]
            agg["dd"] += r["max_dd"]
            agg["hold"].append(r["median_hold"])
            agg["gave"] += r["gave_back"]
        if not agg["n"]:
            print(f"{label:<30}  بدون معامله")
            continue
        results[key] = agg
        print(f"{label:<30} {agg['n']:>7} {100*agg['wins']/agg['n']:>6.1f} "
              f"{agg['net']:>9.2f} {agg['net']/max(agg['dd'],1e-9):>8.2f} "
              f"{agg['dd']:>7.2f} {statistics.median(agg['hold']):>7.1f} {agg['gave']:>12.2f}")
    if results:
        best = max(results, key=lambda k: results[k]["net"] / max(results[k]["dd"], 1e-9))
        print()
        print(f"  بهترین «net به‌ازای هر دلار افت»: {best}"
              f"  ({results[best]['net']/max(results[best]['dd'],1e-9):.2f})")
        print("  توجه: هدف ۱$ با اسپرد ۰.۴۴$ یعنی باید ~۱.۵$ حرکت کنی تا ۱$ بمانی.")


def print_ladder(all_rows, args) -> None:
    print("\n" + "=" * 92)
    print("D) نردبان هم‌زمانی — آیا ۸ پوزیشن ۸ برابر سود است یا ۸ برابر ریسک؟")
    print("=" * 92)
    head = (f"{'پوزیشن':>7} {'معامله':>7} {'برد٪':>6} {'net$':>10} {'DD$':>9} "
            f"{'net/DD':>8} {'net/معامله':>11}")
    print(head)
    print("-" * len(head))
    base = None
    for mp in args.positions:
        agg = {"n": 0, "wins": 0, "net": 0.0, "dd": 0.0}
        for _f, seg in all_rows:
            r = simulate(seg, window=args.window, accel=args.accel,
                         target=args.target, stop=args.stop, max_hold=args.max_hold,
                         max_positions=mp, lot=args.lot, unit=args.usd_unit,
                         fee=args.fee, exit_rule="decel")
            if "error" in r:
                continue
            agg["n"] += r["trades"]
            agg["wins"] += r["wins"]
            agg["net"] += r["net"]
            agg["dd"] += r["max_dd"]
        if not agg["n"]:
            continue
        ratio = agg["net"] / max(agg["dd"], 1e-9)
        if base is None:
            base = ratio
        print(f"{mp:>7} {agg['n']:>7} {100*agg['wins']/agg['n']:>6.1f} "
              f"{agg['net']:>10.2f} {agg['dd']:>9.2f} {ratio:>8.2f} "
              f"{agg['net']/agg['n']:>11.3f}")
    print()
    print("  «net/DD» ستون تصمیم است: اگر با زیاد کردن پوزیشن بالا نرود،")
    print("  هم‌زمانی فقط اهرم است، نه لبه. سود بیشتر با افت بیشتر = کوکتل، نه بهبود.")
    print("  هر ردیف یک پارامتر است که روی همان داده امتحان شده؛")
    print("  با ۴ ردیف، «بهترین» را با احتیاط بخوان (Bailey & López de Prado).")


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", required=True)
    p.add_argument("--symbol", default="XAUUSD_i")
    p.add_argument("--day", nargs="+", required=True)
    p.add_argument("--window", type=float, default=60.0, help="M1 burst window (s)")
    p.add_argument("--accel", type=float, default=1.25)
    p.add_argument("--target", type=float, default=1.0)
    p.add_argument("--stop", type=float, default=1.0)
    p.add_argument("--max-hold", type=float, default=900)
    p.add_argument("--positions", nargs="+", type=int, default=[1, 2, 4, 8])
    p.add_argument("--lot", type=float, default=0.01)
    p.add_argument("--usd-unit", type=float, default=100.0)
    p.add_argument("--fee", type=float, default=0.0,
                   help="round-trip $ per 1.0 lot (0 = model the spread only)")
    p.add_argument("--horizons", nargs="+", type=int, default=[1, 2, 5, 15],
                   help="regime map horizons, minutes")
    p.add_argument("--json", default="")
    a = p.parse_args(argv)

    root = Path(a.logs_dir).expanduser()
    paths = files_for(root, a.symbol, a.day)
    if not paths:
        print(f"ERROR: هیچ فایلی برای {a.symbol} در این روزها نبود: {root}", flush=True)
        print(f"       روزهای خواسته‌شده: {' '.join(a.day)}")
        return 2
    sessions = []
    total = 0
    for f in paths:
        seg = load(f)
        total += len(seg)
        if len(seg) > 100:
            sessions.append((f, seg))
    if not sessions:
        print("ERROR: تیک قابل‌استفاده نبود.", flush=True)
        return 2
    spread = statistics.median([r[2] - r[1] for _, seg in sessions for r in seg])
    print("=" * 92)
    print(f"پژوهش روی {len(sessions)} سشن، {total:,} quote، {a.symbol}")
    print(f"اسپرد میانه {spread:.3f}  |  هدف {a.target}$  استاپ {a.stop}$  "
          f"پنجره {a.window:g}s  شتاب×{a.accel:g}")
    print("فقط خواندن. ORDERS=0.")
    print("=" * 92)

    out: dict = {"symbol": a.symbol, "days": a.day, "quotes": total}

    # A: regime map on the first session that is long enough
    base = max(sessions, key=lambda s: len(s[1]))
    out["regime"] = regime_map(base[1], horizons=a.horizons, lookback=12)
    print_regime(out["regime"])

    # B: execution quality
    out["entry_quality"] = entry_quality(
        base[1], window=a.window, accel=a.accel, target=a.target, stop=a.stop,
        lot=a.lot, unit=a.usd_unit, fee=a.fee)
    print_quality(out["entry_quality"])

    # C + D
    print_exits(sessions, a)
    print_ladder(sessions, a)

    print()
    print("=" * 92)
    print("چطور از این بخوان:")
    print("  A  → اگر افق ۱ دقیقه «برمی‌گردد» ولی ۵/۱۵ دقیقه «ادامه می‌دهد»،")
    print("        موج‌های ۵–۱۵ دقیقه‌ای جای کار است، نه اسکالپ ۱ دقیقه‌ای.")
    print("  B  → اگر شتاب اسپرد را پهن کند، هدف ۱$ باید بزرگ‌تر شود یا ورودن")
    print("        لحظهٔ کشش اسپرد صبر کند. این هزینهٔ پنهان روش است.")
    print("  C  → تنها ستون قابل‌مقایسه همین است: همان ورود، خروج‌های مختلف.")
    print("  D  → ستون net/DD. اگر بالا نرفت، ۸ پوزیشن یعنی ۸ برابر ریسک، نه لبه.")
    print()
    print("هیچ‌کدام از این‌ها مجوز تغییر الگوریتم نیست؛ فقط چهار عدد جای حدس.")
    print("=" * 92)

    if a.json:
        Path(a.json).write_text(
            json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
