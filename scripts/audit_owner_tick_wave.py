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
import glob
import gzip
import json
import math
import re
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------- input


def _open_text(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("r", encoding="utf-8", errors="replace")


def load_ticks(path: Path, *, start: float = -math.inf,
               end: float = math.inf) -> tuple[list[tuple[float, float, float]], dict]:
    """Return ([(ts, bid, ask)], meta). Only complete lines; prices validated.

    ``start``/``end`` bound the window (epoch seconds). Rows outside it are
    dropped *after* validation so the counters still describe the file.
    """
    rows: list[tuple[float, float, float]] = []
    meta = {"file": str(path), "lines": 0, "skipped": 0, "non_monotonic": 0,
            "out_of_window": 0}
    with _open_text(path) as fh:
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
            if ts < start or ts > end:
                meta["out_of_window"] += 1
                continue
            rows.append((ts, bid, ask))
    # Sort defensively: the recorder writes in order, but a rotated/merged file
    # may not. Counting a row as unusable would silently shrink the sample.
    for a, b in zip(rows, rows[1:]):
        if b[0] < a[0]:
            meta["non_monotonic"] += 1
    rows.sort(key=lambda x: x[0])
    return rows, meta


def symbols_in(logs_dir: str) -> list[str]:
    """Every symbol that has at least one tick file in the tree, sorted."""
    p = Path(logs_dir).expanduser()
    if not p.is_dir():
        return []
    found = set()
    for q in list(p.glob("s1_ticks_*.jsonl")) + list(p.glob("s1_ticks_*.jsonl.gz")):
        name = q.name
        tail = name.split("s1_ticks_", 1)[-1]
        # s1_ticks_<symbol>_<day>.jsonl[.gz] -- symbol may contain '_'
        parts = tail.split("_")
        if len(parts) >= 2 and parts[-1][:8].isdigit():
            found.add("_".join(parts[:-1]))
    return sorted(found)


def expand_inputs(logs_dir: str, symbol: str, days: list[str]) -> list[Path]:
    """Resolve (--logs-dir, --symbol, --days) into concrete tick files.

    Rules, in order:
      1. if --logs-dir is itself a .jsonl/.jsonl.gz file, use it as-is;
      2. otherwise look for s1_ticks_<symbol>_<day>.jsonl[.gz] per requested day;
      3. if that name does not exist, glob s1_ticks_<symbol>_*.jsonl[.gz] and
         prefer exact substring matches on the day.
    A missing file is NOT silently skipped: the caller gets an empty list and
    exits 2. "zero trades because the file was absent" is the most common way
    an audit lies.
    """
    p = Path(logs_dir).expanduser()
    if p.is_file():
        return [p]
    if not p.is_dir():
        return []
    out: list[Path] = []
    for day in days:
        d = day.replace("-", "")
        for pat in (f"s1_ticks_{symbol}_{d}.jsonl", f"s1_ticks_{symbol}_{d}.jsonl.gz"):
            cand = p / pat
            if cand.is_file():
                out.append(cand)
                break
        else:
            hits = sorted(
                q for pat in (f"s1_ticks_{symbol}_*.jsonl", f"s1_ticks_{symbol}_*.jsonl.gz")
                for q in p.glob(pat)
                if d in q.name and q.is_file()
            )
            out.extend(hits)
    # de-duplicate while keeping order
    seen, uniq = set(), []
    for q in out:
        r = q.resolve()
        if r not in seen:
            seen.add(r)
            uniq.append(q)
    return uniq


# ---------------------------------------------------------------- engine


@dataclass
class Config:
    window: float = 2.5            # seconds of history in the burst window
    min_span: float = 1.8          # the window must actually cover this long
    min_quotes: int = 6            # and hold at least this many quotes
    min_burst: float = 0.60        # total $ move required (>= ~1.5 x spread)
    # A fixed $ threshold is not portable: 0.60 is 1.4 spreads on gold (0.42)
    # but 46 spreads on AUDJPY (0.013), so the same rule fires 21k times on one
    # symbol and zero times on the other. When > 0 this OVERRIDES min_burst and
    # the requirement is expressed in the symbol's own spread -- the only unit
    # that means the same thing everywhere.
    min_burst_spreads: float = 0.0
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
    # The wave-death exit can be told to arm only once the trade has banked a
    # minimum. Below that, the position is left to the target/stop/timeout.
    # 0 = never arm, i.e. the old behaviour.
    decel_arm_at: float = 0.0
    # A recorded tape can have 10-30s holes where the recorder was asleep. An
    # acceleration measured ACROSS such a hole is not an acceleration we could
    # have traded. Refuse any window whose largest internal gap exceeds this.
    # 0 = off (use only if you know the feed is continuous).
    max_gap: float = 2.0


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
    reject: dict[str, int] = field(default_factory=dict)
    bursts: int = 0
    quotes: int = 0

    def why(self, reason: str) -> None:
        self.reject[reason] = self.reject.get(reason, 0) + 1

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
        res.quotes += 1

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
                if decaying and net >= cfg.decel_min_profit:
                    pos["decel_count"] += 1
                else:
                    pos["decel_count"] = 0
                if (pos["decel_count"] >= cfg.decel_confirm
                        and net >= cfg.decel_arm_at):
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
            sig = detect_burst(times, mid_at, lo, i, cfg, spread, res.reject)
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


def detect_burst(times, mids, lo, hi, cfg: Config, spread: float,
                 reject: dict[str, int] | None = None):
    """Time-split acceleration test. Returns (side, velocity, total_move) or None.

    ``reject`` (optional) is a counter dict that explains refusals, so a
    "0 trades" result can be told apart from "the window never filled up".
    """
    def no(why: str):
        if reject is not None:
            reject[why] = reject.get(why, 0) + 1
        return None

    if hi <= lo:
        return no("thin")
    span = times[hi] - times[lo]
    if span < cfg.min_span or (hi - lo + 1) < cfg.min_quotes:
        return no("thin")
    if spread > cfg.max_spread:
        return no("spread")
    if cfg.max_gap > 0.0:
        worst = 0.0
        for a, b in zip(times[lo:hi], times[lo + 1:hi + 1]):
            if b - a > worst:
                worst = b - a
        if worst > cfg.max_gap:
            return no("gap_in_window")
    half = cfg.window / 2.0
    mid_t = times[hi] - half
    k = hi
    while k > lo and times[k] > mid_t:
        k -= 1
    if times[k] > mid_t:
        return no("thin")
    if times[hi] - times[k] < half * 0.6 or times[k] - times[lo] < half * 0.6:
        return no("thin")
    v1 = (mids[k] - mids[lo]) / max(times[k] - times[lo], 1e-9)
    v2 = (mids[hi] - mids[k]) / max(times[hi] - times[k], 1e-9)
    total = mids[hi] - mids[lo]
    bar = cfg.min_burst
    if cfg.min_burst_spreads > 0.0 and spread > 0.0:
        bar = cfg.min_burst_spreads * spread
    if abs(total) < bar:
        return no("move_too_small")
    if v1 * v2 <= 0:
        return no("direction_flip")
    if abs(v2) < cfg.accel_mult * abs(v1):
        return no("not_accelerating")
    return (1 if total > 0 else -1), v2, total


# ---------------------------------------------------------------- journal A/B


def load_journal(path: Path) -> list[dict]:
    """Read an engine journal. Rows without a usable closed time are dropped.

    A half-written last line is normal (the engine appends live); a torn line in
    the middle is not. Count them so a "0 matched" answer cannot hide them.
    """
    rows: list[dict] = []
    if not path.is_file():
        return rows
    bad = 0
    with _open_text(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if isinstance(r, dict) and journal_time(r) is not None:
                rows.append(r)
            else:
                bad += 1
    if bad:
        print(f"note      : {bad:,} journal lines were unreadable or had no closed "
              f"time and were skipped ({path.name}).")
    return rows


def journal_time(r: dict) -> float | None:
    raw = r.get("closed_at") or r.get("closed") or r.get("closed_utc")
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    raw_s = str(raw).strip()
    # real journals write "2026-11-26T17:35:50.123456+00:00" or "...Z"; strptime
    # with a fixed format silently returns None for both -> every row dropped.
    try:
        dt = datetime.fromisoformat(raw_s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    txt = raw_s.replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(txt, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def engine_pnl(rows: list[dict], symbol: str, lo: float, hi: float) -> dict:
    """Engine realised P&L on the same symbol inside the same label window."""
    want = {symbol, symbol.replace("_i", ""), symbol + ".r"}
    picked = []
    for r in rows:
        if str(r.get("symbol") or r.get("ticker") or "") not in want:
            continue
        t = journal_time(r)
        if t is None or not (lo <= t <= hi):
            continue
        picked.append(r)
    pnl = 0.0
    for r in picked:
        v = r.get("net_pnl_usd", r.get("net_pnl", r.get("pnl")))
        try:
            pnl += float(v) if v is not None else 0.0
        except (TypeError, ValueError):
            continue
    return {"symbol": symbol, "journal_rows": len(rows),
            "matched": len(picked), "net_pnl_usd": round(pnl, 2)}


def compare_block(out: dict, rows: list[dict], symbol: str,
                  lo: float, hi: float) -> None:
    eng = engine_pnl(rows, symbol, lo, hi)
    print()
    print(f"engine vs style, {symbol}, same window "
          f"({datetime.fromtimestamp(lo, timezone.utc):%Y-%m-%d %H:%M} .. "
          f"{datetime.fromtimestamp(hi, timezone.utc):%H:%M} label time):")
    if not rows:
        print("  no readable journal rows found - nothing to compare. Check the path.")
        return
    if eng["matched"] == 0:
        print(f"  the engine closed 0 {symbol} trades in this window "
              f"(of {eng['journal_rows']:,} journal rows).")
        print("  That means the live engine was flat here, not that it lost.")
        return
    style = out["variants"].get("target1_pos1", {}).get("net_usd")
    print(f"  live engine : {eng['matched']:4d} trades   net {eng['net_pnl_usd']:+9.2f}$")
    if style is None:
        print("  this style  :       (add --targets 1 to print the 1$ row)")
    else:
        print(f"  this style  :          net {style:+9.2f}$ (target 1$, 1 position)")
    print("  -> read the trade counts before the dollars: 3 trades and 300 trades "
          "are not a contest.")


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



# ---------------------------------------------------------------- inspect


JOURNAL_CANDIDATES = (
    "gold_demo_v5_trades.jsonl",
    "multi_symbol_aw_v5_trades.jsonl",
    "champions_paper_trades.jsonl",
    "all_weather_paper_trades.jsonl",
    "all_weather_paper_trades_r2x.jsonl",
    "all_weather_paper_trades_varlot.jsonl",
)
# stop_geometry needs BOTH the stop as placed and the ATR at entry.
NEEDED_FOR_STOP_GEOMETRY = ("stop_initial", "atr_at_entry", "peak_favorable")


def _peek_line(f) -> dict | None:
    for line in f:
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            return r
    return None


def _newest(paths: list[Path]) -> Path | None:
    """Newest by file name date first, then mtime. Never mixes two roots."""
    best, best_key = None, None
    for p in paths:
        m = re.search(r"_(\d{8})\.jsonl", p.name)
        key = (m.group(1) if m else "", p.stat().st_mtime)
        if best_key is None or key > best_key:
            best, best_key = p, key
    return best


def inspect(logs_dir: str, symbol: str) -> int:
    """Report which journal a replay can actually be validated against.

    Answer one question only: for each journal file, how many closed trades
    carry every field the stop-geometry test needs, and what does the rest of
    the file use instead. A journal with 2% coverage is not "weak evidence",
    it is unusable for that test, and this prints that verdict explicitly.
    """
    root = Path(logs_dir).expanduser()
    if not root.is_dir():
        print(f"ERROR: not a directory: {root}", file=sys.stderr)
        return 2
    journals = [root / n for n in JOURNAL_CANDIDATES if (root / n).is_file()]
    journals += sorted(p for p in root.glob("*_trades.jsonl") if p not in journals)
    ticks = sorted(root.glob(f"s1_ticks_{symbol}_*.jsonl"))

    print("=" * 86)
    print(f"journal inspection  root={root}  symbol={symbol}")
    print("=" * 86)
    if not journals:
        print("  no *_trades.jsonl in this root")
    best: tuple[str, int, int] | None = None
    for j in journals:
        with j.open("r", encoding="utf-8", errors="replace") as f:
            first = _peek_line(f)
        if first is None:
            print(f"\n  {j.name}: unreadable / empty")
            continue
        n = 0
        have = dict.fromkeys(NEEDED_FOR_STOP_GEOMETRY, 0)
        syms: dict[str, int] = {}
        engines: dict[str, int] = {}
        with j.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.endswith("\n"):
                    break
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict):
                    continue
                n += 1
                for k in have:
                    if r.get(k) is not None:
                        have[k] += 1
                s_ = str(r.get("symbol") or "?")
                syms[s_] = syms.get(s_, 0) + 1
                e_ = str(r.get("engine") or r.get("engine_label") or r.get("regime") or "?")
                engines[e_] = engines.get(e_, 0) + 1
        cov = {k: (100.0 * v / n if n else 0.0) for k, v in have.items()}
        complete = min(have.values())
        verdict = ("USABLE for stop geometry" if complete and complete == n
                   else f"PARTIAL: {complete:,}/{n:,} rows have all three")
        print(f"\n  {j.name}")
        print(f"    rows: {n:,}   size: {j.stat().st_size/1e6:.2f} MB   verdict: {verdict}")
        for k in NEEDED_FOR_STOP_GEOMETRY:
            print(f"      {k:16s} {cov[k]:6.1f}%   ({have[k]:,})")
        if cov["stop_initial"] < 99.0:
            alts = [x for x in first if "stop" in x.lower()]
            print(f"    stop_initial is missing in {100-cov['stop_initial']:.1f}% of rows.")
            print(f"    stop-like keys present in the newest rows: {alts}")
            print("    -> stop_geometry_test would need stop_initial; without it the")
            print("       stop width of those rows cannot be reconstructed. Do NOT read")
            print("       a partial subset (2%) as the whole book.")
        if len(syms) > 1:
            top = sorted(syms.items(), key=lambda kv: -kv[1])[:5]
            print(f"    symbols: " + ", ".join(f"{k}({v})" for k, v in top))
        if len(engines) > 1:
            top = sorted(engines.items(), key=lambda kv: -kv[1])[:4]
            print(f"    engines: " + ", ".join(f"{k}({v})" for k, v in top))
        if complete > (best[1] if best else -1):
            best = (j.name, complete, n)

    print("\n" + "-" * 86)
    if best and best[1] > 0:
        print(f"BEST SOURCE: {best[0]}  ({best[1]:,}/{best[2]:,} rows complete)")
        pct = 100.0 * best[1] / max(best[2], 1)
        if best[1] < 30 or pct < 50.0:
            print(f"  NOT USABLE for stop-width work yet: {best[1]} clean rows "
                  f"({pct:.1f}% of the file).")
            print("  A stop-width comparison needs >=30 rows with stop_initial on both")
            print("  sides of the change; a 2% subset describes the subset, not the book.")
            print("  Let the current period accumulate, then re-run --inspect.")
    else:
        print("BEST SOURCE: none — no journal on this root has stop_initial+atr_at_entry+peak_favorable.")
        print("  Before any stop-width conclusion: restart the live driver on code that")
        print("  writes stop_initial (commit ef1d7c3 or newer) and let it accumulate rows.")
    print("\n  tick files available for replay in this root:", len(ticks))
    by_day: dict[str, int] = {}
    for t in ticks:
        m = re.search(r"_(\d{8})\.jsonl", t.name)
        if m:
            by_day[m.group(1)] = by_day.get(m.group(1), 0) + 1
    for day in sorted(by_day):
        print(f"    {day}: {by_day[day]} file(s)")
    print("\n  A replay can only VALIDATE a strategy against a journal on the same")
    print("  days. Tick days without journal rows are for discovery, not validation.")
    return 0

def _session_start(ts: float, sess: str) -> float:
    """Bucket start for a ts label in the given session (UTC naive, label basis)."""
    dt = datetime.fromtimestamp(ts, timezone.utc)
    if sess == "day":
        return datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc).timestamp()
    if sess == "hour":
        return dt.replace(minute=0, second=0, microsecond=0).timestamp()
    raise ValueError(sess)


def split_sessions(rows, sess: str):
    """Yield (start_label, rows_slice) for each session, in order.

    Engine state does NOT cross a session: a tape that resumes after a 9-hour
    hole must not carry an open position or a peak velocity across it.

    ``file`` is the default because the recorder rotates one file per broker
    day, and ``ts`` is the CHART label (broker wall clock), not UTC. Bucketing
    by UTC midnight would cut a broker session in half.
    """
    if sess == "all":
        return [(rows[0][0], rows)] if rows else []
    out, cur, cur_rows = [], None, []
    for r in rows:
        st = _session_start(r[0], sess)
        if cur is None or st == cur:
            cur = st if cur is None else cur
            cur_rows.append(r)
        else:
            out.append((cur, cur_rows))
            cur, cur_rows = st, [r]
    if cur_rows:
        out.append((cur, cur_rows))
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", required=True,
                   help="a directory of s1_ticks_*.jsonl files, or one tick file")
    p.add_argument("--symbol", default="XAUUSD_i", help="e.g. XAUUSD_i")
    p.add_argument("--day", nargs="+", default=None,
                   help="one or more YYYYMMDD (or YYYY-MM-DD); required unless --inspect")
    p.add_argument("--inspect", action="store_true",
                   help="only report journal field coverage and tick-day coverage, "
                        "then exit (no replay)")
    p.add_argument("--session", choices=["file", "hour", "all"], default="file",
                   help="engine state does not cross a session: one file (default), "
                        "one clock hour, or the whole tape")
    p.add_argument("--diag", action="store_true",
                   help="explain every refused window (why 0 trades happened)")
    p.add_argument("--min-burst-spreads", type=float, default=0.0,
                   help="require the burst to be this many SPREADS instead of a "
                        "fixed $. 0 = use --min-burst. Scale-free: the same rule "
                        "works on gold (0.42) and AUDJPY (0.013)")
    p.add_argument("--decel-arm-at", type=float, default=0.0,
                   help="wave-death exit arms only after net >= this ($). Below it "
                        "the trade rides to target/stop/timeout. 0 = arm immediately")
    p.add_argument("--max-gap", type=float, default=2.0,
                   help="refuse a window containing a recording hole longer than this "
                        "(seconds); 0 disables the check")
    p.add_argument("--min-quotes", type=int, default=6,
                   help="minimum quotes inside the window (dense feeds: keep 6; "
                        "1/sec recorded tapes need 3)")
    p.add_argument("--per-file", action="store_true",
                   help="print one result row per input file (finds a bad day)")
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
    p.add_argument("--since", default="",
                   help="only quotes at/after this UTC label time, e.g. 2026-11-26T17:35:50")
    p.add_argument("--until", default="",
                   help="only quotes at/before this UTC label time")
    p.add_argument("--journal", default="",
                   help="engine journal (.jsonl) to compare against in the same window")
    p.add_argument("--json", default="", help="write a machine-readable summary here")
    a = p.parse_args(argv)
    if a.inspect:
        return inspect(a.logs_dir, a.symbol)
    if not a.day:
        p.error("--day is required unless --inspect is used")

    files = expand_inputs(a.logs_dir, a.symbol, a.day)
    if not files:
        want = ", ".join(f"s1_ticks_{a.symbol}_{d.replace('-','')}.jsonl"
                         for d in a.day)
        print(f"ERROR: no tick file found in {a.logs_dir} for {want}", file=sys.stderr)
        print("       (nothing was counted — a missing file is NOT zero trades)",
              file=sys.stderr)
        return 2

    def _parse_bound(text: str, *, end: bool) -> float:
        if not text:
            return math.inf if end else -math.inf
        txt = text.strip().replace("Z", "")
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M",
                    "%Y-%m-%d"):
            try:
                dt = datetime.strptime(txt, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            return dt.timestamp() + (86399.999 if (end and fmt == "%Y-%m-%d") else 0.0)
        print(f"ERROR: cannot parse time '{text}' "
              "(expected 2026-11-26T17:35:50)", file=sys.stderr)
        raise SystemExit(2)

    t_start = _parse_bound(a.since, end=False)
    t_end = _parse_bound(a.until, end=True)

    rows: list[tuple[float, float, float]] = []
    metas = []
    per_file_rows: list[list[tuple[float, float, float]]] = []
    for f in files:
        part, meta = load_ticks(f, start=t_start, end=t_end)
        metas.append(meta)
        per_file_rows.append(part)
        rows.extend(part)
    rows.sort(key=lambda x: x[0])
    if a.session == "file":
        sessions = [(p[0][0], p) for p in per_file_rows if p]
    else:
        sessions = split_sessions(rows, a.session)
    if not rows:
        print("ERROR: files exist but contain no usable quotes", file=sys.stderr)
        return 2

    skipped = sum(m["skipped"] for m in metas)
    lines = sum(m["lines"] for m in metas)
    non_mono = sum(m["non_monotonic"] for m in metas)
    span_h = (rows[-1][0] - rows[0][0]) / 3600.0
    spreads = [ask - bid for _, bid, ask in rows]

    print("files     :")
    for m in metas:
        print(f"  {m['file']}  ({m['lines']:,} lines, {m['skipped']} skipped)")
    print(f"quotes    : {len(rows):,} usable / {lines:,} lines "
          f"(skipped {skipped}, non-monotonic {non_mono})")
    if a.since or a.until:
        print(f"window    : {a.since or 'start'} .. {a.until or 'end'} (label time)")
    print(f"period    : {datetime.fromtimestamp(rows[0][0], timezone.utc):%Y-%m-%d %H:%M:%S} .. "
          f"{datetime.fromtimestamp(rows[-1][0], timezone.utc):%Y-%m-%d %H:%M:%S} UTC  "
          f"({span_h:.1f} h)")
    print(f"sessions  : {len(sessions)} x {a.session}   "
          f"longest {max(len(r) for _, r in sessions):,} quotes")
    print(f"spread    : mean {statistics.mean(spreads):.3f}  median {statistics.median(spreads):.3f}  "
          f"p95 {sorted(spreads)[int(0.95*len(spreads))-1]:.3f}  max {max(spreads):.3f}")
    print(f"basis     : ts label; sessions '{a.session}'; no UTC conversion is assumed.")
    gaps = [b[0] - a_[0] for a_, b in zip(rows, rows[1:]) if b[0] > a_[0]]
    med_dt = statistics.median(gaps) if gaps else 0.0
    # The pooled gaps include the seam between files; density must be per tape.
    per_gaps = [b[0] - a_[0] for _, seg in sessions
                for a_, b in zip(seg, seg[1:]) if b[0] > a_[0]]
    if per_gaps:
        med_dt = statistics.median(per_gaps)
        gaps = per_gaps
    need_dt = a.window / max(1, a.min_quotes)
    print(f"density   : median quote gap {med_dt:.3f}s -> the window holds "
          f"~{a.window/max(med_dt,1e-9):.1f} quotes, need {a.min_quotes}")
    if len(rows) > 2_000_000:
        print(f"memory    : {len(rows)/1e6:.1f}M quotes held in RAM (~{len(rows)*80/1e6:.0f} MB); "
              f"if that is close to the machine's limit, run one --day at a time.")
    holes = [g for g in gaps if g > 3.0]
    if holes:
        print(f"holes     : {len(holes):,} gaps > 3s, largest {max(holes):.0f}s. "
              f"A window that straddles one is refused as 'gap_in_window'.")
        print("            That is the recorder asleep, not a tradable move.")
    # If each session is shorter than the window, part of the window is missing.
    span_sessions = [(r[-1][0] - r[0][0]) for _, r in sessions if len(r) > 1]
    if span_sessions and max(span_sessions) < a.window * 2:
        print(f"DISPERSE  : every session is shorter than {a.window*2:.0f}s, so the")
        print("            2.5s window never has both halves. Use --window 2 for")
        print("            tests, or run on the real 8 days: --day 20261126 ... 20261204.")
    if med_dt > need_dt:
        print(f"  WARNING: this tape is too sparse for --window {a.window:g} and")
        print(f"  --min-quotes {a.min_quotes} (needs a quote every {need_dt:.2f}s or less).")
        print(f"  Every window will be refused as 'thin' and the table below will be all")
        print(f"  zeros. Fix the experiment, not the strategy: pass")
        print(f"  --window {max(a.window, 8*med_dt):.1f} --min-quotes {a.min_quotes}")
        print(f"  or use a denser recording. '0 trades' in that case says nothing.")
    print()

    out = {"files": [m["file"] for m in metas], "symbol": a.symbol,
           "days": a.day, "session": a.session, "quotes": len(rows),
           "sessions": len(sessions),
           "spread_mean": round(statistics.mean(spreads), 4),
           "spread_median": round(statistics.median(spreads), 4),
           "variants": {}}

    header = f"{'target':>7} {'pos':>4} {'trades':>7} {'W/L':>10} {'win%':>6} " \
             f"{'net$':>9} {'PF':>6} {'avgW':>7} {'avgL':>7} {'DD$':>7} {'hold s':>7} {'cens':>5}"
    print(header)
    print("-" * len(header))
    positions = (1,) if a.max_positions == 1 else (1, a.max_positions)
    for target in a.targets:
        for npos in positions:
            cfg = Config(
                window=a.window, min_quotes=a.min_quotes, min_burst=a.min_burst,
                accel_mult=a.accel_mult, max_spread=a.max_spread, latency=a.latency,
                lot=a.lot, usd_per_unit_per_lot=a.usd_per_unit,
                fee_per_lot=a.fee_per_lot, slip=a.slip, target_usd=target,
                stop_usd=a.stop, max_hold=a.max_hold, max_positions=npos,
                max_gap=a.max_gap, decel_arm_at=a.decel_arm_at,
                min_burst_spreads=a.min_burst_spreads,
            )
            # run each session with fresh engine state and pool the closed trades
            trades, censored, bursts, refused = [], [], 0, {}
            rejects: dict[str, int] = {}
            seen_quotes = 0
            for _, seg in sessions:
                if len(seg) < 10:
                    continue
                res = run(seg, cfg)
                trades.extend(res.trades)
                censored.extend(res.censored)
                bursts += res.bursts
                seen_quotes += res.quotes
                for k, v in res.refused.items():
                    refused[k] = refused.get(k, 0) + v
                for k, v in res.reject.items():
                    rejects[k] = rejects.get(k, 0) + v
            trades.sort(key=lambda t: t["closed"])
            s = summarise(trades, cfg, censored)
            s["span"] = [rows[0][0], rows[-1][0]]
            s["bursts_detected"] = bursts
            s["refused"] = refused
            s["rejected"] = rejects
            s["quotes_evaluated"] = seen_quotes
            out["variants"][f"target{target:g}_pos{npos}"] = s
            print(f"{target:>7.2f} {npos:>4} {s['trades']:>7} "
                  f"{str(s['wins'])+'/'+str(s['losses']):>10} {s['win_rate_pct']:>6.1f} "
                  f"{s['net_usd']:>9.2f} {str(s['pf']):>6} {s['avg_win']:>7.2f} "
                  f"{s['avg_loss']:>7.2f} {s['max_dd_usd']:>7.2f} {s['median_hold_sec']:>7.1f} "
                  f"{s['censored_open_at_end']:>5}")

    if a.diag:
        key0 = f"target{a.targets[0]:g}_pos1"
        v0 = out["variants"].get(key0, {})
        tot = sum(v0.get("rejected", {}).values()) or 1
        print()
        print(f"diagnosis for target={a.targets[0]:g}, 1 position "
              f"({v0.get('quotes_evaluated', 0):,} quotes evaluated):")
        for k in ("thin", "spread", "gap_in_window", "move_too_small",
                  "direction_flip", "not_accelerating"):
            n = v0.get("rejected", {}).get(k, 0)
            print(f"  {k:18s} {n:8,}   {100.0*n/tot:5.1f}%")
        print(f"  bursts accepted    {v0.get('bursts_detected', 0):8,}")
        if v0.get("bursts_detected", 0) == 0:
            print("  -> ZERO bursts. Before blaming the strategy, check in this order:")
            print("     1. spread column above: if mean spread > max-spread on every quote,")
            print("        'spread' will be the top rejection by far.")
            print("     2. 'thin': the file is one quote per second and the window is 2.5s,")
            print("        so pass --window 2.0 --min-quotes 3, or feed a denser file.")
            print("     3. 'not_accelerating': the tape really is a straight line; the")
            print("        engine is right to stay out and 0 trades is the correct answer.")

    if a.journal:
        jpath = Path(a.journal).expanduser()
        if not jpath.is_file():
            alt = Path(a.logs_dir).expanduser().parent / "logs" / jpath.name
            if alt.is_file():
                jpath = alt
        compare_block(out, load_journal(jpath), a.symbol, rows[0][0], rows[-1][0])

    if a.per_file:
        print()
        print("per-file (target 1$, max-positions used below):")
        pfh = f"{'file':>34} {'quotes':>8} {'trades':>7} {'W/L':>9} {'net$':>9} {'PF':>6}"
        print(pfh)
        print("-" * len(pfh))
        for meta, seg in zip(metas, per_file_rows):
            if len(seg) < 10:
                continue
            cfg = Config(window=a.window, min_quotes=a.min_quotes,
                         min_burst=a.min_burst, accel_mult=a.accel_mult,
                         max_spread=a.max_spread, latency=a.latency, lot=a.lot,
                         usd_per_unit_per_lot=a.usd_per_unit, fee_per_lot=a.fee_per_lot,
                         slip=a.slip, target_usd=a.targets[0], stop_usd=a.stop,
                         max_hold=a.max_hold, max_positions=a.max_positions,
                         max_gap=a.max_gap, decel_arm_at=a.decel_arm_at,
                         min_burst_spreads=a.min_burst_spreads)
            r1 = run(seg, cfg)
            s1 = summarise(r1.trades, cfg, r1.censored)
            print(f"{Path(meta['file']).name:>34} {len(seg):>8,} {s1['trades']:>7} "
                  f"{str(s1['wins'])+'/'+str(s1['losses']):>9} {s1['net_usd']:>9.2f} "
                  f"{str(s1['pf']):>6}")
        print("a row that is red while the whole is green is the day to inspect first.")

    key = f"target{max(a.targets):g}_pos{a.max_positions}"
    v = out["variants"].get(key)
    if v and v["trades"]:
        print()
        print(f"note: median spread {out['spread_median']:.3f} x {a.lot} lot x "
              f"${a.usd_per_unit:g} = ${out['spread_median']*a.lot*a.usd_per_unit:.3f} "
              f"paid per round trip; over {v['trades']} trades that is "
              f"${out['spread_median']*a.lot*a.usd_per_unit*v['trades']:.2f} of friction "
              "already inside net$.")
        print("exits by reason:", v["exits"])
        print("trades per session:", round(v["trades"] / max(1, len(sessions)), 1))
        print("censored at session end:", v["censored_open_at_end"],
              f"(marked ${v['censored_mark_usd']:.2f}, NOT counted as win or loss)")

    if a.json:
        Path(a.json).expanduser().write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(f"\njson -> {a.json}")
    print("\nاین آزمون فقط خواندن است. هیچ سفارشی نمی‌فرستد. "
          "صفر معامله اثبات سوددهی نیست؛ منفی بودن هم به‌تنهایی رد سبک نیست — "
          "به spread، طول پنجره و تعداد سشن‌ها نگاه کن.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
