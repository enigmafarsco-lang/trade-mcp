"""File handoff, executable two-sided accounting and coverage controls. No terminal calls."""

from __future__ import annotations

import gzip
import json
import shutil
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import capture_native_shadow as cap  # noqa: E402
import daytrade_m1_paper_window as reader  # noqa: E402
import read_native_shadow as read  # noqa: E402

from trade_mcp.native_observation import T2_START  # noqa: E402

T = 1609502400.0


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("vol", [0.01, 0.03])
def test_equal_exposure_clock_after_costs(sign, vol):
    # Mirror ask/bid around 100 when selling. Half/full reduction; no fictional re-entry.
    def frame(bid, ask, credit, debit):
        b, a = (bid, ask) if sign == 1 else (200 - ask, 200 - bid)
        return {"bid": b, "ask": a, "units": [credit, debit]}

    first = frame(99, 100, 98, 100)
    action = frame(97, 98, 100, 110)
    close = frame(92, 94, 120, 125)
    w = read.Parent({"vol": vol}, first, sign, 0.01, action=action)
    fee = 4
    hold = vol * (-8 * 125 - fee)
    reduce = (vol - 0.01) * (-8 * 125 - fee) + 0.01 * (-3 * 110 - fee)
    hedge = hold + 0.01 * (3 * 120 - fee)  # short at 97, cover at 94; not a mark at the mid
    assert w.nets(close, fee) == pytest.approx([hold, reduce, hedge])
    stress = w.nets(close, fee, 0.5)
    assert stress == pytest.approx(
        [
            hold - vol * 175,
            reduce - vol * 50 - (vol - 0.01) * 125 - 0.01 * 55,
            hedge - vol * 175 - 0.01 * (55 + 125),
        ]
    )
    assert read.action_size(vol, {"min": 0.01, "step": 0.01}) == 0.01


def test_same_units_equal_gross_exposure_but_hedge_pays_exit_spread_and_own_fee():
    for end in (75, 100, 120):  # same identity on losses AND recoveries

        def f(b, s):
            return {"bid": b, "ask": b + s, "units": [100, 100]}

        w = read.Parent({"vol": 0.05}, f(100, 0.2), 1, 0.02, action=f(90, 0.8))
        _, cut, hedge = w.nets(f(end, 0.3), 7)
        assert hedge - cut == pytest.approx(-0.02 * (0.3 * 100 + 7))
    assert read.action_size(0.03, {"min": 0.02, "step": 0.01}) is None  # illegal remainder
    assert read.action_size(0.01, {"min": None, "step": 0.01}) is None


def test_fx_no_forward_or_stale_substitution_no_unverified_contract():
    j = {"bid": 100.0, "ask": 101.0}
    e = {"bid": 140.0, "ask": 143.0}
    q = {"USDJPY_i": j, "EURJPY_i": e}
    spec = cap.economic_spec({"currency_profit": "EUR", "contract_size": 1000})
    evidence = {}
    assert cap.fx_units(spec, q, fresh=set(q), evidence=evidence) == pytest.approx(
        [1000 * 140 / 101, 1430]
    )
    assert evidence == q
    assert cap.fx_units(spec, q, fresh={"EURJPY_i"}, evidence={}) is None
    spec["ccy"] = "JPY"
    assert cap.fx_units(spec, q, fresh={"USDJPY_i"}, evidence={}) == pytest.approx([1000 / 101, 10])
    assert cap.fx_units(cap.economic_spec({}), q, fresh=set(q), evidence={}) is None
    spec.update(ccy="USD", tick_size=0.01, tick_value=1)
    assert cap.fx_units(spec, q, fresh=set(q), evidence={}) is None


