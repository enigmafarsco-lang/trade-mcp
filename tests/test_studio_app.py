from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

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


def test_studio_server_state_chart_logs_and_readonly_guard(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("trade_mcp.studio_app._live_session", lambda root, name: "fixture" if name == "gold_demo" else None)
    rep_dir = tmp_path / "reports" / "paper_live"
    logs_dir = tmp_path / "logs"
    rep_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)

    # Seed realistic Gold Demo live report + Multi-Symbol live report + live tick logs + orders log
    (rep_dir / "gold_demo_v5_live.json").write_text(
        json.dumps({
            "schema": "gold_demo_v5_live_v1",
            "mode": "demo_live",
            "worker_session_id": "fixture",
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
                {"side": "buy", "net_pnl_usd": 31.40, "recorded_utc": "2026-11-30T09:50:00Z", "closed_utc": "2026-11-30T09:50:00+00:00", "avg_entry": 4142.0, "exit_price": 4148.2, "total_volume": 0.05},
                {"side": "sell", "net_pnl_usd": 23.80, "recorded_utc": "2026-11-30T10:05:00Z", "closed_utc": "2026-11-30T10:05:00+00:00", "avg_entry": 4151.0, "exit_price": 4147.0, "total_volume": 0.05},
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
                "US500_i": {
                    "role": "watch",
                    "quote": {"bid": 6100.0, "ask": 6100.5},
                    "account": {"net_profit_usd": -12.50, "floating_pnl_usd": 0.0, "trades_count": 1},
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
            "opened_ts": now - 20,
            "action": "DEMO_OPEN_OK",
            "dry_run": False,
            "symbol": "XAUUSD_i",
            "side": "buy",
            "volume": 0.01,
            "open_price": 4150.20,
            "ticket": 50011,
        }) + "\n")
    # XAUUSD_i is a champion symbol: its chart markers come from the engine's
    # own trader.log, not from the gold-demo paper orders above.
    champ_dir = tmp_path / "champions-offline" / "live_state"
    champ_dir.mkdir(parents=True)
    _o = datetime.fromtimestamp(now - 20, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _c = datetime.fromtimestamp(now - 10, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (champ_dir / "trader.log").write_text(
        f"[{_o}] MOTHER H1_DONCHIAN50_LONDON buy vol=0.01 entry=4150.20 stop=4149.60 "
        f"risk=$5.0 ticket=50011\n"
        f"[{_c}] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=3.10\n",
        encoding="utf-8")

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
        assert state["multi"]["all_pnl_usd"] == 16.85
        # Total = Gold + all 21 non-gold symbols (incl. watchlist), not just
        # NAS100/XAGUSD.  The old assertion encoded the omitted-watchlist bug.
        assert state["summary"]["combined_pnl_usd"] == 72.05
        assert state["summary"]["proven_combined_pnl_usd"] == 84.55
        assert state["summary"]["recording_active_symbols"] == 1
        # 22 paper rows + BRN_i, which is a champion symbol outside the paper
        # watchlist and must still appear on the Champion Live Board.
        assert len(state["symbols_board"]) == 23
        assert {"XAUUSD_i", "BRN_i", "BITCOIN_i", "ETHEREUM_i"} <= {
            r["symbol"] for r in state["symbols_board"]}
        assert len(state["open_positions"]) == 1
        assert len(state["activity_feed"]) >= 3
        assert state["time_buckets"][0]["label"] == "Last 5 Hours"
        # The strip is champion-only now: the champion XAU mother closed 10s
        # before "now" with net +3.10, so it lands in the last five hours.
        assert state["time_buckets"][0]["pnl_usd"] == 3.10
        assert state["time_buckets"][0]["trades"] == 1

        st_chart, raw_chart = _http_get(f"{base}/api/chart?symbol=XAUUSD_i")
        assert st_chart == 200
        chart = json.loads(raw_chart)
        assert chart["symbol"] == "XAUUSD_i"
        assert chart["count"] == 60
        # entry marker from the champion engine's own log (the log records the
        # net but not the exit price, so without an MT5 deal there is no exit dot)
        assert len(chart["markers"]) == 1
        assert chart["markers"][0]["price"] == 4150.2

        st_logs, raw_logs = _http_get(f"{base}/api/logs?worker=gold_demo")
        assert st_logs == 200
        assert json.loads(raw_logs)["worker"] == "gold_demo"

        st_rep, raw_rep = _http_get(f"{base}/api/report")
        assert st_rep == 200
        rep_obj = json.loads(raw_rep)
        assert rep_obj["ok"] is True
        assert "ALL-WEATHER V5 STUDIO REPORT" in rep_obj["report"]
        assert "PROFIT / LOSS: Gold +$55.20 | NAS100+XAGUSD +$29.35 | All-21 +$16.85 | Total +$72.05" in rep_obj["report"]
        assert "Workers: Gold=OFF | Brent=OFF | BTC=OFF | ETH=OFF" in rep_obj["report"]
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


def test_studio_candles_ticks_and_per_symbol_pnl_curves(tmp_path: Path) -> None:
    rep_dir = tmp_path / "reports" / "paper_live"
    logs_dir = tmp_path / "logs"
    rep_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)

    # Create 20 minutes of 1-second ticks so M1, M5, M15, H1 all build real OHLC bars
    base_ts = 1796000400  # exact minute/hour boundary
    tick_file = logs_dir / "s1_ticks_XAUUSD_i_20261130.jsonl"
    with tick_file.open("w", encoding="utf-8") as fh:
        for sec in range(0, 1200, 1):
            px = 4150.0 + (sec * 0.01) + (0.4 if (sec % 20) < 10 else -0.3)
            fh.write(json.dumps({"ts": base_ts + sec, "bid": round(px, 2), "ask": round(px + 0.38, 2)}) + "\n")

    # Legacy shadow waves were labelled MT5 DEMO by the worker; they are not broker deals.
    with (logs_dir / "gold_demo_v5_trades.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "symbol": "XAUUSD_i", "venue": "MT5 DEMO", "side": "buy",
            "net_pnl_usd": 42.50, "closed_utc": "2026-11-30T09:10:00+00:00",
            "avg_entry": 4148.0, "exit_price": 4154.0, "total_volume": 0.07,
        }) + "\n")
        fh.write(json.dumps({
            "symbol": "XAUUSD_i", "venue": "MT5 DEMO", "side": "sell",
            "net_pnl_usd": -12.00, "closed_utc": "2026-11-30T09:30:00+00:00",
            "avg_entry": 4155.0, "exit_price": 4157.0, "total_volume": 0.06,
        }) + "\n")
    with (logs_dir / "multi_symbol_aw_v5_trades.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "symbol": "NAS100_i", "side": "buy", "net_pnl_usd": 18.40,
            "closed_utc": "2026-11-30T09:20:00+00:00",
            "avg_entry": 26700.0, "exit_price": 26745.0, "total_volume": 0.40,
        }) + "\n")
    # The champion's own closed mother — the live curve reads this, not the
    # paper journals above.
    champ_dir = tmp_path / "champions-offline" / "live_state_btc"
    champ_dir.mkdir(parents=True)
    (champ_dir / "trader.log").write_text("\n".join([
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828",
        "[2026-12-11T10:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-3.36",
    ]) + "\n", encoding="utf-8")

    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"

        # 1) Candles M1, M5, M15, H1
        st_m1, raw_m1 = _http_get(f"{base}/api/candles?symbol=XAUUSD_i&tf=M1")
        assert st_m1 == 200
        c_m1 = json.loads(raw_m1)
        assert c_m1["tf"] == "M1"
        assert c_m1["count"] == 20

        st_m5, raw_m5 = _http_get(f"{base}/api/candles?symbol=XAUUSD_i&tf=M5")
        assert st_m5 == 200
        c_m5 = json.loads(raw_m5)
        assert c_m5["tf"] == "M5"
        assert c_m5["count"] == 4
        assert c_m5["candles"][0]["h"] >= c_m5["candles"][0]["l"]

        st_h1, raw_h1 = _http_get(f"{base}/api/candles?symbol=XAUUSD_i&tf=H1")
        assert st_h1 == 200
        assert json.loads(raw_h1)["count"] == 1

        # Append one more minute of ticks and confirm incremental cache picks it up immediately
        with tick_file.open("a", encoding="utf-8") as fh:
            for sec in range(1200, 1260):
                fh.write(json.dumps({"ts": base_ts + sec, "bid": 4170.0, "ask": 4170.38}) + "\n")
        _, raw_m1_after = _http_get(f"{base}/api/candles?symbol=XAUUSD_i&tf=M1")
        assert json.loads(raw_m1_after)["count"] == 21

        # 2) Second-by-second ticks
        st_tk, raw_tk = _http_get(f"{base}/api/ticks?symbol=XAUUSD_i&limit=120")
        assert st_tk == 200
        tk = json.loads(raw_tk)
        assert tk["count"] == 120
        assert tk["last_bid"] == 4170.0
        assert abs(tk["spread"] - 0.38) < 1e-4

        # 3) Profit/Loss Curve (live) is champion-only: the four demo engines,
        #    from their own trader.log. The 21 paper symbols are not in it.
        st_all, raw_all = _http_get(f"{base}/api/pnl_curve?symbol=ALL&mode=live")
        assert st_all == 200
        p_all = json.loads(raw_all)
        assert p_all["symbol"] == "ALL" and p_all["venue"] == "MT5 DEMO"
        assert [x["symbol"] for x in p_all["per_symbol"]] == [
            "ALL", "XAUUSD_i", "BRN_i", "BITCOIN_i", "ETHEREUM_i"]
        btc = next(x for x in p_all["per_symbol"] if x["symbol"] == "BITCOIN_i")
        assert btc["pnl_usd"] == -3.36 and btc["trades"] == 1
        assert p_all["summary"]["total_pnl_usd"] == -3.36
        assert all(x["venue"] == "MT5 DEMO" for x in p_all["per_symbol"])

        st_au, raw_au = _http_get(f"{base}/api/pnl_curve?symbol=XAUUSD_i&mode=live")
        assert st_au == 200
        p_au = json.loads(raw_au)
        assert p_au["venue"] == "MT5 DEMO"
        assert p_au["summary"]["total_pnl_usd"] == 0.0 and p_au["points"] == []

        # 4) Replay mode on the champion's recorded Gold ticks
        st_rep, raw_rep = _http_get(f"{base}/api/pnl_curve?symbol=XAUUSD_i&mode=replay&risk_mult=1.0")
        assert st_rep == 200
        p_rep = json.loads(raw_rep)
        assert p_rep["mode"] == "replay"
        assert p_rep["symbol"] == "XAUUSD_i"
        assert "V5 PAPER REPLAY" in p_rep["venue"]
    finally:
        server.shutdown()
        server.server_close()


def test_studio_gold_paper_replay_generates_v5_trades_and_curve(tmp_path: Path) -> None:
    from trade_mcp.s1_dual_radar import make_synthetic_dual_session

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)
    ticks = make_synthetic_dual_session()
    with (logs_dir / "s1_ticks_XAUUSD_i_20261130.jsonl").open("w", encoding="utf-8") as fh:
        for ts, bid, ask, *_ in ticks:
            fh.write(json.dumps({"ts": ts, "bid": bid, "ask": ask}) + "\n")

    server, reader, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    try:
        res = reader.build_pnl_curve("XAUUSD_i", mode="replay", risk_mult=1.0)
        assert res["mode"] == "replay"
        assert res["symbol"] == "XAUUSD_i"
        assert res["summary"]["trades"] > 0
        assert len(res["points"]) >= 2
        assert res["points"][0]["cum_pnl_usd"] == 0.0
        assert res["points"][-1]["cum_pnl_usd"] == res["summary"]["total_pnl_usd"]
        assert res["by_day"]
        assert round(sum(d["pnl_usd"] for d in res["by_day"]), 2) == res["summary"]["total_pnl_usd"]
    finally:
        server.server_close()


