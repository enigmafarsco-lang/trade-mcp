#!/usr/bin/env python3
"""پوشه بساز، لاگ‌ها را پیدا کن و کپی کن، بخوان، بعد تست کن. به همین ترتیب.

مرحله‌ها دقیقاً همان‌قدری جدا هستند که باید باشند و هر کدام قبل از رفتن به
مرحلهٔ بعد چک می‌شود:

  1. MKDIR   ساخت درخت پوشه‌ها زیر ~/lat-audit/burst-hold
  2. FIND    پیدا کردن لاگ‌های تیک و ژورنال‌ها روی دیسک
  3. COPY    کپی کردنشان به data/raw (فقط خواندن از منبع، هیچ‌وقت نوشتن)
  4. READ    خواندنشان و ساختن کندل ۱ دقیقه‌ای در data/m1
  5. TEST    اجرای آزمون موج-بعد-نگه‌داری و نوشتن نتیجه در data/out

هیچ مرحله‌ای به مرحلهٔ بعد نمی‌رود مگر خروجی مرحلهٔ قبل واقعاً وجود داشته
باشد. اگر مرحله ۲ هیچ لاگی پیدا نکند، مرحله ۳ اجرا نمی‌شود و پیام می‌دهد
کجا را بگردد.

  python3 pipeline.py            # همهٔ مرحله‌ها
  python3 pipeline.py --stage 4  # از یک مرحله به بعد
  python3 pipeline.py --check    # فقط بگو چه داری، کاری نکن
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
ROOT = HOME / "lat-audit" / "burst-hold"
RAW = ROOT / "data" / "raw"
M1 = ROOT / "data" / "m1"
OUT = ROOT / "data" / "out"

# جایی که لاگ‌ها ممکن است باشند. اولی همان چیزی است که خودش گفت.
CANDIDATE_DIRS = [
    HOME / "trade-mcp-live" / "logs",
    HOME / "trade-mcp" / "logs",
    HOME / "lat-audit",
    HOME / "Downloads",
    HOME / "Documents",
    HOME / ".wine" / "drive_c" / "Program Files" / "MetaTrader 5" / "MQL5" / "Files",
    HOME / ".wine" / "drive_c" / "Program Files" / "MetaTrader 5" / "Profiles",
]


def extra_dirs():
    """Anywhere else that plausibly holds the logs, found by a bounded scan.

    He said "همونا بودند" -- the logs are where he always keeps them, but not
    on this sandbox's home. Rather than make him name the path, look one and
    two levels deep for a directory called *log* or holding s1_ticks_* files.
    """
    out = []
    for base in (HOME, Path("/mnt"), Path("/media"), Path("/data")):
        if not base.is_dir():
            continue
        try:
            for d in base.iterdir():
                if not d.is_dir() or d.name.startswith("."):
                    continue
                if "log" in d.name.lower():
                    out.append(d)
                try:
                    for sub in d.iterdir():
                        if not sub.is_dir() or sub.name.startswith("."):
                            continue
                        if "log" in sub.name.lower():
                            out.append(sub)
                        elif any(sub.glob("s1_ticks_*.jsonl")):
                            out.append(sub)
                except (PermissionError, OSError):
                    continue
        except (PermissionError, OSError):
            continue
    return out

TICK_PATTERNS = ("s1_ticks_*.jsonl", "s1_ticks_*.jsonl.gz", "*ticks*.jsonl",
                 "*ticks*.csv")
JOURNAL_PATTERNS = ("*trades*.jsonl", "*orders*.jsonl", "*journal*.jsonl")


def _stem(path: Path) -> str:
    n = path.name
    return n[:-3] if n.endswith(".gz") else n


def _split_name(path: Path):
    """Split a log filename into (symbol, day).

    The symbol itself may contain underscores (XAUUSD_i), so the day cannot be
    taken as "the token after the last underscore". It is taken as a trailing
    run of exactly 8 digits, separated from the rest by an underscore.
    """
    stem = _stem(path)
    for ext in (".jsonl", ".csv"):
        if stem.endswith(ext):
            stem = stem[: -len(ext)]
    day = ""
    # 20261125            (one file per day)
    # 20261125T151317Z    (a partial session capture -- same day, same symbol)
    m = re.search(r"_([0-9]{8})(?:T[0-9]{6}Z)?$", stem)
    if m:
        day = m.group(1)
        stem = stem[: m.start()]
    for pre in ("s1_ticks_", "ticks_", "s1_"):
        if stem.startswith(pre):
            stem = stem[len(pre):]
            break
    return (stem or "?"), day


def day_of(path: Path) -> str:
    return _split_name(path)[1]


def symbol_of(path: Path) -> str:
    return _split_name(path)[0]


# --------------------------------------------------------------------- 1
def stage_mkdir():
    print("=" * 70)
    print(" ۱/۵  MKDIR  —  ساخت پوشه‌ها")
    print("=" * 70)
    made = []
    for d in (ROOT, RAW, M1, OUT):
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            made.append(d)
        print(f"  {'ساخت' if d in made else 'هست '}  {d}")
    print()
    return True


# --------------------------------------------------------------------- 2
def stage_find():
    print("=" * 70)
    print(" ۲/۵  FIND  —  پیدا کردن لاگ‌ها")
    print("=" * 70)
    dirs = list(CANDIDATE_DIRS) + extra_dirs()
    seen = set()
    found = []
    for base in dirs:
        if base in seen:
            continue
        seen.add(base)
        if not base.exists():
            print(f"  نیست      {base}")
            continue
        hits = 0
        for pat in TICK_PATTERNS + JOURNAL_PATTERNS:
            for f in base.glob(pat):
                if f.is_file() and f.stat().st_size > 1000:
                    found.append(f)
                    hits += 1
        print(f"  هست       {base}  →  {hits} فایل")

    if not found:
        print()
        print("  !! هیچ لاگی پیدا نشد.")
        print("     اگر جای دیگری است، اسم پوشه را بده:")
        print("       python3 pipeline.py --logs-dir /path/to/logs")
        print()
        return False

    # دسته‌بندی
    ticks = [f for f in found if ".gz" in f.suffixes or "tick" in f.name.lower()]
    journ = [f for f in found if f not in ticks]
    total = sum(f.stat().st_size for f in found)

    print()
    print(f"  ★ {len(ticks)} فایل تیک، {len(journ)} ژورنال، "
          f"جمعاً {total / 1e9:.2f} GB")

    if ticks:
        syms = {}
        for f in ticks:
            syms.setdefault(symbol_of(f), []).append(f)
        print()
        print(f"  {'نماد':<24}{'فایل':>6}{'روزها':>26}")
        print("  " + "-" * 56)
        for sym in sorted(syms):
            fs = sorted(syms[sym])
            days = sorted({day_of(f) for f in fs if day_of(f)})
            span = f"{days[0]}..{days[-1]}" if days else "?"
            print(f"  {sym:<24}{len(fs):>6}{span:>26}")

    print()
    with open(ROOT / "data" / "found.json", "w") as fh:
        json.dump({"ticks": [str(f) for f in ticks],
                   "journals": [str(f) for f in journ],
                   "total_bytes": total}, fh, indent=2)
    print(f"  فهرست در {ROOT / 'data' / 'found.json'}")
    print()
    return bool(ticks)


# --------------------------------------------------------------------- 3
def stage_copy(limit_gb=0.0):
    print("=" * 70)
    print(" ۳/۵  COPY  —  کپی به data/raw  (منبع دست‌نخورده می‌ماند)")
    print("=" * 70)
    manifest_path = ROOT / "data" / "found.json"
    if not manifest_path.exists():
        print("  !! مرحله ۲ اجرا نشده")
        return False
    man = json.loads(manifest_path.read_text())
    ticks = [Path(p) for p in man["ticks"]]
    if not ticks:
        print("  !! فایل تیکی در فهرست نیست")
        return False

    copied = skipped = 0
    bytes_ = 0
    for src in ticks:
        dst = RAW / src.name
        if dst.exists() and dst.stat().st_size == src.stat().st_size:
            skipped += 1
            continue
        if limit_gb and bytes_ > limit_gb * 1e9:
            print(f"  (سقف {limit_gb} GB پر شد، بقیه رد شد)")
            break
        shutil.copy2(src, dst)
        copied += 1
        bytes_ += src.stat().st_size
        if copied % 10 == 0:
            print(f"    {copied} فایل، {bytes_ / 1e6:.0f} MB")

    print(f"  کپی شد: {copied}   از قبل بود: {skipped}   "
          f"جمع: {bytes_ / 1e6:.0f} MB")
    print(f"  مقصد: {RAW}")
    print()
    return len(list(RAW.glob("*.jsonl*"))) > 0


# --------------------------------------------------------------------- 4
def _is_partial(path: Path) -> bool:
    """True for a session capture (…T151317Z), which is a fragment of a day."""
    return bool(re.search(r"_T[0-9]{6}Z$", _stem(path)[:-6]
                          if _stem(path).endswith(".jsonl") else _stem(path)))


def _fingerprint(files):
    """A cheap identity for the inputs, so stale output is detectable.

    Size and mtime are not identity: a file that is appended to in place can
    keep both and still change the bars underneath. The hash is of the first
    and last 1 MB plus the length, which catches appends and truncations
    without reading 2 GB on every run.
    """
    parts = []
    for f in sorted(files):
        st = f.stat()
        h = hashlib.sha1()
        with open(f, "rb") as fh:
            h.update(fh.read(1 << 20))
            if st.st_size > (2 << 20):
                fh.seek(-(1 << 20), os.SEEK_END)
                h.update(fh.read(1 << 20))
        parts.append(f"{f.name}:{st.st_size}:{h.hexdigest()[:12]}")
    return "|".join(parts)


def _provenance(sym, files, bars, spread):
    """What was this number built from? Print it, or it cannot be audited.

    Two runs of this pipeline produced different bars for the same day because
    the tick folder had grown in between. Nothing in the output said so. This
    block is the answer to that: every symbol records how many files, how many
    bytes, the first and last bar, and the fingerprints.
    """
    first = int(bars[0][0]) if bars else 0
    last = int(bars[-1][0]) if bars else 0
    total = sum(f.stat().st_size for f in files)
    return {
        "symbol": sym,
        "files": len(files),
        "bytes": total,
        "bars": len(bars),
        "first_bar": time.strftime("%Y-%m-%d %H:%M", time.gmtime(first)),
        "last_bar": time.strftime("%Y-%m-%d %H:%M", time.gmtime(last)),
        "spread": round(spread, 8),
        "fingerprint": hashlib.sha1(_fingerprint(files).encode()).hexdigest()[:16],
    }


def _stale(out: Path, files) -> bool:
    """True if the bars on disk were not built from exactly these inputs."""
    fp_path = out.with_suffix(".fp")
    if not out.exists() or not fp_path.exists():
        return True
    return fp_path.read_text() != _fingerprint(files)


def _clean_orphans(keep_symbols):
    """Delete m1 files whose symbol is no longer produced by the tick logs.

    Without this, a parser fix leaves the old broken files behind and stage 5
    happily tests them -- which is exactly how 20 dead symbols got reported as
    'spread not found' after they had already been merged away.
    """
    dead = []
    for f in M1.glob("*_m1.jsonl"):
        sym = f.name.replace("_m1.jsonl", "")
        if sym not in keep_symbols:
            dead.append(f)
    for f in M1.glob("*_spread.txt"):
        sym = f.name.replace("_spread.txt", "")
        if sym not in keep_symbols:
            dead.append(f)
    for f in dead:
        f.unlink(missing_ok=True)
    return dead


def stage_read(force=False):
    print("=" * 70)
    print(" ۴/۵  READ  —  ساختن کندل ۱ دقیقه‌ای")
    print("=" * 70)
    files = sorted(RAW.glob("s1_ticks_*.jsonl")) + \
            sorted(RAW.glob("s1_ticks_*.jsonl.gz"))
    if not files:
        print(f"  !! فایلی در {RAW} نیست — مرحله ۳ را اجرا کن")
        return False

    by_sym = {}
    for f in files:
        by_sym.setdefault(symbol_of(f), []).append(f)

    # Anything in data/m1 whose symbol is not in by_sym is left over from an
    # older run or an older parser. Testing it would report on data that no
    # longer exists -- which is how 20 dead symbols appeared as "spread not
    # found" on his machine while stage 2 had already merged them away.
    dead = _clean_orphans(set(by_sym))
    if dead:
        print(f"  پاک شد: {len(dead)} فایل کهنه (نمادشان دیگر وجود ندارد)")
        for f in dead[:6]:
            print(f"    - {f.name}")
        if len(dead) > 6:
            print(f"    ... و {len(dead) - 6} تای دیگر")
        print()

    ok = False
    prov = {}
    for sym, fs in sorted(by_sym.items()):
        if sym == "?":
            print(f"  {'?':<22} !! اسم نماد از نام فایل درنیامد: {fs[0].name}")
            continue
        out = M1 / f"{sym}_m1.jsonl"
        # Only reuse the bars if they were built from EXACTLY these inputs.
        # Skipping the rebuild whenever a file merely exists is what let a
        # stale 4-day gold file survive a 9-day, 58-file tick folder and
        # quietly produce every gold number.
        if out.exists() and not force and not _stale(out, fs):
            n = sum(1 for _ in open(out))
            sp_path = M1 / f"{sym}_spread.txt"
            sp = sp_path.read_text().strip() if sp_path.exists() else "?"
            print(f"  {sym:<22} تازه است ({n:,} کندل)  اسپرد {sp}")
            ok = True
            continue
        if out.exists():
            print(f"  {sym:<22} کهنه است → از نو ساخته می‌شود")
            out.unlink()
        bars, spread = _aggregate(fs)
        if not bars:
            print(f"  {sym:<22} !! هیچ کندلی ساخته نشد")
            continue
        with open(out, "w") as fh:
            for m, (o, h, l, c) in sorted(bars.items()):
                fh.write(json.dumps({"ts": m * 60, "open": round(o, 5),
                                     "high": round(h, 5), "low": round(l, 5),
                                     "close": round(c, 5)}) + "\n")
        if len(bars) < 200:
            print(f"  {sym:<22} !! فقط {len(bars)} کندل — کم است، رد شد")
            continue
        out_bars = [(m * 60, *v) for m, v in sorted(bars.items())]
        days = len({m // 1440 for m in bars})
        # remember each symbol's own spread for the test stage
        sp_path = M1 / f"{sym}_spread.txt"
        sp_path.write_text(f"{spread:.8f}")
        out.with_suffix(".fp").write_text(_fingerprint(fs))
        prov[sym] = _provenance(sym, fs, out_bars, spread)
        print(f"  {sym:<22} {len(bars):>7,} کندل  |  {days} روز  |  "
              f"اسپرد {spread:.5f}  →  {out.name}")
        ok = True

    if prov:
        man = ROOT / "data" / "provenance.json"
        old = {}
        if man.exists():
            try:
                old = json.loads(man.read_text())
            except Exception:
                old = {}
        old.update(prov)
        man.write_text(json.dumps(old, indent=2, ensure_ascii=False))
        print(f"  اثر انگشت ورودی‌ها → {man}")
    print()
    return ok


def _aggregate(files):
    """Ticks -> 1-minute bars, and the instrument's OWN median spread.

    Returns (bars, spread). The spread must come from the data: hard-coding
    0.42 charges gold's cost to every other symbol, and on EURUSD (0.00008)
    that turns every trade into a guaranteed 5000-spread loss.
    """
    import gzip
    bars = {}
    spreads = []
    for f in files:
        opener = gzip.open if f.suffix == ".gz" else open
        try:
            with opener(f, "rt") as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                        ts = float(d["ts"])
                        b, a = float(d["bid"]), float(d["ask"])
                    except Exception:
                        continue
                    mid = (b + a) / 2.0
                    if a > b:
                        spreads.append(a - b)
                    m = int(ts // 60)
                    bar = bars.get(m)
                    if bar is None:
                        bars[m] = [mid, mid, mid, mid]
                    else:
                        if mid > bar[1]:
                            bar[1] = mid
                        if mid < bar[2]:
                            bar[2] = mid
                        bar[3] = mid
        except Exception as e:
            print(f"    !! {f.name}: {e}")
    med = 0.0
    if spreads:
        spreads.sort()
        med = spreads[len(spreads) // 2]
    return {m: tuple(v) for m, v in bars.items()}, med


# --------------------------------------------------------------------- 5
def stage_test(symbols=None):
    print("=" * 70)
    print(" ۵/۵  TEST  —  موج، بعد نگه‌داری")
    print("=" * 70)
    bfs = sorted(Path(__file__).resolve().parent.glob("burst_hold.py"))
    if not bfs:
        print("  !! burst_hold.py کنار همین فایل نیست")
        return False
    m1s = sorted(M1.glob("*_m1.jsonl"))
    if not m1s:
        print(f"  !! کندلی در {M1} نیست — مرحله ۴ را اجرا کن")
        return False

    for f in m1s:
        sym = f.name.replace("_m1.jsonl", "")
        if symbols and sym not in symbols:
            continue
        sp_path = M1 / f"{sym}_spread.txt"
        if not sp_path.exists():
            print(f"  --- {sym} --- !! اسپرد پیدا نشد، مرحله ۴ را دوباره بزن")
            continue
        spread = sp_path.read_text().strip()
        if not spread or float(spread) <= 0:
            print(f"  --- {sym} --- !! اسپرد نامعتبر: {spread}")
            continue
        outtxt = OUT / f"burst_hold_{sym}.txt"
        print(f"  --- {sym} ---  (اسپرد {spread})")
        cmd = [sys.executable, str(bfs[0]), "--m1", str(f),
               "--spread", spread,
               "--trigger", "1.5", "2.0", "2.5", "3.0",
               "--hold", "1", "2", "3", "5", "10", "15", "30", "60",
               "--trail", "0.5", "1.0", "1.5", "2.0", "3.0",
               "--sleep", "0.3", "0.5",
               "--session-stop", "0", "4", "8", "15"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"    !! خطا: {r.stderr.strip()[:200]}")
            continue
        outtxt.write_text(r.stdout)
        # چاپ فقط حکم
        tail = r.stdout.split("حکم")[-1] if "حکم" in r.stdout else r.stdout[-600:]
        for line in tail.strip().splitlines()[:14]:
            print("    " + line)
        print(f"    → {outtxt}")
        print()
    return True


# ------------------------------------------------------------------ main
def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--stage", type=int, default=1, choices=range(1, 6))
    p.add_argument("--check", action="store_true", help="فقط گزارش، بدون کار")
    p.add_argument("--logs-dir", default=None, help="پوشهٔ دلخواه لاگ‌ها")
    p.add_argument("--symbol", action="append", default=None)
    p.add_argument("--force", action="store_true", help="دوباره بساز")
    p.add_argument("--limit-gb", type=float, default=0.0)
    a = p.parse_args(argv)

    if a.logs_dir:
        CANDIDATE_DIRS.insert(0, Path(a.logs_dir).expanduser())

    if a.check:
        print("=" * 70)
        print(" وضعیت فعلی")
        print("=" * 70)
        for label, d, pat in (("پوشه‌ها", ROOT, "*"),
                              ("لاگ خام", RAW, "*"),
                              ("کندل ۱ دقیقه", M1, "*_m1.jsonl"),
                              ("نتیجه", OUT, "*.txt")):
            n = len(list(d.glob(pat))) if d.exists() else 0
            print(f"  {label:<16}{'هست' if d.exists() else 'نیست':<8}{n:>5} فایل  {d}")
        print()
        return 0

    t0 = time.time()
    steps = [lambda: stage_mkdir(),
             lambda: stage_find(),
             lambda: stage_copy(a.limit_gb),
             lambda: stage_read(a.force),
             lambda: stage_test(a.symbol)]

    for i in range(a.stage - 1):
        pass
    for idx in range(a.stage - 1, 5):
        if not steps[idx]():
            print()
            print(f"  ⛔ در مرحلهٔ {idx + 1} متوقف شد. مرحلهٔ بعد اجرا نشد.")
            print()
            return 1

    print("=" * 70)
    print(f" تمام — {time.time() - t0:.1f} ثانیه")
    print(f" نتایج: {OUT}")
    print("=" * 70)
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
