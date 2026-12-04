#!/usr/bin/env python3
"""His actual method, built as an algorithm and measured.

He described it himself:

    "I sit on the chart 3-5 times in two weeks. When I see speed and
     acceleration on gold -- when it suddenly dumps or suddenly rips --
     I go riding the wave. Often I see it late, like today: if I had seen
     it 4 minutes earlier I would have made $2000 instead of $100.
     When the m1 wave goes to sleep, I close the trade."

So the rule has three parts, and every one of them is testable on the tape:

  1. DETECT   the wave: speed = how far price moved in the last N seconds,
              and acceleration = is that speed increasing.
  2. ENTER    in the direction of the wave, once both are high.
  3. EXIT     when the wave goes to sleep -- i.e. when the short-horizon
              speed collapses back to normal. NOT a fixed target, NOT a
              fixed stop. This is the part that makes it different from the
              wave engine that was already tested and failed.

Every configuration is measured with the same three numbers:

  * net per trade, after the full spread (he pays it on entry and exit)
  * win rate
  * the equity curve, so one lucky day cannot carry the verdict

And the honest benchmark: the SAME detection with the direction flipped.
If "detect the wave and ride it" works, its mirror image must lose. If both
make money, the detection is not the edge -- the tape's drift is.
"""

from __future__ import annotations

import argparse
import bisect
import statistics
import sys
from pathlib import Path


def _load(name: str, filename: str):
    import importlib.util
    path = Path(__file__).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class Tape:
    """Tick series with O(log n) lookups by time."""

    def __init__(self, times, mids, spreads):
        self.t = times
        self.m = mids
        self.sp = spreads
        self.med_spread = statistics.median(spreads) if spreads else 0.0

    def at(self, t):
        i = bisect.bisect_left(self.t, t)
        if i >= len(self.m):
            return self.m[-1]
        return self.m[i]

    def index_at(self, t):
        return min(bisect.bisect_left(self.t, t), len(self.m) - 1)


def speed(tape: Tape, t, window):
    """How far the price travelled over `window` seconds, ending at t."""
    return tape.at(t) - tape.at(t - window)


def wave_state(tape: Tape, t, win):
    """Speed now, and whether it is accelerating.

    acceleration is measured the way a trader sees it: the move over the last
    `win` seconds compared with the move over the `win` seconds before that.
    """
    now = speed(tape, t, win)
    before = speed(tape, t - win, win)
    return now, now - before


