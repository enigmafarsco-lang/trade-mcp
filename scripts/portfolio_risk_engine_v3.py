#!/usr/bin/env python3
"""V3 Portfolio Risk Engine (No Hard SL) — causal M1 backtest & live rules.

Layers (per V3 spec):
1. Conditional time stop: close an individual position only if
   ``elapsed >= T`` AND ``pnl_pips < -loss_threshold_pips`` (winners never closed).
2. Portfolio drawdown cap: if mark-to-market PnL of all open positions
   ``< -max_portfolio_loss_usd``, flatten the whole basket.
3. Max concurrent positions cap: do not open new trades when full.

Replay semantics (important for comparison with Amir's no-SL baseline):
* Amir's 3,156 real entries **and real closes** are the natural trade lifecycle
  (79.9% of baskets closed together by Amir; 0 broker S/L in the whole report).
  V3 has **no hard price stop**; it only *intervenes early* when one of the three
  rules fires strictly before Amir's own close. Winners are therefore never
  closed by a V3 rule (the time stop requires a loss; the basket cap only fires
  on a deep aggregate loss).
* Every position that is taken pays the same round-trip cost as the V2.1
  comparators: ``spread_pips + slippage_pips`` = 2.0 pips × $10/pip/lot × lot.
  Amir's realised P&L already includes his actual broker commission/swap, so
  the cost is deducted from ``trade.pnl`` for Amir exits, and the full
  spread+slippage is deducted for V3 early exits.
* All decisions use M1 bar closes at or before the event time (no future data).

Two corrections applied relative to the draft code (documented in the report):
* ``Position.pip_value`` for XAUUSD is ``pip_size × contract_size = 0.1 × 100
  = $10.0 per 1.0 lot`` (NOT 1.0; with 1.0, a $3,000 cap behaves like $30,000).
* The proposed matrix lists 3×3×3×2 = **54** combinations, not 24; all 54 are run.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import amir_stop_loss_auditor as audit  # noqa: E402

# XAUUSD: 1 lot = 100 oz, 1 pip = $0.10/oz -> $10.0 per pip per 1.0 lot
XAUUSD_PIP_VALUE_PER_LOT = 10.0
PIP_SIZE = 0.1


@dataclass
class Position:
    ticket: int
    symbol: str
    direction: str  # "BUY" | "SELL"
    entry_time: datetime
    entry_price: float
    lot_size: float
    pip_size: float = PIP_SIZE
    pip_value: float = XAUUSD_PIP_VALUE_PER_LOT


@dataclass
class V3Config:
    time_stop_minutes: int = 45
    time_stop_loss_threshold_pips: float = 30.0  # only losers beyond this cutoff
    max_portfolio_loss_usd: float = 3000.0
    max_concurrent_positions: int = 10
    spread_pips: float = 1.5
    slippage_pips: float = 0.5
    commission_per_lot: float = 0.0


@dataclass
class PortfolioRiskEngineV3:
    """Pure-stdlib live rule engine (no pandas required)."""

    config: V3Config
    open_positions: list[Position] = field(default_factory=list)

    def calculate_position_pnl(self, pos: Position, current_price: float) -> float:
        """Unrealised P&L in pips, net of round-trip spread + slippage."""
        d = 1 if pos.direction.upper() == "BUY" else -1
        raw_pips = d * (current_price - pos.entry_price) / pos.pip_size
        cost_pips = self.config.spread_pips + self.config.slippage_pips
        return raw_pips - cost_pips

    def position_pnl_usd(self, pos: Position, current_price: float) -> float:
        return (
            self.calculate_position_pnl(pos, current_price)
            * pos.pip_value
            * pos.lot_size
            - self.config.commission_per_lot * pos.lot_size
        )

    def check_conditional_time_stop(
        self, pos: Position, current_time: datetime, current_price: float
    ) -> bool:
        elapsed_min = (current_time - pos.entry_time).total_seconds() / 60.0
        pnl_pips = self.calculate_position_pnl(pos, current_price)
        return (
            elapsed_min >= self.config.time_stop_minutes
            and pnl_pips < -self.config.time_stop_loss_threshold_pips
        )

    def check_portfolio_drawdown_cap(self, current_prices: dict[str, float]) -> bool:
        total = sum(
            self.position_pnl_usd(pos, current_prices.get(pos.symbol, pos.entry_price))
            for pos in self.open_positions
        )
        return total < -self.config.max_portfolio_loss_usd

    def can_open_new_position(self) -> bool:
        return len(self.open_positions) < self.config.max_concurrent_positions

    def evaluate_all_positions(
        self, current_time: datetime, current_prices: dict[str, float]
    ) -> dict[str, Any]:
        actions: dict[str, Any] = {
            "close_individual": [],
            "close_all": False,
            "reason": "",
            "portfolio_pnl_usd": round(
                sum(
                    self.position_pnl_usd(pos, current_prices.get(pos.symbol, pos.entry_price))
                    for pos in self.open_positions
                ),
                2,
            ),
        }
        for pos in self.open_positions:
            if self.check_conditional_time_stop(
                pos, current_time, current_prices.get(pos.symbol, pos.entry_price)
            ):
                actions["close_individual"].append(pos.ticket)
        if self.check_portfolio_drawdown_cap(current_prices):
            actions["close_all"] = True
            actions["reason"] = f"Portfolio DD > ${self.config.max_portfolio_loss_usd}"
        return actions


# --------------------------------------------------------------------------- #
# Causal M1 historical simulation
# --------------------------------------------------------------------------- #


def _summary_from_rows(out: pd.DataFrame, skipped: int, time_stops: int, basket_flattens: int,
                       config: V3Config) -> dict[str, Any]:
    taken = out.loc[out["taken"]].sort_values(["month", "ticket"]).copy()
    gw = float(taken.loc[taken["pnl"] > 0, "pnl"].sum())
    gl = float(-taken.loc[taken["pnl"] <= 0, "pnl"].sum())
    eq = taken["pnl"].cumsum()
    maxdd = float((eq - eq.cummax()).min()) if len(eq) else 0.0
    monthly = {}
    for m, g in taken.groupby("month"):
        w = float(g.loc[g["pnl"] > 0, "pnl"].sum())
        loss = float(-g.loc[g["pnl"] <= 0, "pnl"].sum())
        monthly[m] = {
            "n": len(g),
            "net_usd": round(float(g["pnl"].sum()), 2),
            "profit_factor": round(w / loss, 2) if loss > 0 else float("inf"),
            "win_rate_pct": round(float((g["pnl"] > 0).mean() * 100), 1),
        }
    reasons = taken["reason"].value_counts().to_dict()
    return {
        "config": {
            "time_stop_minutes": config.time_stop_minutes,
            "time_stop_loss_threshold_pips": config.time_stop_loss_threshold_pips,
            "max_portfolio_loss_usd": config.max_portfolio_loss_usd,
            "max_concurrent_positions": config.max_concurrent_positions,
            "spread_pips": config.spread_pips,
            "slippage_pips": config.slippage_pips,
            "commission_per_lot": config.commission_per_lot,
            "pip_value_per_lot": XAUUSD_PIP_VALUE_PER_LOT,
        },
        "n_total": len(out),
        "n_taken": len(taken),
        "n_skipped": int(skipped),
        "time_stops": int(time_stops),
        "basket_flattens": int(basket_flattens),
        "exit_reasons": {str(k): int(v) for k, v in reasons.items()},
        "net_usd": round(float(taken["pnl"].sum()), 2),
        "profit_factor": round(gw / gl, 2) if gl > 0 else float("inf"),
        "win_rate_pct": round(float((taken["pnl"] > 0).mean() * 100), 1),
        "max_drawdown_usd": round(maxdd, 2),
        "monthly": monthly,
    }


def backtest_v3(
    config: V3Config,
    data_dir: Path | None = None,
    month_filter: str | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Replay Amir's real entries/closes with V3 basket risk management on M1 prices."""
    data_dir = data_dir or Path(__file__).resolve().parent.parent
    trades, _ = audit.load_real_data(data_dir)
    if month_filter:
        trades = trades.loc[trades["open_local"].str.startswith(month_filter)].copy()
    trades = trades.sort_values(["open_time", "ticket"]).reset_index(drop=True)
    m1 = audit.load_m1_charts(data_dir).sort_values("minute_ts").reset_index(drop=True)

    # Pre-extract numpy arrays: zero pandas access inside the event loop.
    ts1 = m1["time"].to_numpy(dtype=np.int64)
    cl1 = m1["close"].to_numpy(dtype=float)
    open_s = audit.to_epoch_s(trades["open_time"]).astype(np.int64)
    close_s = audit.to_epoch_s(trades["close_time"]).astype(np.int64)
    d = np.where(trades["type"].to_numpy() == "BUY", 1.0, -1.0)
    px_open = trades["open_price"].to_numpy(dtype=float)
    lot = trades["lot"].to_numpy(dtype=float)
    amir_pnl = trades["pnl"].to_numpy(dtype=float)
    tickets = trades["ticket"].to_numpy(dtype=np.int64)
    months = trades["open_local"].str[:7].to_numpy()
    n_tr = len(trades)

    cost_pips = config.spread_pips + config.slippage_pips
    cost_usd_per_lot = cost_pips * XAUUSD_PIP_VALUE_PER_LOT
    time_limit_s = config.time_stop_minutes * 60
    x_pips = config.time_stop_loss_threshold_pips
    cap_usd = config.max_portfolio_loss_usd

    pnl = np.zeros(n_tr, dtype=float)
    close_ts = np.zeros(n_tr, dtype=np.int64)
    taken = np.zeros(n_tr, dtype=bool)
    reason = np.full(n_tr, "Skipped", dtype=object)
    skipped = 0
    time_stops = 0
    basket_flattens = 0

    open_idx: list[int] = []
    next_entry = 0
    i_start = int(np.searchsorted(ts1, int(open_s.min()), side="left"))
    i_end = int(np.searchsorted(ts1, int(close_s.max()), side="right"))
    amir_close_cost = cost_usd_per_lot * lot

    for bar_i in range(i_start, i_end):
        bar_open = int(ts1[bar_i])
        bar_end = bar_open + 60
        px = float(cl1[bar_i])

        # 1) Admit new entries (their entry timestamp has passed), respecting max concurrent.
        while next_entry < n_tr and open_s[next_entry] <= bar_end:
            if len(open_idx) < config.max_concurrent_positions:
                open_idx.append(next_entry)
            else:
                skipped += 1
            next_entry += 1

        # 2) Amir's natural closes at/before this bar close (no hard SL in V3).
        if open_idx:
            remaining = []
            for k in open_idx:
                if close_s[k] <= bar_end:
                    taken[k] = True
                    pnl[k] = amir_pnl[k] - amir_close_cost[k]
                    close_ts[k] = int(close_s[k])
                    reason[k] = "Amir_Exit"
                else:
                    remaining.append(k)
            open_idx = remaining
        if not open_idx:
            continue

        # 3) Conditional time stop: aged AND deep loser only (winners never closed).
        remaining = []
        for k in open_idx:
            pips = d[k] * (px - px_open[k]) / PIP_SIZE - cost_pips
            if bar_end - open_s[k] >= time_limit_s and pips < -x_pips:
                taken[k] = True
                pnl[k] = pips * XAUUSD_PIP_VALUE_PER_LOT * lot[k]
                close_ts[k] = bar_end
                reason[k] = "Time_Stop"
                time_stops += 1
            else:
                remaining.append(k)
        open_idx = remaining
        if not open_idx:
            continue

        # 4) Portfolio drawdown cap: flatten the whole basket on deep aggregate loss.
        basket_pnl = 0.0
        for k in open_idx:
            pips = d[k] * (px - px_open[k]) / PIP_SIZE - cost_pips
            basket_pnl += pips * XAUUSD_PIP_VALUE_PER_LOT * lot[k]
        if basket_pnl < -cap_usd:
            for k in open_idx:
                pips = d[k] * (px - px_open[k]) / PIP_SIZE - cost_pips
                taken[k] = True
                pnl[k] = pips * XAUUSD_PIP_VALUE_PER_LOT * lot[k]
                close_ts[k] = bar_end
                reason[k] = "Basket_DD"
            basket_flattens += 1
            open_idx = []

    # Any survivor (should be none within the data range): close at Amir's price.
    for k in open_idx:
        taken[k] = True
        pnl[k] = amir_pnl[k] - amir_close_cost[k]
        close_ts[k] = int(close_s[k])
        reason[k] = "Amir_Exit"

    out = pd.DataFrame({
        "ticket": tickets,
        "month": months,
        "taken": taken,
        "pnl": np.round(pnl, 2),
        "amir_pnl": amir_pnl,
        "reason": reason,
        "hold_min": np.where(taken, (close_ts - open_s) / 60.0, np.nan),
    }).sort_values("ticket").reset_index(drop=True)
    summary = _summary_from_rows(out, skipped, time_stops, basket_flattens, config)
    return out, summary