def fixture_run(dirpath, mp, *, start=T):
    """Exercise both CLIs. Only the MCP transport, time and job scheduling are substitutes."""
    calls = []
    clock = SimpleNamespace(t=start)

    def sleep(secs):
        clock.t += secs

    clock.monotonic = clock.time = lambda: clock.t
    clock.sleep = sleep
    mp.setattr(cap, "time", clock)
    mp.setattr(cap.signal, "signal", lambda *_: None)
    mp.setenv("RESEARCH_REV", "toy-pin")
    mp.setenv("TRADE_MCP_ALLOW_TRADING", "true")
    mp.setenv("TRADE_MCP_PAPER_TRADING", "false")
    mp.setenv("TRADE_MCP_MCP_TOKEN", "local-fixture-only")
    mp.setenv("TRADE_MCP_MCP_URL", "http://127.0.0.1:22346/mcp")

    class Client(reader.McpHttpClient):
        def connect(self):
            return self

        def call_tool(self, name, args):
            calls.append(name)
            i = int(clock.t - start)
            if name == "terminal_get_info":
                body = {"terminal": {"connected": True}}
            elif name == "get_time_information":
                iso = datetime.fromtimestamp(clock.t, timezone.utc).isoformat()
                body = {"utc_time": iso, "trade_server_time": iso}
            elif name == "get_marketwatch_symbols":
                px = 3599 + 0.0055 * i if i < 300 else 3600.3 - 0.22 * max(0, i - 310)
                body = {
                    "symbols": [
                        dict(
                            name=cap.GOLD,
                            bid=px - 0.05,
                            ask=px + 0.05,
                            currency_profit="USD",
                            trade_contract_size=100,
                            volume_min=0.01,
                            volume_step=0.01,
                            digits=2,
                            trade_tick_size=0.01,
                            trade_tick_value=1,
                        )
                    ]
                }
            elif name == "get_chart_history":
                bars = []
                for m in range(-180, i // 60 + 1):
                    px = 3600 + max(m // 5, -8) * 1.2 if m < 0 else 3600
                    if m == i // 60:
                        px = 88888  # forming bar MUST NOT be used
                    stamp = datetime.fromtimestamp(start + 60 * m, timezone.utc).isoformat()
                    bars.append(
                        dict(
                            time=stamp,
                            open=px - 0.3,
                            high=px + 0.4,
                            low=px - 4,
                            close=px,
                            tick_volume=100,
                        )
                    )
                body = {"candles": bars}
            else:
                pytest.fail(f"unexpected MCP operation: {name}")
            return {"structuredContent": body, "isError": False}

    class History:
        def __init__(self, factory, symbols):
            self.feed = factory()
            self.results = {}

        def submit(self, sym, label, stamp, clock, *, missing_quote):
            assert not missing_quote
            self.feed.chart_clock = clock
            bars = cap.paper._fetch_m1_bars_4h(self.feed, symbol=sym, now_label=label)
            self.results[sym] = ({}, bars, stamp)

        def collect(self):
            old, self.results = self.results, {}
            return old

        def close(self):
            pass

    mp.setattr(reader, "McpHttpClient", Client)
    mp.setattr(cap.paper, "_BackgroundM1Refresh", History)
    rc = cap.main(
        [
            "--dir",
            str(dirpath),
            "--symbols",
            cap.GOLD,
            "NAS100_i",
            "--minutes",
            "6",
            "--poll-seconds",
            "1",
        ]
    )
    assert rc == 0
    assert set(calls) == {
        "terminal_get_info",
        "get_time_information",
        "get_marketwatch_symbols",
        "get_chart_history",
    }
    return sorted(dirpath.glob("native-shadow-*.gz"))[-1]


@pytest.fixture(scope="module")
def fixture_rows(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        return records(fixture_run(tmp_path_factory.mktemp("native-shadow-input"), mp))


def records(path):
    with gzip.open(path, "rt") as fh:
        return [json.loads(line) for line in fh]


def save(path, rows):
    with gzip.open(path, "wt") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def test_fresh_capture_and_paired_readout(tmp_path, monkeypatch, capsys):
    path = fixture_run(tmp_path, monkeypatch)
    assert path.stat().st_mode & 0o777 == 0o600
    rows = records(path)
    assert "local-fixture-only" not in str(rows)
    assert rows[0]["orders"] == 0 and rows[1]["engines"]["M5_EMA_PULLBACK_PRO"]["atr_len"] == 10
    assert rows[-1]["coverage"]["NAS100_i"]["no_quote"] == 360
    assert not list(tmp_path.glob("*.partial"))

    def run(*args):
        return read.main(
            [
                "--dir",
                str(tmp_path),
                "--fee-per-lot",
                "0",
                "--symbol-fee",
                "XAUUSD_i=3",
                "--pairs",
                *args,
            ]
        )

    assert run() == 0
    out = capsys.readouterr().out
    pair = json.loads(next(line[5:] for line in out.splitlines() if line.startswith("PAIR ")))
    assert pair["net"] == pytest.approx([-6.73, -5.19, -5.32]) and pair["exit_reason"] == "hard_sl"
    assert "NO_PAIRS PAPER" in out and "END pairs=1" in out
    assert '"right_censored": 1' in out  # VSNAP re-entry after stop is never a second hedge
    other = tmp_path / "native-shadow-second.jsonl.gz"
    # No second result from the same session/overlapping sessions or mismatched revisions/knobs.
    shutil.copyfile(path, other)
    assert run() == 2 and "duplicate session" in capsys.readouterr().err
    rows[0]["session"] = rows[-1]["session"] = "second"
    save(other, rows)
    assert run() == 2 and "overlapping" in capsys.readouterr().err
    for r in rows:
        if "utc" in r:
            r["utc"] += 86400
    save(other, rows)
    assert run() == 0 and "distinct_paired_utc_days=2" in capsys.readouterr().out
    rows[1]["engines"]["M5_EMA_PULLBACK_PRO"]["atr_len"] = 6
    save(other, rows)
    assert run() == 2 and "mixed effective" in capsys.readouterr().err
    other.unlink()
    monkeypatch.setenv("RESEARCH_REV", "different")
    assert run() == 2 and "revision" in capsys.readouterr().err


def test_cannot_price_missing_partial_or_truncated_trace(tmp_path, monkeypatch, capsys):
    args = ["--dir", str(tmp_path), "--fee-per-lot", "1"]
    assert read.main(args) == 2
    (tmp_path / "native-shadow-foo.jsonl.gz.partial").write_bytes(b"unfinished")
    assert read.main(args) == 2 and "UNFINISHED" in capsys.readouterr().err
    path = fixture_run(tmp_path, monkeypatch)
    rows = records(path)
    save(path, rows[:-1])
    assert read.main(args) == 2 and "unfinished capture" in capsys.readouterr().err
    save(path, rows)
    raw = path.read_bytes()
    path.write_bytes(raw[:-8])
    assert read.main(args) == 2 and "no totals" in capsys.readouterr().err


@pytest.mark.parametrize(
    "change,reason",
    [
        ("gap", "gap_or_clock"),
        ("flip", "not_actionable_or_no_longer_red"),
        ("spread", "action_fill_spread"),
        ("fx", "missing_fx_or_economics"),
        ("late", "delayed_or_conflicted_action"),
        ("close", "exit_quote_or_native_pnl_mismatch"),
        ("carry", "overnight_carry_unpriced"),
        ("partial", "changed_exposure"),
    ],
)
def test_path_exclusions_are_not_replaced_by_a_later_winner(change, reason, fixture_rows):
    rows = deepcopy(fixture_rows)
    config = next(x for x in rows if x["kind"] == "config")
    frames = [x for x in rows if x["kind"] == "frame"]
    d = next(f for f in frames if any(x["status"] == "occupancy" for x in f["decisions"]))
    action = frames[frames.index(d) + 1]
    close = next(f for f in frames if any(e["type"] == "CLOSE_ALL" for e in f["events"]))
    if change == "gap":
        action["utc"] -= 3
    elif change == "flip":
        action["bid"] += 20
        action["ask"] += 20
    elif change == "spread":
        d["decisions"][0]["fill_spread_cap"] = 0.01
    elif change == "fx":
        action["units"] = None
    elif change == "late":
        action["utc"] += 6
    elif change == "partial":
        action["parents"][0]["partial"] = True
    elif change == "close":
        close["events"][0]["wave"]["net_pnl_usd"] += 1
    elif change == "carry":
        for f in frames:
            f["utc"] += 86400 - int(d["utc"] % 86400)
    s = read.SymbolStudy(config, "toy", 3, 0.5)
    for f in frames:
        s.frame(f)
    assert s.c["excluded:" + reason] and s.c["selected_parents"] == 1 and not s.pairs


def test_reserved_days_and_no_execute_flag(monkeypatch, tmp_path):
    monkeypatch.setattr(cap, "time", SimpleNamespace(time=lambda: T2_START))
    monkeypatch.setattr(
        cap, "ReadOnlyNativeFeed", lambda *_args, **_kwargs: pytest.fail("no feed on holdout")
    )
    for extra in ([], ["--execute-demo"]):
        with pytest.raises(SystemExit) as exc:
            cap.main(["--dir", str(tmp_path), *extra])
        assert exc.value.code == 2
    assert not list(tmp_path.iterdir())


def test_same_side_is_only_in_prespecified_either_sensitivity(fixture_rows):
    rows = deepcopy(fixture_rows)
    cfg = next(r for r in rows if r["kind"] == "config")
    primary = read.SymbolStudy(cfg, "toy", 3, 0.5)
    either = read.SymbolStudy(cfg, "toy", 3, 0.5, signal_side="either")
    for f in rows:
        if f["kind"] != "frame":
            continue
        for d in f["decisions"]:
            if d["status"] == "occupancy":
                d["side"] = "buy"
        primary.frame(f)
        either.frame(f)
    assert not primary.pairs and primary.c["offer:same_side"] > 0
    assert len(either.pairs) == 1 and either.pairs[0]["decision"]["signal_side"] == "buy"
    assert either.pairs[0]["net"] == pytest.approx(
        [-6.73, -5.19, -5.32]
    )  # still HEDGE, not a BUY add
