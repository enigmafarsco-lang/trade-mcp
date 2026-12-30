"""Counter-trend VWAP-band basket engine (the optimised lab engine, in the app).

This is a direct port of the research lab (`scripts/winner_pattern_basket_lab.py`,
docs sections 25-29) so the studio and the research scripts produce the same
numbers from the same ticks. The two things that must match exactly are:

1. Bar building (`minute_bars`): mid price = (bid + ask) / 2, one bucket per UTC
   minute keyed by ``floor(ts / 60)``, open = first mid in the minute, high/low =
   extremes of mid, close = last mid, and a *continuous* minute axis from the
   first to the last tick so empty minutes stay empty (they are gaps, not bars).
2. Session VWAP / sigma (`minute_bars`): typical price (H + L + C) / 3 weighted by
   the tick count of each bar, accumulated per UTC day and exposed to bar *i*
   using only bars strictly before *i* (no lookahead), reset at the UTC date
   change. Day open = open of the first bar of the day.

The engine itself follows the final configuration of section 29:
reclaim entry after a close beyond the VWAP +/- 2 sigma band (and still on the
fade side of the VWAP), winner-pattern gate (entry sigma <= $6 OR stretch depth
<= $2 OR reclaimed z <= 1.65), a 6-leg ladder with $2.5 steps behind the stretch
extreme, a 6-step stop, the entry-VWAP -/+ $1 target, the recover-at-breakeven
exit, the 300-minute time-stop and no entries 00:00-05:59 / 12:00-13:59 UTC.
"""

from __future__ import annotations

import csv
import gzip
import json
import math
import re
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # numpy is optional: the studio has to work on a plain python3 as well
    import numpy as np
except ImportError:  # pragma: no cover - exercised on machines without numpy
    np = None  # type: ignore[assignment]

# 0.1 lot of gold is 10 oz, so a $1 move is $10; with lot = 0.1 the contract is
# 100 oz per lot => $100 per $1 move per full lot.
OUNCES_PER_LOT = 100.0
MINUTES_PER_DAY = 1440

DEFAULT_SETTINGS: dict[str, Any] = {
    # instrument / money
    "lot": 0.1,
    "cost_per_leg": 3.0,
    # band + entry
    "k_sigma": 2.0,
    "entry_mode": "reclaim",          # reclaim close back inside the band
    "confirm_closes": 1,
    "night_skip": True,               # no entries before 06:00 UTC
    "skip_hours": [0, 1, 2, 3, 4, 5, 12, 13],
    "fade_side_only": True,           # entry must stay on the fade side of VWAP
    # winner-pattern gate (section 26/27/29)
    "pattern_any": True,
    "max_sig0": 6.0,                  # entry sigma <= $6
    "max_depth_dollars": 2.0,         # stretch depth behind the band <= $2
    "max_entry_z": 1.65,              # reclaimed close within 1.65 sigma of VWAP
    # ladder / exits
    "step": 2.5,
    "maxlegs": 6,
    "stop_steps": 6,
    "delta": 1.0,                     # target = entry-time VWAP -/+ delta
    "time_stop": 300,
    "recover": True,
    "recover_thr": -100.0,
}


# Month-by-month result of the reference run (docs sections 28 / 32) on the
# Dukascopy 1-second set (data/xau_1s_2026-06_12, 10,262,805 ticks). The studio
# uses it to say, month by month, whether the data it just ran on reproduces the
# document or is a different feed / shorter window.
REFERENCE_MONTHS: tuple[dict[str, Any], ...] = (
    dict(month="2026-06", baskets=52, win_rate=84.6, net=319.65, pf=1.072),
    dict(month="2026-07", baskets=54, win_rate=92.6, net=4115.40, pf=4.736),
    dict(month="2026-08", baskets=62, win_rate=85.5, net=415.54, pf=1.086),
    dict(month="2026-09", baskets=58, win_rate=91.4, net=3621.04, pf=2.792),
    dict(month="2026-10", baskets=62, win_rate=90.3, net=2851.40, pf=2.189),
    dict(month="2026-11", baskets=37, win_rate=86.5, net=1029.88, pf=1.425),
    dict(month="2026-12", baskets=32, win_rate=90.6, net=447.25, pf=1.315),
)


