#!/usr/bin/env python3
"""آزمون آفلاینِ بی‌طرفِ سبک «سوار شدن روی موج شتاب‌دار M1 / تیک ثانیه‌ای».

ONLY READS `s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl`. No MT5, no network, no orders,
nothing written outside the optional --json path. ORDERS=0.

سبک کاربر که این آزمون اندازه می‌گیرد:
  * ورود فقط وقتی شتاب در جهت موج هست (نیمهٔ دوم پنجره سریع‌تر از نیمهٔ اول).
  * تا وقتی موج ادامه دارد موقعیت باز می‌ماند (خروج روی مرگ موج یا هدف/استاپ).
  * هدف کوچک: ۱ تا ۲ دلار هم قبول است.
  * هنگام شتاب زیاد چند معاملهٔ هم‌زمان روی همان نماد مجاز است.
  * وقتی شتاب نیست، هیچ معامله‌ای نمی‌شود، حتی ساعت‌ها.

چرا این اسکریپت و نه `daytrade_tick_accel_paper.py`؟
  آن موتور پنجره را بر اساس *تعداد* tick نصف می‌کند (`len(mids)//2`). با ورود
  نامنظم tick یا poller 250ms، نیمهٔ اول ممکن است ۲ ثانیه و نیمهٔ دوم ۰.۳ ثانیه
  باشد. نتیجه: یک حرکت *خطی* (بدون شتاب) «شتاب» خوانده می‌شود و یک شتاب واقعی
  ممکن است رد شود. اینجا تقسیم پنجره بر اساس *زمان* است و سرعت هر نیمه صریحاً
  محاسبه می‌شود.

Usage:
    python3 scripts/audit_owner_tick_wave.py --logs-dir ~/trade-mcp-live/logs \
        --symbol XAUUSD_i --day 2026-12-02
    python3 scripts/audit_owner_tick_wave.py --logs-dir logs --symbol XAUUSD_i \
        --day 2026-12-02 --targets 1 2 --max-positions 6 --json /tmp/wave.json

Exit code 2 = ورودی نامعتبر یا هیچ quote قابل‌استفاده (نه «صفر معامله = موفقیت»).
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------- input


def load_ticks(path: Path) -> tuple[list[tuple[float, float, float]], dict]:
    """Return ([(ts, bid, ask)], meta). Only complete lines; prices validated."""
    rows: list[tuple[float, float, float]] = []
    meta = {"file": str(path), "lines": 0, "skipped": 0, "non_monotonic": 0}
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.endswith("\n"):
                meta["skipped"] += 1
                break  # half-written last line: never read it
            meta["lines"] += 1
            try:
                r = json.loads(line)
                ts = float(r["ts"])
                bid = float(r["bid"])
                ask = float(r["ask"])
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                meta["skipped"] += 1
                continue
            if not all(map(math.isfinite, (ts, bid, ask))):
                meta["skipped"] += 1
                continue
            if ts <= 0 or bid <= 0 or ask <= 0 or ask < bid:
                meta["skipped"] += 1
                continue
            rows.append((ts, bid, ask))
    # Sort defensively: the recorder writes in order, but a rotated/merged file
    # may not. Counting a row as unusable would silently shrink the sample.
    for a, b in zip(rows, rows[1:]):
        if b[0] < a[0]:
            meta["non_monotonic"] += 1
    rows.sort(key=lambda x: x[0])
    return rows, meta


# ---------------------------------------------------------------- engine


@dataclass
class Config:
    window: float = 2.5            # seconds of history in the burst window
    min_span: float = 1.8          # the window must actually cover this long
    min_quotes: int = 6            # and hold at least this many quotes
    min_burst: float = 0.60        # total $ move required (>= ~1.5 x spread)
    accel_mult: float = 1.25       # second-half speed / first-half speed minimum (must be >1)
    max_spread: float = 0.60       # refuse to enter above this spread ($)
    latency: float = 0.25          # fill this many seconds after the decision
    lot: float = 0.01
    usd_per_unit_per_lot: float = 100.0
    fee_per_lot: float = 0.0       # round trip, $ per 1.0 lot, on top of spread
    slip: float = 0.0              # extra price applied against the fill
    target_usd: float = 1.00
    stop_usd: float = 1.00
    max_hold: float = 120.0        # wave-timeout, not a profit taker
    cooldown: float = 3.0          # seconds after a close before a new entry
    max_positions: int = 1
    # wave-death exit: close when 2s velocity decays below this fraction of the
    # in-trade peak velocity while the trade is in profit
    decel_ratio: float = 0.30
    decel_confirm: int = 3         # consecutive quotes
    decel_min_profit: float = 0.0  # only fire while net > this


@dataclass
class Position:
    side: int                      # +1 buy, -1 sell
    entry: float
    opened: float
    peak_net: float
    peak_vel: float
    decel_count: int = 0
    trigger_vel: float = 0.0


@dataclass
class Result:
    trades: list[dict] = field(default_factory=list)
    censored: list[dict] = field(default_factory=list)
    refused: dict[str, int] = field(default_factory=dict)
    bursts: int = 0

    def refuse(self, reason: str) -> None:
        self.refused[reason] = self.refused.get(reason, 0) + 1


def dollars(price_move: float, cfg: Config) -> float:
    """$ for a price move at the configured lot. Spread is already in the price."""
    return price_move * cfg.lot * cfg.usd_per_unit_per_lot


def run(rows: list[tuple[float, float, float]], cfg: Config) -> Result:
    res = Result()
    if not rows:
        return res
    mid_at = [0.5 * (b + a) for _, b, a in rows]
    times = [t for t, _, _ in rows]
    n = len(rows)

    open_pos: list[dict] = []
    last_close_ts = -math.inf
    pending: list[dict] = []
    i = 0

    # pointer to the first quote inside the window
    lo = 0
    while i < n:
        ts, bid, ask = rows[i]
        mid = mid_at[i]
        spread = ask - bid

        # 1) fills scheduled by latency
        still_pending = []
        for p in pending:
            if ts >= p["fill_at"]:
                entry = (ask if p["side"] > 0 else bid) + p["side"] * cfg.slip
                open_pos.append({
                    "side": p["side"], "entry": entry, "opened": ts,
                    "peak_net": -spread * cfg.lot * cfg.usd_per_unit_per_lot,
                    "peak_vel": p["vel"], "decel_count": 0,
                    "trigger_vel": p["vel"], "entry_spread": spread,
                })
            else:
                still_pending.append(p)
        pending = still_pending

        # 2) manage open positions on this quote
        survivors = []
        for pos in open_pos:
            s = pos["side"]
            mark = bid if s > 0 else ask
            move = (mark - pos["entry"]) * s
            # fee_per_lot is a ROUND-TRIP cost quoted per 1.0 lot; scale to our lot
            net = dollars(move, cfg) - cfg.fee_per_lot * cfg.lot
            if net > pos["peak_net"]:
                pos["peak_net"] = net

            reason = None
            if net >= cfg.target_usd:
                reason = "target"
            elif net <= -cfg.stop_usd:
                reason = "stop"
            elif ts - pos["opened"] >= cfg.max_hold:
                reason = "wave_timeout"
            else:
                vel = velocity(times, mid_at, lo, i, cfg.window / 2.0) * s
                if vel > pos["peak_vel"]:
                    pos["peak_vel"] = vel
                decaying = pos["peak_vel"] > 0 and vel <= pos["peak_vel"] * cfg.decel_ratio
                if decaying and net > cfg.decel_min_profit:
                    pos["decel_count"] += 1
                else:
                    pos["decel_count"] = 0
                if pos["decel_count"] >= cfg.decel_confirm:
                    reason = "wave_death"
            if reason:
                res.trades.append({
                    "side": "buy" if s > 0 else "sell",
                    "opened": round(pos["opened"], 3),
                    "closed": round(ts, 3),
                    "hold_sec": round(ts - pos["opened"], 2),
                    "entry": round(pos["entry"], 3),
                    "exit": round(mark, 3),
                    "entry_spread": round(pos["entry_spread"], 3),
                    "peak_net": round(pos["peak_net"], 3),
                    "net_usd": round(net, 3),
                    "reason": reason,
                })
                last_close_ts = ts
            else:
                survivors.append(pos)
        open_pos = survivors

        # 3) can we open a new wave position here?
        can_open = (
            len(open_pos) + len(pending) < cfg.max_positions
            and ts >= last_close_ts + cfg.cooldown
        )
        if can_open:
            sig = detect_burst(times, mid_at, lo, i, cfg, spread)
            if sig is not None:
                side, vel, total = sig
                res.bursts += 1
                pending.append({
                    "side": side, "fill_at": ts + cfg.latency, "vel": vel,
                    "total": total,
                })
            elif spread > cfg.max_spread:
                res.refuse("spread")

        # advance window pointer
        while lo < i and times[i] - times[lo] > cfg.window:
            lo += 1
        i += 1

    # Positions still open at the last quote are CENSORED, never counted as a
    # win or a loss: we do not know how they would have ended.
    ts, bid, ask = rows[-1]
    for pos in open_pos:
        s_ = pos["side"]
        mark = bid if s_ > 0 else ask
        res.censored.append({
            "side": "buy" if s_ > 0 else "sell",
            "opened": round(pos["opened"], 3),
            "last_quote": round(ts, 3),
            "entry": round(pos["entry"], 3),
            "mark": round(mark, 3),
            "mark_usd": round(dollars((mark - pos["entry"]) * s_, cfg)
                              - cfg.fee_per_lot * cfg.lot, 3),
            "reason": "end_of_data",
        })
    return res


def velocity(times: list[float], mids: list[float], lo: int, hi: int, span: float) -> float:
    """Signed $/s over the last `span` seconds ending at index hi (0 if thin)."""
    if hi <= lo:
        return 0.0
    target = mids[hi]
    t0 = times[hi] - span
    j = hi
    while j > lo and times[j] > t0:
        j -= 1
    if times[j] > t0 and j == lo:
        # window not covered yet
        if times[hi] - times[lo] < span * 0.75:
            return 0.0
    depth = times[hi] - times[j]
    if depth <= 0:
        return 0.0
    return (target - mids[j]) / depth


def detect_burst(times, mids, lo, hi, cfg: Config, spread: float):
    """Time-split acceleration test. Returns (side, velocity, total_move) or None."""
    if hi <= lo:
        return None
    span = times[hi] - times[lo]
    if span < cfg.min_span or (hi - lo + 1) < cfg.min_quotes:
        return None
    if spread > cfg.max_spread:
        return None
    half = cfg.window / 2.0
    mid_t = times[hi] - half
    k = hi
    while k > lo and times[k] > mid_t:
        k -= 1
    if times[k] > mid_t:
        return None                      # first half not covered
    if times[hi] - times[k] < half * 0.6 or times[k] - times[lo] < half * 0.6:
        return None                      # both halves must be real
    v1 = (mids[k] - mids[lo]) / max(times[k] - times[lo], 1e-9)
    v2 = (mids[hi] - mids[k]) / max(times[hi] - times[k], 1e-9)
    total = mids[hi] - mids[lo]
    if abs(total) < cfg.min_burst:
        return None
    if v1 * v2 <= 0:
        return None                      # halves disagree -> chop, not a wave
    if abs(v2) < cfg.accel_mult * abs(v1):
        return None                      # not accelerating
    return (1 if total > 0 else -1), v2, total


# ---------------------------------------------------------------- report


def summarise(trades: list[dict], cfg: Config, censored: list[dict] | None = None) -> dict:
    pnls = [t["net_usd"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp, gl = sum(wins), abs(sum(losses))
    eq = peak = dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {
        "trades": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(pnls), 1) if pnls else 0.0,
        "net_usd": round(sum(pnls), 2),
        "gross_win_usd": round(gp, 2),
        "gross_loss_usd": round(-gl, 2),
        "pf": round(gp / gl, 3) if gl > 0 else None,
        "avg_win": round(statistics.mean(wins), 2) if wins else 0.0,
        "avg_loss": round(statistics.mean(losses), 2) if losses else 0.0,
        "max_dd_usd": round(dd, 2),
        "median_hold_sec": round(statistics.median([t["hold_sec"] for t in trades]), 1) if trades else 0.0,
        "exits": {r: sum(1 for t in trades if t["reason"] == r)
                  for r in {t["reason"] for t in trades}},
        "censored_open_at_end": len(censored or []),
        "censored_mark_usd": round(sum(c["mark_usd"] for c in (censored or [])), 3),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", required=True)
    p.add_argument("--symbol", required=True)
    p.add_argument("--day", required=True, help="YYYYMMDD, as in the file name")
    p.add_argument("--targets", nargs="+", type=float, default=[1.0, 2.0])
    p.add_argument("--window", type=float, default=2.5)
    p.add_argument("--min-burst", type=float, default=0.60)
    p.add_argument("--accel-mult", type=float, default=1.25)
    p.add_argument("--max-spread", type=float, default=0.60)
    p.add_argument("--latency", type=float, default=0.25)
    p.add_argument("--lot", type=float, default=0.01)
    p.add_argument("--usd-per-unit", type=float, default=100.0)
    p.add_argument("--fee-per-lot", type=float, default=0.0)
    p.add_argument("--slip", type=float, default=0.0)
    p.add_argument("--stop", type=float, default=1.0)
    p.add_argument("--max-hold", type=float, default=120.0)
    p.add_argument("--max-positions", type=int, default=1)
    p.add_argument("--json", default="")
    a = p.parse_args(argv)

    path = Path(a.logs_dir).expanduser() / f"s1_ticks_{a.symbol}_{a.day}.jsonl"
    if not path.is_file():
        print(f"ERROR: not found: {path}", file=sys.stderr)
        return 2
    rows, meta = load_ticks(path)
    if not rows:
        print("ERROR: no usable quotes", file=sys.stderr)
        return 2

    span_h = (rows[-1][0] - rows[0][0]) / 3600.0
    spreads = [ask - bid for _, bid, ask in rows]
    print(f"file      : {meta['file']}")
    print(f"quotes    : {len(rows):,} usable / {meta['lines']:,} lines "
          f"(skipped {meta['skipped']}, non-monotonic {meta['non_monotonic']})")
    print(f"period    : {datetime.fromtimestamp(rows[0][0], timezone.utc):%Y-%m-%d %H:%M:%S} .. "
          f"{datetime.fromtimestamp(rows[-1][0], timezone.utc):%H:%M:%S} UTC  ({span_h:.1f} h)")
    print(f"spread    : mean {statistics.mean(spreads):.3f}  median {statistics.median(spreads):.3f}  "
          f"p95 {sorted(spreads)[int(0.95*len(spreads))-1]:.3f}  max {max(spreads):.3f}")
    print(f"clock     : ts is treated as a monotonic label; no UTC conversion is assumed.")
    print()

    out = {"file": str(path), "symbol": a.symbol, "day": a.day,
           "quotes": len(rows), "spread_mean": round(statistics.mean(spreads), 4),
           "spread_median": round(statistics.median(spreads), 4), "variants": {}}

    header = f"{'target':>7} {'pos':>4} {'trades':>7} {'W/L':>9} {'win%':>6} " \
             f"{'net$':>9} {'PF':>6} {'avgW':>7} {'avgL':>7} {'DD$':>7} {'hold s':>7} {'cens':>5}"
    print(header)
    print("-" * len(header))
    for target in a.targets:
        for npos in (1, a.max_positions):
            cfg = Config(
                window=a.window, min_burst=a.min_burst, accel_mult=a.accel_mult,
                max_spread=a.max_spread, latency=a.latency, lot=a.lot,
                usd_per_unit_per_lot=a.usd_per_unit, fee_per_lot=a.fee_per_lot,
                slip=a.slip, target_usd=target, stop_usd=a.stop,
                max_hold=a.max_hold, max_positions=npos,
            )
            res = run(rows, cfg)
            s = summarise(res.trades, cfg, res.censored)
            s["bursts_detected"] = res.bursts
            s["refused"] = res.refused
            out["variants"][f"target{target:g}_pos{npos}"] = s
            print(f"{target:>7.2f} {npos:>4} {s['trades']:>7} "
                  f"{str(s['wins'])+'/'+str(s['losses']):>9} {s['win_rate_pct']:>6.1f} "
                  f"{s['net_usd']:>9.2f} {str(s['pf']):>6} {s['avg_win']:>7.2f} "
                  f"{s['avg_loss']:>7.2f} {s['max_dd_usd']:>7.2f} {s['median_hold_sec']:>7.1f} "
                  f"{s['censored_open_at_end']:>5}")

    # cost decomposition on the most permissive variant, for honesty
    key = f"target{max(a.targets):g}_pos{a.max_positions}"
    v = out["variants"].get(key)
    if v and v["trades"]:
        spread_paid = out["spread_median"] * a.lot * a.usd_per_unit * v["trades"]
        print()
        print(f"note: median spread {out['spread_median']:.3f} x {a.lot} lot x "
              f"${a.usd_per_unit:g} = ${out['spread_median']*a.lot*a.usd_per_unit:.3f} "
              f"paid per round trip; over {v['trades']} trades that is "
              f"${spread_paid:.2f} of friction already inside net$.")
        print("exits by reason:", v["exits"])
        print("signals refused by spread:", v["refused"].get("spread", 0))

    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(f"\njson -> {a.json}")
    print("\nاین آزمون فقط خواندن است. هیچ سفارشی نمی‌فرستد. "
          "صفر معامله اثبات سوددهی نیست؛ منفی بودن هم به‌تنهایی رد سبک نیست — "
          "به spread و طول پنجره نگاه کن.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
