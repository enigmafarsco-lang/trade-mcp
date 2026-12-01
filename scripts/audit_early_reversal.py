#!/usr/bin/env python3
"""EARLY-REVERSAL & POSITION-PROTECTION audit — counterfactual, read-only.

The code reviewer's proposal ("M1 Adaptive Reversal & Trade Protection Engine"),
implemented as an OFFLINE A/B against the recorded tape. No engine is wired up,
nothing goes live. The exact rule evaluated (documented, causal — no future data):

  soft_adverse[i]  : M1 close body AGAINST the position with |body| >= 0.25 x ATR14
  strong_adverse[i]: |body| >= 0.60 x ATR14
  trend_against[i] : BUY: EMA3 < EMA8 on closes ; SELL: EMA3 > EMA8
  underwater[i]    : bar close is against the entry price

  TRIGGER (exit at the tick right after that bar's close, spread included):
    (soft_adverse streak >= 3  AND trend_against[i] AND underwater[i])
    OR (strong_adverse streak >= 2 AND underwater[i])

  GIVE arm (reported separately, never combined): once the M1 close has been
  >= 0.80 x ATR in favor, exit if price retraces >= 0.60 x ATR from that best
  close — the profit-giveback case (winners leaking into reversals).

PART A — replay S_OLD (engine defaults) over the merged M1/tick tape and re-price
         every closed trade with the TRIGGER rule. Prints per-day per-symbol
         actual vs counterfactual, saved/clipped counts. Phase-divergent,
         indicative — never a deploy step.
PART B — the 8 flagged trades from the user's report, evaluated on raw ticks.
         If the ledger (--ledger) resolves the row, exit time/price come from the
         ledger; otherwise the stop-touch is located in the tick stream and the
         exit price is derived from the reported P&L (exact for price-only P&L).

Decision rule is unchanged: an arm ships ONLY if it wins on train (11-25..30)
AND on validate 12-01 without hurting the strong trend days AND after the owner's
explicit approval. This script by itself proves nothing about live behavior.

Usage (on the user's machine):
    PYTHONPATH=src python3 scripts/audit_early_reversal.py \\
        --logs-dir /media/joshua/SATA500/Trade/trade-mcp/logs ~/trade-mcp-live/logs \\
        --ledger ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl
    # سریع (فقط ۸ مثال):   ... --examples-only
    # به‌همراه GIVE arm:   ... --include-giveback
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from audit_flagged_examples import EXAMPLES, build_m1  # noqa: E402
from export_trade_report import load_ledger, find_ledger_row  # noqa: E402
from audit_m1_slope_examples import discover, load_ticks, replay_symbol  # noqa: E402
from trade_mcp.m1_momentum import atr_series, ema_series  # noqa: E402

SOFT_BODY_ATR = 0.25
STRONG_BODY_ATR = 0.60
DIP_ARM_ATR = 0.80
GIVE_BACK_ATR = 0.60


def _fmt(ts):
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%H:%M:%S")


def _usd_unit(symbol: str) -> float:
    return 100.0 if symbol.upper().startswith("XAUUSD") else 1.0


def evaluate_trade(ticks, side, opened_at, closed_at, avg_entry, vol, usd_unit,
                   include_giveback=False):
    """Causal scan of closed M1 bars inside [opened_at, closed_at].

    Returns dict with the first TRIGGER (and optionally GIVE) bar index and the
    counterfactual exit price (mark incl. spread at the tick right after that
    bar's close). None trigger => the rule never fired (position rides as-is).
    """
    sgn = 1 if side == "buy" else -1
    bars = build_m1(ticks)
    closes = [float(b[4]) for b in bars]
    ema3 = ema_series(closes, 3)
    ema8 = ema_series(closes, 8)
    atr = atr_series(bars, 14)
    tick_ts = [t[0] for t in ticks]
    entry_min = int(opened_at // 60) * 60
    start_idx = None
    for i, b in enumerate(bars):
        if int(b[0]) == entry_min:
            start_idx = i
            break
    if start_idx is None:
        return {"error": "entry minute not found in tick stream"}
    end_limit = bisect_left(tick_ts, float(closed_at)) if closed_at is not None else len(ticks)
    limit_ts = ticks[end_limit - 1][0] if end_limit > 0 else float("inf")
    trigger = None
    give = None
    soft_streak = 0
    strong_streak = 0
    peak_close_move = 0.0  # signed favorable close move since entry, price units
    for i in range(start_idx + 1, len(bars)):
        b = bars[i]
        bar_end = float(b[0]) + 60.0
        if closed_at is not None and float(b[0]) >= float(closed_at):
            break
        a = atr[i]
        if a is None or a <= 0.0:
            continue
        body = float(b[4]) - float(b[1])
        adverse = -sgn * body  # >0 means the bar went AGAINST the position
        signed_move = sgn * (float(b[4]) - float(avg_entry))
        peak_close_move = max(peak_close_move, signed_move)
        if adverse >= SOFT_BODY_ATR * a:
            soft_streak += 1
        else:
            soft_streak = 0
        if adverse >= STRONG_BODY_ATR * a:
            strong_streak += 1
        else:
            strong_streak = 0
        e3, e8 = ema3[i], ema8[i]
        trend_against = (e3 is not None and e8 is not None) and ((sgn == 1 and e3 < e8) or (sgn == -1 and e3 > e8))
        underwater = signed_move < 0.0
        j = bisect_left(tick_ts, bar_end)
        if j >= len(ticks):
            break
        ts, bid, ask = ticks[j]
        mark = bid if sgn == 1 else ask  # exit crosses the spread
        if (soft_streak >= 3 and trend_against and underwater) or (strong_streak >= 2 and underwater):
            trigger = {"bar": int(b[0]), "ts": ts, "exit_price": mark,
                       "streak_soft": soft_streak, "streak_strong": strong_streak,
                       "minutes": (ts - float(opened_at)) / 60.0}
            break
        if (include_giveback and give is None and peak_close_move >= DIP_ARM_ATR * a
                and (peak_close_move - signed_move) >= GIVE_BACK_ATR * a):
            give = {"bar": int(b[0]), "ts": ts, "exit_price": mark,
                    "peak_atr": peak_close_move / a, "giveback_atr": (peak_close_move - signed_move) / a,
                    "minutes": (ts - float(opened_at)) / 60.0}
    out = {"bars_available": len(bars) - start_idx - 1}
    if trigger:
        out["trigger"] = trigger
        out["trigger_pnl"] = round((trigger["exit_price"] - float(avg_entry)) * sgn * vol * usd_unit, 2)
    if give:
        out["give"] = give
        out["give_pnl"] = round((give["exit_price"] - float(avg_entry)) * sgn * vol * usd_unit, 2)
    out["limit_ts"] = limit_ts
    return out


def _sl_touch_proxy(ticks, side, opened_at, stop):
    """First tick after entry whose tradeable price touched `stop` (approx exit time)."""
    sgn = 1 if side == "buy" else -1
    ts_list = [t[0] for t in ticks]
    j = bisect_left(ts_list, float(opened_at))
    for k in range(j, len(ticks)):
        ts, bid, ask = ticks[k]
        px = bid if sgn == 1 else ask
        if (sgn == 1 and px <= float(stop)) or (sgn == -1 and px >= float(stop)):
            return ts
    return None


def print_example_blocks(args):
    ledger_rows = []
    for _lf in (args.ledger or []):
        ledger_rows.extend(load_ledger(_lf))
    wanted = args.example or [ex[0] for ex in EXAMPLES]
    tick_cache: dict[str, list] = {}

    def ticks_for(sym):
        if sym not in tick_cache:
            files = discover([Path(d) for d in args.logs_dir], sym) if args.logs_dir else []
            tick_cache[sym] = load_ticks(files) if files else []
            print(f"# {sym}: {len(files)} فایل تیک، {len(tick_cache[sym])} تیک")
        return tick_cache[sym]

    ledger_by_symbol: dict[str, list] = defaultdict(list)
    for r in ledger_rows:
        ledger_by_symbol[str(r.get("symbol"))].append(r)

    print("\n================ PART B — ۸ مثال پرچم‌شده (raw ticks, no engine) ================\n")
    tot_act = tot_cf = saved = clipped = 0.0
    for ex in EXAMPLES:
        name, sym, opened_at, side, avg_entry, stop, vol, unit, actual_pnl = ex
        if name not in wanted:
            continue
        ticks = ticks_for(sym)
        sgn = 1 if side == "buy" else -1
        row = find_ledger_row(ledger_by_symbol.get(sym, []), sym, opened_at) if ledger_rows else None
        closed_at, exit_px, engine, reason, hold = None, None, "؟", "؟", None
        if row is not None:
            closed_at = float(row.get("closed_at") or 0.0) or None
            exit_px = float(row.get("exit_price") or 0.0) or None
            engine = row.get("engine", "؟")
            reason = row.get("exit_reason", "؟")
            hold = row.get("hold_seconds")
            pnl = float(row.get("net_pnl_usd") or actual_pnl)
        else:
            closed_at = _sl_touch_proxy(ticks, side, opened_at, stop) if ticks else None
            exit_px = avg_entry + actual_pnl / (sgn * vol * unit)  # solve from reported P&L (price-only)
            pnl = actual_pnl
            print(f"# هشدار: ردیف ژورنال برای {name} پیدا نشد → closed_at از برخورد SL در تیک‌ها (تقریبی)، exit_price از P&L گزارش‌شده")
        print(f"===== {name}  {sym}  {side.upper()}  engine={engine}  exit_reason={reason} =====")
        print(f"ورود : {datetime.fromtimestamp(opened_at, tz=timezone.utc).strftime('%H:%M:%S')} @ {avg_entry}   استاپ: {stop}   hold={hold}")
        if closed_at:
            res = evaluate_trade(ticks, side, opened_at, closed_at, avg_entry, vol, unit,
                                 include_giveback=args.include_giveback)
            print(f"خروج : {_fmt(closed_at)} @ {exit_px}   P&L واقعی: {pnl:+.2f}$")
            if res.get("error"):
                print(f"  خطا: {res['error']}\n")
                continue
            if res.get("trigger"):
                tg = res["trigger"]
                print(f"TRIGGER : بار {datetime.fromtimestamp(tg['bar'], tz=timezone.utc).strftime('%H:%M')} (بعد از {tg['minutes']:.0f} دقیقه) "
                      f"streak_soft={tg['streak_soft']} streak_strong={tg['streak_strong']} → خروج @ {tg['exit_price']}  P&L: {res['trigger_pnl']:+.2f}$  Δ={res['trigger_pnl'] - pnl:+.2f}$")
                saved += (res["trigger_pnl"] - pnl)
            else:
                print("TRIGGER : هیچ‌وقت فعال نشد — پوزیشن همان‌طور می‌ماند (Δ=0.00$)")
            if args.include_giveback and res.get("give"):
                gv = res["give"]
                print(f"GIVE    : بار {datetime.fromtimestamp(gv['bar'], tz=timezone.utc).strftime('%H:%M')} (peak {gv['peak_atr']:.2f}×ATR، giveback {gv['giveback_atr']:.2f}×ATR) → P&L: {res['give_pnl']:+.2f}$  Δ={res['give_pnl'] - pnl:+.2f}$")
            tot_act += pnl
            tot_cf += res.get("trigger_pnl", pnl)
        else:
            print("خروج : نه در ژورنال پیدا شد نه برخورد SL در تیک‌ها — رد شد\n")
            continue
        print()
    print(f"# مجموع ۸ مثال: واقعی {tot_act:+.2f}$ | با TRIGGER حمله‌ای {tot_cf:+.2f}$ | Δ={tot_cf - tot_act:+.2f}$")


def run_replay_aggregate(args):
    print("\n================ PART A — ریپلی S_OLD + قاعدهٔ TRIGGER روی همهٔ معاملات ================\n")
    grand = {"n": 0, "actual": 0.0, "cf": 0.0, "saved_n": 0, "saved_pnl": 0.0,
             "clip_n": 0, "clip_pnl": 0.0, "trigger_n": 0}
    per_day_rows = []
    for sym in args.symbols:
        files = discover([Path(d) for d in args.logs_dir], sym)
        if not files:
            print(f"# {sym}: فایلی نبود")
            continue
        rep = replay_symbol(sym, files, "S_OLD", 1.0)
        trades = rep.get("trades", [])
        print(f"=== {sym}: {len(files)} فایل، {len(trades)} معامله در ریپلی ===")
        stats = defaultdict(lambda: [0, 0.0, 0.0])  # day -> [n, actual, cf]
        unit = _usd_unit(sym)
        ticks = load_ticks(files)
        for t in trades:
            ep, cp = float(t.get("opened_at") or 0.0), float(t.get("closed_at") or 0.0)
            if cp <= ep:
                continue
            day = datetime.fromtimestamp(ep, tz=timezone.utc).strftime("%Y-%m-%d")
            side = str(t.get("side"))
            entry = float(t.get("avg_entry") or 0.0)
            vol = float(t.get("total_volume") or 0.0)
            pnl = float(t.get("net_pnl_usd") or 0.0)
            res = evaluate_trade(ticks, side, ep, cp, entry, vol, unit, include_giveback=False)
            cf = res.get("trigger_pnl", pnl) if not res.get("error") else pnl
            d = stats[day]
            d[0] += 1; d[1] += pnl; d[2] += cf
            grand["n"] += 1; grand["actual"] += pnl; grand["cf"] += cf
            if res.get("trigger"):
                grand["trigger_n"] += 1
                delta = cf - pnl
                if delta >= 0:
                    grand["saved_n"] += 1; grand["saved_pnl"] += delta
                else:
                    grand["clip_n"] += 1; grand["clip_pnl"] += -delta
        for day, (n, a, c) in sorted(stats.items()):
            per_day_rows.append((day, sym, n, a, c, c - a))
            flag = ""
            if day in ("2026-12-01", "2026-11-27"):
                flag = "  ← روز مرجع تو"
            print(f"  {day}  {sym:10s}  n={n:3d}  واقعی {a:+8.2f}$  با TRIGGER {c:+8.2f}$  Δ={c - a:+7.2f}${flag}")
    print()
    print(f"# کل {grand['n']} معامله | واقعی {grand['actual']:+.2f}$ | با TRIGGER {grand['cf']:+.2f}$ | Δ={grand['cf'] - grand['actual']:+.2f}$   (TRIGGER در {grand['trigger_n']} معامله فعال شد)")
    print(f"#   بهبودیافته: {grand['saved_n']} معامله (+{grand['saved_pnl']:.2f}$)   بدترشده: {grand['clip_n']} معامله (−{grand['clip_pnl']:.2f}$)")
    print("#   روزهای مرجع ۱۲-۰۱ و ۱۱-۲۷ را جداگانه نگاه کن؛ اگر ۱۱-۲۷ منفی شد یعنی قانون «روزهای روند» را می‌بُرد.")
    print("#   drawdown محاسبه نشد (این اسکریپت فقط P&L ناخالص/خالص پس از اسپرد را می‌سازد)؛ هزینه‌ها مثل ژورنال همان-spread.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", nargs="*", default=[], required=False)
    ap.add_argument("--ledger", nargs="+", default=None,
                   help="یک یا چند فایل ژورنال/لاگ معامله (مثلاً gold_demo_v5_trades.jsonl و multi_symbol_aw_v5_trades.jsonl با هم)")
    ap.add_argument("--example", action="append", default=None)
    ap.add_argument("--symbols", nargs="*", default=["XAUUSD_i", "US30_i", "NAS100_i"])
    ap.add_argument("--examples-only", action="store_true")
    ap.add_argument("--include-giveback", action="store_true")
    args = ap.parse_args()

    if not args.logs_dir:
        print("خطا: --logs-dir لازم است (مثلاً /media/joshua/SATA500/Trade/trade-mcp/logs ~/trade-mcp-live/logs)")
        return 2

    print_example_blocks(args)
    if not args.examples_only:
        run_replay_aggregate(args)
    print("\n# هیچ چیز زنده انجام نشد؛ هیچ فایلی در موتور/استودیو تغییر نکرد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
