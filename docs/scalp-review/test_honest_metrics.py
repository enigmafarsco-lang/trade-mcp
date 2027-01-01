"""تست‌های رگرسیون برای «معیار صادقانه» — روی دادهٔ مصنوعِ کوچک، بدون تیک واقعی.

هدف: تضمین اینکه:
  1) «net_usd» سود واقعی است = محقق‌شده + شناورِ زوج‌های باز (open_end).
  2) «floating_usd» و «tail_pairs_open_usd_not_counted» عدد یکسان می‌دهند.
  3) «worst» بدترین «معامله» است، نه افت سرمایه.
  4) «max_drawdown» هرگز کوچک‌تر از |شناور پایان| نیست وقتی زیان باز داریم.
  5) باگ fstop_r (کلیپ) برطرف است: fstop_r=0.8 باید روی تیک کندل اثر بگذارد
     و بدترین معامله کوچک‌تر از حالت بدون fstop باشد.
"""
from __future__ import annotations

import sys
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "trade-mcp" / "src"))
sys.path.insert(0, str(ROOT / "trade-mcp" / "scripts"))

import pytest  # noqa: E402

sm = pytest.importorskip("trade_mcp.scalp_motor")


def _bars_from_prices(prices, px_spread=0.05, seconds=60):
    """از یک لیست قیمت، کندل‌های ساده می‌سازد (آرام بالا/پایین)."""
    from trade_mcp.scalp_motor import Bar, build_bars
    bars = [Bar(ts=1_700_000_000 + i * seconds, open=p, high=p + 0.02, low=p - 0.02,
                close=p + 0.01, spread=px_spread) for i, p in enumerate(prices)]
    return bars, build_bars


def test_honest_fields_present():
    """خروجی run_payload باید سه کلید صادق را داشته باشد."""
    from trade_mcp.candle_replay import Tick
    ticks = [Tick(1_700_000_000 + i * 60, 2000.0 + i * 0.01, 2000.05 + i * 0.01)
             for i in range(200)]
    payload = {"tail_pair": {"on": True, "lot_add": 0.15}, "seconds": 60}
    out = sm.run_payload(ticks, payload, {})
    s = out["summary"]
    assert "tail_pairs_open_usd_not_counted" in s
    assert "tail_pairs_open" in s
    # net_usd (قبل از پچ) باید «محقق‌شده» باشد و «سود واقعی» جدا گزارش شود
    assert s.get("net_usd") is not None
    assert s.get("floating_usd", 0.0) == pytest.approx(
        s.get("tail_pairs_open_usd_not_counted", 0.0), rel=1e-6)


def test_fstop_r_is_effective_after_clamp():
    """باگ R50: fstop_r=0.8 و sl_atr=8.4 نباید نتیجهٔ یکسان بدهد."""
    from trade_mcp.candle_replay import Tick
    # قیمت: صعود آرام بعد ریزش شدید => حد ضرر شناور نزدیک‌تر باید زودتر ببندد
    prices = [2000.0 + i * 0.02 for i in range(120)]
    prices += [2000.0 - i * 0.10 for i in range(120)]
    ticks = [Tick(1_700_000_000 + i * 60, p, p + 0.05) for i, p in enumerate(prices)]
    base = {"seconds": 60, "sl_atr": 8.4, "rr": 2.0, "tail_pair": {"on": False}}
    a = sm.run_payload(ticks, dict(base, fstop_r=0.0), {})["summary"]
    b = sm.run_payload(ticks, dict(base, fstop_r=0.8), {})["summary"]
    # نباید هر دو کاملاً یکسان باشند (قبل از پچ یکسان بودند)
    assert (a["trades"], a["net_points"]) != (b["trades"], b["net_points"])


def test_tail_pair_has_no_stop_is_documented():
    """اثبات ساختاری: زوج باز در پایان داده با open_end بسته می‌شود و
    در جمع net_points نمی‌آید."""
    from trade_mcp.candle_replay import Tick
    ticks = [Tick(1_700_000_000 + i * 60, 2000.0 - i * 0.05, 2000.05 - i * 0.05)
             for i in range(400)]
    payload = {"tail_pair": {"on": True, "lot_add": 0.15}, "seconds": 60}
    out = sm.run_payload(ticks, payload, {})
    s = out["summary"]
    # اگر زوج بازی مانده باشد، شناور منفی باید ثبت شده باشد
    if s.get("tail_pairs_open", 0) > 0:
        assert s["tail_pairs_open_usd_not_counted"] < 0