def compare_reference(monthly: list[dict[str, Any]], tol: float = 1.0) -> list[dict[str, Any]]:
    """Month-by-month comparison with the reference run (match / different / missing).

    A month is "match" only when both the basket count and the net P/L agree
    (net within ``tol`` dollars), i.e. the same feed and the same window.
    """
    actual = {row["month"]: row for row in monthly}
    out: list[dict[str, Any]] = []
    for reference in REFERENCE_MONTHS:
        month = reference["month"]
        row = actual.get(month)
        if row is None:
            out.append(dict(month=month, status="missing", reference=reference, actual=None))
            continue
        same = (row["baskets"] == reference["baskets"]
                and abs(float(row["net"]) - float(reference["net"])) <= tol)
        out.append(dict(
            month=month, status="match" if same else "different", reference=reference,
            actual=dict(baskets=row["baskets"], net=float(row["net"]),
                        pf=row["pf"], win_rate=row["win_rate"]),
        ))
    for month in sorted(set(actual) - {item["month"] for item in REFERENCE_MONTHS}):
        out.append(dict(month=month, status="extra", reference=None,
                        actual=dict(baskets=actual[month]["baskets"],
                                    net=float(actual[month]["net"]),
                                    pf=actual[month]["pf"],
                                    win_rate=actual[month]["win_rate"])))
    return out


def _settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(DEFAULT_SETTINGS)
    if settings:
        merged.update(settings)
    merged["skip_hours"] = tuple(int(h) for h in merged.get("skip_hours") or ())
    for key in ("lot", "cost_per_leg", "k_sigma", "step", "delta", "recover_thr",
                "max_sig0", "max_depth_dollars", "max_entry_z"):
        if merged.get(key) is not None:
            merged[key] = float(merged[key])
    for key in ("confirm_closes", "maxlegs", "stop_steps", "time_stop"):
        merged[key] = int(merged[key])
    return merged


def _finite(value: float) -> bool:
    try:
        return math.isfinite(value)
    except TypeError:
        return False


