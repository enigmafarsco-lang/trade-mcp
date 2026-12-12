#!/usr/bin/env python3
"""ساعت بد = پنجره‌ای که نسبت ضرر/بردش معنادار از کل بدتر است — نه سطل خالص منفی.

قاعده‌ی قدیمی («خالص دلاری سطل منفی باشد و n≥5») دو ایراد داشت (۲۰۲۶-۱۲-۱۲):

  ۱) **وزن دلار** — یک معامله‌ی ۳۰۰ دلاری می‌تواند بیست ضرر کوچک را بپوشاند،
     پس سطل با ۶ برد/۱۰ ضرر «سالم» و سطل با ۰ برد/۶ ضرر «بد» می‌شود فقط
     به‌خاطر اندازه‌ی برنده‌ها. کاربر خواست نسبت **تعداد** ضرر به برد باشد.
  ۲) **بی‌معنی بودن مرزها** — سطلِ «۵ ساعت بعد از باز شدن نیویورک» یک ساعت
     تصادفی است، نه یک رویداد. یک ساعت بد باید به چیزی بچسبد که در بازار
     واقعاً اتفاق می‌افتد: باز شدن نشست، پایان نشست، یا خبر.

این ماژول قاعده را این‌طور می‌سازد:

  پنجره‌های ساختاری (هر کدام با ساعت محلی خودش، تا قابل بازبینی باشد):
      pre-open   -4..0   چهار ساعت قبل از باز شدن نشست
      open-drive  0..2   دو ساعت اول بعد از باز شدن  (نقدینگی/اسپرد اول)
      core        2..5   وسط نشست
      late        5..8   آخر نشست
      post-close  8..24  بعد از تمام شدن نشست
  پنجره‌ی خبر (اختیاری): از یک فایل تقویم که **کاربر** می‌دهد؛ اگر فایل
  نباشد هیچ ادعایی درباره‌ی خبر نمی‌شود (خبر از داده حدس زده نمی‌شود).

  معیار «بد»:     loss/win ≥ min_ratio
                  و  p_value یک‌طرفه < family_alpha / تعداد آزمون‌ها  (بونفرونی — تا
                  از ۳۰ آزمون یکی تصادفی «معنادار» بیرون نیاید)
                  و  n ≥ min_n  (پنجره‌ی کوچک هیچ‌وقت حکم نمی‌دهد)

اگر هیچ پنجره‌ای رد نشود، خروجی خالی است — و همین جواب درست است. فیلتری که
داده پشتش نیست، معامله را الکی حذف می‌کند و ضررش از هیچ‌کاری نکردن بیشتر است.

اجرا روی نتیجه‌ی mother_filters_compare (نیازی به CSV نیست):

    python3 champions-offline/scripts/bad_hours.py \
        --from-report champions-offline/mother_filters_compare_2025ref.json \
        --variant baseline
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

# (نام نشست، منطقه‌ی زمانی، ساعت شروع به وقت محلی)
SESSIONS = (("London", "Europe/London", 8),
            ("NewYork", "America/New_York", 8))

# (نام پنجره، از سطل، تا سطل (انحصاری)، توضیح)
WINDOWS = (("pre-open", -4, 0, "چهار ساعت قبل از باز شدن"),
           ("open-drive", 0, 2, "دو ساعت اول بعد از باز شدن"),
           ("core", 2, 5, "وسط نشست"),
           ("late", 5, 8, "آخر نشست"),
           ("post-close", 8, 24, "بعد از تمام شدن نشست"))

DEFAULT_MIN_N = 30
DEFAULT_MIN_RATIO = 2.0
DEFAULT_FAMILY_ALPHA = 0.05


def binom_cdf(k: int, n: int, p: float) -> float:
    """P(X ≤ k) برای X ~ Binomial(n, p)."""
    if n <= 0:
        return 1.0
    k = max(0, min(k, n))
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0 if k < n else 1.0
    return sum(math.comb(n, i) * p ** i * (1.0 - p) ** (n - i)
               for i in range(k + 1))


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X ≥ k) — دنباله‌ی بالا، برای «ضرر بیشتر از انتظار»."""
    if n <= 0:
        return 1.0
    k = max(0, min(k, n))
    if k == 0:
        return 1.0
    return 1.0 - binom_cdf(k - 1, n, p)


def wilson_low(wins: int, n: int, z: float = 1.96) -> float:
    """کران پایین وینسون برای نرخ برد — برای گزارش، نه برای حکم."""
    if n <= 0:
        return 0.0
    p = wins / n
    d = 1.0 + z * z / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (centre - half) / d)


@dataclass
class WindowStat:
    session: str
    window: str
    from_bucket: int
    to_bucket: int
    local_from: str
    local_to: str
    n: int
    wins: int
    losses: int
    loss_win_ratio: float | None
    win_rate: float
    baseline_win_rate: float
    p_value: float
    alpha: float
    bad: bool
    why: str


