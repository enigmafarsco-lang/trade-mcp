#!/usr/bin/env python3
"""بازرسی باگ «زوج دم روی معاملهٔ بسته‌شده» روی دیتای واقعی (CSV تیک الپاری/MT5).

اجرا:
    python3 tools/verify-tailpair.py --ticks XAUUSD_ticks.csv \
        --settings candle-settings-2026-12-31-194145.json --days 30

چه چیزی را می‌شمارد:
  • معامله‌های موتور و خروج/برد آن‌ها
  • زوج‌های دم: چندتا، چندتا «روحی» (لگ اصلش در لحظهٔ تقاطع قبلاً بسته شده بود)
  • سهم زوج‌های روحیِ بسته در عددی که اپ نشان می‌دهد
  • عدد «بعد از فیکس» (اگر زوج روحی اصلاً باز نشود) — محاسبهٔ دقیق، بدون تغییر کد
  • زیان شناور زوج‌های باز (که در جمع ثبت نمی‌شود)

این اسکریپت هیچ فایلی را تغییر نمی‌دهد.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_motor as sm  # noqa: E402
from trade_mcp.candle_replay import parse_ticks  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks", required=True, help="فایل CSV/JSONL تیک (bid/ask)")
    ap.add_argument("--settings", required=True, help="فایل JSON ستینگ اپ")
    ap.add_argument("--days", type=float, default=0, help="فقط N روز اول (۰ = همه)")
    ap.add_argument("--offset", type=float, default=2.0, help="UTC offset زمان‌های بدون تزون (الپاری = +2)")
    ap.add_argument("--max-ticks", type=int, default=2_000_000)
    args = ap.parse_args()

    text = Path(args.ticks).read_text(encoding="utf-8", errors="replace")
    ticks = parse_ticks(text, Path(args.ticks).name, max_ticks=args.max_ticks,
                        naive_utc_offset_hours=args.offset)
    if args.days > 0:
        t0, t1 = ticks[0].ts, ticks[0].ts + args.days * 86400
        ticks = [t for t in ticks if t.ts < t1]
        print(f"بازه: {args.days:g} روز ({len(ticks):,} تیک)")

    cfg = json.loads(Path(args.settings).read_text(encoding="utf-8"))
    payload = dict(cfg.get("scalp") or {})
    payload["basket"] = {"on": False}
    payload.setdefault("tail_pair", {"on": True, "lot_add": 0.015})

    ppu = float(payload.get("usd_per_price_unit") or 0) or float(payload.get("lot", 0.01)) * 100.0

    # --- اجرای بدون زوج دم: عدد خالص «موتور تنها» + فهرست خام معامله‌ها
    p_eng = dict(payload)
    p_eng["tail_pair"] = {"on": False, "lot_add": payload["tail_pair"].get("lot_add", 0.015)}
    r_eng = sm.run_payload(ticks, p_eng, {})
    e = r_eng["engine_summary"]
    print("\n=== موتور تنها (زوج دم خاموش) ===")
    print(f"معامله: {e['trades']}  ·  برد {e['win_rate']}%  ·  PF {e['profit_factor']}"
          f"  ·  خالص {e['net_points'] * ppu:,.2f}$  ·  میانگین عمر {e['avg_bars']} کندل")

    # --- اجرای با زوج دم: همان چیزی که اپ نشان می‌دهد
    r_all = sm.run_payload(ticks, payload, {})
    s = r_all["summary"]
    tp = r_all["tail_pair"]
    print("\n=== موتور + زوج دم (عدد اپ) ===")
    print(f"معامله: {s['trades']}  ·  برد {s['win_rate']}%  ·  PF {s['profit_factor']}"
          f"  ·  خالص {s.get('net_usd', s['net_points'] * ppu):,.2f}$")
    print(f"زوج: {tp['summary']['pairs']}  (بسته {tp['summary']['closed']} · باز {tp['summary']['open_end']})"
          f"  ·  سود محقق زوج‌ها {tp['summary']['usd_closed']:,.2f}$"
          f"  ·  شناور زوج‌های باز {tp['summary']['usd_open']:,.2f}$")

    # --- بازرسی روح‌ها با اجرای مستقیم run_scalp/tail_pair (همان کد اپ)
    opts = sm.parse_opts(payload)
    bars = sm.build_bars(ticks, opts.seconds)
    ma1 = (sm.tick_ma_direction(ticks, bars, opts.seconds, opts.ma1_n, opts.ma1_slope_bars)
           if opts.ma1_filter else None)
    res = sm.run_scalp(bars, opts, None, ma1, None, None)
    raw = sm.tail_pair(bars, res, opts, lot_add=float(payload["tail_pair"].get("lot_add", 0.015)))
    idx = {b.ts: i for i, b in enumerate(bars)}

    ghosts = []
    legit = 0
    ghost_closed_delta = 0.0
    for p in raw["pairs"]:
        ti = p["legs"][0]["trade_index"]
        t = res["trades"][ti]
        ci = idx[p["entry_ts"]]
        if ci > t["exit_index"]:
            ghosts.append((p, t, ci - t["exit_index"]))
            if p["reason"] != "open_end":
                orig_usd = t["points"] * ppu            # چیزی که موتور خودش می‌داد
                ghost_closed_delta += p["usd"] - orig_usd  # چیزی که جای آن اضافه شد
        else:
            legit += 1

    n_pairs = raw["summary"]["pairs"]
    print("\n=== بازرسی «زوج روحی» ===")
    print(f"زوج‌ها: {n_pairs}  ·  روحی: {len(ghosts)}  ({len(ghosts) / max(1, n_pairs) * 100:.1f}%)"
          f"  ·  مشروع: {legit}")
    if ghosts:
        gaps = sorted(g[2] for g in ghosts)
        print(f"فاصلهٔ «خروج معاملهٔ اصل → تقاطع» (کندل): میانه {gaps[len(gaps) // 2]}"
              f"  ·  بیشینه {gaps[-1]}")
        import collections
        why = collections.Counter(g[1]["reason"] for g in ghosts)
        print("دلیل خروج آن معامله‌های اصل:", dict(why))
        print(f"اثر خالص زوج‌های روحیِ بسته بر عدد اپ: {ghost_closed_delta:+,.2f}$")

    reported = s.get("net_usd", s["net_points"] * ppu)
    print("\n=== نتیجه ===")
    print(f"عدد فعلی اپ        : {reported:,.2f}$")
    print(f"عدد سالم (بعد فیکس): {reported - ghost_closed_delta:,.2f}$"
          f"   (تفاوت {ghost_closed_delta:+,.2f}$)")
    print(f"زوج‌ها بعد از فیکس  : {n_pairs - len(ghosts)}")
    print(f"موتور تنها          : {e['net_points'] * ppu:,.2f}$")
    print("\n(عدد سالم = عدد فعلی منهای سهم زوج‌های روحیِ بسته.اگر فیکس "
          "`exit_index > ci` اعمال شود، این همان عددی است که اپ نشان می‌دهد.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
