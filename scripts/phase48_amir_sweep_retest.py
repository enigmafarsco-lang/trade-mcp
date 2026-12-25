"""Phase 48: Test AmirLikeStarter (M15 trend + M5 sweep + reclaim + retest).

100% CSV-free, 0.01L fixed, 6 months (Jul-Dec 2026, ~8.6M ticks).
Modes:
  A_Sweep_MA3000  : Starter + MA3000 lb=1000 exit (no SR veto)
  B_Sweep_TP1_1.5R: Starter + SL/TP1 (1.5R)
  C_Sweep_Inverse : Opposite direction + MA3000 lb=1000 exit
"""
from __future__ import annotations

import pickle
from dataclasses import dataclass
from typing import List, Optional, Set, Tuple

MONTHS = [
    ("2026-07", "/tmp/2026-07-ticks.pkl"),
    ("2026-08", "/tmp/2026-08-ticks.pkl"),
    ("2026-09", "/tmp/sep_ticks.pkl"),
    ("2026-10", "/tmp/2026-10-ticks.pkl"),
    ("2026-11", "/tmp/2026-11-ticks.pkl"),
    ("2026-12", "/tmp/2026-12-ticks.pkl"),
]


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
class AmirStarterConfig:
    ema_fast: int = 20
    ema_slow: int = 50
    atr_period: int = 14
    swing_lookback: int = 5
    min_body_ratio: float = 0.55
    sweep_min_atr: float = 0.10
    min_range_atr: float = 0.70
    max_range_atr: float = 2.20
    retest_window: int = 4
    retest_tol_atr: float = 0.25
    max_dist_ema_atr: float = 1.20
    min_risk_atr: float = 0.50
    max_risk_atr: float = 2.00
    trend_sep_atr: float = 0.10
    sr_min_room_r: float = 1.60
    use_session: bool = False
    sess_start: int = 7
    sess_end: int = 20


