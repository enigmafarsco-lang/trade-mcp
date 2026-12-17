"""Champion trade ledger: parses the engines' trader.log files (real line formats)."""
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trade_mcp import champion_ledger as cl

BTC_LOG = [
    "[2026-12-10T10:12:19Z] account ok: login=53291684 DEMO balance=2410.66 equity=2410.66 currency=USD",
    "[2026-12-11T09:01:01Z] OPEN sell 0.02 BITCOIN_i sl=47816.77 tp=0.0 magic=770301 comment=CHM-H1_DONCHIAN50_LONDON -> ticket=413942828 resp={'retcode': 10009, 'ticket': 413942828}",
    "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 stop=47816.7703 risk=$28.7378 ticket=413942828",
    "[2026-12-11T09:01:10Z] SAFETY: orphan own position ticket=413942829 magic=770301 -> closing",
    "[2026-12-11T09:01:11Z] WARN close ticket=413942829 (orphan): EA error on 'trade_close': Order to close this position already exists",
    "[2026-12-11T09:17:01Z] CHILD H1_DONCHIAN50_LONDON candle 15: R=-0.103 <= 0 -> sequential stop, no more children",
    "[2026-12-11T08:07:33Z] WARN loop error: BridgeError: no answer for 'tick' within 20s (no heartbeat from the EA).",
]
BRENT_LOG = [
    "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell entry=85.43 SKIPPED (bad-hour London) — shadow only",
]


def test_parse_real_btc_lines_and_classify():
    ev = cl.parse_log_lines(BTC_LOG, "BITCOIN_i")
    kinds = [e["kind"] for e in ev]
    assert "open" not in kinds  # OPEN duplicates the MOTHER row and is dropped
    assert kinds.count("safety") == 1 and kinds.count("close_error") == 1
    mother = next(e for e in ev if e["kind"] == "mother_open")
    assert mother["ticket"] == "413942828"
    assert mother["side"] == "sell" and mother["risk_usd"] == "28.7378"
    assert next(e for e in ev if e["kind"] == "child_stop")
    assert next(e for e in ev if e["kind"] == "loop_error")


def test_skip_and_tehran_clock():
    ev = cl.parse_log_lines(BRENT_LOG, "BRN_i")
    assert ev[0]["kind"] == "skipped"
    assert ev[0]["tehran"] == "2026-12-11 12:31:01"  # 09:01 UTC + 3:30
    assert ev[0]["ts_utc"] == "2026-12-11 09:01:01"


def test_link_mother_result_and_status():
    lines = BTC_LOG + ["[2026-12-11T10:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-3.36"]
    ev = cl.parse_log_lines(lines, "BITCOIN_i")
    cl._link_mothers(ev)
    mother = next(e for e in ev if e["kind"] == "mother_open")
    assert mother["status"] == "بسته شد" and mother["net_usd"] == -3.36


def test_build_ledger_from_tree_without_mt5(tmp_path: Path):
    d = tmp_path / "champions-offline" / "live_state_btc"
    d.mkdir(parents=True)
    (d / "trader.log").write_text("\n".join(BTC_LOG) + "\n", encoding="utf-8")
    b = tmp_path / "champions-offline" / "live_state_brent"
    b.mkdir(parents=True)
    (b / "trader.log").write_text("\n".join(BRENT_LOG) + "\n", encoding="utf-8")
    out = cl.build_ledger(tmp_path, day="2026-12-11", symbol="ALL", use_mt5=False)
    assert out["ok"] and out["days"] == ["2026-12-11"]
    assert out["summary"]["mothers_opened"] == 1
    assert out["summary"]["mothers_skipped"] == 1
    assert out["summary"]["safety_actions"] == 1
    only_brent = cl.build_ledger(tmp_path, day="2026-12-11", symbol="BRN_i", use_mt5=False)
    assert {e["symbol"] for e in only_brent["events"]} == {"BRN_i"}
    assert out["mt5"]["ok"] is False


def test_mt5_missing_folder_reports_error(tmp_path: Path):
    res = cl.fetch_mt5_deals(str(tmp_path / "nope"), 0.0, 1.0, timeout=0.5)
    assert res["ok"] is False and res["deals"] == []


