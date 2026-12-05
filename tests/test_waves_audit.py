"""تست‌های هارنس ممیزی موج — مقادیر باید پایدار بمانند تا اعداد گزارش بازتولیدشدنی باشند."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research" / "waves_audit"))

import wave_audit as W  # noqa: E402


def _bars(n=600, start_ts=1_750_000_000.0, px=2000.0, step=60.0, wick=0.4):
    """کندل ساختگی با حرکت تصادفی ملایم و یک شوک در وسط."""
    import random
    rnd = random.Random(7)
    out = []
    for i in range(n):
        drift = rnd.gauss(0, 0.25)
        if i == n // 2:
            drift = 6.0
        o = px
        px += drift
        out.append({"ts": start_ts + i * step, "o": o, "h": max(o, px) + wick,
                    "l": min(o, px) - wick, "c": px, "v": 0.0})
    return out


# ── بارگذاری ──

def test_loader_reads_headerless_mt5_date_time(tmp_path):
    """قالب واقعی MT5 بدون سرآمد: date,time,o,h,l,c,spread — ساعت باید حفظ شود."""
    p = tmp_path / "x.csv"
    p.write_text("2025.01.01,18:00,1.0,2.0,0.5,1.5,0\n"
                 "2025.01.01,18:01,1.5,2.5,1.0,2.0,0\n", encoding="utf-8")
    bars = W.load_mt5_csv(p)
    assert len(bars) == 2
    # ۱۸:۰۰ و ۱۸:۰۱ باید دو زمان متفاوت بدهند، نه نیمه‌شبِ تکراری
    assert bars[1]["ts"] - bars[0]["ts"] == 60
    assert bars[0]["o"] == 1.0 and bars[0]["c"] == 1.5


def test_loader_dedupes_repeated_timestamps(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("2025.01.01,18:00,1.0,2.0,0.5,1.5,0\n"
                 "2025.01.01,18:00,1.0,2.0,0.5,1.5,0\n"
                 "2025.01.01,18:01,1.5,2.5,1.0,2.0,0\n", encoding="utf-8")
    assert len(W.load_mt5_csv(p)) == 2


def test_loader_accepts_header(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("date,time,open,high,low,close,volume\n"
                 "2025.01.01,18:00,1.0,2.0,0.5,1.5,0\n", encoding="utf-8")
    bars = W.load_mt5_csv(p)
    assert len(bars) == 1 and bars[0]["h"] == 2.0


# ── کف و ATR ──

def test_vol_floor_scales_with_volatility():
    # ۳۰ روز کندل یک‌دقیقه‌ای لازم است تا ATR روزانه‌ی ۱۴ معنی پیدا کند
    quiet = _bars(n=30 * 24 * 60, wick=0.2)
    wild = _bars(n=30 * 24 * 60, wick=4.0)
    assert W.vol_floor(wild, 0.10) > W.vol_floor(quiet, 0.10) > 0


def test_vol_floor_is_k_times_daily_atr():
    bars = _bars(n=40 * 24 * 60, wick=1.0)
    floor = W.vol_floor(bars, 0.10)
    d1 = W.aggregate_tf(bars, 86400)
    atr = [x for x in W.atr_series(d1, 14)[14:] if x > 0]
    med = sorted(atr)[len(atr) // 2]
    assert floor == pytest.approx(0.10 * med, rel=0.01)


def test_typical_move_ignores_calendar_gaps():
    """گپ آخر هفته نباید افق اندازه‌گیری را از ۶۰ ثانیه به چند روز بکشد."""
    bars = _bars(n=400)
    # گپ ۴۸ ساعته در وسط
    for b in bars[200:]:
        b["ts"] += 48 * 3600
    assert W.typical_move_fixed(bars, 60.0) < 5.0


# ── شبیه‌ساز ──

def test_simulator_never_fills_stop_better_than_open():
    """اگر کندل زیر استاپ باز شود، پر شدن باید روی open باشد — نه روی استاپ."""
    bars = _bars(n=300)
    # قیمت را زیر ۲۰۰۰ نگه دار تا استاپِ زیر دست نرسد
    for b in bars[100:]:
        b["o"] = 1999.0
        b["h"] = 1999.5
        b["l"] = 1998.5
        b["c"] = 1999.0
    # کندل شلیک: دامنه‌ی ۲ دلاری → stop_d = 1.0 → استاپ روی ۱۹۹۸
    bars[100].update({"o": 1999.5, "h": 2000.5, "l": 1998.5, "c": 2000.0})
    # کندل ۱۰۱ باز می‌شود ۱۹۹۹ (ورود)، بعد کندل ۱۱۰ با گپ به ۱۹۹۰ باز می‌شود
    bars[110].update({"o": 1990.0, "h": 1990.5, "l": 1985.0, "c": 1986.0})
    spots = [{"i": 100, "ts": bars[100]["ts"], "side": 1, "range": 2.0,
              "rng_x": 3.0, "chg_x": 3.0}]
    v = W.Variant(name="t", stop_mult=0.5, intrabar_stops=True, pay_costs=False,
                  calendar_gap=1e9, max_hold=1e9)
    res = W.simulate(bars, spots, v, costs=W.Costs(spread=0.0, commission_per_lot=0.0))
    t = res["trades"][0]
    # open گپ (۱۹۹۰) نه سطح استاپ (۱۹۹۸)
    assert t["exit"] <= 1990.0 + 1e-9
    assert t["reason"] == "stop"


def test_simulator_charges_commission_and_spread():
    bars = _bars(n=2000, wick=1.0)
    spots = W.detect_ignition(bars, 3.0, 0.5)
    if not spots:
        pytest.skip("no ignition in synthetic series")
    free = W.simulate(bars, spots, W.VARIANTS["base"], costs=W.Costs(spread=0.0,
                                                                    commission_per_lot=0.0))
    paid = W.simulate(bars, spots, W.VARIANTS["base"])
    assert paid["stats"]["net_R"] < free["stats"]["net_R"]


def test_max_consecutive_losses():
    trades = [{"R": 1.0}, {"R": -1}, {"R": -1}, {"R": -1}, {"R": 2}]
    assert W.max_consecutive_losses(trades) == 3


def test_sweep_variants_exist_and_are_constructible():
    for name, v in W.VARIANTS.items():
        assert isinstance(v, W.Variant), name
        assert v.name == name or name == "no_costs_no_intrabar_no_gap"
