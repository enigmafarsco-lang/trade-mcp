"""R62: هیچ اثری از «موتور خالص» و «زوج دم» در آمار/جدول‌های اپ نباشد — فقط آمار معاملات بسته‌شده.

دستور صریح کاربر: «هیچی نباید از موتور خالص و دم توی جداول و آمار و تمام نوشته‌های کل این اپ بیاد؛
فقط آمار معاملات بسته‌شده، بدون شمارش دوباره.»
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_motor as sm  # noqa: E402

HTML = (ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html").read_text(encoding="utf-8")
MOTOR = (ROOT / "src" / "trade_mcp" / "scalp_motor.py").read_text(encoding="utf-8")


def _func(name: str) -> str:
    i = HTML.index(f"function {name}(")
    j = HTML.index("\nfunction ", i + 10)
    return HTML[i:j]


RESULT_FUNCS = ["scRender", "renderCards", "renderTables", "scTradeCells", "scTradeTableHTML",
                "renderScTabs"]


def test_no_engine_or_tail_words_in_result_functions():
    for fn in RESULT_FUNCS:
        body = _func(fn)
        # «موتور اسکالپ» نام خودِ تب/دکمه است و اشکالی ندارد؛ منظور تفکیک آماری است
        for bad in ("زوج دم", "لگ موتور", "موتور +", "اصل زوج", "پای رنگی", "میانگین R",
                    "tail_pair_role", "نقش", "avg_r", "entries_per_leg", "engine_trades",
                    "tail_pair_trades", "شناور"):
            assert bad not in body, f"{fn}: «{bad}» هنوز هست"


def test_tail_pair_panel_and_role_column_are_gone():
    for gone in ("scTailWrap", "scTailSummaryTop", "scTailTable", "scTailRender", "'نقش'"):
        assert gone not in HTML, gone


def test_strip_is_complete_closed_trade_block():
    body = _func("scRender")
    for needle in ("آمار معاملات بسته‌شده", "معامله", "برد ", "باخت ", "خالص", "سود ",
                   "ضرر", "ضریب سود", "بیشترین افت", "خرید/فروش", "میانگین کندل"):
        assert needle in body, needle
    # Open/floating rows are not reported as a second statistics block.
    assert "معاملهٔ باز در پایان داده" not in body
    assert "شناور" not in body
    assert "آمار معاملات بسته‌شده" in body


def test_cards_are_closed_trade_only():
    body = _func("renderCards")
    for label in ("معامله", "برد / باخت", "نرخ برد", "خالص ($)", "سود کلی ($)", "ضرر ($)",
                  "میانگین برد ($)", "میانگین باخت ($)", "ضریب سود", "بیشترین افت ($)"):
        assert label in body, label


def test_report_text_has_no_r_or_leg_wording():
    s = {"trades": 3, "longs": 2, "shorts": 1, "wins": 2, "losses": 1, "win_rate": 66.7,
         "net_points": 12.5, "gross_profit": 20.0, "gross_loss": 7.5, "profit_factor": 2.67,
         "max_drawdown_points": 5.0, "avg_r": -0.06, "r_n": 2, "legs": 654,
         "entries_per_leg": 0.35, "avg_gap_atr": 3.09}
    txt = "\n".join(sm.build_report([{"x": 1}], s))
    assert "آمار معاملات بسته‌شده" in txt
    for bad in ("میانگین R", "پای رنگی", "معامله در هر پای", "زوج"):
        assert bad not in txt, bad


def test_reason_label_for_pair_exit_is_neutral():
    assert "زوج دم'" not in HTML          # هیچ برچسب دلیلی به نام زوج دم نمانده
    assert "tail_pair:'خروج در تقاطع'" in HTML


def test_no_duplicate_net_sources_in_api():
    assert "net_engine_usd" not in MOTOR and "net_pair_legs_usd" not in MOTOR
    assert "net_engine_usd" not in HTML and "net_pair_legs_usd" not in HTML


def test_only_one_stats_block_in_scalp_strip():
    body = _func("scRender")
    assert body.count("summaryStrip") == 1          # فقط یک نوار آمار
    assert body.count("آمار") == 1