def _epoch_day(text: str) -> int:
    """UTC epoch-day number of a ``YYYY-MM-DD`` string (for fast window filtering)."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() // 86400)


def minute_bars(
    ts: Sequence[float] | np.ndarray,
    bid: Sequence[float] | np.ndarray,
    ask: Sequence[float] | np.ndarray,
    *,
    dfrom: str | None = None,
    dto: str | None = None,
) -> dict[str, Any]:
    """Dispatch to the numpy or the pure-python builder (same numbers, see tests)."""
    if np is None:
        return _minute_bars_py(ts, bid, ask, dfrom=dfrom, dto=dto)
    return _minute_bars_np(ts, bid, ask, dfrom=dfrom, dto=dto)


def _minute_bars_py(
    ts: Sequence[float],
    bid: Sequence[float],
    ask: Sequence[float],
    *,
    dfrom: str | None = None,
    dto: str | None = None,
) -> dict[str, Any]:
    """Pure-python equivalent of :func:`_minute_bars_np` (no numpy needed)."""
    if len(ts) == 0:
        raise ValueError("no ticks in the requested window")
    pairs = list(zip([float(t) for t in ts], [float(b) for b in bid],
                     [float(a) for a in ask], strict=False))
    if dfrom or dto:
        low = _epoch_day(dfrom) if dfrom else None
        high = _epoch_day(dto) if dto else None
        pairs = [row for row in pairs
                 if (low is None or row[0] // 86400 >= low)
                 and (high is None or row[0] // 86400 <= high)]
        if not pairs:
            raise ValueError("no ticks in the requested window")
    order = sorted(range(len(pairs)), key=lambda k: pairs[k][0])
    stamps = [pairs[k][0] for k in order]
    mids = [(pairs[k][1] + pairs[k][2]) / 2.0 for k in order]

    m0 = int(stamps[0] // 60)
    n = int(stamps[-1] // 60) - m0 + 1
    open_: list[float] = [math.nan] * n
    close: list[float] = [math.nan] * n
    high: list[float] = [math.nan] * n
    low: list[float] = [math.nan] * n
    count: list[int] = [0] * n
    for stamp, mid in zip(stamps, mids, strict=True):
        index = int(stamp // 60) - m0
        if count[index] == 0:
            open_[index] = high[index] = low[index] = mid
        else:
            if mid > high[index]:
                high[index] = mid
            if mid < low[index]:
                low[index] = mid
        close[index] = mid
        count[index] += 1
    typical = [(high[i] + low[i] + close[i]) / 3.0 if count[i] else math.nan
               for i in range(n)]

    vwap: list[float] = [math.nan] * n
    sigma: list[float] = [math.nan] * n
    hours: list[int] = [-1] * n
    sess_min: list[int] = [-1] * n
    day_open: list[float] = [math.nan] * n
    day_names: list[str] = []
    cur_day: str | None = None
    s_n = s_p = s_p2 = 0.0
    sm = 0
    running_open = math.nan
    for i in range(n):
        stamp = datetime.fromtimestamp(int((m0 + i) * 60), tz=timezone.utc)
        day = stamp.strftime("%Y-%m-%d")
        day_names.append(day)
        if not _finite(close[i]):
            continue
        if day != cur_day:
            cur_day = day
            s_n = s_p = s_p2 = 0.0
            sm = 0
            running_open = float(open_[i]) if _finite(open_[i]) else float(close[i])
        hours[i] = stamp.hour
        sess_min[i] = sm
        day_open[i] = running_open
        sm += 1
        if s_n > 0:
            value = s_p / s_n
            vwap[i] = value
            sigma[i] = float(math.sqrt(max(s_p2 / s_n - value * value, 0.0)))
        if _finite(typical[i]) and count[i] > 0:
            weight = count[i]
            s_n += weight
            s_p += typical[i] * weight
            s_p2 += typical[i] * typical[i] * weight
    return dict(m0=m0, O=open_, H=high, L=low, C=close, N=count, vwap=vwap,
                sigma=sigma, hours=hours, sess_min=sess_min, day_open=day_open,
                day=day_names)


def _minute_bars_np(
    ts: Sequence[float] | np.ndarray,
    bid: Sequence[float] | np.ndarray,
    ask: Sequence[float] | np.ndarray,
    *,
    dfrom: str | None = None,
    dto: str | None = None,
) -> dict[str, Any]:
    """Build continuous mid-price minute bars plus session VWAP / sigma.

    ``dfrom`` / ``dto`` are inclusive ``YYYY-MM-DD`` filters applied to the ticks
    before bucketing (UTC), matching the research window selection. ``ts`` must be
    non-decreasing (:func:`load_points` stable-sorts by timestamp).
    """
    ts = np.asarray(ts, dtype=np.float64)
    bid = np.asarray(bid, dtype=np.float64)
    ask = np.asarray(ask, dtype=np.float64)
    if ts.size == 0:
        raise ValueError("no ticks in the requested window")
    if dfrom or dto:
        days = (ts // 86400).astype(np.int64)
        keep = np.ones(ts.shape, dtype=bool)
        if dfrom:
            keep &= days >= _epoch_day(dfrom)
        if dto:
            keep &= days <= _epoch_day(dto)
        ts, bid, ask = ts[keep], bid[keep], ask[keep]
        if ts.size == 0:
            raise ValueError("no ticks in the requested window")
    mid = (bid + ask) / 2.0

    m0 = int(ts[0] // 60)
    n = int(ts[-1] // 60) - m0 + 1
    idx = (ts // 60 - m0).astype(np.int64)
    open_ = np.full(n, np.nan)
    close = np.full(n, np.nan)
    high = np.full(n, -np.inf)
    low = np.full(n, np.inf)
    starts = np.flatnonzero(np.r_[True, idx[1:] != idx[:-1]])
    ends = np.r_[starts[1:], len(idx)]
    open_[idx[starts]] = mid[starts]
    close[idx[ends - 1]] = mid[ends - 1]
    np.maximum.at(high, idx, mid)
    np.minimum.at(low, idx, mid)
    count = np.bincount(idx, minlength=n).astype(np.float64)
    high[count == 0] = np.nan
    low[count == 0] = np.nan

    typical = (high + low + close) / 3.0
    vwap = np.full(n, np.nan)
    sigma = np.full(n, np.nan)
    hours = np.full(n, -1, dtype=np.int64)
    sess_min = np.full(n, -1, dtype=np.int64)
    day_open = np.full(n, np.nan)
    day_names: list[str] = []
    cur_day: str | None = None
    s_n = s_p = s_p2 = 0.0
    sm = 0
    running_open = np.nan
    for i in range(n):
        stamp = datetime.fromtimestamp(int((m0 + i) * 60), tz=timezone.utc)
        day = stamp.strftime("%Y-%m-%d")
        day_names.append(day)
        if not np.isfinite(close[i]):
            continue
        if day != cur_day:
            cur_day = day
            s_n = s_p = s_p2 = 0.0
            sm = 0
            running_open = float(open_[i]) if np.isfinite(open_[i]) else float(close[i])
        hours[i] = stamp.hour
        sess_min[i] = sm
        day_open[i] = running_open
        sm += 1
        if s_n > 0:
            v = s_p / s_n
            vwap[i] = v
            sigma[i] = float(np.sqrt(max(s_p2 / s_n - v * v, 0.0)))
        if np.isfinite(typical[i]) and count[i] > 0:
            s_n += count[i]
            s_p += typical[i] * count[i]
            s_p2 += typical[i] * typical[i] * count[i]
    return dict(
        m0=m0, O=open_, H=high, L=low, C=close, N=count,
        vwap=vwap, sigma=sigma, hours=hours, sess_min=sess_min,
        day_open=day_open, day=day_names,
    )


_DAY_IN_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _read_rows(path: Path) -> Iterable[dict[str, Any]]:
    """Yield tick rows from a JSONL/NDJSON or delimited (csv/txt) quote file.

    Compressed files (``.gz``) are handled transparently. Delimited files use their
    header when it names the columns; a headerless file is read as ``ts,bid,ask``.
    """
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    plain = path.name.lower().removesuffix(".gz")
    if plain.endswith((".json", ".candles.json")):
        # studio day bookmarks (~/candle-replay-days/YYYY-MM-DD.json):
        # {"date": ..., "ticks": [[ts, bid, ask], ...], "candles": {...}}
        try:
            blob = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        except (OSError, ValueError):
            return
        rows = blob.get("ticks") if isinstance(blob, dict) else blob
        if not isinstance(rows, list):
            return
        for row in rows:
            if isinstance(row, dict):
                yield row
            elif isinstance(row, (list, tuple)) and len(row) >= 3:
                yield {"ts": row[0], "bid": row[1], "ask": row[2]}
        return
    with opener(path, "rt", encoding="utf-8-sig", errors="replace", newline="") as stream:
        if plain.endswith((".jsonl", ".ndjson")):
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row
            return
        reader = csv.reader(stream)
        header = next(reader, None)
        if header is None:
            return
        names = [str(name).strip().lower() for name in header]
        try:
            [float(value) for value in header]
        except ValueError:
            pass
        else:  # no header row: this was data already
            names = ["ts", "bid", "ask"]
            header = None
        if header is not None:
            def pick(*keys: str) -> int | None:
                for key in keys:
                    for index, name in enumerate(names):
                        if key in name:
                            return index
                return None

            stamp_col = pick("epoch", "timestamp", "time", "ts", "date")
            bid_col = pick("bid")
            ask_col = pick("ask")
            stamp_col = 0 if stamp_col is None else stamp_col
            bid_col = 1 if bid_col is None else bid_col
            ask_col = 2 if ask_col is None else ask_col
            need = max(stamp_col, bid_col, ask_col)
            for row in reader:
                if len(row) <= need:
                    continue
                yield {"ts": row[stamp_col], "bid": row[bid_col], "ask": row[ask_col]}
            return
        for row in (header, *reader):
            if row is None:
                continue
            if len(row) < 3:
                continue
            yield {"ts": row[0], "bid": row[1], "ask": row[2]}


def _stamp_seconds(value: Any) -> float:
    """Epoch seconds from a numeric (s or ms) or ISO-8601 UTC string."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        text = str(value).strip().replace("T", " ")
        parsed = datetime.fromisoformat(text).replace(tzinfo=None)
        return (parsed - datetime(1970, 1, 1)).total_seconds()
    return number / 1000.0 if number > 1e11 else number


