#!/usr/bin/env python3
"""Six-month, real-tick report: per symbol, per month, hour by hour.

This is the only reporting path that is allowed to quote money.  It streams the
gzip tick files written by ``scripts/export_bridge_ticks.py`` (constant memory,
sorted file by file), feeds the *live* engine ``NormalizedAllWeatherV5`` exactly
like ``replay_recorded_ticks.py`` does (M1 context rebuilt from the ticks
themselves, no ``reset_segment`` at session gaps) and then aggregates the closed
waves three ways:

  * per month, per symbol
  * per hour of the day (Asia/Tehran labels, America/New_York session label)
  * per symbol, the single worst hour plus the worst adjacent 2-hour block,
    each with a t-statistic, Wilson CI and a Bonferroni-corrected threshold.

    PYTHONPATH=src python3 scripts/ticks_6m_report.py \
        --data-dir data_ticks \
        --symbols NAS100_i "MICRON TECH CFD_i" CRUDEF7_i \
        --md out/TICKS-6M-FA.md --json out/ticks_6m.json

Two time planes are kept apart on purpose:

  * the engine sees the timestamps exactly as exported (same plane the earlier
    4-day validation used, so P&L stays comparable);
  * the *labels* (month, hour, session) are corrected for the broker's EU DST,
    when ``scripts/audit_tick_data.py`` proved the summer rows are one hour late.

``--fake-engine`` replaces the engine with a deterministic synthetic one; it
exists only so the streaming/aggregation code can be tested without MT5 data.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import statistics
import sys
from statistics import NormalDist
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

TEHRAN = "Asia/Tehran"
NEW_YORK = "America/New_York"

MONTH_FA = {1: "ژانویه", 2: "فوریه", 3: "مارس", 4: "آوریل", 5: "مه", 6: "ژوئن",
            7: "جولای", 8: "اوت", 9: "سپتامبر", 10: "اکتبر", 11: "نوامبر", 12: "دسامبر"}

SESSION_FA = {
    "premarket": "پیش‌بازار (۰۴:۰۰–۰۹:۳۰ ET)",
    "open": "بازگشایی (۰۹:۳۰–۱۰:۳۰ ET)",
    "midday": "میانهٔ روز (۱۰:۳۰–۱۵:۰۰ ET)",
    "power_hour": "ساعت آخر (۱۵:۰۰–۱۶:۰۰ ET)",
    "after_hours": "پس از بازار (۱۶:۰۰–۲۰:۰۰ ET)",
    "overnight": "شبانه/آسیا (بیرون سشن آمریکا)",
    "closed": "آخر هفته",
}


# ---------------------------------------------------------------------------
# small statistics helpers (same maths as scripts/worst_hours.py)
# ---------------------------------------------------------------------------


def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, 100 * (c - h)), min(100.0, 100 * (c + h))


def _stats(pnls: list[float]) -> dict[str, float]:
    n = len(pnls)
    wins = sum(1 for p in pnls if p > 0)
    net = sum(pnls)
    avg = net / n if n else 0.0
    sd = statistics.stdev(pnls) if n > 1 else 0.0
    t = avg / (sd / math.sqrt(n)) if n > 1 and sd > 0 else 0.0
    gross_win = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))
    lo, hi = _wilson(wins, n)
    return {"n": n, "wins": wins, "losses": sum(1 for p in pnls if p < 0),
            "net": net, "avg": avg, "sd": sd, "t": t,
            "win": 100 * wins / n if n else 0.0, "lo": lo, "hi": hi,
            "pf": (gross_win / gross_loss) if gross_loss > 0 else 0.0}


# ---------------------------------------------------------------------------
# clock helpers
# ---------------------------------------------------------------------------


def _last_sunday(year: int, month: int) -> date:
    day = date(year, month, 31)
    while day.month != month or day.weekday() != 6:
        day -= timedelta(days=1)
    return day


def eu_dst_active(day: date) -> bool:
    return _last_sunday(day.year, 3) <= day < _last_sunday(day.year, 10)


def label_shift(ts: float, mode: str) -> int:
    """Seconds to add to an exported timestamp before labelling hour/month.

    ``eet_dst``: the broker is EET/EEST, the exporter subtracted a fixed 2h,
    therefore every summer row is one hour late -> subtract 3600.
    """
    if mode != "eet_dst":
        return 0
    day = datetime.fromtimestamp(ts, tz=timezone.utc).date()
    # shift the *local* judgement by the exported hour, the 1h error is < 2h so
    # testing the exported date is sufficient except within 1h of the DST edge.
    return -3600 if eu_dst_active(day) else 0


def _hz(ts: float, tz: str) -> datetime:
    from zoneinfo import ZoneInfo

    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(ZoneInfo(tz))


def _session_et(minutes: int) -> str:
    minutes %= 24 * 60
    if 4 * 60 <= minutes < 9 * 60 + 30:
        return "premarket"
    if 9 * 60 + 30 <= minutes < 10 * 60 + 30:
        return "open"
    if 10 * 60 + 30 <= minutes < 15 * 60:
        return "midday"
    if 15 * 60 <= minutes < 16 * 60:
        return "power_hour"
    if 16 * 60 <= minutes < 20 * 60:
        return "after_hours"
    return "overnight"


def _session(ts: float) -> str:
    et = _hz(ts, NEW_YORK)
    if et.weekday() >= 5:
        return "closed"
    return _session_et(et.hour * 60 + et.minute)


# ---------------------------------------------------------------------------
# tick streaming
# ---------------------------------------------------------------------------


def _safe(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _files(data_dir: Path, symbol: str, day_from: str, day_to: str,
           month: str = "") -> list[Path]:
    folder = data_dir / _safe(symbol)
    if not folder.is_dir():
        return []
    names = sorted(set(folder.glob("*.jsonl.gz")) | set(folder.glob("*.jsonl")))
    out = []
    for path in names:
        stem = path.name.split(".")[0]
        day = stem[-10:]
        if day_from and day < day_from:
            continue
        if day_to and day >= day_to:
            continue
        if month and not day.startswith(month):
            continue
        out.append(path)
    return out


def _iter_ticks(path: Path) -> Iterator[tuple[float, float, float]]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:  # type: ignore[operator]
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                ts = float(row.get("ts") or (float(row.get("time_msc") or 0.0) / 1000.0))
                bid = float(row["bid"])
                ask = float(row["ask"])
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if ts <= 0 or bid <= 0 or ask <= 0 or ask < bid:
                continue
            yield ts, bid, ask


def _sample_spread(files: list[Path], want: int = 60000) -> tuple[float, float]:
    """Median spread and a mid price from the first ``want`` ticks."""
    spreads: list[float] = []
    mids: list[float] = []
    for path in files:
        for ts, bid, ask in _iter_ticks(path):
            spreads.append(ask - bid)
            mids.append(0.5 * (bid + ask))
            if len(spreads) >= want:
                break
        if len(spreads) >= want:
            break
    if not spreads:
        return 0.0, 0.0
    spreads.sort()
    return spreads[len(spreads) // 2], mids[len(mids) // 2]


class _FakeEngine:
    """Deterministic stand-in used by ``--fake-engine`` (self-test only)."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.waves_closed: list[dict[str, Any]] = []
        self._i = 0
        self._open: dict[str, Any] | None = None

    def reset_segment(self) -> None:  # pragma: no cover - parity with the real API
        return None

    def on_tick(self, ts: float, bid: float, ask: float, m1: dict[str, Any]) -> None:
        self._i += 1
        if self._open is None and self._i % 500 == 0:
            self._open = {"opened_at": ts, "entry": bid}
        elif self._open is not None and self._i % 500 == 250:
            pnl = 12.0 if self._i % 1000 == 250 else -9.5
            self.waves_closed.append({"opened_at": self._open["opened_at"], "closed_at": ts,
                                      "net_pnl_usd": pnl, "engine_label": "fake"})
            self._open = None

    def close_open(self, ts: float, bid: float, ask: float, reason: str = "") -> None:
        if self._open is not None:
            self.waves_closed.append({"opened_at": self._open["opened_at"], "closed_at": ts,
                                      "net_pnl_usd": 0.0, "engine_label": "fake"})
            self._open = None


