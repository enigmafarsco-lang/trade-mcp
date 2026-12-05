#!/usr/bin/env python3
"""چرا ۶۶ ورود هرگز سبز نشد؟  چه چیزی در لحظه‌ی ورود فرق داشت؟

    python3 ./scripts/entry_anatomy.py --logs-dir ~/trade-mcp-live/logs

فقط می‌خواند. ORDERS=0.

منطق:
  ژورنال می‌گوید «۶۶ معامله هرگز سبز نشد و −۳۱۶ دلار ساخت». آن ۶۳٪ ضرر است.
  هیچ ناب تریل/استاپ این را عوض نمی‌کند، چون معامله‌ای که هرگز سبز نمی‌شود
  هیچ‌وقت به تریل نمی‌رسد.

  این اسکریپت فقط از فیلدهایی استفاده می‌کند که **قبل از ورود** معلوم‌اند:
  نماد، سمت، ساعت، روز هفته، ATR، عرض استاپ، موتور، و trigger.
  هیچ‌کدام نتیجه‌ی معامله نیست، پس این «دور زدن» نیست.

  هدف پیدا کردن یک علامتِ قبل از ورود است که بتواند آن ۶۶ را از ۴۶ جدا کند —
  نه توضیح دادن بعد از واقعه.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from math import comb
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.8"
WEEKDAYS = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]


def pick(row, keys):
    for k in keys:
        if row.get(k) is not None:
            return row[k]
    return None


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def load(logs: Path) -> list[dict]:
    rows = []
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
            rows.append(r)
    return rows


def build(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        entry = num(pick(r, ("avg_entry", "leg1_entry")))
        stop = num(pick(r, ("stop_initial",)))
        atr = num(pick(r, ("atr_at_entry",)))
        peak = pick(r, ("peak_favorable",))
        opened = num(pick(r, ("opened_at",)))
        if entry <= 0 or not opened:
            continue
        risk = abs(entry - stop) if stop else None
        dt = datetime.fromtimestamp(opened, tz=timezone.utc)
        out.append({
            "symbol": str(pick(r, ("symbol",)) or "?"),
            "side": str(pick(r, ("side",)) or "?").lower(),
            "engine": str(pick(r, ("engine",)) or pick(r, ("regime",)) or "?"),
            "atr": atr,
            "risk": risk,
            "risk_atr": (risk / atr) if risk and atr else None,
            "hour": dt.hour,
            "weekday": dt.weekday(),
            "date": dt.strftime("%Y-%m-%d"),
            "pnl": num(pick(r, ("net_pnl_usd",))),
            "reason": str(pick(r, ("exit_reason",)) or "?"),
            "peak": num(peak) if peak is not None else None,
            "never_green": (num(peak) <= 0.0) if peak is not None else None,
        })
    return out


def table(items: list[dict], key: str, limit: int = 12) -> list[tuple]:
    groups: dict = defaultdict(list)
    for i in items:
        groups[i[key]].append(i)
    out = []
    for k, v in groups.items():
        if len(v) < 3:
            continue
        ng = [i for i in v if i["never_green"]]
        out.append({
            "k": k, "n": len(v), "never": len(ng),
            "never_pct": 100.0 * len(ng) / len(v),
            "pnl": round(sum(i["pnl"] for i in v), 2),
            "per": round(sum(i["pnl"] for i in v) / len(v), 2),
        })
    out.sort(key=lambda x: -x["n"])
    return out[:limit]


def main() -> int:
    ap = argparse.ArgumentParser(description="what distinguishes a never-green entry? (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    rows = build(load(args.logs_dir))
    judged = [r for r in rows if r["never_green"] is not None]
    if not judged:
        print("هیچ ردیفی peak_favorable ندارد.", file=sys.stderr)
        return 2

    ng = [r for r in judged if r["never_green"]]
    ok = [r for r in judged if not r["never_green"]]

    print("=" * 80)
    print(f"ENTRY ANATOMY  —  چرا این ورودها هرگز سبز نشدند؟   [v{SCRIPT_VERSION}]")
    print("=" * 80)
    print(f"  معامله با peak_favorable: {len(judged)}")
    print(f"  هرگز سبز نشد : {len(ng):>4}  ({100.0*len(ng)/len(judged):.1f}%)  "
          f"{sum(r['pnl'] for r in ng):+.2f} دلار")
    print(f"  سبز شد       : {len(ok):>4}  ({100.0*len(ok)/len(judged):.1f}%)  "
          f"{sum(r['pnl'] for r in ok):+.2f} دلار")
    print()
    print("  ⓘ این اسکریپت فقط از چیزهایی استفاده می‌کند که قبل از ورود معلوم‌اند.")
    print("    اگر تفاوتی پیدا نشود، یعنی در این فیلدها اثری نیست.")

    days = sorted({r["date"] for r in judged})
    if len(days) < 5:
        print()
        print(f"  ⚠ فقط {len(days)} روز داده ({days[0]} … {days[-1]}).")
        print("    هر تفاوتی که به روز یا ساعت بسته باشد، با این حجم قابل اعتماد نیست.")

    # نمادها مستقل نیستند. USDJPY، EURJPY، GBPJPY، AUDJPY و DJCJPC همه به یک چیز
    # شرط می‌بندند: قدرت ین. شمردنشان به‌عنوان «۵ نماد» خطای مستقل‌بودن است، و
    # درصد «هرگز سبز» را مطمئن‌تر از آنچه هست نشان می‌دهد.
    GROUPS = {
        "ین": ("USDJPY_i", "EURJPY_i", "GBPJPY_i", "AUDJPY_i", "DJCJPC_i"),
        "فلز": ("XAUUSD_i", "XAGUSD_i"),
        "شاخص آمریکا": ("NAS100_i", "US500_i", "US30_i"),
        "شاخص اروپا": ("GER40_i",),
        "انرژی": ("WTI_i", "CRUDEF7_i", "BRENTF7_i"),
        "ارز": ("GBPUSD_i",),
        "کریپتو": ("BITCOIN_i", "ETHEREUM_i"),
    }
    sym_group = {sym: g for g, syms in GROUPS.items() for sym in syms}
    for r in judged:
        r["group"] = sym_group.get(r["symbol"], "سایر")

    sections = [
        ("نماد", "symbol", lambda v: str(v)),
        ("گروه (نه نماد)", "group", lambda v: str(v)),
        ("سمت", "side", lambda v: "خرید" if v == "buy" else "فروش"),
        ("موتور", "engine", lambda v: str(v)[:26]),
        ("ساعت (UTC)", "hour", lambda v: f"{int(v):02d}:00"),
        ("روز هفته", "weekday", lambda v: WEEKDAYS[int(v)]),
    ]
    dbg = {}
    for title, key, fmt in sections:
        t = table(judged, key)
        if not t:
            continue
        print()
        print("=" * 80)
        print(f"{title}")
        print("=" * 80)
        print(f"  {'':<18s} {'n':>5s} {'هرگز سبز':>10s} {'سود':>11s} {'هر معامله':>11s}")
        print("  " + "-" * 60)
        for row in t:
            flag = "  ←" if row["never_pct"] >= 70.0 else ""
            thin = " (کم)" if row["n"] < 15 else ""
            print(f"  {fmt(row['k'])[:18]:<18s} {row['n']:>5d} "
                  f"{row['never_pct']:>9.1f}% {row['pnl']:>+11.2f} {row['per']:>+11.2f}{flag}{thin}")
        dbg[key] = t

    # ── اعداد پیوسته: ATR و عرض استاپ ──
    #    ATR خام را عمداً چاپ نمی‌کنیم: طلا ۴.۵ و USDJPY ۰.۰۹ است، پس میانه‌ی
    #    همه با هم فقط می‌گوید «کدام نماد بیشتر معامله کرد»، نه چیزی درباره‌ی
    #    ورود. به‌جایش ATR را نسبت به میانه‌ی همان نماد می‌سنجیم.
    sym_atr: dict[str, float] = {}
    by_sym_atr: dict[str, list[float]] = defaultdict(list)
    for r in judged:
        if r["atr"]:
            by_sym_atr[r["symbol"]].append(r["atr"])
    for sym, vals in by_sym_atr.items():
        sym_atr[sym] = statistics.median(vals)
    for r in judged:
        base = sym_atr.get(r["symbol"])
        r["atr_rel"] = (r["atr"] / base) if (r["atr"] and base) else None

    for title, key, unit in (("ATR نسبت به میانه‌ی همان نماد", "atr_rel", "×"),
                             ("عرض استاپ ÷ ATR", "risk_atr", " ATR")):
        a = [r[key] for r in ng if r[key]]
        b = [r[key] for r in ok if r[key]]
        if len(a) < 5 or len(b) < 5:
            continue
        print()
        print("=" * 80)
        print(f"{title}")
        print("=" * 80)
        print(f"  {'':<12s} {'میانه':>10s} {'میانگین':>10s} {'n':>6s}")
        print(f"  {'هرگز سبز':<12s} {statistics.median(a):>10.3f} {statistics.mean(a):>10.3f} {len(a):>6d}")
        print(f"  {'سبز شد':<12s} {statistics.median(b):>10.3f} {statistics.mean(b):>10.3f} {len(b):>6d}")
        d = statistics.median(a) - statistics.median(b)
        span = (max(a + b) - min(a + b)) or 1.0
        print(f"  تفاوت میانه: {d:+.3f}{unit}   ({100.0*abs(d)/span:.0f}% از دامنه)")

    # ── تصمیم: آیا چیزی پیدا شد؟ ──
    # ── آیا یک معامله همه‌ی سود یک دسته را ساخته؟ ──
    print()
    print("=" * 80)
    print("تمرکز — آیا یک معامله سود یک گروه را ساخته؟")
    print("=" * 80)
    typical = statistics.median([abs(i["pnl"]) for i in judged if i["pnl"]]) or 1.0
    worst = []
    for key in ("hour", "symbol", "side"):
        for row in table(judged, key, limit=99):
            if row["n"] < 5 or row["pnl"] <= 0:
                continue
            members = [i for i in judged if i[key] == row["k"]]
            best_one = max((i["pnl"] for i in members), default=0.0)
            share = best_one / row["pnl"]
            # فقط وقتی که یک معامله هم اکثریت سود را ساخته و هم خودش
            # غیرعادی بزرگ بوده. وگرنه هر گروه کوچکی با یک برد معمولی هم
            # «متمرکز» به‌نظر می‌رسد و این بخش نویز می‌شود.
            if share >= 0.60 and best_one >= 4.0 * typical:
                worst.append((share, key, row["k"], row["n"], best_one, row["pnl"]))
    worst.sort(reverse=True)
    if worst:
        for share, key, k, n, best_one, total in worst[:5]:
            print(f"  {key}={k} (n={n}): سود کل {total:+.2f}، "
                  f"بزرگ‌ترین تک‌معامله {best_one:+.2f} ({100.0*share:.0f}% از آن)")
        print()
        print("  ⚠ این سود یک معامله است، نه یک الگو. با یک نمونه نمی‌شود قاعده ساخت.")
        print(f"    (معامله‌ی معمولی: {typical:.2f} دلار)")
    else:
        print("  هیچ گروهی سودش از یک معامله‌ی غیرعادی نیامده. ✓")

    # ── آزمون معناداری برای هر بخش: بدون آن، «شکاف بزرگ» با چشم انتخاب می‌شود ──
    def fisher_two_sided(a: int, b: int, c: int, d: int) -> float:
        n1, n2 = a + b, c + d
        N = n1 + n2
        K = a + c
        def ph(x: int) -> float:
            return comb(n1, x) * comb(n2, K - x) / comb(N, K)
        obs = ph(a)
        lo, hi = max(0, K - n2), min(K, n1)
        return sum(ph(x) for x in range(lo, hi + 1) if ph(x) <= obs + 1e-12)

    print()
    print("=" * 80)
    print("آزمون معناداری — کدام تفاوت واقعاً هست؟")
    print("=" * 80)
    print("  Fisher exact دوطرفه. p<۰.۰۵ یعنی با این حجم داده، شانس نیست.")
    print("  ولی ۲ روز داده است — حتی p کوچک هم برای فردا تضمین نیست.")
    print()
    sig = []
    for key in ("group", "side", "engine", "hour", "weekday"):
        t = table(judged, key, limit=99)
        cand = [r for r in t if r["n"] >= 15]
        if len(cand) < 2:
            continue
        hi = max(cand, key=lambda x: x["never_pct"])
        lo = min(cand, key=lambda x: x["never_pct"])
        if hi["k"] == lo["k"]:
            continue
        a = hi["never"]; b_ = hi["n"] - hi["never"]
        c = lo["never"]; d_ = lo["n"] - lo["never"]
        pv = fisher_two_sided(a, b_, c, d_)
        mark = "✓" if pv < 0.05 else " "
        print(f"  {mark} {key:<9s} {str(hi['k'])[:12]:<12s} {hi['never_pct']:5.1f}% (n={hi['n']:>2})"
              f"  در برابر  {str(lo['k'])[:12]:<12s} {lo['never_pct']:5.1f}% (n={lo['n']:>2})"
              f"   p={pv:.3f}")
        if pv < 0.05:
            sig.append((key, pv, hi, lo))
    if not sig:
        n_ng = sum(1 for r in judged if r["never_green"])
        print()
        print(f"  ✗ هیچ تفاوتی با p<۰.۰۵ نیست.")
        print()
        print(f"  ⚠ ولی این «نویز است» نیست — این «نمی‌دانیم» است.")
        print(f"    فقط {n_ng} ردیف هرگز-سبز داری. با این تعداد، آزمون فقط")
        print(f"    شکاف‌های بزرگ را می‌بیند. p=0.095 یعنی «نتوانستم نشان دهم»،")
        print(f"    نه «نشان دادم که نیست». p بین ۰.۰۵ و ۰.۱۵ با ۳۰ رویداد")
        print(f"    کاملاً با یک اثر واقعی سازگار است.")
        print(f"    اگر فردا p پایین بیاید، همین جدول‌ها یک اثر بوده‌اند.")

    # ── قدرت: این آزمون چه چیزی را می‌تواند ببیند؟ ──
    #    سلولی که بعد از دیدن داده انتخاب شود، p معتبر آزمایشی نیست.
    #    مهم‌تر: نبودِ p کوچک با ۳۰ رویداد به معنی نبودِ اثر نیست.
    n_ng = sum(1 for r in judged if r["never_green"])
    print()
    print("=" * 80)
    print("قدرت — این آزمون اصلاً چه چیزی را می‌تواند ببیند؟")
    print("=" * 80)
    print(f"  کل رویدادها (هرگز-سبز): {n_ng} از {len(judged)}")
    print("  با این تعداد، برای p<۰.۰۵ شکاف زیر حدود ۱۵ تا ۲۰ واحد")
    print("  کافی نیست — حتی اگر اثر واقعی باشد.")
    print()
    print("  ⓘ سلول «بهترین» و «بدترین» بعد از دیدن داده انتخاب می‌شوند،")
    print("    پس این p کمی خوش‌بینانه است، نه بدبینانه.")
    print()
    print("  ⇒ تصمیم: p>۰.۰۵ را «رد» نخوان. بخوان «هنوز نه».")

    # ── تلاقی: آیا دو «یافته» در واقع یک چیزند؟ ──
    #    اگر همه‌ی معامله‌های بد گروه ین، «خرید» باشند، آن‌وقت «خرید بد است» و
    #    «ین بد است» یک حرف‌اند با دو لباس. بدون این جدول، دو تأیید می‌بینیم
    #    که در واقع یک مشاهده است — همان خطایی که با نمادهای همبسته گرفتیم.
    if len(sig) >= 2:
        print()
        print("=" * 80)
        print("تلاقی — آیا این دو یافته یکی‌اند؟")
        print("=" * 80)
        (k1, p1, hi1, lo1), (k2, p2, hi2, lo2) = sig[0], sig[1]
        if k1 == "group" and k2 == "side":
            k1, k2 = k2, k1
            hi1, hi2 = hi2, hi1
            (p1, p2) = (p2, p1)
        if k1 == "side" and k2 == "group":
            bad_group = hi2["k"]
            print(f"  سمت × گروه  (ستون‌ها: هرگز سبز / کل، به تفکیک سمت)")
            print(f"  {'گروه':<16s} {'خرید':>16s} {'فروش':>16s}")
            print("  " + "-" * 50)
            for g in sorted({r["group"] for r in judged}):
                cells = []
                for sd in ("buy", "sell"):
                    m = [r for r in judged if r["group"] == g and r["side"] == sd]
                    if not m:
                        cells.append(f"{'—':>16s}")
                    else:
                        ng_n = sum(1 for r in m if r["never_green"])
                        cells.append(f"{100.0*ng_n/len(m):>9.1f}% /{len(m):>3d}")
                print(f"  {g:<16s} {cells[0]} {cells[1]}")

            # آیا یافته‌ی سمت بیرون از گروه بد هم می‌ماند؟
            outside = [r for r in judged if r["group"] != bad_group]
            b = [r for r in outside if r["side"] == "buy"]
            s_ = [r for r in outside if r["side"] == "sell"]
            # ۱۰ سقفِ من است، نه یک قاعده‌ی آماری. با ۱۱ معامله هم p می‌شود
            # ۰.۰۱۸ و بی‌معنی است؛ پس هر دسته باید حداقل ۲۰ داشته باشد.
            MIN_SIDE = 20
            if len(b) < MIN_SIDE or len(s_) < MIN_SIDE:
                print()
                thin = ", ".join(
                    f"{lab} {len(v)}"
                    for lab, v in (("خرید", b), ("فروش", s_))
                    if len(v) < MIN_SIDE
                )
                print(f"  ⓘ برای آزمون سمت بیرون از «{bad_group}»، هر دسته به {MIN_SIDE} معامله")
                print(f"    نیاز دارد. کم داری: {thin}.")
                print("    ⇒ این بخش درباره‌ی مستقل بودن دو یافته ساکت است — نه تأیید، نه رد.")
            else:
                bn = sum(1 for r in b if r["never_green"])
                sn = sum(1 for r in s_ if r["never_green"])
                pv = fisher_two_sided(bn, len(b)-bn, sn, len(s_)-sn)
                print()
                print(f"  بیرون از «{bad_group}»:  خرید {100.0*bn/len(b):.1f}% (n={len(b)})"
                      f"   فروش {100.0*sn/len(s_):.1f}% (n={len(s_)})   p={pv:.3f}")
                # مقایسه‌ی دو زیرگروه با هم، نه با کل. اگر اثر در *هر دو*
                # لایه در یک جهت باشد، «یکی است» نتیجه‌گیری غلط است؛ آن‌وقت
                # فقط کم‌جمعیت است. تفاوت را با فاصله‌ی اطمینان بگو.
                import math as _m
                def gap_ci(bb, ss):
                    if not bb or not ss:
                        return None
                    p1 = sum(1 for r in bb if r["never_green"]) / len(bb)
                    p2 = sum(1 for r in ss if r["never_green"]) / len(ss)
                    se = _m.sqrt(p1*(1-p1)/len(bb) + p2*(1-p2)/len(ss))
                    return (p1 - p2, 1.96*se)

                out_gap = gap_ci(b, s_)
                in_grp = [r for r in judged if r["group"] == bad_group]
                in_gap = gap_ci([r for r in in_grp if r["side"] == "buy"],
                                [r for r in in_grp if r["side"] == "sell"])

                if pv < 0.05:
                    print("  ✓ تفاوت سمت بیرون از گروه بد هم معنادار می‌ماند — دو یافته‌ی جدا.")
                elif out_gap and in_gap and out_gap[0] * in_gap[0] > 0:
                    print(f"  ~ بیرون از گروه بد معنادار نیست، ولی *جهتش* یکی است:")
                    print(f"      داخل  «{bad_group}»: {100.0*in_gap[0]:+.1f} واحد"
                          f" ± {100.0*in_gap[1]:.1f}")
                    print(f"      بیرون از «{bad_group}»: {100.0*out_gap[0]:+.1f} واحد"
                          f" ± {100.0*out_gap[1]:.1f}")
                    print()
                    print("    هر دو لایه در یک جهت‌اند و اندازه‌شان نزدیک است.")
                    print("    هیچ‌کدام تنها معنادار نیست چون هر کدام کوچک است —")
                    print("    ولی این «یکی بودن» نیست. سمت و گروه دو چیز جدا به‌نظر می‌رسند.")
                else:
                    print("  ✗ بیرون از گروه بد، جهت تفاوت سمت هم عوض می‌شود.")
                    print("    یعنی «خرید بد است» احتمالاً همان «ین بد است» است،")
                    print("    نه یک چیز دیگر. یک یافته داری، نه دو.")

    print()
    print("=" * 80)
    print("حکم")
    print("=" * 80)
    # حکم باید از *همان* آزمون بیاید که بالا چاپ شد. قبلاً یک آستانه‌ی
    # جداگانه‌ی ۲۵ واحدی داشت، و نتیجه این شد که یک‌جا p=0.030 «✓» و
    # پایین‌تر «✗ هیچ فیلدی جدا نمی‌کند» — دو جمله‌ی متناقض در یک خروجی.
    n_ng = sum(1 for r in judged if r["never_green"])
    n_ok = len(judged) - n_ng
    if sig:
        key, pv, hi, lo = min(sig, key=lambda x: x[1])
        gap = hi["never_pct"] - lo["never_pct"]
        print(f"  ✓ «{key}» از آزمون بیرون آمد:  p={pv:.3f}")
        print(f"      کمترین: {lo['k']}  →  {lo['never_pct']:.0f}% هرگز سبز"
              f"  (n={lo['n']}, {lo['per']:+.2f} دلار)")
        print(f"      بیشترین: {hi['k']}  →  {hi['never_pct']:.0f}% هرگز سبز"
              f"  (n={hi['n']}, {hi['per']:+.2f} دلار)")
        print(f"      شکاف: {gap:.0f} واحد درصد")
        print()
        print(f"  با {n_ng} رویداد روی ۲ روز، این یک علامت است نه قاعده.")
        print("  اگر روی روزهای بعد هم بماند، آن‌وقت قاعده است.")
        if len(sig) >= 2:
            print("  دو فیلد بیرون آمدند — بخش «تلاقی» بالا می‌گوید یکی‌اند یا دو تا.")
    elif n_ng == 0:
        print("  ⓘ هیچ معامله‌ی هرگز-سبزی در این داده نیست.")
        print("    چیزی برای جدا کردن نیست — حکم بی‌معنی است.")
        print("    نه تأیید، نه رد.")
    else:
        print(f"  ✗ هیچ فیلدی آن {n_ng} را از {n_ok} جدا نکرد (p>۰.۰۵).")
        print()
        print("  ⚠ این «نیست» نیست، «هنوز نه» است:")
        print(f"    فقط {n_ng} رویداد. آزمون شکاف‌های بزرگ را می‌بیند، نه متوسط.")
        if n_ng >= 20:
            print("    یک p بین ۰.۰۵ و ۰.۱۵ کاملاً با یک اثر واقعی سازگار است.")
        print()
        print("  یعنی: با فیلدهای ژورنال نتوانستم نشان دهم.")
        print("    اگر واقعاً فیلد ژورنال نیست، جایش در تیک‌هاست —")
        print("    شکل بازار در آن لحظه، نه ردیف بسته‌شده.")
        print("    → فایل بعدی: scripts/entry_tape_context.py")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    if args.json:
        print(json.dumps(dbg, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
