from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from trade_mcp.all_weather_paper import AllWeatherPaperSuite
from trade_mcp.aw_demo_executor import (
    AllWeatherDemoExecutor,
    DemoExecutionConfig,
    DemoSafetyError,
    assert_demo_account,
    verify_demo_preflight,
)


def _import_gold_demo_cli():
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import daytrade_gold_demo_live as gd_cli

    return gd_cli


def test_demo_executor_refuses_real_or_unknown_accounts() -> None:
    gd_cli = _import_gold_demo_cli()
    for bad_mode in ("real", "contest", "", "live"):
        broker = gd_cli._StatefulMockDemoBroker(trade_mode=bad_mode)
        with pytest.raises(DemoSafetyError):
            verify_demo_preflight(broker, "XAUUSD_i")
        with pytest.raises(DemoSafetyError):
            assert_demo_account(broker.account_info(fresh=True))


def test_demo_executor_hedging_50_50_partial_tp_and_manual_trade_isolation(tmp_path: Path) -> None:
    gd_cli = _import_gold_demo_cli()
    broker = gd_cli._StatefulMockDemoBroker(trade_mode="demo", balance=10000.0, netting=False)
    # Pre-existing manual trade on the Demo account (no "aw5:" comment) — bot MUST NEVER touch it!
    manual_res = broker.open_order(symbol="XAUUSD_i", side="sell", volume=0.05, sl=3600.0, comment="manual_user_trade")
    manual_ticket = int(manual_res["ticket"])

    suite = AllWeatherPaperSuite(initial_capital_usd=10000.0, risk_multiplier=2.0, engine_version="v5")
    cfg = DemoExecutionConfig(
        symbol="XAUUSD_i",
        dry_run=False,
        state_path=tmp_path / "state.json",
        orders_log_path=tmp_path / "orders.jsonl",
    )
    ex = AllWeatherDemoExecutor(bridge=broker, cfg=cfg)
    pref = ex.initialize()
    assert pref["ok"] is True
    assert pref["manual_open_count"] == 1

    # 1) OPEN_L1 for VSNAP6_24H (0.04 lot at 2x) -> MUST split into TWO 0.02 tickets (tp50 + runner)
    broker.set_price(3500.00, 3500.36)
    notes_open = ex.handle_events(
        [
            {
                "type": "OPEN_L1",
                "engine": "VSNAP6_24H",
                "side": "buy",
                "leg_lot": 0.04,
                "entry": 3500.36,
                "stop": 3497.56,
                "wave_id": 1,
            }
        ],
        suite=suite,
        bid=3500.00,
        ask=3500.36,
        ts=1000.0,
    )
    assert any("OPEN BUY 0.04 lot" in n for n in notes_open)
    vs_tickets = ex.engine_tickets["VSNAP6_24H"]
    assert len(vs_tickets) == 2
    assert {t.role for t in vs_tickets} == {"tp50", "runner"}
    assert all(abs(t.volume - 0.02) < 1e-6 for t in vs_tickets)

    # 2) PARTIAL_TP at +$2.70 -> closes ONLY tp50 ticket and moves runner SL to 3499.76
    broker.set_price(3503.06, 3503.42)
    notes_p50 = ex.handle_events(
        [
            {
                "type": "PARTIAL_TP",
                "engine": "VSNAP6_24H",
                "side": "buy",
                "closed_volume": 0.02,
                "remaining_volume": 0.02,
                "price": 3503.06,
                "stop": 3499.76,
                "wave_id": 1,
            }
        ],
        suite=suite,
        bid=3503.06,
        ask=3503.42,
        ts=1020.0,
    )
    assert any("P50% CLOSED" in n for n in notes_p50)
    assert len(ex.engine_tickets["VSNAP6_24H"]) == 1
    runner = ex.engine_tickets["VSNAP6_24H"][0]
    assert runner.role == "runner"
    assert abs(runner.last_sl - 3499.76) < 1e-6

    # 3) close_owned_positions closes runner but NEVER touches the user's manual trade!
    closed_cnt = ex.close_owned_positions(reason="test_exit")
    assert closed_cnt == 1
    remaining_ids = {int(p["ticket"]) for p in broker.positions()}
    assert remaining_ids == {manual_ticket}


