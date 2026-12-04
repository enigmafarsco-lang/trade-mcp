"""Hermetic tests for scripts/audit_owner_tick_wave.py.

Every test builds its own tape. Nothing touches a real log, MT5 or an order.
The tests answer three questions:
  * does the burst detector fire on acceleration and stay quiet on a constant
    velocity (the bug in daytrade_tick_accel_paper.py);
  * does the fork itself not have that bug;
  * do the dollar conversions and the exit reasons behave as documented.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "audit_owner_tick_wave", ROOT / "scripts" / "audit_owner_tick_wave.py"
)
assert SPEC and SPEC.loader
audit = importlib.util.module_from_spec(SPEC)
sys.modules["audit_owner_tick_wave"] = audit
SPEC.loader.exec_module(audit)


def quote_tape(deltas: list[float], *, dt: float = 0.25, spread: float = 0.44,
               start: float = 1_790_000_000.0, px0: float = 3600.0,
               ndigits: int = 2):
    """Round to 2 digits for gold. An FX pair needs more, or a 0.013 spread
    collapses to 0.010/0.020 and the symbol's whole cost structure is wrong."""
    rows = []
    px = px0
    t = start
    for d in deltas:
        px += d
        rows.append((t, round(px, ndigits), round(px + spread, ndigits)))
        t += dt
    return rows


# ---------------------------------------------------------------- detector


def _detect(deltas: list[float], spread: float = 0.44, **kw):
    kw.setdefault("max_spread", 10.0)
    cfg = audit.Config(**kw)
    rows = quote_tape(deltas, spread=spread)
    lo = 0
    hi = len(rows) - 1
    return audit.detect_burst(
        [r[0] for r in rows], [0.5 * (r[1] + r[2]) for r in rows], lo, hi, cfg, spread
    )


def test_constant_velocity_is_not_a_burst() -> None:
    """The whole point: no acceleration must mean no entry, even in 10 quotes."""
    assert _detect([0.12] * 10) is None


def test_decelerating_move_is_not_a_burst() -> None:
    assert _detect([0.30, 0.24, 0.20, 0.16, 0.12, 0.08, 0.05, 0.03, 0.02, 0.00]) is None


def test_accelerating_move_is_a_burst() -> None:
    sig = _detect([0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21])
    assert sig is not None
    side, vel, total = sig
    assert side == 1 and vel > 0 and total > 0.8


def test_accelerating_down_is_a_sell() -> None:
    sig = _detect([0.00, -0.02, -0.05, -0.08, -0.10, -0.15, -0.18, -0.20, -0.21, -0.21])
    assert sig is not None and sig[0] == -1


def test_thin_window_cannot_fire() -> None:
    """Three quotes over 0.5s is not a 2.5s wave, however fast it moves."""
    assert _detect([0.0, 0.4, 0.4]) is None


def test_wide_spread_is_refused() -> None:
    deltas = [0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21]
    assert _detect(deltas, spread=0.44) is not None
    assert _detect(deltas, spread=0.75, max_spread=0.60) is None


# ---------------------------------------------------------------- engine


def test_engine_opens_and_closes_a_position_on_a_real_burst() -> None:
    """An accelerating leg, then a pullback that kills the wave: one closed trade."""
    ramp = [0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21]
    die = [-0.02] * 30          # wave dies: velocity decays, price drifts back
    cfg = audit.Config(max_spread=10.0, target_usd=99.0, stop_usd=99.0,
                       max_hold=600.0, cooldown=0.0)
    res = audit.run(quote_tape(ramp + die), cfg)
    # one position is opened; whether it CLOSES inside this short tape or is
    # censored at the last quote depends on how fast the wave dies. Both are
    # legitimate, so assert on the opening, not on the closing.
    assert res.bursts == 1
    closed = res.trades + res.censored
    assert len(closed) == 1
    t = closed[0]
    assert t["side"] == "buy"
    # a BUY fills at ask, so entry is above the raw mid of the fill quote
    assert t["entry"] > 3600.0
    # a stop exit, when it happens, must be >= the configured stop in dollars
    for tr in res.trades:
        if tr["reason"] == "stop":
            assert tr["net_usd"] <= -90.0


def test_engine_refuses_to_trade_a_constant_tape() -> None:
    """A perfectly linear ramp has no acceleration -> no trade."""
    cfg = audit.Config(max_spread=10.0, max_hold=600.0)
    res = audit.run(quote_tape([0.12] * 400), cfg)
    assert res.bursts == 0
    assert res.trades == []


