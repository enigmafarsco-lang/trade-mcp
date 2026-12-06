"""معاملهٔ کاغذی «لحظهٔ خبر» روی تیک‌های ثانیه‌ای خودت.

این همان چیزی است که گفتی: «وقتی شتاب تیک ثانیه سریع تغییر می‌کند، با حجم
بالا وارد می‌شوم.» این فایل روی `s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl[.gz]`
اجرا می‌شود — همان فایل‌هایی که روی کامپیوترت هست.

تفاوتش با `wave_ride_fa.py` (شاخهٔ `0128583f`) دو چیز است:

  ۱. **حجم واقعی و compounding.** هر معامله با درصدی از موجودی، نه لات ثابت.
     چون ۱۰۰ → ۷۰۰۰ با لات ثابت ممکن نیست (حسابش در گزارش هست).
  ۲. **حکم روی روز، نه معامله.** `bet_count.py` گفت ۵۰۰ ردیف یک روز،
     ۵۰۰ مشاهده نیست. اینجا هر روز یک مشاهده است.

و یک چیز که از قبل می‌دانیم و باید در خروجی ببینی
------------------------------------------------
`HOKM-SPIKE-FA.md` روی همین نوع فایل، ۲۹۹ سیگنال، ۴۴ از ۴۵ ترکیب منفی داد.
این فایل نمی‌آید آن را رد کند؛ می‌آید ببیند **تعریف تو** (تغییر شتاب، نه
عبور آستانه) چیزی را عوض می‌کند یا نه.

اجرا (روی کامپیوتر خودت):
    python3 research/waves_audit/paper_news_moment.py \
        --logs-dir ~/trade-mcp-live/logs --symbol XAUUSD_i --equity 100

    # یا فایل مشخص:
    python3 research/waves_audit/paper_news_moment.py \
        --files ~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_20261203.jsonl \
        --equity 100 --risk-pct 25

هیچ سفارشی نمی‌فرستد. ORDERS=0. فقط می‌خواند و می‌شمارد.
"""
from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
from pathlib import Path

MIN_TICKS = 500


def load_ticks(path: Path):
    """[(ts, bid, ask)] — خط نیمه‌نوشتهٔ آخر رد می‌شود، ask<bid رد می‌شود."""
    opener = gzip.open if path.suffix == ".gz" else open
    out = []
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            t = d.get("ts", d.get("t"))
            b = d.get("bid", d.get("b"))
            a = d.get("ask", d.get("a"))
            if t is None or b is None or a is None:
                continue
            try:
                t, b, a = float(t), float(b), float(a)
            except (TypeError, ValueError):
                continue
            if not (b > 0 and a > 0) or a < b:
                continue
            out.append((t, b, a))
    out.sort(key=lambda x: x[0])
    return out


