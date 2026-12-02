#!/usr/bin/env python3
"""MetaTrader 5 DEMO-ONLY Live Executor & Tick Recorder for Gold COMBO_AW_V5_24H.

Executes our audited, bug-fixed Gold `COMBO_AW_V5_24H` strategy directly on a
VERIFIED MetaTrader 5 DEMO account via MT5's built-in MCP server, while recording
Gold ticks into `logs/s1_ticks_XAUUSD_i_YYYYMMDD.jsonl` when `--record` is set.

Safety Guarantees:
  - HARD DEMO-ONLY GATE: Immediately aborts if MT5 account `trade_mode != "demo"`.
  - Safe by default: without `--execute-demo`, runs in DRY-RUN mode (`ORDERS=0`).
  - Every order has a broker-side protective SL and unique `"aw5:..."` tag.
  - Bot ONLY manages/closes its own `"aw5:..."` tickets — never touches manual trades.
  - Built-in daily Demo loss limit (`--max-daily-loss`), per-order & total lot caps,
    50/50 split partial profit taking for VSNAP6, and periodic broker-SL sync.

Usage:
  # 1) Sunday preflight check against MT5 (0 orders, verifies Demo + Algo Trading)
  python3 scripts/daytrade_gold_demo_live.py --preflight

  # 2) Offline full-lifecycle mock check (no MT5 needed)
  python3 scripts/daytrade_gold_demo_live.py --mock

  # 3) Monday LIVE MT5 DEMO trading on Gold + tick recording
  python3 scripts/daytrade_gold_demo_live.py --execute-demo --risk-mult 1.0 --record
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daytrade_mt5_readonly_check import compact_bars, engine_clock, loopback_native  # noqa: E402

from trade_mcp.all_weather_paper import AllWeatherPaperSuite  # noqa: E402
from trade_mcp.aw_demo_executor import (  # noqa: E402
    AllWeatherDemoExecutor,
    DemoExecutionConfig,
    DemoSafetyError,
    assert_demo_account,
    verify_demo_preflight,
)
from trade_mcp.bridge.client import MT5  # noqa: E402
from trade_mcp.bridge.native import NativeBridge  # noqa: E402
from trade_mcp.worker_lock import WorkerAlreadyRunning, live_worker_lock  # noqa: E402
from trade_mcp.market_time import tick_clocks  # noqa: E402
from trade_mcp.config import Config, load_dotenv  # noqa: E402
from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    DEFAULT_GOLD_MODEL,
    GOLD_MODEL_CHOICES,
    normalize_gold_model,
)
from trade_mcp.s1_dual_radar import make_synthetic_dual_session  # noqa: E402
from trade_mcp.s1_velocity_surfer import analyze_m1_sr_context  # noqa: E402
from trade_mcp.studio_app import write_resilient_json  # noqa: E402


def _fmt_usd(val: float) -> str:
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def _fmt_hms(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%H:%M:%S")


def _ensure_in_reports_or_logs(path: Path) -> Path:
    resolved = path.resolve()
    allowed = ((ROOT / "reports").resolve(), (ROOT / "logs").resolve())
    for base in allowed:
        if resolved == base or base in resolved.parents:
            return resolved
    raise ValueError(f"Output path must stay inside reports/ or logs/: {path}")


def _write_atomic_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON resiliently, falling back to logs/studio_state or /tmp if reports/paper_live is corrupted."""
    write_resilient_json(path, payload, root=ROOT)


def _open_private_append(path: Path) -> Any:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    fh = os.fdopen(fd, "a", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return fh


def _daily_gold_tick_path(symbol: str, utc_day: str) -> Path:
    safe_sym = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)
    return _ensure_in_reports_or_logs(ROOT / "logs" / f"s1_ticks_{safe_sym}_{utc_day}.jsonl")


def _server_now(bridge: NativeBridge) -> tuple[float, datetime]:
    return engine_clock(bridge, bridge.call("get_time_information", {}))


def _fetch_m1_bars(bridge: NativeBridge, *, symbol: str, now_label: datetime, limit: int = 200) -> list[list[float]]:
    start = now_label - timedelta(hours=4)
    end = now_label + timedelta(minutes=2)
    body = bridge.call(
        "get_chart_history",
        {
            "symbol": symbol,
            "period": "M1",
            "datetime_from": start.isoformat(timespec="seconds"),
            "datetime_to": end.isoformat(timespec="seconds"),
            "limit": limit,
        },
    )
    bars, _ = compact_bars(body, clock=getattr(bridge, "chart_clock", None))
    return bars