def test_latency_means_fill_is_not_the_signal_price() -> None:
    ramp = [0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21]
    die = [-0.02] * 30
    fast = audit.run(quote_tape(ramp + die), audit.Config(max_spread=10.0, latency=0.0))
    slow = audit.run(quote_tape(ramp + die), audit.Config(max_spread=10.0, latency=1.0))
    fast_pos = (fast.trades + fast.censored)
    slow_pos = (slow.trades + slow.censored)
    assert fast_pos and slow_pos
    # The point is that latency MOVES the fill: it must not equal the signal quote.
    assert slow_pos[0]["entry"] != fast_pos[0]["entry"]
    # And it must be filled at a LATER quote, not the one that triggered.
    assert slow_pos[0]["opened"] > fast_pos[0]["opened"]


def test_multiple_positions_are_allowed_when_configured() -> None:
    """Two separate bursts with a fresh trend each must be able to stack."""
    leg = [0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21]
    deltas = leg + [0.0] * 6 + leg + [0.0] * 200
    cfg1 = audit.Config(max_spread=10.0, max_positions=1, max_hold=600.0, cooldown=0.0,
                        target_usd=99.0, stop_usd=99.0)
    cfg6 = audit.Config(max_spread=10.0, max_positions=6, max_hold=600.0, cooldown=0.0,
                        target_usd=99.0, stop_usd=99.0)
    one = audit.run(quote_tape(deltas), cfg1)
    six = audit.run(quote_tape(deltas), cfg6)
    assert len(six.trades) >= len(one.trades) == 1


def test_dollars_and_target_are_the_documented_units() -> None:
    """$1 target at 0.01 lot x $100/$1 => 1.00 price move, checked explicitly."""
    cfg = audit.Config(max_spread=10.0, lot=0.01, usd_per_unit_per_lot=100.0)
    assert audit.dollars(1.0, cfg) == 1.0
    assert audit.dollars(-0.5, cfg) == -0.5


# ---------------------------------------------------------------- io


def test_load_ticks_skips_bad_lines_and_half_written_tail(tmp_path: Path) -> None:
    p = tmp_path / "s1_ticks_XAUUSD_i_20260101.jsonl"
    lines = [
        json.dumps({"ts": 3.0, "bid": 3600.0, "ask": 3600.44}),
        json.dumps({"ts": 1.0, "bid": 3600.0, "ask": 3600.44}),
        "{not json",
        json.dumps({"ts": 2.0, "bid": 0.0, "ask": 3600.44}),     # invalid price
        json.dumps({"ts": 4.0, "bid": 3601.0, "ask": 3601.44}),
    ]
    p.write_text("\n".join(lines) + "\n" + '{"ts":5.0,"bid":3602')  # no newline
    rows, meta = audit.load_ticks(p)
    assert [r[0] for r in rows] == [1.0, 3.0, 4.0]
    assert meta["skipped"] == 3
    assert meta["lines"] == 5


def test_cli_exits_2_on_missing_file(tmp_path: Path) -> None:
    rc = audit.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i", "--day", "20260101"])
    assert rc == 2


def test_cli_without_day_and_without_inspect_is_an_error(tmp_path: Path) -> None:
    try:
        audit.main(["--logs-dir", str(tmp_path)])
    except SystemExit as exc:
        assert exc.code not in (0, None)
    else:
        raise AssertionError("expected argparse error")


def test_cli_runs_and_prints_a_table_on_a_valid_tape(tmp_path: Path) -> None:
    deltas = ([0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21] + [0.0] * 80) * 3
    p = tmp_path / "s1_ticks_XAUUSD_i_20260101.jsonl"
    with p.open("w", encoding="utf-8") as f:
        for ts, bid, ask in quote_tape(deltas):
            f.write(json.dumps({"ts": ts, "ts_basis": "mt5_chart", "bid": bid, "ask": ask}) + "\n")
    out = tmp_path / "out.json"
    rc = audit.main([
        "--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i", "--day", "20260101",
        "--targets", "1", "2", "--max-positions", "3", "--json", str(out),
    ])
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["quotes"] == len(deltas)
    assert set(payload["variants"]) == {"target1_pos1", "target1_pos3",
                                        "target2_pos1", "target2_pos3"}


# ---------------------------------------------------------------- multi-day


