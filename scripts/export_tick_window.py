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


ISO_FULL_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{1,2}):(\d{2})(?::(\d{2}))?")
BARE_HMS_RE = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")


def _tod_from_value(v: Any, day: str):
    """Parse a timestamp-ish value into (seconds-of-day UTC, day_offset vs `day`).

    Epoch floats are read as UTC epoch seconds. Strings may be ISO8601 with or
    without a date, or a bare HH:MM[:SS]. Returns None when unparseable.
    """
    if v is None or isinstance(v, bool):
        return None
    day_dt = datetime.strptime(day, "%Y-%m-%d")
    if isinstance(v, (int, float)):
        if v < 1e9:
            return None
        dt = datetime.fromtimestamp(float(v), tz=timezone.utc)
        st = dt.timetuple()
        off = (dt.date() - day_dt.date()).days
        return float(st.tm_hour * 3600 + st.tm_min * 60 + st.tm_sec) + dt.microsecond / 1e6, off
    s = str(v).strip()
    if not s:
        return None
    try:
        f = float(s)
        if f > 1e9 and all(ch.isdigit() or ch in ".-+eE" for ch in s):
            dt = datetime.fromtimestamp(f, tz=timezone.utc)
            st = dt.timetuple()
            off = (dt.date() - day_dt.date()).days
            return float(st.tm_hour * 3600 + st.tm_min * 60 + st.tm_sec) + dt.microsecond / 1e6, off
    except ValueError:
        pass
    m = ISO_FULL_RE.search(s)
    if m:
        ds, hh, mm, ss = m.groups()
        off = (datetime.strptime(ds, "%Y-%m-%d") - day_dt).days if ds else 0
        return float(int(hh) * 3600 + int(mm) * 60 + int(ss or 0)), off
    m = BARE_HMS_RE.search(s)
    if m:
        hh, mm, ss = m.groups()
        return float(int(hh) * 3600 + int(mm) * 60 + int(ss or 0)), 0
    return None


def _hms_to_ts(day: str, tod_sec: float, day_off: int = 0) -> float:
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    return base + day_off * 86400 + tod_sec


def _norm_side(v: Any) -> str:
    s = str(v or "").upper()
    if "BUY" in s or s == "0":
        return "BUY"
    if "SELL" in s or s == "1":
        return "SELL"
    return s or "?"


def _clamp_day_off(off: int | None) -> int:
    return -1 if (off is not None and off < 0) else (1 if (off is not None and off > 0) else 0)