def _print_panel(
    *,
    mode_tag: str,
    symbol: str,
    bid: float,
    ask: float,
    srv_time: str,
    suite: AllWeatherPaperSuite,
    executor: AllWeatherDemoExecutor,
    risk_mult: float,
    recording: bool,
) -> None:
    tracked = executor.all_tracked_tickets()
    rec_lbl = "REC=ON" if recording else "REC=OFF"
    bar = "=" * 68
    print(f"\n{bar}", flush=True)
    print(
        f" [{mode_tag} | {symbol} | {risk_mult:.2g}x | {rec_lbl}]   Price={bid:.2f}   {srv_time}",
        flush=True,
    )
    print(
        f" Demo Account #{executor.account_login} | Balance: ${executor.broker_balance_usd:,.2f} "
        f"| Equity: ${executor.broker_equity_usd:,.2f}",
        flush=True,
    )
    print(
        f" Demo Orders: {executor.orders_filled} filled / {executor.orders_rejected} rejected "
        f"| Open Tickets: {len(tracked)} ({executor.total_tracked_volume():.2f} lot)",
        flush=True,
    )
    if executor.daily_loss_halted:
        print(" WARNING: Daily loss limit reached — new entries paused until restart.", flush=True)
    if tracked:
        for tt in tracked:
            print(
                f"   OPEN #{tt.ticket}: {tt.side.upper():4s} {tt.volume:.2f} lot @ {tt.open_price:.2f} "
                f"| SL {tt.last_sl:.2f} [{tt.engine}]",
                flush=True,
            )
    pnl_val = suite.account_summary(bid, ask)["net_profit_usd"] if executor.cfg.dry_run else executor.session_pnl_usd
    print("-" * 68, flush=True)
    print(f" PROFIT / LOSS: {_fmt_usd(pnl_val)}", flush=True)
    print(bar, flush=True)


def _build_report(
    *,
    mode: str,
    symbol: str,
    risk_mult: float,
    started_utc: str,
    bid: float,
    ask: float,
    suite: AllWeatherPaperSuite,
    executor: AllWeatherDemoExecutor,
    ticks_processed: int,
    ticks_recorded: int,
    reconnect_count: int,
    consecutive_errors: int,
    worker_session_id: str | None = None,
) -> dict[str, Any]:
    acct_sim = suite.account_summary(bid, ask)
    return {
        "schema": "gold_demo_v5_live_v1",
        "mode": mode,
        "demo_only": True,
        "dry_run": executor.cfg.dry_run,
        "symbol": symbol,
        "engine_version": "v5",
        "engine_time_basis": "mt5_chart",
        "worker_session_id": worker_session_id,
        "wave_model": suite.wave_model,
        "risk_multiplier": risk_mult,
        "started_utc": started_utc,
        "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "orders_submitted": executor.orders_sent,
        "orders_filled": executor.orders_filled,
        "orders_rejected": executor.orders_rejected,
        "sl_modifies": executor.sl_modifies,
        "closes_sent": executor.closes_sent,
        "broker_sl_reconciles": executor.broker_sl_reconciles,
        "daily_loss_halted": executor.daily_loss_halted,
        "demo_account": {
            "login": executor.account_login,
            "server": executor.account_server,
            "start_balance_usd": executor.start_balance_usd,
            "balance_usd": executor.broker_balance_usd,
            "equity_usd": executor.broker_equity_usd,
            "floating_pnl_usd": executor.broker_floating_usd,
            "session_pnl_usd": executor.session_pnl_usd,
        },
        "strategy_shadow": {
            "trades_count": acct_sim["trades_count"],
            "wins": acct_sim["wins"],
            "losses": acct_sim["losses"],
            "net_profit_usd": acct_sim["net_profit_usd"],
            "seeded_m1_bars": suite.seeded_m1_bars,
            "frozen_ticks_skipped": suite.frozen_ticks_skipped,
            "reopen_resets": suite.reopen_resets,
            "teleport_blocks": suite.teleport_blocks,
        },
        "open_tickets": [
            {
                "ticket": t.ticket,
                "engine": t.engine,
                "role": t.role,
                "side": t.side,
                "volume": t.volume,
                "open_price": t.open_price,
                "opened_ts": t.opened_ts,
                "sl": t.last_sl,
                "comment": t.comment,
            }
            for t in executor.all_tracked_tickets()
        ],
        "live_state": {
            "bid": round(bid, 2),
            "ask": round(ask, 2),
            "ticks_processed": ticks_processed,
            "ticks_recorded": ticks_recorded,
            "reconnect_count": reconnect_count,
            "consecutive_errors": consecutive_errors,
        },
        "recent_trades": suite.trades_closed[-200:],
    }


