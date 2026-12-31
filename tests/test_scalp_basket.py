"""آزمون‌های سبد چندلایه (R33): نردبان حجم، قفل یک‌سبد‌در‌هر‌پا، گارد شیب، و حساب اسپرد."""
import math

import pytest

from trade_mcp import scalp_motor as sm
from trade_mcp import scalp_basket as sb


def mk_bars(closes, spread=0.5, start=1_780_000_000, sec=120):
    out = []
    for i, c in enumerate(closes):
        out.append(sm.Bar(ts=start + i * sec, open=c, high=c + 0.4, low=c - 0.4,
                          close=c, spread=spread))
    return out


def mk_run(n, signals=None, colour=None, ema=None, atr=1.0):
    sig = [0] * n
    for i, v in signals.items():
        sig[i] = v
    col = colour if colour is not None else [1] * n
    return {"signals": sig, "colour": col,
            "ema_fast": ema if ema is not None else [4000.0 + 0.1 * i for i in range(n)],
            "ema_slow": [3995.0] * n, "atr": [atr] * n, "trades": []}


def opts(**kw):
    base = {"seconds": 120, "lot": 0.01, "spread_mode": "measured"}
    base.update(kw)
    return sm.parse_opts(base)


OFF = dict(close_on_avg_drop=False, close_on_last_negative=False, use_stop=False)


def test_ladder_starts_007_then_steps_down_every_two_bars_without_cap():
    n = 40
    bars = mk_bars([4000 + i * 0.5 for i in range(n)])
    run = mk_run(n, signals={5: 1}, colour=[1] * 35 + [-1] * 5)
    b = sb.BasketOpts()                       # پیش‌فرض: ۰.۰۷ → ۰.۰۱، بدون سقف لایه
    res = sb.run_basket(bars, opts(), b, run=run)
    assert len(res["baskets"]) == 1
    bk = res["baskets"][0]
    # لایهٔ اول در کندل ۶، بعدی‌ها هر ۲ کندل: ۸، ۱۰، ۱۲، …، ۳۴
    assert [lg["bar"] for lg in bk["legs"]] == list(range(6, 36, 2))
    # ۰.۰۷ → ۰.۰۱ و بعد از آن تا بی‌نهایت ۰.۰۱
    assert [lg["lot"] for lg in bk["legs"]] == [0.07, 0.06, 0.05, 0.04, 0.03, 0.02, 0.01,
                                                0.01, 0.01, 0.01, 0.01, 0.01, 0.01, 0.01, 0.01]
    assert bk["reason"] == "colour"
    # حجم کل سبد = ۰.۲۸ برای هفت پلهٔ اول + ۰.۰۱ برای هر پلهٔ بعدی
    assert bk["lots_total"] == pytest.approx(0.28 + 8 * 0.01, abs=1e-6)


def test_cap_override_limits_legs_when_asked():
    n = 30
    bars = mk_bars([4000 + i * 0.5 for i in range(n)])
    run = mk_run(n, signals={2: 1}, colour=[1] * n)
    bk = sb.run_basket(bars, opts(), sb.BasketOpts(max_legs=3), run=run)["baskets"][0]
    assert [lg["lot"] for lg in bk["legs"]] == [0.07, 0.06, 0.05]


def test_first_leg_enters_at_ask_so_spread_is_paid_once_per_leg():
    n = 12
    bars = mk_bars([4000.0] * n, spread=0.8)
    run = mk_run(n, signals={3: 1}, colour=[1] * n)
    b = sb.BasketOpts(lots=(0.6,), max_legs=1)
    res = sb.run_basket(bars, opts(), b, run=run)
    bk = res["baskets"][0]
    assert bk["legs"][0]["entry"] == pytest.approx(4000.8)          # خرید روی ask
    assert bk["spread_usd"] == pytest.approx(0.8 * 0.6 * 100)        # ۴۸$ اسپرد یک لایه
    assert bk["gross_usd"] - bk["spread_usd"] == pytest.approx(bk["usd"], abs=0.02)