def scan_trades(reports_dir: Path, day: str, from_hhmm: str, to_hhmm: str):
    """Best-effort extraction of trades overlapping the window from live report JSONs.

    A trade overlaps when [open, close] intersects [from, to) on the clock — this is
    robust against broker timezone offsets. Unreadable report files (e.g. NTFS
    EIO/EINVAL) are skipped and reported, never fatal.
    """
    out: list[dict[str, Any]] = []
    skipped: list[str] = []
    if not reports_dir.exists():
        return out, skipped
    from_sec = float(_hhmm_to_seconds(from_hhmm))
    to_sec = float(_hhmm_to_seconds(to_hhmm))
    open_keys = ("opened_utc", "open_time", "entry_time", "started_utc", "created_utc")
    close_keys = ("closed_utc", "close_time", "exit_time", "exit_utc")
    fallback_keys = ("recorded_utc", "ts", "time", "updated_utc")
    list_keys = ("closed_trades", "recent_trades", "trades", "open_tickets", "positions")

    def first_parsed(row: dict[str, Any], keys):
        for k in keys:
            v = row.get(k)
            parsed = _tod_from_value(v, day)
            if parsed:
                return parsed, str(v)
        return None, None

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
                            open_p, open_raw = first_parsed(row, open_keys)
                            close_p, close_raw = first_parsed(row, close_keys)
                            if open_p is None:
                                open_p, open_raw = first_parsed(row, fallback_keys)
                            if close_p is None:
                                close_p, close_raw = first_parsed(row, fallback_keys)
                            if open_p is None and close_p is None:
                                continue
                            if open_p is None:
                                open_p, open_raw = close_p, close_raw
                            if close_p is None:
                                close_p, close_raw = open_p, open_raw
                            o_tod, o_off = open_p
                            c_tod, c_off = close_p
                            o_clamp = 0.0 if _clamp_day_off(o_off) < 0 else (86400.0 if _clamp_day_off(o_off) > 0 else o_tod)
                            c_clamp = 0.0 if _clamp_day_off(c_off) < 0 else (86400.0 if _clamp_day_off(c_off) > 0 else c_tod)
                            if c_clamp < o_clamp:
                                o_clamp, c_clamp = c_clamp, o_clamp
                            if c_clamp < from_sec or o_clamp >= to_sec:
                                continue
                            out.append({
                                "report": jf.name,
                                "symbol": row.get("symbol") or row.get("sym") or "?",
                                "side": _norm_side(row.get("side") if row.get("side") is not None else row.get("type")),
                                "raw_side": row.get("side") if row.get("side") is not None else row.get("type"),
                                "volume": row.get("total_volume") or row.get("lot") or row.get("volume"),
                                "entry": row.get("avg_entry") or row.get("entry_price") or row.get("open_price"),
                                "exit": row.get("exit_price") or row.get("close_price"),
                                "pnl_usd": row.get("net_pnl_usd") if row.get("net_pnl_usd") is not None else row.get("pnl_usd"),
                                "open_raw": open_raw, "close_raw": close_raw,
                                "open_tod": o_tod, "close_tod": c_tod,
                                "open_day_off": int(o_off or 0), "close_day_off": int(c_off or 0),
                                "raw_keys": sorted(row.keys())[:14],
                            })
                    else:
                        visit(v, depth + 1)
            elif isinstance(obj, list):
                for v in obj:
                    visit(v, depth + 1)

        visit(doc)
    out.sort(key=lambda r: (r.get("open_tod") or 0.0))
    return out, skipped


def _find_tick_file(out_dir: Path, sym: str):
    norm = lambda s: re.sub(r"[^A-Za-z0-9]", "", str(s)).upper()
    target = norm(sym)
    if not target:
        return None
    cands = []
    for p in out_dir.glob("ticks_*.jsonl.gz"):
        stem = norm(p.name[len("ticks_"):-len(".jsonl.gz")])
        if stem == target or stem == target + "I" or target == stem + "I":
            return p
        if target in stem or stem in target:
            cands.append(p)
    return sorted(cands, key=lambda p: len(p.name))[0] if cands else None


def analyze_trades(out_dir: Path, day: str, from_hhmm: str, to_hhmm: str, trades: list[dict[str, Any]]) -> int:
    """Fill each trade dict with MAE/MFE (mid, in price points) from the exported ticks.

    Adverse/favorable excursion are computed for the intersection of [open, close]
    with the exported window; `partial` is set when the trade extends outside it.
    """
    win_start = _parse_hhmm(day, from_hhmm)
    win_end = _parse_hhmm(day, to_hhmm)
    analyzed = 0
    for t in trades:
        o_ts = _hms_to_ts(day, t.get("open_tod") or 0.0, int(t.get("open_day_off") or 0))
        c_ts = _hms_to_ts(day, t.get("close_tod") or 0.0, int(t.get("close_day_off") or 0))
        if c_ts < o_ts:
            o_ts, c_ts = c_ts, o_ts
        partial = bool(t.get("open_day_off") or t.get("close_day_off") or o_ts < win_start or c_ts > win_end)
        try:
            entry = float(t["entry"])
        except (TypeError, ValueError):
            t["mae_mfe"] = {"error": "no entry price"}
            continue
        side = t.get("side")
        tick_path = _find_tick_file(out_dir, t.get("symbol") or "")
        if tick_path is None:
            t["mae_mfe"] = {"error": f"no exported ticks for symbol {t.get('symbol')}"}
            continue
        lo, hi = max(o_ts, win_start), min(c_ts, win_end)
        seg, pre_entry = [], []
        try:
            with gzip.open(tick_path, "rt", encoding="utf-8") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                        ts = float(row["ts"]); bid = float(row["bid"]); ask = float(row["ask"])
                    except Exception:
                        continue
                    if lo <= ts <= hi:
                        seg.append((ts, bid, ask))
                    elif ts < o_ts and ts >= o_ts - 60.0:
                        pre_entry.append((ts, bid, ask))
        except Exception as e:
            t["mae_mfe"] = {"error": f"cannot read {tick_path.name}: {e}"}
            continue
        if not seg:
            t["mae_mfe"] = {"error": "no ticks in trade/window intersection", "partial": True}
            continue
        mae = mfe = 0.0
        for ts, bid, ask in seg:
            mid = 0.5 * (bid + ask)
            if side == "SELL":
                adverse, favorable = mid - entry, entry - mid
            else:
                adverse, favorable = entry - mid, mid - entry
            mae = max(mae, adverse)
            mfe = max(mfe, favorable)
        e_ts, e_bid, e_ask = seg[0]
        frozen_60s = None
        if pre_entry:
            suffix = 0
            prev = None
            for ts, bid, ask in reversed(pre_entry):
                if prev is None or (bid, ask) == prev:
                    suffix += 1
                    prev = (bid, ask)
                else:
                    break
            frozen_60s = suffix - 1
        t["mae_mfe"] = {
            "ticks_in_intersection": len(seg),
            "partial_window": partial,
            "mae_points": round(mae, 8),
            "mfe_points": round(mfe, 8),
            "spread_at_entry": round(e_ask - e_bid, 8),
            "frozen_ticks_60s_before_entry": frozen_60s,
            "adverse_pct_of_price": round(mae / entry * 100.0, 4) if entry else None,
        }
        analyzed += 1
    return analyzed


