#!/usr/bin/env python3
"""Export a compact 1-second tick window (+ trading context) for offline analysis.

Read-only. Never sends orders, never touches MT5. Produces, under
reports/analysis/<day>_<from>-<to>/ :

  ticks_<SYM>.jsonl.gz     raw {"ts":..,"bid":..,"ask":..} rows inside the window (all symbols)
  buckets5s_<SYM>.jsonl.gz 5-second OHLC(mid) + spread aggregates per symbol
  summary.json             per-symbol stats (ticks, range, spread, frozen ticks, realized vol)
  trades_window.json       closed/open trades whose timestamp falls inside the window (best effort)

The window uses UTC clock time on the recorded epoch timestamps — the same frame
`audit_candle_trend_models.py --day` uses. Sizes are guarded by --max-rows; if the
window is huge, every k-th tick is kept and the stride is recorded in summary.json
(nothing is silently dropped).

Example (on the machine that records logs/):
  python3 scripts/export_tick_window.py --day 2026-11-30 --from 16:30 --to 17:15
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TICK_FILE_RE = re.compile(r"^s1_ticks_(.+?)_\d{8}")
ISO_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?")


def _parse_hhmm(day: str, hhmm: str) -> float:
    return datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()


def _safe_name(sym: str) -> str:
    return re.sub(r"\s+", "_", sym).strip("_")


def explore(logs_dir: Path) -> dict[str, list[Path]]:
    by_sym: dict[str, list[Path]] = {}
    if not logs_dir.exists():
        return by_sym
    for p in sorted(logs_dir.glob("s1_ticks_*.jsonl")):
        if p.stat().st_size == 0:
            continue
        m = TICK_FILE_RE.match(p.name)
        if not m:
            continue
        by_sym.setdefault(m.group(1), []).append(p)
    return by_sym


def _hhmm_to_seconds(hhmm: str) -> int:
    hh, mm = hhmm.split(":")[:2]
    return int(hh) * 3600 + int(mm) * 60


def scan_trades(
    reports_dir: Path,
    day: str,
    from_hhmm: str,
    to_hhmm: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Best-effort extraction of trades overlapping the window from live report JSONs.

    Matches on time-of-day (HH:MM:SS) inside [from, to) plus date equality when a date is
    present — robust against broker timezone offsets. Unreadable report files (e.g. NTFS
    EIO/EINVAL) are skipped and reported, never fatal.
    """
    out: list[dict[str, Any]] = []
    skipped: list[str] = []
    if not reports_dir.exists():
        return out, skipped
    from_sec = _hhmm_to_seconds(from_hhmm)
    to_sec = _hhmm_to_seconds(to_hhmm)
    ts_keys = ("closed_utc", "opened_utc", "recorded_utc", "ts", "time", "close_time", "open_time")
    list_keys = ("closed_trades", "recent_trades", "trades", "open_tickets", "positions")
    tod_re = re.compile(r"(\d{4}-\d{2}-\d{2})?[T ]?(\d{1,2}):(\d{2})(?::(\d{2}))?")

    def row_window_match(row: dict[str, Any]) -> tuple[bool, str | None]:
        for k in ts_keys:
            v = row.get(k)
            if v is None:
                continue
            tod: int | None = None
            date_ok = True
            raw: str | None = None
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 1e9:
                dt = datetime.fromtimestamp(float(v), tz=timezone.utc)
                tod = dt.hour * 3600 + dt.minute * 60 + dt.second
                date_ok = dt.strftime("%Y-%m-%d") == day
                raw = dt.strftime("%H:%M:%S")
            elif isinstance(v, str):
                m = tod_re.search(v)
                if not m:
                    continue
                dstr, hh, mm, ss = m.groups()
                tod = int(hh) * 3600 + int(mm) * 60 + int(ss or 0)
                if dstr:
                    date_ok = dstr == day
                raw = ((dstr + " ") if dstr else "") + f"{int(hh):02d}:{int(mm):02d}:{int(ss or 0):02d}"
            if tod is not None and from_sec <= tod < to_sec and date_ok:
                return True, raw
        return False, None

    for jf in sorted(reports_dir.glob("*.json")):
        try:
            doc = json.loads(jf.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            skipped.append(jf.name)
            continue

        def visit(obj: Any, depth: int = 0) -> None:
            if depth > 3:
                return
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if isinstance(v, list) and any(lk in k.lower() for lk in list_keys):
                        for row in v:
                            if not isinstance(row, dict):
                                continue
                            ok, raw = row_window_match(row)
                            if not ok:
                                continue
                            out.append({
                                "report": jf.name,
                                "symbol": row.get("symbol") or row.get("sym") or "?",
                                "side": row.get("side") or row.get("type") or "?",
                                "volume": row.get("total_volume") or row.get("lot") or row.get("volume"),
                                "entry": row.get("avg_entry") or row.get("entry_price") or row.get("open_price"),
                                "exit": row.get("exit_price") or row.get("close_price"),
                                "pnl_usd": row.get("net_pnl_usd") if row.get("net_pnl_usd") is not None else row.get("pnl_usd"),
                                "ts_raw": raw,
                                "raw_keys": sorted(row.keys())[:12],
                            })
                    else:
                        visit(v, depth + 1)
            elif isinstance(obj, list):
                for v in obj:
                    visit(v, depth + 1)

        visit(doc)
    out.sort(key=lambda r: str(r.get("ts_raw") or ""))
    return out, skipped


def main() -> int:
    ap = argparse.ArgumentParser(description="Export a compact 1-second tick window (read-only).")
    ap.add_argument("--day", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"), help="UTC day YYYY-MM-DD (default: today)")
    ap.add_argument("--from", dest="from_hhmm", default="16:30", help="window start HH:MM (UTC), default 16:30")
    ap.add_argument("--to", dest="to_hhmm", default="17:15", help="window end HH:MM (UTC), default 17:15")
    ap.add_argument("--out", default="", help="output dir (default reports/analysis/<day>_<from>-<to>)")
    ap.add_argument("--symbols", default="", help="comma-separated symbol filter (default: all recorded)")
    ap.add_argument("--max-rows", type=int, default=400_000, help="keep at most this many raw rows total (default 400k)")
    args = ap.parse_args()

    try:
        start = _parse_hhmm(args.day, args.from_hhmm)
        end = _parse_hhmm(args.day, args.to_hhmm)
    except ValueError:
        print(f"Bad --day/--from/--to: {args.day} {args.from_hhmm}-{args.to_hhmm}", file=sys.stderr)
        return 2
    if end <= start:
        print("--to must be after --from", file=sys.stderr)
        return 2

    logs_dir = ROOT / "logs"
    tag = f"{args.day}_{args.from_hhmm.replace(':', '')}-{args.to_hhmm.replace(':', '')}"
    out_dir = Path(args.out) if args.out else ROOT / "reports" / "analysis" / tag
    out_dir.mkdir(parents=True, exist_ok=True)

    wanted = {s.strip().upper() for s in args.symbols.split(",") if s.strip()} if args.symbols else None
    files_by_sym = explore(logs_dir)
    if not files_by_sym:
        print(f"No tick files under {logs_dir} — run this on the recording machine.", file=sys.stderr)
        return 1

    # Pass 1: count rows in window to decide stride if needed
    per_sym_rows: dict[str, int] = {}
    for sym, files in files_by_sym.items():
        if wanted and sym.upper() not in wanted:
            continue
        n = 0
        for f in files:
            with f.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        ts = float(json.loads(s).get("ts", 0.0))
                    except Exception:
                        continue
                    if start <= ts < end:
                        n += 1
        per_sym_rows[sym] = n

    total_est = sum(per_sym_rows.values())
    stride = 1
    if total_est > args.max_rows:
        stride = math.ceil(total_est / args.max_rows)
    print(f"Window {args.day} {args.from_hhmm}-{args.to_hhmm} UTC | symbols={len(per_sym_rows)} | rows~{total_est} | stride={stride}")

    summary: dict[str, Any] = {
        "day": args.day, "from_utc": args.from_hhmm, "to_utc": args.to_hhmm,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stride": stride, "total_rows_est": total_est, "symbols": {},
    }
    raw_bytes = 0
    grand_rows = 0

    for sym, files in files_by_sym.items():
        if wanted and sym.upper() not in wanted:
            continue
        safe = _safe_name(sym)
        raw_path = out_dir / f"ticks_{safe}.jsonl.gz"
        buck_path = out_dir / f"buckets5s_{safe}.jsonl.gz"
        rows = kept = 0
        buckets: dict[int, list[float]] = {}
        mid_open = None
        high = low = None
        sum_spr = 0.0
        max_spr = 0.0
        prev_q = None
        frozen = 0
        deltas: list[float] = []
        prev_mid = None
        first_ts = last_ts = None

        with gzip.open(raw_path, "wt", encoding="utf-8") as raw_fh, gzip.open(buck_path, "wt", encoding="utf-8") as buck_fh:
            for f in files:
                with f.open("r", encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        s = line.strip()
                        if not s:
                            continue
                        try:
                            row = json.loads(s)
                            ts = float(row["ts"]); bid = float(row["bid"]); ask = float(row["ask"])
                        except Exception:
                            continue
                        if not (start <= ts < end):
                            continue
                        rows += 1
                        if (rows - 1) % stride != 0:
                            continue
                        kept += 1
                        mid = 0.5 * (bid + ask)
                        spr = ask - bid
                        if first_ts is None:
                            first_ts = ts
                            mid_open = mid
                            high = low = mid
                        else:
                            high = max(high, mid) if high is not None else mid
                            low = min(low, mid) if low is not None else mid
                        last_ts = ts
                        sum_spr += spr
                        max_spr = max(max_spr, spr)
                        if prev_q == (bid, ask):
                            frozen += 1
                        prev_q = (bid, ask)
                        if prev_mid is not None and prev_mid > 0:
                            deltas.append((mid - prev_mid) / prev_mid)
                        prev_mid = mid
                        raw_fh.write(json.dumps({"ts": ts, "bid": bid, "ask": ask}, separators=(",", ":")) + "\n")
                        b = int(ts // 5) * 5
                        bk = buckets.get(b)
                        if bk is None:
                            buckets[b] = [mid, mid, mid, mid, spr, spr, 1]
                        else:
                            bk[1] = max(bk[1], mid); bk[2] = min(bk[2], mid); bk[3] = mid
                            bk[4] += spr; bk[5] = max(bk[5], spr); bk[6] += 1
            for b in sorted(buckets):
                o, h, l, c, ss, ms, n = buckets[b]
                buck_fh.write(json.dumps({
                    "ts": b, "o": round(o, 8), "h": round(h, 8), "l": round(l, 8), "c": round(c, 8),
                    "avg_spread": round(ss / n, 8), "max_spread": round(ms, 8), "ticks": n,
                }, separators=(",", ":")) + "\n")

        raw_bytes += raw_path.stat().st_size + buck_path.stat().st_size
        grand_rows += kept
        span = (last_ts - first_ts) if (first_ts and last_ts) else 0.0
        vol = (math.sqrt(sum(d * d for d in deltas) / len(deltas)) if deltas else 0.0)
        mid_close = prev_mid
        chg_pct = ((mid_close - mid_open) / mid_open * 100.0) if (mid_open and mid_close) else 0.0
        summary["symbols"][sym] = {
            "rows_in_window": rows, "kept": kept,
            "first_utc": datetime.fromtimestamp(first_ts, tz=timezone.utc).strftime("%H:%M:%S") if first_ts else None,
            "last_utc": datetime.fromtimestamp(last_ts, tz=timezone.utc).strftime("%H:%M:%S") if last_ts else None,
            "span_sec": round(span, 1),
            "mid_open": mid_open, "mid_close": mid_close, "mid_high": high, "mid_low": low,
            "change_pct": round(chg_pct, 4),
            "avg_spread": round(sum_spr / kept, 8) if kept else 0.0, "max_spread": max_spr,
            "frozen_ticks": frozen, "tick_vol_std": round(vol, 8),
            "raw_file": raw_path.name, "buckets5s_file": buck_path.name,
        }
        print(f"  {sym:22s} rows={rows:6d} kept={kept:6d} chg={chg_pct:+.3f}% avgSpr={summary['symbols'][sym]['avg_spread']:.5f} frozen={frozen}")

    trades, skipped_files = scan_trades(ROOT / "reports" / "paper_live", args.day, args.from_hhmm, args.to_hhmm)
    (out_dir / "trades_window.json").write_text(json.dumps(trades, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["total_rows_kept"] = grand_rows
    summary["raw_bytes_written"] = raw_bytes
    summary["trades_in_window"] = len(trades)
    summary["skipped_report_files"] = skipped_files
    if skipped_files:
        print(f"WARNING: skipped unreadable report files (filesystem errors): {', '.join(skipped_files)}")
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nTrades overlapping window (from reports): {len(trades)}")
    for t in trades:
        print(f"  {t['ts_raw']} {str(t['symbol']):16s} {t.get('side')} vol={t.get('volume')} pnl={t.get('pnl_usd')} [{t['report']}]")
    print(f"\nWritten to: {out_dir}")
    print(f"Total kept rows: {grand_rows} | raw+buckets bytes: {raw_bytes/1e6:.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
