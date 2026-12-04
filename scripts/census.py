#!/usr/bin/env python3
"""فهرست تمام لاگ‌ها روی این ماشین و اینکه هر کدام چه دارد.

    python3 ./scripts/census.py
    python3 ./scripts/census.py --dirs ~/trade-mcp-live ~/lat-audit

فقط می‌خواند. ORDERS=0.

برای هر گروه فایل می‌گوید: چند فایل، چقدر حجم، از چه روزی تا چه روزی،
چند ردیف، چه کلیدهایی داخلش هست، و چه اسکریپتی می‌تواند بخواندش.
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
]

# الگو → (نام خوانا، چه دارد، چه اسکریپتی می‌خواند)
KINDS = [
    (r"^s1_ticks_(?P<sym>.+)_(?P<day>\d{8})\.jsonl$", "تیک خام (S1)",
     "هر خط یک تیک: قیمت bid/ask و زمان", "ab_stop_atr_replay.py, ab_giveback_replay.py"),
    (r"^s2_ticks_.*\.jsonl$", "تیک خام (S2)", "همان، کانال دوم", "replay"),
    (r"^multi_symbol_aw_v5_trades\.jsonl$", "ژورنال معاملات چندنمادی",
     "هر خط یک معامله‌ی بسته‌شده: ورود، استاپ، سود، دلیل خروج، peak",
     "stop_geometry_test.py, peak_anatomy.py, hour_anatomy.py"),
    (r"^.*_trades\.jsonl$", "ژورنال معاملات (دیگر)",
     "همان ساختار، مدل دیگر", "stop_geometry_test.py, peak_anatomy.py"),
    (r"^.*waves?\.jsonl$", "موج‌ها", "ورود/خروج لگ‌ها", "audit_multi_symbol_waves.py"),
    (r"^.*\.json$", "گزارش JSON", "خلاصه‌ی نشست، بازنویسی می‌شود", "—"),
    (r"^.*\.log$", "متن لاگ", "خروجی کنسول", "—"),
]

TRADE_KEYS = ["stop_initial", "stop_at_entry", "avg_entry", "atr_at_entry",
              "peak_favorable", "net_pnl_usd", "exit_reason", "hold_seconds",
              "closed_at", "symbol", "side"]


def classify(name: str):
    for pat, label, what, who in KINDS:
        m = re.match(pat, name)
        if m:
            return label, what, who, m.groupdict()
    return "سایر", "?", "—", {}


def scan_file(p: pathlib.Path) -> dict:
    st = p.stat()
    info = {
        "path": str(p), "bytes": st.st_size, "mtime": st.st_mtime,
        "lines": 0, "keys": Counter(), "symbols": Counter(),
        "days": set(), "bad": 0, "has_stop_initial": 0, "trades": 0,
    }
    if p.suffix not in (".jsonl", ".json", ".log", ".csv"):
        return info
    try:
        with p.open(encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i > 400_000:
                    info["bad"] += 1
                    break
                info["lines"] += 1
                line = line.strip()
                if not line:
                    continue
                if p.suffix != ".jsonl":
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
                    info["has_stop_initial"] += 1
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
    ap.add_argument("--all", action="store_true", help="همه‌ی فایل‌ها، حتی ناشناخته‌ها")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    dirs = args.dirs or DEFAULT_DIRS
    groups: dict[tuple, list[dict]] = defaultdict(list)
    missing = []

    for d in dirs:
        d = pathlib.Path(d).expanduser()
        if not d.is_dir():
            missing.append(str(d))
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file() or p.stat().st_size == 0:
                continue
            label, what, who, meta = classify(p.name)
            if label == "سایر" and not args.all:
                continue
            groups[(label, what, who)].append({**scan_file(p), "meta": meta})

    out = []
    print("=" * 84)
    print("فهرست لاگ‌ها  —  چه روی این ماشین هست و هر کدام چه دارد")
    print("=" * 84)
    print(f"  پوشه‌هایی که گشتم: {', '.join(str(d) for d in dirs if str(d) not in missing)}")
    if missing:
        print(f"  نبود: {', '.join(missing)}")

    total_bytes = 0
    for (label, what, who), files in sorted(groups.items(), key=lambda kv: -sum(f["bytes"] for f in kv[1])):
        size = sum(f["bytes"] for f in files)
        total_bytes += size
        lines = sum(f["lines"] for f in files)
        last = max(f["mtime"] for f in files)
        print()
        print("-" * 84)
        print(f"  {label}   ({len(files)} فایل، {human(size)}, {lines:,} خط)")
        print(f"  آخرین نوشتن: {time.strftime('%Y-%m-%d %H:%M', time.localtime(last))}")
        print(f"  چه دارد: {what}")
        print(f"  می‌خواندش: {who}")

        syms = Counter()
        for f in files:
            syms.update(f["symbols"])
        if syms:
            top = ", ".join(f"{s}({n})" for s, n in syms.most_common(6))
            print(f"  نمادها: {top}")
        keys = Counter()
        for f in files:
            keys.update(f["keys"])
        if keys:
            print(f"  کلیدهای رایج: {', '.join(k for k, _ in keys.most_common(8))}")
        trades = sum(f["trades"] for f in files)
        clean = sum(f["has_stop_initial"] for f in files)
        if trades:
            is_journal = "trades" in label or "ژورنال" in label
            if is_journal:
                print(f"  ردیف JSON: {trades:,}   با stop_initial: {clean:,}"
                      f" ({100.0*clean/max(trades,1):.1f}%)")
            else:
                print(f"  ردیف JSON: {trades:,}")
        bad = sum(f["bad"] for f in files)
        if bad:
            print(f"  ⚠ خط ناخوانا: {bad:,}")
        days = sorted({d for f in files for d in f["days"]})
        stems = sorted({m["day"] for f in files for m in [f.get("meta") or {}] if m.get("day")})
        span = stems or days
        if span:
            print(f"  بازه: {span[0]} … {span[-1]}  ({len(span)} روز)")
        names = [f["path"].split("/")[-1] for f in files[:3]]
        print(f"  نمونه: {', '.join(names)}{' …' if len(files) > 3 else ''}")

        out.append({"kind": label, "files": len(files), "bytes": size, "lines": lines,
                    "trades": trades, "clean": clean, "writer": who,
                    "sample": [f["path"] for f in files[:5]]})

    print()
    print("=" * 84)
    print(f"  جمع: {sum(g['files'] for g in out)} فایل، {human(total_bytes)}")
    print("=" * 84)

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
