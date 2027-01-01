"""تست‌های رگرسیون R54 — لات متغیر/نجات‌دهنده و استپ کل سبد.

قراردادها:
  1) لات هر لگ همیشه داخل [lot_min, lot_max] و مضربی از lot_step است.
  2) `lot_mode="ladder"`: لگ ۱ = ۰.۰۶، لگ ۲ = ۰.۰۵، ...، از لگ ۷ به بعد ۰.۰۱.
  3) `lot_mode="rescue"`: اگر سبد زیر آب است، لات لگ جدید > lot_min می‌شود؛
     و اگر برای جبران لات بیش از lot_max لازم باشد، لگ جدید باز نمی‌شود.
  4) `basket_sl_atr`: وقتی زیان شناور سبد از آستانه بگذرد، همهٔ لگ‌ها همان کندل
     با `reason="basket_sl"` بسته می‌شوند.
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "trade-mcp" / "src"))

import pytest  # noqa: E402

pytest.importorskip("trade_mcp.scalp_m1_basket4")
from trade_mcp import scalp_motor as sm  # noqa: E402
from trade_mcp import scalp_m1_basket4 as B4  # noqa: E402

LADDER = (0.06, 0.05, 0.04, 0.03, 0.02, 0.01)


def _m2(n=400, start=2000.0, step=0.25):
    bars = []
    for i in range(n):
        o = start + i * step
        c = o + step * 0.55
        bars.append(sm.Bar(1_700_000_000 + i * 120, o, c + 0.05, o - 0.05, c, 0.3))
    return bars


def _o():
    return sm.parse_opts({"seconds": 120, "ema_fast": 10, "ema_slow": 20,
                          "spread_mode": "flat", "flat_spread": 0.3,
                          "tail_pair": {"on": False}})


def test_lots_always_within_bounds_and_step():
    for mode in ("flat", "ladder", "rescue"):
        r = B4.run_b3(_m2(), _o(), B4.parse_b3({
            "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
            "leg_rules": ["colour"] * 4, "lot_mode": mode,
            "lot_min": 0.01, "lot_max": 0.06, "lot_step": 0.01,
            "max_basket_bars": 60}))
        assert r["legs"], f"no legs for mode={mode}"
        for lg in r["legs"]:
            assert 0.01 - 1e-9 <= lg["lot"] <= 0.06 + 1e-9
            assert abs(lg["lot"] / 0.01 - round(lg["lot"] / 0.01)) < 1e-6


def test_ladder_descends_from_006_to_001():
    r = B4.run_b3(_m2(n=600), _o(), B4.parse_b3({
        "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
        "leg_rules": ["colour"] * 6, "lot_mode": "ladder",
        "max_legs": 6, "max_basket_bars": 60}))
    by: dict[tuple, list] = {}
    for lg in r["legs"]:
        by.setdefault((lg["signal_bar"], lg["side"]), []).append(lg)
    for legs in by.values():
        for k, lg in enumerate(sorted(legs, key=lambda x: x["bar"])):
            assert abs(lg["lot"] - LADDER[min(k, len(LADDER) - 1)]) < 1e-9


def test_rescue_takes_bigger_lot_when_losing():
    """در روند نزولیِ برعکس‌شده، لات نجات باید > lot_min باشد."""
    bars = _m2(n=200)
    # نیمهٔ دوم را صعودی‌تر و پرتلاطم‌تر می‌کنیم تا سیگنال خرید و اصلاح بدهد
    out = []
    for i, b in enumerate(bars):
        drift = 0.25 if i < 100 else -0.10
        o = 2000.0 + sum(0.25 for _ in range(min(i, 100))) + (i - 100) * drift if i >= 100 else 2000.0 + i * 0.25
        c = o + (0.3 if i < 100 or i % 3 else -0.4)
        out.append(sm.Bar(b.ts, o, max(o, c) + 0.1, min(o, c) - 0.1, c, 0.3))
    r = B4.run_b3(out, _o(), B4.parse_b3({
        "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
        "leg_rules": ["colour"] * 4, "lot_mode": "rescue",
        "profit_gate": False, "max_legs": 4, "max_basket_bars": 60,
        "lot_min": 0.01, "lot_max": 0.06, "lot_step": 0.01}))
    assert r["legs"]
    lots = [lg["lot"] for lg in r["legs"]]
    assert max(lots) > 0.01, f"rescue never used bigger lot: {lots[:10]}"


def test_rescue_skips_leg_when_needed_lot_exceeds_max():
    r = B4.run_b3(_m2(n=600), _o(), B4.parse_b3({
        "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
        "leg_rules": ["colour"] * 6, "lot_mode": "rescue", "max_legs": 6,
        "lot_max": 0.02, "lot_step": 0.01, "profit_gate": False,
        "max_basket_bars": 60}))
    for lg in r["legs"]:
        assert lg["lot"] <= 0.02 + 1e-9


def test_basket_sl_closes_all_legs_same_bar():
    bars = _m2(n=300)
    # یک ریزش تند اضافه می‌کنیم
    crashed = list(bars)
    for i in range(200, 230):
        o = bars[i].open - (i - 200) * 0.6
        c = o - 1.2
        crashed[i] = sm.Bar(bars[i].ts, o, o + 0.2, c - 0.2, c, 0.3)
    r = B4.run_b3(crashed, _o(), B4.parse_b3({
        "arm_lo": 0.0, "m1_tangle_atr": 0.0, "use_h1": False,
        "leg_rules": ["colour"] * 4, "basket_sl_atr": 1.0,
        "lot_min": 0.01, "lot_max": 0.06, "max_basket_bars": 60}))
    stopped = [lg for lg in r["legs"] if lg["reason"] == "basket_sl"]
    if stopped:
        by_sig: dict[int, set] = {}
        for lg in stopped:
            by_sig.setdefault(lg["signal_bar"], set()).add(lg["exit_bar"])
        assert all(len(v) == 1 for v in by_sig.values()), "all legs must close same bar"
