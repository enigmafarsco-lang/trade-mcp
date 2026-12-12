"""قاعده‌ی ساعت بد باید روی **تعداد** ضرر به برد حکم بدهد، نه روی دلار.

پس‌زمینه (۲۰۲۶-۱۲-۱۲): قاعده‌ی قدیمی سطل را وقتی بد می‌دانست که «خالص دلاری
منفی و n≥5» باشد. نتیجه‌اش این بود که سطلی با ۱۲ برد/۱۷ ضرر (نسبت ۱٫۴۲، یعنی
*بهتر* از میانگین ۱٫۵۵) وتو می‌شد، چون یک برنده‌ی بزرگ خالص را مثبت نکرده بود،
و سطلی با همان ۱٫۶۷ یک‌بار وتو و یک‌بار آزاد می‌شد. این تست‌ها همان دو ایراد را
قفل می‌کنند: حکم باید از نسبت شمارشی + آزمون دوجمله‌ای بیاید و پنجره‌ها باید
همان مرزهای واقعی نشست باشند.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "champions-offline" / "scripts"))

import bad_hours as B  # noqa: E402


def _counts(**buckets):
    """{'London': {6: (wins, total)}} → قالب bucket_counts."""
    out = {}
    for sess, d in buckets.items():
        out[sess] = {int(b): {"won_n": w, "total_n": n} for b, (w, n) in d.items()}
    return out


def test_binom_sf_is_the_upper_tail():
    # ۱۰ پرتاب، احتمال ضرر ۰٫۵: P(X≥8) = (45+10+1)/1024
    assert abs(B.binom_sf(8, 10, 0.5) - 56 / 1024) < 1e-12
    assert B.binom_sf(0, 10, 0.5) == 1.0
    assert B.binom_sf(10, 10, 0.5) == 1 / 1024


def test_a_window_with_many_losses_per_win_is_bad():
    stats = B.window_stats(
        _counts(London={0: (3, 20), 1: (2, 20)}),  # ۵ برد / ۳۵ ضرر
        baseline_win_rate=0.39)
    win = next(s for s in stats if s.window == "open-drive")
    assert win.n == 40 and win.wins == 5 and win.losses == 35
    assert win.loss_win_ratio == 7.0
    assert win.bad and win.why == "معنادار"


def test_a_window_that_lost_money_but_won_on_counts_is_not_bad():
    # دلار منفی (برنده‌های کوچک، بازنده‌های بزرگ) ولی ۳۰ برد / ۱۲ ضرر:
    # قاعده‌ی قدیمی این را وتو می‌کرد؛ قاعده‌ی شمارشی نباید.
    stats = B.window_stats(_counts(London={2: (30, 42)}),
                           baseline_win_rate=0.39)
    win = next(s for s in stats if s.window == "core")
    assert win.loss_win_ratio == 0.4
    assert not win.bad


def test_small_window_never_decides_even_if_it_never_won():
    stats = B.window_stats(_counts(London={5: (0, 6)}), baseline_win_rate=0.39)
    win = next(s for s in stats if s.window == "late")
    assert win.wins == 0 and win.loss_win_ratio is None
    assert not win.bad
    assert f"n=6 < {B.DEFAULT_MIN_N}" in win.why


def test_bonferroni_threshold_shrinks_with_the_number_of_tests():
    stats = B.window_stats(_counts(London={0: (5, 40)}), baseline_win_rate=0.39)
    # ۲ نشست × ۵ پنجره = ۱۰ آزمون
    assert stats[0].alpha == round(0.05 / 10, 5)


def test_windows_are_the_session_boundaries_and_the_local_clock_is_printed():
    spread = {-4: (1, 5), 0: (1, 5), 2: (1, 5), 5: (1, 5), 8: (1, 5)}
    stats = B.window_stats(_counts(London=spread, NewYork=spread),
                           baseline_win_rate=0.39)
    london = [s for s in stats if s.session == "London"]
    assert [(s.window, s.from_bucket, s.local_from, s.local_to) for s in london] == [
        ("pre-open", -4, "04:00", "08:00"),
        ("open-drive", 0, "08:00", "10:00"),
        ("core", 2, "10:00", "13:00"),
        ("late", 5, "13:00", "16:00"),
        ("post-close", 8, "16:00", "08:00+1"),
    ]


def test_bad_window_becomes_the_bucket_list_the_layout_file_takes():
    stats = B.window_stats(_counts(London={0: (3, 20), 1: (2, 20)}),
                           baseline_win_rate=0.39)
    assert B.bad_buckets_from_windows(stats) == {"London": [0, 1]}


def test_baseline_is_not_double_counted_when_both_sessions_are_present():
    variant = {"bucket_stats": {
        "London": [{"bucket": 0, "won_n": 4, "total_n": 10}],
        "NewYork": [{"bucket": 0, "won_n": 4, "total_n": 10}]}}
    _counts_out, n_total, wins_total = B._counts_from_report(variant)
    assert (n_total, wins_total) == (10, 4)  # نه ۲۰/۸


def test_real_gold_report_keeps_the_mother_count_and_finds_no_arbitrary_hour():
    rep_path = ROOT / "champions-offline" / "mother_filters_compare_2025ref.json"
    variant = json.loads(rep_path.read_text(encoding="utf-8"))["variants"]["baseline"]
    counts, n_total, wins_total = B._counts_from_report(variant)
    assert n_total == 181
    rep = B.derive(counts, wins_total=wins_total, n_total=n_total)
    # سطل‌های دلاری فعلی (۹ تا) زیر قاعده‌ی شمارشی و Bonferroni هیچ‌کدام
    # «بد» نیستند: حتی بدترین پنجره (نیویورک ۰۸:۰۰-۱۰:۰۰، p≈0.31) از آستانه
    # ۰٫۰۰۵ خیلی دور است. پس فیلتر باید خالی باشد — نه ۹ سطل دلبخواه.
    assert rep["bad_buckets"] == {}
    assert min(w["p_value"] for w in rep["windows"]) > 0.05


def test_a_zero_win_baseline_is_not_a_degenerate_test():
    """اگر خود پایه هیچ بردی نداشته باشد، حکم «ساعت بد» بی‌معنی است — ولی p نباید ۱ باشد.

    با نرخ خام ۱٫۰ هر پنجره p=1 می‌گرفت، یعنی آزمون عملاً خاموش می‌شد و دلیلش
    هم در گزارش پیدا نبود. با هموارسازی لاپلاس p متناهی می‌شود. در این حالت
    هیچ پنجره‌ای «بد» اعلام نمی‌شود، چون مشکل خودِ نماد است نه یک ساعت — و این
    باید از خروجی خوانده شود، نه حدس زده.
    """
    assert B.smoothed_loss_rate(0, 20) == 21 / 22
    assert B.smoothed_loss_rate(71, 181) == 111 / 183
    stats = B.window_stats(_counts(London={0: (0, 12)}), baseline_win_rate=0.0,
                           min_n=10)
    win = next(s for s in stats if s.window == "open-drive")
    assert win.wins == 0 and win.losses == 12
    assert 0.0 < win.p_value < 1.0
    assert win.bad is False
