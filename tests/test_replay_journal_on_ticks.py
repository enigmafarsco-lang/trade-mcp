"""Hermetic tests for scripts/replay_journal_on_ticks.py.

The question under test is narrow and easy to get wrong: given a journal row
that already closed, does a WIDER stop change the outcome, and does the tool
notice when the tape and the journal do not describe the same world.

Every tape and journal is built here. Nothing reads a real log or sends an order.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "replay_journal_on_ticks", ROOT / "scripts" / "replay_journal_on_ticks.py"
)
assert SPEC and SPEC.loader
rj = importlib.util.module_from_spec(SPEC)
sys.modules["replay_journal_on_ticks"] = rj
SPEC.loader.exec_module(rj)

T0 = 1796288400.0   # 2026-12-03 09:00 UTC, so the tape is always 20261203


# ---------------------------------------------------------------- helpers


def write_tape(path: Path, prices: list[float], *, spread: float = 0.44,
               step: float = 1.0) -> None:
    with path.open("w", encoding="utf-8") as f:
        for i, px in enumerate(prices):
            f.write(json.dumps({"ts": T0 + i * step, "bid": round(px, 2),
                                "ask": round(px + spread, 2)}) + "\n")


def write_journal(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def buy_row(**over) -> dict:
    r = {"symbol": "XAUUSD_i", "side": "buy", "total_volume": 0.01,
         "avg_entry": 3600.0, "leg1_entry": 3600.0, "stop_initial": 3598.5,
         "opened_at": T0 + 1, "closed_at": T0 + 100, "exit_price": 3598.5,
         "net_pnl_usd": -1.5, "exit_reason": "stop_loss", "hold_seconds": 99,
         "atr_at_entry": 2.0, "peak_favorable": 0.2}
    r.update(over)
    return r


def dip_then_rally(depth: float = 1.2, rally: float = 2.0, n: int = 120) -> list[float]:
    """Price sinks `depth` then climbs `rally`. A 1.5-wide stop survives the dip."""
    out: list[float] = []
    px = 3600.0
    for i in range(n):
        px -= depth / 40.0 if i < 40 else 0.0
        if 40 <= i < 100:
            px += rally / 60.0
        out.append(px)
    while len(out) < 200:
        out.append(out[-1])
    return out


# ---------------------------------------------------------------- schema


def test_rows_without_stop_initial_are_counted_not_silently_dropped(tmp_path: Path) -> None:
    p = tmp_path / "j.jsonl"
    rows = [buy_row() for _ in range(3)]
    for r in rows:
        del r["stop_initial"]
    write_journal(p, rows)
    got, stats = rj.load_rows(p)
    assert got == []
    assert stats["no_stop"] == 3
    assert stats["usable"] == 0


def test_zero_distance_stop_is_rejected(tmp_path: Path) -> None:
    """stop_initial == avg_entry would divide the world by zero later on."""
    p = tmp_path / "j.jsonl"
    write_journal(p, [buy_row(stop_initial=3600.0)])
    got, stats = rj.load_rows(p)
    assert got == [] and stats["zero_dist"] == 1


def test_journal_time_accepts_offset_and_z(tmp_path: Path) -> None:
    assert rj.parse_time("2026-12-03T09:00:00+00:00") == rj.parse_time("2026-12-03T09:00:00Z")
    assert rj.parse_time(1_796_000_000) == 1_796_000_000.0
    assert rj.parse_time("nonsense") is None


# ---------------------------------------------------------------- the actual question


def test_a_wider_stop_survives_a_dip_the_original_stop_did_not(tmp_path: Path) -> None:
    prices = dip_then_rally(depth=1.2, rally=2.0)
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", prices)
    # original stop 1.5 below entry (survives nothing here: entry is 3600.44 ask)
    write_journal(tmp_path / "j.jsonl", [buy_row(
        avg_entry=prices[0] + 0.44, leg1_entry=prices[0] + 0.44,
        stop_initial=prices[0] + 0.44 - 0.8)])

    sims = []
    row = rj.load_rows(tmp_path / "j.jsonl")[0][0]
    s = rj.Sim(row=row)
    s.faithful = rj.Variant(k=1.0, level=row.stop)
    for k in (1.0, 4.0):
        level = row.entry - k * row.dist
        s.variants[k] = rj.Variant(k=k, level=level)
    sims.append(s)

    rj.replay(sims, [tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl"],
              mode="stop-only", max_hold=600)
    tight, wide = s.variants[1.0], s.variants[4.0]
    assert s.faithful.stopped, "the original stop must be touched by this tape"
    assert tight.stopped
    assert not wide.stopped, "a 4x stop must survive a 1.2 deep dip"
    assert s.pnl(wide, 100.0) > s.pnl(tight, 100.0)


def test_stop_is_checked_at_receipt_not_before_the_entry(tmp_path: Path) -> None:
    """A price that already sits past the stop before the trade opens is not a stop-out."""
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", [3500.0] * 10 + [3600.0] * 50)
    write_journal(tmp_path / "j.jsonl", [buy_row(
        opened_at=T0 + 20, closed_at=T0 + 55, exit_price=3600.0,
        net_pnl_usd=0.0, exit_reason="max_hold")])
    row = rj.load_rows(tmp_path / "j.jsonl")[0][0]
    s = rj.Sim(row=row)
    s.faithful = rj.Variant(k=1.0, level=row.stop)
    s.variants[1.0] = rj.Variant(k=1.0, level=row.stop)
    rj.replay([s], [tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl"],
              mode="stop-only", max_hold=600)
    assert not s.faithful.stopped


def test_an_unresolved_trade_is_marked_not_counted_as_a_win(tmp_path: Path) -> None:
    """Tape ends before max-hold: the variant must be finalised, and as unresolved."""
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", [3600.0] * 20)
    write_journal(tmp_path / "j.jsonl", [buy_row(
        opened_at=T0 + 1, closed_at=T0 + 19, exit_reason="max_hold")])
    row = rj.load_rows(tmp_path / "j.jsonl")[0][0]
    s = rj.Sim(row=row)
    s.faithful = rj.Variant(k=1.0, level=row.stop)
    s.variants[1.0] = rj.Variant(k=1.0, level=row.stop)
    info = rj.replay([s], [tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl"],
                     mode="stop-only", max_hold=10_000)
    assert info["unresolved"] == 1
    assert s.variants[1.0].exit_px == 3600.0


# ---------------------------------------------------------------- fail closed


def test_below_min_rows_refuses_to_report(tmp_path: Path) -> None:
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", [3600.0] * 50)
    write_journal(tmp_path / "j.jsonl", [buy_row()])
    rc = rj.main(["--journal", str(tmp_path / "j.jsonl"),
                  "--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i"])
    assert rc == 2, "1 clean row must not produce a stop-width verdict"


def test_missing_journal_is_an_error_not_an_empty_report(tmp_path: Path) -> None:
    assert rj.main(["--journal", str(tmp_path / "nope.jsonl"),
                    "--logs-dir", str(tmp_path)]) == 2


def test_no_tick_file_for_the_journal_day_is_an_error(tmp_path: Path) -> None:
    rows = [buy_row(opened_at=T0 + i, closed_at=T0 + 60 + i) for i in range(40)]
    # deliberately no tape written
    write_journal(tmp_path / "j.jsonl", rows)
    assert rj.main(["--journal", str(tmp_path / "j.jsonl"),
                    "--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i"]) == 2


def test_horizon_mode_refuses_a_wider_stop(tmp_path: Path, capsys) -> None:
    """A journal stop-out closes exactly at the touch: horizon + wider is a no-op."""
    rows = [buy_row(opened_at=T0 + 1 + i, closed_at=T0 + 100 + i) for i in range(40)]
    write_journal(tmp_path / "j.jsonl", rows)
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", [3600.0] * 400)
    rc = rj.main(["--journal", str(tmp_path / "j.jsonl"), "--logs-dir", str(tmp_path),
                  "--symbol", "XAUUSD_i", "--mode", "horizon", "--stops", "1", "2"])
    assert rc == 2
    assert "identical by construction" in capsys.readouterr().out


def test_gz_tape_is_replayed_like_a_plain_one(tmp_path: Path) -> None:
    import gzip
    body = "".join(json.dumps({"ts": T0 + i, "bid": 3600.0, "ask": 3600.44}) + "\n"
                   for i in range(30))
    with gzip.open(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl.gz", "wt",
                   encoding="utf-8") as f:
        f.write(body)
    n = sum(1 for _ in rj.iter_ticks(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl.gz"))
    assert n == 30


def test_a_wider_stop_on_a_winning_trade_can_only_be_identical_or_worse(tmp_path: Path) -> None:
    """The other half of the stop question, stated as a law rather than a story.

    When the journal closed a trade on a target, a WIDER stop can never improve
    it: the extra room is only ever filled by a worse price on the way out. If
    the tool ever reports 'better' for that trade, its sign is flipped.
    """
    prices = [3600.0, 3600.2, 3600.5, 3600.7, 3600.4, 3601.2] + [3601.2] * 100
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", prices)
    entry = 3600.44
    write_journal(tmp_path / "j.jsonl", [buy_row(
        avg_entry=entry, leg1_entry=entry, stop_initial=entry - 0.5,
        opened_at=T0 + 1, closed_at=T0 + 5, exit_price=3601.2,
        net_pnl_usd=0.76, exit_reason="target")])

    row = rj.load_rows(tmp_path / "j.jsonl")[0][0]
    s = rj.Sim(row=row)
    s.faithful = rj.Variant(k=1.0, level=row.stop)
    s.variants[1.0] = rj.Variant(k=1.0, level=row.stop)       # 3599.94, untouched
    s.variants[2.0] = rj.Variant(k=2.0, level=row.entry - 2 * row.dist)  # 3598.94
    rj.replay([s], [tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl"],
              mode="stop-only", max_hold=600)
    assert not s.variants[2.0].stopped
    # both buy variants leave at the same tape price on the same tick
    assert s.variants[2.0].exit_px == s.variants[1.0].exit_px
    assert s.pnl(s.variants[2.0], 100.0) == s.pnl(s.variants[1.0], 100.0)


def test_a_dip_that_kills_the_original_but_not_the_wider_stop_is_the_win_case(tmp_path: Path) -> None:
    prices = [3600.0, 3600.2, 3600.1, 3599.8, 3599.6, 3600.4, 3601.2, 3601.4] + [3601.4] * 100
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", prices)
    entry = 3600.44
    write_journal(tmp_path / "j.jsonl", [buy_row(
        avg_entry=entry, leg1_entry=entry, stop_initial=entry - 0.5,
        opened_at=T0 + 1, closed_at=T0 + 4, exit_price=3599.6,
        net_pnl_usd=-0.84, exit_reason="stop_loss")])
    row = rj.load_rows(tmp_path / "j.jsonl")[0][0]
    s = rj.Sim(row=row)
    s.faithful = rj.Variant(k=1.0, level=row.stop)
    s.variants[1.0] = rj.Variant(k=1.0, level=row.stop)
    s.variants[2.0] = rj.Variant(k=2.0, level=row.entry - 2 * row.dist)
    rj.replay([s], [tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl"],
              mode="stop-only", max_hold=600)
    assert s.faithful.stopped, "this is a genuine stop-out on the tape"
    assert not s.variants[2.0].stopped
    assert s.pnl(s.variants[2.0], 100.0) > row.pnl


def test_show_trades_and_csv_write_what_they_promise(tmp_path: Path) -> None:
    prices = [3600.0 + 0.01 * i for i in range(300)]
    write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", prices)
    rows = [buy_row(opened_at=T0 + 1 + i * 4, closed_at=T0 + 60 + i * 4,
                    exit_price=3600.5, net_pnl_usd=0.06, exit_reason="max_hold")
            for i in range(32)]
    write_journal(tmp_path / "j.jsonl", rows)
    csv_path = tmp_path / "out.csv"
    assert rj.main(["--journal", str(tmp_path / "j.jsonl"), "--logs-dir", str(tmp_path),
                    "--symbol", "XAUUSD_i", "--stops", "1", "1.5",
                    "--show-trades", "--csv", str(csv_path), "--json",
                    str(tmp_path / "o.json")]) == 0
    lines = csv_path.read_text().strip().splitlines()
    assert len(lines) == 1 + 32 * 2, "one header + one line per trade per stop"
    assert "k" in lines[0] and "delta" in lines[0]
    payload = json.loads((tmp_path / "o.json").read_text())
    assert payload["usable_rows"] == 32
    assert set(payload["variants"]) == {"k1", "k1.5"}
