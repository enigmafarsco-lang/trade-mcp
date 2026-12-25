from __future__ import annotations

import pickle
from dataclasses import dataclass
from typing import List, Optional, Set, Tuple


@dataclass
class Candle:
    time: object
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass
class EntrySignal:
    action: str
    entry_price: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    risk_reward: float
    confidence: float
    reason: str
    setup_level: float = 0.0


@dataclass
class AmirV6Config:
    ema_fast: int = 20
    ema_slow: int = 50
    swing_lookback: int = 5
    atr_period: int = 14
    min_body_ratio: float = 0.60
    breakout_buffer_atr: float = 0.10
    min_breakout_range_atr: float = 0.80
    max_breakout_range_atr: float = 2.20
    retest_window: int = 6
    retest_tolerance_atr: float = 0.25
    max_distance_ema_atr: float = 1.20
    min_risk_atr: float = 0.50
    max_risk_atr: float = 2.00
    min_trend_separation_atr: float = 0.10
    session_filter: bool = False
    session_start_hour: int = 7
    session_end_hour: int = 20
    sr_min_room_r: float = 1.60


class AmirV6EntryEngine:
    def __init__(self, cfg: Optional[AmirV6Config] = None):
        self.cfg = cfg or AmirV6Config()
        self._consumed: Set[Tuple[int, str, float]] = set()

    @staticmethod
    def _ema_series(prices: List[float], period: int) -> List[float]:
        k = 2.0 / (period + 1)
        out = [prices[0]]
        for p in prices[1:]:
            out.append((p - out[-1]) * k + out[-1])
        return out

    @staticmethod
    def _atr(candles: List[Candle], period: int) -> float:
        trs = []
        for i in range(1, len(candles)):
            c, pc = candles[i], candles[i - 1].close
            trs.append(max(c.high - c.low, abs(c.high - pc), abs(c.low - pc)))
        window = trs[-period:] if len(trs) >= period else trs
        return sum(window) / len(window) if window else 0.0

    def evaluate_entry(self, m15_candles, m5_candles, spread=0.0, sr_levels=None, current_hour=None) -> Optional[EntrySignal]:
        cfg = self.cfg
        if len(m15_candles) < cfg.ema_slow + 5 or len(m5_candles) < 60:
            return None
        cur = m5_candles[-1]
        if cfg.session_filter:
            hour = current_hour if current_hour is not None else getattr(cur.time, "hour", None)
            if hour is not None and not (cfg.session_start_hour <= hour < cfg.session_end_hour):
                return None

        m15_close = [c.close for c in m15_candles]
        fast = self._ema_series(m15_close, cfg.ema_fast)
        slow = self._ema_series(m15_close, cfg.ema_slow)
        atr15 = self._atr(m15_candles, cfg.atr_period)
        if atr15 <= 0:
            return None

        bull = (fast[-1] > slow[-1] and fast[-1] > fast[-4] and (fast[-1] - slow[-1]) >= cfg.min_trend_separation_atr * atr15)
        bear = (fast[-1] < slow[-1] and fast[-1] < fast[-4] and (slow[-1] - fast[-1]) >= cfg.min_trend_separation_atr * atr15)
        if not (bull or bear):
            return None
        direction = 1 if bull else -1

        atr5 = self._atr(m5_candles, cfg.atr_period)
        if atr5 <= 0:
            return None
        ema5 = self._ema_series([c.close for c in m5_candles], cfg.ema_fast)[-1]

        if direction * (cur.close - m5_candles[-5].open) > 3.2 * atr5:
            return None

        return self._scan_retest(direction, m5_candles, atr5, ema5, spread, sr_levels)

    def _scan_retest(self, direction, m5, atr5, ema5, spread, sr_levels):
        cfg = self.cfg
        cur = m5[-1]
        rng = cur.high - cur.low
        if rng <= 0:
            return None

        for ago in range(1, cfg.retest_window + 1):
            idx = len(m5) - 1 - ago
            if idx < cfg.swing_lookback + 1:
                break
            prior = m5[idx - cfg.swing_lookback: idx]
            level = max(c.high for c in prior) if direction > 0 else min(c.low for c in prior)
            bc = m5[idx]
            b_rng = bc.high - bc.low
            if b_rng <= 0:
                continue
            if abs(bc.close - bc.open) / b_rng < cfg.min_body_ratio:
                continue
            if not (cfg.min_breakout_range_atr <= b_rng / atr5 <= cfg.max_breakout_range_atr):
                continue
            if direction > 0:
                ok = bc.close > bc.open and bc.close > level + cfg.breakout_buffer_atr * atr5
            else:
                ok = bc.close < bc.open and bc.close < level - cfg.breakout_buffer_atr * atr5
            if not ok:
                continue

            post = m5[idx + 1:]
            if direction > 0 and any(c.close < level - cfg.breakout_buffer_atr * atr5 for c in post):
                continue
            if direction < 0 and any(c.close > level + cfg.breakout_buffer_atr * atr5 for c in post):
                continue

            if direction > 0:
                touched = level - 0.35 * atr5 <= cur.low <= level + cfg.retest_tolerance_atr * atr5
                accepted = cur.close > level and cur.close > cur.open and (cur.close - cur.low) / rng >= 0.60
                anchor = min(c.low for c in m5[idx:])
                sl = anchor - spread - 0.05 * atr5
                risk = cur.close - sl
                distance = cur.close - ema5
            else:
                touched = level - cfg.retest_tolerance_atr * atr5 <= cur.high <= level + 0.35 * atr5
                accepted = cur.close < level and cur.close < cur.open and (cur.high - cur.close) / rng >= 0.60
                anchor = max(c.high for c in m5[idx:])
                sl = anchor + spread + 0.05 * atr5
                risk = sl - cur.close
                distance = ema5 - cur.close

            if not (touched and accepted):
                continue
            if distance > cfg.max_distance_ema_atr * atr5:
                continue
            if not (cfg.min_risk_atr * atr5 <= risk <= cfg.max_risk_atr * atr5):
                continue

            if sr_levels:
                if direction > 0:
                    blockers = [x for x in sr_levels if x > cur.close]
                    room = (min(blockers) - cur.close) if blockers else float("inf")
                else:
                    blockers = [x for x in sr_levels if x < cur.close]
                    room = (cur.close - max(blockers)) if blockers else float("inf")
                if room < cfg.sr_min_room_r * risk:
                    continue

            key = (direction, str(bc.time), round(level, 2))
            if key in self._consumed:
                return None
            self._consumed.add(key)

            tp1 = cur.close + direction * 1.5 * risk
            tp2 = cur.close + direction * 2.5 * risk
            return EntrySignal(
                action="BUY" if direction > 0 else "SELL",
                entry_price=cur.close,
                stop_loss=round(sl, 2),
                take_profit_1=round(tp1, 2),
                take_profit_2=round(tp2, 2),
                risk_reward=1.5,
                confidence=0.80,
                reason=f"M15 trend + M5 displacement, retest of level {level:.2f} held",
                setup_level=round(level, 2),
            )
        return None


