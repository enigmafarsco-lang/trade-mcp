#!/usr/bin/env python3
"""wave_edge_probe.py — does an acceleration burst predict ANYTHING?

The audit answers "how much did the style make". This answers the question that
comes BEFORE it: does the burst carry information at all?

It measures three things and nothing else:

  1. SIGNAL   the drift of the *mid* after each burst, in units of that symbol's
              own spread, at several horizons. No fills, no stops, no exits.
              If this is ~0 the entry knows nothing about the future.
  2. TAKER    follow-the-burst net of one spread, and fade-the-burst net of one
              spread, both read straight off (1). A taker pays the spread once.
  3. FADE     if the burst is followed by a REVERSION instead of a
              continuation, we measure that too. The gap between the taker
              number and the fade number decides whether market making is the
              only door left.

The unit is the symbol's median spread, never dollars. A 0.60$ burst is huge on
AUDJPY (spread 0.013) and tiny on BITCOIN (spread 89). Comparing 22 symbols in
dollars is the mistake that made every non-gold symbol look dead.

Read-only. Never writes anywhere. ORDERS=0.
"""

from __future__ import annotations

import argparse
import bisect
import importlib.util
import json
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


# ---------------------------------------------------------------- core


def _files_for(root: Path, sym: str, max_days: int) -> list[Path]:
    fs = sorted(root.glob(f"s1_ticks_{sym}_*.jsonl")) + \
         sorted(root.glob(f"s1_ticks_{sym}_*.jsonl.gz"))
    return fs[-max_days:]


def probe_symbol(aw, files, window: float, burst_x: float, horizons: list[float],
                 max_gap: float = 2.0) -> dict:
    """Per-symbol: signal drift in spread units + passive pullback outcome."""
    drift = {h: [] for h in horizons}
    per_day = {}
    fade = {h: [] for h in horizons}   # signed drift of the OPPOSITE trade
    n_bursts = 0
    spreads_all = []

    for f in files:
        try:
            rows, _ = aw.load_ticks(f)
        except Exception:
            continue
        if len(rows) < 50:
            continue
        times = [r[0] for r in rows]
        mids = [(r[1] + r[2]) / 2.0 for r in rows]
        sprs = [r[2] - r[1] for r in rows]
        med = statistics.median(sprs)
        if med <= 0:
            continue
        spreads_all.extend(sprs)

        cfg = aw.Config(window=window, min_quotes=6,
                        min_burst=burst_x * med, accel_mult=1.25,
                        max_spread=5.0 * med, max_gap=max_gap)
        hits = []
        lo = 0
        for i in range(len(times)):
            while lo + 1 < i and times[i] - times[lo] > window:
                lo += 1
            hit = aw.detect_burst(times, mids, lo, i, cfg, sprs[i])
            if hit is not None:
                hits.append((i, hit[0]))
        n_bursts += len(hits)

        day = f.name.rsplit("_", 1)[-1].split(".")[0]
        for i, side in hits:
            i = i + 1                      # act on the NEXT quote, never the signal one
            if i >= len(times):
                continue
            for h in horizons:
                j = bisect.bisect_left(times, times[i] + h)
                if j >= len(times):
                    continue
                d = (mids[j] - mids[i]) * side / med     # signed, in spreads
                drift[h].append(d)
                fade[h].append(-d)
                key = (day, h)
                per_day.setdefault(key, []).append(d)
    out = {"files": len(files), "bursts": n_bursts,
           "spread_med": statistics.median(spreads_all) if spreads_all else 0.0,
           "drift": {}, "fade": {}, "per_day": {}}
    for h in horizons:
        for name, dct in (("drift", drift), ("fade", fade)):
            v = dct[h]
            if not v:
                continue
            m = sum(v) / len(v)
            sd = statistics.pstdev(v) if len(v) > 1 else 0.0
            se = sd / (len(v) ** 0.5) if v else 0.0
            out[name][h] = {"n": len(v), "mean": m, "t": (m / se) if se else 0.0}
    for (day, h), v in per_day.items():
        out["per_day"][(day, h)] = sum(1 for x in v if x > 0)
    return out


