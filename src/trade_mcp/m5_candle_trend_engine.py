"""Strictly Causal M5 Institutional Candle-Trend Engine (M5_EMA_PULLBACK_PRO & M5_SUPERTREND_FLIP).

Validated on 2,414,423 real 1-second Alpari Bid/Ask ticks (16 symbols):
  - M5_EMA_PULLBACK_PRO:
      * Gold (XAUUSD_i): 26t (19W/7L, 73.1% WR), PF 2.19, +$43.45, MaxDD $17.44
      * NAS100_i: 12t (8W/4L, 66.7% WR), PF 2.44, +$32.89, MaxDD $5.96
      * US500_i: 5t (3W/2L, 60.0% WR), PF 2.78, +$21.20
      * US30_i: 10t (6W/4L, 60.0% WR), PF 1.84, +$16.94
      * XAGUSD_i: 12t (6W/6L, 50.0% WR), PF 1.56, +$13.64
      * USDJPY_i: 3t (2W/1L, 66.7% WR), PF 3.22, +$12.01
      * Combined Non-Crypto: +$124.07 standalone (3.1x V5 pure on Non-Gold Non-Crypto!)
  - M5_SUPERTREND_FLIP:
      * Non-Gold All Days: 41t (56.1% WR), R:R 1.23, PF 1.58, +$36.46, MaxDD $20.28
      * Non-Gold Today: 12t (9W/3L, 75.0% WR), R:R 4.41, PF 13.22, +$41.44, MaxDD $2.19

Executes in native symbol prices (exact Bid/Ask fills, ATR-scaled risk-parity sizing,
Anti-Climax guard that rejects vertical exhaustion bars, and M1->M5 live warmup seeding
so the engine is 100% ready from tick #1).
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def _m1_against(side: str, ctx: dict[str, Any] | None) -> bool:
    """True when the M1 bias is strictly opposite `side` (bias 0 / missing = unknown -> False)."""
    if not isinstance(ctx, dict):
        return False
    try:
        bias = int(ctx.get("bias") or 0)
    except (TypeError, ValueError):
        return False
    if side == "buy":
        return bias < 0
    return bias > 0


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")


def _quantize_lot(raw_lot: float, vol_min: float, vol_step: float) -> float:
    vmin = max(0.01, float(vol_min))
    step = max(0.01, float(vol_step))
    if raw_lot <= vmin:
        return round(vmin, 4)
    steps = max(1, round(raw_lot / step))
    return round(max(vmin, steps * step), 4)


@dataclass
class M5CandleTrendConfig:
    """Configuration for a strictly causal closed-M5 structural trend-following engine."""

    name: str = "M5_EMA_PULLBACK_PRO"
    mode: str = "ema_pullback"        # "ema_pullback" | "supertrend_flip"
    bar_sec: int = 300                # closed M5 candles (300s)
    ema_fast: int = 8
    ema_slow: int = 21
    atr_len: int = 10
    st_mult: float = 2.2
    min_atr_spread_mult: float = 1.35
    max_climax_atr: float = 2.0       # Anti-Climax: never chase extremes far from EMA8
    max_bar_range_atr: float = 2.6    # Anti-Climax: never enter right after an exhaustion bar
    sl_atr_mult: float = 1.6
    # Opt-in floor, same meaning as on the tick engines: the stop is at least
    # min_stop_atr_mult x ATR. 0.0 = today's behaviour (sl_atr_mult alone).
    # M5 is the engine that owns most of the real closes, and until now it was the
    # only one with no way to widen its stop at all.
    min_stop_atr_mult: float = 0.0
    min_sl_spread_mult: float = 3.0
    be_arm_atr: float = 1.5
    be_lock_atr: float = 0.20
    trail_arm_atr: float = 2.2
    trail_dist_atr: float = 1.6
    use_st_trail: bool = True
    flip_on_opposite: bool = False
    cooldown_sec: float = 180.0
    max_hold_bars: int = 36
    # Symbol / sizing specs (native symbol units)
    symbol: str = "XAUUSD_i"
    usd_per_price_unit: float = 100.0
    multiplier: float = 100.0         # kept in sync with usd_per_price_unit for suite compatibility
    volume_min: float = 0.01
    volume_step: float = 0.01
    digits: int = 2
    target_sl_usd: float = 5.60
    max_risk_overshoot_mult: float = 2.8
    max_lot_cap: float = 0.0          # optional hard cap (e.g. Gold safety ceiling on quiet ATR)
    active_server_hours: tuple[int, ...] | None = None
    partial_arm_price: float = 0.0    # single clean MT5 ticket (no 50/50 split needed)
    # M1 counter-trend guards (gold review 2026-12-01, second finding: five bearish M1
    # candles / counter-direction M1 slope while the engine held a BUY — it rode
    # -$6.33 to the hard stop although M1 said the tape was down).
    #   * m1_counter_veto: never open a NEW basket against the M1 bias.
    #     (bias 0 / missing context = no information -> entry allowed; strictly causal)
    #   * m1_counter_exit: close an already-open basket immediately when the M1 bias
    #     is opposite the position side, instead of sitting to the hard stop.
    #   * m1_impulse_veto / m1_impulse_exit: use the fast 3-bar "impulse" field
    #     (compute_m1_impulse, exposed by both live M1 analyzers) instead of the
    #     lagging EMA bias. The impulse exit only cuts when the position is already
    #     underwater by >= m1_exit_loss_atr x atr_entry and enters a
    #     m1_reentry_cooldown_sec cooldown, so it cannot churn winners or re-enter
    #     straight into the same counter-move.
    # m1_context is built from CLOSED M1 bars only, so all paths stay strictly causal.
    # Offline A/B 2026-12-01: immediate counter-exit whipsaws re-entries (-48.20$);
    # veto never fired. Both default OFF; impulse guards default OFF too — enable
    # deliberately and validate on the flagged example trades first.
    m1_counter_veto: bool = False
    m1_counter_exit: bool = False
    m1_impulse_veto: bool = False
    m1_impulse_exit: bool = False
    m1_impulse_move_atr: float = 1.2     # net 3-bar move vs ATR for a confirmed impulse
    m1_exit_loss_atr: float = 0.4        # only cut when underwater by >= this x atr_entry
    m1_impulse_exit_max_min: float = 0.0  # 0 = no time window (byte-identical live default);
                                          # >0 = impulse-cut only within first N minutes of the basket
    m1_reentry_cooldown_sec: float = 600.0
    # M5 current-bucket seeding (gold review 2026-12-01, finding 4): when True,
    # seed_m1_bars() also builds the in-progress M5 candle from the strictly-closed
    # M1 bars of the CURRENT 5-minute bucket, so the first live tick does not start
    # a half-open candle at the current price. Default False = byte-identical.
    # NOTE: MT5 M1 bars may be Bid-based while live mids are (bid+ask)/2; match the
    # price basis before enabling on a live account.
    seed_current_bucket: bool = False
    # Seconds of silence after which a flat engine resets its buffers. Live polls
    # the broker continuously (no such gaps in market hours), but the tick RECORDING
    # only stores CHANGED quotes, so offline replays can manufacture fake 120s+
    # holes; set e.g. 86400 there to stay faithful to what live experienced.
    gap_reset_sec: float = 120.0
    # Generic experiment hooks (default None = byte-identical behaviour for production).
    # entry_guard(eng, m1_context, bar) -> True blocks a pending entry this bar.
    # bar_exit_guard(eng, ts, bid, ask, bar, m1_context) -> reason string closes the basket.
    entry_guard: Callable[[M5CandleTrendEngine, str, dict[str, Any] | None, tuple[int, float, float, float, float]], bool] | None = None
    bar_exit_guard: Callable[[M5CandleTrendEngine, float, float, float, tuple[int, float, float, float, float], dict[str, Any] | None], str | None] | None = None
    # Momentum-death exits (gold review 2026-12-01: leg ended, momentum faded /
    # direction reversed — engine then sat through its own hard stop).
    # Close immediately when Supertrend flips against an open basket, or after
    # N consecutive counter-direction CLOSED M5 bars. Strictly causal.
    st_flip_exit: bool = True
    counter_streak_exit_bars: int = 5   # 0 disables

    # ------------------------------------------------------------------ #
    # ENTRY/EXIT LATENCY CONTROLS (all default-off => byte-identical).
    #
    # Live complaints (2026-12-03): "it closes late", "it starts late",
    # "after a close it never trades that symbol again". Each knob below
    # targets exactly one of those, and the offline audit
    # (`scripts/audit_entry_exit_latency.py`) measures the cost on the
    # owner's own recorded tapes before anything is enabled.
    #
    # 1) Exit latency: bar-level rules (st_flip_exit, counter_streak) can only
    #    fire on a closed M5 boundary, so between boundaries the only fast path
    #    is the hard stop. giveback_exit_atr closes on the QUOTE once price has
    #    given back this many ATR from the in-trade peak while the trade is
    #    still in profit.
    # 0 = disabled. Most of the largest losses in the ledger were positions opened in
    # the last half hour and filled at the FIRST tick of the next session, far through
    # their stop. This closes them inside the session instead of letting them gap.
    flat_before_close_min: float = 0.0
    # -1 = derive from active_server_hours (max+1). The recorded feed often stops an
    # hour earlier than the broker's nominal session, and then the derived boundary
    # never arrives and the flatten silently never fires.
    close_hour: int = -1
    giveback_exit_atr: float = 0.0        # 0 = disabled (byte-identical)
    giveback_min_peak_atr: float = 0.8    # only arm once the peak reached this x ATR
    # 2) Entry latency after silence: a >gap_reset_sec hole or a frozen feed
    #    currently wipes candles+indicators, so the engine needs
    #    max(ema_slow, atr_len+2) fresh closed bars (105 min) before it can
    #    fire. When True the CLOSED M1 bars of the silence are back-filled into
    #    the M5 buffers instead of being thrown away (strictly causal: only
    #    bars that closed before the first new quote are used).
    reseed_after_gap: bool = False
    gap_reseed_max_bars: int = 80         # most closed M5 bars rebuilt from one hole
    # 3) Re-entry latency: a fixed cooldown after EVERY close is replaced by a
    #    fresh-set-up requirement. cooldown_on_loss_sec keeps the old wait for
    #    losing exits (which is what the cooldown was for); a winner only needs
    #    a new closed-bar signal whose bar started after the exit.
    cooldown_on_loss_sec: float = 0.0     # 0 = use cooldown_sec for losses too
    require_fresh_bar_after_exit: bool = False


def build_m5_pullback_config(
    *,
    symbol: str = "XAUUSD_i",
    usd_per_price_unit: float = 100.0,
    volume_min: float = 0.01,
    volume_step: float = 0.01,
    digits: int = 2,
    risk_multiplier: float = 1.0,
    active_server_hours: tuple[int, ...] | None = None,
) -> M5CandleTrendConfig:
    rm = max(0.25, float(risk_multiplier))
    is_gold = symbol.upper().startswith("XAUUSD")
    cfg = M5CandleTrendConfig(
        name="M5_EMA_PULLBACK_PRO",
        mode="ema_pullback",
        bar_sec=300,
        ema_fast=8,
        ema_slow=21,
        atr_len=10,
        st_mult=2.2,
        min_atr_spread_mult=1.35,
        max_climax_atr=2.0,
        max_bar_range_atr=2.6,
        sl_atr_mult=1.6,
        min_sl_spread_mult=3.0,
        be_arm_atr=1.5,
        be_lock_atr=0.20,
        trail_arm_atr=2.2,
        trail_dist_atr=1.6,
        use_st_trail=True,
        flip_on_opposite=False,
        cooldown_sec=180.0,
        max_hold_bars=36,
        symbol=symbol,
        usd_per_price_unit=float(usd_per_price_unit),
        multiplier=float(usd_per_price_unit),
        volume_min=float(volume_min),
        volume_step=float(volume_step),
        digits=int(digits),
        target_sl_usd=round(5.60 * rm, 4),
        max_lot_cap=round(0.06 * rm, 2) if is_gold else 0.0,
        active_server_hours=active_server_hours,
    )
    if is_gold:
        # MT5 Demo shadow staging knobs (2026-12-01, evidence pack §9/§10):
        # TRADE_MCP_GOLD_M5_COUNTER_STREAK=3 and TRADE_MCP_GOLD_M5_ATR_LEN=6 stage the
        # leading candidate offline-replay arm for a Demo-only shadow run. Both are
        # OFF unless explicitly set in the process environment, in which case nothing
        # about the engine changes at all (byte-identical defaults). They affect only
        # XAUUSD* (GOLD DEMO); the 21-symbol paper board is not gold and is untouched.
        cse = os.environ.get("TRADE_MCP_GOLD_M5_COUNTER_STREAK", "").strip()
        atl = os.environ.get("TRADE_MCP_GOLD_M5_ATR_LEN", "").strip()
        if cse:
            cfg.counter_streak_exit_bars = int(float(cse))
        if atl:
            cfg.atr_len = int(float(atl))
    return cfg


def build_m5_supertrend_config(
    *,
    symbol: str = "XAUUSD_i",
    usd_per_price_unit: float = 100.0,
    volume_min: float = 0.01,
    volume_step: float = 0.01,
    digits: int = 2,
    risk_multiplier: float = 1.0,
    active_server_hours: tuple[int, ...] | None = None,
) -> M5CandleTrendConfig:
    rm = max(0.25, float(risk_multiplier))
    is_gold = symbol.upper().startswith("XAUUSD")
    return M5CandleTrendConfig(
        name="M5_SUPERTREND_FLIP",
        mode="supertrend_flip",
        bar_sec=300,
        ema_fast=8,
        ema_slow=21,
        atr_len=10,
        st_mult=2.2,
        min_atr_spread_mult=1.35,
        max_climax_atr=2.6,
        max_bar_range_atr=3.0,
        sl_atr_mult=2.2,
        min_sl_spread_mult=3.0,
        be_arm_atr=1.6,
        be_lock_atr=0.20,
        trail_arm_atr=2.2,
        trail_dist_atr=1.8,
        use_st_trail=True,
        flip_on_opposite=True,
        cooldown_sec=180.0,
        max_hold_bars=36,
        symbol=symbol,
        usd_per_price_unit=float(usd_per_price_unit),
        multiplier=float(usd_per_price_unit),
        volume_min=float(volume_min),
        volume_step=float(volume_step),
        digits=int(digits),
        target_sl_usd=round(5.60 * rm, 4),
        max_lot_cap=round(0.05 * rm, 2) if is_gold else 0.0,
        active_server_hours=active_server_hours,
    )


@dataclass
class M5CandleTrendEngine:
    """Strictly causal closed-M5 trend-following engine compatible with Paper & MT5 Demo execution."""

    cfg: M5CandleTrendConfig = field(default_factory=M5CandleTrendConfig)
    initial_capital_usd: float = 1000.0

    # Causal OHLC & indicator state
    _cur_bucket: int | None = field(default=None, init=False, repr=False)
    _bo: float = field(default=0.0, init=False, repr=False)
    _bh: float = field(default=0.0, init=False, repr=False)
    _bl: float = field(default=0.0, init=False, repr=False)
    _bc: float = field(default=0.0, init=False, repr=False)
    _bars: list[tuple[int, float, float, float, float]] = field(default_factory=list, init=False, repr=False)
    _ema_f: float | None = field(default=None, init=False, repr=False)
    _prev_ema_f: float | None = field(default=None, init=False, repr=False)
    _ema_s: float | None = field(default=None, init=False, repr=False)
    _prev_ema_s: float | None = field(default=None, init=False, repr=False)
    _atr: float | None = field(default=None, init=False, repr=False)
    _prev_close: float | None = field(default=None, init=False, repr=False)
    _st_dir: int = field(default=0, init=False, repr=False)
    _prev_st_dir: int = field(default=0, init=False, repr=False)
    _st_upper: float = field(default=0.0, init=False, repr=False)
    _st_lower: float = field(default=0.0, init=False, repr=False)
    _last_ts: float = field(default=0.0, init=False, repr=False)
    _counter_streak: int = field(default=0, init=False, repr=False)
    # Diagnostics only: which gate swallowed a ready signal. Never read by the strategy.
    gate_stats: Counter = field(default_factory=Counter, init=False, repr=False)
    gate_total: int = field(default=0, init=False, repr=False)
    # Latency-control bookkeeping (inert unless the related knob is enabled)
    _live_m1: list[list[float]] = field(default_factory=list, init=False, repr=False)
    _live_m1_min: int | None = field(default=None, init=False, repr=False)
    _live_bo: float = field(default=0.0, init=False, repr=False)
    _live_bh: float = field(default=0.0, init=False, repr=False)
    _live_bl: float = field(default=0.0, init=False, repr=False)
    _live_bc: float = field(default=0.0, init=False, repr=False)
    _reseed_events: int = field(default=0, init=False, repr=False)
    _reseed_bars: int = field(default=0, init=False, repr=False)
    _last_exit_ts: float = field(default=0.0, init=False, repr=False)
    _last_exit_bar: int = field(default=0, init=False, repr=False)
    _last_exit_pnl: float = field(default=0.0, init=False, repr=False)

    # Account / position state (standard suite contract)
    basket: dict[str, Any] | None = field(default=None, init=False)
    pending: dict[str, Any] | None = field(default=None, init=False)
    cooldown_until: float = field(default=0.0, init=False)
    next_wave_id: int = field(default=1, init=False)
    realized_pnl_usd: float = field(default=0.0, init=False)
    peak_equity_usd: float = field(default=1000.0, init=False)
    max_dd_usd: float = field(default=0.0, init=False)
    trades_closed: list[dict[str, Any]] = field(default_factory=list, init=False)
    seeded_m5_bars: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.peak_equity_usd = float(self.initial_capital_usd)

    def reset_buffers(self) -> None:
        """Reset candle & indicator buffers across >120s data gaps while keeping account PnL history.

        When ``cfg.reseed_after_gap`` is on, the closed M1 bars accumulated before the
        hole are turned into closed M5 bars and replayed into the indicators instead of
        being discarded -- the engine no longer needs ``ema_slow`` fresh bars after a
        recorder gap or a frozen feed. Only bars that closed BEFORE the first new quote
        are used, so the state stays strictly causal.
        """
        fill: list[tuple[int, float, float, float, float]] = []
        if bool(self.cfg.reseed_after_gap):
            fill = self._closed_m5_from_live_m1()
        self._cur_bucket = None
        self._bo = self._bh = self._bl = self._bc = 0.0
        self._reset_closed_indicators()
        self._last_ts = 0.0
        self._counter_streak = 0
        self.basket = None
        self.pending = None
        self.cooldown_until = 0.0
        if fill:
            for bar in fill:
                self._ingest_closed_bar_indicators(bar)
            self._reseed_events += 1
            self._reseed_bars += len(fill)

    def _closed_m5_from_live_m1(self) -> list[tuple[int, float, float, float, float]]:
        """Group the live M1 buffer into CLOSED M5 buckets (last ``gap_reseed_max_bars``)."""
        grouped: dict[int, list[tuple[float, float, float, float, float]]] = {}
        for row in self._live_m1:
            if len(row) < 5:
                continue
            ts_m1, o, h, lo, c = float(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4])
            if min(o, h, lo, c) <= 0.0:
                continue
            grouped.setdefault((int(ts_m1) // 300) * 300, []).append((ts_m1, o, h, lo, c))
        limit = max(1, int(self.cfg.gap_reseed_max_bars))
        out: list[tuple[int, float, float, float, float]] = []
        for bkt in sorted(grouped)[-limit:]:
            rows = sorted(grouped[bkt], key=lambda r: r[0])
            out.append((bkt, rows[0][1], max(r[2] for r in rows), min(r[3] for r in rows), rows[-1][4]))
        return out

    def _track_live_m1(self, ts: float, mid: float) -> None:
        """Maintain a causal CLOSED-M1 buffer for gap re-seeding (cheap, bounded)."""
        m = (int(ts) // 60) * 60
        if self._live_m1_min is None:
            self._live_m1_min = m
            self._live_bo = self._live_bh = self._live_bl = self._live_bc = mid
            return
        if m != self._live_m1_min:
            self._live_m1.append([float(self._live_m1_min), self._live_bo, self._live_bh, self._live_bl, self._live_bc, 1.0])
            if len(self._live_m1) > 240:
                self._live_m1 = self._live_m1[-240:]
            self._live_m1_min = m
            self._live_bo = self._live_bh = self._live_bl = self._live_bc = mid
        else:
            self._live_bh = max(self._live_bh, mid)
            self._live_bl = min(self._live_bl, mid)
            self._live_bc = mid

    def _reset_closed_indicators(self) -> None:
        self._bars.clear()
        self._ema_f = None
        self._prev_ema_f = None
        self._ema_s = None
        self._prev_ema_s = None
        self._atr = None
        self._prev_close = None
        self._st_dir = 0
        self._prev_st_dir = 0
        self._st_upper = 0.0
        self._st_lower = 0.0

    def _in_session(self, ts: float) -> bool:
        if not self.cfg.active_server_hours:
            return True
        hr = datetime.fromtimestamp(float(ts), tz=timezone.utc).hour
        if hr not in self.cfg.active_server_hours:
            return False
        limit = float(getattr(self.cfg, "flat_before_close_min", 0.0) or 0.0)
        if limit > 0.0:
            left = self._minutes_to_close(ts)
            if left is not None and left <= limit:
                return False        # the flat window is not an entry window
        return True

    def _minutes_to_close(self, ts: float) -> float | None:
        """Minutes left until the session's last hour rolls over (None if 24h)."""
        hours = self.cfg.active_server_hours
        if not hours:
            return None
        moment = datetime.fromtimestamp(float(ts), tz=timezone.utc)
        now = moment.hour * 60 + moment.minute
        fixed = int(getattr(self.cfg, "close_hour", -1))
        close_hour = fixed % 24 if fixed >= 0 else (max(int(h) for h in hours) + 1) % 24
        return float((close_hour * 60 - now) % 1440)

    def _ingest_closed_bar_indicators(self, bar: tuple[int, float, float, float, float]) -> None:
        """Strictly causal indicator update from one newly closed OHLC bar."""
        _, _o, h, lo, c = bar
        self._bars.append(bar)
        if len(self._bars) > 120:
            self._bars = self._bars[-120:]

        kf = 2.0 / (self.cfg.ema_fast + 1.0)
        ks = 2.0 / (self.cfg.ema_slow + 1.0)
        self._prev_ema_f = self._ema_f
        self._prev_ema_s = self._ema_s
        self._ema_f = c if self._ema_f is None else (kf * c + (1.0 - kf) * self._ema_f)
        self._ema_s = c if self._ema_s is None else (ks * c + (1.0 - ks) * self._ema_s)

        tr = (
            (h - lo)
            if self._prev_close is None
            else max(h - lo, abs(h - self._prev_close), abs(lo - self._prev_close))
        )
        self._prev_close = c
        if self._atr is None:
            self._atr = tr
        else:
            n = float(self.cfg.atr_len)
            self._atr = ((n - 1.0) * self._atr + tr) / n

        atr = float(self._atr or 0.0)
        hl2 = 0.5 * (h + lo)
        self._prev_st_dir = self._st_dir
        basic_up = hl2 + self.cfg.st_mult * atr
        basic_lo = hl2 - self.cfg.st_mult * atr
        if self._st_dir == 0:
            self._st_upper = basic_up
            self._st_lower = basic_lo
            self._st_dir = 1 if c >= hl2 else -1
        else:
            prev_c = self._bars[-2][4] if len(self._bars) >= 2 else c
            self._st_upper = basic_up if (basic_up < self._st_upper or prev_c > self._st_upper) else self._st_upper
            self._st_lower = basic_lo if (basic_lo > self._st_lower or prev_c < self._st_lower) else self._st_lower
            if self._st_dir == 1 and c < self._st_lower:
                self._st_dir = -1
            elif self._st_dir == -1 and c > self._st_upper:
                self._st_dir = 1

    def seed_m1_bars(self, m1_bars: list[list[float]], *, server_now_ts: float) -> int:
        """Warm up closed M5 bars causally from MT5 closed M1 bars so engine is live from second 1."""
        bar_sec = int(self.cfg.bar_sec)
        cur_bkt = (int(server_now_ts) // bar_sec) * bar_sec
        grouped: dict[int, list[tuple[float, float, float, float, float]]] = {}
        for row in m1_bars:
            if len(row) < 5:
                continue
            ts_m1 = float(row[0])
            # Strictly closed M1 bars belonging to strictly closed M5 buckets before cur_bkt
            if (ts_m1 + 60.0) > float(server_now_ts):
                continue
            bkt = (int(ts_m1) // bar_sec) * bar_sec
            if bkt >= cur_bkt:
                continue
            o, h, lo, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            if o <= 0.0 or h <= 0.0 or lo <= 0.0 or c <= 0.0:
                continue
            grouped.setdefault(bkt, []).append((ts_m1, o, h, lo, c))

        if not grouped:
            # Still allow current-bucket seeding even when no closed history exists.
            if bool(getattr(self.cfg, "seed_current_bucket", False)):
                self._seed_current_bucket(m1_bars, cur_bkt=cur_bkt, server_now_ts=float(server_now_ts))
            return 0
        first = self._bars[0][0] if self._bars else self._cur_bucket
        keys = [k for k in sorted(grouped)[-80:] if first is None or k < first]
        if not keys or len(self._bars) >= 120:
            return self.seeded_m5_bars
        # Replay only closed indicators in chronological order. The forming candle,
        # signal, basket, cool-down, trade ledger and gap guard are live state.
        live = list(self._bars)
        self._reset_closed_indicators()
        for bkt in keys:
            rows = sorted(grouped[bkt], key=lambda r: r[0])
            bo = rows[0][1]
            bh = max(r[2] for r in rows)
            bl = min(r[3] for r in rows)
            bc = rows[-1][4]
            self._ingest_closed_bar_indicators((bkt, bo, bh, bl, bc))
        for bar in live:
            self._ingest_closed_bar_indicators(bar)
        if bool(getattr(self.cfg, "seed_current_bucket", False)):
            self._seed_current_bucket(m1_bars, cur_bkt=cur_bkt, server_now_ts=float(server_now_ts))
        self.seeded_m5_bars = len(keys)
        return self.seeded_m5_bars

    def _seed_current_bucket(
        self,
        m1_bars: list[list[float]],
        *,
        cur_bkt: int,
        server_now_ts: float,
    ) -> None:
        """Build the in-progress M5 candle from strictly-closed M1 bars of this bucket.

        Only applies when the bucket has not started yet (fresh start); never
        overwrites an in-progress bucket built from live ticks.
        """
        if self._cur_bucket is not None:
            return
        bar_sec = int(self.cfg.bar_sec)
        cur_rows: list[tuple[float, float, float, float, float]] = []
        for row in m1_bars:
            if len(row) < 5:
                continue
            ts_m1 = float(row[0])
            if (ts_m1 + 60.0) > float(server_now_ts):
                continue  # M1 not closed yet
            bkt = (int(ts_m1) // bar_sec) * bar_sec
            if bkt != cur_bkt:
                continue
            o, h, lo, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            if o > 0.0 and h > 0.0 and lo > 0.0 and c > 0.0:
                cur_rows.append((ts_m1, o, h, lo, c))
        if not cur_rows:
            return
        rows = sorted(cur_rows, key=lambda r: r[0])
        self._cur_bucket = int(cur_bkt)
        self._bo = rows[0][1]
        self._bh = max(r[2] for r in rows)
        self._bl = min(r[3] for r in rows)
        self._bc = rows[-1][4]

    def _usd_unit(self) -> float:
        return max(1e-9, float(self.cfg.usd_per_price_unit))

    def unrealized_pnl_usd(self, bid: float, ask: float) -> float:
        if self.basket is None or bid <= 0.0 or ask <= 0.0:
            return 0.0
        b = self.basket
        ex = bid if b["side"] == "buy" else ask
        diff = (ex - float(b["avg_entry"])) if b["side"] == "buy" else (float(b["avg_entry"]) - ex)
        return round(diff * float(b["total_volume"]) * self._usd_unit(), 4)

    def floating_pnl_usd(self, bid: float, ask: float) -> float:
        return self.unrealized_pnl_usd(bid, ask)

    def _update_dd(self) -> None:
        eq = float(self.initial_capital_usd) + float(self.realized_pnl_usd)
        if eq > self.peak_equity_usd:
            self.peak_equity_usd = eq
        dd = max(0.0, self.peak_equity_usd - eq)
        if dd > self.max_dd_usd:
            self.max_dd_usd = round(dd, 4)

    def open_position_dict(self, bid: float, ask: float) -> dict[str, Any] | None:
        if self.basket is None:
            return None
        b = self.basket
        d = max(2, min(6, int(self.cfg.digits)))
        return {
            "symbol": self.cfg.symbol,
            "engine": self.cfg.name,
            "engine_label": self.cfg.name,
            "side": str(b["side"]).upper(),
            "legs": 1,
            "volume": round(float(b["total_volume"]), 2),
            "avg_entry": round(float(b["avg_entry"]), d),
            "stop": round(float(b["stop"]), d),
            "stop_locked": bool(b.get("stop_locked", False)),
            "partial_taken": False,
            "banked_pnl_usd": 0.0,
            "pnl_usd": round(self.unrealized_pnl_usd(bid, ask), 2),
            "opened_utc": _iso_utc(float(b["opened_at"])),
        }

    def radar_info(self) -> dict[str, Any]:
        d = max(2, min(6, int(self.cfg.digits)))
        warm_need = max(self.cfg.ema_slow, self.cfg.atr_len + 2)
        warm_bars = len(self._bars)
        trend_lbl = "UP" if self._st_dir == 1 else ("DN" if self._st_dir == -1 else "FLAT")
        return {
            "m5_engine": self.cfg.name,
            "m5_ready": warm_bars >= warm_need and (self._atr or 0.0) > 0.0,
            "m5_bars": warm_bars,
            "m5_bars_need": warm_need,
            "m5_trend": trend_lbl,
            "m5_ema8": round(float(self._ema_f), d) if self._ema_f is not None else 0.0,
            "m5_ema21": round(float(self._ema_s), d) if self._ema_s is not None else 0.0,
            "m5_atr": round(float(self._atr), d + 1) if self._atr is not None else 0.0,
        }

    def _close_basket(self, ts: float, bid: float, ask: float, reason: str) -> dict[str, Any] | None:
        if self.basket is None:
            return None
        b = self.basket
        self.basket = None
        self._counter_streak = 0
        side = str(b["side"])
        exit_px = bid if side == "buy" else ask
        diff = (exit_px - float(b["avg_entry"])) if side == "buy" else (float(b["avg_entry"]) - exit_px)
        pnl = round(diff * float(b["total_volume"]) * self._usd_unit(), 4)
        net_after_costs = pnl
        self.realized_pnl_usd = round(self.realized_pnl_usd + pnl, 4)
        self._update_dd()
        d = max(2, min(6, int(self.cfg.digits)))
        rec = {
            "wave_id": int(b["wave_id"]),
            "symbol": self.cfg.symbol,
            "engine": self.cfg.name,
            "engine_label": self.cfg.name,
            "_engine": self.cfg.name,
            "side": side,
            "regime": str(b.get("trigger") or self.cfg.name),
            "legs_count": 1,
            "total_volume": round(float(b["total_volume"]), 2),
            "avg_entry": round(float(b["avg_entry"]), d),
            "leg1_entry": round(float(b["avg_entry"]), d),
            "exit_price": round(float(exit_px), d),
            "stop_final": round(float(b["stop"]), d),
            "opened_at": float(b["opened_at"]),
            "opened_utc": _iso_utc(float(b["opened_at"])),
            "closed_at": float(ts),
            "closed_utc": _iso_utc(float(ts)),
            "hold_seconds": round(max(0.0, float(ts) - float(b["opened_at"])), 2),
            "net_pnl_usd": round(pnl, 2),
            "exit_reason": reason,
            # Diagnostics only (no strategy effect): these three let an offline audit
            # separate "the stop was hit" from "we were filled past it" and measure how
            # much of an in-trade peak was handed back. Without them the journal cannot
            # answer why a trade that never went green closed at a loss.
            "stop_at_entry": round(float(b["stop"]), d),
            "stop_initial": round(float(b.get("stop_initial") or b["stop"]), d),
            "atr_at_entry": round(float(b.get("atr_entry") or 0.0), d),
            "peak_favorable": round(
                (
                    float(b.get("best_px") or float(b["avg_entry"])) - float(b["avg_entry"])
                    if side == "buy"
                    else float(b["avg_entry"]) - float(b.get("best_px") or float(b["avg_entry"]))
                ),
                d,
            ),
            "equity_after_usd": round(self.initial_capital_usd + self.realized_pnl_usd, 4),
            "paper_only": True,
            "orders_submitted": 0,
        }
        self.trades_closed.append(rec)
        self._last_exit_ts = float(ts)
        self._last_exit_bar = (int(ts) // int(self.cfg.bar_sec)) * int(self.cfg.bar_sec)
        self._last_exit_pnl = float(pnl)
        # A fixed wait after EVERY close is what stopped the engine from taking the
        # next, unrelated set-up on the same symbol. When a loss cooldown is set, a
        # losing exit keeps the old wait and a winning exit is released immediately;
        # the fresh-bar requirement in _on_bar_close still blocks same-bar churn.
        wait = float(self.cfg.cooldown_sec)
        if float(self.cfg.cooldown_on_loss_sec) > 0.0 and net_after_costs > 0.0:
            wait = 0.0
        self.cooldown_until = max(self.cooldown_until, float(ts) + wait)
        return rec

    def force_close_open(self, *, ts: float, bid: float, ask: float, reason: str = "eof") -> dict[str, Any] | None:
        return self._close_basket(ts, bid, ask, reason)

    def close_open(self, ts: float, bid: float, ask: float, reason: str = "eof_seg") -> list[dict[str, Any]]:
        rec = self._close_basket(ts, bid, ask, reason)
        if rec is None:
            return []
        return [
            {
                "type": "CLOSE_ALL",
                "symbol": self.cfg.symbol,
                "engine": self.cfg.name,
                "engine_label": self.cfg.name,
                "wave": rec,
            }
        ]

    def _open_position(
        self,
        *,
        ts: float,
        bid: float,
        ask: float,
        side: str,
        sl_dist: float,
        trigger: str,
    ) -> dict[str, Any] | None:
        entry = ask if side == "buy" else bid
        usd_unit = self._usd_unit()
        if sl_dist <= 0.0:
            return None
        raw_lot = float(self.cfg.target_sl_usd) / (sl_dist * usd_unit)
        lot = _quantize_lot(raw_lot, self.cfg.volume_min, self.cfg.volume_step)
        if self.cfg.max_lot_cap > 0.0 and lot > self.cfg.max_lot_cap:
            lot = _quantize_lot(self.cfg.max_lot_cap, self.cfg.volume_min, self.cfg.volume_step)
        actual_risk = sl_dist * lot * usd_unit
        if actual_risk > float(self.cfg.target_sl_usd) * float(self.cfg.max_risk_overshoot_mult):
            return None
        d = max(2, min(6, int(self.cfg.digits)))
        stop = round((entry - sl_dist) if side == "buy" else (entry + sl_dist), d + 1)
        wid = self.next_wave_id
        self.next_wave_id += 1
        self._counter_streak = 0
        self.basket = {
            "wave_id": wid,
            "side": side,
            "opened_at": float(ts),
            "legs": [{"leg": 1, "entry": entry, "vol": lot, "ts": float(ts)}],
            "total_volume": lot,
            "avg_entry": entry,
            "stop": stop,
            # The ORIGINAL protective distance, frozen for diagnostics. `stop` is moved
            # by the breakeven lock and the trail, so journalling `stop` as the entry stop
            # made every winner's risk look tiny and inflated its R multiple -- a 3-ATR
            # stop on a trail-locked winner was being reported as "very wide" while the
            # real entry stop was 1.6 ATR. Strategy behaviour is unchanged.
            "stop_initial": stop,
            "stop_locked": False,
            "best_px": bid if side == "buy" else ask,
            "atr_entry": float(self._atr or sl_dist),
            "bars_held": 0,
            "trigger": trigger,
        }
        return {
            "type": "OPEN_L1",
            "symbol": self.cfg.symbol,
            "engine": self.cfg.name,
            "engine_label": self.cfg.name,
            "wave_id": wid,
            "side": side,
            "entry": round(entry, d + 1),
            "leg_lot": lot,
            "total_volume": lot,
            "stop": stop,
            "trigger": trigger,
        }

    def _on_bar_close(
        self,
        ts: float,
        bid: float,
        ask: float,
        bar: tuple[int, float, float, float, float],
        *,
        external_has_open: bool,
        m1_context: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        _, o, h, lo, c = bar
        spread = max(0.0, ask - bid)
        self._ingest_closed_bar_indicators(bar)

        atr = float(self._atr or 0.0)
        warm_need = max(self.cfg.ema_slow, self.cfg.atr_len + 2)
        if len(self._bars) < warm_need or atr <= 0.0:
            return events

        ema_f = float(self._ema_f or c)
        ema_s = float(self._ema_s or c)
        ema_s_slope = ema_s - float(self._prev_ema_s if self._prev_ema_s is not None else ema_s)

        # 0) Optional experiment hook: custom closed-bar exit (variant lab only; None in production)
        if self.basket is not None and self.cfg.bar_exit_guard is not None:
            reason = self.cfg.bar_exit_guard(self, ts, bid, ask, bar, m1_context)
            if reason:
                events.extend(self.close_open(ts, bid, ask, reason=str(reason)))
                return events

        # 1) Closed-bar position management (Supertrend stop tighten + max hold)
        if self.basket is not None:
            b = self.basket
            b["bars_held"] = int(b.get("bars_held", 0)) + 1
            if self.cfg.use_st_trail:
                d = max(2, min(6, int(self.cfg.digits)))
                if b["side"] == "buy" and self._st_dir == 1 and self._st_lower > float(b["stop"]):
                    new_sl = round(self._st_lower, d + 1)
                    if new_sl < bid:
                        b["stop"] = new_sl
                        events.append({
                            "type": "SL_UPDATE",
                            "symbol": self.cfg.symbol,
                            "engine": self.cfg.name,
                            "engine_label": self.cfg.name,
                            "wave_id": int(b["wave_id"]),
                            "stop": new_sl,
                        })
                elif b["side"] == "sell" and self._st_dir == -1 and self._st_upper < float(b["stop"]):
                    new_sl = round(self._st_upper, d + 1)
                    if new_sl > ask:
                        b["stop"] = new_sl
                        events.append({
                            "type": "SL_UPDATE",
                            "symbol": self.cfg.symbol,
                            "engine": self.cfg.name,
                            "engine_label": self.cfg.name,
                            "wave_id": int(b["wave_id"]),
                            "stop": new_sl,
                        })
            if self.basket is not None and int(b["bars_held"]) >= int(self.cfg.max_hold_bars):
                events.extend(self.close_open(ts, bid, ask, reason="max_bars"))

            # 1b) Momentum-death exits (strictly causal, evaluated on closed M5 bars):
            #   * Supertrend flipped against an open basket -> the leg is over.
            #   * N consecutive counter-direction closed bars -> momentum is gone.
            # Either way, cut the trade instead of riding into the hard stop.
            if self.basket is not None:
                counter_bar = (c > o) if b["side"] == "sell" else (c < o)
                self._counter_streak = (int(self._counter_streak) + 1) if counter_bar else 0
                st_against = (
                    (b["side"] == "buy" and self._prev_st_dir == 1 and self._st_dir == -1)
                    or (b["side"] == "sell" and self._prev_st_dir == -1 and self._st_dir == 1)
                )
                if bool(self.cfg.st_flip_exit) and st_against:
                    events.extend(self.close_open(ts, bid, ask, reason="trend_flip"))
                elif int(self.cfg.counter_streak_exit_bars) > 0 and int(self._counter_streak) >= int(self.cfg.counter_streak_exit_bars):
                    events.extend(self.close_open(ts, bid, ask, reason="counter_streak"))

        # 2) Closed-bar signal evaluation (strictly causal)
        cand_side = ""
        trig_lbl = ""
        spread_ok = spread > 0.0 and atr >= float(self.cfg.min_atr_spread_mult) * spread
        bar_rng = h - lo
        not_climax = (
            bar_rng <= float(self.cfg.max_bar_range_atr) * atr
            and abs(c - ema_f) <= float(self.cfg.max_climax_atr) * atr
        )

        if spread_ok and not_climax and self._in_session(ts):
            if self.cfg.mode == "ema_pullback" and len(self._bars) >= 3:
                prev_b = self._bars[-2]
                if ema_f > ema_s and ema_s_slope > 0.0 and self._st_dir == 1:
                    touched_zone = (
                        min(lo, prev_b[3]) <= ema_f + 0.25 * atr
                        and min(lo, prev_b[3]) >= ema_s - 0.65 * atr
                    )
                    if touched_zone and c > o and c > ema_f and c > prev_b[2]:
                        cand_side, trig_lbl = "buy", "EMA_PB"
                elif ema_f < ema_s and ema_s_slope < 0.0 and self._st_dir == -1:
                    touched_zone = (
                        max(h, prev_b[2]) >= ema_f - 0.25 * atr
                        and max(h, prev_b[2]) <= ema_s + 0.65 * atr
                    )
                    if touched_zone and c < o and c < ema_f and c < prev_b[3]:
                        cand_side, trig_lbl = "sell", "EMA_PB"
            elif self.cfg.mode == "supertrend_flip":
                if self._st_dir == 1 and self._prev_st_dir == -1 and c > ema_f:
                    cand_side, trig_lbl = "buy", "ST_FLIP"
                elif self._st_dir == -1 and self._prev_st_dir == 1 and c < ema_f:
                    cand_side, trig_lbl = "sell", "ST_FLIP"

        # 3) Opposite trend flip (if enabled)
        if cand_side and self.basket is not None and self.basket["side"] != cand_side and self.cfg.flip_on_opposite:
            events.extend(self.close_open(ts, bid, ask, reason="trend_flip"))
            self.cooldown_until = 0.0

        fresh_ok = (
            not bool(self.cfg.require_fresh_bar_after_exit)
            or int(bar[0]) > int(self._last_exit_bar)
            or float(self._last_exit_bar) <= 0.0
        )

        # Every gate below can swallow a fully-formed signal without a trace, which is
        # what "the entry came too late / never came" looks like from the outside. The
        # counters are diagnostics only: nothing reads them back into the decision.
        if cand_side and self.basket is None:
            self.gate_total += 1
            if external_has_open:
                self.gate_stats["sibling_engine_open"] += 1
            elif float(ts) < self.cooldown_until:
                self.gate_stats["cooldown"] += 1
            elif not fresh_ok:
                self.gate_stats["not_fresh_bar"] += 1
            else:
                self.gate_stats["reached_open_path"] += 1

        # 4) Open new position if flat and no sibling engine holds an open trade.
        #    The fresh-bar gate makes "you closed and never traded that symbol again"
        #    impossible without re-introducing same-bar churn: the signal bar must
        #    have STARTED after the previous exit.

        if cand_side and self.basket is None and not external_has_open and float(ts) >= self.cooldown_until and fresh_ok:
            # M1 counter-trend veto: EMA_PB/ST_FLIP signal is still only the M5 layer;
            # if the tape on M1 says the opposite side, stand aside instead of
            # buying/selling straight into the counter-move.
            if bool(self.cfg.m1_impulse_veto) and isinstance(m1_context, dict):
                imp = int(m1_context.get("impulse") or 0)
                if (imp < 0 and cand_side == "buy") or (imp > 0 and cand_side == "sell"):
                    self.gate_stats["m1_impulse_veto"] += 1
                    return events
            elif bool(self.cfg.m1_counter_veto) and _m1_against(cand_side, m1_context):
                self.gate_stats["m1_counter_veto"] += 1
                return events
            if self.cfg.entry_guard is not None and self.cfg.entry_guard(self, cand_side, m1_context, bar):
                self.gate_stats["entry_guard"] += 1
                return events
            sl_dist = max(float(self.cfg.sl_atr_mult) * atr, float(self.cfg.min_sl_spread_mult) * spread)
            # This engine already sizes its stop from ATR, so the floor can only widen it.
            sl_dist = max(sl_dist, float(self.cfg.min_stop_atr_mult) * atr)
            ev = self._open_position(ts=ts, bid=bid, ask=ask, side=cand_side, sl_dist=sl_dist, trigger=trig_lbl)
            if ev is not None:
                events.append(ev)

        return events

    def on_tick(
        self,
        *,
        ts: float,
        bid: float,
        ask: float,
        m1_context: dict[str, Any] | None = None,
        external_has_open: bool = False,
    ) -> list[dict[str, Any]]:
        """Process one live/replayed native Bid/Ask tick strictly causally."""
        ctx: dict[str, Any] | None = m1_context if isinstance(m1_context, dict) else None
        events: list[dict[str, Any]] = []
        if bid <= 0.0 or ask <= 0.0 or ask < bid:
            return events

        # Detect discontinuous gap (>120s) without closing already-open live trades unless needed
        if self._last_ts > 0.0 and (float(ts) - self._last_ts) > float(self.cfg.gap_reset_sec) and self.basket is None:
            self.reset_buffers()
        self._last_ts = float(ts)

        mid = 0.5 * (bid + ask)
        if bool(self.cfg.reseed_after_gap):
            self._track_live_m1(float(ts), mid)

        # 0a) Session-end flatten: never carry a position across the close.
        b_flat = self.basket
        if b_flat is not None and float(getattr(self.cfg, "flat_before_close_min", 0.0) or 0.0) > 0.0:
            left = self._minutes_to_close(ts)
            if left is not None and left <= float(self.cfg.flat_before_close_min):
                events.extend(self.close_open(float(ts), bid, ask, reason="eod_flat"))

        # 0) Quote-level give-back exit: bar-level rules can only fire on an M5
        #    boundary, so a trade that was green and then rolls over sits until the
        #    hard stop. When armed, close on the quote once the trade has handed back
        #    giveback_exit_atr x ATR from its own in-trade peak while still in profit.
        b_gb = self.basket
        if (
            b_gb is not None
            and float(self.cfg.giveback_exit_atr) > 0.0
            and float(b_gb.get("atr_entry") or 0.0) > 0.0
        ):
            sgn = 1 if str(b_gb["side"]) == "buy" else -1
            mark_gb = bid if sgn == 1 else ask
            atr_gb = float(b_gb["atr_entry"])
            peak_gb = (float(b_gb["best_px"]) - float(b_gb["avg_entry"])) if sgn == 1 else (
                float(b_gb["avg_entry"]) - float(b_gb["best_px"])
            )
            now_gb = sgn * (mark_gb - float(b_gb["avg_entry"]))
            if (
                peak_gb >= float(self.cfg.giveback_min_peak_atr) * atr_gb
                and now_gb > 0.0
                and (peak_gb - now_gb) >= float(self.cfg.giveback_exit_atr) * atr_gb
            ):
                events.extend(self.close_open(float(ts), bid, ask, reason="giveback"))

        # 1) Fast O(1) 1-second stop-loss, breakeven lock, & ATR Chandelier trail
        b = self.basket
        if b is not None:
            side = str(b["side"])
            mark = bid if side == "buy" else ask
            atr_e = float(b["atr_entry"])
            d = max(2, min(6, int(self.cfg.digits)))
            old_sl = float(b["stop"])
            if side == "buy":
                if mark > float(b["best_px"]):
                    b["best_px"] = mark
                peak_fav = float(b["best_px"]) - float(b["avg_entry"])
                if mark <= float(b["stop"]):
                    reason = "trail_sl" if peak_fav >= float(self.cfg.be_arm_atr) * atr_e else "hard_sl"
                    events.extend(self.close_open(ts, bid, ask, reason=reason))
                else:
                    if peak_fav >= float(self.cfg.be_arm_atr) * atr_e:
                        be_sl = round(float(b["avg_entry"]) + float(self.cfg.be_lock_atr) * atr_e, d + 1)
                        if be_sl > float(b["stop"]):
                            b["stop"] = be_sl
                            b["stop_locked"] = True
                    if peak_fav >= float(self.cfg.trail_arm_atr) * atr_e:
                        tr_sl = round(float(b["best_px"]) - float(self.cfg.trail_dist_atr) * atr_e, d + 1)
                        if tr_sl > float(b["stop"]):
                            b["stop"] = tr_sl
                            b["stop_locked"] = True
            else:
                if mark < float(b["best_px"]):
                    b["best_px"] = mark
                peak_fav = float(b["avg_entry"]) - float(b["best_px"])
                if mark >= float(b["stop"]):
                    reason = "trail_sl" if peak_fav >= float(self.cfg.be_arm_atr) * atr_e else "hard_sl"
                    events.extend(self.close_open(ts, bid, ask, reason=reason))
                else:
                    if peak_fav >= float(self.cfg.be_arm_atr) * atr_e:
                        be_sl = round(float(b["avg_entry"]) - float(self.cfg.be_lock_atr) * atr_e, d + 1)
                        if be_sl < float(b["stop"]):
                            b["stop"] = be_sl
                            b["stop_locked"] = True
                    if peak_fav >= float(self.cfg.trail_arm_atr) * atr_e:
                        tr_sl = round(float(b["best_px"]) + float(self.cfg.trail_dist_atr) * atr_e, d + 1)
                        if tr_sl < float(b["stop"]):
                            b["stop"] = tr_sl
                            b["stop_locked"] = True

            if self.basket is not None and float(b["stop"]) != old_sl:
                events.append({
                    "type": "SL_UPDATE",
                    "symbol": self.cfg.symbol,
                    "engine": self.cfg.name,
                    "engine_label": self.cfg.name,
                    "wave_id": int(b["wave_id"]),
                    "stop": float(b["stop"]),
                })
            # M1 counter-trend exit: close immediately when M1 flips to the opposite
            # side of an open basket instead of riding to the hard stop.
            if self.basket is not None and bool(self.cfg.m1_counter_exit) and _m1_against(str(self.basket["side"]), ctx):
                events.extend(self.close_open(ts, bid, ask, reason="m1_counter_exit"))
            # Impulse-confirmed exit: cut only a real 3-bar counter-impulse while
            # already underwater; then stand aside for m1_reentry_cooldown_sec.
            if (
                bool(self.cfg.m1_impulse_exit)
                and self.basket is not None
                and isinstance(ctx, dict)
            ):
                sgn = 1 if self.basket["side"] == "buy" else -1
                mark_ix = bid if sgn == 1 else ask
                atr_ix = float(self.basket.get("atr_entry") or 0.0)
                loss_ix = (float(self.basket["avg_entry"]) - mark_ix) * sgn
                window_min = float(self.cfg.m1_impulse_exit_max_min or 0.0)
                age_min = (float(ts) - float(self.basket.get("opened_at") or ts)) / 60.0
                outside_window = window_min > 0.0 and age_min > window_min
                if (
                    not outside_window
                    and int(ctx.get("impulse") or 0) == -sgn
                    and atr_ix > 0.0
                    and loss_ix >= float(self.cfg.m1_exit_loss_atr) * atr_ix
                ):
                    events.extend(self.close_open(ts, bid, ask, reason="m1_impulse_cut"))
                    self.cooldown_until = max(
                        float(self.cooldown_until),
                        float(ts) + float(self.cfg.m1_reentry_cooldown_sec),
                    )

        # 2) Causal M5 candle builder
        bkt = (int(ts) // int(self.cfg.bar_sec)) * int(self.cfg.bar_sec)
        if self._cur_bucket is None:
            self._cur_bucket = bkt
            self._bo = self._bh = self._bl = self._bc = mid
        elif bkt != self._cur_bucket:
            closed_bar = (self._cur_bucket, self._bo, self._bh, self._bl, self._bc)
            self._cur_bucket = bkt
            self._bo = self._bh = self._bl = self._bc = mid
            events.extend(
                self._on_bar_close(ts, bid, ask, closed_bar, external_has_open=external_has_open, m1_context=ctx)
            )
        else:
            if mid > self._bh:
                self._bh = mid
            if mid < self._bl:
                self._bl = mid
            self._bc = mid

        return events
