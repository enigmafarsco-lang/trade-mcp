#!/usr/bin/env python3
"""ticks_v3 — آمار موج روی **لاگ تیک خودتان**، با همان قرارداد فایل‌های ریپو.

چرا این فایل: کل تست‌های قبلی روی کندل M1 بود و نتیجه‌اش یک عدد ثابت داشت —
۵۷٪ موج قبل از بسته‌شدن کندل رفته است. برای گرفتن «چند ثانیه»ای که مالک توصیف
کرده (ورود گاو/خرس، خبر)، فقط تیک جواب می‌دهد. این هارنس همان تیک‌های ذخیره‌شده
روی دیسک را می‌خواند — بدون MT5، بدون شبکه، بدون سفارش. ORDERS=0.

قرارداد فایل (همان که بقیه‌ی شاخه‌ها استفاده می‌کنند):

    ~/trade-mcp-live/logs/s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl[.gz]

    {"ts": 1764691200.123, "bid": 3712.45, "ask": 3712.75}
    کلیدهای کوتاه t/b/a هم پذیرفته می‌شوند.

سه کاری که می‌کند:

  scan   — برای پنجره‌های ۵/۱۰/۱۵/۳۰/۶۰ ثانیه: بعد از یک «جرقه» (حرکت ≥ k×σ
           در آن پنجره) میانگین حرکت آینده چقدر است، و آیا از اسپرد بیشتر است؟
           این همان سؤالی است که M1 نمی‌توانست جواب بدهد.
  bursts — موج‌های تیکی: شروع/قله/پایان روی تیک، با اندازه و مدتی که واقعاً
           طول کشیدند (نه دقیقه‌ای که گرد شده).
  plan   — بدون اجرا، فقط می‌گوید کدام فایل‌ها پیدا شدند و چند تیک دارند؛
           «صفر نتیجه چون فایل نبود» بزرگ‌ترین دروغ یک ممیزی است.

اجرا (روی همان کامپیوتری که لاگ‌ها را دارد):
    python3 research/waves_audit/ticks_v3.py plan   --logs-dir ~/trade-mcp-live/logs
    python3 research/waves_audit/ticks_v3.py scan   --logs-dir ~/trade-mcp-live/logs \\
            --symbol XAUUSD_i --day 2026-12-02
    python3 research/waves_audit/ticks_v3.py scan   --logs-dir ~/trade-mcp-live/logs \\
            --symbol XAUUSD_i --days 2026-11-28:2026-12-02 --json /tmp/scan.json
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

TICK_RE = re.compile(r"^s1_ticks_(?P<sym>.+?)_(?P<day>\d{8})\.jsonl(?:\.gz)?$")


# ═══════════════════════════ ۱) کشف و بارگذاری ═══════════════════════════

def _open(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("r", encoding="utf-8", errors="replace")


def discover(logs_dir: Path) -> dict[str, list[tuple[str, Path]]]:
    """{symbol: [(day, path), ...]} از نام فایل — بدون باز کردن هیچ فایلی."""
    out: dict[str, list[tuple[str, Path]]] = {}
    root = Path(logs_dir).expanduser()
    if not root.is_dir():
        return out
    for p in sorted(root.glob("s1_ticks_*.jsonl*")):
        m = TICK_RE.match(p.name)
        if not m or p.stat().st_size == 0:
            continue
        out.setdefault(m.group("sym"), []).append((m.group("day"), p))
    for v in out.values():
        v.sort()
    return out


def load_ticks(path: Path, start: float = -math.inf, end: float = math.inf) -> tuple[list, dict]:
    """[(ts, bid, ask)] + آمار کیفیت. خط نیمه‌نوشته هرگز خوانده نمی‌شود."""
    rows: list[tuple[float, float, float]] = []
    meta = {"file": path.name, "lines": 0, "skipped": 0, "frozen": 0, "sorted": True}
    last = None
    with _open(path) as fh:
        for line in fh:
            if not line.endswith("\n"):
                meta["skipped"] += 1
                break
            meta["lines"] += 1
            try:
                r = json.loads(line)
                ts = float(r.get("ts", r.get("t")))
                bid = float(r.get("bid", r.get("b")))
                ask = float(r.get("ask", r.get("a")))
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                meta["skipped"] += 1
                continue
            if not all(map(math.isfinite, (ts, bid, ask))):
                meta["skipped"] += 1
                continue
            if ts <= 0 or bid <= 0 or ask <= 0 or ask < bid:
                meta["skipped"] += 1
                continue
            if last is not None and bid == last[0] and ask == last[1]:
                meta["frozen"] += 1
            last = (bid, ask)
            if ts < start or ts > end:
                continue
            rows.append((ts, bid, ask))
    for a, b in zip(rows, rows[1:]):
        if b[0] < a[0]:
            meta["sorted"] = False
            break
    if not meta["sorted"]:
        rows.sort(key=lambda x: x[0])
    return rows, meta


# ═══════════════════════════ ۲) scan — آیا در ثانیه‌ها لبه هست؟ ═══════════════════════════

def _epochs(ticks: list, start: float, end: float) -> list[float]:
    return [t[0] for t in ticks]


def forward_stats(ticks: list, windows=(5, 10, 15, 30, 60), k_sigma=3.0,
                  hold_mult=2, min_ticks=30) -> list[dict]:
    """برای هر پنجره: «جرقه» را تعریف کن و بازده آینده را اندازه بگیر.

    جرقه = حرکت میانه در پنجره‌ی `w` ثانیه که از `k_sigma × σ` چند برابر رد شود،
    که σ از توزیع همان پنجره در کل روز گرفته می‌شود (علّی، فقط گذشته).

    خروجی برای هر پنجره:
      n          تعداد جرقه
      cost_s     اسپرد همان لحظه (نیم‌اسپرد رفت + برگشت)
      gross      میانگین حرکت در جهت جرقه تا `hold = hold_mult × w`
      net        gross − هزینه‌ی کامل
      t          آماره‌ی t (اگر |t|<2 یعنی از نویز جدا نیست)
    """
    if len(ticks) < min_ticks:
        return []
    ts = [t[0] for t in ticks]
    mids = [(t[1] + t[2]) * 0.5 for t in ticks]
    spreads = [t[2] - t[1] for t in ticks]
    out = []
    for w in windows:
        hold = w * hold_mult
        moves: list[float] = []
        spread_at: list[float] = []
        fwd: list[float] = []
        # دو اشاره‌گر یکنوا
        j = 0
        for i in range(len(ts)):
            if j <= i:
                j = i + 1
            while j < len(ts) and ts[j] - ts[i] < w:
                j += 1
            if j >= len(ts):
                break
            moves.append(mids[j] - mids[i])
            spread_at.append(spreads[i])
            if j + 1 < len(ts) and ts[j] - ts[i] < w * 3:
                # آینده از لحظه‌ی اتمام پنجره (ورود در t+w)
                kk = j
                while kk < len(ts) and ts[kk] - ts[j] < hold:
                    kk += 1
                if kk < len(ts) and ts[kk] - ts[j] < hold * 3:
                    fwd.append((ts[j], mids[kk] - mids[j]))
        if len(moves) < min_ticks:
            continue
        sd = statistics.pstdev(moves)
        if sd <= 0:
            continue
        thr = k_sigma * sd
        fwd_by_ts = dict(fwd)
        fwd_ts_sorted = sorted(fwd_by_ts)
        if not fwd_ts_sorted:
            continue
        import bisect
        vals = []
        costs = []
        for idx, mv in enumerate(moves):
            if abs(mv) < thr:
                continue
            # زمان ورود = ts[idx] + w ، تقریب با نزدیک‌ترین تیک آینده
            entry_ts = ts[idx] + w
            pos = bisect.bisect_left(fwd_ts_sorted, entry_ts)
            if pos >= len(fwd_ts_sorted):
                continue
            got = fwd_by_ts[fwd_ts_sorted[pos]]
            side = 1 if mv > 0 else -1
            vals.append(side * got)
            costs.append(spread_at[idx] if idx < len(spread_at) else 0.2)
        if len(vals) < 20:
            continue
        mean = statistics.mean(vals)
        cost = statistics.mean(costs)
        sdv = statistics.pstdev(vals) if len(vals) > 1 else 0.0
        out.append({
            "window_s": w, "hold_s": hold, "n": len(vals),
            "gross": round(mean, 4), "cost": round(cost, 4),
            "net": round(mean - cost, 4),
            "t": round(mean / (sdv / math.sqrt(len(vals))), 2) if sdv else 0.0,
            "hit_pct": round(100.0 * sum(1 for v in vals if v > 0) / len(vals), 1),
            "thr_$": round(thr, 3), "sd_$": round(sd, 3),
        })
    return out


def detect_tick_waves(ticks: list, w=15, k_sigma=3.0, giveback=0.382,
                      max_dur=600.0) -> list[dict]:
    """موج روی تیک با همان تعریف شروع/پایان کندلی، ولی در ثانیه.

    شروع: حرکت `w` ثانیه‌ای از k×σ رد شود (جهت از خود حرکت).
    پایان: برگشت `giveback` از قله، یا `max_dur`.
    """
    if len(ticks) < 50:
        return []
    ts = [t[0] for t in ticks]
    mids = [(t[1] + t[2]) * 0.5 for t in ticks]
    moves = []
    j = 0
    for i in range(len(ts)):
        if j <= i:
            j = i + 1
        while j < len(ts) and ts[j] - ts[i] < w:
            j += 1
        if j >= len(ts):
            break
        moves.append(mids[j] - mids[i])
    if len(moves) < 30:
        return []
    sd = statistics.pstdev(moves)
    thr = k_sigma * sd
    waves = []
    i = 0
    while i < len(ts) - 1:
        mv = mids[min(i + 1, len(ts) - 1)] - mids[i]
        # جرقه‌ی اول که از آستانه رد شود
        if abs(mv) < thr:
            i += 1
            continue
        side = 1 if mv > 0 else -1
        origin = mids[i]
        t0 = ts[i]
        peak = mids[i]
        j = i
        end_px, reason = None, "eof"
        while j < len(ts):
            if side > 0:
                peak = max(peak, mids[j])
            else:
                peak = min(peak, mids[j])
            size = abs(peak - origin)
            if size > 0:
                retr = (peak - mids[j]) if side > 0 else (mids[j] - peak)
                if retr >= giveback * size:
                    end_px, reason = mids[j], "giveback"
                    break
            if ts[j] - t0 >= max_dur:
                end_px, reason = mids[j], "timeout"
                break
            j += 1
        if end_px is None:
            end_px = mids[-1]
        size = abs(peak - origin)
        if size >= thr:
            waves.append({
                "start_ts": t0, "origin": round(origin, 3), "side": side,
                "peak": round(peak, 3), "size": round(size, 3),
                "end_ts": ts[min(j, len(ts) - 1)],
                "dur": round(ts[min(j, len(ts) - 1)] - t0, 1),
                "reason": reason,
                "hour": datetime.fromtimestamp(t0, tz=timezone.utc).hour,
            })
        i = max(i + 1, j)
    return waves


# ═══════════════════════════ ۳) CLI ═══════════════════════════

def _resolve(logs_dir: str, symbol: str | None, days: str | None) -> list[Path]:
    found = discover(Path(logs_dir))
    if not found:
        return []
    files: list[Path] = []
    if symbol:
        if symbol not in found:
            print(f"  ⚠ symbol {symbol!r} not found. available: {', '.join(found)}")
            return []
        items = found[symbol]
    else:
        items = [x for v in found.values() for x in v]
    if days:
        if ":" in days:
            a, b = days.split(":")
            da = a.replace("-", "")
            db = b.replace("-", "")
            items = [it for it in items if da <= it[0] <= db]
        else:
            d = days.replace("-", "")
            items = [it for it in items if it[0] == d]
    files = [p for _, p in items]
    return files


def cmd_plan(args) -> None:
    found = discover(Path(args.logs_dir))
    if not found:
        print(f"هیچ فایل s1_ticks_*.jsonl در {args.logs_dir} پیدا نشد.")
        print("مسیرهای شناخته‌شده در بقیه‌ی شاخه‌ها:")
        print("  ~/trade-mcp-live/logs/")
        print("  /media/joshua/SATA500/Trade/trade-mcp/logs/")
        raise SystemExit(2)
    print(f"{'symbol':14s} {'files':>5s} {'first day':>10s} {'last day':>10s} {'size MB':>8s}")
    for sym, items in sorted(found.items()):
        size = sum(p.stat().st_size for _, p in items) / 1e6
        print(f"{sym:14s} {len(items):5d} {items[0][0]:>10s} {items[-1][0]:>10s} {size:8.1f}")
    print("\nبرای scan:")
    first = sorted(found)[0]
    last = found[first][-1][0]
    print(f"  python3 {Path(__file__).name} scan --logs-dir {args.logs_dir} "
          f"--symbol {first} --days {last}")


def cmd_scan(args) -> None:
    files = _resolve(args.logs_dir, args.symbol, args.days)
    if not files:
        print("هیچ فایلی مطابق انتخاب پیدا نشد — نتیجه‌ی خالی یعنی «داده نبود»، نه «لبه نبود».")
        raise SystemExit(2)
    report = {"files": [], "scan": [], "waves": []}
    all_ticks: list = []
    for p in files:
        ticks, meta = load_ticks(p)
        report["files"].append({**meta, "ticks": len(ticks)})
        print(f"{p.name}: {meta['lines']:,} خط · {len(ticks):,} تیک · "
              f"رد‌شده {meta['skipped']} · تکراری/فریز {meta['frozen']:,}")
        all_ticks.extend(ticks)
    if not all_ticks:
        print("هیچ تیک معتبری خوانده نشد.")
        raise SystemExit(2)
    all_ticks.sort(key=lambda x: x[0])
    span = all_ticks[-1][0] - all_ticks[0][0]
    gaps = [b[0] - a[0] for a, b in zip(all_ticks, all_ticks[1:])]
    print(f"\nمجموع {len(all_ticks):,} تیک · بازه {span/3600:.1f} ساعت · "
          f"میانه فاصله {statistics.median(gaps):.2f}s · حداکثر {max(gaps):.1f}s")
    if statistics.median(gaps) > args.max_median_gap:
        print(f"  ⚠ میانه‌ی فاصله بالای {args.max_median_gap}s — ضبط‌کننده کند بوده، "
              f"نتیجه‌اش برای پنجره‌های ۵–۱۵ ثانیه قابل اعتماد نیست.")

    if args.mode in ("scan", "both"):
        rows = forward_stats(all_ticks, k_sigma=args.k)
        report["scan"] = rows
        print(f"\n{'window':>7s} {'hold':>6s} {'n':>6s} {'sd':>7s} {'thr':>7s} "
              f"{'gross':>8s} {'cost':>7s} {'net':>8s} {'t':>6s} {'hit%':>6s}")
        for r in rows:
            print(f"{r['window_s']:6d}s {r['hold_s']:5d}s {r['n']:6d} {r['sd_$']:7.3f} "
                  f"{r['thr_$']:7.3f} {r['gross']:8.4f} {r['cost']:7.4f} {r['net']:8.4f} "
                  f"{r['t']:6.2f} {r['hit_pct']:6.1f}")
        print("\nقاعده: اگر net برای همه‌ی پنجره‌ها منفی بود، آستانه (--k) را بالا ببرید؛ "
              "اگر با آستانه‌ی بالا هم منفی ماند، در این دوره لبه‌ای نیست.")

    if args.mode in ("waves", "both"):
        waves = detect_tick_waves(all_ticks, w=args.wave_window, k_sigma=args.k)
        report["waves"] = waves[:2000]
        print(f"\nموج‌های تیکی (w={args.wave_window}s, k={args.k}): {len(waves)}")
        if waves:
            sizes = [w["size"] for w in waves]
            durs = [w["dur"] for w in waves]
            ups = sum(1 for w in waves if w["side"] > 0)
            print(f"  میانه اندازه ${statistics.median(sizes):.2f} · "
                  f"میانه مدت {statistics.median(durs):.1f}s · "
                  f"سهم صعودی {100*ups/len(waves):.0f}%")
            by_hour: dict[int, list[int]] = {}
            for w in waves:
                by_hour.setdefault(w["hour"], []).append(w["side"])
            print(f"  {'hour':>4s} {'n':>4s} {'up%':>5s}")
            for h in sorted(by_hour):
                v = by_hour[h]
                print(f"  {h:4d} {len(v):4d} {100*sum(1 for s in v if s>0)/len(v):5.0f}")

    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(f"\nنوشته شد: {args.json}")


def main() -> int:
    ap = argparse.ArgumentParser(description="tick-level wave scan on the repo's own s1_ticks logs")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="which tick files exist, how big, which days")
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    p.set_defaults(func=cmd_plan)

    s = sub.add_parser("scan", help="forward-return scan + tick waves inside each window")
    s.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    s.add_argument("--symbol", default="XAUUSD_i")
    s.add_argument("--days", default="", help="YYYY-MM-DD or YYYY-MM-DD:YYYY-MM-DD")
    s.add_argument("--k", type=float, default=3.0, help="spark threshold in sigma")
    s.add_argument("--wave-window", type=int, default=15, help="detection window, seconds")
    s.add_argument("--mode", choices=("scan", "waves", "both"), default="both")
    s.add_argument("--max-median-gap", type=float, default=2.0,
                   help="warn when median tick spacing is above this (seconds)")
    s.add_argument("--json", default="")
    s.set_defaults(func=cmd_scan)

    a = ap.parse_args()
    a.func(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
