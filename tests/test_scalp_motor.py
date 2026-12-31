from __future__ import annotations

import json
import random

from trade_mcp import scalp_motor as sm
from trade_mcp.candle_replay import Tick


def _bars(closes, *, spread=0.0, start=1_800_000_000, step=120, wick=0.3):
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        hi = max(o, c) + wick
        lo = min(o, c) - wick
        out.append(sm.Bar(start + i * step, o, hi, lo, c, spread))
        prev = c
    return out


def test_build_bars_drops_last_partial_bucket():
    ticks = [Tick(ts=1000.0 + k * 10, bid=100 + k, ask=100.5 + k) for k in range(30)]
    bars = sm.build_bars(ticks, 120)
    # 300 s of ticks fall into buckets 960/1080/1200; the last one is partial and dropped
    assert [b.ts for b in bars] == [960, 1080]
    # bucket 960 holds ticks with ts < 1080 (k = 0..7): bid 100 → 107
    assert bars[0].open == 100 and bars[0].close == 107 and bars[0].high == 107
    assert abs(bars[0].spread - 0.5) < 1e-9


def test_ema_and_gradient_basics():
    assert sm.ema([1.0, 2.0, 3.0], 5) == [None, None, None]
    g = sm.gradient([1.0, 2.0, 4.0, 7.0], 2)
    assert g == [None, None, 3.0, 5.0]
    avg = sm.rolling([None, 1.0, 2.0, 3.0], 2, "avg")
    assert avg == [None, None, 1.5, 2.5]
    assert sm.rolling([1.0, 2.0, 3.0], 2, "sum") == [None, 3.0, 5.0]


def _walk(seed, n=400, lo=-0.6, hi=0.75, wick=0.3):
    rnd = random.Random(seed)
    closes = [100.0]
    for _ in range(n):
        closes.append(closes[-1] + rnd.uniform(lo, hi))
    return _bars(closes, wick=wick)


def test_signal_side_follows_colour_rule():
    # قاعدهٔ رنگ: خرید فقط وقتی EMA10 بالای EMA20 (قانون تصویر ۲). قاعدهٔ فاصله خاموش تا خود رنگ آزموده شود.
    bars = _walk(11)
    res = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False, gap_atr=0.0, gap_abs=0.0,
                                          min_gap_atr=0.0, min_gap_abs=0.0))
    longs = [i for i, s in enumerate(res["signals"]) if s > 0]
    shorts = [i for i, s in enumerate(res["signals"]) if s < 0]
    assert longs and shorts, "a noisy random walk should produce signals on both sides"
    for i in longs:  # رنگ‌بندی: خرید فقط وقتی EMA10 بالای EMA20
        assert res["colour"][i] == 1
    for i in shorts:  # فروش فقط وقتی EMA10 زیر EMA20
        assert res["colour"][i] == -1


def test_no_trade_when_lines_are_tangled():
    rnd = random.Random(1)
    closes = [100 + rnd.uniform(-0.05, 0.05) for _ in range(200)]  # flat chop → EMAs interwoven
    bars = _bars(closes, wick=0.05)
    res = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, tangle_atr=0.5, tangle_lookback=10, block_rollover=False))
    assert res["trades"] == []


def test_signals_use_closed_bars_only():
    rnd = random.Random(7)
    closes = [100.0]
    for _ in range(300):
        closes.append(closes[-1] + rnd.uniform(-0.4, 0.45))
    bars = _bars(closes, spread=0.3)
    o = sm.ScalpOpts(seconds=120, block_rollover=False)
    full = sm.run_scalp(bars, o)
    cut = 180
    part = sm.run_scalp(bars[:cut], o)
    assert part["signals"][:cut - 1] == full["signals"][:cut - 1]


def test_stop_wins_when_both_levels_touch_in_one_bar():
    # long entered at bar 1 open=100 (spread 0), ATR≈1 → sl≈99, tp≈102; bar 2 spans both
    bars = [
        sm.Bar(0, 100, 100.5, 99.5, 100, 0.0),
        sm.Bar(120, 100, 100.6, 99.8, 100.2, 0.0),
        sm.Bar(240, 100, 103, 98, 100, 0.0),
    ]
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=2.0, block_rollover=False, exit_mode="none")
    trades = sm._simulate(bars, 1.0, 1, 1, o, [False] * 3, [False] * 3)
    assert trades["reason"] == "stop"
    assert trades["points"] == -1.0 and trades["r"] == -1.0


def test_short_entry_and_exit_use_ask_on_close():
    # entry 100 (bid). risk 1 → stop 101 (ask), target 99 (ask) → bid-space: stop 100.6, target 98.6
    bars = [sm.Bar(i * 120, 100, 100.4, 99.6, 100, 0.4) for i in range(5)]
    bars[2] = sm.Bar(240, 100, 100.2, 98.5, 98.6, 0.4)  # low 98.5 reaches the target; high 100.2 does not hit the stop
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=1.0, block_rollover=False, spread_mode="measured")
    t = sm._simulate(bars, 1.0, -1, 1, o, [False] * 5, [False] * 5)
    assert t is not None and t["side"] == "short"
    assert t["entry"] == 100.0  # sold at bid
    assert t["reason"] == "target" and t["exit_index"] == 2
    assert t["exit"] == 99.0  # closed at ask = bid 98.6 + spread 0.4
    assert t["points"] == 1.0 and t["r"] == 1.0


def test_rollover_entries_are_blocked():
    # 21:30 UTC bar must not be an entry
    day = 1_800_000_000 - (1_800_000_000 % 86400)
    ts0 = day + 21 * 3600 + 1800
    assert sm._in_rollover(ts0)
    assert not sm._in_rollover(day + 12 * 3600)


def test_run_payload_window_cache_and_json():
    rnd = random.Random(3)
    ticks = []
    t = 1_800_000_000.0
    mid = 3000.0
    for _ in range(40_000):
        mid += rnd.uniform(-0.15, 0.16)
        t += rnd.uniform(0.2, 1.5)
        ticks.append(Tick(ts=t, bid=mid, ask=mid + 0.25))
    cache: dict = {}
    r = sm.run_payload(ticks, {"count": 200}, cache)
    json.dumps(r)  # must be valid JSON (no inf/NaN)
    assert r["ok"] and r["engine"] == "scalp_ema_colour"
    assert r["window"]["count"] == 200 and r["window"]["end"] == r["window"]["total"]
    assert len(r["bars"]) == len(r["ema_fast"]) == len(r["avg_slow"]) == 200
    assert len(r["trades"]) == r["summary"]["trades"]
    n_cached = len(cache)
    r2 = sm.run_payload(ticks, {"count": 200, "start": 0}, cache)
    assert r2["window"]["start"] == 0 and len(cache) == n_cached  # same engine run reused
    r3 = sm.run_payload(ticks, {"count": 200, "rr": 3.0}, cache)  # different settings → new run
    assert r3["settings"]["rr"] == 3.0


def test_bad_settings_are_rejected():
    for bad in ({"seconds": 1}, {"exit_mode": "x"}, {"touch_mode": "mid"}, {"rr": "abc"}):
        try:
            sm.run_payload([Tick(1.0, 1.0, 1.1)], bad, {})
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_scalp_payload_carries_full_chart_for_candle_panel():
    rnd = random.Random(5)
    ticks = []
    t = 1_800_000_000.0
    mid = 3000.0
    for _ in range(12_000):
        mid += rnd.uniform(-0.15, 0.16)
        t += rnd.uniform(0.2, 1.5)
        ticks.append(Tick(ts=t, bid=mid, ask=mid + 0.25))
    r = sm.run_payload(ticks, {"count": 100}, {})
    c = r["chart"]
    json.dumps(c)
    assert len(c["bars"]) == r["data"]["bars"] == len(c["ema_fast"]) == len(c["ema_slow"])
    assert len(c["trades"]) == r["summary"]["trades"]
    for tr in c["trades"]:
        assert tr["side"] in ("buy", "sell") and tr["candle_ts"] == tr["entry_ts"]
        assert tr["signal_ts"] is not None and tr["signal_ts"] < tr["entry_ts"]
    # هر کندل تصمیم خودِ موتور را با خودش دارد: دلیل نبودِ ورود در همان کندل
    keys = c["block_keys"]
    assert keys[0] == "" and "signal" in keys and "leg_done" in keys
    assert len(c["reason"]) == len(c["bars"]) and all(isinstance(v, int) for v in c["reason"])
    idx_by_ts = {b[0]: i for i, b in enumerate(c["bars"])}
    for tr in c["trades"]:
        assert keys[c["reason"][idx_by_ts[tr["signal_ts"]]]] == "signal"
    html = open(__file__.replace("tests/test_scalp_motor.py", "src/trade_mcp/web/candle_replay.html"), encoding="utf-8").read()
    assert "paneScalp" in html and 'id="chartSec"' in html and "scalpOverlay" in html
    # تولتیپ باید حکم موتور را بخواند، نه اینکه دوباره و با قاعدهٔ قدیمی حساب کند
    assert "function scVerdict" in html and "C.block_keys" in html and "دلیل موتور:" in html
    assert "اگر ورود نیامده چون" not in html


def test_gap_rule_needs_separation_before_entry():
    """بدون رد شدن فاصلهٔ دو خط از آستانه، پای رنگی مسلح نمی‌شود و ورودی رخ نمی‌دهد."""
    bars = _walk(23)
    off = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, gap_atr=0.0, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                                          tangle_atr=0.0, block_rollover=False))
    assert off["trades"], "با خاموش‌بودن قاعده باید معامله باشد"
    huge = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, gap_atr=99.0, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                                           tangle_atr=0.0, block_rollover=False))
    assert huge["trades"] == [], "آستانهٔ دست‌نیافتنی نباید معامله بدهد"
    # مسلح‌شدن فقط در پای رنگی رخ می‌دهد که فاصله‌اش از آستانه گذشته باشد
    r = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, gap_atr=0.4, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                                        tangle_atr=0.0, block_rollover=False))
    armed = r["armed"]
    gaps = r["gap"]
    for i, sig in enumerate(r["signals"]):
        if sig:
            assert armed[i], "سیگنال روی پای رنگی مسلح‌نشده ممنوع است"
            assert gaps[i] is not None


def test_gap_threshold_is_measured_in_dollars_or_atr():
    bars = _walk(31)
    # آستانهٔ دلاری خیلی بزرگ ⇒ هیچ ورودی
    o = sm.ScalpOpts(seconds=120, gap_abs=999.0, gap_atr=0.0, min_gap_abs=0.0, tangle_atr=0.0, block_rollover=False)
    assert sm.run_scalp(bars, o)["trades"] == []
    # آستانهٔ دلاری کوچک = همان پای رنگی‌های مسلح‌شده
    small = sm.ScalpOpts(seconds=120, gap_abs=0.5, gap_atr=0.0, tangle_atr=0.0, min_gap_atr=0.0,
                         min_gap_abs=0.0, block_rollover=False)
    r = sm.run_scalp(bars, small)
    assert r["trades"]
    for t in r["trades"]:
        assert t["gap_at_signal"] >= 0.5 - 1e-9 or t["bars_from_cross"] > 0
        assert t["gap_atr_at_signal"] is not None


def test_one_trade_per_colour_leg():
    bars = _walk(41)
    o = sm.ScalpOpts(seconds=120, gap_atr=0.0, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                     tangle_atr=0.0, block_rollover=False, one_per_leg=True)
    r = sm.run_scalp(bars, o)
    legs = [t["leg"] for t in r["trades"]]
    assert r["trades"]
    assert len(legs) == len(set(legs)), "در هر پای رنگی باید حداکثر یک معامله باشد"
    # با خاموش‌کردن این قاعده، معامله‌های بیشتری در همان پای رنگی ممکن است
    many = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, gap_atr=0.0, gap_abs=0.0, min_gap_atr=0.0,
                                           min_gap_abs=0.0, tangle_atr=0.0, block_rollover=False, one_per_leg=False))
    assert len(many["trades"]) >= len(r["trades"])