def test_startup_flatten_closes_the_mother_in_ledger():
    """Real 2026-12-11 BTC lines: the restart flatten closed ticket 413942828.

    Before this rule the ledger showed the mother as still open.
    """
    lines = [
        "[2026-12-11T09:01:01Z] OPEN sell 0.02 BITCOIN_i sl=47816.77 tp=0.0 magic=770301 "
        "comment=CHM-H1_DONCHIAN50_LONDON -> ticket=413942828 resp={'retcode': 10009, 'order': 413942828}\n",
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 stop=47816.7703 "
        "risk=$28.7378 ticket=413942828\n",
        "[2026-12-11T10:38:09Z] flatten (startup clean start) ticket=413942828 -> "
        "{'retcode': 10009, 'retcode_text': 'Request executed', 'order': 413989172, 'deal': 368208564, "
        "'ticket': 413942828, 'volume': 0.02, 'price': 46761.2}\n",
    ]
    evs = cl.parse_log_lines(lines, "BITCOIN_i")
    cl._link_mothers(evs)
    # plain OPEN rows are dropped on purpose (the MOTHER row carries the same ticket)
    assert [e["kind"] for e in evs] == ["mother_open", "flatten"]
    mother = evs[0]
    assert mother["status"] == "بسته شد (flatten)"
    assert evs[1]["ticket"] == "413942828"


def test_own_position_at_startup_is_reported_not_closed():
    evs = cl.parse_log_lines(
        ["[2026-12-11T10:38:08Z] startup: own position found ticket=413942828 side=1 vol=0.02 "
         "price=46379.88 sl=47816.77 -> NOT managed, NOT closed\n"],
        "BITCOIN_i",
    )
    assert evs[0]["kind"] == "own_found"


def test_close_error_confirmed_by_mt5_exit_deal(tmp_path, monkeypatch):
    """Real 2026-12-11 case: close_error for 413942829 but MT5 has its exit deal."""
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T09:01:11Z] WARN close ticket=413942829 (orphan): EA error on 'trade_close': "
        "Order to close this position already exists\n", encoding="utf-8")
    fake = {"ok": True, "error": None, "deals": [{
        "ticket": 368165451, "position_id": 413942829, "order_id": 413942865, "symbol": "BITCOIN_i",
        "magic": 770301, "side": "buy", "entry": "out", "volume": 0.02, "price": 46442.31,
        "profit": -1.26, "swap": 0.0, "commission": 0.0, "net_usd": -1.26,
        "srv_time": "2026-12-11 11:01:10", "srv_day": "2026-12-11", "comment": "trade-mcp"}]}
    monkeypatch.setattr(cl, "fetch_mt5_deals", lambda *a, **k: fake)
    r = cl.build_ledger(tmp_path, "2026-12-11", "BITCOIN_i", True, str(tmp_path))
    assert r["summary"]["close_errors"] == 0
    assert r["summary"]["close_errors_confirmed_by_mt5"] == 1
    assert r["events"][0]["label"].startswith("خطای ظاهری")


def test_mt5_deals_are_filtered_by_symbol(tmp_path, monkeypatch):
    """Gold/Brent/ETH must not show BTC deals (bug seen 2026-12-11)."""
    base = tmp_path / "champions-offline" / "live_state"
    base.mkdir(parents=True)
    (base / "trader.log").write_text("", encoding="utf-8")
    deal = {"ticket": 1, "position_id": 2, "order_id": 2, "symbol": "BITCOIN_i", "magic": 770301,
            "side": "sell", "entry": "in", "volume": 0.02, "price": 1.0, "profit": 0.0, "swap": 0.0,
            "commission": 0.0, "net_usd": 0.0, "srv_time": "2026-12-11 11:01:00",
            "srv_day": "2026-12-11", "comment": "x"}
    monkeypatch.setattr(cl, "fetch_mt5_deals", lambda *a, **k: {"ok": True, "error": None, "deals": [deal]})
    gold = cl.build_ledger(tmp_path, "2026-12-11", "XAUUSD_i", True, str(tmp_path))
    btc = cl.build_ledger(tmp_path, "2026-12-11", "BITCOIN_i", True, str(tmp_path))
    assert gold["summary"]["mt5_deals"] == 0
    assert btc["summary"]["mt5_deals"] == 1


# --------------------------------------------------------------- clocks ---
def test_broker_offset_is_measured_not_assumed():
    from trade_mcp import broker_clock as bc

    # Alpari demo in winter: server = UTC+2, Tehran = UTC+3:30
    assert bc.measure_offset(1796990470 + 7200, 1796990470) == 7200
    assert bc.offset_label(7200) == "UTC+2"
    assert bc.offset_label(12600) == "UTC+3:30"
    assert bc.offset_label(-7200) == "UTC-2"
    assert bc.offset_label(0) == "UTC"
    assert bc.offset_label(None) == "UTC?"
    # Implausible / misaligned pairs are rejected instead of shown as truth.
    assert bc.measure_offset(1796990470 + 30, 1796990470) is None
    assert bc.measure_offset(1796990470 + 40 * 3600, 1796990470) is None


