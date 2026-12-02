"""Dedicated 24/7 medium-timeframe trend-wave & pullback engine for crypto CFDs (BITCOIN_i / ETHEREUM_i).

Why crypto needs a dedicated engine inside All-Weather V5 (while Gold XAUUSD_i stays untouched):
- Alpari crypto CFDs carry ~7-15 bps live spread (6x-10x wider relative to price than Gold's ~1.1 bps).
- Crypto moves in 5m-45m stair-steps with routine 30%-45% stop-hunt pullbacks ($10-$14 on ETH,
  $250-$400 on BTC). Chasing an already-extended 15m/60m high puts a breakout stop right at the
  pullback bottom, and late pyramiding near wave peaks turns winners into breakeven scratches.
- This engine operates strictly causally in Gold-normalized space (0.40 norm = 1x live ref_spread;
  1.00 norm = 2.5x ref_spread) with exact Gold risk-parity sizing:
    1) Mode A1 (`CRYPTO_BREAK_5M`) & A2 (`CRYPTO_BREAK_15M`): EARLY base breakouts aligned with 30m
       direction, guarded by a hard 60m Anti-Chase extension cap (`<= 4.20 norm` from 60m base) and
       a 120m Double-Top / Double-Bottom ceiling guard so we NEVER buy blow-off peaks or double tops.
    2) Mode B (`CRYPTO_PB`): 45-minute trend pullback-reclaim — detects a real impulse wave
       (`>= 3.60 norm`), waits for a 22%-62% higher-low / lower-high pullback, and enters on
       confirmed 90s/3m momentum resumption at a steep discount vs. the breakout peak.
    3) Single-leg risk-parity sizing (`max_legs=1`, no late pyramiding), 50% partial profit bank at
       `+2.00 norm` with immediate profitable BE+ lock (`+0.25 norm`), and dynamic Chandelier peak
       trailing armed at `+2.80 norm` (`trail = clamp(0.32 * peak_fav, 1.15, 1.80)`).
    4) Strictly causal HTF 60m/120m counter-trend guard, M1 context alignment, and win/loss cooldowns.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")


@dataclass
class CryptoWaveConfig:
    """All price distances are in Gold-normalized units (0.40 = 1x ref_spread; 1.00 = 2.5x ref_spread)."""

    name: str = "CRYPTO_WAVE_V5"
    multiplier: float = 100.0
    leg_lot: float = 0.02
    add_lot: float = 0.0
    max_legs: int = 1
    allow_partial_split: bool = True
    allow_pullback: bool = True
    allow_break_5m: bool = True
    allow_break_15m: bool = True

    # Mode A1: Early 5m base breakout (aligned with prior 10m+ trend OR sharp session-open impulse)
    min_5m_move: float = 2.00          # 5.0x ref_spread (~$240 BTC @ $48 ref, ~$8.75 ETH @ $1.75 ref)
    min_5m_eff: float = 0.52           # clean directional path, rejects chop
    min_90s_confirm: float = 0.65      # active momentum still pushing in breakout direction
    min_15m_range: float = 2.10        # real expansion, not flat micro-noise
    breakout_ext_tol: float = 0.45     # near 15m extreme
    min_30m_align_5m: float = 0.70     # 30m must already lean same way
    min_prior_10m_follow: float = 0.50  # prior 10m (t-15m..t-5m) already leans same way
    strong_5m_override: float = 2.55   # sharp session-open drop/pump out of a flat base (>=6.375x ref_spread)
    strong_5m_override_eff: float = 0.58  # must be clean directional push, not a choppy wick

    # Mode A2: Sustained 15m trend breakout
    min_15m_move: float = 3.00         # 7.5x ref_spread
    min_15m_eff: float = 0.45
    min_3m_confirm: float = 0.80
    min_30m_align_15m: float = 1.10

    # Hard Anti-Chase & Double-Top / Double-Bottom Ceiling Guards (for breakouts)
    max_60m_extension_5m: float = 4.20   # NEVER buy breakout if already >4.2 norm above 60m low
    max_60m_extension_15m: float = 4.60
    ceiling_120m_block_dist: float = 1.80  # block BUY 0.05..1.80 norm below an older 120m ceiling
    ceiling_120m_min_age_min: int = 10

    # Mode B: 45-minute trend pullback-reclaim (primary high-RR crypto setup)
    pb_lookback_min: int = 45
    pb_min_wave: float = 3.60          # prior impulse wave >= 9.0x ref_spread
    pb_min_peak_age_min: int = 3       # peak must be >= 3 min old (genuine pullback)
    pb_min_retrace_frac: float = 0.22  # 22%..62% pullback off wave extreme
    pb_max_retrace_frac: float = 0.62
    pb_min_retrace_abs: float = 1.10   # meaningful discount vs. peak
    pb_hl_buffer: float = 0.80         # 10m pullback extreme must stay structurally higher/lower
    pb_min_bounce_10m: float = 0.55    # must have actually turned off the 10m pullback extreme
    pb_min_3m_resume: float = 0.65     # 3m momentum resumed in trend direction
    pb_min_90s_resume: float = 0.25    # 90s momentum confirms turn
    pb_ceiling_clear_dist: float = 1.30

    # Risk & profit management (Gold-normalized exact risk-parity)
    initial_stop_price: float = 2.80     # 7.0x ref_spread -> exact Gold SL parity (~$5.60 @ 1x)
    partial_arm_price: float = 2.00      # bank 50% at +5.0x ref_spread
    partial_take_frac: float = 0.50
    partial_runner_sl_lock: float = 0.25  # immediately move runner SL to +0.25 norm (profitable BE+)
    be_arm_price: float = 2.00           # fallback BE+ lock when partial split unavailable
    be_lock_profit: float = 0.25
    trail_arm_price: float = 2.80        # arm dynamic Chandelier trail at +7.0x ref_spread
    trail_min_pullback: float = 1.15
    trail_max_pullback: float = 1.80
    trail_peak_frac: float = 0.32
    max_hold_sec: float = 2700.0         # 45m max hold for unextended trades
    runner_max_hold_sec: float = 5400.0  # 90m max hold for trailing winners
    loser_timeout_sec: float = 0.0       # optional fast time-stop if still negative (0 = disabled)

    # Causal regime & quality filters
    block_counter_60m: float = 8.00
    block_counter_120m: float = 12.00
    max_15m_exhaustion: float = 9.00
    max_spread_price: float = 0.90       # 2.25x ref_spread (allows normal Monday open spreads, blocks rollover spikes)
    min_history_sec: float = 900.0       # require 15m of history (satisfied immediately via M1 seed)
    cooldown_win_sec: float = 240.0      # 4m cooldown after a winner (anti-chase already blocks peaks)
    cooldown_loss_sec: float = 600.0     # 10m cooldown after a loser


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
    add_done: bool = False
    banked_pnl_usd: float = 0.0


class CryptoWaveEngine:
    """Strictly causal 24/7 crypto trend-wave & pullback paper engine (Gold-normalized space)."""

    def __init__(self, cfg: CryptoWaveConfig, *, initial_capital_usd: float = 1000.0) -> None:
        self.cfg = cfg
        self.initial_capital_usd = float(initial_capital_usd)
        self.realized_pnl_usd: float = 0.0
        self.peak_equity_usd: float = float(initial_capital_usd)
        self.max_dd_usd: float = 0.0
        self.trades_closed: list[dict[str, Any]] = []
        self.basket: _CryptoBasket | None = None
        self.cooldown_until: float = 0.0
        self.signals_blocked_htf: int = 0
        self.signals_blocked_chase: int = 0

        # 1-second mid history (30 minutes = 1800s) + 1-minute OHLC-summary history (130 minutes)
        self._sec_ts: deque[int] = deque(maxlen=1900)
        self._sec_px: deque[float] = deque(maxlen=1900)
        # (minute_id, high, low, close)
        self._min_hist: deque[tuple[int, float, float, float]] = deque(maxlen=140)
        self._last_sec: int = -1
        self._last_min: int = -1

        # Cached latest radar metrics (in normalized units)
        self.last_move_5m: float = 0.0
        self.last_move_15m: float = 0.0

    def reset_buffers(self) -> None:
        """Reset rolling price buffers across >120s gaps / freezes while preserving closed trades."""
        self._sec_ts.clear()
        self._sec_px.clear()
        self._min_hist.clear()
        self._last_sec = -1
        self._last_min = -1
        self.last_move_5m = 0.0
        self.last_move_15m = 0.0

    def seed_m1_bars(self, norm_bars: list[list[float]], *, server_now_ts: float) -> int:
        """Warm up 15m/30m/45m/60m/120m history from closed normalized MT5 M1 bars (strictly causal)."""
        if not norm_bars:
            return 0
        closed = [b for b in norm_bars if len(b) >= 5 and (float(b[0]) + 60.0) <= server_now_ts]
        closed.sort(key=lambda b: float(b[0]))
        minutes = []
        seconds = []
        first_min = self._min_hist[0][0] if self._min_hist else None
        first_sec = self._sec_ts[0] if self._sec_ts else None
        for b in closed[-130:]:
            bar_ts = int(float(b[0]))
            o, h, lo, c = map(float, b[1:5])
            if c <= 0.0:
                continue
            bh, bl = max(o, h, lo, c), min(o, h, lo, c)
            if first_min is None or bar_ts // 60 < first_min:
                minutes.append((bar_ts // 60, bh, bl, c))
            if server_now_ts - bar_ts <= 1850 and (first_sec is None or bar_ts + 59 < first_sec):
                for off, px in ((0, o), (20, bl if c >= o else bh), (40, bh if c >= o else bl), (59, c)):
                    seconds.append((bar_ts + off, px))
        # Prepend into free capacity only: never evict a newer live sample.
        min_room = self._min_hist.maxlen - len(self._min_hist)
        sec_room = self._sec_ts.maxlen - len(self._sec_ts)
        if minutes and min_room:
            self._min_hist.extendleft(reversed(minutes[-min_room:]))
            self._last_min = self._min_hist[-1][0]
        if seconds and sec_room:
            for stamp, price in reversed(seconds[-sec_room:]):
                self._sec_ts.appendleft(stamp)
                self._sec_px.appendleft(price)
            self._last_sec = self._sec_ts[-1]
        return min(len(minutes), min_room)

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
        if not self._sec_ts or sec_i > self._last_sec:
            self._sec_ts.append(sec_i)
            self._sec_px.append(mid)
            self._last_sec = sec_i
        elif sec_i == self._last_sec:
            self._sec_px[-1] = mid

        m_id = sec_i // 60
        if not self._min_hist or m_id > self._last_min:
            self._min_hist.append((m_id, mid, mid, mid))
            self._last_min = m_id
        elif m_id == self._last_min:
            prev_m, prev_h, prev_l, _ = self._min_hist[-1]
            self._min_hist[-1] = (prev_m, max(prev_h, mid), min(prev_l, mid), mid)

    def _window_start_idx(self, now_sec: int, lookback_sec: int) -> int:
        n = len(self._sec_ts)
        if n < 2:
            return -1
        cutoff = now_sec - lookback_sec
        idx = bisect_right(self._sec_ts, cutoff) - 1
        if idx < 0:
            idx = 0
        if idx >= n - 1:
            return -1
        return idx

    def _fast_move_span(self, now_sec: int, lookback_sec: int) -> tuple[float, int]:
        """O(log N) bit-exact trailing (move, span_sec) without scanning the full window."""
        idx = self._window_start_idx(now_sec, lookback_sec)
        if idx < 0:
            return 0.0, 0
        return self._sec_px[-1] - self._sec_px[idx], self._sec_ts[-1] - self._sec_ts[idx]

    def _window_stats(self, now_sec: int, lookback_sec: int) -> tuple[float, float, float, float, int]:
        """Return (move, efficiency, hi, lo, span_sec) over the trailing `lookback_sec` window."""
        idx = self._window_start_idx(now_sec, lookback_sec)
        if idx < 0:
            return 0.0, 0.0, 0.0, 0.0, 0
        sec_ts = self._sec_ts
        sec_px = self._sec_px
        n = len(sec_ts)
        s0 = sec_ts[idx]
        p0 = sec_px[idx]
        p1 = sec_px[-1]
        span = sec_ts[-1] - s0
        move = p1 - p0
        hi = p0
        lo = p0
        path = 0.0
        # Coarse 15s path sampling so 1s bid/ask micro-jitter doesn't distort trend efficiency
        last_s = s0
        last_p = p0
        for i in range(idx + 1, n):
            s_i = sec_ts[i]
            px = sec_px[i]
            if px > hi:
                hi = px
            elif px < lo:
                lo = px
            if (s_i - last_s) >= 15:
                path += abs(px - last_p)
                last_s = s_i
                last_p = px
        path += abs(p1 - last_p)
        eff = abs(move) / max(path, 1e-9)
        return move, min(1.0, eff), hi, lo, span

    def _min_window_ext(self, now_min: int, lookback_min: int) -> tuple[float, float, int, float, int, int]:
        """Return (move, hi, hi_min, lo, lo_min, span_min) over trailing `lookback_min` minutes."""
        if len(self._min_hist) < 2:
            return 0.0, 0.0, now_min, 0.0, now_min, 0
        cutoff = now_min - lookback_min
        bars: list[tuple[int, float, float, float]] = []
        for row in reversed(self._min_hist):
            bars.append(row)
            if row[0] <= cutoff:
                break
        if len(bars) < 2:
            return 0.0, 0.0, now_min, 0.0, now_min, 0
        bars.reverse()
        span_min = bars[-1][0] - bars[0][0]
        move = bars[-1][3] - bars[0][3]
        hi = -1e18
        hi_min = bars[0][0]
        lo = 1e18
        lo_min = bars[0][0]
        for m_i, bh, bl, _ in bars:
            if bh > hi:
                hi = bh
                hi_min = m_i
            if bl < lo:
                lo = bl
                lo_min = m_i
        return move, hi, hi_min, lo, lo_min, span_min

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
        m5, span5 = self._fast_move_span(now_sec, 300)
        m15, span15 = self._fast_move_span(now_sec, 900)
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

            # 50% partial profit bank at +2.00 norm + immediate profitable BE+ runner lock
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
                        b.avg_entry + self.cfg.partial_runner_sl_lock
                        if b.side == "BUY"
                        else b.avg_entry - self.cfg.partial_runner_sl_lock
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

            # Fallback BE+ lock (e.g., when lot size is 0.01 and cannot be split)
            if peak_fav >= self.cfg.be_arm_price:
                be_sl = (
                    b.avg_entry + self.cfg.be_lock_profit
                    if b.side == "BUY"
                    else b.avg_entry - self.cfg.be_lock_profit
                )
                if (b.side == "BUY" and be_sl > b.stop_price) or (b.side == "SELL" and be_sl < b.stop_price):
                    b.stop_price = be_sl

            # Dynamic Chandelier peak trail (tightens cleanly as profit grows)
            if peak_fav >= self.cfg.trail_arm_price:
                trail_dist = min(
                    self.cfg.trail_max_pullback,
                    max(self.cfg.trail_min_pullback, self.cfg.trail_peak_frac * peak_fav),
                )
                tr_sl = (
                    b.peak_price - trail_dist
                    if b.side == "BUY"
                    else b.peak_price + trail_dist
                )
                if (b.side == "BUY" and tr_sl > b.stop_price) or (b.side == "SELL" and tr_sl < b.stop_price):
                    b.stop_price = tr_sl

            # Optional fast time-stop for stale losers (prevents 45m slow bleeds to full SL)
            hold_sec = float(ts) - b.opened_at
            if (
                self.cfg.loser_timeout_sec > 0.0
                and not b.partial_done
                and hold_sec >= self.cfg.loser_timeout_sec
                and fav <= 0.0
            ):
                events.extend(self.close_open(ts, bid, ask, reason="loser_timeout"))
                return events

            # Max hold safety exit
            max_h = self.cfg.runner_max_hold_sec if (b.partial_done or fav > 1.5) else self.cfg.max_hold_sec
            if hold_sec >= max_h:
                events.extend(self.close_open(ts, bid, ask, reason="max_hold_timeout"))
            return events

        # 2) Entry scan (flat)
        if external_has_open or float(ts) < self.cooldown_until:
            return events
        if spread > self.cfg.max_spread_price:
            return events
        # Require at least 15m of rolling price history so 30m/45m/60m structure is meaningful
        if span15 < min(self.cfg.min_history_sec, 600.0) or span5 < 240:
            return events

        # Exhaustion cap: don't chase vertical 15m blow-offs
        if abs(m15) > self.cfg.max_15m_exhaustion:
            return events

        m90, _ = self._fast_move_span(now_sec, 90)
        m3, _ = self._fast_move_span(now_sec, 180)
        _, hi45, hi45_min, lo45, lo45_min, span45 = self._min_window_ext(now_min, self.cfg.pb_lookback_min)

        can_pb = (
            self.cfg.allow_pullback
            and span45 >= 15
            and (hi45 - lo45) >= self.cfg.pb_min_wave
            and (
                (m3 >= self.cfg.pb_min_3m_resume and m90 >= self.cfg.pb_min_90s_resume)
                or (m3 <= -self.cfg.pb_min_3m_resume and m90 <= -self.cfg.pb_min_90s_resume)
            )
        )
        can_a1 = self.cfg.allow_break_5m and abs(m5) >= self.cfg.min_5m_move and abs(m90) >= self.cfg.min_90s_confirm
        can_a2 = (
            self.cfg.allow_break_15m
            and span15 >= 600
            and abs(m15) >= self.cfg.min_15m_move
            and abs(m3) >= self.cfg.min_3m_confirm
        )
        if not (can_pb or can_a1 or can_a2):
            return events

        m30, _, _, _, _, span30 = self._min_window_ext(now_min, 30)
        m60, hi60, _, lo60, _, _ = self._min_window_ext(now_min, 60)
        m120, hi120, hi120_min, lo120, lo120_min, _ = self._min_window_ext(now_min, 120)

        cand_side = ""
        trig_mode = ""

        # Mode B FIRST (preferred high-RR setup): 45m trend pullback-reclaim
        if can_pb:
            wave45 = hi45 - lo45
            _, _, hi10, lo10, _ = self._window_stats(now_sec, 600)
            # Uptrend pullback: wave low occurred BEFORE wave high, now discounted 22%..62% and turning back UP
            if lo45_min < hi45_min and (now_min - hi45_min) >= self.cfg.pb_min_peak_age_min:
                dip = hi45 - mid
                frac = dip / max(wave45, 1e-9)
                if (
                    self.cfg.pb_min_retrace_frac <= frac <= self.cfg.pb_max_retrace_frac
                    and dip >= self.cfg.pb_min_retrace_abs
                    and lo10 >= (lo45 + self.cfg.pb_hl_buffer)
                    and (mid - lo10) >= self.cfg.pb_min_bounce_10m
                    and m3 >= self.cfg.pb_min_3m_resume
                    and m90 >= self.cfg.pb_min_90s_resume
                ):
                    # Avoid buying right beneath an unbroken older 120m ceiling
                    old_ceil = (now_min - hi120_min) >= self.cfg.ceiling_120m_min_age_min
                    if not (old_ceil and 0.0 < (hi120 - mid) < self.cfg.pb_ceiling_clear_dist):
                        cand_side, trig_mode = "BUY", "CRYPTO_PB"
            # Downtrend pullback: wave high occurred BEFORE wave low, bounced 22%..62% and turning back DOWN
            elif hi45_min < lo45_min and (now_min - lo45_min) >= self.cfg.pb_min_peak_age_min:
                bounce = mid - lo45
                frac = bounce / max(wave45, 1e-9)
                if (
                    self.cfg.pb_min_retrace_frac <= frac <= self.cfg.pb_max_retrace_frac
                    and bounce >= self.cfg.pb_min_retrace_abs
                    and hi10 <= (hi45 - self.cfg.pb_hl_buffer)
                    and (hi10 - mid) >= self.cfg.pb_min_bounce_10m
                    and m3 <= -self.cfg.pb_min_3m_resume
                    and m90 <= -self.cfg.pb_min_90s_resume
                ):
                    old_floor = (now_min - lo120_min) >= self.cfg.ceiling_120m_min_age_min
                    if not (old_floor and 0.0 < (mid - lo120) < self.cfg.pb_ceiling_clear_dist):
                        cand_side, trig_mode = "SELL", "CRYPTO_PB"

        # Lazy 15m/5m full stats only when Mode A1 or A2 can actually trigger
        eff15 = 0.0
        hi15 = 0.0
        lo15 = 0.0
        rng15 = 0.0
        if not cand_side and (can_a1 or can_a2):
            _, eff15, hi15, lo15, _ = self._window_stats(now_sec, 900)
            rng15 = hi15 - lo15

        # Mode A1: EARLY 5m base breakout (strictly guarded by prior 10m lead-in, 30m alignment, 60m Anti-Chase & 120m ceiling)
        prior_10m = m15 - m5
        if not cand_side and can_a1 and rng15 >= self.cfg.min_15m_range:
            _, eff5, _, _, _ = self._window_stats(now_sec, 300)
            if eff5 >= self.cfg.min_5m_eff:
                if (
                    m5 >= self.cfg.min_5m_move
                    and m90 >= self.cfg.min_90s_confirm
                    and (hi15 - mid) <= self.cfg.breakout_ext_tol
                    and (span30 < 15 or m30 >= self.cfg.min_30m_align_5m)
                    and (
                        prior_10m >= self.cfg.min_prior_10m_follow
                        or (m5 >= self.cfg.strong_5m_override and eff5 >= self.cfg.strong_5m_override_eff)
                    )
                ):
                    ext60 = mid - lo60
                    old_ceil = (now_min - hi120_min) >= self.cfg.ceiling_120m_min_age_min
                    near_ceil = old_ceil and 0.0 < (hi120 - mid) < self.cfg.ceiling_120m_block_dist
                    if ext60 <= self.cfg.max_60m_extension_5m and not near_ceil:
                        cand_side, trig_mode = "BUY", "CRYPTO_BREAK_5M"
                    else:
                        self.signals_blocked_chase += 1
                elif (
                    m5 <= -self.cfg.min_5m_move
                    and m90 <= -self.cfg.min_90s_confirm
                    and (mid - lo15) <= self.cfg.breakout_ext_tol
                    and (span30 < 15 or m30 <= -self.cfg.min_30m_align_5m)
                    and (
                        prior_10m <= -self.cfg.min_prior_10m_follow
                        or (m5 <= -self.cfg.strong_5m_override and eff5 >= self.cfg.strong_5m_override_eff)
                    )
                ):
                    ext60 = hi60 - mid
                    old_floor = (now_min - lo120_min) >= self.cfg.ceiling_120m_min_age_min
                    near_floor = old_floor and 0.0 < (mid - lo120) < self.cfg.ceiling_120m_block_dist
                    if ext60 <= self.cfg.max_60m_extension_5m and not near_floor:
                        cand_side, trig_mode = "SELL", "CRYPTO_BREAK_5M"
                    else:
                        self.signals_blocked_chase += 1

        # Mode A2: Sustained 15m trend breakout (anti-chase & ceiling guarded)
        if not cand_side and can_a2 and rng15 >= self.cfg.min_15m_range and eff15 >= self.cfg.min_15m_eff:
            if (
                m15 >= self.cfg.min_15m_move
                and m3 >= self.cfg.min_3m_confirm
                and (hi15 - mid) <= self.cfg.breakout_ext_tol
                and (span30 < 15 or m30 >= self.cfg.min_30m_align_15m)
            ):
                ext60 = mid - lo60
                old_ceil = (now_min - hi120_min) >= self.cfg.ceiling_120m_min_age_min
                near_ceil = old_ceil and 0.0 < (hi120 - mid) < self.cfg.ceiling_120m_block_dist
                if ext60 <= self.cfg.max_60m_extension_15m and not near_ceil:
                    cand_side, trig_mode = "BUY", "CRYPTO_BREAK_15M"
                else:
                    self.signals_blocked_chase += 1
            elif (
                m15 <= -self.cfg.min_15m_move
                and m3 <= -self.cfg.min_3m_confirm
                and (mid - lo15) <= self.cfg.breakout_ext_tol
                and (span30 < 15 or m30 <= -self.cfg.min_30m_align_15m)
            ):
                ext60 = hi60 - mid
                old_floor = (now_min - lo120_min) >= self.cfg.ceiling_120m_min_age_min
                near_floor = old_floor and 0.0 < (mid - lo120) < self.cfg.ceiling_120m_block_dist
                if ext60 <= self.cfg.max_60m_extension_15m and not near_floor:
                    cand_side, trig_mode = "SELL", "CRYPTO_BREAK_15M"
                else:
                    self.signals_blocked_chase += 1

        if not cand_side:
            return events

        # Causal HTF 60m / 120m counter-trend guard
        dir_sign = 1 if cand_side == "BUY" else -1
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