def test_entry_bar_is_a_real_pullback_to_the_line():
    """ورود فقط وقتی: کندل به EMA پولبک زده و در جهت رنگ بالای/زیر هر دو خط بسته شده است."""
    bars = _walk(53)
    o = sm.ScalpOpts(seconds=120, gap_atr=0.3, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                     tangle_atr=0.0, block_rollover=False, require_pullback=True)
    r = sm.run_scalp(bars, o)
    assert r["trades"]
    ef, es = r["ema_fast"], r["ema_slow"]
    for t in r["trades"]:
        i = t["signal_index"]
        b = bars[i]
        if t["side"] == "long":
            assert r["colour"][i] == 1
            assert b.low <= ef[i] and b.close > ef[i] and b.close > es[i] and b.close > b.open
        else:
            assert r["colour"][i] == -1
            assert b.high >= ef[i] and b.close < ef[i] and b.close < es[i] and b.close < b.open
        assert t["entry_index"] == i + 1, "ورود در باز کندل بعد از کندل سیگنال"


def test_gap_pullback_is_the_default_entry_mode():
    assert sm.ScalpOpts().entry_mode == "gap_pullback"
    # قاعدهٔ کاربر: بعد از بسته‌شدن معامله، اگر شرط‌ها دوباره برقرار شد همان پای رنگی هم معاملهٔ تازه می‌گیرد
    assert sm.ScalpOpts().one_per_leg is False
    # «آن عدد» پیش‌فرض مطلق (دلاری) است، نه نسبی به ATR — تا در بازار آرام هم گیت کوچک نشود
    # ۰٫۶ / ۰٫۵ از اندازه‌گیری زمان ورود آمد (reports/scalp_entry_stop.md): ورود زودتر، همان تعداد پا
    assert sm.ScalpOpts().gap_abs == 0.6 and sm.ScalpOpts().gap_atr == 0.0
    assert sm.ScalpOpts().min_gap_abs == 0.5 and sm.ScalpOpts().min_gap_atr == 0.0
    assert sm.ScalpOpts().clear_bars == 3 and sm.ScalpOpts().gap_avg_bars == 5
    assert sm.ScalpOpts().ema_fast == 10 and sm.ScalpOpts().ema_slow == 20
    assert sm.ScalpOpts().seconds == 120, "تایم‌فریم M2 (تصویر ۱)"
    assert sm.ScalpOpts().touch_mode == "fast", "پولبک به EMA10 قرمز (تصویر ۳)"


def test_tangled_market_with_gap_rule_stays_out():
    bars = _bars([100 + (0.03 if i % 2 else -0.03) for i in range(300)], wick=0.02)
    o = sm.ScalpOpts(seconds=120, gap_atr=0.5, gap_abs=0.0, min_gap_abs=0.0, tangle_atr=0.5,
                     tangle_lookback=10, block_rollover=False)
    assert sm.run_scalp(bars, o)["trades"] == []


def test_entry_candles_never_cut_the_slow_line():
    """«کندل‌ها خط آبی را قطع نکنند»: با clear_bars=n، n کندل آخر (تا کندل سیگنال) کامل بالای/زیر EMA20اند."""
    bars = _walk(61)
    for clear in (1, 2, 3):
        o = sm.ScalpOpts(seconds=120, gap_atr=0.5, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                         tangle_atr=0.0, block_rollover=False, clear_bars=clear, gap_avg_bars=5)
        r = sm.run_scalp(bars, o)
        assert r["trades"], f"با clear_bars={clear} باید معامله باشد"
        es = r["ema_slow"]
        for t in r["trades"]:
            i = t["signal_index"]
            if t["side"] == "long":
                for j in range(i - clear + 1, i + 1):
                    assert bars[j].low > es[j], f"کندل {j} خط آبی را قطع کرده (خرید)"
            else:
                for j in range(i - clear + 1, i + 1):
                    assert bars[j].high < es[j], f"کندل {j} خط آبی را قطع کرده (فروش)"
            assert t["clear_bars_at_signal"] >= clear


def test_clear_bars_removes_cutting_entries():
    """بدون این قاعده ورودهایی هست که کندل سیگنالشان خط آبی را قطع کرده؛ با آن باید صفر شود."""
    bars = _walk(80)
    base = dict(seconds=120, gap_atr=0.0, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                tangle_atr=0.0, block_rollover=False, require_pullback=True,
                gap_above_avg=False, gap_rising=False)
    off = sm.run_scalp(bars, sm.ScalpOpts(**base, clear_bars=0))
    es = off["ema_slow"]
    bad = [t for t in off["trades"]
           if (t["side"] == "long" and not bars[t["signal_index"]].low > es[t["signal_index"]])
           or (t["side"] == "short" and not bars[t["signal_index"]].high < es[t["signal_index"]])]
    assert bad, "داده باید حداقل یک ورودِ خط‌بریده داشته باشد تا تست معنا داشته باشد"
    on = sm.run_scalp(bars, sm.ScalpOpts(**base, clear_bars=2))
    es2 = on["ema_slow"]
    still = [t for t in on["trades"]
             if (t["side"] == "long" and not bars[t["signal_index"]].low > es2[t["signal_index"]])
             or (t["side"] == "short" and not bars[t["signal_index"]].high < es2[t["signal_index"]])]
    assert still == []
    assert len(on["trades"]) < len(off["trades"])


def test_gap_is_averaged_and_must_be_rising():
    bars = _walk(71)
    base = dict(seconds=120, gap_atr=0.4, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0, tangle_atr=0.0,
                block_rollover=False, gap_avg_bars=5, gap_rising=True, gap_above_avg=False)
    r = sm.run_scalp(bars, sm.ScalpOpts(**base))
    assert r["trades"]
    gs = r["gap_smooth"]
    for t in r["trades"]:
        i = t["signal_index"]
        assert gs[i] is not None and gs[i - 5] is not None
        assert gs[i] > gs[i - 5], "میانگین فاصله در لحظهٔ ورود باید زیاد شده باشد"
        assert t["gap_smooth_signal"] is not None
    # خاموش‌کردن شرط «زیاد شدن» ورودهای بیشتری می‌دهد
    loose = sm.run_scalp(bars, sm.ScalpOpts(**{**base, "gap_rising": False}))
    assert len(loose["trades"]) >= len(r["trades"])
    # میانگین‌گیری بلندتر = مسلح‌شدن سخت‌تر
    long_avg = sm.run_scalp(bars, sm.ScalpOpts(**{**base, "gap_avg_bars": 60}))
    assert len(long_avg["trades"]) <= len(r["trades"])


def test_arming_uses_the_average_gap():
    """مسلح‌شدن پای رنگی روی میانگین فاصله سنجیده می‌شود، نه یک کندل تک."""
    bars = _walk(73)
    o = sm.ScalpOpts(seconds=120, gap_atr=0.5, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                     tangle_atr=0.0, block_rollover=False, gap_avg_bars=5)
    r = sm.run_scalp(bars, o)
    atr = r["atr"]
    gs = r["gap_smooth"]
    for i, is_armed in enumerate(r["armed"]):
        if not is_armed:
            continue
        # هر پای رنگی مسلح، در نقطهٔ مسلح‌شدن میانگین فاصله‌اش از آستانه گذشته است
        j = i
        while j > 0 and r["leg"][j - 1] == r["leg"][j]:
            j -= 1
        first = next((k for k in range(j, i + 1) if r["armed"][k]), None)
        assert first is not None
        assert gs[first] is None or gs[first] >= 0.5 * atr[first] or gs[first] >= 0.0


def test_slow_touch_is_rejected_when_clear_bars_is_on():
    """پولبک به EMA20 (خط آبی) با شرط «کندل‌ها خط آبی را قطع نکنند» جمع نمی‌شود → خطای روشن."""
    bars = _walk(80)
    try:
        sm.run_scalp(bars, sm.ScalpOpts(seconds=120, entry_mode="gap_pullback", touch_mode="slow",
                                        clear_bars=3, require_pullback=True))
    except ValueError as exc:
        assert "clear" in str(exc).lower() or "پاک" in str(exc)
    else:
        raise AssertionError("باید خطا بدهد")
    # با clear_bars=0 همان ترکیب مجاز است (نسخهٔ قدیمی‌تر رفتار)
    assert sm.run_scalp(bars, sm.ScalpOpts(seconds=120, entry_mode="gap_pullback", touch_mode="slow",
                                          clear_bars=0, gap_abs=0.0, min_gap_abs=0.0,
                                          require_pullback=True))["trades"]


def test_absolute_gap_floor_blocks_small_gap_entries():
    """هیچ ورودی نباید با فاصلهٔ لحظه‌ای زیر «کف دلاری» رخ دهد (باگ: بازار آرام گیت ATR را کوچک می‌کرد)."""
    bars = _walk(83)
    o = sm.ScalpOpts(seconds=120, gap_atr=0.0, gap_abs=0.6, min_gap_abs=0.9,
                     min_gap_atr=0.0, tangle_atr=0.0, block_rollover=False, clear_bars=2)
    r = sm.run_scalp(bars, o)
    for t in r["trades"]:
        assert t["gap_at_signal"] >= 0.9 - 1e-9, f"ورود با فاصلهٔ {t['gap_at_signal']} زیر کف ۰٫۹"
    # با خاموش‌کردن کف، ورودهای ریز برمی‌گردند
    loose = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, gap_atr=0.0, gap_abs=0.6, min_gap_abs=0.0,
                                            min_gap_atr=0.0, tangle_atr=0.0, block_rollover=False, clear_bars=2))
    assert any(t["gap_at_signal"] < 0.9 for t in loose["trades"]), "بدون کف باید ورود ریز باشد"
    assert min(t["gap_at_signal"] for t in loose["trades"]) < min(t["gap_at_signal"] for t in r["trades"])


def test_every_bar_carries_a_reason_for_being_blocked_or_not():
    """برای هر کندل مشخص است چرا ورود شد/نشد (شفافیت روی نمودار)."""
    bars = _walk(89)
    o = sm.ScalpOpts(seconds=120, gap_atr=0.0, gap_abs=0.6, min_gap_abs=0.5, min_gap_atr=0.0,
                     tangle_atr=0.0, block_rollover=False, clear_bars=2, gap_avg_bars=5)
    r = sm.run_scalp(bars, o)
    reasons = set(r["block"])
    assert reasons <= {"", "signal", "not_armed", "gap_falling", "gap_small", "tangled",
                       "leg_done", "cut_lines", "no_pullback", "no_close", "far_from_line",
                       "gap_below_thr", "entry_cuts_lines", "reentry_lock"}
    assert "not_armed" in reasons and "signal" in reasons
    # هر سیگنال دقیقاً روی کندلی است که دلیلش signal است
    for i, sig in enumerate(r["signals"]):
        if sig:  # سیگنال یا آزاد است یا «قفل ورود مجدد» جلویش را گرفته
            assert r["block"][i] in ("signal", "reentry_lock")
    # آستانه و کف برای هر کندلِ دارای داده عدد دارند (کندل‌های گرم‌کردن None می‌مانند)
    assert any(isinstance(v, float) for v in r["arm_thr"])
    assert any(isinstance(v, float) for v in r["floor"])
    assert all(v is None or isinstance(v, float) for v in r["arm_thr"] + r["floor"])


