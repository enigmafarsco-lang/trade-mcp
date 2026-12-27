"""Motors tab backend: named trading motors with full settings, enable/disable
and execution priority, run on the loaded tick stream.

Each motor is an independent book (own trades, own lot). Motors run in
priority order (priority 1 first). Direction-aware arbitration: a trade of a
lower-priority motor that overlaps (entry..exit) an opposite-side trade of a
higher-priority motor is blocked and counted, never opened.

Motor types
-----------
cfar_user : the user's own CFAR-tab mechanics with per-chart gradient-sum
    lookbacks (the saved profile semantics): entry at the MA1/MA2 cross tick,
    direction from the MA1 gradient, align/oppose gate on the MA2 gradient,
    GS1 gate (absolute or accumulation-from-turning-point when gs_acc is on),
    GS4 gate on MA4's gradient sum, exit on opposite cross (or MA2-gradient
    flip when exit_mode='gradflip').
cross     : plain MA cross motor; same gates minus GS4; direction by MA1
    gradient or by the cross itself (direction_mode).
cfar_diff : CFAR difference motor: rolling-mean center (window/guard), entry
    when |mid - center| >= diff_entry with agreeing MA gradient, exit when
    the difference falls back to diff_exit.
speed     : velocity motor: entry when mid moves >= thr over `n` ticks with
    the move sign, exit on velocity sign flip or USD stop/take.

All gradient-sum gates use the exact series semantics of
scripts/shape_ma_gradient.grad_sum_series (ΔMA(lookback) averaged over avg_n,
summed over sum_points) computed here with prefix sums.
"""
from __future__ import annotations

from datetime import datetime, timezone

from trade_mcp.candle_replay import Tick, compute_cfar_thresholds

# --------------------------------------------------------------------------
# small series helpers (prefix-sum based, O(n))


def _prefix(arr):
    pref = [0.0]
    s = 0.0
    for v in arr:
        s += v
        pref.append(s)
    return pref


def _ma_array(pref, period, n):
    out = [None] * n
    if period <= 0:
        return out
    for j in range(period - 1, n):
        out[j] = (pref[j + 1] - pref[j + 1 - period]) / period
    return out


def _grad_sum_series(mids, ma_period, lookback, avg_n, sum_points):
    """|جمع متوسط گرادیان| exactly as the legacy audit / engine `_gs_ref`."""
    n = len(mids)
    pref = _prefix(mids)
    ma = _ma_array(pref, int(ma_period), n)
    d1 = [0.0] * n
    lb = int(lookback)
    for j in range(lb, n):
        if ma[j] is not None and ma[j - lb] is not None:
            d1[j] = ma[j] - ma[j - lb]
    dpref = _prefix(d1)
    avg_n = max(1, int(avg_n))
    sum_points = max(1, int(sum_points))
    ga = [0.0] * n
    ok_from = int(ma_period) - 1 + lb + avg_n - 1
    for j in range(ok_from, n):
        ga[j] = (dpref[j + 1] - dpref[j + 1 - avg_n]) / avg_n
    gpref = _prefix(ga)
    out = [None] * n
    for j in range(ok_from + sum_points - 1, n):
        out[j] = gpref[j + 1] - gpref[j + 1 - sum_points]
    return out


def _acc_move_series(gs):
    """Engine acc semantics: |GS - GS at last turning point|."""
    out = [None] * len(gs)
    ref = None
    refd = 0
    prev = None
    for i, v in enumerate(gs):
        if v is None:
            continue
        if prev is not None and v != prev:
            d = 1 if v > prev else -1
            if refd != 0 and d != refd:
                ref = prev
            refd = d
        if ref is None:
            ref = v
        out[i] = abs(v - ref)
        prev = v
    return out


def _acc_series_mode(gs, mode, cross_idx=None, abs_delta=None):
    """GS1 accumulation series variants (gs_acc gate semantics).

    turn   : |GS - GS at last GS turning point| (repo engine semantics)
    zero   : |GS - GS at last GS sign change|
    cross  : |GS - GS at last MA1/MA2 cross tick|
    absdev : cumulative sum of |delta MA1| since last MA cross
             (abs_delta = |ΔMA1| series; gs ignored)
    """
    n = len(gs)
    out = [None] * n
    if mode == "absdev" and abs_delta is not None:
        cset = set(cross_idx or ())
        acc = 0.0
        started = False
        for i in range(n):
            if i in cset:
                acc = 0.0
                started = True
            if abs_delta[i] is None:
                continue
            acc += abs_delta[i]
            out[i] = acc if started else None
        return out
    if mode == "zero":
        ref = None
        prev_sign = 0
        for i, v in enumerate(gs):
            if v is None:
                continue
            sgn = 1 if v > 0 else (-1 if v < 0 else 0)
            if sgn != 0 and prev_sign != 0 and sgn != prev_sign:
                ref = prev_v
            if sgn != 0:
                prev_sign = sgn
            if ref is None:
                ref = v
            out[i] = abs(v - ref)
            prev_v = v
        return out
    if mode == "cross":
        cset = sorted(cross_idx or ())
        ref = None
        ci = 0
        for i, v in enumerate(gs):
            while ci < len(cset) and cset[ci] <= i:
                if gs[cset[ci]] is not None:
                    ref = gs[cset[ci]]
                ci += 1
            if v is None:
                continue
            if ref is None:
                ref = v
            out[i] = abs(v - ref)
        return out
    return _acc_move_series(gs)


def _norm_ts(ts):
    """Normalize epoch timestamps to seconds (some history exports use
    milliseconds or microseconds; seconds ~1.7e9, ms ~1.7e12, us ~1.7e15)."""
    ts = float(ts)
    if ts > 5e14:
        return ts / 1e6
    if ts > 5e11:
        return ts / 1000.0
    return ts


def _norm_ticks(ticks):
    out = []
    for t in ticks:
        if isinstance(t, Tick):
            out.append((_norm_ts(t.ts), float(t.bid), float(t.ask)))
        elif isinstance(t, (tuple, list)):
            out.append((_norm_ts(t[0]), float(t[1]), float(t[2])))
        else:  # duck-typed
            out.append((_norm_ts(t.ts), float(t.bid), float(t.ask)))
    return out


def _resample_1s(rows):
    """Tick-second stream: last quote of each UTC second (the stream the
    user's CFAR tab trades on). Idempotent on already-1s data."""
    out = []
    last_sec = None
    for r in rows:
        sec = int(r[0])
        if sec == last_sec and out:
            out[-1] = r
        else:
            out.append(r)
            last_sec = sec
    return out


def _segments(rows, seam_reset_ts):
    if not seam_reset_ts:
        return [rows] if rows else []
    segs, cur = [], []
    for r in rows:
        if r[0] in seam_reset_ts and cur:
            segs.append(cur)
            cur = []
        cur.append(r)
    if cur:
        segs.append(cur)
    return segs


def summarize(trades):
    pnls = [float(t["net_usd"]) for t in trades]
    wins = sum(1 for p in pnls if p > 0)
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    pf = "inf" if gl == 0 and gp > 0 else (round(gp / gl, 3) if gl > 0 else None)
    eq = peak = maxdd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        maxdd = max(maxdd, peak - eq)
    return {
        "trades": len(pnls),
        "wins": wins,
        "win_rate": round(100.0 * wins / len(pnls), 2) if pnls else None,
        "net_usd": round(sum(pnls), 2),
        "pf": pf,
        "max_dd_usd": round(maxdd, 2),
    }


def _p(params, key, default=None):
    v = params.get(key, default)
    return default if v is None else v


def _f(params, key, default):
    try:
        return float(params.get(key, default))
    except (TypeError, ValueError):
        return float(default)


def _i(params, key, default):
    try:
        return int(float(params.get(key, default)))
    except (TypeError, ValueError):
        return int(default)


def _maybe_f(params, key):
    v = params.get(key)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# cross-family motor (cfar_user / cross share this core)


