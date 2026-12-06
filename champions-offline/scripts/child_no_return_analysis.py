#!/usr/bin/env python3
"""نقطه‌ی بی‌بازگشت + تست فرزند هم‌جهت — read-only, ORDERS=0.

برای هر معامله‌ی بسته‌ی قهرمان، مسیر سود شناور را کندل‌به‌کندل (M1، روی close)
در واحد R حساب می‌کند و دو چیز را درمی‌آورد:

  1) معاملات سودده: از کندل چندم (از ورود) دیگر هرگز به ضرر برنگشته‌اند؟
     (اولین k که کمینه‌ی مسیر از k تا خروج >= 0 است) → «کندل قفل سود»
     معاملات ضررده: از کندل چندم دیگر هرگز به سود برنگشته‌اند؟ → «کندل سقوط»
     میانگین/میانه‌ی این دو روی همه‌ی معاملات = معیار تشخیص زودهنگام.

  2) قانون فرزند: «اگر X کندل بعد از ورود، مادر هنوز باز و در سود بود، یک
     فرزند هم‌جهت با همان لات باز کن؛ خروج فرزند = خروج مادر.»
     این قانون کاملاً علّی است (فقط از اطلاعات تا کندل X استفاده می‌کند) و
     روی همان معاملات بک‌تست می‌شود: تعداد فرزندها، برد/باخت، سود خالص،
     بدترین فرزند، و جدول چندبرابرشدن سود کل با لات فرزند ×1 تا ×5.

اجرا (داخل پوشه‌ی champions-offline):
    python3 scripts/child_no_return_analysis.py --mt5-csv "$CSV" \
        --variants baseline pyramid_1r_true --out child_analysis.json

اگر استودیو قبلاً روی همین فایل اجرا شده باشد، معاملات از
champions_studio_cache.json خوانده می‌شوند (سریع)؛ وگرنه بازپخش انجام می‌شود.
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


def trades_from_cache(csv_path: Path, variants: list[str], cache_file: Path):
    """Reuse the studio cache when it holds this exact file (sig match)."""
    if not cache_file.exists():
        return {}
    stt = csv_path.stat()
    sig = f"{csv_path.resolve()}|{stt.st_size}|{int(stt.st_mtime)}"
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


def trades_by_replay(bars, spreads, csv_path: Path, variants: list[str], a):
    spec = cor.load_spec(csv_path, None)
    closes = [b[4] for b in bars]
    median_close = sorted(closes)[len(closes) // 2]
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
    the trade's real exit R). Returns (offset_of_entry, [R...]) or None.
    Entry/exit timestamps rarely sit exactly on an M1 bar start, so locate
    them with bisect: first bar at/after the open, last bar at/before close."""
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
    """First k where the path never crosses back: winners -> min(path[k:])>=0,
    losers -> max(path[k:])<=0. Always exists (final point decides)."""
    n = len(path)
    if winner:
        suf_min = [0.0] * (n + 1)
        suf_min[n] = float("inf")
        for i in range(n - 1, -1, -1):
            suf_min[i] = min(path[i], suf_min[i + 1])
        for k in range(n):
            if suf_min[k] >= 0:
                return k
    else:
        suf_max = [0.0] * (n + 1)
        suf_max[n] = float("-inf")
        for i in range(n - 1, -1, -1):
            suf_max[i] = max(path[i], suf_max[i + 1])
        for k in range(n):
            if suf_max[k] <= 0:
                return k
    return n - 1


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