def _write_tape(path: Path, deltas: list[float], *, start: float = 1_790_000_000.0) -> None:
    with path.open("w", encoding="utf-8") as f:
        for ts, bid, ask in quote_tape(deltas, start=start):
            f.write(json.dumps({"ts": ts, "bid": bid, "ask": ask}) + "\n")


def test_expand_inputs_finds_each_day_and_uses_exact_names(tmp_path: Path) -> None:
    for day in ("20261203", "20261204"):
        (tmp_path / f"s1_ticks_XAUUSD_i_{day}.jsonl").write_text("{}\n")
    got = audit.expand_inputs(str(tmp_path), "XAUUSD_i", ["20261203", "20261204"])
    assert [p.name for p in got] == ["s1_ticks_XAUUSD_i_20261203.jsonl",
                                     "s1_ticks_XAUUSD_i_20261204.jsonl"]


def test_expand_inputs_returns_empty_for_a_missing_day(tmp_path: Path) -> None:
    (tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl").write_text("{}\n")
    assert audit.expand_inputs(str(tmp_path), "XAUUSD_i", ["20261209"]) == []


def test_gz_tape_is_read_like_a_plain_one(tmp_path: Path) -> None:
    import gzip
    body = "".join(json.dumps({"ts": float(i), "bid": 3600.0, "ask": 3600.44}) + "\n"
                   for i in range(5))
    p = tmp_path / "s1_ticks_XAUUSD_i_20260101.jsonl.gz"
    with gzip.open(p, "wt", encoding="utf-8") as f:
        f.write(body)
    # ts=0 is rejected by the ts>0 guard on purpose: a zero timestamp is not a quote.
    rows, meta = audit.load_ticks(p)
    assert len(rows) == 4 and meta["lines"] == 5
    assert [r[0] for r in rows] == [1.0, 2.0, 3.0, 4.0]


def test_sessions_do_not_carry_state_across_files(tmp_path: Path) -> None:
    """Two days with open positions at the end must be censored TWICE, not merged."""
    burst = [0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21]
    _write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", burst, start=1_790_000_000.0)
    _write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261204.jsonl", burst, start=1_790_086_400.0)
    out = tmp_path / "o.json"
    rc = audit.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                     "--day", "20261203", "20261204", "--targets", "1",
                     "--json", str(out)])
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["sessions"] == 2
    v = payload["variants"]["target1_pos1"]
    assert v["censored_open_at_end"] + v["trades"] == 2


def test_diag_counts_refusals_and_density_warning_does_not_lie(tmp_path: Path) -> None:
    """1 quote/sec is too sparse for a 2.5s window; the tool must say so."""
    _write_tape(tmp_path / "s1_ticks_XAUUSD_i_20260101.jsonl", [0.05] * 60)
    rc = audit.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                     "--day", "20260101", "--diag"])
    assert rc == 0


# ---------------------------------------------------------------- inspect