def main() -> int:
    ap = argparse.ArgumentParser(description="Export a compact 1-second tick window (read-only).")
    ap.add_argument("--day", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"), help="UTC day YYYY-MM-DD (default: today)")
    ap.add_argument("--from", dest="from_hhmm", default="16:30", help="window start HH:MM (UTC), default 16:30")
    ap.add_argument("--to", dest="to_hhmm", default="17:15", help="window end HH:MM (UTC), default 17:15")
    ap.add_argument("--out", default="", help="output dir (default reports/analysis/<day>_<from>-<to>)")
    ap.add_argument("--symbols", default="", help="comma-separated symbol filter (default: all recorded)")
    ap.add_argument("--max-rows", type=int, default=400_000, help="keep at most this many raw rows total (default 400k)")
    ap.add_argument("--logs-dir", default="", help="where s1_ticks_*.jsonl live (default: <repo>/logs; e.g. point at the NTFS archive read-only)")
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

    logs_dir = Path(args.logs_dir).expanduser() if args.logs_dir else ROOT / "logs"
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
    mae_n = analyze_trades(out_dir, args.day, args.from_hhmm, args.to_hhmm, trades)
    (out_dir / "trades_window.json").write_text(json.dumps(trades, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["total_rows_kept"] = grand_rows
    summary["raw_bytes_written"] = raw_bytes
    summary["trades_in_window"] = len(trades)
    summary["mae_mfe_analyzed"] = mae_n
    summary["skipped_report_files"] = skipped_files
    if skipped_files:
        print(f"WARNING: skipped unreadable report files (filesystem errors): {', '.join(skipped_files)}")
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nTrades overlapping window (from reports): {len(trades)} | MAE/MFE analyzed: {mae_n}")
    for t in trades:
        m = t.get("mae_mfe") or {}
        if "error" in m:
            extra = f"mae/mfe: {m['error']}"
        else:
            extra = (
                f"MAE={m['mae_points']:.5f} MFE={m['mfe_points']:.5f} "
                f"spr@entry={m['spread_at_entry']:.5f} frozen60s={m['frozen_ticks_60s_before_entry']} partial={m['partial_window']}"
            )
        print(f"  {str(t.get('open_raw')):22s} {str(t['symbol']):16s} {t.get('side')} vol={t.get('volume')} pnl={t.get('pnl_usd')} | {extra} [{t['report']}]")
    print(f"\nWritten to: {out_dir}")
    print(f"Total kept rows: {grand_rows} | raw+buckets bytes: {raw_bytes/1e6:.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
