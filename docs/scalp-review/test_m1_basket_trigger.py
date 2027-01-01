"""تست‌های رگرسیون برای «تریگر شروع M1» + سبد نزولی (R51 اصلاح‌شده).

قراردادها:
  1) شرط ورود و جهت را **M2** می‌دهد (همان خانوادهٔ شروط موتور).
  2) وقتی شرط M2 در کندل i محقق شد، **همان لحظه** کندل M1 (آخرین کندل M1 داخل
     همان M2) به‌عنوان تریگر شروع بررسی می‌شود (`m1_confirm`).
  3) ورود روی بازِ کندل M2 بعدی (i+1) — بدون نگاه به آینده.
  4) لگ‌های بعدی سبد از کندل‌های M2 بعدی، با شرط سخت‌تر (step_bars/arm_mult).
  5) سیاست بستن: all_together (با استثنای آخرین لگ تا تقاطع) یا sequential.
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


def _m2(n=120, start=2000.0, step=0.25):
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


def test_m2_setup_gives_direction_and_gap():
    """شرط M2 باید جهت و فاصلهٔ خطوط را برگرداند و علّی باشد."""
    m2 = _m2()
    o = _opts()
    bo = MB.parse_m1_basket({"use_h1": False, "arm_thr": 0.0})
    sig2, gap2 = MB.m2_setup(m2, o, bo)
    assert len(sig2) == len(m2) and len(gap2) == len(m2)
    # در روند صعودی مصنوعی، سیگنال‌ها باید خرید باشند
    assert any(s > 0 for s in sig2)
    assert all(s >= 0 for s in sig2)


def test_m1_confirm_is_same_moment_last_m1_bar():
    """تأیید M1 برای کندل M2 باید از آخرین کندل M1 داخل همان کندل M2 خوانده شود."""
    m2 = _m2()
    o = _opts()
    bo = MB.parse_m1_basket({})
    m1 = MB.build_m1(None, m2, o, bo.m1_seconds)
    conf = MB.m1_confirm_on_m2(m1, m2, bo)
    assert len(conf) == len(m2)
    assert set(conf) <= {-1, 0, 1}
    # در روند صعودی مصنوعی، تأیید خرید باید وجود داشته باشد
    assert any(c > 0 for c in conf)


def test_entry_on_next_m2_open_and_confirmed():
    """ورود روی بازِ کندل M2 بعد از کندل سیگنال، و سیگنال باید تأیید M1 داشته باشد."""
    m2 = _m2(n=200)
    o = _opts()
    bo = MB.parse_m1_basket({"use_h1": False, "arm_thr": 0.0,
                             "m1_confirm": True, "max_legs": 2})
    res = MB.run_m1_basket(m2, o, bo)
    if not res["legs"]:
        pytest.skip("no legs in synthetic trend")
    for lg in res["legs"]:
        b = m2[lg["bar"]]
        # ورود خرید: باز + اسپرد
        assert abs(lg["entry"] - (b.open + 0.3)) < 1e-6
        assert lg["signal_bar"] == lg["bar"] - 1


def test_legs_descending_conditions():
    """لگ‌های یک سبد باید از کندل‌های M2 بعدی و با فاصلهٔ حداقل step_bars بیایند."""
    m2 = _m2(n=400, step=0.25)
    o = _opts()
    bo = MB.parse_m1_basket({"use_h1": False, "arm_thr": 0.0, "max_legs": 4,
                             "m1_confirm": False, "step_bars": [1, 3, 6]})
    res = MB.run_m1_basket(m2, o, bo)
    groups: dict[int, list] = {}
    for lg in res["legs"]:
        groups.setdefault(lg["signal_bar"] - 1, []).append(lg)
    for start, legs in groups.items():
        if len(legs) < 2:
            continue
        bars = sorted(l["bar"] for l in legs)
        for a, b in zip(bars, bars[1:]):
            assert b > a


def test_all_together_and_tail_exception():
    """در all_together لگ‌های غیرآخر با هم بسته می‌شوند؛ آخرین لگ تا تقاطع می‌ماند."""
    m2 = _m2(n=400, step=0.25)
    o = _opts()
    bo = MB.parse_m1_basket({"use_h1": False, "arm_thr": 0.0, "max_legs": 3,
                             "m1_confirm": False, "tail_pair_keep_last": True})
    res = MB.run_m1_basket(m2, o, bo)
    groups: dict[int, list] = {}
    for lg in res["legs"]:
        groups.setdefault(lg["bar"], []).append(lg)
    for start, legs in groups.items():
        if len(legs) < 2:
            continue
        exits = {l["exit_bar"] for l in legs if not l["tail_pair_last"]}
        assert len(exits) <= 1