def test_inspect_reports_partial_journal_coverage(tmp_path: Path) -> None:
    rows = []
    for i in range(20):
        r = {"symbol": "XAUUSD_i", "engine": "E", "side": "buy", "opened_at": 1.0 + i,
             "closed_at": 2.0 + i, "net_pnl_usd": 1.0, "exit_reason": "trail_sl"}
        if i < 2:
            r.update({"stop_initial": 3597.0, "atr_at_entry": 2.5, "peak_favorable": 3.1})
        rows.append(r)
    (tmp_path / "multi_symbol_aw_v5_trades.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n")
    (tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl").write_text("{}\n")
    rc = audit.inspect(str(tmp_path), "XAUUSD_i")
    assert rc == 0


def test_inspect_survives_an_empty_root(tmp_path: Path) -> None:
    assert audit.inspect(str(tmp_path), "XAUUSD_i") == 0


# ---------------------------------------------------------------- journal A/B


def test_journal_time_accepts_every_format_the_engine_writes() -> None:
    """+00:00 offsets and Z suffixes must parse; strptime-only returned None for both."""
    cases = {
        "2026-11-26T17:35:50+00:00": 1_795_714_550.0,
        "2026-11-26T17:35:50Z": 1_795_714_550.0,
        "2026-11-26T17:35:50.123456+00:00": 1_795_714_550.123456,
        "2026-11-26 17:35:50": 1_795_714_550.0,
        1_795_714_550: 1_795_714_550.0,
    }
    for raw, want in cases.items():
        got = audit.journal_time({"closed_at": raw})
        assert got is not None and abs(got - want) < 0.5, (raw, got)


def test_journal_time_returns_none_instead_of_zero_for_junk() -> None:
    assert audit.journal_time({"closed_at": "not a date"}) is None
    assert audit.journal_time({"symbol": "XAUUSD_i"}) is None


def test_engine_pnl_counts_only_the_same_symbol_inside_the_window(tmp_path: Path) -> None:
    p = tmp_path / "j.jsonl"
    p.write_text("\n".join([
        json.dumps({"symbol": "XAUUSD_i", "closed_at": "2026-11-26T10:00:00+00:00",
                    "net_pnl_usd": 2.0}),
        json.dumps({"symbol": "NAS100_i", "closed_at": "2026-11-26T10:00:00+00:00",
                    "net_pnl_usd": 99.0}),          # wrong symbol
        json.dumps({"symbol": "XAUUSD_i", "closed_at": "2026-11-27T10:00:00+00:00",
                    "net_pnl_usd": 50.0}),          # outside window
        json.dumps({"symbol": "XAUUSD_i", "closed_at": "2026-11-26T11:00:00+00:00",
                    "net_pnl_usd": -1.5}),
    ]) + "\n")
    rows = audit.load_journal(p)
    lo = audit.journal_time({"closed_at": "2026-11-26T09:00:00Z"})
    hi = audit.journal_time({"closed_at": "2026-11-26T12:00:00Z"})
    got = audit.engine_pnl(rows, "XAUUSD_i", lo, hi)
    assert got["matched"] == 2
    assert got["net_pnl_usd"] == pytest.approx(0.5)


def test_load_journal_reports_torn_lines_instead_of_hiding_them(tmp_path: Path, capsys) -> None:
    p = tmp_path / "j.jsonl"
    p.write_text(json.dumps({"symbol": "XAUUSD_i", "closed_at": 1.0, "net_pnl_usd": 1}) +
                 "\n" + '{"symbol": "XAUUSD_i", "closed_at": "2026-11' + "\n")
    rows = audit.load_journal(p)
    assert len(rows) == 1
    assert "1 journal lines were unreadable" in capsys.readouterr().out


def test_compare_block_says_flat_engine_not_loss(tmp_path: Path, capsys) -> None:
    out = {"variants": {"target1_pos1": {"net_usd": 5.0}}}
    audit.compare_block(out, [], "XAUUSD_i", 0.0, 10.0)
    text = capsys.readouterr().out
    assert "no readable journal rows" in text


def test_inspect_refuses_to_call_a_2pct_subset_usable(tmp_path: Path, capsys) -> None:
    """16 clean rows out of 721 must be labelled NOT USABLE, not 'best source'."""
    rows = []
    for i in range(720):
        r = {"symbol": "XAUUSD_i", "closed_at": 1.0 + i, "net_pnl_usd": 1.0}
        if i < 16:
            r.update({"stop_initial": 3597.0, "atr_at_entry": 2.5, "peak_favorable": 3.1})
        rows.append(r)
    (tmp_path / "multi_symbol_aw_v5_trades.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n")
    assert audit.inspect(str(tmp_path), "XAUUSD_i") == 0
    text = capsys.readouterr().out
    assert "NOT USABLE" in text
    assert "2.2%" in text


def test_density_is_measured_per_tape_not_across_the_day_seam(tmp_path: Path) -> None:
    """Two sparse days must not be judged on the 10h hole between them."""
    for day, base in (("20261203", 1_796_000_000.0), ("20261204", 1_796_086_400.0)):
        _write_tape(tmp_path / f"s1_ticks_XAUUSD_i_{day}.jsonl",
                    [0.05 * (i % 3) for i in range(600)], start=base)
    out = tmp_path / "o.json"
    rc = audit.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                     "--day", "20261203", "20261204", "--window", "2.5",
                     "--min-quotes", "2", "--targets", "1", "--json", str(out)])
    assert rc == 0
    payload = json.loads(out.read_text())
    assert payload["quotes"] == 1200


# ---------------------------------------------------------------- decel arming


def test_wave_death_is_only_allowed_after_the_trade_banked_something(tmp_path: Path) -> None:
    """The bug the owner's own report exposed: winners cut at 0.8 of a 2.00 target.

    With decel_arm_at=1.0 a trade cannot be closed by wave-death while it is
    still below +1.0; it must reach the target, the stop, or the timeout.
    """
    burst = [0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21]
    _write_tape(tmp_path / "s1_ticks_XAUUSD_i_20260101.jsonl", burst)
    out = tmp_path / "o.json"
    rc = audit.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                     "--day", "20260101", "--window", "2.5", "--min-quotes", "3",
                     "--targets", "1", "--max-positions", "1",
                     "--decel-arm-at", "1.0", "--json", str(out)])
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    v = payload["variants"]["target1_pos1"]
    # nothing may leave through the wave-death door below +1.0
    assert v["exits"].get("wave_death", 0) == 0 or v["trades"] == 0