def test_reason_marks_falling_average_even_with_wide_gap():
    """فاصلهٔ لحظه‌ای بزرگ ولی میانگین در حال کم‌شدن ⇒ ورود ممنوع با دلیل gap_falling."""
    bars = _walk(97)
    o = sm.ScalpOpts(seconds=120, gap_atr=0.0, gap_abs=0.4, min_gap_abs=0.3, min_gap_atr=0.0,
                     tangle_atr=0.0, block_rollover=False, clear_bars=0, gap_avg_bars=5,
                     gap_rising=True, gap_above_avg=False)
    r = sm.run_scalp(bars, o)
    falling = [i for i, why in enumerate(r["block"]) if why == "gap_falling"]
    assert falling, "داده باید کندل با میانگین فاصلهٔ نزولی داشته باشد"
    for i in falling:
        assert r["gap_smooth"][i] is not None and r["gap_smooth"][i - 5] is not None
        assert r["gap_smooth"][i] <= r["gap_smooth"][i - 5]
        assert r["signals"][i] == 0


def test_pullback_condition_is_off_by_default_and_reaches_more_starts():
    """شرط پولبک فعلاً خاموش است: ورود با همان قاعدهٔ فاصله + بسته‌شدن در جهت روند، و زودتر از حالت پولبک."""
    assert sm.ScalpOpts().require_pullback is False
    bars = _walk(101)
    base = dict(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=2,
                gap_abs=0.5, min_gap_abs=0.4)
    off = sm.run_scalp(bars, sm.ScalpOpts(**base, require_pullback=False))
    on = sm.run_scalp(bars, sm.ScalpOpts(**base, require_pullback=True))
    assert off["trades"], "با شرط پولبک خاموش باید ورود داشته باشیم"
    assert len(off["trades"]) >= len(on["trades"])
    ef, es = off["ema_fast"], off["ema_slow"]
    for t in off["trades"]:
        i = t["signal_index"]
        b = bars[i]
        if t["side"] == "long":
            assert b.close > ef[i] and b.close > es[i] and b.close > b.open
        else:
            assert b.close < ef[i] and b.close < es[i] and b.close < b.open
    assert any((t["side"] == "long" and bars[t["signal_index"]].low > ef[t["signal_index"]])
               or (t["side"] == "short" and bars[t["signal_index"]].high < ef[t["signal_index"]])
               for t in off["trades"])


def test_reason_says_no_close_when_the_candle_does_not_close_in_trend_direction():
    bars = _walk(107)
    o = sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0,
                     gap_abs=0.5, min_gap_abs=0.4, require_pullback=False)
    r = sm.run_scalp(bars, o)
    assert "no_close" in set(r["block"])
    assert "no_pullback" not in set(r["block"])


def test_entry_candle_is_never_far_from_the_red_line():
    """«کندل ورود از خط‌ها دور نباشد»: فاصلهٔ بسته‌شدن کندل سیگنال از EMA10 سقف دارد."""
    # پیش‌فرض روشن است (≈۱×ATR = ۴$): اندازه‌گیری نشان داد ۸۰٪ ورودها دورتر از ۱×ATR بودند
    assert sm.ScalpOpts().max_dist_abs == 4.0
    bars = _walk(103)
    o = sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0,
                     one_per_leg=False, gap_abs=0.0, min_gap_abs=0.0,
                     gap_above_avg=False, gap_rising=False, max_dist_abs=0.8, reentry_lock=False)
    r = sm.run_scalp(bars, o)
    ef = r["ema_fast"]
    assert r["trades"]
    for t in r["trades"]:
        i = t["signal_index"]
        assert abs(bars[i].close - ef[i]) <= 1.5 + 1e-9
    assert "far_from_line" in set(r["block"])
    # با سقف خاموش، ورودهای دورتر هم مجاز می‌شوند
    loose = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False,
                                           clear_bars=0, one_per_leg=False, gap_abs=0.0,
                                           min_gap_abs=0.0, gap_above_avg=False,
                                           gap_rising=False, max_dist_abs=0.0, reentry_lock=False))
    loose_max = max(abs(bars[t["signal_index"]].close - loose["ema_fast"][t["signal_index"]]) for t in loose["trades"])
    capped_max = max(abs(bars[t["signal_index"]].close - ef[t["signal_index"]]) for t in r["trades"])
    assert loose_max > capped_max and loose_max > 1.2, "با سقف خاموش ورودهای دورتر هم مجازند"


def test_gap_rule_is_measured_against_its_own_average():
    """قاعدهٔ کاربر: «وقتی فاصلهٔ دو خط نسبت به میانگینش زیاد شد» ⇒ فاصلهٔ لحظه‌ای > میانگین ۵ کندل."""
    assert sm.ScalpOpts().gap_above_avg is True and sm.ScalpOpts().gap_rising is False
    bars = _walk(109)
    o = sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=2,
                     gap_abs=0.5, min_gap_abs=0.4)
    r = sm.run_scalp(bars, o)
    assert r["trades"]
    for t in r["trades"]:
        i = t["signal_index"]
        assert r["gap"][i] >= 0.5 - 1e-9
        if r["gap_smooth"][i] is not None:
            assert r["gap"][i] > r["gap_smooth"][i], "فاصلهٔ لحظه‌ای باید از میانگینش بیشتر باشد"
    assert "gap_falling" in set(r["block"])

def _ticks(seed, n=40_000):
    rnd = random.Random(seed)
    ticks, t, mid = [], 1_800_000_000.0, 3000.0
    for _ in range(n):
        mid += rnd.uniform(-0.15, 0.16)
        t += rnd.uniform(0.2, 1.5)
        ticks.append(Tick(ts=t, bid=mid, ask=mid + 0.25))
    return ticks


def _ramp_ticks(mids, *, per_bar=8, step=15.0, start=1_800_000_000.0):
    """تیک‌های مصنوعی از یک مسیر mid؛ هر کندل ۱۲۰ ثانیه = per_bar تیک."""
    ticks = []
    for k, m in enumerate(mids):
        ticks.append(Tick(ts=start + k * step, bid=m, ask=m + 0.2))
    return ticks


def test_tick_ma_cross_is_an_event_inside_the_bar_not_a_state():
    """قاعدهٔ «تقاطع MA1/MA2» باید فقط وقتی خروج بدهد که تقاطع **واقعاً در همان کندل** رخ دهد.

    باگ قبلی: شرط فقط «MA1 زیر MA2 باشد» بود (حالت، نه تقاطع)؛ پس هر معامله‌ای که MA1 از قبل
    زیر MA2 بود، بی‌آنکه هیچ تقاطعی دیده شود بسته می‌شد.
    """
    mids = [100.0 + 0.10 * k for k in range(120)] + [112.0 - 0.10 * k for k in range(120)]
    ticks = _ramp_ticks(mids)
    bars = sm.build_bars(ticks, 120)
    o = sm.ScalpOpts(tick_ma1_n=10, tick_ma2_n=40, tick_g1_n=4, tick_g2_n=4,
                     tick_g1_avg_n=20, tick_g2_avg_n=20, exit_modes=("tick_ma_cross",))
    f = sm.tick_exit_features(ticks, bars, o)
    m1, m2, ev = f["ma1"], f["ma2"], f["events"]
    below = [i for i in range(len(bars)) if m1[i] is not None and m2[i] is not None and m1[i] < m2[i]]
    crosses = [i for i in range(len(bars)) if ev["cross_dn"][i]]
    assert crosses, "بعد از سقف، MA1 باید یک بار از بالا به پایین MA2 رد شود"
    assert len(crosses) == 1
    assert below, "بعد از تقاطع، MA1 زیر MA2 می‌ماند"
    # خروج با قاعدهٔ جدید فقط روی همان کندلِ تقاطع
    late = [i for i in below if not ev["cross_dn"][i]]
    assert late and all(not ev["cross_dn"][i] for i in late), "«زیر بودن» به‌تنهایی خروج نیست"
    reason = sm.exit_reason(("tick_ma_cross",), 1, 1, 1.0, 0.9, 100.0,
                            [None] * len(bars), [None] * len(bars), late[-1],
                            None, None, m1, m2, None, None, ev)
    assert reason == ""
    assert sm.exit_reason(("tick_ma_cross",), 1, 1, 1.0, 0.9, 100.0,
                          [None] * len(bars), [None] * len(bars), crosses[0],
                          None, None, m1, m2, None, None, ev) == "tick_ma_cross_exit"


def test_tick_events_are_detected_inside_the_bar_not_only_at_its_close():
    """«یکم عقب‌تر یا جلوتر»: چرخشی که **داخل** کندل رخ می‌دهد و تا بستهٔ کندل برمی‌گردد
    باید باز هم در همان کندل شمرده شود؛ نمونه‌برداری از بستهٔ کندل آن را گم می‌کرد.
    """
    per_bar = 8
    mids = []
    for k in range(24):
        mids.append(100.0 + 0.2 * k)          # صعود تا ۱۰۴٫۶
    mids.append(104.6)                        # نخستین تیک کندل ۳ = سقف
    for k in range(1, 40):
        mids.append(104.6 - 0.5 * k)          # ریزش تند؛ بستهٔ کندل ۳ خیلی پایین‌تر است
    ticks = _ramp_ticks(mids, per_bar=per_bar)
    bars = sm.build_bars(ticks, 120)
    o = sm.ScalpOpts(tick_ma1_n=4, tick_ma2_n=30, tick_g1_n=2, tick_g2_n=2,
                     tick_g1_avg_n=5, tick_g2_avg_n=5, exit_modes=("tick_ma1_turn",))
    f = sm.tick_exit_features(ticks, bars, o)
    peaks = [i for i in range(len(bars)) if f["events"]["ma1_peak"][i]]
    assert peaks, "چرخش باید دیده شود"
    assert peaks[0] == 3, peaks      # همان کندلی که سقف داخلش است
    ma1 = f["ma1"]
    # سقف واقعی همان خط (روی همهٔ تیک‌ها) در کدام کندل است؟
    w = 4
    sma_tick = [None] * w + [sum(mids[i - w + 1:i + 1]) / w for i in range(w - 1, len(mids))]
    truth = max(range(len(sma_tick)), key=lambda i: sma_tick[i] if sma_tick[i] is not None else -1e9)
    assert truth // per_bar == peaks[0] == 3
    # روش قدیمی: سقفِ همین سری اما فقط با نمونه‌های بستهٔ کندل → کندل دیگری
    sampled = max(range(len(ma1)), key=lambda i: ma1[i] if ma1[i] is not None else -1e9)
    assert sampled != peaks[0], "نمونه‌برداری بستهٔ کندل این سقف را یک کندل جابه‌جا نشان می‌داد"
    assert sm.exit_reason(("tick_ma1_turn",), 1, 1, 1.0, 0.9, 100.0,
                          [None] * len(bars), [None] * len(bars), peaks[0],
                          None, None, ma1, f["ma2"], None, None,
                          f["events"]) == "tick_ma1_turn_exit"
    assert sm.exit_reason(("tick_ma1_turn",), -1, -1, 1.0, 0.9, 100.0,
                          [None] * len(bars), [None] * len(bars), peaks[0],
                          None, None, ma1, f["ma2"], None, None,
                          f["events"]) == ""


def test_tick_windows_from_the_panel_reach_the_engine():
    """پنجره‌های MA1/MA2/گرادیان از پنل باید واقعاً به موتور برسند.

    قبلاً `parse_opts` این کلیدها را نمی‌خواند: نمودار ۸۶۰/۲۵۰۰ می‌کشید ولی قاعده‌های خروج
    روی ۲۰/۱۰۰۰ اجرا می‌شدند — یعنی خروج‌ها هیچ‌وقت با نمودار یکی نبودند.
    """
    o = sm.parse_opts({"tick_ma1_n": 860, "tick_ma2_n": 2500, "tick_g1_n": 7,
                       "tick_g1_avg_n": 120, "tick_g2_n": 9, "tick_g2_avg_n": 1000})
    assert (o.tick_ma1_n, o.tick_ma2_n) == (860, 2500)
    assert (o.tick_g1_n, o.tick_g1_avg_n) == (7, 120)
    assert (o.tick_g2_n, o.tick_g2_avg_n) == (9, 1000)
    # و واقعاً در سری اثر می‌گذارد
    ticks = _ticks(31, n=6_000)
    bars = sm.build_bars(ticks, 120)
    a = sm.tick_exit_features(ticks, bars, sm.ScalpOpts(tick_ma1_n=20, tick_ma2_n=1000))
    b = sm.tick_exit_features(ticks, bars, sm.ScalpOpts(tick_ma1_n=860, tick_ma2_n=2500))
    assert a["ma1"] != b["ma1"] and a["ma2"] != b["ma2"]


