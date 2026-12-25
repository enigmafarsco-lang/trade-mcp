from __future__ import annotations

import pickle
from dataclasses import dataclass
from typing import List, Optional


@dataclass
class Candle:
    time: int
    open: float
    high: float
    low: float
    close: float


@dataclass
class Setup:
    action: str
    limit_price: float
    stop_loss: float
    tp1: float
    tp2: float
    risk: float
    created_i: int
    expire_i: int


def ema_series(vals: List[float], period: int) -> List[Optional[float]]:
    n = len(vals)
    out: List[Optional[float]] = [None] * n
    if n < period:
        return out
    k = 2.0 / (period + 1.0)
    e = sum(vals[:period]) / period
    out[period - 1] = e
    for j in range(period, n):
        e = vals[j] * k + e * (1.0 - k)
        out[j] = e
    return out


def atr_series(cs: List[Candle], period: int = 14) -> List[Optional[float]]:
    n = len(cs)
    if n < period:
        return [None] * n
    tr = [cs[0].high - cs[0].low]
    for j in range(1, n):
        pc = cs[j - 1].close
        tr.append(max(cs[j].high - cs[j].low, abs(cs[j].high - pc), abs(cs[j].low - pc)))
    out: List[Optional[float]] = [None] * n
    k = 1.0 / period
    a = sum(tr[:period]) / period
    out[period - 1] = a
    for j in range(period, n):
        a += k * (tr[j] - a)
        out[j] = a
    return out


def median(vals: List[float]) -> float:
    s = sorted(vals)
    n = len(s)
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


class AmirV6LimitEngine:
    def __init__(
        self,
        ema_fast: int = 20,
        ema_slow: int = 50,
        slope_bars: int = 3,
        swing_lookback: int = 5,
        min_body_ratio: float = 0.70,
        close_pos_min: float = 0.75,
        atr_expand: float = 1.15,
        breakout_buffer_atr: float = 0.10,
        retest_offset_atr: float = 0.05,
        pending_ttl_bars: int = 6,
        max_extension_atr15: float = 1.8,
        atr_regime_window: int = 100,
        atr_floor_frac: float = 0.90,
        min_risk_x_spread: float = 8.0,
        tp1_r: float = 1.5,
        tp2_r: float = 3.0,
        sl_buffer_atr: float = 0.10,
    ):
        self.ema_fast = ema_fast
        self.ema_slow = ema_slow
        self.slope_bars = slope_bars
        self.swing_lookback = swing_lookback
        self.min_body_ratio = min_body_ratio
        self.close_pos_min = close_pos_min
        self.atr_expand = atr_expand
        self.breakout_buffer_atr = breakout_buffer_atr
        self.retest_offset_atr = retest_offset_atr
        self.pending_ttl_bars = pending_ttl_bars
        self.max_extension_atr15 = max_extension_atr15
        self.atr_regime_window = atr_regime_window
        self.atr_floor_frac = atr_floor_frac
        self.min_risk_x_spread = min_risk_x_spread
        self.tp1_r = tp1_r
        self.tp2_r = tp2_r
        self.sl_buffer_atr = sl_buffer_atr

    def step(self, m5: List[Candle], m15: List[Candle], spread: float, bar_index: int) -> Optional[Setup]:
        need = max(self.swing_lookback + 2, self.ema_slow + self.slope_bars + 2)
        if len(m5) < need or len(m15) < need:
            return None

        c15 = [c.close for c in m15]
        ef = ema_series(c15, self.ema_fast)
        es = ema_series(c15, self.ema_slow)
        i = len(c15) - 1
        if ef[i] is None or es[i] is None or ef[i - self.slope_bars] is None:
            return None
        f, s = ef[i], es[i]
        slope = f - ef[i - self.slope_bars]
        if f > s and slope > 0 and c15[i] > s:
            trend = 1
        elif f < s and slope < 0 and c15[i] < s:
            trend = -1
        else:
            return None

        atr5_s = atr_series(m5, 14)
        a5 = atr5_s[-1]
        if not a5 or a5 <= 0:
            return None
        recent = [x for x in atr5_s[-self.atr_regime_window:] if x]
        if len(recent) >= 50 and a5 < self.atr_floor_frac * median(recent):
            return None

        price = m5[-1].close
        if trend == 1 and (price - f) > self.max_extension_atr15 * a5:
            return None
        if trend == -1 and (f - price) > self.max_extension_atr15 * a5:
            return None

        trig = m5[-1]
        rng = trig.high - trig.low
        body = abs(trig.close - trig.open)
        if rng <= 0 or rng < self.atr_expand * a5:
            return None
        if body / rng < self.min_body_ratio:
            return None
        if trend == 1 and (trig.close - trig.low) / rng < self.close_pos_min:
            return None
        if trend == -1 and (trig.high - trig.close) / rng < self.close_pos_min:
            return None

        swing = m5[-(self.swing_lookback + 1):-1]
        buf = self.breakout_buffer_atr * a5
        if trend == 1:
            level = max(c.high for c in swing)
            if trig.close <= level + buf:
                return None
            entry = level + self.retest_offset_atr * a5
            sl = min(trig.low, level) - self.sl_buffer_atr * a5
            risk = entry - sl
            if risk <= 0 or risk < self.min_risk_x_spread * spread:
                return None
            return Setup("BUY", entry, sl, entry + self.tp1_r * risk, entry + self.tp2_r * risk, risk, bar_index, bar_index + self.pending_ttl_bars)
        else:
            level = min(c.low for c in swing)
            if trig.close >= level - buf:
                return None
            entry = level - self.retest_offset_atr * a5
            sl = max(trig.high, level) + self.sl_buffer_atr * a5
            risk = sl - entry
            if risk <= 0 or risk < self.min_risk_x_spread * spread:
                return None
            return Setup("SELL", entry, sl, entry - self.tp1_r * risk, entry - self.tp2_r * risk, risk, bar_index, bar_index + self.pending_ttl_bars)