def test_time_row_shows_three_clocks_with_the_measured_offset():
    from trade_mcp import broker_clock as bc

    row = bc.time_row("2026-12-11 09:01:01", server_offset=7200)
    assert row["utc"] == "2026-12-11 09:01:01"
    assert row["tehran"] == "2026-12-11 12:31:01"
    assert row["srv"] == "2026-12-11 11:01:01"      # broker winter clock
    assert row["srv_label"] == "UTC+2"
    blind = bc.time_row("2026-12-11 09:01:01")
    assert blind["srv"] is None and blind["srv_label"] == "UTC?"


def test_loop_errors_collapse_into_one_outage_window():
    lines = [f"[2026-12-11T00:{31 + i // 3:02d}:{(i * 7) % 60:02d}Z] "
             f"WARN loop error: BridgeError: no answer for 'tick' within 20s" for i in range(12)]
    evs = cl.parse_log_lines(lines, "BITCOIN_i")
    assert len(evs) == 12
    merged = cl.collapse_loop_errors(evs)
    assert len(merged) == 1
    assert merged[0]["kind"] == "loop_error"
    assert merged[0]["errors"] == 12
    assert merged[0]["ts_utc_last"] >= merged[0]["ts_utc"]


def test_ledger_day_has_utc_tehran_and_labelled_srv(tmp_path, monkeypatch):
    """2026-12-11: the srv column must come from the measured offset."""
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text("\n".join(BTC_LOG) + "\n", encoding="utf-8")
    deal = {"ticket": 368165451, "position_id": 413942829, "order_id": 413942865,
            "symbol": "BITCOIN_i", "magic": 770301, "side": "buy", "entry": "out",
            "volume": 0.02, "price": 46442.31, "profit": -1.26, "swap": 0.0,
            "commission": 0.0, "net_usd": -1.26, "srv_time": "2026-12-11 11:01:10",
            "srv_day": "2026-12-11", "epoch": 1796990470, "comment": "trade-mcp"}
    monkeypatch.setattr(cl, "fetch_mt5_deals", lambda *a, **k: {"ok": True, "error": None, "deals": [deal]})
    monkeypatch.setattr(cl, "probe_ea", lambda *a, **k: {"ea_connected": True, "ea_version": "1.02",
                                                         "server_offset_seconds": 7200, "reason": ""})
    r = cl.build_ledger(tmp_path, "2026-12-11", "BITCOIN_i", True, str(tmp_path))
    mother = next(e for e in r["events"] if e["kind"] == "mother_open")
    assert mother["tehran"] == "2026-12-11 12:31:01"
    assert mother["srv"] == "2026-12-11 11:01:01"
    assert mother["srv_label"] == "UTC+2"
    assert r["mt5"]["server_offset_label"] == "UTC+2"
    assert r["ea"]["connected"] is True


def test_confirmed_close_marks_the_mother_as_closed(tmp_path, monkeypatch):
    """The mother must not stay "open" when MT5 has its exit deal."""
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828\n"
        "[2026-12-11T09:01:11Z] WARN close ticket=413942828 (orphan): EA error on 'trade_close': "
        "Order to close this position already exists\n", encoding="utf-8")
    deal = {"ticket": 368208564, "position_id": 413942828, "order_id": 413989172,
            "symbol": "BITCOIN_i", "magic": 770301, "side": "buy", "entry": "out",
            "volume": 0.02, "price": 46761.27, "profit": -7.61, "swap": 0.0,
            "commission": 0.0, "net_usd": -7.61, "srv_time": "2026-12-11 12:38:09",
            "srv_day": "2026-12-11", "epoch": 1796995689, "comment": "trade-mcp"}
    monkeypatch.setattr(cl, "fetch_mt5_deals", lambda *a, **k: {"ok": True, "error": None, "deals": [deal]})
    monkeypatch.setattr(cl, "probe_ea", lambda *a, **k: {"ea_connected": True, "server_offset_seconds": 7200})
    r = cl.build_ledger(tmp_path, "2026-12-11", "BITCOIN_i", True, str(tmp_path))
    mother = next(e for e in r["events"] if e["kind"] == "mother_open")
    assert mother["status"] == "بسته شد (تأیید MT5)"
    assert mother["net_usd"] == -7.61
    assert r["summary"]["close_errors"] == 0
    assert r["summary"]["close_errors_confirmed_by_mt5"] == 1