def _hhmm(open_hour: int, bucket: int) -> str:
    """ساعت محلی، با علامت +1 اگر از نیمه‌شب گذشته باشد."""
    h = (open_hour + bucket) % 24
    return f"{h:02d}:00" + ("+1" if bucket >= 24 else "")


def smoothed_loss_rate(wins: int, n: int) -> float:
    """نرخ ضرر پایه با هموارسازی لاپلاس (+۱ برد، +۱ ضرر).

    اگر خود پایه هیچ بردی نداشته باشد، نرخ ضرر خام ۱٫۰ می‌شود و هیچ پنجره‌ای
    نمی‌تواند «بدتر از کل» باشد (p=1 برای همه) — آزمون بی‌معنی می‌شود. با
    هموارسازی، پایه‌ی واقعی هم تقریباً تکان نمی‌خورد: ۷۱/۱۸۱ → ۰٫۶۱۱ به‌جای
    ۰٫۶۰۸.
    """
    return (n - wins + 1.0) / (n + 2.0)


def window_stats(bucket_counts: dict, *, baseline_win_rate: float,
                 min_n: int = DEFAULT_MIN_N, min_ratio: float = DEFAULT_MIN_RATIO,
                 family_alpha: float = DEFAULT_FAMILY_ALPHA,
                 sessions=SESSIONS, windows=WINDOWS) -> list[WindowStat]:
    """bucket_counts: {session: {bucket: {"won_n": int, "total_n": int}}}"""
    tests = len(sessions) * len(windows)
    alpha = family_alpha / max(tests, 1)
    base_loss_rate = smoothed_loss_rate(round(baseline_win_rate * n_base), n_base) \
        if (n_base := sum(int(c.get("total_n") or 0)
                          for c in (bucket_counts.get(sessions[0][0]) or {}).values())) \
        else 1.0 - baseline_win_rate
    out: list[WindowStat] = []
    for sname, _tz, open_hour in sessions:
        counts = bucket_counts.get(sname) or {}
        for wname, lo, hi, _desc in windows:
            n = wins = losses = 0
            for b, c in counts.items():
                if lo <= int(b) < hi:
                    n += int(c.get("total_n") or 0)
                    wins += int(c.get("won_n") or 0)
            if n == 0:
                continue
            losses = n - wins
            ratio = (losses / wins) if wins else None
            p = binom_sf(losses, n, base_loss_rate)
            reasons = []
            if n < min_n:
                reasons.append(f"n={n} < {min_n}")
            if ratio is not None and ratio < min_ratio:
                reasons.append(f"loss/win={ratio:.2f} < {min_ratio}")
            if ratio is None and min_ratio > 0:
                pass  # صفر برد: نسبت بی‌نهایت، سقف نسبت رد نمی‌کند
            if p >= alpha:
                reasons.append(f"p={p:.4f} ≥ {alpha:.4f}")
            out.append(WindowStat(
                session=sname, window=wname, from_bucket=lo, to_bucket=hi,
                local_from=_hhmm(open_hour, lo), local_to=_hhmm(open_hour, hi),
                n=n, wins=wins, losses=losses,
                loss_win_ratio=(round(ratio, 2) if ratio is not None else None),
                win_rate=round(wins / n, 4),
                baseline_win_rate=round(baseline_win_rate, 4),
                p_value=round(p, 5), alpha=round(alpha, 5),
                bad=not reasons,
                why=("معنادار" if not reasons else "؛ ".join(reasons))))
    return out


def bad_buckets_from_windows(stats: list[WindowStat]) -> dict[str, list[int]]:
    """پنجره‌های بد را به سطل‌های session-relative تبدیل کن.

    لایو‌تریدر فقط `bad_buckets` (مجموعه‌ی int) را می‌فهمد؛ این تابع همان
    قالب را می‌سازد تا خروجی بدون تغییر کد در layout.json برود.
    """
    out: dict[str, list[int]] = {}
    for s in stats:
        if s.bad:
            out.setdefault(s.session, [])
            out[s.session].extend(range(s.from_bucket, s.to_bucket))
    return {k: sorted(set(v)) for k, v in out.items()}


def derive(bucket_counts: dict, *, wins_total: int, n_total: int,
           **kw) -> dict:
    if n_total <= 0:
        raise SystemExit("no mothers in this report — nothing to measure")
    base = wins_total / n_total
    stats = window_stats(bucket_counts, baseline_win_rate=base, **kw)
    bad = bad_buckets_from_windows(stats)
    return {
        "rule": {
            "loss_win_ratio_min": kw.get("min_ratio", DEFAULT_MIN_RATIO),
            "min_n": kw.get("min_n", DEFAULT_MIN_N),
            "family_alpha": kw.get("family_alpha", DEFAULT_FAMILY_ALPHA),
            "test": "one-sided exact binomial, Bonferroni over all windows",
            "windows": [w[0] for w in kw.get("windows", WINDOWS)],
        },
        "baseline": {"mothers": n_total, "wins": wins_total,
                     "win_rate": round(base, 4)},
        "windows": [asdict(s) for s in stats],
        "bad_buckets": bad,
        "verdict_fa": (f"{len(bad)} پنجره‌ی بد پیدا شد"
                       if bad else "هیچ پنجره‌ای معنی‌دار بد نبود — فیلتر باید خالی باشد"),
    }


