"""R61: آمار فقط از معاملات بسته‌شده — یک عدد، بدون تفکیک موتور/زوج دم و بدون هیچ جمع دوباره.

درخواست کاربر: «زوج دم و موتور خالص نباید توی آمار اصلاً بیاد؛ معاملات بسته‌شده و تمام‌شده
سود/ضرر و آمارش کامل در اپ نوشته شود؛ هیچ چیزی دوبار حساب نشود.»
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_basket as sb  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402

HTML = (ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html").read_text(encoding="utf-8")
MOTOR = (ROOT / "src" / "trade_mcp" / "scalp_motor.py").read_text(encoding="utf-8")


# ---------- ۱) هیچ تفکیک اضافه‌ای در آمار نیست ----------
def test_no_engine_vs_tail_pair_split_anywhere():
    for bad in ("تفکیک خالص", "net_engine_usd", "net_pair_legs_usd", "لگ موتور/اصل"):
        assert bad not in HTML, bad
        assert bad not in MOTOR, bad


def test_strip_is_one_closed_trades_stat_block():
    body = re.search(r"function scRender\(extra\)\{(.*?)\n  renderCards", HTML, re.S)
    assert body, "تابع scRender پیدا نشد"
    first = body.group(1)
    assert "آمار معاملات بسته‌شده" in first
    # همان چند عدد که کاربر خواست: تعداد، برد/باخت، خالص، سود، ضرر، ضریب سود
    for needle in ("معامله", "برد ", "باخت ", "خالص", "سود ", "ضرر", "ضریب سود"):
        assert needle in first, needle
    # و هیچ اسمی از موتور/زوج به‌عنوان دستهٔ آماری نباشد
    assert "موتور +" not in first and "لگ زوج" not in first


def test_cards_show_full_closed_trade_stats():
    body = re.search(r"function renderCards\(s\)\{(.*?)\n\}", HTML, re.S).group(1)
    for label in ("برد / باخت", "سود کلی ($)", "ضرر ($)", "میانگین برد ($)", "میانگین باخت ($)",
                  "ضریب سود", "بیشترین افت ($)", "نرخ برد"):
        assert label in body, label


def test_tail_pair_panel_has_no_separate_money_total():
    body = re.search(r"function scTailRender\(tp\)\{(.*?)\n\}", HTML, re.S).group(1)
    assert "سود محقق" not in body
    assert "فهرست شناسایی" in body
    assert "جمع جداگانه‌ای ساخته نمی‌شود" in body


# ---------- ۲) هیچ معامله‌ای دوبار شمرده نمی‌شود ----------
def _trade(i: int, pts: float, role: str | None = None) -> dict:
    t = {"entry_ts": 1000 + i, "exit_ts": 1100 + i, "entry": 2000.0, "exit": 2000.0 + pts,
         "side": "long", "lot": 0.01, "points": pts, "price_points": pts,
         "usd": round(pts, 2), "r": None, "bars": 1, "hour_utc": 1, "reason": "ma_cross",
         "sl": None, "tp": None, "signal_ts": 1000 + i, "entry_index": i, "exit_index": i + 1,
         "leg": 1, "reentry_locked": False, "net_usd": round(pts, 2)}
    if role:
        t["tail_pair_role"] = role
    return t


def _res(trades: list[dict]) -> dict:
    return {"trades": trades, "summary": sm.summarize(trades), "by_hour": {}, "by_reason": {},
            "by_side": {}, "report": [], "leg": [1], "signals": [], "open_signal": None,
            "ema_fast": [], "ema_slow": [], "colour": [], "atr": []}


def test_merged_total_equals_sum_of_rows_exactly_once():
    """جمع کل = جمع همان ردیف‌هایی که در فهرست هستند (هر ردیف یک‌بار)."""
    pairs = {"pairs": [
        {"reason": "ma_cross", "legs": [
            {"role": "اصل", "trade_index": 0, "usd": 10.0, "lot": 0.01, "entry_ts": 1000,
             "exit_ts": 1200, "entry": 2000.0, "exit": 2010.0, "side": "long"},
            {"role": "زوج", "usd": 25.0, "lot": 0.11, "entry_ts": 1000, "exit_ts": 1200,
             "entry": 2000.0, "exit": 2002.27, "side": "long"}]},
    ]}
    res = _res([_trade(0, 10.0), _trade(1, -4.0)])
    m = sm.merge_tail_pairs(res, pairs, sm.parse_opts({"lot": 0.01, "seconds": 120}), keep_engine_exit=True)
    s = m["summary"]
    assert s["trades"] == len(m["trades"]) == 3
    assert round(sum(float(t["points"]) for t in m["trades"]), 4) == s["net_points"]
    # هیچ ردیفی دو بار در فهرست نیست (کلید یکتا)
    keys = [(t["entry_ts"], t["exit_ts"], t["side"], t["lot"]) for t in m["trades"]]
    assert len(keys) == len(set(keys))


def test_open_pair_and_open_signal_never_enter_stats():
    pairs = {"pairs": [{"reason": "open_end", "legs": [
        {"role": "اصل", "trade_index": 1, "usd": -50.0, "lot": 0.01, "entry_ts": 1001,
         "exit_ts": 1200, "entry": 2000.0, "exit": 1990.0, "side": "long"},
        {"role": "زوج", "usd": 80.0, "lot": 0.11, "entry_ts": 1001, "exit_ts": 1200,
         "entry": 2000.0, "exit": 2007.0, "side": "long"}]}]}
    res = _res([_trade(0, 10.0), _trade(1, -4.0)])
    m = sm.merge_tail_pairs(res, pairs, sm.parse_opts({"lot": 0.01, "seconds": 120}), keep_engine_exit=True)
    s = m["summary"]
    assert s["trades"] == 2 and s["tail_pair_trades"] == 0
    assert s["net_points"] == 6.0          # ۱۰ − ۴ : لگ زوجِ باز اصلاً نیامده
    assert s["tail_pairs_open"] == 1


def _bk(usd: float, reason: str = "ema_grad1_flip") -> dict:
    return {"usd": usd, "gross_usd": usd + 1.0, "n_legs": 2, "spread_usd": 1.0, "lots_total": 0.03,
            "bars": 5, "reason": reason, "entry_ts": 1_700_000_000, "exit_ts": 1_700_000_600,
            "side": "buy"}


def test_basket_total_is_sum_of_closed_baskets_only():
    rows = [_bk(120.0), _bk(-40.0), _bk(15.0), _bk(999.0, "open_end")]
    s = sb.basket_summary({"baskets": rows})
    assert s["baskets"] == 3 and s["open_baskets"] == 1
    assert round(s["net_usd"], 2) == 95.0            # ۱۲۰ − ۴۰ + ۱۵
    assert round(sum(r["usd"] for r in rows if r["reason"] != "open_end"), 2) == round(s["net_usd"], 2)
    assert s["wins"] == 2 and s["losses"] == 1
