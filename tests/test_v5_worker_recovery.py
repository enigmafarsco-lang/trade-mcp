"""Offline regressions for the live process, manual-close and late-history boundaries."""

from __future__ import annotations

import json
import multiprocessing as mp
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from trade_mcp import paper_closes, studio_app
from trade_mcp.multi_symbol_aw_v4 import NormalizedAllWeatherV5
from trade_mcp.worker_lock import live_worker_lock, worker_running, worker_session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import daytrade_gold_demo_live as gold  # noqa: E402
import daytrade_multi_symbol_live as multi  # noqa: E402


def _hold_worker(root, name, ready):
    with live_worker_lock(root, name):
        ready.set()
        time.sleep(30)


@pytest.mark.parametrize(("name", "cli"), [("multi_paper", multi), ("gold_demo", gold)])
def test_external_worker_is_never_started_twice_or_adopted(tmp_path, monkeypatch, name, cli):
    ctx = mp.get_context("spawn")  # exercises independent handles even on POSIX
    ready = ctx.Event()
    proc = ctx.Process(target=_hold_worker, args=(tmp_path, name, ready))
    proc.start()
    try:
        assert ready.wait(8)
        monkeypatch.setattr(cli, "ROOT", tmp_path)
        monkeypatch.setattr(
            cli, "_run_live", lambda *a: pytest.fail("duplicate reached live setup")
        )
        assert cli.main([]) == 2
        supervisor = studio_app.ProcessSupervisor(tmp_path)
        assert supervisor.status()["workers"][name]["external"]
        assert not supervisor.start_worker(name, ["must-not-launch"], cmd_label="duplicate")["ok"]
        assert not supervisor.stop_worker(name)["ok"]
        supervisor.stop_all()
        assert proc.is_alive()
        assert worker_running(tmp_path, name)
        other = "multi_paper" if name == "gold_demo" else "gold_demo"
        with live_worker_lock(tmp_path, other):
            assert worker_running(tmp_path, other)
        # Offline mock doesn't hold/consume the live lock or touch MT5.
        monkeypatch.setattr(cli, "_run_mock", lambda *args: 0)
        assert cli.main(["--mock"]) == 0
        if cli is multi:
            monkeypatch.setattr(cli, "_run_replay", lambda *args: 0)
            assert cli.main(["--replay"]) == 0
        else:
            monkeypatch.setattr(cli, "_run_preflight", lambda *args: 0)
            assert cli.main(["--preflight"]) == 0
    finally:
        proc.terminate()
        proc.join(5)
    assert not proc.is_alive()
    assert not worker_running(tmp_path, name)
    with live_worker_lock(tmp_path, name):  # crash recovery without deleting stale PID/lock files
        assert worker_running(tmp_path, name)


def test_two_studios_race_to_start_one_owned_worker(tmp_path):
    a, b = (studio_app.ProcessSupervisor(tmp_path) for _ in range(2))
    cmd = [
        sys.executable,
        "-c",
        f"""
import sys, time
from pathlib import Path
sys.path.insert(0, {str(ROOT / "src")!r})
from trade_mcp.worker_lock import live_worker_lock
with live_worker_lock(Path.cwd(), 'multi_paper'):
    time.sleep(20)
""",
    ]
    barrier = threading.Barrier(2)

    def start(sup):
        barrier.wait(timeout=3)
        return sup.start_worker("multi_paper", cmd, cmd_label="test worker")

    try:
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(start, (a, b)))
        assert sum(r["ok"] for r in results) == 1
        assert worker_running(tmp_path, "multi_paper")
    finally:
        a.stop_all()
        b.stop_all()
    assert not worker_running(tmp_path, "multi_paper")


