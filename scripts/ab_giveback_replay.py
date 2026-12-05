#!/usr/bin/env python3
"""A/B the GIVE-BACK EXIT on real recorded ticks, with no new code to trust.

The ledger says which exit made the money: `hard_sl` 60 trades / -296.68 with a median
peak of 0.28 R and a 1.7% win rate, against `trail_sl` 34 trades / +264.42 at a 97.1%
win rate. If the peak is what separates them, then closing on a give-back from the peak
should move trades out of the losing bucket.

The engine already has that exit: `giveback_exit_atr`, default 0.0 (disabled). This
script replays the SAME recorded tape through the SAME engine N+1 times, changing only
that one number, so the difference is the exit and nothing else.

Read-only on the tape. ORDERS=0. Args are scrubbed so a leftover export cannot leak in.

  python3 ab_giveback_replay.py --logs-dir ~/trade-mcp-live/logs --symbols XAUUSD_i US30_i
  python3 ab_giveback_replay.py --logs-dir ~/trade-mcp-live/logs --symbols XAUUSD_i --values 0 0.6 0.9 1.2 1.5
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from statistics import median

SCRIPT_VERSION = "2026-12-04.2"

ROOT = Path(__file__).resolve().parents[1]
for _cand in (ROOT / "src", ROOT):
    if (_cand / "trade_mcp" / "__init__.py").exists():
        sys.path.insert(0, str(_cand))
        break

# Every switch that could change the baseline. Cleared so both arms share one starting
# point; only the give-back value is set explicitly, per arm.
_SCRUBBED = (
    "TRADE_MCP_SL_MIN_ATR",
    "TRADE_MCP_MAX_DAILY_LOSS_USD",
    "TRADE_MCP_STOP_STREAK_PAUSE_SEC",
    "TRADE_MCP_STOP_STREAK_COUNT",
    "TRADE_MCP_M5_RESEED_AFTER_GAP",
    "TRADE_MCP_GOLD_M5_COUNTER_STREAK",
    "TRADE_MCP_GOLD_M5_ATR_LEN",
)

from trade_mcp.m5_candle_trend_engine import (  # noqa: E402
    M5CandleTrendEngine,
    build_m5_pullback_config,
)
from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS  # noqa: E402


def scrub() -> list[str]:
    found = []
    for name in _SCRUBBED:
        if os.environ.pop(name, None) is not None:
            found.append(name)
    return found


def rows_of(path: Path):
    for line in path.read_text(errors="ignore").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        ts = float(r.get("ts") or 0.0)
        bid = float(r.get("bid") or 0.0)
        ask = float(r.get("ask") or 0.0)
        if ts > 0 and bid > 0 and ask > bid:
            yield ts, bid, ask, r.get("m1") or {}


def replay(path: Path, symbol: str, *, giveback: float, min_peak_atr: float, limit: int = 0) -> dict:
    spec = DEFAULT_ALPARI_SPECS.get(symbol)
    if spec is None:
        raise SystemExit(f"{symbol} not in DEFAULT_ALPARI_SPECS; refusing to invent a contract size.")
    cfg = build_m5_pullback_config(
        symbol=symbol,
        usd_per_price_unit=spec.usd_per_price_unit(0.0) if hasattr(spec, "usd_per_price_unit") else 100.0,
        volume_min=spec.volume_min,
        volume_step=spec.volume_step,
        digits=spec.digits,
    )
    cfg.giveback_exit_atr = float(giveback)
    cfg.giveback_min_peak_atr = float(min_peak_atr)
    eng = M5CandleTrendEngine(cfg=cfg)

    n = 0
    for ts, bid, ask, m1 in rows_of(path):
        eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=m1)
        n += 1
        if limit and n >= limit:
            break

    trades = list(eng.trades_closed)
    nets = [float(t.get("net_pnl_usd") or 0.0) for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    reasons = Counter(str(t.get("exit_reason") or "?") for t in trades)
    peaks = [float(t.get("peak_favorable") or 0.0) for t in trades]
    stops = [float(t.get("stop_at_entry") or 0.0) for t in trades]
    entries = [float(t.get("avg_entry") or 0.0) for t in trades]
    rs = []
    for p, s, e in zip(peaks, stops, entries):
        risk = abs(e - s)
        if risk > 0:
            rs.append(p / risk)
    avg_win = round(sum(wins) / len(wins), 2) if wins else None
    avg_loss = round(sum(losses) / len(losses), 2) if losses else None
    wr = len(wins) / len(trades) if trades else 0.0
    return {
        "giveback": giveback,
        "min_peak_atr": min_peak_atr,
        "ticks": n,
        "trades": len(trades),
        "net": round(sum(nets), 2),
        "wr": round(100.0 * wr, 1),
        "pf": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "expectancy": round(wr * (avg_win or 0.0) + (1 - wr) * (avg_loss or 0.0), 3) if trades else None,
        "peak_r_median": round(median(rs), 2) if rs else None,
        "peak_r_win_median": round(median([r for r, x in zip(rs, nets) if x > 0]), 2) if wins and rs else None,
        "peak_r_loss_median": round(median([r for r, x in zip(rs, nets) if x <= 0]), 2) if losses and rs else None,
        "by_reason": dict(reasons.most_common()),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="A/B the give-back exit on recorded ticks.")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--symbols", nargs="+", required=True)
    ap.add_argument("--values", nargs="+", type=float, default=[0.0, 0.5, 0.8, 1.1, 1.5])
    ap.add_argument("--min-peak-atr", type=float, default=0.8)
    ap.add_argument("--limit", type=int, default=0, help="stop after N ticks per file (0 = all)")
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args()

    for name in scrub():
        print(f"  [env] حذف شد: {name}", file=sys.stderr)
    if "TRADE_MCP_SL_MIN_ATR" in os.environ:
        raise SystemExit("TRADE_MCP_SL_MIN_ATR is still set; the floor would move both arms.")

    results = []
    bar = "=" * 92
    print(bar)
    print(f"A/B GIVE-BACK EXIT  —  same tape, one number changed   [v{SCRIPT_VERSION}]")
    print(bar)
    for sym in args.symbols:
        files = sorted(args.logs_dir.glob(f"s1_ticks_{sym}_*.jsonl"))
        if not files:
            print(f"  {sym}: هیچ فایل تیکی نیست — رد شد", file=sys.stderr)
            continue
        for f in files:
            print(f"\n  ── {f.name} ──", file=sys.stderr)
            print(
                f"  {'giveback':>9s} {'معامله':>7s} {'سود':>10s} {'برد':>7s} {'PF':>6s} "
                f"{'میانگین برد':>11s} {'میانگین باخت':>12s} {'peak برد':>9s} {'peak باخت':>10s}",
                file=sys.stderr,
            )
            for v in args.values:
                r = replay(f, sym, giveback=v, min_peak_atr=args.min_peak_atr, limit=args.limit)
                r["symbol"] = sym
                r["file"] = f.name
                results.append(r)
                pf = f"{r['pf']}" if r["pf"] is not None else "-"
                print(
                    f"  {v:9.2f} {r['trades']:7d} {r['net']:+10.2f} {r['wr']:6.1f}% {pf:>6s} "
                    f"{str(r['avg_win']):>11s} {str(r['avg_loss']):>12s} "
                    f"{str(r['peak_r_win_median']):>9s} {str(r['peak_r_loss_median']):>10s}",
                    file=sys.stderr,
                )

    dead = [r for r in results if r["trades"] == 0]
    if dead:
        syms_dead = sorted({r["symbol"] for r in dead})
        print()
        print(f"  [هشدار] {len(dead)} از {len(results)} اجرا صفر معامله داشت — روی این نمادها:")
        print(f"    {syms_dead}")
        print("    نتیجه درباره‌ی این نمادها هیچ نمی‌گوید. اگر همه‌ی اجراهای یک نماد صفر")
        print("    بود، آن نماد از جمع کنار گذاشته می‌شود، نه اینکه صفر حساب شود.")
    live = [r for r in results if r["trades"] > 0]
    if not live:
        print("هیچ نواری معامله نداد.", file=sys.stderr)
        return 2
    results = live

    # Dollars from this replay are NOT comparable to the live board: the replay sizes
    # with its own lot_scale, which came out ~37x smaller on the same symbols. Peak R is
    # dimensionless and therefore the only column that can be compared across the two.
    print()
    print("  ⚠ دلارهای این اسکریپت با قیمت‌های live قابل مقایسه نیستند (لات‌سایز متفاوت).")
    print("    ستون قابل مقایسه «peak R» است — بی‌بعد.")

    # Aggregate across symbols for each give-back value.
    print()
    print(bar)
    print("جمع همه نمادها")
    print(bar)
    print(
        f"  {'giveback':>9s} {'معامله':>7s} {'سود':>10s} {'برد':>7s} {'امید ریاضی':>12s} "
        f"{'peak برد':>9s} {'peak باخت':>10s}"
    )
    print("  " + "-" * 74)
    agg = []
    for v in args.values:
        sub = [r for r in results if r["giveback"] == v]
        n = sum(r["trades"] for r in sub)
        net = round(sum(r["net"] for r in sub), 2)
        # trades-weighted win rate
        wins = sum(round(r["wr"] / 100.0 * r["trades"]) for r in sub)
        wr = round(100.0 * wins / n, 1) if n else 0.0
        pw = [r["peak_r_win_median"] for r in sub if r["peak_r_win_median"] is not None]
        pl = [r["peak_r_loss_median"] for r in sub if r["peak_r_loss_median"] is not None]
        exp_ = round(net / n, 3) if n else None
        agg.append({"giveback": v, "trades": n, "net": net, "wr": wr, "expectancy": exp_})
        print(
            f"  {v:9.2f} {n:7d} {net:+10.2f} {wr:6.1f}% {str(exp_):>12s} "
            f"{str(round(median(pw), 2) if pw else None):>9s} {str(round(median(pl), 2) if pl else None):>10s}"
        )

    base = next((a for a in agg if a["giveback"] == 0.0), None)
    print()
    if base:
        print("  تغییر نسبت به خاموش (giveback = 0):")
        for a in agg:
            if a["giveback"] == 0.0:
                continue
            dn = a["net"] - base["net"]
            dt = a["trades"] - base["trades"]
            print(f"    {a['giveback']:.2f}: سود {dn:+.2f}   معامله {dt:+d}   برد {a['wr'] - base['wr']:+.1f} واحد")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps({"version": SCRIPT_VERSION, "runs": results, "aggregate": agg}, indent=2, ensure_ascii=False))
        print(f"\n  نوشتم: {args.json_out}")
    print()
    print("  آزمایش سمت راست جدول است: peak برد در برابر peak باخت.")
    print("  اگر peak باخت نزدیک صفر بماند، این قاعده کمکی نمی‌کند و باید رد شود.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