def _build_real_engine(symbol: str, ref_spread: float, mid_price: float, capital: float,
                       risk_mult: float, model: str, scale_mult: float = 1.0) -> Any:
    from trade_mcp.multi_symbol_aw_v4 import (  # noqa: PLC0415
        GOLD_REF_SPREAD,
        NormalizedAllWeatherV5,
        compute_risk_parity_lot_scale,
        load_alpari_specs,
    )

    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
    spec = specs.get(symbol)
    if spec is None:
        raise SystemExit(f"{symbol}: no Alpari spec -> cannot size the engine")
    usd = float(spec.usd_per_price_unit(mid_price))
    # ``scale_mult`` > 1 widens the stop (and the sizing follows) without touching
    # the engine source: used by --atr-scale to make the stop track volatility.
    price_scale = max(ref_spread / GOLD_REF_SPREAD, 1e-7) * float(scale_mult)
    lot_scale, q_lot, _sl, _clamped = compute_risk_parity_lot_scale(
        price_scale=price_scale,
        usd_per_price_unit=usd,
        volume_min=float(spec.volume_min),
        volume_step=float(spec.volume_step),
    )
    engine = NormalizedAllWeatherV5(
        symbol=symbol,
        price_scale=price_scale,
        usd_per_price_unit=usd,
        lot_scale=lot_scale,
        digits=int(spec.digits),
        volume_min=float(spec.volume_min),
        volume_step=float(spec.volume_step),
        initial_capital_usd=float(capital),
        engine_version="v5",
        risk_multiplier=1.0,
        m5_risk_multiplier=float(risk_mult),
        allow_partial_split=q_lot >= (2.0 * float(spec.volume_min) - 1e-9),
        active_hours_srv=None,
        wave_model=model,
    )
    return engine, usd, price_scale, lot_scale