def test_studio_gold_replay_exact_parity_with_ab_test_audit(tmp_path: Path) -> None:
    """Studio Gold V5 Paper Replay (2x) must match ab_test_structural_risk B6_HTF120_DYN_L1 penny-for-penny,
    even with >7 files, overlapping duplicate recorders (~0.05s offset), XAUUSD vs XAUUSD_i filenames,
    and a trailing 400s frozen market-closed quote tail.
    """
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))

    from ab_test_structural_risk import VARIANTS, _trim_frozen_segment_tails, run_gold_variant
    from audit_and_fix_gold_bugs import load_deduplicated_gold_segments

    from trade_mcp.s1_dual_radar import make_synthetic_dual_session

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)
    ticks = make_synthetic_dual_session()

    # Split across 9 files (>7) mixing s1_ticks_XAUUSD_* and s1_ticks_XAUUSD_i_*
    # plus overlapping duplicate recorder ticks (+0.05s) and a 400s frozen tail at the end.
    chunk_sz = max(1, len(ticks) // 8)
    for idx in range(8):
        chunk = ticks[idx * chunk_sz : (idx + 1) * chunk_sz if idx < 7 else len(ticks)]
        prefix = "s1_ticks_XAUUSD" if idx == 0 else "s1_ticks_XAUUSD_i"
        p = logs_dir / f"{prefix}_2026112{5 + (idx // 3)}_{idx:02d}.jsonl"
        with p.open("w", encoding="utf-8") as fh:
            for ts, bid, ask, *_ in chunk:
                fh.write(json.dumps({"ts": ts, "bid": bid, "ask": ask}) + "\n")
            if idx == 7 and chunk:
                last_ts, last_b, last_a, *_ = chunk[-1]
                for step in range(1, 405):
                    fh.write(json.dumps({"ts": last_ts + step, "bid": last_b, "ask": last_a}) + "\n")

    # 9th overlapping duplicate recorder file (+0.05s jitter on first 300 ticks)
    with (logs_dir / "s1_ticks_XAUUSD_i_20261125_dup.jsonl").open("w", encoding="utf-8") as fh:
        for ts, bid, ask, *_ in ticks[:300]:
            fh.write(json.dumps({"ts": ts + 0.05, "bid": bid, "ask": ask}) + "\n")

    # 1) Official audited benchmark path (ab_test_structural_risk.py B6_HTF120_DYN_L1 @ 2x)
    b6 = next(v for v in VARIANTS if v.name == "B6_HTF120_DYN_L1")
    segs, n_files = load_deduplicated_gold_segments(logs_dir)
    assert n_files == 9
    segs, removed = _trim_frozen_segment_tails(segs, freeze_tail_sec=300.0)
    assert removed >= 400
    audit_res = run_gold_variant(segs, b6, risk_multiplier=2.0)
    audit_waves = sorted(audit_res["waves"], key=lambda w: float(w.get("closed_at", 0.0)))

    # 2) Studio Gold V5 Paper Replay path (2x)
    server, reader, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    try:
        studio_res = reader.build_pnl_curve("XAUUSD_i", mode="replay", risk_mult=2.0)
        assert studio_res["summary"]["trades"] == len(audit_waves)
        assert studio_res["summary"]["trades"] > 0
        assert studio_res["summary"]["total_pnl_usd"] == audit_res["stats"]["net"]
        assert round(sum(d["pnl_usd"] for d in studio_res["by_day"]), 2) == audit_res["stats"]["net"]

        # Exact trade-by-trade parity (oldest -> newest)
        studio_chrono = list(reversed(studio_res["trades_list"]))
        assert len(studio_chrono) == len(audit_waves)
        for st_tr, au_tr in zip(studio_chrono, audit_waves, strict=True):
            assert st_tr["side"] == str(au_tr["side"]).upper()
            assert st_tr["pnl_usd"] == round(float(au_tr["net_pnl_usd"]), 2)
            assert abs(st_tr["entry"] - float(au_tr["avg_entry"])) < 1e-6
            assert abs(st_tr["exit"] - float(au_tr["exit_price"])) < 1e-6
            assert abs(st_tr["volume"] - float(au_tr["total_volume"])) < 1e-6
    finally:
        server.server_close()


def test_studio_non_gold_symbols_replay_nas100_eth_and_all(tmp_path: Path) -> None:
    """Champion non-Gold symbols (BRN_i, ETHEREUM_i, frozen BITCOIN_i) and ALL replay cleanly."""
    from trade_mcp.s1_dual_radar import make_synthetic_dual_session

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)
    gold_ticks = make_synthetic_dual_session()

    # 1) Gold ticks
    with (logs_dir / "s1_ticks_XAUUSD_i_20261128.jsonl").open("w", encoding="utf-8") as fh:
        for ts, bid, ask, *_ in gold_ticks:
            fh.write(json.dumps({"ts": ts, "bid": bid, "ask": ask}) + "\n")

    # 2) BRN_i ticks linearly scaled from Gold (spread ~3.90 => scale ~9.75)
    nas_scale = 9.75
    base_gold = gold_ticks[0][1]
    with (logs_dir / "s1_ticks_BRN_i_20261128.jsonl").open("w", encoding="utf-8") as fh:
        for ts, bid, ask, *_ in gold_ticks:
            sp = max(0.20, ask - bid) * nas_scale
            nb = 26000.0 + (bid - base_gold) * nas_scale
            fh.write(json.dumps({"ts": ts, "bid": round(nb, 2), "ask": round(nb + sp, 2)}) + "\n")

    # 3) ETHEREUM_i ticks linearly scaled from Gold (spread ~1.45 => scale ~3.625)
    eth_scale = 3.625
    with (logs_dir / "s1_ticks_ETHEREUM_i_20261129.jsonl").open("w", encoding="utf-8") as fh:
        for ts, bid, ask, *_ in gold_ticks:
            sp = max(0.20, ask - bid) * eth_scale
            eb = 1600.0 + (bid - base_gold) * eth_scale
            fh.write(json.dumps({"ts": ts, "bid": round(eb, 2), "ask": round(eb + sp, 2)}) + "\n")

    # 4) BITCOIN_i weekend frozen-only file (all identical quotes for 400s -> stripped cleanly to 1 tick)
    with (logs_dir / "s1_ticks_BITCOIN_i_20261129.jsonl").open("w", encoding="utf-8") as fh:
        for i in range(400):
            fh.write(json.dumps({"ts": 1795950000.0 + i, "bid": 7301.8, "ask": 7303.1}) + "\n")

    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"

        # BRN_i 2x replay
        st_nq, raw_nq = _http_get(f"{base}/api/pnl_curve?symbol=BRN_i&mode=replay&risk_mult=2.0")
        assert st_nq == 200
        nq = json.loads(raw_nq)
        assert nq["symbol"] == "BRN_i"
        assert nq["summary"]["trades"] > 0
        assert nq["replayed_ticks"] > 100
        assert nq["points"][-1]["cum_pnl_usd"] == nq["summary"]["total_pnl_usd"]
        assert round(sum(d["pnl_usd"] for d in nq["by_day"]), 2) == nq["summary"]["total_pnl_usd"]

        # ETHEREUM_i 1x replay
        st_eth, raw_eth = _http_get(f"{base}/api/pnl_curve?symbol=ETHEREUM_i&mode=replay&risk_mult=1.0")
        assert st_eth == 200
        eth = json.loads(raw_eth)
        assert eth["symbol"] == "ETHEREUM_i"
        assert eth["summary"]["trades"] > 0
        assert eth["points"][-1]["cum_pnl_usd"] == eth["summary"]["total_pnl_usd"]

        # Frozen weekend BITCOIN_i replay -> clean HTTP 200 with 0 trades and <60 active ticks
        st_us, raw_us = _http_get(f"{base}/api/pnl_curve?symbol=BITCOIN_i&mode=replay&risk_mult=1.0")
        assert st_us == 200
        us = json.loads(raw_us)
        assert us["symbol"] == "BITCOIN_i"
        assert us["summary"]["trades"] == 0
        assert us["replayed_files"] == 1
        assert us["replayed_ticks"] < 60

        # ALL replay combines Gold + NAS100 + ETH without crashing
        st_all, raw_all = _http_get(f"{base}/api/pnl_curve?symbol=ALL&mode=replay&risk_mult=2.0")
        assert st_all == 200
        all_d = json.loads(raw_all)
        assert all_d["symbol"] == "ALL"
        assert all_d["summary"]["trades"] > nq["summary"]["trades"]
    finally:
        server.shutdown()
        server.server_close()


def test_select_live_ref_spread_tightens_inflated_crypto_and_protects_weekend_fx() -> None:
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))

    from daytrade_multi_symbol_live import ACTIVE_MEDIAN_SPREAD_DEFAULTS, _select_live_ref_spread

    # Live crypto spread tighter than Friday scan snapshot -> immediately tightens calibration!
    assert _select_live_ref_spread("ETHEREUM_i", ACTIVE_MEDIAN_SPREAD_DEFAULTS, 1.45) == 1.45
    assert _select_live_ref_spread("BITCOIN_i", ACTIVE_MEDIAN_SPREAD_DEFAULTS, 32.0) == 32.0
    # Audited symbols stay anchored to full-week active median spreads
    assert _select_live_ref_spread("NAS100_i", ACTIVE_MEDIAN_SPREAD_DEFAULTS, 12.0) == 3.90
    assert _select_live_ref_spread("XAGUSD_i", ACTIVE_MEDIAN_SPREAD_DEFAULTS, 0.09) == 0.028
    # Unaudited weekend-closed FX with widened Sunday spread stays anchored to weekday tight spread
    assert _select_live_ref_spread("USDJPY_i", ACTIVE_MEDIAN_SPREAD_DEFAULTS, 0.08) == 0.015


def test_radar_summary_reports_scanning_and_market_closed_accurately() -> None:
    from trade_mcp.multi_symbol_aw_v4 import NormalizedAllWeatherV5

    # 1) Classic `v5_pure` non-crypto symbol (NAS100_i) uses 60s trigger window ($58.50 @ $3.90 spread)
    nas = NormalizedAllWeatherV5(
        symbol="NAS100_i",
        price_scale=3.90 / 0.40,
        usd_per_price_unit=1.0,
        lot_scale=1.0,
        digits=1,
        wave_model="v5_pure",
    )
    assert nas.crypto_engine is None
    assert nas.m5_engine is None
    t0 = 1795950000.0
    ctx = {"bias": 0, "label": "CHOP_NEUTRAL", "support": None, "resistance": None, "atr_m1": 1.0}
    for i in range(30):
        px = 26000.0 + (29.25 * i / 29.0)
        nas.on_tick(t0 + i, round(px, 1), round(px + 3.90, 1), ctx)
    rd_nas = nas.radar_summary(26029.2, 26033.1)
    assert rd_nas["status"] == "SCANNING"
    assert rd_nas["window_label"] == "60s"
    assert abs(rd_nas["need_primary"] - 58.50) < 0.1
    assert 45 <= rd_nas["pct_to_trigger"] <= 55

    # Freeze quote for 310s -> MARKET_CLOSED
    for i in range(310):
        nas.on_tick(t0 + 40 + i, 26029.2, 26033.1, ctx)
    assert nas.radar_summary(26029.2, 26033.1)["status"] == "MARKET_CLOSED"

    # 2) Default model is `v5_m5_pullback` (proven best combined on 2.41M real ticks); Crypto skips M5 drag & CryptoWave stays switchable
    eth_default = NormalizedAllWeatherV5(
        symbol="ETHEREUM_i",
        price_scale=1.45 / 0.40,
        usd_per_price_unit=5.0,
        lot_scale=6.0,
        digits=2,
    )
    assert eth_default.wave_model == "v5_m5_pullback"
    assert eth_default.crypto_engine is None
    assert eth_default.m5_engine is None

    nas_default = NormalizedAllWeatherV5(
        symbol="NAS100_i",
        price_scale=3.90 / 0.40,
        usd_per_price_unit=1.0,
        lot_scale=1.0,
        digits=1,
    )
    assert nas_default.wave_model == "v5_m5_pullback"
    assert nas_default.m5_engine is not None
    assert nas_default.m5_engine.cfg.name == "M5_EMA_PULLBACK_PRO"

    eth = NormalizedAllWeatherV5(
        symbol="ETHEREUM_i",
        price_scale=1.45 / 0.40,
        usd_per_price_unit=5.0,
        lot_scale=6.0,
        digits=2,
        wave_model="v5_crypto_wave",
    )
    assert eth.crypto_engine is not None
    for i in range(30):
        px = 1600.0 + (4.0 * i / 29.0)
        eth.on_tick(t0 + i, round(px, 2), round(px + 1.45, 2), ctx)
    rd_eth = eth.radar_summary(1604.0, 1605.45)
    assert rd_eth["status"] == "SCANNING"
    assert rd_eth["window_label"] == "5m"
    assert abs(rd_eth["need_primary"] - (2.00 * 1.45 / 0.40)) < 0.05
    assert abs(rd_eth["ref_spread"] - 1.45) < 0.02
    assert 50 <= rd_eth["pct_to_trigger"] <= 60

    # 3) Switching to `v5_med_wave_all` enables medium wave on non-Gold while keeping Gold XAUUSD_i untouched
    nas_mw = NormalizedAllWeatherV5(
        symbol="NAS100_i",
        price_scale=3.90 / 0.40,
        usd_per_price_unit=1.0,
        lot_scale=1.0,
        digits=1,
        wave_model="v5_med_wave_all",
    )
    xau_mw = NormalizedAllWeatherV5(
        symbol="XAUUSD_i",
        price_scale=1.0,
        usd_per_price_unit=100.0,
        lot_scale=1.0,
        digits=2,
        wave_model="v5_med_wave_all",
    )
    assert nas_mw.crypto_engine is not None
    assert xau_mw.crypto_engine is None


def test_crypto_wave_v5_profits_on_btc_and_eth_rallies_and_skips_chop(tmp_path: Path) -> None:
    """CryptoWaveEngine inside Studio V5 Paper Replay must:
    1) Calibrate Friday ($90 BTC) and Sunday ($42.25 BTC) segments causally without cross-day spread poisoning,
    2) Skip quiet chop and block blow-off top / 2-hour double-top chases on real ETH stair-step sessions,
    3) Book strong net profit on both BITCOIN_i and ETHEREUM_i via early breakouts & pullback-reclaim + Chandelier trail.
    """
    import math

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)
    t_fri = 1795770000.0
    t_sun = 1795950000.0

    def _write_path(path: Path, t0: float, pts: list[tuple[int, float]], spread: float, noise: float) -> None:
        with path.open("w", encoding="utf-8") as fh:
            for idx in range(len(pts) - 1):
                ta, pa = pts[idx]
                tb, pb = pts[idx + 1]
                n = max(1, tb - ta)
                for k in range(n):
                    mid = pa + (pb - pa) * (k / n) + noise * math.sin((ta + k) * 0.25)
                    fh.write(json.dumps({
                        "ts": t0 + ta + k,
                        "bid": round(mid - spread / 2.0, 2),
                        "ask": round(mid + spread / 2.0, 2),
                    }) + "\n")

    # Friday wide-spread ($90) BTC chop -> must NOT poison Sunday's $42.25 spread calibration
    btc_fri_chop = [(0, 61300.0), (900, 61420.0), (1800, 61280.0), (2700, 61360.0)]
    _write_path(logs_dir / "s1_ticks_BITCOIN_i_20261127.jsonl", t_fri, btc_fri_chop, spread=90.0, noise=15.0)

    # Sunday BTC rally + mid-wave shakeout (spread=$42.25)
    btc_sun_pts = [
        (0, 58820.0), (1200, 58850.0), (1800, 58837.0),
        (2100, 59150.0), (2400, 59402.0), (2700, 59650.0),
        (3000, 59390.0), (3300, 59580.0), (3600, 59890.0),
        (3900, 60036.0), (4300, 59780.0), (4800, 59800.0),
    ]
    _write_path(logs_dir / "s1_ticks_BITCOIN_i_20261129.jsonl", t_sun, btc_sun_pts, spread=42.25, noise=10.0)

    # Sunday ETH stair-step session with 13:00 stop-hunt flush, two $12 pullbacks, and 2h double-top trap
    eth_sun_pts = [
        (0, 1618.0), (900, 1619.0), (1500, 1617.0),
        (1800, 1609.0), (2100, 1621.0), (2400, 1614.0),
        (2700, 1604.0), (3600, 1614.0), (4200, 1625.0),
        (4600, 1635.0), (5200, 1623.0), (5500, 1629.0),
        (6000, 1644.0), (6600, 1656.0), (6900, 1661.6),
        (7500, 1650.0), (8400, 1654.0), (9600, 1660.8), (10200, 1653.0),
    ]
    _write_path(logs_dir / "s1_ticks_ETHEREUM_i_20261129.jsonl", t_sun, eth_sun_pts, spread=1.65, noise=0.25)

    server, reader, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    try:
        # Default model is `v5_m5_pullback` (proven best combined on 2.41M real ticks)
        btc_default = reader.build_pnl_curve("BITCOIN_i", mode="replay", risk_mult=2.0)
        assert btc_default["wave_model"] == "v5_m5_pullback"
        btc_pure = reader.build_pnl_curve("BITCOIN_i", mode="replay", risk_mult=2.0, wave_model="v5_pure")
        assert btc_pure["wave_model"] == "v5_pure"

        # Preserved `v5_crypto_wave` model stays 100% switchable on demand
        btc_res = reader.build_pnl_curve("BITCOIN_i", mode="replay", risk_mult=2.0, wave_model="v5_crypto_wave")
        assert btc_res["wave_model"] == "v5_crypto_wave"
        assert btc_res["summary"]["trades"] >= 1
        assert btc_res["summary"]["total_pnl_usd"] > 8.0
        # Confirm Sunday BTC got its true 2x risk-parity lot (0.04, not Friday's poisoned 0.02)
        assert any(t["volume"] >= 0.04 for t in btc_res["trades_list"])
        assert btc_res["points"][-1]["cum_pnl_usd"] == btc_res["summary"]["total_pnl_usd"]

        eth_res = reader.build_pnl_curve("ETHEREUM_i", mode="replay", risk_mult=2.0, wave_model="v5_crypto_wave")
        assert eth_res["wave_model"] == "v5_crypto_wave"
        assert eth_res["summary"]["trades"] >= 1
        assert eth_res["summary"]["total_pnl_usd"] > 15.0
        assert eth_res["summary"]["losses"] == 0
        assert eth_res["points"][-1]["cum_pnl_usd"] == eth_res["summary"]["total_pnl_usd"]
    finally:
        server.server_close()


