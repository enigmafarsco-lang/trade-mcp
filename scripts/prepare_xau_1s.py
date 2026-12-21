#!/usr/bin/env python3
"""Get ~1 year of 1-second Bid/Ask gold ticks (or raw ticks) for Candle Replay Studio, with NO MT5.

Source (default): Dukascopy Bank SA public spot-gold (XAUUSD) tick feed, mirrored as
weekly `.csv.gz` files inside public GitHub repositories:
  - https://github.com/Touhid-HZ/xauusd-tick-data-2025  (full 2025)
  - https://github.com/Touhid-HZ/xauusd-tick-data-2026  (2026, auto-updated weekly)
(each repo also exists for 2023, 2024, ...; files are plain git blobs, not LFS).

Downloads ONLY the weekly files overlapping your date range via `git sparse-checkout`
(small, resumable, no GitHub API rate limit), and converts them to Studio-native
per-day gzip JSONL files:

  <out-dir>/<SYMBOL_LABEL>/<SYMBOL_LABEL>_YYYY-MM-DD.jsonl.gz
  rows: {"ts": <epoch seconds UTC>, "bid": ..., "ask": ...}

- `--resolution 1` (default = «تیک ثانیه»): one row per UTC second that had at least
  one quote (last bid/ask of that second). Seconds without quotes are NOT invented.
- `--resolution 0`: every raw tick (millisecond float `ts`).
- Timestamps are true **UTC epoch seconds** (Dukascopy feed is UTC). Do NOT mix
  these files in the same run with Alpari `s1_ticks` recorder logs, which use broker
  chart clock (usually UTC+2/+3).

Examples:
  # One full 365-day year ending yesterday (UTC), 1-second ticks, auto-download:
  python3 scripts/prepare_xau_1s.py

  # Specific inclusive calendar dates:
  python3 scripts/prepare_xau_1s.py --from 2025-12-21 --to 2026-12-20 --resolution 1

  # Prepare just ONE month into its own clean folder (~1.2M rows, ideal for Studio):
  python3 scripts/prepare_xau_1s.py --month 2026-10 --out-dir ~/xau_m2026_10

  # Convert CSV / CSV.GZ files you already have on disk (need bid, ask, timestamp/time):
  python3 scripts/prepare_xau_1s.py --csv-dir ~/downloaded_csvs

Offline replay afterwards (Studio, ORDERS=0, no MT5):
  python3 scripts/candle_replay_studio.py --tick-dir ~/xau_1s_data/XAUUSD_duka \
      --symbol XAUUSD_duka --max-ticks 3000000
(Load roughly ONE month at a time for 1-second ticks so RAM and browser charts stay light.)
"""
from __future__ import annotations

import argparse
import csv
import gzip
import os
import subprocess
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO_URL_TEMPLATE = "https://github.com/Touhid-HZ/xauusd-tick-data-{year}.git"
DEFAULT_LABEL = "XAUUSD_duka"


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd[:8])}\n{proc.stdout[-1500:]}")


def _day_key(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).strftime("%Y-%m-%d")


def _day_base_epoch(day_str: str) -> float:
    y, m, d = int(day_str[0:4]), int(day_str[5:7]), int(day_str[8:10])
    return datetime(y, m, d, tzinfo=timezone.utc).timestamp()


def sec_offset_ms(text: str) -> float:
    """Seconds offset inside the day from 'YYYY-MM-DD HH:MM:SS.mmm' (positions 11..23)."""
    sec = int(text[11:13]) * 3600 + int(text[14:16]) * 60 + int(text[17:19])
    ms = text[20:23]
    frac = (int(ms) / 1000.0) if len(text) >= 23 and ms.isdigit() else 0.0
    return float(sec) + frac


