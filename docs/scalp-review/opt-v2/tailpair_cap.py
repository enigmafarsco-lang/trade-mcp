#!/usr/bin/env python3
"""روش ابداعی کمکی: «حد ضرر شناورِ زوج دم».

tail_pair فعلی هیچ حد ضرری ندارد: زوج باز می‌شود و تا وقتی مجموع دو لگ مثبت نشود
باز می‌ماند. در پایان بازه ۲۴ زوج باز با −۱۴۷٬۹۶۳$ شناور رها می‌شوند که از جمع
حذف شده‌اند (open_end).

این اسکریپت تعریف جدیدی از خروج زوج می‌آزماید: اگر زیان شناور زوج از
`cap_usd` یا از `cap_R` برابر ریسک اولیه بیشتر شد، زوج در همان کندل با ضرر
بسته می‌شود و به جمع می‌آید.
"""
from __future__ import annotations

import json
import pathlib
import sys
from typing import Any

ROOT = pathlib.Path("/tmp/optz/unz/trade-mcp")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import scalp_motor as sm  # noqa: E402
import engine_eval as E  # noqa: E402


def tail_pair_capped(bars, res, opts, lot_add: float, cap_usd: float, cap_R: float) -> dict[str, Any]:
    """مثل tail_pair ولی با حد ضرر شناور دلاری/ریالی روی زوج."""
    n = len(bars)
    trades = res["trades"]
    colour = list(res.get("colour") or [])
    ef, es = res["ema_fast"], res["ema_slow"]
    if len(colour) < n:
        colour = [(1 if ef[i] >= es[i] else -1) if (ef[i] is not None and es[i] is not None) else 0
                  for i in range(n)]
    crosses = [i for i in range(1, n) if colour[i] and colour[i - 1] and colour[i] != colour[i - 1]]
    used: set[int] = set()
    pairs: list[dict[str, Any]] = []
    open_pairs: list[dict[str, Any]] = []

    def _pnl(price: float, leg: dict[str, Any]) -> float:
        d = 1.0 if leg["side"] == "long" else -1.0
        return (price - leg["entry"]) * d * leg["lot"] * 100.0

    def _close(pair, ci, reason):
        px = bars[ci].close
        tot = 0.0
        for leg in pair["legs"]:
            leg["exit"] = round(px, 3); leg["exit_ts"] = bars[ci].ts; leg["exit_bar"] = ci
            leg["usd"] = round(_pnl(px, leg), 2); tot += leg["usd"]
        pair["exit_ts"] = bars[ci].ts; pair["exit"] = round(px, 3)
        pair["usd"] = round(tot, 2); pair["points"] = round(tot / 100.0, 3)
        pair["bars"] = ci - pair["bar"]; pair["reason"] = reason
        pairs.append(pair)

    for ci in crosses:
        px = bars[ci].close
        for pair in list(open_pairs):
            tot = sum(_pnl(px, leg) for leg in pair["legs"])
            if tot > 0:
                _close(pair, ci, "pair_profit"); open_pairs.remove(pair); continue
            # حد ضرر شناور زوج
            if cap_usd > 0 and tot <= -cap_usd:
                _close(pair, ci, "pair_float_stop"); open_pairs.remove(pair); continue
            if cap_R > 0 and tot <= -cap_R * pair["risk_usd"]:
                _close(pair, ci, "pair_float_stop"); open_pairs.remove(pair); continue
        last_k, last_t = -1, None
        for k in range(len(trades) - 1, -1, -1):
            tk = trades[k]
            if tk["entry_ts"] <= bars[ci].ts and tk.get("exit_index", 1 << 60) > ci:
                last_k, last_t = k, tk
                break
        if last_t is None or last_k in used:
            continue
        d = 1.0 if last_t["side"] == "long" else -1.0
        if (px - last_t["entry"]) * d >= 0:
            continue
        used.add(last_k)
        base_lot = float(last_t.get("lot") or opts.lot)
        hedge_side = "short" if last_t["side"] == "long" else "long"
        risk_usd = abs(float(last_t.get("sl") or 0.0) - float(last_t["entry"])) * base_lot * 100.0
        open_pairs.append({
            "bar": ci, "entry_ts": bars[ci].ts, "entry": round(px, 3), "side": hedge_side,
            "risk_usd": risk_usd or 1.0,
            "legs": [
                {"role": "اصل", "side": last_t["side"], "entry": last_t["entry"],
                 "entry_ts": last_t["entry_ts"], "lot": round(base_lot, 3), "trade_index": last_k},
                {"role": "زوج", "side": hedge_side, "entry": round(px, 3),
                 "entry_ts": bars[ci].ts, "lot": round(base_lot + lot_add, 3)},
            ],
        })
    for pair in list(open_pairs):
        _close(pair, n - 1, "open_end")
    pairs.sort(key=lambda p: p["bar"])
    closed = [p for p in pairs if p["reason"] != "open_end"]
    usd = sum(p["usd"] for p in pairs)
    usd_closed = sum(p["usd"] for p in closed)
    return {"on": True, "lot_add": lot_add,
            "summary": {"pairs": len(pairs), "closed": len(closed),
                        "wins": sum(1 for p in pairs if p["usd"] > 0),
                        "losses": sum(1 for p in pairs if p["usd"] <= 0),
                        "usd": round(usd, 2), "usd_closed": round(usd_closed, 2),
                        "usd_open": round(usd - usd_closed, 2),
                        "open_end": sum(1 for p in pairs if p["reason"] == "open_end")},
            "pairs": pairs}