class _StatefulMockDemoBroker:
    """In-memory MT5 Demo broker used by `--mock` to test full live order execution safely."""

    def __init__(self, *, trade_mode: str = "demo", balance: float = 10000.0, netting: bool = False) -> None:
        self.trade_mode = trade_mode
        self.balance = float(balance)
        self.netting = netting
        self.bid = 3500.0
        self.ask = 3500.36
        self._next_ticket = 50001
        self._positions: dict[int, dict[str, Any]] = {}

    def set_price(self, bid: float, ask: float) -> None:
        self.bid = float(bid)
        self.ask = float(ask)
        # Simulate broker-side SL fills automatically!
        for tid in list(self._positions.keys()):
            p = self._positions[tid]
            sl = float(p["sl"])
            if sl <= 0.0:
                continue
            hit = (p["type"] == "buy" and self.bid <= sl) or (p["type"] == "sell" and self.ask >= sl)
            if hit:
                self._close_internal(tid, exit_px=sl)

    def _close_internal(self, ticket: int, *, exit_px: float | None = None) -> dict[str, Any]:
        p = self._positions.pop(ticket)
        px = exit_px if exit_px is not None else (self.bid if p["type"] == "buy" else self.ask)
        diff = (px - p["price_open"]) if p["type"] == "buy" else (p["price_open"] - px)
        pnl = round(diff * p["volume"] * 100.0, 2)
        self.balance = round(self.balance + pnl, 2)
        return {"retcode": 10009, "ticket": ticket, "price": px, "profit": pnl}

    def available_tools(self) -> list[str]:
        return [
            "get_trading_account_info",
            "get_trading_open_positions",
            "trade_send_market_order",
            "trade_modify_sl_tp",
            "trade_close_single_position",
        ]

    def account_info(self, fresh: bool = False) -> dict[str, Any]:
        del fresh
        fl = 0.0
        for p in self._positions.values():
            px = self.bid if p["type"] == "buy" else self.ask
            diff = (px - p["price_open"]) if p["type"] == "buy" else (p["price_open"] - px)
            fl += diff * p["volume"] * 100.0
        eq = round(self.balance + fl, 2)
        return {
            "login": 888001,
            "server": "Alpari-MT5-Demo",
            "company": "Alpari",
            "currency": "USD",
            "trade_mode": self.trade_mode,
            "margin_mode": "retail_netting" if self.netting else "retail_hedging",
            "trade_allowed": True,
            "trade_expert": True,
            "balance": self.balance,
            "equity": eq,
            "margin_free": eq,
            "leverage": 500,
        }

    def symbol_info(self, symbol: str, fresh: bool = False) -> dict[str, Any]:
        del fresh
        return {
            "symbol": symbol,
            "digits": 2,
            "point": 0.01,
            "volume_min": 0.01,
            "volume_step": 0.01,
            "volume_max": 50.0,
            "stops_level": 10,
            "trade_contract_size": 100.0,
            "bid": self.bid,
            "ask": self.ask,
        }

    def positions(self) -> list[dict[str, Any]]:
        return [dict(v) for v in self._positions.values()]

    def open_order(
        self,
        *,
        symbol: str,
        side: str,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "",
    ) -> dict[str, Any]:
        px = self.ask if side == "buy" else self.bid
        if self.netting and self._positions:
            tid, p = next(iter(self._positions.items()))
            if p["type"] == side:
                new_vol = round(p["volume"] + volume, 4)
                p["price_open"] = round((p["price_open"] * p["volume"] + px * volume) / new_vol, 2)
                p["volume"] = new_vol
                if sl > 0:
                    p["sl"] = sl
                return {"retcode": 10009, "ticket": tid, "order": tid, "price": px, "volume": volume}
            # Opposite order reduces netting position
            rem = round(p["volume"] - volume, 4)
            diff = (px - p["price_open"]) if p["type"] == "buy" else (p["price_open"] - px)
            self.balance = round(self.balance + diff * min(volume, p["volume"]) * 100.0, 2)
            if rem <= 1e-6:
                self._positions.pop(tid)
            else:
                p["volume"] = rem
            return {"retcode": 10009, "ticket": tid, "order": tid, "price": px, "volume": volume}

        tid = self._next_ticket
        self._next_ticket += 1
        self._positions[tid] = {
            "ticket": tid,
            "symbol": symbol,
            "type": side,
            "volume": round(volume, 4),
            "price_open": px,
            "sl": round(sl, 2),
            "tp": round(tp, 2),
            "comment": comment,
        }
        return {"retcode": 10009, "ticket": tid, "order": tid, "price": px, "volume": volume}

    def modify_position(self, *, ticket: int, sl: float = 0.0, tp: float = 0.0) -> dict[str, Any]:
        p = self._positions.get(int(ticket))
        if p is None:
            return {"retcode": 10036, "comment": "position not found"}
        if sl > 0:
            p["sl"] = round(sl, 2)
        if tp > 0:
            p["tp"] = round(tp, 2)
        return {"retcode": 10009, "ticket": int(ticket)}

    def close_position(self, *, ticket: int, volume: float = 0.0) -> dict[str, Any]:
        del volume
        if int(ticket) not in self._positions:
            return {"retcode": 10036, "comment": "position not found"}
        return self._close_internal(int(ticket))


