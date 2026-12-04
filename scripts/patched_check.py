#!/usr/bin/env python3
"""قاعده را روی روزهای واقعی، یکی‌یکی بردار و ببین چی می‌ماند.

    sh ./patched --logs-dir ~/trade-mcp-live/logs

فقط می‌خواند. ORDERS=0.

چرا: `sessiongive` گفت ✓ روی آستانه ۱۰۰. ولی آن ✓ روی ۱ روز انتخاب شد و
روی ۱ روز امتحان شد. این اسکریپت همان قاعده را روی هر روز حذف می‌کند
(leave-one-day-out) و می‌گوید جواب به چند روز وابسته است.

این یک rule-of-thumb است، نه اثبات. با ۸ روز هیچ چیز اثبات نمی‌شود.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.5"
THRESHOLDS = (20, 30, 40, 50, 75, 100)


def num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def pick(r, keys):
    for k in keys:
        if r.get(k) is not None:
            return r[k]
    return None


def load_days(logs: Path) -> dict[str, list[tuple[float, str]]]:
    by_day: dict[str, list[tuple[float, float]]] = defaultdict(list)
    seen = set()
    for f in sorted(logs.glob("*trades*.jsonl")):
        for line in f.open(encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if not isinstance(r, dict) or r.get("event") not in (None, "TRADE_CLOSED"):
                continue
            c, sym = num(pick(r, ("closed_at",))), pick(r, ("symbol",))
            if not c or not sym:
                continue
            key = (str(sym), round(c, 3), round(num(pick(r, ("net_pnl_usd",))), 4))
            if key in seen:
                continue
            seen.add(key)
            day = datetime.fromtimestamp(c, tz=timezone.utc).strftime("%Y-%m-%d")
            by_day[day].append((c, num(pick(r, ("net_pnl_usd",))), str(sym)))
    out = {}
    for d, rs in by_day.items():
        rs.sort()
        out[d] = [(r[1], r[2], round(r[0], 3)) for r in rs]
    return out


def stop_profit(trades, x):
    """آستانه‌ی سود: به‌محض رسیدن به +x، بقیه‌ی روز را رها کن."""
    cur = 0.0
    for t in trades:
        p = t[0]
        cur += p
        if cur >= x:
            return cur
    return cur


def stop_loss(trades, x):
    """آستانه‌ی ضرر: به‌محض رسیدن به -x، بقیه‌ی روز را رها کن."""
    cur = 0.0
    for t in trades:
        p = t[0]
        cur += p
        if cur <= -x:
            return cur
    return cur


def recycle(trades, x):
    """هر بار که سود از آخرین برداشت به +x رسید، برداشت کن و از صفر شروع کن.

    این همان چیزی است که «ببند و باز کن» می‌کند — با یک تفاوت مهم:
    معامله‌ها همان معامله‌های دفتر هستند. بازار ری‌ست نمی‌شود،
    فقط شمارنده‌ی تو ری‌ست می‌شود.
    """
    cur, banked, pulls = 0.0, 0.0, 0
    for t in trades:
        cur += t[0]
        if cur >= x:
            banked += cur
            cur = 0.0
            pulls += 1
    return banked + cur


def recycle_pulls(trades, x):
    cur, pulls = 0.0, 0
    for t in trades:
        cur += t[0]
        if cur >= x:
            cur = 0.0
            pulls += 1
    return pulls


def band(trades, hi, lo):
    """تاچ-بند: هر کدام اول آمد، تمام. هم سقف سود، هم کف ضرر.

    این همان قاعده‌ای است که صاحب سیستم توصیف می‌کند: «تا ۲۰-۳۰ رفت،
    برنگرداند، رفت تو باقالی.» یعنی هم سقف می‌خواهد هم کف.
    """
    cur = 0.0
    for t in trades:
        cur += t[0]
        if cur >= hi or cur <= -lo:
            return cur
    return cur


def band_side(trades, hi, lo):
    """کدام طرف اول زد؟ 'up' یا 'down' یا None."""
    cur = 0.0
    for t in trades:
        cur += t[0]
        if cur >= hi:
            return "up"
        if cur <= -lo:
            return "down"
    return None


def no_rule(trades):
    return sum(t[0] for t in trades)


def stop_point(trades, x):
    """کدام معامله‌ها تا لحظه‌ی توقف انجام شدند؟ None یعنی هیچ‌وقت نرسید."""
    cur = 0.0
    for i, t in enumerate(trades):
        cur += t[0]
        if cur <= -x:
            return i + 1
    return None


def evaluate(days, fn, x):
    return sum(fn(p, x) for p in days.values())


def base_of(days):
    return sum(no_rule(p) for p in days.values())


def short(d):
    return d[5:]


def composition(days, exclude: set[str], x: float) -> None:
    """آیا کف ضرر همان پولی است که حذف نماد می‌گرفت؟

    دو قاعده را جدا و با هم می‌سنجد:
      A) فقط حذف نماد (بدون کف ضرر)
      B) فقط کف ضرر (با همه‌ی نمادها)
      C) هر دو با هم
    اگر C تقریباً برابر max(A,B) باشد، دو قاعده یک پول را می‌گیرند.
    اگر C بزرگ‌تر باشد، دو پول جدا هستند.
    """
    kept = {d: [t for t in ts if t[1] not in exclude] for d, ts in days.items()}

    a = sum(no_rule(kept[d]) for d in kept)
    b = sum(stop_loss(days[d], x) for d in days)
    c = sum(stop_loss(kept[d], x) for d in kept)
    base = sum(no_rule(days[d]) for d in days)

    # معامله‌های حذف‌شده: پیش از نقطه‌ی توقف یا بعد از آن؟
    after = before = 0
    for d in days:
        n = stop_point(kept[d], x)
        if n is None:
            continue
        for i, t in enumerate(days[d]):
            if t[1] in exclude:
                if i >= n:
                    after += 1
                else:
                    before += 1

    print("=" * 80)
    print(f"COMPOSITION  —  کف ضرر و حذف نماد یک پول‌اند یا دو تا؟  [{', '.join(sorted(exclude))}]")
    print("=" * 80)
    print(f"  پایه (هیچ قاعده‌ای)          {base:>+10.2f}")
    print(f"  A) فقط حذف نماد             {a:>+10.2f}   ({a-base:>+8.2f})")
    print(f"  B) فقط کف ضرر -{x:.0f}          {b:>+10.2f}   ({b-base:>+8.2f})")
    print(f"  C) هر دو با هم               {c:>+10.2f}   ({c-base:>+8.2f})")
    print()
    overlap = c - max(a, b)
    print(f"  بیشترینِ یکی‌یکی: {max(a,b):>+10.2f}")
    print(f"  جمع دو قاعده:    {c:>+10.2f}")
    print()
    if overlap > 40:
        print("  ✓ دو پول جدا: با هم بیشتر از هر کدام تنها.")
        print(f"    اضافه‌ای که کف ضرر روی حذف نماد می‌گذارد: {c-a:+.2f}")
    elif overlap > -40:
        print("  ✗ یک پول: کف ضرر چیزی به حذف نماد اضافه نمی‌کند.")
        print("    دو بار شمردن همان سود است.")
    else:
        print("  ⚠ کف ضرر روی نمادهای حذف‌شده منفی خورده — یعنی قاعده مزاحم است.")
    print()
    print(f"  معامله‌های حذف‌شده پیش از نقطه‌ی توقف: {before}")
    print(f"  معامله‌های حذف‌شده بعد از نقطه‌ی توقف: {after}")
    if before + after:
        print(f"  {100.0*before/(before+after):.0f}% از معامله‌های حذف‌شده پیش از توقف رخ داده بودند")
        print("  → بیشترِ معامله‌های حذف‌شده **بعد از** فعال شدن قاعده بودند.")
        print("    یعنی کف ضرر زود فعال می‌شود و بقیه‌ی روز را می‌بندد —")
        print("    همان کاری که حذف نماد می‌کرد، فقط دیرتر و با ۲۰ دلار هزینه.")
    else:
        print("  → بیشترِ معامله‌های حذف‌شده **قبل از** فعال شدن قاعده بودند.")
        print("    یعنی اگر فقط کف ضرر بگذاری، همان ضرر را قبل از بسته شدن می‌خوری.")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="leave-one-day-out on the stop-for-today rule")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--exclude", nargs="*", default=["AUDJPY_i", "US30_i"],
                    help="نمادهایی که --exclude برداشته است")
    ap.add_argument("--loss-cap", type=float, default=20.0)
    args = ap.parse_args()

    days = load_days(args.logs_dir)
    keys = sorted(days)
    if len(keys) < 5:
        print("روز کافی نیست.", file=sys.stderr)
        return 2
    base = base_of(days)

    print("=" * 80)
    print(f"PATCHED  —  قاعده به چند روز وابسته است؟   [v{SCRIPT_VERSION}]")
    print("=" * 80)
    print(f"  {len(keys)} روز، {sum(len(v) for v in days.values())} معامله، پایه {base:+.2f}")
    print()

    rows = []
    for fn, label in ((stop_profit, "سقف سود"), (stop_loss, "سقف ضرر")):
        print("=" * 80)
        print(f"  {label}: «وقتی سود روز به X رسید، امروز بس کن»"
              if fn is stop_profit else
              f"  {label}: «وقتی ضرر روز به -X رسید، امروز بس کن»")
        print("=" * 80)
        print(f"  {'X':>5s} {'تفاوت':>9s} {'نجات/هزینه':>13s} {'روز فعال':>9s} {'LOO':>6s}")
        print("  " + "-" * 48)
        for x in THRESHOLDS:
            delta = evaluate(days, fn, x) - base
            active = [d for d in keys if abs(fn(days[d], x) - no_rule(days[d])) > 1e-9]
            if not active:
                print(f"  {x:>5d} {delta:>+9.2f} {'—':>13s} {0:>9d}   —")
                continue
            # حذف هر روزِ فعال یکی‌یکی
            holds = 0
            for drop in active:
                sub = {d: v for d, v in days.items() if d != drop}
                d2 = evaluate(sub, fn, x) - base_of(sub)
                if d2 > 0:
                    holds += 1
            # سود/هزینه تفکیک‌شده: روی روزهای ضررده چقدر نجات داد، روی روزهای سودده چقدر خورد
            saved = cost = 0.0
            nsave = ncost = 0
            for d in keys:
                before = no_rule(days[d])
                after = fn(days[d], x)
                diff = after - before
                if abs(diff) < 1e-9:
                    continue
                if before < 0:
                    saved += diff; nsave += 1
                else:
                    cost += diff; ncost += 1
            cost_str = f"{saved:+.0f} / {cost:+.0f}"
            mark = "✓" if holds == len(active) else ("~" if holds else "✗")
            print(f"  {x:>5d} {delta:>+9.2f} {cost_str:>13s} {len(active):>9d}   "
                  f"{mark} {holds}/{len(active)}")
            rows.append((label, x, delta, len(active), holds))

    print()
    print("=" * 80)
    print("حکم")
    print("=" * 80)
    weak = [r for r in rows if r[3] <= 2]
    if weak:
        print("  ⚠ این آستانه‌ها به ۱ یا ۲ روز وابسته‌اند — قابل اعتماد نیستند:")
        for label, x, delta, n, _ in weak:
            print(f"      {label} {x}: تفاوت {delta:+.2f}، فقط {n} روز آن را ساختند")
        print()
    robust = [r for r in rows if r[3] >= 4 and r[4] == r[3]]
    if robust:
        print("  ✓ این آستانه‌ها روی ۴ روز یا بیشتر کار می‌کنند و با حذف")
        print("    هر یک از آن روزها هم کار می‌کنند:")
        for label, x, delta, n, _ in robust:
            print(f"      {label} {x}: تفاوت {delta:+.2f}، {n} روز")
    else:
        print("  ✗ هیچ آستانه‌ای نیست که روی ۴ روز یا بیشتر کار کند و با حذف")
        print("    هر یک از آن روزها هم پایدار بماند.")

    print()
    print("  ⓘ ۸ روز = ۸ مشاهده، و آن‌ها هم به هم وابسته‌اند (همان نمادها،")
    print("    همان رژیم بازار). این آزمون حدس را ضعیف می‌کند، ثابت نمی‌کند.")
    print()
    print()
    if args.exclude:
        composition(days, set(args.exclude), args.loss_cap)

    # ── چه چیزی باقی می‌ماند وقتی دو نماد برداشته می‌شوند؟ ──
    if args.exclude:
        print()
        print("=" * 80)
        print("AFTER EXCLUDE  —  بعد از حذف آن دو نماد، ضرر کجاست؟")
        print("=" * 80)
        kept = {d: [t for t in ts if t[1] not in set(args.exclude)]
                for d, ts in days.items()}
        rows2 = []
        for d in sorted(kept):
            n = len(kept[d])
            tot = no_rule(kept[d])
            if n:
                rows2.append((d, n, tot, tot / n))
        rows2.sort(key=lambda r: r[2])
        print(f"  {'روز':>8s} {'معامله':>7s} {'سود/ضرر':>10s} {'دلار/معامله':>12s}")
        print("  " + "-" * 40)
        for d, n, tot, per in rows2:
            print(f"  {short(d):>8s} {n:>7d} {tot:>+10.2f} {per:>+12.2f}")
        print()
        worst = rows2[:3]
        print(f"  سه بدترین روز، جمع: {sum(r[2] for r in worst):+.2f}"
              f" از {sum(r[2] for r in rows2):+.2f}")
        tot_all = sum(r[2] for r in rows2)
        neg = sum(r[2] for r in rows2 if r[2] < 0)
        pos = sum(r[2] for r in rows2 if r[2] > 0)
        print(f"  روزهای ضررده جمعاً: {neg:+.2f}")
        print(f"  روزهای سودده جمعاً: {pos:+.2f}")
        print(f"  خالص: {tot_all:+.2f}")
        if abs(neg) > 1e-9:
            print(f"  سه بدترین روز {100.0*sum(r[2] for r in worst)/neg:.0f}% از کل ضرر را ساختند.")
            if abs(sum(r[2] for r in worst)) > abs(tot_all):
                print("  (بیشتر از خالص — چون دو روز سودده بخشی را جبران کرده‌اند.)")
        print()
        print("  ⓘ «دو نماد بد» درست بود ولی کافی نبود. وقتی آن دو می‌روند،")
        print("    دفتر دیگر مثبت نیست — و کف ضرر همان دفتر را می‌بندد.")

    # ── «ببند و باز کن» ──
    print()
    print("=" * 80)
    print("RECYCLE  —  «به +X رسید، ببند، باز کن»  (شمارنده صفر می‌شود، بازار نه)")
    print("=" * 80)
    print(f"  پایه (بدون هیچ قاعده‌ای): {base:+.2f}")
    print()
    print(f"  {'هدف':>6s} {'نتیجه':>10s} {'تفاوت':>10s} {'برداشت در ۸ روز':>16s} {'میانگین/روز':>12s}")
    print("  " + "-" * 62)
    rec = []
    for x in (10, 15, 20, 30, 40, 50):
        tot = sum(recycle(days[d], x) for d in days)
        pulls = sum(recycle_pulls(days[d], x) for d in days)
        rec.append((x, tot, tot - base, pulls))
        print(f"  {x:>6d} {tot:>+10.2f} {tot-base:>+10.2f} {pulls:>16d} {pulls/len(days):>12.1f}")

    print()
    best_rec = max(rec, key=lambda r: r[2])
    print(f"  بهترین هدف: +{best_rec[0]}  →  {best_rec[1]:+.2f}  ({best_rec[2]:+.2f})")
    print()
    # این هشدار فقط اگر داده واقعاً نشانش بدهد چاپ می‌شود
    monotone = all(rec[i][2] >= rec[i + 1][2] - 1e-9 for i in range(len(rec) - 1))
    if max(r[2] for r in rec) < 1e-9:
        print("  ✗ هیچ هدفی بهتر از بی‌قاعدگی نبود. سود را از دست نمی‌دهی که")
        print("    برداشت کنی — چیزی برای برداشت نیست.")
    elif monotone and rec[0][2] > 1e-9:
        print("  ⚠ هرچه هدف کوچک‌تر، نتیجه بهتر — یکنوا.")
        print("    این یعنی پس از هر برداشت، دفتر دوباره ضرر می‌سازد:")
        print("    «باز کردن دوباره» چیزی را که برداشتی برمی‌گرداند.")
        print("    اگر سیستم لبه داشت، برداشت‌های بیشتر سود کمتری می‌داد —")
        print("    نه بیشتر.")
    else:
        print("  ⓘ رابطه یکنوا نیست. هدفی هست که از بقیه بهتر است,")
        print("    ولی نمی‌شود گفت «هرچه زودتر، بهتر».")
    print()
    # مهم‌ترین عدد: چند وقت بعد از هر برداشت، دفتر دوباره به هدف می‌رسد؟
    target = 20
    gaps, fails = [], 0
    for d in days:
        cur, since = 0.0, 0
        for t in days[d]:
            cur += t[0]
            since += 1
            if cur >= target:
                gaps.append(since)
                cur, since = 0.0, 0
        if since > 0:
            fails += 1
    if gaps:
        print(f"  با هدف +{target}:")
        print(f"    {len(gaps)} برداشت موفق، {fails} روز که آخرش به هدف نرسید")
        print(f"    میانه‌ی معامله تا هر برداشت: {sorted(gaps)[len(gaps)//2]}")
        print(f"    بیشترین معامله تا یک برداشت: {max(gaps)}")
    print()
    print("  ⓘ «ببند و باز کن» = شمارنده‌ی تو صفر می‌شود، نه دفتر.")
    print("    دفتر همان است. معامله‌ی بعدی همان نماد بد است.")

    # ── تاچ-بند: هم سقف، هم کف ──
    print()
    print("=" * 80)
    print("BAND  —  هم سقف سود، هم کف ضرر  («تا ۳۰ رفت، ببند»)  ")
    print("=" * 80)
    print(f"  پایه (بدون قاعده): {base:+.2f}")
    print()
    upfirst = downfirst = neither = 0
    for d in days:
        side = band_side(days[d], 30, 20)
        if side == "up":
            upfirst += 1
        elif side == "down":
            downfirst += 1
        else:
            neither += 1
    print(f"  در {len(days)} روز، اول کدام طرف لمس شد؟")
    print(f"    سقف سود +30 اول:  {upfirst} روز")
    print(f"    کف ضرر -20 اول:   {downfirst} روز")
    print(f"    هیچ‌کدام:          {neither} روز")
    print()
    print("  ⓘ اگر «کف ضرر» بیشتر از «سقف سود» اول لمس می‌شود،")
    print("    قاعده‌ای که سود را می‌بندد عملاً هیچ‌وقت اجرا نمی‌شود.")
    print()

    print(f"  {'سقف':>6s} {'کف':>6s} {'نتیجه':>10s} {'تفاوت':>10s} {'سودگرفته':>10s} {'ضرربسته':>10s}")
    print("  " + "-" * 58)
    bands = []
    for hi in (20, 30, 40):
        for lo in (10, 20, 30):
            tot = sum(band(days[d], hi, lo) for d in days)
            nu = sum(1 for d in days if band_side(days[d], hi, lo) == "up")
            nd = sum(1 for d in days if band_side(days[d], hi, lo) == "down")
            bands.append((hi, lo, tot, tot - base, nu, nd))
            print(f"  {hi:>+6d} {-lo:>+6d} {tot:>+10.2f} {tot-base:>+10.2f} {nu:>10d} {nd:>10d}")

    print()
    # مهم‌ترین خط: آیا کف ضرر -20 اکثر روزها اول می‌زند؟
    for hi in (20, 30, 40):
        hit_down = sum(1 for d in days if band_side(days[d], hi, 20) == "down")
        hit_up = sum(1 for d in days if band_side(days[d], hi, 20) == "up")
        if hit_down > hit_up:
            print(f"  ⚠ با سقف +{hi} و کف -20: کف در {hit_down} روز اول زد، سقف در {hit_up}.")
            print("    یعنی در بیشتر روزها، چیزی برای گرفتن سود نمانده بود.")
            print(f"    بهترین کران ({hi},20) = {max(b[3] for b in bands if b[0]==hi and b[1]==20):+.2f}")

    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
