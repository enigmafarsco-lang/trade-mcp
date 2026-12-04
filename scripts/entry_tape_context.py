#!/usr/bin/env python3
"""شکل بازار در لحظه‌ی ورود — چیزی که در ژورنال نیست.

    sh ./tapeoff --logs-dir ~/trade-mcp-live/logs

فقط می‌خواند. ORDERS=0.

`entry_anatomy` فیلدهای ژورنال را آزمود و گفت «هنوز نه»: ۳۲ رویداد کم است،
و اگر اثر در فیلد ژورنال نباشد جایش در تیک‌هاست — درست پیش از ورود.

این اسکریپت برای هر معامله، تیک‌های *قبل* از `opened_at` را می‌خواند
(هیچ نگاهی به بعد از ورود ندارد) و چهار چیز را می‌سنجد:

  ۱) تکان (sweep) — ۶۰ ثانیه قبل چقدر دامنه داشت؟
  ۲) فاصله از میانه — قیمت ورود چند ATR از میانه‌ی ۳۰ دقیقه دور بود؟
  ۳) فشردگی — ۱۵ دقیقه قبل، دامنه تنگ بود (انفجار در راه)؟
  ۴) روند — ۳۰ دقیقه قبل، بازار هم‌جهت با معامله بود یا برخلاف؟

اگر هیچ‌کدام معامله‌های هرگز-سبز را از سبزها جدا نکند، آن‌وقت مسئله
واقعاً «ورود» نیست، و باید جای دیگری را نگاه کنیم.

صادقانه: با ۳۲ رویداد، فقط شکاف‌های بزرگ دیده می‌شوند. اسکریپت خودش
با یک بخش «قدرت» این را می‌گوید.
"""
from __future__ import annotations

import argparse
import bisect
import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from math import comb
from pathlib import Path

SCRIPT_VERSION = "2026-12-05.1"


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


GROUPS = {
    "USDJPY_i": "ین", "EURJPY_i": "ین", "GBPJPY_i": "ین",
    "AUDJPY_i": "ین", "DJCJPC_i": "ین",
}


def group_of(sym: str) -> str:
    return GROUPS.get(sym, "غیر ین")


def norm_symbol(s: str) -> str:
    return s.replace(" ", "_").replace("/", "_")


def load_trades(logs: Path) -> list[dict]:
    out = []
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
            peak = pick(r, ("peak_favorable",))
            opened = num(pick(r, ("opened_at",)))
            sym = pick(r, ("symbol",))
            entry = num(pick(r, ("avg_entry", "leg1_entry")))
            if peak is None or not opened or not sym or entry <= 0:
                continue
            out.append({
                "symbol": str(sym),
                "group": group_of(str(sym)),
                "side": str(pick(r, ("side",)) or "?").lower(),
                "opened": opened,
                "entry": entry,
                "atr": num(pick(r, ("atr_at_entry",))),
                "peak": num(peak),
                "never_green": num(peak) <= 0.0,
                "pnl": num(pick(r, ("net_pnl_usd",))),
            })
    return out


def load_tape(logs: Path, symbol: str) -> tuple[list[float], list[float]]:
    """(زمان‌ها، مید) — مرتب بر اساس زمان."""
    cands = list(logs.glob(f"s1_ticks_{symbol}_*.jsonl"))
    if not cands:
        cands = list(logs.glob(f"s1_ticks_{norm_symbol(symbol)}_*.jsonl"))
    ts_all: list[float] = []
    px_all: list[float] = []
    for p in cands:
        with p.open("rb") as fh:
            for line in fh:
                if not line.endswith(b"\n"):
                    break
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not isinstance(row, dict):
                    continue
                t = num(pick(row, ("ts", "time", "receipt")))
                bid = num(row.get("bid"))
                ask = num(row.get("ask"))
                if t <= 0 or bid <= 0 or ask <= 0:
                    continue
                ts_all.append(t)
                px_all.append(0.5 * (bid + ask))
    if not ts_all:
        return [], []
    order = sorted(range(len(ts_all)), key=lambda i: ts_all[i])
    return [ts_all[i] for i in order], [px_all[i] for i in order]


