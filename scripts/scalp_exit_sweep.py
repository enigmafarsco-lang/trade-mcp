#!/usr/bin/env python3
"""تست «شرط‌های خروج» کامیت مرجع (V8-SLOPE-EXIT / V3-48H-CAP / V10-PRO-LADDER) روی موتور اسکالپ.

کامیت مرجع یک مجموعهٔ خروج/بستن دارد:
  * `BASE_TP`          — خروج سود در VWAP + دلتای پیپ (همان «هدف» در موتور ما ⇒ محور rr)
  * `FSTOP_100/200/300`— `BASKET_FLOAT_STOP`: بستن وقتی زیان شناور از آستانه رد شود
  * `BRAKE_EXIT`       — بستن وقتی شیب `reverse_sec` (پیش‌فرض ۶۰ ثانیه) خلاف جهت معامله برگردد
  * `TIME_CAP_48H`     — سقف زمان نگه‌داری
  * `WEEKEND_FLATTEN`  — جمعه از ۱۶:۰۰ UTC بستن اجباری + ورود ممنوع

هر کدام در موتور ما به یک سوییچ واقعی تبدیل شده‌اند (`exit_modes += "brake"`, `fstop_r/fstop_usd`,
`max_hold_min`, `fri_flat_hour`). این اسکریپت همان‌ها را با `set1.json` روی تیک‌های واقعی می‌سنجد.

اجرا:
  python3 scripts/scalp_exit_sweep.py --months 2026-07 --axis all
  python3 scripts/scalp_exit_sweep.py --months 2026-06 2026-07 ... 2026-12 --axis best
"""
from __future__ import annotations

import argparse
import gzip
import json
import pickle
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_motor as sm  # noqa: E402
from trade_mcp.candle_replay import Tick  # noqa: E402

SETTINGS = ROOT.parent / "trade-mcp" / "set1.json"
USD_PER_UNIT = 1.0  # XAU ۰.۰۱ لات ⇒ ۱ دلار برای هر ۱ دلار حرکت قیمت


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


def variants(axis: str) -> list[dict]:
    """فهرست پیکربندی‌ها. هر ردیف فقط همان یک تغییر را نسبت به set1.json دارد."""
    out: list[dict] = [{"axis": "base", "name": "base", "patch": {}}]
    if axis in ("all", "brake", "best"):
        for sec in (30, 60, 120, 300):
            out.append({"axis": "brake", "name": f"brake_only_{sec}s",
                        "patch": {"exit_modes": ["stop", "brake"], "brake_sec": sec}})
            out.append({"axis": "brake", "name": f"brake+colour_{sec}s",
                        "patch": {"exit_modes": ["colour", "stop", "brake"], "brake_sec": sec}})
        # نسخهٔ منصفانه‌تر: ترمز فقط بعد از باز شدن معامله (کامیت مرجع هم ترمز را روی سبد ≥۲ لگ می‌زند)
        for bars in (5, 10, 20):
            out.append({"axis": "brake", "name": f"brake_60s_min{bars}bars",
                        "patch": {"exit_modes": ["colour", "stop", "brake"], "brake_sec": 60,
                                  "brake_min_bars": bars}})
    if axis in ("all", "fstop", "best"):
        for r in (0.25, 0.5, 0.75, 1.0):
            out.append({"axis": "fstop", "name": f"fstop_{r}R",
                        "patch": {"fstop_r": r}})
        for usd in (100.0, 200.0, 300.0):
            # آستانه‌های خودِ کامیت (−۱۰۰/−۲۰۰/−۳۰۰ دلار)
            out.append({"axis": "fstop", "name": f"fstop_usd_{int(usd)}",
                        "patch": {"fstop_usd": usd, "usd_per_price_unit": USD_PER_UNIT}})
    if axis in ("all", "timecap", "best"):
        for m in (10, 30, 60, 120, 240):
            out.append({"axis": "timecap", "name": f"time_cap_{m}min",
                        "patch": {"max_hold_min": m}})
    if axis in ("all", "fri", "best"):
        out.append({"axis": "fri", "name": "fri_flat_16utc", "patch": {"fri_flat_hour": 16}})
    if axis in ("all", "tp", "best"):
        # «حد سود دلاری» ۱$ تا ۱۰$ — سوییچ مستقل، با «برگشت رنگ» به‌عنوان خروج پشتیبان
        for usd in range(1, 11):
            out.append({"axis": "tp", "name": f"tp_usd_{usd}", "patch": {"tp_usd": float(usd)}})
        # «نردبان پله‌ای افت سود»: گام ۱..۵ دلار × میانگین روی ۱/۳/۵ کندل
        for step in (1, 2, 3, 5):
            for avg in (1, 3, 5):
                out.append({"axis": "tp_ladder", "name": f"ladder_step{step}_avg{avg}",
                            "patch": {"tp_ladder_step": float(step), "tp_ladder_avg_bars": avg}})
    if axis == "tp_nolock":
        # همان پیکربندی‌ها با «قفل ورود مجدد» خاموش ⇒ عددهای آلودهٔ قبلی (زنجیرهٔ ورود فوری) برای مقایسه
        for usd in (1.0, 3.0, 5.0, 10.0):
            out.append({"axis": "tp_nolock", "name": f"tp_usd_{int(usd)}_nolock",
                        "patch": {"tp_usd": usd, "reentry_lock": False}})
        out.append({"axis": "tp_nolock", "name": "ladder_step5_avg1_nolock",
                    "patch": {"tp_ladder_step": 5.0, "tp_ladder_avg_bars": 1, "reentry_lock": False}})
    if axis in ("all", "rr", "best"):
        for rr in (1.0, 1.5, 3.0, 4.0):
            out.append({"axis": "rr", "name": f"rr_{rr}", "patch": {"rr": rr}})
    if axis in ("all", "equiv"):
        for sla in (1.5, 3.0, 4.5):
            out.append({"axis": "equiv", "name": f"sl_atr_{sla}",
                        "patch": {"sl_atr": sla}})
    return out


