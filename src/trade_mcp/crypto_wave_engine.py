"""Spread-Adaptive 24/7 Crypto Trend-Wave Engine (`CRYPTO_WAVE_V5`, paper-only / ORDERS=0).

Designed from first principles for 24/7 crypto CFDs whose broker spreads (`~0.07%–0.09%`, e.g.
Alpari `BITCOIN_i` ~$42 and `ETHEREUM_i` ~$1.35) are 6x–8x wider relative to price than Gold
(`~0.011%`), so meaningful spread-paying moves unfold over **5–45 minute trend waves** rather than
30–60 second micro-bursts.

Operates in the exact same linear Gold-normalized price space (`norm_px = real_px / price_scale`,
where `0.40 norm = 1.0x reference spread` and `1.00 norm = 2.5x reference spread`) and risk-parity
USD multiplier as `NormalizedAllWeatherV5`:

  - Entry Mode A (`CRYPTO_BREAK`):
      * Clean 5m directional thrust (`>= 2.20 norm` = `5.5x` spread, efficiency `>= 0.48`)
        with 90s continuation (`>= 0.70 norm`), OR
      * Clean 15m trend move (`>= 3.60 norm` = `9.0x` spread, efficiency `>= 0.40`)
        with 3m continuation (`>= 0.90 norm`),
      * Confirmed by a fresh 15m structural extreme (never buys into overhead resistance or
        sells into support).
  - Entry Mode B (`CRYPTO_PB`):
      * Established 20m trend (`>= 4.00 norm` = `10x` spread) + healthy pullback (`1.10..3.00 norm`)
        + 90s resumption push (`>= 0.85 norm`) in trend direction.
  - Strict Causal Guards:
      * 60m (`8.0 norm`) and 120m (`12.0 norm`) counter-trend blocks,
      * Exhaustion cap (`15m <= 14.0 norm`), live spread ceiling (`<= 0.70 norm`),
      * Non-opposing M1 trend context check,
      * Post-loss (`300s`) and post-win (`180s`) cooldowns so choppy ranges are never overtraded.
  - Trade Management (Gold V5 Partial-Bank + House-Money Runner DNA):
      * Risk-parity initial stop (`2.80 norm` = `7.0x` spread -> `~$5.60` at 1x, `~$11.20` at 2x),
      * 50% partial profit bank at `+2.40 norm` (`6.0x` spread) with runner SL tightened to `-0.60 norm`,
      * Break-even lock at `+3.60 norm` (`+0.35 norm` locked above entry),
      * Optional 1-leg proven-winner pyramid add at `+3.20 norm` ONLY when combined SL stays `>= BE`,
      * Peak trailing stop (`2.40 norm` trail after `+4.50 norm`) to ride multi-hundred-dollar crypto trends.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")


@dataclass
class CryptoWaveConfig:
    name: str = "CRYPTO_WAVE_V5"
    leg_lot: float = 0.02
    add_lot: float = 0.01
    max_legs: int = 2
    multiplier: float = 100.0
    allow_partial_split: bool = True

    # Spread & entry windows (in Gold-normalized units where 0.40 == 1.0x reference spread)
    max_spread_price: float = 0.72
    min_history_sec: int = 300

    # Mode A1: 5m momentum breakout
    min_5m_move: float = 2.20        # 5.5x spread (~$232 BTC @ $42 sp / ~$7.40 ETH @ $1.35 sp)
    min_5m_eff: float = 0.48
    min_90s_confirm: float = 0.70    # 1.75x spread recent push confirming momentum

    # Mode A2: 15m sustained trend breakout
    min_15m_move: float = 3.60       # 9.0x spread (~$380 BTC / ~$12.15 ETH)
    min_15m_eff: float = 0.40
    min_3m_confirm: float = 0.90     # 2.25x spread recent continuation

    # Structural breakout proximity to 15m extreme
    min_15m_range: float = 2.40
    breakout_ext_tol: float = 0.45

    # Mode B: 20m trend pullback continuation
    pb_min_20m_move: float = 4.00    # 10.0x spread (~$422 BTC / ~$13.50 ETH)
    pb_min_retrace: float = 1.10
    pb_max_retrace: float = 3.00
    pb_min_90s_resume: float = 0.85

    # Causal HTF & exhaustion guards
    max_15m_exhaustion: float = 14.0
    block_counter_60m: float = 8.0
    block_counter_120m: float = 12.0

    # Risk & profit management
    initial_stop_price: float = 2.80        # 7.0x spread (~$295 BTC / ~$9.45 ETH)
    partial_arm_price: float = 2.40         # 6.0x spread -> bank 50%
    partial_take_frac: float = 0.50
    partial_runner_sl_offset: float = 0.60  # tighten runner SL to entry - 0.60
    add_arm_price: float = 3.20             # house-money add on proven trend
    be_arm_price: float = 3.60              # move SL to entry + 0.35
    be_lock_profit: float = 0.35
    trail_arm_price: float = 4.50           # start peak trailing
    trail_pullback_price: float = 2.40      # 6.0x spread breathing room for multi-wave runners

    # Hold & cooldown discipline
    max_hold_sec: float = 3600.0
    runner_max_hold_sec: float = 5400.0
    cooldown_win_sec: float = 180.0
    cooldown_loss_sec: float = 300.0


@dataclass
class _CryptoBasket:
    side: str
    trigger_mode: str
    opened_at: float
    avg_entry: float
    leg1_entry: float
    total_volume: float
    remaining_volume: float
    legs: int
    stop_price: float
    peak_price: float
    partial_done: bool = False
    banked_pnl_usd: float = 0.0
    add_done: bool = False


class CryptoWaveEngine:
    """Strictly causal 5m–30m trend-wave & pullback engine for 24/7 high-spread crypto CFDs."""

    def __init__(self, cfg: CryptoWaveConfig | None = None, *, initial_capital_usd: float = 1000.0) -> None:
        self.cfg = cfg or CryptoWaveConfig()
        self.initial_capital_usd = float(initial_capital_usd)
        self.realized_pnl_usd: float = 0.0
        self.peak_equity_usd: float = float(initial_capital_usd)
        self.max_dd_usd: float = 0.0
        self.trades_closed: list[dict[str, Any]] = []
        self.basket: _CryptoBasket | None = None
        self.cooldown_until: float = 0.0
        self.signals_blocked_htf: int = 0

        # 1-second mid history (30 minutes = 1800s) + 1-minute history (130 minutes) for 60m/120m HTF
        self._sec_hist: deque[tuple[int, float]] = deque(maxlen=1900)
        self._min_hist: deque[tuple[int, float]] = deque(maxlen=140)
        self._last_sec: int = -1
        self._last_min: int = -1

        # Cached latest radar metrics (in normalized units)
        self.last_move_5m: float = 0.0
        self.last_move_15m: float = 0.0

    def reset_buffers(self) -> None:
        """Reset rolling price buffers across >120s gaps / freezes while preserving closed trades."""
        self._sec_hist.clear()
        self._min_hist.clear()
        self._last_sec = -1
        self._last_min = -1
        self.last_move_5m = 0.0
        self.last_move_15m = 0.0

    def seed_m1_bars(self, norm_bars: list[list[float]], *, server_now_ts: float) -> int:
        """Warm up 15m/20m/60m/120m history from closed normalized MT5 M1 bars (strictly causal)."""
        if not norm_bars:
            return 0
        closed = [b for b in norm_bars if len(b) >= 5 and (float(b[0]) + 60.0) <= (server_now_ts + 1.0)]
        closed.sort(key=lambda b: float(b[0]))
        seeded = 0
        for b in closed[-130:]:
            bar_ts = int(float(b[0]))
            o, h, lo, c = float(b[1]), float(b[2]), float(b[3]), float(b[4])
            if c <= 0.0:
                continue
            m_id = bar_ts // 60
            self._min_hist.append((m_id, c))
            self._last_min = m_id
            # Seed 30-minute second-level timeline with 4 causal points per bar (0s, 20s, 40s, 59s)
            if (server_now_ts - float(bar_ts)) <= 1850.0:
                pts = ((0, o), (20, lo if c >= o else h), (40, h if c >= o else lo), (59, c))
                for off, px in pts:
                    sec_i = bar_ts + off
                    if sec_i > self._last_sec:
                        self._sec_hist.append((sec_i, px))
                        self._last_sec = sec_i
            seeded += 1
        return seeded

    def _pnl_usd(self, side: str, entry: float, exit_px: float, volume: float) -> float:
        diff = (exit_px - entry) if side == "BUY" else (entry - exit_px)
        return diff * float(volume) * float(self.cfg.multiplier)

    def floating_pnl_usd(self, bid: float, ask: float) -> float:
        b = self.basket
        if b is None or bid <= 0.0 or ask <= 0.0:
            return 0.0
        mark = bid if b.side == "BUY" else ask
        return self._pnl_usd(b.side, b.avg_entry, mark, b.remaining_volume)

    def open_position_dict(self, bid: float, ask: float) -> dict[str, Any] | None:
        b = self.basket
        if b is None:
            return None
        return {
            "engine": self.cfg.name,
            "engine_label": "CRYPTO_WAVE",
            "side": b.side,
            "legs": b.legs,
            "volume": round(b.remaining_volume, 4),
            "avg_entry": round(b.avg_entry, 6),
            "stop": round(b.stop_price, 6),
            "pnl_usd": round(self.floating_pnl_usd(bid, ask), 2),
        }

    def _update_dd(self) -> None:
        eq = self.initial_capital_usd + self.realized_pnl_usd
        if eq > self.peak_equity_usd:
            self.peak_equity_usd = eq
        dd = self.peak_equity_usd - eq
        if dd > self.max_dd_usd:
            self.max_dd_usd = dd

    def _record_mid(self, ts: float, mid: float) -> None:
        sec_i = int(ts)
        if not self._sec_hist or sec_i > self._last_sec:
            self._sec_hist.append((sec_i, mid))
            self._last_sec = sec_i
        elif sec_i == self._last_sec:
            self._sec_hist[-1] = (sec_i, mid)

        m_id = sec_i // 60
        if not self._min_hist or m_id > self._last_min:
            self._min_hist.append((m_id, mid))
            self._last_min = m_id
        elif m_id == self._last_min:
            self._min_hist[-1] = (m_id, mid)

    def _window_stats(self, now_sec: int, lookback_sec: int) -> tuple[float, float, float, float, int]:
        """Return (move, efficiency, hi, lo, span_sec) over the trailing `lookback_sec` window."""
        if len(self._sec_hist) < 2:
            return 0.0, 0.0, 0.0, 0.0, 0
        cutoff = now_sec - lookback_sec
        pts: list[tuple[int, float]] = []
        for s_i, px in reversed(self._sec_hist):
            pts.append((s_i, px))
            if s_i <= cutoff:
                break
        if len(pts) < 2:
            return 0.0, 0.0, 0.0, 0.0, 0
        pts.reverse()
        span = pts[-1][0] - pts[0][0]
        p0 = pts[0][1]
        p1 = pts[-1][1]
        move = p1 - p0
        hi = max(p for _, p in pts)
        lo = min(p for _, p in pts)
        path = 0.0
        # Coarse 15s path sampling so 1s bid/ask micro-jitter doesn't distort trend efficiency
        last_s, last_p = pts[0]
        for s_i, px in pts[1:]:
            if (s_i - last_s) >= 15:
                path += abs(px - last_p)
                last_s, last_p = s_i, px
        path += abs(p1 - last_p)
        eff = abs(move) / max(path, 1e-9)
        return move, min(1.0, eff), hi, lo, span

    def _htf_move(self, now_min: int, lookback_min: int) -> float:
        if len(self._min_hist) < 2:
            return 0.0
        cutoff = now_min - lookback_min
        ref_px = self._min_hist[0][1]
        for m_i, px in reversed(self._min_hist):
            ref_px = px
            if m_i <= cutoff:
                break
        return self._min_hist[-1][1] - ref_px

    def close_open(self, ts: float, bid: float, ask: float, reason: str = "eof_seg") -> list[dict[str, Any]]:
        b = self.basket
        if b is None or bid <= 0.0 or ask <= 0.0:
            return []
        exit_px = bid if b.side == "BUY" else ask
        rem_pnl = self._pnl_usd(b.side, b.avg_entry, exit_px, b.remaining_volume)
        net_pnl = round(b.banked_pnl_usd + rem_pnl, 2)
        self.realized_pnl_usd = round(self.realized_pnl_usd + rem_pnl, 2)
        self._update_dd()

        wave = {
            "engine": self.cfg.name,
            "engine_label": "CRYPTO_WAVE",
            "trigger_mode": b.trigger_mode,
            "side": b.side,
            "legs": b.legs,
            "opened_at": b.opened_at,
            "opened_utc": _utc_iso(b.opened_at),
            "closed_at": float(ts),
            "closed_utc": _utc_iso(ts),
            "hold_sec": round(max(0.0, float(ts) - b.opened_at), 1),
            "leg1_entry": round(b.leg1_entry, 6),
            "avg_entry": round(b.avg_entry, 6),
            "exit_price": round(exit_px, 6),
            "stop_final": round(b.stop_price, 6),
            "total_volume": round(b.total_volume, 4),
            "net_pnl_usd": net_pnl,
            "close_reason": reason,
        }
        self.trades_closed.append(wave)
        self.basket = None
        cd = self.cfg.cooldown_win_sec if net_pnl > 0.0 else self.cfg.cooldown_loss_sec
        self.cooldown_until = max(self.cooldown_until, float(ts) + cd)
        return [{
            "type": "CLOSE_ALL",
            "engine": self.cfg.name,
            "engine_label": "CRYPTO_WAVE",
            "side": b.side,
            "price": round(exit_px, 6),
            "wave": wave,
        }]

    def on_tick(
        self,
        ts: float,
        bid: float,
        ask: float,
        m1_context: dict[str, Any],
        *,
        external_has_open: bool = False,
    ) -> list[dict[str, Any]]:
        if bid <= 0.0 or ask <= 0.0 or ask < bid:
            return []
        mid = 0.5 * (bid + ask)
        spread = ask - bid
        self._record_mid(ts, mid)

        now_sec = int(ts)
        now_min = now_sec // 60
        m5, eff5, _, _, span5 = self._window_stats(now_sec, 300)
        m15, eff15, hi15, lo15, span15 = self._window_stats(now_sec, 900)
        self.last_move_5m = m5
        self.last_move_15m = m15

        events: list[dict[str, Any]] = []

        # 1) Manage open position first
        if self.basket is not None:
            b = self.basket
            mark = bid if b.side == "BUY" else ask
            if b.side == "BUY":
                if mark > b.peak_price:
                    b.peak_price = mark
                fav = mark - b.avg_entry
                peak_fav = b.peak_price - b.avg_entry
                hit_sl = mark <= b.stop_price
            else:
                if mark < b.peak_price:
                    b.peak_price = mark
                fav = b.avg_entry - mark
                peak_fav = b.avg_entry - b.peak_price
                hit_sl = mark >= b.stop_price

            if hit_sl:
                reason = "trail_stop" if (b.partial_done or peak_fav >= self.cfg.be_arm_price) else "initial_sl"
                events.extend(self.close_open(ts, bid, ask, reason=reason))
                return events

            # 50% partial profit bank at +2.40 norm + tighten runner SL
            if (
                self.cfg.allow_partial_split
                and self.cfg.partial_arm_price > 0.0
                and not b.partial_done
                and fav >= self.cfg.partial_arm_price
            ):
                close_vol = round(b.remaining_volume * self.cfg.partial_take_frac, 4)
                if close_vol > 0.0 and (b.remaining_volume - close_vol) > 1e-9:
                    banked = round(self._pnl_usd(b.side, b.avg_entry, mark, close_vol), 2)
                    b.banked_pnl_usd = round(b.banked_pnl_usd + banked, 2)
                    self.realized_pnl_usd = round(self.realized_pnl_usd + banked, 2)
                    self._update_dd()
                    b.remaining_volume = round(b.remaining_volume - close_vol, 4)
                    b.partial_done = True
                    new_sl = (
                        b.avg_entry - self.cfg.partial_runner_sl_offset
                        if b.side == "BUY"
                        else b.avg_entry + self.cfg.partial_runner_sl_offset
                    )
                    if (b.side == "BUY" and new_sl > b.stop_price) or (b.side == "SELL" and new_sl < b.stop_price):
                        b.stop_price = new_sl
                    events.append({
                        "type": "PARTIAL_TP",
                        "engine": self.cfg.name,
                        "engine_label": "CRYPTO_WAVE",
                        "side": b.side,
                        "price": round(mark, 6),
                        "closed_volume": close_vol,
                        "remaining_volume": b.remaining_volume,
                        "banked_pnl_usd": banked,
                        "stop": round(b.stop_price, 6),
                    })

            # House-money winner pyramid add (max 1 add leg, only when SL locks >= break-even)
            if (
                not b.add_done
                and b.legs < self.cfg.max_legs
                and self.cfg.add_lot > 0.0
                and fav >= self.cfg.add_arm_price
                and spread <= self.cfg.max_spread_price
            ):
                add_px = ask if b.side == "BUY" else bid
                add_vol = float(self.cfg.add_lot)
                new_rem = round(b.remaining_volume + add_vol, 4)
                new_avg = ((b.avg_entry * b.remaining_volume) + (add_px * add_vol)) / new_rem
                lock_sl = new_avg + 0.15 if b.side == "BUY" else new_avg - 0.15
                if (b.side == "BUY" and mark - lock_sl >= 1.20) or (b.side == "SELL" and lock_sl - mark >= 1.20):
                    b.avg_entry = new_avg
                    b.remaining_volume = new_rem
                    b.total_volume = round(b.total_volume + add_vol, 4)
                    b.legs += 1
                    b.add_done = True
                    if (b.side == "BUY" and lock_sl > b.stop_price) or (b.side == "SELL" and lock_sl < b.stop_price):
                        b.stop_price = lock_sl
                    events.append({
                        "type": "FIRE_ADD",
                        "engine": self.cfg.name,
                        "engine_label": "CRYPTO_WAVE",
                        "side": b.side,
                        "add_price": round(add_px, 6),
                        "leg_lot": add_vol,
                        "total_volume": b.total_volume,
                        "stop": round(b.stop_price, 6),
                    })

            # Break-even lock
            if peak_fav >= self.cfg.be_arm_price:
                be_sl = (
                    b.avg_entry + self.cfg.be_lock_profit
                    if b.side == "BUY"
                    else b.avg_entry - self.cfg.be_lock_profit
                )
                if (b.side == "BUY" and be_sl > b.stop_price) or (b.side == "SELL" and be_sl < b.stop_price):
                    b.stop_price = be_sl

            # Peak trailing stop for extended multi-wave crypto runners
            if peak_fav >= self.cfg.trail_arm_price:
                tr_sl = (
                    b.peak_price - self.cfg.trail_pullback_price
                    if b.side == "BUY"
                    else b.peak_price + self.cfg.trail_pullback_price
                )
                if (b.side == "BUY" and tr_sl > b.stop_price) or (b.side == "SELL" and tr_sl < b.stop_price):
                    b.stop_price = tr_sl

            # Max hold safety exit
            hold_sec = float(ts) - b.opened_at
            max_h = self.cfg.runner_max_hold_sec if (b.partial_done or fav > 1.5) else self.cfg.max_hold_sec
            if hold_sec >= max_h:
                events.extend(self.close_open(ts, bid, ask, reason="max_hold_timeout"))
            return events

        # 2) Entry scan (flat)
        if external_has_open or float(ts) < self.cooldown_until:
            return events
        if spread > self.cfg.max_spread_price:
            return events
        if span5 < self.cfg.min_history_sec:
            return events

        m90, _, _, _, _ = self._window_stats(now_sec, 90)
        m3, _, _, _, _ = self._window_stats(now_sec, 180)
        m20, _, hi20, lo20, span20 = self._window_stats(now_sec, 1200)
        rng15 = hi15 - lo15

        # Exhaustion cap: don't chase vertical 14x blow-offs
        if abs(m15) > self.cfg.max_15m_exhaustion:
            return events

        cand_side = ""
        trig_mode = ""

        # Mode A1: Clean 5m directional momentum breakout at 15m extreme
        if rng15 >= self.cfg.min_15m_range and eff5 >= self.cfg.min_5m_eff:
            if m5 >= self.cfg.min_5m_move and m90 >= self.cfg.min_90s_confirm and (hi15 - mid) <= self.cfg.breakout_ext_tol:
                cand_side, trig_mode = "BUY", "CRYPTO_BREAK_5M"
            elif m5 <= -self.cfg.min_5m_move and m90 <= -self.cfg.min_90s_confirm and (mid - lo15) <= self.cfg.breakout_ext_tol:
                cand_side, trig_mode = "SELL", "CRYPTO_BREAK_5M"

        # Mode A2: Sustained 15m trend breakout with 3m continuation
        if not cand_side and span15 >= 600 and rng15 >= self.cfg.min_15m_range and eff15 >= self.cfg.min_15m_eff:
            if m15 >= self.cfg.min_15m_move and m3 >= self.cfg.min_3m_confirm and (hi15 - mid) <= self.cfg.breakout_ext_tol:
                cand_side, trig_mode = "BUY", "CRYPTO_BREAK_15M"
            elif m15 <= -self.cfg.min_15m_move and m3 <= -self.cfg.min_3m_confirm and (mid - lo15) <= self.cfg.breakout_ext_tol:
                cand_side, trig_mode = "SELL", "CRYPTO_BREAK_15M"

        # Mode B: 20m trend pullback continuation
        if not cand_side and span20 >= 900:
            if m20 >= self.cfg.pb_min_20m_move:
                dip = hi20 - mid
                if self.cfg.pb_min_retrace <= dip <= self.cfg.pb_max_retrace and m90 >= self.cfg.pb_min_90s_resume:
                    cand_side, trig_mode = "BUY", "CRYPTO_PB"
            elif m20 <= -self.cfg.pb_min_20m_move:
                bounce = mid - lo20
                if self.cfg.pb_min_retrace <= bounce <= self.cfg.pb_max_retrace and m90 <= -self.cfg.pb_min_90s_resume:
                    cand_side, trig_mode = "SELL", "CRYPTO_PB"

        if not cand_side:
            return events

        # Causal HTF 60m / 120m counter-trend guard
        dir_sign = 1 if cand_side == "BUY" else -1
        m60 = self._htf_move(now_min, 60)
        m120 = self._htf_move(now_min, 120)
        if (dir_sign * m60) <= -self.cfg.block_counter_60m or (dir_sign * m120) <= -self.cfg.block_counter_120m:
            self.signals_blocked_htf += 1
            return events

        # Causal M1 context alignment: don't fight an active opposing M1 trend
        m1_bias = int(m1_context.get("bias") or 0) if isinstance(m1_context, dict) else 0
        m1_lbl = str(m1_context.get("label") or "") if isinstance(m1_context, dict) else ""
        if m1_bias == -dir_sign and ("BREAK" in m1_lbl or "TREND" in m1_lbl):
            return events

        entry_px = ask if cand_side == "BUY" else bid
        stop_px = entry_px - self.cfg.initial_stop_price if cand_side == "BUY" else entry_px + self.cfg.initial_stop_price
        lot = float(self.cfg.leg_lot)
        self.basket = _CryptoBasket(
            side=cand_side,
            trigger_mode=trig_mode,
            opened_at=float(ts),
            avg_entry=entry_px,
            leg1_entry=entry_px,
            total_volume=lot,
            remaining_volume=lot,
            legs=1,
            stop_price=stop_px,
            peak_price=bid if cand_side == "BUY" else ask,
        )
        events.append({
            "type": "OPEN_L1",
            "engine": self.cfg.name,
            "engine_label": "CRYPTO_WAVE",
            "trigger_mode": trig_mode,
            "side": cand_side,
            "entry": round(entry_px, 6),
            "leg_lot": lot,
            "total_volume": lot,
            "stop": round(stop_px, 6),
        })
        return events