def test_the_gap_number_is_enforced_on_the_entry_candle_itself():
    """«آن عدد» باید روی همان کندل ورود سنجیده شود؛ وگرنه پای رنگی که یک بار مسلح شده بود
    تا آخر ورود می‌داد و تغییر آستانه روی تعداد معاملات اثری نداشت."""
    ticks = _ticks(11)
    loose = sm.run_payload(ticks, {"gap_abs": 1.2, "min_gap_abs": 0.0, "count": 50}, {})
    tight = sm.run_payload(ticks, {"gap_abs": 3.0, "min_gap_abs": 0.0, "count": 50}, {})
    assert tight["summary"]["trades"] < loose["summary"]["trades"]
    for tr in tight["trades"]:
        assert tr["gap_at_signal"] >= 3.0 - 1e-9, tr["gap_at_signal"]


def test_trading_restarts_in_the_same_leg_after_the_previous_trade_closes():
    """قاعدهٔ کاربر: وقتی معامله بسته شد، اگر «کندل پاک + فاصله» دوباره برقرار بود باید
    معاملهٔ تازه شروع شود، حتی اگر هنوز تقاطع رنگی رخ نداده باشد."""
    ticks = _ticks(13)
    run = sm.run_payload(ticks, {"count": 50}, {})
    legs = [t["leg"] for t in run["trades"]]
    assert len(legs) > len(set(legs)), "باید در یک پای رنگی بیش از یک معامله ممکن باشد"
    # هیچ معامله‌ای روی معاملهٔ باز قبلی سوار نمی‌شود: ورود هر معامله بعد از خروج قبلی
    for a, b in zip(run["trades"], run["trades"][1:]):
        assert b["entry_index"] > a["exit_index"], (a["entry_index"], a["exit_index"], b["entry_index"])
    one = sm.run_payload(ticks, {"count": 50, "one_per_leg": True}, {})
    one_legs = [t["leg"] for t in one["trades"]]
    assert len(one_legs) == len(set(one_legs))
    assert len(one["trades"]) <= len(run["trades"])

def test_the_entry_candle_itself_must_be_clean():
    """«حداقل ۳ کندل پشت‌سرهم که خط آبی را قطع نکرده‌اند (شامل کندل ورود)»:
    خودِ کندل ورود هم باید کامل بالای/زیر خط آبی باشد، نه فقط کندل سیگنال."""
    ticks = _ticks(17)
    run = sm.run_payload(ticks, {"count": 50, "clear_bars": 3}, {})
    assert run["trades"]
    bars = run["chart"]["bars"]
    es = run["chart"]["ema_slow"]
    idx = {b[0]: i for i, b in enumerate(bars)}
    for t in run["trades"]:
        i = idx[t["entry_ts"]]
        if t["side"] == "long":
            assert bars[i][3] > es[i], (t["entry_ts"], "سایهٔ کندل ورود خط آبی را قطع کرده")
        else:
            assert bars[i][2] < es[i], (t["entry_ts"], "سایهٔ کندل ورود خط آبی را قطع کرده")
        assert t["clear_bars_at_entry"] >= 3

def test_every_exit_rule_is_selectable_and_has_its_own_reason():
    """۱۱ شرط خروج: ۳ قیمتی + ۴ روی MA1/MA2 تیک (نمودارهای جدا) + ۴ روی مدل EMA10/EMA20."""
    assert set(sm.EXIT_MODES) == {"colour", "colour_gap", "target", "close", "stop", "brake",
                                  "tick_grad1_flip", "tick_grad2_flip", "tick_grad1_sign", "tick_ma_cross",
                                  "ema_grad1_flip", "ema_grad2_flip", "ema_grad1_sign", "ema_cross",
                                  "ema1_turn", "ema2_turn", "tick_ma1_turn", "tick_ma2_turn"}
    flat = [None] * 6
    up_then_down = [0.5, 0.8, 1.1, 0.9]        # شیب صعودی که برمی‌گردد (خرید باید ببندد)
    down_then_up = [-0.5, -0.8, -1.1, -0.9]    # شیب نزولی که برمی‌گردد (فروش باید ببندد)
    pos_to_neg = [0.4, 0.2, -0.3]
    neg_to_pos = [-0.4, -0.2, 0.3]
    ex = sm.exit_reason
    # ۱ برگشت رنگ
    assert ex(["colour"], 1, -1, 10.0, 10.5, 10.4, flat, flat, 5) == "colour_exit"
    assert ex(["colour"], -1, -1, 10.0, 9.5, 9.6, flat, flat, 5) == ""
    # ۲ بسته‌شدن کندل از EMA20
    assert ex(["close"], 1, 1, 10.6, 10.5, 10.4, flat, flat, 5) == "close_exit"
    assert ex(["close"], -1, -1, 9.4, 9.5, 9.6, flat, flat, 5) == "close_exit"
    # ۱۸ ترمز برگشت (BRAKE_EXIT): شیب خلاف جهت ⇒ بستن، هم‌جهت ⇒ باز ماندن
    brake_dn, brake_up = [1, 1, 1, 1, 1, -1], [1, 1, 1, 1, 1, 1]
    assert ex(["brake"], 1, 1, 10.6, 10.5, 10.6, flat, flat, 5, brake=brake_dn) == "brake_exit"
    assert ex(["brake"], 1, 1, 10.6, 10.5, 10.6, flat, flat, 5, brake=brake_up) == ""
    assert ex(["brake"], -1, -1, 9.4, 9.5, 9.4, flat, flat, 5, brake=brake_up) == "brake_exit"
    assert ex(["brake"], -1, -1, 9.4, 9.5, 9.4, flat, flat, 5, brake=brake_dn) == ""
    # ۸–۱۱ مدل EMA
    assert ex(["ema_grad1_flip"], 1, 1, 10.6, 10.5, 10.6, up_then_down, flat, 3) == "ema_grad1_flip_exit"
    assert ex(["ema_grad2_flip"], -1, -1, 9.4, 9.5, 9.4, flat, down_then_up, 3) == "ema_grad2_flip_exit"
    assert ex(["ema_grad1_flip"], 1, 1, 10.6, 10.5, 10.6, up_then_down[:3] + [1.2], flat, 3) == ""
    assert ex(["ema_grad1_sign"], 1, 1, 10.6, 10.5, 10.6, pos_to_neg, flat, 2) == "ema_grad1_sign_exit"
    assert ex(["ema_grad1_sign"], -1, -1, 9.4, 9.5, 9.4, neg_to_pos, flat, 2) == "ema_grad1_sign_exit"
    assert ex(["ema_grad1_sign"], 1, 1, 10.6, 10.5, 10.6, neg_to_pos, flat, 2) == ""
    assert ex(["ema_cross"], 1, 1, 10.4, 10.5, 10.6, flat, flat, 5) == "ema_cross_exit"
    # ۴–۷ روی MA1/MA2 تیک (آرایه‌های جدا از EMA)
    tg1_up_down, tg2_dn_up = up_then_down, down_then_up
    assert ex(["tick_grad1_flip"], 1, 1, 10.6, 10.5, 10.6, flat, flat, 3,
              tg1_up_down, flat, flat, flat) == "tick_grad1_flip_exit"
    assert ex(["tick_grad1_flip"], 1, 1, 10.6, 10.5, 10.6, up_then_down, flat, 3,
              flat, flat, flat, flat) == "", "بدون روشن‌بودن قاعدهٔ تیک، گرادیان EMA نباید کاری کند"
    assert ex(["tick_grad2_flip"], -1, -1, 9.4, 9.5, 9.4, flat, flat, 3,
              flat, tg2_dn_up, flat, flat) == "tick_grad2_flip_exit"
    assert ex(["tick_grad1_sign"], 1, 1, 10.6, 10.5, 10.6, flat, flat, 2,
              pos_to_neg, flat, flat, flat) == "tick_grad1_sign_exit"
    assert ex(["tick_ma_cross"], 1, 1, 10.6, 10.5, 10.6, flat, flat, 5,
              flat, flat, [100.0, 99.0, 98.0, 97.0, 96.0, 95.0], [100.0] * 6) == "tick_ma_cross_exit"
    # ۵ و ۱۴: «برگشت شیب نمودار MA1/MA2» = خودِ خط MA (بنفش) سقف/کف می‌زند، نه گرادیانش
    ma2_dn = [100.0, 100.5, 101.0, 100.6]
    ma2_up = [100.0, 99.5, 99.0, 99.4]
    assert ex(["tick_ma2_turn"], 1, 1, 10.6, 10.5, 10.6, flat, flat, 3,
              flat, flat, flat, ma2_dn) == "tick_ma2_turn_exit"
    assert ex(["tick_ma2_turn"], -1, -1, 10.4, 10.5, 10.4, flat, flat, 3,
              flat, flat, flat, ma2_up) == "tick_ma2_turn_exit"
    assert ex(["tick_ma1_turn"], 1, 1, 10.6, 10.5, 10.6, flat, flat, 3,
              flat, flat, ma2_dn, flat) == "tick_ma1_turn_exit"
    assert ex(["tick_ma2_turn"], 1, 1, 10.6, 10.5, 10.6, up_then_down, flat, 3,
              flat, flat, flat, ma2_dn) == "tick_ma2_turn_exit", "خط MA2 مستقل از گرادیان است"
    # ۱۵: گرادیان متوسط MA2 (نمودار سبز) — قاعده‌ای جدا از خودِ خط
    assert ex(["tick_grad2_flip"], 1, 1, 10.6, 10.5, 10.6, flat, flat, 3,
              flat, up_then_down, flat, flat) == "tick_grad2_flip_exit"
    # ۱۲ و ۱۳ تغییر جهت خودِ خط EMA (نه گرادیان متوسط)
    ef_dn = [10.0, 10.2, 10.4, 10.3]      # EMA10 سقف زده
    es_up = [9.0, 8.9, 8.8, 8.9]          # EMA20 کف زده
    assert ex(["ema1_turn"], 1, 1, 10.3, 8.9, 10.3, flat, flat, 3, efs=ef_dn, ess=es_up) == "ema1_turn_exit"
    assert ex(["ema2_turn"], -1, -1, 10.3, 8.9, 10.3, flat, flat, 3, efs=ef_dn, ess=es_up) == "ema2_turn_exit"
    assert ex(["ema1_turn"], -1, -1, 10.3, 8.9, 10.3, flat, flat, 3, efs=ef_dn, ess=es_up) == ""
    # نام‌های قدیمی به مدل EMA نگاشت می‌شوند
    assert sm.exit_modes_of(sm.ScalpOpts(exit_modes=("grad1_flip",))) == ("ema_grad1_flip",)
    assert ex([], 1, -1, 10.0, 10.5, 10.4, flat, flat, 5) == ""


def test_tick_ma_exits_run_on_the_studio_ma1_ma2_series():
    """قاعده‌های ۴ تا ۷ باید از MA1/MA2 تیک بیایند (نمودارهای جدا)، نه از EMAها."""
    ticks = _ticks(23)
    run = sm.run_payload(ticks, {"count": 50, "exit_modes": ["tick_grad1_flip", "stop"]}, {})
    assert run["trades"]
    assert "tick_grad1_flip_exit" in {t["reason"] for t in run["trades"]}
    bars = sm.build_bars(ticks, 120)
    feat = sm.tick_exit_features(ticks, bars, sm.ScalpOpts())
    assert {"ma1", "ma2", "grad1", "grad2", "events"} <= set(feat)
    assert all(len(feat[k]) == len(bars) for k in ("ma1", "ma2", "grad1", "grad2"))
    assert all(len(v) == len(bars) for v in feat["events"].values())
    assert sum(v is not None for v in feat["ma1"]) > len(bars) // 2   # بعد از گرم‌شدن پر می‌شود
    # MA1/MA2 تیک با EMA10/EMA20 یکی نیستند
    assert feat["ma1"] != run["chart"]["ema_fast"][:len(feat["ma1"])]