def test_manual_close_result_uses_engine_fill_and_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(studio_app, "_live_session", lambda root, name: "fixture")
    symbol = "NAS100_i"
    engine = NormalizedAllWeatherV5(
        symbol, price_scale=10, usd_per_price_unit=5, wave_model="m5_pullback_only"
    )
    engine.m5_engine.basket = {
        "wave_id": 7,
        "side": "buy",
        "avg_entry": 102,
        "total_volume": 0.4,
        "stop": 95,
        "opened_at": 2000,
    }
    logs = tmp_path / "logs"
    queue = paper_closes.PaperCloseQueue(logs)
    before_start = time.time() - 10
    reader = studio_app.StudioDataReader(tmp_path, enable_mt5_history=False)
    ack = studio_app.close_paper_position(tmp_path, {"symbol": symbol})
    assert ack["status"] == "queued"
    rid = ack["request"]["id"]
    assert reader.build_state()["paper_close_requests"][0]["status"] == "queued"
    with (logs / "trades.jsonl").open("w+", encoding="utf-8") as trades:
        args = dict(
            queue=queue,
            engines={},
            quotes={symbol: {"bid": 104, "ask": 105}},
            monitored={symbol},
            active_syms=[symbol],
            trades_fh=trades,
            engine_started_unix=before_start,
            worker_session_id="fixture",
            now_ts=2080,
        )
        assert not multi._apply_studio_paper_closes(**args)  # known symbol, engine not ready
        args["engines"][symbol] = engine
        args["quotes"][symbol]["bid"] = float("nan")
        assert not multi._apply_studio_paper_closes(**args)  # bad quote, no stale-price execution
        assert not queue.results.exists()
        args["quotes"][symbol]["bid"] = 104
        assert multi._apply_studio_paper_closes(**args)
        result = reader.build_state()["paper_close_requests"][0]
        assert result["id"] == rid and result["status"] == "closed"
        assert result["venue"] == "PAPER" and result["orders_submitted"] == 0
        assert result["fills"][0]["wave_id"] == 7 and result["fills"][0]["exit_price"] == 104
        assert result["net_pnl_usd"] == 4 == engine.realized_pnl_usd
        assert result["processed_utc"].endswith("+00:00") and result["engine_ts"] == 2080
        trades.seek(0)
        wave = json.loads(trades.read())
        assert wave["request_id"] == rid and wave["reason"] == "STUDIO_PAPER_CLOSE"
        # Reopening both consumer and Studio must not re-close or overwrite the ack with 'stale'.
        args["queue"] = paper_closes.PaperCloseQueue(logs)
        assert not multi._apply_studio_paper_closes(**args)
        again = studio_app.StudioDataReader(tmp_path, enable_mt5_history=False).build_state()
        assert again["paper_close_requests"] == [result]
        # Distinct requests, including same-symbol clicks in the same millisecond.
        monkeypatch.setattr(time, "time", lambda: before_start + 20)
        flat, wrong = (
            studio_app.close_paper_position(tmp_path, {"symbol": s})["request"]
            for s in (symbol, "US30_i")
        )
        assert flat["id"] != wrong["id"]
        paper_closes.append_row(
            queue.requests, {"id": "old", "ts": before_start - 0.1, "symbol": symbol}
        )
        assert not multi._apply_studio_paper_closes(**args)
        states = {r["id"]: r["status"] for r in reader.build_state()["paper_close_requests"]}
        assert states == {
            rid: "closed",
            flat["id"]: "no_open_position",
            wrong["id"]: "rejected",
            "old": "stale",
        }


def test_manual_close_io_failure_retries_ack_not_engine_action(tmp_path, monkeypatch):
    queue = paper_closes.PaperCloseQueue(tmp_path)
    req = {"id": "a", "symbol": "NAS100_i", "ts": 99}
    queue.requests.write_text(json.dumps(req), encoding="utf-8")
    assert queue.poll() == []  # writer has not completed the line
    with queue.requests.open("a") as f:
        f.write("\n")
    assert queue.poll() == [req]
    queue.begin(req)
    append = paper_closes.append_row
    with monkeypatch.context() as m:

        def offline(*args):
            raise OSError("disk unavailable")

        m.setattr(paper_closes, "append_row", offline)
        with pytest.raises(OSError):
            queue.finish(req, "no_open_position")
    assert queue.poll() == []  # flush retries the acknowledgement
    assert json.loads(queue.results.read_text().splitlines()[-1])["status"] == "no_open_position"
    # Hard death in the intent->result interval: no fabrication and never re-run this request.
    another = {**req, "id": "b"}
    append(queue.requests, another)
    queue.begin(another)
    restarted = paper_closes.PaperCloseQueue(tmp_path)
    assert restarted.poll() == []
    assert json.loads(queue.results.read_text().splitlines()[-1])["status"] == "unconfirmed"