def test_studio_candles_merge_mt5_history_and_gold_live_radar(tmp_path: Path) -> None:
    """Opening Studio after hours offline must immediately show MT5 historical candles merged with live ticks,
    and Gold's live V5 Radar must reflect real 60s/5m movement rather than hardcoded 0.0/6.0.
    """
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)

    # Local ticks only exist for the latest 2 minutes (e.g. recorder just started at 09:20)
    t_now = time.time()
    m_now = (int(t_now) // 60) * 60
    with (logs_dir / "s1_ticks_XAUUSD_i_20261130.jsonl").open("w", encoding="utf-8") as fh:
        for i in range(90):
            ts = float(m_now - 89 + i)
            mid = 3660.0 + (3.6 * i / 89.0)
            fh.write(json.dumps({"ts": ts, "bid": round(mid - 0.18, 2), "ask": round(mid + 0.18, 2)}) + "\n")

    server, reader, sup = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=False)
    try:
        # Exercise the REAL _fetch_mt5_candles() path (Config.from_env + NativeBridge + MT5.candles)
        # using a fake NativeBridge returning 60 prior M1 bars (08:20..09:19) before local recorder started.
        import trade_mcp.bridge.native as native_mod

        fake_rates = [
            {
                "time": m_now - 60 * (60 - k),
                "open": 3650.0 + k * 0.1,
                "high": 3651.0 + k * 0.1,
                "low": 3649.5 + k * 0.1,
                "close": 3650.5 + k * 0.1,
                "tick_volume": 40.0,
            }
            for k in range(60)
        ]

        class _FakeNativeBridge:
            def __init__(self, **kwargs: object) -> None:
                self.kwargs = kwargs

            def request(self, cmd: str, **params: object) -> dict[str, object]:
                assert cmd == "rates"
                return {"rates": fake_rates}

            def close(self) -> None:
                return None

        orig_nb = native_mod.NativeBridge
        native_mod.NativeBridge = _FakeNativeBridge  # type: ignore[misc]
        try:
            res = reader.build_candles("XAUUSD_i", tf="M1", limit=200)
        finally:
            native_mod.NativeBridge = orig_nb  # type: ignore[misc]

        assert reader._mt5_last_error == ""
        assert res["source"] == "MT5 + LIVE TICKS"
        assert res["count"] >= 61
        assert res["candles"][0]["t"] == m_now - 3600
        assert res["candles"][-1]["t"] == m_now

        # Live Gold V5 Radar computes real 60s move (~$2.4 / $6.0 -> ~40%+)
        st = reader.build_state(sup)
        gold_row = st["symbols_board"][0]
        assert gold_row["symbol"] == "XAUUSD_i"
        assert gold_row["radar"]["status"] == "SCANNING"
        assert abs(gold_row["radar"]["move_60s"]) >= 2.0
        assert gold_row["radar"]["pct_to_trigger"] >= 35
    finally:
        server.server_close()


def test_crypto_wave_v5_catches_monday_open_drop_under_wide_spread(tmp_path: Path) -> None:
    """Monday 09:20 spread spikes ($69.84 BTC / $2.66 ETH) must stay anchored to active medians ($48 / $1.75)
    so 09:30 sharp London-open crypto drops trigger profitably even with live $59.5 / $2.20 spreads.
    """
    import math
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from daytrade_multi_symbol_live import _load_reference_spreads, _select_live_ref_spread

    refs = _load_reference_spreads()
    assert _select_live_ref_spread("BITCOIN_i", refs, 69.84) == 48.0
    assert _select_live_ref_spread("ETHEREUM_i", refs, 2.66) == 1.75
    assert _select_live_ref_spread("BITCOIN_i", refs, 42.25) == 42.25
    assert _select_live_ref_spread("ETHEREUM_i", refs, 1.35) == 1.35

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)
    t_mon = 1796023200.0

    def _write_path(path: Path, pts: list[tuple[int, float]], spread: float, noise: float) -> None:
        with path.open("w", encoding="utf-8") as fh:
            for idx in range(len(pts) - 1):
                ta, pa = pts[idx]
                tb, pb = pts[idx + 1]
                n = max(1, tb - ta)
                for k in range(n):
                    mid = pa + (pb - pa) * (k / n) + noise * math.sin((ta + k) * 0.25)
                    fh.write(json.dumps({
                        "ts": t_mon + ta + k,
                        "bid": round(mid - spread / 2.0, 2),
                        "ask": round(mid + spread / 2.0, 2),
                    }) + "\n")

    btc_mon = [(0, 59800.0), (1200, 59810.0), (1500, 59795.0), (1800, 59445.0), (2100, 59120.0), (2400, 59050.0), (2800, 59300.0)]
    eth_mon = [(0, 1669.0), (1200, 1668.0), (1500, 1668.0), (1800, 1656.0), (2100, 1644.0), (2400, 1640.0), (2800, 1650.0)]
    _write_path(logs_dir / "s1_ticks_BITCOIN_i_20261130.jsonl", btc_mon, spread=59.54, noise=8.0)
    _write_path(logs_dir / "s1_ticks_ETHEREUM_i_20261130.jsonl", eth_mon, spread=2.20, noise=0.20)

    server, reader, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    try:
        btc_res = reader.build_pnl_curve("BITCOIN_i", mode="replay", risk_mult=2.0, wave_model="v5_crypto_wave")
        assert btc_res["summary"]["trades"] >= 1
        assert btc_res["summary"]["total_pnl_usd"] > 5.0

        eth_res = reader.build_pnl_curve("ETHEREUM_i", mode="replay", risk_mult=2.0, wave_model="v5_crypto_wave")
        assert eth_res["summary"]["trades"] >= 1
        assert eth_res["summary"]["total_pnl_usd"] > 5.0

        st = reader.build_state()
        assert st["multi"]["wave_model"] == "v5_m5_pullback"
        assert st["gold"]["wave_model"] == "v5_m5_pullback"
        assert [m["id"] for m in st["available_models"]] == [
            "v5_m5_pullback",
            "v5_m5_supertrend",
            "m5_pullback_only",
            "m5_supertrend_only",
            "v5_pure",
            "v5_crypto_wave",
            "v5_med_wave_all",
        ]
        assert [m["id"] for m in st["available_gold_models"]] == [
            "v5_m5_pullback",
            "v5_m5_supertrend",
            "m5_pullback_only",
            "m5_supertrend_only",
            "v5_pure",
        ]
    finally:
        server.server_close()


