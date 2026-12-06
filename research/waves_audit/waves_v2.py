#!/usr/bin/env python3
"""waves_v2 — موتور موج «انفجاری» با ورود در نقطه‌ی شروع و خروج در نقطه‌ی پایان.

تفاوت بنیادی با موتور فعلی (`trades_on_bars`):

| | موتور فعلی | این موتور |
|---|---|---|
| تشخیص | کندل شلیک با دامنه‌ی ≥ mult×میانه | همان، ولی پنجره‌ی کوتاه ۵–۳۰ ثانیه هم سنجیده می‌شود |
| استاپ | ۱.۲ × دامنه‌ی کندل شلیک (دلبخواه) | **نقطه‌ی شروع موج** — اگر قیمت به آنجا برگردد، فرضیه مرده است |
| خروج | تریل ۵۰٪ اوج از close | **پایان موج**: برگشت ۳۸.۲٪ از موج + سقف زمانی |
| هدف | ندارد | گرفتن موج کامل از شروع تا پایان (R بزرگ، WR کم) |
| زمان | نادیده | آمار ساعت/روز/سشن × جهت روی همان موج‌ها |

«موج» اینجا یعنی: یک حرکت انفجاری که در ≤ چند دقیقه به اندازه‌ی چند برابر
میانه‌ی حرکت روزانه جابه‌جا می‌شود، و **پایانش** وقتی است که برگشت از قله از
۳۸.۲٪ موج بیشتر شود (یا سقف زمانی). این همان تعریف «شروع و پایان» است که
مالک می‌خواهد، و بسته‌شدنش هم علّی است (بدون نگاه به آینده).

اجرا:
    python3 research/waves_audit/waves_v2.py waves --csv 2025.csv
    python3 research/waves_audit/waves_v2.py times --csv 2023.csv --csv-b 2024.csv --csv-c 2025.csv
    python3 research/waves_audit/waves_v2.py test  --is-a 2023.csv --is-b 2024.csv --oos 2025.csv
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wave_audit as A  # noqa: E402

# ── پارامترهای پیش‌فرض موتور موج ──
DEF = {
    "mult": 5.0,        # آستانه‌ی انفجار: دامنه‌ی دقیقه ≥ mult × میانه‌ی ۶۰ دقیقه
    "look": 60,         # پنجره‌ی میانه‌ی علّی (دقیقه)
    "sub_window": 15,   # پنجره‌ی کوتاه برای سنجش سرعت (ثانیه) — با M1 تقریب زده می‌شود
    "giveback": 0.382,  # پایان موج: برگشت این نسبت از موج
    "max_dur": 7200.0,  # سقف موج (ثانیه)
    "stop_buf": 0.25,   # بافر استاپ فراتر از نقطه‌ی شروع (نسبت به اندازه‌ی موج)
    "min_size_floor_k": 0.10,  # کف اندازه‌ی موج = k × ATR روزانه
    "max_hold": 7200.0,  # سقف نگهداری معامله
    "cooldown": 300.0,   # بعد از خروج، این مدت معامله‌ی جدید نه
}


# ═══════════════════════════ ۱) تشخیص موج ═══════════════════════════

def detect_bursts(bars: list[dict], mult: float = DEF["mult"], look: int = DEF["look"],
                  giveback: float = DEF["giveback"], max_dur: float = DEF["max_dur"],
                  min_size: float = 0.0, min_move_ratio: float = 1.0) -> list[dict]:
    """موج‌های انفجاری با شروع و پایان مشخص — کاملاً علّی.

    مرحله ۱ (شروع): دقیقه‌ای که دامنه‌اش از `mult × میانه‌ی ۶۰ دقیقه‌ی قبل` رد شود.
        جهت از بدنه‌ی همان کندل. شروع = open آن دقیقه (قیمتی که قبل از انفجار بود).

    مرحله ۲ (پایان): از لحظه‌ی شروع، قله/کف دنبال می‌شود. موج وقتی تمام است که
        برگشت از قله ≥ `giveback × اندازه‌ی موج` باشد، یا `max_dur` بگذرد، یا
        قیمت به نقطه‌ی شروع برگردد (موج باطل).

    اندازه‌ی موج = فاصله‌ی نقطه‌ی شروع تا قله — نه دامنه‌ی کندل. این تفاوت مهم است:
    دامنه‌ی کندل شلیک بخشی از موج است که *قبلاً* گذشته.
    """
    n = len(bars)
    if n < look + 20:
        return []
    rng = [b["h"] - b["l"] for b in bars]
    med = A.rolling_median_series(rng, look)
    half_spread = 0.15

    waves: list[dict] = []
    i = look
    while i < n:
        if med[i] <= 0 or rng[i] < mult * med[i]:
            i += 1
            continue
        b = bars[i]
        body = b["c"] - b["o"]
        # جهت: بدنه؛ اگر بدنه کوچک بود، سایه‌ی بلندتر جهت را می‌دهد
        if abs(body) >= 0.3 * rng[i]:
            side = 1 if body > 0 else -1
        else:
            up_wick = b["h"] - max(b["o"], b["c"])
            dn_wick = min(b["o"], b["c"]) - b["l"]
            side = -1 if up_wick > dn_wick else 1

        origin = b["o"]                      # نقطه‌ی شروع موج
        t0 = b["ts"]
        # قله/کف تا الان: از open تا extreme همان کندل
        peak = b["h"] if side > 0 else b["l"]
        j = i
        end_px = None
        reason = "timeout"
        while j < n:
            bb = bars[j]
            if j > i and bb["ts"] - bars[j - 1]["ts"] > 600:
                end_px, reason = bars[j - 1]["c"], "gap"
                break
            if side > 0:
                peak = max(peak, bb["h"])
            else:
                peak = min(peak, bb["l"])
            size_now = abs(peak - origin)
            if size_now > 0:
                # برگشت از قله
                retrace = (peak - bb["c"]) if side > 0 else (bb["c"] - peak)
                if retrace >= giveback * size_now:
                    end_px, reason = bb["c"], "giveback"
                    break
                # بازگشت به نقطه‌ی شروع = موج باطل
                if (side > 0 and bb["c"] <= origin) or (side < 0 and bb["c"] >= origin):
                    end_px, reason = bb["c"], "invalidate"
                    break
            if bb["ts"] - t0 >= max_dur:
                end_px, reason = bb["c"], "timeout"
                break
            j += 1
        if end_px is None:
            end_px, reason = bars[-1]["c"], "eof"

        size = abs(peak - origin)
        dur = bars[min(j, n - 1)]["ts"] - t0
        if size >= max(min_size, 2 * half_spread) and size >= min_move_ratio * size:
            waves.append({
                "start_i": i, "start_ts": t0, "origin": origin, "side": side,
                "peak": peak, "size": size, "end_ts": bars[min(j, n - 1)]["ts"],
                "end_px": end_px, "dur": dur, "reason": reason,
                "size_x": size / med[i] if med[i] else 0.0,
                "rng_x": rng[i] / med[i] if med[i] else 0.0,
                "hour": datetime.fromtimestamp(t0, tz=timezone.utc).hour,
                "weekday": datetime.fromtimestamp(t0, tz=timezone.utc).weekday(),
                "month": datetime.fromtimestamp(t0, tz=timezone.utc).month,
            })
        # از پایان موج به بعد دنبال موج بعدی (بدون همپوشانی)
        i = max(i + 1, min(j, n - 1))
    return waves


# ═══════════════════════════ ۲) آمار زمان ═══════════════════════════

SESSION_OF = {**{h: "asia" for h in range(0, 7)},
              **{h: "london" for h in range(7, 12)},
              **{h: "overlap" for h in range(12, 17)},
              **{h: "ny" for h in range(17, 21)},
              **{h: "rollover" for h in range(21, 24)}}
WD = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def time_stats(waves: list[dict]) -> dict:
    """آمار موج‌ها به تفکیک ساعت، سشن، روز هفته و جهت.

    سه عدد مهم برای هر گروه:
      * n        — چند موج
      * mean_pct — میانگین اندازه‌ی موج بر حسب درصد ATR روزانه-معیار
      * up_share — سهم موج‌های صعودی (عدم تعادل جهت = لبه‌ی آماری)
    """
    def bucket(keyfn):
        g: dict[str, list[dict]] = {}
        for w in waves:
            g.setdefault(keyfn(w), []).append(w)
        out = {}
        for k, ws in g.items():
            sizes = [w["size"] for w in ws]
            durs = [w["dur"] for w in ws]
            out[k] = {
                "n": len(ws),
                "mean_size": round(statistics.mean(sizes), 3),
                "med_size": round(statistics.median(sizes), 3),
                "med_dur_min": round(statistics.median(durs) / 60.0, 1),
                "up_share": round(100.0 * sum(1 for w in ws if w["side"] > 0) / len(ws), 1),
                "mean_net": round(statistics.mean(
                    [w["size"] * w["side"] for w in ws]), 3),
            }
        return dict(sorted(out.items()))

    return {
        "total": len(waves),
        "by_hour": bucket(lambda w: f"{w['hour']:02d}"),
        "by_session": bucket(lambda w: SESSION_OF[w["hour"]]),
        "by_weekday": bucket(lambda w: WD[w["weekday"]]),
        "by_session_side": bucket(lambda w: f"{SESSION_OF[w['hour']]}/{'buy' if w['side'] > 0 else 'sell'}"),
    }


# ═══════════════════════════ ۳) شبیه‌سازی معامله روی موج ═══════════════════════════

def simulate_waves(bars: list[dict], waves: list[dict], *, costs: A.Costs | None = None,
                   stop_buf: float = DEF["stop_buf"], max_hold: float = DEF["max_hold"],
                   giveback: float = DEF["giveback"], entry_delay: int = 1,
                   allow_sides=(1, -1), sessions: tuple[str, ...] | None = None,
                   hours: tuple[int, ...] | None = None, risk_usd: float = 50.0) -> dict:
    """ورود در open کندل بعد از شروع موج (بدون نگاه به آینده)، استاپ روی نقطه‌ی شروع.

    استاپ منطقی است، نه دلبخواه: اگر قیمت به جایی برگردد که موج از آنجا شروع شده،
    فرضیه‌ی «این موج بزرگ است» باطل شده. فاصله‌ی استاپ = اندازه‌ی موج + بافر.
    خروج = همان قاعده‌ی پایان موج (برگشت ۳۸.۲٪) یا سقف زمانی.
    """
    costs = costs or A.Costs()
    n = len(bars)
    half = costs.half_spread
    comm_px = costs.commission_price
    trades = []
    for w in waves:
        side = w["side"]
        if side not in allow_sides:
            continue
        if sessions is not None and SESSION_OF[w["hour"]] not in sessions:
            continue
        if hours is not None and w["hour"] not in hours:
            continue
        i = w["start_i"] + entry_delay
        if i >= n:
            continue
        entry = bars[i]["o"] + side * half
        origin = w["origin"]
        # استاپ: نقطه‌ی شروع موج، منهای بافر
        stop = origin - side * stop_buf * w["size"]
        stop_d = abs(entry - stop)
        if stop_d <= 0:
            continue
        peak = entry
        exit_px = None
        reason = "eof"
        j = i
        while j < n:
            bb = bars[j]
            if j > i and bb["ts"] - bars[j - 1]["ts"] > 600:
                exit_px, reason = bb["o"], "gap"
                break
            if side > 0:
                if bb["l"] <= stop:
                    exit_px = min(stop, bb["o"])
                    reason = "stop"
                    break
                peak = max(peak, bb["h"])
            else:
                if bb["h"] >= stop:
                    exit_px = max(stop, bb["o"])
                    reason = "stop"
                    break
                peak = min(peak, bb["l"])
            gain = side * (peak - entry)
            if gain > 0 and side * (peak - bb["c"]) >= giveback * gain:
                exit_px, reason = bb["c"], "giveback"
                break
            if bb["ts"] - bars[i]["ts"] >= max_hold:
                exit_px, reason = bb["c"], "timeout"
                break
            j += 1
        if exit_px is None:
            j = min(j, n - 1)
            exit_px, reason = bars[j]["c"], "eof"
        exit_px -= side * half
        R = side * (exit_px - entry) / stop_d - comm_px / stop_d
        trades.append({
            "start_ts": w["start_ts"], "entry_ts": bars[i]["ts"], "exit_ts": bars[j]["ts"],
            "side": side, "entry": entry, "exit": exit_px, "stop": stop,
            "stop_d": stop_d, "R": R, "pnl": R * risk_usd, "reason": reason,
            "wave_size": w["size"], "hour": w["hour"],
            "mfe_R": side * (peak - entry) / stop_d,
            "session": SESSION_OF[w["hour"]],
            "hold_s": bars[j]["ts"] - bars[i]["ts"],
        })
    return {"trades": trades, "stats": A.trade_stats(trades, risk_usd)}


# ═══════════════════════════ ۴) CLI ═══════════════════════════

def _load_many(paths) -> list[tuple[str, list[dict]]]:
    out = []
    for p in paths:
        if p:
            out.append((Path(p).stem, A.load_mt5_csv(p)))
    return out


def cmd_waves(args) -> None:
    bars = A.load_mt5_csv(args.csv)
    floor = A.vol_floor(bars, DEF["min_size_floor_k"])
    waves = detect_bursts(bars, args.mult, DEF["look"], args.giveback, DEF["max_dur"],
                          min_size=floor)
    days = (bars[-1]["ts"] - bars[0]["ts"]) / 86400.0
    print(f"{args.csv}: {len(bars):,} bars · {days:.0f} days · floor ${floor:.2f}")
    print(f"waves={len(waves)} ({len(waves)/max(days,1):.2f}/day) · "
          f"median size ${statistics.median(w['size'] for w in waves):.2f} · "
          f"median dur {statistics.median(w['dur'] for w in waves)/60:.1f}min · "
          f"up_share {100*sum(1 for w in waves if w['side']>0)/len(waves):.0f}%" if waves else "no waves")
    st = time_stats(waves)
    for key in ("by_session", "by_hour", "by_weekday"):
        print(f"\n{key}:")
        print(f"  {'group':12s} {'n':>5s} {'med_size':>9s} {'med_dur':>8s} {'up%':>6s} {'mean_net':>9s}")
        for k, v in st[key].items():
            print(f"  {str(k):12s} {v['n']:5d} {v['med_size']:9.2f} {v['med_dur_min']:8.1f} "
                  f"{v['up_share']:6.1f} {v['mean_net']:9.2f}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps({"stats": st}, indent=1), encoding="utf-8")
        print(f"\nwritten {args.json}")


def cmd_test(args) -> None:
    """آزمون صادقانه: پارامترها و فیلترها روی IS انتخاب، یک بار روی OOS سنجیده."""
    is_sets = _load_many([args.is_a, args.is_b])
    oos = _load_many([args.oos])[0]
    costs = A.Costs(spread=args.cost_spread, commission_per_lot=args.cost_comm)

    def prep(bars):
        floor = A.vol_floor(bars, DEF["min_size_floor_k"])
        return bars, detect_bursts(bars, args.mult, DEF["look"], args.giveback,
                                   DEF["max_dur"], min_size=floor)

    is_ready = [prep(b) for _, b in is_sets]
    oos_bars, oos_waves = prep(oos[1])

    print(f"IS : {[n for n, _ in is_sets]}  waves={[len(w) for _, w in zip(is_sets, [r[1] for r in is_ready])]}")
    print(f"OOS: {oos[0]}  waves={len(oos_waves)}")

    # ── فیلترهای نامزد (روی IS ساخته می‌شوند) ──
    candidates = {
        "all": {},
        "sell_only": {"allow_sides": (-1,)},
        "buy_only": {"allow_sides": (1,)},
        "asia": {"sessions": ("asia",)},
        "london": {"sessions": ("london",)},
        "asia+london": {"sessions": ("asia", "london")},
        "ny+overlap": {"sessions": ("ny", "overlap")},
        "sell+asia": {"allow_sides": (-1,), "sessions": ("asia",)},
        "sell+london": {"allow_sides": (-1,), "sessions": ("london",)},
        "buy+ny": {"allow_sides": (1,), "sessions": ("ny",)},
        "no_rollover": {"sessions": ("asia", "london", "overlap", "ny")},
        "london+overlap": {"sessions": ("london", "overlap")},
    }

    rows = []
    for name, kw in candidates.items():
        is_R, is_tr = 0.0, 0
        for bars, waves in is_ready:
            r = simulate_waves(bars, waves, costs=costs, risk_usd=args.risk, **kw)
            is_R += r["stats"].get("net_R", 0.0)
            is_tr += r["stats"].get("n", 0)
        o = simulate_waves(oos_bars, oos_waves, costs=costs, risk_usd=args.risk, **kw)
        s = o["stats"]
        rows.append({"filter": name, "is_n": is_tr, "is_netR": round(is_R, 2),
                     "oos_n": s.get("n", 0), "oos_netR": round(s.get("net_R", 0.0), 2),
                     "oos_pf": s.get("pf", 0), "oos_wr": s.get("win_pct", 0),
                     "oos_R_per_trade": s.get("expectancy_R", 0),
                     "oos_net$": s.get("net_usd", 0)})

    # طبیعی‌ترین انتخاب: بهترین روی IS
    best = max(rows, key=lambda r: r["is_netR"])
    print(f"\n{'filter':16s} {'IS n':>5s} {'IS netR':>8s} | {'OOS n':>5s} {'OOS netR':>9s} "
          f"{'PF':>5s} {'WR%':>5s} {'R/trade':>8s} {'net$':>7s}")
    for r in rows:
        mark = "  ← selected on IS" if r is best else ""
        print(f"{r['filter']:16s} {r['is_n']:5d} {r['is_netR']:8.2f} | {r['oos_n']:5d} "
              f"{r['oos_netR']:9.2f} {r['oos_pf']:5.2f} {r['oos_wr']:5.1f} "
              f"{r['oos_R_per_trade']:8.3f} {r['oos_net$']:7.0f}{mark}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")
        print(f"\nwritten {args.json}")


# ═══════════════════════════ ۵) آزمون ۲۰۲۶ (خارج‌نمونه‌ی واقعی) ═══════════════════════════

def cmd_oos2026(args) -> None:
    """۲۰۲۶ هیچ‌وقت در انتخاب پارامتر استفاده نشد. یک بار، همین حالا، به‌عنوان حکم."""
    years = [(y, A.load_exness_csv(p)) for y, p in
             (("2023", args.csv2023), ("2024", args.csv2024),
              ("2025", args.csv2025), ("2026", args.csv2026)) if p]
    print(f"{'year':6s} {'bars':>8s} {'med spread':>10s} {'waves':>6s} {'trades':>6s} "
          f"{'net$':>8s} {'PF':>5s} {'WR%':>5s} {'R/trade':>8s}")
    for label, bars in years:
        sp = A.spread_series(bars)
        mm = A.vol_floor(bars, DEF["min_size_floor_k"])
        waves = detect_bursts(bars, args.mult, DEF["look"], args.giveback,
                              DEF["max_dur"], min_size=mm)
        costs = A.Costs(spread=sorted(sp)[len(sp) // 2], commission_per_lot=args.cost_comm)
        r = simulate_waves(bars, waves, costs=costs, risk_usd=args.risk)
        s = r["stats"]
        print(f"{label:6s} {len(bars):8,d} {sorted(sp)[len(sp)//2]:10.2f} {len(waves):6d} "
              f"{s.get('n',0):6d} {s.get('net_usd',0):8.0f} {s.get('pf',0):5.2f} "
              f"{s.get('win_pct',0):5.1f} {s.get('expectancy_R',0):8.3f}", flush=True)
        if label == "2026" and args.detail:
            print("  reasons:", s.get("reasons"))
            print("  monthly:", [(m["month"], m["n"], m["R"]) for m in A.monthly if False] or "")


def main() -> int:
    ap = argparse.ArgumentParser(description="burst-wave engine: start/end of big waves + time stats")
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("waves", help="detect waves and print time-of-day statistics")
    w.add_argument("--csv", required=True)
    w.add_argument("--mult", type=float, default=DEF["mult"])
    w.add_argument("--giveback", type=float, default=DEF["giveback"])
    w.add_argument("--json", default="")
    w.set_defaults(func=cmd_waves)

    t = sub.add_parser("test", help="select filters in-sample, test on untouched out-of-sample year")
    t.add_argument("--is-a", required=True)
    t.add_argument("--is-b")
    t.add_argument("--oos", required=True)
    t.add_argument("--mult", type=float, default=DEF["mult"])
    t.add_argument("--giveback", type=float, default=DEF["giveback"])
    t.add_argument("--risk", type=float, default=50.0)
    t.add_argument("--cost-spread", type=float, default=0.30)
    t.add_argument("--cost-comm", type=float, default=7.0)
    t.add_argument("--json", default="")
    t.set_defaults(func=cmd_test)

    o = sub.add_parser("oos2026", help="final verdict: the burst engine on untouched 2026 data")
    o.add_argument("--csv2023", default="")
    o.add_argument("--csv2024", default="")
    o.add_argument("--csv2025", default="")
    o.add_argument("--csv2026", required=True)
    o.add_argument("--mult", type=float, default=DEF["mult"])
    o.add_argument("--giveback", type=float, default=DEF["giveback"])
    o.add_argument("--risk", type=float, default=50.0)
    o.add_argument("--cost-comm", type=float, default=7.0)
    o.add_argument("--detail", action="store_true")
    o.set_defaults(func=cmd_oos2026)

    a = ap.parse_args()
    a.func(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