class AmirLikeStarter:
    """Amir-like: M15 trend + M5 sweep + reclaim + retest. No chasing."""

    def __init__(self, cfg: Optional[AmirStarterConfig] = None):
        self.cfg = cfg or AmirStarterConfig()
        self._used: Set[Tuple[int, str, float]] = set()

    @staticmethod
    def _ema(prices: List[float], p: int) -> List[float]:
        k = 2 / (p + 1)
        out = [prices[0]]
        for x in prices[1:]:
            out.append((x - out[-1]) * k + out[-1])
        return out

    @staticmethod
    def _atr(cs: List[Candle], p: int) -> float:
        trs = []
        for i in range(1, len(cs)):
            c, pc = cs[i], cs[i - 1].close
            trs.append(max(c.high - c.low, abs(c.high - pc), abs(c.low - pc)))
        w = trs[-p:] if len(trs) >= p else trs
        return sum(w) / len(w) if w else 0.0

    def evaluate(
        self,
        m15: List[Candle],
        m5: List[Candle],
        spread: float = 0.0,
        sr_levels=None,
        hour=None,
    ) -> Optional[EntrySignal]:
        cfg = self.cfg
        if len(m15) < cfg.ema_slow + 5 or len(m5) < 60:
            return None
        cur = m5[-1]

        if cfg.use_session:
            h = hour if hour is not None else getattr(cur.time, "hour", None)
            if h is not None and not (cfg.sess_start <= h < cfg.sess_end):
                return None

        cl = [c.close for c in m15]
        f = self._ema(cl, cfg.ema_fast)
        s = self._ema(cl, cfg.ema_slow)
        a15 = self._atr(m15, cfg.atr_period)
        if a15 <= 0:
            return None
        bull = f[-1] > s[-1] and f[-1] > f[-4] and (f[-1] - s[-1]) >= cfg.trend_sep_atr * a15
        bear = f[-1] < s[-1] and f[-1] < f[-4] and (s[-1] - f[-1]) >= cfg.trend_sep_atr * a15
        if not (bull or bear):
            return None
        d = 1 if bull else -1

        a5 = self._atr(m5, cfg.atr_period)
        if a5 <= 0:
            return None
        e5 = self._ema([c.close for c in m5], cfg.ema_fast)[-1]

        if d * (cur.close - m5[-5].open) > 3.2 * a5:
            return None

        for ago in range(1, cfg.retest_window + 2):
            idx = len(m5) - 1 - ago
            if idx < cfg.swing_lookback + 2:
                break
            prior = m5[idx - cfg.swing_lookback : idx]
            lvl = max(c.high for c in prior) if d > 0 else min(c.low for c in prior)
            sw = m5[idx]
            rng = sw.high - sw.low
            if rng <= 0:
                continue
            if not (cfg.min_range_atr <= rng / a5 <= cfg.max_range_atr):
                continue

            if d > 0:
                swept = (
                    sw.high > lvl + cfg.sweep_min_atr * a5
                    and sw.close < sw.high - 0.2 * rng
                    and sw.close > lvl - 0.3 * a5
                )
            else:
                swept = (
                    sw.low < lvl - cfg.sweep_min_atr * a5
                    and sw.close > sw.low + 0.2 * rng
                    and sw.close < lvl + 0.3 * a5
                )
            if not swept:
                continue

            post = m5[idx + 1 : -1]
            if d > 0 and any(c.close < lvl - 0.3 * a5 for c in post):
                continue
            if d < 0 and any(c.close > lvl + 0.3 * a5 for c in post):
                continue

            cr = cur.high - cur.low
            if cr <= 0:
                continue
            if d > 0:
                touched = lvl - 0.35 * a5 <= cur.low <= lvl + cfg.retest_tol_atr * a5
                ok = cur.close > lvl and cur.close > cur.open and (cur.close - cur.low) / cr >= 0.55
                anchor = min(c.low for c in m5[idx:])
                sl = anchor - spread - 0.05 * a5
                risk = cur.close - sl
                dist = cur.close - e5
            else:
                touched = lvl - cfg.retest_tol_atr * a5 <= cur.high <= lvl + 0.35 * a5
                ok = cur.close < lvl and cur.close < cur.open and (cur.high - cur.close) / cr >= 0.55
                anchor = max(c.high for c in m5[idx:])
                sl = anchor + spread + 0.05 * a5
                risk = sl - cur.close
                dist = e5 - cur.close
            if not (touched and ok):
                continue
            if dist > cfg.max_dist_ema_atr * a5:
                continue
            if not (cfg.min_risk_atr * a5 <= risk <= cfg.max_risk_atr * a5):
                continue

            if sr_levels:
                bl = [x for x in sr_levels if (x > cur.close if d > 0 else x < cur.close)]
                if bl:
                    room = min(bl) - cur.close if d > 0 else cur.close - max(bl)
                    if room < cfg.sr_min_room_r * risk:
                        continue

            key = (d, str(sw.time), round(lvl, 2))
            if key in self._used:
                return None
            self._used.add(key)
            tp1, tp2 = (
                (cur.close + 1.5 * risk, cur.close + 2.5 * risk)
                if d > 0
                else (cur.close - 1.5 * risk, cur.close - 2.5 * risk)
            )
            return EntrySignal(
                "BUY" if d > 0 else "SELL",
                cur.close,
                round(sl, 2),
                round(tp1, 2),
                round(tp2, 2),
                1.5,
                0.80,
                f"sweep+retest held {lvl:.2f}",
                round(lvl, 2),
            )
        return None


