#!/usr/bin/env python3
"""ENTRY-SIDE tick verdict on the user's flagged trades — the other half of the fix question.

The exit-side verdict (audit_flagged_examples.py) proved that cutting AFTER entry is a net
loss across his days (winners cut on trend days). This tool answers the remaining question
with the same ledger-truth data:

    Would a CAUSAL entry-side filter — evaluated at the signal second from strictly
    closed M1 bars — have skipped the losing entries WITHOUT skipping the winners?

Rules evaluated (all strictly causal, using only bars that closed BEFORE the entry bar):
  R_A  counter 3-bar impulse right before entry        (impulse == -sgn)
  R_B  last closed bar: |body| >= move_atr x ATR against the trade direction
  R_C  last 3 closed bars all strictly against the trade direction (any size)

Usage (on the user's machine):
    PYTHONPATH=src python3 scripts/audit_entry_context.py \\
        --logs-dir /media/joshua/SATA500/Trade/trade-mcp/logs ~/trade-mcp-live/logs
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp.m1_momentum import atr_series, compute_m1_impulse  # noqa: E402
from audit_m1_slope_examples import discover, load_ticks  # noqa: E402
from audit_flagged_examples import EXAMPLES, build_m1  # noqa: E402


def _atr_now(closed, period: int = 14) -> float:
    if len(closed) < period + 1:
        return 0.0
    vals = [float(v) if v is not None else 0.0
            for v in atr_series(closed[-60:], period=period)]
    return vals[-1] if vals else 0.0


def evaluate_entry(ex, ticks, move_atr: float = 1.2):
    name, sym, entry_ts, side, avg_entry, stop, vol, usd_unit, actual = ex
    sgn = 1 if side == "buy" else -1
    bars = build_m1(ticks)
    entry_min = int(entry_ts // 60) * 60
    close_idx = None
    for i, b in enumerate(bars):
        if int(b[0]) == entry_min:
            close_idx = i
            break
    if close_idx is None:
        return {"name": name, "error": "entry minute not found in tick stream"}
    closed = bars[:close_idx]  # strictly closed bars before the entry bar (causal)
    atr_now = _atr_now(closed)
    impulse_pre = compute_m1_impulse(closed, atr_now, move_atr=move_atr)
    last3 = closed[-3:]
    last1 = closed[-1] if closed else None
    # R_B: last closed bar body against, big enough
    rb_block = False
    if last1 is not None and atr_now > 0.0:
        body = float(last1[4]) - float(last1[1])
        if (-sgn) * body > 0.0 and abs(body) >= move_atr * atr_now:  # body opposes trade side
            rb_block = True
    # R_C: last 3 closed bars all strictly against
    rc_block = False
    if len(last3) == 3:
        if sgn == 1:
            rc_block = all(float(b[4]) < float(b[1]) for b in last3)
        else:
            rc_block = all(float(b[4]) > float(b[1]) for b in last3)
    ra_block = (impulse_pre == -sgn)
    return {
        "name": name, "sym": sym, "actual_pnl": actual,
        "side": side, "entry_ts": entry_ts, "close_idx": close_idx,
        "atr_now": atr_now, "impulse_pre": impulse_pre,
        "rules": {"R_A": ra_block, "R_B": rb_block, "R_C": rc_block},
        "bars_ctx": bars, "closed": closed,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", nargs="+", default=[str(ROOT / "logs")])
    ap.add_argument("--move-atr", type=float, default=1.2)
    ap.add_argument("--context-bars", type=int, default=8)
    args = ap.parse_args()

    logs = [Path(d) for d in args.logs_dir]
    cache: dict[str, list] = {}
    for ex in EXAMPLES:
        sym = ex[1]
        if sym not in cache:
            files = discover(logs, sym)
            cache[sym] = load_ticks(files) if files else []
            print(f"{sym}: {len(files)} فایل، {len(cache[sym])} تیک")

    results = []
    for ex in EXAMPLES:
        ticks = cache[ex[1]]
        print()
        entry_day = datetime.fromtimestamp(ex[2], tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        print(f"--- {ex[0]}  {ex[1]}  {entry_day}  {ex[3].upper()} @ {ex[4]}  actual {ex[8]:+.2f}$ ---")
        if not ticks:
            print("    داده‌ای نیست")
            continue
        res = evaluate_entry(ex, ticks, move_atr=args.move_atr)
        results.append(res)
        if "error" in res:
            print(f"    خطا: {res['error']}")
            continue
        print(f"    ATR(1m) قبل از ورود≈{res['atr_now']:.2f}  impulse_pre={res['impulse_pre']:+d}  (بسته‌شده‌های قبل از کندل ورود)")
        lo = max(0, res["close_idx"] - args.context_bars)
        for i in range(lo, res["close_idx"] + 1):
            b = res["bars_ctx"][i]
            hm = datetime.fromtimestamp(b[0], tz=timezone.utc).strftime("%H:%M")
            body = float(b[4]) - float(b[1])
            tag = "  << ENTRY" if i == res["close_idx"] else ("  (closed)" if i < res["close_idx"] else "")
            print(f"      {hm}  O={b[1]:.2f} H={b[2]:.2f} L={b[3]:.2f} C={b[4]:.2f}  body={body:+.2f}{tag}")
        print(f"    R_A (impulse قبل): {'بلاک' if res['rules']['R_A'] else 'عبور'}   "
              f"R_B (کندل بزرگ مخالف): {'بلاک' if res['rules']['R_B'] else 'عبور'}   "
              f"R_C (۳ کندل همه مخالف): {'بلاک' if res['rules']['R_C'] else 'عبور'}")

    print()
    print("=== جمع‌بندیِ قوانین (فقط معاملاتی که تیک دارند) ===")
    for rule in ("R_A", "R_B", "R_C"):
        blocked = [r for r in results if "error" not in r and r["rules"][rule]]
        saved = -sum(r["actual_pnl"] for r in blocked if r["actual_pnl"] < 0)
        lost = sum(r["actual_pnl"] for r in blocked if r["actual_pnl"] > 0)
        names = ", ".join(r["name"] for r in blocked) or "—"
        print(f"  {rule}: بلاک → {names}")
        print(f"       لُسرهای جلوگیری‌شده {saved:+.2f}$  |  برنده‌های ازدست‌رفته {lost:+.2f}$  |  خالص {saved - lost:+.2f}$")
    print()
    print("قاعده: قانونی که برنده‌ها را هم بلاک کند رد است؛ قانونی که همهٔ لُسرها را بلاک و برنده‌ها را حفظ کند، تست ۴–۵ روزهٔ بعدی است.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