def test_demo_executor_netting_partial_tp_and_daily_loss_breaker() -> None:
    gd_cli = _import_gold_demo_cli()
    broker = gd_cli._StatefulMockDemoBroker(trade_mode="demo", balance=10000.0, netting=True)
    suite = AllWeatherPaperSuite(initial_capital_usd=10000.0, risk_multiplier=2.0, engine_version="v5")
    ex = AllWeatherDemoExecutor(
        bridge=broker,
        cfg=DemoExecutionConfig(symbol="XAUUSD_i", dry_run=False, max_daily_loss_usd=50.0),
    )
    ex.initialize()

    broker.set_price(3500.00, 3500.36)
    ex.handle_events(
        [
            {
                "type": "OPEN_L1",
                "engine": "VSNAP6_24H",
                "side": "buy",
                "leg_lot": 0.04,
                "entry": 3500.36,
                "stop": 3497.56,
                "wave_id": 1,
            }
        ],
        suite=suite,
        bid=3500.00,
        ask=3500.36,
        ts=1000.0,
    )
    # Netting account merges both halves into 1 ticket of 0.04 lot
    assert len(ex.engine_tickets["VSNAP6_24H"]) == 1
    assert abs(ex.engine_tickets["VSNAP6_24H"][0].volume - 0.04) < 1e-6

    broker.set_price(3503.06, 3503.42)
    notes = ex.handle_events(
        [
            {
                "type": "PARTIAL_TP",
                "engine": "VSNAP6_24H",
                "side": "buy",
                "closed_volume": 0.02,
                "remaining_volume": 0.02,
                "price": 3503.06,
                "stop": 3499.76,
                "wave_id": 1,
            }
        ],
        suite=suite,
        bid=3503.06,
        ask=3503.42,
        ts=1020.0,
    )
    assert any("P50% NETTING -0.02 lot" in n for n in notes)
    assert abs(broker.positions()[0]["volume"] - 0.02) < 1e-6

    # Simulate -$60 realized loss exceeding -$50 daily circuit breaker -> next open MUST halt!
    ex.close_owned_positions(reason="flat")
    broker.balance = 9940.0
    ex.reconcile_with_broker(suite, bid=3503.0, ask=3503.36, ts=1050.0, force=True)
    assert ex.daily_loss_halted is True
    halt_notes = ex.handle_events(
        [
            {
                "type": "OPEN_L1",
                "engine": "MACRO_WAVE_DYN",
                "side": "buy",
                "leg_lot": 0.02,
                "entry": 3503.36,
                "stop": 3501.00,
                "wave_id": 2,
            }
        ],
        suite=suite,
        bid=3503.00,
        ask=3503.36,
        ts=1060.0,
    )
    assert any("HALT" in n for n in halt_notes)
    assert broker.positions() == []