# ---------------------------------------------------------------- report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    p.add_argument("--symbol", default="", help="empty = every symbol found")
    p.add_argument("--windows", nargs="+", type=float, default=[2.5, 30.0])
    p.add_argument("--burst-x", nargs="+", type=float, default=[1.0, 2.0],
                   help="burst size in multiples of that symbol's median spread")
    p.add_argument("--horizons", nargs="+", type=float,
                   default=[1, 2, 5, 10, 30, 60, 120, 300])
    p.add_argument("--max-ticks", type=int, default=400_000,
                   help="even sample per file so 22 symbols finish in minutes")
    p.add_argument("--max-days", type=int, default=6)
    a = p.parse_args(argv)

    try:
        aw = _load("audit_wave_mod", "audit_owner_tick_wave.py")
    except Exception as exc:                       # pragma: no cover
        print(f"ERROR: audit_owner_tick_wave.py not found next to this file ({exc})",
              file=sys.stderr)
        return 2
    root = Path(a.logs_dir).expanduser()
    if not root.is_dir():
        print(f"ERROR: {root} not a directory", file=sys.stderr)
        return 2

    syms = [a.symbol] if a.symbol else aw.symbols_in(str(root))
    if not syms:
        print(f"ERROR: no tick files under {root}", file=sys.stderr)
        return 2
    if a.symbol:
        # a named symbol with no file must fail loudly, never pass as "0 bursts"
        probe = _files_for(root, a.symbol, a.max_days)
        if not probe:
            print(f"ERROR: no s1_ticks_{a.symbol}_*.jsonl under {root}",
                  file=sys.stderr)
            return 2

    lines: list[str] = []
    lines.append("=" * 92)
    lines.append("wave_edge_probe — آيا شتاب اصلاً چيزي را پيش‌بيني مي‌كند؟")
    lines.append(f"ریشه: {root}  |  نمادها: {len(syms)}  |  واحد: اسپرد خودِ نماد")
    lines.append("فقط خواندن. ORDERS=0.")
    lines.append("=" * 92)

    for window in a.windows:
        for bx in a.burst_x:
            lines.append("")
            lines.append(f"### پنجره {window:g}s، آستانهٔ شتاب = {bx:g}× اسپرد")
            hdr = (f"  {'نماد':<18}{'موج':>7}{'اسپرد':>9}"
                   + "".join(f"{('μ'+format(h,'g')):>8}" for h in a.horizons))
            lines.append(hdr)
            lines.append("  " + "-" * (len(hdr) - 2))
            signal_rows = []
            for sym in syms:
                files = _files_for(root, sym, a.max_days)
                if not files:
                    continue
                r = probe_symbol(aw, files, window, bx, a.horizons)
                if not r["drift"]:
                    continue
                cells = ""
                best = None
                for h in a.horizons:
                    d = r["drift"].get(h)
                    if not d:
                        cells += f"{'-':>8}"
                        continue
                    cells += f"{d['mean']:>+8.2f}"
                    if best is None or abs(d["mean"]) > abs(best[1]):
                        best = (h, d["mean"], d["t"], d["n"])
                lines.append(f"  {sym:<18}{r['bursts']:>7}{r['spread_med']:>9.4f}{cells}")
                if best:
                    signal_rows.append((sym, best, r))
            if not signal_rows:
                lines.append("  (هیچ نمادی موج نداد)")
                continue
            lines.append("")
            lines.append("  عدد = میانگین حرکت مید بعد از موج، بر حسب اسپرد (بدون هزینه).")
            lines.append("  اگر ≈۰ باشد، شتاب هیچ اطلاعاتی دربارهٔ آینده ندارد.")
            lines.append("")
            lines.append(f"  {'نماد':<18}{'افق':>6}{'μ(اسپرد)':>10}{'t':>7}"
                         f"{'ن':>8}{'دنبال‌کردن':>11}{'فِید':>9}")
            lines.append("  " + "-" * 74)
            for sym, (h, mu, t, n), r in signal_rows:
                # a taker pays one spread; a passive fade pays ~0
                lines.append(f"  {sym:<18}{h:>6g}{mu:>+10.2f}{t:>7.1f}{n:>8}"
                             f"{mu - 1.0:>+11.2f}{-mu - 1.0:>+9.2f}")
            lines.append("  «دنبال‌کردن» = μ − ۱ اسپرد، «فِید» = −μ − ۱ اسپرد. هر دو منفی")
            lines.append("  یعنی با اردر تهاجمی، هیچ جهتی سود ندارد.")

    # ---- section 2: the fade question, decided by the same numbers
    lines.append("")
    lines.append("=" * 92)
    lines.append("۲) اگر بازار برمی‌گردد، «فِید» با اردر پسیو آیا جواب می‌دهد؟")
    lines.append("=" * 92)
    lines.append("  همان جدول بالا، از سمت مقابل: فِید = −μ − ۱ (اسپرد ورود).")
    lines.append("  فِید تهاجمی همیشه ۲ اسپرد هزینه دارد؛ پس فقط μ منفیِ بزرگ")
    lines.append("  می‌تواند آن را نجات دهد. اگر μ در همهٔ افق‌ها ≈۰ است، هر دو")
    lines.append("  جهت با اردر تهاجمی می‌بازند و تنها راه باقی‌مانده ساختار")
    lines.append("  اردر پسیو است (که این تیپ برایش ناکافی است: bid/ask تصادفی).")

    out = "\n".join(lines)
    print(out)
    return 0


if __name__ == "__main__":                          # pragma: no cover
    raise SystemExit(main())
