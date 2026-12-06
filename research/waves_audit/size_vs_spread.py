"""آزمون «هرچه موج بزرگ‌تر، لبه بیشتر از اسپرد» روی M1 واقعی طلا.

سؤال: موج بزرگ را می‌خواهی معامله کنی. بزرگ یعنی چند اسپرد؟ و آیا هرچه
بزرگ‌تر، حرکتِ بعدی سهم بیشتری از اسپرد می‌دهد؟

این فایل عمداً «شبیه‌سازی استراتژی» نیست. فقط یک اندازه‌گیری است:
پس از یک موج (حرکت در W دقیقه)، حرکتِ خالص در جهتِ موج در H دقیقهٔ بعد،
منهای اسپرد همان دقیقه (ask/bid واقعی). بدون انتخاب پارامتر، بدون هدف/استاپ.

اجرا:
    python3 research/waves_audit/size_vs_spread.py --csv /tmp/ex25/ex2025.csv

هیچ چیزی اجرا نمی‌کند. ORDERS=0.
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wave_audit import load_exness_csv, spread_series  # noqa: E402

WINDOWS = {"۵ دقیقه": 5, "۱۵ دقیقه": 15, "۳۰ دقیقه": 30, "۶۰ دقیقه": 60, "۲۴۰ دقیقه": 240}


def _forward(bars, i: int, h: int) -> float | None:
    j = i + h
    if j >= len(bars):
        return None
    return bars[j]["c"] - bars[i]["c"]


def measure(bars: list[dict], win: int, horizon: int) -> list[tuple[float, float, float]]:
    """(اندازهٔ موج برحسب اسپرد، حرکت خالص, اسپرد)"""
    sp = spread_series(bars)
    out = []
    for i in range(win, len(bars) - horizon):
        wave = bars[i]["c"] - bars[i - win]["c"]
        s = sp[i]
        if s <= 0:
            continue
        fwd = bars[i + horizon]["c"] - bars[i]["c"]
        # جهت معامله = جهت موج
        signed = fwd if wave > 0 else -fwd
        out.append((abs(wave) / s, signed - s, s))
    return out


def bucket_report(name: str, rows: list[tuple[float, float, float]]) -> list[str]:
    """سبدهای اندازهٔ موج برحسب اسپرد — آستانه‌ها ثابت‌اند، نه بهینه‌شده."""
    edges = [0, 1, 2, 3, 5, 8, 13, 21, 34, 10**9]
    labels = ["<1", "1-2", "2-3", "3-5", "5-8", "8-13", "13-21", "21-34", ">34"]
    L = [f"  {name}", f"  {'اسپرد':>8}{'n':>8}{'خالص/معامله':>14}{'اسپرد':>9}"
                     f"{'خالص/اسپرد':>13}{'t':>8}"]
    for k, lab in enumerate(labels):
        sel = [r for r in rows if edges[k] <= r[0] < edges[k + 1]]
        if len(sel) < 200:
            L.append(f"  {lab:>8}{len(sel):>8}     نمونه کم")
            continue
        net = [r[1] for r in sel]
        spr = [r[2] for r in sel]
        m, ms = statistics.mean(net), statistics.mean(spr)
        sd = statistics.pstdev(net) or 1e-9
        t = m / (sd / len(net) ** 0.5)
        L.append(f"  {lab:>8}{len(sel):>8}{m:>14.4f}{ms:>9.3f}"
                 f"{m / ms if ms else 0:>13.3f}{t:>8.2f}")
    return L


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--csv", required=True)
    p.add_argument("--horizons", default="1,5,15,60")
    a = p.parse_args(argv)

    path = Path(a.csv).expanduser()
    if not path.exists():
        print(f"ERROR: {path} نیست", file=sys.stderr)
        return 2
    bars = load_exness_csv(path)
    if len(bars) < 5000:
        print(f"ERROR: فقط {len(bars)} کندل", file=sys.stderr)
        return 2

    print("=" * 92)
    print("اندازهٔ موج × اسپرد — آیا موج بزرگ‌تر سهم بیشتری از اسپرد می‌دهد؟")
    print("=" * 92)
    print(f"  داده: {path}  |  {len(bars)} کندل M1")
    print("  معامله: در جهت موج، بدون استاپ/هدف، حرکت خالص = حرکت آینده − اسپرد همان دقیقه")
    print("  اگر «موج بزرگ» لبه دارد، ستون «خالص/اسپرد» باید با اندازهٔ موج بالا برود.")
    print()

    for h in [int(x) for x in a.horizons.split(",")]:
        print(f"--- افق {h} دقیقه بعد ---")
        for name, win in WINDOWS.items():
            rows = measure(bars, win, h)
            for line in bucket_report(f"موج {name} (n={len(rows)})", rows):
                print(line)
            print()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
