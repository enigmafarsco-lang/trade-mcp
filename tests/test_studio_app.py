from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from trade_mcp.studio_app import create_studio_server


def _http_get(url: str) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


def _http_post(url: str, payload: dict) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8")


def test_studio_server_state_chart_logs_and_readonly_guard(tmp_path: Path) -> None:
    rep_dir = tmp_path / "reports" / "paper_live"
    logs_dir = tmp_path / "logs"
    rep_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)

    # Seed realistic Gold Demo live report + Multi-Symbol live report + live tick logs + orders log
    (rep_dir / "gold_demo_v5_live.json").write_text(
        json.dumps({
            "schema": "gold_demo_v5_live_v1",
            "mode": "demo_live",
            "dry_run": False,
            "risk_multiplier": 1.0,
            "orders_filled": 4,
            "updated_utc": "2026-11-30T10:15:00+00:00",
            "demo_account": {
                "login": 888001,
                "server": "Alpari-MT5-Demo",
                "balance_usd": 10042.50,
                "equity_usd": 10055.20,
                "session_pnl_usd": 55.20,
            },
            "strategy_shadow": {"trades_count": 3, "wins": 2, "losses": 1, "net_profit_usd": 55.20},
            "open_tickets": [
                {"ticket": 50011, "engine": "VSNAP6_24H", "role": "runner", "side": "buy", "volume": 0.01, "open_price": 4150.20, "sl": 4149.60}
            ],
            "recent_trades": [
                {"side": "buy", "net_pnl_usd": 31.40, "closed_utc": "2026-11-30T09:50:00+00:00", "avg_entry": 4142.0, "exit_price": 4148.2, "total_volume": 0.05},
                {"side": "sell", "net_pnl_usd": 23.80, "closed_utc": "2026-11-30T10:05:00+00:00", "avg_entry": 4151.0, "exit_price": 4147.0, "total_volume": 0.05},
            ],
            "live_state": {"bid": 4153.10, "ask": 4153.48},
        }),
        encoding="utf-8",
    )
    (rep_dir / "multi_symbol_aw_v5_live.json").write_text(
        json.dumps({
            "schema": "multi_symbol_aw_v5_live_v1",
            "preset": "all",
            "updated_utc": "2026-11-30T10:15:00+00:00",
            "symbols": {
                "NAS100_i": {
                    "role": "proven",
                    "quote": {"bid": 26710.5, "ask": 26714.4},
                    "account": {"net_profit_usd": 15.92, "floating_pnl_usd": 0.0, "trades_count": 15},
                    "open_positions": [],
                },
                "XAGUSD_i": {
                    "role": "proven",
                    "quote": {"bid": 43.742, "ask": 43.770},
                    "account": {"net_profit_usd": 13.43, "floating_pnl_usd": 0.0, "trades_count": 2},
                    "open_positions": [],
                },
            },
        }),
        encoding="utf-8",
    )
    now = time.time()
    with (logs_dir / "s1_ticks_XAUUSD_i_20261130.jsonl").open("w", encoding="utf-8") as fh:
        for i in range(60):
            px = 4148.0 + i * 0.08
            fh.write(json.dumps({"ts": now - 60 + i, "bid": round(px, 2), "ask": round(px + 0.36, 2)}) + "\n")
    with (logs_dir / "gold_demo_v5_orders.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 20)),
            "action": "DEMO_OPEN_OK",
            "dry_run": False,
            "symbol": "XAUUSD_i",
            "side": "buy",
            "volume": 0.01,
            "open_price": 4150.20,
            "ticket": 50011,
        }) + "\n")

    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        st_html, html = _http_get(f"{base}/")
        assert st_html == 200
        assert "All-Weather V5 Trading Studio" in html

        st_state, raw_state = _http_get(f"{base}/api/state")
        assert st_state == 200
        state = json.loads(raw_state)
        assert state["gold"]["mode"] == "MT5 DEMO LIVE"
        assert state["gold"]["pnl_usd"] == 55.2
        assert state["multi"]["proven_pnl_usd"] == 29.35
        assert state["summary"]["combined_pnl_usd"] == 84.55
        assert state["summary"]["recording_active_symbols"] == 1
        assert len(state["symbols_board"]) == 13
        assert len(state["open_positions"]) == 1
        assert len(state["activity_feed"]) >= 3
        assert state["time_buckets"][0]["label"] == "Last 5 Hours"
        assert state["time_buckets"][0]["pnl_usd"] == 55.2

        st_chart, raw_chart = _http_get(f"{base}/api/chart?symbol=XAUUSD_i")
        assert st_chart == 200
        chart = json.loads(raw_chart)
        assert chart["symbol"] == "XAUUSD_i"
        assert chart["count"] == 60
        assert len(chart["markers"]) == 1

        st_logs, raw_logs = _http_get(f"{base}/api/logs?worker=gold_demo")
        assert st_logs == 200
        assert json.loads(raw_logs)["worker"] == "gold_demo"

        st_rep, raw_rep = _http_get(f"{base}/api/report")
        assert st_rep == 200
        rep_obj = json.loads(raw_rep)
        assert rep_obj["ok"] is True
        assert "ALL-WEATHER V5 STUDIO REPORT" in rep_obj["report"]
        assert "PROFIT / LOSS: Gold +$55.20 | NAS100+XAGUSD +$29.35" in rep_obj["report"]
        assert "R/DD" not in rep_obj["report"]

        # Controls MUST be blocked cleanly (403) in read_only mode
        st_ctrl, raw_ctrl = _http_post(f"{base}/api/control", {"action": "start_gold"})
        assert st_ctrl == 403
        assert json.loads(raw_ctrl)["ok"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_studio_ignores_legacy_v3_paper_report(tmp_path: Path) -> None:
    rep_dir = tmp_path / "reports" / "paper_live"
    rep_dir.mkdir(parents=True)
    # Obsolete V3 paper report must NOT be loaded into the V5 Studio
    (rep_dir / "all_weather_live_r2x.json").write_text(
        json.dumps({
            "schema": "all_weather_pro_m1_paper_v1",
            "account": {"portfolio": "COMBO_AW_V3_24H", "net_profit_usd": -34.94, "balance_usd": 965.06, "trades_count": 14},
            "recent_trades": [{"side": "buy", "net_pnl_usd": -34.94, "closed_utc": "2026-11-27T07:00:00+00:00"}],
        }),
        encoding="utf-8",
    )
    server, reader, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    try:
        state = reader.build_state()
        assert state["gold"]["source"] == "none"
        assert state["gold"]["mode"] == "V5 READY"
        assert state["gold"]["pnl_usd"] == 0.0
        assert state["gold"]["trades"] == 0
        assert state["symbols_board"][0]["role"] == "DEMO"
    finally:
        server.server_close()

