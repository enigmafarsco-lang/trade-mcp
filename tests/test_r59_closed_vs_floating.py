# -*- coding: utf-8 -*-
"""R59 — آمار ماه = جمع معاملاتِ **بسته‌شده**؛ سود/زیان شناورِ سبد باز در آن حساب نمی‌شود.

قبل: سبدی که تا آخر دادهٔ انتخابی باز مانده بود (`open_end`) با سود/زیان شناورِ لحظهٔ آخر
داخل «خالص»، «برد/باخت»، «PF» و جدول ماهانه می‌آمد ⇒ آمار ماه با یک معاملهٔ ناتمام باد می‌کرد.
الان: `net_usd` = محقق (فقط بسته‌ها) و شناور جدا گزارش می‌شود (`open_usd` / `open_baskets`).
"""
import os

import pytest

from trade_mcp import scalp_basket as sb
from trade_mcp import scalp_motor as sm

HTML_PATH = os.path.join(os.path.dirname(__file__), "..", "src", "trade_mcp", "web", "candle_replay.html")
with open(HTML_PATH, encoding="utf-8") as fh:
    HTML = fh.read()


def _bk(usd, reason, n_legs=2, bars=4, crossed=False):
    return {"side": "long", "leg": 1, "spread_usd": 1.0, "gross_usd": usd + 1.0,
            "signal_index": 0, "entry_index": 1, "exit_index": 1 + bars,
            "entry_ts": 1_700_000_000, "exit_ts": 1_700_000_000 + 120 * bars,
            "legs": [], "n_legs": n_legs, "lots_total": 0.13, "usd": usd,
            "reason": reason, "bars": bars, "crossed": crossed}


def _res():
    """یک سبد بستهٔ سودده + یک سبد باز (شناورِ زیان‌ده)."""
    return {"baskets": [_bk(120.0, "colour"), _bk(-500.0, "open_end", n_legs=3)],
            "blocked_by_cross": 2}


def test_floating_loss_of_the_open_basket_stays_out_of_the_stats():
    s = sb.basket_summary(_res())
    assert s["baskets"] == 1 and s["baskets_all"] == 2 and s["open_baskets"] == 1
    assert s["net_usd"] == pytest.approx(120.0)                  # فقط بستهٔ محقق
    assert s["open_usd"] == pytest.approx(-500.0)                # شناور، جداگانه
    assert s["net_incl_open"] == pytest.approx(-380.0)           # فقط برای اطلاع
    assert (s["wins"], s["losses"]) == (1, 0)                    # سبد باز در برد/باخت نیست
    assert s["win_rate"] == pytest.approx(100.0)
    assert s["legs"] == 2 and s["legs_open"] == 3 and s["legs_all"] == 5
    assert "open_end" not in s["by_reason"]
    assert s["blocked_by_cross"] == 2


def test_block_rows_flag_the_open_basket_and_keep_it_visible():
    rows = sb.basket_block(_res(), sb.BasketOpts())["baskets"]
    assert [r.get("open") for r in rows] == [False, True]
    assert [r["reason"] for r in rows] == ["colour", "open_end"]
    assert rows[1]["usd"] == pytest.approx(-500.0)               # شناور دیده می‌شود ولی در جمع نیست


def test_a_run_that_ends_with_an_open_basket_reports_zero_realized():
    n = 12
    bars = [sm.Bar(ts=1_700_000_000 + 120 * i, open=2000.0, high=2001.0, low=1999.0,
                   close=2000.0, spread=0.0) for i in range(n)]
    run = {"signals": [1] + [0] * (n - 1), "colour": [1] * n,
           "ema_fast": [2010.0] * n, "ema_slow": [1999.0] * n, "atr": [1.0] * n, "trades": []}
    o = sm.parse_opts({"seconds": 120, "lot": 0.01, "spread_mode": "flat", "flat_spread": 0.0})
    b = sb.BasketOpts(exit_mode="colour", close_on_colour=False, close_on_avg_drop=False,
                      close_on_last_negative=False, slope_guard=0.0, add_every=2, max_legs=3)
    res = sb.run_basket(bars, o, b, run=run)
    s = sb.basket_summary(res)
    assert s["open_baskets"] == 1 and s["baskets"] == 0
    assert s["net_usd"] == 0.0
    assert s["win_rate"] == 0.0 and s["pf"] is None


def test_monthly_table_skips_open_baskets_without_printing_floating():
    i = HTML.index("function scBkMonthlyRender(")
    seg = HTML[i:HTML.index("function scBkRender(")]
    assert "const closed=(list||[]).filter(b=>_scClosedTrade(b));" in seg
    assert "closed.forEach" in seg
    assert "شناور" not in seg
    assert "هر سبد در ماهِ لحظهٔ بستنش شمرده می‌شود" in seg


def test_summary_and_headline_are_closed_only():
    assert "سبدهای بسته‌شده" in HTML
    assert "خالص" in HTML
    assert "باز در پایان داده (شناور، در آمار نمی‌آید)" not in HTML
    assert "شناور باز" not in HTML


def test_panel_omits_open_rows_and_leg_or_reason_columns():
    i = HTML.index("function scBkRender(")
    seg = HTML[i:HTML.index("/* R53:", i)]
    assert "همهٔ ${_faNum(closed.length)} سبد بسته نشان داده شد." in seg
    assert "باز در پایان داده — شناور" not in seg
    assert "bkExitName(b.reason)" not in seg
    assert "(b.legs||[]).forEach" not in seg
