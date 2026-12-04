#!/usr/bin/env python3
"""PEAK ANATOMY -- did the trade ever go green before it lost?

Now that the engine writes `peak_favorable` (largest favourable excursion in price
units), every stop can be sorted into one of three buckets instead of blamed as a
whole:

  NEVER GREEN   peak <= 0.10 R   the price never moved toward us
                                 -> the ENTRY was wrong
  GREEN THEN LOST  peak >= 0.50 R and it closed at a loss
                                 -> the EXIT gave it back (trailing / BE / giveback)
  NOISE            0.10 R <= peak < 0.50 R
                                 -> ordinary chop; the stop sits inside it

R = the distance from the real fill to the stop at entry, so 1.0 R is a full stop.

Read-only. ORDERS=0. Writes nothing. Stock python3, no checkout, no packages.

  python3 peak_anatomy.py --logs-dir ~/trade-mcp-live/logs
  python3 peak_anatomy.py --logs-dir ~/trade-mcp-live/logs --json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from typing import Any

# Bumped whenever the report changes shape. Printed in the header so an old copy
# sitting in ~/lat-audit cannot be mistaken for the current one -- which is exactly
# how a truncated download hash was read as "the fix did nothing".
SCRIPT_VERSION = "2026-12-04.6"
NEEDED_VERSION = "2026-12-04.6"

# Mean win/loss in dollars is what the next decision needs; the median peak is a
# different quantity and mixing them up once produced an arithmetic contradiction.
MONEY_KEYS = PNL_KEYS = ("net_pnl_usd", "pnl_usd", "pnl", "profit")
OPEN_KEYS = ("opened_at", "opened_ts", "open_ts", "entry_ts")
CLOSE_KEYS = ("closed_at", "closed_ts", "close_ts", "exit_ts")

ENTRY_KEYS = ("avg_entry", "entry_price", "open_price", "price_open", "entry")
# `stop_initial` is the stop as placed. `stop_at_entry` is the stop as it stood
# at close, which the breakeven lock and the trail have already moved -- using it
# as the risk denominator inflates every winner's R multiple.
STOP_KEYS = ("stop_initial", "stop_at_entry", "stop_final", "stop", "sl")
PNL_KEYS = ("net_pnl_usd", "pnl_usd", "pnl", "profit")
SIDE_KEYS = ("side", "direction")
PEAK_KEYS = ("peak_favorable",)
REASON_KEYS = ("exit_reason", "close_reason", "reason")
SYMBOL_KEYS = ("symbol", "sym")
STOP_REASONS = frozenset({"hard_sl", "hard_stop_loss", "stop_loss", "broker_sl_hit", "trail_sl"})


def pick(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if row.get(k) is not None:
            return row[k]
    return None


def num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def audit(rows: list[dict[str, Any]], *, never_r: float = 0.10, green_r: float = 0.50) -> dict[str, Any]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    no_peak: list[dict[str, Any]] = []
    usable: list[dict[str, Any]] = []

    for row in rows:
        peak = pick(row, PEAK_KEYS)
        if peak is None:
            no_peak.append(row)
            continue
        entry = num(pick(row, ENTRY_KEYS))
        stop = num(pick(row, STOP_KEYS))
        side = str(pick(row, SIDE_KEYS) or "").lower()
        risk = abs(entry - stop)
        if entry <= 0.0 or risk <= 0.0 or side not in ("buy", "sell"):
            no_peak.append(row)
            continue
        peak_f = num(peak)
        r = peak_f / risk
        pnl = num(pick(row, PNL_KEYS))
        rec = {
            "symbol": str(pick(row, SYMBOL_KEYS) or "?"),
            "closed": num(pick(row, CLOSE_KEYS)),
            "side": side,
            "reason": str(pick(row, REASON_KEYS) or "?"),
            "pnl": pnl,
            "peak": peak_f,
            "r": r,
            "risk_px": risk,
            "clean_stop": pick(row, ("stop_initial",)) is not None,
            "entry": entry,
            "stop": stop,
        }
        usable.append(rec)
        if r <= never_r:
            buckets["never_green"].append(rec)
        elif r >= green_r:
            buckets["green_then_lost" if pnl < 0 else "green_and_won"].append(rec)
        else:
            buckets["noise"].append(rec)

    def total(items: list[dict[str, Any]]) -> float:
        return round(sum(i["pnl"] for i in items), 2)

    def winrate(items: list[dict[str, Any]]) -> float | None:
        if not items:
            return None
        return round(100.0 * sum(1 for i in items if i["pnl"] > 0) / len(items), 1)

    def blk(items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "n": len(items),
            "pnl": total(items),
            "winrate": winrate(items),
            "peak_r_median": round(median([i["r"] for i in items]), 2) if items else None,
        }


    # When were the never-green trades closed? If they cluster, one event caused them.
    ng = buckets["never_green"]
    close_ts = sorted(i["closed"] for i in ng if i.get("closed"))
    cluster = None
    if len(close_ts) >= 4:
        span = close_ts[-1] - close_ts[0]
        mid = close_ts[len(close_ts) // 2]
        first_half = sum(1 for t in close_ts if t <= mid)
        cluster = {
            "n": len(close_ts),
            "span_h": round(span / 3600.0, 2),
            "median_gap_min": round(
                sorted(close_ts[i + 1] - close_ts[i] for i in range(len(close_ts) - 1))[len(close_ts) // 2] / 60.0,
                1,
            ),
            "first_half_share": round(100.0 * first_half / len(close_ts), 1),
        }

    clean_stops = sum(1 for i in usable if i.get("clean_stop"))
    legacy_stops = len(usable) - clean_stops

    # ── پول: هیچ‌کدام از این‌ها مخرج R ندارند، پس ردیف کهنه هم قابل استفاده است ──
    money = {
        "rows": len(usable),
        "wins": [i for i in usable if i["pnl"] > 0],
        "losses": [i for i in usable if i["pnl"] < 0],
    }
    avg_win = round(total(money["wins"]) / len(money["wins"]), 2) if money["wins"] else None
    avg_loss = round(total(money["losses"]) / len(money["losses"]), 2) if money["losses"] else None
    wr_ = (len(money["wins"]) / len(usable)) if usable else 0.0
    expectancy = round(wr_ * (avg_win or 0.0) + (1 - wr_) * (avg_loss or 0.0), 3) if usable else None
    r_unit = abs(avg_loss) if avg_loss else None

    # ── R: فقط ردیف سالم. ردیف کهنه مخرجش را تریل جابه‌جا کرده ──
    r_rows = [i for i in usable if i.get("clean_stop")]
    r_block = None
    if r_rows:
        b2: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for i in r_rows:
            rr = i["r"]
            if rr <= never_r:
                b2["never_green"].append(i)
            elif rr >= green_r:
                b2["green_then_lost" if i["pnl"] < 0 else "green_and_won"].append(i)
            else:
                b2["noise"].append(i)
        r_block = {
            "rows": len(r_rows),
            "excluded_legacy": len(usable) - len(r_rows),
            "buckets": {k: blk(v) for k, v in b2.items()},
            "avg_win_r": round(sum(i["r"] for i in r_rows if i["pnl"] > 0) / max(len([i for i in r_rows if i["pnl"] > 0]), 1), 3),
            "avg_loss_r": round(sum(i["r"] for i in r_rows if i["pnl"] < 0) / max(len([i for i in r_rows if i["pnl"] < 0]), 1), 3),
        }

    # تقسیم استاپ‌ها و ستون «میانه R» هم بر پایه‌ی R است ⇒ فقط ردیف سالم.
    r_rows_all = [i for i in usable if i.get("clean_stop")]
    r_base = r_rows_all if r_rows_all else usable
    stops = [i for i in r_base if i["reason"] in STOP_REASONS]
    never = [i for i in stops if i["r"] <= never_r]
    # A stop/trail that CLOSED IN PROFIT is not "we gave it back" -- the trail did its
    # job. Without the pnl test the two sections of this report disagree, which is how
    # 31 winning trail exits once got counted as give-back.
    green_lost = [i for i in stops if i["r"] >= green_r and i["pnl"] < 0]
    green_locked = [i for i in stops if i["r"] >= green_r and i["pnl"] >= 0]
    chop = [i for i in stops if never_r < i["r"] < green_r]
    return {
        "rows_total": len(rows),
        "rows_with_peak": len(usable),
        "rows_without_peak": len(no_peak),
        "stop_quality": {"clean": clean_stops, "legacy": legacy_stops},
        "r_only_clean": r_block,
        "coverage_pct": round(100.0 * len(usable) / len(rows), 1) if rows else 0.0,
        "all": blk(usable),
        "money": {
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "winrate": round(100.0 * wr_, 1),
            "expectancy_usd": expectancy,
            "expectancy_r": round(expectancy / r_unit, 3) if expectancy is not None and r_unit else None,
            "r_unit_usd": round(r_unit, 2) if r_unit else None,
            "rows": len(usable),
            "rows_clean": clean_stops,
            "r_unit_usd": round(r_unit, 2) if r_unit else None,
            "expectancy_r": round(expectancy / r_unit, 3) if expectancy is not None and r_unit else None,
        },
        "never_green_closing": cluster,
        "never_green": blk(buckets["never_green"]),
        "noise": blk(buckets["noise"]),
        "green_then_lost": blk(buckets["green_then_lost"]),
        "green_and_won": blk(buckets["green_and_won"]),
        "stops": {
            "n": len(stops),
            "never_green": len(never),
            "never_green_pct": round(100.0 * len(never) / len(stops), 1) if stops else 0.0,
            "green_then_lost": len(green_lost),
            "green_then_lost_pct": round(100.0 * len(green_lost) / len(stops), 1) if stops else 0.0,
            "chop": len(chop),
            "chop_pct": round(100.0 * len(chop) / len(stops), 1) if stops else 0.0,
            "pnl_chop": total(chop),
            "green_locked": len(green_locked),
            "green_locked_pct": round(100.0 * len(green_locked) / len(stops), 1) if stops else 0.0,
            "pnl_never_green": total(never),
            "pnl_green_lost": total(green_lost),
            "pnl_green_locked": total(green_locked),
        },
        "by_symbol": {
            s: blk(v)
            for s, v in sorted(
                ((s, [i for i in usable if i["symbol"] == s]) for s in {i["symbol"] for i in usable}),
                key=lambda kv: -len([i for i in usable if i["symbol"] == kv[0]]),
            )
        },
        "reason_counts": dict(Counter(i["reason"] for i in usable).most_common()),
        # P&L per exit reason: a reason that only ever appears on losing rows is a
        # defect or a guard firing when it should not, and it needs a price tag.
        # دلار از همه‌ی ردیف‌ها (مخرج R ندارد). ستون R فقط از ردیف سالم،
        # و اگر برای آن دلیل ردیف سالمی نباشد، null می‌ماند.
        "by_reason": {
            r: {
                **blk(v),
                "median_r_clean": (
                    round(
                        sorted(i["r"] for i in v if i.get("clean_stop"))[
                            len([i for i in v if i.get("clean_stop")]) // 2
                        ],
                        3,
                    )
                    if any(i.get("clean_stop") for i in v)
                    else None
                ),
                "n_clean": sum(1 for i in v if i.get("clean_stop")),
            }
            for r, v in sorted(
                ((r, [i for i in usable if i["reason"] == r]) for r in {i["reason"] for i in usable}),
                key=lambda kv: kv[1][0]["pnl"] * len(kv[1]),
            )
        },
        "r_basis": {"clean": len(r_rows_all), "used": len(r_base), "all_rows": len(usable)},
    }


def print_report(a: dict[str, Any], *, top: int = 12) -> None:
    bar = "=" * 78
    print(bar)
    print(f"PEAK ANATOMY  —  did the trade ever go green?   [v{SCRIPT_VERSION}]")
    if SCRIPT_VERSION < NEEDED_VERSION:
        print()
        print(f"  ⚠ این نسخه {SCRIPT_VERSION} است. به‌روزرسانی لازم است.")
        return 2
    print(bar)
    print(f"  ردیف با peak_favorable : {a['rows_with_peak']} از {a['rows_total']}  ({a['coverage_pct']}%)")
    print(f"  ردیف بدون فیلد         : {a['rows_without_peak']}")
    c = a.get("stop_quality") or {}
    if c.get("clean"):
        print(f"  ردیف با stop_initial   : {c['clean']}   (سالم — مخرج R درست)")
    if c.get("legacy"):
        print(f"  ردیف بدون stop_initial : {c['legacy']}   (قدیمی — استاپ توسط تریل جابه‌جا شده)")
        if not c.get("clean"):
            print()
            print("  ⚠ هیچ ردیف سالمی نیست. اعداد R زیر از ردیف‌های قدیمی می‌آیند و")
            print("    برای *برنده‌ها* مخرج کوچک‌تر از واقعیت است، پس peak R باد کرده.")
            print("    ستون‌های دلاری و درصد برد همچنان معتبرند.")
    if a["rows_with_peak"] == 0:
        print()
        print("  هنوز هیچ ردیفی peak_favorable ندارد.")
        print("  یعنی هیچ معامله‌ای با کد نو بسته نشده، یا فیلد به لاگ نمی‌رسد.")
        return

    # سه سبد بر پایه‌ی R است. اگر ردیف سالم کم است، این سبدها را فقط از
    # ردیف سالم می‌سازیم و اگر صفر باشد، کل بلوک را چاپ نمی‌کنیم — چون
    # مخرج R برای برنده‌های کهنه کوچک‌تر از واقعیت است و سبد را جعل می‌کند.
    rb = a.get("r_only_clean") or {}
    if not rb or not rb.get("rows"):
        print()
        print(bar)
        print("سه سبد — چاپ نشد")
        print(bar)
        print("  ⚠ صفر ردیف سالم (بدون stop_initial).")
        print("    مخرج R در ردیف‌های کهنه توسط تریل کوچک شده، پس «هرگز سبز نشد»")
        print("    و «سبز شد و بردیم» واقعی نیستند. بلوک‌های دلاری زیر معتبرند.")
        print("    صبر کن تا معامله‌های نو بسته شوند.")
        a = {**a, "never_green": {"n": 0}, "noise": {"n": 0},
             "green_then_lost": {"n": 0}, "green_and_won": {"n": 0}}
        _skip_buckets = True
    else:
        _skip_buckets = False
        b2 = rb["buckets"]
        a = {**a,
             "never_green": b2.get("never_green", {"n": 0}),
             "noise": b2.get("noise", {"n": 0}),
             "green_then_lost": b2.get("green_then_lost", {"n": 0}),
             "green_and_won": b2.get("green_and_won", {"n": 0})}

    if not _skip_buckets:
        print()
        print(bar)
        print(f"سه سبد — هر معامله دقیقاً در یکی   (فقط {rb['rows']} ردیف سالم؛"
              f" {rb.get('excluded_legacy', 0)} ردیف کهنه کنار گذاشته شد)")
        print(bar)
    if not _skip_buckets:
        hdr = f"  {'باکت':22s} {'تعداد':>6s} {'سهم':>7s} {'سود':>11s} {'برد':>7s} {'peak میانه':>11s}"
        print(hdr)
        print("  " + "-" * (len(hdr) - 2))
        n_rows = rb["rows"]
        for key, label in (
            ("never_green", "هرگز سبز نشد"),
            ("noise", "نوسان (۰.۱–۰.۵ R)"),
            ("green_then_lost", "سبز شد، دادیم رفت"),
            ("green_and_won", "سبز شد و بردیم"),
        ):
            b = a[key]
            if not b.get("n"):
                print(f"  {label:22s} {0:6d} {'0.0%':>7s} {'+0.00':>11s} {'-':>7s} {'-':>11s}")
                continue
            share = f"{100.0 * b['n'] / n_rows:.1f}%"
            pnl = f"{b.get('pnl', 0.0):+.2f}"
            wr = f"{b['winrate']}%" if b.get("winrate") is not None else "-"
            pk = f"{b['peak_r_median']} R" if b.get("peak_r_median") is not None else "-"
            print(f"  {label:22s} {b['n']:6d} {share:>7s} {pnl:>11s} {wr:>7s} {pk:>11s}")
    m = a["money"]
    print()
    print(bar)
    print("پول واقعی — این‌ها با میانه peak فرق دارند")
    print(bar)
    if m.get("avg_win") is not None and m.get("avg_loss") is not None:
        print(f"  میانگین برد        : {m['avg_win']:+8.2f} دلار")
        print(f"  میانگین باخت       : {m['avg_loss']:+8.2f} دلار")
        print(f"  برد                : {m['winrate']:7.1f}%   (از {m.get('rows', 0)} ردیف)")
        print(f"  امید ریاضی         : {m['expectancy_usd']:+8.3f} دلار به ازای معامله")
        if m["r_unit_usd"]:
            print(f"  1R (= میانگین باخت) : {m['r_unit_usd']:8.2f} دلار")
            print(f"  امید ریاضی در R    : {m['expectancy_r']:+8.3f} R")
        print()
        if m["avg_win"] and m["avg_loss"]:
            print(f"  میانگین برد  = {m['avg_win'] / m['r_unit_usd']:+.2f} R")
            print(f"  میانگین باخت = {m['avg_loss'] / m['r_unit_usd']:+.2f} R")
    if a["never_green_closing"]:
        c = a["never_green_closing"]
        print()
        print(f"  «هرگز سبز» چه وقت بسته شد: {c['n']} معامله در {c['span_h']} ساعت")
        print(f"    فاصله میانه بین دو بسته: {c['median_gap_min']} دقیقه")
        print(f"    نیمه اول بازه: {c['first_half_share']}%  (۵۰% = پراکنده، نزدیک ۱۰۰% = یک رویداد)")

    s = a["stops"]
    print()
    print(bar)
    print("تقسیم استاپ‌ها")
    print(bar)
    print(f"  کل استاپ/تریل          : {s['n']}")
    print(f"  هرگز سبز نشد           : {s['never_green']}  ({s['never_green_pct']}%)   {s['pnl_never_green']:+.2f}   ← ورود بد")
    print(f"  سبز شد، دادیم رفت (باخت): {s['green_then_lost']}  ({s['green_then_lost_pct']}%)   {s['pnl_green_lost']:+.2f}   ← خروج بد")
    print(f"  سبز شد، تریل قفل کرد    : {s['green_locked']}  ({s['green_locked_pct']}%)   {s['pnl_green_locked']:+.2f}   ← درست کار کرد")
    print()
    print(f"  نویز (۰.۱–۰.۵ R)        : {s['chop']}  ({s['chop_pct']}%)   {s['pnl_chop']:+.2f}   ← استاپ در نویز")
    total_accounted = s['never_green'] + s['chop'] + s['green_then_lost'] + s['green_locked']
    print()
    print(f"  جمع چهار سبد = {total_accounted} از {s['n']}  {'✓' if total_accounted == s['n'] else '✗ نمی‌خواند'}")

    if a["by_reason"]:
        print()
        print(bar)
        print("دلیل خروج — با پول (همه‌ی ردیف‌ها؛ ستون R فقط از ردیف سالم)")
        print(bar)
        print(f"  {'دلیل':24s} {'n':>5s} {'سود':>10s} {'برد':>7s} {'میانه R':>9s}  {'(از چند سالم)':>13s}")
        print("  " + "-" * 60)
        for reason, b in a["by_reason"].items():
            wr = f"{b['winrate']}%" if b["winrate"] is not None else "-"
            pk = f"{b['median_r_clean']}" if b.get("median_r_clean") is not None else "—"
            flag = "  ← همه باخت" if b["winrate"] == 0.0 and b["n"] >= 3 else ""
            nc = f"({b['n_clean']})" if b.get("n_clean") is not None else ""
            print(f"  {reason[:24]:24s} {b['n']:5d} {b['pnl']:+10.2f} {wr:>7s} {pk:>9s}  {nc:>13s}{flag}")

    if a["by_symbol"]:
        print()
        print(bar)
        print("به تفکیک نماد (بیشترین تعداد)")
        print(bar)
        print(f"  {'نماد':24s} {'n':>5s} {'سود':>10s} {'برد':>7s}")
        for sym, b in list(a["by_symbol"].items())[:top]:
            wr = f"{b['winrate']}%" if b["winrate"] is not None else "-"
            print(f"  {sym[:24]:24s} {b['n']:5d} {b['pnl']:+10.2f} {wr:>7s}")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Peak anatomy over the live paper journals.")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--ledger", type=Path, action="append", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--never-r", type=float, default=0.10)
    ap.add_argument("--green-r", type=float, default=0.50)
    args = ap.parse_args()

    files = args.ledger or sorted(args.logs_dir.glob("*trades*.jsonl"))
    if not files:
        print(f"هیچ فایل *trades*.jsonl در {args.logs_dir} نیست.", file=sys.stderr)
        return 2

    rows: list[dict[str, Any]] = []
    for f in files:
        try:
            with f.open("rb") as fh:
                for line in fh:
                    if not line.endswith(b"\n"):
                        break
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        rows.append(row)
        except OSError as exc:
            print(f"  نشد بخوانم {f}: {exc}", file=sys.stderr)

    if not rows:
        print("هیچ ردیفی خوانده نشد.", file=sys.stderr)
        return 2

    result = audit(rows, never_r=args.never_r, green_r=args.green_r)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print_report(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