def test_exit_deal_on_the_next_server_day_still_confirms_the_close(tmp_path, monkeypatch):
    """A UTC-evening exit lands on the *next* broker day; the match must hold."""
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T20:30:00Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46000 "
        "stop=47000 risk=$20.0000 ticket=900001\n"
        "[2026-12-11T20:30:05Z] WARN close ticket=900001 (orphan): EA error on 'trade_close': "
        "Order to close this position already exists\n", encoding="utf-8")
    # 23:10 UTC on the 11th == 02:10 server time on the 12th with UTC+3
    deal = {"ticket": 1, "position_id": 900001, "order_id": 2, "symbol": "BITCOIN_i",
            "magic": 770301, "side": "buy", "entry": "out", "volume": 0.02, "price": 46100,
            "profit": -2.0, "swap": 0.0, "commission": 0.0, "net_usd": -2.0,
            "srv_time": "2026-12-12 02:10:00", "srv_day": "2026-12-12",
            "epoch": 1797037800, "comment": "trade-mcp"}
    monkeypatch.setattr(cl, "fetch_mt5_deals", lambda *a, **k: {"ok": True, "error": None, "deals": [deal]})
    monkeypatch.setattr(cl, "probe_ea", lambda *a, **k: {"ea_connected": True, "server_offset_seconds": 10800})
    r = cl.build_ledger(tmp_path, "2026-12-11", "BITCOIN_i", True, str(tmp_path))
    mother = next(e for e in r["events"] if e["kind"] == "mother_open")
    assert mother["status"] == "بسته شد (تأیید MT5)"
    assert mother["net_usd"] == -2.0
    assert r["summary"]["close_errors_confirmed_by_mt5"] == 1


def test_wine_tz_is_not_trusted_for_the_broker_offset(tmp_path, monkeypatch):
    """TimeGMT() inside MT5 follows the (often wrong) guest tz under Wine.

    The broker epoch is correct, but the EA's epoch-minus-GMT is 2 h off.
    The host UTC must win; the EA hint is kept only as a cross-check.
    """
    from trade_mcp import broker_clock as bc
    import trade_mcp.bridge.file as bf

    now = time.time()
    base = tmp_path / "trade-mcp"
    base.mkdir()
    (base / "status.json").write_text(
        f'{{"alive": true, "version": "1.02", "updated_at": {int(now)}}}', encoding="utf-8")

    class FakeBridge:  # the EA answer for 'ping'
        def __init__(self, *a, **k):
            pass

        def request(self, cmd):
            assert cmd == "ping"
            return {"pong": True, "ea_version": "1.02",
                    "epoch": int(now) + 10800,        # true broker clock, UTC+3
                    "utc_epoch": int(now) - 7200,     # Wine GMT is 2 h behind
                    "server_offset_seconds": 18000}   # ... so EA's delta says +5 h

    monkeypatch.setattr(bf, "FileBridge", FakeBridge)
    out = bc.probe_ea(tmp_path, ping_timeout=1)
    assert out["ea_connected"] is True
    assert out["server_offset_seconds"] in (10800, 10800 + 1)   # host-trusted, not 18000
    assert out["server_offset_label"] == "UTC+3"
    assert out["server_offset_source"] == "host-utc"
    assert out["server_offset_ea_hint"] == "UTC+5"
    assert out["host_clock_matches_ea"] is False