def _run_preflight(args: argparse.Namespace) -> int:
    load_dotenv(ROOT / ".env")
    cfg = Config.from_env()
    print("=" * 68)
    print(f" MT5 DEMO PREFLIGHT CHECK  |  {args.symbol}  |  ORDERS=0")
    print("=" * 68)
    try:
        with loopback_native():
            bridge = NativeBridge(url=cfg.mcp_url, token=cfg.mcp_token, timeout=20.0, default_symbol=args.symbol)
            mt5 = MT5(bridge, default_symbol=args.symbol)
            try:
                info = verify_demo_preflight(mt5, args.symbol)
            finally:
                mt5.close()
    except DemoSafetyError as exc:
        print(f" FAIL (SAFETY BLOCK): {exc}")
        print("=" * 68)
        return 2
    except Exception as exc:
        print(f" FAIL (CONNECTION): {exc}")
        print("=" * 68)
        return 1

    acct = info["account"]
    sinfo = info["symbol_info"]
    print(f" Account:      #{acct['login']}  ({acct['server']})")
    print(f" Account Type: {str(acct['trade_mode']).upper()}  [VERIFIED DEMO]")
    print(f" Balance:      ${acct['balance']:,.2f} {acct['currency']}  |  Equity: ${acct['equity']:,.2f}")
    print(f" Algo Trading: trade_allowed={info['trade_allowed']}  |  trade_expert={info['trade_expert']}")
    print(
        f" Symbol:       {sinfo['symbol']}  |  Bid={sinfo['bid']}  Ask={sinfo['ask']} "
        f"|  minLot={sinfo['volume_min']}  step={sinfo['volume_step']}  stopsLevel={sinfo['stops_level']}"
    )
    print(f" Open Pos:     bot(aw5)={info['owned_open_count']}  |  other/manual={info['manual_open_count']}")
    if info["warnings"]:
        print("-" * 68)
        for w in info["warnings"]:
            print(f" WARNING: {w}")
    print("-" * 68)
    print(f" PREFLIGHT RESULT: {'READY FOR MONDAY DEMO TRADING' if info['ok'] else 'NEEDS ATTENTION'}")
    print("=" * 68)
    return 0 if info["ok"] else 2


