"""تست‌های موتور موج انفجاری (v2) — همان کدی که در پچ استودیو استفاده شده."""
from __future__ import annotations

import importlib.util
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PATCHED = ROOT / "research" / "waves_audit" / "patched" / "scripts" / "wave_studio.py"
sys.path.insert(0, str(ROOT / "research" / "waves_audit"))

spec = importlib.util.spec_from_file_location("ws_patched", PATCHED)
WS = importlib.util.module_from_spec(spec)
sys.modules["ws_patched"] = WS          # dataclassها به sys.modules نگاه می‌کنند
spec.loader.exec_module(WS)


def bars_from(prices, start=1_700_000_000.0, step=60.0, wick=0.3):
    out = []
    for k, px in enumerate(prices):
        o = prices[k - 1] if k else px
        out.append({"ts": start + k * step, "o": o, "h": max(o, px) + wick,
                    "l": min(o, px) - wick, "c": px, "v": 0.0})
    return out


def quiet_then_burst(n_quiet=200, burst=40.0, n_after=60, n_burst=10):
    """۲۰۰ کندل آرام (دامنه ~۰.۷)، بعد یک انفجار که هر کندلش ~۴ دلار است."""
    prices = [2000.0 + (0.05 if i % 2 else -0.05) for i in range(n_quiet)]
    cur = prices[-1]
    for i in range(n_burst):
        cur += burst / n_burst
        prices.append(cur)
    for i in range(n_after):
        prices.append(cur + (0.05 if i % 2 else -0.05))
    return bars_from(prices)


# ═══ B-01: پارسر بدون سرآمد ═══

def test_headerless_date_time_not_collapsed(tmp_path):
    """باگ B-01: ستون ساعت باید ترکیب شود، وگرنه همه‌ی کندل‌ها یک ts می‌گیرند."""
    p = tmp_path / "x.csv"
    p.write_text("2025.01.01,18:00,2625.0,2626.0,2624.0,2625.5,0\n"
                 "2025.01.01,18:01,2625.5,2627.0,2625.0,2626.5,0\n"
                 "2025.01.01,18:02,2626.5,2628.0,2626.0,2627.5,0\n", encoding="utf-8")
    bars, note, _ = WS.load_csv(p)
    assert len({b["ts"] for b in bars}) == 3, "سه ردیف باید سه زمان متفاوت بدهند"
    assert bars[1]["ts"] - bars[0]["ts"] == 60


def test_headerless_with_hour_prices_still_parse(tmp_path):
    """اگر قیمت با ۱۸.xx شروع شود، هنوز نباید به‌عنوان ساعت خوانده شود."""
    p = tmp_path / "x.csv"
    p.write_text("2025.01.01,18:00,18.5,19.0,18.0,18.8,0\n"
                 "2025.01.01,18:01,18.8,19.2,18.6,19.0,0\n", encoding="utf-8")
    bars, _, _ = WS.load_csv(p)
    assert len(bars) == 2
    assert bars[0]["o"] == 18.5 and bars[0]["ts"] % 86400 == 64800  # 18:00


def test_dedupe_is_loud_when_it_would_destroy_data(tmp_path):
    """اگر بیش از ۲۰٪ ردیف‌ها روی یک زمان بیفتند، باید هشدار بدهد نه سکوت."""
    lines = ["2025.01.01,00:00,1,2,0.5,1.5,0"] * 10
    p = tmp_path / "x.csv"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    bars, note, _ = WS.load_csv(p)
    assert len(bars) == 1
    assert "⚠" in note


# ═══ کف خودکار ═══

def test_vol_floor_independent_of_signal_count():
    # ۴۰ روز کندل یک‌دقیقه‌ای لازم است تا ATR روزانه‌ی ۱۴ معنی پیدا کند
    n = 40 * 24 * 60
    a = bars_from([2000.0 + (i % 7) * 0.01 for i in range(n)], wick=0.5)
    b = bars_from([2000.0 + (i % 7) * 0.01 for i in range(n)], wick=2.0)
    assert WS.vol_floor(b, 0.10) > WS.vol_floor(a, 0.10) > 0