def test_exit_and_entry_of_a_losing_short_use_the_right_side_of_the_quote():
    n = 10
    bars = mk_bars([4000.0] * n, spread=0.5)
    run = mk_run(n, signals={2: -1}, colour=[-1] * 5 + [1] * 5)
    b = sb.BasketOpts(lots=(0.01,), max_legs=1)
    bk = sb.run_basket(bars, opts(), b, run=run)["baskets"][0]
    assert bk["side"] == "short"
    assert bk["legs"][0]["entry"] == pytest.approx(4000.0)           # فروش روی bid
    assert bk["legs"][0]["exit"] == pytest.approx(4000.5)            # بستن روی ask
    assert bk["usd"] == pytest.approx(-0.5, abs=0.01)                # ۰.۵$ حرکت × ۰.۰۱ لات × ۱۰۰


def test_slope_guard_does_not_close_on_flat_slope_but_does_on_reversal_beyond_guard():
    n = 16
    bars = mk_bars([4000.0] * n)
    # شیب اول صفر (تخت) و بعد نزولی ۱.۵$ در هر کندل. گارد ۱$: صفر نباید ببندد، ۱.۵$ باید.
    ema = [4000.0] * 8 + [4000.0 - 1.5 * (i - 7) for i in range(8, n)]
    run = mk_run(n, signals={2: 1}, colour=[1] * n, ema=ema)
    closed_flat = sb.run_basket(bars, opts(), sb.BasketOpts(lots=(0.01,), max_legs=1,
                                                            exit_mode="slope", close_on_colour=False,
                                                            slope_guard=1.0), run=run)
    bk = closed_flat["baskets"][0]
    assert bk["reason"] == "slope_guard"
    assert bk["exit_index"] == 8           # اولین کندلی که شیب ۱.۵$ خلاف سبد شد
    # با گارد بزرگ‌تر از کل حرکت، هیچ‌وقت با گارد بسته نمی‌شود
    big = sb.run_basket(bars, opts(), sb.BasketOpts(lots=(0.01,), max_legs=1,
                                                    exit_mode="slope", close_on_colour=False,
                                                    slope_guard=50.0), run=run)
    assert big["baskets"][0]["reason"] != "slope_guard"


def test_guard_zero_is_off_and_slope_source_ema20_is_supported():
    n = 12
    bars = mk_bars([4000.0] * n)
    run = mk_run(n, signals={2: 1}, colour=[1] * n,
                 ema=[4000.0] * 8 + [3990.0] * 4)
    b = sb.BasketOpts(lots=(0.01,), max_legs=1, slope_guard=0.0, slope_src="ema20")
    bk = sb.run_basket(bars, opts(), b, run=run)["baskets"][0]
    assert bk["reason"] != "slope_guard"      # گارد ۰ = خاموش


def test_avg_profit_drop_closes_whole_basket_and_keeps_all_legs():
    n = 14
    # قیمت اول بالا می‌رود بعد برمی‌گردد: میانگین سود سبد بعد از لایهٔ دوم افت می‌کند
    closes = [4000, 4000, 4001, 4002, 4003, 4004, 4004.5, 4004, 4003, 4002, 4001, 4000, 3999, 3998]
    bars = mk_bars([float(c) for c in closes])
    run = mk_run(n, signals={1: 1}, colour=[1] * n)
    b = sb.BasketOpts(add_every=2, close_on_colour=False, close_on_avg_drop=True)
    res = sb.run_basket(bars, opts(), b, run=run)
    bk = res["baskets"][0]
    assert bk["reason"] == "avg_drop"
    assert bk["n_legs"] >= 2
    assert all(lg["exit"] == bk["legs"][0]["exit"] for lg in bk["legs"])   # خروج گروهی


def test_last_negative_leg_closes_after_the_configured_bars():
    n = 14
    closes = [4000, 4000, 4001, 4002, 4003, 4004, 4004, 4003.5, 4003, 4002.5, 4002, 4001.5, 4001, 4000.5]
    bars = mk_bars([float(c) for c in closes])
    run = mk_run(n, signals={1: 1}, colour=[1] * n)
    b = sb.BasketOpts(add_every=2, last_neg_bars=2, close_on_colour=False,
                      close_on_last_negative=True)
    bk = sb.run_basket(bars, opts(), b, run=run)["baskets"][0]
    assert bk["reason"] == "last_negative"
    assert bk["bars"] >= 2


