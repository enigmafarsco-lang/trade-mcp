"""Champion trade ledger: parses the engines' trader.log files (real line formats)."""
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