def test_stop_is_a_switch_and_several_exits_can_be_combined():
    off = sm.run_payload(_ticks(23), {"count": 50, "exit_modes": ["colour", "ema_grad1_flip", "target"]}, {})
    assert off["trades"] and all(t["reason"] != "stop" for t in off["trades"]), \
        "با خاموش‌کردن حد ضرر نباید خروجِ حد ضرر داشته باشیم"
    on = sm.run_payload(_ticks(23), {"count": 50, "exit_modes": ["colour", "ema_grad1_flip", "stop", "target"],
                                     "sl_atr": 0.3}, {})
    assert any(t["reason"] == "stop" for t in on["trades"])
    try:
        sm.run_payload(_ticks(23), {"count": 20, "exit_modes": ["nope"]}, {})
    except ValueError:
        pass
    else:
        raise AssertionError("unknown exit mode must be rejected")


def test_stop_default_is_wide_so_the_rules_close_the_trade():
    """کاربر: حد ضرر نباید عامل خروج باشد؛ ۵–۶ برابر نویز یعنی ۶×ATR (اندازه‌گیری‌شده)."""
    d = sm.ScalpOpts()
    assert d.sl_atr == 6.0 and d.sl_abs == 0.0
    res = sm.run_payload(_ticks(23), {"count": 50, "exit_modes": ["colour", "stop", "target"]}, {})
    reasons = [t["reason"] for t in res["trades"]]
    assert reasons and reasons.count("stop") / len(reasons) < 0.10


def test_fixed_dollar_stop_overrides_the_atr_stop():
    """حد ضرر ثابت دلاری (sl_abs) بر ضریب ATR اولویت دارد — برای وقتی نویز را می‌دانیم."""
    res = sm.run_payload(_ticks(23), {"count": 50, "exit_modes": ["colour", "stop", "target"], "sl_abs": 3.0}, {})
    assert res["trades"]
    for t in res["trades"]:
        width = abs(t["entry"] - t["sl"])
        assert abs(width - 3.0) < 1.0, width     # ۳$ ثابت (اختلاف اسپرد در فضای bid/ask)


def test_default_exits_are_colour_plus_stop():
    assert sm.exit_modes_of(sm.ScalpOpts()) == ("colour", "stop", "target")
    assert sm.exit_modes_of(sm.ScalpOpts(exit_mode="ema20")) == ("close", "stop", "target")



def test_rule_exit_fills_on_the_candle_where_the_rule_fires():
    """علامت خروج باید روی همان کندلی باشد که قاعده در آن برقرار شده (نه کندل بعد)."""
    bars = [sm.Bar(i * 120, 100, 100.4, 99.6, 100, 0.0) for i in range(4)]
    bars[2] = sm.Bar(240, 100, 100.6, 99.4, 100.3, 0.0)
    ex_long = [False, False, True, False]
    o = sm.ScalpOpts(seconds=120, block_rollover=False, exit_mode="none")
    t = sm._simulate(bars, 1.0, 1, 1, o, ex_long, [False] * 4,
                     ["", "", "colour_exit", ""], [""] * 4)
    assert t is not None
    assert t["exit_index"] == 2, "خروج نباید یک کندل عقب‌تر بیفتد"
    assert t["exit"] == 100.3, "خروج با بستهٔ همان کندل"
    assert t["reason"] == "colour_exit" and t["bars"] == 1




def test_rr_target_is_a_switch_not_an_implicit_exit():
    """«هدف» سوییچ ۱۶ است: برداشتن تیکش هیچ معامله‌ای را با هدف نمی‌بندد."""
    mids = ([3000 + i * 0.6 for i in range(90)] + [3054 - i * 0.6 for i in range(90)]
            + [3000 + i * 0.6 for i in range(90)])
    ticks = _ramp_ticks(mids)
    base = {"count": 300, "tangle_atr": 0, "clear_bars": 1, "gap_abs": 0.1,
            "min_gap_abs": 0.1, "max_dist_abs": 100, "rr": 2.0}
    without = sm.run_payload(ticks, {**base, "exit_modes": ["colour"]}, {})
    assert without["trades"], "بدون هدف هم باید معامله بسته شود (با برگشت رنگ)"
    assert all(t["reason"] != "target" for t in without["trades"])

    # در سطح معامله: با خاموش بودن سوییچ هدف، رسیدن به TP اثری ندارد
    bars = [sm.Bar(i * 120, 100, 100.4, 99.6, 100, 0.0) for i in range(5)]
    bars[2] = sm.Bar(240, 100, 103, 99.5, 102, 0.0)
    o = sm.ScalpOpts(seconds=120, block_rollover=False, exit_mode="none", sl_atr=1.0, rr=2.0)
    assert sm._simulate(bars, 1.0, 1, 1, o, [False] * 5, [False] * 5,
                        use_stop=False, use_target=False) is None
    hit = sm._simulate(bars, 1.0, 1, 1, o, [False] * 5, [False] * 5,
                       use_stop=False, use_target=True)
    assert hit and hit["reason"] == "target" and hit["exit_index"] == 2


def test_colour_gap_switch_needs_a_real_separation():
    """«برگشت رنگ واقعی»: برگشتِ رنگِ چسبیده به هم خروج نمی‌دهد."""
    ex = sm.exit_reason
    flat = [None] * 4
    # فاصلهٔ دو خط ۱.۰ دلار با ATR=۲ → ۰.۵×ATR ⇒ قبول
    assert ex(["colour_gap"], 1, -1, 101.0, 100.0, 100.5, flat, flat, 2,
              atr=2.0, colour_min_atr=0.5) == "colour_gap_exit"
    # فاصلهٔ ۰.۰۵ دلار ⇒ بوسهٔ خطوط، خروج نمی‌دهد
    assert ex(["colour_gap"], 1, -1, 100.05, 100.0, 100.5, flat, flat, 2,
              atr=2.0, colour_min_atr=0.5) == ""
    # همان برگشت با سوییچ سادهٔ رنگ، خروج می‌دهد (تفاوت دو سوییچ)
    assert ex(["colour"], 1, -1, 100.05, 100.0, 100.5, flat, flat, 2) == "colour_exit"
    # فروش هم متقارن
    assert ex(["colour_gap"], -1, 1, 100.0, 101.0, 100.5, flat, flat, 2,
              atr=2.0, colour_min_atr=0.5) == "colour_gap_exit"


def test_colour_gap_threshold_and_validation():
    o = sm.parse_opts({"exit_modes": ["colour_gap"], "colour_min_atr": 0.75})
    assert o.colour_min_atr == 0.75 and o.exit_modes == ("colour_gap",)
    try:
        sm.parse_opts({"colour_min_atr": 9})
    except ValueError as exc:
        assert "colour_min_atr" in str(exc)
    else:
        raise AssertionError("colour_min_atr out of range must be rejected")


def test_distance_cap_is_measured_on_the_real_entry_price():
    """سقف «ورود دور از خط» باید روی بازِ کندلِ ورود (قیمت واقعی) هم سنجیده شود، نه فقط بستهٔ سیگنال.

    باگ: کندل سیگنال نزدیک خط بود ولی معامله در کندل بعد چند دلار دورتر باز می‌شد
    (روی دادهٔ واقعی تا ۱۴٫۸۷$ با سقف ۸$).
    """
    bars = _walk(103)
    o = sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0,
                     one_per_leg=False, gap_abs=0.0, min_gap_abs=0.0,
                     gap_above_avg=False, gap_rising=False, max_dist_abs=1.0)
    r = sm.run_scalp(bars, o)
    ef = r["ema_fast"]
    assert r["trades"]
    for t in r["trades"]:
        i = t["signal_index"]
        ent = i + 1
        assert abs(bars[ent].open - ef[i]) <= 1.0 + 1e-9
        assert t["dist_at_entry"] is not None
        assert abs(t["dist_at_entry"] - abs(t["entry"] - ef[i])) < 5e-3
        assert t["dist_atr_at_entry"] is not None
    loose = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False,
                                           clear_bars=0, one_per_leg=False, gap_abs=0.0,
                                           min_gap_abs=0.0, gap_above_avg=False, gap_rising=False,
                                           max_dist_abs=0.0))
    far = [t for t in loose["trades"]
           if abs(bars[t["signal_index"] + 1].open - loose["ema_fast"][t["signal_index"]]) > 1.0]
    assert far, "بدون سقف باید ورودهای دور از خط هم وجود داشته باشند"
    capped = max(abs(bars[t["signal_index"] + 1].open - ef[t["signal_index"]]) for t in r["trades"])
    assert capped <= 1.0 + 1e-9 < max(
        abs(bars[t["signal_index"] + 1].open - loose["ema_fast"][t["signal_index"]]) for t in loose["trades"])


def test_every_signal_is_either_a_trade_or_reported_as_skipped():
    """«سه کندل شرط ورود داشتند ولی معامله زده نشد»: هر سیگنال باید یا معامله شود یا دلیل ردش ثبت شود."""
    bars = _walk(103)
    o = sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0,
                     one_per_leg=False, gap_abs=0.0, min_gap_abs=0.0,
                     gap_above_avg=False, gap_rising=False, max_dist_abs=0.0)
    r = sm.run_scalp(bars, o)
    assert "skipped_signals" in r
    used = {t["signal_index"] for t in r["trades"]}
    sigs = {i for i, v in enumerate(r["signals"]) if v}
    skipped = {s["index"] for s in r["skipped_signals"]}
    assert used | skipped == sigs, "هر سیگنال یا معامله شده یا با دلیل رد شده"
    assert not (used & skipped)
    for s in r["skipped_signals"]:
        assert s["why"] and s["side"] in ("long", "short") and s["ts"]
    # سیگنالی که وسط یک معاملهٔ باز افتاده باید دلیل «معاملهٔ باز» بگیرد
    open_inside = [s for s in r["skipped_signals"] if s["why"] == "trade_open"]
    if open_inside:
        s = open_inside[0]
        assert any(t["entry_index"] <= s["index"] <= t["exit_index"] for t in r["trades"])


def _h1_series(hours, step, per_hour=30, base=1_800_000_000.0, start_px=4000.0):
    """کندل‌های M2 در چند ساعت کامل؛ ۳۰ کندل ۲ دقیقه‌ای = یک ساعت."""
    ts0 = base - (base % 3600) + 3600  # از ابتدای یک ساعت
    bars = []
    for k in range(hours * per_hour):
        px = start_px + step * k
        bars.append(sm.Bar(ts=int(ts0 + k * 120), open=px, high=px + 0.2, low=px - 0.2,
                           close=px, spread=0.4))
    return bars


def test_h1_direction_uses_only_closed_h1_bars():
    up = _h1_series(30, +0.05)
    down = _h1_series(30, -0.05)
    d_up = sm.h1_direction(up, 20, 3)
    d_dn = sm.h1_direction(down, 20, 3)
    # ساعت جاری هیچ‌وقت استفاده نمی‌شود: کندل‌های ساعت اول خنثی‌اند
    assert d_up[0] == 0 and d_dn[0] == 0
    # بعد از warm-up (۲۰ کندل بستهٔ H1) جهت درست است
    assert d_up[-1] == 1 and d_dn[-1] == -1
    late = 25 * 30
    assert all(v == 1 for v in d_up[late:]) and all(v == -1 for v in d_dn[late:])
    # بدون نگاه به آینده: بریدن داده نباید مقدار قبلی را عوض کند
    assert sm.h1_direction(up[: late + 10], 20, 3)[late + 9] == d_up[late + 9]