def measure(month: str, base: dict, patch: dict, ticks=None, bars=None) -> dict:
    if ticks is None:
        ticks = load_ticks(month)
    if bars is None:
        bars = sm.build_bars(ticks, int(base.get("seconds", 120)))
    payload = {**base, **patch}
    opts = sm.parse_opts(payload)
    brk = None
    if opts.brake_sec > 0:
        brk = sm.tick_reversal(ticks, bars, opts.seconds, opts.brake_sec)
    res = sm.run_scalp(bars, opts, None, None, brk)
    tr = res["trades"]
    pts = [t["points"] for t in tr]
    wins = [p for p in pts if p > 0]
    losses = [-p for p in pts if p <= 0]
    reasons = Counter(t["reason"] for t in tr)
    return {
        "month": month,
        "trades": len(tr),
        "gp": round(sum(wins), 2),
        "gl": round(sum(losses), 2),
        "win": round(100 * len(wins) / len(tr), 2) if tr else 0.0,
        "net": round(sum(pts), 2),
        "net_usd": round(sum(pts) * USD_PER_UNIT, 2),
        "pf": round(sum(wins) / sum(losses), 3) if losses else None,
        "avgR": round(statistics.mean([t["r"] for t in tr]), 4) if tr else 0.0,
        "avg_bars": round(statistics.mean([t["bars"] for t in tr]), 2) if tr else 0.0,
        "legs": max(res["leg"]) if res["leg"] else 0,
        "reasons": dict(reasons.most_common(6)),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--month", default="2026-07")
    ap.add_argument("--months", nargs="*", default=None)
    ap.add_argument("--axis", default="all",
                    choices=["all", "brake", "fstop", "timecap", "fri", "rr", "equiv", "tp", "tp_nolock", "best"])
    ap.add_argument("--out", default="/tmp/scalp_exit_sweep.json")
    args = ap.parse_args()

    months = args.months or [args.month]
    base = settings()
    rows: list[dict] = []
    for month in months:
        ticks = load_ticks(month)
        bars = sm.build_bars(ticks, int(base.get("seconds", 120)))
        for v in variants(args.axis):
            r = measure(month, base, v["patch"], ticks, bars)
            r.update({"axis": v["axis"], "variant": v["name"]})
            rows.append(r)
            print(json.dumps(r, ensure_ascii=False), flush=True)
    Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    print(f"\nwrote {args.out} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
