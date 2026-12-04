#!/usr/bin/env python3
"""فهرست همهٔ جاهایی که لاگ‌های این پروژه می‌توانند باشند — با گشتن، نه حدس زدن.

ONLY READS. ORDERS=0.

چرا این ابزار لازم است
----------------------
`studio_app.py` می‌گوید:

    ROOT = Path(__file__).resolve().parents[1]
    self.logs_dir = self.root / "logs"

یعنی **مسیر لاگ تابع محل clone است، نه یک مسیر ثابت**. هر بار که این ریپو در
پوشهٔ دیگری clone و اجرا شده باشد، یک `logs/` تازه با فایل‌های تیک ساخته شده.
پس «لاگ‌ها کجا هستند؟» فقط با گشتن جواب می‌گیرد.

چه چیزی را می‌شناسد
-------------------
  س1 تیک     : s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl  (+ .gz، و نسخهٔ T…Z)
  ژورنال     : *_trades.jsonl، *_orders.jsonl
  گزارش JSON : reports/paper_live/*.json، *report*.json
  تیک دیگر   : ticks*.jsonl، *.jsonl.gz

چه چیزی را گزارش می‌کند
----------------------
برای هر فایل: حجم، تاریخ تغییر، تعداد خط (نمونه‌گیری اگر بزرگ بود)، و برای
ژورنال‌ها پوشش `stop_initial/atr_at_entry/peak_favorable` — همان چیزی که
`replay_journal_on_ticks.py` لازم دارد.

و مهم‌تر: **تکراری‌ها**. یک فایل با نام یکسان در دو مسیر و حجم متفاوت یعنی
یکی از آن‌ها قدیمی/ناقص است و نباید با هم قاطی شوند (حادثهٔ SATA/NTFS).

Usage:
    python3 scripts/find_logs.py                       # خانه + /media + /mnt
    python3 scripts/find_logs.py --root /mnt/disk2     # یک مسیر خاص
    python3 scripts/find_logs.py --json out.json
    python3 scripts/find_logs.py --max-files 20000     # سقف پیمایش
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

TICK_RE = re.compile(r"^s1_ticks_(?P<sym>.+?)_(?P<day>\d{8})(?P<tail>T\d{6}Z)?\.jsonl(\.gz)?$")
JOURNAL_SUFFIXES = ("_trades.jsonl", "_orders.jsonl")
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", "site-packages", ".cache", ".npm", ".nix-profile",
    "snap", ".local/share/Trash", "proc", "sys", "dev",
}
KEY_FIELDS = ("stop_initial", "atr_at_entry", "peak_favorable")


@dataclass
class Hit:
    path: Path
    kind: str               # tick | journal | report | other
    size: int
    mtime: float
    day: str = ""
    symbol: str = ""
    lines: int = 0
    coverage: dict[str, int] = field(default_factory=dict)
    rows: int = 0

    def when(self) -> str:
        return datetime.fromtimestamp(self.mtime, timezone.utc).strftime("%Y-%m-%d %H:%M")


def classify(name: str) -> tuple[str, str, str]:
    m = TICK_RE.match(name)
    if m:
        return "tick", m.group("sym"), m.group("day")
    if name.endswith(JOURNAL_SUFFIXES):
        return "journal", "", ""
    if name.endswith(".json") and ("report" in name.lower() or "paper_live" in name):
        return "report", "", ""
    if name.endswith((".jsonl", ".jsonl.gz")):
        return "other", "", ""
    return "", "", ""


def count_lines(path: Path, *, limit_bytes: int = 2_000_000) -> tuple[int, bool]:
    """Count lines without loading the file. Returns (lines, truncated)."""
    try:
        if path.suffix == ".gz":
            n = 0
            with gzip.open(path, "rb") as f:
                for _ in f:
                    n += 1
                    if n > 5_000_000:
                        return n, True
            return n, False
        size = path.stat().st_size
        if size <= limit_bytes:
            with path.open("rb") as f:
                return sum(1 for _ in f), False
        # big file: estimate from the first chunk and the total size
        with path.open("rb") as f:
            chunk = f.read(limit_bytes)
        per_line = len(chunk) / max(chunk.count(b"\n"), 1)
        return int(size / per_line), True
    except OSError:
        return 0, False


def journal_coverage(path: Path, *, max_rows: int = 50_000) -> tuple[int, dict[str, int]]:
    """How many rows carry the fields a stop-width replay needs."""
    cov = {k: 0 for k in KEY_FIELDS}
    rows = 0
    opener = gzip.open if path.suffix == ".gz" else open
    try:
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rows += 1
                if rows > max_rows:
                    break
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(r, dict):
                    continue
                for k in KEY_FIELDS:
                    if r.get(k) is not None:
                        cov[k] += 1
    except OSError:
        pass
    return rows, cov


def walk(roots: list[Path], *, max_files: int, follow_links: bool) -> list[Hit]:
    hits: list[Hit] = []
    seen = 0
    for root in roots:
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_links):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS
                           and not d.startswith(".")]
            for name in filenames:
                seen += 1
                if seen > max_files:
                    return hits
                kind, sym, day = classify(name)
                if not kind:
                    continue
                p = Path(dirpath) / name
                try:
                    st = p.stat()
                except OSError:
                    continue
                hit = Hit(path=p, kind=kind, size=st.st_size, mtime=st.st_mtime,
                          day=day, symbol=sym)
                if kind in ("tick", "journal"):
                    hit.lines, _ = count_lines(p)
                if kind == "journal":
                    hit.rows, hit.coverage = journal_coverage(p)
                hits.append(hit)
    return hits


def _human(n: float) -> str:
    for unit in ("B", "K", "M", "G"):
        if abs(n) < 1024:
            return f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.1f}T"


def report(hits: list[Hit], *, probe: bool) -> int:
    if not hits:
        print("هیچ فایلی با الگوی این پروژه پیدا نشد.")
        print("اگر مطمئنی لاگ داری، با --root مسیر دیگری بده؛")
        print("مثلاً --root /media/$USER. همچنین شاید روی دیسک خارجی/بکاپ باشد.")
        return 1

    ticks = [h for h in hits if h.kind == "tick"]
    journals = [h for h in hits if h.kind == "journal"]
    reports = [h for h in hits if h.kind == "report"]
    others = [h for h in hits if h.kind == "other"]

    print("=" * 92)
    print("جستجوی لاگ — فقط خواندن. هیچ چیزی نوشته یا تغییر داده نمی‌شود.")
    print("=" * 92)

    # ---- per root summary
    by_path: dict[str, list[Hit]] = {}
    for h in ticks + journals:
        by_path.setdefault(str(h.path.parent), []).append(h)
    print(f"\nمسیرهایی که داده دارند ({len(by_path)}):")
    for path in sorted(by_path, key=lambda p: -sum(h.size for h in by_path[p])):
        group = by_path[path]
        n_t = sum(1 for h in group if h.kind == "tick")
        n_j = sum(1 for h in group if h.kind == "journal")
        days = sorted({h.day for h in group if h.kind == "tick" and h.day})
        size = sum(h.size for h in group)
        span = f"{days[0]}..{days[-1]} ({len(days)} روز)" if days else "—"
        print(f"  {path}")
        print(f"     {n_t} تیک، {n_j} ژورنال، {_human(size)}، {span}")

    # ---- tick coverage per day, and which days exist in more than one root
    if ticks:
        print(f"\nروزهای تیک ({len(ticks)} فایل، {_human(sum(h.size for h in ticks))}):")
        per_day: dict[str, list[Hit]] = {}
        for h in ticks:
            per_day.setdefault(h.day, []).append(h)
        for day in sorted(per_day):
            group = per_day[day]
            syms = sorted({h.symbol for h in group})
            roots = sorted({str(h.path.parent) for h in group})
            flag = "  <-- در چند مسیر!" if len(roots) > 1 else ""
            print(f"  {day}  {len(group):3d} فایل  {_human(sum(h.size for h in group)):>6}  "
                  f"{len(syms)} نماد  {', '.join(syms[:5])}"
                  f"{'…' if len(syms) > 5 else ''}{flag}")

    # ---- journals: the thing the replay needs
    if journals:
        print("\nژورنال‌ها (این‌ها ورودی replay_journal_on_ticks.py هستند):")
        for h in sorted(journals, key=lambda x: -x.size):
            cov = h.coverage
            if cov:
                pct = {k: (100.0 * v / max(h.rows, 1)) for k, v in cov.items()}
                worst = min(pct, key=pct.get)
                verdict = (f"OK ({pct['stop_initial']:.0f}% stop_initial)"
                           if pct["stop_initial"] >= 50 else
                           f"NOT USABLE ({pct['stop_initial']:.1f}% stop_initial، "
                           f"ضعیف‌ترین: {worst})")
            else:
                verdict = "—"
            print(f"  {h.path}")
            print(f"     {h.rows:,} ردیف  {_human(h.size)}  {h.when()}  {verdict}")

    # ---- duplicates: same file name in different roots
    dupes: dict[str, list[Hit]] = {}
    for h in ticks + journals:
        dupes.setdefault(h.path.name, []).append(h)
    collisions = {n: g for n, g in dupes.items() if len(g) > 1}
    if collisions:
        print("\nفایل‌های هم‌نام در مسیرهای مختلف (قاطی نکن!):")
        for name in sorted(collisions)[:20]:
            group = collisions[name]
            sizes = {h.size for h in group}
            mark = "  <-- حجم‌ها فرق دارد" if len(sizes) > 1 else ""
            print(f"  {name}{mark}")
            for h in group:
                print(f"     {h.path}  {_human(h.size)}  {h.when()}")

    if reports:
        print(f"\nگزارش‌های JSON: {len(reports)} فایل، {_human(sum(h.size for h in reports))}")
        # reports are rewritten in place, so only the newest few matter
        for h in sorted(reports, key=lambda x: -x.mtime)[:8]:
            print(f"  {h.when()}  {_human(h.size):>6}  {h.path}")

    if others:
        print(f"\nفایل‌های .jsonl دیگر: {len(others)} فایل، "
              f"{_human(sum(h.size for h in others))}")

    # ---- the one actionable line
    print("\n" + "-" * 92)
    best = [h for h in journals if h.rows and h.coverage.get("stop_initial", 0) > 0]
    if best:
        b = max(best, key=lambda h: h.coverage.get("stop_initial", 0))
        pct = 100.0 * b.coverage["stop_initial"] / max(b.rows, 1)
        print(f"بهترین ژورنال برای replay: {b.path}")
        print(f"  {b.coverage['stop_initial']:,}/{b.rows:,} ردیف با stop_initial "
              f"({pct:.1f}%) — آستانهٔ گزارش‌دهی ۳۰ ردیف است.")
        print(f"  دستور: python3 scripts/replay_journal_on_ticks.py "
              f"--logs-dir <مسیر تیک> --journal {b.path} --symbol <نماد>")
    else:
        print("هیچ ژورنالی با stop_initial پیدا نشد: سؤال استاپ تا جمع‌شدن ردیف‌های سالم جواب ندارد.")
    # the root with the most tick bytes is the one to point --logs-dir at
    bytes_by_root: dict[str, int] = {}
    for h in ticks:
        bytes_by_root[str(h.path.parent)] = bytes_by_root.get(str(h.path.parent), 0) + h.size
    tick_roots = [r for r, _ in sorted(bytes_by_root.items(), key=lambda kv: -kv[1])]
    if tick_roots:
        print(f"ریشهٔ تیک برای --logs-dir: {tick_roots[0]}  "
              f"({_human(bytes_by_root[tick_roots[0]])})")
        for r in tick_roots[1:]:
            print(f"                              یا {r}  ({_human(bytes_by_root[r])})")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Find every place this project's logs can live (read-only).",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--root", action="append", default=[],
                   help="root to search (repeatable). default: home, /media/*, /mnt/*")
    p.add_argument("--max-files", type=int, default=400_000)
    p.add_argument("--follow-links", action="store_true")
    p.add_argument("--json", default="")
    p.add_argument("--probe", action="store_true",
                   help="also print the first line of each journal (field names only)")
    a = p.parse_args(argv)

    roots = [Path(r).expanduser() for r in a.root]
    if not roots:
        roots = [Path.home()]
        for base in (Path("/media"), Path("/mnt"), Path("/run/media")):
            if base.is_dir():
                try:
                    roots += [p for p in base.iterdir() if p.is_dir()]
                except OSError:
                    pass
    roots = [r for r in roots if r.is_dir()]
    if not roots:
        print("ERROR: هیچ ریشهٔ قابل‌پیمایشی نبود.", file=sys.stderr)
        return 2

    print(f"پیمایش {len(roots)} مسیر: {', '.join(str(r) for r in roots)}", file=sys.stderr)
    hits = walk(roots, max_files=a.max_files, follow_links=a.follow_links)
    rc = report(hits, probe=a.probe)

    if a.json:
        payload = {
            "roots": [str(r) for r in roots],
            "hits": [{k: (str(v) if isinstance(v, Path) else v)
                      for k, v in h.__dict__.items()} for h in hits],
        }
        Path(a.json).write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                                encoding="utf-8")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