def test_late_history_backfills_only_failed_symbol_without_resetting_live_state():
    sym = "NAS100_i"
    e = NormalizedAllWeatherV5(sym, price_scale=1, usd_per_price_unit=1, enable_crypto_wave=True)
    m5, crypto, calm = e.m5_engine, e.crypto_engine, e.suite.calm_engine
    assert m5 and crypto
    start = 1_800_000_000  # M5 boundary
    ctx = {"label": "WARMUP", "bias": 0}
    # Live ticks arrive before the history connection recovers; close 1 live M5.
    for sec in range(0, 391, 30):
        price = 200 + sec / 10000
        e.on_tick(start + sec, price, price + 0.2, ctx)
    now = start + 390
    live_m5 = list(m5._bars)
    forming = (m5._cur_bucket, m5._bo, m5._bh, m5._bl, m5._bc, m5._last_ts)
    live_calm = list(calm._bars)
    live_minutes, live_secs = (
        list(crypto._min_hist),
        list(zip(crypto._sec_ts, crypto._sec_px, strict=True)),
    )
    basket, pending = {"id": "existing"}, {"id": "next"}
    m5.basket, m5.pending, m5.cooldown_until, m5.realized_pnl_usd = basket, pending, now + 60, 17.0
    e.waves_closed.append({"wave_id": 123})
    bars = [[start + 60 * i, 110, 112, 109, 111, 1] for i in range(-195, 8)]
    bars[-1][4] = 99999  # future bar; may not leak into any history
    counts, contexts = {sym: 0, "healthy": 120}, {}
    engines, metas = {sym: e, "healthy": object()}, {sym: {"ref_spread": 0.2}}
    multi._apply_m1_updates({sym: (ctx, [], now)}, engines, metas, contexts, counts)
    assert counts[sym] == 0
    update = {sym: (ctx, bars, now), "healthy": (ctx, bars, now)}
    multi._apply_m1_updates(update, engines, metas, contexts, counts)
    assert counts == {sym: 120, "healthy": 120} and contexts["healthy"] == ctx
    assert m5.basket is basket and m5.pending is pending and m5.cooldown_until == now + 60
    assert m5.realized_pnl_usd == 17 and e.waves_closed == [{"wave_id": 123}]
    assert m5.seeded_m5_bars >= 35 and m5._bars[-len(live_m5) :] == live_m5
    assert forming == (m5._cur_bucket, m5._bo, m5._bh, m5._bl, m5._bc, m5._last_ts)
    assert list(calm._bars)[-len(live_calm) :] == live_calm and len(calm._bars) > len(live_calm)
    assert all(b["bar_id"] < now // 60 and b["c"] < 500 for b in calm._bars)
    ids = [b["bar_id"] for b in calm._bars]
    assert ids == sorted(set(ids))
    assert list(crypto._min_hist)[-len(live_minutes) :] == live_minutes
    assert list(zip(crypto._sec_ts, crypto._sec_px, strict=True))[-len(live_secs) :] == live_secs
    assert list(crypto._sec_ts) == sorted(set(crypto._sec_ts)) and crypto._last_sec == now
    for htf in (e.suite.fast_shock_engine, e.suite.macro_engine):
        assert len(htf._htf_seed) >= 120 and all(t < start for t, _ in htf._htf_seed)
    before = list(m5._bars)
    multi._apply_m1_updates(update, engines, metas, contexts, counts)
    assert list(m5._bars) == before  # healthy now: context refresh only


@pytest.mark.parametrize("rc", [0, 2])
def test_worker_exit_without_lock_readiness_is_not_a_successful_start(tmp_path, rc):
    sup = studio_app.ProcessSupervisor(tmp_path)
    result = sup.start_worker(
        "gold_demo", [sys.executable, "-c", f"raise SystemExit({rc})"], cmd_label="test"
    )
    assert not result["ok"] and not sup.status()["workers"]["gold_demo"]["running"]


def test_replacement_worker_never_inherits_live_snapshot_or_close_request(tmp_path):
    sym = "NAS100_i"
    rep = tmp_path / "reports" / "paper_live" / "multi_symbol_aw_v5_live.json"
    rep.parent.mkdir(parents=True)
    with live_worker_lock(tmp_path, "multi_paper") as old:
        rep.write_text(
            json.dumps(
                {
                    "engine_version": "v5",
                    "worker_session_id": old,
                    "mode": "live",
                    "symbols": {sym: {"open_positions": [{"side": "buy", "volume": 0.1}]}},
                }
            )
        )
        reader = studio_app.StudioDataReader(tmp_path, enable_mt5_history=False)
        assert reader.build_state()["multi"]["open_count"] == 1
        result = studio_app.close_paper_position(
            tmp_path, {"symbol": sym, "worker_session_id": old}
        )
        assert result["status"] == "queued"
    with live_worker_lock(tmp_path, "multi_paper") as new:
        assert old != new == worker_session(tmp_path, "multi_paper")
        state = reader.build_state()
        assert not state["multi"]["active"] and len(state["saved_paper_positions"]) == 1
        assert not studio_app.close_paper_position(
            tmp_path, {"symbol": sym, "worker_session_id": old}
        )["ok"]
        assert not multi._apply_studio_paper_closes(
            queue=paper_closes.PaperCloseQueue(tmp_path / "logs"),
            worker_session_id=new,
            engines={sym: object()},
            quotes={sym: {"bid": 2, "ask": 3}},
            monitored={sym},
            active_syms=[sym],
            trades_fh=None,
            engine_started_unix=1,
            now_ts=12345,
        )
        [ack] = reader.paper_closes.read(request_id=result["request"]["id"])
        assert ack["status"] == "stale" and ack["reason"] == "different_worker_session"
    assert worker_session(tmp_path, "multi_paper") is None


def test_torn_result_followed_by_recovery_ack_remains_parseable(tmp_path):
    q = paper_closes.PaperCloseQueue(tmp_path)
    req = {"id": "test", "symbol": "NAS100_i", "ts": 5}
    paper_closes.append_row(q.requests, req)
    q.begin(req)
    with q.results.open("ab") as f:
        f.write(b'{"id":"test","st')  # hard death in the middle of the terminal acknowledgement
    assert paper_closes.PaperCloseQueue(tmp_path).poll() == []
    [row] = paper_closes.PaperCloseHistory(tmp_path).read(request_id="test")
    assert row["status"] == "unconfirmed" and row["reason"] == "worker_exited_before_ack"
    assert (
        len(q.results.read_bytes().splitlines()) == 3
    )  # preserve torn evidence, append a separate result


def test_windows_lock_probes_read_without_taking_worker_lock(monkeypatch):
    # Exercise the Windows adapter on all CI hosts. The spawn/termination tests
    # above exercise actual kernel locking when the suite runs on Windows.
    import errno
    from types import SimpleNamespace

    from trade_mcp import worker_lock as locks

    calls = []
    crt = SimpleNamespace(LK_NBLCK=2, locking=lambda *args: calls.append(args))
    os_api = SimpleNamespace(name="nt", read=lambda *args: b"1")
    monkeypatch.setattr(locks, "os", os_api)
    monkeypatch.setitem(sys.modules, "msvcrt", crt)
    assert locks._try_lock(5, probe=True) and not calls
    assert locks._try_lock(5) and calls == [(5, crt.LK_NBLCK, 1)]

    def locked(*args):
        raise OSError(errno.EACCES, "locked byte")

    os_api.read = locked
    crt.locking = locked
    assert not locks._try_lock(5, probe=True) and not locks._try_lock(5)
