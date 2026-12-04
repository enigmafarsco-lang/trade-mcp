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

SCRIPT_VERSION = "2026-12-04.1"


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

    def halfsplit(key: str) -> None:
        vals = sorted(f[key] for f in feats)
        if len(vals) < 10:
            return
        cut = vals[len(vals) // 2]
        hi = [f for f in feats if f[key] >= cut]
        lo = [f for f in feats if f[key] < cut]
        if len(hi) < 5 or len(lo) < 5:
            return
        hn = sum(1 for f in hi if f["never_green"])
        ln = sum(1 for f in lo if f["never_green"])
        pv = fisher(hn, len(hi) - hn, ln, len(lo) - ln)
        hp = 100.0 * hn / len(hi)
        lp = 100.0 * ln / len(lo)
        mark = "✓" if pv < 0.05 else " "
        print(f"  {mark} {key:14s} بالا {hp:5.1f}% (n={len(hi):>3})"
              f"   پایین {lp:5.1f}% (n={len(lo):>3})   p={pv:.3f}")

    print()
    print("=" * 80)
    print("آیا شکل بازار پیش از ورود، هرگز-سبز را جدا می‌کند؟")
    print("=" * 80)
    print("  میانه‌ی هر ویژگی، دو نیم می‌شود؛ نیمه‌ی بالا در برابر نیمه‌ی پایین.")
    print()
    halfsplit("rng60_atr")
    halfsplit("rng15_atr")
    halfsplit("dist_atr")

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
