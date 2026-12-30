#!/usr/bin/env python3
"""پویش «فیلتر MA1»: پنجرهٔ خط MA1 تیک از ۲۰۰۰ تا ۶۰۰۰ با گام ۵.

قاعده (درخواست کاربر): «معامله باید هم‌جهت با این نمودار (MA1) باشد وگرنه نبندد/نبندد.»
یعنی ورود فقط وقتی شیب MA1 (میانگین متحرک mid روی تیک‌ها با پنجرهٔ N) هم‌جهت با معامله باشد؛
شیب صفر یا خلاف جهت = ورود ممنوع. علّی: MA1 در بستهٔ همان کندل و مقایسه با `slope_bars`
کندل قبل؛ هیچ نگاهی به آینده.

اجرا:
  python3 scripts/scalp_ma1_sweep.py --month 2026-07 --from 2000 --to 6000 --step 5
  python3 scripts/scalp_ma1_sweep.py --months 2026-06 2026-07 --n 2500 3000 3500
"""
from __future__ import annotations

import argparse
import gzip
import json
import pickle
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_motor as sm  # noqa: E402
from trade_mcp.candle_replay import Tick  # noqa: E402

SETTINGS = ROOT.parent / "trade-mcp" / "set1.json"


def _tick_dir(month: str) -> Path:
    return Path.home() / f"xau_m{month.replace('-', '_')}" / "XAUUSD_duka"


def load_ticks(month: str) -> list[Tick]:
    cache = Path(f"/tmp/ticks_{month}.pkl")
    if cache.exists():
        return pickle.loads(cache.read_bytes())
    files = sorted(_tick_dir(month).glob("*.jsonl.gz"))
    if not files:
        raise SystemExit(f"no tick files for {month} in {_tick_dir(month)}")
    ticks: list[Tick] = []
    for fp in files:
        with gzip.open(fp, "rt") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                ticks.append(Tick(ts=float(o["ts"]), bid=float(o["bid"]), ask=float(o["ask"])))
    cache.write_bytes(pickle.dumps(ticks))
    return ticks


def settings() -> dict:
    for cand in (Path("/tmp/arena-coding-uploads/set1.json"), SETTINGS):
        if cand.exists():
            return json.loads(cand.read_text())["scalp"]
    raise SystemExit("set1.json not found")


def run_month(month: str, n_values: list[int], base: dict, slope_bars: int = 1) -> list[dict]:
    ticks = load_ticks(month)
    bars = sm.build_bars(ticks, int(base.get("seconds", 120)))
    rows = []
    for n in n_values:
        ma1 = sm.tick_ma_direction(ticks, bars, int(base.get("seconds", 120)), n, slope_bars)
        opts = sm.parse_opts({**base, "ma1_filter": True, "ma1_n": n, "ma1_slope_bars": slope_bars})
        res = sm.run_scalp(bars, opts, None, ma1)
        tr = res["trades"]
        pts = [t["points"] for t in tr]
        wins = [p for p in pts if p > 0]
        losses = [-p for p in pts if p <= 0]
        rows.append({
            "month": month, "n": n, "trades": len(tr),
            "win": round(100 * len(wins) / len(tr), 2) if tr else 0.0,
            "net": round(sum(pts), 2),
            "pf": round(sum(wins) / sum(losses), 3) if losses else None,
            "avgR": round(statistics.mean([t["r"] for t in tr]), 4) if tr else 0.0,
        })
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--month", default="2026-07")
    ap.add_argument("--months", nargs="*", default=None)
    ap.add_argument("--n", nargs="*", type=int, default=None, help="پنجره‌های مشخص")
    ap.add_argument("--from", dest="n_from", type=int, default=2000)
    ap.add_argument("--to", dest="n_to", type=int, default=6000)
    ap.add_argument("--step", type=int, default=5)
    ap.add_argument("--slope-bars", type=int, default=1)
    ap.add_argument("--out", default="/tmp/ma1_sweep.json")
    args = ap.parse_args()

    n_values = args.n or list(range(args.n_from, args.n_to + 1, args.step))
    months = args.months or [args.month]
    base = settings()
    all_rows: list[dict] = []
    for m in months:
        all_rows.extend(run_month(m, n_values, base, args.slope_bars))
    Path(args.out).write_text(json.dumps(all_rows, ensure_ascii=False, indent=1))
    print(f"\nwrote {args.out} ({len(all_rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
