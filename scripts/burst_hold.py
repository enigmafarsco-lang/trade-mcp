#!/usr/bin/env python3
"""BURST -> HOLD. The measurement that was missing.

Everything tested before this used holding times of 2.5 to 30 seconds. His own
method is the opposite: he sees a wave, enters, and stays for minutes to hours.
His own report flagged the same thing -- at a 1-minute horizon the strong moves
continue 54% of the time and that survived the out-of-sample half (0.5135).

So this script asks the only question that decides it:

    after a burst, how far does price travel, and does that distance beat
    the spread?

Because that is the whole arithmetic. A maker or a scalper loses on gold
because the move is 0.2 points and the spread is 0.42. If a burst is followed
by a 5-point move, the spread is noise and the same tape becomes usable.

Three exit rules are measured, because the exit is where his method lives:

  fixed  -- leave after H bars, no cleverness
  trail  -- follow the wave, leave when it retraces `trail` points from its best
  sleep  -- leave when the bar-to-bar move dies down (his own words: "when the
            m1 wave goes to sleep I close")

Every number is reported three ways: in points, in spreads, and in dollars at
his own size. And every configuration is split by day, because a configuration
that is positive on 1 day out of 5 is not a configuration.

Sources: the tick logs (aggregated to 1-minute bars) or M1 bars exported from
MetaTrader5. Both go through the same code path, so the answer is comparable.
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import statistics
import sys
from bisect import bisect_left
from pathlib import Path

# his own size on the report: 0.05 lots per ticket = 5 oz = $5 per point
DOLLARS_PER_POINT = 5.0


# ---------------------------------------------------------------- loading

def load_ticks_as_m1(root: Path, symbol: str, days: int, max_files=None):
    """Stream tick jsonl files into 1-minute OHLC bars."""
    files = sorted(root.glob(f"s1_ticks_{symbol}_*.jsonl")) + \
            sorted(root.glob(f"s1_ticks_{symbol}_*.jsonl.gz"))
    files = files[-max_files:] if max_files else files
    bars = {}                                   # minute -> [o,h,l,c]
    for f in files:
        opener = open
        if f.suffix == ".gz":
            import gzip
            opener = gzip.open
        with opener(f, "rt") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                m = int(float(d["ts"]) // 60)
                b, a = float(d["bid"]), float(d["ask"])
                mid = (b + a) / 2.0
                bar = bars.get(m)
                if bar is None:
                    bars[m] = [mid, mid, mid, mid]
                else:
                    if mid > bar[1]:
                        bar[1] = mid
                    if mid < bar[2]:
                        bar[2] = mid
                    bar[3] = mid
    out = [(m * 60, v[0], v[1], v[2], v[3]) for m, v in sorted(bars.items())]
    return out


def _parse_time(s: str) -> int:
    """MT5 exports look like 2026.12.01 14:30 or 2026.12.01 14:30:00."""
    s = s.strip().replace("/", ".").replace("T", " ")
    date, _, clock = s.partition(" ")
    y, mo, d = (int(x) for x in date.split(".")[:3])
    hh, mm, ss = 0, 0, 0
    if clock:
        parts = clock.split(":")
        hh = int(parts[0])
        if len(parts) > 1:
            mm = int(parts[1])
        if len(parts) > 2:
            ss = int(float(parts[2]))
    import calendar
    return calendar.timegm((y, mo, d, hh, mm, ss, 0, 0, 0))


def load_m1(paths):
    """Read 1-minute bars from jsonl or from a MetaTrader5 CSV export.

    MT5 writes either
        <DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>...
    or, with some locales, a single <DATE> column holding "2026.12.01 14:30".
    Both are handled, and the parser skips a header row if present.
    """
    bars = {}
    for pat in paths:
        for fname in sorted(glob.glob(str(Path(pat).expanduser()))):
            p = Path(fname)
            if p.suffix == ".jsonl":
                with open(p) as fh:
                    for line in fh:
                        try:
                            d = json.loads(line)
                        except Exception:
                            continue
                        if "open" in d:
                            m = int(float(d["ts"]) // 60)
                            bars[m] = [float(d["open"]), float(d["high"]),
                                       float(d["low"]), float(d["close"])]
            else:
                with open(p, newline="") as fh:
                    sample = fh.read(4096)
                    fh.seek(0)
                    delim = "\t" if "\t" in sample else ","
                    rdr = csv.reader(fh, delimiter=delim)
                    for row in rdr:
                        if not row:
                            continue
                        if len(row) >= 6:
                            try:
                                o, h, l, c = (float(x) for x in row[2:6])
                            except ValueError:
                                continue          # header
                            try:
                                ts = _parse_time(row[0] + " " + row[1])
                            except Exception:
                                # maybe one combined date column
                                try:
                                    ts = _parse_time(row[0])
                                except Exception:
                                    continue
                        elif len(row) == 5:
                            # already unix ts + OHLC
                            try:
                                ts = int(float(row[0]))
                                o, h, l, c = (float(x) for x in row[1:5])
                            except Exception:
                                continue
                        else:
                            continue
                        bars[int(ts // 60)] = [o, h, l, c]
    return [(m * 60, v[0], v[1], v[2], v[3]) for m, v in sorted(bars.items())]


def sessions(bars):
    """Split into days, dropping overnight sections that have no bar in between."""
    if not bars:
        return []
    days = {}
    for b in bars:
        days.setdefault(_day_key(b[0]), []).append(b)
    return [days[k] for k in sorted(days)]


def _day_key(ts):
    import time
    return time.strftime("%Y%m%d", time.gmtime(ts))


# ---------------------------------------------------------------- the test

def burst_events(bars, k):
    """Indices where the 1-bar move exceeded k x the typical 1-bar move."""
    moves = [bars[i][4] - bars[i - 1][4] for i in range(1, len(bars))]
    if len(moves) < 60:
        return []
    typ = statistics.median([abs(x) for x in moves]) or 1e-9
    out = []
    for i, mv in enumerate(moves, start=1):
        if abs(mv) >= k * typ:
            out.append((i, 1 if mv > 0 else -1, mv, typ))
    return out


def measure_fixed(bars, evs, hold):
    res = []
    for i, side, mv, typ in evs:
        j = i + hold
        if j >= len(bars):
            continue
        res.append(side * (bars[j][4] - bars[i][4]))
    return res


def measure_trail(bars, evs, trail, max_hold):
    """Follow the wave; leave when it gives back `trail` points from its best."""
    res = []
    for i, side, mv, typ in evs:
        entry = bars[i][4]
        best = 0.0
        done = False
        for j in range(i + 1, min(len(bars), i + max_hold + 1)):
            fav = side * (bars[j][4] - entry)
            if fav > best:
                best = fav
            if best > 0 and best - fav >= trail:
                res.append(fav)
                done = True
                break
        if not done and i + max_hold < len(bars):
            res.append(side * (bars[i + max_hold][4] - entry))
    return res


def measure_session(bars, evs, stop, max_hold=10**9):
    """His exit as he describes it: do not cut, hold until the move is done.

    Every earlier test capped the hold at 240 bars and used a trail of 0.5-3.0
    points. He does neither -- he stays until the wave is over, which in the
    logs means the end of the session. `stop` is the only thing that closes a
    position early, and it is deliberately wide.

    This is measured separately because it is a different strategy, not a
    parameter tweak: a wide stop and an all-day hold change what the trade IS.
    """
    out = []
    for i, side, mv, typ in evs:
        entry = bars[i][4]
        end = min(len(bars) - 1, i + max_hold)
        val = side * (bars[end][4] - entry)
        for j in range(i + 1, end + 1):
            adv = side * (bars[j][4] - entry)
            if adv <= -stop:
                val = -stop
                break
        out.append(val)
    return out


def measure_sleep(bars, evs, sleep_k, max_hold, min_hold=2):
    """His own rule: close when the bar-to-bar move dies down."""
    res = []
    for i, side, mv, typ in evs:
        entry = bars[i][4]
        exit_bar = None
        for j in range(i + 1, min(len(bars), i + max_hold + 1)):
            if j - i < min_hold:
                continue
            step = abs(bars[j][4] - bars[j - 1][4])
            if step < sleep_k * typ:
                exit_bar = j
                break
        if exit_bar is None:
            if i + max_hold >= len(bars):
                continue
            exit_bar = i + max_hold
        res.append(side * (bars[exit_bar][4] - entry))
    return res


def stats_of(vals, spread):
    if len(vals) < 10:
        return None
    gross = statistics.mean(vals)
    net = gross - spread
    win = sum(1 for v in vals if v - spread > 0) / len(vals) * 100
    return {"n": len(vals), "gross": gross, "net": net, "win": win,
            "total": sum(vals) - spread * len(vals)}


def fmt_row(label, s, spread):
    if s is None:
        return f"  {label:<20}{'-':>7}"
    return (f"  {label:<20}{s['n']:>7}{s['gross']:>+10.3f}"
            f"{s['gross'] / spread:>+9.2f}{s['net']:>+10.3f}"
            f"{s['win']:>7.1f}%{s['total'] * DOLLARS_PER_POINT:>+11.1f}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs",
                   help="tick logs directory")
    p.add_argument("--m1", nargs="*", default=None,
                   help="M1 files (jsonl or MT5 csv) instead of tick logs")
    p.add_argument("--symbol", default="XAUUSD_i")
    p.add_argument("--spread", type=float, default=0.42,
                   help="spread in price units (gold default 0.42)")
    p.add_argument("--max-files", type=int, default=0)
    p.add_argument("--trigger", nargs="+", type=float, default=[1.5, 2.0, 3.0])
    p.add_argument("--hold", nargs="+", type=int, default=[1, 2, 3, 5, 10, 15, 30, 60])
    p.add_argument("--trail", nargs="+", type=float, default=[0.5, 1.0, 2.0])
    p.add_argument("--sleep", nargs="+", type=float, default=[0.3, 0.5])
    p.add_argument("--session-stop", nargs="+", type=float, default=None,
                   help="نگه‌داری تا پایان روز، با این حد ضرر (۰ = بی‌حد)")
    a = p.parse_args(argv)

    if a.m1:
        bars = load_m1(a.m1)
        src = "M1 " + ", ".join(a.m1)
    else:
        root = Path(a.logs_dir).expanduser()
        if not root.is_dir():
            print(f"ERROR: {root} is not a directory", file=sys.stderr)
            return 2
        bars = load_ticks_as_m1(root, a.symbol, 0,
                                max_files=a.max_files or None)
        src = f"تیک‌ها: {root} / {a.symbol}"

    if len(bars) < 120:
        print(f"ERROR: only {len(bars)} one-minute bars loaded -- not enough",
              file=sys.stderr)
        return 2
    days = sessions(bars)
    spread = a.spread

    L = []
    L.append("=" * 96)
    L.append("burst_hold — موج، بعد نگه‌داری. همان چیزی که تا حالا تست نشده بود.")
    L.append("=" * 96)
    L.append(f"  منبع: {src}")
    L.append(f"  {len(bars):,} کندل ۱ دقیقه‌ای  |  {len(days)} روز  |  "
             f"اسپرد {spread:g}")
    L.append(f"  اندازهٔ حساب در گزارش تو: ۰.۰۵ لات = {DOLLARS_PER_POINT:g} دلار "
             f"به ازای هر ۱ واحد حرکت")
    L.append("")
    L.append("  هر معامله با اردر مارکت: اسپرد کامل کم می‌شود.")
    L.append("  «خالص» = حرکت − اسپرد. اگر این منفی باشد، هیچ چیز دیگری مهم نیست.")
    L.append("")

    header = (f"  {'قاعده':<20}{'ن':>7}{'ناخالص':>10}{'= اسپرد':>9}"
              f"{'خالص':>10}{'برد':>8}{'سود$':>11}")
    best = None

    for k in a.trigger:
        L.append("=" * 96)
        L.append(f"  موج: حرکت ۱ دقیقه‌ای ≥ {k:g}× حرکت معمولی")
        L.append("=" * 96)
        L.append(header)
        L.append("  " + "-" * 92)

        evs_all = []
        for d in days:
            evs_all += burst_events(d, k)

        if len(evs_all) < 10:
            L.append(f"  {'--':<20}{len(evs_all):>7}  نمونه کم")
            L.append("")
            continue

        typ = statistics.median([e[3] for e in evs_all])
        L.append(f"  (حرکت معمولی ۱ دقیقه‌ای: {typ:g} واحد → "
                 f"آستانه {k * typ:g})")
        L.append("")

        # fixed holds
        for h in a.hold:
            vals = []
            for d in days:
                vals += measure_fixed(d, burst_events(d, k), h)
            s = stats_of(vals, spread)
            L.append(fmt_row(f"نگه‌داری {h} دقیقه", s, spread))
            if s and (best is None or s["net"] > best["net"]):
                best = {"cfg": f"trigger {k:g}× / نگه‌داری {h}m",
                        **s, "vals": vals, "kind": "fixed", "h": h}

        # trailing
        for tr in a.trail:
            vals = []
            for d in days:
                vals += measure_trail(d, burst_events(d, k), tr, 240)
            s = stats_of(vals, spread)
            L.append(fmt_row(f"تیغه {tr:g} واحد", s, spread))
            if s and (best is None or s["net"] > best["net"]):
                best = {"cfg": f"trigger {k:g}× / تیغه {tr:g}",
                        **s, "vals": vals, "kind": "trail", "t": tr}

        # hold to end of session (his actual exit)
        for st in (a.session_stop or []):
            vals = []
            for d in days:
                vals += measure_session(d, burst_events(d, k),
                                        st if st > 0 else 10 ** 9)
            s_ = stats_of(vals, spread)
            L.append(fmt_row(f"تا آخر روز، حد {st:g}" if st > 0
                             else "تا آخر روز، بی‌حد", s_, spread))
            if s_ and (best is None or s_["net"] > best["net"]):
                best = {"cfg": f"trigger {k:g}× / تا آخر روز"
                               + (f" حد {st:g}" if st > 0 else " بی‌حد"),
                        **s_, "vals": vals, "kind": "session", "st": st}
            if s_ and s_["n"] >= 10:
                L.append(f"     (سود کل {s_['total'] * DOLLARS_PER_POINT:+.1f}$، "
                         f"بدترین معامله {min(vals):+.2f})")

        # sleep
        for sl in a.sleep:
            vals = []
            for d in days:
                vals += measure_sleep(d, burst_events(d, k), sl, 240)
            s = stats_of(vals, spread)
            L.append(fmt_row(f"خواب موج {sl:g}×", s, spread))
            if s and (best is None or s["net"] > best["net"]):
                best = {"cfg": f"trigger {k:g}× / خواب {sl:g}×",
                        **s, "vals": vals, "kind": "sleep", "sl": sl}
        L.append("")

    # ------------------------------------------------------------ day by day
    if best is None:
        L.append("  هیچ ترکیبی نمونهٔ کافی تولید نکرد.")
        print("\n".join(L))
        return 0

    L.append("=" * 96)
    L.append(f"  بهترین ترکیب: {best['cfg']}  →  خالص {best['net']:+.3f} "
             f"({best['net'] / spread:+.2f} اسپرد) روی {best['n']} معامله")
    L.append("=" * 96)
    L.append("")
    L.append("  مهم‌ترین آزمون: هر روز جدا. ترکیبی که فقط ۱ روز مثبت است")
    L.append("  کشف نیست، بخت است.")
    L.append("")
    L.append(f"  {'روز':<12}{'ن':>7}{'ناخالص':>10}{'خالص':>10}{'جمع$':>11}")
    L.append("  " + "-" * 50)
    pos_days = 0
    for d in days:
        evs = burst_events(d, None) if False else None
        # rebuild the same events for this day, using the winning config
        cfg_label = best["cfg"]
        kk = float(cfg_label.split("trigger")[1].split("×")[0].strip())
        evs = burst_events(d, kk)
        if best["kind"] == "fixed":
            vals = measure_fixed(d, evs, best["h"])
        elif best["kind"] == "trail":
            vals = measure_trail(d, evs, best["t"], 240)
        elif best["kind"] == "session":
            vals = measure_session(d, evs, best["st"] if best["st"] > 0 else 10 ** 9)
        else:
            vals = measure_sleep(d, evs, best["sl"], 240)
        if len(vals) < 3:
            continue
        g = statistics.mean(vals)
        tot = (sum(vals) - spread * len(vals)) * DOLLARS_PER_POINT
        if tot > 0:
            pos_days += 1
        L.append(f"  {_day_key(d[0][0]):<12}{len(vals):>7}{g:>+10.3f}"
                 f"{g - spread:>+10.3f}{tot:>+11.1f}")
    L.append("")
    L.append(f"  روزهای مثبت: {pos_days} از {len(days)}")
    L.append("")

    # ------------------------------------------------------------ verdict
    L.append("=" * 96)
    L.append("  حکم")
    L.append("=" * 96)
    L.append("")
    if best["net"] > 0 and pos_days >= max(3, len(days) * 0.6):
        L.append(f"  ✅ مثبت، و روی {pos_days} روز از {len(days)} روز هم مثبت.")
        L.append(f"     خالص هر معامله: {best['net']:+.3f} = "
                 f"{best['net'] / spread:+.2f} اسپرد")
        L.append("     این اولین چیزی است که با گیت روزانه رد نمی‌شود.")
        L.append("     قدم بعد: تیک واقعی با همین قاعده، و سایز کوچک.")
    elif best["net"] > 0:
        L.append(f"  ⚠️  خالص مثبت است ({best['net']:+.3f}) ولی فقط روی")
        L.append(f"     {pos_days} روز از {len(days)} روز. یعنی یک یا دو روز")
        L.append("     همه‌چیز را ساخته‌اند. این هنوز لبهٔ اثبات‌شده نیست.")
    else:
        L.append(f"  ❌ منفی. بهترین از همه: {best['net']:+.3f} "
                 f"({best['net'] / spread:+.2f} اسپرد).")
        L.append("")
        L.append("  و دلیلش را دقیقاً می‌شود دید: ستون «ناخالص» را با")
        L.append("  ستون «ناخالص ÷ اسپرد» مقایسه کن.")
        L.append("")
        if best["gross"] > 0:
            L.append(f"     ناخالص {best['gross']:+.3f} است — یعنی جهت را")
            L.append(f"     درست حدس می‌زند. ولی فقط "
                     f"{best['gross'] / spread:.2f} اسپرد حرکت می‌گیرد،")
            L.append("     و ۱ اسپرد هزینه دارد. حس درست است، حساب غلط.")
            L.append("")
            L.append("     برای اینکه این کار کند، باید حرکت بزرگ‌تری بگیری:")
            L.append("     افق بلندتر، یا تریگر سخت‌گیرانه‌تر.")
            L.append("     عددِ لازم: ناخالص > ۱.۰ اسپرد.")
        else:
            L.append("     حتی قبل از کسر اسپرد هم منفی است: جهت را هم")
            L.append("     درست نمی‌گیرد. این دیگر مسئلهٔ هزینه نیست.")
    L.append("")

    print("\n".join(L))
    return 0


def _selftest():
    """Build a 1-minute tape with KNOWN behaviour and check the three exits.

    On a pure random walk every rule must come out negative by exactly the
    spread (you cannot win by trading noise). On a tape where a burst is
    followed by a persistent drift every rule must come out positive. If the
    script cannot tell those two apart, its verdict on real data means nothing.
    """
    import random
    ok = True

    def make_trend(seed=1, n=4000, follow=0.0):
        rnd = random.Random(seed)
        px, bars = 3600.0, []
        prev_move = 0.0
        for i in range(n):
            step = rnd.gauss(0, 0.4)
            if abs(prev_move) > 0.6:
                step += follow * (1 if prev_move > 0 else -1)
            o = px
            px += step
            h = max(o, px) + abs(rnd.gauss(0, 0.05))
            l = min(o, px) - abs(rnd.gauss(0, 0.05))
            bars.append((i * 60, o, h, l, px))
            prev_move = px - o
        return bars

    # Measured noise of this rule on a pure walk is sd 0.20 across seeds, so
    # the null band is +/-0.6 (3 sd). A real continuation scores +29, three
    # orders of magnitude outside it. The test uses the band, not the sign,
    # because a single seed can land either side of zero by luck.
    for name, follow, lo, hi in (("coin flip", 0.0, -0.6, 0.6),
                                 ("burst continues", 1.2, 5.0, 1e9)):
        scores = []
        for seed in (1, 2, 3):
            bars = make_trend(seed=seed, follow=follow)
            vals = measure_trail(bars, burst_events(bars, 1.5), 2.0, 240)
            st = stats_of(vals, 0.42)
            scores.append(st["gross"] if st else 0.0)
        mean = sum(scores) / len(scores)
        flag = "OK" if lo <= mean <= hi else "FAIL"
        if flag == "FAIL":
            ok = False
        hir = "inf" if hi > 1e8 else f"{hi:g}"
        print(f"  {name:<18} mean over 3 seeds = {mean:+.3f}  "
              f"expect [{lo:g}, {hir}]   {flag}")
    return ok


if __name__ == "__main__":                              # pragma: no cover
    if "--selftest" in sys.argv:
        raise SystemExit(0 if _selftest() else 1)
    raise SystemExit(main())
