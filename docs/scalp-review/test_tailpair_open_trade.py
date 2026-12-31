"""تست مستقل از داده برای باگ «زوج دم روی معاملهٔ بسته‌شده».

هیچ تیکی، هیچ فایل الپاری، هیچ دورهٔ فیت‌شده‌ای در کار نیست: فقط ۸ کندل دستی.
معاملهٔ موتور در کندل ۳ بسته است؛ تقاطع در کندل ۵ است. کد فعلی همان معاملهٔ
بسته‌شده را «لگ اصل» زوج می‌کند و خروجش را ۲ کندل جلوتر می‌برد.
"""
from __future__ import annotations

import pytest

from trade_mcp.scalp_motor import Bar, ScalpOpts, tail_pair


def _bars(prices: list[float]) -> list[Bar]:
    out = []
    for i, p in enumerate(prices):
        out.append(Bar(ts=1_700_000_000 + i * 120, open=p, high=p + 1, low=p - 1,
                       close=p, spread=0.25))
    return out


# رنگ: +1 تا کندل ۱، -1 از کندل ۲ تا ۴، +1 از کندل ۵ به بعد ⇒ تقاطع‌ها: ۲ و ۵
COLOUR = [1, 1, -1, -1, -1, 1, 1, 1]


def _res(bars: list[Bar]) -> dict:
    return {
        "colour": COLOUR,
        "ema_fast": [None] * len(bars),
        "ema_slow": [None] * len(bars),
        "trades": [{
            "side": "long", "entry": 100.0, "entry_ts": bars[0].ts,
            "exit_ts": bars[1].ts, "exit_index": 1, "points": -1.0, "lot": 0.05,
        }],
    }


def test_closed_trade_is_not_used_as_the_base_leg_of_a_tail_pair():
    bars = _bars([100, 100, 95, 90, 85, 80, 78, 76])
    res = _res(bars)
    # پیش‌شرط باگ: معامله در کندل ۱ بسته است و اولین تقاطع در کندل ۲ است
    assert res["trades"][0]["exit_index"] == 1
    out = tail_pair(bars, res, ScalpOpts(lot=0.05))
    for pair in out["pairs"]:
        base = pair["legs"][0]
        t = res["trades"][base["trade_index"]]
        cross_bar = next(i for i, b in enumerate(bars) if b.ts == pair["entry_ts"])
        assert cross_bar < t["exit_index"], (
            f"زوج در کندل {cross_bar} روی معامله‌ای باز شده که در کندل {t['exit_index']} بسته شده بود"
        )


def test_fix_blocks_the_ghost_pair_but_keeps_a_live_one():
    # ۱) معامله بسته‌شده ⇒ هیچ زوجی نباید ساخته شود
    bars = _bars([100, 100, 95, 90, 85, 80, 78, 76])
    out = tail_pair(bars, _res(bars), ScalpOpts(lot=0.05))
    assert out["summary"]["pairs"] == 0, "با فیکس، معاملهٔ بسته‌شده نباید زوج بسازد"

    # ۲) همان سناریو ولی معامله تا کندل ۶ باز است ⇒ زوج باید ساخته شود
    bars2 = _bars([100, 100, 95, 90, 85, 80, 78, 76])
    res2 = _res(bars2)
    res2["trades"][0]["exit_index"] = 6
    res2["trades"][0]["exit_ts"] = bars2[6].ts
    out2 = tail_pair(bars2, res2, ScalpOpts(lot=0.05))
    assert out2["summary"]["pairs"] == 1
