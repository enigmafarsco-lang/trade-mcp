"""The 24 h shadow/clock audit must answer from data, not from assumptions.

The user's question (2026-12-11): why were some trades only shadow, was the
session/broker clock wrong, and was there any other trade (only Bitcoin moved,
and it had problems).
"""
from datetime import datetime, timedelta, timezone

import pytest

from trade_mcp import champion_ledger as cl


class _PinnedDateTime(datetime):
    """``datetime.now()`` -> the day the fixtures were written for."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 11, 20, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _pin_the_audit_clock(monkeypatch):
    """The fixtures are stamped 2026-12-11 and every window is "last 24 h".

    Run four days later the audit saw an empty window and 13 tests failed on
    nothing. Pin the clock the code reads — the audit's, the broker-clock
    reader's (it measures ``server_epoch - host-utc``) and this module's — so
    the suite tests the audit, not the calendar.
    """
    import sys

    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    monkeypatch.setattr(sa, "datetime", _PinnedDateTime)
    monkeypatch.setattr(bc, "datetime", _PinnedDateTime)
    monkeypatch.setattr(sys.modules[__name__], "datetime", _PinnedDateTime)


def _line(stamp: str, msg: str) -> str:
    return f"[{stamp}] {msg}"


def test_session_bucket_matches_the_live_trader():
    # 15:30 UTC on a winter day = +7 since the 08:00 London open, +2 since NY
    ts = datetime(2026, 12, 11, 15, 30, tzinfo=timezone.utc)
    assert cl.session_bucket(ts, "Europe/London", 8) == 7
    assert cl.session_bucket(ts, "America/New_York", 8) == 2


def test_shadow_only_mother_is_reported_with_its_bucket():
    lines = [
        _line("2026-12-11T14:10:00Z", "MOTHER H1_DONCHIAN50_LONDON sell entry=3720.5 "
              "SKIPPED (bad-hour London) — shadow only, no order sent"),
        _line("2026-12-11T15:05:00Z", "SHADOW MOTHER CLOSED H1_DONCHIAN50_LONDON "
              "net_after_cost=-1.20 won=False (not traded)"),
    ]
    out = cl.audit_log_lines(lines, "XAUUSD_i")
    assert len(out["shadows"]) == 1
    row = out["shadows"][0]
    assert row["why"] == "bad-hour London"
    assert row["bucket"]["London"] == 6        # 14:10 -> six hours after 08:00


def test_a_clock_shift_shows_whether_the_verdict_depends_on_the_clock():
    # 14:10 London => bucket +6 (bad in this layout: [2,4,6,...]); +1h => +7
    # (still bad) and -2h => +4 (still bad) — so no clock shift saves it.
    lines = [_line("2026-12-11T14:10:00Z", "MOTHER H1_DONCHIAN50_LONDON sell "
                  "entry=1 SKIPPED (bad-hour London)")]
    out = cl.audit_log_lines(lines, "XAUUSD_i", shifts_hours=(1, -2))
    assert [m["bucket_after_shift"] for m in out["shift_test"]] == [7, 4]


def test_mother_without_a_ticket_is_flagged_as_shadow():
    lines = [_line("2026-12-11T19:05:00Z", "MOTHER H1_DONCHIAN50_NY sell vol=0.01 "
                  "entry=45980 stop=46310 risk=$9.9 ticket=None")]
    out = cl.audit_log_lines(lines, "BITCOIN_i")
    assert out["shadows"][0]["why"] == "order not placed (empty ticket)"


def test_chain_cooldown_and_spread_are_named():
    lines = [
        _line("2026-12-11T19:05:00Z", "MOTHER A sell entry=1 SKIPPED (3-loss chain cooldown (trigger bar 9))"),
        _line("2026-12-11T19:06:00Z", "MOTHER B buy entry=1 SKIPPED (spread 3.5 > 2.0)"),
    ]
    whys = [s["why"] for s in cl.audit_log_lines(lines, "XAUUSD_i")["shadows"]]
    assert whys == ["chain cooldown (3 losses)", "spread too wide"]


def test_audit_script_compiles_and_exposes_the_three_questions():
    import py_compile
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "champions-offline" / "scripts" / "champions_audit.py"
    py_compile.compile(str(path), doraise=True)
    text = path.read_text()
    assert "def clocks_agree(" in text          # was the clock wrong?
    assert "def deals_report(" in text          # was there any other trade?
    assert "def main(" in text and "--hours" in text
    # the ±1 h / ±2 h re-test lives in the shared audit module now
    shared = (path.parents[2] / "src" / "trade_mcp" / "shadow_audit.py").read_text()
    assert "shifts_hours=(1, 2, -1, -2)" in shared   # is the verdict clock-dependent?
    assert "clocks_agree(" in text and "deals_report(" in text


def test_shadow_audit_answers_all_three_questions(tmp_path, monkeypatch):
    """shadow? clock? other trades? — one payload, from logs + broker."""
    import json
    from trade_mcp import broker_clock as bc
    from trade_mcp import champion_ledger as cl
    from trade_mcp import shadow_audit as sa

    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text("\n".join([
        f"[{day}T09:00:00Z] LIVE on BITCOIN_i (demo). poll=1.0s",
        f"[{day}T13:40:00Z] MOTHER H1_DONCHIAN50_LONDON sell entry=46120.0 "
        "SKIPPED (bad-hour London) — shadow only, no order sent",
        f"[{day}T15:30:00Z] SHADOW MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-8.40",
    ]) + "\n")
    (base / "layout.json").write_text(json.dumps(
        {"bad_buckets": {"London": [2, 4, 6, 7, 9, 10, 11, 13], "NewYork": [-3, -1, 2, 5, 6, 8]}}))
    (base / "state.json").write_text(json.dumps({"loss_streak": 2, "triggers": []}))
    fd = tmp_path / "files"
    (fd / "trade-mcp").mkdir(parents=True)
    now_ts = datetime.now(timezone.utc).timestamp()
    (fd / "trade-mcp" / "status.json").write_text(json.dumps(
        {"version": "1.02", "alive": True, "updated_at": now_ts,
         "utc_epoch": int(now_ts), "server_offset_seconds": 7200}))
    monkeypatch.setattr(bc, "probe_ea", lambda *a, **k: {"server_offset_seconds": 7200,
                                                         "server_offset_label": "UTC+2"})

    def fake_bridge(files_dir, cmd, timeout=8.0, **kw):
        if cmd == "rates":
            # MT5 serves bar times in SERVER time (+2h here): the audit must
            # remove the measured offset before calling a bar stale.
            return {"rates": [{"time": now_ts - 60 + 7200, "open": 1, "high": 1,
                               "low": 1, "close": 1}]}
        if cmd == "history_deals":
            return [{"symbol": "BITCOIN_i", "ticket": 1, "magic": 770301, "entry": "out",
                     "profit": -10.0, "commission": -0.23, "swap": 0.0,
                     "time": int(now_ts) + 7200}]
        return []

    monkeypatch.setattr(cl, "_bridge_request", fake_bridge)
    out = sa.shadow_audit(tmp_path, hours=24, files_dir=str(fd))

    assert out["ok"] is True
    eng = out["engines"]["BITCOIN_i"]
    assert len(eng["shadows"]) == 1 and eng["shadows"][0]["why"] == "bad-hour London"
    assert eng["shadows"][0]["bucket"]["London"] == 5
    assert eng["clock"]["agrees"] is True                    # clock: measured, ok
    assert eng["clock"]["bar_clock_ok"] is True
    assert out["deals"]["status"] == "verified"              # other trades: broker truth
    assert out["deals"]["per_symbol"]["BITCOIN_i"]["deals"] == 1
    assert out["deals"]["per_symbol"]["BITCOIN_i"]["net_usd"] == -10.23
    # the bar arrived in server time; UTC after the offset must be fresh
    assert eng["clock"]["last_bar_age_minutes"] < 5
    assert "server time" in eng["clock"].get("bar_clock_note", "")


def test_audit_reads_the_rotated_logs_too(tmp_path, monkeypatch):
    """A 24 h window spans several logs: the engine archives on every start.

    Reading only trader.log reported "no shadow mothers" while the refused
    mother of the morning sat in trader-<stamp>.log (2026-12-11).
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    inner = (base / "trader-20261211T062000Z.log")
    inner.write_text(
        "[2026-12-11T06:20:00Z] MOTHER H1_DONCHIAN50_LONDON sell entry=46000.0 "
        "SKIPPED (bad-hour London) — shadow only, no order sent\n"
        "[2026-12-11T08:00:00Z] SHADOW MOTHER CLOSED H1_DONCHIAN50_LONDON net_after_cost=-3.10\n")
    (base / "trader.log").write_text("[2026-12-11T12:00:00Z] LIVE on BITCOIN_i (demo). poll=1.0s\n")
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {})

    out = sa.shadow_audit(tmp_path, hours=24, files_dir="")
    eng = out["engines"]["BITCOIN_i"]
    assert len(eng["shadows"]) == 1
    assert eng["shadows"][0]["ts_utc"] == "2026-12-11 06:20:00"
    assert eng["shadows"][0]["bucket"]["London"] == -2   # 06:20 is before the 08:00 open
    assert sorted(eng["log_files"]) == ["trader-20261211T062000Z.log", "trader.log"]


