#!/usr/bin/env python3
"""Offline All-Weather V5 paper replay on MT5-exported M1 CSV (read-only, ORDERS=0).

Why this exists: the 9-day live journal says CRUDEF7_i, MICRON TECH CFD_i and
NAS100_i were the only non-gold symbols with a positive net. Nine days is not
enough to know whether that is an edge or one lucky day, so this script replays
the *same* V5 engine on months of real Alpari M1 bars, with the broker's own
spread and contract spec.

Input, per symbol:

    <symbol>_m1_year.csv        (or .csv.gz)
    <symbol>_m1_year.spec.json

Produced by ``champions-offline/research/champions_upgrade/ExportSymbolsM1.mq5``
inside MT5 (Scripts -> ExportSymbolsM1). CSV columns:

    time_utc,open,high,low,close,tick_volume,spread_points,spread_price

The replay expands each M1 bar into 12 causal 5-second bid/ask ticks
(O->L->H->C for up bars, O->H->L->C for down bars), feeds only *closed* prior
bars to the M1 context, and uses the median broker spread. It never talks to
MT5, never sends an order and never writes into logs/.

Usage:

    python3 scripts/backtest_v5_csv.py --csv ~/alpari_csv/NAS100_i_m1_year.csv
    python3 scripts/backtest_v5_csv.py --csv a.csv --csv b.csv --hours-tz Asia/Tehran
    python3 scripts/backtest_v5_csv.py --csv x.csv --max-bars 30000 --out /tmp/x.json

The engine is the one already used live: ``NormalizedAllWeatherV5`` with the
default ``v5_m5_pullback`` model and 24h entries (the live default). The only
difference from live is that ticks are synthesized from M1 OHLC, so intrabar
ordering is an approximation, not a recording.

Exit codes: 0 = replay done, 2 = bad/missing input.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import statistics
import sys
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.m1_momentum import clean_ohlcv_bars  # noqa: E402
from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    GOLD_REF_SPREAD,
    NormalizedAllWeatherV5,
    analyze_scale_free_m1_context,
    compute_risk_parity_lot_scale,
)


def _open_text(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", newline="", encoding="utf-8")
    # MT5 exports UTF-8 with BOM sometimes; utf-8-sig handles both.
    return path.open("r", newline="", encoding="utf-8-sig")


def _parse_ts(text: str) -> float:
    text = text.strip()
    if not text:
        raise ValueError("empty time")
    if text.replace(".", "", 1).isdigit():
        value = float(text)
        return value / 1000.0 if value > 1e11 else value
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    raise ValueError(f"unrecognized time: {text!r}")


def load_csv(path: Path) -> tuple[list[list[float]], float, dict[str, Any]]:
    bars: list[list[float]] = []
    spreads: list[float] = []
    point = 0.0
    spec: dict[str, Any] = {}
    spec_path = Path(str(path).replace(".csv.gz", ".spec.json").replace(".csv", ".spec.json"))
    if spec_path.exists():
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        point = float(spec.get("point") or 0.0)

    with _open_text(path) as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("empty CSV")
        fields = {name.strip(): name for name in reader.fieldnames}
        time_key = fields.get("time_utc") or fields.get("time") or reader.fieldnames[0]
        for row in reader:
            try:
                ts = _parse_ts(row[time_key])
                o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
            except (KeyError, TypeError, ValueError):
                continue
            if not (o > 0 and h > 0 and l > 0 and c > 0) or h < l:
                continue
            volume = float(row.get("tick_volume") or 0.0)
            bars.append([ts, o, h, l, c, volume])
            sp = row.get("spread_price")
            if sp not in (None, ""):
                try:
                    value = float(sp)
                except ValueError:
                    value = 0.0
            else:
                try:
                    value = float(row.get("spread_points") or 0.0) * point
                except ValueError:
                    value = 0.0
            if value > 0:
                spreads.append(value)

    bars.sort(key=lambda b: b[0])
    if not bars:
        raise ValueError("no usable OHLC rows")
    spread = statistics.median(spreads) if spreads else 0.0
    return bars, spread, spec


def spec_economics(spec: dict[str, Any], digits: int) -> tuple[float, int, float, float]:
    """Return (usd_per_price_unit, digits, volume_min, volume_step)."""
    tick_value = float(spec.get("trade_tick_value") or spec.get("trade_tick_value_profit") or 0.0)
    tick_size = float(spec.get("trade_tick_size") or spec.get("point") or 0.0)
    if tick_value > 0 and tick_size > 0:
        usd_per_price_unit = tick_value / tick_size
    else:
        usd_per_price_unit = float(spec.get("trade_contract_size") or 0.0)
    if usd_per_price_unit <= 0:
        raise ValueError("cannot derive USD per price unit from spec; pass --usd-per-price-unit")
    return (
        usd_per_price_unit,
        int(spec.get("digits") or digits),
        float(spec.get("volume_min") or 0.01),
        float(spec.get("volume_step") or 0.01),
    )


def replay(
    *,
    symbol: str,
    bars: list[list[float]],
    spread: float,
    usd_per_price_unit: float,
    digits: int,
    volume_min: float,
    volume_step: float,
    risk_mult: float,
    model: str,
    max_bars: int,
    progress_every: int,
    reset_on_gap: bool = False,
    window_start: float = 0.0,
    window_end: float = 0.0,
) -> dict[str, Any]:
    clean = clean_ohlcv_bars(bars)
    if max_bars and len(clean) > max_bars:
        clean = clean[-max_bars:]
    if len(clean) < 200:
        return {"ok": False, "reason": f"only {len(clean)} bars", "trades": 0, "net_pnl_usd": 0.0}

    price_scale = max(float(spread) / GOLD_REF_SPREAD, 1e-7)
    lot_scale, _real_vsnap_lot, _actual_sl_usd, _clamped = compute_risk_parity_lot_scale(
        price_scale=price_scale,
        usd_per_price_unit=usd_per_price_unit,
        volume_min=volume_min,
        volume_step=volume_step,
    )
    eng = NormalizedAllWeatherV5(
        symbol=symbol,
        price_scale=price_scale,
        usd_per_price_unit=usd_per_price_unit,
        lot_scale=lot_scale,
        digits=digits,
        volume_min=volume_min,
        volume_step=volume_step,
        initial_capital_usd=1000.0,
        engine_version="v5",
        risk_multiplier=float(risk_mult),
        allow_partial_split=True,
        active_hours_srv=None,
        wave_model=model,
    )

    avg_bar_rng = max(
        sum(max(0.0, float(b[2]) - float(b[3])) for b in clean[: min(200, len(clean))])
        / min(200, len(clean)),
        spread,
    )

    seed_n = min(120, max(30, len(clean) // 6))
    eng.seed_m1_bars(clean[:seed_n], server_now_ts=float(clean[seed_n - 1][0]) + 60.0, spread=spread)

    m1_win: deque[list[float]] = deque(clean[:seed_n], maxlen=200)
    prev_bar_ts = float(clean[seed_n - 1][0])
    last_bid = float(clean[seed_n - 1][4]) - 0.5 * spread
    last_ask = float(clean[seed_n - 1][4]) + 0.5 * spread

    for index, bar in enumerate(clean[seed_n:], start=1):
        bts = float(bar[0])
        o, h, low, c = float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
        if o <= 0.0 or h < low:
            continue

        gap = bts - prev_bar_ts
        if gap > 7200.0:
            # Close at the last quote of the old session, then keep engine state.
            # Live never calls reset_segment() at a session gap; it only resets
            # when a frozen quote thaws. Resetting here made the replay overtrade
            # the first minutes after every open.
            eng.close_open(prev_bar_ts + 59.0, last_bid, last_ask, reason="session_gap")
        if reset_on_gap and gap > 300.0:
            eng.reset_segment()

        m1_ctx = analyze_scale_free_m1_context(list(m1_win), server_now_ts=bts)

        bar_rng = max(0.0, h - low)
        sp_bar = spread * (1.15 if bar_rng > 3.0 * avg_bar_rng else 1.0)
        half_sp = 0.5 * sp_bar

        path_px = (o, low, h, c) if c >= o else (o, h, low, c)
        tick_index = 0
        for seg in range(3):
            a_px, z_px = path_px[seg], path_px[seg + 1]
            for step in range(4):
                mid = a_px + (z_px - a_px) * ((step + 1) / 4.0)
                bid = mid - half_sp
                ask = mid + half_sp
                if bid > 0.0:
                    eng.on_tick(ts=bts + tick_index * 5.0, bid=bid, ask=ask, m1_context=m1_ctx)
                    last_bid, last_ask = bid, ask
                tick_index += 1

        m1_win.append(bar)
        prev_bar_ts = bts
        if progress_every and index % progress_every == 0:
            print(
                f"  [{symbol}] {index}/{len(clean) - seed_n} bars  "
                f"{datetime.fromtimestamp(bts, tz=timezone.utc):%Y-%m-%d %H:%M}",
                file=sys.stderr,
                flush=True,
            )

    eng.close_open(prev_bar_ts + 59.0, last_bid, last_ask, reason="eof_replay")

    waves = eng.waves_closed
    if window_start:
        waves = [w for w in waves if float(w.get("opened_at") or 0.0) >= window_start]
    if window_end:
        waves = [w for w in waves if float(w.get("opened_at") or 0.0) < window_end]
    wins = [w for w in waves if float(w.get("net_pnl_usd") or 0.0) > 0]
    losses = [w for w in waves if float(w.get("net_pnl_usd") or 0.0) < 0]
    gross_win = sum(float(w.get("net_pnl_usd") or 0.0) for w in wins)
    gross_loss = abs(sum(float(w.get("net_pnl_usd") or 0.0) for w in losses))
    net = round(gross_win - gross_loss, 2)

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for wave in waves:
        equity += float(wave.get("net_pnl_usd") or 0.0)
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)

    return {
        "ok": True,
        "symbol": symbol,
        "bars": len(clean),
        "first_bar_utc": datetime.fromtimestamp(clean[0][0], tz=timezone.utc).isoformat(),
        "last_bar_utc": datetime.fromtimestamp(clean[-1][0], tz=timezone.utc).isoformat(),
        "spread_median_price": round(spread, 8),
        "usd_per_price_unit": round(usd_per_price_unit, 8),
        "digits": digits,
        "price_scale": round(price_scale, 8),
        "lot_scale": round(lot_scale, 6),
        "model": model,
        "risk_mult": risk_mult,
        "trades": len(waves),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100.0 * len(wins) / len(waves), 1) if waves else 0.0,
        "net_pnl_usd": net,
        "avg_per_trade": round(net / len(waves), 2) if waves else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "max_dd_usd": round(max_dd, 2),
        "engines": dict(Counter(str(w.get("engine_label") or w.get("engine") or "?") for w in waves)),
        "waves": waves,
    }


def report(result: dict[str, Any], hour_tz: str) -> None:
    if not result.get("ok"):
        print(f"{result.get('symbol', '?')}: SKIPPED — {result.get('reason')}")
        return
    print(f"\n=== {result['symbol']} ===")
    print(
        f"bars={result['bars']:,}  {result['first_bar_utc'][:16]} .. {result['last_bar_utc'][:16]} UTC  "
        f"spread_med={result['spread_median_price']:.6f}  usd/price={result['usd_per_price_unit']:.4f}"
    )
    print(
        f"trades={result['trades']}  W/L={result['wins']}/{result['losses']}  "
        f"win={result['win_rate_pct']}%  net={result['net_pnl_usd']:+.2f}$  "
        f"avg={result['avg_per_trade']:+.2f}$  PF={result['profit_factor']}  maxDD={result['max_dd_usd']:.2f}$"
    )

    tz = ZoneInfo(hour_tz)
    by_month: dict[str, float] = defaultdict(float)
    by_hour: dict[int, list[float]] = defaultdict(list)
    for wave in result["waves"]:
        closed = datetime.fromtimestamp(float(wave.get("closed_at") or 0.0), tz=timezone.utc)
        opened = datetime.fromtimestamp(float(wave.get("opened_at") or 0.0), tz=timezone.utc)
        by_month[closed.strftime("%Y-%m")] += float(wave.get("net_pnl_usd") or 0.0)
        by_hour[opened.astimezone(tz).hour].append(float(wave.get("net_pnl_usd") or 0.0))

    print("monthly: " + "  ".join(f"{m}:{v:+.0f}" for m, v in sorted(by_month.items())))
    print(f"entry hours ({hour_tz}):")
    for hour in sorted(by_hour):
        vals = by_hour[hour]
        wins_h = sum(1 for v in vals if v > 0)
        print(
            f"  {hour:02d}:00  n={len(vals):4d}  win={100.0 * wins_h / len(vals):5.1f}%  "
            f"net={sum(vals):+9.1f}$"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline V5 replay on MT5 M1 CSV (ORDERS=0).")
    parser.add_argument("--csv", action="append", default=[], required=True, help="M1 CSV or CSV.GZ (repeatable)")
    parser.add_argument("--symbol", default="", help="override symbol name (single CSV only)")
    parser.add_argument("--model", default="v5_m5_pullback", help="engine model (default v5_m5_pullback)")
    parser.add_argument("--risk-mult", type=float, default=1.0)
    parser.add_argument("--max-bars", type=int, default=0, help="replay only the last N bars (0 = all)")
    parser.add_argument("--progress-every", type=int, default=25000, help="progress line every N bars (0 = quiet)")
    parser.add_argument("--hours-tz", default="Asia/Tehran")
    parser.add_argument("--reset-on-gap", action="store_true",
                        help="reset engine state at >5min gaps (old scan behaviour; NOT what live does)")
    parser.add_argument("--start", default="", help="report trades opened on/after this UTC date (warm-up still uses all earlier bars)")
    parser.add_argument("--end", default="", help="report trades opened before this UTC date")
    parser.add_argument("--usd-per-price-unit", type=float, default=0.0,
                        help="fallback when the .spec.json is missing")
    parser.add_argument("--out", default="", help="write full JSON result here")
    args = parser.parse_args(argv)

    results: list[dict[str, Any]] = []
    for raw in args.csv:
        path = Path(raw).expanduser()
        if not path.exists():
            print(f"[ERROR] CSV not found: {path}", file=sys.stderr)
            return 2
        symbol = args.symbol or path.name.split("_m1")[0].replace(".csv.gz", "").replace(".csv", "")
        try:
            bars, spread, spec = load_csv(path)
            symbol = str(spec.get("symbol") or symbol)
            start_ts = (
                datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
                if args.start else 0.0
            )
            end_ts = (
                datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
                if args.end else 0.0
            )
            if spread <= 0:
                print(f"[ERROR] {path}: no positive spread column", file=sys.stderr)
                return 2
            digits = len(str(float(bars[0][4])).split(".")[-1]) if "." in str(bars[0][4]) else 2
            usd_per_price_unit, digits, volume_min, volume_step = spec_economics(spec, digits)
            if args.usd_per_price_unit:
                usd_per_price_unit = args.usd_per_price_unit
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"[ERROR] {path}: {exc}", file=sys.stderr)
            return 2

        print(f"[INFO] {symbol}: { len(bars):,} bars, median spread {spread:.6f}", file=sys.stderr, flush=True)
        result = replay(
            symbol=symbol,
            bars=bars,
            spread=spread,
            usd_per_price_unit=usd_per_price_unit,
            digits=digits,
            volume_min=volume_min,
            volume_step=volume_step,
            risk_mult=args.risk_mult,
            model=args.model,
            max_bars=args.max_bars,
            progress_every=args.progress_every,
            reset_on_gap=args.reset_on_gap,
            window_start=start_ts,
            window_end=end_ts,
        )
        results.append(result)
        report(result, args.hours_tz)

    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        print(f"[INFO] JSON: {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