def week_filenames_for_dates(first_day: date, last_day: date) -> dict[int, list[str]]:
    """Map calendar year -> sorted weekly `XAUUSD_<year>_wNN.csv.gz` names covering [first_day, last_day]."""
    per_year: dict[int, set[str]] = {}
    day = first_day
    while day <= last_day:
        y = day.year
        week_no = (day - date(y, 1, 1)).days // 7 + 1
        per_year.setdefault(y, set()).add(f"XAUUSD_{y}_w{week_no:02d}.csv.gz")
        day += timedelta(days=1)
    return {y: sorted(names) for y, names in sorted(per_year.items())}


def fetch_duka_weeks(first_day: date, last_day: date, cache_dir: Path, offline: bool = False) -> list[Path]:
    """Download only the weekly .csv.gz blobs covering [first_day, last_day] using git sparse-checkout."""
    wanted_by_year = week_filenames_for_dates(first_day, last_day)
    selected: list[Path] = []
    cache_dir = cache_dir.expanduser()
    cache_dir.mkdir(parents=True, exist_ok=True)
    for year, wanted in wanted_by_year.items():
        repo_name = f"xauusd-tick-data-{year}"
        url = REPO_URL_TEMPLATE.format(year=year)
        repo_dir = cache_dir / repo_name
        if not repo_dir.is_dir():
            if offline:
                raise RuntimeError(f"--offline specified but cache folder is missing: {repo_dir}")
            print(f"[git] cloning metadata of {repo_name} ...", flush=True)
            _run(["git", "clone", "--depth", "1", "--filter=blob:none", "--no-checkout", url, str(repo_dir)])
        tick_dir = repo_dir / "data" / "tick"
        # Verify exact tracked names locally (works with blob:none partial clones without downloading blobs).
        try:
            tracked_raw = subprocess.run(
                ["git", "-C", str(repo_dir), "ls-tree", "-r", "--name-only", "HEAD", "--", "data/tick"],
                capture_output=True, text=True, check=True,
            ).stdout.splitlines()
            tracked_names = {Path(p).name for p in tracked_raw}
        except (OSError, subprocess.CalledProcessError):
            tracked_names = set()
        chosen = [n for n in wanted if not tracked_names or n in tracked_names]
        missing_wanted = [n for n in wanted if tracked_names and n not in tracked_names]
        if missing_wanted:
            print(f"[warn] {repo_name}: not in repo (maybe week beyond published range): {', '.join(missing_wanted)}", flush=True)
        paths = [tick_dir / name for name in chosen]
        if offline:
            missing_local = [p for p in paths if not p.is_file()]
            if missing_local:
                raise RuntimeError(f"--offline specified but files are missing in cache: {missing_local[:3]}")
        else:
            if paths:
                print(f"[git] fetching {len(paths)} weekly file(s) for {year} into {tick_dir} ...", flush=True)
                specs = [f"/data/tick/{name}" for name in chosen]
                _run(["git", "-C", str(repo_dir), "sparse-checkout", "set", "--no-cone", *specs])
            # sparse-checkout --no-cone also ignores untracked files, so fetch any missing listed blobs explicitly:
            for p in paths:
                if not p.is_file():
                    _run(["git", "-C", str(repo_dir), "checkout", "HEAD", "--", f"data/tick/{p.name}"])
        found = [p for p in paths if p.is_file()]
        selected.extend(found)
    return sorted(set(selected))


