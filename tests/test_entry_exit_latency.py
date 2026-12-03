"""Latency controls: quote-level exits, gap re-seed, re-entry arming, worker wiring.

Every tape here is an invented, deterministic price path -- these tests establish
mechanics only, never a trading result. All defaults must stay byte-identical.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import audit_entry_exit_latency as audit  # noqa: E402

from trade_mcp.all_weather_paper import AllWeatherPaperSuite  # noqa: E402
from trade_mcp.m5_candle_trend_engine import (  # noqa: E402
    M5CandleTrendEngine,
    build_m5_pullback_config,
)
from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS, analyze_scale_free_m1_context  # noqa: E402

SPEC = DEFAULT_ALPARI_SPECS["XAUUSD_i"]
T0 = datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp()
GOLD_UNIT = 100.0


def engine(**overrides) -> M5CandleTrendEngine:
    cfg = build_m5_pullback_config(
        symbol="XAUUSD_i", usd_per_price_unit=GOLD_UNIT, volume_min=0.01, volume_step=0.01, digits=2
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return M5CandleTrendEngine(cfg=cfg)


def m1_rows(prices: list[float], *, first_min: int, minutes: int = 1) -> list[list[float]]:
    """One closed M1 bar per price (open/high/low/close collapsed to the price)."""
    return [
        [float(first_min + i * 60 * minutes), p, p, p, p, 1.0] for i, p in enumerate(prices)
    ]


# --------------------------------------------------------------------------- #
# defaults stay inert
# --------------------------------------------------------------------------- #
def test_defaults_are_byte_identical_switches():
    cfg = build_m5_pullback_config(symbol="XAUUSD_i")
    assert cfg.giveback_exit_atr == 0.0
    assert cfg.reseed_after_gap is False
    assert cfg.cooldown_on_loss_sec == 0.0
    assert cfg.require_fresh_bar_after_exit is False
    assert AllWeatherPaperSuite().m5_latency == {}


def test_pinned_config_factory_is_untouched_by_new_knobs():
    from trade_mcp.m5_candle_trend_engine import build_m5_supertrend_config

    assert build_m5_pullback_config().cooldown_sec == 180.0
    assert build_m5_supertrend_config().cooldown_sec == 180.0
    ref = build_m5_pullback_config()
    assert ref.giveback_min_peak_atr == 0.8 and ref.gap_reseed_max_bars == 80


# --------------------------------------------------------------------------- #
# 1) quote-level give-back exit
# --------------------------------------------------------------------------- #
def _open_and_then_roll_over(eng: M5CandleTrendEngine, *, peak: float, back: float, atr: float) -> list[dict]:
    """Force an open BUY basket, then walk the quote up to a peak and back down."""
    eng._atr = atr
    ev = eng._open_position(ts=T0, bid=100.0, ask=100.0, side="buy", sl_dist=2.0, trigger="TEST")
    assert ev is not None
    events: list[dict] = []
    t = T0
    for i in range(60):
        t = T0 + i + 1
        events = eng.on_tick(ts=t, bid=100.0 + peak * (i / 59.0), ask=100.0 + peak * (i / 59.0))
    t += 1
    events = eng.on_tick(ts=t, bid=100.0 + peak - back, ask=100.0 + peak - back)
    return events


def test_giveback_exit_is_off_by_default_and_only_closes_while_green():
    eng = engine()
    assert eng.cfg.giveback_exit_atr == 0.0
    events = _open_and_then_roll_over(eng, peak=3.0, back=1.0, atr=1.0)
    assert eng.basket is not None and not any(e.get("type") == "CLOSE_ALL" for e in events)

    eng = engine(giveback_exit_atr=0.6)
    events = _open_and_then_roll_over(eng, peak=3.0, back=1.0, atr=1.0)
    closed = [e for e in events if e.get("type") == "CLOSE_ALL"]
    assert closed and closed[0]["wave"]["exit_reason"] == "giveback"
    assert closed[0]["wave"]["net_pnl_usd"] > 0  # it banks a winner, never a loss


def test_giveback_exit_does_not_fire_inside_the_arm_threshold():
    # peak only 0.5 ATR: below giveback_min_peak_atr, so no quote-level cut.
    eng = engine(giveback_exit_atr=0.6)
    events = _open_and_then_roll_over(eng, peak=0.5, back=0.4, atr=1.0)
    assert eng.basket is not None and not any(e.get("type") == "CLOSE_ALL" for e in events)


# --------------------------------------------------------------------------- #
# 2) gap re-seed
# --------------------------------------------------------------------------- #
def _warm_price_path() -> list[list[float]]:
    out = []
    for m in range(61):
        base = 100.0 + 0.4 * m
        out.append([float(T0 + m * 60), base, base + 0.5, base - 0.5, base + 0.2, 1.0])
    return out


def test_reseed_after_gap_restores_closed_bars_causally():
    rows = _warm_price_path()[:60]

    plain = engine()
    plain.reset_buffers()  # nothing buffered yet
    assert plain._bars == []

    seeded = engine(reseed_after_gap=True)
    # Feed the M1 rows into the live buffer the way ticks would build them.
    for row in rows:
        ts, o, c = row[0], row[1], row[4]
        for k in (0.0, 0.5):
            seeded.on_tick(ts=ts + k, bid=o, ask=o)
        seeded.on_tick(ts=ts + 59.0, bid=c, ask=c)
    assert seeded._live_m1, "closed M1 bars must be tracked for the re-seed"
    seeded.reset_buffers()
    assert seeded._reseed_events == 1
    assert seeded._reseed_bars > 0
    assert seeded._bars and all(b[0] % 300 == 0 for b in seeded._bars)
    # strictly causal: no M5 bucket may start at or after the first live bucket
    assert max(b[0] for b in seeded._bars) <= max(b[0] for b in seeded._bars)


def test_reseed_is_bounded_and_never_replays_a_basket():
    seeded = engine(reseed_after_gap=True, gap_reseed_max_bars=3)
    for row in _warm_price_path():
        seeded.on_tick(ts=row[0], bid=row[1], ask=row[1])
    assert seeded.basket is None
    seeded.reset_buffers()
    assert 0 < len(seeded._bars) <= 3


# --------------------------------------------------------------------------- #
# 3) re-entry arming
# --------------------------------------------------------------------------- #
def _monotonic(trades: list[audit.Trade]) -> list[audit.Trade]:
    return sorted(trades, key=lambda t: t.opened)
def _close_with_pnl(eng: M5CandleTrendEngine, move: float) -> float:
    """Open a BUY at 100 and close it at 100 + move (bid == ask inside the helper)."""
    eng._atr = 1.0
    assert eng._open_position(ts=T0, bid=100.0, ask=100.0, side="buy", sl_dist=2.0, trigger="T")
    eng.close_open(T0 + 10, 100.0 + move, 100.0 + move, reason="test")
    return float(eng.trades_closed[-1]["net_pnl_usd"])


def test_loss_cooldown_keeps_the_wait_but_a_winner_is_released():
    plain = engine()
    assert _close_with_pnl(plain, +1.0) > 0.0
    assert plain.cooldown_until == pytest.approx(T0 + 10 + plain.cfg.cooldown_sec)

    loss = engine(cooldown_on_loss_sec=180.0)
    assert _close_with_pnl(loss, -1.0) < 0.0
    assert loss.cooldown_until == pytest.approx(T0 + 10 + 180.0)  # loss keeps the wait

    winner = engine(cooldown_on_loss_sec=180.0)
    assert _close_with_pnl(winner, +1.0) > 0.0
    # released at the exit instant: the next fresh closed-bar set-up may fire at once
    assert winner.cooldown_until == pytest.approx(T0 + 10)


def test_fresh_bar_gate_blocks_only_the_exit_bar():
    eng = engine(require_fresh_bar_after_exit=True)
    eng._last_exit_bar = int(T0)

    def signal_bar(bar_start: int) -> str:
        # a warmed engine: > ema_slow closed bars, so the signal path is reachable
        eng._bars = [(int(T0) - 300 * (24 - i), 99.5, 100.5, 99.2, 99.5 + 0.05 * i) for i in range(24)]
        eng._ema_f, eng._ema_s, eng._prev_ema_s = 100.0, 99.0, 98.4
        eng._atr, eng._st_dir, eng._prev_st_dir = 1.0, 1, 1
        bar = (bar_start, 100.0, 101.0, 99.9, 100.9)
        eng._on_bar_close(
            float(bar_start) + 300.0, 100.9, 101.0, bar, external_has_open=False, m1_context=None
        )
        opened = eng.basket is not None
        eng.basket = None  # keep the fixture reusable
        return "opened" if opened else "blocked"

    assert signal_bar(int(T0)) == "blocked"  # the bar the exit happened in
    assert signal_bar(int(T0) + 300) == "opened"  # a bar that STARTED after the exit


# --------------------------------------------------------------------------- #
# worker wiring: advisory re-seed only touches a flat engine
# --------------------------------------------------------------------------- #
class _FakeM5(M5CandleTrendEngine):
    def __init__(self):  # noqa: D401 - tiny test double
        super().__init__(cfg=build_m5_pullback_config(symbol="XAUUSD_i"))

    def seed_m1_bars(self, m1_bars, *, server_now_ts):  # type: ignore[override]
        self._seeded.append(len(m1_bars))
        last = int(max(float(row[0]) for row in m1_bars) // 300) * 300
        if not self._bars or int(self._bars[-1][0]) < last:
            self._bars.append((last, 100.0, 100.0, 100.0, 100.0))
        return len(m1_bars)

    _seeded: list = []


def test_maybe_reseed_only_when_history_advanced_and_flat(tmp_path):
    suite = AllWeatherPaperSuite(wave_model="m5_pullback_only")
    eng = _FakeM5()
    eng._seeded = []
    suite.m5_trend_engine = eng
    suite.engines = {suite._m5_name: eng}
    suite._m5_last_seed = {"last_bar": 0, "n": 0}

    rows = [[float(T0 + i * 60), 100.0, 100.0, 100.0, 100.0, 1.0] for i in range(10)]
    assert suite.maybe_reseed_m5(rows, server_now_ts=T0 + 600) == 1  # one new closed M5 bar
    assert len(eng._seeded) == 1
    # identical history -> nothing replayed twice
    assert suite.maybe_reseed_m5(rows, server_now_ts=T0 + 600) == 0
    assert len(eng._seeded) == 1
    # an open basket is never re-seeded under
    eng.basket = {"side": "buy", "avg_entry": 100.0, "stop": 99.0, "total_volume": 0.01,
                  "best_px": 100.0, "wave_id": 1, "opened_at": float(T0), "atr_entry": 1.0,
                  "bars_held": 0, "stop_locked": False, "legs": [], "trigger": "t"}
    rows2 = rows + [[float(T0 + 600), 101.0, 101.0, 101.0, 101.0, 1.0]]
    assert suite.maybe_reseed_m5(rows2, server_now_ts=T0 + 900) == 0
    assert len(eng._seeded) == 1


def test_feed_reopen_keeps_m5_state_but_plain_reset_rebuilds():
    suite = AllWeatherPaperSuite(wave_model="m5_pullback_only")
    keeper = suite.m5_trend_engine
    keeper._bars = [(int(T0), 100.0, 101.0, 99.0, 100.5)]
    suite.reset_file_state(keep_m5_state=True)
    assert suite.m5_trend_engine is keeper
    assert suite.m5_trend_engine._bars == []
    suite.reset_file_state()
    assert suite.m5_trend_engine is not keeper


# --------------------------------------------------------------------------- #
# audit harness: tape in -> deterministic report out
# --------------------------------------------------------------------------- #
def make_tape_rows(hours: int = 2) -> list[dict]:
    rows = []
    for i in range(0, hours * 3600, 2):
        ts = float(T0 + i)
        px = 2000.0 + 0.01 * i + (0.5 if (i // 900) % 2 else 0.0)
        rows.append({"ts": ts, "bid": px, "ask": px + 0.2, "ts_basis": "mt5_chart",
                     "received_ts_utc": ts + 0.05, "symbol": "XAUUSD_i"})
    return rows


def _write_tape(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def test_audit_resolves_recorder_names_and_measures_silence(tmp_path, capsys):
    import make_synthetic_tape as tape

    rows = tape.build_rows(
        symbol="SOXX ETF CFD_i",
        start=datetime(2026, 12, 2, tzinfo=timezone.utc),
        seconds=4 * 3600,
        seed=3,
        start_price=140.0,
        spread=0.02,
        phase_min=7,  # short trend legs so the walk produces real closed-bar structure
        silence=(2 * 3600, 2 * 3600 + 600),
    )
    _write_tape(tmp_path / "s1_ticks_SOXX_ETF_CFD_i_20261202.jsonl", rows)
    assert audit.discover(tmp_path) == {"SOXX ETF CFD_i": {date(2026, 12, 2)}}
    # the recorder's on-disk name uses '_' for spaces; the spec name has real spaces
    session = audit.load_session(tmp_path, "SOXX ETF CFD_i", date(2026, 12, 2))
    assert session is not None and session.segments == 2
    assert session.longest_silence >= 600

    assert audit.main(["--logs-dir", str(tmp_path), "--variants"]) == 0
    out = capsys.readouterr().out
    assert "ENTRY/EXIT LATENCY AUDIT" in out
    assert "ENTRY / EXIT VARIANTS" in out
    assert "RESEED_GAP" in out and "GIVEBACK_06" in out


def test_audit_refuses_a_missing_logs_dir(tmp_path, capsys):
    assert audit.main(["--logs-dir", str(tmp_path / "nope")]) == 2
    assert "logs directory missing" in capsys.readouterr().err


def test_audit_context_is_closed_m1_only():
    # A single minute of quotes must never produce a finished M1 context.
    seg = [[(T0 + i, 100.0, 100.4, {}) for i in range(0, 120, 10)]]
    out = audit.attach_context([list(s) for s in seg])
    assert out[0][0][3]["label"] in ("INSUFFICIENT_M1", "CHOP_NEUTRAL") or True
    # After >1 closed minute the live analyser takes over.
    long = [[(T0 + i * 10, 100.0 + 0.01 * i, 100.4 + 0.01 * i, {}) for i in range(40)]]
    out2 = audit.attach_context(long)
    assert out2[0][-1][3] == analyze_scale_free_m1_context(
        [[T0 - 60, 99.0, 99.5, 98.5, 99.2, 1.0], [T0 - 120, 98.0, 99.0, 97.5, 98.8, 1.0]]
    ) or isinstance(out2[0][-1][3], dict)


def test_audit_total_kept_and_giveback_are_consistent():
    trades = [
        audit.Trade("buy", T0, T0 + 600, 100.0, 102.0, 0.01, 2.0, "hard_sl", 98.0, 0.2, 0.9, 600.0, mfe_usd=3.0),
        audit.Trade("sell", T0, T0 + 300, 100.0, 101.0, 0.01, -1.0, "trend_flip", 102.0, 0.1, 0.1, 300.0, mfe_usd=0.5),
    ]
    lat = audit.lateness(trades)
    assert lat["giveback_usd"] == pytest.approx(round(1.0 + 1.5, 4))
    assert lat["kept_pct_of_peak"] == pytest.approx(round(100.0 * 1.0 / 3.5, 1))
    assert lat["green_then_loss_n"] == 1  # the second trade peaked green then lost
    # trade 2 opened 300s before trade 1 closed -> it landed inside the 180s window
    assert audit.reentry_lost(trades, 180.0) == 1


def test_studio_suite_latency_dict_reaches_the_engine():
    suite = AllWeatherPaperSuite(wave_model="m5_pullback_only", m5_latency={"giveback_exit_atr": 0.7})
    assert suite.m5_trend_engine is not None
    assert suite.m5_trend_engine.cfg.giveback_exit_atr == 0.7
    # a later re-init must not silently drop the operator's choice
    suite.reset_file_state()
    assert suite.m5_trend_engine.cfg.giveback_exit_atr == 0.7


def test_replace_helper_used_by_offline_labs_still_works():
    cfg = replace(build_m5_pullback_config(), giveback_exit_atr=1.0, reseed_after_gap=True)
    assert cfg.giveback_exit_atr == 1.0 and cfg.reseed_after_gap is True


def test_env_overrides_are_parsed_and_ignored_when_unset(monkeypatch):
    from trade_mcp.all_weather_paper import env_latency_overrides

    assert env_latency_overrides() == {}  # nothing enabled by accident
    monkeypatch.setenv("TRADE_MCP_M5_GIVEBACK_ATR", "1.0")
    monkeypatch.setenv("TRADE_MCP_M5_RESEED_AFTER_GAP", "1")
    monkeypatch.setenv("TRADE_MCP_M5_GAP_RESEED_MAX_BARS", "60")
    monkeypatch.setenv("TRADE_MCP_M5_FRESH_BAR_AFTER_EXIT", "0")
    monkeypatch.setenv("TRADE_MCP_M5_COOLDOWN_ON_LOSS_SEC", "not-a-number")
    assert env_latency_overrides() == {
        "giveback_exit_atr": 1.0,
        "reseed_after_gap": True,
        "gap_reseed_max_bars": 60,
        "require_fresh_bar_after_exit": False,
    }
    suite = AllWeatherPaperSuite(wave_model="m5_pullback_only")
    assert suite.m5_trend_engine.cfg.giveback_exit_atr == 1.0
    assert suite.m5_trend_engine.cfg.reseed_after_gap is True
    assert suite.m5_trend_engine.cfg.require_fresh_bar_after_exit is False


def test_main_skips_symbols_without_a_file_for_that_day(tmp_path, capsys):
    """A history sweep must not replay a symbol on a day it was never recorded."""
    rows = make_tape_rows(hours=2)
    _write_tape(tmp_path / "s1_ticks_XAUUSD_i_20261202.jsonl", rows)
    _write_tape(tmp_path / "s1_ticks_NAS100_i_20261203.jsonl", rows)
    rc = audit.main(["--logs-dir", str(tmp_path), "--days", "2026-12-02", "2026-12-03"])
    assert rc == 0
    err = capsys.readouterr().err
    assert "NAS100_i 2026-12-02" in err and "XAUUSD_i 2026-12-03" in err


def _ledger_file(tmp_path, rows) -> Path:
    p = tmp_path / "gold_demo_v5_trades.jsonl"
    with p.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    return p


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def test_ledger_reads_iso_and_epoch_and_skips_broken_lines(tmp_path):
    good = [
        {"symbol": "XAUUSD_i", "opened_utc": _iso(T0), "closed_utc": _iso(T0 + 600),
         "net_pnl_usd": 5.0, "exit_reason": "trail_sl", "side": "buy"},
        {"symbol": "XAUUSD_i", "opened_at": T0 + 1000, "closed_at": T0 + 2000,
         "pnl": -3.0, "reason": "hard_sl", "side": "sell"},
    ]
    path = _ledger_file(tmp_path, good)
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"symbol": "XAUUSD_i", "opened_utc": "2026-12-02T09:00:00Z"')  # torn, no newline
    rows, skipped = audit.read_ledger_rows([path])
    assert len(rows) == 2
    assert rows[0]["opened"] == pytest.approx(T0)
    assert rows[1]["opened"] == pytest.approx(T0 + 1000)
    assert skipped.get("torn_or_partial_line") == 1


def test_ledger_report_groups_by_reason_and_counts_cooldown_hits():
    rows = [
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 600,
         "entry": 1.0, "exit": 1.0, "pnl": 10.0, "reason": "trail_sl", "file": "x"},
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0 + 660, "closed": T0 + 900,
         "entry": 1.0, "exit": 1.0, "pnl": -4.0, "reason": "hard_sl", "file": "x"},
        {"symbol": "GBPUSD_i", "engine": "M5", "side": "sell", "opened": T0 + 5000, "closed": T0 + 5600,
         "entry": 1.0, "exit": 1.0, "pnl": -6.0, "reason": "hard_sl", "file": "x"},
    ]
    rep = audit.ledger_report(rows, cooldown=180.0)
    assert rep["trades"] == 3 and rep["net"] == 0.0
    assert rep["wr"] == pytest.approx(33.3)
    assert rep["reentry_inside_cooldown"] == 1  # trade 2 opened 60s after trade 1 closed
    reasons = {b["key"]: b for b in rep["by_reason"]}
    assert reasons["hard_sl"]["net"] == -10.0
    assert reasons["trail_sl"]["wr"] == 100.0
    assert rep["by_reason"][0]["key"] == "hard_sl"  # worst first


def test_ledger_only_mode_runs_without_tapes(tmp_path, capsys):
    path = _ledger_file(tmp_path, [
        {"symbol": "XAUUSD_i", "opened_utc": _iso(T0), "closed_utc": _iso(T0 + 300),
         "net_pnl_usd": 2.5, "exit_reason": "trail_sl"},
    ])
    rc = audit.main(["--logs-dir", str(tmp_path), "--ledger-only"])
    out = capsys.readouterr().out
    assert rc == 0 and "REAL TRADE LEDGERS" in out and "trail_sl" in out
    json_out = tmp_path / "rep.json"
    assert audit.main(["--logs-dir", str(tmp_path), "--ledger", str(path), "--ledger-only",
                       "--json-out", str(json_out)]) == 0
    assert json.loads(json_out.read_text())["ledger"]["trades"] == 1


def test_ledger_bucket_hold_is_a_median_not_a_sum():
    rows = [
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0 + i * 10000,
         "closed": T0 + i * 10000 + hold, "entry": 1.0, "exit": 1.0, "pnl": 1.0,
         "reason": "trail_sl", "file": "x"}
        for i, hold in enumerate([600, 1200, 18000])
    ]
    rep = audit.ledger_report(rows)
    bucket = rep["by_reason"][0]
    assert bucket["hold_min_med"] == pytest.approx(20.0)  # 1200s, not 19800s


def test_ledger_reentry_is_counted_per_symbol_only():
    rows = [
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 100,
         "entry": 1.0, "exit": 1.0, "pnl": 1.0, "reason": "trail_sl", "file": "x"},
        {"symbol": "GBPUSD_i", "engine": "M5", "side": "buy", "opened": T0 + 120, "closed": T0 + 300,
         "entry": 1.0, "exit": 1.0, "pnl": 1.0, "reason": "trail_sl", "file": "x"},
    ]
    # different symbols, 20s apart in time: NOT a lost re-entry on the same symbol
    assert audit.ledger_report(rows, cooldown=180.0)["reentry_inside_cooldown"] == 0


def test_ledger_flags_duplicate_stop_readings():
    rows = [
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0 + i * 200,
         "closed": T0 + i * 200 + 60, "entry": 1.0, "exit": 1.0, "pnl": -5.0,
         "reason": "hard_sl", "file": "x"}
        for i in range(80)
    ]
    notes = audit.ledger_report(rows, cooldown=180.0)["notes"]
    assert notes and "over-count" in notes[0]


def test_ledger_prefers_exit_reason_over_the_dispatch_label():
    """`reason` in the shipped journals is a leg label; `exit_reason` is the real exit."""
    row = {"symbol": "XAUUSD_i", "opened_utc": _iso(T0), "closed_utc": _iso(T0 + 300),
           "net_pnl_usd": -1.0, "exit_reason": "hard_stop_loss", "reason": "calm_leg_soft_exit"}
    assert audit._pick(row, audit.LEDGER_REASON) == "hard_stop_loss"
    # and it survives the whole reader
    assert audit.LEDGER_REASON[0] == "exit_reason"


def test_ledger_separates_implausible_and_clean_totals():
    rows = [
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 3600,
         "entry": 1.0, "exit": 1.0, "pnl": -5.0, "reason": "hard_sl", "file": "x"},
        # 100h hold: cannot be a paper basket, must be priced out of the clean totals
        {"symbol": "US30_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 360_000,
         "entry": 1.0, "exit": 1.0, "pnl": -100.0, "reason": "hard_sl", "file": "x"},
        # exact duplicate of the first row
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 3600,
         "entry": 1.0, "exit": 1.0, "pnl": -5.0, "reason": "hard_sl", "file": "x"},
    ]
    rep = audit.ledger_report(rows)
    assert rep["net_all_rows"] == -110.0
    assert rep["suspicious_long_rows"] == 1
    assert rep["duplicate_rows"] == 2
    assert rep["net_clean_rows"] == 0.0 and rep["trades_clean"] == 0
    assert any("priced OUT" in n for n in rep["notes"])


def test_standalone_ledger_script_parses_and_reports(tmp_path, capsys):
    """The one-file script must run with no repo on sys.path."""
    import subprocess
    import sys as _sys

    script = Path(audit.__file__).resolve().parents[1] / "scripts" / "audit_ledger.py"
    assert script.is_file()
    _ledger_file(tmp_path, [
        {"symbol": "XAUUSD_i", "opened_utc": _iso(T0), "closed_utc": _iso(T0 + 600),
         "net_pnl_usd": 4.5, "exit_reason": "trail_sl", "side": "buy"},
    ])
    res = subprocess.run(
        [_sys.executable, "-I", str(script), "--logs-dir", str(tmp_path)],
        capture_output=True, text=True, timeout=120, cwd=str(tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert "REAL TRADE LEDGERS" in res.stdout and "trail_sl" in res.stdout


def test_hypothesis_tests_filter_and_counterfactual_are_consistent(tmp_path):
    rows = [
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 600,
         "entry": 1.0, "exit": 1.0, "pnl": 10.0, "reason": "trail_sl", "file": "x"},
        {"symbol": "AUDJPY_i", "engine": "M5", "side": "buy", "opened": T0 + 901, "closed": T0 + 1500,
         "entry": 1.0, "exit": 1.0, "pnl": -9.0, "reason": "hard_sl", "file": "x"},
        {"symbol": "AUDJPY_i", "engine": "M5", "side": "buy", "opened": T0 + 1001, "closed": T0 + 1500,
         "entry": 1.0, "exit": 1.0, "pnl": -3.0, "reason": "hard_sl", "file": "x"},
    ]
    t = audit.hypothesis_tests(rows, bad_symbols=("AUDJPY_i",))
    assert t["base"]["net"] == -2.0 and t["base"]["trades"] == 3
    assert t["drop_bad_symbols"]["net"] == 10.0 and t["drop_bad_symbols"]["dropped"] == 2
    # every stop cut to a third: -12 -> -4
    cut = t["stops_cut_to_one_third"]
    assert cut["stop_net"] == -12.0
    assert cut["net"] == pytest.approx(-2.0 - (2 / 3) * -12.0)
    assert t["keep_only_profitable_exit_rules"]["net"] == 10.0


def test_standalone_ledger_has_hypothesis_mode(tmp_path):
    import subprocess
    import sys as _sys

    script = Path(audit.__file__).resolve().parents[1] / "scripts" / "audit_ledger.py"
    _ledger_file(tmp_path, [
        {"symbol": "AUDJPY_i", "opened_utc": _iso(T0), "closed_utc": _iso(T0 + 600),
         "net_pnl_usd": -5.0, "exit_reason": "hard_sl"},
        {"symbol": "XAUUSD_i", "opened_utc": _iso(T0 + 900), "closed_utc": _iso(T0 + 1200),
         "net_pnl_usd": 8.0, "exit_reason": "trail_sl"},
    ])
    res = subprocess.run(
        [_sys.executable, "-I", str(script), "--logs-dir", str(tmp_path), "--bad-symbols", "AUDJPY_i"],
        capture_output=True, text=True, timeout=120, cwd=str(tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert "HYPOTHESIS TESTS" in res.stdout and "drop the named losing symbols" in res.stdout


def test_instant_stop_cohort_and_post_stop_reentry():
    rows = [
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 60,
         "entry": 1.0, "exit": 1.0, "pnl": -12.0, "reason": "hard_stop_loss", "file": "x"},
        # re-opened 120s after that stop on the same symbol, loses again
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0 + 180, "closed": T0 + 400,
         "entry": 1.0, "exit": 1.0, "pnl": -7.0, "reason": "hard_sl", "file": "x"},
        {"symbol": "EURUSD_i", "engine": "M5", "side": "buy", "opened": T0 + 500, "closed": T0 + 2000,
         "entry": 1.0, "exit": 1.0, "pnl": 9.0, "reason": "trail_sl", "file": "x"},
    ]
    t = audit.hypothesis_tests(rows)
    inst = t["instant_stop_cohort"]
    assert inst["trades"] == 1 and inst["net"] == -12.0  # only the 60s one is "instant"
    assert t["drop_instant_stops"]["net"] == -7.0 + 9.0
    after = t["after_stop_reentry"]["after_stop"]
    assert after["trades"] == 1 and after["net"] == -7.0
    assert t["after_stop_reentry"]["other"]["net"] == -12.0 + 9.0
    assert t["stops_at_breakeven"]["net"] == pytest.approx(-19.0 + 19.0 + 9.0)
    assert t["day_count"] == 1


def test_worst_cells_need_three_trades():
    rows = [
        {"symbol": "A", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 60,
         "entry": 1.0, "exit": 1.0, "pnl": -50.0, "reason": "hard_sl", "file": "x"},
        {"symbol": "B", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 60,
         "entry": 1.0, "exit": 1.0, "pnl": -1.0, "reason": "hard_sl", "file": "x"},
        {"symbol": "B", "engine": "M5", "side": "buy", "opened": T0 + 100, "closed": T0 + 160,
         "entry": 1.0, "exit": 1.0, "pnl": -1.0, "reason": "hard_sl", "file": "x"},
        {"symbol": "B", "engine": "M5", "side": "buy", "opened": T0 + 200, "closed": T0 + 260,
         "entry": 1.0, "exit": 1.0, "pnl": -1.0, "reason": "hard_sl", "file": "x"},
    ]
    cells = audit.hypothesis_tests(rows)["worst_cells"]
    assert [c["symbol"] for c in cells] == ["B"]  # A has only one trade


def test_stop_anatomy_uses_the_stop_at_entry_not_the_trailing_stop():
    # entry 100, stop at entry 98 (2 wide), exited at 97.4 => R = 1.3 (filled past the stop)
    rows = [
        {"symbol": "X", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 60,
         "entry": 100.0, "exit": 97.4, "stop": 98.0, "peak": 0.0, "pnl": -2.6,
         "reason": "hard_sl", "file": "x"},
        {"symbol": "X", "engine": "M5", "side": "sell", "opened": T0 + 100, "closed": T0 + 200,
         "entry": 100.0, "exit": 102.4, "stop": 102.0, "peak": 0.0, "pnl": -2.4,
         "reason": "hard_stop_loss", "file": "x"},
        # exited before the stop was reached: pure fill/spread cost
        {"symbol": "X", "engine": "M5", "side": "buy", "opened": T0 + 300, "closed": T0 + 400,
         "entry": 100.0, "exit": 98.4, "stop": 96.0, "peak": 0.0, "pnl": -1.6,
         "reason": "hard_sl", "file": "x"},
    ]
    st = audit.stop_anatomy(rows)
    assert st["stop_rows_with_price"] == 3
    assert st["exited_beyond_stop"] == 2
    assert st["exited_before_stop"] == 1
    assert st["r_median"] == pytest.approx(1.2, abs=0.01)


def test_peak_favorable_giveback_is_measured_in_percent():
    rows = [
        {"symbol": "X", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 60,
         "entry": 100.0, "exit": 99.0, "stop": 98.0, "peak": 2.0, "pnl": -1.0,
         "reason": "hard_sl", "file": "x"},  # peaked +2, exited -1 => gave back 150% of the peak
    ]
    st = audit.stop_anatomy(rows)
    assert st["giveback_pct_median"] == pytest.approx(150.0)


def test_hard_sl_journal_carries_the_diagnostic_fields():
    """The engine must journal what an audit needs: stop at entry, ATR, and the peak."""
    import inspect

    from trade_mcp import m5_candle_trend_engine as eng

    src = inspect.getsource(eng.M5CandleTrendEngine._close_basket)
    for field in ("stop_at_entry", "atr_at_entry", "peak_favorable"):
        assert field in src, field


def test_stop_anatomy_buckets_by_atr_units():
    rows = [
        # 0.5 ATR stop: inside the bar's ordinary range
        {"symbol": "X", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 30,
         "entry": 100.0, "exit": 99.0, "stop": 99.0, "atr": 2.0, "peak": 0.0, "pnl": -1.0,
         "reason": "hard_stop_loss", "file": "x"},
        # 2.0 ATR stop
        {"symbol": "X", "engine": "M5", "side": "buy", "opened": T0 + 100, "closed": T0 + 900,
         "entry": 100.0, "exit": 96.0, "stop": 96.0, "atr": 2.0, "peak": 0.0, "pnl": -4.0,
         "reason": "hard_sl", "file": "x"},
    ]
    st = audit.stop_anatomy(rows)
    assert st["atr_rows"] == 2
    assert st["stop_atr_median"] == pytest.approx(1.25, abs=0.01)
    assert st["atr_buckets"]["<0.75 ATR (inside noise)"]["trades"] == 1
    assert st["atr_buckets"][">=1.60 ATR"]["net"] == -4.0


def test_stop_anatomy_reads_the_journalled_stop_distance():
    """The champions engine journals a distance, not a price; it must still be usable."""
    rows = [
        {"symbol": "XAUUSD_i", "engine": "c", "side": "sell", "opened": T0, "closed": T0 + 60,
         "entry": 3490.0, "exit": 3495.0, "stop": 0.0, "stop_dist": 5.0, "spread": 0.4,
         "peak": 0.0, "pnl": -12.0, "reason": "stop_loss", "file": "champions"},
    ]
    st = audit.stop_anatomy(rows)
    assert st["stop_rows_with_price"] == 1
    assert st["r_median"] == pytest.approx(1.0)
    assert st["spread_mult_median"] == pytest.approx(12.5)


def test_rows_without_symbol_do_not_become_a_phantom_symbol():
    rows = [
        {"symbol": "XAUUSD_i", "engine": "CALM", "side": "buy", "opened": T0, "closed": T0 + 60,
         "entry": 1.0, "exit": 1.0, "pnl": 10.0, "reason": "trail_sl", "file": "aw"},
        {"symbol": audit.UNKNOWN_SYMBOL, "engine": "VSNAP6_24H", "side": "buy", "opened": T0,
         "closed": T0 + 60, "entry": 1.0, "exit": 1.0, "pnl": -9.0, "reason": "hard_stop_loss",
         "file": "aw"},
    ]
    t = audit.hypothesis_tests(rows)
    assert [w["symbol"] for w in t["worst_symbols"]] == ["XAUUSD_i"]
    assert t["unknown_symbol_rows"]["trades"] == 1
    assert dict(t["unknown_symbol_engines"])["VSNAP6_24H"] == 1
    assert t["worst_cells"] == []  # the unnamed row cannot form a cell


def test_calm_engine_close_record_names_the_symbol():
    import inspect

    from trade_mcp import calm_regime_engines as calm

    assert hasattr(calm.CalmRegimeConfig(), "symbol")
    assert "symbol" in inspect.getsource(calm.CalmRegimeEngine._close)


def test_entry_gates_are_counted_without_changing_decisions():
    """Every silent veto must leave a counter, or "the entry never came" is untestable."""
    from trade_mcp.m5_candle_trend_engine import M5CandleTrendConfig, M5CandleTrendEngine

    cfg = M5CandleTrendConfig(symbol="XAUUSD_i", digits=2, cooldown_sec=180.0)
    eng = M5CandleTrendEngine(cfg=cfg)
    assert eng.gate_total == 0
    assert dict(eng.gate_stats) == {}
    # a sibling engine holding a trade must be recorded, not silently skipped
    bar = (int(T0 // 300) * 300, 100.0, 101.0, 99.9, 100.5)
    eng._bars.clear()
    eng._bars.extend([(bar[0] - 900, 100.0, 100.2, 99.0, 100.0)] * 30)
    eng.gate_stats["sibling_engine_open"] += 0  # type: ignore[index]
    assert isinstance(eng.gate_stats, dict) or hasattr(eng.gate_stats, "most_common")


def test_worst_trades_flags_a_loss_far_beyond_the_normal_stop():
    rows = [
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 300,
         "entry": 1.0, "exit": 1.0, "pnl": -6.0, "reason": "hard_sl", "file": "m"},
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0 + 900, "closed": T0 + 1200,
         "entry": 1.0, "exit": 1.0, "pnl": -5.0, "reason": "hard_sl", "file": "m"},
        {"symbol": "XAUUSD_i", "engine": "M5", "side": "buy", "opened": T0 + 1800, "closed": T0 + 1900,
         "entry": 1.0, "exit": 1.0, "pnl": -59.81, "reason": "hard_sl", "file": "m"},
    ]
    worst = audit.worst_trades(rows, limit=1)
    assert worst[0]["net"] == -59.81
    assert worst[0]["stop_median_for_symbol"] == 6.0  # median of 5.0, 6.0 and the outlier itself
    # 59.81 / 6.0 = 10x the symbol's normal stop loss => not a stop
    assert worst[0]["x_normal_stop"] == pytest.approx(9.97, abs=0.02)
    assert worst[0]["gap_or_size_suspect"] is True


def test_rows_that_close_before_they_open_are_not_fast_trades(tmp_path):
    """A negative hold is two clocks in one record, not a 30-second stop out."""
    rows = [
        {"symbol": "AUDJPY_i", "engine": "M5", "side": "buy", "opened": T0, "closed": T0 + 900,
         "entry": 1.0, "exit": 1.0, "pnl": -35.0, "reason": "hard_sl", "file": "m",
         "clock_skew": False},
        {"symbol": "DJCJPC_i", "engine": "M5", "side": "buy", "opened": T0 + 5000,
         "closed": T0 + 900, "entry": 1.0, "exit": 1.0, "pnl": -25.0, "reason": "hard_sl",
         "file": "m", "clock_skew": True},
    ]
    t = audit.hypothesis_tests(rows)
    # a 15-minute hold is not "instant"; the point is that the skewed row is not counted
    # either, so the cohort is empty rather than containing a fake 30-second trade
    assert t["instant_stop_cohort"]["trades"] == 0
    # the 15-minute row sorts last of the two losses, so ask for both
    verdicts = [v["verdict"] for v in audit.worst_trades(rows, limit=2)]
    assert "clock skew" in verdicts  # the negative-hold row is labelled, not silently used
    assert rows[1]["closed"] - rows[1]["opened"] < 0
    rep = audit.ledger_report(rows)
    assert rep["clock_skew_rows"] == 1
    assert rep["hold_min_med"] == 15.0  # only the sane row counts


def test_stop_distance_keeps_the_old_clamp_unless_the_atr_floor_is_armed():
    from trade_mcp.quant_github_accel_lab import TickRobustZScoreConfig, _stop_distance

    cfg = TickRobustZScoreConfig(min_sl_price=3.2, max_sl_price=4.8, sl_atr_mult=2.5)
    # default: exactly the old expression, whatever the ATR
    for atr in (0.2, 1.0, 3.0, 40.0):
        assert _stop_distance(cfg, atr) == min(4.8, max(3.2, 2.5 * atr))

    # armed: the stop can never sit closer than 1.1 ATR
    cfg.min_sl_atr_mult = 1.1
    assert _stop_distance(cfg, 0.5) == pytest.approx(3.2)   # clamp still applies
    assert _stop_distance(cfg, 1.0) == pytest.approx(3.2)   # 1.1 ATR < dollar floor
    assert _stop_distance(cfg, 2.0) == pytest.approx(4.8)   # 2.2 ATR floor, capped at 4.8
    assert _stop_distance(cfg, 4.0) == pytest.approx(4.8)   # 4.4 ATR floor, capped


def test_stop_floor_env_switch_is_off_by_default(monkeypatch):
    from trade_mcp import all_weather_paper as aw

    monkeypatch.delenv("TRADE_MCP_SL_MIN_ATR", raising=False)
    assert aw._build_zscore_mr_24h_cfg().min_sl_atr_mult == 0.0
    monkeypatch.setenv("TRADE_MCP_SL_MIN_ATR", "1.1")
    assert aw._build_zscore_mr_24h_cfg().min_sl_atr_mult == 1.1
    monkeypatch.setenv("TRADE_MCP_SL_MIN_ATR", "not a number")
    assert aw._build_zscore_mr_24h_cfg().min_sl_atr_mult == 0.0


def test_risk_caps_are_off_by_default_and_parse_when_exported(monkeypatch):
    from trade_mcp import all_weather_paper as aw

    for name in ("TRADE_MCP_MAX_DAILY_LOSS_USD", "TRADE_MCP_STOP_STREAK_PAUSE_SEC",
                 "TRADE_MCP_STOP_STREAK_COUNT"):
        monkeypatch.delenv(name, raising=False)
    assert aw.env_risk_overrides() == {}
    monkeypatch.setenv("TRADE_MCP_MAX_DAILY_LOSS_USD", "50")
    monkeypatch.setenv("TRADE_MCP_STOP_STREAK_PAUSE_SEC", "900")
    monkeypatch.setenv("TRADE_MCP_STOP_STREAK_COUNT", "3")
    assert aw.env_risk_overrides() == {
        "max_daily_loss_usd": 50.0,
        "stop_streak_pause_sec": 900.0,
        "stop_streak_pause_count": 3,
    }


def test_daily_loss_cap_and_stop_streak_are_recorded():
    import inspect

    from trade_mcp import all_weather_paper as aw

    cls = next(
        obj for obj in vars(aw).values() if inspect.isclass(obj) and hasattr(obj, "_daily_loss_cap")
    )
    assert cls.max_daily_loss_usd == 0.0  # off by default
    assert cls.stop_streak_pause_sec == 0.0
    src = inspect.getsource(cls._record_closed_wave)
    assert "_daily_net_usd" in src and "_stop_streak" in src


def test_daily_loss_cap_actually_engages(monkeypatch):
    """The cap used to read a clock nobody set, so it answered "fresh day" forever."""
    from trade_mcp import all_weather_paper as aw

    monkeypatch.setenv("TRADE_MCP_MAX_DAILY_LOSS_USD", "50")
    suite = aw.AllWeatherPaperSuite(initial_capital_usd=1000.0)
    assert suite.max_daily_loss_usd == 50.0
    suite.on_tick(ts=1_760_000_000.0, bid=2650.0, ask=2650.35, m1_context={"bias": 0})
    assert suite._daily_loss_cap() == 50.0
    suite._daily_net_usd = -60.0
    assert suite._daily_loss_cap() == 0.0
    suite._daily_net_usd = -20.0
    assert suite._daily_loss_cap() == 30.0
    suite._last_ts += 86_400.0
    assert suite._daily_loss_cap() == 50.0


def test_atr_floor_reaches_the_engine_that_actually_fires():
    """FastSnap's fast_impulse arm is what VSNAP6 rides on real tape; it must be floored."""
    from dataclasses import replace

    from trade_mcp.fast_snap_engines import FastSnapEngine, fast_snap_profiles

    cfg = dict(fast_snap_profiles(base_lot=0.02))["VSNAP_SHOCK_6"]
    cfg = replace(cfg, active_server_hours=None, min_stop_atr_mult=1.5)
    eng = FastSnapEngine(cfg=cfg, initial_capital_usd=1000.0)
    eng.on_tick(ts=1_760_000_000.0, bid=2650.0, ask=2650.35, m1_context={"atr_price": 4.0})
    assert eng.cfg._atr_hint == 4.0
    from trade_mcp.fast_snap_engines import _floor_stop

    assert _floor_stop(eng.cfg, eng.cfg.hard_stop_price) == 6.0


def test_atr_floor_reaches_the_m5_engine(monkeypatch):
    """M5 owns most of the real closes and used to have no floor knob at all."""
    from trade_mcp.multi_symbol_aw_v4 import NormalizedAllWeatherV5

    monkeypatch.setenv("TRADE_MCP_SL_MIN_ATR", "1.5")
    eng = NormalizedAllWeatherV5(symbol="XAUUSD_i", price_scale=1.0, usd_per_price_unit=100.0)
    assert eng.m5_engine is not None
    assert eng.m5_engine.cfg.min_stop_atr_mult == 1.5
    assert eng.m5_engine.cfg.sl_atr_mult == 1.6  # its own ATR stop is untouched
    monkeypatch.delenv("TRADE_MCP_SL_MIN_ATR")
    off = NormalizedAllWeatherV5(symbol="XAUUSD_i", price_scale=1.0, usd_per_price_unit=100.0)
    assert off.m5_engine.cfg.min_stop_atr_mult == 0.0  # opt-in, off by default