def test_corrupted_snapshot_after_power_loss_never_crashes_state(tmp_path: Path) -> None:
    """Power-loss corrupted/non-UTF-8 snapshot JSON must never crash /api/state."""
    reports = tmp_path / "reports" / "paper_live"
    reports.mkdir(parents=True)
    (tmp_path / "logs").mkdir(parents=True)
    # Non-UTF-8 binary garbage in Gold snapshot + truncated JSON in Multi snapshot
    (reports / "gold_demo_v5_live.json").write_bytes(b"\xff\xfe\x00\x80CORRUPT_POWER_CUT")
    (reports / "multi_symbol_aw_v5_live.json").write_text('{"schema": "v5", "symbols": {', encoding="utf-8")

    server, _reader, _sup = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as resp:
            assert resp.status == 200
            st = json.loads(resp.read().decode("utf-8"))
        assert len(st["symbols_board"]) == 23  # 22 paper rows + champion BRN_i
        assert st["gold"]["source"] == "none"
        assert st["multi"]["active"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_intraday_trades_survive_power_outage_restart(tmp_path: Path) -> None:
    """Today's persisted JSONL closed trades restore onto the 13-symbol board after a restart without double-counting."""
    from datetime import datetime, timezone

    from trade_mcp.studio_app import StudioDataReader

    reports = tmp_path / "reports" / "paper_live"
    logs = tmp_path / "logs"
    reports.mkdir(parents=True)
    logs.mkdir(parents=True)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    persisted = [
        {"symbol": "NAS100_i", "side": "SELL", "net_pnl_usd": 0.23, "exit_price": 24910.0, "closed_utc": f"{today}T09:31:00+00:00"},
        {"symbol": "NAS100_i", "side": "SELL", "net_pnl_usd": 1.69, "exit_price": 24860.0, "closed_utc": f"{today}T10:07:00+00:00"},
        {"symbol": "US30_i", "side": "SELL", "net_pnl_usd": 1.43, "exit_price": 44120.0, "closed_utc": f"{today}T10:09:00+00:00"},
        {"symbol": "GER40_i", "side": "SELL", "net_pnl_usd": 2.84, "exit_price": 19220.0, "closed_utc": f"{today}T10:10:00+00:00"},
    ]
    (logs / "multi_symbol_aw_v5_trades.jsonl").write_text(
        "\n".join(json.dumps({**r, "recorded_utc": r["closed_utc"]}) for r in persisted) + "\n",
        encoding="utf-8",
    )
    # Simulate restarted multi_paper process with 0 in-memory trades
    (reports / "multi_symbol_aw_v5_live.json").write_text(
        json.dumps(
            {
                "schema": "multi_symbol_aw_v5_live",
            "mode": "live", "worker_session_id": "fixture",
                "engine_version": "v5",
                "preset": "all",
                "updated_utc": f"{today}T10:45:00+00:00",
                "symbols": {
                    "NAS100_i": {"role": "PROVEN", "account": {"trades_count": 0, "net_profit_usd": 0.0, "floating_pnl_usd": 0.0}},
                    "US30_i": {"role": "WATCH", "account": {"trades_count": 0, "net_profit_usd": 0.0, "floating_pnl_usd": 0.0}},
                    "GER40_i": {"role": "WATCH", "account": {"trades_count": 0, "net_profit_usd": 0.0, "floating_pnl_usd": 0.0}},
                },
            }
        ),
        encoding="utf-8",
    )

    reader = StudioDataReader(tmp_path, enable_mt5_history=False)
    st = reader.build_state()
    by_sym = {r["symbol"]: r for r in st["symbols_board"]}
    assert by_sym["NAS100_i"]["trades"] == 2
    assert by_sym["NAS100_i"]["pnl_usd"] == 1.92
    assert by_sym["US30_i"]["trades"] == 1
    assert by_sym["US30_i"]["pnl_usd"] == 1.43
    assert by_sym["GER40_i"]["trades"] == 1
    assert by_sym["GER40_i"]["pnl_usd"] == 2.84
    assert st["multi"]["trades"] == 4
    assert st["multi"]["proven_pnl_usd"] == 1.92
    assert st["multi"]["all_pnl_usd"] == 6.19

    # Zero double-counting when live snapshot already includes the 2 NAS100_i trades
    (reports / "multi_symbol_aw_v5_live.json").write_text(
        json.dumps(
            {
                "schema": "multi_symbol_aw_v5_live",
            "mode": "live", "worker_session_id": "fixture",
                "engine_version": "v5",
                "preset": "all",
                "updated_utc": f"{today}T10:46:00+00:00",
                "symbols": {
                    "NAS100_i": {"role": "PROVEN", "account": {"trades_count": 2, "net_profit_usd": 1.92, "floating_pnl_usd": 0.0}},
                },
            }
        ),
        encoding="utf-8",
    )
    st2 = reader.build_state()
    by_sym2 = {r["symbol"]: r for r in st2["symbols_board"]}
    assert by_sym2["NAS100_i"]["trades"] == 2
    assert by_sym2["NAS100_i"]["pnl_usd"] == 1.92


def test_write_atomic_json_falls_back_on_errno22(tmp_path: Path, monkeypatch: Any) -> None:
    """On NTFS/exFAT mounts where os.replace raises [Errno 22] Invalid argument, _write_atomic_json falls back cleanly."""
    import os
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import daytrade_all_weather_live as aw_live
    import daytrade_gold_demo_live as gold_live
    import record_multi_ticks_live as rec_live

    from trade_mcp import aw_demo_executor

    def _fail_replace(src: Any, dst: Any) -> None:
        raise OSError(22, "Invalid argument", str(src), None, str(dst))

    monkeypatch.setattr(os, "replace", _fail_replace)

    p1 = tmp_path / "gold_demo_v5_live.json"
    p2 = tmp_path / "multi_symbol_aw_v5_live.json"
    p3 = tmp_path / "multi_symbol_rec_live.json"
    p4 = tmp_path / "demo_exec_state.json"
    gold_live._write_atomic_json(p1, {"engine_version": "v5", "ok": True})
    aw_live._write_atomic_json(p2, {"engine_version": "v5", "count": 12})
    rec_live._write_atomic_json(p3, {"engine_version": "v5", "count": 21})
    aw_demo_executor._write_atomic_json(p4, {"ok": True})

    assert json.loads(p1.read_text(encoding="utf-8")) == {"engine_version": "v5", "ok": True}
    assert json.loads(p2.read_text(encoding="utf-8")) == {"engine_version": "v5", "count": 12}
    assert json.loads(p3.read_text(encoding="utf-8")) == {"engine_version": "v5", "count": 21}
    assert json.loads(p4.read_text(encoding="utf-8")) == {"ok": True}
    # No leftover .tmp files
    assert list(tmp_path.glob("*.tmp")) == []


def test_fallback_state_dir_when_reports_dir_corrupted(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr("trade_mcp.studio_app._live_session", lambda root, name: "fixture")
    """When reports/paper_live/ rejects ALL writes ([Errno 22] dirty NTFS directory), writers fall back to logs/studio_state and Studio hydrates live state."""
    from trade_mcp import studio_app

    reports = tmp_path / "reports" / "paper_live"
    reports.mkdir(parents=True)
    (tmp_path / "logs").mkdir(parents=True)

    orig_write = studio_app._write_json_single_target

    def _reject_reports_dir(path: Path, text: str) -> None:
        if reports in path.parents or path.parent == reports:
            raise OSError(22, "Invalid argument", str(path))
        orig_write(path, text)

    monkeypatch.setattr(studio_app, "_write_json_single_target", _reject_reports_dir)

    gold_written = studio_app.write_resilient_json(
        reports / "gold_demo_v5_live.json",
        {
            "engine_version": "v5",
            "mode": "demo_live",
            "worker_session_id": "fixture",
            "dry_run": False,
            "demo_account": {"login": 53291684, "server": "Alpari-MT5-Demo", "balance_usd": 1616.26, "equity_usd": 1616.26, "session_pnl_usd": 0.0},
            "strategy_shadow": {"trades_count": 0},
            "live_state": {"bid": 3652.4, "ask": 3652.8},
        },
        root=tmp_path,
    )
    multi_written = studio_app.write_resilient_json(
        reports / "multi_symbol_aw_v5_live.json",
        {
            "schema": "multi_symbol_aw_v5_live",
            "mode": "live", "worker_session_id": "fixture",
            "engine_version": "v5",
            "preset": "all",
            "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "symbols": {
                "NAS100_i": {
                    "role": "PROVEN", "ticks_processed": 125,
                    "quote": {"bid": 27047.9, "spread": 3.8},
                    "account": {"trades_count": 0, "net_profit_usd": 0.0, "floating_pnl_usd": 0.0},
                    "radar": {"status": "SCANNING", "pct_to_trigger": 45, "move_60s": 25.0, "need_60s": 55.0},
                }
            },
        },
        root=tmp_path,
    )

    assert gold_written == tmp_path / "logs" / "studio_state" / "gold_demo_v5_live.json"
    assert multi_written == tmp_path / "logs" / "studio_state" / "multi_symbol_aw_v5_live.json"

    reader = studio_app.StudioDataReader(tmp_path, enable_mt5_history=False)
    st = reader.build_state()
    assert st["gold"]["mode"] == "MT5 DEMO LIVE"
    assert st["gold"]["balance_usd"] == 1616.26
    assert st["multi"]["active"] is True
    nas = next(r for r in st["symbols_board"] if r["symbol"] == "NAS100_i")
    assert nas["radar"]["status"] == "SCANNING"
    assert nas["radar"]["pct_to_trigger"] == 45


def test_scan_all_alpari_v5_mock_and_classifier(tmp_path: Path) -> None:
    """Full-broker V5 scanner classifies Alpari symbols accurately and ranks NEW profitable gems above spread-heavy junk."""
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import scan_all_alpari_v5 as scanner

    assert scanner.classify_symbol("UK100_i") == "INDEX"
    assert scanner.classify_symbol("NAS100Z6_i") == "INDEX_FUT"
    assert scanner.classify_symbol("BRN_i") == "ENERGY"
    assert scanner.classify_symbol("XAGEUR_i") == "METAL"
    assert scanner.classify_symbol("SOLANA_i") == "CRYPTO"
    assert scanner.classify_symbol("EURUSD_i") == "FX_MAJOR"
    assert scanner.classify_symbol("EURJPY_i") == "FX_CROSS"
    assert scanner.classify_symbol("EURTRY_i") == "FX_EXOTIC"

    out_json = tmp_path / "alpari_all_v5_scan.json"
    rc = scanner.main(["--mock", "--out", str(out_json)])
    assert rc == 0
    rep = json.loads(out_json.read_text(encoding="utf-8"))
    assert rep["orders_submitted"] == 0
    assert rep["backtested_count"] == 6
    assert rep["new_gems_count"] >= 3
    by_sym = {r["symbol"]: r for r in rep["ranked_results"]}
    assert by_sym["BRN_i"]["verdict"] == "TOP_GEM_NEW"
    assert by_sym["UK100_i"]["verdict"] == "TOP_GEM_NEW"
    assert by_sym["EURTRY_i"]["verdict"] == "SKIP"
    assert by_sym["BRN_i"]["backtest"]["net_pnl_usd"] > 0.0
    assert by_sym["NAS100_i"]["backtest"]["net_pnl_usd"] > 0.0

    # Also exercise run_live_scan() wiring with real ReadOnlyNativeFeed signature + client.connect()/close()
    import daytrade_m1_paper_window as dmpw

    calls: list[str] = []

    class _FakeClient:
        def connect(self) -> None:
            calls.append("connect")

        def close(self) -> None:
            calls.append("close")

        def call_tool(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
            del name, params
            return {}

    class _FakeFeed:
        def __init__(self, url: str, token: str, symbol: str, timeout: float = 15.0) -> None:
            assert isinstance(url, str) and isinstance(token, str) and symbol == "XAUUSD_i" and timeout > 0
            self.client = _FakeClient()

        def _call(self, tool: str, params: dict[str, Any]) -> dict[str, Any]:
            del params
            if tool == "get_time_information":
                return {"trade_server_time": "2026-11-30T10:00:00"}
            if tool == "get_marketwatch_symbols":
                return {
                    "symbols": [
                        {
                            "name": "UK100_i",
                            "bid": 8350.0,
                            "ask": 8351.2,
                            "digits": 1,
                            "point": 0.1,
                            "trade_contract_size": 1.0,
                            "currency_profit": "GBP",
                            "description": "FTSE 100 Index",
                        }
                    ]
                }
            if tool == "get_chart_history":
                from datetime import datetime, timedelta

                dt0 = datetime(2026, 11, 30, 8, 0, 0)
                return {
                    "bars": [
                        {
                            "time": (dt0 + timedelta(minutes=i)).isoformat(timespec="seconds"),
                            "open": 8350.0,
                            "high": 8354.0,
                            "low": 8348.0,
                            "close": 8351.0,
                            "tick_volume": 40,
                        }
                        for i in range(90)
                    ]
                }
            return {}

    orig_feed = scanner.ReadOnlyNativeFeed
    scanner.ReadOnlyNativeFeed = _FakeFeed  # type: ignore[assignment]
    try:
        live_rep = scanner.run_live_scan(
            days=1,
            top_backtest=15,
            min_atr_spread=0.1,
            risk_mult=1.0,
            subscribe_hidden=False,
            max_subscribe=0,
        )
    finally:
        scanner.ReadOnlyNativeFeed = orig_feed
        del dmpw
    assert calls == ["connect", "close"]
    assert live_rep["orders_submitted"] == 0
    assert live_rep["live_symbols_count"] == 1
    assert live_rep["backtested_count"] == 1


def test_expanded_22_symbol_studio_preserves_original_13_and_handles_spaces(tmp_path: Path) -> None:
    """Adding 9 Alpari gems keeps all original 13 intact, handles spaces in ETF/stock names, and converts AUDJPY via USDJPY."""
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import daytrade_multi_symbol_live as msl

    from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS
    from trade_mcp.studio_app import ALL_STUDIO_SYMBOLS, StudioDataReader

    orig_13 = {
        "XAUUSD_i", "NAS100_i", "XAGUSD_i", "US500_i", "GER40_i", "US30_i",
        "WTI_i", "BITCOIN_i", "ETHEREUM_i", "USDJPY_i", "GBPUSD_i", "GBPJPY_i", "EURJPY_i",
    }
    new_9 = {
        "AUDJPY_i", "BRENTF7_i", "CRUDEF7_i", "DJCJPC_i",
        "SOXX ETF CFD_i", "TQQQUS ETF CFD_i", "UPRO ETF CFD_i",
        "MICRON TECH CFD_i", "PALANTIR TECH CFD_i",
    }
    studio_syms = {s for s, _, _ in ALL_STUDIO_SYMBOLS}
    assert orig_13.issubset(studio_syms)
    assert new_9.issubset(studio_syms)
    assert len(studio_syms) == 22

    active, watch = msl.PRESET_DEFINITIONS["all"]
    preset_all = set(active) | set(watch)
    assert (orig_13 - {"XAUUSD_i"}).issubset(preset_all)
    assert new_9.issubset(preset_all)
    assert len(preset_all) == 21

    # Exact USD/unit conversion for AUDJPY_i using live USDJPY_i rate (NOT AUDJPY mid!)
    overridden = msl._override_specs_from_live_rows(
        DEFAULT_ALPARI_SPECS,
        [
            {"name": "USDJPY_i", "bid": 160.0, "currency_base": "USD", "currency_profit": "JPY", "trade_contract_size": 100000.0, "digits": 3},
            {"name": "AUDJPY_i", "bid": 104.0, "currency_base": "AUD", "currency_profit": "JPY", "trade_contract_size": 100000.0, "digits": 3},
            {"name": "SOXX ETF CFD_i", "bid": 225.0, "currency_base": "USD", "currency_profit": "USD", "trade_contract_size": 10.0, "trade_tick_size": 0.01, "trade_tick_value": 0.10, "digits": 2},
        ],
    )
    assert abs(overridden["AUDJPY_i"].usd_per_price_unit(104.0) - (100000.0 / 160.0)) < 0.01
    assert abs(overridden["SOXX ETF CFD_i"].usd_per_price_unit(225.0) - 10.0) < 0.01

    # Tick log path sanitization + Studio candles/ticks lookup for space-containing ETF symbol
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    t0 = 1796030000.0
    tick_file = logs / "s1_ticks_SOXX_ETF_CFD_i_20261130.jsonl"
    tick_file.write_text(
        "\n".join(
            json.dumps({"ts": t0 + i * 5.0, "bid": round(225.0 + 0.02 * i, 2), "ask": round(225.15 + 0.02 * i, 2)})
            for i in range(40)
        )
        + "\n",
        encoding="utf-8",
    )
    reader = StudioDataReader(tmp_path, enable_mt5_history=False)
    st = reader.build_state()
    soxx_row = next(r for r in st["symbols_board"] if r["symbol"] == "SOXX ETF CFD_i")
    assert soxx_row["log_file"] == "s1_ticks_SOXX_ETF_CFD_i_20261130.jsonl"
    assert soxx_row["price"] > 225.0
    candles = reader.build_candles("SOXX ETF CFD_i", tf="M1", limit=100)
    assert candles["count"] >= 3


def test_missed_trends_audit_and_fast_crypto_wave(tmp_path: Path) -> None:
    """Missed-trend audit script must be read-only (ORDERS=0), detect steady trends skipped by V5, and prove A/B delta."""
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import audit_today_missed_trends as amt

    rep = amt.run_audit(logs_dir=tmp_path, target_day="", risk_mult=1.0, mock=True, workers=1, verbose=False)
    assert rep["orders_submitted"] == 0
    assert rep["symbols_count"] == 2
    assert len(rep["trends_today"]) >= 2
    assert any("VSNAP6" in t["skip_reason"] for t in rep["trends_today"])
    # Steady 15-30m trends are skipped by current base V5, caught profitably by V5_WAVE_STD
    assert rep["variants"]["BASE_V5_CURRENT"]["non_gold_all_days"]["trades"] == 0
    assert rep["variants"]["V5_WAVE_STD"]["non_gold_all_days"]["trades"] == 2
    assert rep["variants"]["V5_WAVE_STD"]["non_gold_all_days"]["net_pnl_usd"] > 0.0
    assert rep["variants"]["V5_WAVE_STD"]["med_wave_only_all_days"]["trades"] == 2

    # Crypto SCAN 100% gate diagnostic must identify blocked ticks when 5m move >= 2.00 norm
    t0 = 1796032800.0
    day = amt._day_str(t0)
    eth_seg = []
    # 15 min flat then sharp 5m spike (no prior 10m lead-in) -> hits SCAN 100% and gets diagnosed
    for s in range(1200):
        mid = 2400.0 + (0.0 if s < 900 else 10.0 * ((s - 900) / 300.0))
        eth_seg.append((t0 + s, mid - 0.80, mid + 0.80))
    diag = amt.diagnose_crypto_scan100_blocks("ETHEREUM_i", [eth_seg], target_day=day)
    assert diag["scan100_ticks"] > 0
    assert diag["peak_m5_norm"] >= 2.0

    # Also verify REAL disk JSONL loading path (mock=False) + ProcessPoolExecutor + space-named ETF filename mapping
    logs_dir = tmp_path / "real_logs"
    logs_dir.mkdir(parents=True)
    mock_segs, _ = amt._make_mock_segments()
    (logs_dir / "s1_ticks_NAS100_i_20261130.jsonl").write_text(
        "\n".join(json.dumps({"ts": t, "bid": b, "ask": a}) for t, b, a in mock_segs["NAS100_i"][0][:120]) + "\n",
        encoding="utf-8",
    )
    (logs_dir / "s1_ticks_SOXX_ETF_CFD_i_20261130.jsonl").write_text(
        "\n".join(
            json.dumps({"ts": t0 + s, "bid": round(225.0 + 0.005 * s, 2), "ask": round(225.15 + 0.005 * s, 2)})
            for s in range(120)
        )
        + "\n",
        encoding="utf-8",
    )
    disk_rep = amt.run_audit(logs_dir=logs_dir, target_day="", risk_mult=1.0, mock=False, workers=2, verbose=False)
    assert disk_rep["orders_submitted"] == 0
    assert disk_rep["symbols_count"] == 2
    assert "SOXX ETF CFD_i" in disk_rep["variants"]["BASE_V5_CURRENT"]["per_symbol"]
    assert "NAS100_i" in disk_rep["variants"]["BASE_V5_CURRENT"]["per_symbol"]

    # Also verify fast standalone R:R Lab (ORDERS=0, 8 variants, loser_timeout & mode toggles)
    import audit_wave_rr_lab as rrl

    rr_rep = rrl.run_rr_lab(logs_dir=logs_dir, risk_mult=1.0, workers=1, mock=True, verbose=False)
    assert rr_rep["orders_submitted"] == 0
    assert len(rr_rep["variants"]) == 8
    assert "7_PB_ONLY_220SL_RUN" in rr_rep["variants"]
    rr_disk = rrl.run_rr_lab(logs_dir=logs_dir, risk_mult=1.0, workers=2, mock=False, verbose=False)
    assert rr_disk["orders_submitted"] == 0
    assert rr_disk["symbols_count"] == 2


def test_m5_candle_trend_engine_and_all_7_switchable_models(tmp_path: Path) -> None:
    """Verify M5CandleTrendEngine M1->M5 seeding, Gold Demo model selection, and all 7 switchable models."""
    import math

    from trade_mcp.all_weather_paper import AllWeatherPaperSuite
    from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine, build_m5_pullback_config
    from trade_mcp.multi_symbol_aw_v4 import NormalizedAllWeatherV5

    # 1) M1->M5 seeding warms engine immediately from tick #1 (40 closed M5 bars from 200 M1 bars)
    eng = M5CandleTrendEngine(cfg=build_m5_pullback_config(symbol="NAS100_i", usd_per_price_unit=1.0, digits=1))
    t0 = 1796022000.0
    m1_bars = []
    for i in range(200):
        px = 26900.0 + 0.4 * i + 6.0 * math.sin(i * 0.25)
        m1_bars.append([t0 + i * 60.0, px - 2.0, px + 5.0, px - 5.0, px + 1.5, 1.0])
    seeded = eng.seed_m1_bars(m1_bars, server_now_ts=t0 + 200 * 60.0 + 10.0)
    assert seeded >= 35
    info = eng.radar_info()
    assert info["m5_ready"] is True
    assert info["m5_atr"] > 0.0

    # 2) Gold AllWeatherPaperSuite supports v5_m5_pullback, m5_pullback_only, m5_supertrend_only, v5_pure
    g_hyb = AllWeatherPaperSuite(engine_version="v5", risk_multiplier=2.0, wave_model="v5_m5_pullback")
    assert "M5_EMA_PULLBACK_PRO" in g_hyb.engines
    assert "VSNAP6_24H" in g_hyb.engines
    g_only = AllWeatherPaperSuite(engine_version="v5", risk_multiplier=1.0, wave_model="m5_pullback_only")
    assert list(g_only.engines.keys()) == ["M5_EMA_PULLBACK_PRO"]
    g_st = AllWeatherPaperSuite(engine_version="v5", risk_multiplier=1.0, wave_model="m5_supertrend_only")
    assert list(g_st.engines.keys()) == ["M5_SUPERTREND_FLIP"]
    g_pure = AllWeatherPaperSuite(engine_version="v5", risk_multiplier=1.0, wave_model="v5_pure")
    assert g_pure.m5_trend_engine is None

    # 3) NormalizedAllWeatherV5 M5 Pullback catches smooth NASDAQ uptrend on Replay (zero spike-chasing!)
    nas = NormalizedAllWeatherV5(
        symbol="NAS100_i",
        price_scale=3.90 / 0.40,
        usd_per_price_unit=1.0,
        lot_scale=1.0,
        digits=1,
        wave_model="m5_pullback_only",
        m5_risk_multiplier=1.0,
    )
    assert nas.m5_engine is not None
    assert nas._m5_only is True
    # Warmup + steady uptrend with clean dip back to EMA8/21 and bullish resume
    pts = [
        (0, 26940.0), (3600, 26955.0), (7200, 26945.0),
        (9000, 26980.0), (10800, 27025.0), (12600, 27075.0), (14400, 27060.0),
    ]
    ctx = {"bias": 1, "label": "BULL_TREND", "support": 26940.0, "resistance": 27080.0, "atr_m1": 8.0}
    last_t = t0
    last_b = 26940.0
    last_a = 26943.9
    for idx in range(len(pts) - 1):
        ta, pa = pts[idx]
        tb, pb = pts[idx + 1]
        steps = tb - ta
        for s in range(steps):
            t_s = ta + s
            mid = pa + (pb - pa) * (s / steps) + (3.90 * 1.6) * math.sin(t_s * 0.021)
            last_t = t0 + t_s
            last_b = round(mid - 1.95, 1)
            last_a = round(mid + 1.95, 1)
            nas.on_tick(last_t, last_b, last_a, ctx)
    nas.close_open(last_t, last_b, last_a, reason="eof_test")
    assert len(nas.waves_closed) >= 1
    assert nas.realized_pnl_usd > 10.0

    # 4) Studio control passes --model to start_gold and start_multi cleanly
    server, _reader, sup = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=False)
    started_cmds: list[tuple[str, list[str]]] = []

    def _fake_start(name: str, cmd: list[str], *, cmd_label: str = "") -> dict[str, object]:
        started_cmds.append((name, list(cmd)))
        return {"ok": True, "worker": name, "cmd_label": cmd_label}

    sup.start_worker = _fake_start  # type: ignore[method-assign]
    try:
        r_g = sup.handle_action({"action": "start_gold", "risk_mult": 2.0, "model": "m5_pullback_only"})
        assert r_g["ok"] is True
        r_m = sup.handle_action({"action": "start_multi", "preset": "all", "model": "v5_m5_supertrend"})
        assert r_m["ok"] is True
        assert started_cmds[0][0] == "gold_demo"
        assert "--model" in started_cmds[0][1] and "m5_pullback_only" in started_cmds[0][1]
        assert started_cmds[1][0] == "multi_paper"
        assert "--model" in started_cmds[1][1] and "v5_m5_supertrend" in started_cmds[1][1]
    finally:
        server.server_close()



def test_candles_endpoint_exposes_trade_pairs(tmp_path: Path) -> None:
    rep_dir = tmp_path / "reports" / "paper_live"
    logs_dir = tmp_path / "logs"
    rep_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)
    now = time.time()
    # NAS100_i is a paper symbol: the champion symbols (XAU/BRN/BTC/ETH) now
    # read their Entry->Exit from the engines' own trader.log instead.
    with (logs_dir / "multi_symbol_aw_v5_trades.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5)),
            "symbol": "NAS100_i",
            "venue": "PAPER",
            "wave_id": 7,
            "engine": "M5_EMA_PULLBACK_PRO",
            "side": "sell",
            "regime": "EMA_PB",
            "opened_utc": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 50)),
            "opened_at": now - 50,
            "closed_utc": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5)),
            "closed_at": now - 5,
            "avg_entry": 4152.0,
            "exit_price": 4155.5,
            "net_pnl_usd": -10.5,
            "hold_seconds": 45,
            "total_volume": 0.02,
        }) + "\n")
    with (logs_dir / "s1_ticks_NAS100_i_20261130.jsonl").open("w", encoding="utf-8") as fh:
        for i in range(90):
            px = 4148.0 + i * 0.08
            fh.write(json.dumps({"ts": now - 90 + i, "bid": round(px, 2), "ask": round(px + 0.36, 2)}) + "\n")

    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        st_c, raw_c = _http_get(f"http://127.0.0.1:{port}/api/candles?symbol=NAS100_i&tf=M1&limit=120")
        assert st_c == 200
        candle = json.loads(raw_c)
        assert len(candle.get("pairs") or []) == 1
        pair = candle["pairs"][0]
        assert pair["side"] == "SELL"
        assert pair["pnl_usd"] == -10.5
        assert pair["open_price"] == 4152.0
        assert pair["close_price"] == 4155.5
        assert pair["engine"] == "M5_EMA_PULLBACK_PRO"
        assert pair["hold_sec"] == 45
        assert pair["close_ts"] > pair["open_ts"]
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_trade_report_endpoint_prints_entry_to_exit_ticks(tmp_path: Path) -> None:
    rep_dir = tmp_path / "reports" / "paper_live"
    logs_dir = tmp_path / "logs"
    rep_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)
    now = time.time()
    opened = now - 120.0
    closed = now - 15.0
    # NAS100_i is a paper symbol; champion symbols read trader.log instead.
    with (logs_dir / "multi_symbol_aw_v5_trades.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(closed + 1)),
            "symbol": "NAS100_i",
            "venue": "PAPER",
            "wave_id": 9,
            "engine": "M5_EMA_PULLBACK_PRO",
            "side": "sell",
            "regime": "EMA_PB",
            "opened_utc": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(opened)),
            "opened_at": opened,
            "closed_utc": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(closed)),
            "closed_at": closed,
            "avg_entry": 3600.0,
            "exit_price": 3609.0,
            "net_pnl_usd": -9.0,
            "hold_seconds": 105,
            "total_volume": 0.01,
            "exit_reason": "hard_sl",
        }) + "\n")
    with (logs_dir / "s1_ticks_NAS100_i_20261130.jsonl").open("w", encoding="utf-8") as fh:
        ts = opened - 70.0
        i = 0
        while ts < closed + 20.0:
            px = 3600.0 + (ts - opened) * 0.085 if ts >= opened else 3599.0 + ((i * 37) % 5) * 0.1
            px = round(px, 2)
            fh.write(json.dumps({"ts": round(ts, 2), "bid": px, "ask": round(px + 0.25, 2)}) + "\n")
            ts += 1.0
            i += 1

    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        st_c, raw_c = _http_get(
            f"http://127.0.0.1:{port}/api/trade-report?symbol=NAS100_i&open_ts={opened}&close_ts={closed}"
        )
        assert st_c == 200
        data = json.loads(raw_c)
        assert data.get("ok"), data
        report = data["report"]
        for needle in (
            "TRADE REPORT — NAS100_i",
            ">>> ENTRY SELL",
            ">>> EXIT",
            "MFE (best unrealized)",
            "MAE (worst unrealized)",
            "RAW JOURNAL ROW",
            "PER-SECOND QUOTES",
            "hard_sl",
            "wave_id=9",
        ):
            assert needle in report, f"missing {needle!r}"
        assert data["ticks_in_window"] > 100
        # unknown trade time -> ok False (not a 500)
        st_e, raw_e = _http_get(f"http://127.0.0.1:{port}/api/trade-report?symbol=NAS100_i&open_ts=1")
        assert st_e == 200
        assert json.loads(raw_e).get("ok") is False
        # missing open_ts -> 400
        try:
            _http_get(f"http://127.0.0.1:{port}/api/trade-report?symbol=NAS100_i")
            raise AssertionError("expected HTTP 400 for missing open_ts")
        except urllib.error.HTTPError as err:
            assert err.code == 400
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_m5_engine_momentum_death_exits_cut_losing_trade() -> None:
    """2026-12-01 gold regression: a leg ends / momentum reverses with a position
    still open. The engine must close the basket (trend_flip or counter_streak),
    not sit through its own hard stop."""

    from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine, build_m5_pullback_config

    def warm_downtrend_engine(**cfg_overrides) -> "M5CandleTrendEngine":
        cfg = build_m5_pullback_config(symbol="NAS100_i", usd_per_price_unit=1.0, digits=1)
        for k, v in cfg_overrides.items():
            setattr(cfg, k, v)
        eng = M5CandleTrendEngine(cfg=cfg, initial_capital_usd=1000.0)
        t0 = 1796101200.0  # arbitrary fixed epoch aligned to M5 buckets
        cur = t0
        px = 26900.0
        for i in range(30):
            px_end = px - 3.0
            for s in range(0, 300, 60):
                eng.on_tick(ts=cur + s, bid=px + (px_end - px) * (s / 300.0), ask=px + (px_end - px) * (s / 300.0) + 0.5)
            px = px_end
            cur += 300
        return eng, cur, px

    def open_sell_and_run_counter_bars(eng, cur, px):
        eng._atr = 4.0
        ev = eng._open_position(ts=cur, bid=px, ask=px + 0.5, side="sell", sl_dist=8.0, trigger="EMA_PB")
        assert ev is not None
        for j in range(6):  # 6 rising (counter-direction) M5 bars, +1.2 each
            bar_o = px
            bar_c = px + 1.2
            for s in range(0, 300, 60):
                eng.on_tick(ts=cur + (j + 1) * 300 + s, bid=bar_o + (bar_c - bar_o) * (s / 300.0),
                            ask=bar_o + (bar_c - bar_o) * (s / 300.0) + 0.5)
            px = bar_c
        return eng

    # 1) Defaults (st_flip_exit + counter_streak): the losing sell is cut early
    eng, cur, px = warm_downtrend_engine()
    open_sell_and_run_counter_bars(eng, cur, px)
    assert eng.basket is None, "momentum-death exit should have closed the position"
    assert eng.trades_closed, "expected a recorded close"
    rec = eng.trades_closed[-1]
    assert rec["exit_reason"] in ("trend_flip", "counter_streak")
    assert rec["exit_reason"] != "hard_sl"
    # 5-6 rising bars x +1.2 = ~+$6-7 adverse move; the early cut keeps us far from the -$8 stop
    assert rec["net_pnl_usd"] > -7.0

    # 2) Knobs disabled: position survives the same bars (old behaviour, for comparison)
    eng2, cur2, px2 = warm_downtrend_engine(st_flip_exit=False, counter_streak_exit_bars=0)
    open_sell_and_run_counter_bars(eng2, cur2, px2)
    assert eng2.basket is not None and not eng2.trades_closed