def replay_symbol(*, symbol: str, data_dir: Path, day_from: str, day_to: str, capital: float,
                  risk_mult: float, model: str, reset_on_gap: bool, fake: bool,
                  files: list[Path] | None = None, scale_mult: float = 1.0,
                  quiet: bool = False) -> dict[str, Any]:
    if files is None:
        files = _files(data_dir, symbol, day_from, day_to)
    if not files:
        return {"ok": False, "symbol": symbol, "reason": "no tick files in window", "waves": []}

    ref_spread, mid_price = _sample_spread(files)
    if fake:
        engine = _FakeEngine(symbol)
        usd = price_scale = lot_scale = 1.0
    else:
        engine, usd, price_scale, lot_scale = _build_real_engine(
            symbol, ref_spread, mid_price, capital, risk_mult, model, scale_mult)

    prev_ts = -1.0
    m1_win: deque[list[float]] = deque(maxlen=220)
    cur_min: int | None = None
    bo = bh = bl = bc = 0.0
    ticks = 0
    first_ts = last_ts = 0.0
    last_bid = last_ask = 0.0
    analyze = None
    if not fake:
        from trade_mcp.multi_symbol_aw_v4 import analyze_scale_free_m1_context  # noqa: PLC0415

        analyze = analyze_scale_free_m1_context
    ctx: dict[str, Any] = {"bias": 0, "label": "NO_M1", "support": None,
                           "resistance": None, "atr_m1": 0.0}

    for index, path in enumerate(files, 1):
        for ts, bid, ask in _iter_ticks(path):
            if ticks == 0:
                first_ts = ts
                prev_ts = ts
            if reset_on_gap and prev_ts > 0 and ts - prev_ts > 300.0:
                engine.reset_segment()
                cur_min = None
            mid = 0.5 * (bid + ask)
            minute = int(ts // 60) * 60
            if cur_min is None:
                cur_min, bo, bh, bl, bc = minute, mid, mid, mid, mid
            elif minute != cur_min:
                m1_win.append([float(cur_min), bo, bh, bl, bc, 1.0])
                if analyze is not None:
                    ctx = analyze(list(m1_win), server_now_ts=minute)
                cur_min, bo, bh, bl, bc = minute, mid, mid, mid, mid
            else:
                bh = max(bh, mid)
                bl = min(bl, mid)
                bc = mid
            engine.on_tick(ts, bid, ask, ctx)
            prev_ts = ts
            last_ts = ts
            last_bid, last_ask = bid, ask
            ticks += 1
        if not quiet and (index % 20 == 0 or index == len(files)):
            print(f"[{symbol}] {index}/{len(files)} files, {ticks:,} ticks", file=sys.stderr, flush=True)

    engine.close_open(last_ts + 1.0, last_bid, last_ask, reason="eof_ticks")

    waves = list(getattr(engine, "waves_closed", []))
    return {
        "ok": True,
        "symbol": symbol,
        "files": len(files),
        "ticks": ticks,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "spread_median_price": round(ref_spread, 8),
        "usd_per_price_unit": usd,
        "price_scale": price_scale,
        "lot_scale": lot_scale,
        "engine": "fake" if fake else "v5_m5_pullback",
        "waves": waves,
    }


def monthly_atr(data_dir: Path, symbol: str, shift_mode: str,
                day_from: str = "", day_to: str = "") -> dict[str, float]:
    """Median M1 range (ATR proxy) per broker month -- the volatility ruler."""
    files = _files(data_dir, symbol, day_from, day_to)
    ranges: dict[str, list[float]] = defaultdict(list)
    for path in files:
        cur_min: int | None = None
        hi = lo = 0.0
        month_of_minute = ""
        for ts, bid, ask in _iter_ticks(path):
            mid = 0.5 * (bid + ask)
            minute = int(ts // 60) * 60
            month = _hz(minute + label_shift(minute, shift_mode), TEHRAN).strftime("%Y-%m")
            if cur_min is None:
                cur_min, hi, lo, month_of_minute = minute, mid, mid, month
            elif minute != cur_min:
                if hi >= lo > 0:
                    ranges[month_of_minute].append(hi - lo)
                cur_min, hi, lo, month_of_minute = minute, mid, mid, month
            else:
                hi = max(hi, mid)
                lo = min(lo, mid)
        if hi >= lo > 0:
            ranges[month_of_minute].append(hi - lo)
    return {month: statistics.median(values) for month, values in ranges.items() if values}


def replay_symbol_atr_scale(*, symbol: str, data_dir: Path, day_from: str, day_to: str,
                            capital: float, risk_mult: float, model: str, reset_on_gap: bool,
                            fake: bool, shift_mode: str,
                            mode: str = "causal") -> dict[str, Any]:
    """Replay month by month with ``price_scale`` multiplied by ATR(month)/ATR(median).

    The engine's stop is a fixed multiple of the *spread*; here the same stop is
    re-anchored to the month's own volatility, and the lot is re-derived so the
    dollar risk stays at the engine's reference. Month boundaries restart the
    engine state -- that is the price of per-month sizing.
    """
    atr = monthly_atr(data_dir, symbol, shift_mode, day_from, day_to)
    if not atr:
        return {"ok": False, "symbol": symbol, "reason": "no ticks for ATR", "waves": []}
    ref = statistics.median(atr.values())
    waves: list[dict[str, Any]] = []
    ticks = 0
    first_ts = 0.0
    last_tsmain = 0.0
    multipliers = {}
    known: list[float] = []
    for month in sorted(atr):
        if mode == "month":
            # PROOF OF CONCEPT ONLY: uses the month's own realised volatility,
            # which nobody knows while that month is trading (look-ahead).
            mult = atr[month] / ref if ref > 0 else 1.0
        else:
            # CAUSAL: only months that already finished may size the next month.
            if len(known) < 2:
                mult = 1.0
            else:
                ref_known = statistics.median(known)
                mult = (known[-1] / ref_known) if ref_known > 0 else 1.0
            mult = max(0.5, min(2.0, mult))
        known.append(atr[month])
        multipliers[month] = round(mult, 4)
        part = replay_symbol(symbol=symbol, data_dir=data_dir, day_from=day_from, day_to=day_to,
                             capital=capital, risk_mult=risk_mult, model=model,
                             reset_on_gap=reset_on_gap, fake=fake,
                             files=_files(data_dir, symbol, day_from, day_to, month=month),
                             scale_mult=mult, quiet=True)
        if not part.get("ok"):
            continue
        waves.extend(part["waves"])
        ticks += int(part.get("ticks") or 0)
        if part.get("first_ts"):
            first_ts = part["first_ts"] if not first_ts else min(first_ts, part["first_ts"])
        last_tsmain = max(last_tsmain, float(part.get("last_ts") or 0.0))
        print(f"[{symbol}] {month}: ATR={atr[month]:.4f} scale_mult={mult:.3f} "
              f"trades={len(part['waves'])}  [{mode}]", file=sys.stderr, flush=True)
    return {"ok": True, "symbol": symbol, "files": 0, "ticks": ticks,
            "first_ts": first_ts, "last_ts": last_tsmain,
            "spread_median_price": None, "usd_per_price_unit": None,
            "price_scale": None, "lot_scale": None,
            "engine": "fake" if fake else "v5_m5_pullback", "atr_scale": multipliers,
            "waves": waves}


# ---------------------------------------------------------------------------
# aggregation
# ---------------------------------------------------------------------------


def _month_key(ts: float) -> str:
    return _hz(ts, TEHRAN).strftime("%Y-%m")


def _aggregate(result: dict[str, Any], shift_mode: str, min_trades: int) -> dict[str, Any]:
    waves = []
    for wave in result.get("waves") or []:
        ts = float(wave.get("opened_at") or 0.0)
        if ts <= 0:
            continue
        pnl = float(wave.get("net_pnl_usd") or 0.0)
        label_ts = ts + label_shift(ts, shift_mode)
        waves.append({"ts": ts, "label_ts": label_ts, "pnl": pnl,
                      "month": _month_key(label_ts),
                      "hour": _hz(label_ts, TEHRAN).hour,
                      "weekday": _hz(label_ts, TEHRAN).weekday()})

    overall = _stats([w["pnl"] for w in waves])

    months: dict[str, dict[str, float]] = {}
    for key in sorted({w["month"] for w in waves}):
        rows = [w["pnl"] for w in waves if w["month"] == key]
        stat = _stats(rows)
        stat["month"] = key
        months[key] = stat

    hours: dict[int, list[float]] = defaultdict(list)
    sample_ts: dict[int, float] = {}
    for w in waves:
        hours[w["hour"]].append(w["pnl"])
        sample_ts.setdefault(w["hour"], w["label_ts"])
    hour_rows = []
    for hour in sorted(hours):
        stat = _stats(hours[hour])
        stat["hour"] = hour
        stat["sample_ts"] = sample_ts[hour]
        season = _dominant_season(hour, waves)
        stat["season"] = season
        offset = ET_OFFSET_SUMMER_H if season == "summer" else ET_OFFSET_WINTER_H
        stat["session"] = Counter(_session(w["label_ts"]) for w in waves
                                  if w["hour"] == hour).most_common(1)[0][0]
        stat["session_season"] = _session_et(_et_start(hour, offset))
        hour_rows.append(stat)
    hour_rows.sort(key=lambda r: r["net"])

    # hour x month net matrix
    matrix: dict[int, dict[string or str, float]] = defaultdict(lambda: defaultdict(float))
    for w in waves:
        matrix[w["hour"]][w["month"]] += w["pnl"]
    matrix_counts: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for w in waves:
        matrix_counts[w["hour"]][w["month"]] += 1

    # adjacent 2-hour blocks (no wrap-around)
    blocks = []
    for start in range(24):
        pnls = hours.get(start, []) + hours.get((start + 1) % 24, []) if start < 23 else []
        if len(pnls) < min_trades:
            continue
        stat = _stats(pnls)
        stat["from"] = start
        stat["to"] = start + 1
        blocks.append(stat)
    blocks.sort(key=lambda r: r["net"])

    sessions: dict[str, list[float]] = defaultdict(list)
    for w in waves:
        sessions[_session(w["label_ts"])].append(w["pnl"])
    session_rows = []
    for name in sessions:
        stat = _stats(sessions[name])
        stat["session"] = name
        session_rows.append(stat)
    session_rows.sort(key=lambda r: r["net"])

    best = None
    candidates = [r for r in hour_rows if r["n"] >= min_trades]
    if candidates:
        worst = min(candidates, key=lambda r: r["net"])
        best = {
            "worst": worst,
            "by_month": {m: {"net": matrix[worst["hour"]][m], "n": matrix_counts[worst["hour"]][m]}
                         for m in sorted(matrix[worst["hour"]])},
            "block": next((b for b in blocks if b["from"] == worst["hour"] or b["to"] == worst["hour"]), None),
            "top3": candidates[:3],
        }

    return {
        "symbol": result["symbol"],
        "ticks": result.get("ticks", 0),
        "files": result.get("files", 0),
        "first_ts": result.get("first_ts", 0.0),
        "last_ts": result.get("last_ts", 0.0),
        "spread_median_price": result.get("spread_median_price"),
        "regulation": {"usd_per_price_unit": result.get("usd_per_price_unit"),
                       "price_scale": result.get("price_scale"),
                       "lot_scale": result.get("lot_scale")},
        "overall": overall,
        "months": [months[k] for k in sorted(months)],
        "hours": hour_rows,
        "blocks": blocks,
        "sessions": session_rows,
        "matrix": {int(h): {m: {"net": matrix[h][m], "n": matrix_counts[h][m]}
                            for m in sorted(matrix[h])} for h in matrix},
        "worst": best,
    }


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------


def _table(header: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(out)


def _money(value: float) -> str:
    return f"{value:+,.2f}"


def _hm(ts: float, tz: str) -> str:
    return _hz(ts, tz).strftime("%H:%M")


def _dts(ts: float, shift: str) -> str:
    return _hz(ts + label_shift(ts, shift), TEHRAN).strftime("%Y-%m-%d %H:%M")


ET_EVENTS = [
    (4 * 60, "شروع پیش‌بازار"),
    (9 * 60 + 30, "بازگشایی وال‌استریت"),
    (10 * 60 + 30, "پایان ساعت اول"),
    (12 * 60, "ناهار وال‌استریت"),
    (13 * 60 + 30, "پنجرهٔ دادهٔ کلان"),
    (15 * 60, "شروع power hour"),
    (16 * 60, "بسته‌شدن بازار نقدی"),
    (20 * 60, "پایان پس از بازار"),
]

# Tehran is UTC+3:30 with no DST; New York is UTC-5 in winter and UTC-4 in
# summer.  Every Tehran clock hour therefore maps to two ET hours, and the
# report always shows both so a "worst hour" can be read as a session event.
ET_OFFSET_WINTER_H = 8.5
ET_OFFSET_SUMMER_H = 7.5


def _et_start(tehran_hour: int, offset_h: float) -> int:
    return int(round((tehran_hour * 60 - offset_h * 60) % (24 * 60)))


def _clock(minutes: int) -> str:
    minutes %= 24 * 60
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _et_clock(tehran_hour: int, season: str) -> str:
    offset = ET_OFFSET_SUMMER_H if season == "summer" else ET_OFFSET_WINTER_H
    start = _et_start(tehran_hour, offset)
    return f"{_clock(start)}–{_clock(start + 60)}"


def _et_span_text(tehran_hour: int, season: str) -> str:
    offset = ET_OFFSET_SUMMER_H if season == "summer" else ET_OFFSET_WINTER_H
    start = _et_start(tehran_hour, offset)
    end = start + 60
    inside = [name for at, name in ET_EVENTS if start < at < end]
    at_end = [name for at, name in ET_EVENTS if at == end % (24 * 60)]
    text = f"{_clock(start)}–{_clock(end)} ET"
    if inside:
        text += " (" + "، ".join(inside) + ")"
    elif at_end:
        text += " (تا " + "، ".join(at_end) + ")"
    return text


def _hour_meta(tehran_hour: int) -> str:
    return (f"زمستان {_et_span_text(tehran_hour, 'winter')} | "
            f"تابستان {_et_span_text(tehran_hour, 'summer')}")


def _dominant_season(hour: int, waves: list[dict[str, Any]]) -> str:
    summer = 0
    winter = 0
    for wave in waves:
        if wave["hour"] != hour:
            continue
        day = datetime.fromtimestamp(wave["label_ts"], tz=timezone.utc).date()
        if eu_dst_active(day):
            summer += 1
        else:
            winter += 1
    return "summer" if summer > winter else "winter"


def _bonferroni_z(tests: int) -> float:
    m = max(1, int(tests))
    return NormalDist().inv_cdf(1 - 0.05 / (2 * m))


def _coverage_block(audit: dict[str, Any] | None) -> list[str]:
    if not audit:
        return ["بخش داده در دسترس نیست (`out/data_audit.json` پیدا نشد).", ""]
    lines = ["#### پوشش داده (از `scripts/audit_tick_data.py`)", ""]
    rows = []
    for result in audit.get("symbols") or []:
        q = result.get("quality") or {}
        rows.append([result["symbol"], result.get("first_day") or "—", result.get("last_day") or "—",
                     f"{int(q.get('days_with_data', 0))}", f"{int(q.get('zero_weekdays', 0))}",
                     f"{int(q.get('rows', 0)):,}",
                     f"{q.get('median_rows_per_live_day', 0):,.0f}"])
    lines.append(_table(["نماد", "اولین روز", "آخرین روز", "روز با داده",
                         "روز کاری بدون تیک", "ردیف", "میانهٔ ردیف/روز"], rows))
    lines.append("")
    for result in audit.get("symbols") or []:
        gaps = [z for z in (result.get("zero_weekdays") or []) if not z.get("holiday")]
        if gaps:
            months: dict[str, int] = defaultdict(int)
            for gap in gaps:
                months[gap["date"][:7]] += 1
            lines.append(f"- **{result['symbol']}**: {len(gaps)} روز کاری بدون تیک — "
                         + "، ".join(f"{k}: {v}" for k, v in sorted(months.items())))
    offset = audit.get("offset") or {}
    if offset.get("verdict") in ("eet_dst", "fixed", "partial"):
        lines.append(f"- **آفست زمانی:** {offset.get('detail', '')} (حکم: `{offset.get('verdict')}`)")
    lines.append("")
    return lines


def _symbol_section(agg: dict[str, Any], shift: str, min_trades: int) -> list[str]:
    o = agg["overall"]
    n_hours = len([r for r in agg["hours"] if r["n"] >= min_trades])
    z_crit = _bonferroni_z(n_hours)
    lines = [
        f"### {agg['symbol']}",
        "",
        f"- تیک: **{agg['ticks']:,}** در {agg['files']} فایل روزانه",
        f"- بازهٔ برچسب‌خورده (تهران): {_dts(agg['first_ts'], shift)} → {_dts(agg['last_ts'], shift)}",
        f"- اسپرد مرجع: {agg['spread_median_price']} | usd/price: "
        f"{agg['regulation']['usd_per_price_unit']} | price_scale: {agg['regulation']['price_scale']}",
        "",
        f"**جمع:** {int(o['n'])} معامله، برد {o['win']:.1f}% (CI {o['lo']:.0f}–{o['hi']:.0f}%)، "
        f"خالص **{_money(o['net'])}$**، میانگین {o['avg']:+.2f}$، PF {o['pf']:.2f}، t={o['t']:+.2f}",
        "",
        "#### ماه‌به‌ماه",
        "",
        _table(["ماه", "معامله", "برد", "نرخ برد", "خالص $", "میانگین $", "PF", "t"],
               [[f"{m['month']} ({MONTH_FA[int(m['month'][5:7])]})", int(m["n"]), int(m["wins"]),
                 f"{m['win']:.1f}%", _money(m["net"]), f"{m['avg']:+.2f}", f"{m['pf']:.2f}",
                 f"{m['t']:+.2f}"] for m in agg["months"]]),
        "",
        "#### ساعت‌به‌ساعت (تهران) — بدترین خالص اول",
        "",
        _table(["ساعت تهران", "ET زمستان", "ET تابستان", "سشن", "معامله", "برد",
                "CI برد", "خالص $", "میانگین $", "t"],
               [[f"{r['hour']:02d}:00", _et_clock(r["hour"], "winter"),
                 _et_clock(r["hour"], "summer"),
                 SESSION_FA.get(r.get("session_season") or r["session"],
                                r.get("session_season") or r["session"]),
                 int(r["n"]), int(r["wins"]),
                 f"{r['lo']:.0f}–{r['hi']:.0f}%", _money(r["net"]), f"{r['avg']:+.2f}",
                 f"{r['t']:+.2f}"] for r in agg["hours"]]),
        "",
    ]

    months = [m["month"] for m in agg["months"]]
    if len(months) > 1:
        head = ["ساعت تهران"] + months + ["جمع"]
        rows = []
        for r in agg["hours"]:
            cells = [f"{r['hour']:02d}:00"]
            total = 0.0
            for month in months:
                cell = (agg["matrix"].get(str(r["hour"])) or agg["matrix"].get(r["hour"]) or {}).get(month)
                if cell and cell["n"]:
                    cells.append(f"{cell['net']:+.0f} ({cell['n']})")
                    total += cell["net"]
                else:
                    cells.append("—")
            cells.append(f"{total:+.0f}")
            rows.append(cells)
        lines += ["#### ماتریس ساعت × ماه (خالص $، در پرانتز تعداد معامله)", "", _table(head, rows), ""]

    worst = agg.get("worst")
    if worst:
        w = worst["worst"]
        sig = "معنادار" if abs(w["t"]) >= z_crit else "غیرمعنادار"
        if w["net"] >= 0:
            sig = "غیرمعنادار (حتی بدترین ساعت هم ضررده نیست)"
        lines += [
            "#### بدترین ساعت آماری",
            "",
            f"- **{w['hour']:02d}:00 تهران** — {_hour_meta(int(w['hour']))}",
            f"- سشن: {SESSION_FA.get(w.get('session_season') or w['session'], w['session'])}",
            f"- {int(w['n'])} معامله، برد {w['win']:.1f}%، خالص **{_money(w['net'])}$**، "
            f"میانگین {w['avg']:+.2f}$، t={w['t']:+.2f} (آستانهٔ بونفرونی برای "
            f"{n_hours} ساعت: |t| ≥ {z_crit:.2f}) ⇒ **{sig}**",
            "",
        ]
        by_month = worst.get("by_month") or {}
        if by_month:
            lines += [
                _table(["ماه", "معامله", "خالص $"],
                       [[f"{m} ({MONTH_FA[int(m[5:7])]})", v["n"], f"{v['net']:+.2f}"]
                        for m, v in by_month.items()]),
                "",
            ]
        if worst.get("block"):
            b = worst["block"]
            lines += [
                f"- **بلوک دو ساعتهٔ مجاور:** {b['from']:02d}:00–{b['to']:02d}:59 تهران، "
                f"{int(b['n'])} معامله، خالص **{_money(b['net'])}$**، t={b['t']:+.2f}",
                "",
            ]
        if len(worst.get("top3") or []) > 1:
            lines += [
                "سه ساعت بدترین:",
                "",
                _table(["ساعت تهران", "ET زمستان", "ET تابستان", "معامله", "خالص $", "میانگین $", "t"],
                       [[f"{r['hour']:02d}:00", _et_clock(r["hour"], "winter"),
                         _et_clock(r["hour"], "summer"), int(r["n"]),
                         _money(r["net"]), f"{r['avg']:+.2f}", f"{r['t']:+.2f}"]
                        for r in worst["top3"]]),
                "",
            ]

    if agg.get("blocks"):
        lines += [
            "#### سه بلوک دو ساعتهٔ مجاور بدترین (پاسخ به «دو ساعت نزدیک به هم»)",
            "",
            _table(["بلوک (تهران)", "ET زمستان", "ET تابستان", "معامله", "خالص $", "میانگین $", "t"],
                   [[f"{b['from']:02d}:00–{b['to']:02d}:59",
                     f"{_et_clock(b['from'], 'winter').split('–')[0]}–{_et_clock(b['to'], 'winter').split('–')[1]}",
                     f"{_et_clock(b['from'], 'summer').split('–')[0]}–{_et_clock(b['to'], 'summer').split('–')[1]}",
                     int(b["n"]), _money(b["net"]), f"{b['avg']:+.2f}", f"{b['t']:+.2f}"]
                    for b in agg["blocks"][:3]]),
            "",
        ]

    lines += _sensitivity_block(agg, min_trades)
    lines += [
        "#### سشن‌ها (ET)",
        "",
        _table(["سشن", "معامله", "خالص $", "میانگین $", "t"],
               [[SESSION_FA.get(s["session"], s["session"]), int(s["n"]), _money(s["net"]),
                 f"{s['avg']:+.2f}", f"{s['t']:+.2f}"] for s in agg["sessions"]]),
        "",
    ]
    return lines


def _window_block(aggs: list[dict[str, Any]], shift: str, min_trades: int) -> list[str]:
    live = [a for a in aggs if a.get("ok")]
    if len(live) < 2:
        return []
    start = max(a["first_ts"] for a in live)
    end = min(a["last_ts"] for a in live)
    if end <= start:
        return ["## پنجرهٔ مشترک", "", "پنجرهٔ مشترکی بین نمادها وجود ندارد.", ""]
    rows = []
    total = []
    for a in live:
        pnls = [w["pnl"] for w in a["waves_min"]
                if start <= w["ts"] + label_shift(w["ts"], shift) < end]
        stat = _stats(pnls)
        total.extend(pnls)
        rows.append([a["symbol"], int(stat["n"]), f"{stat['win']:.1f}%", _money(stat["net"]),
                     f"{stat['avg']:+.2f}", f"{stat['pf']:.2f}", f"{stat['t']:+.2f}"])
    stat = _stats(total)
    rows.append(["**جمع سه نماد**", int(stat["n"]), f"{stat['win']:.1f}%", _money(stat["net"]),
                 f"{stat['avg']:+.2f}", f"{stat['pf']:.2f}", f"{stat['t']:+.2f}"])
    return [
        "## ۴) پنجرهٔ مشترک سه نماد (مقایسهٔ منصفانه)",
        "",
        f"بازه: {_dts(start, shift)} تا {_dts(end, shift)} (تهران) — همان بازه‌ای که هر سه نماد "
        f"دادهٔ تیک دارند.",
        "",
        _table(["نماد", "معامله", "نرخ برد", "خالص $", "میانگین $", "PF", "t"], rows),
        "",
    ]


def _verdict_block(aggs: list[dict[str, Any]], min_trades: int) -> list[str]:
    rows = []
    for a in aggs:
        if not a.get("ok") or not a.get("worst"):
            rows.append([a["symbol"], "—", "—", "—", "—", "—", "—", "—", "—"])
            continue
        w = a["worst"]["worst"]
        n_hours = len([r for r in a["hours"] if r["n"] >= min_trades])
        z_crit = _bonferroni_z(n_hours)
        block = a["worst"].get("block")
        block_text = (f"{block['from']:02d}–{block['to']:02d} ({_money(block['net'])} $)"
                      if block else "—")
        rows.append([a["symbol"], f"{w['hour']:02d}:00", _et_clock(w["hour"], "winter"),
                     SESSION_FA.get(w.get("session_season") or w["session"], w["session"]),
                     int(w["n"]),
                     _money(w["net"]),
                     f"{w['t']:+.2f} / {z_crit:.2f}",
                     "بله" if abs(w["t"]) >= z_crit else "خیر", block_text])
    return [
        "## ۵) جمع‌بندی: ساعت آماری با بیشترین ضرر (هر نماد جدا)",
        "",
        _table(["نماد", "بدترین ساعت (تهران)", "ET زمستان", "سشن", "معامله", "خالص $",
                "t / آستانه", "معنادار؟", "بلوک ۲ ساعته"], rows),
        "",
    ]


def render(payload: dict[str, Any], shift: str, min_trades: int, capital: float,
           risk_mult: float) -> str:
    aggs = [a for a in payload["symbols"]]
    live = [a for a in aggs if a.get("ok")]
    grand = _stats(sum(([w["pnl"] for w in a["waves_min"]] for a in live), []))

    lines = [
        "# گزارش ۶ ماهه بر مبنای تیک واقعی — هر نماد، هر ماه، ساعت‌به‌ساعت",
        "",
        "**روش:** تیک‌های خام `get_chart_ticks_history` از ترمینال MT5 (اکسپورت با "
        "`scripts/export_bridge_ticks.py`، یک ردیف در ثانیه) → ری‌پلی استریمی با موتور "
        "`NormalizedAllWeatherV5` (همان موتور لایو، M1 از خود تیک‌ها بازسازی می‌شود) → "
        f"سرمایهٔ {capital:,.0f}$ در هر نماد، risk×{risk_mult}. "
        "در شکاف سشن‌ها reset اعمال **نشده** (مثل لایو). هیچ عدد M1 یا CSV در این گزارش نیست.",
        "",
        "**برچسب زمانی:** ساعت‌ها به وقت تهران، سشن به وقت نیویورک. تصحیح DST سرور بروکر "
        f"اعمال شده: وضعیت `{shift}`"
        + (" (**فرضی** — آزمون روز کوتاه حکم قطعی نداد؛ جدول حساسیت هر نماد را ببین)."
           if payload.get("shift_assumed") else "."),
        "",
        "## ۱) خلاصهٔ عددی",
        "",
        _table(["نماد", "معامله", "برد", "خالص $", "میانگین $", "PF", "تیک"],
               [[a["symbol"], int(a["overall"]["n"]), f"{a['overall']['win']:.1f}%",
                 _money(a["overall"]["net"]), f"{a['overall']['avg']:+.2f}",
                 f"{a['overall']['pf']:.2f}", f"{a['ticks']:,}"] for a in live]
               + [["**جمع**", int(grand["n"]), f"{grand['win']:.1f}%", _money(grand["net"]),
                   f"{grand['avg']:+.2f}", f"{grand['pf']:.2f}",
                   f"{sum(a['ticks'] for a in live):,}"]]),
        "",
        "## ۲) وضعیت داده و محدودیت‌ها",
        "",
    ]
    lines += _coverage_block(payload.get("audit"))
    lines += [
        "## ۳) هر نماد جداگانه — ماه‌به‌ماه و ساعت‌به‌ساعت",
        "",
        "هر نماد با ری‌پلی پیوسته و کامل خودش اجرا شده؛ اعداد هر نماد مستقل است و با "
        "نماد دیگر جمع نمی‌شود (جز در بخش ۴).",
        "",
    ]
    lines += _symbol_section_loop(live, shift, min_trades)
    lines += _window_block(live, shift, min_trades)
    lines += _verdict_block(live, min_trades)
    lines += [
        "## ۶) هشدارهای روش",
        "",
        "- تیک ۶ ماه از اکسپورت ثانیه‌ای می‌آید: در هر ثانیه فقط **آخرین** تیک نگه داشته شده؛ "
        "این برای موتور تیک‌محور کافی است ولی تعداد تیک خام کمتر از ترمینال است.",
        "- هر نماد در یک ری‌پلی پیوسته اجرا می‌شود (بدون reset در گپ‌ها) چون لایو هم همین کار "
        "را می‌کرد؛ آمار ماهانه از همین اجرای پیوسته برش خورده است.",
        "- اگر پوشش یک نماد کمتر از ۶ ماه است، ماه‌های خالی در جدول نیامده‌اند؛ مقایسهٔ سه "
        "نماد فقط در بخش ۳ (پنجرهٔ مشترک) منصفانه است.",
        "- معناداری با t-test و آستانهٔ بونفرونی روی تعداد ساعت‌های آزمون‌شده گزارش شده؛ "
        "ساعت با n کم حتی با ضرر بزرگ «معنادار» نیست.",
        "",
    ]
    return "\n".join(lines)


def _sensitivity_block(agg: dict[str, Any], min_trades: int) -> list[str]:
    """Worst hour under both offset hypotheses -- kills the DST ambiguity."""
    waves = agg.get("waves_min") or []
    if not waves:
        return []
    rows = []
    for mode, label in (("fixed", "آفست ثابت (بدون تصحیح)"), ("eet_dst", "EET/EEST (با تصحیح DST)")):
        by_hour: dict[int, list[float]] = defaultdict(list)
        for wave in waves:
            ts = float(wave["ts"])
            by_hour[_hz(ts + label_shift(ts, mode), TEHRAN).hour].append(float(wave["pnl"]))
        candidates = [(sum(v), k, len(v)) for k, v in by_hour.items() if len(v) >= min_trades]
        if not candidates:
            rows.append([label, "—", "—", "—"])
            continue
        net, hour, n = min(candidates)
        rows.append([label, f"{hour:02d}:00", int(n), _money(net)])
    return [
        "#### حساسیت به آفست زمانی (بدترین ساعت زیر دو فرض)",
        "",
        _table(["فرض آفست", "بدترین ساعت", "معامله", "خالص $"], rows),
        "",
    ]


def _symbol_section_loop(live: list[dict[str, Any]], shift: str, min_trades: int) -> list[str]:
    out = []
    for a in live:
        out += _symbol_section(a, shift, min_trades)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", default="data_ticks")
    parser.add_argument("--symbols", nargs="+", default=["NAS100_i", "MICRON TECH CFD_i", "CRUDEF7_i"])
    parser.add_argument("--from", dest="day_from", default="")
    parser.add_argument("--to", dest="day_to", default="")
    parser.add_argument("--capital", type=float, default=1000.0)
    parser.add_argument("--risk-mult", type=float, default=1.0)
    parser.add_argument("--model", default="v5_m5_pullback",
                        help="fallback model for symbols not listed in --model-map")
    parser.add_argument("--model-map", action="append", default=[], metavar="SYMBOL=MODEL",
                        help="per-symbol model, repeatable: --model-map 'NAS100_i=v5_m5_pullback'")
    parser.add_argument("--reset-on-gap", action="store_true")
    parser.add_argument("--atr-scale", action="store_true",
                        help="re-anchor the stop to volatility (A/B test)")
    parser.add_argument("--atr-scale-mode", choices=["causal", "month"], default="causal",
                        help="causal = only finished months size the next one (honest); "
                             "month = the month's own ATR (look-ahead, proof of concept)")
    parser.add_argument("--min-trades", type=int, default=6)
    parser.add_argument("--time-mode", choices=["auto", "fixed", "eet_dst"], default="auto",
                        help="hour labels: auto uses the audit verdict for broker DST")
    parser.add_argument("--audit-json", default="out/data_audit.json")
    parser.add_argument("--md", default="out/TICKS-6M-FA.md")
    parser.add_argument("--json", default="out/ticks_6m.json")
    parser.add_argument("--waves-json", default="", help="also write replay-shaped JSON for worst_hours.py")
    parser.add_argument("--fake-engine", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    shift = "fixed"
    assumed = False
    audit: dict[str, Any] | None = None
    audit_path = Path(args.audit_json).expanduser()
    if audit_path.exists():
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        verdict = str((audit.get("offset") or {}).get("verdict") or "")
        if verdict in ("eet_dst", "fixed"):
            shift = verdict
        else:
            # Alpari/EET servers are the norm; keep the correction and say so.
            shift, assumed = "eet_dst", True
    if args.time_mode != "auto":
        shift, assumed = args.time_mode, False
    print(f"[INFO] label time mode: {shift}{' (assumed)' if assumed else ''}",
          file=sys.stderr, flush=True)

    model_map: dict[str, str] = {}
    for item in args.model_map:
        if "=" not in item:
            parser.error(f"--model-map needs SYMBOL=MODEL, got {item!r}")
        sym_key, sym_model = item.split("=", 1)
        model_map[sym_key.strip()] = sym_model.strip()

    aggregates: list[dict[str, Any]] = []
    for symbol in args.symbols:
        model = model_map.get(symbol, args.model)
        print(f"[INFO] {symbol}: model={model}", file=sys.stderr, flush=True)
        if args.atr_scale:
            result = replay_symbol_atr_scale(
                symbol=symbol, data_dir=Path(args.data_dir).expanduser(),
                day_from=args.day_from, day_to=args.day_to, capital=args.capital,
                risk_mult=args.risk_mult, model=model, reset_on_gap=args.reset_on_gap,
                fake=args.fake_engine, shift_mode=shift, mode=args.atr_scale_mode)
        else:
            result = replay_symbol(symbol=symbol, data_dir=Path(args.data_dir).expanduser(),
                                   day_from=args.day_from, day_to=args.day_to,
                                   capital=args.capital, risk_mult=args.risk_mult,
                                   model=model, reset_on_gap=args.reset_on_gap,
                                   fake=args.fake_engine)
        if not result.get("ok"):
            print(f"[SKIP] {symbol}: {result.get('reason')}", file=sys.stderr, flush=True)
            aggregates.append({"symbol": symbol, "ok": False, "reason": result.get("reason")})
            continue
        agg = _aggregate(result, shift, args.min_trades)
        agg["ok"] = True
        agg["waves_min"] = [{"ts": float(w.get("opened_at") or 0.0),
                             "pnl": float(w.get("net_pnl_usd") or 0.0)}
                            for w in result["waves"]]
        aggregates.append(agg)
        o = agg["overall"]
        print(f"[{symbol}] trades={int(o['n'])} win={o['win']:.1f}% net={o['net']:+.2f}$ "
              f"pf={o['pf']:.2f}", file=sys.stderr, flush=True)

    if args.waves_json:
        waves_path = Path(args.waves_json).expanduser()
        waves_path.parent.mkdir(parents=True, exist_ok=True)
        waves_path.write_text(json.dumps(
            [{"ok": True, "symbol": a["symbol"], "symbol_ticks": a["ticks"],
              "waves": [{"opened_at": w["ts"],
                         "net_pnl_usd": w["pnl"]} for w in a.get("waves_min", [])]}
             for a in aggregates if a.get("ok")], ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[INFO] {waves_path}", file=sys.stderr, flush=True)

    payload = {"shift_mode": shift, "shift_assumed": assumed, "min_trades": args.min_trades,
               "capital": args.capital, "risk_mult": args.risk_mult,
               "symbols": aggregates, "audit": audit}
    json_path = Path(args.json).expanduser()
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str),
                         encoding="utf-8")
    print(f"[INFO] {json_path}", file=sys.stderr, flush=True)

    text = render(payload, shift, args.min_trades, args.capital, args.risk_mult)
    md_path = Path(args.md).expanduser()
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(text, encoding="utf-8")
    print(f"[INFO] {md_path}", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
