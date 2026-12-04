#!/usr/bin/env python3
"""گزارش تست آفلاین قهرمان — روی لاگ‌های ضبط‌شده + یک سال داده. فقط خواندن. ORDERS=0.

یک دستور، همه‌کار:
  1) لاگ‌های s1_ticks_<SYMBOL>_<DAY>.jsonl[.gz] را پیدا می‌کند، تیک‌ها را به M1
     تبدیل می‌کند و قهرمان (baseline) و ارتقا (pyramid_1r) را روی آن‌ها بازپخش می‌کند.
  2) یک سال داده‌ی M1 را تست می‌کند: یا خروجی متاتریدر خودت (--mt5-csv) یا
     سال مرجع عمومی (--year-reference، دانلود می‌شود؛ برچسب‌خورده که داده‌ی تو نیست).
  3) report.txt می‌سازد و چاپ می‌کند.

هیچ سفارشی نمی‌فرستد، لاگین نمی‌خواهد، توکن نمی‌خواند. فقط قیمت تاریخچه.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import statistics as st
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "research" / "champions_upgrade"
sys.path.insert(0, str(KIT / "snapshot" / "src"))
sys.path.insert(0, str(KIT))

from replay import replay, SPEC as DEFAULT_SPEC  # noqa: E402
from trade_mcp.champions_paper_engine import ChampionsPaperEngine  # noqa: E402
from lab_engine import LabChampions  # noqa: E402
from run_experiments import VARIANTS  # noqa: E402
from run_offline_test import load_m1_any, load_spec  # noqa: E402

REF_URL = "https://raw.githubusercontent.com/Best6626840/xauusd-m1-data/main/data/XAUUSDm_M1_2025.csv.gz"
TEST_VARIANTS = ["baseline", "pyramid_1r"]


def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _open(p: Path):
    return gzip.open(p, "rt", encoding="utf-8", errors="replace") if str(p).endswith(".gz") \
        else open(p, "r", encoding="utf-8", errors="replace")


# ----------------------------------------------------------------- s1 tick logs
def find_s1(logs_dir: Path, symbol: str, days: list[str]) -> list[Path]:
    if logs_dir.is_file():
        return [logs_dir]
    hits: list[Path] = []
    if days:
        for d in days:
            dd = d.replace("-", "")
            for pat in (f"s1_ticks_{symbol}_{dd}.jsonl", f"s1_ticks_{symbol}_{dd}.jsonl.gz",
                        f"s1_ticks_{symbol}_{dd}T*.jsonl", f"s1_ticks_{symbol}_{dd}T*.jsonl.gz"):
                hits += sorted(logs_dir.glob(pat))
    else:
        for pat in (f"s1_ticks_{symbol}_*.jsonl", f"s1_ticks_{symbol}_*.jsonl.gz"):
            hits += sorted(logs_dir.glob(pat))
    seen, out = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


def load_s1_ticks(files: list[Path]):
    """Parse {ts,bid,ask} JSONL across files -> M1 bid bars + per-minute median spread."""
    rows = []
    skipped = 0
    for f in files:
        with _open(f) as fh:
            for line in fh:
                if not line.endswith("\n"):
                    break  # half-written last line
                try:
                    r = json.loads(line)
                    ts = float(r["ts"]); bid = float(r["bid"]); ask = float(r["ask"])
                except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                    skipped += 1
                    continue
                if not all(map(math.isfinite, (ts, bid, ask))):
                    skipped += 1
                    continue
                if ts <= 0 or bid <= 0 or ask <= 0 or ask < bid:
                    skipped += 1
                    continue
                rows.append((ts, bid, ask))
    rows.sort(key=lambda x: x[0])
    buckets: dict[int, list] = {}
    for ts, bid, ask in rows:
        buckets.setdefault(int(ts // 60 * 60), []).append((bid, ask))
    bars, spreads = [], []
    for k in sorted(buckets):
        seq = buckets[k]
        bids = [b for b, _ in seq]
        sps = sorted(a - b for b, a in seq)
        sp = max(0.05, min(sps[len(sps) // 2], 2.0))
        bars.append([float(k), bids[0], max(bids), min(bids), bids[-1], float(len(seq))])
        spreads.append(sp)
    # tick stats
    meta = {"quotes": len(rows), "skipped": skipped, "files": len(files)}
    if len(rows) > 2:
        gaps = [rows[i + 1][0] - rows[i][0] for i in range(len(rows) - 1)]
        srt = sorted(gaps)
        med = srt[len(srt) // 2]
        meta["median_gap_s"] = round(med, 3)
        meta["ticks_per_s"] = round(1.0 / med, 2) if med > 0 else 0.0
        meta["hours"] = round((rows[-1][0] - rows[0][0]) / 3600.0, 1)
        meta["gaps_gt_3s"] = sum(1 for g in gaps if g > 3.0)
        sp_all = sorted(a - b for _, b, a in rows)
        meta["spread_med"] = round(sp_all[len(sp_all) // 2], 3)
        meta["spread_p90"] = round(sp_all[int(len(sp_all) * 0.90)], 3)
        meta["first"] = rows[0][0]; meta["last"] = rows[-1][0]
    return bars, spreads, meta


# ----------------------------------------------------------------- replay
def run_variants(bars, spreads, spec, names, commission, capital=1000.0, risk=1.5, tag=""):
    out = []
    for i, name in enumerate(names, 1):
        kw = dict(spec=spec, enable_accel_engines=False, risk_pct=risk,
                  min_h1_atr=5.0, initial_capital_usd=capital)
        knobs = VARIANTS[name]
        factory = (lambda: LabChampions(**kw, **knobs)) if knobs else (lambda: ChampionsPaperEngine(**kw))
        t0 = time.time()
        print(f"[{tag} {i}/{len(names)}] {name} on {len(bars)} bars ... (please wait)",
              file=sys.stderr, flush=True)
        res = replay(bars, spreads, engine_factory=factory, commission_per_lot=commission)
        el = round(time.time() - t0, 1)
        s = res.summary
        print(f"[{tag}] {name} done in {el}s: n={s.get('trades',0)} "
              f"net={s.get('net_after_cost_usd')} pf={s.get('pf')}", file=sys.stderr, flush=True)
        out.append({"variant": name, "summary": res.summary, "silence": res.silence,
                    "trades": res.trades, "elapsed": el})
    return out


def table(results) -> list[str]:
    lines = [f"  {'واریانت':14s} {'n':>4s} {'net$':>10s} {'PF':>6s} {'DD$':>8s} {'برد٪':>6s} {'expR':>7s}"]
    lines.append("  " + "-" * 62)
    for r in results:
        s = r["summary"]
        lines.append(f"  {r['variant']:14s} {s.get('trades',0):4d} {s.get('net_after_cost_usd',0):10.2f} "
                     f"{str(s.get('pf')):>6s} {str(s.get('max_dd_usd_after')):>8s} "
                     f"{str(s.get('win_rate_pct')):>6s} {str(s.get('expectancy_r')):>7s}")
    return lines


def top_silence(results, k=6) -> list[str]:
    sil = results[0]["silence"] if results else {}
    items = sorted(sil.items(), key=lambda kv: -kv[1])[:k]
    return [f"  {name} = {cnt}" for name, cnt in items]


REASON_FA = {
    "stop_loss": "حد ضرر",
    "trail_stop_hit": "استاپ متحرک",
    "take_profit": "حد سود",
    "fast_invalidation_cut": "برش سریع (باطل‌شدن موج)",
    "donchian20_exit": "خروج دونچیان۲۰",
    "max_100_h1_bars": "سقف ۱۰۰ کندل H1",
    "time_stop": "استاپ زمانی",
    "replay_end": "پایان داده",
    "lab_giveback": "پس‌دادن سود",
    "lab_never_green": "هرگز سبز نشد",
    "lab_time_stop": "استاپ زمانی",
}


def window_stats(trades: list[dict], start_ts: float) -> dict:
    """Stats for trades OPENED within [start_ts, end]; equity path in close order."""
    wt = sorted([t for t in trades if float(t.get("opened_at", 0)) >= start_ts],
                key=lambda t: float(t.get("closed_at", 0)))
    after = [float(t["net_after_cost_usd"]) for t in wt]
    wins = [p for p in after if p > 0]
    losses = [p for p in after if p <= 0]
    eq = peak = dd = 0.0
    for p in after:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    rs = [t["r_multiple"] for t in wt if t.get("r_multiple") is not None]
    gp, gl = sum(wins), -sum(losses)
    return {
        "trades": wt, "n": len(wt), "net": round(sum(after), 2),
        "pf": round(gp / gl, 3) if gl > 0 else None,
        "dd": round(dd, 2),
        "wr": round(100.0 * len(wins) / len(wt), 2) if wt else None,
        "exp_r": round(sum(rs) / len(rs), 4) if rs else None,
        "pyramided": [t for t in wt if int(t.get("legs_count", 1)) > 1],
    }


def recent_report(results, start_ts: float, days: int, warmup_days: int) -> list[str]:
    L = [f"  پنجره‌ی اندازه‌گیری: {days} روز آخر (از {utc(start_ts)} UTC تا پایان داده)",
         f"  گرم‌شدن: {warmup_days} روز قبل از پنجره به موتور داده شد تا M5/H1/H4 کامل گرم شود؛",
         "  فقط معامله‌هایی شمرده شده‌اند که در خودِ پنجره باز شده‌اند.", ""]
    by = {r["variant"]: r for r in results}
    stats = {name: window_stats(r["trades"], start_ts) for name, r in by.items()}
    L += [f"  {'واریانت':14s} {'n':>4s} {'net$':>10s} {'PF':>6s} {'DD$':>8s} {'برد٪':>6s} {'expR':>7s}",
          "  " + "-" * 62]
    for name, s in stats.items():
        L.append(f"  {name:14s} {s['n']:4d} {s['net']:10.2f} {str(s['pf']):>6s} "
                 f"{s['dd']:8.2f} {str(s['wr']):>6s} {str(s['exp_r']):>7s}")
    if "baseline" in stats and "pyramid_1r" in stats:
        d = round(stats["pyramid_1r"]["net"] - stats["baseline"]["net"], 2)
        L.append(f"  delta(pyramid_1r - baseline) net = {d:+.2f}$")
    # per-trade listing for the upgraded variant (fallback: first)
    focus = "pyramid_1r" if "pyramid_1r" in stats else next(iter(stats))
    s = stats[focus]
    L += ["", f"  ریزِ معامله‌های {focus} در پنجره (به ترتیب بسته‌شدن):"]
    if not s["trades"]:
        L.append("  هیچ معامله‌ای در این پنجره باز نشد.")
    else:
        L.append(f"  {'باز(UTC)':16s} {'موتور':5s} {'جهت':4s} {'لات':>5s} {'لایه':>4s} "
                 f"{'net$':>9s} {'R':>6s}  خروج")
        L.append("  " + "-" * 78)
        for t in s["trades"]:
            eng = "M5" if str(t["engine"]).startswith("M5") else "H1"
            side = "خرید" if t["side"] == "buy" else "فروش"
            reason = REASON_FA.get(str(t.get("exit_reason")), str(t.get("exit_reason")))
            r = t.get("r_multiple")
            L.append(f"  {utc(float(t['opened_at'])):16s} {eng:5s} {side:4s} "
                     f"{float(t['volume']):5.2f} {int(t.get('legs_count',1)):4d} "
                     f"{float(t['net_after_cost_usd']):9.2f} {('%+.2f' % r) if r is not None else '—':>6s}  {reason}")
        if s["pyramided"]:
            pnl = round(sum(float(t["net_after_cost_usd"]) for t in s["pyramided"]), 2)
            L.append(f"  هرم‌شده در پنجره: {len(s['pyramided'])} معامله | سودشان: {pnl:+.2f}$")
        # per-day net
        per_day: dict[str, float] = {}
        for t in s["trades"]:
            day = datetime.fromtimestamp(float(t["closed_at"]), tz=timezone.utc).strftime("%Y-%m-%d")
            per_day[day] = round(per_day.get(day, 0.0) + float(t["net_after_cost_usd"]), 2)
        L += ["", "  سود/زیان روزانه (بر اساس روز بسته‌شدن):"]
        for day in sorted(per_day):
            L.append(f"    {day}: {per_day[day]:+.2f}$")
    L += ["", "  ⚠️ پنجره‌ی کوتاه است؛ n کم است. این گزارش برای دیدنِ رفتارِ اخیر است،",
          "  نه قضاوت نهایی درباره‌ی ایده (ملاک، تست یک‌ساله است)."]
    return L


def pyramid_detail(results) -> list[str]:
    by = {r["variant"]: r for r in results}
    if "pyramid_1r" not in by:
        return []
    p = by["pyramid_1r"]
    multi = [t for t in p["trades"] if t.get("legs_count", 1) > 1]
    lines = []
    if "baseline" in by:
        b = by["baseline"]["summary"]
        dn = round(p["summary"].get("net_after_cost_usd", 0) - b.get("net_after_cost_usd", 0), 2)
        lines.append(f"  delta(pyramid_1r - baseline) net = {dn:+.2f}$")
    if multi:
        lines.append(f"  هرم‌شده: {len(multi)} معامله | حداکثر حجم جمعی: "
                     f"{max(t['volume'] for t in p['trades'])} لات | سود هرم‌شده‌ها: "
                     f"{round(sum(t['net_after_cost_usd'] for t in multi),2)}$")
    else:
        lines.append("  هیچ معامله‌ای هرم نشد (یا موج ≥۱R نبود یا موتور M5 گرم نشده بود).")
    return lines


# ----------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--day", nargs="*", default=[])
    ap.add_argument("--mt5-csv", default=None, help="your MT5 year export .csv/.csv.gz (from ExportGoldM1.mq5)")
    ap.add_argument("--year-reference", action="store_true", help="download public reference year (NOT your broker)")
    ap.add_argument("--reference-url", default=REF_URL)
    ap.add_argument("--no-logs", action="store_true")
    ap.add_argument("--recent-days", type=int, default=0,
                    help="instead of the full year, measure only the last N days (with warmup before them)")
    ap.add_argument("--warmup-days", type=int, default=14,
                    help="warmup days prepended before the recent window (default 14)")
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--variants", nargs="*", default=TEST_VARIANTS)
    ap.add_argument("--out", default="report.txt")
    a = ap.parse_args()

    for v in a.variants:
        if v not in VARIANTS:
            ap.error(f"unknown variant {v}")

    L: list[str] = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    bar = "=" * 78
    L += [bar, f"گزارش تست آفلاین قهرمان  |  {now} UTC",
          f"لاگ‌ها: {a.logs_dir}  |  نماد: {a.symbol}", "فقط خواندن. ORDERS=0.", bar, ""]

    spec_default = dict(DEFAULT_SPEC)

    # ---------------- Stage 1: recorded logs ----------------
    if not a.no_logs:
        ld = Path(a.logs_dir).expanduser()
        L += [bar, "۱) لاگ‌های تیک ضبط‌شده", bar]
        files = find_s1(ld, a.symbol, a.day) if ld.exists() else []
        if not files:
            L += [f"  هیچ فایل s1_ticks_{a.symbol}_* پیدا نشد در {ld}",
                  "  (مسیر را با --logs-dir بده؛ یا --day را حذف کن تا همه‌ی روزها بیایند.)", ""]
        else:
            total_bytes = sum(f.stat().st_size for f in files)
            L += [f"  {len(files)} فایل، {total_bytes/1e6:.1f} MB"]
            for f in files[:12]:
                L.append(f"    {f.name}")
            bars, spreads, tm = load_s1_ticks(files)
            if tm.get("quotes"):
                L += [f"  quote: {tm['quotes']:,} | ساعت پوشش: {tm.get('hours')} | "
                      f"چگالی: {tm.get('ticks_per_s')} تیک/ثانیه (میانه فاصله {tm.get('median_gap_s')}s)",
                      f"  اسپرد: میانه {tm.get('spread_med')}  p90 {tm.get('spread_p90')} | "
                      f"حفره‌های >۳s: {tm.get('gaps_gt_3s')} | ردیف نامعتبر: {tm['skipped']}", ""]
            if bars:
                span_days = (bars[-1][0] - bars[0][0]) / 86400.0
                L += [bar, "۲) تست قهرمان روی تیک‌های ضبط‌شده (M1 ساخته‌شده از تیک)", bar,
                      f"  کندل M1: {len(bars)} | بازه: {utc(bars[0][0])} .. {utc(bars[-1][0])} "
                      f"({span_days:.1f} روز)"]
                if span_days < 9:
                    L += ["  ⚠️ هشدار گرم‌شدن: موتور M5 قهرمان به ~۸ روز تاریخچه‌ی H1 نیاز دارد",
                          "     (H4 EMA50 ≥ ۵۰ کندل). با کمتر از آن، ورودهای M5 رد می‌شوند",
                          "     (htf_h4_unavailable) و هرم (فقط M5) فعال نمی‌شود. پس این بخش",
                          "     فقط دودستگی/گرم‌شدن را نشان می‌دهد؛ ملاکِ ایده، تستِ یک‌ساله‌ی پایین است."]
                res = run_variants(bars, spreads, spec_default, a.variants, a.commission, tag="logs")
                L += table(res)
                L += ["  دلایل سکوت برتر (baseline):"] + top_silence(res)
                L += pyramid_detail(res) + [""]
            else:
                L += ["  تیک معتبر کافی برای ساخت M1 نبود.", ""]

    # ---------------- Stage 2: a year of M1 (or the recent window) ----------------
    sec3_title = (f"۳) تست روی {a.recent_days} روز آخرِ داده‌ی M1 (با گرم‌شدن کامل)"
                  if a.recent_days > 0 else "۳) تست روی یک سال داده‌ی M1")
    L += [bar, sec3_title, bar]
    year_path = None
    year_label = None
    # (a) user's own MT5 export
    cand = []
    if a.mt5_csv:
        cand.append(Path(a.mt5_csv).expanduser())
    cand += [Path.cwd() / "xauusd_m1_year.csv", Path.cwd() / "xauusd_m1_year.csv.gz",
             Path.home() / "xauusd_m1_year.csv", Path.home() / "xauusd_m1_year.csv.gz"]
    for c in cand:
        if c.exists():
            year_path = c
            year_label = "خروجی متاتریدر خودت (ExportGoldM1.mq5)"
            break
    # (b) public reference year
    if year_path is None and a.year_reference:
        dest = Path.cwd() / "reference_gold_M1_2025.csv.gz"
        if not dest.exists():
            L += [f"  دانلود سال مرجع عمومی (Exness/Dukascopy 2025) ... {a.reference_url}"]
            print("[year] downloading public reference year (~6 MB) ...", file=sys.stderr, flush=True)
            try:
                with urllib.request.urlopen(a.reference_url, timeout=90) as resp, open(dest, "wb") as out:
                    while True:
                        chunk = resp.read(1 << 16)
                        if not chunk:
                            break
                        out.write(chunk)
            except Exception as e:  # noqa: BLE001
                L += [f"  دانلود ناموفق: {type(e).__name__}. می‌توانی دستی دانلود کنی و --mt5-csv بدهی."]
                if dest.exists():
                    dest.unlink()
                dest = None
        if dest and dest.exists():
            year_path = dest
            year_label = "سال مرجع عمومی (Exness/Dukascopy 2025) — داده‌ی الپاریِ تو نیست"

    if year_path is None:
        L += ["  هنوز فایل یک‌ساله‌ای نیست. دو راه:",
              "  راه آ (داده‌ی خود الپاری): اسکریپت ExportGoldM1.mq5 را در متاتریدر اجرا کن",
              "     (متاتریدر → چارت XAUUSD → Navigator → Scripts → ExportGoldM1). فایل",
              "     xauusd_m1_year.csv در MQL5/Files ساخته می‌شود. بعد همین دستور را با",
              "     --mt5-csv /path/to/xauusd_m1_year.csv دوباره بزن (یا فایل را کنار کیت کپی کن).",
              "  راه ب (سال مرجع عمومی، فوری): همین دستور را با --year-reference بزن.",
              "     (برچسب می‌خورد که داده‌ی تو نیست؛ فقط برای دیدن نتیجه در مقیاس سال.)", ""]
    else:
        bars, spreads, meta = load_m1_any(year_path, 0.30)
        spec = load_spec(year_path, None)
        L += [f"  منبع: {year_label}",
              f"  فایل: {year_path.name} | کندل M1: {len(bars)} | "
              f"بازه: {utc(bars[0][0])} .. {utc(bars[-1][0])}",
              f"  اسپرد میانه: {sorted(spreads)[len(spreads)//2]:.3f}$ | "
              f"spec: {spec.get('symbol')} contract={spec.get('trade_contract_size')}"]
        if "مرجع" in (year_label or ""):
            L += ["  ⚠️ این داده‌ی عمومی طلا است، نه فید الپاریِ تو. اسپرد/قیمت فرق دارد."]
        if a.recent_days > 0:
            end_ts = bars[-1][0]
            win_start = end_ts - a.recent_days * 86400.0
            warm_start = win_start - a.warmup_days * 86400.0
            idx = next((i for i, b in enumerate(bars) if b[0] >= warm_start), None)
            if idx is None:
                L += ["  داده برای این پنجره کافی نیست (فایل قدیمی‌تر از پنجره است).", ""]
            else:
                if bars[idx][0] > warm_start + 86400:
                    L += [f"  ⚠️ گرم‌شدن ناقص: فایل فقط از {utc(bars[idx][0])} شروع می‌شود؛",
                          "     M5 ممکن است اوایل پنجره هنوز گرم نشده باشد."]
                bars, spreads = bars[idx:], spreads[idx:]
                print(f"[recent] {a.recent_days} days + {a.warmup_days} warmup = {len(bars)} bars; "
                      f"usually under a minute per variant.", file=sys.stderr, flush=True)
                res = run_variants(bars, spreads, spec, a.variants, a.commission, tag="recent")
                L += recent_report(res, win_start, a.recent_days, a.warmup_days) + [""]
        else:
            print(f"[year] a full year can take several minutes per variant on a slow CPU; "
                  f"progress is shown here, the report prints at the end.", file=sys.stderr, flush=True)
            res = run_variants(bars, spreads, spec, a.variants, a.commission, tag="year")
            L += table(res)
            L += pyramid_detail(res) + [""]

    # ---------------- conclusion ----------------
    L += [bar, "۴) نتیجه‌گیری — از خود عددها", bar,
          "  • ملاکِ ایده‌ی مادر/فرزند، تستِ یک‌ساله است (نه لاگ چندروزه که گرم نشده).",
          "  • اگر pyramid_1r روی سال، net و PF را بهتر کرد و DD بدتر نشد → ایده روی داده",
          "    واقعی کار می‌کند؛ اگر نه → روی این نماد/داده جواب نمی‌دهد و باید ورود عوض شود.",
          "  • لاگ‌های ضبط‌شده هرچه بیشتر شوند (روزهای بیشتر)، تست بخش ۲ معتبرتر می‌شود.",
          "  • این نتایج پژوهشی‌اند، نه سیگنال زنده. قبل از روشن‌کردن کلید در حساب واقعی،",
          "    روی داده‌ی خود الپاری (--mt5-csv) و در چند بازه تأیید بگیر.",
          "",
          f"  گزارش در: {Path(a.out).resolve()}",
          "  همین فایل را کپی کن — بقیه‌ی فایل‌ها لازم نیست.", bar]

    text = "\n".join(L)
    Path(a.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