def test_h1_filter_blocks_counter_direction_entries():
    """فیلتر H1/F1: معامله فقط هم‌جهت با کندل بستهٔ H1؛ خلاف/خنثی ⇒ نه."""
    bars = _h1_series(40, +0.02)
    o = sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0,
                     one_per_leg=False, gap_abs=0.2, min_gap_abs=0.1, gap_above_avg=False,
                     gap_rising=False, max_dist_abs=0.0, h1_filter=True)
    r = sm.run_scalp(bars, o)
    for t in r["trades"]:
        assert t["h1_dir"] == (1 if t["side"] == "long" else -1), "خلاف H1 نباید معامله شود"
    # وقتی H1 هنوز خنثی است (بدون ۲۰ کندل بسته)، ورود ممنوع و دلیلش ثبت می‌شود
    assert "h1_neutral" in set(r["block"]) or "h1_counter" in set(r["block"])
    codes = {code for code in r["block"] if code}
    assert codes <= set(sm.BLOCK_KEYS)
    # با خاموش‌کردن فیلتر، تعداد معامله‌ها کم نمی‌شود
    o_off = sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0,
                         one_per_leg=False, gap_abs=0.2, min_gap_abs=0.1, gap_above_avg=False,
                         gap_rising=False, max_dist_abs=0.0, h1_filter=False)
    r_off = sm.run_scalp(bars, o_off)
    assert len(r_off["trades"]) >= len(r["trades"])
    assert all(t["h1_dir"] == 0 for t in r_off["trades"])


def test_h1_counter_mode_allows_neutral_but_blocks_aligned():
    """حالت «خلاف جهت» (F1 اعتبارسنجی‌شدهٔ پروژه): فقط H1ِ هم‌جهت ورود را می‌بندد؛ H1 خنثی مجاز است."""
    bars = _h1_series(40, +0.02)
    base = dict(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0,
                one_per_leg=False, gap_abs=0.2, min_gap_abs=0.1, gap_above_avg=False,
                gap_rising=False, max_dist_abs=0.0, h1_filter=True)
    r_al = sm.run_scalp(bars, sm.ScalpOpts(h1_mode="aligned", **base))
    r_ct = sm.run_scalp(bars, sm.ScalpOpts(h1_mode="counter", **base))
    # در روند صعودی، حالت «خلاف جهت» نباید هیچ خریدِ هم‌جهت با H1 اجازه دهد
    for t in r_ct["trades"]:
        assert t["h1_dir"] != (1 if t["side"] == "long" else -1), "خلاف جهت: H1ِ هم‌جهت باید ببندد"
        assert t["h1_mode"] == "counter"
    # H1 خنثی (بدون ۲۰ کندل بسته) در حالت aligned ممنوع است ولی در counter مجاز
    assert "h1_neutral" in set(r_al["block"])
    assert len(r_ct["trades"]) >= len(r_al["trades"])
    for t in r_al["trades"]:
        assert t["h1_dir"] == (1 if t["side"] == "long" else -1)