def _run_mock(args: argparse.Namespace, report_path: Path | None) -> int:
    # 1) Verify real-account safety refusal works
    real_broker = _StatefulMockDemoBroker(trade_mode="real")
    try:
        assert_demo_account(real_broker.account_info(fresh=True))
        raise AssertionError("Safety gate failed to reject non-demo account!")
    except DemoSafetyError:
        pass

    # 2) Run full synthetic session through stateful mock Demo broker with dry_run=False
    broker = _StatefulMockDemoBroker(trade_mode="demo", balance=10000.0)
    suite = AllWeatherPaperSuite(
        initial_capital_usd=10000.0,
        risk_multiplier=args.risk_mult,
        engine_version="v5",
        wave_model=normalize_gold_model(getattr(args, "model", DEFAULT_GOLD_MODEL)),
    )
    exec_cfg = DemoExecutionConfig(
        symbol=args.symbol,
        dry_run=False,
        max_order_lot=args.max_order_lot,
        max_total_lot=args.max_total_lot,
        max_daily_loss_usd=args.max_daily_loss,
    )
    executor = AllWeatherDemoExecutor(bridge=broker, cfg=exec_cfg)
    executor.initialize()

    ticks = make_synthetic_dual_session()
    started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    last_ts, last_bid, last_ask = 0.0, 3500.0, 3500.36
    for i, (ts, bid, ask, m1_ctx) in enumerate(ticks):
        broker.set_price(bid, ask)
        evs = suite.on_tick(ts=ts, bid=bid, ask=ask, m1_context=m1_ctx)
        notes = executor.handle_events(evs, suite=suite, bid=bid, ask=ask, ts=ts)
        for line in notes:
            print(f"[{_fmt_hms(ts)}] {line}", flush=True)
        executor.sync_trailing_stops(suite, bid=bid, ask=ask, ts=ts)
        if i % 60 == 0:
            for line in executor.reconcile_with_broker(suite, bid=bid, ask=ask, ts=ts, force=True):
                print(f"[{_fmt_hms(ts)}] {line}", flush=True)
        last_ts, last_bid, last_ask = ts, bid, ask

    eof_evs = suite.close_all_open(ts=last_ts, bid=last_bid, ask=last_ask, reason="eof_mock")
    executor.handle_events(eof_evs, suite=suite, bid=last_bid, ask=last_ask, ts=last_ts)
    executor.reconcile_with_broker(suite, bid=last_bid, ask=last_ask, ts=last_ts, force=True)

    _print_panel(
        mode_tag="DEMO MOCK",
        symbol=args.symbol,
        bid=last_bid,
        ask=last_ask,
        srv_time=_fmt_hms(last_ts),
        suite=suite,
        executor=executor,
        risk_mult=args.risk_mult,
        recording=False,
    )
    if report_path is not None:
        _write_atomic_json(
            report_path,
            _build_report(
                mode="mock",
                symbol=args.symbol,
                risk_mult=args.risk_mult,
                started_utc=started_utc,
                bid=last_bid,
                ask=last_ask,
                suite=suite,
                executor=executor,
                ticks_processed=len(ticks),
                ticks_recorded=0,
                reconnect_count=0,
                consecutive_errors=0,
            ),
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="MT5 DEMO-ONLY Live Executor & Tick Recorder for Gold COMBO_AW_V5_24H"
    )
    parser.add_argument("--symbol", default="XAUUSD_i", choices=("XAUUSD_i",), help="Gold broker symbol (default XAUUSD_i)")
    parser.add_argument("--risk-mult", type=float, default=1.0, help="Lot multiplier (default 1.0; e.g. 1.0 or 2.0)")
    parser.add_argument(
        "--model",
        default=DEFAULT_GOLD_MODEL,
        choices=GOLD_MODEL_CHOICES,
        help="Gold strategy model (default: v5_m5_pullback; all models remain selectable)",
    )
    parser.add_argument(
        "--execute-demo",
        action="store_true",
        help="Submit REAL orders to verified MT5 DEMO account (without this flag, runs safe DRY-RUN with ORDERS=0)",
    )
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="Verify MT5 Demo account, Algo Trading permission, symbol specs, and order tools (0 orders)",
    )
    parser.add_argument("--mock", action="store_true", help="Run instant offline stateful Demo broker smoke test")
    parser.add_argument("--record", action="store_true", help="Record throttled Gold ticks to logs/s1_ticks_XAUUSD_i_*.jsonl")
    parser.add_argument("--max-order-lot", type=float, default=0.40, help="Max lot per single order (default 0.40)")
    parser.add_argument("--max-total-lot", type=float, default=1.20, help="Max combined open lot across bot (default 1.20)")
    parser.add_argument("--max-daily-loss", type=float, default=150.0, help="Daily Demo loss circuit breaker USD (default 150)")
    parser.add_argument("--close-on-exit", action="store_true", help="Close open bot (aw5:*) Demo positions on Ctrl+C")
    parser.add_argument("--poll-seconds", type=float, default=0.35, help="Tick poll interval seconds (default 0.35)")
    parser.add_argument("--status-seconds", type=float, default=15.0, help="Status panel refresh seconds (default 15)")
    parser.add_argument("--report-seconds", type=float, default=30.0, help="JSON report refresh seconds (default 30)")
    parser.add_argument("--minutes", type=float, default=0.0, help="Optional run duration in minutes (0 = until Ctrl+C)")
    parser.add_argument("--report-file", default="", help="JSON report path (default reports/paper_live/gold_demo_v5_live.json)")
    args = parser.parse_args(argv)

    if args.preflight:
        return _run_preflight(args)

    report_path: Path | None
    if args.report_file:
        report_path = _ensure_in_reports_or_logs(Path(args.report_file))
    elif not args.mock:
        report_path = _ensure_in_reports_or_logs(ROOT / "reports" / "paper_live" / "gold_demo_v5_live.json")
    else:
        report_path = None

    if args.mock:
        return _run_mock(args, report_path)

    try:
        with live_worker_lock(ROOT, "gold_demo") as session:
            return _run_live(args, report_path, session)
    except WorkerAlreadyRunning as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr, flush=True)
        return 2


