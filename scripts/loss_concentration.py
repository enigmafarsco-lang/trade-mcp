#!/usr/bin/env python3
"""تمام ضرر از کجا می‌آید؟ یک نماد یا یک الگو؟

    python3 ./scripts/loss_concentration.py --logs-dir ~/trade-mcp-live/logs

فقط می‌خواند. ORDERS=0.

مسئله: ۸۵۷ معامله، ۱۵ نماد از ۲۱ ضررده. اگر ضرر پخش‌شده باشد، مشکل
استراتژی است. اگر در چند نماد جمع شده باشد، مشکل انتخاب بازار است.

این اسکریپت «همه‌چیز منهای X» را حساب می‌کند و می‌گوید هر معامله چقدر
می‌ماند. اگر حذف یک گروه، نتیجه را از منفی به صفر ببرد، آن گروه کل
مشکل است — نه یک علامت.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.1"

GROUPS = {
    "USDJPY_i": "ین", "EURJPY_i": "ین", "GBPJPY_i": "ین",
    "AUDJPY_i": "ین", "DJCJPC_i": "ین",
    "XAUUSD_i": "فلز", "XAGUSD_i": "فلز",
    "US30_i": "شاخص آمریکا", "NAS100_i": "شاخص آمریکا", "US500_i": "شاخص آمریکا",
    "GER40_i": "شاخص اروپا",
    "CRUDEF7_i": "انرژی", "WTI_i": "انرژی", "BRENTF7_i": "انرژی",
    "GBPUSD_i": "ارز",
    "BTCUSD_i": "کریپتو", "BITCOIN_i": "کریپتو", "ETHEREUM_i": "کریپتو",
}


def num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def group_of(sym: str) -> str:
    if sym in GROUPS:
        return GROUPS[sym]
    for k, g in GROUPS.items():
        if sym.startswith(k.split("_")[0]):
            return g
    return "سایر"


def load(logs: Path) -> dict[str, list[float]]:
    by: dict[str, list[float]] = defaultdict(list)
    for f in sorted(logs.glob("*trades*.jsonl")):
        for line in f.open(encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if not isinstance(r, dict):
                continue
            sym, pnl = r.get("symbol"), r.get("net_pnl_usd")
            if not sym or pnl is None:
                continue
            by[str(sym)].append(num(pnl))
    return by


def blk(pnls: list[float]) -> tuple[int, float, int]:
    return len(pnls), sum(pnls), sum(1 for p in pnls if p > 0)


def main() -> int:
    ap = argparse.ArgumentParser(description="where the loss lives (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    args = ap.parse_args()

    by = load(args.logs_dir)
    if not by:
        print("هیچ ردیف معامله‌ای پیدا نشد.", file=sys.stderr)
        return 2

    allp = [p for v in by.values() for p in v]
    n_all, t_all, _ = blk(allp)

    print("=" * 78)
    print(f"LOSS CONCENTRATION  —  ضرر کجا نشسته؟   [v{SCRIPT_VERSION}]")
    print("=" * 78)
    print(f"  {n_all} معامله روی {len(by)} نماد  →  {t_all:+.2f} دلار"
          f"  ({t_all/n_all:+.3f} هر معامله)")

    # ── به تفکیک گروه ──
    g: dict[str, list[float]] = defaultdict(list)
    for sym, pnls in by.items():
        g[group_of(sym)].extend(pnls)

    print()
    print("=" * 78)
    print("گروه‌ها")
    print("=" * 78)
    print(f"  {'گروه':14s} {'نماد':>5s} {'معامله':>7s} {'سود':>10s} {'هر معامله':>11s} {'سهم ضرر':>9s}")
    print("  " + "-" * 62)
    neg_total = sum(t for _, t, _ in (blk(v) for v in g.values()) if t < 0)
    rows = []
    for name, pnls in g.items():
        nsym = sum(1 for s in by if group_of(s) == name)
        n, t, _ = blk(pnls)
        rows.append((name, nsym, n, t))
    for name, nsym, n, t in sorted(rows, key=lambda x: x[3]):
        share = f"{100*t/neg_total:5.1f}%" if t < 0 and neg_total else "   —"
        print(f"  {name:14s} {nsym:>5d} {n:>7d} {t:>+10.2f} {t/n:>+11.2f} {share:>9s}")

    # ── «همه‌چیز منهای X» ──
    print()
    print("=" * 78)
    print("همه‌چیز منهای X — اگر آن را معامله نمی‌کردی")
    print("=" * 78)
    print(f"  {'حذف‌شده':22s} {'معامله':>7s} {'سود':>10s} {'هر معامله':>11s}")
    print("  " + "-" * 56)

    def minus(pred) -> None:
        keep = [p for s, v in by.items() if not pred(s) for p in v]
        n, t, _ = blk(keep)
        label = pred.__doc__ or ""
        print(f"  {label:22s} {n:>7d} {t:>+10.2f} {t/n:>+11.2f}")

    def d_yen(s): 
        """گروه ین"""
        return group_of(s) == "ین"
    def d_us30(s):
        """US30_i"""
        return s == "US30_i"
    def d_both(s):
        """ین + US30"""
        return group_of(s) == "ین" or s == "US30_i"
    def d_neg(s):
        """همه‌ی نمادهای ضررده"""
        return sum(by[s]) < 0
    def d_none(s):
        """هیچ (شاهد)"""
        return False

    for f in (d_none, d_yen, d_us30, d_both, d_neg):
        minus(f)

    print()
    print("  ⓘ اگر «ین + US30» را حذف کنیم و بقیه صفر شود،")
    print("    آن ۶ نماد کل مسئله‌اند — نه استراتژی، نه استاپ، نه تریل.")
    print()
    print("  ⚠ ولی: خودِ «کدام نماد» ممکن است بخت یک دوره باشد.")
    print("    باید روی روزهای دیگر هم همین ۶ نماد منفی بمانند.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
