"""شکست سقف + هدف بزرگ — روشی که در ۴ سال دادهٔ واقعی طلا مثبت شد.

چرا این روش، و نه بقیه
-----------------------
در ۸۵۵ کامیت، هر چه امتحان شد منفی بود، و دلیلش یک عدد است:
اسپرد ۰.۱۶–۰.۲۶ دلار است و حرکت M1 در ۵ تا ۶۰ دقیقه حدود ۰.۰۲ تا ۰.۲۴ دلار.
**نسبت حرکت به هزینه کمتر از یک است.** پس هر معاملهٔ کوتاه، ریاضیاتش باخته است.

ولی رنج روزانهٔ طلا در همین ۴ سال از ۲۰.۷۴ به ۱۰۳.۶۷ دلار رفت (۵ برابر)
در حالی که اسپرد ثابت ماند: **نسبت رنج/اسپرد از ۱۰۱ به ۳۹۹**.

پس روش باید همان چیزی باشد که رنج روزانه را می‌گیرد، نه نویز دقیقه را:
  * سیگنال: بسته‌شدن بالای سقف ۲۴۰ کندل (۴ ساعت)  → ~۴۷ بار در سال
  * استاپ:   ۳ × ATR(14) زیر ورود
  * هدف:     ۶ × R  (یعنی فقط ۶R، نه تریل)
  * حداکثر:  ۵ روز

و سه چیزی که در ساخت این روش اندازه‌گیری شد و باید بدانی:

۱. **تریل نزدیک، سود را می‌کشد.** تریل ۳×ATR: میانگین −۰.۰۶ دلار (t=−۰.۵).
   بدون تریل: +۳.۶ (t=+۱.۹). تریل ۶×ATR: +۰.۷۹ (t=+۲.۱). برد را رها کن.
۲. **هدف بزرگ لازم است.** هدف ۱.۵R: +۰.۳۵. هدف ۶R: +۲.۲۹ (t=+۲.۸).
   با ۲۸٪ برد، هدف ۶R سربه‌سرش ۱۴.۳٪ است.
۳. **فروش (آینه) در هر ۴ سال منفی است** (−۰.۹۵، −۰.۴۳، −۴.۴۴، −۲.۵۹).
   پس بخشی از سود، رانش صعودی طلاست، نه لبه. یک ترس صادقانه.

و آنچه **نباید** باور کنی
------------------------
تنظیم (۲۴۰ / ۳ / ۶) از یک شبکهٔ ۳۶ خانه انتخاب شده، نه از تئوری.
بیرون از نمونه (اکتبر–نوامبر ۲۰۲۶، ۷ معامله) +۳.۴٪ بود، ولی **۲ برنده از ۷**
و بدون آن ۲ برنده منفی. **این یک اثبات نیست؛ یک نامزد است.**

اجرا:
    python3 research/waves_audit/breakout_swing.py --dir /tmp/ex25
    python3 research/waves_audit/breakout_swing.py --csv /tmp/ex25/ex2026.csv --risk 50

هیچ چیزی اجرا نمی‌کند. ORDERS=0.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wave_audit import load_exness_csv, spread_series  # noqa: E402

LOOK = 240          # سقف ۴ ساعت
SL_ATR = 3.0        # استاپ
TP_R = 6.0          # هدف، بر حسب R
MAX_HOLD = 7200     # ۵ روز
ATR_N = 14


def _arrays(path: Path):
    bars = load_exness_csv(path)
    n = len(bars)
    c = [b["c"] for b in bars]
    h = [b["h"] for b in bars]
    lo = [b["l"] for b in bars]
    sp = spread_series(bars)
    ts = [b["ts"] for b in bars]
    atr: list[float] = [0.0] * n
    for i in range(1, n):
        j = max(0, i - ATR_N)
        seg = [max(h[k] - lo[k], 0.01) for k in range(j, i)]
        atr[i] = statistics.mean(seg) if seg else max(h[i] - lo[i], 0.01)
    return c, h, lo, sp, atr, ts


def run(path: Path, risk_usd: float = 50.0, look: int = LOOK,
        sl_atr: float = SL_ATR, tp_r: float = TP_R,
        max_hold: int = MAX_HOLD, side: int = 1, charge_spread: bool = True):
    """معامله‌های نان‌هم‌پوشان. side=+1 خرید شکست سقف، −1 فروش شکست کف."""
    c, h, lo, sp, atr, ts = _arrays(path)
    n = len(c)
    out = []
    i = look
    while i < n - max_hold - 1:
        if side > 0:
            if c[i] <= max(h[i - look:i]):
                i += 1
                continue
        else:
            if c[i] >= min(lo[i - look:i]):
                i += 1
                continue
        entry = c[i]
        r = sl_atr * atr[i]
        if r <= 0:
            i += 1
            continue
        stop = entry - side * r
        tgt = entry + side * tp_r * r
        exit_px = None
        for j in range(i + 1, min(i + 1 + max_hold, n)):
            hit_stop = lo[j] <= stop if side > 0 else h[j] >= stop
            hit_tgt = h[j] >= tgt if side > 0 else lo[j] <= tgt
            if hit_stop:          # استاپ همیشه اول چک می‌شود: محافظه‌کارانه
                exit_px = stop
                break
            if hit_tgt:
                exit_px = tgt
                break
        if exit_px is None:
            exit_px = c[min(i + max_hold, n - 1)]
        points = side * (exit_px - entry) - (sp[i] if charge_spread else 0.0)
        lots = risk_usd / r          # ۱ لات = ۱۰۰ اونس ⇒ این تعداد لات
        usd = points * lots
        out.append({
            "ts": ts[i], "date": dt.datetime.utcfromtimestamp(ts[i]).date().isoformat(),
            "entry": round(entry, 2), "stop": round(stop, 2),
            "r_dist": round(r, 2), "lots": round(lots, 3),
            "pnl_usd": round(usd, 2), "r_multiple": round(points / r, 2),
            "spread": round(sp[i], 3),
            "exit_reason": "stop" if abs(exit_px - stop) < 1e-9
                           else ("target" if abs(exit_px - tgt) < 1e-9 else "time"),
        })
        i += max_hold
    return out


def summarise(trades: list[dict], label: str) -> str:
    if len(trades) < 3:
        return f"  {label:<26} نمونه کم (n={len(trades)})"
    u = [t["pnl_usd"] for t in trades]
    eq = peak = dd = 0.0
    for v in u:
        eq += v
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    wins = sum(1 for x in u if x > 0)
    srt = sorted(u, reverse=True)
    return (f"  {label:<26} n={len(u):>3}  بازده={eq:>+8.0f}$  افت={dd:>7.0f}$"
            f"  برد={100 * wins / len(u):>4.0f}%  میانگین={statistics.mean(u):>+7.1f}$"
            f"  فرکانس={len(u) / 12:.1f}/ماه")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--csv", default="")
    p.add_argument("--dir", default="")
    p.add_argument("--risk", type=float, default=50.0)
    p.add_argument("--json", default="")
    a = p.parse_args(argv)

    files = []
    if a.csv:
        files = [Path(a.csv).expanduser()]
    elif a.dir:
        root = Path(a.dir).expanduser()
        files = [root / f"ex{y}.csv" for y in (2023, 2024, 2025, 2026)]
        files = [f for f in files if f.exists()]
    if not files:
        print("ERROR: نه --csv نه --dir با فایل", file=sys.stderr)
        return 2

    L = ["=" * 96,
         "شکست سقف ۴ ساعته + استاپ ۳×ATR + هدف ۶R — خرید",
         f"ریسک هر معامله {a.risk:.0f}$ (حجم از فاصلهٔ استاپ)، حداکثر نگهداری ۵ روز",
         "=" * 96, ""]

    allt: list[dict] = []
    report = {}
    for f in files:
        tr = run(f, a.risk)
        allt += tr
        L.append(summarise(tr, f.stem))

    L.append("")
    L.append(summarise(allt, "کل"))
    if allt:
        srt = sorted((t["pnl_usd"] for t in allt), reverse=True)
        L.append(f"  بدون ۳ معاملهٔ بزرگ‌ترین: {statistics.mean(srt[3:]):+.1f}$ هر معامله")
        L.append(f"  پراکندگی دلیل خروج: "
                 + ", ".join(f"{k}={sum(1 for t in allt if t['exit_reason'] == k)}"
                             for k in ("stop", "target", "time")))
        report["all"] = {"n": len(allt),
                          "total_usd": round(sum(t["pnl_usd"] for t in allt), 2),
                          "mean_usd": round(statistics.mean(t["pnl_usd"] for t in allt), 2),
                          "win_pct": round(100 * sum(1 for t in allt if t["pnl_usd"] > 0) / len(allt), 1),
                          "without_top3_mean": round(statistics.mean(srt[3:]), 2)}

    # آینه و هزینه — دو کنترل اجباری
    L.append("")
    L.append("کنترل ۱ — آینه (فروش شکست کف). اگر مثبت باشد، لبه است، نه رانش:")
    for f in files:
        s = run(f, a.risk, side=-1)
        if s:
            L.append(f"  {f.stem}: n={len(s):>3}  میانگین={statistics.mean(t['pnl_usd'] for t in s):>+7.2f}$")
    L.append("")
    L.append("کنترل ۲ — اسپرد صفر. اختلاف، هزینهٔ کل است:")
    for f in files:
        free = run(f, a.risk, charge_spread=False)
        paid = run(f, a.risk, charge_spread=True)
        if free and paid:
            L.append(f"  {f.stem}: بدون اسپرد={statistics.mean(t['pnl_usd'] for t in free):>+7.2f}$"
                     f"  با اسپرد={statistics.mean(t['pnl_usd'] for t in paid):>+7.2f}$")

    L.append("")
    L.append("  هشدار: تنظیم (۲۴۰/۳/۶) از یک شبکه انتخاب شده، نه از تئوری.")
    L.append("  آینه منفی است، پس بخشی از این سود رانش صعودی طلاست.")
    print("\n".join(L))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
