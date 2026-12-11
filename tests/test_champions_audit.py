"""The 24 h shadow/clock audit must answer from data, not from assumptions.

The user's question (2026-12-11): why were some trades only shadow, was the
session/broker clock wrong, and was there any other trade (only Bitcoin moved,
and it had problems).
"""
from datetime import datetime, timezone

from trade_mcp import champion_ledger as cl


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
    assert "shifts_hours=(1, 2, -1, -2)" in text   # is the verdict clock-dependent?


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
            return {"rates": [{"time": now_ts - 60, "open": 1, "high": 1, "low": 1, "close": 1}]}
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
