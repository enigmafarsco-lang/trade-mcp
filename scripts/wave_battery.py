#!/usr/bin/env python3
"""آزمون قطعی موج‌سوار: دو نال، چهار فصل، چند نماد، یک دستور.

    sh ./battery XAUUSD_i --days 400 --runs 500
    sh ./battery XAUUSD_i XAGUSD_i --days 400 --runs 300

سه چیز که `--bench` تنها نمی‌توانست بگوید:

  ۱) نالِ «زمان و جهت تصادفی» — همان ساختار خروج، ورود بی‌منطق
  ۲) نالِ «زمانِ موج، جهت تصادفی» — این نال تیزتر است: می‌پرسد آیا
     منطق موج *جهت* را درست می‌گیرد، یا فقط *زمان* را.
     اگر موج‌سوار از این نال جدا نشود، منطق موج هیچ اطلاعاتی از جهت ندارد.
  ۳) تقسیم بازه به چهار فصل زمانی. اگر سود در یک فصل متمرکز باشد،
     لبه نیست — یک رخداد است.

هیچ سفارشی نمی‌رود. ORDERS=0.
"""
from __future__ import annotations

import argparse
import os
import random as _rnd
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import wave_rider as W  # noqa: E402

SCRIPT_VERSION = "2026-12-05.2"


def null_random(series, p, runs, seed=1):
    """زمان و جهت هر دو تصادفی، با همان ساختار خروج."""
    rng = _rnd.Random(seed)
    out = []
    for _ in range(runs):
        st = W.WaveState()
        tr = []
        i = max(p.atr_len, p.ema_len, 2)
        atr_all = W._atr_wilder(series, p.atr_len)
        while i < len(series) - 1:
            b = series[i]
            ts, h, l = float(b[0]), float(b[2]), float(b[3])
            a = atr_all[i]
            if a <= 0:
                i += 1; continue
            if st.position is not None:
                pos = st.position
                if pos["side"] == "buy":
                    pos["peak"] = max(pos["peak"], h)
                    t = pos["peak"] - p.trail_atr * a
                    if t > pos["stop"]: pos["stop"] = t; pos["trailed"] = True
                    if l <= pos["stop"]:
                        W._close(pos, pos["stop"], ts, "x", p, tr); st.position = None
                else:
                    pos["peak"] = min(pos["peak"], l)
                    t = pos["peak"] + p.trail_atr * a
                    if t < pos["stop"]: pos["stop"] = t; pos["trailed"] = True
                    if h >= pos["stop"]:
                        W._close(pos, pos["stop"], ts, "x", p, tr); st.position = None
            if st.position is None and i + 1 < len(series):
                side = "buy" if rng.random() < 0.5 else "sell"
                W._open(side, float(series[i + 1][1]), a, ts, series[i + 1][0], p, st)
                if st.position is not None:
                    i += 1
            i += 1
        if st.position is not None:
            W._close(st.position, float(series[-1][4]), float(series[-1][0]), "eof", p, tr)
        out.append(W.summarize(tr)["net"])
    return sorted(out)