def window(ts: list[float], px: list[float], t0: float, t1: float) -> list[float]:
    lo = bisect.bisect_left(ts, t0)
    hi = bisect.bisect_left(ts, t1)
    return px[lo:hi]


def fisher(a, b, c, d):
    n1, n2 = a + b, c + d
    N, K = n1 + n2, a + c
    if N == 0 or K == 0:
        return 1.0
    def ph(x):
        return comb(n1, x) * comb(n2, K - x) / comb(N, K)
    obs = ph(a)
    return sum(ph(x) for x in range(max(0, K - n2), min(K, n1) + 1) if ph(x) <= obs + 1e-12)


def day_verdict(day_rows, feats) -> None:
    """تصمیم «اثر روزی است یا نه». جدا شد تا بتوان بدون نوار آزمودنش."""
    ok_days = [r for _, _, r in day_rows if r["p"] < 0.05]
    # p کمی بالای ۰.۰۵ «نبود» نیست. اگر نزدیک باشد باید همان‌طور
    # خوانده شود، نه به‌عنوان رد. این را سه بار در بخش حکم اشتباه
    # کردم؛ نباید در بخش «روز» تکرار شود.
    near = [r for _, _, r in day_rows if 0.05 <= r["p"] < 0.15]
    if len(day_rows) < 2:
        print("  ⚠ فقط یک روز با نوار. نمی‌شود گفت اثر روزی است یا نه.")
    elif len(ok_days) == len(day_rows):
        print("  ✓ اثر در هر روز به‌تنهایی هم دیده می‌شود. روزی نیست.")
    elif ok_days and len(ok_days) + len(near) == len(day_rows):
        print("  ~ اثر در هر روز یا دیده شد، یا «یک مو مانده» بود.")
        print("    هیچ روزی اثر را رد نکرد.")
        print()
        for d, n, r in day_rows:
            ng_d = len([f for f in feats if f["date"] == d and f["never_green"]])
            state = "دیده شد" if r["p"] < 0.05 else f"یک مو مانده (p={r['p']:.3f})"
            print(f"    {d}: {n:>3d} معامله، {ng_d:>2d} هرگز-سبز  →  {state}")
        print()
        print("  ⇒ این «اثر در ۱ از ۲ روز» نیست. این «در یک روز دیده شد،")
        print("    در روز دیگر نزدیک بود» است. با ۲ روز همین اندازه می‌شود.")
        print("    اگر فردا روز سوم هم p کوچک بدهد، روز رد می‌شود.")
    elif len(ok_days) == 0 and near:
        closest = min(near, key=lambda r: r["p"])
        c = closest["p"]
        print(f"  ~ هیچ روزی به‌تنهایی p<۰.۰۵ نداشت. ولی نزدیک‌ترین روز")
        print(f"    p={c:.3f} است — {c - 0.05:.3f} دور از خط.")
        print()
        for d, n, r in day_rows:
            ng_d = len([f for f in feats if f["date"] == d and f["never_green"]])
            if r["p"] < 0.05:
                state = "دیده شد"
            elif r["p"] < 0.15:
                state = f"یک مو مانده (p={r['p']:.3f})"
            elif n >= 60:
                state = "حجم کافی داشت، p بزرگ  ← شاهد مخالف"
            else:
                state = "قدرت نداشت (کم‌جمعیت)"
            print(f"    {d}: {n:>3d} معامله، {ng_d:>2d} هرگز-سبز  →  {state}")
        print()
        # جمله باید با جدول بالا یکی باشد. اگر همان‌جا «شاهد مخالف» چاپ شد،
        # این‌جا نمی‌شود گفت «بقیه قدرت نداشتند» — دو جمله‌ی متناقض.
        contra = [d for d, n, r in day_rows
                  if r["p"] >= 0.15 and n >= 60]
        if contra:
            print(f"  ⇒ در {len(contra)} روز با حجم کافی، اثر دیده نشد.")
            print("    آن‌ها «قدرت نداشت» نیستند — شاهد مخالف‌اند.")
            print("    روز نزدیک هم با این‌ها جمع می‌شود، توضیح نمی‌شود.")
        else:
            print("  ⇒ این «رد شد» نیست. یک روز نزدیک بود، بقیه قدرت نداشتند.")
            print(f"    با {len(day_rows)} روز همین اندازه می‌شود. روز بعدی تصمیم می‌گیرد.")
    elif len(ok_days) == 0:
        print("  ⚠ در هیچ روزی به‌تنهایی معنادار نیست — فقط وقتی همه")
        print("    با هم جمع شوند. با این تعداد روز طبیعی است؛ ولی یعنی")
        print("    «روز» را نمی‌شود رد کرد.")
    else:
        print(f"  ⚠ اثر در {len(ok_days)} از {len(day_rows)} روز دیده می‌شود,"
              f" و روزی p≥۰.۱۵ دارد.")
        print()
        print("  تفکیک «قدرت نداشت» از «نبود»:")
        strong_fail = []
        for d, n, r in day_rows:
            ng_d = len([f for f in feats if f["date"] == d and f["never_green"]])
            if r["p"] < 0.05:
                state = "دیده شد"
            elif r["p"] < 0.15:
                state = "یک مو مانده"
            elif n >= 60:
                state = "حجم کافی بود، دیده نشد  ← شاهد مخالف"
                strong_fail.append(d)
            else:
                state = "قدرت نداشت (کم‌جمعیت)"
            print(f"    {d}: {n:>3d} معامله، {ng_d:>2d} هرگز-سبز  →  {state}")
        print()
        if strong_fail:
            print("  ⇒ در روزهایی که معامله‌ی کافی داشتند، اثر نیامد.")
            print("    این ضعیف است — احتمالاً روز بسازنده است، نه قاعده.")
        else:
            print("  ⇒ هیچ روزی اثر را با قدرت کافی رد نکرد.")
            print("    این تأیید نیست، ولی شکست هم نیست.")