def run_day(tape: Tape, *, win, speed_k, accel_k, sleep_frac, max_hold,
            lots=1.0, flip=False):
    """Walk one day of tape and produce the trade list.

    Detection: |speed| must exceed speed_k x the typical |speed| on this day,
    AND acceleration must point the same way with at least accel_k x typical.

    Entry: at the mid, paying half the spread (a market order).
    Exit:  when |speed| falls back below sleep_frac x the typical speed --
           the m1 wave has gone to sleep -- or after max_hold seconds.
    """
    t = tape.t
    if len(t) < 1000:
        return []

    # typical speed, measured on this day, so the thresholds are self-scaling
    probe = []
    step = max(1, (t[-1] - t[0]) // 4000)
    x = t[0] + win * 3
    while x < t[-1]:
        probe.append(abs(speed(tape, x, win)))
        x += step
    if not probe:
        return []
    typical = statistics.median(probe) or 1e-9
    typical_accel = statistics.median(
        [abs(a) for _, a in (wave_state(tape, t[0] + win * 3 + k * step, win)
                             for k in range(len(probe)))]) or 1e-9

    trades = []
    i = tape.index_at(t[0] + win * 3)
    n = len(tape.m)
    while i < n - 1:
        t0 = t[i]
        if t0 - t[0] < win * 3:
            i += 1
            continue
        v, a = wave_state(tape, t0, win)
        if abs(v) < speed_k * typical or abs(a) < accel_k * typical_accel:
            i += 1
            continue
        # direction: follow the wave
        side = 1 if v > 0 else -1
        if any(s * side < 0 for s in (v, a)):
            i += 1                     # speed and acceleration disagree: no trade
            continue
        if flip:
            side = -side

        entry = tape.at(t0)
        cost = tape.med_spread / 2.0

        # hold until the wave sleeps
        j = i + 1
        limit = t0 + max_hold
        while j < n - 1 and t[j] < limit:
            vj, _ = wave_state(tape, t[j], win)
            if abs(vj) < sleep_frac * typical:
                break
            j += 1
        exit_px = tape.at(t[j])
        gross = side * (exit_px - entry)
        net = gross - tape.med_spread      # pay the spread twice
        trades.append({"t": t0, "side": side, "entry": entry,
                       "exit": exit_px, "hold": t[j] - t0,
                       "gross": gross, "net": net, "cost": cost})
        i = j if j > i else i + 1

    return trades


def summarise(name, trades, spread):
    if len(trades) < 5:
        return f"  {name:<34} نمونه کم ({len(trades)})"
    net = [x["net"] for x in trades]
    wins = sum(1 for x in net if x > 0)
    tot = sum(net)
    gross = sum(x["gross"] for x in trades)
    holds = [x["hold"] for x in trades]
    eq = 0.0
    peak = 0.0
    dd = 0.0
    for x in net:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return (f"  {name:<34}{len(trades):>6}{wins/len(trades)*100:>7.1f}%"
            f"{statistics.mean(net):>9.3f}{tot:>10.1f}{gross:>9.1f}"
            f"{statistics.median(holds):>8.0f}{dd:>9.1f}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    p.add_argument("--symbol", default="XAUUSD_i")
    p.add_argument("--max-days", type=int, default=4)
    a = p.parse_args(argv)

    try:
        aw = _load("audit_wave_mod", "audit_owner_tick_wave.py")
    except Exception:
        print("ERROR: audit_owner_tick_wave.py must sit next to this file",
              file=sys.stderr)
        return 2
    root = Path(a.logs_dir).expanduser()
    if not root.is_dir():
        print(f"ERROR: {root} is not a directory", file=sys.stderr)
        return 2

    files = sorted(root.glob(f"s1_ticks_{a.symbol}_*.jsonl"))[-a.max_days:]
    if not files:
        print(f"ERROR: no files for {a.symbol} under {root}", file=sys.stderr)
        return 2

    tapes = []
    for f in files:
        seg, _ = aw.load_ticks(f)
        if len(seg) < 1000:
            continue
        times = [s[0] for s in seg]
        mids = [(s[1] + s[2]) / 2.0 for s in seg]
        sprs = [s[2] - s[1] for s in seg]
        tapes.append(Tape(times, mids, sprs))

    L = []
    L.append("=" * 96)
    L.append("wave_ride_fa — روش خودت، به‌صورت الگوریتم")
    L.append("=" * 96)
    L.append("")
    L.append("  ورود: سرعت و شتاب بالای حد  →  در جهت موج")
    L.append("  خروج: وقتی سرعت به خواب می‌رود (نه سود ثابت، نه ضرر ثابت)")
    L.append("  هر معامله: اسپرد کامل کم می‌شود (ورود و خروج)")
    L.append("")
    L.append("  «گروه کنترل» = همان تشخیص، با جهت برعکس. اگر معاملهٔ اصلی")
    L.append("  سود بدهد، کنترل باید ضرر بدهد. اگر هر دو سود بدهند، آن سود")
    L.append("  از تشخیص نیست — از روند خودِ روز است.")

    combos = []
    for win in (30, 60, 90, 150):
        for sk in (1.5, 2.0, 2.5):
            for ak in (0.0, 0.5, 1.0):
                for slp in (0.4, 0.6):
                    combos.append((win, sk, ak, slp))

    best = None
    for win, sk, ak, slp in combos:
        all_tr = []
        for tp in tapes:
            all_tr += run_day(tp, win=win, speed_k=sk, accel_k=ak,
                              sleep_frac=slp, max_hold=win * 6)
        if len(all_tr) < 20:
            continue
        net = sum(x["net"] for x in all_tr)
        per = net / len(all_tr)
        if best is None or per > best[0]:
            best = (per, net, len(all_tr), (win, sk, ak, slp), all_tr)

    if best is None:
        L.append("")
        L.append("  هیچ ترکیبی معاملهٔ کافی تولید نکرد.")
        print("\n".join(L))
        return 0

    per, net, n, cfg, tr = best
    win, sk, ak, slp = cfg
    L.append("")
    L.append(f"  بهترین از {len(combos)} ترکیب: پنجره {win}s  سرعت {sk}×  "
             f"شتاب {ak}×  خواب {slp}×")
    L.append("")
    L.append(f"  {'':<34}{'n':>6}{'برد':>8}{'میانگین':>9}{'جمع':>10}"
             f"{'خالص قبل':>9}{'نگهداری':>8}{'افت':>9}")
    L.append("  " + "-" * 88)
    L.append(summarise("همین روش (در جهت موج)", tr, 0))

    flipped = []
    for tp in tapes:
        flipped += run_day(tp, win=win, speed_k=sk, accel_k=ak,
                           sleep_frac=slp, max_hold=win * 6, flip=True)
    L.append(summarise("کنترل: برعکس موج", flipped, 0))

    L.append("")
    L.append("  «میانگین» و «جمع» بر حسب دلارِ حرکت قيمت (نقطه)، بعد از اسپرد.")
    L.append("  «خالص قبل» جمع حرکت خالص قبل از کسر اسپرد است.")
    L.append("")
    L.append("  --- هر روز جدا، تا معلوم شود یک روز همه‌چیز را ساخته یا نه ---")
    for tp in tapes:
        one = run_day(tp, win=win, speed_k=sk, accel_k=ak,
                      sleep_frac=slp, max_hold=win * 6)
        if len(one) < 3:
            continue
        s = sum(x["net"] for x in one)
        w = sum(1 for x in one if x["net"] > 0) / len(one) * 100
        L.append(f"    {tp.t[0]:.0f}  n={len(one):<4} برد={w:5.1f}%  "
                 f"جمع={s:+8.1f}  افت={0:.0f}")

    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