def evaluate_capped(payload: dict[str, Any], months: list[str], cap_usd: float, cap_R: float):
    per: dict[str, Any] = {}
    tot = {"net_realized": 0.0, "floating": 0.0, "net_honest": 0.0, "trades": 0, "days": set()}
    for m in months:
        ticks = E.month_ticks(m)
        bars = sm.build_bars(ticks, int(payload.get("seconds", 120)))
        opts = sm.parse_opts(payload)
        cache: dict[str, Any] = {}
        base = sm.run_payload(ticks, payload, cache)
        eng = None
        for k, v in cache.items():
            if isinstance(k, tuple) and k and k[0] == "run":
                eng = v["res"]
        if eng is None:
            eng = {"trades": base["trades"], "colour": []}
        tp = tail_pair_capped(bars, eng, opts,
                              payload.get("tail_pair", {}).get("lot_add", 0.1), cap_usd, cap_R)
        # net محقق‌شده = لگ‌های بسته‌شده (موتور + زوج)؛ شناور = زوج‌های open_end
        closed_usd = tp["summary"]["usd_closed"]
        # معاملات موتور که جفت نشده‌اند
        used = {l["trade_index"] for p in tp["pairs"] for l in p["legs"] if l["role"] == "اصل"}
        unpaired = sum(t.get("points", 0.0) * 2.0 for i, t in enumerate(eng["trades"])
                       if i not in used)
        floating = sum(p["usd"] for p in tp["pairs"] if p["reason"] == "open_end")
        # لگ‌های اصل زوج‌های بسته‌شده در closed_usd آورده شده‌اند (بدل خروج موتور)
        net_real = closed_usd + unpaired
        per[m] = {"net_realized": round(net_real, 2), "floating": round(floating, 2),
                  "net_honest": round(net_real + floating, 2),
                  "pairs": tp["summary"]["pairs"], "open_end": tp["summary"]["open_end"]}
        tot["net_realized"] += net_real; tot["floating"] += floating
        tot["net_honest"] += net_real + floating
        tot["trades"] += tp["summary"]["pairs"]
        E.free_months()
    return {"per_month": per, "total": {k: (round(v, 2) if isinstance(v, float) else v)
                                         for k, v in tot.items()}}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--payload", required=True)
    ap.add_argument("--months", nargs="*", default=E.MONTH_NAMES)
    ap.add_argument("--cap-usd", type=float, default=0.0)
    ap.add_argument("--cap-r", type=float, default=0.0)
    a = ap.parse_args()
    d = json.loads(pathlib.Path(a.payload).read_text(encoding="utf-8"))
    p = d.get("payload") or d
    r = evaluate_capped(p, a.months, a.cap_usd, a.cap_r)
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
