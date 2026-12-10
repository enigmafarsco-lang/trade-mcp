#!/usr/bin/env python3
"""نقطه‌ی بی‌بازگشت + تست فرزند هم‌جهت (نسخه‌ی سخت‌گیر) — read-only, ORDERS=0.

برای هر معامله‌ی بسته‌ی قهرمان، مسیر سود شناور را کندل‌به‌کندل (M1، روی close)
در واحد R حساب می‌کند:

  1) سودده‌ها: از کندل چندم دیگر هرگز به ضرر برنگشته‌اند؟ (کندل قفل سود)
     ضررده‌ها: از کندل چندم دیگر هرگز به سود برنگشته‌اند؟ (کندل سقوط)

  2) قانون فرزند علّی: «X کندل بعد از ورود، اگر مادر باز بود و سودش >= min_r
     بود، فرزند هم‌جهت با همان لات باز کن؛ خروج = خروج مادر (یا استاپ خود
     فرزند اگر داده شده).» روی شبکه‌ی X × min_r حساب می‌شود و بعد سخت‌گیری:
       - نیمه‌بندی زمانی: بهترین (X, min_r) روی نیمه‌ی اول انتخاب و روی
         نیمه‌ی دوم قضاوت می‌شود (و برعکس) → in-sample بودن لو می‌رود.
       - تمرکز: چند درصد سود از ۳ فرزند اول می‌آید؟ سود بدون آن‌ها چقدر است؟
       - تفکیک انجین (M5/H1) و استاپ مستقل فرزند برای کانفیگ برنده.

اجرا (داخل پوشه‌ی champions-offline):
    python3 scripts/child_no_return_analysis.py --mt5-csv "$CSV" \
        --variants baseline pyramid_1r_true --out child_analysis.json

اگر استودیو قبلاً روی همین فایل اجرا شده باشد، معاملات از
champions_studio_cache.json خوانده می‌شوند؛ وگرنه بازپخش انجام می‌شود.

منبع داده می‌تواند لاگ تیک‌ثانیه‌ای ضبط‌شده هم باشد (همان s1_ticks های
کامیت‌های دیگر؛ تیک‌ها به M1 تبدیل می‌شوند، اسپرد واقعی هر دقیقه از bid/ask):
    python3 scripts/child_no_return_analysis.py --logs-dir ~/trade-mcp-live/logs \
        --symbol XAUUSD_i --variants baseline pyramid_1r_true --out child_ticks.json

یا یک فایل تیکِ واحد با هر اسمی (مثلاً خروجی اکسپورتر gold-second-ticks):
    python3 scripts/child_no_return_analysis.py \
        --tick-file ~/gold-second-ticks-XAUUSD/gold-second-ticks-2026-11-25_to_2026-12-04_9days.jsonl \
        --variants baseline pyramid_1r_true --out child_gold_ticks.json
"""
from __future__ import annotations

import argparse
import bisect
import json
import statistics as st
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402


# ---------------------------------------------------------------- data ----
def load_bars(csv_path: Path):
    bars, spreads, _meta = cor.load_m1_any(csv_path, 0.30)
    if not bars:
        raise SystemExit("no bars parsed from CSV")
    idx = [int(b[0]) for b in bars]  # sorted bar timestamps, for bisect
    return bars, spreads, idx


def trades_from_cache(sig: str, variants: list[str], cache_file: Path):
    if not cache_file.exists():
        return {}
    try:
        d = json.loads(cache_file.read_text())
    except Exception:
        return {}
    out = {}
    for k, v in d.items():
        try:
            key = json.loads(k)
        except Exception:
            continue
        if key.get("sig") == sig and key.get("variant") in variants:
            out[key["variant"]] = v["trades"]
    return out


