#!/usr/bin/env python3
"""کالبدشکافی ضررهای انتهای روند (R33) — نه پویش پارامتر، بلکه خودِ معامله‌های بازنده.

برای هر «پای رنگی» (یک روند از تقاطع تا تقاطع) معامله‌های موتور پایه را جمع می‌زند و
همان الگویی را که کاربر گفت اندازه می‌گیرد: چند برد +۳$ در انتهای روند با **یک** ضرر
بزرگ‌تر از کل سود همان روند پاک می‌شود. سپس همان معاملهٔ بد را با ورود/خروج/دلیل/کندل
و اسپردِ پرداخت‌شده چاپ می‌کند.
"""
from __future__ import annotations

import json
import pickle
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from trade_mcp import scalp_motor as sm  # noqa: E402

MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
LOT = 0.01
TARGET_LOT = 0.30


def main() -> int:
    base = json.loads(Path("/tmp/arena-coding-uploads/set1.json").read_text())["scalp"]
    all_tr: list[dict] = []
    for m in MONTHS:
        ticks = pickle.loads(Path(f"/tmp/ticks_{m}.pkl").read_bytes())
        bars = sm.build_bars(ticks, int(base.get("seconds", 120)))
        o = sm.parse_opts({**base, "lot": LOT})
        run = sm.run_scalp(bars, o, None, None, None)
        for t in run["trades"]:
            t["month"] = m
        all_tr += run["trades"]
        print(f"[{m}] {len(run['trades'])} معامله · {sm.summarize(run['trades'])['net_points']:+.2f}$", flush=True)

    legs: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for t in all_tr:
        legs[(t["month"], t["leg"])].append(t)

    stats = {"legs": len(legs), "legs_win": 0, "legs_loss": 0, "wiped": 0,
             "worst_gt_rest": 0, "wiped_net": 0.0, "wiped_gross_win": 0.0}
    wiped_rows = []
    for key, trs in legs.items():
        trs.sort(key=lambda t: t["entry_index"])
        net = sum(t["net_usd"] for t in trs)
        gw = sum(t["net_usd"] for t in trs if t["net_usd"] > 0)
        worst = min(trs, key=lambda t: t["net_usd"])
        if net > 0:
            stats["legs_win"] += 1
        else:
            stats["legs_loss"] += 1
        # الگوی کاربر: آخرین معاملهٔ روند ضرری بزرگ‌تر از مجموع سودهای همان روند
        if len(trs) >= 2 and worst is trs[-1] and gw > 0 and abs(worst["net_usd"]) > gw:
            stats["wiped"] += 1
            stats["wiped_net"] += net
            stats["wiped_gross_win"] += gw
            entry_cross = worst["bars_from_cross"]
            wiped_rows.append({
                "month": key[0], "leg": key[1], "n": len(trs), "leg_net": round(net, 2),
                "gross_win": round(gw, 2), "worst_usd": round(worst["net_usd"], 2),
                "side": worst["side"], "reason": worst["reason"], "bars": worst["bars"],
                "bars_from_cross": entry_cross, "entry": worst["entry"], "exit": worst["exit"],
                "points": round(worst["points"], 2), "spread_paid": worst["spread_paid"],
                "mfe_net": worst["mfe_net"], "mae": worst["mae"],
                "entry_ts": worst["entry_ts"], "exit_ts": worst["exit_ts"],
                "wins_before": sum(1 for t in trs[:-1] if t["net_usd"] > 0),
                "losses_before": sum(1 for t in trs[:-1] if t["net_usd"] <= 0),
                "before_sum": round(sum(t["net_usd"] for t in trs[:-1]), 2),
            })
        if len(trs) >= 2 and abs(worst["net_usd"]) > sum(t["net_usd"] for t in trs if t is not worst):
            stats["worst_gt_rest"] += 1

    wiped_rows.sort(key=lambda r: r["worst_usd"])
    by_reason = defaultdict(lambda: [0, 0.0])
    for t in all_tr:
        by_reason[t["reason"]][0] += 1
        by_reason[t["reason"]][1] += t["net_usd"]
    # چقدر از سود بالقوه برگشت خورد (MFE منهای خروج)
    giveback = sum(max(0.0, t["mfe_net"] - t["net_usd"]) for t in all_tr)
    total = sum(t["net_usd"] for t in all_tr)

    out = {"trade_count": len(all_tr), "net_usd": round(total, 2),
           "stats": stats, "by_reason": {k: {"n": v[0], "net_usd": round(v[1], 2)}
                                         for k, v in sorted(by_reason.items())},
           "giveback_usd": round(giveback, 2), "wiped_rows": wiped_rows[:25]}
    Path("/tmp/trend_loss.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))

    print(json.dumps(stats, ensure_ascii=False))
    print(f"کل: {total:+.2f}$ · معامله {len(all_tr)} · بازگشت‌از‌سود‌بالقوه {giveback:,.2f}$")
    print(f"دلایل خروج: {json.dumps(out['by_reason'], ensure_ascii=False)}")
    print(f"\nبدترین ۱۰ «پای روندی که یک ضرر کل سودش را پاک کرد» (لات {LOT}):")
    for r in wiped_rows[:10]:
        print(f"{r['month']} پای {r['leg']:>3} · {r['n']} معامله ({r['wins_before']} برد قبلی "
              f"{r['before_sum']:+.2f}$) · بدترین {r['worst_usd']:+.2f}$ ({r['reason']}, "
              f"{r['bars']} کندل, ورود در کندل {r['bars_from_cross']} پای رنگی) · "
              f"سود بالقوه {r['mfe_net']:+.2f}$ · پای: {r['leg_net']:+.2f}$")
    print("\nنوشته شد: /tmp/trend_loss.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
