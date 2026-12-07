#!/usr/bin/env python3
"""AI hour-of-day discovery for the ai_trader (simple scripts only).

Pre-registered protocol (docs/AI-HOURS-SIMPLE-SCRIPTS.md, committed 2026-12-08 BEFORE
any run):

1. Discovery data: 2025-12-04 .. 2026-11-04 (prior window only; the month being
   reported is NEVER used for discovery).
2. For each config (v1_breakout, v3c_mom_s9): replay once over the discovery data;
   bucket trades by entry UTC hour; compute n, wins, losses, gross_w, gross_l, net, PF.
3. Block rule (fixed, declared in advance): block hour h iff n(h) >= 15 AND net(h) < 0
   AND PF(h) < 1.0. If no hour qualifies, no hour is blocked.
4. Evaluation window: 2026-11-04 .. 2026-12-04. Report full stats with and without the
   discovered filter. Any result (including negative) is reported as-is.
5. No other parameters are changed; no tuning loop after the window run.
"""
import sys, json, math
from collections import defaultdict
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from trade_mcp.ai_trader import load_m1_csv, load_news_calendar, run_backtest, normalize_params

YEAR_EPOCH = ".arena-artifacts/year_epoch_m1.csv"
NEWS = "research/ai_trader/news_events.json"
PRIOR_START = datetime(2025, 12, 4, tzinfo=timezone.utc).timestamp()
PRIOR_END = datetime(2026, 11, 4, 14, 18, tzinfo=timezone.utc).timestamp()
MONTH_START = PRIOR_END
MONTH_END = datetime(2026, 12, 4, 14, 18, tzinfo=timezone.utc).timestamp()

CONFIGS = {
    "v1_breakout": "research/ai_trader/params/v1_breakout.json",
    "v3c_mom_s9": "research/ai_trader/params/v3c_mom_s9.json",
}

def load_bars():
    bars = load_m1_csv(YEAR_EPOCH)
    return bars

def slice_bars(bars, start, end):
    return [b for b in bars if start <= b.ts < end]

def hour_stats(trades):
    by = defaultdict(list)
    for t in trades:
        by[int(t["entry_hour_utc"])].append(float(t["pnl"]))
    out = {}
    for h, pnls in sorted(by.items()):
        w = [p for p in pnls if p > 0]; l = [p for p in pnls if p <= 0]
        gw = sum(w); gl = -sum(l); net = sum(pnls)
        out[h] = dict(n=len(pnls), wins=len(w), losses=len(l), gw=round(gw, 2),
                      gl=round(gl, 2), net=round(net, 2),
                      pf=round(gw / gl, 2) if gl else (99.0 if gw else None),
                      wr=round(100 * len(w) / len(pnls), 1))
    return out

def discover():
    bars = load_bars()
    prior = slice_bars(bars, PRIOR_START, PRIOR_END)
    print(f"discovery bars {len(prior)}  span {datetime.fromtimestamp(prior[0].ts, tz=timezone.utc)} .. {datetime.fromtimestamp(prior[-1].ts, tz=timezone.utc)}")
    news = load_news_calendar(NEWS)
    result = {}
    for name, params_path in CONFIGS.items():
        params = json.loads(Path(params_path).read_text())
        report = run_backtest(prior, params, news_events=news)
        hs = hour_stats(report["trades"])
        blocked = [h for h, s in hs.items() if s["n"] >= 15 and s["net"] < 0 and s["pf"] is not None and s["pf"] < 1.0]
        pf_net = report["net_pnl"]
        print(f"\n=== {name}  (discovery): n={report['n_trades']}  net={pf_net:+.2f}  PF={report['profit_factor']}  WR={report['win_rate_pct']}%")
        print("hour | n | W | L | WR% | grossW | grossL | net | PF")
        for h in sorted(hs):
            s = hs[h]
            pf = f"{s['pf']:.2f}" if s['pf'] is not None else "∞"
            mark = "  <== BLOCK" if h in blocked else ""
            print(f"{h:4d} | {s['n']:3d} | {s['wins']:2d} | {s['losses']:2d} | {s['wr']:4.1f} | {s['gw']:+8.2f} | {-s['gl']:+8.2f} | {s['net']:+8.2f} | {pf}{mark}")
        result[name] = {"net": pf_net, "n": report["n_trades"], "blocked": blocked, "per_hour": hs}
        print(f"blocked by rule (n>=15 & net<0 & PF<1.0): {blocked}")
    Path(".arena-artifacts/hour_discovery.json").write_text(json.dumps(result, indent=1))
    print("\nsaved .arena-artifacts/hour_discovery.json")

def month():
    bars = load_bars()
    mon = slice_bars(bars, MONTH_START, MONTH_END)
    print(f"month bars {len(mon)}")
    news = load_news_calendar(NEWS)
    disc = json.load(open(".arena-artifacts/hour_discovery.json"))
    for name, params_path in CONFIGS.items():
        base = json.loads(Path(params_path).read_text())
        blocked = disc[name]["blocked"]
        with_hours = dict(base, blocked_entry_hours=blocked)
        for tag, p in [("script", base), ("ai_hours", with_hours)]:
            r = run_backtest(mon, p, news_events=news)
            hs = hour_stats(r["trades"])
            print(f"\n=== {name} [{tag}] blocked={blocked if tag=='ai_hours' else '-'} ===")
            print(f"n={r['n_trades']} W={r['wins']} L={r['losses']} WR={r['win_rate_pct']}% net={r['net_pnl']:+.2f} "
                  f"PF={r['profit_factor']} grossW={r['gross_profit']:+.2f} grossL=-{r['gross_loss']:.2f} "
                  f"avgW={r['avg_win']:+.2f} avgL={r['avg_loss']:+.2f} expectancy={r['expectancy_per_trade']:+.2f} "
                  f"DD%={r['max_drawdown_pct']} trades/day={r['trades_per_day']}")
            for reason, d in sorted(r["by_exit_reason"].items()):
                print(f"   exit {reason:18s} n={d['n']:3d} pnl={d['pnl']:+.2f}")
            print("   per entry hour:")
            for h in sorted(hs):
                s = hs[h]
                pf = f"{s['pf']:.2f}" if s['pf'] is not None else "∞"
                print(f"   {h:02d}:00 n={s['n']:2d} W={s['wins']} L={s['losses']} net={s['net']:+8.2f} PF={pf}")

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "discover"
    if cmd == "discover":
        discover()
    elif cmd == "month":
        month()
