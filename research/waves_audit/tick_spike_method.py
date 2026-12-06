#!/usr/bin/env python3
"""tick_spike_method.py — نسخهٔ مکانیکی روش مالک روی **تیک ثانیه**، علّی (ORDERS=0).

چرا این فایل
-----------
در اوایل همین گفتگو مالک گفت:

  «سطح حمایت و سطح مقاومت را روی کندل M1 برای چند ساعت می‌دیدم، وقتی تیک‌های
   ثانیه با شتاب بالا یا پایین می‌پریدند و کندل M1 داشت سریع بزرگ می‌شد،
   سریع معامله را باز می‌کردم... وقتی شتاب کند شد، تمام معاملات باز را
   می‌بستم. نمی‌گذاشتم به ۲۰ کندل M1 بکشد.»

تا امروز هیچ‌یک از تست‌ها نتوانستند این را ببینند، چون M1 آن ۲ ثانیه را ندارد.
حالا لاگ واحد تیک ثانیهٔ مالک ساخته شده (`gold-second-ticks-*.jsonl`) و این
ابزار دقیقاً آن را شبیه‌سازی می‌کند:

  ۱. سطح = سقف/کف ۴ ساعتِ **بسته‌شده**‌ی قبلی (از کندل‌های M1 که خودمان از تیک
     می‌سازیم — فقط کندل‌های بسته، هرگز کندل جاری).
  ۲. «کندل سریع بزرگ می‌شود» = رنج کندل جاری (تا این تیک) ≥ k × میانهٔ رنج
     ۶۰ کندل بستهٔ قبل.
  ۳. «تیک‌ها با شتاب می‌پرند» = حرکت قیمت در ۲ ثانیهٔ اخیر ≥ accel-points دلار.
  ۴. هر سه برقرار شود → معامله در **همان تیک** باز می‌شود (وسط کندل، نه بسته).
  ۵. هر leg-step دلار حرکت در جهت سود → یک پایهٔ دیگر ۰.۱ لات (تا max-legs).
  ۶. خروج وقتی شتاب خوابید:
        الف) هیچ سقف/کف جدیدی در stall ثانیه ثبت نشد، یا
        ب) برگشت giveback دلار از قله، یا
        ج) max-hold ثانیه گذشت (پیش‌فرض ۱۵۰ ثانیه، هرگز به ۲۰ کندل M1 نمی‌کشد).
  ۷. بین دو معامله cooldown ثانیه فاصله است.

هیچ نگاهی به آینده نیست: پر کردن روی bid/ask همان تیک انجام می‌شود. خرید روی
ask، فروش روی bid — هزینهٔ واقعی اسپرد همان لحظه کسر می‌شود.

اجرا (روی همان کامپیوتری که لاگ واحد را ساخته):

    python3 tick_spike_method.py \\
        --file ~/gold-second-ticks-XAUUSD/gold-second-ticks-2026-11-25_to_2026-12-04_9days.jsonl
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path


def load_ticks(path: Path):
    """تیک‌ها را می‌خواند. فایل باید مرتب باشد (ابزار build_tick_log مرتب می‌سازد)."""
    rows = []
    bad = 0
    prev_ts = -1.0
    nonmono = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                o = json.loads(s)
                ts = float(o.get("ts", o.get("t")))
                bid = float(o.get("bid", o.get("b")))
                ask = float(o.get("ask", o.get("a")))
            except Exception:
                bad += 1
                continue
            if not (ts > 0 and bid > 0 and ask > 0):
                bad += 1
                continue
            if ts < prev_ts:
                nonmono += 1
            prev_ts = ts
            rows.append((ts, bid, ask))
    if nonmono:
        print(f"خطا: {nonmono} تیک نامرتب بودند. فایل را دوباره با "
              f"build_tick_log.py بسازید (مرتب می‌کند).")
        sys.exit(2)
    return rows, bad


class Engine:
    """ماشین‌حالت روش مالک. برای دو حالت اجرا می‌شود: با پامیدما و بدون آن."""

    def __init__(self, args, use_pyramid: bool):
        self.a = args
        self.use_pyramid = use_pyramid
        self.bars = collections.deque(maxlen=args.level_bars + 2)
        self.bar_minute = None
        self.bar_o = self.bar_h = self.bar_l = self.bar_c = None
        self.bar_ticks = 0
        self.lvl_high = None
        self.lvl_low = None
        self.med_range = None
        self.closed_count = 0
        self.recent = collections.deque()   # (ts, mid-price) برای پنجرهٔ شتاب
        self.reset_trade()
        self.cooldown_until = 0.0
        self.trades = []
        self.n_level = self.n_fast = self.n_accel = 0
        self.legs_hist = collections.Counter()
        self.total_legs = 0
        self.peak_giveback = 0.0

    def reset_trade(self):
        self.in_trade = False
        self.side = 0
        self.entry_ts = 0.0
        self.legs = []          # [(ts, price)]
        self.peak = 0.0
        self.last_peak_ts = 0.0
        self.last_leg_px = 0.0
        self.entry_minute = -1

    # ───────────────────── کندل‌های M1 ساخته‌شده از تیک ─────────────────────
    def _close_bar(self):
        b = (self.bar_minute, self.bar_o, self.bar_h, self.bar_l, self.bar_c)
        self.bars.append(b)
        self.closed_count += 1
        if len(self.bars) >= self.a.level_bars + 1:
            hist = list(self.bars)[-self.a.level_bars - 1:-1]
            self.lvl_high = max(x[2] for x in hist)
            self.lvl_low = min(x[3] for x in hist)
        if len(self.bars) >= 61:
            rr = sorted(abs(x[2] - x[3]) for x in list(self.bars)[-61:-1])
            self.med_range = rr[len(rr) // 2]

    def _bar_update(self, ts, bid, ask):
        minute = int(ts // 60)
        mid = 0.5 * (bid + ask)
        if self.bar_minute is None:
            self.bar_minute = minute
            self.bar_o = self.bar_h = self.bar_l = self.bar_c = mid
            self.bar_ticks = 1
            return
        if minute != self.bar_minute:
            self._close_bar()
            self.bar_minute = minute
            self.bar_o = self.bar_h = self.bar_l = self.bar_c = mid
            self.bar_ticks = 1
            return
        self.bar_h = max(self.bar_h, mid)
        self.bar_l = min(self.bar_l, mid)
        self.bar_c = mid
        self.bar_ticks += 1

    # ───────────────────── منطق معامله ─────────────────────
    def _level_ok(self, mid):
        if self.lvl_high is None:
            return 0
        if mid > self.lvl_high:
            return 1
        if mid < self.lvl_low:
            return -1
        return 0

    def _fast_bar(self, mid):
        if self.med_range is None or self.med_range <= 0:
            return False
        rng = max(self.bar_h, mid) - min(self.bar_l, mid)
        return rng >= self.a.k_range * self.med_range

    def _accel(self, ts, mid):
        while self.recent and ts - self.recent[0][0] > self.a.accel_window + 0.5:
            self.recent.popleft()
        if len(self.recent) < 2:
            return False
        move = mid - self.recent[0][1]
        return abs(move) >= self.a.accel_points

    def _accel_dir(self, mid):
        if not self.recent:
            return 0
        move = mid - self.recent[0][1]
        if move >= self.a.accel_points:
            return 1
        if move <= -self.a.accel_points:
            return -1
        return 0

    def _try_entry(self, ts, bid, ask, mid):
        if self.in_trade or ts < self.cooldown_until:
            return
        side = self._level_ok(mid)
        if side == 0:
            return
        self.n_level += 1
        if not self._fast_bar(mid):
            return
        self.n_fast += 1
        a_dir = self._accel_dir(mid)
        if a_dir == 0 or a_dir != side:
            return
        self.n_accel += 1
        price = ask if side > 0 else bid
        self.legs = [(ts, price)]
        self.last_leg_px = price
        self.peak = price
        self.last_peak_ts = ts
        self.entry_ts = ts
        self.entry_minute = int(ts // 60)
        self.side = side
        self.in_trade = True

    def _try_leg(self, ts, bid, ask, mid):
        if not self.in_trade:
            return
        price = ask if self.side > 0 else bid
        if self.side > 0:
            if mid > self.peak:
                self.peak = mid
                self.last_peak_ts = ts
            fav = self.peak - self.last_leg_px
        else:
            if mid < self.peak:
                self.peak = mid
                self.last_peak_ts = ts
            fav = self.last_leg_px - self.peak
        if not self.use_pyramid:
            return
        while (self.use_pyramid and fav >= self.a.leg_step
               and len(self.legs) < self.a.max_legs):
            self.legs.append((ts, price))
            self.last_leg_px = price
            fav -= self.a.leg_step

    def _check_exit(self, ts, bid, ask, mid):
        if not self.in_trade:
            return None
        price = bid if self.side > 0 else ask
        why = None
        if self.side > 0:
            giveback = self.peak - price
        else:
            giveback = price - self.peak
        if self.a.giveback > 0 and giveback >= self.a.giveback:
            why = "برگشت از قله"
        elif ts - self.last_peak_ts >= self.a.stall:
            why = "شتاب خوابید"
        elif ts - self.entry_ts >= self.a.max_hold:
            why = "حداکثر زمان"
        if why is None:
            return None
        pnl = sum(self.side * (price - lp) * 100.0 * self.a.lot
                  for _, lp in self.legs)
        legs_n = len(self.legs)
        self.legs_hist[legs_n] += 1
        self.total_legs += legs_n
        self.trades.append({
            "day": datetime.fromtimestamp(self.entry_ts, timezone.utc).strftime("%Y-%m-%d"),
            "entry_ts": self.entry_ts, "side": self.side, "legs": legs_n,
            "entry": self.legs[0][1], "exit": price, "pnl": pnl, "why": why,
            "hold_sec": ts - self.entry_ts,
        })
        self.reset_trade()
        self.cooldown_until = ts + self.a.cooldown
        return why

    def tick(self, ts, bid, ask):
        mid = 0.5 * (bid + ask)
        self._bar_update(ts, bid, ask)
        self.recent.append((ts, mid))
        if self.closed_count < self.a.min_closed_bars:
            return
        self._try_entry(ts, bid, ask, mid)
        self._try_leg(ts, bid, ask, mid)
        self._check_exit(ts, bid, ask, mid)

    def close_at_end(self, ts, bid, ask):
        if self.in_trade:
            price = bid if self.side > 0 else ask
            pnl = sum(self.side * (price - lp) * 100.0 * self.a.lot
                      for _, lp in self.legs)
            self.trades.append({
                "day": datetime.fromtimestamp(self.entry_ts, timezone.utc).strftime("%Y-%m-%d"),
                "entry_ts": self.entry_ts, "side": self.side,
                "legs": len(self.legs), "entry": self.legs[0][1], "exit": price,
                "pnl": pnl, "why": "پایان داده", "hold_sec": ts - self.entry_ts,
            })
            self.reset_trade()


def summarize(trades, title):
    print("=" * 92)
    print(title)
    print("=" * 92)
    if not trades:
        print("  هیچ معامله‌ای انجام نشد.")
        return {}
    by_day = collections.defaultdict(list)
    for t in trades:
        by_day[t["day"]].append(t)
    tot_pnl = 0.0
    tot_win = 0
    print(f"  {'روز':<12}{'معامله':>6}{'برد%':>7}{'پایه‌ها':>9}"
          f"{'سود/ضرر':>12}{'بزرگترین ضرر':>15}{'ماندن(ث)':>12}")
    day_pnls = []
    for d in sorted(by_day):
        ts = by_day[d]
        pnl = sum(t["pnl"] for t in ts)
        wins = sum(1 for t in ts if t["pnl"] > 0)
        legs = sum(t["legs"] for t in ts)
        worst = min(t["pnl"] for t in ts)
        avg_hold = statistics.fmean(t["hold_sec"] for t in ts)
        tot_pnl += pnl
        tot_win += wins
        day_pnls.append(pnl)
        print(f"  {d:<12}{len(ts):>6}{100*wins/len(ts):>6.0f}%{legs:>9}"
              f"{pnl:>+12.2f}{worst:>+14.2f}{avg_hold:>11.0f}s")
    n = len(trades)
    print("-" * 92)
    print(f"  مجموع: {n} معامله | برد {100*tot_win/n:.0f}% | "
          f"P&L کل {tot_pnl:+.2f}$ | میانگین {tot_pnl/n:+.2f}$ در معامله")
    gp = sum(t["pnl"] for t in trades if t["pnl"] > 0)
    gl = -sum(t["pnl"] for t in trades if t["pnl"] < 0)
    pf = gp / gl if gl > 0 else math.inf
    print(f"  سود ناخالص {gp:+.2f}$ | ضرر ناخالص {-gl:+.2f}$ | PF = {pf:.2f}")
    pos_days = sum(1 for x in day_pnls if x > 0)
    print(f"  روزهای مثبت: {pos_days}/{len(day_pnls)}")
    legs_list = [t["legs"] for t in trades]
    print(f"  میانهٔ پایه‌ها در هر معامله: {statistics.median(legs_list):.0f} | "
          f"بیش‌ترین: {max(legs_list)}")
    return {"n": n, "pnl": tot_pnl, "pf": pf, "pos_days": pos_days,
            "days": len(day_pnls)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", required=True, help="لاگ واحد تیک ثانیه")
    ap.add_argument("--look-hours", type=float, default=4.0,
                    help="سطح از این چند ساعت بستهٔ قبل (پیش‌فرض ۴)")
    ap.add_argument("--k-range", type=float, default=2.0,
                    help="کندلِ سریع = رنج ≥ k × میانهٔ رنج ۶۰ کندل قبل (پیش‌فرض ۲)")
    ap.add_argument("--accel-window", type=float, default=2.0,
                    help="پنجرهٔ شتاب بر حسب ثانیه (پیش‌فرض ۲)")
    ap.add_argument("--accel-points", type=float, default=0.4,
                    help="حداقل حرکت در پنجرهٔ شتاب، دلار (پیش‌فرض ۰٫۴)")
    ap.add_argument("--leg-step", type=float, default=1.0,
                    help="هر این‌قدر دلار در جهت سود، یک پایهٔ دیگر (پیش‌فرض ۱٫۰)")
    ap.add_argument("--max-legs", type=int, default=10,
                    help="حداکثر پایه (پیش‌فرض ۱۰)")
    ap.add_argument("--stall", type=float, default=20.0,
                    help="خروج وقتی این‌قدر ثانیه سقف/کف جدید نداشته (پیش‌فرض ۲۰)")
    ap.add_argument("--giveback", type=float, default=1.0,
                    help="خروج با برگشت این‌قدر دلار از قله (پیش‌فرض ۱٫۰؛ ۰=غیرفعال)")
    ap.add_argument("--max-hold", type=float, default=150.0,
                    help="حداکثر ماندن در معامله، ثانیه (پیش‌فرض ۱۵۰)")
    ap.add_argument("--cooldown", type=float, default=20.0,
                    help="فاصلهٔ بین دو معامله، ثانیه (پیش‌فرض ۲۰)")
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--min-closed-bars", type=int, default=30)
    ap.add_argument("--compare", action="store_true",
                    help="خروجی دوم: همان قانون ولی فقط با یک پایهٔ ثابت (بدون پامید)")
    ap.add_argument("--json", default="", help="ذخیرهٔ معاملات در این مسیر JSON")
    a = ap.parse_args(argv)

    a.level_bars = int(round(a.look_hours * 60))
    path = Path(a.file).expanduser()
    if not path.is_file():
        print(f"فایل پیدا نشد: {path}")
        return 2
    print("=" * 92)
    print(f"تست روش مالک روی تیک ثانیه — {path.name}")
    print("=" * 92)
    rows, bad = load_ticks(path)
    if not rows:
        print("هیچ تیک سالمی خوانده نشد.")
        return 2
    t0 = rows[0][0]
    t1 = rows[-1][0]
    print(f"  {len(rows):,} تیک | از {datetime.fromtimestamp(t0, timezone.utc):%Y-%m-%d %H:%M}"
          f" تا {datetime.fromtimestamp(t1, timezone.utc):%Y-%m-%d %H:%M} (UTC)"
          + (f" | {bad} خط خراب رد شد" if bad else ""))
    print(f"  سطح از {a.look_hours:g} ساعت بسته | کندلِ سریع ≥ {a.k_range:g}× میانهٔ ۶۰ کندل"
          f" | شتاب {a.accel_points:g}$ در {a.accel_window:g}ث")
    print(f"  پایه: هر {a.leg_step:g}$ یک پایهٔ {a.lot:g} لات، حداکثر {a.max_legs}"
          f" | خروج: خواب {a.stall:g}ث یا برگشت {a.giveback:g}$ از قله یا {a.max_hold:g}ث"
          f" | فاصله {a.cooldown:g}ث")
    print()

    eng = Engine(a, use_pyramid=True)
    for ts, bid, ask in rows:
        eng.tick(ts, bid, ask)
    eng.close_at_end(rows[-1][0], rows[-1][1], rows[-1][2])

    print(f"  فیلترها — شکست سطح: {eng.n_level:,} | کندلِ سریع: {eng.n_fast:,}"
          f" | شتاب هم‌جهت: {eng.n_accel:,}")
    print()
    res = summarize(eng.trades, "نتایج — روش مالک با پامید (پایهٔ اصلی ۰.۱ لات)")

    if a.compare:
        eng1 = Engine(a, use_pyramid=False)
        for ts, bid, ask in rows:
            eng1.tick(ts, bid, ask)
        eng1.close_at_end(rows[-1][0], rows[-1][1], rows[-1][2])
        print()
        summarize(eng1.trades, "مقایسه — همان قانون، فقط یک پایه (بدون پامید)")

    if not eng.trades:
        print("\nهیچ معامله‌ای انجام نشد — نه باگ، بلکه هیچ‌وقت هر سه شرط با هم برقرار نشد.")
        print("اگر انتظار داشتی بیشتر باشد، --accel-points را کم کن یا --k-range را.")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(eng.trades, fh, ensure_ascii=False, indent=2)
        print(f"\nمعاملات در {a.json} ذخیره شد.")
    print("\nORDERS=0 — هیچ سفارشی فرستاده نشد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