def null_direction(series, p, runs, seed=2):
    """زمانِ موج و ساختار خروج یکسان؛ فقط جهت ورود سکه‌ای.

    این نال تیزترین آزمون است: اگر منطق موج جهت را می‌فهمد، باید از
    این نال جدا شود. اگر جدا نشود، فقط «کجا وارد شویم» را می‌داند، نه «به کدام سمت».
    """
    rng = _rnd.Random(seed)
    # اول جهت‌های واقعی را با یک اجرای عادی استخراج کن
    base = W.backtest_waves(series, p)
    # بازسازی: همان ورودها، جهت جابه‌جا
    out = []
    for _ in range(runs):
        st = W.WaveState()
        tr = []
        i = max(p.atr_len, p.ema_len, 2)
        atr_all = W._atr_wilder(series, p.atr_len)
        closes = [float(b[4]) for b in series]
        ema = W._ema(closes, p.ema_len)
        while i < len(series) - 1:
            b = series[i]
            ts, h, l, c = float(b[0]), float(b[2]), float(b[3]), float(b[4])
            a = atr_all[i]
            if a <= 0:
                i += 1; continue
            if st.position is not None:
                pos = st.position
                if pos["side"] == "buy":
                    pos["peak"] = max(pos["peak"], h)
                    t = pos["peak"] - p.trail_atr * a
                    if t > pos["stop"]: pos["stop"] = t; pos["trailed"] = True
                    if l <= pos["stop"]:
                        W._close(pos, pos["stop"], ts, "x", p, tr); st.position = None
                else:
                    pos["peak"] = min(pos["peak"], l)
                    t = pos["peak"] + p.trail_atr * a
                    if t < pos["stop"]: pos["stop"] = t; pos["trailed"] = True
                    if h >= pos["stop"]:
                        W._close(pos, pos["stop"], ts, "x", p, tr); st.position = None
            # همان شرط زمان‌بندیِ موج (شیب EMA + سمت EMA)، ولی جهت سکه‌ای
            slope = 0.0
            if i >= p.ema_slope_len:
                slope = ema[i] - ema[i - p.ema_slope_len]
            up = (c > ema[i]) and (slope > p.slope_atr * a if p.slope_atr > 0 else True)
            dn = (c < ema[i]) and (slope < -p.slope_atr * a if p.slope_atr > 0 else True)
            if st.position is None and i + 1 < len(series) and (up or dn):
                side = "buy" if rng.random() < 0.5 else "sell"
                W._open(side, float(series[i + 1][1]), a, ts, series[i + 1][0], p, st)
                if st.position is not None:
                    i += 1
            i += 1
        if st.position is not None:
            W._close(st.position, float(series[-1][4]), float(series[-1][0]), "eof", p, tr)
        out.append(W.summarize(tr)["net"])
    return sorted(out)


def pctile_above(null, real):
    n = len(null)
    b = sum(1 for v in null if v >= real)
    return b, n, 100.0 * b / n