def child_sim(bars, spreads, idx, trades, x: int):
    """Causal rule: X candles after entry, if the mother is still open and in
    profit (R>0 at that close), open a same-direction child at that close,
    same lot as the mother; child exits at the mother's exit price/time."""
    kids = []
    for tr in trades:
        got = r_path(bars, idx, tr)
        if not got:
            continue
        oi, path = got
        if len(path) - 1 <= x:            # mother already closed by candle X
            continue
        if path[x] <= 0:                  # not in profit at candle X
            continue
        stop = tr["initial_stop_dist_price"]
        sgn = 1.0 if tr["side"] == "buy" else -1.0
        child_entry = bars[oi + x][4]
        child_r = sgn * (tr["exit"] - child_entry) / stop
        vol = tr.get("volume") or 0.0
        mult = (tr["initial_risk_usd"] / (stop * vol)) if vol else 100.0
        spread_cost = (spreads[oi + x] if oi + x < len(spreads) else 0.30) * vol * mult
        net = child_r * tr["initial_risk_usd"] - (tr.get("commission_usd") or 0.0) - spread_cost
        kids.append({"mother_id": tr.get("trade_id"), "engine": tr.get("engine"),
                     "side": tr["side"], "x_candle": x, "child_entry": child_entry,
                     "child_r": round(child_r, 3), "net": round(net, 2),
                     "mother_net": tr["net_after_cost_usd"],
                     "mother_won": tr["net_after_cost_usd"] > 0})
    return kids


def kid_stats(kids, mothers_net: float):
    tot = round(sum(k["net"] for k in kids), 2)
    return {"children": len(kids),
            "child_net": tot,
            "child_win_pct": round(100.0 * sum(1 for k in kids if k["net"] > 0) / len(kids), 1) if kids else 0,
            "from_eventual_losers": sum(1 for k in kids if not k["mother_won"]),
            "worst_child": min((k["net"] for k in kids), default=0.0),
            "best_child": max((k["net"] for k in kids), default=0.0),
            "basket_net_x1": round(mothers_net + tot, 2)}


def main():
    ap = argparse.ArgumentParser(description="No-return candle + child-rule analysis (ORDERS=0)")
    ap.add_argument("--mt5-csv", required=True)
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--variants", nargs="*", default=["baseline"])
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk-pct", type=float, default=1.5)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--cache", default="champions_studio_cache.json")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--grid", nargs="*", type=int,
                    default=[5, 10, 15, 20, 25, 30, 40, 50, 60, 90, 120])
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    csv_path = Path(a.mt5_csv).expanduser()
    bars, spreads, idx = load_bars(csv_path)
    print(f"{len(bars):,} M1 bars loaded", file=sys.stderr)

    trades = {}
    if not a.no_cache:
        trades = trades_from_cache(csv_path, a.variants, Path(a.cache))
        for v in trades:
            print(f"  {v}: {len(trades[v])} trades from studio cache", file=sys.stderr)
    missing = [v for v in a.variants if v not in trades]
    if missing:
        trades.update(trades_by_replay(bars, spreads, csv_path, missing, a))

    report = {"csv": str(csv_path), "bars": len(bars), "variants": {}}
    for name in a.variants:
        trs = trades.get(name, [])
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
        grid = {}
        for x in sorted(set(a.grid) | {x_auto}):
            ks = child_sim(bars, spreads, idx, trs, x)
            grid[str(x)] = kid_stats(ks, mothers_net)
        scaling = {}
        base_kids = child_sim(bars, spreads, idx, trs, x_auto)
        child_net = sum(k["net"] for k in base_kids)
        for m in (1, 2, 3, 4, 5):
            total = mothers_net + m * child_net
            scaling[f"lot_x{m}"] = {"basket_net": round(total, 2),
                                    "vs_mothers_only": (round(total / mothers_net, 3)
                                                        if mothers_net > 0 else None)}
        report["variants"][name] = {
            "trades": len(trs), "skipped_short": skipped, "mothers_net": mothers_net,
            "winner_lockin_candles": summarize(win_k),
            "winner_lockin_pct_of_trade": summarize(win_frac),
            "loser_doom_candles": summarize(lose_k),
            "x_auto": x_auto,
            "child_by_x": grid,
            "child_at_x_auto": kid_stats(base_kids, mothers_net),
            "lot_scaling_at_x_auto": scaling,
        }
        v = report["variants"][name]
        print(f"\n== {name}: {v['trades']} trades, mothers net {mothers_net:+.2f} ==")
        print(f"  winners lock-in candle : {v['winner_lockin_candles']}")
        print(f"  winners lock-in %      : {v['winner_lockin_pct_of_trade']}")
        print(f"  losers  doom candle    : {v['loser_doom_candles']}")
        print(f"  X_auto (median winner lock-in) = {x_auto}")
        print(f"  child @X_auto: {v['child_at_x_auto']}")
        print(f"  lot scaling: {scaling}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