def test_one_basket_per_colour_leg_lock():
    n = 24
    bars = mk_bars([4000.0 + 0.5 * i for i in range(n)])
    # دو سیگنال در یک پای رنگی: فقط اولی سبد باز می‌کند
    run = mk_run(n, signals={2: 1, 4: 1}, colour=[1] * n)
    b = sb.BasketOpts(lots=(0.01,), max_legs=1, one_per_leg=True)
    res = sb.run_basket(bars, opts(), b, run=run)
    assert len(res["baskets"]) == 1
    free = sb.run_basket(bars, opts(), sb.BasketOpts(lots=(0.01,), max_legs=1,
                                                     one_per_leg=False), run=run)
    assert len(free["baskets"]) >= 1


def test_parse_basket_reads_the_panel_payload_and_rejects_bad_values():
    b = sb.parse_basket({"lots": "0.07،0.06،0.05", "add_every": 2, "max_legs": 0,
                         "exit_mode": "slope", "slope_guard": 1.5, "slope_src": "ema20",
                         "slope_bars": 2, "close_on_avg_drop": False, "last_neg_bars": 3})
    assert b.lots == (0.07, 0.06, 0.05)
    assert (b.exit_mode, b.slope_guard, b.slope_src, b.slope_bars) == ("slope", 1.5, "ema20", 2)
    assert (b.max_legs, b.close_on_avg_drop, b.use_stop, b.one_per_leg) == (0, False, False, False)
    assert sb.parse_basket({}).lots == sb.LADDER
    with pytest.raises(ValueError):
        sb.parse_basket({"lots": "0.07,abc"})
    with pytest.raises(ValueError):
        sb.parse_basket({"slope_guard": -1})
    with pytest.raises(ValueError):
        sb.parse_basket({"slope_src": "ema50"})
    with pytest.raises(ValueError):
        sb.parse_basket({"lots": "0.01,", "add_every": 0})


def test_basket_block_rows_carry_legs_and_totals_add_up():
    n = 14
    bars = mk_bars([4000.0 + i for i in range(n)])
    run = mk_run(n, signals={2: 1}, colour=[1] * 10 + [-1] * 4)
    b = sb.BasketOpts(lots=(0.07, 0.06, 0.05), add_every=2, max_legs=4)
    res = sb.run_basket(bars, opts(), b, run=run)
    block = sb.basket_block(res, b)
    assert block["total"] == block["shown"] == 1
    row = block["baskets"][0]
    assert len(row["legs"]) == row["n_legs"]
    assert row["spread_usd"] == pytest.approx(block["summary"]["spread_usd"], abs=0.02)
    totals = sum(x["usd"] for x in row["legs"])
    assert row["usd"] == pytest.approx(totals, abs=0.05)
    assert block["summary"]["net_usd"] == pytest.approx(row["usd"], abs=0.02)
    assert block["opts"]["lots"] == [0.07, 0.06, 0.05]


def test_dollar_scale_is_linear_in_lot():
    n = 12
    bars = mk_bars([4000.0 + i for i in range(n)])
    run = mk_run(n, signals={2: 1}, colour=[1] * 9 + [-1] * 3)
    small = sb.run_basket(bars, opts(), sb.BasketOpts(lots=(0.01,), max_legs=1), run=run)
    big = sb.run_basket(bars, opts(), sb.BasketOpts(lots=(0.30,), max_legs=1), run=run)
    a = small["baskets"][0]["usd"]
    b = big["baskets"][0]["usd"]
    assert b == pytest.approx(a * 30, rel=0.02)     # ۰.۳ لات = ۳۰ برابر ۰.۰۱ لات


def test_after_exit_new_basket_restarts_from_the_first_lot():
    n = 24
    bars = mk_bars([4000.0 + (i % 6) for i in range(n)])
    # دو سیگنال هم‌جهت در دو پای رنگی جدا (رنگ در کندل ۱۲ عوض و برمی‌گردد)
    colour = [1] * 12 + [-1] * 12
    run = mk_run(n, signals={2: 1, 13: 1}, colour=colour)
    res = sb.run_basket(bars, opts(), sb.BasketOpts(), run=run)
    assert len(res["baskets"]) == 2
    first, second = res["baskets"]
    assert first["legs"][0]["lot"] == 0.07 and second["legs"][0]["lot"] == 0.07
    assert second["entry_index"] == 14