def load_points(paths: Iterable[Any], *, dfrom: str | None = None,
                dto: str | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Read 1-second quote files (jsonl(.gz) or csv/tsv(.gz)) into arrays.

    Same rule as the research loader ``trend_pullback_bos_replay.load_points``:
    every observed quote, rows with a non-positive bid/ask dropped, stable sort
    by timestamp. Day files named with a ``YYYY-MM-DD`` stamp outside
    ``dfrom``/``dto`` are skipped, so the window matches the lab run; files
    without a date in the name are filtered later by :func:`minute_bars`.
    """
    ts_l: list[int] = []
    bid_l: list[float] = []
    ask_l: list[float] = []
    for path in sorted(Path(item) for item in paths):
        match = _DAY_IN_NAME.search(path.name)
        day = match.group(1) if match else None
        if day and ((dfrom and day < dfrom) or (dto and day > dto)):
            continue
        for row in _read_rows(path):
            try:
                bid = float(row["bid"])
                ask = float(row["ask"])
                stamp = _stamp_seconds(row["ts"])
            except (KeyError, TypeError, ValueError):
                continue
            if bid > 0 and ask > 0:
                ts_l.append(int(stamp))
                bid_l.append(bid)
                ask_l.append(ask)
    if np is None:
        if len(ts_l) > 4_000_000:
            raise ValueError(
                f"{len(ts_l):,} ticks without numpy — install numpy (.venv/bin/pip install numpy) "
                "or narrow the date window")
        order = sorted(range(len(ts_l)), key=ts_l.__getitem__)
        return ([ts_l[i] for i in order], [bid_l[i] for i in order],
                [ask_l[i] for i in order])
    ts = np.asarray(ts_l, dtype=np.int64)
    bid = np.asarray(bid_l, dtype=np.float64)
    ask = np.asarray(ask_l, dtype=np.float64)
    order = np.argsort(ts, kind="stable")
    return ts[order], bid[order], ask[order]


def bars_from_ticks(ticks: Iterable[Any], *, dfrom: str | None = None,
                    dto: str | None = None) -> dict[str, Any]:
    """Convenience wrapper: any objects with ``ts``/``bid``/``ask`` attributes."""
    ts, bid, ask = [], [], []
    for tick in ticks:
        ts.append(float(tick.ts))
        bid.append(float(tick.bid))
        ask.append(float(tick.ask))
    return minute_bars(ts, bid, ask, dfrom=dfrom, dto=dto)


def _gate(depth: float, sigma_now: float, z_against: float, cfg: dict[str, Any]) -> bool:
    sig_ok = cfg["max_sig0"] is not None and sigma_now <= cfg["max_sig0"]
    depth_ok = cfg["max_depth_dollars"] is not None and depth <= cfg["max_depth_dollars"]
    z_ok = cfg["max_entry_z"] is not None and z_against <= cfg["max_entry_z"]
    if cfg["pattern_any"]:
        return bool(sig_ok or depth_ok or z_ok)
    if cfg["max_sig0"] is None and cfg["max_depth_dollars"] is None and cfg["max_entry_z"] is None:
        return True
    return bool((cfg["max_sig0"] is None or sig_ok)
                and (cfg["max_depth_dollars"] is None or depth_ok)
                and (cfg["max_entry_z"] is None or z_ok))


def simulate(bars: dict[str, Any], settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Run the basket engine. Returns one dict per closed basket (trades)."""
    cfg = _settings(settings)
    lot_dollar = cfg["lot"] * OUNCES_PER_LOT
    cost = cfg["cost_per_leg"]
    high, low, close = bars["H"], bars["L"], bars["C"]
    vwap, sigma = bars["vwap"], bars["sigma"]
    hours, day_names = bars["hours"], bars["day"]
    m0 = int(bars["m0"])
    step, delta, maxlegs = cfg["step"], cfg["delta"], cfg["maxlegs"]
    stop_wide = cfg["stop_steps"] * step
    baskets: list[dict[str, Any]] = []
    state: dict[str, Any] | None = None
    stopped_side_today: dict[int, bool] = {}
    cur_day: str | None = None
    stretch: dict[int, tuple[float, int] | None] = {1: None, -1: None}
    streak = {1: 0, -1: 0}
    for i in range(len(close)):
        if not _finite(close[i]):
            continue
        day = day_names[i]
        if day != cur_day:
            cur_day = day
            stopped_side_today = {}
            stretch = {1: None, -1: None}
            streak = {1: 0, -1: 0}
        if state is not None:
            d = state["dir"]
            tp_level = state["vwap0"] + delta if d > 0 else state["vwap0"] - delta
            fpnl = sum(((close[i] - e) if d > 0 else (e - close[i])) * lot_dollar
                       for e in state["legs"]) - cost * len(state["legs"])
            state["min_fpnl"] = min(state["min_fpnl"], fpnl)
            state["max_fpnl"] = max(state["max_fpnl"], fpnl)
            exit_px = None
            reason = None
            if cfg["recover"] and state["min_fpnl"] <= cfg["recover_thr"] and fpnl >= 0:
                exit_px = float(close[i])
                reason = "recover"
            elif d < 0:
                if high[i] >= state["stop_level"]:
                    exit_px = state["stop_level"]
                    reason = "stop"
                elif low[i] <= tp_level:
                    exit_px = tp_level
                    reason = "target"
            else:
                if low[i] <= state["stop_level"]:
                    exit_px = state["stop_level"]
                    reason = "stop"
                elif high[i] >= tp_level:
                    exit_px = tp_level
                    reason = "target"
            if exit_px is None and (i - state["start_i"]) >= cfg["time_stop"]:
                exit_px = float(close[i])
                reason = "timeout"
            if exit_px is not None:
                pnl = sum(((exit_px - e) if d > 0 else (e - exit_px)) * lot_dollar
                          for e in state["legs"]) - cost * len(state["legs"])
                baskets.append(dict(
                    pnl=pnl, legs=len(state["legs"]), reason=reason, dir=d,
                    hour=int(state["hour"]), date=state["date"],
                    entry_ts=int((m0 + state["start_i"]) * 60),
                    exit_ts=int((m0 + i) * 60),
                    entry_px=float(state["legs"][0]),
                    exit_px=float(exit_px),
                    stop_px=float(state["stop_level"]),
                    legs_px=[float(price) for price in state["legs"]],
                    sig0=state["sig0"], entry_z=state["entry_z"],
                    depth_sig=state["depth_sig"], stretch_dur=state["stretch_dur"],
                    mae=state["min_fpnl"], mfe=state["max_fpnl"],
                    dur=i - state["start_i"], lots=cfg["lot"] * len(state["legs"]),
                    t_last_leg=state["last_leg_i"] - state["start_i"],
                    be_wait=(None if state["be_i"] is None
                             else state["be_i"] - state["last_leg_i"]),
                ))
                if reason == "stop":
                    stopped_side_today[d] = True
                state = None
                continue
            while len(state["legs"]) < maxlegs:
                if d < 0 and high[i] >= state["next_level"]:
                    state["legs"].append(state["next_level"])
                    state["next_level"] += step
                elif d > 0 and low[i] <= state["next_level"]:
                    state["legs"].append(state["next_level"])
                    state["next_level"] -= step
                else:
                    break
            if len(state["legs"]) > state["legs_seen"]:
                state["legs_seen"] = len(state["legs"])
                state["last_leg_i"] = i
                state["be_i"] = None
            if state["be_i"] is None and i > state["last_leg_i"]:
                now = sum(((close[i] - e) if d > 0 else (e - close[i])) * lot_dollar
                          for e in state["legs"]) - cost * len(state["legs"])
                if now >= 0:
                    state["be_i"] = i
            continue
        if not (_finite(vwap[i]) and _finite(sigma[i]) and sigma[i] > 0):
            continue
        hour = int(hours[i])
        if cfg["night_skip"] and hour < 6:
            continue
        upper = vwap[i] + cfg["k_sigma"] * sigma[i]
        lower = vwap[i] - cfg["k_sigma"] * sigma[i]
        if close[i] > upper:
            stretch[-1] = ((high[i], i) if stretch[-1] is None
                           else (max(stretch[-1][0], high[i]), stretch[-1][1]))
        if close[i] < lower:
            stretch[1] = ((low[i], i) if stretch[1] is None
                          else (min(stretch[1][0], low[i]), stretch[1][1]))
        if stretch[-1] is not None:
            streak[-1] = streak[-1] + 1 if close[i] < upper else 0
        if stretch[1] is not None:
            streak[1] = streak[1] + 1 if close[i] > lower else 0
        if hour in cfg["skip_hours"]:
            continue
        base = dict(start_i=i, min_fpnl=0.0, max_fpnl=0.0, hour=hour, date=day,
                    vwap0=float(vwap[i]), sig0=float(sigma[i]),
                    entry_z=float((close[i] - vwap[i]) / sigma[i]),
                    legs_seen=1, last_leg_i=i, be_i=None)
        short_ok = (stretch[-1] is not None and streak[-1] >= cfg["confirm_closes"]
                    and close[i] < upper
                    and (not cfg["fade_side_only"] or close[i] > vwap[i])
                    and not stopped_side_today.get(-1, False))
        if short_ok:
            ext, s0 = stretch[-1]
            depth = ext - upper
            if _gate(depth, sigma[i], (close[i] - vwap[i]) / sigma[i], cfg):
                state = dict(base, dir=-1, legs=[float(close[i])],
                             next_level=float(ext + step),
                             stop_level=float(ext + stop_wide), extreme=float(ext),
                             depth_sig=float(depth / sigma[i]), stretch_dur=i - s0)
                stretch[-1] = None
                continue
        long_ok = (stretch[1] is not None and streak[1] >= cfg["confirm_closes"]
                   and close[i] > lower
                   and (not cfg["fade_side_only"] or close[i] < vwap[i])
                   and not stopped_side_today.get(1, False))
        if long_ok:
            ext, s0 = stretch[1]
            depth = lower - ext
            if _gate(depth, sigma[i], (vwap[i] - close[i]) / sigma[i], cfg):
                state = dict(base, dir=1, legs=[float(close[i])],
                             next_level=float(ext - step),
                             stop_level=float(ext - stop_wide), extreme=float(ext),
                             depth_sig=float(depth / sigma[i]), stretch_dur=i - s0)
                stretch[1] = None
    return baskets


def _pf(values: Sequence[float]) -> float:
    gross_win = sum(value for value in values if value > 0)
    gross_loss = -sum(value for value in values if value < 0)
    if gross_loss <= 0:
        return 9.99 if gross_win > 0 else 0.0
    return gross_win / gross_loss


def _drawdown(values: Sequence[float]) -> float:
    peak = 0.0
    equity = 0.0
    worst = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        worst = min(worst, equity - peak)
    return worst


def count_bars(bars: dict[str, Any]) -> int:
    """Number of bars that actually carry a close (gaps excluded)."""
    return sum(1 for value in bars["C"] if _finite(value))


def summary(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return dict(baskets=0, net=0.0, pf=0.0, win_rate=0.0, gross_win=0.0,
                    gross_loss=0.0, avg_win=0.0, avg_loss=0.0, worst=-0.0,
                    avg_mae=0.0, worst_mae=0.0, max_drawdown=0.0)
    pnl = [float(trade["pnl"]) for trade in trades]
    wins = [value for value in pnl if value > 0]
    losses = [value for value in pnl if value <= 0]
    mae = [float(trade["mae"]) for trade in trades]
    return dict(
        baskets=len(trades), net=sum(pnl), pf=round(_pf(pnl), 3),
        win_rate=round(len(wins) / len(pnl) * 100, 1),
        gross_win=sum(wins), gross_loss=-sum(losses),
        avg_win=sum(wins) / len(wins) if wins else 0.0,
        avg_loss=sum(losses) / len(losses) if losses else 0.0,
        worst=min(pnl), avg_mae=sum(mae) / len(mae), worst_mae=min(mae),
        max_drawdown=_drawdown(pnl),
    )


def monthly_table(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Month-by-month P/L table used by the studio UI (same columns as the doc)."""
    rows: list[dict[str, Any]] = []
    months = sorted({trade["date"][:7] for trade in trades})
    for month in months:
        subset = [trade for trade in trades if trade["date"][:7] == month]
        pnl = [float(trade["pnl"]) for trade in subset]
        wins = [value for value in pnl if value > 0]
        losses = [value for value in pnl if value <= 0]
        gross_win = sum(wins)
        gross_loss = -sum(losses)
        mae = [float(trade["mae"]) for trade in subset]
        by_day: dict[str, float] = {}
        for trade in subset:
            by_day[trade["date"]] = by_day.get(trade["date"], 0.0) + trade["pnl"]
        net = sum(pnl)
        rows.append(dict(
            month=month,
            baskets=len(subset),
            win_rate=round(len(wins) / len(pnl) * 100, 1),
            gross_win=gross_win,
            gross_loss=gross_loss,
            net=net,
            pf=round(_pf(pnl), 3),
            margin=round(net / gross_win * 100, 1) if gross_win else 0.0,
            avg_win=sum(wins) / len(wins) if wins else 0.0,
            avg_loss=sum(losses) / len(losses) if losses else 0.0,
            worst_mae=min(mae) if mae else 0.0,
            avg_mae=sum(mae) / len(mae) if mae else 0.0,
            worst_day=min(by_day.values()) if by_day else 0.0,
            max_drawdown=_drawdown(pnl),
        ))
    return rows


def report(trades: list[dict[str, Any]], settings: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = _settings(settings)
    months = monthly_table(trades)
    total = summary(trades)
    exits: dict[str, int] = {}
    legs: dict[str, int] = {}
    for trade in trades:
        exits[trade["reason"]] = exits.get(trade["reason"], 0) + 1
        legs[str(trade["legs"])] = legs.get(str(trade["legs"]), 0) + 1
    return dict(settings=cfg, summary=total, monthly=months, exits=exits,
                legs=dict(sorted(legs.items(), key=lambda kv: int(kv[0]))),
                reference=compare_reference(months))