def test_whatif_endpoint_counterfactual_for_closed_trade(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    rep_dir = tmp_path / "reports" / "paper_live"
    logs_dir.mkdir(parents=True)
    rep_dir.mkdir(parents=True)
    now = time.time()
    # BUY entered at 4150, ticks rising steadily -> holding would have captured more
    with (logs_dir / "s1_ticks_XAUUSD_i_20261130.jsonl").open("w", encoding="utf-8") as fh:
        for i in range(90):
            px = 4148.0 + i * 0.1
            fh.write(json.dumps({"ts": now - 90 + i, "bid": round(px, 2), "ask": round(px + 0.3, 2)}) + "\n")

    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        q = (f"symbol=XAUUSD_i&side=BUY&entry_price=4150.0&entry_ts={now - 80}"
             f"&close_ts={now - 10}&volume=0.01&banked=2.0")
        st, raw = _http_get(f"http://127.0.0.1:{port}/api/whatif?{q}")
        assert st == 200
        d = json.loads(raw)
        assert d["ok"] is True
        assert d["n_ticks"] > 0
        # BUY favorable move must be positive and peak >= now
        assert d["moves_points"]["to_peak"] >= d["moves_points"]["to_now"] > 0.0
        # USD at 100 oz per lot: peak move * 0.01 lot * 100
        assert abs(d["pnl_usd"]["to_peak"] - d["moves_points"]["to_peak"] * 1.0) < 0.02
        assert abs(d["delta_peak_usd"] - (d["pnl_usd"]["to_peak"] - 2.0)) < 0.02
        # board exposes accel/slope for every symbol
        st_s, raw_s = _http_get(f"http://127.0.0.1:{port}/api/state")
        assert st_s == 200
        state = json.loads(raw_s)
        xau = next(r for r in state.get("symbols_board", []) if r.get("symbol") == "XAUUSD_i")
        assert "vel" in xau and "accel" in xau and "slope_pct_min" in xau
        # live mode (close_ts=0): same counterfactual but for an OPEN trade
        ql = (f"symbol=XAUUSD_i&side=BUY&entry_price=4150.0&entry_ts={now - 80}"
              f"&close_ts=0&volume=0.01&banked=0")
        st_l, raw_l = _http_get(f"http://127.0.0.1:{port}/api/whatif?{ql}")
        assert st_l == 200
        dl = json.loads(raw_l)
        assert dl["ok"] is True
        assert dl["mode"] == "live"
        assert dl["moves_points"]["to_peak"] >= dl["moves_points"]["to_now"] > 0.0
        assert dl["delta_peak_usd"] is not None and dl["delta_peak_usd"] >= 0.0
        assert dl["delta_peak_points"] >= 0.0
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_close_paper_request_is_queued_and_validated(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("trade_mcp.studio_app._live_session", lambda root, name: "fixture")
    logs_dir = tmp_path / "logs"
    rep_dir = tmp_path / "reports" / "paper_live"
    logs_dir.mkdir(parents=True)
    rep_dir.mkdir(parents=True)

    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=False)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        st, raw = _http_post(f"http://127.0.0.1:{port}/api/control", {"action": "close_paper", "symbol": "NAS100_i"})
        assert st == 200
        d = json.loads(raw)
        assert d["ok"] is True
        assert "NAS100_i" in d.get("note", "")
        lines = (logs_dir / "paper_close_requests.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        req = json.loads(lines[0])
        assert req["symbol"] == "NAS100_i"
        assert req["ts"] > 0
        code, outcome = _http_get(f"http://127.0.0.1:{port}/api/paper-close?id={req['id']}")
        assert code == 200 and json.loads(outcome)["status"] == "queued"
        with pytest.raises(urllib.error.HTTPError) as missing:
            _http_get(f"http://127.0.0.1:{port}/api/paper-close?id=unknown")
        assert missing.value.code == 404

        # gold is NOT a paper symbol — must be refused (gold uses the MT5 DEMO path)
        st_g, raw_g = _http_post(f"http://127.0.0.1:{port}/api/control", {"action": "close_paper", "symbol": "XAUUSD_i"})
        assert st_g == 400
        assert json.loads(raw_g)["ok"] is False

        st_bad, raw_bad = _http_post(f"http://127.0.0.1:{port}/api/control", {"action": "close_paper", "symbol": "NAS100_i; rm -rf /"})
        assert st_bad == 400

        # file must still hold exactly the one valid request
        lines = (logs_dir / "paper_close_requests.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_gold_candles_survive_corrupt_encoding_and_resume_append(tmp_path: Path) -> None:
    from trade_mcp.studio_app import StudioDataReader

    logs = tmp_path / "logs"
    logs.mkdir()
    path = logs / "s1_ticks_XAUUSD_i_20261202.jsonl"
    first = json.dumps({"ts": 1796212800, "bid": 3630, "ask": 3630.4}).encode() + b"\n"
    second = json.dumps({"ts": 1796212820, "bid": 3631, "ask": 3631.4}).encode() + b"\n"
    # Reproduces JSON's UTF-32-BE auto-detection crash on corrupt byte lines.
    corrupt = b'\x00\x00\x00{\xff\xff\xff\xff\n'
    try:
        json.loads(corrupt)
    except UnicodeDecodeError:
        pass
    else:
        raise AssertionError("fixture must reproduce the reported decoding error")
    path.write_bytes(first + corrupt + second)
    before = path.read_bytes()
    reader = StudioDataReader(tmp_path, enable_mt5_history=False)
    data = reader.build_candles("XAUUSD_i", tf="M1", limit=20)
    assert data["count"] == 1
    assert data["invalid_rows"] == 1
    assert abs(data["candles"][0]["o"] - 3630.2) < 1e-6
    assert abs(data["candles"][0]["c"] - 3631.2) < 1e-6
    assert path.read_bytes() == before  # no destructive archive rewrite
    assert reader.build_candles("XAUUSD_i", tf="M1")["invalid_rows"] == 1
    next_row = json.dumps({"ts": 1796212860, "bid": 3632, "ask": 3632.4}).encode()
    with path.open("ab") as fh:
        fh.write(next_row)  # forming line must wait for its newline
    assert reader.build_candles("XAUUSD_i", tf="M1")["count"] == 1
    with path.open("ab") as fh:
        fh.write(b"\n")
    assert reader.build_candles("XAUUSD_i", tf="M1")["count"] == 2

    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, raw = _http_get(f"http://127.0.0.1:{server.server_address[1]}/api/candles?symbol=XAUUSD_i&tf=M1&limit=20")
        assert status == 200
        payload = json.loads(raw)
        assert payload["symbol"] == "XAUUSD_i"
        assert payload["count"] == 2
        assert payload["invalid_rows"] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_paper_close_without_worker_is_rejected_not_queued(tmp_path: Path, monkeypatch) -> None:
    from trade_mcp.studio_app import close_paper_position, StudioDataReader
    monkeypatch.setattr("trade_mcp.studio_app._live_session", lambda root, name: None)
    result = close_paper_position(tmp_path, {"symbol": "AUDJPY_i"})
    assert not result["ok"]
    assert not (tmp_path / "logs" / "paper_close_requests.jsonl").exists()
    reports = tmp_path / "reports" / "paper_live"
    reports.mkdir(parents=True)
    snapshot = {"engine_version":"v5", "mode":"live", "worker_session_id":"fixture", "symbols":{"NAS100_i":{
        "open_positions":[{"side":"buy", "volume":0.15, "avg_entry":27302.1, "stop":27264.8}],
        "radar":{"status":"IN TRADE"}}}}
    (reports / "multi_symbol_aw_v5_live.json").write_text(json.dumps(snapshot))
    state = StudioDataReader(tmp_path, enable_mt5_history=False).build_state()
    assert not state["multi"]["active"]
    assert all(row["mode"] != "PAPER LIVE" for row in state["symbols_board"][1:])

    assert not [p for p in state["open_positions"] if p["venue"] == "PAPER"]
    assert len(state["saved_paper_positions"]) == 1
    assert state["saved_paper_positions"][0]["symbol"] == "NAS100_i"
    assert state["multi"]["open_count"] == 0
    assert not (tmp_path / "logs" / "multi_symbol_aw_v5_trades.jsonl").exists()
    monkeypatch.setattr("trade_mcp.studio_app._live_session", lambda root, name: "fixture")
    resumed = StudioDataReader(tmp_path, enable_mt5_history=False).build_state()
    assert len(resumed["open_positions"]) == 1
    assert resumed["saved_paper_positions"] == []


def test_studio_shutdown_button_endpoint_stops_server_and_frees_port(tmp_path: Path) -> None:
    """The UI must be able to shut down workers + HTTP listener without pkill/fuser."""
    import socket

    server, _reader, sup = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        status, html = _http_get(f"http://127.0.0.1:{port}/")
        assert status == 200
        assert 'id="btnShutdown"' in html
        assert "shutdownStudio()" in html
        assert "/api/shutdown" in html
        assert "studioPollers" in html

        stopped: list[str] = []
        sup.stop_all = lambda: stopped.append("all")  # type: ignore[method-assign]
        status, raw = _http_post(f"http://127.0.0.1:{port}/api/shutdown", {})
        assert status == 200
        payload = json.loads(raw)
        assert payload["ok"] is True
        assert payload["shutting_down"] is True
        thread.join(timeout=5)
        assert not thread.is_alive(), "serve_forever must exit after /api/shutdown"
        assert stopped == ["all"], "shutdown must stop supervised worker processes first"
        server.server_close()

        # The listening socket must actually be released, not just the UI hidden.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
    finally:
        server.server_close()


def test_account_summary_realized_and_floating_are_never_double_counted(tmp_path: Path) -> None:
    """Auxiliary engines must not turn net_profit_usd into a double-counted total."""
    from trade_mcp.multi_symbol_aw_v4 import NormalizedAllWeatherV5
    from trade_mcp.studio_app import StudioDataReader, _account_realized_pnl

    # Legacy/base-style account: net is equity-inclusive, so the helper must
    # derive closed P&L from balance - initial rather than add floating again.
    legacy = {
        "initial_capital_usd": 1000.0,
        "balance_usd": 1010.0,
        "equity_usd": 1020.0,
        "net_profit_usd": 20.0,
        "floating_pnl_usd": 10.0,
    }
    assert _account_realized_pnl(legacy) == 10.0
    assert _account_realized_pnl({"net_profit_usd": 20.0, "floating_pnl_usd": 0.0}) == 20.0

    eng = NormalizedAllWeatherV5(
        symbol="NAS100_i",
        price_scale=10.0,
        usd_per_price_unit=1.0,
        lot_scale=1.0,
        wave_model="v5_m5_pullback",
    )
    # Simulate one already-closed wave and one open mark without depending on
    # a strategy entry path.
    eng.suite.realized_pnl_usd = 10.0
    eng.suite.trades_closed.append({"net_pnl_usd": 10.0})
    eng.floating_pnl_usd = lambda bid, ask: 10.0  # type: ignore[method-assign]
    acct = eng.account_summary(100.0, 100.5)
    assert acct["realized_pnl_usd"] == 10.0
    assert acct["net_profit_usd"] == 20.0
    assert acct["floating_pnl_usd"] == 10.0
    assert _account_realized_pnl(acct) == 10.0

    root = tmp_path
    reports = root / "reports" / "paper_live"
    reports.mkdir(parents=True)
    (reports / "multi_symbol_aw_v5_live.json").write_text(json.dumps({
        "schema": "multi_symbol_aw_v5_live_v1",
        "updated_utc": "2026-12-02T10:00:00+00:00",
        "symbols": {
            "NAS100_i": {
                "role": "proven",
                "quote": {"bid": 100.0, "ask": 100.5},
                "account": {
                    "initial_capital_usd": 1000.0,
                    "balance_usd": 1010.0,
                    "equity_usd": 1020.0,
                    "net_profit_usd": 20.0,
                    "floating_pnl_usd": 10.0,
                    "trades_count": 1,
                },
                "open_positions": [],
            },
        },
    }))
    state = StudioDataReader(root, enable_mt5_history=False).build_state()
    row = next(r for r in state["symbols_board"] if r["symbol"] == "NAS100_i")
    assert row["pnl_usd"] == 20.0  # 10 realized + 10 floating, not 30


def test_stopped_gold_tickets_are_saved_snapshot_not_live_positions(tmp_path: Path) -> None:
    reports = tmp_path / "reports" / "paper_live"
    reports.mkdir(parents=True)
    (reports / "gold_demo_v5_live.json").write_text(json.dumps({
        "schema": "gold_demo_v5_live_v1",
        "mode": "stopped",
        "dry_run": False,
        "updated_utc": "2026-12-02T10:00:00+00:00",
        "demo_account": {"login": 1, "server": "Demo", "session_pnl_usd": 5.0},
        "open_tickets": [
            {"ticket": 777, "side": "buy", "volume": 0.02, "open_price": 4200.0, "sl": 4195.0}
        ],
        "recent_trades": [],
    }))
    from trade_mcp.studio_app import StudioDataReader
    state = StudioDataReader(tmp_path, enable_mt5_history=False).build_state()
    assert state["gold"]["mode"] == "DEMO STOPPED"
    assert state["gold"]["open_count"] == 0
    assert state["gold"]["snapshot_open_count"] == 1
    assert state["gold"]["saved_open_tickets"][0]["ticket"] == 777
    assert state["summary"]["total_open_positions"] == 0
    assert not [p for p in state["open_positions"] if p.get("ticket") == 777]
    report = StudioDataReader(tmp_path, enable_mt5_history=False).build_text_report()
    assert "STOPPED SNAPSHOT" in report
    assert "NOT monitored" in report


def test_engine_log_endpoint_reads_trader_log_without_the_supervisor(tmp_path: Path) -> None:
    """2026-12-11: engines started by boot_champions.sh had no Studio log tab."""
    from trade_mcp.studio_app import champion_engine_log

    d = tmp_path / "champions-offline" / "live_state_btc"
    d.mkdir(parents=True)
    # The endpoint scopes to the current run's UTC day, so the fixture must use
    # today's date — a hard-coded 2026-12-11 silently returned only the 20-line
    # tail four days later.
    day = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        f"[{day}] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828",
        f"[{day}] WARN close ticket=413942829 (orphan): EA error on 'trade_close'",
    ]
    lines += [f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d')}T00:31:{i % 60:02d}Z] "
              "WARN loop error: BridgeError: no answer for 'tick'"
              for i in range(50)]
    (d / "trader.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = champion_engine_log(tmp_path, "btc_demo", limit=500)
    assert out["ok"] is True and out["symbol"] == "BITCOIN_i"
    assert out["exists"] is True and len(out["lines"]) == 52
    kinds = [e["kind"] for e in out["events"]]
    assert "loop_error" in kinds and kinds.count("loop_error") == 1  # one window, not 50 rows
    assert out["loop_error_windows"] == 1


def test_engine_log_endpoint_rejects_unknown_worker(tmp_path: Path) -> None:
    from trade_mcp.studio_app import champion_engine_log

    assert champion_engine_log(tmp_path, "nope")["ok"] is False


def test_broker_clock_endpoint_and_logs_tab_are_served(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr("trade_mcp.broker_clock.resolve_files_dir", lambda root: "")
    server, _, _ = create_studio_server(root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        st, raw = _http_get(f"{base}/api/broker-clock")
        assert st == 200
        clock = json.loads(raw)
        assert clock["ok"] is True
        assert clock["now"]["tehran"] and clock["now"]["utc"]
        assert clock["now"]["srv_label"] in ("UTC?", "UTC")
        st, html = _http_get(f"{base}/")
        assert st == 200
        assert 'id="viewLogs"' in html and 'id="tabBtnLogs"' in html
        assert "/api/engine-log" in html
    finally:
        server.shutdown()
        server.server_close()


def test_a_stale_build_warning_can_be_fixed_from_the_panel(tmp_path):
    """A warning that says "restart it" without a button is a complaint.

    The panel showed "this process runs 34b31e7 while disk has 08903d9 — it must
    be restarted" and offered nothing. The button posts restart_engine, which
    stops that one worker (never closing a position) and starts it again on the
    code on disk.
    """
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "src" / "trade_mcp" / "web" / "studio.html").read_text()
    app = (root / "src" / "trade_mcp" / "studio_app.py").read_text()
    assert "restartStaleEngine" in html
    assert 'action: "restart_engine"' in html
    assert 'action == "restart_engine"' in app
    # the restart must not be a flatten: it stops, then starts
    handler = app.split('action == "restart_engine"')[1].split('if action == "stop_gold"')[0]
    assert "stop_worker" in handler and "_start_champion" in handler
    assert "flatten" not in handler


def test_the_champion_parameters_panel_reads_the_engines_own_files(tmp_path):
    """The header said "V5 + M5 Pullback Pro" while CHAMPION engines were running.

    Two different strategies. The panel must show the champion's real numbers —
    its layout (child candles, bad buckets, capital) and its own live/dry_run
    flag — read from layout.json and trader.log, never invented.
    """
    from trade_mcp.studio_app import champion_params

    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "layout.json").write_text(json.dumps({
        "candles": {"15": 3.0, "18": 4.0},
        "bad_buckets": {"London": [0, 4, 5], "NewYork": [-5, -1]},
        "engine_capital_usd": 2398.85,
        "built_utc": "2026-12-10T10:00:00Z",
        "clock_fix": "server-offset measured from server_epoch",
    }), encoding="utf-8")
    (base / "state.json").write_text(json.dumps(
        {"updated": "2026-12-15T05:00:00Z", "stats": {"mothers_opened": 1}}), encoding="utf-8")
    (base / "trader.log").write_text(
        "[2026-12-14T10:38:52Z] ===== new process pid=15082 code=806e617 =====\n"
        "[2026-12-14T10:38:52Z] symbol BITCOIN_i: digits=2 vol 0.01..300.0 multiplier=1.0 "
        "engine_capital=2398.85 min_h1_atr=70.21\n"
        "[2026-12-14T10:39:01Z] LIVE on BITCOIN_i (demo). poll=1.0s dry_run=False "
        "chain=OFF. STOP file: /x/STOP\n", encoding="utf-8")

    data = champion_params(tmp_path)
    assert data["ok"] is True
    assert data["symbols"] == ["XAUUSD_i", "BRN_i", "BITCOIN_i", "ETHEREUM_i"]
    btc = next(e for e in data["engines"] if e["symbol"] == "BITCOIN_i")
    assert btc["model"] == "CHAMPION — Baseline + 10 Children"
    assert btc["magic_mother"] == 770301 and btc["magic_child"] == 770302
    assert btc["dry_run"] is False and btc["poll"] == 1.0
    assert btc["layout"]["candles"] == {"15": 3.0, "18": 4.0}
    assert btc["layout"]["bad_buckets"]["London"] == [0, 4, 5]
    assert btc["layout"]["engine_capital_usd"] == 2398.85
    assert btc["stats"] == {"mothers_opened": 1}
    # the Studio must actually render it, and the board must be champion-only
    root = Path(__file__).resolve().parents[1]
    html = (root / "src" / "trade_mcp" / "web" / "studio.html").read_text()
    assert "loadChampionParams" in html and "/api/champion" in html
    assert "Champion Live Board" in html
    assert 'CHAMPION_SYMS = ["XAUUSD_i", "BRN_i", "BITCOIN_i", "ETHEREUM_i"]' in html


def _seed_champion_btc(tmp_path: Path) -> None:
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True, exist_ok=True)
    (base / "layout.json").write_text(json.dumps({
        "candles": {"15": 3.0}, "engine_capital_usd": 2398.85,
    }), encoding="utf-8")
    (base / "state.json").write_text(json.dumps(
        {"updated": "2026-12-15T05:00:00Z", "stats": {"mothers_opened": 2, "mothers_closed": 1}},
    ), encoding="utf-8")
    (base / "trader.log").write_text(
        "[2026-12-14T10:38:52Z] ===== new process pid=15082 code=806e617 =====\n"
        "[2026-12-14T10:39:01Z] LIVE on BITCOIN_i (demo). poll=1.0s dry_run=False chain=OFF\n"
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828\n"
        "[2026-12-11T10:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-3.36\n",
        encoding="utf-8")


class _Sup:
    def __init__(self, running: bool) -> None:
        self._running = running

    def status(self) -> dict:
        return {"workers": {"btc_demo": {"running": self._running}}}


def test_champion_board_rows_come_from_the_engines_own_state(tmp_path: Path) -> None:
    """XAU/BRN/BTC/ETH rows must describe the champion engine, not the paper world.

    The board used to read the stopped gold-demo worker for XAU and say
    "موتور خاموش است" while the champion XAU engine was running.
    """
    from trade_mcp.studio_app import champion_board_rows

    _seed_champion_btc(tmp_path)
    rows = champion_board_rows(tmp_path, _Sup(True))
    btc = rows["BITCOIN_i"]
    assert btc["running"] is True and btc["mode"] == "LIVE" and btc["role"] == "DEMO"
    assert btc["dry_run"] is False and btc["poll"] == 1.0
    assert btc["trades"] == 1 and btc["closed_pnl_usd"] == -3.36
    assert btc["entry_state"]["status"] == "SCANNING"
    # a stopped engine must say so, and a missing engine is not "monitored"
    stopped = champion_board_rows(tmp_path, _Sup(False))
    assert stopped["BITCOIN_i"]["mode"] == "STOPPED"
    assert stopped["XAUUSD_i"]["entry_state"]["status"] == "NOT_MONITORED"


def test_champion_board_closed_pnl_comes_from_the_broker(tmp_path: Path, monkeypatch) -> None:
    """The mother's log net is not the account: the children are real positions.

    2026-12-17: ETH's mother logged -23.22 while the broker closed three
    positions for -131.78. The board/hero must show the broker's number, and say
    where it came from.
    """
    from trade_mcp import champion_ledger as cl
    from trade_mcp.studio_app import champion_board_rows

    eth = tmp_path / "champions-offline" / "live_state_eth"
    eth.mkdir(parents=True)
    (eth / "layout.json").write_text(json.dumps({
        "candles": {"69": 3.0}, "engine_capital_usd": 1000.0}), encoding="utf-8")
    (eth / "state.json").write_text(json.dumps(
        {"updated": "2026-12-17T06:00:00Z", "stats": {}}), encoding="utf-8")
    (eth / "trader.log").write_text(
        "[2026-12-16T15:01:02Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.1 entry=1330.11 "
        "stop=1373.48 risk=$4.34 ticket=415993298\n"
        "[2026-12-17T00:34:52Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-23.22 "
        "won=False reason=stop_loss children=2\n", encoding="utf-8")
    deals = {"ok": True, "error": None, "deals": [
        {"symbol": "ETHEREUM_i", "entry": "in", "position_id": "415993298", "net_usd": 0.0},
        {"symbol": "ETHEREUM_i", "entry": "out", "position_id": "415993298", "net_usd": -22.68},
        {"symbol": "ETHEREUM_i", "entry": "out", "position_id": "416058543", "net_usd": -66.43},
        {"symbol": "ETHEREUM_i", "entry": "out", "position_id": "416060538", "net_usd": -42.67},
    ]}
    monkeypatch.setattr(cl, "champion_closed_deals", lambda root, files_dir, **kw: deals)
    monkeypatch.setattr("trade_mcp.broker_clock.resolve_files_dir", lambda root: "/tmp/files")
    row = champion_board_rows(tmp_path)["ETHEREUM_i"]
    assert row["trades"] == 3
    assert row["closed_pnl_usd"] == -131.78
    assert row["closed_pnl_source"] == "mt5"
    # when the broker cannot be asked, the engine log is the honest fallback
    monkeypatch.setattr(cl, "champion_closed_deals",
                        lambda root, files_dir, **kw: {"ok": False, "error": "no EA", "deals": []})
    fallback = champion_board_rows(tmp_path)["ETHEREUM_i"]
    assert fallback["trades"] == 1 and fallback["closed_pnl_usd"] == -23.22
    assert fallback["closed_pnl_source"] == "engine_log"


def test_champion_live_pnl_curve_uses_engine_trades(tmp_path: Path) -> None:
    """The live P/L curve is the champion's own closed mothers, not paper journals."""
    from trade_mcp.studio_app import StudioDataReader

    _seed_champion_btc(tmp_path)
    rd = StudioDataReader.__new__(StudioDataReader)
    rd.root = tmp_path
    rd.logs_dir = tmp_path / "logs"
    rd.logs_dir.mkdir(exist_ok=True)
    rd.reports_dir = tmp_path / "reports"
    rd.reports_dir.mkdir(exist_ok=True)
    rd._replay_cache = {}
    rd._replay_lock = threading.Lock()
    out = rd.build_pnl_curve("ALL", mode="live")
    assert out["mode"] == "live" and out["venue"] == "MT5 DEMO"
    assert [p["symbol"] for p in out["per_symbol"]] == [
        "ALL", "XAUUSD_i", "BRN_i", "BITCOIN_i", "ETHEREUM_i"]
    assert out["summary"]["trades"] == 1
    assert out["summary"]["realized_pnl_usd"] == -3.36
    btc = next(p for p in out["per_symbol"] if p["symbol"] == "BITCOIN_i")
    assert btc["trades"] == 1 and btc["pnl_usd"] == -3.36
    # no paper symbol leaks into the champion curve
    assert all("PAPER" not in (p["venue"] or "") for p in out["per_symbol"])


def test_champion_trade_report_reads_the_engine_trade(tmp_path: Path) -> None:
    """The Entry -> Exit report for a champion symbol reads trader.log, not paper."""
    from trade_mcp.studio_app import StudioDataReader

    _seed_champion_btc(tmp_path)
    rd = StudioDataReader.__new__(StudioDataReader)
    rd.root = tmp_path
    rd.logs_dir = tmp_path / "logs"
    rd.logs_dir.mkdir(exist_ok=True)
    rd.reports_dir = tmp_path / "reports"
    rd.reports_dir.mkdir(exist_ok=True)
    open_ts = datetime(2026, 12, 11, 9, 1, 1, tzinfo=timezone.utc).timestamp()
    out = rd.build_trade_report("BITCOIN_i", open_ts)
    assert out["ok"] is True
    assert "RAW CHAMPION ROW" in out["report"]
    assert "VENUE MT5 DEMO" in out["report"]
    assert "413942828" in out["report"]
    # a paper journal row must not be used for a champion symbol
    assert "multi_symbol_aw_v5_trades" not in out["report"]


def test_champion_board_rows_are_not_stamped_with_the_paper_snapshot(tmp_path: Path) -> None:
    """A stopped paper worker must not label the champion rows as its snapshot.

    2026-12-15: the board showed BTC Mode=LIVE and P/L +$91.18 while the radar
    column said "STOPPED · SAVED SNAPSHOT", because the paper-worker shutdown
    path stamped every non-Gold row.
    """
    from trade_mcp.studio_app import StudioDataReader

    reports = tmp_path / "reports" / "paper_live"
    reports.mkdir(parents=True)
    (reports / "multi_symbol_aw_v5_live.json").write_text(json.dumps({
        "schema": "multi_symbol_aw_v5_live_v1", "preset": "all",
        "updated_utc": "2026-12-15T08:00:00+00:00",
        "symbols": {"NAS100_i": {"role": "proven", "quote": {"bid": 1.0, "ask": 1.0},
                                "account": {"net_profit_usd": 0.0}, "open_positions": []}},
    }), encoding="utf-8")
    btc = tmp_path / "champions-offline" / "live_state_btc"
    btc.mkdir(parents=True)
    (btc / "trader.log").write_text(
        "[2026-12-15T08:04:07Z] LIVE on BITCOIN_i (demo). poll=1.0s dry_run=False chain=OFF\n",
        encoding="utf-8")

    class _Sup:
        def status(self) -> dict:
            return {"workers": {"btc_demo": {"running": True}}}

        autostart: dict = {}

    st = StudioDataReader(tmp_path, enable_mt5_history=False).build_state(_Sup())
    btc_row = next(r for r in st["symbols_board"] if r["symbol"] == "BITCOIN_i")
    assert btc_row["mode"] == "LIVE"
    assert "SAVED SNAPSHOT" not in str(btc_row["radar"].get("status"))
    # a real paper row keeps the snapshot label
    nas = next(r for r in st["symbols_board"] if r["symbol"] == "NAS100_i")
    assert "SAVED SNAPSHOT" in str(nas["radar"].get("status"))


def test_champion_feed_summary_reads_the_engine_state_and_flags_a_frozen_feed(tmp_path: Path) -> None:
    """A quiet engine and a dead feed look identical on the P/L line.

    The engine writes its own last tick + last bar decision to state.json; the
    Studio must show it, otherwise "0 trades" cannot be explained (2026-12-15:
    last tick 10:13Z, terminal_connected False, engine started 12:35Z).
    """
    from trade_mcp.studio_app import _champion_feed_summary

    btc = tmp_path / "champions-offline" / "live_state_btc"
    btc.mkdir(parents=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (btc / "layout.json").write_text(json.dumps({
        "candles": {}, "bad_buckets": {}, "engine_capital_usd": 1000.0,
        "built_utc": now, "clock_fix": True}), encoding="utf-8")
    (btc / "state.json").write_text(json.dumps({
        "feed": {"last_tick_utc": "2026-12-15T10:13:00Z", "frozen_seconds": 1500.0,
                 "terminal_connected": False, "ea_login": 0, "updated": now},
        "engine_snapshot": {
            "m5": {"status": "flat_no_signal", "bar_utc": "2026-12-15T10:10:00Z"},
            "h1": {"status": "outside_london_4utc", "bar_utc": "2026-12-15T10:00:00Z"},
        },
    }), encoding="utf-8")
    (btc / "trader.log").write_text(
        f"[{now}] LIVE on BITCOIN_i (demo). poll=1.0s dry_run=False chain=OFF. STOP file: x\n",
        encoding="utf-8")
    out = _champion_feed_summary(tmp_path)
    row = next(r for r in out["rows"] if r["symbol"] == "BITCOIN_i")
    assert row["terminal_connected"] is False
    assert row["ea_login"] == 0
    assert row["frozen_seconds"] == 1500.0
    assert row["m5_status"] == "flat_no_signal"
    assert row["h1_status"] == "outside_london_4utc"
    assert "BITCOIN_i" in out["dead_symbols"]


def test_a_connected_flag_alone_does_not_mark_the_feed_dead(tmp_path: Path) -> None:
    """``terminal_connected: False`` while quotes still arrive is not a dead feed.

    2026-12-17 05:04Z: all four symbols read ``terminal_connected: False`` for
    hours while the engines kept writing fresh state and the M5 candle advanced,
    so the banner told the user nothing was trading. "Dead" must mean the engine
    cannot make a bar (frozen feed / stale state / no login).
    """
    from trade_mcp.studio_app import _champion_feed_summary

    btc = tmp_path / "champions-offline" / "live_state_btc"
    btc.mkdir(parents=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (btc / "layout.json").write_text(json.dumps({
        "candles": {}, "bad_buckets": {}, "engine_capital_usd": 1000.0,
        "built_utc": now, "clock_fix": True}), encoding="utf-8")
    (btc / "state.json").write_text(json.dumps({
        "feed": {"last_tick_utc": now, "frozen_seconds": 0.0,
                 "terminal_connected": False, "ea_login": 53291684, "updated": now},
        "engine_snapshot": {
            "m5": {"status": "flat_no_signal", "bar_utc": now},
            "h1": {"status": "outside_london_5utc", "bar_utc": now},
        },
    }), encoding="utf-8")
    (btc / "trader.log").write_text(
        f"[{now}] LIVE on BITCOIN_i (demo). poll=1.0s dry_run=False chain=OFF. STOP file: x\n",
        encoding="utf-8")
    out = _champion_feed_summary(tmp_path)
    row = next(r for r in out["rows"] if r["symbol"] == "BITCOIN_i")
    assert row["terminal_connected"] is False          # still shown for diagnosis
    assert out["dead_symbols"] == []                   # but it is not a dead feed


@pytest.fixture(autouse=True)
def _fresh_terminal_restart_state():
    """Every test starts with no restart streak.

    The Studio process is long-lived, so the auto-restart backoff lives in
    module globals; a test that leaves a deadline in the future would otherwise
    silence the next test's restart.
    """
    import trade_mcp.studio_app as app

    app._RESTART_TERMINAL_AT = float("-inf")
    app._RESTART_TERMINAL_LAST = None
    app._RESTART_FEED_DEADLINE = None
    app._RESTART_ATTEMPTS = 0
    app._RESTART_COOLDOWN = app.RESTART_TERMINAL_COOLDOWN
    yield


def _seed_frozen_feed(tmp_path: Path, frozen: float) -> None:
    """Give every champion state.json a ``feed`` block with the frozen seconds."""
    from trade_mcp.studio_app import CHAMPION_ENGINE_SPECS

    for spec in CHAMPION_ENGINE_SPECS:
        d = tmp_path / "champions-offline" / spec["state_subdir"]
        d.mkdir(parents=True, exist_ok=True)
        state = {}
        if (d / "state.json").exists():
            try:
                state = json.loads((d / "state.json").read_text(encoding="utf-8"))
            except Exception:                                    # noqa: BLE001
                state = {}
        state.setdefault("feed", {})["frozen_seconds"] = frozen
        # a live engine rewrites state.json every ~10 s; the auto-restart must
        # not trust a frozen_seconds left behind by a trader that has died
        state["feed"]["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (d / "state.json").write_text(json.dumps(state), encoding="utf-8")


# A Thursday 05:00 UTC (market open) and a Saturday 12:00 UTC (market closed),
# pinned so the auto-restart tests do not depend on the calendar.
_OPEN = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)
_WEEKEND = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def test_auto_restart_fires_once_when_the_feed_is_frozen(tmp_path: Path, monkeypatch, capsys) -> None:
    """A dead feed is only restated, never silently tolerated.

    The engines' own ``frozen_seconds`` is the trigger. Then the Studio restarts
    the terminal once per cooldown and prints the verdict (2026-12-15: 4/4
    RUNNING, 0 trades for hours while the last tick was 10:13Z).
    """
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 1500.0)
    app._RESTART_TERMINAL_AT = float("-inf")
    calls: list[dict] = []
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: calls.append(kw) or {"ok": True, "killed": [{"pid": 1}]})
    first = app._maybe_restart_terminal(tmp_path, now=_OPEN)
    assert first and first.get("ok") is True
    assert calls and "pid" in (first["killed"][0])
    assert "auto restart_mt5" in capsys.readouterr().out
    # the verdict is surfaced on champion_feed, so the page can say what happened
    assert app._RESTART_TERMINAL_LAST and app._RESTART_TERMINAL_LAST.get("ok") is True
    assert app._champion_feed_summary(tmp_path)["last_restart"]["ok"] is True
    # The cooldown keeps it from killing the terminal every second.
    assert app._maybe_restart_terminal(tmp_path, now=_OPEN) is None
    assert len(calls) == 1


def test_auto_restart_gives_the_feed_a_chance_before_restarting_again(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """A restart that did not fix the feed must not be repeated immediately.

    2026-12-22: the Studio restarted the terminal every 5 minutes, 40 times, and
    each cycle killed the terminal the previous cycle had just started (started
    pid 157241 -> killed 157243 -> started 158833 -> ...). The broker link never
    came back because no terminal was ever left alone long enough to reconnect.
    """
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 1500.0)
    calls: list[dict] = []
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: calls.append(kw) or {"ok": True, "killed": []})
    first = app._maybe_restart_terminal(tmp_path, now=_OPEN)
    assert first["attempt"] == 1
    # still frozen, but inside the grace period -> the terminal is left alone
    app._RESTART_TERMINAL_AT = float("-inf")
    assert app._maybe_restart_terminal(tmp_path, now=_OPEN) is None
    assert len(calls) == 1
    # the grace expires and the feed is still frozen -> one more attempt
    app._RESTART_TERMINAL_AT = float("-inf")
    app._RESTART_FEED_DEADLINE = time.monotonic() - 1.0
    second = app._maybe_restart_terminal(tmp_path, now=_OPEN)
    assert second["attempt"] == 2
    assert len(calls) == 2


def test_auto_restart_stops_after_three_failed_attempts(tmp_path: Path, monkeypatch, capsys) -> None:
    """After three restarts that did not bring the feed back, stop and say so.

    A loop that keeps killing a healthy terminal is worse than no restart: the
    user is told the terminal opens but the broker link stays down, and the
    automatic restarts are paused for an hour.
    """
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 1500.0)
    calls: list[dict] = []
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: calls.append(kw) or {"ok": True, "killed": []})
    for expected in (1, 2, 3):
        app._RESTART_TERMINAL_AT = float("-inf")
        app._RESTART_FEED_DEADLINE = time.monotonic() - 1.0
        out = app._maybe_restart_terminal(tmp_path, now=_OPEN)
        assert out["attempt"] == expected
    assert len(calls) == 3
    # fourth time: no restart, a plain verdict
    app._RESTART_TERMINAL_AT = float("-inf")
    app._RESTART_FEED_DEADLINE = time.monotonic() - 1.0
    gave_up = app._maybe_restart_terminal(tmp_path, now=_OPEN)
    assert gave_up["ok"] is False and gave_up["gave_up"] is True
    assert gave_up["attempts"] == 3
    assert len(calls) == 3
    out = capsys.readouterr().out
    assert "GAVE UP" in out and "did not bring the feed back" in out
    # and it stays quiet for the next hour
    assert app._maybe_restart_terminal(tmp_path, now=_OPEN) is None
    assert len(calls) == 3


