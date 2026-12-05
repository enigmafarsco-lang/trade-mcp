#!/usr/bin/env python3
"""Owner-method 24h backtest — fade M1 candles, always in the market.

RULES (exactly as the owner described them; every rule is a CLI flag so he can
flip any of them and re-run — no hidden algorithm):

  ENTRY         M1 candle closes bullish -> SELL (fade); bearish -> BUY.
                (--entry follow flips this: buy into bullish, sell into bearish)
  EXIT-FLIP     a candle closes in the opposite direction of the entry candle
                -> close the trade right there, do not leave it open.
  EXIT-2AGAINST two consecutive candles close against the position
                -> close with the loss, do not let it run deeper.
  RE-ENTRY      right after a close the entry condition is checked again —
                the chart is never left without a trade. After a flip-exit the
                flip candle itself is the opposite signal, so we reverse
                immediately; after a 2-against stop we wait for the next
                candle close (a stop that re-enters instantly is no stop).
  DOJI          close == open: no signal, no flip, breaks the against-streak.

Data: logs/s1_ticks_<SYM>_<YYYYMMDD>.jsonl (1-second ticks) -> M1 candles
(mid price). Fills at the signal candle's last tick: buy at ask, sell at bid.
No commission / slippage modeled. P&L in USD via Alpari contract specs.

Compare: engine journal logs/multi_symbol_aw_v5_trades.jsonl (closed trades
inside the same window) — actual engine P&L vs this method's P&L.

Usage (on the live machine, where the tick recorder writes logs/):
    python3 scripts/owner_method_backtest.py
    python3 scripts/owner_method_backtest.py --hours 24 --lot 0.01
    python3 scripts/owner_method_backtest.py --entry follow   # test the converse
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.multi_symbol_aw_v4 import AlpariSymbolSpec, load_alpari_specs  # noqa: E402

TICK_RE = re.compile(r"^s1_ticks_(.+?)_(\d{8})\.jsonl$")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--hours", type=float, default=24.0, help="lookback window in hours (default 24)")
    p.add_argument("--lot", type=float, default=0.01, help="fixed lot per trade (default 0.01)")
    p.add_argument(
        "--entry",
        choices=["fade", "follow"],
        default="fade",
        help="fade = sell into bullish candle / buy into bearish (owner's words); "
        "follow = with the candle",
    )
    p.add_argument("--no-flip-exit", action="store_true",
                   help="disable exit when candle direction flips")
    p.add_argument("--no-two-against", action="store_true",
                   help="disable exit after 2 candles against the position")
    p.add_argument("--no-reverse-on-flip", action="store_true",
                   help="after a flip-exit, stay flat until the next candle "
                   "(default: reverse immediately on the flip candle)")
    p.add_argument("--logs-dir", default=str(ROOT / "logs"))
    p.add_argument("--journal", default=str(ROOT / "logs" / "multi_symbol_aw_v5_trades.jsonl"))
    p.add_argument("--out", default=str(ROOT / "reports" / "paper_live" / "owner_method_24h.json"))
    p.add_argument("--symbols", default="",
                   help="comma-separated symbol filter (default: all with tick files)")
    return p.parse_args()


def discover_symbols(logs_dir: Path) -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = defaultdict(list)
    try:
        files = sorted(logs_dir.glob("s1_ticks_*.jsonl"))
    except OSError:
        return {}
    for p in files:
        m = TICK_RE.match(p.name)
        if m:
            found[m.group(1)].append(p)
    return dict(found)


def load_ticks(files: list[Path]) -> list[tuple[int, float, float]]:
    rows: list[tuple[int, float, float]] = []
    for f in files:
        try:
            with f.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                        ts = int(r["ts"])
                        bid = float(r["bid"])
                        ask = float(r["ask"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    if bid > 0 and ask > 0:
                        rows.append((ts, bid, ask))
        except OSError:
            continue
    rows.sort(key=lambda x: x[0])
    return rows


def build_m1(ticks: list[tuple[int, float, float]]) -> list[dict]:
    candles: dict[int, dict] = {}
    for ts, bid, ask in ticks:
        b = ts - (ts % 60)
        mid = (bid + ask) / 2.0
        c = candles.get(b)
        if c is None:
            candles[b] = {"t": b, "o": mid, "h": mid, "l": mid, "c": mid,
                          "bid": bid, "ask": ask, "n": 1}
        else:
            c["h"] = max(c["h"], mid)
            c["l"] = min(c["l"], mid)
            c["c"] = mid
            c["bid"] = bid
            c["ask"] = ask
            c["n"] += 1
    return [candles[k] for k in sorted(candles)]


def run_method(candles: list[dict], spec: AlpariSymbolSpec, *, entry_mode: str,
               flip_exit: bool, two_against: bool, reverse_on_flip: bool,
               lot: float) -> list[dict]:
    """Candle-by-candle state machine. Returns closed trades (+ open_at_end)."""
    trades: list[dict] = []
    pos = 0            # +1 long, -1 short, 0 flat
    entry_dir = 0      # direction of the candle that opened the position
    against = 0        # consecutive candles closing against the position
    entry_px = 0.0
    entry_mid = 0.0
    entry_t = 0

    def do_open(side: int, candle: dict) -> None:
        nonlocal pos, entry_dir, against, entry_px, entry_mid, entry_t
        pos = side
        entry_dir = 1 if candle["c"] > candle["o"] else -1
        against = 0
        entry_mid = candle["c"]
        entry_px = candle["ask"] if side > 0 else candle["bid"]
        entry_t = candle["t"]

    def do_close(candle: dict, reason: str) -> None:
        nonlocal pos
        exit_px = candle["bid"] if pos > 0 else candle["ask"]
        upu = spec.usd_per_price_unit(entry_mid)
        pnl = pos * (exit_px - entry_px) * upu * lot
        trades.append({
            "side": "buy" if pos > 0 else "sell",
            "entry_t": entry_t,
            "exit_t": candle["t"],
            "entry_px": round(entry_px, 6),
            "exit_px": round(exit_px, 6),
            "pnl_usd": round(pnl, 4),
            "reason": reason,
        })
        pos = 0

    for candle in candles:
        d = 1 if candle["c"] > candle["o"] else (-1 if candle["c"] < candle["o"] else 0)
        if pos == 0:
            if d != 0:
                do_open(-d if entry_mode == "fade" else d, candle)
            continue
        is_against = (d != 0 and d == -pos)
        against = against + 1 if is_against else 0
        flipped = (d != 0 and d == -entry_dir)
        if (flip_exit and flipped) or (two_against and against >= 2):
            do_close(candle, "flip" if (flip_exit and flipped) else "two_against")
            if reverse_on_flip and flipped and d != 0:
                do_open(-d if entry_mode == "fade" else d, candle)
    if pos != 0 and candles:
        do_close(candles[-1], "open_at_end")
    return trades


def summarize(trades: list[dict]) -> dict:
    closed = [t for t in trades if t["reason"] != "open_at_end"]
    pnl = sum(t["pnl_usd"] for t in trades)
    wins = [t["pnl_usd"] for t in closed if t["pnl_usd"] > 0]
    losses = [t["pnl_usd"] for t in closed if t["pnl_usd"] < 0]
    return {
        "trades": len(closed),
        "open_at_end": len(trades) - len(closed),
        "pnl_usd": round(pnl, 2),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100.0 * len(wins) / len(closed), 1) if closed else 0.0,
        "avg_win_usd": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss_usd": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "by_reason": dict(sorted(
            {r: sum(1 for t in closed if t["reason"] == r)
             for r in {t["reason"] for t in closed}}.items()
        )),
    }


def load_journal(path: Path, t0: float, t1: float) -> tuple[dict, int]:
    per: dict[str, dict] = defaultdict(
        lambda: {"trades": 0, "pnl_usd": 0.0, "wins": 0, "losses": 0})
    n = 0
    if not path.exists():
        return per, 0
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return per, 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        ct = r.get("closed_at")
        if ct is None:
            continue
        try:
            ct = float(ct)
        except (TypeError, ValueError):
            continue
        if not (t0 <= ct <= t1):
            continue
        sym = str(r.get("symbol") or "?")
        pnl = float(r.get("net_pnl_usd") or 0.0)
        per[sym]["trades"] += 1
        per[sym]["pnl_usd"] += pnl
        if pnl > 0:
            per[sym]["wins"] += 1
        elif pnl < 0:
            per[sym]["losses"] += 1
        n += 1
    for v in per.values():
        v["pnl_usd"] = round(v["pnl_usd"], 2)
    return per, n


def fallback_spec(symbol: str) -> AlpariSymbolSpec:
    base = symbol[:-2] if symbol.endswith("_i") else symbol
    if len(base) == 6 and base.isalpha():
        return AlpariSymbolSpec(symbol, "FX", 100000.0, "USD", 5)
    return AlpariSymbolSpec(symbol, "OTHER", 1.0, "USD", 2)


def fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def main() -> int:
    args = parse_args()
    logs_dir = Path(args.logs_dir)
    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
    found = discover_symbols(logs_dir)
    if not found:
        print(f"NO TICK FILES in {logs_dir} — run this on the live machine where the "
              "recorder writes logs/s1_ticks_<SYM>_<DATE>.jsonl")
        return 1
    if args.symbols:
        keep = {s.strip() for s in args.symbols.split(",") if s.strip()}
        found = {k: v for k, v in found.items() if k in keep}
        if not found:
            print(f"none of the requested symbols have tick files: {sorted(keep)}")
            return 1

    n_files = int(math.ceil(args.hours / 24.0)) + 1
    per_symbol_ticks: dict[str, list[tuple[int, float, float]]] = {}
    t1 = 0
    for sym, files in found.items():
        rows = load_ticks(files[-n_files:])
        if rows:
            per_symbol_ticks[sym] = rows
            t1 = max(t1, rows[-1][0])
    if not per_symbol_ticks or t1 == 0:
        print("tick files exist but contain no usable rows")
        return 1
    t0 = t1 - int(args.hours * 3600)

    rules = {
        "entry": args.entry,
        "exit_on_flip": not args.no_flip_exit,
        "exit_two_against": not args.no_two_against,
        "reverse_on_flip": not args.no_reverse_on_flip,
        "lot": args.lot,
        "hours": args.hours,
    }

    print("=" * 100)
    print("روش مالک — بک‌تست ۲۴ ساعته روی تیک‌های ثانیه‌ای → کندل M1 (همیشه داخل بازار)")
    print(f"ورود: {'فروش روی کندل صعودی / خرید روی کندل نزولی (fade)' if args.entry == 'fade' else 'هم‌جهت با کندل (follow)'}"
          f" | خروج روی عکس‌شدن جهت: {'بله' if rules['exit_on_flip'] else 'خیر'}"
          f" | خروج بعد از ۲ کندل خلاف جهت: {'بله' if rules['exit_two_against'] else 'خیر'}"
          f" | برگشت فوری بعد از خروج روی عکس‌شدن: {'بله' if rules['reverse_on_flip'] else 'خیر'}"
          f" | لات ثابت: {args.lot}")
    print(f"بازه: {fmt_ts(t0)}  تا  {fmt_ts(t1)}   (آخرین تیک موجود)")
    print("=" * 100)

    report: dict = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "window": {"from_ts": t0, "to_ts": t1, "hours": args.hours},
        "rules": rules,
        "symbols": {},
    }
    tot_owner = {"trades": 0, "pnl_usd": 0.0, "wins": 0, "losses": 0}
    assumed: list[str] = []

    header = (f"{'SYMBOL':<22}{'OWNER trades':>13}{'OWNER P&L $':>12}{'WIN%':>7}"
              f"{'ENGINE trades':>14}{'ENGINE P&L $':>13}{'DIFF $':>11}")
    print(header)
    print("-" * len(header))

    for sym in sorted(per_symbol_ticks):
        rows = [r for r in per_symbol_ticks[sym] if t0 <= r[0] <= t1]
        candles = [c for c in build_m1(rows) if c["t"] + 60 <= t1]
        spec = specs.get(sym)
        spec_assumed = spec is None
        if spec is None:
            spec = fallback_spec(sym)
            assumed.append(sym)
        trades = run_method(
            candles, spec,
            entry_mode=args.entry,
            flip_exit=rules["exit_on_flip"],
            two_against=rules["exit_two_against"],
            reverse_on_flip=rules["reverse_on_flip"],
            lot=args.lot,
        )
        s = summarize(trades)
        report["symbols"][sym] = {
            "candles": len(candles),
            "from_ts": candles[0]["t"] if candles else None,
            "to_ts": candles[-1]["t"] if candles else None,
            "spec_assumed": spec_assumed,
            "owner": s,
            "trades": trades,
        }
        tot_owner["trades"] += s["trades"]
        tot_owner["pnl_usd"] += s["pnl_usd"]
        tot_owner["wins"] += s["wins"]
        tot_owner["losses"] += s["losses"]

    journal, n_journal = load_journal(Path(args.journal), t0, t1)
    tot_engine = {"trades": 0, "pnl_usd": 0.0}
    for sym in sorted(report["symbols"]):
        s = report["symbols"][sym]["owner"]
        e = journal.get(sym, {"trades": 0, "pnl_usd": 0.0})
        report["symbols"][sym]["engine"] = e
        tot_engine["trades"] += e["trades"]
        tot_engine["pnl_usd"] += e["pnl_usd"]
        diff = round(s["pnl_usd"] - e["pnl_usd"], 2)
        print(f"{sym:<22}{s['trades']:>13}{s['pnl_usd']:>12.2f}{s['win_rate_pct']:>7.1f}"
              f"{e['trades']:>14}{e['pnl_usd']:>13.2f}{diff:>11.2f}")
    # engine-only symbols (traded by engine, no tick file here)
    extra = sorted(set(journal) - set(report["symbols"]))
    for sym in extra:
        e = journal[sym]
        tot_engine["trades"] += e["trades"]
        tot_engine["pnl_usd"] += e["pnl_usd"]
        report["symbols"][sym] = {"candles": 0, "owner": None, "engine": e}
        print(f"{sym:<22}{'-':>13}{'-':>12}{'-':>7}{e['trades']:>14}{e['pnl_usd']:>13.2f}{'-':>11}  (no tick file)")

    tot_owner["pnl_usd"] = round(tot_owner["pnl_usd"], 2)
    tot_engine["pnl_usd"] = round(tot_engine["pnl_usd"], 2)
    print("-" * len(header))
    print(f"{'TOTAL':<22}{tot_owner['trades']:>13}{tot_owner['pnl_usd']:>12.2f}"
          f"{(100.0 * tot_owner['wins'] / tot_owner['trades'] if tot_owner['trades'] else 0.0):>7.1f}"
          f"{tot_engine['trades']:>14}{tot_engine['pnl_usd']:>13.2f}"
          f"{round(tot_owner['pnl_usd'] - tot_engine['pnl_usd'], 2):>11.2f}")
    print()
    print(f"موتور فعلی (ژورنال، معاملات بسته‌شده در همین بازه): {n_journal} معامله، "
          f"{tot_engine['pnl_usd']:+.2f}$  |  روش مالک: {tot_owner['trades']} معامله، "
          f"{tot_owner['pnl_usd']:+.2f}$  |  تفاوت: "
          f"{round(tot_owner['pnl_usd'] - tot_engine['pnl_usd'], 2):+.2f}$")
    if assumed:
        print(f"توجه: اسپک قراردادی برای این نمادها در جدول پیش‌فرض نبود و حدس زده شد: {', '.join(assumed)}")
    print("توجه: پر شدن معاملات روی آخرین تیک کندل سیگنال (خرید=ask، فروش=bid)؛ "
          "کمیسیون و اسلیپیج لحاظ نشده؛ پوزیشن باز در انتهای بازه با قیمت آخر بسته و علامت‌گذاری شده.")

    report["totals"] = {"owner": tot_owner, "engine": tot_engine,
                        "diff_usd": round(tot_owner["pnl_usd"] - tot_engine["pnl_usd"], 2)}
    out = Path(args.out)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"گزارش کامل: {out}")
    except OSError as exc:
        print(f"warning: could not write report: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
