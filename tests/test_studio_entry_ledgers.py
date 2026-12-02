"""Studio v5.16: synthetic reports/quotes only. No terminal, order, or external service."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from trade_mcp import gold_daily_guard, paper_closes
from trade_mcp.all_weather_paper import AllWeatherPaperSuite
from trade_mcp.aw_demo_executor import AllWeatherDemoExecutor, DemoExecutionConfig, DemoSafetyError
from trade_mcp.gold_broker_day import read_broker_day
from trade_mcp.gold_daily_guard import GoldDailyGuard
from trade_mcp.studio_app import StudioDataReader

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from daytrade_gold_demo_live import _StatefulMockDemoBroker


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def test_loss_baseline_and_latch_survive_restart_and_equity_recovery(tmp_path):
    broker = _StatefulMockDemoBroker(balance=1000)
    cfg = DemoExecutionConfig(state_path=tmp_path / "state.json", dry_run=False)
    suite = AllWeatherPaperSuite(engine_version="v5")
    tick = dict(suite=suite, bid=3500, ask=3500.36, ts=1000)

    def restart():
        ex = AllWeatherDemoExecutor(broker, cfg)
        ex.initialize()
        return ex

    restart()
    broker.balance = 900
    ex = restart()
    assert not ex.daily_loss_halted and ex.session_pnl_usd == 0
    assert ex.daily_guard_report()["equity_change"] == -100
    broker.balance = 840
    ex.reconcile_with_broker(force=True, **tick)
    assert ex.daily_loss_halted
    broker.balance = 1050  # a positive session or balance recovery cannot clear the day latch
    ex = restart()
    assert ex.daily_loss_halted and ex.session_pnl_usd == 0
    assert "HALT" in ex.handle_events([dict(type="OPEN_L1", engine="VSNAP6_24H")], **tick)[0]
    assert not ex.orders_sent and not broker.positions()


def test_guard_migration_rollover_and_identity(tmp_path):
    path = tmp_path / "state.json"
    now = datetime(2026, 12, 2, 22, tzinfo=timezone.utc)
    dump(
        path,
        dict(
            updated_utc=now.isoformat(),
            account_login=11,
            account_server="Demo",
            dry_run=False,
            start_balance_usd=1300,
            daily_loss_halted=True,
        ),
    )
    demo = GoldDailyGuard(path, 11, "Demo", False)
    demo.observe(1250, 150, now=now)
    assert demo.halted and demo.baseline == 1300  # conservative migration from old session anchor
    for login, server, dry in [(12, "Demo", False), (11, "Other", False), (11, "Demo", True)]:
        other = GoldDailyGuard(path, login, server, dry)
        other.observe(800, 150, now=now)
        assert other.path != demo.path and other.baseline == 800 and not other.halted
    demo.observe(1190, 150, now=now + timedelta(hours=3))
    assert demo.day == "2026-12-03" and demo.baseline == 1190 and not demo.halted
    demo.observe(1000, 150, now=now)
    assert demo.error and demo.day == "2026-12-03"  # backward wall clock cannot rearm


def test_guard_persistence_and_invalid_marks_fail_closed(tmp_path, monkeypatch):
    broker = _StatefulMockDemoBroker(balance=1000)
    cfg = DemoExecutionConfig(state_path=tmp_path / "state.json", dry_run=False)
    ex = AllWeatherDemoExecutor(broker, cfg)
    ex.initialize()
    assert not ex.daily_loss_halted
    ex._observe_account({**broker.account_info(), "equity": None})
    assert ex.daily_loss_halted and ex.daily_guard_report()["error"]
    with monkeypatch.context() as m:
        m.setattr(gold_daily_guard, "_save", lambda *a: (_ for _ in ()).throw(OSError("read-only")))
        ex._observe_account({**broker.account_info(), "equity": 0})
        assert ex.daily_loss_halted and ex.daily_guard_report()["equity_change"] == -1000
        assert ex.daily_guard_report()["error"]
    ex._observe_account(broker.account_info())  # retry the dirty latch, not an open
    assert ex.daily_loss_halted and not ex.daily_guard_report()["error"]
    daily = next(tmp_path.glob("*.daily-*.json"))
    daily.write_text("{")
    ex = AllWeatherDemoExecutor(broker, cfg)
    ex.initialize()
    assert ex.daily_loss_halted and daily.read_text() == "{"
    assert ex.daily_guard_report()["error"]


class HistoryFixture:
    def __init__(self, payload, *, switch=False):
        self.payload, self.switch, self.reads = payload, switch, 0

    def request(self, name):
        assert name == "account_info"
        self.reads += 1
        return dict(
            trade_mode="real" if self.switch and self.reads > 1 else "demo",
            currency="USD",
            login=88,
            server="A",
        )

    def call(self, name, args=None):
        if name == "get_time_information":
            return dict(utc_time="2026-12-02T15:00:00Z", trade_server_time="2026-12-02T17:00:00")
        assert (
            name == "get_trading_history_orders"
            and args["include_deals"]
            and not args["include_orders"]
        )
        return self.payload


DAY = datetime(2026, 12, 2, 15, tzinfo=timezone.utc)
DEAL = dict(
    symbol="XAUUSD_i",
    type="sell",
    entry="out",
    price=4120,
    volume=0.01,
    time="2026-12-02T04:00:00",
    profit=3,
    swap=-0.2,
    commission=-0.3,
    fee=0,
    ticket=11,
)


def test_broker_cash_postings_exact_symbol_utc_costs_and_account():
    history = [
        DEAL,
        dict(DEAL, ticket=12, type="buy", entry="in", profit=0, swap=0, commission=-0.5),
        dict(DEAL, ticket=13, time="2026-12-02T01:59:59"),  # still Dec 1 UTC
        dict(DEAL, ticket=14, symbol="XAGUSD_i"),
    ]
    res = read_broker_day(HistoryFixture({"deals": history}), "88", "A", DAY)
    assert (res["status"], res["deals"], res["net_usd"]) == ("verified", 2, 2)
    assert res["rows"][0]["closed_utc"] == "2026-12-02T02:00:00+00:00"
    assert read_broker_day(HistoryFixture({"deals": []}), "88", "A", DAY)["net_usd"] == 0
    incomplete = read_broker_day(HistoryFixture({"deals": [dict(DEAL, fee=None)]}), "88", "A", DAY)
    assert (
        incomplete["status"] == "incomplete"
        and incomplete["deals"] == 1
        and incomplete["net_usd"] is None
    )
    with pytest.raises(DemoSafetyError):
        read_broker_day(HistoryFixture({"deals": history}, switch=True), "88", "A", DAY)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"orders": []},
        {"deals": [DEAL, DEAL]},
        {"deals": [], "has_more": True},
        {"deals": [], "total_deals": 5},
        {"deals": [dict(DEAL, time="?")]},
    ],
)
def test_unverified_deals_never_mean_zero(payload):
    with pytest.raises(ValueError):
        read_broker_day(HistoryFixture(payload), "88", "A", DAY)


def test_gold_session_separate_from_shadow_and_broker_deals(tmp_path, monkeypatch):
    monkeypatch.setattr("trade_mcp.studio_app._live_session", lambda *a: "s")
    now = datetime.now(timezone.utc)
    report = dict(
        mode="demo_live",
        worker_session_id="s",
        dry_run=False,
        engine_version="v5",
        demo_account=dict(login=88, server="A", session_pnl_usd=0),
        strategy_shadow=dict(trades_count=15),
        orders_filled=0,
        live_state=dict(ticks_processed=600, ticks_recorded=510),
        updated_utc=now.isoformat(),
    )
    dump(tmp_path / "reports/paper_live/gold_demo_v5_live.json", report)
    path = tmp_path / "logs/gold_demo_v5_trades.jsonl"
    path.parent.mkdir()
    rows = [
        dict(
            wave_id=i,
            recorded_utc=now.isoformat(),
            side="SELL",
            net_pnl_usd=-3 if i < 14 else -5,
            venue="MT5 DEMO",
            paper_only=True,
        )
        for i in range(15)
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows + rows[-1:]))
    reader = StudioDataReader(tmp_path, enable_mt5_history=False)
    st = reader.build_state()
    assert st["gold"]["pnl_usd"] == st["gold"]["trades"] == 0
    assert st["gold"]["strategy_today"] == dict(
        trades=15, realized_usd=-47, day_utc=now.date().isoformat()
    )
    assert st["gold"]["broker_today"]["net_usd"] is None
    assert {r["venue"] for r in st["activity_feed"]} == {"STRATEGY SHADOW"}
    assert st["symbols_board"][0]["entry_state"]["status"] == "SCANNING"
    assert reader.build_pnl_curve("XAUUSD_i_PAPER")["summary"]["total_pnl_usd"] == -47
    # A real deal would change only the broker series, never the shadow or the account session.
    reader.enable_mt5_history = True
    monkeypatch.setattr(
        reader.broker_history,
        "get",
        lambda *a: read_broker_day(HistoryFixture({"deals": [DEAL]}), "88", "A", DAY),
    )
    st = reader.build_state()
    assert st["gold"]["broker_today"]["net_usd"] == 2.5 and st["gold"]["pnl_usd"] == 0
    assert reader.build_pnl_curve("XAUUSD_i")["summary"]["total_pnl_usd"] == 2.5
    assert reader.build_pnl_curve("ALL")["summary"]["total_pnl_usd"] == -47


def test_no_phantom_floating_and_no_short_tail_cutoff(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr("trade_mcp.studio_app._live_session", lambda *_: "run")
    folder = tmp_path / "reports/paper_live"
    dump(
        folder / "multi_symbol_aw_v5_live.json",
        dict(mode="live_stopped", engine_version="v5", updated_utc=now.isoformat()),
    )
    rep = dict(
        mode="live",
        worker_session_id="run",
        engine_version="v5",
        updated_utc=now.isoformat(),
        symbols={
            "NAS100_i": dict(
                role="proven",
                account=dict(trades_count=0, floating_pnl_usd=0),
                open_positions=[],
                quote={"bid": 100, "ask": 101},
                ticks_processed=50,
            ),
            "BRENTF7_i": dict(
                role="watch", account={}, ticks_processed=0, ticks_recorded=0, seeded_m1_bars=0
            ),
        },
    )
    dump(
        folder / "multi_symbol_aw_v5_live_r2x.json", rep
    )  # valid alternative must win over stale default
    dump(
        folder / "alpari_wave_symbols_scan.json",
        dict(candidates=[dict(symbol="BRENTF7_i", bid=95.469)]),
    )
    path = tmp_path / "logs/multi_symbol_aw_v5_trades.jsonl"
    path.parent.mkdir()
    (path.parent / "s1_ticks_BRENTF7_i_20261202.jsonl").touch()  # empty file is not recording
    yesterday = now - timedelta(days=1)
    rows = [
        dict(symbol="NAS100_i", wave_id=1, net_pnl_usd=-10, recorded_utc=yesterday.isoformat()),
        dict(symbol="NAS100_i", wave_id=2, net_pnl_usd=5, recorded_utc=now.isoformat()),
    ]
    # Bury NAS100 behind 550 other rows (old board read only 500 or 256 KiB).
    rows += [
        dict(symbol="US30_i", wave_id=i, net_pnl_usd=0.01, recorded_utc=now.isoformat())
        for i in range(550)
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    reader = StudioDataReader(tmp_path, enable_mt5_history=False)
    state = reader.build_state()
    board = {r["symbol"]: r for r in state["symbols_board"]}
    assert board["NAS100_i"]["pnl_usd"] == 5 and state["multi"]["all_pnl_usd"] == 10.5
    br = board["BRENTF7_i"]
    assert br["entry_state"]["status"] == "NO_QUOTE"
    assert (
        br["price"] is None
        and not br["recording_active"]
        and br["entry_state"]["ticks_recorded"] == 0
    )
    res = reader.build_pnl_curve("NAS100_i")
    assert res["summary"]["realized_pnl_usd"] == res["summary"]["total_pnl_usd"] == -5
    assert res["summary"]["floating_pnl_usd"] == 0 and not res["points"][-1]["is_open"]
    rep["symbols"]["NAS100_i"]["open_positions"] = [dict(pnl_usd=3)]
    dump(folder / "multi_symbol_aw_v5_live_r2x.json", rep)
    res = reader.build_pnl_curve("NAS100_i")
    assert res["summary"]["floating_pnl_usd"] == 3 and res["points"][-1]["cum_pnl_usd"] == -2
    monkeypatch.setattr("trade_mcp.studio_app._live_session", lambda *_: None)
    assert reader.build_pnl_curve("NAS100_i")["summary"]["floating_pnl_usd"] == 0


def test_legacy_close_outcomes_join_the_origin_session_without_rewriting(tmp_path):
    path = tmp_path / paper_closes.RESULTS
    paper_closes.append_row(
        tmp_path / paper_closes.REQUESTS, dict(id="x", symbol="NAS100_i", worker_session_id="old")
    )
    paper_closes.append_row(path, dict(id="x", symbol="NAS100_i", status="stale"))
    before = path.read_bytes()
    history = paper_closes.PaperCloseHistory(tmp_path)
    assert history.read(request_id="x")[0]["worker_session_id"] == "old"
    assert before == path.read_bytes()


def test_guard_does_not_prevent_protective_exit(tmp_path):
    broker = _StatefulMockDemoBroker(balance=1000)
    ex = AllWeatherDemoExecutor(
        broker, DemoExecutionConfig(state_path=tmp_path / "state.json", dry_run=False)
    )
    ex.initialize()
    tick = dict(suite=AllWeatherPaperSuite(engine_version="v5"), ts=1000, bid=3500, ask=3500.36)
    engine = "MACRO_WAVE_DYN"
    ex.handle_events(
        [dict(type="OPEN_L1", engine=engine, side="buy", leg_lot=0.02, stop=3490, wave_id=1)],
        **tick,
    )
    assert len(broker.positions()) == 1
    ex._observe_account({**broker.account_info(), "equity": 0})
    assert ex.daily_loss_halted
    ex.handle_events([dict(type="CLOSE_ALL", engine=engine, wave={"close_reason": "stop"})], **tick)
    assert broker.positions() == []


def test_same_closed_wave_uses_new_complete_ticks_and_new_valuation_inputs(tmp_path):
    f = tmp_path / "logs/s1_ticks_XAUUSD_i_20261202.jsonl"
    f.parent.mkdir()
    f.write_bytes(b'{"ts":20,"bid":101,"ask":102}\n{"ts":30,"bid":105,')
    reader = StudioDataReader(tmp_path, enable_mt5_history=False)

    def value(**kw):
        return reader.build_whatif(
            "XAUUSD_i",
            **(
                dict(
                    side="BUY", entry_ts=10, entry_price=100, close_ts=19, volume=0.1, banked_pnl=1
                )
                | kw
            ),
        )

    first = value()
    assert (first["n_ticks"], first["last_ts"], first["pnl_usd"]["to_now"]) == (1, 20, 10)
    with f.open("ab") as fh:
        fh.write(b'"ask":106}\n')
    second = value(volume=0.2, banked_pnl=3)
    assert (second["n_ticks"], second["last_ts"], second["delta_peak_usd"]) == (2, 30, 97)
    assert value(side="SELL")["moves_points"]["to_now"] == -6
    assert value()["n_ticks"] == 2  # unchanged tape, no recount