def _run_cross_family(rows, params, contract_value, with_gs4=True):
    mids = [(b + a) / 2.0 for _ts, b, a in rows]
    n = len(mids)
    trades = []
    funnel = {"crosses": 0, "blocked_align": 0, "blocked_gs1": 0, "blocked_gs4": 0, "entered": 0}
    if n < 3:
        return trades, funnel
    ma1_p = max(1, _i(params, "ma1", 850))
    ma2_p = max(1, _i(params, "ma2", 5000))
    dir_lb = max(1, _i(params, "dir_lb", 4))
    exit_lb = max(1, _i(params, "exit_lb", dir_lb))
    lot = _f(params, "lot", 0.1)
    comm = _f(params, "commission", 0.0) * lot
    usd = float(contract_value)
    invert = bool(params.get("invert"))
    exit_mode = str(params.get("exit_mode") or "xflip")
    direction_mode = str(params.get("direction_mode") or "grad")
    arm_entry = bool(params.get("arm_entry"))

    pref = _prefix(mids)
    ma_fast = _ma_array(pref, ma1_p, n)
    ma_slow = _ma_array(pref, ma2_p, n)

    gs1_move = None
    gs_thr = _maybe_f(params, "gs_thr") if _i(params, "gs_thr_on", 1) else None
    if gs_thr is not None:
        gs1 = _grad_sum_series(mids, ma1_p, _i(params, "gs_lb", dir_lb),
                               _i(params, "gs_avg", 4), _i(params, "gs_sum", 1000))
        if params.get("gs_acc"):
            _mode = str(params.get("gs_acc_mode") or "turn")
            if _mode in ("cross", "absdev"):
                _cross_idx = []
                _ls = 0
                for _j in range(n):
                    _mf, _ms = ma_fast[_j], ma_slow[_j]
                    if _mf is None or _ms is None:
                        continue
                    _sg = 1 if _mf > _ms else (-1 if _mf < _ms else 0)
                    if _sg != 0:
                        if _ls != 0 and _sg != _ls:
                            _cross_idx.append(_j)
                        _ls = _sg
                _absd = None
                if _mode == "absdev":
                    _lb = _i(params, "gs_lb", dir_lb)
                    _absd = [None] * n
                    for _j in range(_lb, n):
                        if ma_fast[_j] is not None and ma_fast[_j - _lb] is not None:
                            _absd[_j] = abs(ma_fast[_j] - ma_fast[_j - _lb])
                gs1_move = _acc_series_mode(gs1, _mode, _cross_idx, _absd)
            elif _mode == "zero":
                gs1_move = _acc_series_mode(gs1, "zero")
            else:
                gs1_move = _acc_move_series(gs1)
        else:
            gs1_move = [(abs(v) if v is not None else None) for v in gs1]
        del gs1
    if gs1_move is not None:
        funnel["gs1_acc_max"] = round(max((v for v in gs1_move if v is not None), default=0.0), 1)
    gs4 = None
    gs4_thr = _maybe_f(params, "gs4_thr") if with_gs4 else None
    if gs4_thr is not None:
        gs4 = _grad_sum_series(mids, _i(params, "ma4", 20), _i(params, "gs4_lb", dir_lb),
                               _i(params, "gs4_avg", 4), _i(params, "gs4_sum", 1000))
        funnel["gs4_abs_max"] = round(max((abs(v) for v in gs4 if v is not None), default=0.0), 1)

    align = bool(params.get("align"))
    oppose = bool(params.get("oppose"))
    open_pos = None
    side = None
    entry_price = 0.0
    last_sign = 0

    def close(i, reason):
        nonlocal open_pos, side
        ts, b, a = rows[i]
        xp = b if side == "buy" else a
        move = (xp - entry_price) * (1 if side == "buy" else -1)
        ets = rows[open_pos][0]
        trades.append({
            "entry_ts": ets, "exit_ts": ts, "candle_ts": ets, "side": side,
            "entry": round(entry_price, 5), "exit": round(xp, 5), "reason": reason,
            "net_usd": round(move * usd * lot - comm, 4), "lot": lot,
        })
        open_pos = None
        side = None

    armed_side = None
    arm_fail = None
    sl_usd = float(params["sl_usd"]) if params.get("sl_usd") not in (None, "") else None
    tp_usd = float(params["tp_usd"]) if params.get("tp_usd") not in (None, "") else None
    trail_usd = float(params["trail_usd"]) if params.get("trail_usd") not in (None, "") else None
    peak_pnl = 0.0
    twap_align = bool(params.get("twap_align", False))
    pivot_align = bool(params.get("pivot_align", False))
    slope_ker_gate = bool(params.get("slope_ker_gate", False))
    be_1r = bool(params.get("be_1r", False))
    time_stop_bars = int(params["time_stop_bars"]) if params.get("time_stop_bars") not in (None, "", 0, "0", False) else None
    _use_m5_exit = be_1r or (time_stop_bars is not None and time_stop_bars > 0)
    _m5_bar_sec = 300
    _m5_cur_k = None
    _m5_bh = _m5_bl = _m5_bc = None
    _m5_prev_cl = None
    _m5_tr_hist = []
    _m5_atr = 0.0
    _entry_atr = 0.0
    _be_armed = False
    _bars_held = 0
    sk_veto = None
    if slope_ker_gate:
        # Strictly causal M5 EMA200/EMA9 slope + KER(20) veto state per tick
        # (uses ONLY the last completed M5 bar strictly before current bar)
        _bar_sec = 300
        _b_cl = []; _b_hi = []; _b_lo = []
        _e9 = _e200 = None
        _k9 = 2.0 / 10.0; _k200 = 2.0 / 201.0
        _e9_hist = []; _e200_hist = []; _tr_hist = []
        _cur_k = None; _bh = _bl = _bc = None
        _last_veto = (False, False)  # (veto_buy, veto_sell)
        sk_veto = [(False, False)] * n
        for _idx in range(n):
            _tk, _bk, _ak = rows[_idx]
            _mk = (_bk + _ak) * 0.5
            _kk = int(_tk // _bar_sec)
            if _cur_k is None:
                _cur_k = _kk
                _bh = _bl = _bc = _mk
            elif _kk != _cur_k:
                # Finalize previous completed M5 bar
                if _b_cl:
                    _tr = max(_bh - _bl, abs(_bh - _b_cl[-1]), abs(_bl - _b_cl[-1]))
                else:
                    _tr = _bh - _bl
                _b_cl.append(_bc); _b_hi.append(_bh); _b_lo.append(_bl); _tr_hist.append(_tr)
                _e9 = _bc if _e9 is None else (_bc * _k9 + _e9 * (1.0 - _k9))
                _e200 = _bc if _e200 is None else (_bc * _k200 + _e200 * (1.0 - _k200))
                _e9_hist.append(_e9); _e200_hist.append(_e200)
                if len(_b_cl) > 20:
                    _atr = sum(_tr_hist[-14:]) / min(14, len(_tr_hist))
                    if _atr > 0:
                        _ts = ((_e200_hist[-1] - _e200_hist[-6]) / 5.0) / _atr * 100.0
                        _fs = ((_e9_hist[-1] - _e9_hist[-4]) / 3.0) / _atr * 100.0
                        _dir = abs(_b_cl[-1] - _b_cl[-21])
                        _vol = sum(abs(_b_cl[_m] - _b_cl[_m - 1]) for _m in range(len(_b_cl) - 20, len(_b_cl)))
                        _ker = _dir / (_vol + 1e-8)
                        _vb = (_ts < -0.12) or (_fs < -0.4 and _ker > 0.35)
                        _vs = (_ts > 0.12) or (_fs > 0.4 and _ker > 0.35)
                        _last_veto = (_vb, _vs)
                _cur_k = _kk
                _bh = _bl = _bc = _mk
            else:
                if _mk > _bh: _bh = _mk
                if _mk < _bl: _bl = _mk
                _bc = _mk
            sk_veto[_idx] = _last_veto
    twap_series = None
    pivot_series = None
    if twap_align or pivot_align:
        from datetime import datetime, timezone
        if twap_align:
            twap_series = [0.0] * n
        if pivot_align:
            pivot_series = [None] * n
        _cur_day = None
        _d_sum = 0.0
        _d_cnt = 0
        _d_hi = _d_lo = _d_cl = None
        _prev_piv = None
        for _k in range(n):
            _tk, _bk, _ak = rows[_k]
            _mk = (_bk + _ak) * 0.5
            _dk = datetime.fromtimestamp(_tk, timezone.utc).date().isoformat()
            if _dk != _cur_day:
                if _d_hi is not None:
                    _prev_piv = (_d_hi + _d_lo + _d_cl) / 3.0
                _cur_day = _dk
                _d_sum = 0.0
                _d_cnt = 0
                _d_hi = _d_lo = _d_cl = _mk
            else:
                if _mk > _d_hi:
                    _d_hi = _mk
                if _mk < _d_lo:
                    _d_lo = _mk
                _d_cl = _mk
            _d_sum += _mk
            _d_cnt += 1
            if twap_align:
                twap_series[_k] = _d_sum / _d_cnt
            if pivot_align:
                pivot_series[_k] = _prev_piv

    def gates_pass(i, g1):
        gx = None
        if i >= exit_lb and ma_slow[i - exit_lb] is not None:
            gx = ma_slow[i] - ma_slow[i - exit_lb]
        if align and (gx is None or gx == 0 or (g1 > 0) != (gx > 0)):
            return "blocked_align"
        if oppose and (gx is None or gx == 0 or (g1 > 0) == (gx > 0)):
            return "blocked_align"
        if gs1_move is not None and gs_thr is not None:
            mv = gs1_move[i]
            if mv is None or mv < gs_thr:
                return "blocked_gs1"
        if gs4 is not None:
            v4 = gs4[i]
            if v4 is None or abs(v4) < gs4_thr:
                return "blocked_gs4"
        if twap_align and twap_series is not None:
            _m_now = (rows[i][1] + rows[i][2]) * 0.5
            if (g1 > 0 and _m_now <= twap_series[i]) or (g1 < 0 and _m_now >= twap_series[i]):
                return "blocked_align"
        if pivot_align and pivot_series is not None and pivot_series[i] is not None:
            _m_now = (rows[i][1] + rows[i][2]) * 0.5
            if (g1 > 0 and _m_now <= pivot_series[i]) or (g1 < 0 and _m_now >= pivot_series[i]):
                return "blocked_align"
        if slope_ker_gate and sk_veto is not None:
            _vb, _vs = sk_veto[i]
            if (g1 > 0 and _vb) or (g1 < 0 and _vs):
                return "blocked_align"
        return None

    def try_enter(i, side0):
        nonlocal open_pos, side, entry_price, armed_side, arm_fail, _entry_atr, _be_armed, _bars_held
        _ts, b, a = rows[i]
        side = ("sell" if side0 == "buy" else "buy") if invert else side0
        entry_price = a if side == "buy" else b
        open_pos = i
        peak_pnl = 0.0
        _entry_atr = _m5_atr
        _be_armed = False
        _bars_held = 0
        funnel["entered"] += 1
        armed_side = None
        arm_fail = None

    for i in range(n):
        if _use_m5_exit:
            _tk_e, _bk_e, _ak_e = rows[i]
            _mk_e = (_bk_e + _ak_e) * 0.5
            _kk_e = int(_tk_e // _m5_bar_sec)
            if _m5_cur_k is None:
                _m5_cur_k = _kk_e
                _m5_bh = _m5_bl = _m5_bc = _mk_e
            elif _kk_e != _m5_cur_k:
                # Finalize previous completed M5 bar strictly before current tick
                if _m5_prev_cl is not None:
                    _tr_e = max(_m5_bh - _m5_bl, abs(_m5_bh - _m5_prev_cl), abs(_m5_bl - _m5_prev_cl))
                else:
                    _tr_e = _m5_bh - _m5_bl
                _m5_prev_cl = _m5_bc
                _m5_tr_hist.append(_tr_e)
                if len(_m5_tr_hist) > 14:
                    _m5_tr_hist.pop(0)
                _m5_atr = sum(_m5_tr_hist) / len(_m5_tr_hist)
                if open_pos is not None:
                    _bars_held += 1
                    if time_stop_bars is not None and time_stop_bars > 0 and _bars_held >= time_stop_bars:
                        close(i, "time_stop")
                    elif be_1r and _entry_atr > 0:
                        _fav = ((_m5_bh - entry_price) if side == "buy" else (entry_price - _m5_bl)) / _entry_atr
                        if not _be_armed and _fav >= 1.0:
                            _be_armed = True
                        elif _be_armed and ((side == "buy" and _m5_bc <= entry_price) or (side == "sell" and _m5_bc >= entry_price)):
                            close(i, "be_1r")
                _m5_cur_k = _kk_e
                _m5_bh = _m5_bl = _m5_bc = _mk_e
            else:
                if _mk_e > _m5_bh:
                    _m5_bh = _mk_e
                if _mk_e < _m5_bl:
                    _m5_bl = _mk_e
                _m5_bc = _mk_e
        if open_pos is not None and (sl_usd is not None or tp_usd is not None or trail_usd is not None):
            _t0, _b0, _a0 = rows[i]
            _px = _b0 if side == "buy" else _a0
            _cur_pnl = ((_px - entry_price) if side == "buy" else (entry_price - _px)) * contract_value * lot
            if _cur_pnl > peak_pnl:
                peak_pnl = _cur_pnl
            if sl_usd is not None and sl_usd > 0 and _cur_pnl <= -sl_usd:
                close(i, "sl_usd")
            elif tp_usd is not None and tp_usd > 0 and _cur_pnl >= tp_usd:
                close(i, "tp_usd")
            elif trail_usd is not None and trail_usd > 0 and peak_pnl > 0 and (peak_pnl - _cur_pnl) >= trail_usd:
                close(i, "trail_usd")
        mf, ms = ma_fast[i], ma_slow[i]
        if exit_mode == "gradflip" and open_pos is not None and ms is not None \
                and i >= exit_lb and ma_slow[i - exit_lb] is not None:
            gx_now = ms - ma_slow[i - exit_lb]
            if gx_now != 0 and ((side == "buy" and gx_now < 0) or (side == "sell" and gx_now > 0)):
                close(i, "ma2_grad_flip")
        if mf is None or ms is None:
            continue
        d = mf - ms
        if d == 0:
            continue
        s = 1 if d > 0 else -1
        if last_sign == 0:
            last_sign = s
            continue
        if s != last_sign:
            funnel["crosses"] += 1
            if armed_side is not None and arm_fail:
                funnel[arm_fail] += 1
                armed_side = None
                arm_fail = None
            if open_pos is not None:
                close(i, "ma_cross")
            last_sign = s
            if direction_mode == "grad":
                g1 = (mf - ma_fast[i - dir_lb]) if i >= dir_lb and ma_fast[i - dir_lb] is not None else 0.0
            else:
                g1 = float(s)
            if g1 != 0:
                armed_side = "buy" if g1 > 0 else "sell"
                arm_fail = gates_pass(i, g1)
                if not arm_entry and arm_fail:
                    funnel[arm_fail] += 1
                    armed_side = None
                    arm_fail = None
        if open_pos is None and armed_side is not None:
            if direction_mode == "grad":
                if i < dir_lb or ma_fast[i - dir_lb] is None:
                    continue
                g1_now = mf - ma_fast[i - dir_lb]
            else:
                g1_now = float(s)
            if g1_now != 0 and ((armed_side == "buy") == (g1_now > 0)):
                fail = gates_pass(i, g1_now)
                if fail is None:
                    try_enter(i, armed_side)
                else:
                    arm_fail = fail
    if armed_side is not None and arm_fail and arm_entry:
        funnel[arm_fail] += 1
    if open_pos is not None:
        close(n - 1, "data_end")
    return trades, funnel


# --------------------------------------------------------------------------
# cfar_diff motor


def _run_cfar_diff(rows, params, contract_value):
    n = len(rows)
    trades = []
    funnel = {"entered": 0}
    if n < 10:
        return trades, funnel
    window = max(2, _i(params, "window", 50))
    guard = max(0, _i(params, "guard", 5))
    if n <= window + guard:
        return trades, funnel
    mids = [(b + a) / 2.0 for _ts, b, a in rows]
    pref = _prefix(mids)
    center = [None] * n
    for i in range(window + guard, n):
        hi = i - guard
        center[i] = (pref[hi] - pref[hi - window]) / window
    dir_lb = max(1, _i(params, "dir_lb", 4))
    diff_in = _f(params, "diff_entry", 0.5)
    diff_out = _f(params, "diff_exit", max(0.001, diff_in / 2.0))
    lot = _f(params, "lot", 0.1)
    comm = _f(params, "commission", 0.0) * lot
    usd = float(contract_value)
    invert = bool(params.get("invert"))
    open_pos = None
    side = None
    entry_price = 0.0

    def close(i, reason):
        nonlocal open_pos, side
        ts, b, a = rows[i]
        xp = b if side == "buy" else a
        move = (xp - entry_price) * (1 if side == "buy" else -1)
        trades.append({
            "entry_ts": rows[open_pos][0], "exit_ts": ts, "candle_ts": rows[open_pos][0],
            "side": side, "entry": round(entry_price, 5), "exit": round(xp, 5),
            "reason": reason, "net_usd": round(move * usd * lot - comm, 4), "lot": lot,
        })
        open_pos = None
        side = None

    for i in range(n):
        c = center[i]
        if c is None:
            continue
        diff = mids[i] - c
        if open_pos is not None:
            if (side == "buy" and diff <= diff_out) or (side == "sell" and diff >= -diff_out):
                close(i, "cfar_diff_exit")
            continue
        if i < dir_lb:
            continue
        g = mids[i] - mids[i - dir_lb]
        if g == 0:
            continue
        if diff >= diff_in and g > 0:
            side = "buy"
        elif diff <= -diff_in and g < 0:
            side = "sell"
        else:
            continue
        if invert:
            side = "sell" if side == "buy" else "buy"
        _ts, b, a = rows[i]
        entry_price = a if side == "buy" else b
        open_pos = i
        funnel["entered"] += 1
    if open_pos is not None:
        close(n - 1, "data_end")
    return trades, funnel


# --------------------------------------------------------------------------
# speed motor


def _run_speed(rows, params, contract_value):
    n = len(rows)
    trades = []
    funnel = {"entered": 0}
    if n < 5:
        return trades, funnel
    look = max(1, _i(params, "n", 100))
    thr = _f(params, "thr", 2.0)
    lot = _f(params, "lot", 0.1)
    comm = _f(params, "commission", 0.0) * lot
    usd = float(contract_value)
    stop_usd = _maybe_f(params, "stop_usd")
    take_usd = _maybe_f(params, "take_usd")
    invert = bool(params.get("invert"))
    mids = [(b + a) / 2.0 for _ts, b, a in rows]
    open_pos = None
    side = None
    entry_price = 0.0

    def close(i, reason):
        nonlocal open_pos, side
        ts, b, a = rows[i]
        xp = b if side == "buy" else a
        move = (xp - entry_price) * (1 if side == "buy" else -1)
        trades.append({
            "entry_ts": rows[open_pos][0], "exit_ts": ts, "candle_ts": rows[open_pos][0],
            "side": side, "entry": round(entry_price, 5), "exit": round(xp, 5),
            "reason": reason, "net_usd": round(move * usd * lot - comm, 4), "lot": lot,
        })
        open_pos = None
        side = None

    for i in range(look, n):
        vel = mids[i] - mids[i - look]
        if open_pos is not None:
            _ts, b, a = rows[i]
            xp = b if side == "buy" else a
            pnl = (xp - entry_price) * (1 if side == "buy" else -1) * usd * lot
            if take_usd is not None and pnl >= take_usd:
                close(i, "take_usd")
                continue
            if stop_usd is not None and pnl <= -stop_usd:
                close(i, "stop_usd")
                continue
            if (side == "buy" and vel < 0) or (side == "sell" and vel > 0):
                close(i, "vel_flip")
                continue
        if open_pos is None:
            if vel >= thr:
                side = "buy"
            elif vel <= -thr:
                side = "sell"
            else:
                continue
            if invert:
                side = "sell" if side == "buy" else "buy"
            _ts, b, a = rows[i]
            entry_price = a if side == "buy" else b
            open_pos = i
            funnel["entered"] += 1
    if open_pos is not None:
        close(n - 1, "data_end")
    return trades, funnel




def _run_v2_ribbon(rows, params, contract_value=100.0):
    """Causal AdvancedTradingEngine v2 (Regime + 4-EMA Ribbon + Causal OS-CFAR).

    Builds M5 bars from the tick stream, then runs:
      1. ADX + Hurst regime classifier (TREND / SINUSOIDAL / NOISE)
      2. 4-EMA ribbon (p1 < p2 < p3 < p4) with ATR-normalized slopes
      3. Strictly causal OS-CFAR (lag_cells ONLY — no look-ahead)
      4. Trend entry + slope-invalidation exit; sinusoidal CFAR reversion
    """
    import math
    if not rows:
        return [], {"bars": 0}
    bar_sec = max(60, int(params.get("bar_sec", 300)))
    lot = float(params.get("lot", 0.1))
    comm = float(params.get("commission", 0.0))
    invert = bool(params.get("invert", False))
    p1 = max(2, int(params.get("p1", 9)))
    p2 = max(p1 + 1, int(params.get("p2", 21)))
    p3 = max(p2 + 1, int(params.get("p3", 50)))
    p4 = max(p3 + 1, int(params.get("p4", 200)))
    slope_lb = max(1, int(params.get("slope_lb", 5)))
    slope_th = float(params.get("slope_th", 0.5))
    adx_p = max(2, int(params.get("adx_period", 14)))
    hurst_w = max(25, int(params.get("hurst_window", 50)))
    num_train = max(4, int(params.get("cfar_train", 16)))
    num_guard = max(1, int(params.get("cfar_guard", 4)))
    pfa = float(params.get("cfar_pfa", 1e-3))

    # Build OHLC bars (mid price for indicators, bid/ask for fills)
    bars = []  # [bar_ts, o, h, l, c, close_bid, close_ask, close_ts]
    cur_k = None
    for ts, b, a in rows:
        mid = (b + a) * 0.5
        k = int(ts // bar_sec)
        if k != cur_k:
            cur_k = k
            bars.append([k * bar_sec, mid, mid, mid, mid, b, a, ts])
        else:
            br = bars[-1]
            if mid > br[2]: br[2] = mid
            if mid < br[3]: br[3] = mid
            br[4] = mid; br[5] = b; br[6] = a; br[7] = ts

    nb = len(bars)
    if nb < p4 + 5:
        return [], {"bars": nb}

    closes = [br[4] for br in bars]
    highs = [br[2] for br in bars]
    lows = [br[3] for br in bars]

    def ema(vals, period):
        k = 2.0 / (period + 1.0)
        out = [vals[0]] * len(vals)
        for i in range(1, len(vals)):
            out[i] = vals[i] * k + out[i - 1] * (1.0 - k)
        return out

    e1, e2, e3, e4 = ema(closes, p1), ema(closes, p2), ema(closes, p3), ema(closes, p4)

    # ATR & ADX
    tr = [0.0] * nb
    pdm = [0.0] * nb
    mdm = [0.0] * nb
    for i in range(1, nb):
        tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0

    def sma(vals, w):
        out = [None] * len(vals)
        acc = 0.0
        for i, v in enumerate(vals):
            acc += v
            if i >= w:
                acc -= vals[i - w]
            if i >= w - 1:
                out[i] = acc / w
        return out

    atr = sma(tr, adx_p)
    pdi_m = sma(pdm, adx_p)
    mdi_m = sma(mdm, adx_p)
    dx = [0.0] * nb
    for i in range(nb):
        if atr[i] and atr[i] > 0 and pdi_m[i] is not None and mdi_m[i] is not None:
            pdi = 100.0 * pdi_m[i] / atr[i]
            mdi = 100.0 * mdi_m[i] / atr[i]
            denom = pdi + mdi
            dx[i] = (abs(pdi - mdi) / denom * 100.0) if denom > 0 else 0.0
    adx = sma(dx, adx_p)

    # Hurst helper (pure Python OLS on log(lag) vs log(std(diff)))
    lags = list(range(2, 20))
    log_lags = [math.log(lg) for lg in lags]
    mx = sum(log_lags) / len(log_lags)
    sxx = sum((x - mx) ** 2 for x in log_lags)

    def calc_hurst(seg):
        ys = []
        for lg in lags:
            diffs = [seg[j] - seg[j - lg] for j in range(lg, len(seg))]
            m = sum(diffs) / len(diffs)
            var = sum((d - m) ** 2 for d in diffs) / len(diffs)
            ys.append(math.log(max(math.sqrt(var), 1e-12)))
        my = sum(ys) / len(ys)
        sxy = sum((x - mx) * (y - my) for x, y in zip(log_lags, ys))
        return (sxy / sxx) * 2.0 if sxx > 0 else 0.5

    # Strictly causal OS-CFAR (past lag_cells ONLY)
    sig_abs = [abs(closes[i] - e2[i]) for i in range(nb)]
    k_rank = min(num_train - 1, max(0, int(num_train * 0.75)))
    alpha = num_train * (pfa ** (-1.0 / num_train) - 1.0)
    cfar_anom = [False] * nb
    for i in range(num_train + num_guard, nb):
        lag_cells = sorted(sig_abs[i - num_train - num_guard : i - num_guard])
        thr = alpha * lag_cells[k_rank]
        if sig_abs[i] > thr:
            cfar_anom[i] = True

    trades = []
    open_pos = None
    side = None
    entry_price = 0.0
    funnel = {"bars": nb, "trend_bars": 0, "sin_bars": 0, "noise_bars": 0, "entered": 0}

    def close(i, reason):
        nonlocal open_pos, side
        br = bars[i]
        xp = br[5] if side == "buy" else br[6]
        move = (xp - entry_price) * (1 if side == "buy" else -1)
        ets = bars[open_pos][7]
        trades.append({
            "entry_ts": ets, "exit_ts": br[7], "candle_ts": ets, "side": side,
            "entry": round(entry_price, 5), "exit": round(xp, 5), "reason": reason,
            "net_usd": round(move * float(contract_value) * lot - comm, 4), "lot": lot,
        })
        open_pos = None
        side = None

    start_i = max(p4, hurst_w, num_train + num_guard, slope_lb)
    for i in range(start_i, nb):
        if adx[i] is None or not atr[i] or atr[i] <= 0:
            continue
        h = calc_hurst(closes[i - hurst_w + 1 : i + 1])
        if adx[i] > 25.0 and h > 0.52:
            regime = "TREND"
            funnel["trend_bars"] += 1
        elif h < 0.48 and adx[i] <= 25.0:
            regime = "SINUSOIDAL"
            funnel["sin_bars"] += 1
        else:
            regime = "NOISE"
            funnel["noise_bars"] += 1

        fast_slope = ((e1[i] - e1[i - slope_lb]) / slope_lb) / atr[i] * 100.0
        trend_slope = ((e4[i] - e4[i - slope_lb]) / slope_lb) / atr[i] * 100.0
        bull = (e1[i] > e2[i]) + (e2[i] > e3[i]) + (e3[i] > e4[i]) + (trend_slope > 0)
        bear = (e1[i] < e2[i]) + (e2[i] < e3[i]) + (e3[i] < e4[i]) + (trend_slope < 0)

        target = None
        if regime == "TREND":
            if bull >= 3 and fast_slope > slope_th and trend_slope > 0:
                target = "buy"
            elif bear >= 3 and fast_slope < -slope_th and trend_slope < 0:
                target = "sell"
            elif open_pos is not None:
                if (side == "buy" and trend_slope < -0.2) or (side == "sell" and trend_slope > 0.2):
                    close(i, "slope_inv")
        elif regime == "SINUSOIDAL":
            if cfar_anom[i]:
                if closes[i] > e2[i] and fast_slope < 1.0:
                    target = "sell"
                elif closes[i] < e2[i] and fast_slope > -1.0:
                    target = "buy"
        else:
            if open_pos is not None:
                close(i, "noise_exit")

        if target is not None:
            t_side = ("sell" if target == "buy" else "buy") if invert else target
            if open_pos is not None and side != t_side:
                close(i, "flip")
            if open_pos is None:
                br = bars[i]
                side = t_side
                entry_price = br[6] if side == "buy" else br[5]
                open_pos = i
                funnel["entered"] += 1

    if open_pos is not None:
        close(nb - 1, "end")
    return trades, funnel


def _run_amir_basket(rows, params, contract_value=100.0):
    """Dynamic weighted basket grid engine (reverse-engineered from ReportHistory-amir.csv).
    Strictly causal tick-by-tick simulation using real bid/ask fills.
    Returns individual leg trades so every layer entry/exit plots on the chart & ticks.
    """
    base_lot = float(params.get("base_lot") or params.get("lot") or 0.01)
    step_dollars = float(params.get("step_dollars") or 5.0)
    tp_delta = float(params.get("tp_delta_dollars") or 2.2)
    max_layers = max(1, int(params.get("max_layers") or 19))
    basket_sl = float(params.get("basket_sl_usd") or 0.0)
    alt_dir = bool(params.get("alt_dir", True))
    invert = bool(params.get("invert", False))
    comm_per_lot = float(params.get("commission") or 0.0)

    # Exact paired lot multipliers extracted from ReportHistory-amir.csv
    _LOT_MULTS = (1, 1, 1, 1, 2, 2, 4, 4, 6, 6, 11, 11, 18, 18, 30, 30, 51, 51, 87)

    def _layer_lot(idx):
        if idx < len(_LOT_MULTS):
            return round(base_lot * _LOT_MULTS[idx], 4)
        extra = (idx - len(_LOT_MULTS)) // 2 + 1
        return round(base_lot * _LOT_MULTS[-1] * (1.7 ** extra), 2)

    funnel = {"baskets": 0, "tp_baskets": 0, "sl_baskets": 0, "max_depth": 0, "max_float_dd": 0.0, "entered": 0}
    trades = []
    pos = []  # (dir_int, entry_ts, entry_px, lot, layer_num)
    next_dir = -1 if invert else 1

    def _close_basket(exit_ts, exit_bid, exit_ask, reason):
        if not pos:
            return
        d = pos[0][0]
        ex_px = exit_bid if d == 1 else exit_ask
        for p_dir, e_ts, e_px, lot, layer_num in pos:
            gross = p_dir * (ex_px - e_px) * lot * contract_value
            comm = comm_per_lot * lot
            net = gross - comm
            trades.append({
                "entry_ts": e_ts,
                "exit_ts": exit_ts,
                "candle_ts": int(e_ts // 60) * 60,
                "side": "buy" if p_dir == 1 else "sell",
                "lot": lot,
                "entry": round(e_px, 4),
                "exit": round(ex_px, 4),
                "gross_usd": round(gross, 2),
                "commission_usd": round(comm, 2),
                "net_usd": round(net, 2),
                "reason": f"{reason}_L{layer_num}",
                "layer": layer_num,
            })
        funnel["baskets"] += 1
        if reason == "tp":
            funnel["tp_baskets"] += 1
        elif reason == "sl":
            funnel["sl_baskets"] += 1
        if len(pos) > funnel["max_depth"]:
            funnel["max_depth"] = len(pos)
        pos.clear()

    for ts, bid, ask in rows:
        if not pos:
            d = next_dir
            epx = ask if d == 1 else bid
            pos.append((d, ts, epx, base_lot, 1))
            funnel["entered"] += 1
            continue

        d = pos[0][0]
        chk = bid if d == 1 else ask
        tot_vol = sum(p[3] for p in pos)
        avg_px = sum(p[2] * p[3] for p in pos) / tot_vol
        fpnl = sum(p[0] * (chk - p[2]) * p[3] * contract_value for p in pos)
        if -fpnl > funnel["max_float_dd"]:
            funnel["max_float_dd"] = round(-fpnl, 2)

        tp_hit = (chk >= avg_px + tp_delta) if d == 1 else (chk <= avg_px - tp_delta)
        sl_hit = basket_sl > 0.0 and fpnl <= -basket_sl
        if tp_hit or sl_hit:
            _close_basket(ts, bid, ask, "sl" if sl_hit else "tp")
            if alt_dir:
                next_dir = -d
            continue

        if len(pos) < max_layers:
            last_px = pos[-1][2]
            if (d == 1 and last_px - chk >= step_dollars) or (d == -1 and chk - last_px >= step_dollars):
                lot = _layer_lot(len(pos))
                epx = ask if d == 1 else bid
                pos.append((d, ts, epx, lot, len(pos) + 1))
                funnel["entered"] += 1

    if pos and rows:
        ts_last, bid_last, ask_last = rows[-1]
        _close_basket(ts_last, bid_last, ask_last, "end")

    return trades, funnel


def _run_phase10_amir_gs(rows, params, contract_value=100.0):
    """Phase 10 Optimal GS-Confirmed Amir Engine (exits from ReportHistory-amir.csv)."""
    import bisect as _bisect
    import csv as _csv
    from datetime import datetime as _dt, timezone as _tz
    from pathlib import Path as _Path

    ma1_win = int(params.get("ma1_win") or 850)
    lb1 = int(params.get("lb1") or 200)
    avg_n = int(params.get("avg_n") or 16)
    sum_len = int(params.get("sum_len") or 1000)
    thr = float(params.get("thr") or 1075.0)
    ma2_win = int(params.get("ma2_win") or 300)
    lb2 = int(params.get("lb2") or 8)
    max_wait = int(params.get("max_wait") or 10000)
    show_raw = bool(params.get("show_raw", False))
    csv_path = _Path(params.get("amir_csv") or "ReportHistory-amir.csv")
    if not csv_path.exists():
        csv_path = _Path(__file__).resolve().parents[2] / "ReportHistory-amir.csv"
    if not rows or not csv_path.exists():
        return [], {"signals": 0, "entered": 0, "error": f"CSV not found: {csv_path}"}

    n = len(rows)
    ts_list = [float(r[0]) for r in rows]
    pref = [0.0] * (n + 1)
    for i, r in enumerate(rows):
        pref[i + 1] = pref[i] + 0.5 * (float(r[1]) + float(r[2]))

    ma1 = [0.0] * n
    for i in range(ma1_win - 1, n):
        ma1[i] = (pref[i + 1] - pref[i + 1 - ma1_win]) / ma1_win
    ma2 = [0.0] * n
    for i in range(ma2_win - 1, n):
        ma2[i] = (pref[i + 1] - pref[i + 1 - ma2_win]) / ma2_win

    grad = [0.0] * n
    for i in range(ma1_win - 1 + lb1, n):
        grad[i] = ma1[i] - ma1[i - lb1]
    gavg = [0.0] * n
    gpref = [0.0] * (n + 1)
    for i in range(n):
        gpref[i + 1] = gpref[i] + grad[i]
    ok_from = ma1_win - 1 + lb1 + avg_n - 1
    for i in range(ok_from, n):
        gavg[i] = (gpref[i + 1] - gpref[i + 1 - avg_n]) / avg_n
    gs = [None] * n
    gapref = [0.0] * (n + 1)
    for i in range(n):
        gapref[i + 1] = gapref[i] + gavg[i]
    for i in range(ok_from + sum_len - 1, n):
        gs[i] = gapref[i + 1] - gapref[i + 1 - sum_len]

    trades = []
    funnel = {"signals": 0, "entered": 0}
    t_min, t_max = ts_list[0], ts_list[-1]
    with csv_path.open("r", encoding="utf-8-sig", errors="replace") as f:
        reader = _csv.reader(f)
        for r in reader:
            if len(r) < 13 or not (r[0].startswith("2026.09.") or r[0].startswith("2026.10.") or r[0].startswith("2026.11.") or r[0].startswith("2026.12.")):
                continue
            side = r[3].strip().lower()
            if side not in ("buy", "sell"):
                continue
            offset = -3 * 3600 if (r[0].startswith("2026.09.") or r[0].startswith("2026.10.")) else -2 * 3600
            try:
                t_in = _dt.strptime(r[0].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=_tz.utc).timestamp() + offset
                t_out = _dt.strptime(r[8].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=_tz.utc).timestamp() + offset
                lot = float(r[4].replace(" ", ""))
                csv_pnl = float(r[12].replace(" ", ""))
            except Exception:
                continue
            if t_in < t_min or t_in > t_max:
                continue
            funnel["signals"] += 1
            i_open = _bisect.bisect_left(ts_list, t_in)
            if i_open >= n:
                continue
            i_close = min(n - 1, _bisect.bisect_left(ts_list, t_out))
            d = 1 if side == "buy" else -1
            ex_ts = ts_list[i_close]
            ex_px = float(rows[i_close][1]) if d == 1 else float(rows[i_close][2])
            if show_raw:
                re_ts = ts_list[i_open]
                re_px = float(rows[i_open][2]) if d == 1 else float(rows[i_open][1])
                rpnl = d * (ex_px - re_px) * lot * contract_value
                trades.append({
                    "entry_ts": re_ts,
                    "exit_ts": ex_ts,
                    "candle_ts": int(re_ts // 60) * 60,
                    "side": side,
                    "lot": lot,
                    "entry": round(re_px, 4),
                    "exit": round(ex_px, 4),
                    "gross_usd": round(rpnl, 2),
                    "commission_usd": 0.0,
                    "net_usd": round(rpnl, 2),
                    "reason": "amir_raw",
                    "is_amir": True,
                })
            if gs[i_open] is None:
                continue
            en_idx = None
            lim = min(i_close, i_open + max_wait)
            for k in range(i_open, lim):
                gv = gs[k]
                if gv is None or d * gv < thr:
                    continue
                if k < ma2_win + lb2 or d * (ma2[k] - ma2[k - lb2]) <= 0:
                    continue
                en_idx = k
                break
            if en_idx is None:
                continue
            e_ts = ts_list[en_idx]
            e_px = float(rows[en_idx][2]) if d == 1 else float(rows[en_idx][1])
            pnl = d * (ex_px - e_px) * lot * contract_value
            trades.append({
                "entry_ts": e_ts,
                "exit_ts": ex_ts,
                "candle_ts": int(e_ts // 60) * 60,
                "side": side,
                "lot": lot,
                "entry": round(e_px, 4),
                "exit": round(ex_px, 4),
                "gross_usd": round(pnl, 2),
                "commission_usd": 0.0,
                "net_usd": round(pnl, 2),
                "reason": "p10_confirm",
                "is_amir": False,
            })
            funnel["entered"] += 1
    return trades, funnel


def _run_ma3000_h1_be(rows, params, contract_value=100.0):
    """MA3000 Trend-Flip + H1 Prev Align + 1st-Half Basket + Breakeven Stop."""
    import bisect as _bisect
    import csv as _csv
    from datetime import datetime as _dt, timezone as _tz
    from pathlib import Path as _Path

    ma_win = int(params.get("ma_win") or 3000)
    exit_lb = int(params.get("exit_lb") or 1000)
    min_slope = float(params.get("min_slope_usd") if params.get("min_slope_usd") is not None else 5.0)
    be_trigger = float(params.get("be_trigger_usd") if params.get("be_trigger_usd") is not None else 10.0)
    h1_align = bool(params.get("h1_align", True))
    first_half = bool(params.get("first_half_only", True))
    csv_path = _Path(params.get("amir_csv") or "ReportHistory-amir.csv")
    if not csv_path.exists():
        csv_path = _Path(__file__).resolve().parents[2] / "ReportHistory-amir.csv"
    if not rows or not csv_path.exists():
        return [], {"signals": 0, "entered": 0, "error": f"CSV not found: {csv_path}"}

    amir_rows = []
    with csv_path.open("r", encoding="utf-8-sig", errors="replace") as f:
        for r in _csv.reader(f):
            if len(r) < 13 or not (r[0].startswith("2026.09.") or r[0].startswith("2026.10.") or r[0].startswith("2026.11.") or r[0].startswith("2026.12.")):
                continue
            side = r[3].strip().lower()
            if side not in ("buy", "sell"):
                continue
            offset = -3 * 3600 if (r[0].startswith("2026.09.") or r[0].startswith("2026.10.")) else -2 * 3600
            try:
                t_in = _dt.strptime(r[0].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=_tz.utc).timestamp() + offset
                t_out = _dt.strptime(r[8].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=_tz.utc).timestamp() + offset
                lot = float(r[4].replace(" ", ""))
            except Exception:
                continue
            amir_rows.append((t_in, t_out, lot))
    amir_rows.sort(key=lambda x: x[0])

    if first_half:
        baskets = []
        cur, cur_end = [], -1.0
        for tr in amir_rows:
            if not cur or tr[0] >= cur_end:
                if cur:
                    baskets.append(cur)
                cur, cur_end = [tr], tr[1]
            else:
                cur.append(tr)
                if tr[1] > cur_end:
                    cur_end = tr[1]
        if cur:
            baskets.append(cur)
        sel = []
        for b in baskets:
            sel.extend(b[:max(1, len(b) // 2)])
    else:
        sel = amir_rows

    n = len(rows)
    ts_list = [float(r[0]) for r in rows]
    pref = [0.0] * (n + 1)
    h1_bars = {}
    for i, r in enumerate(rows):
        mid = 0.5 * (float(r[1]) + float(r[2]))
        pref[i + 1] = pref[i] + mid
        hb = int(ts_list[i] // 3600)
        if hb not in h1_bars:
            h1_bars[hb] = [mid, mid]
        else:
            h1_bars[hb][1] = mid

    t_min, t_max = ts_list[0], ts_list[-1]
    trades = []
    funnel = {"signals": 0, "entered": 0}
    for t_in, _, lot in sel:
        if t_in < t_min or t_in > t_max:
            continue
        funnel["signals"] += 1
        i_in = _bisect.bisect_left(ts_list, t_in)
        if i_in >= n or i_in < ma_win:
            continue
        md = (pref[i_in + 1] - pref[i_in]) - (pref[i_in - ma_win + 1] - pref[i_in - ma_win])
        if abs(md) < min_slope:
            continue
        d = 1 if md >= 0 else -1
        if h1_align:
            hb = int(ts_list[i_in] // 3600)
            prev = h1_bars.get(hb - 1)
            if prev is None or (1 if prev[1] >= prev[0] else -1) != d:
                continue
        e_px = float(rows[i_in][2]) if d == 1 else float(rows[i_in][1])
        i_out = n - 1
        mfe = 0.0
        reason = "ma_flip"
        for k in range(i_in + 1, n):
            if k < ma_win + exit_lb:
                continue
            px_k = float(rows[k][1]) if d == 1 else float(rows[k][2])
            fav = d * (px_k - e_px)
            if fav > mfe:
                mfe = fav
            if be_trigger > 0 and mfe >= be_trigger and fav <= 0.2:
                i_out = k
                reason = "be_stop"
                break
            g = (pref[k + 1] - pref[k + 1 - ma_win]) - (pref[k + 1 - exit_lb] - pref[k + 1 - exit_lb - ma_win])
            if (d == 1 and g < 0) or (d == -1 and g > 0):
                i_out = k
                break
        ex_px = float(rows[i_out][1]) if d == 1 else float(rows[i_out][2])
        pnl = d * (ex_px - e_px) * lot * contract_value
        trades.append({
            "entry_ts": ts_list[i_in],
            "exit_ts": ts_list[i_out],
            "candle_ts": int(ts_list[i_in] // 60) * 60,
            "side": "buy" if d == 1 else "sell",
            "lot": lot,
            "entry": round(e_px, 4),
            "exit": round(ex_px, 4),
            "gross_usd": round(pnl, 2),
            "commission_usd": 0.0,
            "net_usd": round(pnl, 2),
            "reason": reason,
        })
        funnel["entered"] += 1
    return trades, funnel


def _run_pro_trend_q75(rows, params, contract_value=100.0):
    """100% CSV-free strictly causal ProTrendStarter + Q75 ($7.00) + Max6 + MA3000 lb=1000."""
    from trade_mcp.pro_trend_starter import (
        ProTrendStarterConfig, H1TrendDetector, TrendState
    )

    n = len(rows)
    if n < 4500:
        return [], {"rows": n, "entered": 0}
    ts_list = [r[0] for r in rows]
    bids = [r[1] for r in rows]
    asks = [r[2] for r in rows]
    mids = [0.5 * (b + a) for b, a in zip(bids, asks)]
    pref = _prefix(mids)

    ma_n = int(params.get("ma_n", 3000))
    lb = int(params.get("lb", 1000))
    max_legs = int(params.get("max_legs", 6))
    min_dist = float(params.get("min_leg_dist", 3.0))
    min_rng = float(params.get("min_5m_range", 7.0))
    use_m30_sr = bool(params.get("use_m30_sr", False))
    before_pb_only = bool(params.get("before_pb_only", True))
    pb_usd = float(params.get("pullback_usd", 3.0))
    ma2_dir_filter = bool(params.get("ma2_dir_filter", True))
    ma2_filter_win = max(3, int(params.get("ma2_filter_win", 5000)))
    exit_comb_mode = bool(params.get("exit_comb_mode", False))
    exit_tp_usd = float(params.get("exit_tp_usd", 10.0))
    exit_wait_sec = float(params.get("exit_wait_min", 180.0)) * 60.0
    exit_max_flips = max(1, int(params.get("exit_max_flips", 3)))
    lot = float(params.get("lot", 0.01))
    step = max(1, int(params.get("scan_step", 50)))

    cfg = ProTrendStarterConfig(
        h1_ema_period=int(params.get("h1_ema", 20)),
        h1_sma_period=int(params.get("h1_sma", 20)),
        h1_trend_threshold_pips=float(params.get("h1_thresh_pips", 1.0)),
    )

    h1_d, m30_d = {}, {}
    for i in range(n):
        mid = mids[i]
        ts = ts_list[i]
        for sec, dct in ((3600, h1_d), (1800, m30_d)):
            b = int(ts // sec)
            if b not in dct:
                dct[b] = [mid, mid, mid, mid]
            else:
                x = dct[b]
                if mid > x[1]:
                    x[1] = mid
                if mid < x[2]:
                    x[2] = mid
                x[3] = mid

    h1_keys = sorted(h1_d.keys())
    m30_keys = sorted(m30_d.keys())
    h1_pos = {k: idx for idx, k in enumerate(h1_keys)}
    m30_pos = {k: idx for idx, k in enumerate(m30_keys)}
    h1_closes = [h1_d[k][3] for k in h1_keys]

    warmup = ma_n + lb
    trades = []
    funnel = {"rows": n, "scanned": 0, "filtered_range": 0, "filtered_m30": 0, "entered": 0}
    cur_legs = []
    cur_dir = 0
    best_px = None
    had_pb = False
    started = False

    for i in range(warmup, n - 1, step):
        funnel["scanned"] += 1
        ts = ts_list[i]
        h1_b = int(ts // 3600)
        hi_idx = h1_pos.get(h1_b, -1)
        if hi_idx < 21:
            continue
        trend = H1TrendDetector.calculate_trend(h1_closes[max(0, hi_idx - 60):hi_idx], cfg)
        d = 1 if trend == TrendState.BULLISH else (-1 if trend == TrendState.BEARISH else 0)
        if d == 0:
            cur_legs = []
            cur_dir = 0
            best_px = None
            had_pb = False
            started = False
            continue

        d0 = (pref[i + 1] - pref[i + 1 - ma_n]) - (pref[i + 1 - lb] - pref[i + 1 - ma_n - lb])
        if d * d0 <= 0:
            continue

        if cur_dir != 0 and d != cur_dir:
            cur_legs = []
            best_px = None
            had_pb = False
            started = False
        cur_dir = d

        mid_i = mids[i]
        if best_px is None:
            best_px = mid_i
        else:
            if d == 1:
                if mid_i > best_px:
                    best_px = mid_i
                if best_px - mid_i >= pb_usd:
                    had_pb = True
            else:
                if mid_i < best_px:
                    best_px = mid_i
                if mid_i - best_px >= pb_usd:
                    had_pb = True

        e_px = asks[i] if d == 1 else bids[i]
        if before_pb_only and not started and had_pb:
            continue
        if cur_legs and abs(e_px - cur_legs[-1]) < min_dist:
            continue
        if len(cur_legs) >= max_legs:
            continue

        w0 = max(0, i - 300)
        rng = max(mids[w0:i + 1]) - min(mids[w0:i + 1])
        if rng < min_rng:
            funnel["filtered_range"] += 1
            continue

        if use_m30_sr:
            m30_b = int(ts // 1800)
            mi_idx = m30_pos.get(m30_b, -1)
            if mi_idx < 1:
                funnel["filtered_m30"] += 1
                continue
            pm = m30_d[m30_keys[mi_idx - 1]]
            if not ((d == 1 and e_px > pm[1]) or (d == -1 and e_px < pm[2])):
                funnel["filtered_m30"] += 1
                continue

        if ma2_dir_filter:
            lb2 = max(1, ma2_filter_win // 3)
            if i < ma2_filter_win + lb2:
                continue
            d_ma2 = (pref[i + 1] - pref[i + 1 - ma2_filter_win]) - (pref[i + 1 - lb2] - pref[i + 1 - ma2_filter_win - lb2])
            if d * d_ma2 <= 0:
                continue

        started = True

        i_out = n - 1
        for k in range(i + 1, n):
            dk = (pref[k + 1] - pref[k + 1 - ma_n]) - (pref[k + 1 - lb] - pref[k + 1 - ma_n - lb])
            if (d == 1 and dk < 0) or (d == -1 and dk > 0):
                i_out = k
                break
        ex_px = bids[i_out] if d == 1 else asks[i_out]
        pnl = d * (ex_px - e_px) * lot * contract_value
        cur_legs.append(e_px)
        trades.append({
            "entry_ts": float(ts_list[i]),
            "exit_ts": float(ts_list[i_out]),
            "candle_ts": int(ts_list[i] // 60) * 60,
            "side": "buy" if d == 1 else "sell",
            "lot": lot,
            "entry": round(e_px, 4),
            "exit": round(ex_px, 4),
            "gross_usd": round(pnl, 2),
            "commission_usd": 0.0,
            "net_usd": round(pnl, 2),
            "reason": f"pro_trend_q75_leg{len(cur_legs)}",
            "_i_out": i_out,
            "_d": d,
            "_e_px": e_px,
        })
        funnel["entered"] += 1

    if exit_comb_mode and trades:
        baskets = {}
        for tr in trades:
            baskets.setdefault((tr["_i_out"], tr["_d"]), []).append(tr)
        for (i1, d), b_trs in baskets.items():
            if i1 >= n - 1:
                continue
            bp = sum(tr["net_usd"] for tr in b_trs)
            if bp >= 0:
                continue
            all_loss = all(tr["net_usd"] < 0 for tr in b_trs)
            chosen_idx = i1
            if all_loss and exit_max_flips > 1:
                exit_idxs = [i1]
                cur_k = i1
                for _ in range(exit_max_flips - 1):
                    i_re = None
                    for k in range(cur_k + 1, n):
                        dk = (pref[k + 1] - pref[k + 1 - ma_n]) - (pref[k + 1 - lb] - pref[k + 1 - ma_n - lb])
                        if d * dk > 0:
                            i_re = k
                            break
                    if i_re is None:
                        break
                    i_nx = n - 1
                    for k in range(i_re + 1, n):
                        dk = (pref[k + 1] - pref[k + 1 - ma_n]) - (pref[k + 1 - lb] - pref[k + 1 - ma_n - lb])
                        if d * dk < 0:
                            i_nx = k
                            break
                    exit_idxs.append(i_nx)
                    cur_k = i_nx
                chosen_idx = exit_idxs[-1]
                for ei in exit_idxs[1:]:
                    exj = bids[ei] if d == 1 else asks[ei]
                    pj = sum(d * (exj - tr["_e_px"]) * lot * contract_value for tr in b_trs)
                    if pj >= exit_tp_usd:
                        chosen_idx = ei
                        break
            elif exit_wait_sec > 0:
                end_t = float(ts_list[i1]) + exit_wait_sec
                chosen_idx = n - 1
                for k in range(i1 + 1, n, 10):
                    exk = bids[k] if d == 1 else asks[k]
                    pk = sum(d * (exk - tr["_e_px"]) * lot * contract_value for tr in b_trs)
                    if pk >= exit_tp_usd or float(ts_list[k]) >= end_t:
                        chosen_idx = k
                        break
            exf = bids[chosen_idx] if d == 1 else asks[chosen_idx]
            exf_ts = float(ts_list[chosen_idx])
            tag = "_comb_f3" if all_loss else "_comb_w"
            for tr in b_trs:
                npnl = d * (exf - tr["_e_px"]) * lot * contract_value
                tr["exit_ts"] = exf_ts
                tr["exit"] = round(exf, 4)
                tr["gross_usd"] = round(npnl, 2)
                tr["net_usd"] = round(npnl, 2)
                tr["reason"] = tr["reason"] + tag

    for tr in trades:
        tr.pop("_i_out", None)
        tr.pop("_d", None)
        tr.pop("_e_px", None)
    return trades, funnel


def _run_pro_trend_m1(rows, params, contract_value=100.0):
    """Strictly causal M1 time-based ProTrend motor (Sandbox == Studio == MT5)."""
    from .pro_trend_starter import ProTrendStarterConfig, H1TrendDetector, TrendState

    funnel = {"scanned": 0, "entered": 0}
    if not rows:
        return [], funnel

    preset = str(params.get("preset", "50_200_120"))
    presets = {
        "50_200_120":  (50, 200, 2.0, 120),
        "100_200_120": (100, 200, 2.0, 120),
        "60_83_0":     (60, 83, 2.0, 0),
    }
    ma1, ma2, pb_usd, wait_min = presets.get(preset, (50, 200, 2.0, 120))
    ma1 = max(2, int(params.get("ma1_min", ma1)))
    ma2 = max(2, int(params.get("ma2_min", ma2)))
    pb_usd = float(params.get("pullback_usd", pb_usd))
    wait_min = max(0, int(params.get("exit_wait_min", wait_min)))
    lb1 = max(1, ma1 // 3)
    lb2 = max(1, ma2 // 3)
    min_rng = float(params.get("min_5m_range", 7.0))
    rng_win_min = max(1, int(params.get("rng_win_min", 5)))
    raw_srh = params.get("session_reset_hours", "")
    if isinstance(raw_srh, str):
        reset_hours = {int(x.strip()) for x in raw_srh.split(",") if x.strip().isdigit()}
    elif isinstance(raw_srh, (list, tuple, set)):
        reset_hours = {int(x) for x in raw_srh}
    else:
        reset_hours = set()
    min_dist = float(params.get("min_leg_dist", 3.0))
    max_legs = max(1, int(params.get("max_legs", 6)))
    tp_usd = float(params.get("tp_usd", 10.0))
    lot = float(params.get("lot", 0.01))
    h1_thresh = float(params.get("h1_thresh_pips", 1.0))

    bars = {}
    for r in rows:
        ts, b, a = float(r[0]), float(r[1]), float(r[2])
        m = int(ts // 60)
        mid = 0.5 * (b + a)
        if m not in bars:
            bars[m] = [ts, b, a, mid, mid, mid]
        else:
            x = bars[m]
            x[0] = ts; x[1] = b; x[2] = a; x[3] = mid
            if mid > x[4]: x[4] = mid
            if mid < x[5]: x[5] = mid
    m1 = [bars[k] for k in sorted(bars.keys())]
    n = len(m1)
    warm = max(ma1 + lb1, ma2 + lb2) + 1
    if n <= warm + 2:
        return [], funnel

    pref = [0.0] * (n + 1)
    h1_d = {}; m30_d = {}
    for i, x in enumerate(m1):
        pref[i + 1] = pref[i] + x[3]
        h1_d[int(x[0] // 3600)] = x[3]
        mb = int(x[0] // 1800)
        if mb not in m30_d:
            m30_d[mb] = [x[3], x[4], x[5]]
        else:
            if x[4] > m30_d[mb][1]: m30_d[mb][1] = x[4]
            if x[5] < m30_d[mb][2]: m30_d[mb][2] = x[5]
    h1_keys = sorted(h1_d.keys()); h1_pos = {k: idx for idx, k in enumerate(h1_keys)}
    h1_closes = [h1_d[k] for k in h1_keys]
    m30_keys = sorted(m30_d.keys()); m30_pos = {k: idx for idx, k in enumerate(m30_keys)}
    cfg = ProTrendStarterConfig(h1_ema_period=20, h1_sma_period=20, h1_trend_threshold_pips=h1_thresh)

    cur_legs = []; cur_dir = 0; best_px = None; had_pb = False; started = False
    baskets = {}
    prev_hr = -1
    for i in range(warm, n - 1):
        funnel["scanned"] += 1
        ts, b, a, mid, _, _ = m1[i]
        if reset_hours:
            hr = int((ts % 86400) // 3600)
            if hr != prev_hr and hr in reset_hours and not cur_legs:
                best_px = None; had_pb = False; started = False
            prev_hr = hr
        hi = h1_pos[int(ts // 3600)]
        if hi < 21:
            continue
        tr = H1TrendDetector.calculate_trend(h1_closes[max(0, hi - 60):hi], cfg)
        d = 1 if tr == TrendState.BULLISH else (-1 if tr == TrendState.BEARISH else 0)
        if d == 0:
            cur_legs = []; cur_dir = 0; best_px = None; had_pb = False; started = False
            continue
        d0 = (pref[i + 1] - pref[i + 1 - ma1]) - (pref[i + 1 - lb1] - pref[i + 1 - ma1 - lb1])
        if d * d0 <= 0:
            continue
        if cur_dir != 0 and d != cur_dir:
            cur_legs = []; best_px = None; had_pb = False; started = False
        cur_dir = d

        if best_px is None:
            best_px = mid
        else:
            if d == 1:
                if mid > best_px: best_px = mid
                if best_px - mid >= pb_usd: had_pb = True
            else:
                if mid < best_px: best_px = mid
                if mid - best_px >= pb_usd: had_pb = True

        e_px = a if d == 1 else b
        if not started and had_pb:
            continue
        if cur_legs and abs(e_px - cur_legs[-1]) < min_dist:
            continue
        if len(cur_legs) >= max_legs:
            continue
        w0 = max(0, i - rng_win_min)
        if max(x[4] for x in m1[w0:i + 1]) - min(x[5] for x in m1[w0:i + 1]) < min_rng:
            continue
        mi = m30_pos.get(int(ts // 1800), -1)
        if mi < 1:
            continue
        pm = m30_d[m30_keys[mi - 1]]
        if not ((d == 1 and e_px > pm[1]) or (d == -1 and e_px < pm[2])):
            continue
        d_ma2 = (pref[i + 1] - pref[i + 1 - ma2]) - (pref[i + 1 - lb2] - pref[i + 1 - ma2 - lb2])
        if d * d_ma2 <= 0:
            continue

        started = True
        cur_legs.append(e_px)
        i_out = n - 1
        for k in range(i + 1, n):
            dk = (pref[k + 1] - pref[k + 1 - ma1]) - (pref[k + 1 - lb1] - pref[k + 1 - ma1 - lb1])
            if d * dk < 0:
                i_out = k
                break
        baskets.setdefault((i_out, d), []).append((ts, e_px, len(cur_legs)))

    trades = []
    for (i1, d), legs in sorted(baskets.items()):
        ex1 = m1[i1][1] if d == 1 else m1[i1][2]
        bp = sum(d * (ex1 - lp) * lot * contract_value for _, lp, _ in legs)
        chosen = i1
        if bp < 0 and wait_min > 0 and i1 < n - 1:
            end_i = min(n - 1, i1 + wait_min)
            chosen = end_i
            for k in range(i1 + 1, end_i + 1):
                exk = m1[k][1] if d == 1 else m1[k][2]
                pk = sum(d * (exk - lp) * lot * contract_value for _, lp, _ in legs)
                if pk >= tp_usd:
                    chosen = k
                    break
        ex_px = m1[chosen][1] if d == 1 else m1[chosen][2]
        ex_ts = m1[chosen][0]
        for e_ts, e_px, leg_n in legs:
            pnl = d * (ex_px - e_px) * lot * contract_value
            trades.append({
                "entry_ts": float(e_ts),
                "exit_ts": float(ex_ts),
                "candle_ts": int(e_ts // 60) * 60,
                "side": "buy" if d == 1 else "sell",
                "lot": lot,
                "entry": round(e_px, 4),
                "exit": round(ex_px, 4),
                "gross_usd": round(pnl, 2),
                "commission_usd": 0.0,
                "net_usd": round(pnl, 2),
                "reason": f"pro_trend_m1_{preset}_leg{leg_n}",
            })
            funnel["entered"] += 1
    trades.sort(key=lambda x: x["entry_ts"])
    return trades, funnel


_RUNNERS = {
    "cfar_user": lambda rows, p, cv: _run_cross_family(rows, p, cv, with_gs4=True),
    "v2_ribbon": lambda rows, p, cv: _run_v2_ribbon(rows, p, cv),
    "amir_basket": _run_amir_basket,
    "phase10_amir_gs": _run_phase10_amir_gs,
    "ma3000_h1_be": _run_ma3000_h1_be,
    "pro_trend_q75": lambda rows, p, cv: _run_pro_trend_m1(rows, p, cv) if p.get("use_m1_mode", True) else _run_pro_trend_q75(rows, p, cv),
    "pro_trend_m1": _run_pro_trend_m1,
    "cross": lambda rows, p, cv: _run_cross_family(rows, p, cv, with_gs4=False),
    "cfar_diff": _run_cfar_diff,
    "speed": _run_speed,
}


def _run_compound_ptq_u4(rows, params, contract_value=100.0):
    """Compound motor: pro_trend_q75 (M1 10m/$6) + user4 basket (850/5000/1000, 4 legs/$5/120m)."""
    import bisect as _bisect

    if not rows:
        return [], {"scanned": 0, "entered": 0}
    lot_base = float(params.get("lot", 0.01))
    pyramid = bool(params.get("pyramid_lot", True))
    _PTQ_SEQ = [0.01, 0.15, 0.15, 0.11, 0.11, 0.06, 0.06, 0.01]
    _U4_SEQ = [0.01, 0.02, 0.02, 0.02, 0.04, 0.04]
    ts_list = [float(r[0]) for r in rows]
    n = len(rows)
    u4_hold_ma = int(params.get("u4_hold_ma_win", 3000))
    u4_hold_lb = max(1, u4_hold_ma // 3)
    win_ma = int(params.get("win_hold_ma_win", 50000))
    win_lb = max(1, win_ma // 3)
    ptq_wh_s = max(0, int(params.get("ptq_win_hold_min", 180))) * 60.0
    u4_wh_s = max(0, int(params.get("u4_win_hold_min", 120))) * 60.0
    ptq_entry_ma = int(params.get("ptq_entry_ma_win", 62000))
    u4_entry_ma = int(params.get("u4_entry_ma_win", 52000))
    _m1_d = {}
    for _r in rows:
        _m1_d[int(float(_r[0]) // 60)] = 0.5 * (float(_r[1]) + float(_r[2]))
    _m1_keys = sorted(_m1_d.keys())
    _m1_pos = {_k: _idx for _idx, _k in enumerate(_m1_keys)}
    _m1_pref = [0.0] * (len(_m1_keys) + 1)
    for _idx, _k in enumerate(_m1_keys):
        _m1_pref[_idx + 1] = _m1_pref[_idx] + _m1_d[_k]

    def _m1_slope(ts_val, win_sec):
        if win_sec <= 0:
            return 0.0
        wm = max(2, int(round(win_sec / 60.0)))
        lb = max(1, wm // 3)
        idx = _m1_pos.get(int(ts_val // 60), -1)
        if idx < wm + lb:
            return 0.0
        return (_m1_pref[idx + 1] - _m1_pref[idx + 1 - wm]) - (_m1_pref[idx + 1 - lb] - _m1_pref[idx + 1 - wm - lb])
    pref = [0.0] * (n + 1)
    if u4_hold_ma > 0 or win_ma > 0 or ptq_entry_ma > 0 or u4_entry_ma > 0:
        for _i, _r in enumerate(rows):
            pref[_i + 1] = pref[_i] + 0.5 * (float(_r[1]) + float(_r[2]))

    # 1) pro_trend_q75 M1
    ptq_p = {
        "use_m1_mode": True,
        "ma1_min": int(params.get("ptq_ma1_min", 50)),
        "ma2_min": int(params.get("ptq_ma2_min", 200)),
        "pullback_usd": float(params.get("ptq_pb_usd", 2.0)),
        "exit_wait_min": int(params.get("ptq_wait_min", 120)),
        "rng_win_min": int(params.get("ptq_rng_win_min", 10)),
        "min_5m_range": float(params.get("ptq_min_rng", 6.0)),
        "min_leg_dist": float(params.get("ptq_min_dist", 3.0)),
        "max_legs": int(params.get("ptq_max_legs", 6)),
        "tp_usd": float(params.get("ptq_tp_usd", 10.0)),
        "lot": lot_base,
    }
    ptq_trs, ptq_f = _run_pro_trend_m1(rows, ptq_p, contract_value)
    trades = []
    ptq_b = {}
    for t in ptq_trs:
        ptq_b.setdefault((float(t["exit_ts"]), t["side"]), []).append(t)
    for (_xt, side), legs in ptq_b.items():
        legs.sort(key=lambda x: float(x["entry_ts"]))
        d = 1 if side == "buy" else -1
        if ptq_entry_ma > 0:
            _elb = max(1, ptq_entry_ma // 3)
            _i0 = _bisect.bisect_left(ts_list, float(legs[0]["entry_ts"]))
            if _i0 >= ptq_entry_ma + _elb:
                _esl = (pref[_i0 + 1] - pref[_i0 + 1 - ptq_entry_ma]) - (pref[_i0 + 1 - _elb] - pref[_i0 + 1 - ptq_entry_ma - _elb])
                if d * _esl < 0:
                    continue
        lots = [lot_base]
        for i in range(1, len(legs)):
            cur_e = float(legs[i]["entry"])
            all_win = all(d * (cur_e - float(legs[j]["entry"])) > 0 for j in range(i))
            if pyramid and all_win:
                lots.append(_PTQ_SEQ[i] if i < len(_PTQ_SEQ) else lot_base)
            else:
                lots.append(lot_base)
        ex_ts = float(_xt); ex_px = float(legs[0]["exit"])
        bp_win = sum(float(t["net_usd"]) * (lt / lot_base) for t, lt in zip(legs, lots)) if lot_base > 0 else 0.0
        if bp_win > 0 and ptq_wh_s > 0 and win_ma > 0:
            i1 = min(n - 1, _bisect.bisect_right(ts_list, ex_ts) - 1)
            if i1 < n - 1 and d * _m1_slope(float(rows[i1][0]), win_ma) > 0:
                end_i = min(n - 1, _bisect.bisect_right(ts_list, float(rows[i1][0]) + ptq_wh_s) - 1)
                for k in range(i1 + 1, end_i + 1, 30):
                    exk = float(rows[k][1] if d == 1 else rows[k][2])
                    pk = sum(d * (exk - float(t["entry"])) * (lt * contract_value) for t, lt in zip(legs, lots))
                    ex_ts = float(rows[k][0]); ex_px = exk
                    if pk <= 0:
                        break
        for t, lt in zip(legs, lots):
            t2 = dict(t)
            t2["exit_ts"] = ex_ts
            t2["exit"] = round(ex_px, 2)
            t2["net_usd"] = round(d * (ex_px - float(t["entry"])) * (lt * contract_value), 2)
            t2["lot"] = lt
            t2["reason"] = f"cmp_ptq_{t.get('reason', '')}"
            trades.append(t2)

    # 2) user4 basket
    u4_p = {
        "ma1": int(params.get("u4_ma1", 850)),
        "ma2": int(params.get("u4_ma2", 5000)),
        "dir_lb": int(params.get("u4_dir_lb", 4)),
        "exit_lb": int(params.get("u4_exit_lb", 200)),
        "ma4": int(params.get("u4_ma4", 20)),
        "gs_thr_on": True,
        "gs_thr": float(params.get("u4_gs_thr", 1000)),
        "gs_acc": True,
        "gs_lb": int(params.get("u4_gs_lb", 200)),
        "gs_avg": int(params.get("u4_gs_avg", 4)),
        "gs_sum": int(params.get("u4_gs_sum", 1000)),
        "gs4_thr": float(params.get("u4_gs4_thr", 250)),
        "gs4_lb": int(params.get("u4_gs4_lb", 20)),
        "gs4_avg": int(params.get("u4_gs4_avg", 4)),
        "gs4_sum": int(params.get("u4_gs4_sum", 1000)),
        "align": False,
        "oppose": False,
        "exit_mode": "xflip",
        "arm_entry": False,
        "lot": lot_base,
        "commission": 0.0,
    }
    u4_trs, _ = _run_cross_family(rows, u4_p, contract_value, with_gs4=True)
    ts_list = [float(r[0]) for r in rows]
    n = len(rows)
    u4_max_legs = max(1, int(params.get("u4_max_legs", 6)))
    u4_step = float(params.get("u4_step_usd", 3.0))
    u4_wait_s = max(0, int(params.get("u4_wait_min", 120))) * 60.0
    u4_tp = float(params.get("u4_tp_usd", 10.0))
    u4_hold_ma = int(params.get("u4_hold_ma_win", 3000))
    u4_hold_lb = max(1, u4_hold_ma // 3)
    win_ma = int(params.get("win_hold_ma_win", 50000))
    win_lb = max(1, win_ma // 3)
    ptq_wh_s = max(0, int(params.get("ptq_win_hold_min", 180))) * 60.0
    u4_wh_s = max(0, int(params.get("u4_win_hold_min", 120))) * 60.0
    pref = [0.0] * (n + 1)
    if u4_hold_ma > 0 or win_ma > 0:
        for _i, _r in enumerate(rows):
            pref[_i + 1] = pref[_i] + 0.5 * (float(_r[1]) + float(_r[2]))

    for t in u4_trs:
        et = float(t["entry_ts"]); xt = float(t["exit_ts"])
        side = t["side"]; d = 1 if side == "buy" else -1
        i0 = _bisect.bisect_left(ts_list, et)
        i1 = min(n - 1, _bisect.bisect_right(ts_list, xt) - 1)
        if i1 <= i0:
            continue
        if u4_entry_ma > 0:
            if d * _m1_slope(float(rows[i0][0]), u4_entry_ma) < 0:
                continue
        legs = [(float(rows[i0][0]), float(rows[i0][2] if d == 1 else rows[i0][1]))]
        lots = [lot_base]
        for k in range(i0 + 1, i1, 10):
            if len(legs) >= u4_max_legs:
                break
            px = float(rows[k][2] if d == 1 else rows[k][1])
            if abs(px - legs[-1][1]) >= u4_step and d * (px - legs[-1][1]) > 0:
                idx = len(legs)
                legs.append((float(rows[k][0]), px))
                lots.append((_U4_SEQ[idx] if idx < len(_U4_SEQ) else lot_base) if pyramid else lot_base)
        ex1 = float(rows[i1][1] if d == 1 else rows[i1][2])
        bp1 = sum(d * (ex1 - lp) * (lot_base * contract_value) for _, lp in legs)
        ex_ts = float(rows[i1][0]); ex_px = ex1
        aligned_hold = True
        if u4_hold_ma > 0:
            aligned_hold = (d * _m1_slope(float(rows[i1][0]), u4_hold_ma) > 0)
        if bp1 < 0 and u4_wait_s > 0 and aligned_hold and i1 < n - 1:
            end_i = min(n - 1, _bisect.bisect_right(ts_list, float(rows[i1][0]) + u4_wait_s) - 1)
            ex_ts = float(rows[end_i][0])
            ex_px = float(rows[end_i][1] if d == 1 else rows[end_i][2])
            for k in range(i1 + 1, end_i + 1, 30):
                exk = float(rows[k][1] if d == 1 else rows[k][2])
                if sum(d * (exk - lp) * (lot_base * contract_value) for _, lp in legs) >= u4_tp:
                    ex_ts = float(rows[k][0]); ex_px = exk
                    break
        elif bp1 > 0 and u4_wh_s > 0 and win_ma > 0 and i1 < n - 1:
            if d * _m1_slope(float(rows[i1][0]), win_ma) > 0:
                end_i = min(n - 1, _bisect.bisect_right(ts_list, float(rows[i1][0]) + u4_wh_s) - 1)
                for k in range(i1 + 1, end_i + 1, 30):
                    exk = float(rows[k][1] if d == 1 else rows[k][2])
                    pk = sum(d * (exk - lp) * (lt * contract_value) for (_, lp), lt in zip(legs, lots))
                    ex_ts = float(rows[k][0]); ex_px = exk
                    if pk <= 0:
                        break
        for (lts, lpx), lt in zip(legs, lots):
            net = d * (ex_px - lpx) * (lt * contract_value)
            trades.append({
                "entry_ts": lts, "exit_ts": ex_ts, "side": side,
                "entry": round(lpx, 2), "exit": round(ex_px, 2),
                "net_usd": round(net, 2), "lot": lt,
                "reason": f"cmp_u4_L{len(legs)}",
            })

    trades.sort(key=lambda x: float(x["entry_ts"]))
    return trades, {"scanned": ptq_f.get("scanned", 0), "entered": len(trades)}


_RUNNERS["compound_ptq_u4"] = _run_compound_ptq_u4


def _day_gate_stats(rows):
    """Per-UTC-day regime stats for the day gate: directional efficiency
    |close-open|/range, day range ($), MA850/MA5000 cross count (sine
    detector: many crosses = oscillatory day)."""
    mids = [(b + a) / 2.0 for _ts, b, a in rows]
    n = len(mids)
    pref = _prefix(mids)
    ma_f = _ma_array(pref, 850, n)
    ma_s = _ma_array(pref, 5000, n)
    days = {}
    last_sign = 0
    for i, (ts, _b, _a) in enumerate(rows):
        day = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
        d = days.get(day)
        if d is None:
            d = days[day] = [mids[i], mids[i], mids[i], mids[i], 0]  # hi lo first last crosses
        if mids[i] > d[0]:
            d[0] = mids[i]
        if mids[i] < d[1]:
            d[1] = mids[i]
        d[3] = mids[i]
        mf, ms = ma_f[i], ma_s[i]
        if mf is not None and ms is not None:
            s = 1 if mf > ms else (-1 if mf < ms else 0)
            if s != 0:
                if last_sign != 0 and s != last_sign:
                    d[4] += 1
                last_sign = s
    out = {}
    for day, (hi, lo, first, last, crosses) in days.items():
        rng = hi - lo
        out[day] = {
            "range": rng,
            "eff": abs(last - first) / rng if rng > 0 else 0.0,
            "crosses": crosses,
        }
    return out


def _passes_day_gate(day_stats, params):
    eff_min = _maybe_f(params, "day_eff_min")
    range_min = _maybe_f(params, "day_range_min")
    cross_max = params.get("day_cross_max")
    if eff_min is None and range_min is None and (cross_max is None or cross_max == ""):
        return True
    if day_stats is None:
        return False
    if eff_min is not None and day_stats["eff"] < eff_min:
        return False
    if range_min is not None and day_stats["range"] < range_min:
        return False
    if cross_max is not None and cross_max != "" and day_stats["crosses"] > int(cross_max):
        return False
    return True


def _blocked_by_higher(trade, higher_trades):
    for ht in higher_trades:
        if ht["side"] == trade["side"]:
            continue
        if trade["entry_ts"] < ht["exit_ts"] and ht["entry_ts"] < trade["exit_ts"]:
            return True
    return False



def preset_to_motor_params(cfar_settings):
    """Convert a saved studio CFAR-tab profile (`cfar_settings` dict from
    vc-jooon4.json / vc-jooon35.json) into motors.run_motors params.

    Uses the saved per-chart gradient lookbacks the repo engine ignores:
    GS1 lookback = ma3_grad_lookback, GS4 lookback = grad4_lookback.
    """
    c = cfar_settings or {}
    gs_thr = c.get("grad_sum_threshold")
    return {
        "ma1": c.get("ma_period", 850),
        "ma2": c.get("ma_exit_period", 5000),
        "dir_lb": c.get("direction_lookback_ticks", 4),
        "exit_lb": c.get("ma_exit_grad_lookback", 200),
        "ma4": c.get("ma4_period", 20),
        "gs_thr_on": gs_thr is not None,
        "gs_thr": gs_thr,
        "gs_acc": bool(c.get("grad_sum_acc_on")),
        "gs_lb": c.get("ma3_grad_lookback", c.get("direction_lookback_ticks", 4)),
        "gs_avg": c.get("grad_avg_n", 4),
        "gs_sum": c.get("grad_sum_points", 1000),
        "gs4_thr": c.get("grad4_threshold"),
        "gs4_lb": c.get("grad4_lookback", c.get("direction_lookback_ticks", 4)),
        "gs4_avg": c.get("grad4_avg_n", 4),
        "gs4_sum": c.get("grad4_sum_points", 1000),
        "align": bool(c.get("ma_dir_align_entry")),
        "oppose": bool(c.get("ma_dir_oppose_entry")),
        "exit_mode": "xflip",
        "arm_entry": False,
        "lot": c.get("lot", 0.1),
        "commission": c.get("commission_round_turn_per_lot", 0.0),
    }

def run_motors(ticks, motors, seam_reset_ts=(), contract_value=100.0, one_second=True):
    """Run enabled motors in priority order with direction-aware arbitration.

    motors: list of dicts {id, name, type, enabled, priority, params{...}}.
    Returns list of per-motor result dicts (priority order), each with
    summary, trades (arbitration-filtered) and blocked count.
    """
    rows_all = _norm_ticks(ticks)
    if one_second:
        rows_all = _resample_1s(rows_all)
    seam_set = set(float(x) for x in (seam_reset_ts or ()))
    gate_stats = None  # computed lazily once if any motor uses the day gate
    ordered = sorted(
        (m for m in motors if isinstance(m, dict)),
        key=lambda m: (_i(m, "priority", 99), str(m.get("id", ""))),
    )
    results = []
    higher = []  # (side-filtered accepted trades of higher-priority motors)
    for m in ordered:
        mid = str(m.get("id", ""))
        mtype = str(m.get("type", ""))
        params = m.get("params") if isinstance(m.get("params"), dict) else {}
        base = {
            "id": mid, "name": str(m.get("name") or mid), "type": mtype,
            "priority": _i(m, "priority", 99), "enabled": bool(m.get("enabled")),
            "trades": [], "blocked": 0, "day_blocked": 0, "funnel": {}, "summary": summarize([]),
        }
        if not base["enabled"]:
            results.append(base)
            continue
        runner = _RUNNERS.get(mtype)
        if runner is None:
            base["error"] = f"unknown motor type {mtype!r}"
            results.append(base)
            continue
        all_trades, funnel = [], {}
        for seg in _segments(rows_all, seam_set):
            if len(seg) < 3:
                continue
            t, f = runner(seg, params, float(contract_value))
            all_trades.extend(t)
            for k, v in f.items():
                if k.endswith("_max"):
                    funnel[k] = max(funnel.get(k, 0), v)
                else:
                    funnel[k] = funnel.get(k, 0) + v
        # keep the diff-threshold reference warm for big windows (parity with tab)
        _ = compute_cfar_thresholds  # imported for API parity; diff motor uses center
        # day-regime gate (ex-post day selection, as in the user's selective
        # testing): drop trades whose entry day fails the motor's day gate.
        day_blocked = 0
        if any(params.get(k) not in (None, "") for k in
               ("day_eff_min", "day_range_min", "day_cross_max")):
            if gate_stats is None:
                gate_stats = _day_gate_stats(rows_all)
            filtered = []
            for t in all_trades:
                day = datetime.fromtimestamp(t["entry_ts"], timezone.utc).date().isoformat()
                if _passes_day_gate(gate_stats.get(day), params):
                    filtered.append(t)
                else:
                    day_blocked += 1
            all_trades = filtered
        kept, blocked = [], 0
        for t in all_trades:
            if _blocked_by_higher(t, higher):
                blocked += 1
            else:
                kept.append(t)
        higher.extend(kept)
        base.update({"trades": kept, "blocked": blocked, "day_blocked": day_blocked,
                     "funnel": funnel,
                     "summary": summarize(kept)})
        results.append(base)
    return results