def test_gold_demo_live_cli_mock_and_multi_symbol_all_preset(tmp_path: Path, monkeypatch, capsys) -> None:
    gd_cli = _import_gold_demo_cli()
    monkeypatch.setattr(gd_cli, "ROOT", tmp_path)
    (tmp_path / "reports" / "paper_live").mkdir(parents=True)
    rep = tmp_path / "reports" / "paper_live" / "gold_demo_mock.json"

    rc = gd_cli.main(["--mock", "--risk-mult", "1.0", "--report-file", str(rep)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "PROFIT / LOSS:" in out
    data = json.loads(rep.read_text(encoding="utf-8"))
    assert data["schema"] == "gold_demo_v5_live_v1"
    assert data["demo_only"] is True
    assert data["dry_run"] is False
    assert data["orders_filled"] >= 2
    assert data["demo_account"]["session_pnl_usd"] > 0.0

    # Also verify daytrade_multi_symbol_live --mock --preset all covers all 12 non-Gold symbols cleanly
    import daytrade_multi_symbol_live as ms_live

    monkeypatch.setattr(ms_live, "ROOT", tmp_path)
    rep_all = tmp_path / "reports" / "paper_live" / "ms_all_mock.json"
    rc_all = ms_live.main(["--mock", "--preset", "all", "--report-file", str(rep_all)])
    out_all = capsys.readouterr().out
    assert rc_all == 0
    assert "PROFIT / LOSS:" in out_all
    snap_all = json.loads(rep_all.read_text(encoding="utf-8"))
    assert snap_all["orders_submitted"] == 0
    assert len(snap_all["symbols"]) == 21
    assert "NAS100_i" in snap_all["symbols"]
    assert "GBPJPY_i" in snap_all["symbols"]
    assert "BITCOIN_i" in snap_all["symbols"]


def test_demo_close_already_closed_by_broker_sl_not_error(tmp_path: Path) -> None:
    from trade_mcp.aw_demo_executor import TrackedTicket

    class _AlreadyClosedBridge(_import_gold_demo_cli()._StatefulMockDemoBroker):
        def close_position(self, ticket: int) -> dict[str, object]:
            raise RuntimeError(f"position {ticket} not found (already closed)")

    cfg = DemoExecutionConfig(
        symbol="XAUUSD_i",
        dry_run=False,
        orders_log_path=tmp_path / "actions.jsonl",
    )
    ex = AllWeatherDemoExecutor(bridge=_AlreadyClosedBridge(), cfg=cfg)
    ex.initialize()
    tt = TrackedTicket(
        ticket=408188105,
        engine="VSNAP6_24H",
        wave_id=1,
        role="runner",
        side="sell",
        volume=0.02,
        open_price=3642.94,
        last_sl=3645.74,
        comment="aw5|VSNAP6_24H|w1|runner",
        opened_ts=1000.0,
    )
    assert ex._close_ticket(tt, reason="close_all") is True
    log_txt = (tmp_path / "actions.jsonl").read_text(encoding="utf-8")
    assert "DEMO_ALREADY_CLOSED" in log_txt
    assert "CLOSE_ERROR" not in log_txt


def test_candle_trend_lab_mock_runs_all_10_models(tmp_path: Path) -> None:
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import audit_candle_trend_models as ctm

    out_p = tmp_path / "candle_lab.json"
    rc = ctm.main(["--mock", "--out", str(out_p)])
    assert rc == 0
    rep = json.loads(out_p.read_text(encoding="utf-8"))
    assert rep["orders_submitted"] == 0
    assert len(rep["models"]) == 10
    assert rep["models"]["3_M5_DONCHIAN_TURTLE"]["gold_all"]["trades"] >= 2
    assert rep["models"]["2_M5_SUPERTREND_FAST"]["non_gold_all"]["trades"] >= 1



def test_demo_scope_and_account_switch_block_broker_writes(tmp_path: Path) -> None:
    cli = _import_gold_demo_cli()
    broker = cli._StatefulMockDemoBroker()
    with pytest.raises(DemoSafetyError, match="XAUUSD_i"):
        verify_demo_preflight(broker, "NAS100_i")
    ex = AllWeatherDemoExecutor(broker, DemoExecutionConfig(dry_run=False, orders_log_path=tmp_path / 'orders.jsonl'))
    ex.initialize()
    suite = AllWeatherPaperSuite(engine_version="v5")
    ex.handle_events([dict(type="OPEN_L1", engine="VSNAP6_24H", side="buy", leg_lot=0.04,
                           entry=3500.36, stop=3497.56, wave_id=1)],
                     suite=suite, bid=3500., ask=3500.36, ts=1000.)
    owned = ex.all_tracked_tickets()
    assert len(owned) == 2
    broker.trade_mode = "real"  # switched after preflight and open
    with pytest.raises(DemoSafetyError):
        ex.close_owned_positions(reason="close_on_exit")
    with pytest.raises(DemoSafetyError):
        ex._modify_ticket_sl(owned[0], 3499., bid=3503., ask=3503.36, ts=1100., force=True)
    with pytest.raises(DemoSafetyError):
        ex.handle_events([dict(type="CLOSE_ALL", engine="VSNAP6_24H")], suite=suite,
                         bid=3503., ask=3503.36, ts=1100.)
    assert ex.closes_sent == ex.sl_modifies == 0
    assert ex.all_tracked_tickets() == owned and len(broker.positions()) == 2


def test_studio_gold_close_verifies_report_against_current_demo_positions(tmp_path: Path, monkeypatch) -> None:
    from trade_mcp.studio_app import close_gold_demo_positions

    calls = []
    class Demo:
        def account_info(self, fresh):
            assert fresh
            return dict(trade_mode="demo", login=123, server="Alpari-MT5-Demo")

        def positions(self):
            return [dict(ticket=5, symbol="XAUUSD_i", comment="manual"),
                    dict(ticket=6, symbol="EURUSD_i", comment="aw5:fake"),
                    dict(ticket=7, symbol="XAUUSD_i", comment="aw5:verified")]

        def close_position(self, ticket, volume):
            calls.append((ticket, volume))
            return dict(retcode=10009)

        def close(self):
            pass

    demo = Demo()
    monkeypatch.setattr('trade_mcp.bridge.client.MT5', lambda *a, **k: demo)
    path = tmp_path / 'reports' / 'paper_live' / 'gold_demo_v5_live.json'
    path.parent.mkdir(parents=True)
    report = dict(schema="gold_demo_v5_live_v1", mode="demo_live", dry_run=False, demo_only=True,
                  symbol="XAUUSD_i", demo_account=demo.account_info(True), open_tickets=[
                      dict(ticket=5, comment="aw5:other"), dict(ticket=6, comment="aw5:fake"),
                      dict(ticket=7, comment="aw5:verified")])
    path.write_text(json.dumps(report))
    assert not close_gold_demo_positions(tmp_path, expected_tickets=[7])["ok"] and not calls
    res = close_gold_demo_positions(tmp_path)
    assert not res['ok'] and res['closed'] == [7] and calls == [(7, 0.)]
    report['demo_account']['login'] = 124
    path.write_text(json.dumps(report))
    assert not close_gold_demo_positions(tmp_path)['ok'] and len(calls) == 1
    monkeypatch.setattr(demo, 'account_info', lambda fresh: dict(trade_mode='real', login=124, server='Live'))
    assert not close_gold_demo_positions(tmp_path)['ok'] and len(calls) == 1


@pytest.mark.parametrize('reply', [dict(retcode=10021), dict(retcode=10010), dict(retcode=10009, reported_retcode=0)])
def test_no_success_ack_or_ticket_removal_on_unconfirmed_demo_close(tmp_path, monkeypatch, reply):
    cli = _import_gold_demo_cli()
    broker = cli._StatefulMockDemoBroker()
    logs = tmp_path / 'actions.jsonl'
    executor = AllWeatherDemoExecutor(broker, DemoExecutionConfig(dry_run=False, orders_log_path=logs))
    executor.initialize()
    suite = AllWeatherPaperSuite(engine_version='v5')
    tick = dict(suite=suite, bid=3500, ask=3500.36, ts=1000)
    engine = 'VSNAP6_24H'
    executor.handle_events([dict(type='OPEN_L1', engine=engine, side='buy', leg_lot=.04,
                                 entry=3500.36, stop=3497.56, wave_id=1)], **tick)
    owned = list(executor.engine_tickets[engine])
    monkeypatch.setattr(broker, 'close_position', lambda **k: reply)
    assert not executor.handle_events([dict(type='PARTIAL_TP', engine=engine, closed_volume=.02, stop=3499)], **tick)
    assert not executor.handle_events([dict(type='CLOSE_ALL', engine=engine)], **tick)
    assert executor.close_owned_positions() == 0
    assert executor.engine_tickets[engine] == owned and len(broker.positions()) == 2
    assert 'DEMO_CLOSE_OK' not in logs.read_text() and 'CLOSE_ERROR' in logs.read_text()


def test_netting_reduction_without_owned_position_never_opens_an_opposite_trade(monkeypatch):
    cli = _import_gold_demo_cli()
    broker = cli._StatefulMockDemoBroker(netting=True)
    suite = AllWeatherPaperSuite(engine_version='v5')
    ex = AllWeatherDemoExecutor(broker, DemoExecutionConfig(dry_run=False))
    ex.initialize()
    tick = dict(suite=suite, bid=3500, ask=3500.36, ts=1000)
    ex.handle_events([dict(type='OPEN_L1', engine='VSNAP6_24H', side='buy', leg_lot=.04,
                           entry=3500.36, stop=3497.56, wave_id=1)], **tick)
    tt, = ex.all_tracked_tickets()
    broker.close_position(ticket=tt.ticket)  # simulates broker-side SL between quote and P50
    monkeypatch.setattr(broker, 'open_order', lambda **k: pytest.fail('must not open opposite exposure'))
    assert not ex.handle_events([dict(type='PARTIAL_TP', engine='VSNAP6_24H', closed_volume=.02, stop=3499)], **tick)
    assert not broker.positions()