def seconds_buckets(ticks, win: int = 1):
    """میانگین mid در سطل‌های `win` ثانیه‌ای — شتاب را روی این حساب می‌کنیم."""
    if not ticks:
        return [], []
    t0 = ticks[0][0]
    buckets: dict[int, list[float]] = {}
    for t, b, a in ticks:
        buckets.setdefault(int((t - t0) // win), []).append((b + a) / 2.0)
    keys = sorted(buckets)
    return keys, [statistics.mean(buckets[k]) for k in keys]


def spread_median(ticks) -> float:
    return statistics.median([a - b for _, b, a in ticks])


def simulate(ticks, *, win=1, accel_k=2.5, hold=60, target_mult=1.0,
             equity=100.0, risk_pct=25.0, spread_paid=True, flip=False):
    """شتاب = تغییر سرعت. وقتی |شتاب| از accel_k × معمول بگذرد، در جهت حرکت وارد شو.

    حجم: `risk_pct` درصد موجودی را در هر معامله ریسک می‌کنیم، با فرض اهرم
    نامحدود برای این شبیه‌سازی (یعنی حداقل حجم = همهٔ موجودی). این عمداً
    سخاوتمندانه است تا اگر باز هم منفی شد، جواب قطعی باشد.
    """
    keys, mids = seconds_buckets(ticks, win)
    if len(mids) < 60:
        return None
    spr = spread_median(ticks)
    vel = [mids[i] - mids[i - 1] for i in range(1, len(mids))]
    acc = [vel[i] - vel[i - 1] for i in range(1, len(vel))]
    typical_acc = statistics.median([abs(x) for x in acc if x != 0]) or 1e-9

    trades = []
    i = 2
    while i < len(acc) - hold // win:
        if abs(acc[i]) >= accel_k * typical_acc:
            direction = 1 if acc[i] > 0 else -1
            if flip:
                direction = -direction
            entry = mids[i + 1]
            cost = spr if spread_paid else 0.0
            target = target_mult * max(spr, 1e-9)
            exit_px = None
            for j in range(i + 1, min(i + 1 + hold // win, len(mids))):
                if direction * (mids[j] - entry) >= target:
                    exit_px = entry + direction * target
                    break
            if exit_px is None:
                exit_px = mids[min(i + hold // win, len(mids) - 1)]
            points = direction * (exit_px - entry) - cost

            # compounding: ریسک ثابت درصدی از موجودی، بدون اهرم واقعی
            stake = equity * (risk_pct / 100.0)
            units = stake / max(abs(entry - (entry - direction * target)), 1e-9)
            pnl = points * units
            equity += pnl
            trades.append({"i": i, "dir": direction, "points": points, "pnl": pnl,
                           "equity": equity})
            if equity <= 0:
                break
            i += max(1, hold // win)
        else:
            i += 1
    return {"trades": trades, "equity": equity, "spread": spr}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    p.add_argument("--files", nargs="*", default=[])
    p.add_argument("--symbol", default="XAUUSD_i")
    p.add_argument("--max-days", type=int, default=9)
    p.add_argument("--equity", type=float, default=100.0)
    p.add_argument("--risk-pct", type=float, default=25.0)
    p.add_argument("--accel-k", type=float, default=2.5)
    p.add_argument("--hold", type=int, default=60)
    p.add_argument("--target-mult", type=float, default=1.0)
    a = p.parse_args(argv)

    files = [Path(f).expanduser() for f in a.files]
    if not files:
        root = Path(a.logs_dir).expanduser()
        if not root.is_dir():
            print(f"ERROR: {root} پوشه نیست", file=sys.stderr)
            print("       --logs-dir را به پوشهٔ s1_ticks خودت بده", file=sys.stderr)
            return 2
        found = sorted(list(root.glob(f"s1_ticks_{a.symbol}_*.jsonl"))
                       + list(root.glob(f"s1_ticks_{a.symbol}_*.jsonl.gz")))
        files = found[-a.max_days:]
    if not files:
        print(f"ERROR: فایلی برای {a.symbol} پیدا نشد", file=sys.stderr)
        return 2

    print("=" * 96)
    print("معاملهٔ کاغذی «تغییر شتاب» روی تیک ثانیه‌ای")
    print("=" * 96)
    print(f"  موجودی شروع {a.equity:.0f} دلار | ریسک هر معامله {a.risk_pct:.0f}% موجودی")
    print(f"  آستانهٔ شتاب {a.accel_k}× معمول | نگهداری {a.hold} ثانیه"
          f" | هدف {a.target_mult}× اسپرد")
    print()
    print(f"  {'فایل':<34}{'تیک':>8}{'معامله':>7}{'اسپرد':>8}{'موجودی پایان':>13}")

    day_returns = []
    for f in files:
        ticks = load_ticks(f)
        if len(ticks) < MIN_TICKS:
            print(f"  {f.name:<34}{len(ticks):>8}   تیک کم")
            continue
        r = simulate(ticks, accel_k=a.accel_k, hold=a.hold,
                     target_mult=a.target_mult, equity=a.equity,
                     risk_pct=a.risk_pct)
        if r is None:
            continue
        ret = (r["equity"] / a.equity - 1) * 100
        day_returns.append(ret)
        print(f"  {f.name:<34}{len(ticks):>8}{len(r['trades']):>7}{r['spread']:>8.3f}"
              f"{r['equity']:>12.0f}  ({ret:+.1f}%)")

    if day_returns:
        print()
        print(f"  روزها: {len(day_returns)} | مثبت: {sum(1 for x in day_returns if x > 0)}"
              f" | میانه بازده: {statistics.median(day_returns):+.1f}%")
        print()
        print("  حکم: اگر «مثبت» کمتر از نصف روزهاست، این لبه نیست — شانس است.")
        print("  و اگر موجودی یک روز به صفر رفت، روش با حجم بالا همان روز تمام است.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