def _run_live(args: argparse.Namespace, report_path: Path | None, session: str) -> int:
    load_dotenv(ROOT / ".env")
    cfg = Config.from_env()
    dry_run = not bool(args.execute_demo)
    mode_tag = "GOLD DRY-RUN" if dry_run else "GOLD MT5 DEMO LIVE"

    stop_requested = False

    def _handle_sig(_sig: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGBREAK"):  # Windows Studio sends CTRL_BREAK_EVENT to the child group
        signal.signal(signal.SIGBREAK, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    suite = AllWeatherPaperSuite(
        initial_capital_usd=1000.0,
        risk_multiplier=args.risk_mult,
        engine_version="v5",
        wave_model=normalize_gold_model(args.model),
    )
    exec_cfg = DemoExecutionConfig(
        symbol=args.symbol,
        dry_run=dry_run,
        max_order_lot=args.max_order_lot,
        max_total_lot=args.max_total_lot,
        max_daily_loss_usd=args.max_daily_loss,
        state_path=_ensure_in_reports_or_logs(ROOT / "logs" / "gold_demo_v5_state.json"),
        orders_log_path=_ensure_in_reports_or_logs(ROOT / "logs" / "gold_demo_v5_orders.jsonl"),
    )

    executor: AllWeatherDemoExecutor | None = None
    trades_log_path = _ensure_in_reports_or_logs(ROOT / "logs" / "gold_demo_v5_trades.jsonl")
    logged_trades_count = 0
    tick_fh: Any = None
    open_day = ""
    last_rec_quote: tuple[float, float] | None = None
    last_rec_change_ts = 0.0
    last_rec_write_ts = 0.0
    ticks_processed = 0
    ticks_recorded = 0
    reconnect_count = 0
    consecutive_errors = 0
    last_bid = 0.0
    last_ask = 0.0
    last_srv_str = ""
    chart_origin = 0.0
    m1_ctx: dict[str, Any] = {"bias": 0, "label": "WARMUP", "support": None, "resistance": None, "atr_m1": 0.0}
    start_mono = time.monotonic()
    last_status_mono = 0.0
    last_report_mono = 0.0
    last_m1_mono = 0.0

    def _rotate_tick_file(utc_day: str) -> None:
        nonlocal tick_fh, open_day
        if not args.record or utc_day == open_day:
            return
        if tick_fh is not None:
            with contextlib.suppress(Exception):
                tick_fh.flush()
                tick_fh.close()
        p = _daily_gold_tick_path(args.symbol, utc_day)
        tick_fh = _open_private_append(p)
        open_day = utc_day
        print(f"[REC] Recording {args.symbol} ticks -> {p}", flush=True)

    print("=" * 68)
    print(f" {mode_tag}  |  {args.symbol}  |  V5  |  Risk={args.risk_mult:.2g}x")
    print(f" MaxOrder={args.max_order_lot:.2f} lot  |  MaxTotal={args.max_total_lot:.2f} lot  |  DailyLossLimit=-${args.max_daily_loss:.0f}")
    print("=" * 68, flush=True)

    try:
        while not stop_requested:
            mt5: MT5 | None = None
            try:
                with loopback_native():
                    bridge = NativeBridge(url=cfg.mcp_url, token=cfg.mcp_token, timeout=20.0, default_symbol=args.symbol)
                    mt5 = MT5(bridge, default_symbol=args.symbol)

                    if executor is None:
                        candidate = AllWeatherDemoExecutor(bridge=mt5, cfg=exec_cfg)
                        pref = candidate.initialize()
                        executor = candidate
                        acct = pref["account"]
                        print(
                            f" [VERIFIED DEMO] #{acct['login']} ({acct['server']}) | "
                            f"Balance ${acct['balance']:,.2f} {acct['currency']}",
                            flush=True,
                        )
                        for w in pref["warnings"]:
                            print(f" [WARN] {w}", flush=True)
                    else:
                        # Re-verify Demo account after reconnect and bind refreshed MT5 client
                        executor.bridge = mt5
                        executor.verified_session_account()

                    srv_ts, srv_dt = _server_now(bridge)
                    chart_origin = srv_ts - time.monotonic()
                    if suite.seeded_m1_bars == 0:
                        try:
                            bars = _fetch_m1_bars(bridge, symbol=args.symbol, now_label=srv_dt, limit=200)
                            m1_ctx = analyze_m1_sr_context(bars, server_now_ts=srv_ts)
                            t0 = mt5.tick(args.symbol)
                            sp0 = max(0.0, float(t0["ask"]) - float(t0["bid"])) if float(t0["bid"]) > 0 else 0.36
                            seeded = suite.seed_m1_bars(bars, server_now_ts=srv_ts, spread=sp0)
                            print(f" [WARMUP] Seeded {seeded} M1 bars ({m1_ctx['label']})", flush=True)
                        except Exception as exc:
                            print(f" [WARN] M1 warmup failed: {exc}", flush=True)
                    last_m1_mono = time.monotonic()

                    while not stop_requested:
                        loop_t0 = time.monotonic()
                        elapsed_min = (loop_t0 - start_mono) / 60.0
                        if args.minutes > 0.0 and elapsed_min >= args.minutes:
                            stop_requested = True
                            break

                        try:
                            if (loop_t0 - last_m1_mono) >= 15.0:
                                srv_ts, srv_dt = _server_now(bridge)
                                chart_origin = srv_ts - time.monotonic()
                                bars = _fetch_m1_bars(bridge, symbol=args.symbol, now_label=srv_dt, limit=200)
                                m1_ctx = analyze_m1_sr_context(bars, server_now_ts=srv_ts)
                                if suite.seeded_m1_bars == 0:
                                    suite.seed_m1_bars(bars, server_now_ts=srv_ts, spread=max(0.0, last_ask - last_bid))
                                last_m1_mono = loop_t0

                            q = mt5.tick(args.symbol)
                            bid_now, ask_now = float(q.get("bid") or 0.0), float(q.get("ask") or 0.0)
                            if bid_now <= 0.0 or ask_now < bid_now:
                                time.sleep(max(0.5, args.poll_seconds))
                                continue

                            last_bid, last_ask = bid_now, ask_now
                            consecutive_errors = 0
                            now_ts = time.monotonic() + chart_origin
                            last_srv_str = _fmt_hms(now_ts)
                            ticks_processed += 1

                            if args.record:
                                utc_day = datetime.now(timezone.utc).strftime("%Y%m%d")
                                _rotate_tick_file(utc_day)
                                if tick_fh is not None:
                                    q_rec = (bid_now, ask_now)
                                    should_write = True
                                    if q_rec != last_rec_quote:
                                        last_rec_quote = q_rec
                                        last_rec_change_ts = now_ts
                                    elif (now_ts - last_rec_change_ts) >= 30.0 and (now_ts - last_rec_write_ts) < 10.0:
                                        should_write = False
                                    if should_write:
                                        tick_fh.write(
                                            json.dumps(
                                                {
                                                    **tick_clocks(now_ts),
                                                    "bid": bid_now,
                                                    "ask": ask_now,
                                                    "m1": {
                                                        "bias": m1_ctx.get("bias", 0),
                                                        "label": m1_ctx.get("label", "NEUTRAL"),
                                                        "support": m1_ctx.get("support"),
                                                        "resistance": m1_ctx.get("resistance"),
                                                    },
                                                }
                                            )
                                            + "\n"
                                        )
                                        last_rec_write_ts = now_ts
                                        ticks_recorded += 1
                                        if ticks_recorded % 20 == 0:
                                            tick_fh.flush()

                            evs = suite.on_tick(ts=now_ts, bid=bid_now, ask=ask_now, m1_context=m1_ctx)
                            if evs:
                                for line in executor.handle_events(evs, suite=suite, bid=bid_now, ask=ask_now, ts=now_ts):
                                    print(f"[{last_srv_str}] {line}", flush=True)
                            executor.sync_trailing_stops(suite, bid=bid_now, ask=ask_now, ts=now_ts)
                            for line in executor.reconcile_with_broker(suite, bid=bid_now, ask=ask_now, ts=now_ts):
                                print(f"[{last_srv_str}] {line}", flush=True)

                            if len(suite.trades_closed) > logged_trades_count:
                                trades_log_path.parent.mkdir(parents=True, exist_ok=True)
                                with trades_log_path.open("a", encoding="utf-8") as tfh:
                                    for tr in suite.trades_closed[logged_trades_count:]:
                                        tr.setdefault("recorded_utc", datetime.now(timezone.utc).isoformat(timespec="seconds"))
                                        row_tr = {
                                            "symbol": args.symbol,
                                            "venue": "MT5 DEMO" if not dry_run else "DRY-RUN",
                                            **tr,
                                        }
                                        tfh.write(json.dumps(row_tr, ensure_ascii=False) + "\n")
                                logged_trades_count = len(suite.trades_closed)

                            if (loop_t0 - last_status_mono) >= args.status_seconds:
                                _print_panel(
                                    mode_tag=mode_tag,
                                    symbol=args.symbol,
                                    bid=last_bid,
                                    ask=last_ask,
                                    srv_time=last_srv_str,
                                    suite=suite,
                                    executor=executor,
                                    risk_mult=args.risk_mult,
                                    recording=args.record,
                                )
                                last_status_mono = loop_t0

                            if report_path is not None and (loop_t0 - last_report_mono) >= args.report_seconds:
                                try:
                                    _write_atomic_json(
                                        report_path,
                                        _build_report(
                                            mode="dry_run" if dry_run else "demo_live",
                                            worker_session_id=session,
                                            symbol=args.symbol,
                                            risk_mult=args.risk_mult,
                                            started_utc=started_utc,
                                            bid=last_bid,
                                            ask=last_ask,
                                            suite=suite,
                                            executor=executor,
                                            ticks_processed=ticks_processed,
                                            ticks_recorded=ticks_recorded,
                                            reconnect_count=reconnect_count,
                                            consecutive_errors=consecutive_errors,
                                        ),
                                    )
                                except OSError as exc:
                                    print(
                                        f"[WARN] report write failed ({report_path.name}): {exc}",
                                        flush=True,
                                    )
                                last_report_mono = loop_t0

                        except DemoSafetyError:
                            raise
                        except Exception as exc:
                            consecutive_errors += 1
                            print(f"[WARN] poll error ({consecutive_errors}): {exc}", flush=True)
                            if consecutive_errors >= 5:
                                raise

                        sleep_left = args.poll_seconds - (time.monotonic() - loop_t0)
                        if sleep_left > 0.0:
                            time.sleep(sleep_left)

            except DemoSafetyError as exc:
                print(f"\n[CRITICAL SAFETY STOP] {exc}", file=sys.stderr, flush=True)
                return 2
            except Exception as exc:
                if stop_requested:
                    break
                reconnect_count += 1
                print(f"[RECONNECT #{reconnect_count}] {exc} — retrying in 3s...", flush=True)
                time.sleep(3.0)
            finally:
                if mt5 is not None:
                    with contextlib.suppress(Exception):
                        mt5.close()
    finally:
        if executor is not None:
            if args.close_on_exit and executor.all_tracked_tickets():
                print("[EXIT] Closing open bot (aw5:*) Demo positions...", flush=True)
                with contextlib.suppress(Exception), loopback_native():
                    b_end = NativeBridge(url=cfg.mcp_url, token=cfg.mcp_token, timeout=15.0, default_symbol=args.symbol)
                    m_end = MT5(b_end, default_symbol=args.symbol)
                    try:
                        executor.bridge = m_end
                        n_cl = executor.close_owned_positions(reason="close_on_exit")
                        print(f"[EXIT] Closed {n_cl} bot Demo ticket(s).", flush=True)
                    finally:
                        m_end.close()
            elif executor.all_tracked_tickets():
                print(
                    f"[EXIT] {len(executor.all_tracked_tickets())} bot Demo ticket(s) left open "
                    "with broker-side protective SL intact (pass --close-on-exit to auto-close).",
                    flush=True,
                )
            if report_path is not None:
                with contextlib.suppress(Exception):
                    _write_atomic_json(
                        report_path,
                        _build_report(
                            mode="stopped",
                            worker_session_id=session,
                            symbol=args.symbol,
                            risk_mult=args.risk_mult,
                            started_utc=started_utc,
                            bid=last_bid,
                            ask=last_ask,
                            suite=suite,
                            executor=executor,
                            ticks_processed=ticks_processed,
                            ticks_recorded=ticks_recorded,
                            reconnect_count=reconnect_count,
                            consecutive_errors=consecutive_errors,
                        ),
                    )
            _print_panel(
                mode_tag=f"{mode_tag} (STOPPED)",
                symbol=args.symbol,
                bid=last_bid,
                ask=last_ask,
                srv_time=last_srv_str or "clock unavailable",
                suite=suite,
                executor=executor,
                risk_mult=args.risk_mult,
                recording=args.record,
            )
        if tick_fh is not None:
            with contextlib.suppress(Exception):
                tick_fh.flush()
                tick_fh.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
