#!/usr/bin/env python3
"""HOUR-OF-DAY P&L audit — is the 12-01 10:00–11:05 UTC cluster a regime or a bad morning?

Two independent modes (both causal, merged tick data or his live ledger):

  A) REPLAY (default): replays the M5_EMA_PULLBACK_PRO engine over the merged ticks
     per symbol (arm, default S_OLD) and buckets every replay trade by UTC entry
     hour. Phase-divergent vs live — indicative ONLY, never a deployable rule.
  B) LEDGER: --ledger FILE.jsonl buckets the LIVE trades by UTC hour. Accepted keys
     (first match wins, case-insensitive): time/ts/opened_at/open_time (epoch s,
     ms, or ISO-8601); pnl: net_pnl_usd|net_pnl|pnl|profit|result (number).

Usage (on the user's machine):
    PYTHONPATH=src python3 scripts/audit_hour_of_day.py \\
        --logs-dir /media/joshua/SATA500/Trade/trade-mcp/logs ~/trade-mcp-live/logs
    PYTHONPATH=src python3 scripts/audit_hour_of_day.py --ledger ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl
    PYTHONPATH=src python3 scripts/audit_hour_of_day.py --logs-dir ~/trade-mcp-live/logs --arms T_IMP_45
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from audit_m1_slope_examples import discover, load_ticks, replay_symbol  # noqa: E402

_TIME_KEYS = ("opened_at", "open_time", "time", "ts", "opened_utc", "open_utc")
_PNL_KEYS = ("net_pnl_usd", "net_pnl", "pnl", "profit", "result", "pnl_usd")


def _to_epoch(v) -> float | None:
    if isinstance(v, (int, float)):
        x = float(v)
        if x > 1e12:  # ms
            x /= 1000.0
        return x if x > 0 else None
    if isinstance(v, str):
        s = v.strip()
        try:
            x = float(s)
            return _to_epoch(x)
        except ValueError:
            pass
        for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
            try:
                return datetime.strptime(s.replace("Z", "+0000") if s.endswith("Z") and "%z" not in fmt else s, fmt).replace(tzinfo=timezone.utc).timestamp() if fmt.endswith("Z") else datetime.strptime(s, fmt).timestamp()
            except ValueError:
                continue
    return None


def _to_float(v) -> float | None:
    try:
        x = float(str(v).replace("$", "").replace(",", "").strip())
        return x if x == x else None  # NaN guard
    except (TypeError, ValueError):
        return None


def _day_bounds(since: str | None, until: str | None):
    def _ts(s, end=False):
        d = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return d.timestamp() + (86400.0 if end else 0.0)
    return (_ts(since) if since else None, _ts(until, end=True) if until else None)


def _bucket(trades, label, focus, lo=None, hi=None):
    if lo is not None or hi is not None:
        trades = [t for t in trades
                  if (lo is None or float(t.get("opened_at") or 0.0) >= lo)
                  and (hi is None or float(t.get("opened_at") or 0.0) < hi)]
    per: dict[int, list[float]] = defaultdict(list)
    for t in trades:
        ep = t.get("opened_at")
        pnl = t.get("net_pnl_usd")
        if ep is None or pnl is None:
            continue
        h = datetime.fromtimestamp(float(ep), tz=timezone.utc).hour
        per[h].append(float(pnl))
    n_tot = sum(len(v) for v in per.values())
    s_tot = sum(sum(v) for v in per.values())
    print(f"=== {label} — n={n_tot}  Σ={s_tot:+.2f}$ ===")
    fh = 0; fs = 0.0; fn = 0
    for h in range(24):
        xs = per.get(h)
        if not xs:
            continue
        s = sum(xs)
        w = sum(1 for x in xs if x > 0)
        mark = "   <== focus" if focus[0] <= h <= focus[1] else ""
        print(f"  {h:02d}:00 UTC  n={len(xs):4d}  wins={w:4d}  Σ={s:+9.2f}$  avg={s / len(xs):+7.2f}${mark}")
        if focus[0] <= h <= focus[1]:
            fh += len(xs); fs += s; fn += w
    print(f"  --- focus {focus[0]:02d}:00-{focus[1] + 1:02d}:00 UTC: n={fh}  wins={fn}  Σ={fs:+.2f}$  "
          f"({(fh and fs / fh) or 0.0:+.2f}$ avg)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", nargs="*", default=[])
    ap.add_argument("--symbols", nargs="*", default=["XAUUSD_i", "US30_i", "NAS100_i"])
    ap.add_argument("--arms", nargs="*", default=["S_OLD"])
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--focus", default="10-11", help="ساعت‌های focus به‌صورت start-end (UTC)، پیش‌فرض 10-11")
    ap.add_argument("--ledger", default=None, help="مسیر JSONL ژورنال زندهٔ معاملات")
    ap.add_argument("--since", default=None, help="فیلتر تاریخ شروع (UTC) مثال: 2026-12-01")
    ap.add_argument("--until", default=None, help="فیلتر تاریخ پایان (UTC، شامل خود آن روز) مثال: 2026-12-31")
    args = ap.parse_args()

    try:
        f0, f1 = (int(x) for x in args.focus.split("-", 1))
        focus = (max(0, f0), min(23, f1))
    except ValueError:
        print("فرمت --focus نامعتبر است (مثال: 10-11)")
        return 2

    lo, hi = _day_bounds(args.since, args.until)

    if args.ledger:
        path = Path(args.ledger)
        trades, skipped = [], 0
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    skipped += 1
                    continue
                if isinstance(row, dict) and isinstance(row.get("wave"), dict):
                    row = row["wave"]  # unwrap studio event envelopes
                ep = next((_to_epoch(row.get(k)) for k in _TIME_KEYS if row.get(k) is not None), None)
                pnl = next((_to_float(row.get(k)) for k in _PNL_KEYS if row.get(k) is not None), None)
                if ep is None or pnl is None:
                    skipped += 1
                    continue
                trades.append({"opened_at": ep, "net_pnl_usd": pnl})
        print(f"ledger: {path.name} → {len(trades)} معامله خوانده شد، {skipped} خط نادیده گرفته شد\n")
        _bucket(trades, f"LIVE LEDGER {path.name}" + (f" [{args.since or '⋯'}..{args.until or '⋯'}]" if (args.since or args.until) else ""), focus, lo, hi)

    if args.logs_dir:
        logs = [Path(d) for d in args.logs_dir]
        for arm in args.arms:
            for symbol in args.symbols:
                files = discover(logs, symbol)
                if not files:
                    print(f"{symbol}: فایلی نیست\n")
                    continue
                res = replay_symbol(symbol, files, arm, args.risk_mult)
                _bucket(res["trades"], f"REPLAY {arm} {symbol}" + (f" [{args.since or '⋯'}..{args.until or '⋯'}]" if (args.since or args.until) else ""), focus, lo, hi)

    print("توجه‌ها: replay فاز-واگرا است (indicative فقط)؛ روز ۱۲-۰۱ یک نمونه است؛ "
          "هر قانون ساعت/رژیم فقط بعد از تأیید روی ژورنال زنده + ۴–۵ روز ریپلی + تأیید تو مجاز است.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