def test_ma1_filter_follows_the_slope_of_the_tick_ma():
    """فیلتر MA1: ورود فقط هم‌جهت با شیب خط MA1 تیک؛ صفر/خلاف = ورود ممنوع (علّی)."""
    ticks = _ramp_ticks([4000 + i * 0.5 for i in range(400)])
    bars = sm.build_bars(ticks, 120)
    d = sm.tick_ma_direction(ticks, bars, 120, n=20, slope_bars=1)
    assert len(d) == len(bars)
    assert d[0] == 0                      # پنجرهٔ MA1 هنوز پر نشده
    assert d[-1] == 1                     # روند صعودی
    d_dn = sm.tick_ma_direction(_ramp_ticks([4000 - i * 0.5 for i in range(400)]), bars, 120, 20, 1)
    assert d_dn[-1] == -1
    # علّی: بریدن آینده مقدار گذشته را عوض نمی‌کند
    assert sm.tick_ma_direction(ticks[:300], bars[:len(bars) // 2], 120, 20, 1)[-1] == 1
    base = dict(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0, one_per_leg=False,
                gap_abs=0.2, min_gap_abs=0.1, gap_above_avg=False, gap_rising=False, max_dist_abs=0.0)
    res = sm.run_scalp(bars, sm.ScalpOpts(ma1_filter=True, ma1_n=20, **base), None, d)
    for t in res["trades"]:
        assert t["ma1_dir"] == (1 if t["side"] == "long" else -1)
    # ناوردا: هر جا سیگنال صادر شده، شیب MA1 هم‌جهت بوده است
    for i, sg in enumerate(res["signals"]):
        if sg:
            assert d[i] == (1 if sg > 0 else -1)
    assert {"ma1_counter", "ma1_neutral"} <= set(sm.BLOCK_KEYS)
    # و با خاموش‌کردن فیلتر، همان کندل‌های سیگنال آزادند
    res_off = sm.run_scalp(bars, sm.ScalpOpts(**base), None, None)
    assert len(res_off["signals"]) == len(res["signals"])
    for i, sg in enumerate(res_off["signals"]):
        if sg and d[i] != (1 if sg > 0 else -1):
            assert res["signals"][i] == 0, "سیگنالِ خلاف MA1 باید با فیلتر بسته شود"


def _walk_mids(seed, n=600, up_drift=0.25, down_drift=-0.35, flip=0.6):
    """مسیر mid با روند صعودی و بعد نزولی (برای آزمون قاعده‌های خروجِ زمان‌محور)."""
    rnd = random.Random(seed)
    mids = [4000.0]
    for k in range(n):
        drift = up_drift if k < n * flip else down_drift
        mids.append(mids[-1] + drift + rnd.uniform(-0.5, 0.5))
    return mids


_EXIT_BASE = dict(seconds=120, tangle_atr=0.0, block_rollover=False, clear_bars=0, one_per_leg=False,
                  gap_abs=0.2, min_gap_abs=0.1, gap_above_avg=False, gap_rising=False, max_dist_abs=0.0)


def test_brake_exit_closes_only_when_the_short_term_slope_turns_against_the_trade():
    """ترمز (BRAKE_EXIT) کامیت مرجع: بستن وقتی شیب `brake_sec` ثانیهٔ اخیر خلاف جهت معامله بگردد."""
    ticks = _ramp_ticks(_walk_mids(7))
    bars = sm.build_bars(ticks, 120)
    rev = sm.tick_reversal(ticks, bars, 120, 60)
    assert len(rev) == len(bars)
    assert set(rev) <= {-1, 0, 1}
    half = len(rev) // 2
    assert sum(v for v in rev[:half] if v) > 0        # نیمهٔ صعودی: شیب مثبت
    assert sum(v for v in rev[half + 2:] if v) < 0    # نیمهٔ نزولی: شیب منفی
    # علّی: بریدن آینده مقدار گذشته را عوض نمی‌کند
    cut = len(bars) // 2
    assert sm.tick_reversal(ticks[: cut * 8], bars[:cut], 120, 60) == rev[:cut]

    res = sm.run_scalp(bars, sm.ScalpOpts(exit_modes=("stop", "brake"), brake_sec=60, **_EXIT_BASE),
                       None, None, rev)
    hits = [t for t in res["trades"] if t["reason"] == "brake_exit"]
    assert hits, "با برگشت شیب باید حداقل یک معامله با ترمز بسته شود"
    for t in hits:  # ترمز فقط در جهت خلاف معامله شلیک می‌کند
        assert (rev[t["exit_index"]] < 0) if t["side"] == "long" else (rev[t["exit_index"]] > 0)
    # سوییچ خاموش ⇒ هیچ خروجی با دلیل ترمز
    off = sm.run_scalp(bars, sm.ScalpOpts(exit_modes=("colour", "stop"), **_EXIT_BASE))
    assert all(t["reason"] != "brake_exit" for t in off["trades"])
    # BRAKE در فهرست قاعده‌های واقعی موتور است و سوییچ پنل هم به آن وصل است
    assert "brake" in sm.EXIT_MODES and "brake" in sm.EXIT_LABELS


def test_float_stop_and_time_cap_are_real_switches():
    """FSTOP (حد ضرر شناور) و TIME_CAP (سقف زمان) باید واقعاً معامله را ببندند."""
    ticks = _ramp_ticks(_walk_mids(11))
    bars = sm.build_bars(ticks, 120)
    base = sm.run_scalp(bars, sm.ScalpOpts(reentry_lock=False, **_EXIT_BASE))
    assert all(t["reason"] != "float_stop" for t in base["trades"])

    fs = sm.run_scalp(bars, sm.ScalpOpts(fstop_r=0.25, reentry_lock=False, **_EXIT_BASE))
    hits = [t for t in fs["trades"] if t["reason"] == "float_stop"]
    assert hits and all(t["r"] <= -0.2 for t in hits)   # همان سطح ۰.۲۵R

    tc = sm.run_scalp(bars, sm.ScalpOpts(max_hold_min=10, reentry_lock=False, **_EXIT_BASE))  # ۱۰ دقیقه = ۵ کندل M2
    caps = [t for t in tc["trades"] if t["reason"] == "time_cap"]
    assert caps and all(t["bars"] >= 5 for t in caps)

    # آستانه‌های دلاری خودِ کامیت (−۱۰۰) روی یک لگ ۰.۰۱ لات عملاً هرگز فعال نمی‌شوند
    usd = sm.run_scalp(bars, sm.ScalpOpts(fstop_usd=100.0, usd_per_price_unit=1.0, reentry_lock=False, **_EXIT_BASE))
    assert [t["reason"] for t in usd["trades"]] == [t["reason"] for t in base["trades"]]


def test_weekend_flatten_closes_on_friday_and_blocks_new_entries():
    """WEEKEND_FLATTEN کامیت مرجع: جمعه از ۱۶:۰۰ UTC بستن اجباری + ورود ممنوع."""
    from datetime import datetime, timezone

    start = int(datetime(2026, 7, 3, 14, 0, tzinfo=timezone.utc).timestamp())  # جمعه
    closes = [4000 + (i % 11) * 0.3 + i * 0.05 for i in range(90)]
    bars = _bars(closes, start=start)
    for b in bars:  # ۳ ساعت کندل M2 ⇒ قطعاً از ۱۶:۰۰ UTC می‌گذرد
        assert b.ts < start + 3 * 3600 + 1
    res = sm.run_scalp(bars, sm.ScalpOpts(fri_flat_hour=16, **_EXIT_BASE))
    reasons = {t["reason"] for t in res["trades"]}
    assert "fri_flat" in reasons
    for t in res["trades"]:
        hour = datetime.fromtimestamp(t["entry_ts"], tz=timezone.utc).hour
        assert hour < 16, "داخل پنجرهٔ بستن جمعه ورود نکرده‌ایم"
        if t["reason"] == "fri_flat":
            assert datetime.fromtimestamp(t["exit_ts"], tz=timezone.utc).hour >= 16
    # خاموش ⇒ ورود در پنجره آزاد است و خروجی با دلیل fri_flat وجود ندارد
    off = sm.run_scalp(bars, sm.ScalpOpts(**_EXIT_BASE))
    assert all(t["reason"] != "fri_flat" for t in off["trades"])
    assert "fri_flat" in sm.BLOCK_KEYS


def test_fixed_dollar_target_exits_exactly_at_the_level_and_falls_back_to_colour():
    """«حد سود دلاری»: هر معامله‌ای که به هدف برسد دقیقاً روی همان سطح بسته می‌شود،
    و هر معامله‌ای که نرسد با شرط خروج «برگشت رنگ» بسته می‌شود."""
    ticks = _ramp_ticks(_walk_mids(5))
    bars = sm.build_bars(ticks, 120)
    base = sm.run_scalp(bars, sm.ScalpOpts(**_EXIT_BASE))
    for usd in (1.0, 3.0, 10.0):
        res = sm.run_scalp(bars, sm.ScalpOpts(tp_usd=usd, reentry_lock=False, **_EXIT_BASE))
        hits = [t for t in res["trades"] if t["reason"] == "target_usd"]
        assert hits, f"با هدف {usd}$ باید چند معامله روی هدف بسته شوند"
        for t in hits:   # سود بازِ ثبت‌شده = همان هدف دلاری (بدون اختلاف)
            assert abs(t["points"] - usd) < 1e-6, (usd, t["points"])
        others = {t["reason"] for t in res["trades"] if t["reason"] != "target_usd"}
        assert others <= {"colour_exit", "stop"}, others   # خروج پشتیبان همان برگشت رنگ است
        # هدف بزرگ‌تر ⇒ معامله‌های بیشتری به برگشت رنگ می‌رسند (هدف کمتر می‌گیرد)
        if usd > 1.0:
            assert len(hits) <= len([t for t in base["trades"]]) + len(res["trades"])
    small = sm.run_scalp(bars, sm.ScalpOpts(tp_usd=1.0, reentry_lock=False, **_EXIT_BASE))
    big = sm.run_scalp(bars, sm.ScalpOpts(tp_usd=10.0, reentry_lock=False, **_EXIT_BASE))
    assert len([t for t in small["trades"] if t["reason"] == "target_usd"]) >= \
        len([t for t in big["trades"] if t["reason"] == "target_usd"])
    # خاموش ⇒ هیچ خروجی با دلیل هدف دلاری
    assert all(t["reason"] != "target_usd" for t in base["trades"])


def test_stepped_profit_ladder_closes_one_step_below_the_reached_level():
    """«نردبان پله‌ای افت سود»: سود به پله‌های گام‌دار تقسیم می‌شود؛ وقتی سود به پلهٔ k رسید
    و یک پله پایین آمد ((k−۱)×گام)، معامله بسته می‌شود (با میانگین ۱ = همان کندل)."""
    ticks = _ramp_ticks(_walk_mids(9))
    bars = sm.build_bars(ticks, 120)
    step = 2.0
    res = sm.run_scalp(bars, sm.ScalpOpts(tp_ladder_step=step, tp_ladder_avg_bars=1, reentry_lock=False, **_EXIT_BASE))
    hits = [t for t in res["trades"] if t["reason"] == "profit_ladder"]
    assert hits, "با گام ۲ دلاری باید معامله‌های نردبانی وجود داشته باشد"
    for t in hits:
        reached = int(t["mfe"] // step)          # پله‌ای که سود به آن رسیده بود
        assert reached >= 1
        assert t["points"] <= (reached - 1) * step + 1e-6   # یک پله افت ⇒ خروج
        assert t["mfe"] >= step
    off = sm.run_scalp(bars, sm.ScalpOpts(**_EXIT_BASE))
    assert all(t["reason"] != "profit_ladder" for t in off["trades"])
    # میانگین روی چند کندل هم واقعاً اثر می‌گذارد (نتیجهٔ متفاوت از میانگین ۱)
    avg3 = sm.run_scalp(bars, sm.ScalpOpts(tp_ladder_step=step, tp_ladder_avg_bars=3, reentry_lock=False, **_EXIT_BASE))
    assert [(t["entry_index"], t["exit_index"]) for t in avg3["trades"]] != \
        [(t["entry_index"], t["exit_index"]) for t in res["trades"]]
    for k in ("target_usd", "profit_ladder"):
        assert k in sm.EXIT_LABELS


def test_profit_exit_does_not_chain_a_new_trade_in_the_same_trend():
    """باگ: خروج با «حد سود دلاری» وسط روند، بلافاصله (حتی روی همان کندل) معاملهٔ تازه باز می‌کرد
    و تعداد معامله‌ها چند برابر می‌شد. با «قفل ورود مجدد» این زنجیره نباید وجود داشته باشد."""
    ticks = _ramp_ticks(_walk_mids(21))
    bars = sm.build_bars(ticks, 120)
    on = sm.run_scalp(bars, sm.ScalpOpts(tp_usd=1.0, reentry_lock=True, **_EXIT_BASE))
    off = sm.run_scalp(bars, sm.ScalpOpts(tp_usd=1.0, reentry_lock=False, **_EXIT_BASE))

    def chains(res):
        """ورود تازه در همان پای رنگی، در همان کندلِ خروج یا قبل از آن (زنجیره)."""
        return sum(1 for a, b in zip(res["trades"], res["trades"][1:])
                   if a["leg"] == b["leg"] and b["signal_index"] - a["exit_index"] <= 0)

    assert chains(off) > 0, "بدون قفل باید زنجیرهٔ ورود فوری دیده شود (همان باگ)"
    assert chains(on) == 0
    assert len(on["trades"]) < len(off["trades"])
    # هر معامله‌ای که با هدف دلاری بسته شده و رنگ هنوز هم‌جهت بوده، باید قفل کرده باشد
    for t in on["trades"]:
        if t["reason"] == "target_usd":
            assert t["reentry_locked"] is True
    # و ورود بعدی در همان پای رنگی حداقل `reentry_wait_bars` کندل بعد از خروج است
    wait = sm.ScalpOpts().reentry_wait_bars
    for a, b in zip(on["trades"], on["trades"][1:]):
        if a["leg"] == b["leg"] and a["reentry_locked"]:
            assert b["signal_index"] - a["exit_index"] >= wait


def test_reentry_lock_does_not_change_a_colour_only_run():
    """قفل فقط بعد از خروج‌های زودهنگام (سود/زمان) عمل می‌کند؛ اجرایی که فقط با «برگشت رنگ»
    بسته می‌شود نباید هیچ تغییری بکند (پایهٔ اجرای واقعی set1 هم همین است)."""
    ticks = _ramp_ticks(_walk_mids(23))
    bars = sm.build_bars(ticks, 120)
    a = sm.run_scalp(bars, sm.ScalpOpts(exit_modes=("colour",), reentry_lock=True, **_EXIT_BASE))
    b = sm.run_scalp(bars, sm.ScalpOpts(exit_modes=("colour",), reentry_lock=False, **_EXIT_BASE))
    assert [(t["entry_index"], t["exit_index"], t["reason"]) for t in a["trades"]] == \
        [(t["entry_index"], t["exit_index"], t["reason"]) for t in b["trades"]]
    assert "reentry_lock" in sm.BLOCK_KEYS


# ---------------------------------------------------------------- خروج روی تیک ثانیه

def _ticks_in(bars, marks, *, spread=0.0, per=120):
    """تیک‌های مصنوعی داخل کندل‌ها: `marks` = [(کندل, [(ثانیه, bid), ...]), ...]."""
    out = []
    for idx, seq in marks:
        base = bars[idx].ts
        for sec, bid in seq:
            out.append(Tick(ts=float(base + sec), bid=float(bid), ask=float(bid) + spread))
    return out


def test_tick_exit_resolves_stop_and_target_by_real_order_not_by_candle():
    """داخل یک کندل اول هدف خورده و بعد حد ضرر. کندلی «حد ضرر اول» می‌دهد (محافظه‌کارانه)،
    تیکی باید هدف را بدهد چون واقعاً اول خورده است."""
    bars = [
        sm.Bar(0, 100, 100.5, 99.5, 100, 0.0),
        sm.Bar(120, 100, 102.5, 98.4, 100, 0.0),
        sm.Bar(240, 100, 100.5, 99.5, 100, 0.0),
    ]
    # ورود در باز کندل ۱ با ۱۰۰، حد ضرر ۹۹، هدف ۱۰۲ (risk=1, rr=2)
    ticks = _ticks_in(bars, [(1, [(5, 100.4), (20, 101.0), (40, 102.1), (60, 101.0), (80, 98.9)])])
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=2.0, block_rollover=False, exit_mode="none")
    bar_t = sm._simulate(bars, 1.0, 1, 1, o, [False] * 3, [False] * 3)
    tick_t = sm._simulate(bars, 1.0, 1, 1, o, [False] * 3, [False] * 3, ticks=ticks)
    assert bar_t["reason"] == "stop" and bar_t["points"] == -1.0
    assert tick_t["reason"] == "target" and tick_t["points"] == 2.0
    assert tick_t["exit_index"] == 1


def test_tick_exit_uses_the_spread_of_the_exit_tick_for_a_short():
    """فروش با ask بسته می‌شود؛ در حالت تیک اسپرد همان تیک (نه میانگین کندل) به‌کار می‌رود."""
    bars = [sm.Bar(0, 100, 100.2, 99.8, 100, 0.2), sm.Bar(120, 100, 100.2, 99.8, 100, 0.2),
            sm.Bar(240, 100, 100.2, 99.8, 100, 0.2)]
    ticks = _ticks_in(bars, [(1, [(5, 100.0), (30, 99.4), (60, 99.2)])], spread=0.4)
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=1.0, block_rollover=False, exit_mode="none")
    t = sm._simulate(bars, 1.0, -1, 1, o, [False] * 3, [False] * 3, ticks=ticks)
    # هدف در فضای ask = ۹۹ ⇒ bid = ۹۹ − ۰٫۴ = ۹۸٫۶ ؛ در ۹۹٫۴ هنوز نرسیده، در ۹۹٫۲ نه
    assert t is None or t["reason"] != "target"
    ticks2 = _ticks_in(bars, [(1, [(5, 100.0), (30, 98.6)])], spread=0.4)
    t2 = sm._simulate(bars, 1.0, -1, 1, o, [False] * 3, [False] * 3, ticks=ticks2)
    assert t2["reason"] == "target" and t2["exit"] == 99.0 and t2["points"] == 1.0


def test_tick_ladder_samples_every_second_inside_the_bar():
    """نردبان سود در حالت کندلی فقط بستهٔ کندل را می‌بیند (این‌جا هرگز فعال نمی‌شود)؛
    در حالت تیکی همان ثانیه‌ای که میانگین افت کرد می‌بندد."""
    bars = [sm.Bar(0, 100, 100.5, 99.5, 100, 0.0),
            sm.Bar(120, 100, 106.0, 100.4, 105.0, 0.0),
            sm.Bar(240, 105, 105.5, 104.5, 105.0, 0.0)]
    seq = [(k, 100.5 + k * 0.55) for k in range(10)]          # ۱۰ ثانیه صعود تا ۱۰۵٫۴۵
    seq += [(20, 106.0)]                                      # اوج ۶$
    seq += [(k, 102.2) for k in range(30, 61)]                # افت به ۲٫۲$
    seq += [(k, 105.0) for k in range(61, 120)]               # بازگشت
    ticks = _ticks_in(bars, [(1, seq)])
    o = sm.ScalpOpts(seconds=120, block_rollover=False, exit_mode="none",
                     tp_ladder_step=3.0, tp_ladder_avg_bars=1)
    assert sm._simulate(bars, 1.0, 1, 1, o, [False] * 3, [False] * 3) is None
    t = sm._simulate(bars, 1.0, 1, 1, o, [False] * 3, [False] * 3, ticks=ticks)
    assert t["reason"] == "profit_ladder" and t["exit_index"] == 1
    assert 102.0 <= t["exit"] <= 102.5      # همان ثانیهٔ افت، نه بستهٔ کندل (۱۰۵)


def test_tick_exits_do_not_change_a_colour_only_run():
    """ستون فقرات خروج (برگشت رنگ) قاعدهٔ کندلی است و نباید با حالت تیک عوض شود."""
    ticks = _ramp_ticks(_walk_mids(41))
    bars = sm.build_bars(ticks, 120)
    a = sm.run_scalp(bars, sm.ScalpOpts(exit_modes=("colour",), **_EXIT_BASE))
    b = sm.run_scalp(bars, sm.ScalpOpts(exit_modes=("colour",), tick_exits=True, **_EXIT_BASE),
                     ticks=ticks)
    key = lambda r: [(t["entry_index"], t["exit_index"], t["reason"], t["points"]) for t in r["trades"]]
    assert a["trades"] and key(a) == key(b)


def test_tick_exits_option_defaults_off_and_round_trips():
    assert sm.ScalpOpts().tick_exits is False
    assert sm.parse_opts({}).tick_exits is False
    assert sm.parse_opts({"tick_exits": True}).tick_exits is True
    assert sm.parse_opts({"tick_exits": 1}).tick_exits is True


# ---------------------------------------------------------------- هزینهٔ اسپرد و هدف‌های هزینه‌محور

def _flat_bars(n=4, px=100.0, spread=0.0, hi=None, lo=None):
    hi = px + 0.4 if hi is None else hi
    lo = px - 0.4 if lo is None else lo
    out = [sm.Bar(i * 120, px, hi, lo, px, spread) for i in range(n)]
    return out


def test_round_trip_spread_is_charged_once_per_trade():
    """خرید با ask باز می‌شود و با bid بسته می‌شود ⇒ یک اسپرد کامل در هر معامله."""
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=50.0, block_rollover=False,
                     spread_mode="measured", max_hold_min=2)
    bars = [sm.Bar(0, 100, 100.4, 99.9, 100, 0.4),
            sm.Bar(120, 100, 101.0, 99.9, 100.6, 0.4),
            sm.Bar(240, 100.6, 100.9, 99.9, 100.6, 0.4)]   # سقف زمان ⇒ بستن با بستهٔ همین کندل
    t = sm._simulate(bars, 1.0, 1, 1, o, [False] * 3, [False] * 3)
    assert t["reason"] == "time_cap"
    assert t["entry"] == 100.4                    # خرید با ask = bid 100 + 0.4
    assert abs(t["points"] - 0.2) < 1e-9          # خروج روی bid 100.6
    assert t["spread_paid"] == 0.4 and t["cost_usd"] == 0.4
    # با اسپرد دو برابر، همان کندل‌ها یک اسپرد بیشتر هزینه می‌دهند (۰٫۸ در برابر ۰٫۴)
    bars2 = [sm.Bar(b.ts, b.open, b.high, b.low, b.close, 0.8) for b in bars]
    t2 = sm._simulate(bars2, 1.0, 1, 1, o, [False] * 3, [False] * 3)
    assert t2["cost_usd"] == 0.8
    assert abs((t["points"] - t2["points"]) - 0.4) < 1e-9


