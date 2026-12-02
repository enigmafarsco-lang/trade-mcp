#!/usr/bin/env python3
"""Blazing-Fast Read-Only Institutional Candle-Trend Lab (M3 / M5 / M15, ORDERS=0).

Tests 6 true OHLC-candle structural trend-following engines (NO 60-second spike chasing,
NO selling climax bottoms, adaptive ATR risk-parity sizing = ~$5.60 SL per trade) on ALL
recorded real 1-second Bid/Ask ticks (`logs/s1_ticks_*.jsonl`) in ~10-20 seconds:

  1) M5_SUPERTREND_FLIP   : Closed M5 Supertrend(10, 2.2) + EMA(21) flip & ride (flips SHORT->LONG!)
  2) M5_SUPERTREND_FAST   : Faster M5 Supertrend(8, 1.8) + EMA(8)/EMA(21) pullback-reclaim + Anti-Climax
  3) M5_DONCHIAN_TURTLE   : Classic M5 10-bar Donchian Breakout / 5-bar Trail + EMA(20) + Anti-Climax
  4) M15_SUPERTREND_SWING : Cleaner M15 Supertrend(10, 2.0) + EMA(20) session swing rider
  5) M5_EMA_PULLBACK_PRO  : M5 EMA(8)/EMA(21) value-zone dip/rally entry (never chases extremes!)
  6) M3_TREND_RIDER       : Faster M3 Supertrend(10, 2.0) + EMA(9)/EMA(21) + Anti-Climax

Strictly read-only (`TRADE_MCP_ALLOW_TRADING=false`, `ORDERS=0`).
Executes strictly causally on real 1-second Bid/Ask ticks (buys at Ask, sells at Bid, SL/trail on 1s ticks).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import math
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ["TRADE_MCP_ALLOW_TRADING"] = "false"
os.environ["TRADE_MCP_PAPER_TRADING"] = "false"

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from audit_multi_symbol_waves import (  # noqa: E402
    discover_recorded_symbol_files,
    load_deduplicated_symbol_segments,
)

from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    GOLD_REF_SL_RISK_USD,
    AlpariSymbolSpec,
    is_crypto_symbol,
    load_alpari_specs,
)
from trade_mcp.studio_app import write_resilient_json  # noqa: E402


@dataclass
class CandleTrendConfig:
    name: str
    bar_sec: int = 300               # 180 (M3), 300 (M5), 900 (M15)
    mode: str = "supertrend_flip"    # supertrend_flip | supertrend_fast | donchian | ema_pullback
    ema_fast: int = 8
    ema_slow: int = 21
    atr_len: int = 10
    st_mult: float = 2.2
    donch_entry: int = 10
    donch_exit: int = 5
    min_atr_spread_mult: float = 2.2  # ATR must be >= 2.2x spread so trend pays broker spread easily
    max_climax_atr: float = 2.2       # Anti-Climax: NEVER chase bars stretched > 2.2x ATR from EMA_fast
    max_bar_range_atr: float = 2.6    # Anti-Climax: NEVER enter right after a vertical exhaustion bar
    sl_atr_mult: float = 2.0          # initial hard SL = sl_atr_mult * ATR
    be_arm_atr: float = 1.6           # move SL to BE+0.2*ATR once in profit >= be_arm_atr * ATR
    trail_arm_atr: float = 2.2        # start Chandelier trail once peak >= trail_arm_atr * ATR
    trail_dist_atr: float = 1.7       # Chandelier distance = trail_dist_atr * ATR
    use_st_trail: bool = True         # also tighten SL along Supertrend line
    flip_on_opposite: bool = True     # exit & flip immediately when trend reverses cleanly
    min_adx: float = 0.0              # optional Wilder ADX(10) minimum to skip sideways chop
    require_m15_align: bool = False   # optional M15 trend direction alignment filter
    cooldown_sec: float = 180.0
    max_hold_bars: int = 36


def build_candle_models() -> dict[str, CandleTrendConfig]:
    return {
        "1_M5_SUPERTREND_FLIP": CandleTrendConfig(
            name="1_M5_SUPERTREND_FLIP",
            bar_sec=300,
            mode="supertrend_flip",
            ema_fast=8,
            ema_slow=21,
            atr_len=10,
            st_mult=2.2,
            min_atr_spread_mult=1.35,
            max_climax_atr=2.6,
            max_bar_range_atr=3.0,
            sl_atr_mult=2.2,
            be_arm_atr=1.6,
            trail_arm_atr=2.2,
            trail_dist_atr=1.8,
            use_st_trail=True,
            flip_on_opposite=True,
        ),
        "2_M5_SUPERTREND_FAST": CandleTrendConfig(
            name="2_M5_SUPERTREND_FAST",
            bar_sec=300,
            mode="supertrend_fast",
            ema_fast=8,
            ema_slow=21,
            atr_len=8,
            st_mult=1.8,
            min_atr_spread_mult=1.35,
            max_climax_atr=2.4,
            max_bar_range_atr=2.8,
            sl_atr_mult=1.8,
            be_arm_atr=1.4,
            trail_arm_atr=2.0,
            trail_dist_atr=1.6,
            use_st_trail=True,
            flip_on_opposite=True,
        ),
        "3_M5_DONCHIAN_TURTLE": CandleTrendConfig(
            name="3_M5_DONCHIAN_TURTLE",
            bar_sec=300,
            mode="donchian",
            ema_fast=8,
            ema_slow=21,
            atr_len=10,
            donch_entry=8,
            donch_exit=4,
            min_atr_spread_mult=1.35,
            max_climax_atr=2.6,
            max_bar_range_atr=3.0,
            sl_atr_mult=2.0,
            be_arm_atr=1.6,
            trail_arm_atr=2.4,
            trail_dist_atr=1.8,
            use_st_trail=False,
            flip_on_opposite=True,
        ),
        "4_M15_SUPERTREND_SWING": CandleTrendConfig(
            name="4_M15_SUPERTREND_SWING",
            bar_sec=900,
            mode="supertrend_flip",
            ema_fast=8,
            ema_slow=21,
            atr_len=10,
            st_mult=2.0,
            min_atr_spread_mult=1.6,
            max_climax_atr=2.6,
            max_bar_range_atr=3.0,
            sl_atr_mult=2.0,
            be_arm_atr=1.5,
            trail_arm_atr=2.0,
            trail_dist_atr=1.6,
            use_st_trail=True,
            flip_on_opposite=True,
            max_hold_bars=24,
        ),
        "5_M5_EMA_PULLBACK_PRO": CandleTrendConfig(
            name="5_M5_EMA_PULLBACK_PRO",
            bar_sec=300,
            mode="ema_pullback",
            ema_fast=8,
            ema_slow=21,
            atr_len=10,
            st_mult=2.2,
            min_atr_spread_mult=1.35,
            max_climax_atr=2.0,
            max_bar_range_atr=2.6,
            sl_atr_mult=1.6,
            be_arm_atr=1.5,
            trail_arm_atr=2.2,
            trail_dist_atr=1.6,
            use_st_trail=True,
            flip_on_opposite=False,
        ),
        "6_M3_TREND_RIDER": CandleTrendConfig(
            name="6_M3_TREND_RIDER",
            bar_sec=180,
            mode="supertrend_fast",
            ema_fast=9,
            ema_slow=21,
            atr_len=10,
            st_mult=2.0,
            min_atr_spread_mult=1.35,
            max_climax_atr=2.4,
            max_bar_range_atr=2.8,
            sl_atr_mult=2.0,
            be_arm_atr=1.5,
            trail_arm_atr=2.2,
            trail_dist_atr=1.7,
            use_st_trail=True,
            flip_on_opposite=True,
            max_hold_bars=48,
        ),
        "7_M5_EMA_CROSS_RIDE": CandleTrendConfig(
            name="7_M5_EMA_CROSS_RIDE",
            bar_sec=300,
            mode="ema_cross",
            ema_fast=8,
            ema_slow=21,
            atr_len=10,
            st_mult=2.2,
            min_atr_spread_mult=1.35,
            max_climax_atr=2.6,
            max_bar_range_atr=3.0,
            sl_atr_mult=2.2,
            be_arm_atr=1.6,
            trail_arm_atr=2.4,
            trail_dist_atr=1.8,
            use_st_trail=True,
            flip_on_opposite=True,
        ),
        "8_M5_SUPERTREND_PURE": CandleTrendConfig(
            name="8_M5_SUPERTREND_PURE",
            bar_sec=300,
            mode="supertrend_pure",
            ema_fast=8,
            ema_slow=21,
            atr_len=10,
            st_mult=2.5,
            min_atr_spread_mult=1.35,
            max_climax_atr=3.0,
            max_bar_range_atr=3.2,
            sl_atr_mult=2.5,
            be_arm_atr=2.0,
            trail_arm_atr=3.0,
            trail_dist_atr=2.2,
            use_st_trail=True,
            flip_on_opposite=True,
            max_hold_bars=60,
        ),
        "9_M5_ADX_TREND_RIDER": CandleTrendConfig(
            name="9_M5_ADX_TREND_RIDER",
            bar_sec=300,
            mode="supertrend_fast",
            ema_fast=8,
            ema_slow=21,
            atr_len=10,
            st_mult=2.0,
            min_atr_spread_mult=1.35,
            max_climax_atr=2.4,
            max_bar_range_atr=2.8,
            sl_atr_mult=2.0,
            be_arm_atr=1.5,
            trail_arm_atr=2.2,
            trail_dist_atr=1.7,
            use_st_trail=True,
            flip_on_opposite=True,
            min_adx=20.0,
        ),
        "10_M15_M5_MTF_ALIGN": CandleTrendConfig(
            name="10_M15_M5_MTF_ALIGN",
            bar_sec=300,
            mode="supertrend_fast",
            ema_fast=8,
            ema_slow=21,
            atr_len=10,
            st_mult=2.0,
            min_atr_spread_mult=1.35,
            max_climax_atr=2.4,
            max_bar_range_atr=2.8,
            sl_atr_mult=2.0,
            be_arm_atr=1.5,
            trail_arm_atr=2.2,
            trail_dist_atr=1.7,
            use_st_trail=True,
            flip_on_opposite=True,
            require_m15_align=True,
        ),
    }


def _quantize_lot(raw_lot: float, vol_min: float, vol_step: float) -> float:
    if raw_lot <= vol_min:
        return round(vol_min, 4)
    steps = max(1, round(raw_lot / max(vol_step, 1e-6)))
    return round(max(vol_min, steps * vol_step), 4)


class CandleTrendBacktester:
    """Strictly causal 1-second tick simulator for OHLC candle-structural trend models."""

    def __init__(
        self,
        *,
        symbol: str,
        cfg: CandleTrendConfig,
        spec: AlpariSymbolSpec,
        target_sl_usd: float = GOLD_REF_SL_RISK_USD,
    ) -> None:
        self.symbol = symbol
        self.cfg = cfg
        self.spec = spec
        self.target_sl_usd = float(target_sl_usd)
        self.trades: list[dict[str, Any]] = []
        self.reset_segment()

    def reset_segment(self) -> None:
        # OHLC state
        self._cur_bucket: int | None = None
        self._bo = self._bh = self._bl = self._bc = 0.0
        self._bars: list[tuple[int, float, float, float, float]] = []
        # Indicators (causal)
        self._ema_f: float | None = None
        self._prev_ema_f: float | None = None
        self._ema_s: float | None = None
        self._prev_ema_s: float | None = None
        self._atr: float | None = None
        self._prev_close: float | None = None
        self._prev_high: float | None = None
        self._prev_low: float | None = None
        self._dm_plus: float = 0.0
        self._dm_minus: float = 0.0
        self._tr_smooth: float = 0.0
        self._adx: float = 0.0
        self._st_dir: int = 0            # +1 UP, -1 DOWN
        self._prev_st_dir: int = 0
        self._st_upper: float = 0.0
        self._st_lower: float = 0.0
        # Optional causal M15 Supertrend direction (for MTF alignment)
        self._m15_bucket: int | None = None
        self._m15_h = self._m15_l = self._m15_c = 0.0
        self._m15_prev_c: float | None = None
        self._m15_atr: float | None = None
        self._m15_st_dir: int = 0
        self._m15_st_up: float = 0.0
        self._m15_st_lo: float = 0.0
        # Open position state
        self._pos: dict[str, Any] | None = None
        self._cooldown_until: float = 0.0

    def _close_pos(self, ts: float, bid: float, ask: float, reason: str) -> None:
        p = self._pos
        if p is None:
            return
        exit_px = bid if p["side"] == "BUY" else ask
        diff = (exit_px - p["entry"]) if p["side"] == "BUY" else (p["entry"] - exit_px)
        pnl = round(diff * p["lot"] * p["usd_per_unit"], 2)
        self.trades.append({
            "symbol": self.symbol,
            "model": self.cfg.name,
            "side": p["side"],
            "opened_at": p["opened_at"],
            "closed_at": float(ts),
            "entry": round(p["entry"], self.spec.digits + 1),
            "exit": round(exit_px, self.spec.digits + 1),
            "lot": p["lot"],
            "net_pnl_usd": pnl,
            "reason": reason,
            "trigger": p["trigger"],
        })
        self._pos = None
        self._cooldown_until = max(self._cooldown_until, float(ts) + self.cfg.cooldown_sec)

    def _open_pos(self, ts: float, bid: float, ask: float, side: str, sl_dist: float, trigger: str) -> None:
        entry = ask if side == "BUY" else bid
        mid = 0.5 * (bid + ask)
        usd_unit = self.spec.usd_per_price_unit(mid)
        if usd_unit <= 0.0 or sl_dist <= 0.0:
            return
        raw_lot = self.target_sl_usd / (sl_dist * usd_unit)
        lot = _quantize_lot(raw_lot, self.spec.volume_min, self.spec.volume_step)
        # Skip if minimum broker lot makes risk > 2.8x target SL
        actual_risk = sl_dist * lot * usd_unit
        if actual_risk > self.target_sl_usd * 2.8:
            return
        stop = (entry - sl_dist) if side == "BUY" else (entry + sl_dist)
        self._pos = {
            "side": side,
            "opened_at": float(ts),
            "entry": entry,
            "lot": lot,
            "usd_per_unit": usd_unit,
            "stop": stop,
            "peak": bid if side == "BUY" else ask,
            "atr_entry": self._atr or sl_dist,
            "bars_held": 0,
            "trigger": trigger,
        }

    def _on_bar_close(
        self,
        ts: float,
        bid: float,
        ask: float,
        bar: tuple[int, float, float, float, float],
    ) -> None:
        _, o, h, lo, c = bar
        spread = max(0.0, ask - bid)
        self._bars.append(bar)
        if len(self._bars) > 120:
            self._bars = self._bars[-120:]

        # 1) Update EMA fast/slow and Wilder ATR
        kf = 2.0 / (self.cfg.ema_fast + 1.0)
        ks = 2.0 / (self.cfg.ema_slow + 1.0)
        self._prev_ema_f = self._ema_f
        self._prev_ema_s = self._ema_s
        self._ema_f = c if self._ema_f is None else (kf * c + (1.0 - kf) * self._ema_f)
        self._ema_s = c if self._ema_s is None else (ks * c + (1.0 - ks) * self._ema_s)

        tr = (h - lo) if self._prev_close is None else max(h - lo, abs(h - self._prev_close), abs(lo - self._prev_close))
        if self._prev_high is not None and self._prev_low is not None:
            up_m = h - self._prev_high
            dn_m = self._prev_low - lo
            dmp = up_m if (up_m > dn_m and up_m > 0.0) else 0.0
            dmm = dn_m if (dn_m > up_m and dn_m > 0.0) else 0.0
            n_adx = 10.0
            self._tr_smooth = tr if self._tr_smooth <= 0.0 else (((n_adx - 1.0) * self._tr_smooth + tr) / n_adx)
            self._dm_plus = dmp if self._dm_plus <= 0.0 else (((n_adx - 1.0) * self._dm_plus + dmp) / n_adx)
            self._dm_minus = dmm if self._dm_minus <= 0.0 else (((n_adx - 1.0) * self._dm_minus + dmm) / n_adx)
            if self._tr_smooth > 1e-12:
                dip = 100.0 * self._dm_plus / self._tr_smooth
                dim = 100.0 * self._dm_minus / self._tr_smooth
                dx = (100.0 * abs(dip - dim) / (dip + dim)) if (dip + dim) > 1e-9 else 0.0
                self._adx = dx if self._adx <= 0.0 else (((n_adx - 1.0) * self._adx + dx) / n_adx)
        self._prev_close = c
        self._prev_high = h
        self._prev_low = lo

        # Causal M15 Supertrend aggregation from closed bar (zero future leak)
        if self.cfg.require_m15_align:
            mbkt = (bar[0] // 900) * 900
            if self._m15_bucket is None:
                self._m15_bucket = mbkt
                self._m15_h, self._m15_l, self._m15_c = h, lo, c
            elif mbkt != self._m15_bucket:
                mh, ml, mc = self._m15_h, self._m15_l, self._m15_c
                mtr = (mh - ml) if self._m15_prev_c is None else max(mh - ml, abs(mh - self._m15_prev_c), abs(ml - self._m15_prev_c))
                self._m15_atr = mtr if self._m15_atr is None else ((9.0 * self._m15_atr + mtr) / 10.0)
                mhl2 = 0.5 * (mh + ml)
                mbu = mhl2 + 2.0 * self._m15_atr
                mbl = mhl2 - 2.0 * self._m15_atr
                if self._m15_st_dir == 0:
                    self._m15_st_up, self._m15_st_lo = mbu, mbl
                    self._m15_st_dir = 1 if mc >= mhl2 else -1
                else:
                    mpc = self._m15_prev_c if self._m15_prev_c is not None else mc
                    self._m15_st_up = mbu if (mbu < self._m15_st_up or mpc > self._m15_st_up) else self._m15_st_up
                    self._m15_st_lo = mbl if (mbl > self._m15_st_lo or mpc < self._m15_st_lo) else self._m15_st_lo
                    if self._m15_st_dir == 1 and mc < self._m15_st_lo:
                        self._m15_st_dir = -1
                    elif self._m15_st_dir == -1 and mc > self._m15_st_up:
                        self._m15_st_dir = 1
                self._m15_prev_c = mc
                self._m15_bucket = mbkt
                self._m15_h, self._m15_l, self._m15_c = h, lo, c
            else:
                if h > self._m15_h:
                    self._m15_h = h
                if lo < self._m15_l:
                    self._m15_l = lo
                self._m15_c = c
        if self._atr is None:
            self._atr = tr
        else:
            n = float(self.cfg.atr_len)
            self._atr = ((n - 1.0) * self._atr + tr) / n

        atr = float(self._atr or 0.0)
        hl2 = 0.5 * (h + lo)

        # 2) Update causal Supertrend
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

        # Wait for indicator warmup (at least max(ema_slow, atr_len + 2) bars)
        if len(self._bars) < max(self.cfg.ema_slow, self.cfg.atr_len + 2) or atr <= 0.0:
            return

        ema_f = float(self._ema_f)
        ema_s = float(self._ema_s)
        ema_s_slope = ema_s - float(self._prev_ema_s if self._prev_ema_s is not None else ema_s)

        # 3) Bar-close position management (Supertrend trail / Donchian exit / Max bars)
        if self._pos is not None:
            p = self._pos
            p["bars_held"] += 1
            if self.cfg.use_st_trail:
                if p["side"] == "BUY" and self._st_dir == 1 and self._st_lower > p["stop"]:
                    p["stop"] = self._st_lower
                elif p["side"] == "SELL" and self._st_dir == -1 and self._st_upper < p["stop"]:
                    p["stop"] = self._st_upper
            if self.cfg.mode == "donchian" and len(self._bars) > self.cfg.donch_exit:
                recent = self._bars[-(self.cfg.donch_exit + 1) : -1]
                if (p["side"] == "BUY" and c < min(b[3] for b in recent)) or (
                    p["side"] == "SELL" and c > max(b[2] for b in recent)
                ):
                    self._close_pos(ts, bid, ask, "donch_exit")
            if self._pos is not None and p["bars_held"] >= self.cfg.max_hold_bars:
                self._close_pos(ts, bid, ask, "max_bars")

        # 4) Signal detection on closed bar
        cand_side = ""
        trig_lbl = ""
        # Spread-to-ATR quality gate + Anti-Climax gate (NEVER sell bottoms or buy blow-off tops!)
        spread_ok = spread > 0.0 and atr >= self.cfg.min_atr_spread_mult * spread
        bar_rng = h - lo
        not_climax = (bar_rng <= self.cfg.max_bar_range_atr * atr) and (abs(c - ema_f) <= self.cfg.max_climax_atr * atr)

        if spread_ok and not_climax:
            if self.cfg.mode == "supertrend_flip":
                # Catch V-reversals immediately on ST flip without waiting for 105-min lagging EMA21!
                if self._st_dir == 1 and self._prev_st_dir == -1 and c > ema_f:
                    cand_side, trig_lbl = "BUY", "ST_FLIP"
                elif self._st_dir == -1 and self._prev_st_dir == 1 and c < ema_f:
                    cand_side, trig_lbl = "SELL", "ST_FLIP"
            elif self.cfg.mode == "supertrend_pure":
                if self._st_dir == 1 and self._prev_st_dir == -1:
                    cand_side, trig_lbl = "BUY", "ST_PURE"
                elif self._st_dir == -1 and self._prev_st_dir == 1:
                    cand_side, trig_lbl = "SELL", "ST_PURE"
            elif self.cfg.mode == "supertrend_fast":
                prev_b = self._bars[-2]
                if self._st_dir == 1:
                    if self._prev_st_dir == -1 and c > ema_f:
                        cand_side, trig_lbl = "BUY", "ST_FLIP"
                    elif c > ema_s and c > o and prev_b[3] <= ema_f + 0.35 * atr and c > prev_b[2] and ema_f > ema_s:
                        cand_side, trig_lbl = "BUY", "ST_PB_RESUME"
                elif self._st_dir == -1:
                    if self._prev_st_dir == 1 and c < ema_f:
                        cand_side, trig_lbl = "SELL", "ST_FLIP"
                    elif c < ema_s and c < o and prev_b[2] >= ema_f - 0.35 * atr and c < prev_b[3] and ema_f < ema_s:
                        cand_side, trig_lbl = "SELL", "ST_PB_RESUME"
            elif self.cfg.mode == "ema_cross":
                if self._prev_ema_f is not None and self._prev_ema_s is not None:
                    if self._prev_ema_f <= self._prev_ema_s and ema_f > ema_s and c > ema_f:
                        cand_side, trig_lbl = "BUY", "EMA_CROSS"
                    elif self._prev_ema_f >= self._prev_ema_s and ema_f < ema_s and c < ema_f:
                        cand_side, trig_lbl = "SELL", "EMA_CROSS"
            elif self.cfg.mode == "donchian" and len(self._bars) > self.cfg.donch_entry:
                win = self._bars[-(self.cfg.donch_entry + 1) : -1]
                hi_n = max(b[2] for b in win)
                lo_n = min(b[3] for b in win)
                if c > hi_n and c > ema_f and ema_s_slope >= -0.05 * atr:
                    cand_side, trig_lbl = "BUY", "DONCH_BREAK"
                elif c < lo_n and c < ema_f and ema_s_slope <= 0.05 * atr:
                    cand_side, trig_lbl = "SELL", "DONCH_BREAK"
            elif self.cfg.mode == "ema_pullback" and len(self._bars) >= 3:
                prev_b = self._bars[-2]
                # Uptrend: EMA_f > EMA_s & rising; prior or current bar pulled back into EMA_f..EMA_s zone & closed strong UP
                if ema_f > ema_s and ema_s_slope > 0.0 and self._st_dir == 1:
                    touched_zone = min(lo, prev_b[3]) <= ema_f + 0.25 * atr and min(lo, prev_b[3]) >= ema_s - 0.65 * atr
                    if touched_zone and c > o and c > ema_f and c > prev_b[2]:
                        cand_side, trig_lbl = "BUY", "EMA_PB"
                elif ema_f < ema_s and ema_s_slope < 0.0 and self._st_dir == -1:
                    touched_zone = max(h, prev_b[2]) >= ema_f - 0.25 * atr and max(h, prev_b[2]) <= ema_s + 0.65 * atr
                    if touched_zone and c < o and c < ema_f and c < prev_b[3]:
                        cand_side, trig_lbl = "SELL", "EMA_PB"

        # Optional chop / MTF quality gates
        if cand_side and self.cfg.min_adx > 0.0 and self._adx < self.cfg.min_adx:
            cand_side = ""
        if cand_side and self.cfg.require_m15_align:
            want_dir = 1 if cand_side == "BUY" else -1
            if self._m15_st_dir != want_dir:
                cand_side = ""

        # Flip existing position if opposite trend signal fired
        if cand_side and self._pos is not None and self._pos["side"] != cand_side and self.cfg.flip_on_opposite:
            self._close_pos(ts, bid, ask, "trend_flip")
            self._cooldown_until = 0.0  # allow immediate clean trend reversal

        if cand_side and self._pos is None and ts >= self._cooldown_until:
            sl_dist = max(self.cfg.sl_atr_mult * atr, 3.0 * spread)
            self._open_pos(ts, bid, ask, cand_side, sl_dist, trig_lbl)

    def on_tick(self, ts: float, bid: float, ask: float) -> None:
        if bid <= 0.0 or ask < bid:
            return
        mid = 0.5 * (bid + ask)

        # 1) Fast 1-second stop-loss & ATR Chandelier trailing check
        p = self._pos
        if p is not None:
            mark = bid if p["side"] == "BUY" else ask
            atr_e = p["atr_entry"]
            if p["side"] == "BUY":
                if mark > p["peak"]:
                    p["peak"] = mark
                peak_fav = p["peak"] - p["entry"]
                if mark <= p["stop"]:
                    self._close_pos(ts, bid, ask, "trail_sl" if peak_fav >= self.cfg.be_arm_atr * atr_e else "hard_sl")
                else:
                    if peak_fav >= self.cfg.be_arm_atr * atr_e:
                        be_sl = p["entry"] + 0.20 * atr_e
                        if be_sl > p["stop"]:
                            p["stop"] = be_sl
                    if peak_fav >= self.cfg.trail_arm_atr * atr_e:
                        tr_sl = p["peak"] - self.cfg.trail_dist_atr * atr_e
                        if tr_sl > p["stop"]:
                            p["stop"] = tr_sl
            else:
                if mark < p["peak"]:
                    p["peak"] = mark
                peak_fav = p["entry"] - p["peak"]
                if mark >= p["stop"]:
                    self._close_pos(ts, bid, ask, "trail_sl" if peak_fav >= self.cfg.be_arm_atr * atr_e else "hard_sl")
                else:
                    if peak_fav >= self.cfg.be_arm_atr * atr_e:
                        be_sl = p["entry"] - 0.20 * atr_e
                        if be_sl < p["stop"]:
                            p["stop"] = be_sl
                    if peak_fav >= self.cfg.trail_arm_atr * atr_e:
                        tr_sl = p["peak"] + self.cfg.trail_dist_atr * atr_e
                        if tr_sl < p["stop"]:
                            p["stop"] = tr_sl

        # 2) Causal candle aggregation
        bkt = (int(ts) // self.cfg.bar_sec) * self.cfg.bar_sec
        if self._cur_bucket is None:
            self._cur_bucket = bkt
            self._bo = self._bh = self._bl = self._bc = mid
        elif bkt != self._cur_bucket:
            closed_bar = (self._cur_bucket, self._bo, self._bh, self._bl, self._bc)
            self._cur_bucket = bkt
            self._bo = self._bh = self._bl = self._bc = mid
            self._on_bar_close(ts, bid, ask, closed_bar)
        else:
            if mid > self._bh:
                self._bh = mid
            if mid < self._bl:
                self._bl = mid
            self._bc = mid

    def finish_segment(self, ts: float, bid: float, ask: float) -> None:
        self._close_pos(ts, bid, ask, "eof_seg")


def _fmt_usd(val: float) -> str:
    return f"+${val:.2f}" if val >= 0.0 else f"-${abs(val):.2f}"


def _day_str(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def _hms(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%H:%M")


def summarize(trades: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(trades, key=lambda t: float(t.get("closed_at") or 0.0))
    eq = peak = max_dd = gw = gl = 0.0
    wins = losses = 0
    for t in ordered:
        p = float(t.get("net_pnl_usd", 0.0) or 0.0)
        eq += p
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_dd:
            max_dd = dd
        if p > 0.0:
            wins += 1
            gw += p
        else:
            losses += 1
            gl += abs(p)
    n = wins + losses
    avg_w = (gw / wins) if wins else 0.0
    avg_l = (gl / losses) if losses else 0.0
    rr = (avg_w / avg_l) if avg_l > 1e-9 else (9.99 if avg_w > 0.0 else 0.0)
    pf = (gw / gl) if gl > 1e-9 else (99.0 if gw > 0.0 else 0.0)
    r_dd = (eq / max_dd) if max_dd > 1e-9 else (eq if eq > 0.0 else 0.0)
    return {
        "trades": n,
        "wins": wins,
        "losses": losses,
        "win_rate": round(100.0 * wins / n, 1) if n else 0.0,
        "avg_win": round(avg_w, 2),
        "avg_loss": round(avg_l, 2),
        "rr": round(min(rr, 9.99), 2),
        "pf": round(min(pf, 99.0), 2),
        "net_usd": round(eq, 2),
        "max_dd": round(max_dd, 2),
        "r_dd": round(r_dd, 2),
    }


def _run_symbol_worker(args_tuple: tuple[Any, ...]) -> dict[str, Any]:
    sym, segs, spec, risk_mult = args_tuple
    models = build_candle_models()
    target_sl = GOLD_REF_SL_RISK_USD * float(risk_mult)
    runners = {
        mname: CandleTrendBacktester(symbol=sym, cfg=cfg, spec=spec, target_sl_usd=target_sl)
        for mname, cfg in models.items()
    }
    for seg in segs:
        if len(seg) < 60:
            continue
        for r in runners.values():
            r.reset_segment()
        for ts, bid, ask in seg:
            for r in runners.values():
                r.on_tick(ts, bid, ask)
        lt, lb, la = seg[-1]
        for r in runners.values():
            r.finish_segment(lt, lb, la)
    return {
        "symbol": sym,
        "ticks": sum(len(s) for s in segs),
        "trades_by_model": {m: r.trades for m, r in runners.items()},
    }


def _make_mock_segments() -> tuple[dict[str, list[list[tuple[float, float, float]]]], str]:
    """Synthetic Gold drop + reversal rally (like 2026-11-30 11:00-14:30) + NASDAQ rally for offline pytest."""
    t0 = 1796022000.0  # 2026-11-30 07:00 UTC
    day = _day_str(t0)

    def _build(sp: float, pts: list[tuple[int, float]]) -> list[tuple[float, float, float]]:
        out: list[tuple[float, float, float]] = []
        for i in range(len(pts) - 1):
            ta, pa = pts[i]
            tb, pb = pts[i + 1]
            steps = max(1, tb - ta)
            for s in range(steps):
                t = ta + s
                mid = pa + (pb - pa) * (s / steps) + (sp * 1.6) * math.sin(t * 0.021)
                out.append((t0 + t, round(mid - sp / 2.0, 4), round(mid + sp / 2.0, 4)))
        return out

    # 3h warmup + clean drop 3662->3642 + clean rally 3642->3664
    xau = _build(
        0.40,
        [
            (0, 3658.0), (1800, 3661.0), (3600, 3659.0), (5400, 3662.0), (7200, 3660.0),
            (8400, 3655.0), (9600, 3649.0), (10800, 3642.5),
            (11400, 3647.0), (12600, 3654.0), (13800, 3662.0), (14400, 3660.0),
        ],
    )
    nas = _build(
        3.90,
        [
            (0, 26940.0), (3600, 26955.0), (7200, 26945.0),
            (9000, 26980.0), (10800, 27025.0), (12600, 27075.0), (14400, 27060.0),
        ],
    )
    return {"XAUUSD_i": [xau], "NAS100_i": [nas]}, day


def run_candle_lab(
    *,
    logs_dir: Path,
    target_day: str = "",
    risk_mult: float = 1.0,
    workers: int = 0,
    mock: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    t_start = time.perf_counter()
    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")

    if mock:
        segs_by_sym, target_day = _make_mock_segments()
    else:
        canon_by_safe = {re.sub(r"[^A-Za-z0-9_.-]+", "_", k): k for k in specs}
        discovered = discover_recorded_symbol_files(logs_dir)
        segs_by_sym = {}
        latest_ts = 0.0
        for raw_sym, files in sorted(discovered.items()):
            sym = canon_by_safe.get(raw_sym, raw_sym)
            segs, _stats = load_deduplicated_symbol_segments(files, gap_split_sec=120.0, dedupe_sec=0.22)
            valid = [
                [(float(row[0]), float(row[1]), float(row[2])) for row in s]
                for s in segs
                if len(s) >= 60
            ]
            if valid:
                segs_by_sym[sym] = valid
                for s in valid:
                    latest_ts = max(latest_ts, s[-1][0])
        if not target_day and latest_ts > 0.0:
            target_day = _day_str(latest_ts)

    tasks = [
        (sym, segs, specs.get(sym, AlpariSymbolSpec(sym, "OTHER", 1.0, "USD", 2)), risk_mult)
        for sym, segs in sorted(segs_by_sym.items())
    ]
    n_workers = workers if workers > 0 else min(len(tasks) or 1, max(1, min(8, os.cpu_count() or 2)))
    results: list[dict[str, Any]] = []
    if mock or n_workers <= 1 or len(tasks) <= 1:
        for idx, t in enumerate(tasks, 1):
            r = _run_symbol_worker(t)
            results.append(r)
            if verbose:
                print(f"  [{idx:2d}/{len(tasks)}] {r['symbol']:18s} ({r['ticks']:,} ticks)", flush=True)
    else:
        with concurrent.futures.ProcessPoolExecutor(max_workers=n_workers) as pool:
            futs = [pool.submit(_run_symbol_worker, t) for t in tasks]
            for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                r = fut.result()
                results.append(r)
                if verbose:
                    print(f"  [{idx:2d}/{len(tasks)}] {r['symbol']:18s} ({r['ticks']:,} ticks)", flush=True)

    mnames = list(build_candle_models().keys())
    by_model: dict[str, dict[str, Any]] = {}
    for m in mnames:
        gold_all: list[dict[str, Any]] = []
        gold_today: list[dict[str, Any]] = []
        ng_all: list[dict[str, Any]] = []
        ng_today: list[dict[str, Any]] = []
        ng_nocryp_all: list[dict[str, Any]] = []
        per_sym: dict[str, dict[str, Any]] = {}
        today_by_sym: dict[str, list[dict[str, Any]]] = {}

        for r in sorted(results, key=lambda x: x["symbol"]):
            sym = r["symbol"]
            trs = r["trades_by_model"][m]
            trs_td = [t for t in trs if _day_str(t["closed_at"]) == target_day]
            per_sym[sym] = {"all_days": summarize(trs), "today": summarize(trs_td)}
            today_by_sym[sym] = trs_td
            if sym.upper().startswith("XAUUSD"):
                gold_all.extend(trs)
                gold_today.extend(trs_td)
            else:
                ng_all.extend(trs)
                ng_today.extend(trs_td)
                if not is_crypto_symbol(sym):
                    ng_nocryp_all.extend(trs)

        by_model[m] = {
            "all_combined": summarize(gold_all + ng_all),
            "gold_all": summarize(gold_all),
            "gold_today": summarize(gold_today),
            "non_gold_all": summarize(ng_all),
            "non_gold_nocryp_all": summarize(ng_nocryp_all),
            "non_gold_today": summarize(ng_today),
            "per_symbol": per_sym,
            "today_trades_by_sym": today_by_sym,
        }

    return {
        "schema": "audit_candle_trend_models_v1",
        "orders_submitted": 0,
        "elapsed_sec": round(time.perf_counter() - t_start, 2),
        "target_day": target_day,
        "risk_multiplier": risk_mult,
        "symbols_count": len(results),
        "total_ticks": sum(r["ticks"] for r in results),
        "models": by_model,
    }


def print_candle_report(rep: dict[str, Any]) -> None:
    print()
    print("=" * 124)
    print(
        f" INSTITUTIONAL CANDLE-TREND LAB (M3 / M5 / M15 · ATR RISK-PARITY · ORDERS=0) | "
        f"Day={rep['target_day']} | Symbols={rep['symbols_count']} | Ticks={rep['total_ticks']:,} | {rep['elapsed_sec']}s"
    )
    print("=" * 124)

    def _tbl(title: str, key: str) -> None:
        print(f"\n{title}")
        print(
            f"{'MODEL':24s} | {'TR':>4s} {'W/L':>8s} {'WR%':>5s} | "
            f"{'AVG W':>6s} {'AVG L':>6s} {'R:R':>5s} | {'PF':>5s} {'NET USD':>9s} {'MAXDD':>7s} {'R/DD':>6s}"
        )
        print("-" * 124)
        for m, md in rep["models"].items():
            s = md[key]
            print(
                f"{m:24s} | {s['trades']:4d} {s['wins']:3d}/{s['losses']:<4d} {s['win_rate']:5.1f} | "
                f"${s['avg_win']:5.2f} ${s['avg_loss']:5.2f} {s['rr']:5.2f} | "
                f"{s['pf']:5.2f} {_fmt_usd(s['net_usd']):>9s} ${s['max_dd']:6.2f} {s['r_dd']:6.2f}"
            )

    _tbl("[1] ALL SYMBOLS COMBINED — ALL RECORDED DAYS", "all_combined")
    _tbl("[2] GOLD (XAUUSD_i) ONLY — ALL RECORDED DAYS", "gold_all")
    _tbl(f"[3] GOLD (XAUUSD_i) ONLY — TODAY ({rep['target_day']})", "gold_today")
    _tbl("[4] ALL 21 NON-GOLD SYMBOLS — ALL RECORDED DAYS", "non_gold_all")
    _tbl(f"[5] ALL 21 NON-GOLD SYMBOLS — TODAY ({rep['target_day']})", "non_gold_today")

    best_m = max(
        rep["models"].keys(),
        key=lambda m: (rep["models"][m]["all_combined"]["net_usd"], rep["models"][m]["all_combined"]["pf"]),
    )
    print(f"\n[6] PER-SYMBOL LEADERBOARD UNDER BEST CANDLE MODEL: {best_m} (ALL RECORDED DAYS)")
    print(
        f"{'SYMBOL':18s} | {'TR':>4s} {'W/L':>8s} {'WR%':>5s} {'R:R':>5s} {'PF':>5s} "
        f"{'ALL NET':>9s} {'MAXDD':>7s} | {'TODAY TR':>8s} {'TODAY NET':>9s}"
    )
    print("-" * 124)
    ps = rep["models"][best_m]["per_symbol"]
    rows: list[tuple[float, str]] = []
    for sym, d in ps.items():
        a = d["all_days"]
        t = d["today"]
        if a["trades"] == 0:
            continue
        rows.append((
            a["net_usd"],
            f"{sym:18s} | {a['trades']:4d} {a['wins']:3d}/{a['losses']:<4d} {a['win_rate']:5.1f} "
            f"{a['rr']:5.2f} {a['pf']:5.2f} {_fmt_usd(a['net_usd']):>9s} ${a['max_dd']:6.2f} | "
            f"{t['trades']:8d} {_fmt_usd(t['net_usd']):>9s}",
        ))
    for _, line in sorted(rows, key=lambda x: x[0], reverse=True):
        print(line)

    # Print TODAY'S trade-by-trade on Gold & key active indices/metals under best_m
    print(f"\n[7] TODAY'S TRADES ({rep['target_day']}) ON GOLD / NAS100 / GER40 / US30 / XAGUSD UNDER {best_m}")
    for sym in ("XAUUSD_i", "NAS100_i", "GER40_i", "US30_i", "XAGUSD_i"):
        trs = rep["models"][best_m]["today_trades_by_sym"].get(sym, [])
        if not trs and sym not in ("XAUUSD_i", "NAS100_i"):
            continue
        print(f"  -- {sym} ({len(trs)} trades) --")
        for tr in trs[-15:]:
            print(
                f"     {_hms(tr['opened_at'])}-{_hms(tr['closed_at'])} UTC | {tr['side']:4s} {tr['lot']:.2f} | "
                f"{tr['entry']} -> {tr['exit']} | {_fmt_usd(tr['net_pnl_usd']):>8s} | {tr['trigger']} ({tr['reason']})"
            )
    print("=" * 124)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fast Institutional Candle-Trend Lab (M3/M5/M15, ORDERS=0).")
    parser.add_argument("--day", default="", help="Target UTC day YYYY-MM-DD (default: latest).")
    parser.add_argument("--risk-mult", type=float, default=1.0)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--out", default="reports/paper_live/candle_trend_lab.json")
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args(argv)

    rep = run_candle_lab(
        logs_dir=ROOT / "logs",
        target_day=args.day.strip(),
        risk_mult=max(0.5, float(args.risk_mult)),
        workers=int(args.workers),
        mock=bool(args.mock),
        verbose=True,
    )
    print_candle_report(rep)
    out_p = Path(args.out)
    if not out_p.is_absolute():
        out_p = ROOT / out_p
    saved = write_resilient_json(out_p, rep, root=ROOT)
    print(f"[SAVED] Candle-Trend Lab -> {saved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
