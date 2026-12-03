"""Offline tests for scripts/m1_wave_rider_offline.py (no MT5, no network, no owner data)."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "m1_wave_rider_offline.py"
_spec = importlib.util.spec_from_file_location("m1_wave_rider_offline", SCRIPT)
wr = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = wr  # dataclasses(slots=True) resolves annotations through sys.modules
_spec.loader.exec_module(wr)

DAY = date(2026, 12, 3)
T0 = int(datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc).timestamp())
GOLD = wr.DEFAULT_SPECS["XAUUSD_i"]


def write_tape(path: Path, rows, *, legacy=False, chart_offset=0):
    with path.open("w", encoding="utf-8") as out:
        for ts, bid, ask in rows:
            row = {"ts": ts + chart_offset, "bid": bid, "ask": ask}
            if not legacy:
                row.update({"ts_basis": "mt5_chart", "received_ts_utc": ts + 0.05})
            out.write(json.dumps(row) + "\n")
    return path


class Dump:
    """In-memory stand-in for wr.TradeDump."""

    def __init__(self, names):
        self.names, self.rows = names, []

    def add(self, row):
        self.rows.append(row)


def run(path: Path, spec=GOLD, cfg=None, arms=None):
    cfg = cfg or wr.Config()
    arms = arms or wr.build_arms(cfg)
    pools = {a.name: wr.Pool() for a in arms}
    meta: Counter = Counter()
    return wr.run_file(path, path.stat().st_size, meta, day=DAY, spec=spec, cfg=cfg, arms=arms,
                       fx={}, pools=pools, dump=None, day_index=0, sym_index=0, dom_base=0)


def minute_path(prices, *, spread=0.4, per_minute=12, start_minute=0):
    """Quotes every 5 s; one (open, close) pair per minute, linear in between."""
    rows = []
    for m, (open_px, close_px) in enumerate(prices):
        for k in range(per_minute):
            frac = k / (per_minute - 1)
            bid = round(open_px + (close_px - open_px) * frac, 5)
            rows.append((T0 + (start_minute + m) * 60 + k * 5, bid, round(bid + spread, 5)))
    return rows


# ---------------------------------------------------------------------------------------
# input handling
# ---------------------------------------------------------------------------------------
def test_rates_keep_a_few_backwards_rows_without_disabling_the_series():
    """A running 5% check used to switch the series off after a handful of early rows."""
    r = wr.Rates(1.5)
    for i in range(100):
        r.add(1000.0 + i, 150.0)
        if i % 50 == 10:  # 2 backwards rows out of 102: about 2%
            r.add(1000.0 + i - 10, 150.0)
    r.finish()
    assert r.out_of_order == 2 and r.seen == 102 and len(r.t) == 102
    assert r.ok is True
    assert list(r.t) == sorted(r.t)
    assert r.bid_at(1050.0) == 150.0


def test_rates_keep_a_forward_clock_spike_instead_of_dropping_the_hour_after_it():
    """Comparing with the last KEPT row dropped 359 of 1,000 good rows after one one-hour spike."""
    r = wr.Rates(1.5)
    rows = [1000.0 + 10 * i for i in range(1000)]
    rows[100] += 3600.0  # a single forward clock spike
    for c in rows:
        r.add(c, 150.0)
    r.finish()
    assert r.out_of_order == 1 and len(r.t) == 1000
    assert r.ok is True
    assert list(r.t) == sorted(r.t)
    assert r.bid_at(1500.0) == 150.0  # ordinary rows inside the hour after the spike are still there


def test_rates_disable_the_series_when_the_clock_is_ambiguous_throughout():
    r = wr.Rates(1.5)
    for i in range(100):
        r.add(1000.0 + i, 150.0)
        r.add(1000.0 + i - 5, 150.0)  # every other row runs backwards
    assert r.ok is False
    assert r.bid_at(1050.0) is None


def test_iter_rows_pins_the_prefix_and_counts_a_partial_tail(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text('{"a": 1}\n{"a": 2}\n{"a": 3', encoding="utf-8")
    meta: Counter = Counter()
    assert list(wr.iter_rows(path, 18, meta)) == [{"a": 1}, {"a": 2}]
    assert meta["partial_tail"] == 0 and meta["bytes"] == 18 and len(meta["sha256"]) == 64
    meta = Counter()
    assert list(wr.iter_rows(path, path.stat().st_size, meta)) == [{"a": 1}, {"a": 2}]
    assert meta["partial_tail"] == 1


def test_iter_rows_reports_malformed_lines_without_dropping_the_file(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text('{"a": 1}\nnot json\n[1,2]\n{"a": 4}\n', encoding="utf-8")
    meta: Counter = Counter()
    rows = list(wr.iter_rows(path, path.stat().st_size, meta))
    assert rows == [{"a": 1}, None, None, {"a": 4}] and meta["malformed"] == 2


def test_parse_quote_separates_the_clock_domains():
    start = float(T0)
    verified = {"ts": T0 + 7200, "ts_basis": "mt5_chart", "received_ts_utc": T0 + 10, "bid": 1.0, "ask": 1.1}
    assert wr.parse_quote(verified, True, start, start + 86400) == (T0 + 7200, T0 + 10, 1.0, 1.1)
    assert wr.parse_quote(verified, True, start + 20, start + 86400) is None  # outside the UTC day
    assert wr.parse_quote(verified, False, start, start + 86400) is None  # tagged row is not legacy
    legacy = {"ts": T0 + 7200, "bid": 1.0, "ask": 1.1}
    assert wr.parse_quote(legacy, False, start, start + 86400) == (T0 + 7200, T0 + 7200, 1.0, 1.1)
    assert wr.parse_quote({"ts": T0, "bid": 1.0, "ask": 0.9}, False, start, start + 86400) is None
    assert wr.parse_quote({"ts": T0, "bid": True, "ask": 1.0}, False, start, start + 86400) is None


def test_legacy_prefix_and_verified_rows_become_two_domains(tmp_path):
    legacy_rows = [(T0 + i, 100.0 + i * 0.01, 100.4 + i * 0.01) for i in range(120)]
    verified_rows = [(T0 + 1000 + i, 110.0 + i * 0.01, 110.4 + i * 0.01) for i in range(120)]
    path = tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl"
    write_tape(path, legacy_rows, legacy=True)
    with path.open("a", encoding="utf-8") as out:
        for ts, bid, ask in verified_rows:
            out.write(json.dumps({"ts": ts, "ts_basis": "mt5_chart", "received_ts_utc": ts + 0.05,
                                  "bid": bid, "ask": ask}) + "\n")
    res = {d.clock: d for d in run(path)}
    assert set(res) == {"VERIFIED", "LEGACY_CHART"}
    assert res["LEGACY_CHART"].ticks == 120 and res["VERIFIED"].ticks == 120
    assert res["LEGACY_CHART"].status == "no_warm_window"  # 120 s of quotes is not 15 closed M1
    assert res["VERIFIED"].counts["unverified_clock"] == 120


def stepped_tape(minutes: int, slow: set[int] = frozenset()):
    """+3 per minute, most of it in the first 10 s; `slow` minutes only manage +1.45."""
    rows = []
    for m in range(minutes):
        open_px = 100.0 + 3.0 * m
        if m in slow:
            steps = [open_px, open_px + 0.5, open_px + 1.0] + [open_px + 1.0 + 0.05 * k for k in range(1, 10)]
        else:
            steps = [open_px, open_px + 1.0, open_px + 2.0] + [open_px + 2.0 + 0.1 * k for k in range(1, 10)]
        rows += [(T0 + m * 60 + k * 5, round(px, 5), round(px + 0.4, 5)) for k, px in enumerate(steps)]
    return rows


def test_gap_breaks_the_segment_and_censors_open_paths(tmp_path):
    # The trade opened at minute 24 runs through a slow minute 24, so it is still open when
    # minute 25 is missing: the gap must mark it at the last quote of the old segment.
    rows = [r for r in stepped_tape(40, slow={24}) if not (25 * 60 <= r[0] - T0 < 26 * 60)]
    path = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", rows)
    cfg = wr.Config()
    arms = wr.build_arms(cfg)
    pools = {a.name: wr.Pool() for a in arms}
    (domain,) = wr.run_file(path, path.stat().st_size, Counter(), day=DAY, spec=GOLD, cfg=cfg, arms=arms,
                            fx={}, pools=pools, dump=None, day_index=0, sym_index=0, dom_base=0)
    ref = wr.arm_name(wr.REF_T, wr.REF_B, 0.0, cfg.nowave_seconds)
    tally = domain.arms[ref]
    assert domain.segments == 2 and domain.status == "modeled"
    assert domain.counts["bad_quote"] == 0
    # marked at minute 24's last quote: 173.45 bid - 172.40 ask = 1.05 on the 0.01 lot
    assert tally.censored == 1 and tally.censored_mark == pytest.approx(1.05, abs=1e-9)
    assert tally.reasons["censored"] == 1 and tally.reasons["nowave"] == 0
    assert tally.candles[0] == domain.candidates  # no trade ever saw a closed candle
    assert tally.net == pytest.approx(9 * 2.0)  # the censored mark is reported, not booked as P&L
    assert tally.stress == pytest.approx(9 * 0.4) and tally.worst == 0.0  # no booked loss
    pooled = pools[ref].stats()  # pooled statistics are the booked trades, nothing else
    assert pooled["closed"] == tally.closed == 9 and pooled["net"] == pytest.approx(tally.net)
    assert pooled["stress_net"] == pytest.approx(tally.net - tally.stress)

    # with the minute present the same trade reaches its $2 target and nothing is censored
    (domain,) = run(write_tape(tmp_path / "b.jsonl", stepped_tape(40, slow={24})), cfg=cfg)
    tally = domain.arms[ref]
    assert domain.segments == 1 and tally.censored == 0 and tally.censored_mark == 0.0
    assert tally.reasons["target"] == domain.candidates - 1  # one candidate was still in a trade


def feed_sim(path: Path):
    cfg = wr.Config()
    arms = wr.build_arms(cfg)
    sim = wr.DomainSim(day=DAY, symbol="XAUUSD_i", clock="VERIFIED", spec=GOLD, cfg=cfg, arms=arms,
                       fx={}, pools={a.name: wr.Pool() for a in arms}, dump=None, day_index=0,
                       sym_index=0, file_name="x")
    with path.open() as handle:
        for line in handle:
            sim.feed(json.loads(line))
    return sim


def test_m1_and_m5_body_signs_and_atr(tmp_path):
    # 20 one-minute candles, each +1.0, then one -3.0 candle.
    prices = [(100.0 + m, 101.0 + m) for m in range(20)] + [(120.0, 117.0)]
    rows = minute_path(prices)
    first_20 = [r for r in rows if r[0] < T0 + 20 * 60] + [(T0 + 20 * 60, 120.0, 120.4)]
    sim = feed_sim(write_tape(tmp_path / "a.jsonl", first_20))
    assert [c.sign for c in sim.closed] == [1] * 20
    assert sim.m5_sign == 1  # bucket 15..19 closed on the first quote of minute 20
    assert sim.atr == pytest.approx(1.0, abs=1e-9)  # every true range so far is exactly 1.0
    assert sim.n_closed == 20

    sim = feed_sim(write_tape(tmp_path / "b.jsonl", rows + [(T0 + 21 * 60, 117.0, 117.4)]))
    assert [c.sign for c in list(sim.closed)[-2:]] == [1, -1]
    assert sim.m5_sign == 1  # the next M5 boundary (minute 25) has not been reached
    assert sim.atr == pytest.approx((13 * 1.0 + 3.0) / 14, abs=1e-9)
    assert sim.n_closed == 21


def test_m5_sign_is_the_body_of_the_last_closed_five_minutes(tmp_path):
    # minutes 0..4 down, 5..9 up: at the first quote of minute 10 the closed M5 body is +5.
    prices = [(110.0 - m, 109.0 - m) for m in range(5)] + [(105.0 + m, 106.0 + m) for m in range(5)]
    rows = minute_path(prices) + [(T0 + 10 * 60, 110.0, 110.4)]
    sim = feed_sim(write_tape(tmp_path / "a.jsonl", rows))
    assert sim.m5_sign == 1 and sim.m5_body == pytest.approx(5.0)
    # a broken chain (a missing minute) clears the M5 direction until a full bucket is seen again
    rows = [r for r in rows if not (T0 + 7 * 60 <= r[0] < T0 + 8 * 60)]
    sim = feed_sim(write_tape(tmp_path / "b.jsonl", rows))
    assert sim.m5_sign == 0


def test_warm_up_blocks_entries_until_the_candle_count_is_reached(tmp_path):
    prices = [(100.0 + 3 * m, 103.0 + 3 * m) for m in range(15)]
    rows = minute_path(prices)
    # minute 15: a quick +2.0 in the first 10 s, then flat -> no nowave, no $2 target, no close
    rows += [(T0 + 15 * 60, 145.0, 145.4), (T0 + 15 * 60 + 5, 146.0, 146.4),
             (T0 + 15 * 60 + 10, 147.0, 147.4)] + [(T0 + 15 * 60 + k * 5, 147.0, 147.4) for k in range(3, 12)]
    path = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", rows)
    cfg = wr.Config(warm_m1=15)
    (domain,) = run(path, cfg=cfg)
    # 15 candles close (0..14); the 15th close is the first warm one and closes an M5 bucket.
    assert domain.warm_minutes == 1
    assert domain.candidates == 1
    ref = wr.arm_name(wr.REF_T, wr.REF_B, 0.0, cfg.nowave_seconds)
    assert domain.arms[ref].reasons == {"censored": 1}  # still open when the tape ends
    assert domain.arms[ref].censored_mark == pytest.approx(1.6)  # 147.0 bid - 145.4 ask, 0.01 lot
    (domain,) = run(path, cfg=wr.Config(warm_m1=30))
    assert domain.warm_minutes == 0 and domain.candidates == 0
    assert domain.status == "no_warm_window"


# ---------------------------------------------------------------------------------------
# one path, every exit component
# ---------------------------------------------------------------------------------------
def make_path(favs, *, closes=(), spread=0.4, lot=0.01, unit=100.0, stop=5.0, fee=0.0, t0=0.0, step=1.0):
    """Build a TradePath whose favourable excursion is exactly `favs` (index 0 is the entry)."""
    q = wr.Quote(t0, t0, 100.0, 100.0 + spread, 0)
    path = wr.TradePath(q, 1, lot=lot, unit=unit, fee=fee, stop_dist=stop, atr=1.0, spread=spread,
                        targets=(1.0, 2.0, 3.0), gbs=(0.5,), nws=(5, 10, 20, 30, 60), ctx={})
    for i, fav in enumerate(favs[1:], start=1):
        q = wr.Quote(t0 + i * step, t0 + i * step, 100.0 + spread + fav, 100.0 + 2 * spread + fav, 0)
        closed = None
        if i in closes:
            close = 2.0 if closes[i] > 0 else (0.5 if closes[i] < 0 else 1.0)
            closed = wr.Candle(int(q.ts // 60) * 60, 1.0, 1.0, 1.0, close, False)
        path.push(q, closed)
    return path


def test_stop_exit():
    path = make_path([-0.4, -1.0, -5.0, -6.0])
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.0, 0)) == (2, "stop")


def test_target_exit_is_on_the_net_mark():
    # lot*unit = 1.0, so a +2.0 excursion is exactly +$2.00 net.
    path = make_path([-0.4, 0.5, 1.9, 2.05, 3.0])
    assert path.exit_for(wr.Arm("x", 0, 2.0, 0.0, 0)) == (3, "target")
    assert path.exit_for(wr.Arm("x", 0, 3.0, 0.0, 0)) == (4, "target")
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.0, 0)) is None  # RIDE: nothing ends it here


def test_fee_is_inside_the_net_mark():
    path = make_path([-0.4, 2.0], fee=0.5)  # +$2.00 gross, +$1.50 net
    assert path.net[1] == pytest.approx(1.5)
    assert path.exit_for(wr.Arm("x", 0, 2.0, 0.0, 0)) is None
    assert path.exit_for(wr.Arm("x", 0, 1.0, 0.0, 0)) == (1, "target")


def test_giveback_exit_needs_an_armed_peak():
    # never a full spread in favour: the rule cannot arm, however much comes back
    path = make_path([-0.4, 0.3, 0.1, -0.2])
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.5, 0)) is None
    # +0.8 is two spreads; giving back to +0.4 (50%) exits at index 3
    path = make_path([-0.4, 0.8, 0.6, 0.4, 0.2])
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.5, 0)) == (3, "giveback")


def test_nowave_exit_only_at_the_deadline_and_only_without_a_wave():
    path = make_path([-0.4, -0.2, -0.1, 0.0, 0.1, 0.2, 0.3, 0.6], step=5.0)  # 5 s per quote
    # at 20 s (index 4) the peak is +0.1 < one spread -> exit
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.0, 20)) == (4, "nowave")
    # at 10 s (index 2) the same trade is still open; the check is made once
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.0, 10)) == (2, "nowave")
    path = make_path([-0.4, 0.5, 0.0, 0.0, 0.0, 0.0], step=5.0)  # a spread was reached at 5 s
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.0, 20)) is None


def test_turn_and_time_exits():
    # closes at indices 2 (+), 4 (-), 6 (+): the entry candle counts as candle 1
    path = make_path([-0.4, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6], closes={2: 1, 4: -1, 6: 1})
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.0, 0)) == (4, "turn")
    assert path.exit_for(wr.Arm("x", 1, 0.0, 0.0, 0)) == (2, "time")
    assert path.exit_for(wr.Arm("x", 2, 0.0, 0.0, 0)) == (4, "turn")  # turn beats the cap on the same quote
    assert path.exit_for(wr.Arm("x", 3, 0.0, 0.0, 0)) == (4, "turn")
    # a doji close is not a turn
    path = make_path([-0.4, 0.1, 0.2, 0.3], closes={2: 0})
    assert path.exit_for(wr.Arm("x", 0, 0.0, 0.0, 0)) is None


def test_stop_wins_over_every_other_rule_on_the_same_quote():
    path = make_path([-0.4, 0.1, -5.0], closes={2: -1})  # stop and turn land on the same quote
    assert path.exit_for(wr.Arm("x", 3, 3.0, 0.5, 20)) == (2, "stop")
    # ... and a resting target that was already touched earlier beats the later stop
    path = make_path([-0.4, 3.0, -5.0], closes={2: -1})
    assert path.exit_for(wr.Arm("x", 3, 2.0, 0.5, 20)) == (1, "target")


def test_exit_index_is_monotone_in_the_arm_parameters():
    favs = [-0.4, 0.2, 0.9, 1.4, 1.6, 1.5, 1.0, 0.6, 0.3, 0.1]
    path = make_path(favs, closes={3: 1, 6: 1, 9: 1})
    idx = {a.name: (path.exit_for(a) or (99, ""))[0] for a in wr.build_arms(wr.Config())}
    assert idx["T1"] <= idx["T2"] <= idx["T3"] <= idx["T4"] <= idx["RIDE"]
    assert idx["T3_B1"] <= idx["T3_B2"] <= idx["T3_B3"] <= idx["T3"]  # a higher target exits later
    assert idx["T3_B2_NW20"] <= idx["T3_B2"] and idx["T3_B2_GB50"] <= idx["T3_B2"]


# ---------------------------------------------------------------------------------------
# sizing
# ---------------------------------------------------------------------------------------
def test_lot_rule_is_atr_normalised_and_clamped():
    cfg = wr.Config(atr_usd=2.0, max_lot=50.0)
    arms = wr.build_arms(cfg)
    sim = wr.DomainSim(day=DAY, symbol="XAUUSD_i", clock="VERIFIED", spec=GOLD, cfg=cfg, arms=arms,
                       fx={}, pools={a.name: wr.Pool() for a in arms}, dump=None, day_index=0,
                       sym_index=0, file_name="x")
    assert sim._lot_for(atr=4.0, unit=100.0) == 0.01  # 2/(4*100) = 0.005 -> minimum lot
    assert sim._lot_for(atr=2.0, unit=100.0) == 0.01  # exactly 0.01
    assert sim._lot_for(atr=0.5, unit=1.0) == 4.0  # 2/0.5
    assert sim._lot_for(atr=0.069, unit=1.0) == 28.98  # floor to the 0.01 step
    assert sim._lot_for(atr=0.0001, unit=1.0) == 50.0  # capped
    assert wr.legal_lot(0.01, GOLD) and not wr.legal_lot(0.005, GOLD)


def test_usd_unit_uses_the_as_of_fx_quote():
    rates = wr.Rates(0.0)
    for i in range(0, 100, 10):
        rates.add(T0 + i, 150.0 + i * 0.01)
    fx = {"USDJPY_i": rates}
    assert wr.usd_unit(wr.DEFAULT_SPECS["GBPJPY_i"], T0 + 20, 200.0, fx) == pytest.approx(100000.0 / 150.2)
    assert wr.usd_unit(wr.DEFAULT_SPECS["GBPJPY_i"], T0 + 500, 200.0, fx) is None  # stale
    assert wr.usd_unit(wr.DEFAULT_SPECS["USDJPY_i"], T0 + 500, 151.0, {}) == pytest.approx(100000.0 / 151.0)
    assert wr.usd_unit(GOLD, T0, 1.0, {}) == 100.0


# ---------------------------------------------------------------------------------------
# end to end on deterministic tapes
# ---------------------------------------------------------------------------------------
def test_clean_uptrend_buys_and_banks(tmp_path):
    prices = [(100.0 + 3 * m, 103.0 + 3 * m) for m in range(60)]
    path = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices))
    cfg = wr.Config()
    (domain,) = run(path, cfg=cfg)
    ref = wr.arm_name(wr.REF_T, wr.REF_B, 0.0, cfg.nowave_seconds)
    tally = domain.arms[ref]
    assert domain.status == "modeled" and domain.candidates > 0
    assert tally.closed > 0 and tally.wins == tally.closed and tally.net > 0
    assert set(tally.reasons) <= {"target", "time", "turn"}  # a real wave: never "nowave" or "stop"
    assert tally.worst >= 0.0


def test_clean_downtrend_sells(tmp_path):
    prices = [(200.0 - 3 * m, 197.0 - 3 * m) for m in range(60)]
    path = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices))
    cfg = wr.Config()
    arms = wr.build_arms(cfg)
    dump = Dump({a.name for a in arms})
    (domain,) = wr.run_file(path, path.stat().st_size, Counter(), day=DAY, spec=GOLD, cfg=cfg, arms=arms,
                            fx={}, pools={a.name: wr.Pool() for a in arms}, dump=dump, day_index=0,
                            sym_index=0, dom_base=0)
    ref = wr.arm_name(wr.REF_T, wr.REF_B, 0.0, cfg.nowave_seconds)
    assert domain.arms[ref].closed > 0 and domain.arms[ref].net > 0
    ref_rows = [row for row in dump.rows if row["arm"] == ref]
    assert ref_rows and all(row["side"] == "SELL" for row in ref_rows)
    assert all(row["exit_mark"] < row["entry_fill"] for row in ref_rows)
    assert all(row["reason"] == "target" for row in ref_rows)


def test_flat_market_never_enters(tmp_path):
    prices = [(100.0, 100.0) for _ in range(60)]  # every candle is a doji
    path = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices))
    (domain,) = run(path)
    assert domain.candidates == 0 and domain.status == "no_entries"


def test_clock_offset_does_not_change_the_candle_buckets(tmp_path):
    prices = [(100.0 + m, 101.0 + m) for m in range(40)]
    a = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices))
    b = write_tape(tmp_path / "b.jsonl", minute_path(prices), chart_offset=7200)
    da, db = run(a)[0], run(b)[0]
    assert da.candidates == db.candidates and da.ticks == db.ticks
    assert da.arms[wr.arm_name(wr.REF_T, wr.REF_B, 0.0, 20)].net == pytest.approx(
        db.arms[wr.arm_name(wr.REF_T, wr.REF_B, 0.0, 20)].net)


def test_jpy_cross_needs_an_as_of_usdjpy_quote(tmp_path):
    prices = [(200.0 + 0.3 * m, 200.3 + 0.3 * m) for m in range(40)]
    path = write_tape(tmp_path / "s1_ticks_GBPJPY_i_20261203.jsonl", minute_path(prices, spread=0.02))
    cfg = wr.Config()
    arms = wr.build_arms(cfg)
    pools = {a.name: wr.Pool() for a in arms}
    args = dict(day=DAY, spec=wr.DEFAULT_SPECS["GBPJPY_i"], cfg=cfg, arms=arms, pools=pools,
                dump=None, day_index=0, sym_index=0, dom_base=0)
    (domain,) = wr.run_file(path, path.stat().st_size, Counter(), fx={}, **args)
    assert domain.candidates == 0 and domain.skipped_no_fx > 0
    assert domain.status == "no_usd_conversion"  # never priced with a guess

    rates = wr.Rates(0.0)
    for i in range(0, 40 * 60 + 1, 10):
        rates.add(T0 + i, 150.0)
    (domain,) = wr.run_file(path, path.stat().st_size, Counter(), fx={"VERIFIED": {"USDJPY_i": rates}}, **args)
    assert domain.status == "modeled" and domain.skipped_no_fx == 0 and domain.candidates > 0
    assert all(lot >= 0.01 for lot in domain.lots)
    ref = wr.arm_name(wr.REF_T, wr.REF_B, 0.0, cfg.nowave_seconds)
    # 100000/150 USD per price unit at 0.01 lot: every trade leaves on the first quote at or
    # above +$2.00, and 5 s quotes cannot overshoot it by more than one step
    closed = domain.arms[ref].closed
    assert closed > 0 and domain.arms[ref].reasons["target"] == closed
    assert domain.arms[ref].reasons["censored"] == 1  # the last entry is still open at the end
    assert 2.0 * closed <= domain.arms[ref].net < 2.2 * closed


def test_main_reads_a_logs_dir_and_writes_a_private_report(tmp_path, capsys):
    prices = [(100.0 + 3 * m, 103.0 + 3 * m) for m in range(40)]
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices))
    # a 10-minute USDJPY tape: an FX reference for the day, too short to be a domain of its own
    write_tape(tmp_path / "s1_ticks_USDJPY_i_20261203.jsonl",
               [(T0 + i, 150.0 + i * 0.001, 150.02 + i * 0.001) for i in range(0, 600, 5)])
    out, csv_path = tmp_path / "report.json", tmp_path / "trades.csv"
    argv = ["--logs-dir", str(tmp_path), "--day", "2026-12-03", "--quiet",
            "--out", str(out), "--dump-trades", str(csv_path)]
    assert wr.main(argv) == 0
    text = capsys.readouterr().out
    assert "SYNTHETIC" not in text and "VERDICT GATE" in text
    report = json.loads(out.read_text())
    assert [d["symbol"] for d in report["domains"]] == ["XAUUSD_i"]
    assert [(d["symbol"], d["status"]) for d in report["skipped_domains"]] == [("USDJPY_i", "no_warm_window")]
    assert report["days"] == ["2026-12-03"] and len(report["inputs"]) == 2
    assert all(len(item["sha256"]) == 64 for item in report["inputs"])
    assert report["reference_arm"] == "T3_B2_NW20"
    assert set(report["gate_reference"]["checks"]) == {
        "stress_net_positive", "cells_positive_ge_60pct", "days_positive_ge_two_thirds"}
    assert report["gate_reference"]["passed"] is True  # a clean +3/min tape is a winning day
    assert csv_path.read_text().splitlines()[0].startswith("day,symbol,clock,arm,side,lot,entry_chart_ts")
    assert len(csv_path.read_text().splitlines()) > 1

    # the fingerprint identifies the bytes that were read, not just the file names
    before = report["input_fingerprint"]
    prices = [(100.0 + 3 * m, 103.0 + 3 * m) for m in range(40)]
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices, spread=0.41))
    assert wr.main(argv) == 0
    capsys.readouterr()
    assert json.loads(out.read_text())["input_fingerprint"] != before

    # a missing day is an error, not an empty success
    assert wr.main(["--logs-dir", str(tmp_path), "--day", "2026-12-02", "--quiet"]) == 2
    assert wr.main(["--logs-dir", str(tmp_path / "nope"), "--quiet"]) == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    assert wr.main(["--logs-dir", str(empty), "--quiet"]) == 2
    assert wr.main(["--warm-m1", "5", "--quiet"]) == 2


def test_main_reports_a_file_it_cannot_finish_reading(tmp_path, monkeypatch, capsys):
    prices = [(100.0 + 3 * m, 103.0 + 3 * m) for m in range(40)]
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices))

    def boom(*_args, **_kwargs):
        raise ValueError("file shortened while reading; use a frozen copy")

    monkeypatch.setattr(wr, "run_file", boom)
    argv = ["--logs-dir", str(tmp_path), "--day", "2026-12-03", "--quiet", "--out", str(tmp_path / "r.json")]
    assert wr.main(argv) == 2
    assert "cannot read" in capsys.readouterr().err
    assert not (tmp_path / "r.json").exists()  # no half-modelled report


def test_legacy_tape_is_a_separate_domain_and_can_be_ignored(tmp_path, capsys):
    prices = [(100.0 + 3 * m, 103.0 + 3 * m) for m in range(40)]
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices), legacy=True)
    out = tmp_path / "report.json"
    argv = ["--logs-dir", str(tmp_path), "--day", "2026-12-03", "--quiet", "--out", str(out)]
    assert wr.main(argv) == 0
    capsys.readouterr()
    report = json.loads(out.read_text())
    assert [d["clock"] for d in report["domains"]] == ["LEGACY_CHART"]
    assert any("LEGACY_CHART" in note for note in report["notes"])
    assert wr.main(argv + ["--no-legacy"]) == 2  # nothing left to model
    capsys.readouterr()


def test_demo_mode_runs_without_owner_data(tmp_path, capsys):
    rc = wr.main(["--demo", "--quiet", "--out", str(tmp_path / "report.json")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "SYNTHETIC DEMO TAPES" in out and "VERDICT GATE" in out
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["schema"] == wr.SCHEMA and report["domains"]
    assert all("sha256" in item for item in report["inputs"])


def test_fx_reference_keeps_every_day_not_only_the_last_file(tmp_path):
    """Keying the FX series by file kept only the last day, so earlier days had no quote."""
    day2 = DAY + timedelta(days=1)
    rows1 = [(T0 + 10 * i, 150.0, 150.01) for i in range(60)]
    rows2 = [(T0 + 86400 + 10 * i, 151.0, 151.01) for i in range(60)]
    f1 = write_tape(tmp_path / "s1_ticks_USDJPY_i_20261203.jsonl", rows1)
    f2 = write_tape(tmp_path / "s1_ticks_USDJPY_i_20261204.jsonl", rows2)
    files = [(day2, "USDJPY_i", f2, f2.stat().st_size), (DAY, "USDJPY_i", f1, f1.stat().st_size)]
    fx = wr.load_fx_references(files)
    series = fx["VERIFIED"]["USDJPY_i"]
    assert len(series.t) == 120 and series.ok
    assert series.bid_at(T0 + 300.0) == 150.0  # day 1 is still there
    assert series.bid_at(T0 + 86400 + 300.0) == 151.0


def test_random_time_control_enters_without_the_m5_rule(tmp_path):
    prices = [(2000.0, 2000.0)] * 40  # (open, close) per minute, flat: every body is zero
    path = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", minute_path(prices, spread=0.4))
    arms = wr.build_arms(wr.Config())
    args = dict(day=DAY, spec=GOLD, arms=arms, dump=None, day_index=0, sym_index=0, dom_base=0,
                fx={}, pools={a.name: wr.Pool() for a in arms})
    (aligned,) = wr.run_file(path, path.stat().st_size, Counter(), cfg=wr.Config(), **args)
    (control,) = wr.run_file(path, path.stat().st_size, Counter(), cfg=wr.Config(random_time=True), **args)
    assert aligned.candidates == 0  # the rule needs an M5 body; a flat tape has none
    assert control.candidates >= 10  # about one entry per warm minute, no M5 agreement needed
    assert wr._coin_side(60) in (-1, 1)
    assert wr._coin_side(60) == wr._coin_side(60)  # reproducible


def _stale_tape(tmp_path):
    rows = [(T0 + 60 * m + 5 * k, 2000.0, 2000.4) for m in range(20) for k in range(12)]
    cut_at = rows.index((T0 + 655, 2000.0, 2000.4))  # minute 10, the quote at 655 s
    burst = [(T0 + 300 + 5 * k, 2000.0, 2000.4) for k in range(6)]  # six quotes 5 minutes old
    rows = rows[:cut_at + 1] + burst + rows[cut_at + 1:]
    return write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", rows)


def test_stale_quotes_are_dropped_by_default_and_the_candle_history_is_kept(tmp_path):
    path = _stale_tape(tmp_path)
    arms = wr.build_arms(wr.Config())
    args = dict(day=DAY, spec=GOLD, arms=arms, dump=None, day_index=0, sym_index=0, dom_base=0,
                fx={}, pools={a.name: wr.Pool() for a in arms})
    (dropped,) = wr.run_file(path, path.stat().st_size, Counter(), cfg=wr.Config(), **args)
    assert dropped.counts["stale_dropped"] == 6
    (cut,) = wr.run_file(path, path.stat().st_size, Counter(), cfg=wr.Config(stale="cut"), **args)
    assert "stale_dropped" not in cut.counts
    assert wr.Config().stale == "drop"


def test_random_live_control_needs_a_moving_candle_and_matches_the_rule_trigger(tmp_path):
    flat = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl",
                      minute_path([(2000.0, 2000.0)] * 40, spread=0.4))
    args = dict(day=DAY, spec=GOLD, arms=wr.build_arms(wr.Config()), dump=None, day_index=0, sym_index=0,
                dom_base=0, fx={}, pools=None)
    args["pools"] = {a.name: wr.Pool() for a in args["arms"]}
    (all_minutes,) = wr.run_file(flat, flat.stat().st_size, Counter(), cfg=wr.Config(random_time=True), **args)
    (live,) = wr.run_file(flat, flat.stat().st_size, Counter(), cfg=wr.Config(random_time=True, random_live=True),
                          **args)
    # Flat tape: every entry is in a zero-ATR market. The all-minutes control takes them, the live-matched one doesn't.
    assert all_minutes.counts["zero_atr_entry"] >= 10
    assert live.candidates == 0

    moving = write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261204.jsonl",
                        minute_path([(2000.0, 2000.5), (2000.5, 2000.0)] * 20, spread=0.4))
    (aligned,) = wr.run_file(moving, moving.stat().st_size, Counter(), cfg=wr.Config(), **args)
    (live,) = wr.run_file(moving, moving.stat().st_size, Counter(), cfg=wr.Config(random_time=True, random_live=True),
                          **args)
    assert live.candidates >= 10
    assert live.counts["zero_atr_entry"] == 0
    assert aligned.candidates < live.candidates  # the rule also needs the M5 body to agree


def test_report_identifies_the_code_and_labels_each_entry_rule():
    rev = wr.code_revision()
    assert rev.startswith("script sha256:") and len(rev) == len("script sha256:") + 12
    assert "M5 body sign" in wr._entry_text(wr.Config())
    assert "no M5 rule" in wr._entry_text(wr.Config(random_time=True))
    assert "trigger" in wr._entry_text(wr.Config(random_time=True, random_live=True))
    assert "OPPOSITE" in wr._entry_text(wr.Config(fade=True))
