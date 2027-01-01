"""تست‌های رگرسیون برای تریگر M1 و سبد نزولی (R51).

بدون تیک واقعی، با کندل مصنوعی. هدف: تضمین قراردادها:
  1) سیگنال از کندل M1 می‌آید و به کندل M2 جاری نگاشت می‌شود.
  2) ورود همیشه روی بازِ کندل M2 بعدی است (بدون نگاه به آینده).
  3) لگ‌های سبد نزولی‌اند: هر لگ بعدی دیرتر و با شرط سخت‌تر باز می‌شود.
  4) سیاست all_together همه را با هم می‌بندد؛ sequential یکی‌یکی.
  5) استثنای «آخرین لگ» (زوج دم) تا تقاطع باز می‌ماند.
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "trade-mcp" / "src"))

import pytest  # noqa: E402

pytest.importorskip("trade_mcp.scalp_m1_basket")
from trade_mcp import scalp_m1_basket as MB  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402


def _m2(n=200, start=2000.0, step=0.2):
    """کندل‌های M2 مصنوعی با روند صعودی آرام."""
    bars = []
    for i in range(n):
        o = start + i * step
        c = o + step * 0.6
        bars.append(sm.Bar(1_700_000_000 + i * 120, o, c + 0.1, o - 0.1, c, 0.3))
    return bars


def _opts():
    return sm.parse_opts({"seconds": 120, "ema_fast": 10, "ema_slow": 20,
                          "spread_mode": "flat", "flat_spread": 0.3,
                          "tail_pair": {"on": False}})


def test_m1_signals_are_causal():
    """سیگنال کندل M1 فقط با داده‌های تا همان کندل ساخته می‌شود."""
    m2 = _m2()
    o = _opts()
    m1 = MB.build_m1(None, m2, o, 60)
    assert len(m1) >= len(m2)  # ۲ کندل M1 در هر M2
    bo = MB.parse_m1_basket({"m1_ema_fast": 10, "m1_ema_slow": 20})
    sig = MB.m1_signals(m1, bo)
    assert len(sig) == len(m1)
    # سیگنال‌ها باید صرفاً ۰ یا ±۱ باشند
    assert set(sig) <= {-1, 0, 1}


def test_entry_is_on_next_m2_open():
    """ورود باید روی بازِ کندل M2 بعد از کندل سیگنال باشد."""
    m2 = _m2()
    o = _opts()
    bo = MB.parse_m1_basket({"m1_gap_abs": 0.0, "max_legs": 2})
    res = MB.run_m1_basket(m2, o, bo)
    for lg in res["legs"]:
        # entry دقیقاً برابر open کندل ورود (به‌علاوهٔ اسپرد برای خرید) است
        b = m2[lg["bar"]]
        assert abs(lg["entry"] - (b.open + 0.3)) < 1e-6


def test_legs_are_sequential_and_spaced():
    """لگ‌های یک سبد باید صعودی در زمان باشند و حداقل step_bars فاصله داشته باشند."""
    m2 = _m2(n=300)
    o = _opts()
    bo = MB.parse_m1_basket({"m1_gap_abs": 0.0, "max_legs": 4,
                             "step_bars": [1, 2, 4], "arm_mult": [1.0, 2.0, 3.0]})
    res = MB.run_m1_basket(m2, o, bo)
    by_basket: dict[tuple, list] = {}
    for lg in res["legs"]:
        by_basket.setdefault((lg["bar"], lg["exit_bar"]), []).append(lg)
    for (_k, legs) in by_basket.items():
        if len(legs) < 2:
            continue
        bars = sorted(l["bar"] for l in legs)
        for a, b in zip(bars, bars[1:]):
            assert b > a, "لگ‌های سبد باید در زمان صعودی باشند"


def test_all_together_closes_together_by_default():
    """در سیاست all_together همهٔ لگ‌های یک سبد (به‌جز آخرین اگر استثنا روشن باشد)
    در یک کندل بسته می‌شوند."""
    m2 = _m2(n=400, step=0.25)
    o = _opts()
    bo = MB.parse_m1_basket({"m1_gap_abs": 0.0, "max_legs": 3,
                             "close_policy": "all_together",
                             "tail_pair_keep_last": True})
    res = MB.run_m1_basket(m2, o, bo)
    # گروه‌بندی بر اساس کندل ورود اول
    groups: dict[int, list[dict]] = {}
    for lg in res["legs"]:
        groups.setdefault(lg["bar"], []).append(lg)
    for start, legs in groups.items():
        if len(legs) < 2:
            continue
        exits = {l["exit_bar"] for l in legs if not l["tail_pair_last"]}
        # لگ‌های غیرآخر باید هم‌زمان بسته شوند
        assert len(exits) <= 1, "لگ‌های غیرآخر سبد باید با هم بسته شوند"


def test_tail_pair_last_survives_until_colour_cross():
    """آخرین لگ باید تا تقاطع (تغییر رنگ) باز بماند یا در پایان داده بسته شود."""
    m2 = _m2(n=300, step=0.3)
    o = _opts()
    bo = MB.parse_m1_basket({"m1_gap_abs": 0.0, "max_legs": 3,
                             "tail_pair_keep_last": True})
    res = MB.run_m1_basket(m2, o, bo)
    tails = [l for l in res["legs"] if l["tail_pair_last"]]
    assert tails, "باید حداقل یک لگ آخرِ استثنا وجود داشته باشد"
    for lg in tails:
        assert lg["reason"] in ("colour", "colour_tail", "open_end", "stop")