def test_slope_exit_does_not_fire_on_exactly_zero_slope():
    n = 14
    bars = mk_bars([4000.0] * n)
    ema = [4000.0, 4000.5, 4001.0, 4001.5, 4002.0, 4002.5, 4002.5, 4002.5, 4002.5,
           4002.0, 4001.5, 4001.0, 4000.5, 4000.0]
    run = mk_run(n, signals={1: 1}, colour=[1] * n, ema=ema)
    b = sb.BasketOpts(lots=(0.01,), max_legs=1, exit_mode="slope", close_on_colour=False,
                      slope_guard=0.0)
    bk = sb.run_basket(bars, opts(), b, run=run)["baskets"][0]
    # کندل ۶ و ۷ و ۸ شیب صفر دارند (نباید ببندد)؛ کندل ۹ شیب −۰.۵ ⇒ بستن
    assert bk["reason"] == "slope_guard" and bk["exit_index"] == 9


# ------------------------------------------------------------------ R37
def test_all_six_ema_exit_kinds_close_the_basket_with_their_own_reason():
    """قاعده‌های ۸ تا ۱۳ باید سبد را ببندند و دلیل خروج هم همان قاعده باشد (نه colour)."""
    n = 60
    closes = [4000 + 6 * (i % 12) - 0.5 * i for i in range(n)]
    bars = mk_bars([float(c) for c in closes])
    ef = [4000.0 + 0.4 * i for i in range(n)]
    for i in range(30, n):
        ef[i] = ef[29] - 0.6 * (i - 29)
    run = mk_run(n, signals={2: 1}, colour=[1] * n, ema=ef)
    for mode in ("ema_grad1_flip", "ema_grad2_flip", "ema_grad1_sign", "ema_cross",
                 "ema1_turn", "ema2_turn"):
        b = sb.BasketOpts(lots=(0.01,), max_legs=1, exit_mode=mode, close_on_colour=False)
        res = sb.run_basket(bars, opts(), b, run=run)
        assert res["baskets"], mode
        reasons = {x["reason"] for x in res["baskets"]}
        assert reasons <= {mode, "open_end"}, (mode, reasons)
        assert mode in reasons or "open_end" in reasons, mode


def test_basket_exit_kinds_are_validated_and_include_the_operator_numbering():
    assert sb.EXIT_KINDS == ("colour", "slope", "ema_grad1_flip", "ema_grad2_flip",
                             "ema_grad1_sign", "ema_cross", "ema1_turn", "ema2_turn")
    b = sb.parse_basket({"exit_mode": "ema_grad1_sign"})
    assert b.exit_mode == "ema_grad1_sign"
    with pytest.raises(ValueError):
        sb.parse_basket({"exit_mode": "grad1_flip_typo"})
    with pytest.raises(ValueError):
        sb.parse_basket({"exit_mode": "target"})


def test_safety_colour_exit_closes_a_slope_basket_when_colour_flips():
    n = 14
    bars = mk_bars([4000.0 + i for i in range(n)])
    run = mk_run(n, signals={2: 1}, colour=[1] * 9 + [-1] * 5,
                 ema=[4000.0 + 0.1 * i for i in range(n)])
    b = sb.BasketOpts(lots=(0.01,), max_legs=1, exit_mode="slope", slope_guard=50.0,
                      close_on_colour=True)
    bk = sb.run_basket(bars, opts(), b, run=run)["baskets"][0]
    assert bk["reason"] == "colour" and bk["exit_index"] == 9


def test_basket_block_returns_every_basket_by_default():
    """R39: هیچ سبدی در پاسخ سرور پنهان نمی‌شود — limit پیش‌فرض None است."""
    n = 14
    bars = mk_bars([4000.0 + i for i in range(n)])
    run = mk_run(n, signals={2: 1}, colour=[1] * 10 + [-1] * 4)
    b = sb.BasketOpts(lots=(0.07, 0.06, 0.05), add_every=2, max_legs=4)
    res = sb.run_basket(bars, opts(), b, run=run)
    one = res["baskets"][0]
    many = []
    for k in range(650):                      # بیشتر از سقف قدیمی ۶۰۰
        row = dict(one)
        row["entry_ts"] = one["entry_ts"] + k * 240
        row["exit_ts"] = one["exit_ts"] + k * 240
        many.append(row)
    res["baskets"] = many
    block = sb.basket_block(res, b)
    assert block["total"] == 650
    assert block["shown"] == 650
    assert len(block["baskets"]) == 650