def main() -> int:
    ap = argparse.ArgumentParser(description="pre-entry tape shape (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    args = ap.parse_args()

    trades = load_trades(args.logs_dir)
    if not trades:
        print("هیچ ردیف معامله‌ای با peak_favorable نیست.", file=sys.stderr)
        return 2

    by_sym: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        by_sym[t["symbol"]].append(t)

    print("=" * 80)
    print(f"ENTRY TAPE CONTEXT  —  شکل بازار پیش از ورود   [v{SCRIPT_VERSION}]")
    print("=" * 80)
    print(f"  {len(trades)} معامله روی {len(by_sym)} نماد")

    feats: list[dict] = []
    no_tape: dict[str, int] = defaultdict(int)
    plotted: list[str] = []

    for sym, ts in sorted(by_sym.items()):
        print(f"  خواندن نوار {sym} …", file=sys.stderr)
        ts_ax, px_ax = load_tape(args.logs_dir, sym)
        if not ts_ax:
            no_tape[sym] = len(ts)
            continue
        plotted.append(sym)
        for t in ts:
            o = t["opened"]
            atr = t["atr"]
            px = window(ts_ax, px_ax, o - 1800, o)
            if len(px) < 20:
                no_tape[sym] += 1
                continue
            if atr <= 0:
                # ATR نبود → دامنه‌ی خود نوار را معیار می‌گیریم
                atr = max((max(px) - min(px)) / 6.0, 1e-9)
            pre60 = window(ts_ax, px_ax, o - 60, o)
            pre15 = window(ts_ax, px_ax, o - 900, o)
            pre30 = px
            mid30 = statistics.median(pre30)
            rng60 = (max(pre60) - min(pre60)) if len(pre60) >= 5 else 0.0
            rng15 = (max(pre15) - min(pre15)) if len(pre15) >= 10 else 0.0
            dist = (t["entry"] - mid30) / atr
            drift = (px[-1] - px[0]) / atr
            with_trend = (drift > 0) == (t["side"] == "buy")
            feats.append({
                "symbol": sym,
                "group": t["group"],
                "date": datetime.fromtimestamp(o, tz=timezone.utc).strftime("%Y-%m-%d"),
                "never_green": t["never_green"],
                "pnl": t["pnl"],
                "rng60_atr": rng60 / atr,
                "rng15_atr": rng15 / atr,
                "dist_atr": abs(dist),
                "against_trend": 0 if with_trend else 1,
            })

    if no_tape:
        print()
        print("  ⓘ نمادهای بدون نوار کافی (رد شدند):")
        for s, n in sorted(no_tape.items(), key=lambda x: -x[1]):
            print(f"      {s:20s} {n} معامله")
        print("    این‌ها در حکم زیر نیستند. اگر نمادهای مهم این‌جا باشند،")
        print("    ژورنال و نوار هم‌زمان نوشته نشده‌اند و باید بررسی شود.")

    if not feats:
        print()
        print("  ✗ هیچ معامله‌ای نوارِ هم‌زمان نداشت.")
        print("    یعنی نمی‌شودگفت «شکل بازار» چه بود — نه اینکه اثری نیست.")
        return 0

    ng = [f for f in feats if f["never_green"]]
    ok = [f for f in feats if not f["never_green"]]
    print()
    print(f"  با نوار: {len(feats)} معامله   (هرگز سبز {len(ng)}، سبز {len(ok)})")

    def halfsplit(key: str, items=None, indent: str = "  ") -> dict | None:
        items = feats if items is None else items
        vals = sorted(f[key] for f in items)
        if len(vals) < 10:
            return None
        cut = vals[len(vals) // 2]
        hi = [f for f in items if f[key] >= cut]
        lo = [f for f in items if f[key] < cut]
        if len(hi) < 5 or len(lo) < 5:
            return None
        hn = sum(1 for f in hi if f["never_green"])
        ln = sum(1 for f in lo if f["never_green"])
        pv = fisher(hn, len(hi) - hn, ln, len(lo) - ln)
        hp = 100.0 * hn / len(hi)
        lp = 100.0 * ln / len(lo)
        mark = "✓" if pv < 0.05 else " "
        if indent is not None:
            print(f"{indent}{mark} {key:14s} بالا {hp:5.1f}% (n={len(hi):>3})"
                  f"   پایین {lp:5.1f}% (n={len(lo):>3})   p={pv:.3f}")
        return {"key": key, "p": pv, "gap": hp - lp, "hp": hp, "lp": lp,
                "n_hi": len(hi), "n_lo": len(lo)}

    print()
    print("=" * 80)
    print("آیا شکل بازار پیش از ورود، هرگز-سبز را جدا می‌کند؟")
    print("=" * 80)
    print("  میانه‌ی هر ویژگی، دو نیم می‌شود؛ نیمه‌ی بالا در برابر نیمه‌ی پایین.")
    print()
    results = []
    for k in ("rng60_atr", "rng15_atr", "dist_atr"):
        r = halfsplit(k)
        if r:
            results.append(r)

    # against_trend دوحالته است (۰/۱)، نه پیوسته — تقسیم بر میانه روی آن
    # بی‌معنی است (همه در یک سمت می‌افتند) و بی‌صدا هیچ چاپ نمی‌کرد.
    ag = [f for f in feats if f["against_trend"] == 1]
    wt = [f for f in feats if f["against_trend"] == 0]
    if len(ag) >= 5 and len(wt) >= 5:
        an = sum(1 for f in ag if f["never_green"])
        wn = sum(1 for f in wt if f["never_green"])
        pv = fisher(an, len(ag) - an, wn, len(wt) - wn)
        mark = "✓" if pv < 0.05 else " "
        print(f"  {mark} {'برخلاف روند':14s} بله {100.0*an/len(ag):5.1f}% (n={len(ag):>3})"
              f"   نه  {100.0*wn/len(wt):5.1f}% (n={len(wt):>3})   p={pv:.3f}")
    else:
        print(f"  ⓘ «برخلاف روند» قابل آزمون نیست: "
              f"برخلاف {len(ag)}، هم‌جهت {len(wt)}.")

    # ── همبستگی بین ویژگی‌ها ──
    #    اگر دو ویژگی همان رتبه‌بندی را بدهند، «دو یافته» نیست: یک یافته با
    #    دو اسم، و آزمون چندگانه باید ۳ حساب کند نه ۴. داخل ین دو ویژگی
    #    عدد بایت‌به‌بایت یکسان دادند؛ تا این چاپ نشود نمی‌شود فهمید باگ است
    #    یا همبستگی واقعی.
    def spearman(xs: list[float], ys: list[float]) -> float:
        if len(xs) < 5:
            return 0.0
        def ranks(v):
            o = sorted(range(len(v)), key=lambda i: v[i])
            r = [0.0] * len(v)
            i = 0
            while i < len(o):
                j = i
                while j + 1 < len(o) and v[o[j + 1]] == v[o[i]]:
                    j += 1
                avg = (i + j) / 2.0 + 1.0
                for k in range(i, j + 1):
                    r[o[k]] = avg
                i = j + 1
            return r
        rx, ry = ranks(xs), ranks(ys)
        n = len(rx)
        mx, my = sum(rx) / n, sum(ry) / n
        num_ = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
        dx = sum((a - mx) ** 2 for a in rx) ** 0.5
        dy = sum((b - my) ** 2 for b in ry) ** 0.5
        return num_ / (dx * dy) if dx and dy else 0.0

    def corr_block(items, label):
        keys = ["rng60_atr", "rng15_atr", "dist_atr"]
        print(f"  {label}:")
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                r = spearman([f[keys[i]] for f in items], [f[keys[j]] for f in items])
                if abs(r) >= 0.6:
                    note = "  ← نزدیک به یکی، دو یافته نیست"
                elif abs(r) >= 0.3:
                    note = "  (همبسته، ولی جدا)"
                else:
                    note = ""
                print(f"      {keys[i]:10s} ~ {keys[j]:10s}  ρ={r:+.2f}{note}")
        print()

    print()
    print("=" * 80)
    print("همبستگی — آیا این دو ویژگی یک چیزند؟")
    print("=" * 80)
    corr_block(feats, "همه")
    corr_block([f for f in feats if f["group"] == "ین"], "فقط ین")
    corr_block([f for f in feats if f["group"] != "ین"], "بیرون ین")

    # ── آزمون چندگانه ──
    #    چهار ویژگی آزمودیم. با چهار آزمون، آستانه‌ی ۰.۰۵ دیگر ۰.۰۵ نیست:
    #    احتمال دست‌کم یک مثبت کاذب ۱-(۰.۹۵)^۴ ≈ ۱۹٪ است. اگر یک ویژگی
    #    «معنادار» شد، باید بگوید بعد از اصلاح هم می‌ماند یا نه.
    if results:
        print()
        print("=" * 80)
        print("آزمون چندگانه — چند چیز را آزمودیم؟")
        print("=" * 80)
        m = len(results) + (1 if len(ag) >= 5 and len(wt) >= 5 else 0)
        print(f"  {m} ویژگی آزموده شد. آستانه‌ی درست: p < {0.05/m:.4f}")
        print()
        for r in sorted(results, key=lambda x: x["p"]):
            adj = min(r["p"] * m, 1.0)
            # «نمی‌ماند» بی‌ادبانه است و «رد شد» غلط؛ چیزی رد نشده.
            verdict = "معنادار می‌ماند" if adj < 0.05 else "معنادار نیست"
            sym = "✓" if adj < 0.05 else " "
            print(f"  {sym} {r['key']:14s} p={r['p']:.3f}  اصلاح‌شده = {adj:.3f}"
                  f"   {verdict}")
        print()
        print("  ⓘ Bonferroni سخت‌گیرانه است، ولی دروغ نمی‌گوید.")
        print("    اگر یک ویژگی بعد از اصلاح هم بماند، دیگر نمی‌توان گفت شانس.")

    # ── دام همیشگی: آیا این فقط «ین» است؟ ──
    #    بارها این اشتباه را کردیم: یک ویژگی تازه پیدا می‌شد که در واقع
    #    همان گروه ین بود با لباس دیگر. پس همان آزمون را داخل و بیرون
    #    گروه ین تکرار می‌کنیم. اگر جهت برگشت، یافته یکی است نه دو تا.
    if results:
        print()
        print("=" * 80)
        print("آیا این فقط «ین» است با لباس تازه؟")
        print("=" * 80)
        yen = [f for f in feats if f["group"] == "ین"]
        oth = [f for f in feats if f["group"] != "ین"]
        print(f"  ین {len(yen)} معامله ({sum(1 for f in yen if f['never_green'])} هرگز سبز)"
              f"   |   غیر ین {len(oth)} ({sum(1 for f in oth if f['never_green'])} هرگز سبز)")
        print()
        for r in sorted(results, key=lambda x: x["p"])[:2]:
            print(f"  {r['key']}:")
            ry = halfsplit(r["key"], yen, indent="      ")
            ro = halfsplit(r["key"], oth, indent="      ")
            if ry and ro:
                same = (ry["gap"] > 0) == (ro["gap"] > 0)
                print(f"      تفاوت نیمه‌ی بالا منهای پایین:"
                      f"   داخل ین {ry['gap']:+.1f}   بیرون {ro['gap']:+.1f}")
                if same and ry["p"] >= 0.05 and ro["p"] >= 0.05:
                    print("      ⇒ هر دو لایه هم‌جهت‌اند ولی هیچ‌کدام تنها معنادار نیست.")
                    print("        این «یکی بودن» نیست — کم‌جمعیتی است.")
                elif not same:
                    print("      ⇒ جهت برگشت! یعنی داخل ین و بیرون ین دو چیزند.")
                    print("        آن یافته‌ی کلی قابل اعتماد نیست.")
                elif ro["p"] < 0.05:
                    print("      ⇒ بیرون از ین هم معنادار ماند. اثر جدا از گروه است.")
                elif ry["p"] < 0.05:
                    print("      ⇒ فقط داخل ین معنادار است. ممکن است همان یافته‌ی قدیمی باشد.")
            print()

    # ── برداشتن یک نماد، یکی یکی ──
    #    «بیرون ین» یک دسته‌ی بزرگ است که US30 هم داخلش است — بدترین نماد
    #    از نظر دلار. اگر اثر فقط از US30 بیاید، آن p=0.023 چیزی نیست جز
    #    همان یافته‌ی قدیمی یک لایه پایین‌تر. این همان دامی است که با «گروه»
    #    حل شد، و باید همان‌جا هم حل شود.
    if results:
        best = min(results, key=lambda x: x["p"])
        print()
        print("=" * 80)
        print(f"استحکام — اگر یک نماد را برداریم، «{best['key']}» می‌ماند؟")
        print("=" * 80)
        print(f"  کل p={best['p']:.3f}")
        print()
        syms = sorted({f["symbol"] for f in feats})
        rows_out = []
        for sym in syms:
            sub = [f for f in feats if f["symbol"] != sym]
            r = halfsplit(best["key"], sub, indent=None)
            if r:
                rows_out.append((sym, r))
        rows_out.sort(key=lambda x: -x[1]["p"])
        print(f"  {'برداشته':22s} {'بالا':>7s} {'پایین':>7s} {'p':>8s}  حکم")
        print("  " + "-" * 62)
        for sym, r in rows_out:
            flag = "" if r["p"] < 0.05 else "  ← می‌شکند"
            print(f"  {sym:22s} {r['hp']:6.1f}% {r['lp']:6.1f}% {r['p']:8.3f}{flag}")
        breaks = [s for s, r in rows_out if r["p"] >= 0.05]
        print()
        if best["p"] >= 0.05:
            # اصلاً از اول معنادار نبود؛ «شکستن» معنایی ندارد.
            print(f"  ⓘ p کل {best['p']:.3f} است — از اول معنادار نبود.")
            print("    پس «کدام نماد یافته را می‌شکند» پرسش درستی نیست.")
            print("    این جدول فقط می‌گوید یافته کجا قوی‌تر است، نه اینکه هست یا نه.")
        elif not breaks:
            print("  ✓ با برداشتن هر یک نماد، یافته می‌ماند.")
            print("    یک نماد به‌تنهایی آن را نمی‌سازد.")
        elif len(breaks) == len(rows_out):
            print(f"  ⚠ با برداشتن *هر* نماد، یافته ضعیف می‌شود.")
            print("    یعنی اثر پخش است، نه متمرکز — هیچ نمادی به‌تنهایی")
            print("    مسئول نیست. این نشانه‌ی خوبی است، برخلاف ظاهرش.")
        else:
            print(f"  ⚠ برداشتن {len(breaks)} نماد یافته را به p≥۰.۰۵ می‌برد:")
            print("    " + ", ".join(breaks))
            print("    اگر یکی از این‌ها را برداریم و اثر بماند، قاعده است.")
        print()
        print("  ⓘ این آزمون «حساسیت به یک مشاهده» را می‌سنجد، نه معناداری را.")
        print("    اگر همه‌جا p کوچک بماند، یافته پخش است. اگر یک نماد همه‌اش")
        print("    را بسازد، یافته یک معامله است.")

    # ── آیا این فقط یک روز است؟ ──
    #    همه‌ی آزمون‌های بالا روی اعداد *همان روزها* حساب می‌شوند. اگر کل
    #    اثر از یک روز بیاید، آن روز یک وضعیت بازار بود (مثلاً یک روند قوی
    #    در کل بازار)، نه یک قاعده. باید جدا آزموده شود — و اگر روزی ۱۵
    #    معامله دارد، آن روز هم بیش از یک مشاهده نیست.
    if results:
        best = min(results, key=lambda x: x["p"])
        days = sorted({f["date"] for f in feats})
        print()
        print("=" * 80)
        print(f"روز — آیا این فقط یک روز است؟  «{best['key']}»")
        print("=" * 80)
        print(f"  {len(days)} روز: {', '.join(days)}")
        print()
        print(f"  {'روز':12s} {'معامله':>7s} {'هرگز':>7s} {'بالا':>11s} {'پایین':>11s}"
              f" {'p':>8s}  {'کافی':>6s}")
        print("  " + "-" * 74)
        day_rows = []
        for d in days:
            sub = [f for f in feats if f["date"] == d]
            n_ng_d = sum(1 for f in sub if f["never_green"])
            r = halfsplit(best["key"], sub, indent=None)
            if r:
                # برای p≥۰.۰۵ باید بدانیم «قدرت نداشت» یا «رد شد».
                # این را نمی‌شود از p تنها فهمید؛ باید بگوییم چند بدترین
                # در هر نیمه بود.
                # «کافی» یعنی چند رویداد در هر نیمه، نه چند معامله.
                # ۱۹۲ معامله با ۲۸ رویداد (۱۴ از پایین) قدرت ندارد؛
                # ستون قبلی ۱۹۲ را «بله» می‌زد که گمراه‌کننده بود.
                ev_hi = round(r["hp"] * r["n_hi"] / 100.0)
                ev_lo = round(r["lp"] * r["n_lo"] / 100.0)
                enough = "بله" if min(ev_hi, ev_lo) >= 15 else "نه"
                print(f"  {d:12s} {len(sub):>7d} {n_ng_d:>7d}"
                      f" {r['hp']:10.1f}% {r['lp']:10.1f}% {r['p']:8.3f}"
                      f"  {enough:>6s}")
                day_rows.append((d, len(sub), r))
            else:
                print(f"  {d:12s} {len(sub):>7d} {n_ng_d:>7d}"
                      f"  {'—':>10s}  {'—':>10s}  {'کم':>8s}  {'نه':>6s}")
        print()
        day_verdict(day_rows, feats)

        print()
        print(f"  ⓘ {len(days)} روز یعنی {len(days)} مشاهده‌ی مستقل در سطح «روز». حتی اگر")
        print("    اثر راست باشد، ممکن است یک وضعیت بازار باشد که تمام شد.")

    print()
    print("=" * 80)
    print("قدرت")
    print("=" * 80)
    print(f"  رویداد (هرگز-سبز) با نوار: {len(ng)}")
    if len(ng) < 20:
        print(f"  ⚠ با {len(ng)} رویداد، این آزمون فقط شکاف‌های خیلی بزرگ را می‌بیند.")
        print("    p>۰.۰۵ این‌جا یعنی «هنوز نه» — نه «نیست».")
    else:
        print("  تعداد کافی برای دیدن شکاف متوسط هست، ولی ۲ روز داده هنوز کم است.")

    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