def test_auto_restart_streak_clears_when_the_feed_comes_back(tmp_path: Path, monkeypatch, capsys) -> None:
    """A feed that recovers on its own must not leave a backoff behind."""
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 1500.0)
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: {"ok": True, "killed": []})
    assert app._maybe_restart_terminal(tmp_path, now=_OPEN)["attempt"] == 1
    _seed_frozen_feed(tmp_path, 0.0)                 # the feed is fresh again
    app._RESTART_TERMINAL_AT = float("-inf")
    assert app._maybe_restart_terminal(tmp_path, now=_OPEN) is None
    assert app._RESTART_ATTEMPTS == 0
    assert app._RESTART_FEED_DEADLINE is None
    assert app._RESTART_COOLDOWN == app.RESTART_TERMINAL_COOLDOWN
    assert "feed is fresh again" in capsys.readouterr().out


def test_auto_restart_ignores_the_terminal_flag(tmp_path: Path, monkeypatch) -> None:
    """A frozen feed restarts the terminal even when the flag says "connected".

    2026-12-16/17: the terminal reported ``terminal_connected`` True (or the flag
    was unreadable) from 21:54Z to 01:30Z while no quote arrived for 4.5 h, so
    the old ``flag False AND frozen`` gate never fired. The frozen feed is the
    ground truth.
    """
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 4000.0)
    # the flag explicitly says the terminal is connected — it is still wrong
    for spec in app.CHAMPION_ENGINE_SPECS:
        d = tmp_path / "champions-offline" / spec["state_subdir"]
        state = json.loads((d / "state.json").read_text(encoding="utf-8"))
        state["feed"]["terminal_connected"] = True
        (d / "state.json").write_text(json.dumps(state), encoding="utf-8")
    app._RESTART_TERMINAL_AT = float("-inf")
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: {"ok": True, "killed": [{"pid": 1}]})
    assert app._maybe_restart_terminal(tmp_path, now=_OPEN).get("ok") is True


