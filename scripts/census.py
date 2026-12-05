#!/usr/bin/env python3
"""فهرست تمام لاگ‌ها روی این ماشین و اینکه هر کدام چه دارد.

    python3 ./scripts/census.py
    python3 ./scripts/census.py --quick          # نسخه‌ی سریع (فقط فایل‌های کوچک کامل)
    python3 ./scripts/census.py --dirs /media/joshua/SATA500/Trade/trade-mcp/logs

فقط می‌خواند. ORDERS=0.

پوشه‌های پیش‌فرض شامل دیسک قدیمی است، چون تاریخچه‌ی چندروزه آنجاست و
پوشه‌ی home فقط نشست جاری را دارد.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import time
from collections import Counter, defaultdict

HOME = pathlib.Path.home()

DEFAULT_DIRS = [
    HOME / "trade-mcp-live" / "logs",
    HOME / "trade-mcp-live" / "reports",
    HOME / "lat-audit" / "logs",
    HOME / "trade-mcp" / "logs",
    # تاریخچه‌ی چندروزه اینجاست
    pathlib.Path("/media/joshua/SATA500/Trade/trade-mcp/logs"),
    pathlib.Path("/media/joshua/SATA500/Trade/trade-mcp/reports"),
]

# الگو → (نام خوانا، چه دارد، چه اسکریپتی می‌خوانش)
KINDS = [
    (r"^s1_ticks_(?P<sym>.+)_(?P<day>\d{8})\.jsonl$", "تیک خام (S1)",
     "هر خط یک تیک: bid/ask/زمان/حجم", "ab_stop_atr_replay.py, ab_giveback_replay.py"),
    (r"^s2_ticks_.*\.jsonl$", "تیک خام (S2)", "همان، کانال دوم", "replay"),
    (r"^multi_symbol_aw_v5_trades\.jsonl$", "ژورنال معاملات چندنمادی",
     "هر خط یک معامله‌ی بسته‌شده",
     "stop_geometry_test.py, peak_anatomy.py, hour_anatomy.py"),
    (r"^.*_trades\.jsonl$", "ژورنال معاملات (دیگر)", "همان ساختار", "stop_geometry_test.py, peak_anatomy.py"),
    (r"^.*waves?\.jsonl$", "موج‌ها", "ورود/خروج لگ‌ها", "audit_multi_symbol_waves.py"),
    (r"^.*\.json$", "گزارش JSON", "خلاصه‌ی نشست — بازنویسی می‌شود", "—"),
    (r"^.*\.log$", "متن لاگ", "خروجی کنسول", "—"),
]

SAMPLE_BYTES = 400_000

# پوشه‌های موقت تست، نه لاگ. ۸۴۰ فایل «گزارش JSON» عمدتاً همین‌هاست.
JUNK = ("/tmp/pytest-of-", "/daytrade-preflight-", "/pytest-of-")
MAX_FULL_BYTES = 60_000_000   # بزرگ‌تر از این: فقط نمونه


def classify(name: str):
    for pat, label, what, who in KINDS:
        m = re.match(pat, name)
        if m:
            return label, what, who, m.groupdict()
    return "سایر", "?", "—", {}


def scan_file(p: pathlib.Path, quick: bool) -> dict:
    st = p.stat()
    info = {"path": str(p), "bytes": st.st_size, "mtime": st.st_mtime,
            "lines": 0, "sampled": False, "keys": Counter(), "symbols": Counter(),
            "days": set(), "bad": 0, "clean": 0, "trades": 0}
    if p.suffix not in (".jsonl", ".json", ".log", ".csv"):
        return info

    full = st.st_size <= MAX_FULL_BYTES and not quick
    try:
        if p.suffix == ".jsonl" and not full:
            # شمارش خط با بافر، بدون تجزیه‌ی همه‌ی ردیف‌ها
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    info["lines"] += chunk.count(b"\n")
            info["sampled"] = True
            with p.open(encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i >= 3000:
                        break
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(r, dict):
                        info["keys"].update(r.keys())
                        if r.get("symbol"):
                            info["symbols"][str(r["symbol"])] += 1
            return info

        with p.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                info["lines"] += 1
                line = line.strip()
                if not line or p.suffix != ".jsonl":
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    info["bad"] += 1
                    continue
                if not isinstance(r, dict):
                    continue
                info["keys"].update(r.keys())
                if r.get("symbol"):
                    info["symbols"][str(r["symbol"])] += 1
                info["trades"] += 1
                if r.get("stop_initial") is not None:
                    info["clean"] += 1
                d = r.get("date") or r.get("day")
                if isinstance(d, str) and len(d) >= 10:
                    info["days"].add(d[:10])
    except OSError:
        pass
    return info


def human(n: float) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024:
            return f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.1f}T"


def main() -> int:
    ap = argparse.ArgumentParser(description="فهرست لاگ‌ها و محتوایشان (ORDERS=0)")
    ap.add_argument("--dirs", nargs="*", type=pathlib.Path, default=None)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--junk", action="store_true", help="پوشه‌های تست را هم بشمار")
    args = ap.parse_args()

    dirs = [pathlib.Path(d).expanduser() for d in (args.dirs or DEFAULT_DIRS)]
    groups: dict[tuple, list[dict]] = defaultdict(list)
    missing, found_dirs = [], []
    junk_skipped = 0

    for d in dirs:
        if not d.is_dir():
            missing.append(str(d))
            continue
        found_dirs.append(str(d))
        for p in sorted(d.rglob("*")):
            try:
                if not p.is_file() or p.stat().st_size == 0:
                    continue
            except OSError:
                continue
            label, what, who, meta = classify(p.name)
            if label == "سایر" and not args.all:
                continue
            if any(j in str(p) for j in JUNK) and not args.junk:
                junk_skipped += 1
                continue
            groups[(label, what, who)].append({**scan_file(p, args.quick), "meta": meta})

    print("=" * 84)
    print("فهرست لاگ‌ها  —  چه روی این ماشین هست و هر کدام چه دارد")
    print("=" * 84)
    for d in found_dirs:
        print(f"  ✓ {d}")
    for d in missing:
        print(f"  ✗ نبود: {d}")

    total = 0
    for (label, what, who), files in sorted(groups.items(), key=lambda kv: -sum(f["bytes"] for f in kv[1])):
        size = sum(f["bytes"] for f in files)
        total += size
        last = max(f["mtime"] for f in files)
        print()
        print("-" * 84)
        print(f"  {label}   ({len(files)} فایل، {human(size)}, {sum(f['lines'] for f in files):,} خط)")
        print(f"  آخرین نوشتن: {time.strftime('%Y-%m-%d %H:%M', time.localtime(last))}")
        print(f"  چه دارد: {what}")
        print(f"  می‌خواندش: {who}")

        per_dir = Counter(str(f["path"]).rsplit("/", 1)[0] for f in files)
        for d, n in per_dir.most_common(4):
            print(f"    {n:5d} فایل  {d}")

        syms = Counter()
        for f in files:
            syms.update(f["symbols"])
        if syms:
            print(f"  نمادها: {', '.join(f'{s}({n})' for s, n in syms.most_common(6))}")
        keys = Counter()
        for f in files:
            keys.update(f["keys"])
        if keys:
            print(f"  کلیدها: {', '.join(k for k, _ in keys.most_common(8))}")

        trades = sum(f["trades"] for f in files)
        clean = sum(f["clean"] for f in files)
        is_journal = "ژورنال" in label
        if trades:
            print(f"  ردیف JSON: {trades:,}" + ("" if is_journal else " (نمونه)"))
        if is_journal:
            print(f"  با stop_initial: {clean:,} ({100.0*clean/max(trades,1):.2f}%)")
            # پوشش کلیدها: چند درصد ردیف‌ها این فیلد را دارند. فیلدی که
            # در ۱۰٪ ردیف‌ها هست، برای تحلیل کل آرشیو بی‌فایده است.
            need = ("atr_at_entry", "peak_favorable", "stop_initial",
                    "net_pnl_usd", "exit_reason", "hold_seconds")
            cov = [(k, keys.get(k, 0)) for k in need]
            if trades:
                parts = [f"{k} {100.0*n/max(trades,1):.0f}%" for k, n in cov if n]
                missing_k = [k for k, n in cov if not n]
                if parts:
                    print(f"  پوشش کلید: {', '.join(parts)}")
                if missing_k:
                    print(f"  غایب: {', '.join(missing_k)}")
        if any(f["sampled"] for f in files):
            print("  ⓘ بعضی فایل‌ها بزرگ‌اند؛ نماد/کلید از نمونه‌ی اول آمده، شمارش خط کامل است.")

        days = sorted({d for f in files for d in f["days"]})
        stems = sorted({m.get("day") for f in files for m in [f.get("meta") or {}] if m.get("day")})
        span = stems or days
        if span:
            print(f"  بازه: {span[0]} … {span[-1]}  ({len(span)} روز)")
        print("  نمونه:")
        for f in sorted(files, key=lambda x: -x["bytes"])[:3]:
            print(f"    {human(f['bytes']):>6s}  {f['path']}")
        print(f"  بزرگ‌ترین: {human(max(f['bytes'] for f in files))}")

    print()
    print("=" * 84)
    print(f"  جمع: {sum(len(v) for v in groups.values())} فایل، {human(total)}")
    if junk_skipped:
        print(f"  ({junk_skipped} فایل موقت تست نادیده گرفته شد — با --junk ببینشان)")
    print("=" * 84)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
