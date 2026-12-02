#!/usr/bin/env python3
"""BE/trail management A/B — how much do the winners give back between MFE and exit?

Item 6 of the 2026-12-01 fix list (the winners' actual leak): NAS_0425 MFE ~+$124 → exit
+$5.50; NAS_1910 MFE ~+$88 → exit +$3.20. Two things are quantified here, both on the
merged ticks + offline replay (phase-divergent, indicative — never a deploy step):

  PART 1 — give-back scan (arm = S_OLD baseline): for every replay trade, scan the raw
     ticks between opened_at and closed_at and measure MFE (max favorable excursion)
     vs the realized exit. Reports aggregate give-back and the worst offenders.

  PART 2 — parameter sweep (default arms vs S_OLD): the engine's built-in BE lock
     (be_arm_atr / be_lock_atr) and Chandelier trail (trail_arm_atr / trail_dist_atr)
     are replayed over ALL available days; prints day totals and Δ vs baseline.

Arms (override with --arms):
  S_OLD      baseline (engine defaults: be_arm 1.5 / be_lock 0.20 / tr_arm 2.2 / tr_dist 1.6)
  BE_ARM_10  arm the BE lock after +1.0xATR favorable (was 1.5)
  BE_ARM_20  arm the BE lock after +2.0xATR favorable
  BE_LOCK_00 lock BE at entry exactly (was +0.20xATR)
  BE_LOCK_05 lock BE at +0.50xATR above entry
  TR_ARM_16  arm trailing earlier (1.6xATR, was 2.2)
  TR_ARM_30  arm trailing later (3.0xATR)
  TR_DST_12  tighter chandelier (1.2xATR, was 1.6)
  TR_DST_22  wider chandelier (2.2xATR)
  BE_TIGHT   BE_ARM_10 + TR_DST_12 combined
  TR_DST_30  widest chandelier probe (3.0xATR)
  TR_WIDE_LATE  arm later (3.0xATR) + dist 2.2xATR

Usage (on the user's machine):
    PYTHONPATH=src python3 scripts/audit_be_trail.py \\
        --logs-dir /media/joshua/SATA500/Trade/trade-mcp/logs ~/trade-mcp-live/logs
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from audit_m1_slope_examples import discover, load_ticks, replay_symbol  # noqa: E402

DEFAULT_SWEEP = ["BE_ARM_10", "BE_ARM_20", "BE_LOCK_00", "BE_LOCK_05",
                 "TR_ARM_16", "TR_ARM_30", "TR_DST_12", "TR_DST_22", "BE_TIGHT",
                 "TR_DST_30", "TR_WIDE_LATE"]


def _usd_unit(symbol: str, override: float | None) -> float:
    if override is not None:
        return float(override)
    return 100.0 if symbol.upper().startswith("XAUUSD") else 1.0


def giveback_scan(symbol: str, files, trades, usd_unit: float) -> None:
    ticks = load_ticks(files)
    ts_index = [t[0] for t in ticks]
    print(f"=== give-back scan {symbol}: {len(trades)} replay trades, {len(ticks)} ticks ===")
    rows = []
    for t in trades:
        ep, cp = float(t.get("opened_at") or 0.0), float(t.get("closed_at") or 0.0)
        if cp <= ep:
            continue
        i0, i1 = bisect_left(ts_index, ep), bisect_right(ts_index, cp)
        if i1 <= i0:
            continue
        side = str(t.get("side"))
        entry = float(t.get("avg_entry") or 0.0)
        exit_px = float(t.get("exit_price") or entry)
        vol = float(t.get("total_volume") or 0.0)
        if side == "buy":
            best = max((t_[1] for t_ in ticks[i0:i1]), default=entry)
            fav = best - entry
            realized_px = exit_px - entry
        else:
            best = min((t_[2] for t_ in ticks[i0:i1]), default=entry)
            fav = entry - best
            realized_px = entry - exit_px
        unit = _usd_unit(symbol, usd_unit)
        mfe_usd = fav * vol * unit
        give = (fav - realized_px) * vol * unit
        rows.append((t, mfe_usd, give, float(t.get("net_pnl_usd") or 0.0)))
    wins = [r for r in rows if r[3] > 0.0]
    loses = [r for r in rows if r[3] <= 0.0]
    if rows:
        print(f"  بردها: n={len(wins)}  MFE Σ={sum(r[1] for r in wins):+.2f}$  "
              f"realized Σ={sum(r[3] for r in wins):+.2f}$  "
              f"give-back Σ={sum(r[2] for r in wins):+.2f}$  avg={sum(r[2] for r in wins) / max(1, len(wins)):+.2f}$/برد")
        print(f"  باخت‌ها: n={len(loses)}  realized Σ={sum(r[3] for r in loses):+.2f}$")
        by_reason = Counter(str(r[0].get("exit_reason")) for r in rows)
        print(f"  دلایل خروج: {dict(by_reason)}")
        big = sorted(wins, key=lambda r: r[2], reverse=True)[:10]
        print("  بزرگ‌ترین give-backها (بردهایی که بیشتر به MFE نرسیدند):")
        for t, mfe, give, pnl in big:
            ct = datetime.fromtimestamp(float(t.get("opened_at") or 0.0), tz=timezone.utc).strftime("%m-%d %H:%M")
            print(f"    wave={t.get('wave_id')}  {ct} UTC  {str(t.get('side')).upper():4s}  MFE={mfe:+.2f}$  exit={pnl:+.2f}$  give-back={give:+.2f}$  ({t.get('exit_reason')})")
    print()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", nargs="+", default=[str(ROOT / "logs")])
    ap.add_argument("--symbols", nargs="*", default=["XAUUSD_i", "US30_i", "NAS100_i"])
    ap.add_argument("--arms", nargs="*", default=DEFAULT_SWEEP,
                    help=f"پارامترهای BE/trail برای ریپلی (پیش‌فرض: {' '.join(DEFAULT_SWEEP)})")
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--usd-unit", type=float, default=None,
                    help="override واحد دلاری هر نقطه (پیش‌فرض: طلا 100، بقیه 1.0)")
    args = ap.parse_args()

    logs = [Path(d) for d in args.logs_dir]
    baseline_cache: dict[str, dict] = {}
    print("### BASELINE (S_OLD) + give-back scan")
    for symbol in args.symbols:
        files = discover(logs, symbol)
        if not files:
            print(f"{symbol}: فایلی نیست\n")
            continue
        res = replay_symbol(symbol, files, "S_OLD", args.risk_mult)
        baseline_cache[symbol] = res
        per_day = "  ".join(f"{d}:{v:+.2f}" for d, v in sorted(res["per_day"].items()))
        print(f"S_OLD    {symbol:12s} {per_day}  TOTAL {res['total']:+.2f}")
        giveback_scan(symbol, files, res["trades"], args.usd_unit)

    print("### SWEEP vs baseline (DAY TOTALS, زنجیره‌ای)")
    for arm in args.arms:
        row_tot, row_per_sym = [], []
        for symbol in args.symbols:
            files = discover(logs, symbol)
            if not files:
                continue
            res = replay_symbol(symbol, files, arm, args.risk_mult)
            base = baseline_cache.get(symbol, {}).get("total", 0.0)
            delta = res["total"] - base
            reasons = Counter(str(t.get("exit_reason")) for t in res["trades"])
            row_tot.append((symbol, res["total"], delta, dict(reasons)))
            per_day = "  ".join(f"{d}:{v:+.2f}" for d, v in sorted(res["per_day"].items()))
            print(f"{arm:9s} {symbol:12s} {per_day}  TOTAL {res['total']:+.2f}  ΔS_OLD {delta:+.2f}  exits {dict(reasons)}")
        if row_tot:
            s_tot = sum(r[1] for r in row_tot)
            s_delta = sum(r[2] for r in row_tot)
            print(f"{'':9s} {'ALL':12s} TOTAL {s_tot:+.2f}  ΔS_OLD {s_delta:+.2f}\n")

    print("هشدارها: ریپلی فاز-واگرا است (indicative)؛ بهبود در totals به‌تنهایی کافی نیست —")
    print("اگر arm بردها را زودتر ببندد، همان الگوی impulse تکرار می‌شود؛ حتماً ۱۲-۰۱ و days قوی را چک کن.")
    print("هیچ پارامتری بدون تأیید صریح تو در استودیو/لایو اعمال نمی‌شود.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