def test_auto_restart_skips_a_weekend_freeze(tmp_path: Path, monkeypatch) -> None:
    """A weekend freeze is the market closed, not a broken terminal."""
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 200_000.0)
    app._RESTART_TERMINAL_AT = float("-inf")
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: pytest.fail("the terminal was restarted on a weekend"))
    assert app._maybe_restart_terminal(tmp_path, now=_WEEKEND) is None


def test_auto_restart_is_not_triggered_by_a_live_feed(tmp_path: Path, monkeypatch) -> None:
    """A quiet market is not a reason to kill the terminal."""
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 0.0)
    app._RESTART_TERMINAL_AT = float("-inf")
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: pytest.fail("the terminal was restarted with a live feed"))
    assert app._maybe_restart_terminal(tmp_path, now=_OPEN) is None


def test_broker_clock_restarts_the_terminal_when_the_ea_is_disconnected(tmp_path: Path, monkeypatch) -> None:
    """The EA answering is not the same as the terminal being connected to the broker.

    The frozen-feed check is not gated on the flag, so the wiring is asserted:
    EA connected + a frozen engine -> the terminal restart verdict comes back on
    ``ea["terminal_restart"]``.
    """
    import trade_mcp.broker_clock as bc
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 1500.0)
    app._RESTART_TERMINAL_AT = float("-inf")
    monkeypatch.setattr(bc, "resolve_files_dir", lambda root: tmp_path)
    monkeypatch.setattr(bc, "probe_ea_cached", lambda files_dir: {"ea_connected": True})
    monkeypatch.setattr(bc, "read_status", lambda files_dir: {"terminal_connected": True})
    monkeypatch.setattr(bc, "time_row", lambda now, server_offset=0.0: {"srv": 0})
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: {"ok": True, "killed": [{"pid": 7}]})
    out = app.champion_broker_clock(tmp_path)
    assert out["ea"].get("terminal_restart", {}).get("ok") is True