MONTHS = [
    ("2026-07", "/tmp/2026-07-ticks.pkl"),
    ("2026-08", "/tmp/2026-08-ticks.pkl"),
    ("2026-09", "/tmp/sep_ticks.pkl"),
    ("2026-10", "/tmp/2026-10-ticks.pkl"),
    ("2026-11", "/tmp/2026-11-ticks.pkl"),
    ("2026-12", "/tmp/2026-12-ticks.pkl"),
]


def run_protocol():
    tests = [
        ("A_V6_MA3000", True, False, "ma3000"),
        ("B_V6_TP1_1.5R", True, False, "tp1"),
        ("C_V6_noSR_MA3000", False, False, "ma3000"),
        ("D_V6_Sess_MA3000", True, True, "ma3000"),
    ]
    stats = {t[0]: {m[0]: [] for m in MONTHS} for t in tests}

    for label, pkl_path in MONTHS:
        with open(pkl_path, "rb") as f:
            ticks = pickle.load(f)
        n = len(ticks)
        ts_list = [float(t.ts) for t in ticks]
        pref = [0.0] * (n + 1)
        m5_d, m15_d, m30_d, h1_d = {}, {}, {}, {}
        m5_end = {}
        for i, t in enumerate(ticks):
            mid = 0.5 * (float(t.bid) + float(t.ask))
            pref[i + 1] = pref[i] + mid
            ts_i = ts_list[i]
            for sec, dct in ((300, m5_d), (900, m15_d), (1800, m30_d), (3600, h1_d)):
                b = int(ts_i // sec)
                if b not in dct:
                    dct[b] = [mid, mid, mid, mid]
                else:
                    if mid > dct[b][1]: dct[b][1] = mid
                    if mid < dct[b][2]: dct[b][2] = mid
                    dct[b][3] = mid
            m5_end[int(ts_i // 300)] = i

        m5_keys = sorted(m5_d.keys())
        m15_keys = sorted(m15_d.keys())
        m5_candles = [Candle(k, *m5_d[k]) for k in m5_keys]
        m15_candles_all = [Candle(k, *m15_d[k]) for k in m15_keys]

        for tname, use_sr, use_sess, exit_mode in tests:
            eng = AmirV6EntryEngine(AmirV6Config(session_filter=use_sess))
            m15_idx = 0
            for j in range(60, len(m5_keys)):
                k_m5 = m5_keys[j]
                while m15_idx < len(m15_keys) and m15_keys[m15_idx] <= (k_m5 * 300) // 900:
                    m15_idx += 1
                i_end = m5_end[k_m5]
                i_in = i_end + 1
                if i_in < 4000 or i_in >= n:
                    continue
                sp = float(ticks[i_in].ask) - float(ticks[i_in].bid)
                sr_levels = None
                if use_sr:
                    pm30 = m30_d.get(int(ts_list[i_in] // 1800) - 1)
                    ph1 = h1_d.get(int(ts_list[i_in] // 3600) - 1)
                    sr_levels = []
                    if pm30: sr_levels.extend([pm30[1], pm30[2]])
                    if ph1: sr_levels.extend([ph1[1], ph1[2]])
                hr = int((ts_list[i_in] % 86400) // 3600)
                sig = eng.evaluate_entry(
                    m15_candles_all[max(0, m15_idx - 120): m15_idx],
                    m5_candles[max(0, j - 80): j + 1],
                    spread=sp,
                    sr_levels=sr_levels,
                    current_hour=hr,
                )
                if sig is None:
                    continue
                d = 1 if sig.action == "BUY" else -1
                e_px = float(ticks[i_in].ask) if d == 1 else float(ticks[i_in].bid)
                i_out = n - 1
                for k in range(i_in + 1, n):
                    px_k = float(ticks[k].bid) if d == 1 else float(ticks[k].ask)
                    if exit_mode == "tp1":
                        if (d == 1 and (px_k <= sig.stop_loss or px_k >= sig.take_profit_1)) or (d == -1 and (px_k >= sig.stop_loss or px_k <= sig.take_profit_1)):
                            i_out = k; break
                    else:
                        if k >= 4000:
                            dk = (pref[k + 1] - pref[k + 1 - 3000]) - (pref[k + 1 - 1000] - pref[k + 1 - 4000])
                            if (d == 1 and dk < 0) or (d == -1 and dk > 0):
                                i_out = k; break
                ex_px = float(ticks[i_out].bid) if d == 1 else float(ticks[i_out].ask)
                stats[tname][label].append(d * (ex_px - e_px) * 0.01 * 100.0)

    def agg(tname, mlist):
        p = [x for m in mlist for x in stats[tname][m]]
        tn = len(p)
        tw = sum(1 for x in p if x > 0)
        gp = sum(x for x in p if x > 0)
        gl = abs(sum(x for x in p if x <= 0))
        pf = gp / gl if gl > 0 else 999.0
        exp = sum(p) / tn if tn else 0.0
        pm = sum(1 for m in mlist if sum(stats[tname][m]) > 0)
        return tn, (tw * 100.0 / tn if tn else 0.0), sum(p), pf, exp, pm

    print("AmirV6EntryEngine Protocol (A-D) — 6 Months Jul-Dec 2026 (0.01L Fixed)\n")
    print(f"{'Test':<18} {'Jul-Aug (UNSEEN)':<36} {'Sep-Dec (MAIN)':<36} {'6M Total'}")
    print("-" * 116)
    for tname, *_ in tests:
        u = agg(tname, ["2026-07", "2026-08"])
        m = agg(tname, ["2026-09", "2026-10", "2026-11", "2026-12"])
        t = agg(tname, [x[0] for x in MONTHS])
        print(f"{tname:<18} N={u[0]:3d} WR={u[1]:4.1f}% ${u[2]:+6.1f} PF={u[3]:.2f} E={u[4]:+.2f} | N={m[0]:3d} WR={m[1]:4.1f}% ${m[2]:+6.1f} PF={m[3]:.2f} E={m[4]:+.2f} | ${t[2]:+6.1f} PF={t[3]:.2f} ({t[5]}/6)")


if __name__ == "__main__":
    run_protocol()
