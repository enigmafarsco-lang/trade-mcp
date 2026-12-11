"""All-Weather Paper Trading Suite (COMBO_AW_V5_24H, ORDERS=0).

Combines the 4 causally validated & bug-fixed 24-hour engines into ONE unified MetaTrader-style paper account:
  1. SHOCK10_DYN_RUN  (24H News / >=$10 per 60s shock dynamic runner; coordinated with VSNAP6 to prevent duplicate peak entries)
  2. VSNAP6_24H       (24H Fast $6+/60s burst runner with 15m/30m/60m/120m HTF counter-trend guard + 50% partial profit bank @ +$2.60 & wide free runner)
  3. MACRO_WAVE_DYN   (London/NY macro pullback-continuation dynamic pyramid with 30m/60m/120m HTF counter-trend guard)
  4. ZSCORE_MR_24H    (24H TickRobust Z-Score MR with tight $3.20..$4.80 SL + 30m/60m macro breakout guard)

V5 adds cross-market validated upgrades over V4:
  - Causal 60m ($12) / 120m ($16) macro HTF counter-trend guard on BOTH VSNAP6 and MACRO_WAVE (eliminated 0W/4L -$61.94
    Friday NY dead-cat bounce traps on Gold AND doubled profit / cut DD -38% on NAS100_i with zero symbol tuning).
  - Cross-engine single-tick anti-teleport guard ($4.50 / 90s cooldown) shielding ALL 4 sub-engines (not just VSNAP6).
  - Suite-level stale-quote / market-close freeze (300s) & reopen-gap warmup (120s) guard so rollover/weekend halts
    never leave positions stranded or fire phantom reopen spikes.

Legacy COMBO_AW_V4 (`engine_version="v4"`), COMBO_AW_V3 (`engine_version="v3"`), and COMBO_AW_V2 remain supported
for apples-to-apples historical A/B benchmarks.

Strictly read-only / paper-only (`paper_only=True`, `orders_submitted=0`).
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from trade_mcp.calm_regime_engines import CalmRegimeEngine, build_calm_regime_profile_config
from trade_mcp.fast_snap_engines import FastSnapEngine, fast_snap_profiles
from trade_mcp.m5_candle_trend_engine import (
    M5CandleTrendEngine,
    build_m5_pullback_config,
    build_m5_supertrend_config,
)
from trade_mcp.quant_github_accel_lab import TickRobustZScoreConfig, TickRobustZScoreEngine
from trade_mcp.s1_impulse_audit import PullbackDipEngine, pullback_dip_profiles
from trade_mcp.s1_velocity_surfer import S1VelocitySurferEngine, build_s1_profile_config

# Env -> M5 latency knobs (all OFF by default; see M5CandleTrendConfig). The Studio
# starts the workers as processes, so an operator enables a change by exporting one
# variable instead of editing code: nothing here fires unless the variable is set.
_LATENCY_ENV: tuple[tuple[str, str, type], ...] = (
    ("TRADE_MCP_M5_GIVEBACK_ATR", "giveback_exit_atr", float),
    ("TRADE_MCP_M5_RESEED_AFTER_GAP", "reseed_after_gap", bool),
    ("TRADE_MCP_M5_GAP_RESEED_MAX_BARS", "gap_reseed_max_bars", int),
    ("TRADE_MCP_M5_COOLDOWN_ON_LOSS_SEC", "cooldown_on_loss_sec", float),
    ("TRADE_MCP_M5_FRESH_BAR_AFTER_EXIT", "require_fresh_bar_after_exit", bool),
    ("TRADE_MCP_M5_FLAT_BEFORE_CLOSE_MIN", "flat_before_close_min", float),
    ("TRADE_MCP_M5_CLOSE_HOUR", "close_hour", int),
    # Entry gate: ATR must be at least this many times the live spread. The default is
    # 1.35, i.e. the stop is only ~2.2 spreads wide; anything tighter filters exactly
    # the trades where the spread eats the move.
    ("TRADE_MCP_M5_MIN_ATR_SPREAD", "min_atr_spread_mult", float),
)

# Env -> stop-distance floor for the z-score / shock engines. Those place a flat dollar
# stop ($3.20-$4.80 on gold), which the ledger showed is honoured (R=1.02) but sits
# inside one bar's noise. Setting this to e.g. 1.1 makes the stop at least 1.1 x ATR.
_STOP_ENV: tuple[tuple[str, str, type], ...] = (
    ("TRADE_MCP_SL_MIN_ATR", "min_sl_atr_mult", float),
)

# Env -> risk caps on the all-weather wave (both off unless exported).
_RISK_ENV: tuple[tuple[str, str, type], ...] = (
    ("TRADE_MCP_MAX_DAILY_LOSS_USD", "max_daily_loss_usd", float),
    ("TRADE_MCP_STOP_STREAK_PAUSE_SEC", "stop_streak_pause_sec", float),
    ("TRADE_MCP_STOP_STREAK_COUNT", "stop_streak_pause_count", int),
)


def env_risk_overrides() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for env_name, key, kind in _RISK_ENV:
        raw = (os.environ.get(env_name) or "").strip()
        if not raw:
            continue
        try:
            out[key] = kind(raw)
        except (TypeError, ValueError):
            continue
    return out


def env_stop_overrides() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for env_name, key, kind in _STOP_ENV:
        raw = (os.environ.get(env_name) or "").strip()
        if not raw:
            continue
        try:
            out[key] = kind(raw)
        except (TypeError, ValueError):
            continue
    return out


def env_latency_overrides() -> dict[str, Any]:
    """Latency settings explicitly requested through the process environment."""
    out: dict[str, Any] = {}
    for env_name, key, kind in _LATENCY_ENV:
        raw = (os.environ.get(env_name) or "").strip()
        if not raw:
            continue
        try:
            out[key] = bool(int(float(raw))) if kind is bool else kind(raw)
        except (TypeError, ValueError):
            continue
    return out


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _build_macro_wave_cfg(*, leg_lot: float = 0.01, max_legs: int = 6, engine_version: str = "v5") -> Any:
    by_name = dict(pullback_dip_profiles(leg_lot=leg_lot, max_legs=min(4, max_legs)))
    cfg = by_name["MACRO_WAVE_DYN"]
    if engine_version == "v5":
        cfg = replace(
            cfg,
            block_counter_30m=8.0,
            block_counter_60m=12.0,
            block_counter_120m=16.0,
        )
    return cfg


def _build_fast_shock6_cfg(
    *,
    leg_lot: float = 0.02,
    all_24h: bool = True,
    varlot: bool = False,
    engine_version: str = "v5",
) -> Any:
    by_name = dict(fast_snap_profiles(base_lot=leg_lot))
    cfg = by_name["VSNAP_SHOCK_6"]
    if all_24h and varlot:
        cfg = replace(
            cfg,
            name="VSNAP6_24H_VARLOT",
            active_server_hours=None,
            leg_lot=max(0.03, leg_lot),
            max_legs=5,
            add_step_price=1.60,
            add_interval_sec=4.0,
            dyn_max_l1_lot=0.06,
            dyn_max_leg_lot=0.12,
            dyn_max_total_lot=0.45,
        )
    elif all_24h:
        cfg = replace(cfg, name="VSNAP6_24H", active_server_hours=None)
    if engine_version in ("v4", "v5"):
        # Bug #1 (causal HTF counter-trend guard) + Bug #2 (50% partial profit bank @ +$2.60 + wide free runner)
        cfg = replace(
            cfg,
            block_counter_15m=5.0,
            block_counter_30m=8.0,
            block_counter_60m=12.0 if engine_version == "v5" else 0.0,
            block_counter_120m=16.0 if engine_version == "v5" else 0.0,
            partial_arm_price=2.60,
            partial_take_frac=0.50,
            partial_runner_sl_offset=0.60,
            be_arm_price=4.50,
            be_lock_profit=0.30,
            ratchet_arm_price=6.00,
            ratchet_frac=0.50,
            ratchet_breathing_room=3.00,
            trail_arm_price=8.00,
            trail_pullback_price=4.20,
            max_hold_sec=1800.0,
            runner_max_hold_sec=2400.0,
            max_single_tick_jump_price=4.50,
            teleport_cooldown_sec=90.0,
        )
    return cfg


def _build_zscore_mr_24h_cfg(*, leg_lot: float = 0.01, engine_version: str = "v5") -> TickRobustZScoreConfig:
    if engine_version in ("v4", "v5"):
        # Bug #4 + Risk-Parity Sizing: tight SL ($3.20..$4.80), causal 30m/60m breakout guard,
        # and ~$4.80/trade SL risk parity with SHOCK10 ($4.50), MACRO_WAVE ($4.50), and VSNAP6 ($5.60).
        return _apply_stop_overrides(TickRobustZScoreConfig(
            name="ZSCORE_MR_24H",
            bar_sec=60,
            entry_z=2.2,
            adx_max=22.0,
            min_sd_cost_mult=2.5,
            min_tp_cost_mult=3.5,
            min_sl_price=3.20,
            max_sl_price=4.80,
            leg_lot=leg_lot,
            variable_lot_by_z=True,
            max_lot=round(max(0.02, leg_lot * 2.0), 2),
            night_adaptive=True,
            night_entry_z=2.15,
            night_adx_max=24.0,
            night_sd_cost_mult=2.2,
            night_tp_cost_mult=3.2,
            block_counter_30m=9.0,
            block_counter_60m=12.0,
            active_server_hours=None,
        ))
    return _apply_stop_overrides(TickRobustZScoreConfig(
        name="ZSCORE_MR_24H",
        bar_sec=60,
        entry_z=2.2,
        adx_max=22.0,
        min_sd_cost_mult=2.5,
        min_tp_cost_mult=3.5,
        min_sl_price=4.50,
        max_sl_price=7.50,
        leg_lot=leg_lot,
        variable_lot_by_z=True,
        max_lot=0.06,
        night_adaptive=True,
        night_entry_z=2.15,
        night_adx_max=24.0,
        night_sd_cost_mult=2.2,
        night_tp_cost_mult=3.2,
        active_server_hours=None,
    ))


def _apply_m5_stop_override(engine: Any) -> None:
    """Map TRADE_MCP_SL_MIN_ATR onto the M5 engine, which holds its config by reference."""
    overrides = env_stop_overrides()
    if not overrides or engine is None or not hasattr(engine, "cfg"):
        return
    if hasattr(engine.cfg, "min_stop_atr_mult"):
        engine.cfg.min_stop_atr_mult = float(overrides["min_sl_atr_mult"])


def _apply_stop_overrides(cfg: Any) -> Any:
    """Set the ATR-floor multiplier on any engine config that supports it."""
    overrides = env_stop_overrides()
    if not overrides:
        return cfg
    if hasattr(cfg, "min_sl_atr_mult"):
        return replace(cfg, **overrides)
    if hasattr(cfg, "min_stop_atr_mult"):
        return replace(cfg, min_stop_atr_mult=float(overrides["min_sl_atr_mult"]))
    return cfg


def _scale_cfg_lots(cfg: Any, risk_multiplier: float) -> Any:
    """Scale all lot-sizing fields linearly by `risk_multiplier` without altering entry/exit price geometry."""
    rm = float(risk_multiplier)
    if abs(rm - 1.0) < 1e-9:
        return cfg
    updates: dict[str, float] = {}
    for attr in ("leg_lot", "dyn_max_l1_lot", "dyn_max_leg_lot", "dyn_max_total_lot", "max_lot"):
        if hasattr(cfg, attr):
            updates[attr] = max(0.01, round(float(getattr(cfg, attr)) * rm, 2))
    min_add = max(0.01, round(0.01 * rm, 2))
    step = min_add if (rm > 1.0 and abs(rm - round(rm)) < 1e-6) else 0.01
    if hasattr(cfg, "dyn_min_add_lot"):
        updates["dyn_min_add_lot"] = min_add
    if hasattr(cfg, "dyn_lot_step"):
        updates["dyn_lot_step"] = step
    return replace(cfg, **updates) if updates else cfg


ENGINE_LABELS: dict[str, str] = {
    "SHOCK10_DYN_RUN": "NEWS_SHOCK",
    "VSNAP_SHOCK_6": "FAST_SHOCK6",
    "VSNAP6_24H": "FAST_SHOCK6",
    "VSNAP6_24H_VARLOT": "FAST_SHOCK6",
    "MACRO_WAVE_DYN": "MACRO_WAVE",
    "ZSCORE_MR_24H": "ZSCORE_MR",
    "CALM_M1_PRO_SESS": "CALM_M1_PRO",
    "CALM_M1_PRO_150": "CALM_M1_150",
    "M5_EMA_PULLBACK_PRO": "M5_PULLBACK",
    "M5_SUPERTREND_FLIP": "M5_SUPERTREND",
}


@dataclass
class AllWeatherPaperSuite:
    """Unified MetaTrader-style paper account driving COMBO_AW_V5_24H + M5 Candle Trend (ORDERS=0)."""

    initial_capital_usd: float = 1000.0
    # Instrument this suite is trading. It was hardcoded to XAUUSD_i in the calm path and
    # every close record on a non-gold symbol was written without a symbol at all.
    symbol: str = "XAUUSD_i"
    news_leg_lot: float = 0.01
    calm_leg_lot: float = 0.02
    max_legs: int = 6
    calm_profile: str = "ZSCORE_MR_24H"
    enable_fast_shock6: bool = True
    fast_shock_24h: bool = True
    fast_shock_varlot: bool = False
    risk_multiplier: float = 1.0
    engine_version: str = "v5"  # "v5" (default) | "v4" (prior prod) | "v3" (legacy)
    wave_model: str = "v5_pure"  # "v5_pure" | "v5_m5_pullback" | "v5_m5_supertrend" | "m5_pullback_only" | "m5_supertrend_only"
    stale_freeze_sec: float | None = None  # None -> 300.0 for v5, 0.0 for v4/v3
    reopen_warmup_sec: float = 120.0
    max_single_tick_jump_price: float | None = None  # None -> 4.50 for v5, 0.0 for v4/v3
    teleport_cooldown_sec: float = 90.0
    # Entry/exit latency controls handed to the M5 candle-trend engine (see
    # M5CandleTrendConfig). Empty = deployed behaviour, byte-identical.
    m5_latency: dict[str, Any] = field(default_factory=dict)

    shock_engine: S1VelocitySurferEngine = field(init=False)
    fast_shock_engine: FastSnapEngine | None = field(init=False)
    macro_engine: PullbackDipEngine = field(init=False)
    calm_engine: Any = field(init=False)
    m5_trend_engine: M5CandleTrendEngine | None = field(init=False)
    engines: dict[str, Any] = field(init=False)
    engine_order: list[str] = field(init=False)

    realized_pnl_usd: float = 0.0
    peak_balance_usd: float = 1000.0
    closed_max_dd_usd: float = 0.0
    peak_equity_usd: float = 1000.0
    max_dd_usd: float = 0.0
    trades_closed: list[dict[str, Any]] = field(default_factory=list)
    seeded_m1_bars: int = 0
    frozen_ticks_skipped: int = 0
    reopen_resets: int = 0
    teleport_blocks: int = 0
    _multiplier: float = 100.0
    _m5_last_seed: dict = field(default_factory=dict, init=False, repr=False)
    _eff_stale_freeze_sec: float = field(default=0.0, init=False, repr=False)
    # Risk caps (both default OFF => byte-for-byte the previous behaviour).
    max_daily_loss_usd: float = 0.0
    stop_streak_pause_sec: float = 0.0
    stop_streak_pause_count: int = 4
    _daily_net_usd: float = field(default=0.0, init=False, repr=False)
    _daily_day: Any = field(default=None, init=False, repr=False)
    _stop_streak: int = field(default=0, init=False, repr=False)
    _last_ts: float = field(default=0.0, init=False, repr=False)
    _eff_teleport_jump: float = field(default=0.0, init=False, repr=False)
    _last_quote: tuple[float, float] | None = field(default=None, init=False, repr=False)
    _last_change_ts: float = field(default=0.0, init=False, repr=False)
    _prev_mid: float = field(default=0.0, init=False, repr=False)
    _is_frozen: bool = field(default=False, init=False, repr=False)
    _reopen_block_until: float = field(default=0.0, init=False, repr=False)
    _teleport_block_until: float = field(default=0.0, init=False, repr=False)

    def __post_init__(self) -> None:
        rm = float(self.risk_multiplier)
        if not math.isfinite(rm) or rm < 0.25 or rm > 5.0:
            raise ValueError(f"risk_multiplier must be in [0.25, 5.0], got {self.risk_multiplier!r}")
        if self.engine_version not in ("v5", "v4", "v3"):
            raise ValueError(f"engine_version must be 'v5', 'v4', or 'v3', got {self.engine_version!r}")
        self.risk_multiplier = rm
        self._eff_stale_freeze_sec = (
            float(self.stale_freeze_sec)
            if self.stale_freeze_sec is not None
            else (300.0 if self.engine_version == "v5" else 0.0)
        )
        self._eff_teleport_jump = (
            float(self.max_single_tick_jump_price)
            if self.max_single_tick_jump_price is not None
            else (4.50 if self.engine_version == "v5" else 0.0)
        )
        self.stale_freeze_sec = self._eff_stale_freeze_sec
        self.max_single_tick_jump_price = self._eff_teleport_jump
        # Operator risk caps: exported env only, so an unset variable keeps today's
        # behaviour exactly. They are stored on the wave, not on an engine, because a
        # lost day is a portfolio condition, not a per-model one.
        for key, value in env_risk_overrides().items():
            setattr(self, key, value)
        self.peak_balance_usd = float(self.initial_capital_usd)
        self.peak_equity_usd = float(self.initial_capital_usd)
        self._fast_name = (
            "VSNAP6_24H_VARLOT"
            if (self.fast_shock_24h and self.fast_shock_varlot)
            else ("VSNAP6_24H" if self.fast_shock_24h else "VSNAP_SHOCK_6")
        )
        wm = str(self.wave_model or "v5_pure").strip().lower()
        self.wave_model = wm
        self._m5_only = wm in ("m5_pullback_only", "m5_supertrend_only")
        self._m5_mode = (
            "ema_pullback"
            if wm in ("v5_m5_pullback", "m5_pullback_only")
            else ("supertrend_flip" if wm in ("v5_m5_supertrend", "m5_supertrend_only") else "")
        )
        self._m5_name = (
            "M5_EMA_PULLBACK_PRO"
            if self._m5_mode == "ema_pullback"
            else ("M5_SUPERTREND_FLIP" if self._m5_mode == "supertrend_flip" else "")
        )
        if self._m5_only:
            self.engine_order = [self._m5_name]
        else:
            self.engine_order = ["SHOCK10_DYN_RUN"]
            if self.enable_fast_shock6:
                self.engine_order.append(self._fast_name)
            self.engine_order.extend(["MACRO_WAVE_DYN", self.calm_profile])
            if self._m5_name:
                self.engine_order.append(self._m5_name)
        self._init_engines()

    def _init_engines(self) -> None:
        rm = self.risk_multiplier
        self.shock_engine = S1VelocitySurferEngine(
            cfg=_scale_cfg_lots(
                _apply_stop_overrides(
                    build_s1_profile_config("v2.6_SHOCK10_DYN", leg_lot=self.news_leg_lot, max_legs=self.max_legs)
                ),
                rm,
            ),
            initial_capital_usd=self.initial_capital_usd,
        )
        self.fast_shock_engine = (
            FastSnapEngine(
                cfg=_scale_cfg_lots(
                    _apply_stop_overrides(_build_fast_shock6_cfg(
                        leg_lot=self.calm_leg_lot,
                        all_24h=self.fast_shock_24h,
                        varlot=self.fast_shock_varlot,
                        engine_version=self.engine_version,
                    )),
                    rm,
                ),
                initial_capital_usd=self.initial_capital_usd,
            )
            if self.enable_fast_shock6
            else None
        )
        self.macro_engine = PullbackDipEngine(
            cfg=_scale_cfg_lots(
                _apply_stop_overrides(_build_macro_wave_cfg(
                    leg_lot=self.news_leg_lot,
                    max_legs=self.max_legs,
                    engine_version=self.engine_version,
                )),
                rm,
            ),
            initial_capital_usd=self.initial_capital_usd,
        )
        if self.calm_profile == "ZSCORE_MR_24H":
            z_base_lot = self.news_leg_lot if self.engine_version in ("v4", "v5") else max(0.03, self.calm_leg_lot)
            self.calm_engine = TickRobustZScoreEngine(
                cfg=_scale_cfg_lots(
                    _build_zscore_mr_24h_cfg(
                        leg_lot=z_base_lot,
                        engine_version=self.engine_version,
                    ),
                    rm,
                ),
                initial_capital_usd=self.initial_capital_usd,
            )
        else:
            self.calm_engine = CalmRegimeEngine(
                cfg=_scale_cfg_lots(
                    build_calm_regime_profile_config(
                        self.calm_profile,
                        leg_lot=self.calm_leg_lot,
                        max_legs=max(8, self.max_legs),
                    ),
                    rm,
                ),
                initial_capital_usd=self.initial_capital_usd,
            )
            # The all-weather wave runs on gold only; tag the engine so every close
            # record names the instrument instead of leaving `symbol` empty.
            self.calm_engine.cfg.symbol = self.symbol
        if self._m5_mode == "ema_pullback":
            self.m5_trend_engine = M5CandleTrendEngine(
                cfg=build_m5_pullback_config(
                    symbol="XAUUSD_i",
                    usd_per_price_unit=self._multiplier,
                    volume_min=0.01,
                    volume_step=0.01,
                    digits=2,
                    risk_multiplier=rm,
                ),
                initial_capital_usd=self.initial_capital_usd,
            )
        elif self._m5_mode == "supertrend_flip":
            self.m5_trend_engine = M5CandleTrendEngine(
                cfg=build_m5_supertrend_config(
                    symbol="XAUUSD_i",
                    usd_per_price_unit=self._multiplier,
                    volume_min=0.01,
                    volume_step=0.01,
                    digits=2,
                    risk_multiplier=rm,
                ),
                initial_capital_usd=self.initial_capital_usd,
            )
        else:
            self.m5_trend_engine = None

        if self.m5_trend_engine is not None:
            for key, value in {**env_latency_overrides(), **dict(self.m5_latency or {})}.items():
                if hasattr(self.m5_trend_engine.cfg, key):
                    setattr(self.m5_trend_engine.cfg, key, value)
            _apply_m5_stop_override(self.m5_trend_engine)

        if self._m5_only and self.m5_trend_engine is not None:
            self.engines = {self._m5_name: self.m5_trend_engine}
        else:
            self.engines = {"SHOCK10_DYN_RUN": self.shock_engine}
            if self.fast_shock_engine is not None:
                self.engines[self._fast_name] = self.fast_shock_engine
            self.engines["MACRO_WAVE_DYN"] = self.macro_engine
            self.engines[self.calm_profile] = self.calm_engine
            if self.m5_trend_engine is not None:
                self.engines[self._m5_name] = self.m5_trend_engine
        self.set_multiplier(self._multiplier)

    def reset_file_state(self, *, keep_m5_state: bool = False) -> None:
        """Reset per-engine tick buffers between separate offline replay files while keeping account history.

        ``keep_m5_state`` is used for a FEED REOPEN inside one continuous session: the
        candles and indicators of the M5 engine stay valid (``reseed_after_gap`` fills
        the hole from closed M1 bars), so throwing them away is what used to cost a
        full warm-up and blocked entries for ``reopen_warmup_sec`` before the engine
        could fire again.
        """
        m5 = self.m5_trend_engine
        if keep_m5_state and m5 is not None:
            self._init_engines()
            self.m5_trend_engine = m5
            self.m5_trend_engine.reset_buffers()
            if self._m5_only:
                self.engines = {self._m5_name: m5}
            else:
                self.engines.pop(self._m5_name, None)
                self.engines[self._m5_name] = m5
            self.set_multiplier(self._multiplier)
        else:
            self._init_engines()
        self._last_quote = None
        self._last_change_ts = 0.0
        self._prev_mid = 0.0
        self._is_frozen = False
        self._reopen_block_until = 0.0
        self._teleport_block_until = 0.0

    def set_multiplier(self, multiplier: float) -> None:
        self._multiplier = float(multiplier)
        for eng in self.engines.values():
            eng.cfg.multiplier = self._multiplier
            if isinstance(eng, M5CandleTrendEngine):
                eng.cfg.usd_per_price_unit = self._multiplier

    def seed_m1_bars(
        self,
        m1_bars: list[list[float]],
        *,
        server_now_ts: float,
        spread: float = 0.36,
    ) -> int:
        """Warm up ZSCORE_MR / CALM, VSNAP6 HTF macro context, and M5 candle-trend engine with closed M1 bars."""
        cur_bar_id = int(server_now_ts // 60)
        half_sp = max(0.0, float(spread)) * 0.5
        closed: list[dict[str, float]] = []
        for row in m1_bars:
            if len(row) < 5:
                continue
            b_id = int(float(row[0]) // 60)
            if b_id >= cur_bar_id:
                continue
            closed.append({
                "bar_id": float(b_id),
                "o": round(float(row[1]) + half_sp, 4),
                "h": round(float(row[2]) + half_sp, 4),
                "l": round(float(row[3]) + half_sp, 4),
                "c": round(float(row[4]) + half_sp, 4),
            })
        if closed:
            self.calm_engine.seed_closed_bars(closed[-120:])
            for eng in (self.fast_shock_engine, self.macro_engine):
                if eng is None:
                    continue
                # Late M1 history supplies a prefix to HTF lookbacks, never an
                # alternative price for a minute already observed on the tape.
                first_min = (eng._min_hist[0][0] // 60 if eng._min_hist
                             else eng._cur_min[0] if eng._cur_min else cur_bar_id)
                eng.seed_htf_bars([b for b in closed if b["bar_id"] < first_min][-125:])
            self.seeded_m1_bars = len(closed[-120:])
        if self.m5_trend_engine is not None:
            self.m5_trend_engine.seed_m1_bars(m1_bars, server_now_ts=server_now_ts)
        self._m5_last_seed = self._estimate_m5_state(m1_bars)
        return self.seeded_m1_bars

    @staticmethod
    def _estimate_m5_state(m1_bars: list[list[float]]) -> dict:
        """Closed-M5 footprint of the supplied M1 history (no mutation, no broker)."""
        grouped: dict[int, int] = {}
        for row in m1_bars:
            if len(row) < 5:
                continue
            try:
                ts = float(row[0])
                if min(float(row[1]), float(row[2]), float(row[3]), float(row[4])) <= 0.0:
                    continue
            except (TypeError, ValueError):
                continue
            bkt = (int(ts) // 300) * 300
            grouped[bkt] = grouped.get(bkt, 0) + 1
        if not grouped:
            return {"last_bar": 0, "n": 0}
        return {"last_bar": max(grouped), "n": len(grouped)}

    def maybe_reseed_m5(self, m1_bars: list[list[float]], *, server_now_ts: float) -> int:
        """ADVISORY M1 history -> M5 warm-up, used after a gap/reopen while flat.

        Fed only by the read-only M1 history the worker already polls. When that
        history has not advanced to a new closed M5 bucket the engine is left
        untouched (so nothing is replayed twice); the caller then only learns that a
        warm-up is still pending.
        """
        m5 = self.m5_trend_engine
        if m5 is None:
            return 0
        if m5.basket is not None or getattr(m5, "pending", None) is not None:
            return 0
        est = self._estimate_m5_state(m1_bars)
        last = int(getattr(self, "_m5_last_seed", {}).get("last_bar") or 0)
        if m5._bars and int(m5._bars[-1][0]) > last:
            last = int(m5._bars[-1][0])
        if est["n"] <= 0 or est["last_bar"] <= last:
            return 0
        before = len(m5._bars)
        seeded = m5.seed_m1_bars(m1_bars, server_now_ts=server_now_ts)
        added = max(0, len(m5._bars) - before)
        if added or seeded:
            self._m5_last_seed = est
        return added

    def floating_pnl_usd(self, bid: float, ask: float) -> float:
        total = 0.0
        for eng in self.engines.values():
            if eng.basket is not None:
                total += float(eng.unrealized_pnl_usd(bid, ask))
        return round(total, 2)

    def _update_combined_dd(self, bid: float, ask: float) -> None:
        eq = self.initial_capital_usd + self.realized_pnl_usd + self.floating_pnl_usd(bid, ask)
        if eq > self.peak_equity_usd:
            self.peak_equity_usd = eq
        self.max_dd_usd = round(max(self.max_dd_usd, self.peak_equity_usd - eq), 2)

    def _record_closed_wave(self, eng_name: str, wave: dict[str, Any]) -> dict[str, Any]:
        pnl = round(float(wave.get("net_pnl_usd", 0.0)), 2)
        self.realized_pnl_usd = round(self.realized_pnl_usd + pnl, 2)
        bal_after = round(self.initial_capital_usd + self.realized_pnl_usd, 2)
        if bal_after > self.peak_balance_usd:
            self.peak_balance_usd = bal_after
        self.closed_max_dd_usd = round(max(self.closed_max_dd_usd, self.peak_balance_usd - bal_after), 2)
        rec = dict(wave)
        rec["engine"] = eng_name
        rec["engine_label"] = ENGINE_LABELS.get(eng_name, eng_name)
        rec["balance_after_usd"] = bal_after
        rec["total_profit_after_usd"] = self.realized_pnl_usd
        self.trades_closed.append(rec)
        # Risk caps: roll the day, accumulate the realised result, count consecutive
        # stops. Both caps are off by default so this only records.
        self._roll_daily()
        self._daily_net_usd = round(self._daily_net_usd + pnl, 4)
        self._stop_streak = (self._stop_streak + 1) if self._hard_stop_reason(rec) else 0
        return rec

    def _has_open_position(self) -> bool:
        return any(eng.basket is not None for eng in self.engines.values())

    def _roll_daily(self) -> None:
        """Move the realised P&L accumulator onto the day of the latest tick."""
        last_ts = float(self._last_ts or 0.0)
        day = datetime.fromtimestamp(last_ts, tz=timezone.utc).date() if last_ts else None
        if day != self._daily_day:
            self._daily_day = day
            self._daily_net_usd = 0.0

    def _daily_loss_cap(self) -> float:
        """Extra $ risk allowed today, 0.0 when the cap is off or already reached."""
        cap = float(self.max_daily_loss_usd)
        if cap <= 0.0:
            return 0.0
        self._roll_daily()
        return max(0.0, cap + self._daily_net_usd)

    def _hard_stop_reason(self, rec: dict[str, Any]) -> bool:
        return str(rec.get("exit_reason") or rec.get("reason") or "") in (
            "hard_sl",
            "hard_stop_loss",
            "stop_loss",
            "broker_sl_hit",
        )

    def _suppress_entries_until(self, block_until: float) -> None:
        for eng in self.engines.values():
            if hasattr(eng, "cooldown_until"):
                eng.cooldown_until = max(float(eng.cooldown_until), block_until)
            if eng.basket is None:
                if hasattr(eng, "pending") and eng.pending is not None:
                    eng.pending = None
                if hasattr(eng, "pending_order") and eng.pending_order is not None:
                    eng.pending_order = None

    def on_tick(
        self,
        *,
        ts: float,
        bid: float,
        ask: float,
        m1_context: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if bid <= 0.0 or ask <= 0.0 or ask < bid:
            return []
        # The daily cap and the streak pause both need a clock. Without this the day
        # never rolled and `_daily_loss_cap()` always answered "a fresh day, full
        # budget", so TRADE_MCP_MAX_DAILY_LOSS_USD silently did nothing.
        self._last_ts = float(ts)
        out_events: list[dict[str, Any]] = []

        # V5 Bug Fix #2: Suite-level stale-quote / market-close freeze & reopen-gap guard
        if self._eff_stale_freeze_sec > 0.0:
            q_now = (bid, ask)
            if self._last_quote is None:
                self._last_quote = q_now
                self._last_change_ts = ts
            elif q_now == self._last_quote:
                if (ts - self._last_change_ts) >= self._eff_stale_freeze_sec:
                    if not self._is_frozen:
                        if self._has_open_position():
                            out_events.extend(self.close_all_open(ts=ts, bid=bid, ask=ask, reason="market_freeze_halt"))
                        self._is_frozen = True
                    self.frozen_ticks_skipped += 1
                    return out_events
            else:
                was_frozen = self._is_frozen
                self._last_quote = q_now
                self._last_change_ts = ts
                if was_frozen:
                    self._is_frozen = False
                    self.reset_file_state(keep_m5_state=True)
                    self._last_quote = q_now
                    self._last_change_ts = ts
                    self.reopen_resets += 1
                    self._reopen_block_until = ts + float(self.reopen_warmup_sec)

        # V5 Bug Fix #3: Cross-engine single-tick anti-teleport guard (shields ALL 4 sub-engines)
        mid_now = 0.5 * (bid + ask)
        if self._eff_teleport_jump > 0.0:
            if self._prev_mid > 0.0 and abs(mid_now - self._prev_mid) >= self._eff_teleport_jump:
                self.teleport_blocks += 1
                self._teleport_block_until = max(self._teleport_block_until, ts + float(self.teleport_cooldown_sec))
                self._prev_mid = mid_now
                self._suppress_entries_until(self._teleport_block_until)
                if not self._has_open_position():
                    return out_events
            else:
                self._prev_mid = mid_now

        block_until = max(self._reopen_block_until, self._teleport_block_until)
        if block_until > 0.0 and ts < block_until:
            self._suppress_entries_until(block_until)

        # Risk caps. A lost day or a stop streak that keeps repeating needs a pause that
        # does not depend on any single engine's cooldown. Both are OFF by default.
        if self.max_daily_loss_usd > 0.0 and self._daily_loss_cap() <= 0.0:
            self._suppress_entries_until(float(ts) + 60.0)
        if self.stop_streak_pause_sec > 0.0 and self._stop_streak >= self.stop_streak_pause_count:
            self._suppress_entries_until(float(ts) + float(self.stop_streak_pause_sec))

        coord_v4 = (
            (not self._m5_only)
            and self.engine_version in ("v4", "v5")
            and self.fast_shock_engine is not None
            and "SHOCK10_DYN_RUN" in self.engines
        )
        tick_order = (
            [n for n in self.engine_order if n != "SHOCK10_DYN_RUN"] + ["SHOCK10_DYN_RUN"]
            if coord_v4
            else self.engine_order
        )
        # A dropped engine must stay dropped even if some block above re-appended its
        # name: the tick loop indexes `engines`, so only names present there may run.
        tick_order = [n for n in tick_order if n in self.engines]
        # Prevent base V5 engines from opening a duplicate position while M5CandleTrendEngine holds a trade
        if self.m5_trend_engine is not None and self.m5_trend_engine.basket is not None:
            for other_name, other_eng in self.engines.items():
                if other_name != self._m5_name and other_eng.basket is None and hasattr(other_eng, "cooldown_until"):
                    other_eng.cooldown_until = max(float(other_eng.cooldown_until), ts + 2.0)

        for eng_name in tick_order:
            eng = self.engines[eng_name]
            had_shock_pend = (
                coord_v4 and eng_name == "SHOCK10_DYN_RUN" and self.shock_engine.pending_order is not None
            )
            if isinstance(eng, M5CandleTrendEngine):
                other_open = any(
                    e.basket is not None for n, e in self.engines.items() if n != eng_name
                )
                evs = eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=m1_context, external_has_open=other_open)
            elif isinstance(eng, FastSnapEngine):
                evs = eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=m1_context)
            elif isinstance(eng, TickRobustZScoreEngine):
                # ZScore computes its own ATR from closed bars and has no m1 hook.
                evs = eng.on_tick(ts=ts, bid=bid, ask=ask)
            else:
                evs = eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=m1_context)
            # Bug #3 Fix: prevent SHOCK10 from piling into the peak of a spike VSNAP6 is already riding
            if (
                coord_v4
                and eng_name == "SHOCK10_DYN_RUN"
                and (not had_shock_pend)
                and self.shock_engine.pending_order is not None
                and self.shock_engine.pending_order.get("kind") == "open"
                and self.fast_shock_engine is not None
                and self.fast_shock_engine.basket is not None
            ):
                self.shock_engine.pending_order = None
            for ev in evs:
                ev_copy = dict(ev)
                ev_copy["engine"] = eng_name
                ev_copy["engine_label"] = ENGINE_LABELS.get(eng_name, eng_name)
                if ev_copy.get("type") == "CLOSE_ALL" and isinstance(ev_copy.get("wave"), dict):
                    rec = self._record_closed_wave(eng_name, ev_copy["wave"])
                    ev_copy["wave"] = rec
                out_events.append(ev_copy)
        self._update_combined_dd(bid, ask)
        return out_events

    def close_engine(
        self,
        eng_name: str,
        *,
        ts: float,
        bid: float,
        ask: float,
        reason: str = "broker_sync",
    ) -> dict[str, Any] | None:
        """Close a single engine's open basket (used by EOF close and broker-SL reconciliation)."""
        eng = self.engines.get(eng_name)
        if eng is None or eng.basket is None:
            return None
        ex_px = bid if eng.basket["side"] == "buy" else ask
        if isinstance(eng, S1VelocitySurferEngine):
            wave = eng._close_basket(ex_px, ts, reason)
        elif isinstance(eng, (FastSnapEngine, TickRobustZScoreEngine, M5CandleTrendEngine)):
            wave = eng.force_close_open(ts=ts, bid=bid, ask=ask, reason=reason)
            if wave is None:
                return None
        else:
            wave = eng._close(ex_px, ts, reason)
        rec = self._record_closed_wave(eng_name, wave)
        self._update_combined_dd(bid, ask)
        return {
            "type": "CLOSE_ALL",
            "engine": eng_name,
            "engine_label": ENGINE_LABELS.get(eng_name, eng_name),
            "wave": rec,
        }

    def close_all_open(self, *, ts: float, bid: float, ask: float, reason: str = "eof_replay") -> list[dict[str, Any]]:
        closed_events: list[dict[str, Any]] = []
        for eng_name in self.engine_order:
            ev = self.close_engine(eng_name, ts=ts, bid=bid, ask=ask, reason=reason)
            if ev is not None:
                closed_events.append(ev)
        self._update_combined_dd(bid, ask)
        return closed_events

    def open_positions(self, bid: float, ask: float) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for eng_name in self.engine_order:
            eng = self.engines[eng_name]
            b = eng.basket
            if b is None:
                continue
            rows.append({
                "engine": eng_name,
                "engine_label": ENGINE_LABELS.get(eng_name, eng_name),
                "side": str(b["side"]).upper(),
                "legs": len(b["legs"]),
                "volume": round(float(b["total_volume"]), 2),
                "avg_entry": round(float(b["avg_entry"]), 2),
                "stop": round(float(b["stop"]), 2),
                "stop_locked": bool(b.get("stop_locked", False)),
                "partial_taken": bool(b.get("partial_taken", False)),
                "banked_pnl_usd": round(float(b.get("banked_pnl_usd", 0.0)), 2),
                "pnl_usd": round(float(eng.unrealized_pnl_usd(bid, ask)), 2),
                "opened_utc": _iso_utc(float(b["opened_at"])),
            })
        return rows

    def account_summary(self, bid: float = 0.0, ask: float = 0.0) -> dict[str, Any]:
        flt = self.floating_pnl_usd(bid, ask) if bid > 0.0 and ask > 0.0 else 0.0
        bal = round(self.initial_capital_usd + self.realized_pnl_usd, 2)
        eq = round(bal + flt, 2)
        net_profit = round(eq - self.initial_capital_usd, 2)
        wins = [t for t in self.trades_closed if float(t["net_pnl_usd"]) > 0]
        losses = [t for t in self.trades_closed if float(t["net_pnl_usd"]) <= 0]
        gw = sum(float(t["net_pnl_usd"]) for t in wins)
        gl = abs(sum(float(t["net_pnl_usd"]) for t in losses))
        pf = round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else None)
        if self.calm_profile == "ZSCORE_MR_24H" and self.enable_fast_shock6 and self.fast_shock_24h:
            ver_tag = self.engine_version.upper()
            port_name = f"COMBO_AW_{ver_tag}_24H_VARLOT" if self.fast_shock_varlot else f"COMBO_AW_{ver_tag}_24H"
        elif self.enable_fast_shock6:
            port_name = "COMBO_AW_V2"
        else:
            port_name = "COMBO_AW_PRO_M1"
        return {
            "paper_only": True,
            "orders_submitted": 0,
            "portfolio": port_name,
            "wave_model": self.wave_model,
            "risk_multiplier": round(float(self.risk_multiplier), 2),
            "initial_capital_usd": round(self.initial_capital_usd, 2),
            "balance_usd": bal,
            "equity_usd": eq,
            "floating_pnl_usd": flt,
            "realized_pnl_usd": round(self.realized_pnl_usd, 2),
            "net_profit_usd": net_profit,
            "max_dd_usd": round(self.closed_max_dd_usd, 2),
            "equity_max_dd_usd": round(self.max_dd_usd, 2),
            "trades_count": len(self.trades_closed),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(100.0 * len(wins) / len(self.trades_closed), 1) if self.trades_closed else 0.0,
            "pf": pf,
            "avg_win_usd": round(gw / len(wins), 2) if wins else 0.0,
            "avg_loss_usd": round(-gl / len(losses), 2) if losses else 0.0,
            "open_positions_count": sum(1 for e in self.engines.values() if e.basket is not None),
            "seeded_m1_bars": self.seeded_m1_bars,
        }

    def live_status(self, ts: float | None = None) -> dict[str, Any]:
        """Human-readable market radar status across all 3 engines."""
        cs = self.calm_engine.live_status(ts)
        m60 = float(cs.get("move_60s", 0.0))
        open_labels = [
            ENGINE_LABELS.get(name, name)
            for name in self.engine_order
            if self.engines[name].basket is not None
        ]
        m5r = self.m5_trend_engine.radar_info() if self.m5_trend_engine is not None else {}
        if open_labels:
            headline = f"ACTIVE TRADE ({', '.join(open_labels)})"
        elif m5r:
            m5_tag = f"{m5r['m5_engine']} {m5r['m5_trend']}" if m5r["m5_ready"] else f"M5 WARM {m5r['m5_bars']}/{m5r['m5_bars_need']}"
            headline = m5_tag if self._m5_only else f"{m5_tag} | {cs['reason']}"
        else:
            headline = str(cs["reason"])
        out: dict[str, Any] = {
            "headline": headline,
            "entry_status": ("IN_TRADE" if open_labels else "MARKET_CLOSED" if self._is_frozen else
                             "COOLDOWN" if ts is not None and ts < max(self._reopen_block_until, self._teleport_block_until) else
                             "WARMUP" if self._m5_only and not m5r.get("m5_ready") else "SCANNING"),
            "calm_profile": self.calm_profile,
            "wave_model": self.wave_model,
            "in_session": bool(cs["in_session"]),
            "bars_ready": int(cs["bars_ready"]),
            "atr_m1": float(cs["atr"]),
            "move_60s": round(m60, 2),
            "move_15m": float(cs["htf_move"]),
            "eff_8m": float(cs["eff"]),
            "ema_dir": str(cs["ema_dir"]),
        }
        out.update(m5r)
        return out

    def snapshot(
        self,
        *,
        symbol: str,
        status: str,
        started_utc: str,
        elapsed_minutes: float,
        last_bid: float,
        last_ask: float,
        server_time_str: str,
        ticks_processed: int,
        ticks_recorded: int,
        reconnect_count: int,
        consecutive_errors: int,
    ) -> dict[str, Any]:
        acct = self.account_summary(last_bid, last_ask)
        by_engine: dict[str, dict[str, Any]] = {}
        for eng_name in self.engine_order:
            e_trades = [t for t in self.trades_closed if t["engine"] == eng_name]
            e_wins = [t for t in e_trades if float(t["net_pnl_usd"]) > 0]
            e_losses = [t for t in e_trades if float(t["net_pnl_usd"]) <= 0]
            eng = self.engines[eng_name]
            e_flt = round(float(eng.unrealized_pnl_usd(last_bid, last_ask)), 2) if eng.basket is not None else 0.0
            e_real = round(sum(float(t["net_pnl_usd"]) for t in e_trades), 2)
            by_engine[ENGINE_LABELS.get(eng_name, eng_name)] = {
                "strategy": eng_name,
                "trades": len(e_trades),
                "wins": len(e_wins),
                "losses": len(e_losses),
                "realized_pnl_usd": e_real,
                "floating_pnl_usd": e_flt,
                "net_profit_usd": round(e_real + e_flt, 2),
            }
        return {
            "schema": "all_weather_pro_m1_paper_v1",
            "paper_only": True,
            "orders_submitted": 0,
            "symbol": symbol,
            "status": status,
            "started_utc": started_utc,
            "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "server_time": server_time_str,
            "elapsed_minutes": round(elapsed_minutes, 2),
            "account": acct,
            "market_status": self.live_status(),
            "open_positions": self.open_positions(last_bid, last_ask),
            "by_engine": by_engine,
            "recent_trades": self.trades_closed[-50:],
            "live_state": {
                "bid": round(last_bid, 4),
                "ask": round(last_ask, 4),
                "spread": round(last_ask - last_bid, 4),
                "ticks_processed": ticks_processed,
                "ticks_recorded": ticks_recorded,
                "reconnect_count": reconnect_count,
                "consecutive_errors": consecutive_errors,
                "frozen_ticks_skipped": self.frozen_ticks_skipped,
                "reopen_resets": self.reopen_resets,
                "teleport_blocks": self.teleport_blocks,
            },
        }