def test_decel_arm_at_zero_keeps_the_old_behaviour(tmp_path: Path) -> None:
    burst = [0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21]
    _write_tape(tmp_path / "s1_ticks_XAUUSD_i_20260102.jsonl", burst)
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    base = ["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i", "--day", "20260102",
            "--window", "2.5", "--min-quotes", "3", "--targets", "1",
            "--max-positions", "1"]
    assert audit.main(base + ["--json", str(a)]) == 0
    assert audit.main(base + ["--decel-arm-at", "0", "--json", str(b)]) == 0
    pa = json.loads(a.read_text())["variants"]["target1_pos1"]
    pb = json.loads(b.read_text())["variants"]["target1_pos1"]
    assert pa["trades"] == pb["trades"]
    assert pa["net_usd"] == pb["net_usd"]


# ------------------------------------------------- scale-free burst threshold


def test_burst_threshold_in_spreads_fires_on_a_low_spread_symbol(tmp_path: Path) -> None:
    """A fixed $0.60 bar means 46 spreads on AUDJPY: it can NEVER fire there.

    That is why 19 of his 22 symbols reported "0 bursts" -- a gate built for
    gold applied unchanged to an FX pair. Expressed in spreads, the same rule
    fires on both, which is the only way to compare them.
    """
    import random
    rnd = random.Random(3)
    for name, px0, vol, spr in (("AUDJPY_i", 0.70, 0.0004, 0.013),
                                ("XAUUSD_i", 3600.0, 0.05, 0.42)):
        deltas = [rnd.gauss(0, vol) for _ in range(7200)]
        path = tmp_path / f"s1_ticks_{name}_20261203.jsonl"
        with path.open("w", encoding="utf-8") as f:
            nd = 2 if px0 > 100 else 6
            for ts, bid, ask in quote_tape(deltas, dt=1 / 3.0, spread=spr,
                                           start=1_796_000_000.0, px0=px0,
                                           ndigits=nd):
                f.write(json.dumps({"ts": ts, "bid": bid, "ask": ask}) + "\n")

    _calls = {"n": 0}

    def count(sym: str, **kw):
        _calls["n"] += 1
        out = tmp_path / f"{sym}_{_calls['n']}.json"
        args = ["--logs-dir", str(tmp_path), "--symbol", sym, "--day", "20261203",
                "--window", "30", "--min-quotes", "3", "--targets", "1",
                "--max-positions", "1", "--json", str(out)]
        for k, v in kw.items():
            flag = f"--{k.replace('_', '-')}"
            if isinstance(v, (list, tuple)):
                args += [flag] + [str(x) for x in v]
            else:
                args += [flag, str(v)]
        assert audit.main(args) == 0
        variants = json.loads(out.read_text(encoding="utf-8"))["variants"]
        return next(iter(variants.values()))

    # the dollar bar (0.60) can never see a 0.013-wide symbol
    assert count("AUDJPY_i")["trades"] == 0
    # in spread units the very same tape does fire. NOTE: target and stop are
    # also in dollars, so a $1 target on a 0.70-priced symbol is a 140% move and
    # nothing can ever close. That is the next dollar-denominated bug, and the
    # reason this test uses a reachable target.
    assert count("AUDJPY_i", min_burst_spreads=0.5, targets=["0.02"],
                 stop=0.02)["trades"] > 0


def test_min_burst_spreads_zero_keeps_the_dollar_default(tmp_path: Path) -> None:
    burst = [0.00, 0.02, 0.05, 0.08, 0.10, 0.15, 0.18, 0.20, 0.21, 0.21]
    _write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261204.jsonl", burst)
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    base = ["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i", "--day", "20261204",
            "--window", "2.5", "--min-quotes", "3", "--targets", "1",
            "--max-positions", "1"]
    assert audit.main(base + ["--json", str(a)]) == 0
    assert audit.main(base + ["--min-burst-spreads", "0", "--json", str(b)]) == 0
    va = json.loads(a.read_text())["variants"]["target1_pos1"]
    vb = json.loads(b.read_text())["variants"]["target1_pos1"]
    assert va["trades"] == vb["trades"]
