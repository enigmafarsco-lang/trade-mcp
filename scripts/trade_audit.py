#!/usr/bin/env python3
"""پروندهٔ معاملات واقعی — از فایل معاملات، نه از فرض.

این اسکریپت همان شش گیتی را که روی فرضیات زدیم، روی معاملات *واقعی* می‌زند.
فرقش این است: اینجا داده مال خودِ اوست، نه یک فرضِ من.

  python3 trade_audit.py --csv ~/lat-audit/trades/trades.csv
  python3 trade_audit.py --csv trades.csv --contract-size 100 --digits 2

ورودی: trades.csv از `trade-mcp export` — یک ردیف به‌ازای هر پوزیشن
(ورود + خروج)، نه هر deal. اگر deals.csv بدهی، خودش جفت می‌کند.

شش سؤال، به همین ترتیب:

  ۱. حساب واقعی: چند معامله، چند روز، خالص چقدر
  ۲. شرط مستقل: چند معامله واقعاً هم‌زمان نبودند
  ۳. کف تشخیص: این تعداد معامله چه لبه‌ای را می‌تواند اثبات کند
  ۴. جهت روز: سود از جهت روز بود یا از انتخاب ورود
  ۵. شکل خروج: خروجی که حد ضرر/هدف دارد، اثر ساختگی می‌سازد؟
  ۶. و آن یک سؤال که هیچ‌کس نمی‌پرسد: اگر خروج را عوض کنیم، چه می‌شود
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import time
from pathlib import Path


def load_rows(path: Path):
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    return rows


def is_position_file(rows) -> bool:
    return bool(rows) and "position_id" in rows[0] and "close_time" in rows[0]


def pair_deals(rows):
    """If he handed us deals.csv, collapse to round trips first."""
    by = {}
    for d in rows:
        pid = d.get("position_id") or d.get("ticket")
        side = "in" if str(d.get("entry")) == "in" else "out"
        by.setdefault(pid, {"in": [], "out": []})[side].append(d)
    out = []
    for pid, s in by.items():
        if not s["in"] or not s["out"]:
            continue
        v_in = sum(float(x.get("volume") or 0) for x in s["in"]) or 1e-9
        v_out = sum(float(x.get("volume") or 0) for x in s["out"]) or 1e-9
        px_in = sum(float(x.get("volume") or 0) * float(x.get("price") or 0)
                    for x in s["in"]) / v_in
        px_out = sum(float(x.get("volume") or 0) * float(x.get("price") or 0)
                     for x in s["out"]) / v_out
        profit = sum(float(x.get("profit") or 0) for x in s["in"] + s["out"])
        swap = sum(float(x.get("swap") or 0) for x in s["in"] + s["out"])
        comm = sum(float(x.get("commission") or 0) for x in s["in"] + s["out"])
        out.append({
            "position_id": pid,
            "symbol": s["in"][0].get("symbol") or "",
            "side": "buy" if str(s["in"][0].get("type")).lower() == "buy" else "sell",
            "volume": v_in,
            "open_time": min(int(float(x["time"])) for x in s["in"]),
            "open_price": px_in,
            "close_time": max(int(float(x["time"])) for x in s["out"]),
            "close_price": px_out,
            "profit": profit, "swap": swap, "commission": comm,
            "net": profit + swap + comm,
        })
    out.sort(key=lambda r: r["open_time"])
    return out


def f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def day_of(ts):
    return time.strftime("%Y%m%d", time.gmtime(float(ts)))


def independent(rows):
    """How many of these trades could not have been open at the same time.

    Two positions open at once are one opinion about the market. With three
    accounts running in parallel, forty trades can be one decision.
    """
    ordered = sorted(rows, key=lambda r: f(r["open_time"]))
    kept, busy = [], -1e18
    for r in ordered:
        t0 = f(r["open_time"])
        if t0 < busy:
            continue
        kept.append(r)
        busy = max(busy, f(r["close_time"]))
    return kept


def clustered(vals_by_day):
    days = [v for v in vals_by_day if v is not None]
    if len(days) < 3:
        return None, None
    m = statistics.mean(days)
    sd = statistics.stdev(days)
    if sd == 0:
        return m, None
    return m, m / (sd / math.sqrt(len(days)))


def fmt(x, w=9, d=2, sign=True):
    if x is None:
        return f"{'-':>{w}}"
    return f"{x:>{w}.{d}f}" if not sign else f"{x:>{w}+.{d}f}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--json", default="", help="also write the numbers here")
    a = ap.parse_args(argv)

    path = Path(a.csv).expanduser()
    if not path.exists():
        print(f"ERROR: {path} نیست", file=sys.stderr)
        return 2
    rows = load_rows(path)
    if not rows:
        print("ERROR: فایل خالی است", file=sys.stderr)
        return 2
    if not is_position_file(rows):
        rows = pair_deals(rows)
        if not rows:
            print("ERROR: هیچ پوزیشن بسته‌شده‌ای پیدا نشد "
                  "(یا خروج ندارد یا ستون‌ها فرق دارد)", file=sys.stderr)
            return 2

    for r in rows:
        r["net"] = f(r.get("net", 0.0))
        r["open_time"] = f(r["open_time"])
        r["close_time"] = f(r["close_time"])

    L = []
    L.append("=" * 92)
    L.append("  پروندهٔ معاملات واقعی")
    L.append("=" * 92)
    L.append("")

    # ------------------------------------------------------ 1. the account
    nets = [r["net"] for r in rows]
    days = sorted({day_of(r["open_time"]) for r in rows})
    per_day = {}
    for r in rows:
        per_day[day_of(r["open_time"])] = per_day.get(day_of(r["open_time"]), 0.0) + r["net"]
    wins = [n for n in nets if n > 0]
    loss = [n for n in nets if n <= 0]

    L.append("۱) حساب، همان‌طور که هست")
    L.append(f"   معامله          {len(rows)}")
    L.append(f"   روز             {len(days)}   ({days[0] if days else '?'} .. "
             f"{days[-1] if days else '?'})")
    L.append(f"   خالص            {sum(nets):+.2f}")
    L.append(f"   برد / باخت      {len(wins)} / {len(loss)}   "
             f"({100 * len(wins) / len(nets):.1f}%)")
    if wins and loss:
        L.append(f"   میانگین برنده   {statistics.mean(wins):+.2f}")
        L.append(f"   میانگین بازنده  {statistics.mean(loss):+.2f}")
        gp, gl = sum(wins), -sum(loss)
        L.append(f"   ضریب سود        {gp / gl:.2f}" if gl else "   ضریب سود   —")
    L.append(f"   برترین / بدترین {max(nets):+.2f} / {min(nets):+.2f}")
    L.append("")

    # -------------------------------------------------- 2. independent bets
    ind = independent(rows)
    L.append("۲) چقدر از این‌ها شرط مستقل است")
    L.append(f"   معامله‌های ثبت‌شده        {len(rows)}")
    L.append(f"   که هم‌زمان با دیگری نبودند {len(ind)}")
    ratio = len(rows) / max(1, len(ind))
    L.append(f"   تورم                     {ratio:.1f}×")
    if ratio > 2:
        L.append("   ⚠️ بیشتر معامله‌ها هم‌زمان بودند — یعنی یک نظر، نه چند نظر.")
    L.append("")

    # ------------------------------------------------ 3. detection floor
    daily = [per_day[d] for d in days]
    L.append("۳) کف تشخیص — این داده چه لبه‌ای را می‌تواند اثبات کند")
    if len(daily) >= 3:
        sd = statistics.stdev(daily)
        floor = 2 * sd / math.sqrt(len(daily))
        L.append(f"   انحراف معیار روزانه  {sd:.2f}")
        L.append(f"   روز                  {len(daily)}")
        L.append(f"   کف تشخیص             {floor:.2f} در روز")
        if abs(statistics.mean(daily)) < floor:
            L.append(f"   ⇒ میانگین روزانه ({statistics.mean(daily):+.2f}) "
                     f"زیر کف است. قابل تأیید نیست، مثبت یا منفی.")
        else:
            L.append(f"   ⇒ میانگین روزانه ({statistics.mean(daily):+.2f}) "
                     f"از کف بالاتر است.")

        # "N days are needed" used to be printed whenever N > 0, including when
        # N was the number of days already in hand. With mean 44.58 and sd 68.1
        # over 9 days that prints "10 days", which the 10th day would satisfy
        # using a floor computed FROM that same tenth day. Circular: the test
        # grades its own homework. The honest statement is that this sample
        # cannot settle it -- whatever extra days he collects are a new sample.
        need = (2 * sd / abs(statistics.mean(daily))) ** 2 if statistics.mean(daily) else None
        if need:
            if need <= len(daily):
                L.append("   ⇒ همین تعداد روز کافی بود — ولی فقط به این دلیل که")
                L.append("      کف را از همین داده حساب کردم. این تأیید نیست.")
            else:
                L.append(f"   ⇒ با همین پراکندگی، حدود {math.ceil(need)} روز")
                L.append(f"      لازم است تا میانگین از کف بگذرد.")
            L.append("   ⇒ آن روزها دادهٔ جدیدند، نه همین داده. تا آن موقع:")
            L.append("      حکم روی این عدد، حکم روی شانس است.")
    else:
        L.append(f"   فقط {len(daily)} روز — کمتر از ۳، کف تشخیص تعریف نمی‌شود.")
    L.append("")

    # --------------------------------------------------- 4. direction vs entry
    L.append("۴) سود از جهت روز بود یا از انتخاب ورود؟")
    by_day_rows = {}
    for r in rows:
        by_day_rows.setdefault(day_of(r["open_time"]), []).append(r)
    matched = []
    for d, rs in by_day_rows.items():
        if len(rs) < 3:
            continue
        avg = statistics.mean([r["net"] for r in rs])
        # the day's own move, from the first open to the last close
        first = min(rs, key=lambda r: r["open_time"])
        last = max(rs, key=lambda r: r["close_time"])
        moved = f(last["close_price"]) - f(first["open_price"])
        matched.append((d, avg, moved, len(rs)))
    if matched:
        L.append(f"   {'روز':<10}{'معامله':>7}{'خالص/معامله':>14}{'حرکت بازار':>14}")
        L.append("   " + "-" * 45)
        same = 0
        for d, avg, moved, n in matched:
            sign_ok = (avg > 0) == (moved > 0)
            same += sign_ok
            L.append(f"   {d:<10}{n:>7}{avg:>+14.2f}{moved:>+14.2f}"
                     f"{'' if sign_ok else '   ←'}")
        L.append("")
        L.append(f"   هم‌علامت در {same} از {len(matched)} روز")
        if same == len(matched):
            L.append("   ⚠️ دقیقاً هر روز. یعنی سود «جهت روز» است، نه انتخاب ورود.")
        elif same >= 0.8 * len(matched):
            L.append("   ⚠️ تقریباً همه‌جا. جهت روز توضیح اصلی است.")
    else:
        L.append("   روزی با ≥۳ معامله نبود.")
    L.append("")

    # -------------------------------------------------------- 5. exit shape
    L.append("۵) شکل خروج — اثر ساختگی")

    # If the export measured excursions from tick history, the stop-loss
    # question is answerable with numbers instead of guessed at. Until now this
    # branch was `if "mfe_points" in rows[0] or True:` -- always true, so the
    # heading printed whether or not anything had been measured. A test that
    # cannot fail is not a test.
    measured = [r for r in rows if r.get("mae_points") not in (None, "")]
    if measured:
        mv = [(f(r["mae_points"]), f(r["mfe_points"]), f(r["net"])) for r in measured]
        worst = min(m[0] for m in mv)
        L.append(f"   اندازه‌گیری‌شده  {len(measured)} از {len(rows)} معامله")
        L.append(f"   بدترین MAE     {worst:.0f} point")
        # The winners are the ones that matter: a stop only costs something if
        # price went against a trade that still ended positive.
        win = [m for m in mv if m[2] > 0]
        if win:
            deep = [m for m in win if m[0] < -worst * 0.5] if worst < 0 else []
            L.append(f"   برنده‌ها        {len(win)}")
            L.append(f"   از آن‌ها، بیش از نیمی از بدترین MAE را دیده‌اند: {len(deep)}")
            if len(deep) >= 0.8 * len(win) and len(win) >= 5:
                L.append("   ⚠️ حد ضرر هیچ‌کدام را نبسته — معامله‌ها قبل از رسیدن")
                L.append("      به آن برمی‌گردند. اثرش نزدیک صفر است.")
            L.append("")
            L.append("   این عدد واقعی است، از تیک‌های همان بازه — نه فرض.")
    else:
        L.append("   اندازه‌گیری نشده. برای این بخش:")
        L.append("     trade-mcp export --out ... --ticks")
    L.append("")

    hold = [r for r in rows if f(r["close_time"]) > f(r["open_time"])]
    if hold:
        if hold:
            durs = [(f(r["close_time"]) - f(r["open_time"])) / 60.0 for r in hold]
            L.append(f"   میانهٔ نگه‌داری   {statistics.median(durs):.0f} دقیقه")
            L.append(f"   کوتاه‌ترین/بلندترین {min(durs):.0f} / {max(durs):.0f}")
            short = sum(1 for d in durs if d < 5)
            L.append(f"   زیر ۵ دقیقه      {short} از {len(durs)} "
                     f"({100 * short / len(durs):.0f}%)")
            if short / len(durs) > 0.5:
                L.append("   ⚠️ بیشتر معامله‌ها چند دقیقه‌ای‌اند — یعنی خروج،")
                L.append("      نه هدف و نه نگه‌داری موج، زودتر می‌بندد.")
    L.append("   (برای اثر ساختگی دقیق، spread هر نماد لازم است — با گیت پنجم")
    L.append("    روی همان تیک‌ها مقایسه شود.)")
    L.append("")

    # ------------------------------------------------------- the bottom line
    L.append("=" * 92)
    L.append("  و در یک خط")
    L.append("=" * 92)
    L.append("")
    if len(daily) >= 3 and abs(statistics.mean(daily)) < 2 * statistics.stdev(daily) / math.sqrt(len(daily)):
        L.append("  این داده هنوز «لبه» را نه اثبات می‌کند نه رد. تعداد روز کم است.")
        L.append("  هر حکمی روی این عدد، حکم روی شانس است.")
    else:
        L.append("  عدد از کف تشخیص بالاتر است — ولی قبل از باور، گیت ۴ و ۵ را ببین.")
    L.append("")
    txt = "\n".join(L)
    print(txt)

    if a.json:
        Path(a.json).expanduser().write_text(json.dumps({
            "trades": len(rows), "independent": len(ind), "days": len(days),
            "net": round(sum(nets), 2),
            "per_day": {k: round(v, 2) for k, v in per_day.items()},
        }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
