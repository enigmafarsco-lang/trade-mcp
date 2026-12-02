#!/usr/bin/env python3
"""TICK-LEVEL verdict on the user's flagged trades — no engine phasing involved.

For each flagged example we know from the ledger: symbol, exact entry epoch, side,
avg_entry, stop, volume and realized P&L. Question answered deterministically from
the recorded tick stream:

    If the impulse-cut rule (3 closed bearish/bullish M1 bars with net move
    > move_atr x ATR, plus position underwater by >= loss_atr x atr_entry) had
    been active, at WHICH minute would it have exited — and at what P&L?

atr_entry is estimated as sl_dist / 1.6 (engine: atr_entry ~ M5 ATR ~ sl/sl_atr_mult);
this is labeled where it is used — the loser/winner classification does not depend
on it (winners never go underwater).

Usage (on the user's machine):
    PYTHONPATH=src python3 scripts/audit_flagged_examples.py \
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

from bisect import bisect_left

from trade_mcp.m1_momentum import atr_series, compute_m1_impulse  # noqa: E402
from audit_m1_slope_examples import discover, load_ticks  # noqa: E402

# (name, symbol, entry_epoch, side, avg_entry, stop_final, volume, usd_per_price_unit, actual_pnl_usd)
EXAMPLES = [
    ("GOLD_1000", "XAUUSD_i", 1796119200.2045891, "buy", 3650.71, 3643.86, 0.01, 100.0, -7.47),
    ("GOLD_1055", "XAUUSD_i", 1796122500.0513678, "buy", 3654.08, 3647.81, 0.01, 100.0, -6.33),
    ("GOLD_1105", "XAUUSD_i", 1796123100.0140803, "buy", 3655.50, 3649.02, 0.01, 100.0, -6.57),
    ("US30_1000", "US30_i",   1796119200.0239816, "buy", 51015.6, 50972.24, 0.13, 1.0, -5.85),
    ("US30_1055", "US30_i",   1796122500.0130687, "buy", 50992.6, 50950.64, 0.12, 1.0, -5.16),
    ("NAS_0425",  "NAS100_i", 1796099100.0510283, "buy", 27170.0, 27231.58, 0.09, 1.0, +5.50),
    ("NAS_2210",  "NAS100_i", 1796076600.0176947, "sell", 27058.0, 27120.69, 0.09, 1.0, -5.69),
    ("NAS_1910",  "NAS100_i", 1796065800.0358467, "buy", 27070.8, 27124.37, 0.06, 1.0, +3.20),
]


def build_m1(ticks):
    bars = []
    cur_min = None
    bo = bh = bl = bc = 0.0
    for ts, bid, ask in ticks:
        mid = 0.5 * (bid + ask)
        m = int(ts // 60) * 60
        if cur_min is None:
            cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
        elif m != cur_min:
            bars.append([float(cur_min), bo, bh, bl, bc, 1.0])
            cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
        else:
            bh = max(bh, mid); bl = min(bl, mid); bc = mid
    if cur_min is not None:
        bars.append([float(cur_min), bo, bh, bl, bc, 1.0])
    return bars


def evaluate(ex, ticks, move_atr=1.2, loss_atr=0.4, max_min=None):
    name, sym, entry_ts, side, avg_entry, stop, vol, usd_unit, actual = ex
    sgn = 1 if side == "buy" else -1
    sl_dist = abs(float(avg_entry) - float(stop))
    atr_entry = sl_dist / 1.6  # engine: atr_entry ~ M5 ATR ~ sl / sl_atr_mult
    loss_gate = loss_atr * atr_entry
    tick_ts = [t[0] for t in ticks]
    m1 = build_m1(ticks)
    # index of the first M1 bar strictly after the entry minute close
    entry_min = int(entry_ts // 60) * 60
    close_idx = None
    for i, b in enumerate(m1):
        if int(b[0]) == entry_min:
            close_idx = i
            break
    if close_idx is None:
        def _fmt(t):
            if t is None:
                return "—"
            return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        j = bisect_left(tick_ts, int(entry_ts))
        prev_t = tick_ts[j - 1] if j > 0 else None
        next_t = tick_ts[j] if j < len(tick_ts) else None
        return {"name": name, "error": (f"entry minute not found in tick stream; "
                                        f"آخرین تیک قبل: {_fmt(prev_t)} | اولین تیک بعد: {_fmt(next_t)}")}

    tick_upto = None
    verdict = None
    late_verdict = None  # first fire ignoring the time window (for comparison)
    timeline = []
    for i in range(close_idx + 1, len(m1)):
        bar_end = float(m1[i][0]) + 60.0
        closed = m1[: i + 1]
        atr_vals = [float(v) if v is not None else 0.0
                    for v in atr_series(closed[-60:], period=14)] if len(closed) >= 15 else []
        atr_now = atr_vals[-1] if atr_vals else 0.0
        impulse = compute_m1_impulse(closed, atr_now, move_atr=move_atr) if atr_now > 0 else 0
        # first tick at/after this bar's close (that's when the live engine sees updated M1)
        j = bisect_left(tick_ts, bar_end)
        if j >= len(ticks):
            break
        ts, bid, ask = ticks[j]
        mark = bid if sgn == 1 else ask
        loss = (float(avg_entry) - mark) * sgn
        pnl = -loss * vol * usd_unit  # loss>0 means position against us
        timeline.append((int(m1[i][0]), mark, loss, impulse, pnl))
        if impulse == -sgn and loss >= loss_gate:
            age_min = (bar_end - entry_ts) / 60.0
            in_window = (max_min is None) or (age_min <= float(max_min))
            if in_window:
                verdict = (int(m1[i][0]), mark, pnl, i)
                tick_upto = ts
                break
            if late_verdict is None:
                late_verdict = (int(m1[i][0]), mark, pnl)
        if pnl > 0 and loss < -loss_gate:
            pass
    return {
        "name": name, "sym": sym, "actual_pnl": actual, "sl_dist": sl_dist,
        "atr_entry_est": round(atr_entry, 4), "loss_gate": round(loss_gate, 4),
        "verdict": verdict, "late_verdict": late_verdict,
        "timeline": timeline, "tick_upto": tick_upto,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", nargs="+", default=[str(ROOT / "logs")])
    ap.add_argument("--move-atr", type=float, default=1.2)
    ap.add_argument("--loss-atr", type=float, default=0.4)
    ap.add_argument("--max-min", type=float, default=None,
                    help="اگر داده شود، impulse-cut فقط در N دقیقهٔ اول پوزیشن فایر می‌کند (فرضیهٔ پنجرهٔ زمانی)")
    args = ap.parse_args()

    logs = [Path(d) for d in args.logs_dir]
    cache: dict[str, list] = {}
    for ex in EXAMPLES:
        sym = ex[1]
        if sym not in cache:
            files = discover(logs, sym)
            cache[sym] = load_ticks(files) if files else []
            print(f"{sym}: {len(files)} فایل، {len(cache[sym])} تیک")

    print()
    for ex in EXAMPLES:
        name = ex[0]
        ticks = cache[ex[1]]
        if not ticks:
            print(f"--- {name}: داده‌ای نیست")
            continue
        entry_day = datetime.fromtimestamp(ex[2], tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        res = evaluate(ex, ticks, move_atr=args.move_atr, loss_atr=args.loss_atr, max_min=args.max_min)
        print(f"--- {name}  {ex[1]}  {entry_day}  {ex[3].upper()} @ {ex[4]}  actual {ex[8]:+.2f}$ ---")
        if "error" in res:
            print(f"    خطا: {res['error']}")
            continue
        print(f"    sl_dist≈{res['sl_dist']:.2f}  atr_entry≈{res['atr_entry_est']:.2f}  آستانهٔ ضررِ قطع≈{res['loss_gate']:.2f}")
        tl = res["timeline"]
        for m_ts, mark, loss, impulse, pnl in tl[:12]:
            hm = datetime.fromtimestamp(m_ts, tz=timezone.utc).strftime("%H:%M")
            print(f"      {hm}  mark={mark:.2f}  loss={loss:+.2f}  impulse={impulse:+d}  pnl={pnl:+.2f}$")
        if len(tl) > 12:
            print(f"      ... ({len(tl)} دقیقه تا استاپ/پایان)")
        if res["verdict"]:
            m_ts, mark, pnl, _i = res["verdict"]
            hm = datetime.fromtimestamp(m_ts, tz=timezone.utc).strftime("%H:%M")
            delta = pnl - ex[8]
            window = f" (پنجره {args.max_min} دقیقه)" if args.max_min else ""
            print(f"    >>> قطع در {hm} @ {mark:.2f}{window} → pnl {pnl:+.2f}$   (واقعی {ex[8]:+.2f}$؛ تغییر {delta:+.2f}$)")
        elif res.get("late_verdict"):
            m_ts, mark, pnl = res["late_verdict"]
            hm = datetime.fromtimestamp(m_ts, tz=timezone.utc).strftime("%H:%M")
            print(f"    >>> با پنجرهٔ {args.max_min} دقیقه‌ای قطع نمی‌شد؛ بدون پنجره در {hm} @ {mark:.2f} → pnl {pnl:+.2f}$ می‌بود")
        else:
            print(f"    >>> impulse-cut فایر نشد (پوزیشن برنده بود/شرط‌ها کامل نشد) → همان خروج واقعی {ex[8]:+.2f}$")
        print()

    errored = set()
    for ex in EXAMPLES:
        sym = ex[1]
        ticks = cache.get(sym) or []
        if not ticks:
            continue
        entry_min = int(ex[2] // 60) * 60
        j = bisect_left([t[0] for t in ticks], entry_min)
        if j < len(ticks) and int(ticks[j][0] // 60) * 60 == entry_min:
            continue
        errored.add(sym)
    for sym in sorted(errored):
        cov: dict[str, list[float]] = {}
        for t, *_ in cache[sym]:
            d = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d")
            e = cov.get(d)
            if e is None:
                cov[d] = [t, t, 1]
            else:
                if t < e[0]: e[0] = t
                if t > e[1]: e[1] = t
                e[2] += 1
        print()
        print(f"=== پوشش تِیک‌های {sym} (روز → اولین/آخرین UTC, تعداد) ===")
        for d, (t0, t1, n) in sorted(cov.items()):
            f0 = datetime.fromtimestamp(t0, tz=timezone.utc).strftime("%H:%M")
            f1 = datetime.fromtimestamp(t1, tz=timezone.utc).strftime("%H:%M")
            print(f"    {d}: {f0}-{f1} UTC  ({n} tick)")

    print("جمع‌بندی: فقط مثال‌هایی که «قطع زودتر» نشان می‌دهند و ضررش هنوز قابل‌توجه است موجه‌اند؛")
    print("مثال‌های برنده نباید لمس شوند — اگر لمس شدند، پارامترها غلط‌اند.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