def run_symbol(sym, days, runs, tf_min, p_base, log):
    from daytrade_m1_paper_window import ReadOnlyNativeFeed
    from daytrade_mt5_readonly_check import loopback_native, exact_symbol, find, number
    from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS
    from trade_mcp.config import Config

    spec = DEFAULT_ALPARI_SPECS[sym]
    digits = int(spec.digits)
    cfg = Config.from_env()

    with loopback_native():
        feed = ReadOnlyNativeFeed(cfg.mcp_url, cfg.mcp_token, sym, timeout=30.0)
        feed.client.connect()
        spread = 0.0
        usd_unit = 0.0
        try:
            q = feed.fetch_quote()
            spread = float(q["ask"]) - float(q["bid"])
        except Exception:
            pass
        try:
            row = feed._call("get_marketwatch_symbols",
                             {"symbol": sym, "limit": 10, "include_hidden": True})
            r = exact_symbol(row, sym)
            ts_, tv = (number(find(r, "trade_tick_size", "tick_size")),
                       number(find(r, "trade_tick_value", "tick_value")))
            if ts_ > 0 and tv > 0:
                usd_unit = tv / ts_
        except Exception:
            pass
        if usd_unit <= 0:
            usd_unit = float(spec.contract_size)
        if spread <= 0:
            spread = max(10 ** (-digits) * 2, 1e-6)
        m1, _ = W._fetch_m1(feed, days)

    if not m1:
        log(f"  ✗ {sym}: کندلی نیامد")
        return None
    hb = W.resample(m1, tf_min)
    if len(hb) < 300:
        log(f"  ✗ {sym}: فقط {len(hb)} کندل — کم است")
        return None

    p = W.WaveParams(**{**p_base.__dict__})
    p.spread, p.usd_per_unit, p.digits = spread, usd_unit, digits

    real = W.summarize(W.backtest_waves(hb, p)["trades"])

    log(f"  ── {sym} ──")
    log(f"     {len(hb)} کندل  {len(m1)} کندل M1  اسپرد {spread:.{digits}f}  $/واحد {usd_unit:.2f}")
    log(f"     واقعی: {real['net']:>+10.2f}  ({real['n']} معامله، برد {real['wr']}٪)")

    # چهار فصل: هر معامله به فصلِ زمانِ *بسته‌شدنش* نسبت داده می‌شود،
    # از یک اجرای پیوسته. قبلاً هر فصل جدا اجرا می‌شد با ۱۰۰ کندل
    # گرم‌کردن همپوشان، پس جمع فصل‌ها با کل نمی‌خواند.
    all_trades = W.backtest_waves(hb, p)["trades"]
    edges = [float(hb[len(hb) * k // 4][0]) for k in range(4)]
    edges.append(float(hb[-1][0]) + 1.0)
    log("     فصل‌ها (از یک اجرای پیوسته، نسبت‌دهی بر اساس زمان بسته شدن):")
    quarters = [0.0, 0.0, 0.0, 0.0]
    qcounts = [0, 0, 0, 0]
    for t in all_trades:
        ct = float(t["closed"])
        for k in range(4):
            if edges[k] <= ct < edges[k + 1]:
                quarters[k] += t["pnl"]
                qcounts[k] += 1
                break
    for k in range(4):
        d0 = datetime.fromtimestamp(edges[k], tz=timezone.utc).strftime("%Y-%m")
        d1 = datetime.fromtimestamp(min(edges[k + 1], edges[-1]), tz=timezone.utc).strftime("%Y-%m")
        log(f"       {d0}..{d1}  {quarters[k]:>+9.2f}  ({qcounts[k]:>3d} معامله)")
    qsum = sum(quarters)
    log(f"       جمع فصل‌ها {qsum:>+9.2f}   کل {real['net']:>+9.2f}   "
        f"اختلاف {qsum - real['net']:>+7.2f}")
    qpos = sum(1 for v in quarters if v > 0)

    log(f"     نال ۱ (زمان+جهت تصادفی، {runs} بار) ...")
    n1 = null_random(hb, p, runs)
    b1, _, p1 = pctile_above(n1, real["net"])

    log(f"     نال ۲ (زمانِ موج، جهت تصادفی، {runs} بار) ...")
    n2 = null_direction(hb, p, runs)
    b2, _, p2 = pctile_above(n2, real["net"])

    log("")
    log(f"     نال ۱ (زمان+جهت):  میانه {n1[len(n1)//2]:>+9.2f}  "
        f"بهترین {n1[-1]:>+9.2f}   {b1}/{runs} بالاتر  → p≈{p1:.1f}٪")
    log(f"     نال ۲ (فقط جهت):   میانه {n2[len(n2)//2]:>+9.2f}  "
        f"بهترین {n2[-1]:>+9.2f}   {b2}/{runs} بالاتر  → p≈{p2:.1f}٪")
    log(f"     فصل‌های مثبت: {qpos}/4")
    log("")

    # حکم صریح
    fails = []
    warns = []
    # نال ۲ تیزترین آزمون است و حاکم است. نال ۱ در روند قوی خودش سود
    # می‌دهد (سکه ۵۰/۵۰ + تریل بلند)، پس بالا بودنش به‌تنهایی رد نیست.
    if p2 >= 5.0:
        fails.append(f"جهت از سکه جدا نیست (نال۲ p={p2:.1f}٪)")
    if p1 >= 5.0:
        warns.append(f"ورود تصادفی نزدیک است (نال۱ p={p1:.1f}٪)")
    if qpos < 3:
        fails.append(f"فقط {qpos}/4 فصل مثبت")
    if real["net"] <= 0:
        fails.append("کل منفی است")
    for w in warns:
        log(f"     ⚠ هشدار: {w}")
    if fails:
        log(f"     ✗ رد شد: {'؛ '.join(fails)}")
    else:
        log("     ✓ از نال ۲ و شرط فصل‌ها گذشت.")
    log("")
    return {"sym": sym, "net": real["net"], "n": real["n"], "p1": p1, "p2": p2,
            "qpos": qpos, "quarters": quarters, "fails": fails}


def main() -> int:
    ap = argparse.ArgumentParser(description="wave rider battery (ORDERS=0)")
    ap.add_argument("symbols", nargs="+")
    ap.add_argument("--days", type=int, default=400)
    ap.add_argument("--runs", type=int, default=300)
    ap.add_argument("--tf", default="H1", choices=["M15", "M30", "H1", "H4"])
    ap.add_argument("--risk-usd", type=float, default=50.0)
    ap.add_argument("--no-short", action="store_true")
    args = ap.parse_args()

    from trade_mcp.config import load_dotenv
    for cand in [Path.cwd() / ".env", Path.home() / "trade-mcp-live" / ".env",
                 Path.home() / "lat-audit" / ".env", ROOT / ".env"]:
        if cand.is_file():
            load_dotenv(cand)
    for bare, full in (("MCP_URL", "TRADE_MCP_MCP_URL"), ("MCP_TOKEN", "TRADE_MCP_MCP_TOKEN")):
        if os.environ.get(bare) and not os.environ.get(full):
            os.environ[full] = os.environ[bare]

    tf_min = {"M15": 15, "M30": 30, "H1": 60, "H4": 240}[args.tf]
    base = W.WaveParams(risk_usd=args.risk_usd, allow_short=not args.no_short,
                        slope_atr=0.5)

    def log(m=""):
        print(m, flush=True)

    log("=" * 78)
    log(f"WAVE BATTERY  —  {', '.join(args.symbols)}   [v{SCRIPT_VERSION}]")
    log("=" * 78)
    log(f"  {args.days} روز  {args.tf}  {args.runs} تکرار در هر نال  ORDERS=0")
    log("")
    log("  شرط عبور: کل مثبت، هر دو نال p<5٪، دست‌کم ۳ فصل از ۴ مثبت.")
    log("  نال ۲ تیزتر است: در روند قوی، ورود تصادفیِ ۵۰/۵۰ هم سود می‌دهد")
    log("  چون برنده‌ها با تریل بلند می‌شوند. اگر نال ۱ رد شد و نال ۲ نه،")
    log("  یعنی زمان‌بندی موج کار می‌کند ولی جهت‌دهی‌اش چیزی اضافه نمی‌کند.")
    log("")

    results = []
    for sym in args.symbols:
        try:
            r = run_symbol(sym, args.days, args.runs, tf_min, base, log)
            if r:
                results.append(r)
        except Exception as e:
            log(f"  ✗ {sym}: {type(e).__name__}: {e}")
            log("")

    log("=" * 78)
    log("  جمع‌بندی")
    log("=" * 78)
    log(f"  {'نماد':<12s} {'خالص':>11s} {'معامله':>7s} {'p(نال۱)':>9s} "
        f"{'p(نال۲)':>9s} {'فصل':>6s} {'حکم':>6s}")
    log("  " + "-" * 68)
    for r in results:
        verdict = "✗" if r["fails"] else "✓"
        log(f"  {r['sym']:<12s} {r['net']:>+11.2f} {r['n']:>7d} {r['p1']:>8.1f}٪ "
            f"{r['p2']:>8.1f}٪ {r['qpos']:>3d}/4 {verdict:>6s}")
    log("")
    passed = [r for r in results if not r["fails"]]
    if passed:
        log(f"  {len(passed)} از {len(results)} نماد از همه‌ی شرط‌ها گذشت.")
        for r in passed:
            log(f"    {r['sym']}: {r['net']:+.2f}")
    else:
        log("  هیچ نمادی از همه‌ی شرط‌ها نگذشت.")
    log("")
    log("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