def convert_duka_files(
    files: list[Path], first_day: date | None, last_day: date | None, out_folder: Path,
    label: str, resolution: int,
) -> dict:
    """Stream weekly Dukascopy CSV.GZ files into per-day Studio .jsonl.gz files (day-bounded memory)."""
    out_folder.mkdir(parents=True, exist_ok=True)
    first_iso = first_day.isoformat() if first_day else None
    last_iso = last_day.isoformat() if last_day else None
    total_days = 0
    total_rows = 0
    spread_samples: list[float] = []
    first_ts: float | None = None
    last_ts: float | None = None

    state = {"days": 0, "rows": 0, "first": None, "last": None}
    spreads: list[float] = []

    def write_day(day_to_write: str, base: float, sec_map: dict[int, tuple[str, str]], raw_bucket: list) -> None:
        if not day_to_write:
            return
        if (first_iso is not None and day_to_write < first_iso) or (last_iso is not None and day_to_write > last_iso):
            return
        if resolution != 0:
            if not sec_map:
                return
            rows_out: list[tuple[float, str, str]] = [(base + sec, b, a) for sec, (b, a) in sorted(sec_map.items())]
        else:
            if not raw_bucket:
                return
            rows_out = sorted(raw_bucket, key=lambda x: x[0])
        out_file = out_folder / f"{label}_{day_to_write}.jsonl.gz"
        fd, tmp_name = tempfile.mkstemp(dir=str(out_folder), prefix=".tmp_", suffix=".jsonl.gz")
        os.close(fd)
        try:
            with gzip.open(tmp_name, "wt", encoding="utf-8") as gz:
                lines: list[str] = []
                for ts_v, b, a in rows_out:
                    ts_json = str(int(ts_v)) if resolution != 0 else f"{ts_v:.3f}".rstrip("0").rstrip(".")
                    lines.append(f'{{"ts":{ts_json},"bid":{b},"ask":{a}}}\n')
                gz.write("".join(lines))
            os.replace(tmp_name, out_file)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        state["days"] += 1
        state["rows"] += len(rows_out)
        step = max(1, len(rows_out) // 300)
        for pair in rows_out[::step]:
            spreads.append(float(pair[2]) - float(pair[1]))
        if state["first"] is None or rows_out[0][0] < state["first"]:
            state["first"] = rows_out[0][0]
        if state["last"] is None or rows_out[-1][0] > state["last"]:
            state["last"] = rows_out[-1][0]

    total_days = total_rows = 0
    first_ts = last_ts = None
    spread_samples: list[float] = []
    for path in sorted(files):
        cur_day = ""
        cur_base = 0.0
        sec_map: dict[int, tuple[str, str]] = {}
        raw_bucket: list[tuple[float, str, str]] = []

        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            header: list[str] | None = None
            i_t = i_ask = i_bid = 0
            for raw_row in reader:
                if not raw_row:
                    continue
                if header is None:
                    header = [c.strip().lower() for c in raw_row]
                    try:
                        i_t = header.index("timestamp")
                    except ValueError:
                        i_t = next((i for i, h in enumerate(header) if h in ("ts", "time", "datetime")), 0)
                    i_ask = header.index("ask") if "ask" in header else 1
                    i_bid = header.index("bid") if "bid" in header else 2
                    continue
                t_text = raw_row[i_t]
                day_str = t_text[:10]
                if day_str != cur_day:
                    write_day(cur_day, cur_base, sec_map, raw_bucket)
                    cur_day = day_str
                    cur_base = _day_base_epoch(day_str)
                    sec_map = {}
                    raw_bucket = []
                b = raw_row[i_bid].strip()
                a = raw_row[i_ask].strip()
                if not b or not a:
                    continue
                try:
                    b_f = float(b)
                    a_f = float(a)
                    if b_f <= 0 or a_f < b_f:
                        continue
                    if resolution != 0:
                        sec = int(t_text[11:13]) * 3600 + int(t_text[14:16]) * 60 + int(t_text[17:19])
                        sec_map[sec] = (b, a)
                    else:
                        ts_val = cur_base + sec_offset_ms(t_text)
                        raw_bucket.append((ts_val, b, a))
                except (ValueError, IndexError):
                    continue
        write_day(cur_day, cur_base, sec_map, raw_bucket)
        print(f"  converted {path.name} -> days written so far: {state['days']:,}", flush=True)

    total_days = state["days"]
    total_rows = state["rows"]
    first_ts, last_ts = state["first"], state["last"]
    spread_samples = spreads

    mean_sp = sum(spread_samples) / len(spread_samples) if spread_samples else 0.0
    spread_samples.sort()
    med_sp = spread_samples[len(spread_samples) // 2] if spread_samples else 0.0
    return {
        "days_written": total_days,
        "rows": total_rows,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "mean_spread": mean_sp,
        "median_spread": med_sp,
    }


def convert_csv_folder(csv_dir: Path, first_day: date | None, last_day: date | None, out_folder: Path, label: str) -> dict:
    """Convert arbitrary CSV / CSV.GZ files with bid/ask and timestamp/time/datetime/date+time into per-day .jsonl.gz."""
    paths = sorted(list(csv_dir.rglob("*.csv")) + list(csv_dir.rglob("*.csv.gz")))
    if not paths:
        raise RuntimeError(f"no .csv or .csv.gz files found under {csv_dir}")
    out_folder.mkdir(parents=True, exist_ok=True)
    days_rows: dict[str, dict[int, tuple[str, str]]] = {}
    for p in paths:
        opener = gzip.open if p.name.endswith(".gz") else open
        with opener(p, "rt", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            header: list[str] | None = None
            for row in reader:
                if not row or len(row) < 3:
                    continue
                cells = [c.strip() for c in row]
                if header is None:
                    low = [c.lower() for c in cells]
                    if "bid" in low and "ask" in low:
                        header = low
                        continue
                    header = ["time", "bid", "ask"] + low[3:]
                rec = {name: (cells[i] if i < len(cells) else "") for i, name in enumerate(header)}
                raw_t = rec.get("ts") or rec.get("timestamp") or rec.get("time_msc") or rec.get("datetime")
                if not raw_t and rec.get("date"):
                    raw_t = f"{rec.get('date', '')} {rec.get('time', '')}".strip()
                if not raw_t or not rec.get("bid") or not rec.get("ask"):
                    continue
                try:
                    t_s = float(raw_t)
                    if t_s > 100_000_000_000:
                        t_s /= 1000.0
                    if t_s < 1_000_000_000:
                        raise ValueError("not an epoch")
                except ValueError:
                    txt = raw_t.replace("Z", "+00:00")
                    dt = None
                    for fmt in ("%Y.%m.%d %H:%M:%S.%f", "%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
                        try:
                            dt = datetime.strptime(txt, fmt)
                            break
                        except ValueError:
                            continue
                    if dt is None:
                        dt = datetime.fromisoformat(txt)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    t_s = dt.timestamp()
                day_key = _day_key(t_s)
                if first_day is not None and day_key < first_day.isoformat():
                    continue
                if last_day is not None and day_key > last_day.isoformat():
                    continue
                b, a = float(rec["bid"]), float(rec["ask"])
                if b <= 0 or a < b:
                    continue
                days_rows.setdefault(day_key, {})[int(t_s)] = (f"{b:g}", f"{a:g}")
    total_days = total_rows = 0
    all_sp: list[float] = []
    f_ts = l_ts = None
    for day_key in sorted(days_rows):
        sec_map = days_rows[day_key]
        base = _day_base_epoch(day_key)
        pairs = sorted(sec_map.items())
        out_file = out_folder / f"{label}_{day_key}.jsonl.gz"
        content = "".join(
            f'{{"ts":{int(base + s)},"bid":{b},"ask":{a}}}\n' for s, (b, a) in pairs
        )
        with gzip.open(out_file, "wt", encoding="utf-8") as gz:
            gz.write(content)
        total_days += 1
        total_rows += len(pairs)
        for _s, (b, a) in pairs[::max(1, len(pairs) // 200)]:
            all_sp.append(float(a) - float(b))
        f_ts = base + pairs[0][0] if f_ts is None else min(f_ts, base + pairs[0][0])
        l_ts = base + pairs[-1][0] if l_ts is None else max(l_ts, base + pairs[-1][0])
    mean_sp = sum(all_sp) / len(all_sp) if all_sp else 0.0
    all_sp.sort()
    med_sp = all_sp[len(all_sp) // 2] if all_sp else 0.0
    return {"days_written": total_days, "rows": total_rows, "first_ts": f_ts, "last_ts": l_ts,
            "mean_spread": mean_sp, "median_spread": med_sp}


def main(argv: list[str] | None = None) -> int:
    today_utc = datetime.now(timezone.utc).date()
    parser = argparse.ArgumentParser(
        description="Get 1-year / custom-range 1-second Bid/Ask gold ticks for Studio (no MT5, no cTrader, ORDERS=0)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--from", dest="date_from", default=None,
                        help="شروع بازه YYYY-MM-DD شامل خود روز (پیش‌فرض: ۳۶۵ روز قبل از --to)")
    parser.add_argument("--to", dest="date_to", default=today_utc.isoformat(),
                        help="پایان بازه YYYY-MM-DD شامل خود روز (پیش‌فرض: تاریخ امروز به UTC)")
    parser.add_argument("--month", default=None,
                        help="فقط یک ماه کامل YYYY-MM مثلاً 2026-10 (برای بارگذاری آسان در استودیو بدون پر شدن رم)")
    parser.add_argument("--resolution", type=int, default=1, choices=(0, 1),
                        help="1 = یک ردیف در هر ثانیه (پیش‌فرض = تیک‌ثانیه)؛ 0 = هر تیک خام")
    parser.add_argument("--label", default=DEFAULT_LABEL, help="پیشوند نام فایل‌ها و نام پوشهٔ خروجی")
    parser.add_argument("--out-dir", type=Path, default=Path.home() / "xau_1s_data",
                        help="پوشهٔ خروجی (.jsonl.gz درون <out-dir>/<label>/ نوشته می‌شود)")
    parser.add_argument("--cache-dir", type=Path, default=Path.home() / "xau_duka_cache",
                        help="پوشهٔ کش فایل‌های هفتگی دانلودشده از گیت‌هاب (قابل ادامه)")
    parser.add_argument("--offline", action="store_true", help="فقط از فایل‌های موجود در --cache-dir تبدیل کن")
    parser.add_argument("--csv-dir", type=Path, default=None,
                        help="به‌جای دانلود خودکار، فایل‌های CSV/CSV.GZ موجود در این پوشه را به فرمت استودیو تبدیل کن")
    args = parser.parse_args(argv)

    if args.month:
        y, m = (int(x) for x in args.month.split("-", 1))
        first_day = date(y, m, 1)
        nxt = date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)
        last_day = nxt - timedelta(days=1)
        # For a month extending past today (e.g. current month), keep up to today UTC.
        if last_day > today_utc:
            last_day = today_utc
    else:
        last_day = date.fromisoformat(args.date_to)
        first_day = date.fromisoformat(args.date_from) if args.date_from else (last_day - timedelta(days=365))
    if first_day > last_day:
        parser.error("--from must not be after --to")

    out_folder = args.out_dir.expanduser() / args.label
    print(f"Range: {first_day} .. {last_day} (inclusive, UTC dates) | resolution={args.resolution} (1=1-second last tick, 0=raw)")
    print("NOTE: source for default download is Dukascopy spot gold (XAUUSD, UTC clock) — NOT Alpari XAUUSD_i.", flush=True)

    if args.csv_dir is not None:
        res = convert_csv_folder(args.csv_dir.expanduser(), first_day, last_day, out_folder, args.label)
    else:
        files = fetch_duka_weeks(first_day, last_day, args.cache_dir, offline=args.offline)
        if not files:
            raise SystemExit("No weekly source files found/downloaded for this date range.")
        res = convert_duka_files(files, first_day, last_day, out_folder, args.label, args.resolution)

    print(f"DONE: wrote {res['days_written']} non-empty day file(s), {res['rows']:,} total rows into {out_folder}")
    if res["first_ts"] is not None and res["last_ts"] is not None:
        print(f"UTC range loaded: {datetime.fromtimestamp(res['first_ts'], tz=timezone.utc).isoformat()} .. "
              f"{datetime.fromtimestamp(res['last_ts'], tz=timezone.utc).isoformat()}")
    print(f"Spread sample mean={res['mean_spread']:.4f}, median={res['median_spread']:.4f} USD/oz")
    print("Clock note: timestamps are UTC epoch seconds (s1_ticks recorder logs use broker chart clock UTC+2/+3 — don't mix them in one run).")
    print("ORDERS=0 | No MT5 needed | No synthetic ticks created")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