def test_broker_day_reads_deals_through_the_file_bridge(tmp_path, monkeypatch):
    """Champion-only machines have no native MCP adapter: the file EA must do.

    Before this the report said "Deals today UTC: unavailable" while the EA was
    answering every ping (2026-12-11), so the day's real P/L was invisible.
    """
    from datetime import datetime, timezone
    from trade_mcp import broker_clock as bc
    from trade_mcp import champion_ledger as cl
    from trade_mcp.gold_broker_day import read_broker_day_from_file

    now = datetime(2026, 12, 11, 12, 44, 0, tzinfo=timezone.utc)
    offset = 7200
    day_ts = int(datetime(2026, 12, 11, 10, 0, 0, tzinfo=timezone.utc).timestamp())
    raw = [
        {"ticket": 111, "position_id": 999, "order_id": 998, "symbol": "XAUUSD_i",
         "type": "buy", "entry": "out", "volume": 0.01, "price": 3724.4,
         "profit": -1.5, "swap": 0.0, "commission": -0.4, "magic": 770101,
         "time": day_ts + offset, "comment": "trade-mcp"},
        {"ticket": 112, "position_id": 997, "order_id": 996, "symbol": "BITCOIN_i",
         "type": "sell", "entry": "out", "volume": 0.02, "price": 46000.0,
         "profit": 50.0, "swap": 0.0, "commission": 0.0, "magic": 770301,
         "time": day_ts + offset, "comment": "trade-mcp"},
        {"ticket": 113, "position_id": 995, "order_id": 994, "symbol": "XAUUSD_i",
         "type": "buy", "entry": "out", "volume": 0.01, "price": 3700.0,
         "profit": 9.0, "swap": 0.0, "commission": 0.0, "magic": 770101,
         "time": day_ts - 86400 + offset, "comment": "trade-mcp"},   # yesterday
    ]
    monkeypatch.setattr(cl, "_bridge_request", lambda *a, **k: raw)
    monkeypatch.setattr(bc, "probe_ea", lambda *a, **k: {"server_offset_seconds": offset})
    # gold_broker_day imports these names inside the function; patch the modules
    monkeypatch.setattr(cl, "_bridge_request", lambda *a, **k: raw)
    out = read_broker_day_from_file(str(tmp_path), "XAUUSD_i", now, timeout=0.2)
    assert out["status"] == "verified"
    assert out["deals"] == 1                      # only today's Gold deal
    assert out["net_usd"] == -1.9                 # profit + commission
    assert out["rows"][0]["closed_utc"] == "2026-12-11T10:00:00+00:00"
    assert out["server_offset_label"] == "UTC+2"
    assert out["source"] == "file-bridge"


def test_copy_view_collapses_the_bridge_timeout_flood():
    """The Studio copy button must not put 400 identical timeouts on the clipboard.

    The user's log view dumped ~474 ``WARN loop error`` lines and buried the one
    real trade (2026-12-11). Raw text is condensed per outage window; every
    non-noise line keeps its exact text and order, and the file is untouched.
    """
    from trade_mcp import champion_ledger as cl

    noise = [f"[2026-12-11T05:{m:02d}:00Z] WARN loop error: bridge timeout" for m in range(0, 60)]
    lines = noise + [
        "[2026-12-11T08:48:00Z] account ok balance=2400.43",
        "[2026-12-11T09:10:00Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.01 entry=85.43 "
        "stop=86.10 risk=$1.00 ticket=123456",
        "[2026-12-11T11:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-1.90",
    ]
    out = cl.condense_loop_errors(lines)
    assert len(out) == 4                                   # 60 noise lines -> one NOTE
    assert out[0].startswith("[2026-12-11T05:00:00Z .. 2026-12-11T05:59:00Z] NOTE: 60 bridge timeouts")
    assert out[1] == lines[60]                              # untouched, same order
    assert out[2] == lines[61]
    assert out[3] == lines[62]
    assert sum(1 for ln in out if "loop error" in ln) == 0
    # A single noisy line stays verbatim (no information invented).
    single = ["[2026-12-11T12:36:00Z] WARN loop error: bridge timeout"]
    assert cl.condense_loop_errors(single) == single


def test_engine_log_payload_feeds_the_copy_button(tmp_path, monkeypatch):
    """``/api/engine-log`` carries both the raw tail and the condensed copy view."""
    from trade_mcp import broker_clock as bc
    from trade_mcp import studio_app

    log = tmp_path / "champions-offline" / "live_state_btc" / "trader.log"
    log.parent.mkdir(parents=True)
    log.write_text("\n".join(
        ["[2026-12-11T05:28:00Z] WARN loop error: bridge timeout"] * 3
        + ["[2026-12-11T09:10:00Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.01 entry=85.43 "
           "stop=86.10 risk=$1.00 ticket=123456",
           "[2026-12-11T11:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-1.90"]
    ) + "\n")
    monkeypatch.setattr(bc, "resolve_files_dir", lambda *a, **k: "")
    d = studio_app.champion_engine_log(tmp_path, "btc_demo", limit=2000)
    assert d["ok"] and d["symbol"] == "BITCOIN_i"
    assert len(d["lines"]) == 5
    assert len(d["without_loop_errors"]) == 3
    assert d["day"] == "2026-12-11"
    assert any(e["kind"] == "mother_open" for e in d["events"])