def main() -> None:
    modes = ["A_Sweep_MA3000", "B_Sweep_TP1_1.5R", "C_Sweep_Inverse"]
    stats = {mo: {m: [] for m, _ in MONTHS} for mo in modes}

    for label, pkl_path in MONTHS:
        with open(pkl_path, "rb") as f:
            ticks = pickle.load(f)
        n = len(ticks)
        ts_list = [float(t.ts) for t in ticks]
        pref = [0.0] * (n + 1)
        m5_d, m15_d, m5_end = {}, {}, {}

        for i, t in enumerate(ticks):
            mid = 0.5 * (float(t.bid) + float(t.ask))
            pref[i + 1] = pref[i] + mid
            ts_i = ts_list[i]
            for sec, dct in ((300, m5_d), (900, m15_d)):
                b = int(ts_i // sec)
                if b not in dct:
                    dct[b] = [mid, mid, mid, mid]
                else:
                    if mid > dct[b][1]:
                        dct[b][1] = mid
                    if mid < dct[b][2]:
                        dct[b][2] = mid
                    dct[b][3] = mid
            m5_end[int(ts_i // 300)] = i

        m5_keys = sorted(m5_d.keys())
        m15_keys = sorted(m15_d.keys())
        m5_candles = [Candle(k, *m5_d[k]) for k in m5_keys]
        m15_candles = [Candle(k, *m15_d[k]) for k in m15_keys]

        eng = AmirLikeStarter(AmirStarterConfig())
        m15_idx = 0

        for j in range(60, len(m5_keys)):
            k_m5 = m5_keys[j]
            while m15_idx < len(m15_keys) and m15_keys[m15_idx] <= (k_m5 * 300) // 900:
                m15_idx += 1
            i_in = m5_end[k_m5] + 1
            if i_in < 4000 or i_in >= n:
                continue
            sp = float(ticks[i_in].ask) - float(ticks[i_in].bid)
            sig = eng.evaluate(
                m15_candles[max(0, m15_idx - 120) : m15_idx],
                m5_candles[max(0, j - 80) : j + 1],
                spread=sp,
                sr_levels=None,
            )
            if sig is None:
                continue

            d = 1 if sig.action == "BUY" else -1
            e_px = float(ticks[i_in].ask) if d == 1 else float(ticks[i_in].bid)

            # A: MA3000 lb=1000
            i_out = n - 1
            for k in range(i_in + 1, n):
                if k >= 4000:
                    dk = (pref[k + 1] - pref[k + 1 - 3000]) - (pref[k + 1 - 1000] - pref[k + 1 - 4000])
                    if (d == 1 and dk < 0) or (d == -1 and dk > 0):
                        i_out = k
                        break
            ex_px = float(ticks[i_out].bid) if d == 1 else float(ticks[i_out].ask)
            stats["A_Sweep_MA3000"][label].append(d * (ex_px - e_px) * 0.01 * 100.0)

            # B: SL / TP1 1.5R
            sl, tp1 = sig.stop_loss, sig.take_profit_1
            ex_px = float(ticks[-1].bid) if d == 1 else float(ticks[-1].ask)
            for k in range(i_in + 1, n):
                px = float(ticks[k].bid) if d == 1 else float(ticks[k].ask)
                if (d == 1 and (px <= sl or px >= tp1)) or (d == -1 and (px >= sl or px <= tp1)):
                    ex_px = px
                    break
            stats["B_Sweep_TP1_1.5R"][label].append(d * (ex_px - e_px) * 0.01 * 100.0)

            # C: Inverse + MA3000 lb=1000
            di = -d
            ei_px = float(ticks[i_in].ask) if di == 1 else float(ticks[i_in].bid)
            i_out = n - 1
            for k in range(i_in + 1, n):
                if k >= 4000:
                    dk = (pref[k + 1] - pref[k + 1 - 3000]) - (pref[k + 1 - 1000] - pref[k + 1 - 4000])
                    if (di == 1 and dk < 0) or (di == -1 and dk > 0):
                        i_out = k
                        break
            exi_px = float(ticks[i_out].bid) if di == 1 else float(ticks[i_out].ask)
            stats["C_Sweep_Inverse"][label].append(di * (exi_px - ei_px) * 0.01 * 100.0)

    def agg(mo, mlist):
        p = [x for m in mlist for x in stats[mo][m]]
        tn = len(p)
        tw = sum(1 for x in p if x > 0)
        gp = sum(x for x in p if x > 0)
        gl = abs(sum(x for x in p if x <= 0))
        pf = gp / gl if gl > 0 else 999.0
        pm = sum(1 for m in mlist if sum(stats[mo][m]) > 0)
        return tn, (tw * 100.0 / tn if tn else 0.0), sum(p), pf, sum(p) / tn if tn else 0.0, pm

    print("=== Phase 48: AmirLikeStarter (Sweep + Reclaim + Retest, 6M, 0.01L) ===")
    for mo in modes:
        u = agg(mo, ["2026-07", "2026-08"])
        m = agg(mo, ["2026-09", "2026-10", "2026-11", "2026-12"])
        t = agg(mo, [x[0] for x in MONTHS])
        print(
            f"{mo:16s} | U: N={u[0]:3d} WR={u[1]:4.1f}% ${u[2]:+6.1f} PF={u[3]:4.2f} E={u[4]:+5.2f} "
            f"| M: N={m[0]:3d} WR={m[1]:4.1f}% ${m[2]:+6.1f} PF={m[3]:4.2f} E={m[4]:+5.2f} "
            f"| 6M: ${t[2]:+6.1f} PF={t[3]:4.2f} ({t[5]}/6)"
        )


if __name__ == "__main__":
    main()