MONTHS = [
    ("2026-07", "/tmp/2026-07-ticks.pkl"),
    ("2026-08", "/tmp/2026-08-ticks.pkl"),
    ("2026-09", "/tmp/sep_ticks.pkl"),
    ("2026-10", "/tmp/2026-10-ticks.pkl"),
    ("2026-11", "/tmp/2026-11-ticks.pkl"),
    ("2026-12", "/tmp/2026-12-ticks.pkl"),
]


def main():
    eng = AmirV6LimitEngine()
    modes = ["V6L_MA3000_EXIT", "V6L_TP1_1.5R", "V6L_PARTIAL_MA3000"]
    stats = {m: {x[0]: [] for x in MONTHS} for m in modes}
    mfe_rs = []

    for label, pkl_path in MONTHS:
        with open(pkl_path, "rb") as f:
            ticks = pickle.load(f)
        n = len(ticks)
        ts_list = [float(t.ts) for t in ticks]
        pref = [0.0] * (n + 1)
        m5_d, m15_d = {}, {}
        m5_start, m5_end = {}, {}
        for i, t in enumerate(ticks):
            mid = 0.5 * (float(t.bid) + float(t.ask))
            pref[i + 1] = pref[i] + mid
            ts_i = ts_list[i]
            for sec, dct in ((300, m5_d), (900, m15_d)):
                b = int(ts_i // sec)
                if b not in dct:
                    dct[b] = [mid, mid, mid, mid]
                else:
                    if mid > dct[b][1]: dct[b][1] = mid
                    if mid < dct[b][2]: dct[b][2] = mid
                    dct[b][3] = mid
            b5 = int(ts_i // 300)
            if b5 not in m5_start: m5_start[b5] = i
            m5_end[b5] = i

        m5_keys = sorted(m5_d.keys())
        m15_keys = sorted(m15_d.keys())
        m5_candles = [Candle(k, *m5_d[k]) for k in m5_keys]
        m15_candles = [Candle(k, *m15_d[k]) for k in m15_keys]

        pending: List[Setup] = []
        m15_idx = 0
        for j in range(60, len(m5_keys)):
            k_m5 = m5_keys[j]
            while m15_idx < len(m15_keys) and m15_keys[m15_idx] <= (k_m5 * 300) // 900:
                m15_idx += 1

            # Check fills of pending limit orders inside current M5 bar
            s_idx = m5_start[k_m5]
            e_idx = m5_end[k_m5]
            new_pending = []
            for st in pending:
                if j > st.expire_i:
                    continue
                d = 1 if st.action == "BUY" else -1
                fill_k = None
                for k in range(s_idx, e_idx + 1):
                    px = float(ticks[k].ask) if d == 1 else float(ticks[k].bid)
                    if (d == 1 and px <= st.limit_price) or (d == -1 and px >= st.limit_price):
                        fill_k = k
                        break
                if fill_k is None:
                    new_pending.append(st)
                    continue

                # Execute filled trade across all 3 exit modes
                e_px = st.limit_price
                tp1_hit = None
                sl_hit = None
                ma_hit = None
                mfe = 0.0
                for k in range(fill_k + 1, n):
                    px_k = float(ticks[k].bid) if d == 1 else float(ticks[k].ask)
                    fav = d * (px_k - e_px)
                    if fav > mfe: mfe = fav
                    if sl_hit is None and ((d == 1 and px_k <= st.stop_loss) or (d == -1 and px_k >= st.stop_loss)):
                        sl_hit = fav
                    if tp1_hit is None and ((d == 1 and px_k >= st.tp1) or (d == -1 and px_k <= st.tp1)):
                        tp1_hit = fav
                    if ma_hit is None and k >= 4000:
                        dk = (pref[k + 1] - pref[k + 1 - 3000]) - (pref[k + 1 - 1000] - pref[k + 1 - 4000])
                        if (d == 1 and dk < 0) or (d == -1 and dk > 0):
                            ma_hit = fav
                    if (sl_hit is not None or tp1_hit is not None) and ma_hit is not None:
                        break
                last_fav = d * ((float(ticks[n - 1].bid) if d == 1 else float(ticks[n - 1].ask)) - e_px)
                ma_val = ma_hit if ma_hit is not None else last_fav
                tp1_val = tp1_hit if (tp1_hit is not None and (sl_hit is None or tp1_hit > 0)) else (sl_hit if sl_hit is not None else last_fav)
                # Proper first-hit for TP1/SL
                first_tp_sl = last_fav
                for k in range(fill_k + 1, n):
                    px_k = float(ticks[k].bid) if d == 1 else float(ticks[k].ask)
                    if (d == 1 and px_k <= st.stop_loss) or (d == -1 and px_k >= st.stop_loss):
                        first_tp_sl = d * (px_k - e_px); break
                    if (d == 1 and px_k >= st.tp1) or (d == -1 and px_k <= st.tp1):
                        first_tp_sl = d * (px_k - e_px); break
                stats["V6L_MA3000_EXIT"][label].append(ma_val)
                stats["V6L_TP1_1.5R"][label].append(first_tp_sl)
                stats["V6L_PARTIAL_MA3000"][label].append(0.5 * first_tp_sl + 0.5 * ma_val)
                mfe_rs.append(mfe / st.risk if st.risk > 0 else 0.0)
            pending = new_pending

            # Generate new setup on completed M5 bar
            sp = float(ticks[e_idx].ask) - float(ticks[e_idx].bid)
            st = eng.step(m5_candles[max(0, j - 110): j + 1], m15_candles[max(0, m15_idx - 120): m15_idx], sp, j)
            if st is not None:
                pending.append(st)

    def agg(mname, mlist):
        p = [x for m in mlist for x in stats[mname][m]]
        tn = len(p)
        tw = sum(1 for x in p if x > 0)
        gp = sum(x for x in p if x > 0)
        gl = abs(sum(x for x in p if x <= 0))
        pf = gp / gl if gl > 0 else 999.0
        exp = sum(p) / tn if tn else 0.0
        pm = sum(1 for m in mlist if sum(stats[mname][m]) > 0)
        return tn, (tw * 100.0 / tn if tn else 0.0), sum(p), pf, exp, pm

    print("AmirV6LimitEngine (Limit Retest, 100% CSV-FREE, 0.01L Fixed) — 6 Months Jul-Dec 2026\n")
    print(f"{'Mode':<22} {'Jul-Aug (UNSEEN)':<36} {'Sep-Dec (MAIN)':<36} {'6M Total'}")
    print("-" * 120)
    for m in modes:
        u = agg(m, ["2026-07", "2026-08"])
        mm = agg(m, ["2026-09", "2026-10", "2026-11", "2026-12"])
        t = agg(m, [x[0] for x in MONTHS])
        print(f"{m:<22} N={u[0]:3d} WR={u[1]:4.1f}% ${u[2]:+6.1f} PF={u[3]:.2f} E={u[4]:+.2f} | N={mm[0]:3d} WR={mm[1]:4.1f}% ${mm[2]:+6.1f} PF={mm[3]:.2f} E={mm[4]:+.2f} | ${t[2]:+6.1f} PF={t[3]:.2f} ({t[5]}/6)")

    if mfe_rs:
        mfe_rs.sort()
        nn = len(mfe_rs)
        print(f"\nMFE distribution (in R, N={nn}): " + "  ".join(f"p{int(q*100)}={mfe_rs[int(q*(nn-1))]:.2f}R" for q in (0.5, 0.6, 0.75, 0.9)))


if __name__ == "__main__":
    main()