def test_auto_restart_ignores_a_frozen_state_left_by_a_dead_engine(tmp_path: Path, monkeypatch) -> None:
    """A stale state.json is a dead trader, not a dead feed.

    Restart cannot revive an engine that is not running, and a trader somebody
    stopped on purpose (STOP file) would otherwise have the terminal killed on
    every cooldown forever.
    """
    import trade_mcp.studio_app as app

    _seed_frozen_feed(tmp_path, 2000.0)
    stale = (datetime.now(timezone.utc) - timedelta(seconds=3600)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for spec in app.CHAMPION_ENGINE_SPECS:
        d = tmp_path / "champions-offline" / spec["state_subdir"]
        state = json.loads((d / "state.json").read_text(encoding="utf-8"))
        state["feed"]["updated"] = stale
        (d / "state.json").write_text(json.dumps(state), encoding="utf-8")
    app._RESTART_TERMINAL_AT = float("-inf")
    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: pytest.fail("a dead engine must not restart the terminal"))
    assert app._maybe_restart_terminal(tmp_path, now=_OPEN) is None


def test_restart_mt5_action_reports_why_it_failed(tmp_path: Path, monkeypatch) -> None:
    """A failed terminal restart must say why, not just "Action blocked".

    The browser shows ``error`` when ``ok`` is false; a bare false would hide the
    reason (no exe / wine missing / process survived), which is the difference
    between "try again" and "fix the path".
    """
    import trade_mcp.studio_app as app

    monkeypatch.setattr("trade_mcp.mt5_terminal.restart_terminal",
                        lambda **kw: {"ok": False, "killed": [],
                                       "start": {"reason": "no MetaTrader terminal found"}})
    server, _reader, sup = create_studio_server(root=tmp_path, host="127.0.0.1",
                                                port=0, read_only=False)
    try:
        out = sup.handle_action({"action": "restart_mt5"})
    finally:
        server.server_close()
    assert out["ok"] is False
    assert "no MetaTrader terminal found" in out["error"]