def _counts_from_report(variant: dict) -> tuple[dict, int, int]:
    counts: dict[str, dict] = {}
    # هر نشست همان مجموعه‌ی مادرها را در سطل‌های خودش می‌شمارد، پس جمع زدن
    # دو نشست مادرها را دوبار می‌شمارد (۳۶۲ به‌جای ۱۸۱). پایه را از بزرگ‌ترین
    # نشست بردار، نه از جمع.
    per_session: list[tuple[int, int]] = []
    for sname, rows in (variant.get("bucket_stats") or {}).items():
        counts[sname] = {}
        n = w = 0
        for r in rows:
            b = int(r["bucket"])
            counts[sname][b] = {"won_n": int(r.get("won_n") or 0),
                                "total_n": int(r.get("total_n") or 0)}
            n += int(r.get("total_n") or 0)
            w += int(r.get("won_n") or 0)
        per_session.append((n, w))
    if not per_session:
        return counts, 0, 0
    n_total, wins_total = max(per_session, key=lambda t: t[0])
    return counts, n_total, wins_total


def print_report(rep: dict, stream=None) -> None:
    stream = stream or sys.stdout
    b = rep["baseline"]
    p = lambda s: print(s, file=stream)  # noqa: E731
    p(f"قاعده: loss/win ≥ {rep['rule']['loss_win_ratio_min']} ، n ≥ {rep['rule']['min_n']} ، "
      f"p < {rep['rule']['family_alpha']}/{len(rep['windows'])} آزمون (بونفرونی)")
    p(f"پایه: {b['mothers']} مادر، نرخ برد {b['win_rate'] * 100:.1f}% "
      f"→ نرخ ضرر {100 - b['win_rate'] * 100:.1f}%")
    p("")
    p(f"{'نشست':8}{'پنجره':12}{'ساعت محلی':16}{'n':>4}{'W':>4}{'L':>4}"
      f"{'L/W':>7}{'برد%':>7}{'p':>8}  حکم")
    for s in rep["windows"]:
        ratio = "  inf" if s["loss_win_ratio"] is None else f"{s['loss_win_ratio']:.2f}"
        p(f"{s['session']:8}{s['window']:12}"
          f"{s['local_from'] + '-' + s['local_to']:16}"
          f"{s['n']:>4}{s['wins']:>4}{s['losses']:>4}{ratio:>7}"
          f"{s['win_rate'] * 100:>6.1f}%{s['p_value']:>8.4f}  "
          f"{'بد' if s['bad'] else '—'}")
    p("")
    p(f"نتیجه: {rep['verdict_fa']}")
    if rep["bad_buckets"]:
        p(f"bad_buckets: {rep['bad_buckets']}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ساعت بد بر پایه‌ی نسبت ضرر/برد + آزمون معنی‌داری")
    ap.add_argument("--from-report", required=True,
                    help="JSON خروجی mother_filters_compare یا child_ten_filter_stats")
    ap.add_argument("--variant", default="baseline")
    ap.add_argument("--min-n", type=int, default=DEFAULT_MIN_N)
    ap.add_argument("--min-ratio", type=float, default=DEFAULT_MIN_RATIO)
    ap.add_argument("--family-alpha", type=float, default=DEFAULT_FAMILY_ALPHA)
    ap.add_argument("--out", default=None, help="نوشتن JSON (bad_buckets قابل استفاده در layout)")
    a = ap.parse_args(argv)

    src = json.loads(Path(a.from_report).expanduser().read_text(encoding="utf-8"))
    variants = src.get("variants") or {"baseline": src}
    if a.variant not in variants:
        raise SystemExit(f"variant {a.variant!r} not in {a.from_report}: "
                         f"{sorted(variants)}")
    counts, n_total, wins_total = _counts_from_report(variants[a.variant])
    if not n_total:
        raise SystemExit(f"no bucket_stats in {a.from_report} (variant {a.variant})")
    rep = derive(counts, wins_total=wins_total, n_total=n_total,
                 min_n=a.min_n, min_ratio=a.min_ratio,
                 family_alpha=a.family_alpha)
    rep["source"] = str(Path(a.from_report).expanduser())
    rep["variant"] = a.variant
    print_report(rep)
    if a.out:
        Path(a.out).expanduser().write_text(
            json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