def test_a_server_clock_refusal_is_named_as_such(tmp_path, monkeypatch):
    """The 2026-12-11 defect: the engine judged the session on broker time.

    06:20 UTC is London bucket -2 (never marked bad). The EA stamps deals and
    ticks in server time (UTC+2), so the engine saw bucket 0 — a bad hour —
    and refused a mother that the strategy wanted. The audit must say that
    instead of blaming the strategy.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T06:20:00Z] MOTHER H1_DONCHIAN50_LONDON sell entry=46000.0 "
        "SKIPPED (bad-hour London) — shadow only, no order sent\n"
        "[2026-12-11T06:20:00Z]   session math for H1_DONCHIAN50_LONDON: London bucket=+0 "
        "[session opened 08:00 Europe/London] UTC 06:20 | Tehran 09:50 | local 08:20\n")
    # bucket 0 is bad in this layout, -2 is not
    (base / "layout.json").write_text('{"candles": {"2": 7.0}, '
                                      '"bad_buckets": {"London": [0, 3], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {"server_offset_seconds": 7200})

    out = sa.shadow_audit(tmp_path, hours=24, files_dir=str(tmp_path / "MQL5" / "Files"))
    sh = out["engines"]["BITCOIN_i"]["shadows"][0]
    assert sh["bucket"]["London"] == -2            # the honest UTC bucket
    assert sh["server_clock_bug"] is True
    assert "SERVER-CLOCK BUG" in sh["clock_verdict"]
    assert "+2h" in sh["clock_verdict"]


def test_without_the_session_line_the_audit_says_unknown(tmp_path, monkeypatch):
    """Silence is not a verdict.

    The engine run that refused a mother may predate the build that logs its
    bucket. The honest answer is then "not decidable from this log", not a
    guess about the strategy or about the clock.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T06:20:00Z] MOTHER H1_DONCHIAN50_LONDON sell entry=46000.0 "
        "SKIPPED (bad-hour London) — shadow only, no order sent\n")
    (base / "layout.json").write_text('{"bad_buckets": {"London": [0, 3], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {"server_offset_seconds": 7200})

    sh = sa.shadow_audit(tmp_path, hours=24,
                         files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BITCOIN_i"]["shadows"][0]
    assert sh.get("clock_unknown") is True
    assert "no 'session math' line" in sh["clock_verdict"]
    assert not sh.get("server_clock_bug")


def test_the_engines_own_session_line_proves_the_shift(tmp_path, monkeypatch):
    """Their real logs carry the bucket AND the UTC hour — that is proof.

    A skip writes "session math …: London bucket=+0 … UTC 06:20 …". At 06:20 UTC
    the honest bucket is -2, so a logged +0 can only come from the broker offset
    being applied to a UTC rule. No re-run needed, no guessing.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_brent"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T06:20:00Z] MOTHER H1_DONCHIAN50_LONDON sell entry=85.43 "
        "SKIPPED (bad-hour London) — shadow only, no order sent\n"
        "[2026-12-11T06:20:01Z]   session math for H1_DONCHIAN50_LONDON: London bucket=+0 "
        "[session opened 08:00 Europe/London] UTC 06:20 | Tehran 09:50 | local 06:20\n")
    (base / "layout.json").write_text('{"candles": {"2": 7.0}, "bad_buckets": '
                                      '{"London": [0, 2, 4], "NewYork": []}}')
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {})

    out = sa.shadow_audit(tmp_path, hours=24, files_dir="")
    eng = out["engines"]["BRN_i"]
    assert eng["logged_session_math"]["logged_bucket"] == 0
    assert eng["logged_session_math"]["bucket_from_log_utc"] == -2
    assert eng["logged_session_math"]["shift_hours"] == 2
    sh = eng["shadows"][0]
    assert sh["server_clock_bug"] is True
    assert "proven by the log" in sh["clock_verdict"]


def test_the_logs_card_shows_the_verdict_and_the_offset():
    """A verdict the user can act on: Persian, with the shift named.

    Showing only "±1h -> -1, ±2h -> 0" made the reader do the arithmetic. The
    card now states the cause and the amount, and copies the same words.
    """
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "src" / "trade_mcp" / "web"
            / "studio.html").read_text()
    assert "function verdictFa(" in html
    assert "BUG ساعت سرور" in html
    assert 'id="shadowVerdict"' in html
    assert "server_clock_bug" in html
    # the copy button carries the verdict, not just the buckets
    assert "verdict: ${s.clock_verdict}" in html
    assert "engine's own session line" in html


def test_deals_answer_any_other_trade_not_only_champion_magics(tmp_path, monkeypatch):
    """"Was there any OTHER trade?" includes manual trades and other EAs.

    Filtering the deal history down to the champion magics answered a narrower
    question than the one asked: a manual click (magic 0) was invisible.
    """
    import json

    from trade_mcp import broker_clock as bc
    from trade_mcp import champion_ledger as cl
    from trade_mcp import shadow_audit as sa

    fd = tmp_path / "MQL5" / "Files"
    fd.mkdir(parents=True)
    for sub in ("live_state", "live_state_brent", "live_state_btc", "live_state_eth"):
        (tmp_path / "champions-offline" / sub).mkdir(parents=True)

    now = int(datetime.now(timezone.utc).timestamp()) - 600   # inside the window
    deals = [
        {"ticket": 1, "symbol": "BITCOIN_i", "magic": 770301, "entry": 0, "time": now,
         "profit": -10.23, "commission": 0, "swap": 0},
        {"ticket": 2, "symbol": "XAUUSD_i", "magic": 0, "entry": 0, "time": now,
         "profit": -3.50, "commission": 0, "swap": 0},          # manual
        {"ticket": 3, "symbol": "BITCOIN_i", "magic": 770301, "entry": 0, "time": now,
         "profit": 99.0, "commission": 0, "swap": 0},           # the entry deal
    ]
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {"server_offset_seconds": 0})
    monkeypatch.setattr(cl, "_bridge_request",
                        lambda *a, **k: [dict(d, entry=(0 if d["ticket"] == 3 else 1))
                                         for d in deals])

    out = sa.shadow_audit(tmp_path, hours=24, files_dir=str(fd))
    d = out["deals"]
    assert d["status"] == "verified"
    assert d["per_symbol"]["BITCOIN_i"]["champion_deals"] == 1
    assert d["per_symbol"]["BITCOIN_i"]["deals"] == 1        # entry deal excluded
    assert d["other"]["deals"] == 1
    assert d["other"]["rows"][0]["magic"] == 0
    assert d["other"]["net_usd"] == -3.5


def test_every_clock_in_the_report_uses_one_offset(tmp_path, monkeypatch):
    """The bar line and the deal rows must agree on the offset (2026-12-11).

    The audit subtracted the full measured offset from bars (+2h) but filed the
    deals with the EA's own ``server_offset_seconds`` hint (+1h), so the same
    24 h was reported on two clocks. One report -> one offset.
    """
    import json

    from trade_mcp import champion_ledger as cl
    from trade_mcp import shadow_audit as sa

    fd = tmp_path / "MQL5" / "Files"
    (fd / "trade-mcp").mkdir(parents=True)
    for sub in ("live_state", "live_state_brent", "live_state_btc", "live_state_eth"):
        (tmp_path / "champions-offline" / sub).mkdir(parents=True)
    now = datetime.now(timezone.utc)
    (fd / "trade-mcp" / "status.json").write_text(json.dumps({
        "updated_at": now.timestamp(),
        "server_epoch": now.timestamp() + 7200,      # broker = UTC+2 (the truth)
        "utc_epoch": now.timestamp(),
        "server_offset_seconds": 3600,               # the EA's wrong TimeGMT hint
    }))
    raw = [{"ticket": 1, "symbol": "BITCOIN_i", "magic": 770301, "entry": 1,
            "time": (now.timestamp() + 7200) - 3600, "profit": -1.0,
            "commission": 0, "swap": 0}]
    monkeypatch.setattr(cl, "_bridge_request", lambda *a, **k: raw)

    out = sa.shadow_audit(tmp_path, hours=24, files_dir=str(fd))
    assert out["server_offset_seconds"] == 7200               # server_epoch wins
    assert "server_epoch" in out["server_offset_source"]
    assert out["now"]["srv_offset"] == 7200
    # DEAL_TIME is server time: UTC = server - offset (never a future stamp)
    closed = datetime.fromisoformat(out["deals"]["rows"][0]["closed_utc"])
    assert closed <= now + timedelta(seconds=5)
    assert abs((now - closed).total_seconds() - 3600) < 300


def test_open_positions_answer_the_trades_that_never_closed(tmp_path, monkeypatch):
    """The deal history only shows finished round-trips.

    "There were trades that did not close" cannot be answered from history at
    all: an open position has no closing deal. The audit must list what the EA
    still holds, with its age and whether it is a champion ticket.
    """
    import json

    from trade_mcp import champion_ledger as cl
    from trade_mcp import shadow_audit as sa

    now = datetime.now(timezone.utc).timestamp()
    positions = [
        {"ticket": 9001, "symbol": "BRN_i", "type": "sell", "volume": 0.01,
         "magic": 770201, "price_open": 85.4, "sl": 86.1, "tp": 0.0,
         "profit": -2.1, "comment": "CHM-H1", "time": now - 3 * 3600 + 7200},
        {"ticket": 9002, "symbol": "XAUUSD_i", "type": "buy", "volume": 0.02,
         "magic": 0, "price_open": 3700.0, "sl": 0.0, "tp": 0.0,
         "profit": 1.0, "comment": "", "time": now - 3600 + 7200},
    ]
    monkeypatch.setattr(cl, "_bridge_request",
                        lambda fd, cmd, **k: positions if cmd == "positions" else [])

    fd = tmp_path / "MQL5" / "Files"
    (fd / "trade-mcp").mkdir(parents=True)
    (fd / "trade-mcp" / "status.json").write_text(json.dumps(
        {"updated_at": now, "server_epoch": now + 7200}))
    out = sa.shadow_audit(tmp_path, hours=24, files_dir=str(fd))
    op = out["open_positions"]
    assert op["status"] == "verified"
    assert op["champion_open"] == 1 and op["other_open"] == 1
    first = op["rows"][0]
    assert first["ticket"] == 9001 and first["champion"] is True
    # DEAL/POSITION time is server time: 3 h ago, not 5 h or in the future
    assert abs(first["age_hours"] - 3.0) < 0.2
    assert op["rows"][1]["champion"] is False


def test_a_deal_can_never_be_stamped_in_the_future(tmp_path, monkeypatch):
    """Their run printed a closed deal at 18:23 UTC while the clock said 14:47.

    DEAL_TIME is broker server time; adding the offset instead of subtracting it
    put a closed trade two hours ahead of now.
    """
    import json

    from trade_mcp import champion_ledger as cl
    from trade_mcp import shadow_audit as sa

    fd = tmp_path / "MQL5" / "Files"
    (fd / "trade-mcp").mkdir(parents=True)
    now = datetime.now(timezone.utc)
    (fd / "trade-mcp" / "status.json").write_text(json.dumps({
        "updated_at": now.timestamp(), "server_epoch": now.timestamp() + 7200}))
    raw = [{"ticket": 7, "symbol": "XAUUSD_i", "magic": 0, "entry": 1,
            "time": now.timestamp(), "profit": 13.05, "commission": 0, "swap": 0}]
    monkeypatch.setattr(cl, "_bridge_request", lambda *a, **k: raw)

    out = sa.shadow_audit(tmp_path, hours=24, files_dir=str(fd))
    closed = datetime.fromisoformat(out["deals"]["rows"][0]["closed_utc"])
    assert closed <= now + timedelta(seconds=5)


def test_the_card_shows_trades_that_never_closed():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "src" / "trade_mcp" / "web"
            / "studio.html").read_text()
    assert 'id="auditOpen"' in html
    assert "open_positions" in html
    assert "هنوز باز است" in html


def test_the_spread_evidence_is_read_from_the_skip_line(tmp_path, monkeypatch):
    """Brent (BRN_i) is not gold: the spread cap is per symbol.

    A "bad-hour" label on one symbol while another takes the same signal is only
    explainable with the evidence the engine wrote at that moment — the bucket it
    used and the spread it measured.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_brent"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell entry=85.43 "
        "SKIPPED (bad-hour London) — shadow only, no order sent\n"
        "[2026-12-11T09:01:01Z]   session math for H1_DONCHIAN50_LONDON: London bucket=+1 "
        "[session opened 08:00 Europe/London] UTC 09:01 | Tehran 12:31 | local 09:01\n"
        "[2026-12-11T09:01:01Z]   spread check for H1_DONCHIAN50_LONDON: spread=0.14000 "
        "max_spread=0.0 (does not block)\n")
    # +1 and +3 are bad hours, and so are its ±1/±2 neighbours, so no shift helps
    (base / "layout.json").write_text(
        '{"bad_buckets": {"London": [-1, 0, 1, 2, 3], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {})

    eng = sa.shadow_audit(tmp_path, hours=24,
                          files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BRN_i"]
    assert eng["logged_spread"]["spread"] == 0.14
    assert eng["logged_spread"]["blocks"] is False
    sh = eng["shadows"][0]
    # the logged bucket is the honest one -> the refusal is a real session rule
    assert sh.get("server_clock_bug") is None
    # The verdict must name what actually refused it (the bad hours, on the
    # correct clock) instead of the old, empty "no clock shift leaves them".
    assert sh.get("real_reason") == "layout bad hours"
    assert "this is NOT a clock error" in sh["clock_verdict"]


def test_a_trade_closed_by_a_restart_is_named_not_hidden(tmp_path, monkeypatch):
    """The BTC sell of 09:01Z was not closed by the strategy: a restart did it.

    The log shows `MOTHER … ticket=413942828` and no MOTHER CLOSED, so grepping
    for CLOSED says "still open". The closing line is `flatten (...)` from the
    shutdown path — the audit must join the two and say who ended the trade.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 entry=46379.88 "
        "stop=47816.7703 risk=$28.7378 ticket=413942828\n"
        "[2026-12-11T09:17:01Z] CHILD H1_DONCHIAN50_LONDON candle 15: R=-0.103 <= 0 "
        "-> sequential stop, no more children\n"
        "[2026-12-11T13:01:22Z] flatten (startup clean start) ticket=413942828 -> {\\\"ok\\\": true}\n")
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {})

    eng = sa.shadow_audit(tmp_path, hours=24,
                          files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BITCOIN_i"]
    row = eng["trade_lifecycle"][0]
    assert row["ticket"] == "413942828"
    assert row["closed_utc"] == "2026-12-11 13:01:22"
    assert "startup clean start" in row["closed_by"]
    assert row["still_open_in_log"] is False


def test_a_bucket_logged_in_an_archive_is_not_reported_missing(tmp_path, monkeypatch):
    """Their real layout: trader.log first, archives after, eight of them.

    The refused mother's session line sat in trader-…152900Z.log while
    trader.log only held later lines. The reader walked newest-file-first,
    hit a later stamp, stopped, and reported "the run logged no bucket" for a
    skip whose bucket was right there in the same window — the audit then
    contradicted the "engine's own session line" block it printed two inches
    above (2026-12-11, BITCOIN_i 15:01).
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T15:37:27Z] ===== new process =====\n"
        "[2026-12-11T15:38:00Z] LIVE on BITCOIN_i\n")
    (base / "trader-20261211T152900Z.log").write_text(
        "[2026-12-11T15:01:00Z] MOTHER H1_DONCHIAN50_LONDON sell entry=45646.27 "
        "SKIPPED (bad-hour London) — shadow only, no order sent\n"
        "[2026-12-11T15:01:00Z]   session math for H1_DONCHIAN50_LONDON: London bucket=+7 "
        "[session opened 08:00 Europe/London] UTC 15:01 | Tehran 18:31 | local 15:01\n")
    (base / "layout.json").write_text('{"candles": {"2": 7.0}, '
                                      '"bad_buckets": {"London": [7], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {"server_offset_seconds": 3600})

    sh = sa.shadow_audit(tmp_path, hours=24,
                         files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BITCOIN_i"]["shadows"][0]
    assert not sh.get("clock_unknown"), sh["clock_verdict"]
    # The line WAS found, and because it says +7 — the honest bucket — the
    # verdict names the bad hours instead of blaming a clock error.
    assert sh.get("bucket_logged") == 7
    assert sh.get("real_reason") == "layout bad hours"


def test_the_window_reader_hands_back_lines_in_chronological_order(tmp_path):
    """The audit walks this list forward and stops at an older stamp."""
    from datetime import datetime, timezone
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "live_state_btc"
    base.mkdir()
    (base / "trader.log").write_text("[2026-12-11T23:00:00Z] later, in the live file\n")
    (base / "trader-20261211T120000Z.log").write_text(
        "[2026-12-11T12:00:00Z] earlier, in the archive\n")
    lines, _ = sa._all_lines_since(base, datetime(2026, 12, 11, tzinfo=timezone.utc))
    stamps = [ln[1:20] for ln in lines]
    assert stamps == sorted(stamps)


def test_a_session_line_written_before_the_skip_in_the_same_minute_still_counts(tmp_path, monkeypatch):
    """The engine may print the session math first and the SKIPPED line after.

    That line is before the decision in file order, so the "written after it"
    reader misses it. It is still the engine's own bucket for this minute and
    must be used instead of "the run logged no bucket".
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_brent"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T09:01:00Z]   session math for H1_DONCHIAN50_LONDON: London bucket=+1 "
        "[session opened 08:00 Europe/London] UTC 09:01 | Tehran 12:31 | local 09:01\n"
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON buy entry=85.4 "
        "SKIPPED (bad-hour London)\n")
    (base / "layout.json").write_text('{"bad_buckets": {"London": [1], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {"server_offset_seconds": 7200})

    sh = sa.shadow_audit(tmp_path, hours=24,
                         files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BRN_i"]["shadows"][0]
    assert not sh.get("clock_unknown"), sh["clock_verdict"]
    # 09:01 London is bucket +1 — the logged line agrees, so the verdict is
    # about the bad hours, not about the clock. What matters is that the log's
    # own line was used instead of "the run logged no bucket".
    assert "+1h -> +2" in sh["clock_verdict"]
    assert "engine's own session line" in sh.get("clock_evidence", "")


def _btc_with_line(tmp_path, monkeypatch, extra: str, bad: str, log: str = ""):
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T15:01:00Z] MOTHER H1_DONCHIAN50_LONDON sell entry=45646.27 "
        "SKIPPED (bad-hour London) — shadow only, no order sent\n"
        "[2026-12-11T15:01:00Z]   session math for H1_DONCHIAN50_LONDON: London bucket=+7 "
        "[session opened 08:00 Europe/London] UTC 15:01 | Tehran 18:31 | local 15:01"
        + extra + "\n" + log)
    (base / "layout.json").write_text('{"bad_buckets": {"London": ' + bad + ', "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {"server_offset_seconds": 7200})
    return sa.shadow_audit(tmp_path, hours=24,
                           files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BITCOIN_i"]["shadows"][0]


def test_the_newyork_bucket_is_the_second_opinion_on_the_same_clock(tmp_path, monkeypatch):
    """One line, two sessions: London right and NewYork right means the clock is right."""
    sh = _btc_with_line(tmp_path, monkeypatch,
                        " | NewYork bucket=+2 [session opened 08:00 America/New_York] "
                        "UTC 15:01 | Tehran 18:31 | local 10:01", "[7]")
    assert sh["bucket"]["NewYork"] == 2


def test_a_stale_export_is_not_reported_as_a_verified_clock(tmp_path):
    """"consistent with UTC" for a file written the day before is a non-answer.

    Their audit printed that for BITCOIN_i_m1_2025_2026_fresh.csv: last bar
    2026-12-10 09:33 while the run was at 15:53 the NEXT day. The bar/filename
    test only proves the export was not shifted; it cannot vouch for today's
    clock, and it must say so.
    """
    from trade_mcp import shadow_audit as sa
    d = tmp_path / "Files"
    d.mkdir()
    csv = d / "BITCOIN_i_m1_2025_2026_fresh.csv"
    csv.write_text("2026.12.09 09:00;100;101\n2026.12.10 09:33;100;101\n2026.12.10 09:34;100;101\n")
    import os, time
    old = time.time() - 6 * 3600
    os.utime(csv, (old, old))
    out = sa._csv_clock_check(str(d), "BITCOIN_i")
    assert out["stale"] is True
    assert "CANNOT confirm" in out["verdict"]


def test_the_close_answer_is_numbers_not_a_python_dict(tmp_path, monkeypatch):
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 "
        "entry=45646.27 stop=46000.0 risk=$10.0 ticket=413942828\n"
        "[2026-12-11T10:38:09Z] flatten (startup clean start) ticket=413942828 -> "
        "{'retcode': 10009, 'retcode_text': 'Request executed', 'order': 413989}\n")
    (base / "layout.json").write_text('{"bad_buckets": {"London": [], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {})
    rows = sa.shadow_audit(tmp_path, hours=24,
                           files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BITCOIN_i"]["trade_lifecycle"]
    assert rows and rows[0]["close_retcode"]["retcode"] == 10009
    assert rows[0]["close_retcode"]["order"] == 413989


def test_a_metatrader_two_column_date_time_export_is_read(tmp_path):
    """DATE and TIME are two columns in an MT5 export; reading one found nothing.

    Their BITCOIN_i_m1_2025_2026_fresh.csv happened to parse only because the
    date and time sat in one cell. The usual MT5 shape
    ("2026.12.10,09:33,open,…") returned None and the clock check went silent
    instead of reporting the file's age.
    """
    import os, time
    from trade_mcp import shadow_audit as sa
    d = tmp_path / "Files"
    d.mkdir()
    csv = d / "BITCOIN_i_m1_2025_2026_fresh.csv"
    csv.write_text("2026.12.09,08:00,100,101,99,100,5,0,10\n"
                   "2026.12.10,09:32,100,101,99,100,5,0,10\n"
                   "2026.12.10,09:33,100,101,99,100,5,0,10\n")
    old = time.time() - 6 * 3600
    os.utime(csv, (old, old))
    out = sa._csv_clock_check(str(d), "BITCOIN_i")
    assert out is not None
    assert out["last_bar_as_stamped"] == "2026-12-10 09:33:00"   # normalised


def test_the_close_line_keeps_the_reason_and_drops_the_dict(tmp_path, monkeypatch):
    """'closed by flatten (startup clean start) ticket=… -> {retcode…' is noise."""
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa
    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell vol=0.02 "
        "entry=45646.27 stop=46000.0 risk=$10.0 ticket=413942828\n"
        "[2026-12-11T10:38:09Z] flatten (startup clean start) ticket=413942828 -> "
        "{'retcode': 10009, 'retcode_text': 'Request executed', 'order': 413989}\n")
    (base / "layout.json").write_text('{"bad_buckets": {"London": [], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {})
    row = sa.shadow_audit(tmp_path, hours=24, files_dir=str(tmp_path / "MQL5" / "Files"))[
        "engines"]["BITCOIN_i"]["trade_lifecycle"][0]
    assert row["closed_by"] == "flatten (startup clean start)"
    assert "retcode" not in row["closed_by"]
    assert row["close_retcode"]["retcode"] == 10009


def test_the_unknown_verdict_says_what_is_still_decidable(tmp_path, monkeypatch):
    """BRN_i 09:01 was refused by a run that logged no bucket.

    "not decidable" alone leaves the reader with nothing. Two facts do not need
    that line: whether a clock shift would have avoided the skip, and when the
    engine restarted (which is why the line is missing).
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa
    base = tmp_path / "champions-offline" / "live_state_brent"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T13:50:09Z] ===== new process =====\n"
        "[2026-12-11T15:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell entry=85.2 "
        "SKIPPED (bad-hour London)\n")
    (base / "layout.json").write_text(
        '{"bad_buckets": {"London": [0, 1, 3, 4, 6, 7, 8, 9, 10, 12], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {"server_offset_seconds": 7200})
    sh = sa.shadow_audit(tmp_path, hours=24, files_dir=str(tmp_path / "MQL5" / "Files"))[
        "engines"]["BRN_i"]["shadows"][0]
    assert sh.get("clock_unknown") is True
    assert "NOT DECIDABLE" in sh["clock_verdict"]
    assert "WOULD have avoided this skip" in sh["clock_verdict"]
    assert "restart logged 2026-12-11 13:50:09 UTC" in sh["clock_verdict"]
    assert "predates" in sh["clock_verdict"]


def test_a_silent_engine_is_flagged_not_just_timed(tmp_path):
    """Their audit said LIVE for four engines whose last line was 36 min old.

    "LIVE" is read from a line that may be hours old; a log silent for over
    15 minutes while the market moves is a warning, not a state.
    """
    from trade_mcp import shadow_audit as sa
    from datetime import datetime, timedelta, timezone
    base = tmp_path / "live_state_btc"
    base.mkdir()
    old = (datetime.now(timezone.utc) - timedelta(minutes=36)).strftime("%Y-%m-%dT%H:%M:%SZ")
    st = sa._engine_status(base, [f"[{old}] LIVE on BITCOIN_i dry_run=False"], {},
                           datetime.now(timezone.utc))
    assert st["last_line_age_minutes"] > 15


def test_the_report_says_whether_the_engine_process_exists(tmp_path):
    """LIVE is read from a log line, and a log line outlives the process.

    Their 16:29 audit showed four engines "LIVE" with the last line 36 minutes
    old — either idle, or stopped with only their logs left. /proc answers it
    when it can; when /proc is missing the answer is "cannot tell".
    """
    from trade_mcp import shadow_audit as sa
    alive, why = sa._engine_process_alive(tmp_path / "no_such_state_dir")
    assert alive in (False, None)
    assert why


def test_an_undocumented_skip_gets_the_build_date_that_explains_it(tmp_path, monkeypatch):
    """BRN_i 09:01 has no session line, and `grep -c` proves why.

    Their grep: 0 in every file up to 13:50, 1+ after 14:47. The line was added
    on 2026-12-11 13:59 UTC (de25edd), so the 09:01 skip ran on an older build —
    an answer, not a shrug. A skip AFTER the first line in the window could not
    be undocumented, and must not be excused the same way.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa
    base = tmp_path / "champions-offline" / "live_state_brent"
    base.mkdir(parents=True)
    (base / "trader.log").write_text(
        "[2026-12-11T09:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell entry=85.2 "
        "SKIPPED (bad-hour London)\n"
        "[2026-12-11T15:01:01Z]   session math for H1_DONCHIAN50_LONDON: London bucket=+7 "
        "[session opened 08:00 Europe/London] UTC 15:01\n"
        "[2026-12-11T15:01:01Z] MOTHER H1_DONCHIAN50_LONDON sell entry=85.9 "
        "SKIPPED (bad-hour London)\n")
    (base / "layout.json").write_text(
        '{"bad_buckets": {"London": [0, 1, 3, 4, 6, 7, 8, 9, 10, 12], "NewYork": []}}')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    monkeypatch.setattr(bc, "read_status", lambda *a, **k: {"server_offset_seconds": 7200})
    shadows = sa.shadow_audit(tmp_path, hours=24, symbol="BRN_i",
                              files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BRN_i"]["shadows"]
    early = [s for s in shadows if s["ts_utc"].endswith("09:01:01")][0]
    assert "build older than that" in early["clock_verdict"]
    assert "2026-12-11 13:59" in early["clock_verdict"]
    late = [s for s in shadows if s["ts_utc"].endswith("15:01:01")][0]
    assert not late.get("clock_unknown")


def test_the_layouts_tradeable_hours_are_stated(tmp_path):
    """"mothers opened=0" needs an answer, not a mood.

    XAUUSD_i produced no order all day with a layout whose bad hours cover most
    of the day. The audit now says which hours can pass the filter in the next
    24 h, using the engine's own session open (08:00 London, read from the
    trader, not guessed).
    """
    from trade_mcp import shadow_audit as sa
    assert sa._engine_session_rule() == (8, 0)
    wide = sa._open_hours({"bad_buckets": {"London": [0, 4, 5, 7, 8, 9, 10, 12, 13],
                                           "NewYork": []}})
    none = sa._open_hours({"bad_buckets": {"London": list(range(-24, 25)),
                                           "NewYork": list(range(-24, 25))}})
    assert 0 < wide["hours_allowed"] < 24
    assert none["hours_allowed"] == 0
    assert all(h.endswith("Z") for h in wide["next_allowed_utc"])


def test_a_stale_file_says_how_to_fix_it(tmp_path):
    """A warning without the next step is noise.

    The exporter is a script the operator runs in MT5
    (ExportSymbolsM1.mq5, InpServerOffsetHours=2), and the engine then needs
    --refresh-layout. Naming both is the difference between a report and a task.
    """
    import os, time
    from trade_mcp import shadow_audit as sa
    d = tmp_path / "Files"
    d.mkdir()
    csv = d / "BRN_i_m1_2024_2026_fresh.csv"
    csv.write_text("2026.12.09,08:00,1,1,1,1,5,0,10\n2026.12.10,07:25,1,1,1,1,5,0,10\n")
    old = time.time() - 20 * 3600
    os.utime(csv, (old, old))
    out = sa._csv_clock_check(str(d), "BRN_i")
    assert out["stale"] is True
    assert "scripts/setup_mql5" in out["verdict"]      # one command, not a menu path
    assert "ExportSymbolsM1" in out["verdict"]
    assert "--refresh-layout" in out["verdict"]
