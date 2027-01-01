"""R60: تفکیک «خالص» به سهم لگ‌های موتور و لگ‌های زوج دم + استقلال کامل سبد از زوج دم.

سؤال کاربر: «سبد خالص» یعنی سبد بدون معاملهٔ آخر (زوج دم)؟ — پاسخ: سبد هیچ‌وقت زوج دم
را در خود ندارد؛ و ستون اسکالپ باید خودش بگوید چقدرش موتور است و چقدرش زوج دم.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trade_mcp import scalp_motor as sm  # noqa: E402

HTML = (Path(__file__).resolve().parents[1] / "src" / "trade_mcp" / "web" / "candle_replay.html"
        ).read_text(encoding="utf-8")


def _trade(i: int, pts: float, role: str | None = None) -> dict:
    t = {"entry_ts": 1000 + i, "exit_ts": 1100 + i, "entry": 2000.0, "exit": 2000.0 + pts,
         "side": "long", "lot": 0.01, "points": pts, "price_points": pts,
         "usd": round(pts, 2), "r": None, "bars": 1, "hour_utc": 1,
         "reason": "ma_cross", "sl": None, "tp": None, "signal_ts": 1000 + i,
         "entry_index": i, "exit_index": i + 1, "leg": 1, "reentry_locked": False,
         "net_usd": round(pts, 2)}
    if role:
        t["tail_pair_role"] = role
    return t


def _res(trades: list[dict]) -> dict:
    return {"trades": trades, "summary": sm.summarize(trades), "by_hour": {}, "by_reason": {},
            "by_side": {}, "report": [], "leg": [1], "signals": [], "open_signal": None,
            "ema_fast": [], "ema_slow": [], "colour": [], "atr": []}


def _opts():
    return sm.parse_opts({"lot": 0.01, "seconds": 120})


def test_merge_splits_net_between_engine_and_pair_legs():
    pairs = {"pairs": [{"reason": "ma_cross", "legs": [
        {"role": "اصل", "trade_index": 0, "usd": 10.0, "lot": 0.01,
         "entry_ts": 1000, "exit_ts": 1200, "entry": 2000.0, "exit": 2010.0, "side": "long"},
        {"role": "زوج", "usd": 25.0, "lot": 0.11,
         "entry_ts": 1000, "exit_ts": 1200, "entry": 2000.0, "exit": 2002.27, "side": "long"},
    ]}]}
    res = _res([_trade(0, 10.0), _trade(1, -4.0)])
    m = sm.merge_tail_pairs(res, pairs, _opts(), keep_engine_exit=True)
    s = m["summary"]
    assert s["engine_trades"] == 2 and s["tail_pair_trades"] == 1
    assert s["net_engine_usd"] == 6.0          # 10 − 4 (لگ اصل خروج موتور را نگه می‌دارد)
    assert s["net_pair_legs_usd"] == 25.0      # فقط لگ زوج
    assert abs((s["net_engine_usd"] + s["net_pair_legs_usd"]) - s["net_usd"]) <= 0.02


def test_open_pairs_stay_out_of_both_parts():
    pairs = {"pairs": [{"reason": "open_end", "legs": [
        {"role": "اصل", "trade_index": 1, "usd": -50.0, "lot": 0.01,
         "entry_ts": 1001, "exit_ts": 1200, "entry": 2000.0, "exit": 1990.0, "side": "long"},
        {"role": "زوج", "usd": 80.0, "lot": 0.11,
         "entry_ts": 1001, "exit_ts": 1200, "entry": 2000.0, "exit": 2007.0, "side": "long"},
    ]}]}
    res = _res([_trade(0, 10.0), _trade(1, -4.0)])
    m = sm.merge_tail_pairs(res, pairs, _opts(), keep_engine_exit=True)
    s = m["summary"]
    assert s["tail_pairs_open"] == 1 and s["tail_pair_trades"] == 0
    assert s["net_pair_legs_usd"] == 0.0
    assert s["net_engine_usd"] == 6.0          # لگ اصلِ زوج باز هم دست‌نخورده و داخل حساب خودش


def test_payload_without_tail_pair_reports_all_engine():
    # بدون زوج دم، تفکیک باید «همه موتور، صفر زوج» باشد.
    src = (Path(__file__).resolve().parents[1] / "src/trade_mcp/scalp_motor.py").read_text(encoding="utf-8")
    assert 'view["summary"]["net_engine_usd"]' in src
    assert 'view["summary"]["net_pair_legs_usd"] = 0.0' in src
    assert "net_pair_legs_usd" in HTML


def test_page_shows_decomposition_text():
    assert "تفکیک خالص" in HTML
    assert "لگ موتور/اصل" in HTML and "لگ زوج دم" in HTML
    assert "const PAGE_BUILD='R60';" in HTML
    # تفکیک باید داخل شاخهٔ «زوج دم روشن» باشد، نه در حالت خاموش
    m = re.search(r"tpOn\?`[^;]*?تفکیک خالص", HTML, re.S)
    assert m, "تفکیک خالص باید در شاخهٔ tpOn نوشته شود"


def test_basket_summary_is_independent_of_tail_pair_settings():
    # در run_payload، بلوک سبد از run موتور ساخته می‌شود، نه از merged
    src = (Path(__file__).resolve().parents[1] / "src/trade_mcp/scalp_motor.py").read_text(encoding="utf-8")
    assert '"trades": view["trades"][-5000:]' in src
    assert re.search(r"run_basket\([^)]*run=run_b", src, re.S), "سبد باید از run موتور تغذیه شود"