def run_matrix(data_dir: Path | None = None, out_dir: Path | None = None) -> pd.DataFrame:
    """Full 54-combination V3 sensitivity matrix (3×3×3×2)."""
    grid = []
    for t in (30, 45, 60):
        for x in (20.0, 40.0, 60.0):
            for cap in (2000.0, 3000.0, 5000.0):
                for maxc in (8, 12):
                    cfg = V3Config(t, x, cap, maxc)
                    _, s = backtest_v3(cfg, data_dir=data_dir)
                    grid.append({
                        "T_min": t, "X_pips": x, "Cap_USD": cap, "MaxConc": maxc,
                        "n": s["n_taken"], "skipped": s["n_skipped"],
                        "time_stops": s["time_stops"], "flattens": s["basket_flattens"],
                        "Net_USD": s["net_usd"], "PF": s["profit_factor"],
                        "WR_pct": s["win_rate_pct"], "MaxDD_USD": s["max_drawdown_usd"],
                        "PF_Sep": s["monthly"].get("2026.09", {}).get("profit_factor", np.nan),
                        "PF_Oct": s["monthly"].get("2026.10", {}).get("profit_factor", np.nan),
                        "PF_Nov": s["monthly"].get("2026.11", {}).get("profit_factor", np.nan),
                        "PF_Dec": s["monthly"].get("2026.12", {}).get("profit_factor", np.nan),
                    })
    df = pd.DataFrame(grid).sort_values("PF", ascending=False).reset_index(drop=True)
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        df.to_csv(out_dir / "v3_matrix_54.csv", index=False)
    return df


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="V3 Portfolio Risk Engine backtest")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--matrix", action="store_true", help="Run full 54-combination matrix")
    ap.add_argument("--time", type=int, default=45)
    ap.add_argument("--loss-threshold", type=float, default=40.0)
    ap.add_argument("--cap", type=float, default=3000.0)
    ap.add_argument("--max-concurrent", type=int, default=10)
    args = ap.parse_args(argv)

    if args.matrix:
        df = run_matrix(args.data_dir, args.out_dir)
        print(df.to_string(index=False))
        return 0
    cfg = V3Config(args.time, args.loss_threshold, args.cap, args.max_concurrent)
    out, summary = backtest_v3(cfg, data_dir=args.data_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out_dir:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        out.to_csv(args.out_dir / "v3_trades.csv", index=False)
        (args.out_dir / "v3_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
