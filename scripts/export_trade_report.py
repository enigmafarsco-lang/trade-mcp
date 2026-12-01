#!/usr/bin/env python3
"""Export a self-contained TRADE REPORT (entry→exit, ticks, engine, bid/ask, exit_reason)
for the user's flagged trades — the artifact the code reviewer asked for.

Everything is printed as plain text so it can be copy-pasted into a code review:
  * engine name / venue / wave_id / regime / exit_reason (from the live ledger, if given)
  * entry & exit prices WITH the nearest tick's bid/ask
  * hold_seconds, volume, net P&L, MFE/MAE in $ (scanned from raw ticks)
  * the closed M1 bars covering the position with body sign and the causal impulse value
  * stop_final (from the owner's report; the live ledger does not store it)

Usage (on the user's machine):
    PYTHONPATH=src python3 scripts/export_trade_report.py \\
        --logs-dir /media/joshua/SATA500/Trade/trade-mcp/logs ~/trade-mcp-live/logs \\
        --ledger ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl
    # همهٔ معاملات یک بازه:
    ... --all --since 2026-11-30 --symbol XAUUSD_i --limit 50
No code is changed, no order is placed, nothing in Studio is touched.
"""

from __future__ import annotations

import argparse
import json
import sys
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from audit_flagged_examples import EXAMPLES, build_m1  # noqa: E402
from audit_m1_slope_examples import discover, load_ticks  # noqa: E402
from trade_mcp.m1_momentum import atr_series, compute_m1_impulse  # noqa: E402


def nearest_tick(ticks, ts):
    ts_list = [t[0] for t in ticks]
    i = bisect_left(ts_list, ts)
    best = None
    for j in (i - 1, i):
        if 0 <= j < len(ticks):
            d = abs(ticks[j][0] - ts)
            if best is None or d < best[1]:
                best = (ticks[j], d)
    return best[0] if best else None


