"""آزمون ورود «لحظهٔ خبر» — اندازه‌گیری اینکه هزینه چقدر از حرکت را می‌خورد.

سؤال تو این بود: «قبل از خبر، وقتی شتاب دارد عوض می‌شود، با حجم بالا وارد شوم.»
این فایل همان لحظه را می‌سنجد، ولی یک چیز را از هم جدا می‌کند که در
`HOKM-SPIKE-FA.md` جدا نشده بود:

    خام  = حرکت واقعی کندل بعد (بدون جهت، بدون اسپرد)
    هزینه = اسپرد همان لحظه
    خالص = حرکت در جهت، منهای اسپرد

اگر «خام ÷ هزینه» بزرگ باشد، لحظه واقعاً حرکت دارد و مشکل فقط جهت است.
اگر کوچک باشد، اصلاً حرکتی برای گرفتن نیست.

منبع داده: Exness XAUUSDm M1. یک محدودیت که باید بدانی: در این فایل
`spread_avg` در بیشتر دقایق برابر `spread_min` است، پس **بزرگ‌شدن اسپرد
در لحظهٔ خبر در این داده دیده نمی‌شود**. اسپرد واقعی خبر از $۱ تا $۵ است
(منبع: goldenviperea.com، ۲۰۲۶). یعنی اعداد «خالص» این فایل
**خوش‌بینانه‌اند**.

اجرا:
    python3 research/waves_audit/news_entry_test.py --dir /tmp/ex25 --years 2025-2026

هیچ چیزی اجرا نمی‌کند. ORDERS=0.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wave_audit import load_exness_csv  # noqa: E402


def columns(path: Path):
    bars = load_exness_csv(path)
    return {
        "o": [b["o"] for b in bars], "h": [b["h"] for b in bars],
        "l": [b["l"] for b in bars], "c": [b["c"] for b in bars],
        "s": [b["sp"] for b in bars],
    }


def events(x: dict, look: int = 120, k: float = 3.0) -> list[int]:
    """اندیس کندل‌هایی که دامنه‌شان > k × میانهٔ دامنهٔ `look` کندل قبل است."""
    rng = [h - l for h, l in zip(x["h"], x["l"])]
    out = []
    for i in range(look, len(rng) - 2):
        med = statistics.median(rng[i - look:i])
        if rng[i] > k * max(med, 0.05):
            out.append(i)
    return out


def measure(x: dict, look: int = 120, k: float = 3.0) -> dict:
    idx = events(x, look, k)
    raw, net, spr, wins = [], [], [], 0
    for i in idx:
        d = x["c"][i] - x["o"][i]
        if d == 0:
            continue
        side = 1 if d > 0 else -1
        entry = x["o"][i + 1]        # ورود در open کندل بعد: قیمت قابل معامله
        exitp = x["c"][i + 1]        # خروج یک دقیقه بعد
        raw.append(abs(exitp - entry))
        spr.append(x["s"][i + 1])
        v = side * (exitp - entry) - x["s"][i + 1]
        net.append(v)
        if v > 0:
            wins += 1
    if len(net) < 30:
        return {"n": len(net)}
    m = statistics.mean(net)
    sd = statistics.pstdev(net) or 1e-9
    return {
        "n": len(net),
        "raw": round(statistics.mean(raw), 3),
        "spread": round(statistics.mean(spr), 3),
        "raw_vs_cost": round(statistics.mean(raw) / statistics.mean(spr), 1),
        "net": round(m, 3),
        "t": round(m / (sd / len(net) ** 0.5), 2),
        "win_pct": round(100 * wins / len(net), 1),
        "gross_signed": round(m + statistics.mean(spr), 3),
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dir", default="/tmp/ex25")
    p.add_argument("--csv", default="")
    p.add_argument("--years", default="2025-2026")
    p.add_argument("--json", default="")
    a = p.parse_args(argv)

    files: list[Path] = []
    if a.csv:
        files = [Path(a.csv).expanduser()]
    else:
        y0, _, y1 = a.years.partition("-")
        root = Path(a.dir).expanduser()
        files = [root / f"ex{y}.csv" for y in range(int(y0), int(y1 or y0) + 1)]
        files = [f for f in files if f.exists()]
    if not files:
        print("ERROR: فایل داده پیدا نشد", file=sys.stderr)
        return 2

    L = ["=" * 98,
         "ورود لحظهٔ انفجار — آیا حرکتی هست که اسپرد را بگیرد؟",
         "=" * 98,
         "",
         "  سیگنال : کندل تمام شد و دامنه‌اش > k × میانهٔ ۱۲۰ کندل قبل",
         "  ورود   : open کندل بعد (قیمت واقعاً قابل معامله، نه close سیگنال)",
         "  خروج   : close همان کندل",
         "  «خام»  : |حرکت| بدون جهت  |  «خالص» : حرکت در جهت منهای اسپرد",
         ""]

    report = {}
    for f in files:
        x = columns(f)
        L.append(f"--- {f.name}")
        L.append(f"   {'k':>4}{'n':>7}{'خام$':>8}{'اسپرد$':>8}{'خام÷هزینه':>12}"
                 f"{'جهت‌دار خام$':>13}{'خالص$':>9}{'t':>8}{'برد':>7}")
        for k in (2.5, 3.5, 5.0, 8.0):
            r = measure(x, 120, k)
            if r.get("n", 0) < 30:
                continue
            L.append(f"   {k:>4.1f}{r['n']:>7}{r['raw']:>8.2f}{r['spread']:>8.3f}"
                     f"{r['raw_vs_cost']:>10.1f}x{r['gross_signed']:>13.3f}"
                     f"{r['net']:>9.3f}{r['t']:>+8.2f}{r['win_pct']:>6.0f}%")
            report[f"{f.stem}_{k}"] = r
        L.append("")

    L += [
        "  خواندن:",
        "  اگر «خام/هزینه» بزرگ است (چند برابر)، لحظه حرکت دارد و مشکل جهت است.",
        "  اگر «خام/هزینه» حدود ۱ است، حرکتی نیست که اسپرد را بگیرد.",
        "  «خالص» منفی با «خام» مثبت = جهت اشتباه یا برگشت سریع.",
        "",
        "  ⚠️ محدودیت داده: در فایل Exness، اسپرد_میانگین تقریباً همیشه برابر",
        "     اسپرد_حداقل است، پس بزرگ‌شدن اسپرد در لحظهٔ خبر اینجا دیده نمی‌شود.",
        "     اسپرد واقعی خبر $۱ تا $۵ است. اعداد «خالص» خوش‌بینانه‌اند.",
    ]
    print("\n".join(L))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
