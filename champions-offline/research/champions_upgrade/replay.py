"""Deterministic offline replay harness for ChampionsPaperEngine on real gold M1 data.

Research only. ORDERS=0. No production code is modified.

Data: Best6626840/xauusd-m1-data (Exness XAUUSDm bid M1 + Dukascopy backfill),
      columns time_utc,open,high,low,close,tick_volume,spread_points,...
      1 spread point = $0.001. Prices are BID; ask = bid + spread.

Fidelity notes
--------------
* Intra-bar path is simulated from M1 OHLC with the standard direction heuristic:
  bullish bar -> O,L,H,C ; bearish bar -> O,H,L,C. This is an approximation; the
  true tick path is unknown. A sensitivity flag flips the convention.
* Rolling capped windows are fed to the engine (M5<=120, M15<=120, H1<=320) so
  H4 EMA50 has >=50 bars after ~200 H1. Equivalence vs full history is tested.
* Commission is applied post-hoc per trade (round-turn USD/lot). Swap unmodeled.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import math
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from trade_mcp.champions_paper_engine import ChampionsPaperEngine
from trade_mcp.m1_momentum import resample_bars_to_tf

SPEC = {
    "symbol": "XAUUSD_i", "point": 0.01, "digits": 2, "currency_profit": "USD",
    "trade_contract_size": 100.0, "trade_tick_size": 0.01, "trade_tick_value": 0.10,
    "trade_calc_mode": 4, "volume_min": 0.01, "volume_max": 50.0, "volume_step": 0.01,
}


def load_m1(path: str | Path) -> tuple[list[list[float]], list[float]]:
    """Return (m1_bars[ts,o,h,l,c,vol], spread_per_bar) from a yearly csv.gz."""
    bars: list[list[float]] = []
    spreads: list[float] = []
    with gzip.open(path, "rt") as f:
        rdr = csv.DictReader(f)
        for row in rdr:
            ts = int(datetime.strptime(row["time_utc"], "%Y-%m-%d %H:%M:%S")
                     .replace(tzinfo=timezone.utc).timestamp())
            o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
            vol = float(row.get("tick_volume") or 0.0)
            sp = float(row.get("spread_points") or 0.0) * 0.001
            sp = max(0.05, min(sp, 2.0))  # sane floor/cap for gold
            bars.append([float(ts), o, h, l, c, vol])
            spreads.append(sp)
    return bars, spreads


def input_fingerprint(bars: list[list[float]], spreads: list[float]) -> str:
    h = hashlib.sha256()
    h.update(str(len(bars)).encode())
    if bars:
        h.update(json.dumps(bars[0]).encode())
        h.update(json.dumps(bars[-1]).encode())
    h.update(json.dumps(spreads[:5]).encode())
    return h.hexdigest()[:16]


class _Bucket:
    __slots__ = ("period", "key", "o", "h", "l", "c", "v", "n")

    def __init__(self, period: int, key: int, bar: list[float]):
        self.period = period
        self.key = key
        self.o = bar[1]; self.h = bar[2]; self.l = bar[3]; self.c = bar[4]
        self.v = bar[5]; self.n = 1

    def add(self, bar: list[float]):
        self.h = max(self.h, bar[2]); self.l = min(self.l, bar[3])
        self.c = bar[4]; self.v += bar[5]; self.n += 1

    def row(self) -> list[float]:
        return [float(self.key), self.o, self.h, self.l, self.c, self.v]


@dataclass
class ReplayResult:
    trades: list[dict[str, Any]]
    summary: dict[str, Any]
    silence: dict[str, int]
    entry_features: list[dict[str, Any]]
    fingerprint: str
    engine_summary: dict[str, Any]


def replay(
    bars: list[list[float]],
    spreads: list[float],
    *,
    engine_factory: Callable[[], ChampionsPaperEngine],
    start_ts: int | None = None,
    end_ts: int | None = None,
    commission_per_lot: float = 7.0,
    path_convention: str = "direction",   # "direction" or "adverse_first"
    cap_m5: int = 120, cap_m15: int = 120, cap_h1: int = 320,
    collect_features: bool = True,
) -> ReplayResult:
    eng = engine_factory()
    m5: deque = deque(maxlen=cap_m5)
    m15: deque = deque(maxlen=cap_m15)
    h1: deque = deque(maxlen=cap_h1)
    b5 = b15 = b60 = None
    silence: dict[str, int] = {}
    features: list[dict[str, Any]] = []
    # excursion tracking per open position, keyed by engine; reset on OPEN events
    worst: dict[str, float] = {}
    best: dict[str, float] = {}
    trade_exc: dict[int, dict[str, float]] = {}   # trade_id -> {mfe_price, mae_price}

    def handle_events(events: list[dict[str, Any]]):
        for ev in events:
            if ev.get("type") == "OPEN":
                p = ev["position"]; nm = p["engine"]
                best[nm] = p["entry"]; worst[nm] = p["entry"]
            elif ev.get("type") == "CLOSE":
                t = ev["trade"]; nm = t["engine"]; entry = float(t["entry"])
                sdist = float(t.get("initial_stop_dist_price") or 0.0)
                bp = best.get(nm, entry); wp = worst.get(nm, entry)
                if t["side"] == "buy":
                    mfe = max(0.0, bp - entry); mae = max(0.0, entry - wp)
                else:
                    mfe = max(0.0, entry - bp); mae = max(0.0, wp - entry)
                trade_exc[int(t["trade_id"])] = {
                    "mfe_price": round(mfe, 4), "mae_price": round(mae, 4),
                    "mfe_r": round(mfe / sdist, 4) if sdist > 0 else None,
                    "mae_r": round(mae / sdist, 4) if sdist > 0 else None,
                    "capture_ratio": None,
                }

    def finalized(bucket: _Bucket | None, period: int, min_n: int) -> list[float] | None:
        if bucket is None or bucket.n < min_n:
            return None
        return bucket.row()

    for i, bar in enumerate(bars):
        ts = int(bar[0])
        if start_ts is not None and ts < start_ts:
            continue
        if end_ts is not None and ts >= end_ts:
            break
        sp = spreads[i]
        o, h, l, c = bar[1], bar[2], bar[3], bar[4]

        # --- simulate intra-bar ticks (bid/ask) ---
        if path_convention == "favorable_first":
            seq = [o, h, l, c] if c >= o else [o, l, h, c]
        else:  # "direction": adverse extreme first relative to bar direction
            seq = [o, l, h, c] if c >= o else [o, h, l, c]
        for k, px in enumerate(seq):
            t = ts + (10, 25, 40, 59)[k]
            evs = eng.on_tick(bid=px, ask=px + sp, ts=float(t))
            handle_events(evs)
            # track excursions for open positions
            for name, pos in eng.positions.items():
                if pos["side"] == "buy":
                    best[name] = max(best.get(name, pos["entry"]), px)
                    worst[name] = min(worst.get(name, pos["entry"]), px)
                else:
                    best[name] = min(best.get(name, pos["entry"]), px)
                    worst[name] = max(worst.get(name, pos["entry"]), px)

        # --- close M1 bar, update higher-TF buckets ---
        now = ts + 60
        k5 = ts // 300 * 300
        k15 = ts // 900 * 900
        k60 = ts // 3600 * 3600
        new_m5_closed = False
        if b5 is None:
            b5 = _Bucket(300, k5, bar); b15 = _Bucket(900, k15, bar); b60 = _Bucket(3600, k60, bar)
        else:
            if k5 != b5.key:
                row = finalized(b5, 300, 3)
                if row: m5.append(row); new_m5_closed = True
                b5 = _Bucket(300, k5, bar)
            else:
                b5.add(bar)
            if k15 != b15.key:
                row = finalized(b15, 900, 2)
                if row: m15.append(row)
                b15 = _Bucket(900, k15, bar)
            else:
                b15.add(bar)
            if k60 != b60.key:
                row = finalized(b60, 3600, 3)
                if row: h1.append(row)
                b60 = _Bucket(3600, k60, bar)
            else:
                b60.add(bar)

        # --- feed closed bars to engine only when a new M5 bar closed ---
        # (H1 closes always coincide with an M5 boundary, so this covers both;
        #  the engine is idempotent and skips unchanged bars internally.)
        if new_m5_closed and len(m5) >= 35 and len(m15) >= 25 and len(h1) >= 25:
            evs = eng.on_bars(m5_bars=list(m5), m15_bars=list(m15), h1_bars=list(h1),
                              bid=c, ask=c + sp, server_now_ts=float(now))
            handle_events(evs)
            snap = eng.last_snapshot.get("m5") or {}
            st = snap.get("status")
            if st:
                silence[st] = silence.get(st, 0) + 1
            if collect_features and st and (st.startswith("opened_") or st.startswith("armed_")):
                features.append({"ts": now, "status": st, "atr_m5": snap.get("atr_m5"),
                                 "m15_adx": snap.get("m15_adx"), "h1_adx": snap.get("h1_adx"),
                                 "utc_hour": snap.get("utc_hour")})

    # force-close any open positions at last price for accounting
    if bars:
        last = bars[min(len(bars) - 1, i)]; sp = spreads[min(len(spreads) - 1, i)]
        for name in list(eng.positions.keys()):
            pos = eng.positions[name]
            ex = last[4] if pos["side"] == "buy" else last[4] + sp
            rec = eng._close_position(engine=name, exit_px=ex, ts=float(last[0] + 60), reason="replay_end")
            handle_events([{"type": "CLOSE", "trade": rec}])

    trades = []
    for t in eng.closed_trades:
        risk = float(t.get("initial_risk_usd") or 0.0)
        net = float(t["net_pnl_usd"])
        comm = commission_per_lot * float(t["volume"])
        net_after = round(net - comm, 4)
        r = round(net / risk, 4) if risk > 0 else None
        r_after = round(net_after / risk, 4) if risk > 0 else None
        exc = trade_exc.get(int(t["trade_id"]), {})
        mfe_r = exc.get("mfe_r")
        capture = None
        if mfe_r and mfe_r > 0 and r is not None and r > 0:
            capture = round(r / mfe_r, 4)
        trades.append({**t, "commission_usd": round(comm, 4),
                       "net_after_cost_usd": net_after, "r_multiple": r,
                       "r_after_cost": r_after,
                       "mfe_r": mfe_r, "mae_r": exc.get("mae_r"),
                       "mfe_price": exc.get("mfe_price"), "mae_price": exc.get("mae_price"),
                       "capture_ratio": capture})

    summ = _summarize(trades, eng)
    return ReplayResult(trades=trades, summary=summ, silence=silence,
                        entry_features=features,
                        fingerprint=input_fingerprint(bars, spreads),
                        engine_summary=eng.summary(bid=bars[-1][4] if bars else 0,
                                                   ask=(bars[-1][4] + spreads[-1]) if bars else 0))


def _summarize(trades: list[dict[str, Any]], eng: ChampionsPaperEngine) -> dict[str, Any]:
    if not trades:
        return {"trades": 0}
    pnls = [t["net_pnl_usd"] for t in trades]
    after = [t["net_after_cost_usd"] for t in trades]
    rs = [t["r_multiple"] for t in trades if t["r_multiple"] is not None]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp = sum(wins); gl = abs(sum(losses))
    pf = round(gp / gl, 3) if gl > 0 else (99.0 if gp > 0 else None)
    # equity curve / drawdown on after-cost
    eq = 0.0; peak = 0.0; dd = 0.0
    for p in after:
        eq += p; peak = max(peak, eq); dd = max(dd, peak - eq)
    # concentration: share of gross profit from top-k trades
    sorted_w = sorted(wins, reverse=True)
    top5 = round(sum(sorted_w[:5]) / gp, 3) if gp > 0 else None
    top10 = round(sum(sorted_w[:10]) / gp, 3) if gp > 0 else None
    by_engine: dict[str, Any] = {}
    by_reason: dict[str, Any] = {}
    for t in trades:
        for key, bucket in (("engine", by_engine), ("exit_reason", by_reason)):
            b = by_reason if key == "exit_reason" else by_engine
            d = b.setdefault(t[key], {"n": 0, "net": 0.0, "wins": 0})
            d["n"] += 1; d["net"] = round(d["net"] + t["net_after_cost_usd"], 2)
            d["wins"] += 1 if t["net_pnl_usd"] > 0 else 0
    # excursion anatomy (audit-style): never-green vs movers, capture, giveback
    mfes = [t["mfe_r"] for t in trades if t.get("mfe_r") is not None]
    never_green = [t for t in trades if (t.get("mfe_r") or 0) <= 0.10]
    movers = [t for t in trades if (t.get("mfe_r") or 0) >= 0.80]
    win_mfe = [t["mfe_r"] for t in trades if t["net_pnl_usd"] > 0 and t.get("mfe_r") is not None]
    loss_mfe = [t["mfe_r"] for t in trades if t["net_pnl_usd"] <= 0 and t.get("mfe_r") is not None]
    caps = [t["capture_ratio"] for t in trades if t.get("capture_ratio") is not None]
    def _med(x):
        if not x: return None
        s = sorted(x); n = len(s)
        return round(s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2, 4)
    return {
        "trades": len(trades),
        "never_green_n": len(never_green),
        "never_green_net_after": round(sum(t["net_after_cost_usd"] for t in never_green), 2),
        "movers_n": len(movers),
        "movers_net_after": round(sum(t["net_after_cost_usd"] for t in movers), 2),
        "median_mfe_r_winners": _med(win_mfe),
        "median_mfe_r_losers": _med(loss_mfe),
        "median_capture_ratio": _med(caps),
        "win_rate_pct": round(100.0 * len(wins) / len(trades), 2),
        "net_usd": round(sum(pnls), 2),
        "net_after_cost_usd": round(sum(after), 2),
        "pf": pf,
        "expectancy_r": round(sum(rs) / len(rs), 4) if rs else None,
        "avg_win_usd": round(gp / len(wins), 2) if wins else 0.0,
        "avg_loss_usd": round(-gl / len(losses), 2) if losses else 0.0,
        "max_dd_usd_after": round(dd, 2),
        "top5_share_of_gross_profit": top5,
        "top10_share_of_gross_profit": top10,
        "by_engine": by_engine,
        "by_exit_reason": by_reason,
        "final_equity_usd": eng.current_equity_usd(),
    }