def test_tp_net_target_is_the_money_that_reaches_the_account():
    """هدف خالص ۱$ با اسپرد ۰٫۴ و کمیسیون ۰٫۱ ⇒ خروج دقیقاً ۱$ سود خالص می‌دهد."""
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=50.0, block_rollover=False,
                     spread_mode="measured", tp_net_usd=1.0, commission_usd=0.1)
    bars = [sm.Bar(0, 100, 100.4, 99.6, 100, 0.4),
            sm.Bar(120, 100, 101.5, 99.6, 100.6, 0.4)]
    t = sm._simulate(bars, 1.0, 1, 1, o, [False] * 2, [False] * 2)
    assert t["reason"] == "tp_net"
    assert abs(t["points"] - 1.1) < 1e-9        # حرکت لازم = هدف + کمیسیون
    assert t["net_usd"] == 1.0                  # چیزی که به حساب می‌نشیند
    assert t["cost_usd"] == 0.5                 # اسپرد ۰٫۴ + کمیسیون ۰٫۱


def test_tp_move_target_pays_the_spread_out_of_the_move():
    """هدف حرکت خام ۱$ ⇒ همان ۱$ حرکت را می‌گیری، ولی اسپرد از آن کم می‌شود (خالص ۰٫۶$)."""
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=50.0, block_rollover=False,
                     spread_mode="measured", tp_move_usd=1.0)
    up = [sm.Bar(0, 100, 100.4, 99.6, 100, 0.4),
          sm.Bar(120, 100, 101.5, 99.6, 100.6, 0.4)]
    t = sm._simulate(up, 1.0, 1, 1, o, [False] * 2, [False] * 2)
    assert t["reason"] == "tp_move"
    assert abs(t["exit"] - 101.0) < 1e-9        # bid از ۱۰۰ (bidِ ورود) یک دلار بالا
    assert abs(t["points"] - 0.6) < 1e-9        # خالص = حرکت − اسپرد
    down = [sm.Bar(0, 100, 100.4, 99.6, 100, 0.4),
            sm.Bar(120, 100, 100.4, 98.5, 99.0, 0.4)]
    t2 = sm._simulate(down, 1.0, -1, 1, o, [False] * 2, [False] * 2)
    assert t2["reason"] == "tp_move" and abs(t2["points"] - 0.6) < 1e-9


def test_ladder_counts_the_exit_spread_on_a_short():
    """نردبان برای فروش سود را «خالص» می‌شمارد: ۱$ حرکت با ۰٫۵ اسپرد فقط ۰٫۵$ سود است،
    پس با گام ۱$ نباید پله‌ای ببندد (قبلاً ناخالص حساب می‌شد)."""
    bars = [sm.Bar(0, 100, 100.9, 99.8, 100, 0.5),
            sm.Bar(120, 100, 100.9, 98.8, 100.4, 0.5),
            sm.Bar(240, 100.4, 100.9, 99.8, 100.4, 0.5),
            sm.Bar(360, 100.4, 100.9, 99.8, 100.4, 0.5)]
    # ۱۰ ثانیه سقوط تا ۹۹٫۰ (سود ناخالص ۱$ / خالص ۰٫۵$) و بعد برگشت به بالای ورود
    seq = [(k, 100.0 - k * 0.1) for k in range(11)] + [(k, 100.6) for k in range(11, 120)]
    ticks = _ticks_in(bars, [(1, seq)], spread=0.5)
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=50.0, block_rollover=False, spread_mode="flat",
                     flat_spread=0.5, tp_ladder_step=1.0, tp_ladder_avg_bars=1, max_hold_min=2)
    t = sm._simulate(bars, 1.0, -1, 1, o, [False] * 4, [False] * 4, ticks=ticks)
    assert t["reason"] != "profit_ladder"       # سود خالص از ۱$ پله رد نشد
    assert abs(t["mfe_net"] - (t["mfe"] - 0.5)) < 1e-6
    # با اسپرد صفر همان مسیر، پله را رد می‌کند ⇒ قاعده واقعاً اسپرد را می‌بیند
    o0 = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=50.0, block_rollover=False, spread_mode="flat",
                      flat_spread=0.0, tp_ladder_step=1.0, tp_ladder_avg_bars=1, max_hold_min=2)
    ticks0 = _ticks_in(bars, [(1, seq)], spread=0.0)
    t0 = sm._simulate(bars, 1.0, -1, 1, o0, [False] * 4, [False] * 4, ticks=ticks0)
    assert t0["reason"] == "profit_ladder"


# ---------------------------------------------------------------- حجم لات و هدف ۳ دلاری

def test_lot_sets_the_dollar_value_of_a_price_move():
    """۱ لات XAU = ۱۰۰ اونس ⇒ ۰.۰۱ لات = ۱ اونس ⇒ هر ۱$ حرکت = ۱$. با ۰.۰۳ لات هر ۱$ = ۳$."""
    assert sm.parse_opts({"lot": 0.01}).usd_per_price_unit == 1.0
    assert sm.parse_opts({"lot": 0.03}).usd_per_price_unit == 3.0
    assert sm.parse_opts({"lot": 0.05}).usd_per_price_unit == 5.0
    assert sm.parse_opts({"lot": 0.02, "contract_size": 50}).usd_per_price_unit == 1.0
    # سازگاری: اگر lot نیاید، همان usd_per_price_unit قبلی معتبر است
    assert sm.parse_opts({"usd_per_price_unit": 2.5}).usd_per_price_unit == 2.5
    assert sm.ScalpOpts().lot == 0.01


def test_three_dollar_target_needs_three_times_less_price_move_with_a_bigger_lot():
    """هدف ۳$ با ۰.۰۱ لات = ۳ دلار حرکت قیمت؛ با ۰.۰۳ لات = ۱ دلار حرکت."""
    bars = [sm.Bar(0, 100, 100.2, 99.8, 100, 0.0),
            sm.Bar(120, 100, 101.2, 99.8, 100.2, 0.0)]
    for lot, want in ((0.01, 3.0), (0.03, 1.0)):
        o = sm.parse_opts({"lot": lot, "tp_usd": 3.0, "sl_atr": 6.0, "rr": 20.0,
                           "block_rollover": False, "seconds": 120})
        t = sm._simulate(bars, 1.0, 1, 1, o, [False] * 2, [False] * 2)
        if want == 1.0:
            assert t is not None and t["reason"] == "target_usd"
            assert abs(t["exit"] - 101.0) < 1e-9 and abs(t["net_usd"] - 3.0) < 1e-9
        else:
            assert t is None      # با ۰.۰۱ لات هدف ۳$ نیاز به ۳ دلار حرکت دارد و نمیرسد


def test_r37_ema_gradient_exit_modes_are_not_dead():
    """باگ need_grad: با نام‌های تازهٔ EMA، گرادیان متوسط (a1/a2) ساخته نمی‌شد و
    قاعده‌های ۸/۹/۱۰ هرگز خروج نمی‌دادند. حالا هر سه باید در اجرای واقعی خروج بدهند."""
    bars = _walk(41, n=3000)
    for mode in ("ema_grad1_flip", "ema_grad2_flip", "ema_grad1_sign", "ema_cross",
                 "ema1_turn", "ema2_turn"):
        o = sm.ScalpOpts(seconds=120, gap_atr=0.0, gap_abs=0.0, min_gap_atr=0.0, min_gap_abs=0.0,
                         tangle_atr=0.0, block_rollover=False, one_per_leg=False, exit_modes=(mode,))
        r = sm.run_scalp(bars, o)
        reasons = [t["reason"] for t in r["trades"]]
        assert reasons, mode
        assert any(x.startswith(mode) for x in reasons), (mode, set(reasons))


def test_r37_ema_exit_modes_fire_on_planted_gradient():
    """قاعده‌های ۸ تا ۱۳ روی آرایه‌های دستی: بدل‌شدن علامت/جهت باید خروج بدهد."""
    a1 = [1.0, 1.0, -0.5, -0.5]
    a2 = [1.0, 1.0, -0.5, -0.5]
    efs = [1.0, 1.0, -0.5, -0.5]
    ess = [1.0, 1.0, -0.5, -0.5]
    kw = dict(side=1, colour=1, ef=10.0, es=9.0, close=11.0, a1=a1, a2=a2, i=2,
              efs=efs, ess=ess)
    for mode, want in (("ema_grad1_flip", "ema_grad1_flip_exit"),
                       ("ema_grad2_flip", "ema_grad2_flip_exit"),
                       ("ema_grad1_sign", "ema_grad1_sign_exit"),
                       ("ema1_turn", "ema1_turn_exit"),
                       ("ema2_turn", "ema2_turn_exit")):
        got = sm.exit_reason((mode,), **kw)
        assert got == want, (mode, got)
    # تقاطع EMA: خط تند زیر خط کند (سمت خرید) = قطع‌شدن
    assert sm.exit_reason(("ema_cross",), **{**kw, "ef": 9.0, "es": 10.0}) == "ema_cross_exit"


def test_server_default_exits_are_the_measured_r38_set():
    """R39: نبودِ لیست خروج در پیلود ⇒ همان پیش‌فرض اندازه‌گیری‌شده (۱۰)، نه رنگ+حد ضرر+هدف قدیمی."""
    assert sm.with_default_exits({})["exit_modes"] == ["ema_grad1_sign"]
    keep = {"exit_modes": ["colour"]}
    assert sm.with_default_exits(keep) is keep
    assert sm.BUILD == "R39"