def test_log_view_shows_the_current_run_not_yesterday(tmp_path, monkeypatch):
    """The Studio showed 2026-12-10's outage as if it were live (2026-12-11).

    trader.log is appended across starts, so the view must begin at the last
    "new process" marker; if the engine is older than that build, it must say
    so instead of presenting old lines as today.
    """
    from datetime import datetime, timezone
    from trade_mcp import broker_clock as bc
    from trade_mcp import studio_app

    root = tmp_path
    log = root / "champions-offline" / "live_state" / "trader.log"
    log.parent.mkdir(parents=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    old = ["[2026-12-09T18:34:13Z] account ok: login=53291684 DEMO balance=2410.66",
           "[2026-12-10T07:23:46Z] WARN positions() failed: no answer for 'positions'"]
    marker = ("===== new process pid=9999 code=abc1234 2026-12-11 "
              "(if this line is old, the engine is running the previous checkout) =====")
    new = [f"[{today}T13:22:19Z] account ok: login=53291684 DEMO balance=2400.43",
           f"[{today}T13:22:23Z] LIVE on XAUUSD_i (demo). poll=1.0s dry_run=False"]
    log.write_text("\n".join(old + [f"[{today}T13:22:18Z] {marker}"] + new) + "\n")
    monkeypatch.setattr(bc, "resolve_files_dir", lambda *a, **k: "")

    d = studio_app.champion_engine_log(root, "gold_demo", limit=2000)
    assert d["file_lines"] == 5 and d["today_lines"] == 3
    assert d["older_lines_hidden"] == 2 and d["only_older"] is False
    text = "\n".join(d["without_loop_errors"])
    assert "2026-12-10" not in text and "WARN positions() failed" not in text
    assert d["code_running"].startswith("abc1234")

    # engine without the marker and nothing from today: say it is old
    log.write_text("\n".join(old) + "\n")
    d2 = studio_app.champion_engine_log(root, "gold_demo", limit=2000)
    assert d2["only_older"] is True
    assert "2026-12-10" in "\n".join(d2["without_loop_errors"])

    # explicit opt-in still gives the whole file
    d3 = studio_app.champion_engine_log(root, "gold_demo", limit=2000, all_days=True)
    assert d3["scope"] == "all" and d3["today_lines"] == 2


def test_positions_timeout_is_condensed_like_a_loop_error():
    from trade_mcp import champion_ledger as cl
    lines = [f"[2026-12-10T09:0{i}:07Z] WARN positions() failed: no answer for 'positions' "
             "within 20s (no heartbeat from the EA)." for i in range(4)]
    out = cl.condense_loop_errors(lines)
    assert len(out) == 1
    assert out[0].startswith("[2026-12-10T09:00:07Z .. 2026-12-10T09:03:07Z] NOTE: 4 bridge timeouts")


def test_a_keyerror_window_is_not_labelled_a_bridge_timeout():
    """1 100 `KeyError: 'entry_bar'` lines were reported as "bridge timeouts".

    BTC 414621883 (2026-12-15): an adopted position had no `entry_bar`, so every
    M1 bar raised inside children_eval and the collapse stamped the window
    "bridge timeouts (EA not answering)" — the operator was told the EA was down
    for 18 h while the EA was answering fine. The real error text must survive.
    """
    from trade_mcp.champion_ledger import condense_loop_errors, loop_error_kind

    assert loop_error_kind("WARN loop error: KeyError: 'entry_bar'") == "KeyError: 'entry_bar'"
    assert loop_error_kind("WARN loop error: BridgeError: no answer for 'rates' within 20s") \
        == "BridgeError: no answer for 'rates' within 20s"
    base = datetime(2026, 12, 14, 10, 39, 2, tzinfo=timezone.utc)
    lines = [f"[{(base + timedelta(minutes=i)).strftime('%Y-%m-%dT%H:%M:%SZ')}] "
             "WARN loop error: KeyError: 'entry_bar'" for i in range(262)]
    out = condense_loop_errors(lines)
    assert len(out) == 1
    assert "262" in out[0]
    assert "KeyError: 'entry_bar'" in out[0]
    assert "bridge timeout" not in out[0].lower()
    # a real bridge timeout keeps its wording
    bridge = [f"[{(base + timedelta(minutes=i)).strftime('%Y-%m-%dT%H:%M:%SZ')}] "
              "WARN loop error: BridgeError: no answer for 'rates' within 20s"
              for i in range(5)]
    assert "bridge timeouts" in condense_loop_errors(bridge)[0]


def test_champion_trades_reads_the_engines_own_log(tmp_path: Path):
    """Entry -> Exit rows come from trader.log, never from the paper journals.

    The Studio P/L curve and the trade report must show the account that is
    actually trading. A mother that is still open (no CLOSED line) is not a
    closed trade and must not appear.
    """
    d = tmp_path / "champions-offline" / "live_state_btc"
    d.mkdir(parents=True)
    (d / "trader.log").write_text("\n".join([
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828",
        "[2026-12-11T10:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-3.36",
        "[2026-12-11T11:00:00Z] MOTHER H1_DONCHIAN50_LONDON buy vol=0.02 entry=46400.00 "
        "stop=45000.00 risk=$28.0 ticket=413942829",
    ]) + "\n", encoding="utf-8")
    out = cl.champion_trades(tmp_path, "ALL", use_mt5=False)
    assert out["ok"] is True and out["count"] == 1
    tr = out["trades"][0]
    assert tr["symbol"] == "BITCOIN_i" and tr["ticket"] == "413942828"
    assert tr["side"] == "SELL" and tr["entry"] == 46379.88 and tr["pnl_usd"] == -3.36
    assert tr["open_ts"] > 0 and tr["close_ts"] > tr["open_ts"]
    # the still-open mother is not a closed trade
    assert all(t["ticket"] != "413942829" for t in out["trades"])
    # symbol filter
    assert cl.champion_trades(tmp_path, "XAUUSD_i", use_mt5=False)["count"] == 0


def test_mother_opened_before_a_restart_is_still_counted(tmp_path: Path):
    """A restart renames trader.log; the open before it must still be linked.

    2026-12-17: ETH's mother opened 15:01, the engine restarted 17:16, and it
    closed at 00:34. Reading only ``trader.log`` left the close unlinked, so
    ``net_usd`` stayed None and the Studio reported "0 trades, $0.00" while MT5
    had closed three deals for -131.78.
    """
    d = tmp_path / "champions-offline" / "live_state_eth"
    d.mkdir(parents=True)
    (d / "trader-20261216T171604Z.log").write_text(
        "[2026-12-16T15:01:02Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.1 entry=1330.11 "
        "stop=1373.48 risk=$4.34 ticket=415993298\n", encoding="utf-8")
    (d / "trader.log").write_text(
        "[2026-12-16T17:16:04Z] ===== new process pid=1 code=2d04c4e =====\n"
        "[2026-12-17T00:34:52Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-23.22 "
        "won=False reason=stop_loss children=2\n", encoding="utf-8")
    out = cl.champion_trades(tmp_path, "ALL", use_mt5=False)
    assert out["count"] == 1
    tr = out["trades"][0]
    assert tr["symbol"] == "ETHEREUM_i" and tr["ticket"] == "415993298"
    assert tr["pnl_usd"] == -23.22 and tr["close_ts"] > tr["open_ts"]


def test_rotated_log_cache_follows_a_new_close(tmp_path: Path):
    """The parse cache must not hide a close written after the first read."""
    d = tmp_path / "champions-offline" / "live_state_btc"
    d.mkdir(parents=True)
    log = d / "trader.log"
    log.write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828\n", encoding="utf-8")
    assert cl.champion_trades(tmp_path, "ALL", use_mt5=False)["count"] == 0
    log.write_text(log.read_text(encoding="utf-8")
                   + "[2026-12-11T10:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON "
                     "net_after_cost=-3.36\n", encoding="utf-8")
    out = cl.champion_trades(tmp_path, "ALL", use_mt5=False)
    assert out["count"] == 1 and out["trades"][0]["pnl_usd"] == -3.36


def test_champion_closed_roundtrips_uses_the_broker_deals(tmp_path: Path, monkeypatch):
    """One row per closed broker position: the children are real trades too.

    The engine log's MOTHER CLOSED carries only the mother's net (-23.22); the
    broker closed three positions for -131.78. The curve/board must use the
    broker's rows, with deal times shifted from broker-server time to UTC.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import champion_ledger as cl

    eth = tmp_path / "champions-offline" / "live_state_eth"
    eth.mkdir(parents=True)
    (eth / "trader.log").write_text(
        "[2026-12-16T15:01:02Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.1 entry=1330.11 "
        "stop=1373.48 risk=$4.34 ticket=415993298\n"
        "[2026-12-17T00:34:52Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-23.22 "
        "won=False reason=stop_loss children=2\n", encoding="utf-8")
    monkeypatch.setattr(bc, "resolve_files_dir", lambda root: "/tmp/files")
    monkeypatch.setattr(bc, "read_server_offset", lambda files_dir: (7200, "test"))
    deals = {"ok": True, "error": None, "deals": [
        {"symbol": "ETHEREUM_i", "entry": "in", "position_id": "415993298",
         "side": "sell", "volume": 0.1, "price": 1330.11, "net_usd": 0.0, "epoch": 1797440462},
        {"symbol": "ETHEREUM_i", "entry": "out", "position_id": "415993298",
         "side": "buy", "volume": 0.1, "price": 1375.46, "net_usd": -22.68, "epoch": 1797484491},
        {"symbol": "ETHEREUM_i", "entry": "out", "position_id": "416058543",
         "side": "buy", "volume": 0.21, "price": 1375.46, "net_usd": -66.43, "epoch": 1797484491},
    ]}
    monkeypatch.setattr(cl, "champion_closed_deals", lambda root, files_dir, **kw: deals)
    out = cl.champion_closed_roundtrips(tmp_path)
    assert out["source"] == "mt5" and out["count"] == 2
    assert round(sum(r["pnl_usd"] for r in out["trades"]), 2) == -89.11
    mother = next(r for r in out["trades"] if r["ticket"] == "415993298")
    assert mother["symbol"] == "ETHEREUM_i" and mother["side"] == "SELL"
    assert mother["entry"] == 1330.11 and mother["exit"] == 1375.46
    assert mother["open_ts"] == 1797440462 - 7200
    assert mother["close_ts"] == 1797484491 - 7200
    child = next(r for r in out["trades"] if r["ticket"] == "416058543")
    assert child["pnl_usd"] == -66.43


def test_champion_closed_roundtrips_falls_back_to_the_log(tmp_path: Path, monkeypatch):
    """No EA -> the engine log is the honest fallback, and it says so."""
    from trade_mcp import broker_clock as bc
    from trade_mcp import champion_ledger as cl

    monkeypatch.setattr(bc, "resolve_files_dir", lambda root: "")
    d = tmp_path / "champions-offline" / "live_state_btc"
    d.mkdir(parents=True)
    (d / "trader.log").write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828\n"
        "[2026-12-11T10:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-3.36\n",
        encoding="utf-8")
    out = cl.champion_closed_roundtrips(tmp_path)
    assert out["source"] == "engine_log" and out["count"] == 1
    assert out["trades"][0]["pnl_usd"] == -3.36


def test_champion_closed_roundtrips_never_raises(tmp_path: Path, monkeypatch, capsys):
    """A broker-history failure falls back to the log and says so, never to zero."""
    from trade_mcp import broker_clock as bc
    from trade_mcp import champion_ledger as cl

    monkeypatch.setattr(bc, "resolve_files_dir", lambda root: "/tmp/files")

    def _boom(*a, **kw):
        raise RuntimeError("bridge down")

    monkeypatch.setattr(cl, "champion_closed_deals", _boom)
    d = tmp_path / "champions-offline" / "live_state_btc"
    d.mkdir(parents=True)
    (d / "trader.log").write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828\n"
        "[2026-12-11T10:00:00Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-3.36\n",
        encoding="utf-8")
    out = cl.champion_closed_roundtrips(tmp_path)
    assert out["source"] == "engine_log" and out["count"] == 1
    assert "bridge down" in capsys.readouterr().out


def test_champion_closed_deals_runs_the_cached_wrapper(tmp_path: Path, monkeypatch):
    """The cached wrapper itself must run: it uses ``time.monotonic``.

    2026-12-17: ``champion_closed_deals`` called ``time.monotonic`` with no
    module-level ``import time`` (only ``_bridge_request`` imported it locally),
    so every board/hero/bucket read raised NameError and silently fell back to
    the engine log while the ledger tab (which calls ``fetch_mt5_deals``
    directly) showed the broker's real deals.
    """
    from trade_mcp import champion_ledger as cl

    deals = {"ok": True, "error": None, "deals": [
        {"symbol": "ETHEREUM_i", "entry": "out", "position_id": 416058543,
         "net_usd": -66.43, "magic": 770402, "time": 0},
    ]}
    monkeypatch.setattr(cl, "fetch_mt5_deals", lambda *a, **kw: deals)
    d = tmp_path / "champions-offline" / "live_state_eth"
    d.mkdir(parents=True)
    (d / "trader.log").write_text(
        "[2026-12-17T00:34:52Z] MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-23.22\n",
        encoding="utf-8")
    out = cl.champion_closed_deals(tmp_path, "/tmp/files")
    assert out["ok"] and len(out["deals"]) == 1
    # the cache write/read path (the other time.monotonic call) must work too
    again = cl.champion_closed_deals(tmp_path, "/tmp/files")
    assert again["deals"][0]["position_id"] == 416058543