def fmt_ts(ep) -> str:
    return datetime.fromtimestamp(float(ep), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def atr_now(closed, period: int = 14) -> float:
    if len(closed) < period + 1:
        return 0.0
    vals = [float(v) if v is not None else 0.0 for v in atr_series(closed[-60:], period=period)]
    return vals[-1] if vals else 0.0


def usd_unit(symbol: str, override: float | None) -> float:
    if override is not None:
        return float(override)
    return 100.0 if symbol.upper().startswith("XAUUSD") else 1.0


def load_ledger(path):
    rows = []
    with Path(path).open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and isinstance(row.get("wave"), dict):
                row = row["wave"]
            if isinstance(row, dict):
                rows.append(row)
    return rows


def find_ledger_row(rows, symbol, opened_at, tol=5.0):
    best, best_d = None, tol
    for r in rows:
        if str(r.get("symbol")) != symbol:
            continue
        try:
            ep = float(r.get("opened_at"))
        except (TypeError, ValueError):
            continue
        d = abs(ep - float(opened_at))
        if d <= best_d:
            best, best_d = r, d
    return best


def print_trade(idx, t, ticks, ledger_row, usd_unit_v: float, bars_n: int):
    if isinstance(t, dict):
        symbol, side = t["symbol"], str(t.get("side", "?"))
        opened_at, closed_at = float(t["opened_at"]), float(t.get("closed_at", t["opened_at"]))
        avg_entry = float(t.get("avg_entry", 0.0))
        exit_px = float(t.get("exit_price", avg_entry))
        vol = float(t.get("total_volume", 0.0))
        pnl = float(t.get("net_pnl_usd", 0.0))
        hold = t.get("hold_seconds")
        reason = t.get("exit_reason", "?")
        engine = t.get("engine", "?")
        venue = t.get("venue", "?")
        wave = t.get("wave_id", "?")
        regime = t.get("regime", "?")
        stop = t.get("stop_final", "(ledger ندارد)")
        name = f"wave={wave}"
    else:  # EXAMPLES tuple
        name, symbol, opened_at, side, avg_entry, stop, vol, unit, pnl = t
        closed_at = None
        exit_px = None
        hold = None
        reason = "?"
        engine = "؟ (ledger داده نشده)"
        venue = "?"
        wave = "؟"
        regime = "؟"
        usd_unit_v = usd_unit_v if unit is None else float(unit)
    if ledger_row is not None:
        engine = ledger_row.get("engine", engine)
        venue = ledger_row.get("venue", venue)
        wave = ledger_row.get("wave_id", wave)
        regime = ledger_row.get("regime", regime)
        reason = ledger_row.get("exit_reason", reason)
        hold = ledger_row.get("hold_seconds", hold)
        if closed_at is None:
            closed_at = float(ledger_row.get("closed_at") or opened_at)
            exit_px = float(ledger_row.get("exit_price") or exit_px or avg_entry)
            pnl = float(ledger_row.get("net_pnl_usd") or pnl)
            vol = float(ledger_row.get("total_volume") or vol)

    sign = 1.0 if side == "buy" else -1.0
    et = nearest_tick(ticks, opened_at) if ticks else None
    xt = nearest_tick(ticks, closed_at) if (ticks and closed_at is not None) else None
    print("=" * 74)
    print(f"[{idx}] {name}  {symbol}  {side.upper()}  engine={engine}  venue={venue}  regime={regime}  wave={wave}")
    et_str = f"bid={et[1]:.2f} ask={et[2]:.2f}" if et else "تیکی نبود"
    xt_str = f"bid={xt[1]:.2f} ask={xt[2]:.2f}" if xt else "تیکی نبود"
    print(f"ورود : {fmt_ts(opened_at)}  @ {avg_entry}   ({et_str})")
    if closed_at is not None:
        print(f"خروج : {fmt_ts(closed_at)}  @ {exit_px}   ({xt_str})")
    print(f"استاپ: {stop}   exit_reason={reason}   hold={hold}s   حجم={vol}   P&L={pnl:+.2f}$   واحد={usd_unit_v}")

    # --- MFE / MAE + M1 bars ---
    if ticks and closed_at is not None:
        ts_index = [t_[0] for t_ in ticks]
        i0 = bisect_left(ts_index, opened_at)
        i1 = bisect_left(ts_index, closed_at)
        mfe_px = mae_px = 0.0
        for j in range(i0, min(i1 + 1, len(ticks))):
            t_, b, a = ticks[j]
            mark = b if sign == 1 else a
            fav = (mark - avg_entry) * sign
            mfe_px = max(mfe_px, fav)
            mae_px = min(mae_px, fav)
        print(f"MFE  : {mfe_px * vol * usd_unit_v:+.2f}$   MAE: {mae_px * vol * usd_unit_v:+.2f}$  (اسکن {i1 - i0 + 1} تیک)")
        m1 = build_m1(ticks)
        e_min = int(opened_at // 60) * 60
        c_min = int(closed_at // 60) * 60
        shown = [b_ for b_ in m1 if e_min <= int(b_[0]) <= c_min][-bars_n:]
        print(f"کندل‌های M1 بسته‌شده در بازه ({len(shown)}):")
        for k, b_ in enumerate(shown):
            hm = datetime.fromtimestamp(b_[0], tz=timezone.utc).strftime("%H:%M")
            body = float(b_[4]) - float(b_[1])
            closed = m1[: m1.index(b_) + 1]
            atr_v = atr_now(closed)
            imp = compute_m1_impulse(closed, atr_v) if atr_v > 0 else 0
            print(f"  {hm}  O={b_[1]:.2f} H={b_[2]:.2f} L={b_[3]:.2f} C={b_[4]:.2f}  body={body:+.2f}  impulse={imp:+d}")
    print()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", nargs="*", default=[])
    ap.add_argument("--ledger", nargs="+", default=None,
                   help="یک یا چند فایل ژورنال/لاگ معامله (مثلاً gold_demo_v5_trades.jsonl و multi_symbol_aw_v5_trades.jsonl با هم)")
    ap.add_argument("--example", action="append", default=None, help="نام مثال (قابل تکرار)؛ پیش‌فرض: همهٔ EXAMPLES")
    ap.add_argument("--all", action="store_true", help="همهٔ ردیف‌های ژورنال در بازه (با --since/--until/--symbol/--limit)")
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    ap.add_argument("--symbol", default=None)
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--usd-unit", type=float, default=None)
    ap.add_argument("--bars", type=int, default=8)
    args = ap.parse_args()

    ledger_rows = []
    for _lf in (args.ledger or []):
        ledger_rows.extend(load_ledger(_lf))
    tick_cache: dict[str, list] = {}

    def ticks_for(sym):
        if sym not in tick_cache:
            files = discover([Path(d) for d in args.logs_dir], sym) if args.logs_dir else []
            tick_cache[sym] = load_ticks(files) if files else []
            print(f"# {sym}: {len(files)} فایل تیک، {len(tick_cache[sym])} تیک")
        return tick_cache[sym]

    if args.all:
        lo = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() if args.since else None
        hi = datetime.strptime(args.until, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() + 86400.0 if args.until else None
        picked, engines = [], Counter()
        for r in sorted(ledger_rows, key=lambda r: float(r.get("opened_at") or 0.0)):
            ep = float(r.get("opened_at") or 0.0)
            if lo and ep < lo: continue
            if hi and ep >= hi: continue
            if args.symbol and str(r.get("symbol")) != args.symbol: continue
            picked.append(r)
            engines[str(r.get("engine"))] += 1
            if len(picked) >= args.limit:
                break
        for i, r in enumerate(picked, 1):
            sym = str(r.get("symbol"))
            print_trade(i, r, ticks_for(sym), None, usd_unit(sym, args.usd_unit), args.bars)
        print(f"# مجموع موتورها در این بازه: {dict(engines)}")
        return 0

    wanted = args.example or [ex[0] for ex in EXAMPLES]
    ledger_by_symbol: dict[str, list] = {}
    for r in ledger_rows:
        ledger_by_symbol.setdefault(str(r.get("symbol")), []).append(r)
    idx = 0
    for ex in EXAMPLES:
        if ex[0] not in wanted:
            continue
        idx += 1
        sym = ex[1]
        ticks = ticks_for(sym)
        row = find_ledger_row(ledger_by_symbol.get(sym, []), sym, ex[2])
        if row is None:
            print(f"# هشدار: ردیف ژورنال برای {ex[0]} با opened_at≈{ex[2]} پیدا نشد (engine=؟)\n")
        print_trade(idx, ex, ticks, row, usd_unit(sym, args.usd_unit), args.bars)
    print("# گزارش برای بازبین کد — همهٔ priceها از تیک‌های خام؛ P&L/engine/exit_reason از ژورنال؛ هیچ کدی تغییر نکرده.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
