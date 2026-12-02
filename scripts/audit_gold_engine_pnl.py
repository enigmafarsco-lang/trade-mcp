#!/usr/bin/env python3
"""Per-engine PnL breakdown of the gold Demo journal (READ-ONLY).

Why: the gold Demo account is multi-engine (as of 2026-12-02 the 54-row journal
held M5_EMA_PULLBACK_PRO=22, VSNAP6_24H=22, MACRO_WAVE_DYN=7, ZSCORE_MR_24H=3).
A single "gold PnL" number therefore cannot be attributed to any one engine —
and specifically NOT to the CSE3_ATR6 env knobs (M5 only).

This tool answers, for a journal jsonl:
  * per-engine: n, Σpnl, wins/losses, win-rate, avg, best/worst single trade
  * per-engine per-UTC-day Σpnl (table)
  * anomaly rows: any trade with |pnl| >= --flag-usd printed IN FULL (engine,
    side, px, volume, reason, hold, wave_id) — e.g. the 2026-11-30 16:54 row
    that showed +250.92$ and can skew every aggregate by itself
  * M5-only Σpnl vs rest, so the knob-relevant slice is explicit
  * rows missing the engine tag (counted separately, never silently dropped)

It changes NOTHING, places no orders, opens no files for writing (unless --out),
and prints only fields that already exist in the journal.

Usage (on the machine that holds the live journal):
    python3 scripts/audit_gold_engine_pnl.py \
        --journal ~/trade-mcp-live/logs/gold_demo_v5_trades.jsonl \
        --flag-usd 100
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _engine(r: dict[str, Any]) -> str:
    for k in ("engine", "engine_name", "_engine", "regime"):
        v = r.get(k)
        if v:
            return str(v).strip()
    return "<missing>"


def _pnl(r: dict[str, Any]) -> float | None:
    for k in ("net_pnl_usd", "pnl_usd", "pnl"):
        f = _num(r.get(k))
        if f is not None:
            return f
    return None


def _day(r: dict[str, Any]) -> str:
    ts = _num(r.get("opened_at"))
    if ts is not None:
        return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
    for k in ("opened_utc", "recorded_utc", "opened_at"):
        raw = r.get(k)
        if isinstance(raw, str) and len(raw) >= 10:
            return raw[:10]
    return "?"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Per-engine gold-journal PnL breakdown (read-only).")
    ap.add_argument("--journal", required=True, type=Path,
                    help="gold_demo_v5_trades.jsonl (خوانده می‌شود، هرگز نوشته نمی‌شود)")
    ap.add_argument("--flag-usd", type=float, default=100.0,
                    help="ردیف‌های با |pnl| بزرگ‌تر از این مقدار را کامل چاپ کن (پیش‌فرض ۱۰۰)")
    ap.add_argument("--out", type=Path, default=None, help="نوشتن خروجی در فایل (پیش‌فرض: stdout)")
    args = ap.parse_args(argv)

    if not args.journal.is_file():
        print(f"ژورنال پیدا نشد: {args.journal}")
        return 2

    rows: list[dict[str, Any]] = []
    bad = 0
    with args.journal.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if isinstance(r, dict):
                rows.append(r)
            else:
                bad += 1

    out: list[str] = []

    def log(s: str = "") -> None:
        out.append(s)
        print(s)

    log(f"=== Gold journal per-engine breakdown — {args.journal.name} ===")
    log(f"rows: {len(rows)}  (نامعتبر: {bad})")
    if not rows:
        return 2
    days = sorted({_day(r) for r in rows})
    log(f"range: {days[0]} → {days[-1]}")
    log("")

    agg: dict[str, list[float]] = defaultdict(lambda: [0, 0.0, 0.0, 0.0, 0.0])  # n, sum, wins, losses, best, worst packed below separately
    best: dict[str, tuple[float, dict]] = {}
    worst: dict[str, tuple[float, dict]] = {}
    per_day: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    n_missing_engine = 0
    total_sum = 0.0
    for r in rows:
        eng = _engine(r)
        if eng == "<missing>":
            n_missing_engine += 1
        pnl = _pnl(r)
        if pnl is None:
            continue
        a = agg[eng]
        a[0] += 1
        a[1] += pnl
        if pnl >= 0:
            a[2] += 1
        else:
            a[3] += 1
        d = _day(r)
        per_day[eng][d] += pnl
        total_sum += pnl
        if eng not in best or pnl > best[eng][0]:
            best[eng] = (pnl, r)
        if eng not in worst or pnl < worst[eng][0]:
            worst[eng] = (pnl, r)

    log(f"{'ENGINE':22s} {'n':>3s} {'Σ $':>10s} {'W/L':>7s} {'win%':>6s} {'avg$':>8s} {'best$':>9s} {'worst$':>9s}")
    for eng, (n, s, w, l, _) in sorted(agg.items(), key=lambda kv: kv[1][1]):
        wr = (100.0 * w / n) if n else float("nan")
        log(f"{eng:22s} {int(n):3d} {s:+10.2f} {int(w):3.0f}/{int(l):<3.0f} {wr:5.0f}% {s / n:+8.2f} {best[eng][0]:+9.2f} {worst[eng][0]:+9.2f}")
    log(f"{'—' * 22}")
    log(f"جمع کل PnL ژورنال: {total_sum:+.2f}$   (ردیف‌های بدون engine: {n_missing_engine})")
    log("")

    # --- paper_only vs real fills split ---
    po: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))
    for r in rows:
        pnl = _pnl(r)
        if pnl is None:
            continue
        pf = r.get("paper_only")
        key = "paper" if pf is True else ("live" if pf is False else "unknown")
        cell = po[_engine(r)][key]
        cell[0] += 1
        cell[1] += pnl
    log("تفکیک paper_only / واقعی (فیلد `paper_only` — واقعیتِ اینکه سود/ضرر واقعاً به حساب دمو رسیده یا نه):")
    any_flag = False
    for eng in sorted(po):
        parts = []
        for key in ("live", "paper", "unknown"):
            if key in po[eng]:
                n, s = po[eng][key]
                parts.append(f"{key}={int(n)} ({s:+.2f}$)")
        if parts:
            any_flag = True
            log(f"  {eng:22s} " + " | ".join(parts))
    if not any_flag:
        log("  (هیچ ردیفی فیلد paper_only ندارد)")
    log("")

    m5 = agg.get("M5_EMA_PULLBACK_PRO", [0, 0.0, 0.0, 0.0, 0.0])[1]
    other = total_sum - m5
    log(f"تفکیک: M5_EMA_PULLBACK_PRO = {m5:+.2f}$  |  بقیهٔ موتورها = {other:+.2f}$")
    log("")

    log("تفکیک روزانه (فقط engineهایی که آن روز معامله داشته‌اند):")
    for eng in sorted(per_day):
        cells = "  ".join(f"{d}:{v:+.2f}" for d, v in sorted(per_day[eng].items()))
        log(f"  {eng:22s} {cells}")
    log("")

    # --- Anomaly rows (full dump) ---
    flagged = [(eng, r) for eng in agg for r in rows if _engine(r) == eng and (_pnl(r) is not None) and abs(_pnl(r) or 0.0) >= args.flag_usd]  # noqa: E501
    flagged.sort(key=lambda x: abs(_pnl(x[1]) or 0.0), reverse=True)
    if flagged:
        log(f"ردیف‌های مشکوک/بزرگ (|pnl| ≥ {args.flag_usd:.0f}$): {len(flagged)}")
        for eng, r in flagged:
            pnl = _pnl(r)
            log(f"---- {eng}  wave {r.get('wave_id')}  opened {r.get('opened_utc') or r.get('opened_at')}  "
                f"{str(r.get('side')).upper()} @ {r.get('avg_entry')} → {r.get('exit_price')}  "
                f"pnl {pnl:+.2f}$  vol {r.get('total_volume')}  reason {r.get('exit_reason')}  hold {r.get('hold_seconds')}s")
            log("     " + json.dumps(r, ensure_ascii=False, sort_keys=True))
    else:
        log(f"هیچ ردیفی با |pnl| ≥ {args.flag_usd:.0f}$ پیدا نشد.")
    log("")

    log("تفسیر: attribution knobهای طلا فقط در ردیف‌های M5 است؛ بقیهٔ اعداد مال موتورهای دیگر است.")
    log("این ابزار چیزی deploy نمی‌کند و به هیچ چیز دست نمی‌زند.")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text("\n".join(out) + "\n", encoding="utf-8")
        print(f"\n[report written] {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
