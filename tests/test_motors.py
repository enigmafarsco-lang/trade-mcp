"""Motors tab backend: cross family, arbitration by priority, speed/cfar_diff smoke."""
from trade_mcp.motors import run_motors


def _trend_ticks(n=4000, start=4000.0, drift=0.05, seed_amp=0.0):
    # downtrend first (sets MA-fast below MA-slow), then uptrend: a real
    # up-cross happens, then a buy held to data end.
    rows = []
    px = start
    for i in range(n):
        d = -abs(drift) if i < n // 4 else abs(drift)
        px += d + seed_amp * (1 if (i // 50) % 2 == 0 else -1)
        rows.append((float(i), round(px - 0.15, 3), round(px + 0.15, 3)))
    return rows


def _cross_cfg(mid, priority, enabled=True, **params):
    base = {"ma1": 20, "ma2": 100, "dir_lb": 4, "exit_lb": 4, "lot": 0.1}
    base.update(params)
    return {"id": mid, "name": mid, "type": "cross", "enabled": enabled,
            "priority": priority, "params": base}


def test_cross_motor_finds_trend_trades():
    ticks = _trend_ticks()
    out = run_motors(ticks, [_cross_cfg("m1", 1)])
    assert len(out) == 1
    m = out[0]
    assert m["summary"]["trades"] >= 1
    assert m["summary"]["net_usd"] > 0  # uptrend segment dominates


def test_disabled_motor_not_run():
    out = run_motors(_trend_ticks(), [_cross_cfg("m1", 1, enabled=False)])
    assert out[0]["summary"]["trades"] == 0
    assert out[0]["trades"] == []


def test_priority_arbitration_blocks_opposite():
    ticks = _trend_ticks()
    hi = _cross_cfg("hi", 1)
    lo = _cross_cfg("lo", 2, invert=True)  # same entries, opposite side
    out = run_motors(ticks, [lo, hi])  # input order shuffled; priority decides
    by_id = {m["id"]: m for m in out}
    assert by_id["hi"]["summary"]["trades"] >= 1
    assert by_id["lo"]["summary"]["trades"] == 0
    assert by_id["lo"]["blocked"] >= 1


def test_cfar_user_and_speed_and_diff_smoke():
    ticks = _trend_ticks(n=6000)
    motors = [
        {"id": "u", "name": "u", "type": "cfar_user", "enabled": True, "priority": 1,
         "params": {"ma1": 20, "ma2": 200, "dir_lb": 4, "exit_lb": 4, "ma4": 10,
                    "gs_thr_on": False, "gs4_thr": 0.5, "gs4_lb": 4, "gs4_avg": 2,
                    "gs4_sum": 50, "lot": 0.1}},
        {"id": "d", "name": "d", "type": "cfar_diff", "enabled": True, "priority": 2,
         "params": {"window": 50, "guard": 5, "dir_lb": 4, "diff_entry": 0.3,
                    "diff_exit": 0.1, "lot": 0.1}},
        {"id": "s", "name": "s", "type": "speed", "enabled": True, "priority": 3,
         "params": {"n": 50, "thr": 1.0, "lot": 0.1}},
    ]
    out = run_motors(ticks, motors)
    by_id = {m["id"]: m for m in out}
    assert "error" not in by_id["u"] and by_id["u"]["summary"]["trades"] >= 1
    assert "error" not in by_id["d"]
    assert "error" not in by_id["s"] and by_id["s"]["summary"]["trades"] >= 1


def test_day_gate_blocks_sine_day_trades():
    import math
    from datetime import datetime, timezone

    t0 = datetime(2026, 9, 1, tzinfo=timezone.utc).timestamp()
    rows = []
    px = 4000.0
    # day 1: directional (down then up), range ~80, eff ~0.5
    for i in range(4000):
        d = -0.02 if i < 1000 else 0.02
        px += d
        rows.append((t0 + i, round(px - 0.15, 3), round(px + 0.15, 3)))
    # day 2: sine, small range, low efficiency
    for i in range(4000):
        px2 = 4060.0 + 2.0 * math.sin(i / 30.0)
        rows.append((t0 + 86400 + i, round(px2 - 0.15, 3), round(px2 + 0.15, 3)))
    base = _cross_cfg("m1", 1)
    plain = run_motors(rows, [base])[0]
    gated_cfg = _cross_cfg("m1", 1, day_eff_min=0.45, day_range_min=40.0)
    gated = run_motors(rows, [gated_cfg])[0]
    assert plain["summary"]["trades"] >= 1
    assert gated["day_blocked"] == plain["summary"]["trades"] - gated["summary"]["trades"]
    for t in gated["trades"]:
        day = datetime.fromtimestamp(t["entry_ts"], timezone.utc).day
        assert day == 1


def test_unknown_type_reported_not_raised():
    out = run_motors(_trend_ticks(n=100),
                     [{"id": "x", "name": "x", "type": "nope", "enabled": True,
                       "priority": 1, "params": {}}])
    assert "error" in out[0]


def test_preset_to_motor_params_uses_saved_perchart_lookbacks():
    import json
    from pathlib import Path

    from trade_mcp.motors import preset_to_motor_params

    root = Path(__file__).resolve().parents[1]
    d4 = json.loads((root / "presets/cfar-user/vc-jooon4-userday-sep18_nov06.json").read_text())
    cf4 = d4["settings"]["cfar_settings"]
    p4 = preset_to_motor_params(cf4)
    assert p4["ma1"] == 850 and p4["ma2"] == 5000
    assert p4["gs_lb"] == 200          # ma3_grad_lookback, NOT direction_lookback
    assert p4["gs4_lb"] == 20          # grad4_lookback
    assert p4["gs_thr"] == 1300 and p4["gs_acc"] is True and p4["gs_thr_on"] is True
    assert p4["gs4_thr"] == 250 and p4["lot"] == 0.1

    d35 = json.loads((root / "presets/cfar-user/vc-jooon35.json").read_text())
    cf35 = d35.get("cfar_settings") or d35["settings"]["cfar_settings"]
    p35 = preset_to_motor_params(cf35)
    assert p35["ma1"] == 700 and p35["gs_thr_on"] is False  # grad_sum_threshold null
    assert p35["align"] is True and p35["gs4_lb"] == 100 and p35["gs4_thr"] == 1500


def test_one_second_resample_matches_presampled_stream():
    # multiply each second into 3 raw quotes (same last quote per second):
    # with one_second=True the motor must see the identical stream.
    base = _trend_ticks(n=4000)
    raw = []
    for ts, b, a in base:
        raw.append((ts, b - 0.4, a - 0.4))
        raw.append((ts + 0.33, b - 0.2, a - 0.2))
        raw.append((ts + 0.66, b, a))  # last in second == base row
    cfg = _cross_cfg("m1", 1)
    m_raw = run_motors(raw, [cfg], one_second=True)[0]
    m_1s = run_motors(base, [cfg], one_second=True)[0]
    assert m_raw["summary"] == m_1s["summary"]
    assert m_raw["summary"]["trades"] >= 1


def test_arm_entry_enters_after_gates_pass_post_cross():
    # GS4 gate fails at the cross tick but passes ~50 ticks later while the
    # MAs stay separated: legacy (at-cross) never trades; armed entry does.
    rows = _trend_ticks(n=4000)
    base = {"ma1": 20, "ma2": 100, "dir_lb": 4, "exit_lb": 4, "ma4": 10,
            "gs_thr_on": False, "gs4_thr": 8.0, "gs4_lb": 4, "gs4_avg": 2,
            "gs4_sum": 50, "lot": 0.1}
    legacy = run_motors(rows, [{"id": "m", "name": "m", "type": "cfar_user",
                                "enabled": True, "priority": 1,
                                "params": dict(base, arm_entry=False)}],
                        one_second=False)[0]
    armed = run_motors(rows, [{"id": "m", "name": "m", "type": "cfar_user",
                               "enabled": True, "priority": 1,
                               "params": dict(base, arm_entry=True)}],
                       one_second=False)[0]
    assert legacy["summary"]["trades"] == 0 and legacy["funnel"]["blocked_gs4"] == 1
    assert armed["summary"]["trades"] == 1 and armed["summary"]["net_usd"] > 0
    assert armed["trades"][0]["entry_ts"] > 1000  # entered after the cross tick


def test_ts_milliseconds_normalized_and_funnel_max_present():
    base = _trend_ticks(n=4000)
    ms_rows = [(ts * 1000.0, b, a) for ts, b, a in base]
    cfg = _cross_cfg("m1", 1)
    m_ms = run_motors(ms_rows, [cfg])[0]
    m_s = run_motors(base, [cfg])[0]
    assert m_ms["summary"] == m_s["summary"]
    assert m_ms["summary"]["trades"] >= 1


def test_funnel_reports_gs_maxima():
    cfg = {"id": "u", "name": "u", "type": "cfar_user", "enabled": True,
           "priority": 1, "params": {"ma1": 20, "ma2": 200, "dir_lb": 4,
                                     "exit_lb": 4, "ma4": 10, "gs_thr_on": True,
                                     "gs_thr": 1.0, "gs_acc": True, "gs_lb": 200,
                                     "gs_avg": 2, "gs_sum": 50, "gs4_thr": 1.0,
                                     "gs4_lb": 4, "gs4_avg": 2, "gs4_sum": 50,
                                     "lot": 0.1}}
    m = run_motors(_trend_ticks(n=6000), [cfg], one_second=False)[0]
    assert "gs1_acc_max" in m["funnel"] and "gs4_abs_max" in m["funnel"]


def test_acc_series_modes_handcomputed():
    from trade_mcp.motors import _acc_series_mode

    # zero: ref resets at GS sign change
    gs = [0.0, 10.0, 20.0, 10.0, 0.0, -10.0]
    assert _acc_series_mode(gs, "zero") == [0.0, 10.0, 20.0, 10.0, 0.0, 10.0]
    # cross: ref = GS at last cross tick (idx 2)
    gs = [0.0, 5.0, 10.0, 30.0, 20.0]
    assert _acc_series_mode(gs, "cross", cross_idx=[2]) == [0.0, 5.0, 0.0, 20.0, 10.0]
    # absdev: cumsum |delta| since last cross (idx 2)
    absd = [None, 1.0, 2.0, 3.0, 4.0]
    assert _acc_series_mode(gs, "absdev", cross_idx=[2], abs_delta=absd) == \
        [None, None, 2.0, 5.0, 9.0]


def test_absdev_acc_reaches_higher_than_turn_on_trend():
    base = {"ma1": 20, "ma2": 200, "dir_lb": 4, "exit_lb": 4, "ma4": 10,
            "gs_thr_on": True, "gs_thr": 1.0, "gs_acc": True, "gs_lb": 50,
            "gs_avg": 2, "gs_sum": 50, "gs4_thr": None, "lot": 0.1,
            "arm_entry": True}
    rows = _trend_ticks(n=6000)
    res = {}
    for mode in ("turn", "absdev"):
        m = run_motors(rows, [{"id": "u", "name": "u", "type": "cfar_user",
                               "enabled": True, "priority": 1,
                               "params": dict(base, gs_acc_mode=mode)}],
                       one_second=False)[0]
        res[mode] = m["funnel"]["gs1_acc_max"]
    assert res["absdev"] > res["turn"]
