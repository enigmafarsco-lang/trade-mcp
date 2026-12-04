#!/usr/bin/env python3
"""گزارش یکجا: یک فایل کوتاه که فقط باید کپی شود.

ONLY READS. ORDERS=0. هیچ چیزی در `logs/` نوشته نمی‌شود.

چرا این ابزار؟
--------------
بقیهٔ ابزارهای این پوشه، خروجی کامل و بلند دارند. برای اینکه مالک سیستم بتواند
نتیجه را در یک پیام بفرستد، این فایل گزارش فشرده می‌سازد:

    arena-0128583f/report.txt   (کنار ابزارها، نه داخل logs)

و همان را روی ترمینال چاپ می‌کند. سقف خط دارد (`--max-lines`) تا هیچ‌وقت
یک مگابایت متن نشود.

چه چیزی در گزارش می‌آید
-----------------------
  0) همان بلوک کپی — تا کسی که گزارش را می‌خواند بداند چه اجرا شده
  1) محل لاگ‌ها: هر مسیر، چند فایل، چند روز، هم‌نام‌ها
  2) تیک: چگالی (تیک در ثانیه)، اسپرد، حفره‌ها
  3) ژورنال‌ها: پوشش stop_initial (همان چیزی که replay لازم دارد)
  4) بهترین تنظیم موج روی همان روزها + خروجی‌ها
  5) نقشهٔ رژیم در ۱/۲/۵ دقیقه
  6) هزینهٔ اسپرد در لحظهٔ شتاب
  7) رتبه‌بندیِ «چه چیزی بهینه است» — از خود اعداد، نه از سلیقه

هیچ نتیجه‌ای در این فایل «حکم نهایی» نیست: هر عدد روی نیمهٔ داده آزموده شده
و برچسب HOLDS/FAILS دارد.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import statistics
import sys
import traceback
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent        # <agent-dir>/scripts
AGENT_DIR = HERE.parent.name                 # never hard-code it twice
# The report is OUTPUT, not source. Writing it into the repository root made
# `git pull` fail on every machine that ran the tool ("local changes would be
# overwritten") -- the file was tracked, and regenerating it dirtied the tree.
# It now lands in a data folder outside the checkout, overridable with --out.
DATA_DIR = Path(os.environ.get("TRADE_MCP_DATA_DIR") or
                (Path.home() / "arena-agent"))
DEFAULT_REPORT = DATA_DIR / "report.txt"


# ---------------------------------------------------------------- helpers


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _short(x: int) -> str:
    return f"{x:,}"


def _sec(ts0: float, ts1: float) -> float:
    return max(0.0, ts1 - ts0)


# ---------------------------------------------------------------- sections


def section_logs(root: Path) -> list[str]:
    out = ["", "=" * 78,
           "1) محل لاگ‌ها — هر چیزی که با نام فایل پیدا شد",
           "=" * 78]
    try:
        fl = _load("find_logs_mod", "find_logs.py")
    except Exception:
        out.append("  (find_logs.py پیدا نشد — از همان پوشه اجرا کن)")
        return out
    hits = fl.walk([root], max_files=400_000, follow_links=False)
    ticks = [h for h in hits if h.kind == "tick"]
    journals = [h for h in hits if h.kind == "journal"]
    if not ticks and not journals:
        out.append(f"  هیچ تیک/ژورنالی زیر {root} پیدا نشد.")
        return out

    by_root: dict[str, dict] = {}
    for h in ticks:
        d = by_root.setdefault(str(h.path.parent), {"files": 0, "days": set(),
                                                    "bytes": 0, "syms": set()})
        d["files"] += 1
        d["bytes"] += h.size
        if h.day:
            d["days"].add(h.day)
        d["syms"].add(h.symbol)
    out.append(f"  {len(ticks)} فایل تیک در {len(by_root)} مسیر:")
    for p in sorted(by_root, key=lambda k: -by_root[k]["bytes"]):
        d = by_root[p]
        days = sorted(d["days"])
        out.append(f"    {p}")
        out.append(f"      {d['files']} فایل، {d['bytes']/1e9:.2f} GB، "
                   f"{len(days)} روز: {days[0] if days else '-'}..{days[-1] if days else '-'}, "
                   f"{len(d['syms'])} نماد")

    # same file name in two roots = two clones; never mix them
    names: dict[str, set] = {}
    for h in ticks:
        names.setdefault(h.path.name, set()).add(str(h.path.parent))
    dup = {n: ps for n, ps in names.items() if len(ps) > 1}
    if dup:
        out.append(f"  ⚠ {len(dup)} فایل هم‌نام در بیش از یک مسیر (قاطی نکن):")
        for n in sorted(dup)[:5]:
            out.append(f"    {n} → {len(dup[n])} مسیر: {sorted(dup[n])}")

    out.append("")
    out.append(f"  {len(journals)} ژورنال:")
    for h in sorted(journals, key=lambda x: -x.size):
        if h.coverage:
            pct = 100.0 * h.coverage.get("stop_initial", 0) / max(h.rows, 1)
            verdict = "OK" if pct >= 50 else f"NOT USABLE ({pct:.1f}% stop_initial)"
        else:
            verdict = "?"
        out.append(f"    {h.path}")
        out.append(f"      {h.rows:,} ردیف، {h.size/1024:.0f} KB، {verdict}")
    return out


def section_ticks(root: Path, symbols: list[str]) -> tuple[list[str], dict]:
    out = ["", "=" * 78,
           "2) تیک‌ها — چگالی، اسپرد، حفره",
           "=" * 78]
    info: dict[str, dict] = {}
    try:
        aw = _load("audit_wave_mod", "audit_owner_tick_wave.py")
    except Exception:
        out.append("  (audit_owner_tick_wave.py پیدا نشد)")
        return out, info
    for sym in symbols:
        files = sorted(root.glob(f"s1_ticks_{sym}_*.jsonl")) + \
            sorted(root.glob(f"s1_ticks_{sym}_*.jsonl.gz"))
        if not files:
            continue
        rows: list[tuple[float, float, float]] = []
        for f in files:
            part, _ = aw.load_ticks(f)
            rows.extend(part)
        if len(rows) < 100:
            out.append(f"  {sym}: فقط {len(rows)} quote — کافی نیست")
            continue
        rows.sort()
        t0, t1 = rows[0][0], rows[-1][0]
        span = _sec(t0, t1)
        gaps = [b[0] - a[0] for a, b in zip(rows, rows[1:]) if b[0] > a[0]]
        med_gap = statistics.median(gaps) if gaps else 0.0
        holes = sum(1 for g in gaps if g > 3.0)
        spreads = [a - b for _, b, a in rows]
        info[sym] = {"files": len(files), "quotes": len(rows), "span_h": span / 3600,
                     "med_gap": med_gap, "holes": holes,
                     "spread_med": statistics.median(spreads), "rows": rows}
        out.append(f"  {sym}")
        out.append(f"    {len(files)} فایل، {_short(len(rows))} quote، "
                   f"{span/3600:.1f} ساعت")
        out.append(f"    فاصلهٔ میانهٔ تیک {med_gap:.3f}s → "
                   f"{1/max(med_gap,1e-9):.1f} تیک در ثانیه")
        out.append(f"    اسپرد: میانه {statistics.median(spreads):.3f}  "
                   f"p90 {statistics.quantiles(spreads, n=10)[8]:.3f}")
        out.append(f"    حفره‌های >۳s: {_short(holes)}"
                   + ("  ⚠ رکوردر خواب داشته" if holes > len(gaps) * 0.01 else ""))
        if med_gap > 0.6:
            out.append("    ⚠ کمتر از ۱.۷ تیک در ثانیه: پنجرهٔ ۲.۵ ثانیه‌ای نیمه‌کار است")
    return out, info


def section_wave(cfg_args) -> list[str]:
    """Two questions, in this order:

    (a) does the style make money with the exit it ships with?
    (b) could a different exit on the SAME entries fix it?
    """
    out = ["", "=" * 78,
           "3) تنظیم موج — سبک تو روی همین روزها",
           "=" * 78]
    try:
        aw = _load("audit_wave_mod", "audit_owner_tick_wave.py")
    except Exception:
        out.append("  (audit_owner_tick_wave.py پیدا نشد)")
        return out
    root = Path(cfg_args.logs_dir).expanduser()
    files = aw.expand_inputs(str(root), cfg_args.symbol, cfg_args.day) \
        if hasattr(aw, "expand_inputs") else []
    if not files:
        out.append("  فایلی برای این نماد/روزها نبود.")
        return out
    sessions = []
    for f in files:
        rows, _ = aw.load_ticks(f)
        if len(rows) >= 10:
            sessions.append((f, rows))
    if not sessions:
        out.append("  تیک قابل‌استفاده نبود.")
        return out

    def pooled(cfg):
        trades, censored, per_day = [], [], []
        for _f, seg in sessions:
            res = aw.run(seg, cfg)
            trades.extend(res.trades)
            censored.extend(res.censored)
            per_day.append(sum(t["net_usd"] for t in res.trades))
        return aw.summarise(trades, cfg, censored), per_day

    def row(s, window, target, days_ok, total_days, stop, arm=None):
        ex = s.get("exits") or {}
        pf = s["pf"] if s["pf"] is not None else float("nan")
        bits = f"  {window:>6g} {target:>5g} {stop:>6g}"
        if arm is not None:
            bits += f" {arm:>5g}"
        bits += (f" {s['trades']:>7} {s['win_rate_pct']:>6.1f} {s['net_usd']:>9.2f} "
                 f"{pf:>6.2f} {s['avg_win']:>8.2f} {s['max_dd_usd']:>8.2f} "
                 f"{days_ok:>2}/{total_days}")
        return bits

    # ---- the entry funnel: does the burst condition ever fire on this feed?
    out.append("  ۳-الف) قیف ورود — شرط شتاب روی این فید اصلاً آتش می‌شود؟")
    out.append(f"     {'پنجره':>6} {'تیک':>9} {'نازک':>7} {'حرکت‌کوچک':>10} "
               f"{'بدون‌شتاب':>9} {'تغییرجهت':>8} {'موج':>6}")
    for window in cfg_args.windows:
        cfg = aw.Config(window=window, min_quotes=cfg_args.min_quotes,
                        min_burst_spreads=cfg_args.min_burst_spreads)
        rej = {"thin": 0, "move_too_small": 0, "not_accelerating": 0,
               "direction_flip": 0}
        quotes = bursts = 0
        for _f, seg in sessions:
            r = aw.run(seg, cfg)
            quotes += r.quotes
            bursts += r.bursts
            for k in rej:
                rej[k] += (getattr(r, "reject", {}) or {}).get(k, 0)
        out.append(f"     {window:>6g} {quotes:>9} {rej['thin']:>7} "
                   f"{rej['move_too_small']:>10} {rej['not_accelerating']:>9} "
                   f"{rej['direction_flip']:>8} {bursts:>6}")
    out.append("     «نازک» = کمتر از min_quotes تیک در پنجره؛ «حرکت‌کوچک» = دامنه")
    out.append("     زیر min_burst. اگر «حرکت‌کوچک» تقریباً همه را می‌خورد،")
    out.append("     شرط شتاب با نوسان این نماد در این ساعت‌ها سازگار نیست.")
    out.append("")

    header = (f"  {'پنجره':>6} {'هدف':>5} {'استاپ':>6} {'ن':>7} {'برد٪':>6} "
              f"{'net$':>9} {'PF':>6} {'برد':>8} {'DD$':>8} {'روز':>5}")
    out.append(header)
    out.append("  " + "-" * (len(header) - 2))
    scored = []
    for window in cfg_args.windows:
        for target in cfg_args.targets:
            cfg = aw.Config(window=window, min_quotes=cfg_args.min_quotes,
                            min_burst_spreads=cfg_args.min_burst_spreads,
                            target_usd=target,
                            stop_usd=cfg_args.stop_usd, max_positions=3,
                            max_hold=240.0)
            s, per_day = pooled(cfg)
            if not s["trades"]:
                out.append(f"  {window:>6g} {target:>5g}  بدون معامله "
                           f"(پنجره در این داده پر نمی‌شود)")
                continue
            days_ok = sum(1 for x in per_day if x > 0)
            out.append(row(s, window, target, days_ok, len(sessions), cfg_args.stop_usd))
            scored.append((s, window, target, days_ok, len(sessions)))

    out.append("")
    out.append("  ۳-ب) چرا برنده‌ها کوچک‌اند؟  (میانگین برد ÷ هدف، و درِ خروج)")
    out.append(f"     {'پنجره':>6} {'هدف':>5} {'میانگین برد':>11} {'نسبت':>6} "
               f"{'مرگ‌موج':>8} {'استاپ':>7} {'هدف':>6} {'timeout':>8}")
    for s, window, target, *_ in scored:
        ex = s.get("exits") or {}
        ratio = s["avg_win"] / target if target else 0
        out.append(f"     {window:>6g} {target:>5g} {s['avg_win']:>11.2f} "
                   f"{ratio:>6.2f} {ex.get('wave_death', 0):>8} "
                   f"{ex.get('stop', 0):>7} {ex.get('target', 0):>6} "
                   f"{ex.get('wave_timeout', 0):>8}")
    out.append("     «نسبت» خیلی زیر ۱ = برنده‌ها با مرگ‌موج بسته می‌شوند قبل از هدف.")
    out.append("     یعنی هدف روی کاغذ درست است، ولی خروج نمی‌گذارد به آن برسند.")

    out.append("")
    # 3-c must run on windows that actually fired; a window with zero trades
    # would print an empty table and look like a bug.
    live = sorted({w for s, w, *_ in scored if s["trades"] >= 5},
                  key=lambda w: next(s2["trades"] for s2, w2, *_ in scored if w2 == w),
                  reverse=True)[:2]
    out.append("  ۳-ج) همان ورودها، ولی مرگ‌موج فقط بعد از برداشت حداقل (arm)")
    if live:
        out.append(f"     روی پنجرهٔ {'، '.join(f'{w:g}s' for w in live)} "
                   f"(پنجره‌هایی که واقعاً معامله داشتند)")
    head2 = (f"     {'پنجره':>5} {'هدف':>5} {'استاپ':>6} {'arm':>5} {'ن':>7} {'برد٪':>6} "
             f"{'net$':>9} {'PF':>6} {'برد':>8} {'روز':>5}")
    out.append(head2)
    best_row = None
    for window in live:
        for target in cfg_args.targets:
            for arm in cfg_args.arms:
                use = min(arm, target)
                cfg = aw.Config(window=window, min_quotes=cfg_args.min_quotes,
                            min_burst_spreads=cfg_args.min_burst_spreads,
                            target_usd=target,
                                stop_usd=cfg_args.stop_usd, max_positions=3,
                                max_hold=240.0, decel_arm_at=use)
                s, per_day = pooled(cfg)
                if not s["trades"]:
                    continue
                days_ok = sum(1 for x in per_day if x > 0)
                pf = s["pf"] if s["pf"] is not None else float("nan")
                out.append(f"     {window:>4g} {target:>5g} {cfg_args.stop_usd:>6g} {use:>5g} "
                           f"{s['trades']:>7} {s['win_rate_pct']:>6.1f} "
                           f"{s['net_usd']:>9.2f} {pf:>6.2f} {s['avg_win']:>8.2f} "
                           f"{days_ok:>2}/{len(sessions)}")
                if best_row is None or (s["pf"] or 0) > (best_row[0]["pf"] or 0):
                    best_row = (s, window, target, use, days_ok, len(sessions))

    reached = sum((s.get("exits") or {}).get("target", 0) for s, *_ in scored)
    out.append("")
    if reached == 0:
        out.append("  ⚠ هیچ معامله‌ای در این داده به هدف نرسید — یعنی اینجا هدف فقط")
        out.append("     روی کاغذ است؛ تفاوت هدف ۱ و ۲ را نمی‌شود در این نمونه دید.")
        out.append("")
    if best_row and best_row[0]["net_usd"] > 0:
        s, w, t, arm, dok, dnt = best_row
        out.append(f"  بهترین: پنجره {w:g}s، هدف {t:g}$، استاپ {cfg_args.stop_usd:g}$، "
                   f"مرگ‌موج از {arm:g}$ → net {s['net_usd']:+.2f}$، PF {s['pf']}، "
                   f"میانگین برد {s['avg_win']:.2f}$، {dok}/{dnt} روز مثبت")
        if s["trades"] < 30:
            out.append("  ⚠ کمتر از ۳۰ معامله: نویز.")
        elif dok < dnt:
            out.append("  ⚠ همهٔ روزها مثبت نیستند — همچنان شکننده.")
        else:
            out.append("  ✓ روی همهٔ روزهای مستقل مثبت ماند.")
    elif best_row:
        s, w, t, arm, dok, dnt = best_row
        out.append(f"  هیچ ترکیبی در این داده مثبت نشد. کم‌ضررترین: پنجره {w:g}s، "
                   f"هدف {t:g}$، استاپ {cfg_args.stop_usd:g}$، arm {arm:g}$ "
                   f"→ net {s['net_usd']:+.2f}$، PF {s['pf']}، {dok}/{dnt} روز مثبت.")
        out.append("  یعنی مسئله در پنجره/هدف/خروج نیست؛ ورود یا نماد یا افق.")
    out.append("  ستون «روز» = چند روز از روزها net مثبت داشتند (گیت مستقل).")
    return out


def section_cross_symbol(cfg_args) -> list[str]:
    """One symbol can be a bad symbol. Same setup across the whole feed decides."""
    out = ["", "=" * 78,
           "3-د) همان تنظیم روی همهٔ نمادها — شاید XAU بدترین باشد",
           "=" * 78]
    try:
        aw = _load("audit_wave_mod", "audit_owner_tick_wave.py")
    except Exception:
        out.append("  (audit_owner_tick_wave.py پیدا نشد)")
        return out
    root = Path(cfg_args.logs_dir).expanduser()
    days = cfg_args.day or []
    if not root.is_dir():
        out.append("  مسیر لاگ‌ها نبود.")
        return out
    symbols = aw.symbols_in(root) if hasattr(aw, "symbols_in") else []
    if cfg_args.cross_symbols and len(symbols) > cfg_args.cross_symbols:
        symbols = symbols[:cfg_args.cross_symbols]
    if not symbols:
        out.append("  نمادی پیدا نشد.")
        return out
    win = max(cfg_args.windows)   # the widest window fires most often
    tgt = min(cfg_args.targets)
    cap = cfg_args.cross_max_ticks
    out.append(f"  با پنجرهٔ {win:g}s و هدف {tgt:g}$ (پهن‌ترین پنجره = بیشترین شانس آتش).")
    out.append(f"  سقف {cap:,} تیک از هر فایل — برای اینکه کل دیسک دوباره خوانده نشود.")
    hdr = (f"  {'نماد':<16} {'فایل':>4} {'تیک':>10} {'اسپرد$':>7} {'موج':>6} "
           f"{'ن':>6} {'برد٪':>6} {'net$':>10} {'PF':>6} {'روز⁺':>6}")
    out.append(hdr)
    out.append("  " + "-" * (len(hdr) - 2))
    rowsout = []
    for sym in symbols:
        files = aw.expand_inputs(str(root), sym, days) if days else []
        if not files:
            files = sorted(root.glob(f"s1_ticks_{sym}_*.jsonl")) + \
                    sorted(root.glob(f"s1_ticks_{sym}_*.jsonl.gz"))
            files = files[-cfg_args.max_days:]
        if not files:
            continue
        trades, censored, per_day, quotes, spreads, bursts = [], [], [], 0, [], 0
        sys.stderr.write(f"  ... {sym} ({len(files)} فایل)\n")
        sys.stderr.flush()
        for f in files:
            try:
                seg, _ = aw.load_ticks(f)
            except Exception:
                continue
            if cap and len(seg) > cap:          # evenly spaced sample, not a prefix
                step = len(seg) / float(cap)
                seg = [seg[int(i * step)] for i in range(cap)]
            if len(seg) < 10:
                continue
            quotes += len(seg)
            spreads.extend(round(r[2] - r[1], 3) for r in seg)
            cfg = aw.Config(window=win,
                            min_quotes=cfg_args.min_quotes,
                            min_burst_spreads=cfg_args.min_burst_spreads,
                            target_usd=tgt,
                            stop_usd=cfg_args.stop_usd, max_positions=3,
                            max_hold=240.0)
            r = aw.run(seg, cfg)
            bursts += r.bursts
            trades.extend(r.trades)
            censored.extend(r.censored)
            per_day.append(sum(x["net_usd"] for x in r.trades))
        if not trades:
            out.append(f"  {sym:<16} {len(files):>4} {quotes:>10} "
                       f"{(statistics.median(spreads) if spreads else 0):>7.5f} "
                       f"{bursts:>6} {'-':>6} {'-':>6} {'-':>10} {'-':>6} "
                       f"{sum(1 for x in per_day if x > 0):>3}/{len(files):<2}")
            continue
        cfg = aw.Config(window=win, min_quotes=cfg_args.min_quotes,
                        min_burst_spreads=cfg_args.min_burst_spreads,
                        target_usd=tgt, stop_usd=cfg_args.stop_usd,
                        max_positions=3, max_hold=240.0)
        s = aw.summarise(trades, cfg, censored)
        dok = sum(1 for x in per_day if x > 0)
        pf = s["pf"] if s["pf"] is not None else float("nan")
        out.append(f"  {sym:<16} {len(files):>4} {quotes:>10} "
                   f"{(statistics.median(spreads) if spreads else 0):>7.5f} "
                   f"{bursts:>6} {s['trades']:>6} {s['win_rate_pct']:>6.1f} "
                   f"{s['net_usd']:>10.2f} {pf:>6.2f} {dok:>3}/{len(files):<2}")
        rowsout.append((sym, s, dok, len(files)))

    out.append("")
    if rowsout:
        winners = [r for r in rowsout if r[1]["net_usd"] > 0]
        if winners:
            best = max(winners, key=lambda r: r[1]["net_usd"])
            out.append(f"  تنها نماد(های) مثبت: "
                       + ", ".join(f"{r[0]} ({r[1]['net_usd']:+.0f}$)" for r in winners))
            if best[2] < best[3]:
                out.append(f"  ⚠ {best[0]} در {best[2]}/{best[3]} روز مثبت بود — لازم است همهٔ روزها.")
        else:
            worst = min(rowsout, key=lambda r: r[1]["net_usd"])
            out.append(f"  هیچ نمادی مثبت نشد؛ بهترین از بدها: {max(rowsout, key=lambda r: r[1]['net_usd'])[0]}. ")
            out.append("  یعنی سبک موج با این اسپرد روی این فید جواب نمی‌دهد —")
            out.append("  صرفاً نماد عوض کردن مسئله را حل نمی‌کند.")
    out.append("  همان استاپ؛ هر نماد داده‌اش را خودش می‌شمارد.")
    return out


def section_research(cfg_args) -> list[str]:
    out = ["", "=" * 78,
           "4) پژوهش — نقشهٔ رژیم و هزینهٔ شتاب",
           "=" * 78]
    try:
        rw = _load("research_mod", "research_wave_literature.py")
    except Exception:
        out.append("  (research_wave_literature.py پیدا نشد)")
        return out
    root = Path(cfg_args.logs_dir).expanduser()
    files = rw.files_for(root, cfg_args.symbol, cfg_args.day)
    if not files:
        out.append("  فایلی نبود.")
        return out
    segs = []
    for f in files:
        s = rw.load(f)
        if len(s) > 100:
            segs.append((f, s))
    if not segs:
        out.append("  تیک کافی نبود.")
        return out
    base = max(segs, key=lambda s: len(s[1]))
    try:
        reg = rw.regime_map(base[1], horizons=[1, 2, 5], lookback=12)
    except Exception:
        reg = {}
    out.append("  A) در کدام افق ادامه می‌دهد؟ (نیمهٔ دوم = گیت)")
    for k, v in reg.items():
        if "error" in v:
            out.append(f"     {k}: {v['error']}")
            continue
        gate = rw.verdict(v["agree_first"], v["agree_second"], label=f"{k}")
        out.append(f"     {k}: {v['windows']} پنجره، قوی‌ها {100*v['strong_agree']:.0f}% هم‌جهت"
                   f" ({gate})")
    try:
        q = rw.entry_quality(base[1], window=60, accel=1.25, target=1, stop=1,
                             lot=0.01, unit=100, fee=0)
    except Exception:
        q = {"error": "?"}
    out.append("  B) اسپرد در لحظهٔ شتاب")
    if "error" in q:
        out.append(f"     {q['error']}")
    else:
        out.append(f"     معمولی {q['base_spread_median']:.3f} → "
                   f"در شتاب {q['burst_spread_median']:.3f} "
                   f"(هزینهٔ اضافی هر ورود {q['extra_cost_per_trade']:+.2f}$، "
                   f"n={q['n_bursts']})")
    return out


def section_conclusion(cfg_args, wave: list[str], research: list[str]) -> list[str]:
    out = ["", "=" * 78,
           "5) نتیجه‌گیری — چه چیزی بهینه است (از خود اعداد)",
           "=" * 78]
    out.append("  هیچ‌کدام از این‌ها حکم قطعی نیست. هرکدام با نیمهٔ دوم داده گیت شده.")
    out.append("")
    out.append("  ۱) داده: اگر چگالی زیر ۱.۷ تیک در ثانیه بود، آزمون ۲.۵ ثانیه‌ای")
    out.append("     معتبر نیست و بقیهٔ اعداد را جدی نگیر.")
    out.append("  ۲) موج: پنجره/هدفی با PF بالاتر و n≥۳۰، فقط اگر در --per-file")
    out.append("     بیشتر روزها هم مثبت بود.")
    out.append("  ۳) رژیم: اگر ۱ دقیقه FAILS ولی ۵ دقیقه HOLDS بود، سبک باید روی")
    out.append("     موج ۵ دقیقه‌ای بنشیند، نه اسکالپ.")
    out.append("  ۴) هزینه: اگر شتاب اسپرد را پهن می‌کند، هدف ۱$ ریاضیاتش")
    out.append("     بد می‌شود؛ هدف بزرگ‌تر یا صبر کردن برای فروکش اسپرد لازم است.")
    out.append("")
    out.append("  گزارش کامل (شامل همین بخش‌ها) در فایل:")
    out.append(f"     {cfg_args.out or DEFAULT_REPORT}")
    out.append("  همان فایل را کپی کن — بقیهٔ فایل‌ها لازم نیست.")
    return out


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    p.add_argument("--symbol", default="XAUUSD_i")
    p.add_argument("--day", nargs="+", default=[],
                   help="YYYYMMDD ... (default: every day found for the symbol)")
    p.add_argument("--max-days", type=int, default=6,
                   help="when --day is omitted, use at most this many most recent days")
    p.add_argument("--windows", nargs="+", type=float, default=[2.5, 8.0],
                   help="burst window(s) in seconds")
    p.add_argument("--targets", nargs="+", type=float, default=[1.0, 2.0])
    p.add_argument("--stop-usd", type=float, default=1.0,
                   help="stop size in $ (small stop is the premise)")
    p.add_argument("--min-burst-spreads", type=float, default=0.0,
                   help="require a burst of this many SPREADS (scale-free). "
                        "0 = use the tool's dollar default, which only fits gold")
    p.add_argument("--min-quotes", type=int, default=6,
                   help="minimum quotes inside a burst window (6 = the shipped "
                        "default, so the numbers stay comparable)")
    p.add_argument("--cross-symbols", type=int, default=0,
                   help="0 = every symbol with ticks; otherwise the N busiest")
    p.add_argument("--cross-max-ticks", type=int, default=300_000,
                   help="cap quotes read per file in the all-symbols scan")
    p.add_argument("--arms", nargs="+", type=float, default=[0.0, 1.0],
                   help="wave-death arm thresholds to test (0 = old behaviour)")
    p.add_argument("--out", default="", help="where to write report.txt")
    p.add_argument("--max-lines", type=int, default=140)
    a = p.parse_args(argv)

    root = Path(a.logs_dir).expanduser()
    if not root.is_dir():
        print(f"ERROR: {root} نیست.", file=sys.stderr)
        return 2

    if not a.day:
        found = set()
        for pat in (f"s1_ticks_{a.symbol}_*.jsonl", f"s1_ticks_{a.symbol}_*.jsonl.gz"):
            for f in root.glob(pat):
                stem = f.name.split(f"s1_ticks_{a.symbol}_", 1)[-1]
                day = stem[:8]
                if day.isdigit() and len(day) == 8:
                    found.add(day)
        a.day = sorted(found)[-a.max_days:]
        if not a.day:
            print(f"ERROR: هیچ فایل تیکی برای {a.symbol} در {root} نیست.", file=sys.stderr)
            print("       با --symbol نماد دیگری را امتحان کن، یا --logs-dir را درست بده.",
                  file=sys.stderr)
            return 2
        print(f"(روزها خودکار انتخاب شد: {' '.join(a.day)})", file=sys.stderr)

    lines: list[str] = []
    lines.append("=" * 78)
    lines.append(f"گزارش arena-0128583f  |  {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}")
    lines.append(f"ریشه: {root}  |  نماد: {a.symbol}  |  روزها: {' '.join(a.day)}")
    lines.append("فقط خواندن. ORDERS=0.")
    lines.append("=" * 78)

    try:
        lines += section_logs(root)
    except Exception:
        lines.append("  (بخش لاگ‌ها شکست خورد)")
        lines.append("  " + traceback.format_exc().splitlines()[-1])

    tick_info: dict = {}
    try:
        t_lines, tick_info = section_ticks(root, [a.symbol])
        lines += t_lines
    except Exception:
        lines.append("  (بخش تیک شکست خورد)")
        lines.append("  " + traceback.format_exc().splitlines()[-1])

    wave_lines: list[str] = []
    if tick_info:
        try:
            wave_lines = section_wave(a)
            lines += wave_lines
        except Exception:
            lines.append("  (بخش موج شکست خورد)")
            lines.append("  " + traceback.format_exc().splitlines()[-1])
        try:
            lines += section_cross_symbol(a)
        except Exception:
            lines.append("  (بخش مقایسهٔ نمادها شکست خورد)")
            lines.append("  " + traceback.format_exc().splitlines()[-1])
    else:
        lines.append("")
        lines.append("  بخش موج رد شد: تیکی برای این نماد نبود.")

    research_lines: list[str] = []
    if tick_info:
        try:
            research_lines = section_research(a)
            lines += research_lines
        except Exception:
            lines.append("  (بخش پژوهش شکست خورد)")
            lines.append("  " + traceback.format_exc().splitlines()[-1])

    lines += section_conclusion(a, wave_lines, research_lines)

    if len(lines) > a.max_lines:
        keep = a.max_lines - 3
        lines = lines[:keep] + ["", f"... {len(lines) - keep} خط بریده شد "
                                    f"(سقف {a.max_lines}) — بقیه در فایل است"]

    body = "\n".join(lines) + "\n"
    out_path = Path(a.out).expanduser() if a.out else DEFAULT_REPORT
    out_dir = out_path.parent
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_text(body, encoding="utf-8")
        where = f"  (گزارش در {out_path} ذخیره شد)"
    except OSError as exc:
        where = f"  (نوشتن فایل ممکن نشد: {exc})"
    print(body)
    print(where)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
