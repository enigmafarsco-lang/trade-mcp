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


def test_unknown_type_reported_not_raised():
    out = run_motors(_trend_ticks(n=100),
                     [{"id": "x", "name": "x", "type": "nope", "enabled": True,
                       "priority": 1, "params": {}}])
    assert "error" in out[0]