# ═══ موتور موج انفجاری ═══

def test_detect_bursts_finds_one_wave_with_origin_and_end():
    bars = quiet_then_burst()
    waves = WS.detect_bursts(bars, mult=5.0, look=60, giveback=0.382, max_dur=7200,
                             min_size=1.0)
    assert len(waves) >= 1
    w = waves[0]
    assert w["side"] == 1
    # نقطه‌ی شروع = open کندل انفجار (قبل از حرکت)
    assert w["origin"] < w["peak"]
    assert w["size"] >= 4.0
    assert w["end_ts"] >= w["start_ts"]
    assert w["reason"] in ("giveback", "invalidate", "timeout", "gap", "eof")


def test_detect_bursts_is_causal():
    """موج‌های پیدا‌شده با داده‌ی آینده نباید عوض شوند (بدون نگاه به آینده)."""
    bars = quiet_then_burst()
    full = WS.detect_bursts(bars, 5.0, 60, 0.382, 7200, min_size=1.0)
    cut = WS.detect_bursts(bars[:215], 5.0, 60, 0.382, 7200, min_size=1.0)
    # موجی که در داده‌ی بریده کامل نشده ممکن است حذف شود، ولی موج‌های قبلی باید یکی باشند
    for w_full in full:
        if w_full["start_i"] < 205:
            assert any(w["start_i"] == w_full["start_i"] for w in cut)


def test_burst_trades_stop_is_at_wave_origin():
    """استاپ باید روی نقطه‌ی شروع موج باشد، نه دامنه‌ی کندل شلیک."""
    bars = quiet_then_burst()
    waves = WS.detect_bursts(bars, 5.0, 60, 0.382, 7200, min_size=1.0)
    tr = WS.burst_trades(bars, waves, risk=50.0, usd_unit=100.0, spread=0.0,
                         commission_price=0.0, stop_buf=0.25)
    assert tr
    t = tr[0]
    w = waves[0]
    expected = abs(t["entry"] - (w["origin"] - 0.25 * w["size"]))
    assert t["stop_dist"] == pytest.approx(expected, abs=0.01)


def test_burst_trades_respects_side_filter():
    bars = quiet_then_burst()
    waves = WS.detect_bursts(bars, 5.0, 60, 0.382, 7200, min_size=1.0)
    sells = WS.burst_trades(bars, waves, 50.0, 100.0, side_allow=(-1,))
    assert all(t["side"] == "sell" for t in sells)


def test_burst_trades_pays_spread_and_commission():
    bars = quiet_then_burst()
    waves = WS.detect_bursts(bars, 5.0, 60, 0.382, 7200, min_size=1.0)
    free = WS.burst_trades(bars, waves, 50.0, 100.0, spread=0.0, commission_price=0.0)
    paid = WS.burst_trades(bars, waves, 50.0, 100.0, spread=0.30, commission_price=0.07)
    if free and paid:
        assert paid[0]["pnl"] < free[0]["pnl"]


# ═══ آمار زمان ═══

def test_time_stats_shape_and_totals():
    bars = quiet_then_burst()
    waves = WS.detect_bursts(bars, 5.0, 60, 0.382, 7200, min_size=1.0)
    st = WS.burst_time_stats(bars, waves)
    assert st["total"] == len(waves)
    for key in ("by_hour", "by_session", "by_weekday", "by_session_side"):
        assert key in st
        assert sum(v["n"] for v in st[key].values()) == len(waves)
    for v in st["by_session"].values():
        assert 0 <= v["up_share"] <= 100
        assert v["med_size"] > 0


def test_time_stats_buckets_by_utc_hour():
    # دو موج در دو ساعت مختلف
    bars = quiet_then_burst()
    waves = WS.detect_bursts(bars, 5.0, 60, 0.382, 7200, min_size=1.0)
    if not waves:
        pytest.skip("no wave")
    h = datetime.fromtimestamp(waves[0]["start_ts"], tz=timezone.utc).hour
    st = WS.burst_time_stats(bars, waves)
    assert st["by_hour"][f"{h:02d}"]["n"] >= 1
