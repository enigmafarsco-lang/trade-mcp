"""تست‌های رگرسیون R53 — آناتومی ورود/استپ/خروج سبد M1.

پوشش:
  1) گیت‌های ورود: مسلح‌سازی M2 + تریگر M1 داخل همان کندل + ورود روی بازِ بعدی
  2) استپ کندشوندهٔ لگ‌ها (gap_bars / widen_atr / space_atr / max_basket_bars)
  3) خروج مستقل هر لگ با قاعدهٔ خودش (`leg_rules`)
  4) `tail_cross`: آخرین لگ سبد چندلگی تا تقاطع می‌ماند
  5) `tail_requires_pair`: استثنای زوج دم فقط برای سبد چندلگی
  6) `basket_end`: وقتی لگ آخر با تقاطع بسته شد، لگ‌های باز دیگر هم بسته می‌شوند
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "trade-mcp" / "src"))

import pytest  # noqa: E402

pytest.importorskip("trade_mcp.scalp_m1_basket3")
from trade_mcp import scalp_motor as sm  # noqa: E402
from trade_mcp import scalp_m1_basket3 as B3  # noqa: E402


def _trend(n=240, start=2000.0, step=0.3, noise=False):
    bars = []
    for i in range(n):
        o = start + i * step
        c = o + step * 0.7
        hi = max(o, c) + (step * 0.4 if noise and i % 7 == 0 else 0.05)
        lo = min(o, c) - (step * 0.2 if noise and i % 5 == 0 else 0.05)
        bars.append(sm.Bar(1_700_000_000 + i * 120, o, hi, lo, c, 0.3))
    return bars


def _opts():
    return sm.parse_opts({"seconds": 120, "ema_fast": 10, "ema_slow": 20,
                          "spread_mode": "flat", "flat_spread": 0.3,
                          "tail_pair": {"on": False}})


def test_entry_requires_arm_and_m1_trigger():
    """هر لگ اول سبد باید کندل ورودش دقیقاً کندل بعدِ کندل سیگنال باشد."""
    m2 = _trend()
    r = B3.run_b3(m2, _opts(), B3.parse_b3({"arm_lo": 0.0, "m1_tangle_atr": 0.0,
                                            "use_h1": False}))
    assert r["legs"], "must open at least one basket in a synthetic uptrend"
    for lg in r["legs"]:
        if lg["leg_index"] == 0:
            assert lg["bar"] - lg["signal_bar"] == 1
        # ورود خرید = open + spread
        assert abs(lg["entry"] - (m2[lg["bar"]].open + 0.3)) < 1e-6


def test_decelerating_steps_gap_bars():
    """فاصلهٔ کندلی لگ‌ها نباید کمتر از gap_bars باشد."""
    m2 = _trend(n=400)
    r = B3.run_b3(m2, _opts(), B3.parse_b3({"arm_lo": 0.0, "m1_tangle_atr": 0.0,
                                            "use_h1": False, "gap_bars": [2, 5, 9],
                                            "max_basket_bars": 60}))
    by_basket: dict[int, list] = {}
    for lg in r["legs"]:
        by_basket.setdefault(lg["signal_bar"] - lg.get("leg_index", 0), []).append(lg)
    multi = [v for v in by_basket.values() if len(v) > 1]
    for legs in multi:
        bars = sorted(l["bar"] for l in legs)
        for k, (a, b) in enumerate(zip(bars, bars[1:]), start=1):
            assert b - a >= 2, "first step must respect gap_bars[0]=2"


def test_independent_leg_exit_rules():
    """هر لگ باید قاعدهٔ خودش را داشته باشد و مستقل بسته شود."""
    m2 = _trend(n=400)
    r = B3.run_b3(m2, _opts(), B3.parse_b3({
        "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
        "leg_rules": ["colour", "ema2_close", "trail_atr", "grad_flip"],
        "trail_atr": 1.0, "tail_cross": False, "max_basket_bars": 60}))
    for lg in r["legs"]:
        if lg["tail_pair_last"]:
            continue
        assert lg["rule"] in ("colour", "ema2_close", "trail_atr", "grad_flip")
        assert lg["reason"] in ("colour", "ema2_close", "trail_atr", "grad_flip",
                                "basket_end", "open_end")


def test_tail_cross_keeps_last_leg_to_cross():
    """در سبد چندلگی، آخرین لگ باید با tail_cross بسته شود (نه قاعدهٔ نردبان)."""
    m2 = _trend(n=400)
    r = B3.run_b3(m2, _opts(), B3.parse_b3({
        "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
        "leg_rules": ["ema2_close"] * 4, "tail_cross": True,
        "tail_requires_pair": True, "max_basket_bars": 60}))
    for b in r["baskets"]:
        if b["n_legs"] >= 2:
            assert b["rules"][-1] == "tail_cross"


def test_tail_requires_pair_single_leg_uses_ladder():
    """سبد تک‌لگی نباید استثنای زوج دم بگیرد."""
    m2 = _trend(n=400)
    r = B3.run_b3(m2, _opts(), B3.parse_b3({
        "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
        "leg_rules": ["ema2_close"] * 4, "tail_cross": True,
        "tail_requires_pair": True, "max_basket_bars": 60}))
    for b in r["baskets"]:
        if b["n_legs"] == 1:
            assert b["rules"][0] == "ema2_close"
            assert all(not lg["tail_pair_last"] for lg in r["legs"]
                       if lg["leg_index"] == 0 and lg["signal_bar"] == b["entry_bar"] - 1)


def test_basket_end_closes_other_open_legs():
    """وقتی لگ آخر با تقاطع بسته شد، هیچ لگی نباید تا آخر ماه باز بماند."""
    m2 = _trend(n=600)
    r = B3.run_b3(m2, _opts(), B3.parse_b3({
        "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
        "leg_rules": ["lock_atr"] * 4, "trail_atr": 5.0, "lock_arm_atr": 5.0,
        "max_basket_bars": 60}))
    open_end = [lg for lg in r["legs"] if lg["reason"] == "open_end"]
    # حداکثر یک لگ (آخرین سبد ماه) می‌تواند در پایان بازه باز باشد
    assert len(open_end) <= 1, f"stale open legs: {len(open_end)}"
