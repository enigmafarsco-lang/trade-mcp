#!/usr/bin/env python3
"""gross_vs_cost.py — the one number that decides everything.

Every trade in the wave style pays one full spread: it buys at the ask and
sells at the bid. So

    net per trade  =  (mid move captured)  -  spread

The question "is the entry any good" is therefore asked at ZERO cost, on the
MID. If the gross mid move is not positive, no exit rule, no target, no window
and no symbol can rescue it, because the spread is a constant subtraction.

This script prints exactly that per symbol and per window, plus the bar the
strategy would have to clear.

Read-only. ORDERS=0.
"""

from __future__ import annotations

import argparse
import importlib.util
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def zscores(xs):
    """Leave-one-out z: can this one day be told apart from the rest?"""
    if len(xs) < 3:
        return [0.0] * len(xs)
    overall = statistics.pstdev(xs) if len(xs) > 1 else 0.0
    out = []
    for i, x in enumerate(xs):
        rest = xs[:i] + xs[i + 1:]
        m = sum(rest) / len(rest)
        sd = statistics.pstdev(rest) if len(rest) > 1 else 0.0
        if sd <= 1e-12:
            # every other value is identical: any difference at all is an
            # outlier. Fall back to the whole-sample scale, never to zero.
            sd = overall if overall > 1e-12 else abs(x - m)
        out.append((x - m) / sd if sd > 0 else 0.0)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    p.add_argument("--symbol", default="")
    p.add_argument("--windows", nargs="+", type=float, default=[2.5, 8.0, 30.0])
    p.add_argument("--targets", nargs="+", type=float, default=[1.0, 2.0])
    p.add_argument("--stop-usd", type=float, default=1.0)
    p.add_argument("--max-days", type=int, default=6)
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

    syms = [a.symbol] if a.symbol else aw.symbols_in(str(root))
    if not syms:
        print(f"ERROR: no tick files under {root}", file=sys.stderr)
        return 2

    L: list[str] = []
    L.append("=" * 88)
    L.append("gross_vs_cost — عدد خالص روی مید، قبل از اسپرد")
    L.append("net هر معامله = حرکت مید − اسپرد. پس اول حرکت مید را بسنج.")
    L.append("=" * 88)
    L.append("")
    L.append("  قانون: اگر حرکت مید منفی یا ≈۰ باشد، هیچ خروج/هدف/پنجره‌ای")
    L.append("  نمی‌تواند نجاتش دهد. اسپرد یک کسر ثابت است، نه یک پارامتر.")
    L.append("")

    for window in a.windows:
        L.append("=" * 88)
        L.append(f"پنجره {window:g}s")
        L.append("=" * 88)
        hdr = (f"  {'نماد':<18}{'اسپرد':>9}{'ن':>8}{'net/معامله':>12}"
               f"{'حرکت مید':>12}{'لازم':>8}{'کمبود':>9}{'روز⁺':>7}")
        L.append(hdr)
        L.append("  " + "-" * (len(hdr) - 2))
        all_gross = []
        results = []
        for sym in syms:
            files = sorted(root.glob(f"s1_ticks_{sym}_*.jsonl")) + \
                    sorted(root.glob(f"s1_ticks_{sym}_*.jsonl.gz"))
            files = files[-a.max_days:]
            if not files:
                continue
            cfg = aw.Config(window=window, min_quotes=6, target_usd=a.targets[0],
                            stop_usd=a.stop_usd, max_positions=3, max_hold=240.0)
            trades, per_day, sprs = [], [], []
            for f in files:
                try:
                    seg, _ = aw.load_ticks(f)
                except Exception:
                    continue
                if len(seg) < 50:
                    continue
                sprs.extend(round(r[2] - r[1], 6) for r in seg)
                r = aw.run(seg, cfg)
                trades.extend(r.trades)
                per_day.append(len(r.trades))
            if not trades:
                continue
            med = statistics.median(sprs) if sprs else 0.0
            if med <= 0:
                continue
            nets = [t["net_usd"] for t in trades]
            net_mean = statistics.mean(nets)
            gross = net_mean + med          # buy@ask/sell@bid => add one spread back
            z = zscores(nets)
            kept = [n for n, zz in zip(nets, z) if abs(zz) < 4.0]
            net_clean = statistics.mean(kept) if kept else net_mean
            gross_clean = net_clean + med
            results.append((sym, med, len(nets), net_mean, gross, z))
            all_gross.append(gross_clean)
            L.append(f"  {sym:<18}{med:>9.4f}{len(nets):>8}{net_mean:>12.4f}"
                     f"{gross:>12.4f}{med:>8.4f}{gross-med:>9.4f}"
                     f"{sum(1 for x in per_day if x):>3}/{len(files):<3}")
        if not results:
            L.append("  (هیچ نمادی معامله نداد)")
            L.append("")
            continue
        L.append("")
        pos = sum(1 for r in results if r[4] > 0)
        best = max(results, key=lambda r: r[4])
        L.append(f"  {pos} از {len(results)} نماد حرکت مید مثبت دارند.")
        L.append(f"  بهترین: {best[0]} — حرکت مید {best[4]:+.4f} در برابر "
                 f"{best[1]:.4f} اسپرد لازم؛ کمبود {best[1]-best[4]:.4f}.")
        if best[4] <= 0:
            L.append("  ⇒ حرکت مید هیچ نمادی مثبت نیست. ورود، اطلاعاتی دربارهٔ")
            L.append("     آینده ندارد. مسئله خروج/هدف/پنجره نیست.")
        elif best[4] < 0.25 * best[1]:
            L.append(f"  ⇒ «مثبت» هست ولی فقط {best[4]/best[1]:.0%} اسپرد. این در حد")
            L.append("     نوسان تصادفی است، نه سیگنال: یک random walk هم می‌تواند")
            L.append("     چنین عددی بدهد. عملاً همان حکم صفر.")
        else:
            L.append(f"  ⇒ حرکت مید {best[4]/best[1]:.0%} اسپرد را پوشش می‌دهد.")
            L.append("     هنوز کامل نه، ولی این اولین جایی است که ارزش")
            L.append("     ادامه دادن دارد — با نیمهٔ دوم و روزهای مستقل.")
        # outliers: does one day carry it?
        L.append("")
        L.append("  آزمون «یک روز همه‌اش را می‌سازد؟» (z حذف-یکی):")
        for sym, med, n, net_mean, gross, z in results:
            big = [(i, round(zz, 1)) for i, zz in enumerate(z) if abs(zz) > 4.0]
            if big and gross > 0:
                L.append(f"    {sym}: {len(big)} معامله با |z|>4 — "
                         f"زنده‌بماندنش به یک روز وابسته است.")
            elif big:
                L.append(f"    {sym}: {len(big)} معامله پرت (روی نتیجه اثر ندارد).")
        L.append("")
    print("\n".join(L))
    return 0


if __name__ == "__main__":                          # pragma: no cover
    raise SystemExit(main())