def trades_by_replay(bars, spreads, spec, variants: list[str], a):
    closes = [b[4] for b in bars]
    # full-CSV median (set by the caller before any warm-up slicing) so the H1 gate
    # is the same as with the whole file; falls back to this slice's median.
    median_close = getattr(a, "full_median_close", None) or sorted(closes)[len(closes) // 2]
    min_h1_atr = 5.0 if "XAU" in a.symbol.upper() else median_close * 0.0015
    out = {}
    for name in variants:
        kw = dict(spec=spec, enable_accel_engines=False, risk_pct=a.risk_pct,
                  min_h1_atr=min_h1_atr, initial_capital_usd=a.capital)
        knobs = cor.VARIANTS[name]
        factory = (lambda: cor.LabChampions(**kw, **knobs)) if knobs else \
                  (lambda: cor.ChampionsPaperEngine(**kw))
        t0 = time.time()
        res = cor.replay(bars, spreads, engine_factory=factory,
                         commission_per_lot=a.commission)
        print(f"  replay {name}: {len(res.trades)} trades in {time.time()-t0:.0f}s",
              file=sys.stderr)
        out[name] = res.trades
    return out


# ------------------------------------------------------------- analysis ----
def r_path(bars, idx, tr):
    """Floating R at each M1 close from entry bar to exit bar (final point =
    the trade's real exit R). Returns (entry_bar_index, [R...]) or None."""
    oi = bisect.bisect_left(idx, int(tr["opened_at"]))
    ci = bisect.bisect_right(idx, int(tr["closed_at"])) - 1
    if oi >= len(bars) or ci <= oi:
        return None
    stop = tr.get("initial_stop_dist_price") or 0
    if not stop:
        return None
    sgn = 1.0 if tr["side"] == "buy" else -1.0
    entry = tr["entry"]
    path = [sgn * (bars[j][4] - entry) / stop for j in range(oi, ci)]
    path.append(tr.get("r_multiple") or 0.0)
    return oi, path


def lock_in_candle(path, winner: bool):
    n = len(path)
    if winner:
        suf = float("inf")
        best = n - 1
        for i in range(n - 1, -1, -1):
            suf = min(path[i], suf)
            if suf >= 0:
                best = i
        return best
    suf = float("-inf")
    best = n - 1
    for i in range(n - 1, -1, -1):
        suf = max(path[i], suf)
        if suf <= 0:
            best = i
    return best


def pct(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    return s[min(len(s) - 1, max(0, int(q * len(s))))]


def summarize(vals):
    if not vals:
        return {"n": 0}
    return {"n": len(vals), "mean": round(st.mean(vals), 1),
            "median": round(st.median(vals), 1),
            "p25": pct(vals, 0.25), "p75": pct(vals, 0.75)}


def child_sim(bars, spreads, idx, trades, x: int, min_r: float = 0.0,
              child_stop_r: float | None = None):
    """Causal child rule. At candle X after entry: mother still open and
    floating R >= min_r -> child, same direction and lot, entry at that
    candle's close. Exit at the mother's exit, unless child_stop_r is set:
    then the child also dies at child_entry -/+ child_stop_r * mother_stop."""
    kids = []
    for tr in trades:
        got = r_path(bars, idx, tr)
        if not got:
            continue
        oi, path = got
        if len(path) - 1 <= x:
            continue
        if path[x] < min_r:
            continue
        stop = tr["initial_stop_dist_price"]
        sgn = 1.0 if tr["side"] == "buy" else -1.0
        child_entry = bars[oi + x][4]
        exit_price = tr["exit"]
        if child_stop_r is not None:
            stop_price = child_entry - sgn * child_stop_r * stop
            ci = oi + len(path) - 1
            for j in range(oi + x, ci):
                b = bars[j]
                if (sgn > 0 and b[3] <= stop_price) or (sgn < 0 and b[2] >= stop_price):
                    exit_price = stop_price
                    break
        child_r = sgn * (exit_price - child_entry) / stop
        vol = tr.get("volume") or 0.0
        mult = (tr["initial_risk_usd"] / (stop * vol)) if vol else 100.0
        spread_cost = (spreads[oi + x] if oi + x < len(spreads) else 0.30) * vol * mult
        net = child_r * tr["initial_risk_usd"] - (tr.get("commission_usd") or 0.0) - spread_cost
        kids.append({"mother_id": tr.get("trade_id"), "opened_at": tr["opened_at"],
                     "engine": tr.get("engine"), "side": tr["side"],
                     "child_r": round(child_r, 3), "net": round(net, 2),
                     "mother_net": tr["net_after_cost_usd"],
                     "mother_won": tr["net_after_cost_usd"] > 0})
    return kids


def kid_stats(kids, mothers_net: float):
    tot = round(sum(k["net"] for k in kids), 2)
    nets_desc = sorted((k["net"] for k in kids), reverse=True)
    pos_sum = sum(n for n in nets_desc if n > 0)
    top3 = sum(nets_desc[:3])
    return {"children": len(kids), "child_net": tot,
            "per_child": round(tot / len(kids), 2) if kids else 0.0,
            "child_win_pct": round(100.0 * sum(1 for k in kids if k["net"] > 0) / len(kids), 1) if kids else 0,
            "from_eventual_losers": sum(1 for k in kids if not k["mother_won"]),
            "worst_child": min((k["net"] for k in kids), default=0.0),
            "best_child": max((k["net"] for k in kids), default=0.0),
            "top3_share_of_gross_wins_pct": round(100.0 * top3 / pos_sum, 1) if pos_sum > 0 else None,
            "net_without_top3": round(tot - top3, 2),
            "basket_net_x1": round(mothers_net + tot, 2)}


def by_engine(kids):
    out = {}
    for k in kids:
        e = "M5" if (k["engine"] or "").startswith("M5") else "H1"
        d = out.setdefault(e, {"children": 0, "net": 0.0})
        d["children"] += 1
        d["net"] = round(d["net"] + k["net"], 2)
    return out


def main():
    ap = argparse.ArgumentParser(description="No-return candle + child-rule analysis (ORDERS=0)")
    ap.add_argument("--mt5-csv", default=None)
    ap.add_argument("--logs-dir", default=None,
                    help="folder with recorded s1_ticks_<SYMBOL>_*.jsonl[.gz] (tick-second logs)")
    ap.add_argument("--tick-file", default=None,
                    help="one tick-second JSONL file ({ts,bid,ask} per line), any filename")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--variants", nargs="*", default=["baseline"])
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk-pct", type=float, default=1.5)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--cache", default="champions_studio_cache.json")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--grid", nargs="*", type=int,
                    default=[5, 10, 15, 20, 25, 30, 40, 50, 60, 90, 120])
    ap.add_argument("--min-r-list", nargs="*", type=float, default=[0.0, 0.25, 0.5])
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    if sum(bool(x) for x in (a.mt5_csv, a.logs_dir, a.tick_file)) != 1:
        raise SystemExit("give exactly one of --mt5-csv, --logs-dir or --tick-file")
    if a.mt5_csv:
        csv_path = Path(a.mt5_csv).expanduser()
        bars, spreads, idx = load_bars(csv_path)
        spec = cor.load_spec(csv_path, None)
        stt = csv_path.stat()
        data_sig = f"{csv_path.resolve()}|{stt.st_size}|{int(stt.st_mtime)}"
        source = str(csv_path)
    elif a.tick_file:
        tf = Path(a.tick_file).expanduser()
        if not tf.exists():
            raise SystemExit(f"tick file not found: {tf}")
        bars, spreads, tmeta = cor.load_s1_ticks([tf])
        if not bars:
            raise SystemExit("no usable ticks in tick file")
        idx = [int(b[0]) for b in bars]
        spec = cor.load_spec(tf, None)
        stt = tf.stat()
        data_sig = f"{tf.resolve()}|{stt.st_size}|{int(stt.st_mtime)}"
        source = f"tick file {tf.name} ({tmeta.get('quotes', 0):,} ticks)"
    else:
        ld = Path(a.logs_dir).expanduser()
        files = sorted(ld.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
        if not files:
            raise SystemExit(f"No s1_ticks_{a.symbol}_*.jsonl in {ld}")
        bars, spreads, _meta = cor.load_s1_ticks(files)
        if not bars:
            raise SystemExit("no usable ticks in logs")
        idx = [int(b[0]) for b in bars]
        spec = cor.load_spec(files[0], None)
        data_sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
        source = f"{len(files)} tick-log files in {ld}"
    print(f"{len(bars):,} M1 bars loaded ({source})", file=sys.stderr)

    trades = {}
    if not a.no_cache:
        trades = trades_from_cache(data_sig, a.variants, Path(a.cache))
        for v in trades:
            print(f"  {v}: {len(trades[v])} trades from studio cache", file=sys.stderr)
    missing = [v for v in a.variants if v not in trades]
    if missing:
        trades.update(trades_by_replay(bars, spreads, spec, missing, a))

    report = {"source": source, "bars": len(bars), "variants": {}}
    for name in a.variants:
        trs = sorted(trades.get(name, []), key=lambda t: t["opened_at"])
        win_k, lose_k, win_frac = [], [], []
        skipped = 0
        for tr in trs:
            got = r_path(bars, idx, tr)
            if not got:
                skipped += 1
                continue
            _oi, path = got
            won = tr["net_after_cost_usd"] > 0
            k = lock_in_candle(path, won)
            if won:
                win_k.append(k)
                win_frac.append(round(100.0 * k / max(1, len(path) - 1), 1))
            else:
                lose_k.append(k)
        mothers_net = round(sum(t["net_after_cost_usd"] for t in trs), 2)
        x_auto = int(st.median(win_k)) if win_k else 20

        # full grid X x min_r (no child stop)
        grid = {}
        for x in a.grid:
            for mr in a.min_r_list:
                ks = child_sim(bars, spreads, idx, trs, x, mr)
                grid[f"x{x}|r{mr}"] = kid_stats(ks, mothers_net)

        # split-half: choose best config on one half, judge on the other
        half = len(trs) // 2
        halves = {"first": trs[:half], "second": trs[half:]}
        split = {}
        for train_name, test_name in (("first", "second"), ("second", "first")):
            tr_half, te_half = halves[train_name], halves[test_name]
            tr_mothers = round(sum(t["net_after_cost_usd"] for t in tr_half), 2)
            te_mothers = round(sum(t["net_after_cost_usd"] for t in te_half), 2)
            best_cfg, best_stats = None, None
            for x in a.grid:
                for mr in a.min_r_list:
                    ks = child_sim(bars, spreads, idx, tr_half, x, mr)
                    s = kid_stats(ks, tr_mothers)
                    if best_stats is None or s["child_net"] > best_stats["child_net"]:
                        best_cfg, best_stats = (x, mr), s
            x, mr = best_cfg
            te_kids = child_sim(bars, spreads, idx, te_half, x, mr)
            te_stats = kid_stats(te_kids, te_mothers)
            # same winning config, now with the child's own stop
            stopped = {}
            for csr in (0.5, 1.0):
                ks_tr = child_sim(bars, spreads, idx, tr_half, x, mr, csr)
                ks_te = child_sim(bars, spreads, idx, te_half, x, mr, csr)
                stopped[f"stop{csr}"] = {
                    "train": kid_stats(ks_tr, tr_mothers), "test": kid_stats(ks_te, te_mothers)}
            split[f"{train_name}->{test_name}"] = {
                "config": {"x": x, "min_r": mr}, "train": best_stats,
                "test": te_stats, "test_with_child_stop": stopped,
                "test_by_engine": by_engine(te_kids)}
        # winning config on FULL data (for concentration/engine view)
        full_cfg = max(grid.items(), key=lambda kv: kv[1]["child_net"])[0]
        fx, fmr = int(full_cfg.split("|")[0][1:]), float(full_cfg.split("|")[1][1:])
        full_kids = child_sim(bars, spreads, idx, trs, fx, fmr)

        report["variants"][name] = {
            "trades": len(trs), "skipped_short": skipped, "mothers_net": mothers_net,
            "winner_lockin_candles": summarize(win_k),
            "winner_lockin_pct_of_trade": summarize(win_frac),
            "loser_doom_candles": summarize(lose_k),
            "x_auto": x_auto, "grid": grid, "split_half": split,
            "best_full_config": {"cfg": full_cfg, "stats": kid_stats(full_kids, mothers_net),
                                 "by_engine": by_engine(full_kids)},
        }
        v = report["variants"][name]
        print(f"\n== {name}: {v['trades']} trades, mothers net {mothers_net:+.2f} ==")
        print(f"  winners lock-in candle : {v['winner_lockin_candles']}")
        print(f"  losers  doom candle    : {v['loser_doom_candles']}")
        print(f"  grid (child net):")
        hdr = "        " + "".join(f"minR={mr:<12}" for mr in a.min_r_list)
        print(hdr)
        for x in a.grid:
            row = f"  X={x:<5}" + "".join(
                f"{grid[f'x{x}|r{mr}']['child_net']:+12.2f}" for mr in a.min_r_list)
            print(row)
        for direction, s in split.items():
            print(f"  split {direction}: best cfg {s['config']} train net "
                  f"{s['train']['child_net']:+.2f} ({s['train']['children']} kids) -> "
                  f"TEST net {s['test']['child_net']:+.2f} ({s['test']['children']} kids, "
                  f"worst {s['test']['worst_child']:+.2f}) engines {s['test_by_engine']}")
            for csr, ss in s["test_with_child_stop"].items():
                print(f"      with child {csr}: train {ss['train']['child_net']:+.2f} -> "
                      f"TEST {ss['test']['child_net']:+.2f} (worst {ss['test']['worst_child']:+.2f})")
        bf = v["best_full_config"]
        print(f"  best-on-full (in-sample!): {bf['cfg']} net {bf['stats']['child_net']:+.2f}, "
              f"top3 share {bf['stats']['top3_share_of_gross_wins_pct']}%, "
              f"net w/o top3 {bf['stats']['net_without_top3']:+.2f}, engines {bf['by_engine']}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
