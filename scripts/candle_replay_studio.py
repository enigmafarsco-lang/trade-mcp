#!/usr/bin/env python3
"""Read-only graphical replay for one-candle Alpari gold research (ORDERS=0)."""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from array import array
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from trade_mcp import scalp_motor  # noqa: E402
from trade_mcp.candle_replay import (  # noqa: E402
    MAX_LOCAL_TICKS,
    TIMEFRAMES,
    Tick,
    aggregate_ticks,
    discover_local_tick_files,
    discovery_search_paths,
    hour_range_rows,
    load_local_tick_files,
    optimize_settings,
    parse_allowed_times,
    parse_tick_text,
    report_matrix,
    selection_payload,
    timeframe_matrix,
)

PAGE = ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html"


def _parse_settings(payload: dict) -> dict:
    """Shared settings parser for /api/replay and /api/report."""
    return {
        "body_threshold": float(payload.get("body_threshold", 1.0)),
        "body_ratio": float(payload.get("body_ratio", 0.75)),
        "min_body": float(payload.get("min_body", 0.5)),
        "stop_buffer": float(payload.get("stop_buffer", 0.05)),
        "atr_multiple": float(payload.get("atr_multiple", 1.0)),
        "lot": float(payload.get("lot", 0.01)),
        "usd_per_price_unit_per_lot": float(payload.get("usd_per_price_unit_per_lot", 100.0)),
        "commission_round_turn_per_lot": float(payload.get("commission_round_turn_per_lot", 0.0)),
        "speed_filter_enabled": bool(payload.get("speed_filter_enabled", False)),
        "speed_lookback_ticks": int(payload.get("speed_lookback_ticks", 3)),
        "minimum_speed": float(payload.get("minimum_speed", 0.8)),
        "speed_window_seconds": float(payload.get("speed_window_seconds", 15.0)),
        "allowed_windows": parse_allowed_times(payload.get("allowed_hours")),
        "max_entry_pct": float(payload.get("max_entry_pct", 100.0)),
        "confirm_ticks": int(payload.get("confirm_ticks", 0)),
        "min_entry_delay_seconds": float(payload.get("min_entry_delay_seconds", 0.0)),
        "min_entry_tick": int(payload.get("min_entry_tick") or 0),
        "min_instant_speed": float(payload.get("min_instant_speed") or 0) or None,
        "min_instant_speed_from_tick": int(payload.get("min_instant_speed_from_tick") or 1),
        "avg_speed_from_tick": int(payload.get("avg_speed_from_tick") or 0),
        "avg_speed_to_tick": int(payload.get("avg_speed_to_tick") or 0),
        "min_avg_speed": float(payload.get("min_avg_speed") or 0) or None,
        "cfar_trade_enabled": bool(payload.get("cfar_trade_enabled", False)),
        "cfar_diff_threshold": float(payload.get("cfar_diff_threshold") or 0),
        "cfar_exit_diff_threshold": (
            float(payload["cfar_exit_diff_threshold"])
            if payload.get("cfar_exit_diff_threshold") is not None
            else None
        ),
        "cfar_window": int(payload.get("cfar_window") or 50),
        "cfar_guard": 5 if payload.get("cfar_guard") is None else int(payload.get("cfar_guard")),
        "cfar_alpha": float(payload.get("cfar_alpha") or 3),
        "direction_lookback_ticks": (
            int(payload["direction_lookback_ticks"])
            if payload.get("direction_lookback_ticks") is not None
            else 4
        ),
        "cfar_confirm_ticks": (
            int(payload["cfar_confirm_ticks"])
            if payload.get("cfar_confirm_ticks") is not None
            else 1
        ),
        "slope_mode": str(payload.get("slope_mode") or "gradient"),
        "signal_source": str(payload.get("signal_source") or "price"),
        "invert_direction": bool(payload.get("invert_direction", False)),
        "cross_mode": bool(payload.get("cross_mode", False)),
        "ma_diff_min": (float(payload["ma_diff_min"]) if payload.get("ma_diff_min") is not None else None),
        "ma_diff_exit_min": (float(payload["ma_diff_exit_min"]) if payload.get("ma_diff_exit_min") is not None else None),
        "ma_grad_flip_ticks": (int(payload["ma_grad_flip_ticks"]) if payload.get("ma_grad_flip_ticks") is not None else None),
        "ma_grad_flip_reentry_on": bool(payload.get("ma_grad_flip_reentry_on", False)),
        "ma_grad_flip_reentry_points": (int(payload["ma_grad_flip_reentry_points"]) if payload.get("ma_grad_flip_reentry_points") is not None else None),
        "ma3_ma1_exit_on": bool(payload.get("ma3_ma1_exit_on", False)),
        "ma3_ma1_exit_k": (int(payload["ma3_ma1_exit_k"]) if payload.get("ma3_ma1_exit_k") is not None else None),
        "child_trade_on": bool(payload.get("child_trade_on", False)),
        "child_profit_ticks": (int(payload["child_profit_ticks"]) if payload.get("child_profit_ticks") is not None else None),
        "child_profit_usd": (float(payload["child_profit_usd"]) if payload.get("child_profit_usd") is not None else None),
        "ma3_period": int(payload.get("ma3_period") or 20),
        "ma3_var_period": int(payload.get("ma3_var_period") or 20),
        "ma_flip_entry": bool(payload.get("ma_flip_entry", False)),
        "nocross_entry_on": bool(payload.get("nocross_entry_on", False)),
        "nocross_entry_ma3_ma2_ticks": (int(payload["nocross_entry_ma3_ma2_ticks"]) if payload.get("nocross_entry_ma3_ma2_ticks") is not None else None),
        "nocross_entry_ma3_ma1_ticks": (int(payload["nocross_entry_ma3_ma1_ticks"]) if payload.get("nocross_entry_ma3_ma1_ticks") is not None else None),
        "nocross_start_on": bool(payload.get("nocross_start_on", False)),
        "nocross_start_ma3_ma2_ticks": (int(payload["nocross_start_ma3_ma2_ticks"]) if payload.get("nocross_start_ma3_ma2_ticks") is not None else None),
        "nocross_start_ma3_ma1_ticks": (int(payload["nocross_start_ma3_ma1_ticks"]) if payload.get("nocross_start_ma3_ma1_ticks") is not None else None),
        "grad_avg_n": int(payload.get("grad_avg_n") or 50),
        "grad_sum_points": (int(payload["grad_sum_points"]) if payload.get("grad_sum_points") is not None else None),
        "grad_sum_threshold": (float(payload["grad_sum_threshold"]) if payload.get("grad_sum_threshold") is not None else None),
        "grad_sum_acc_on": bool(payload.get("grad_sum_acc_on", False)),
        "ma4_period": int(payload.get("ma4_period") or 20),
        "grad4_avg_n": int(payload.get("grad4_avg_n") or 50),
        "grad4_sum_points": (int(payload["grad4_sum_points"]) if payload.get("grad4_sum_points") is not None else None),
        "grad4_threshold": (float(payload["grad4_threshold"]) if payload.get("grad4_threshold") is not None else None),
        "grad_sum_delay_points": (int(payload["grad_sum_delay_points"]) if payload.get("grad_sum_delay_points") is not None else None),
        "grad_sum_delay_pct": (float(payload["grad_sum_delay_pct"]) if payload.get("grad_sum_delay_pct") is not None else None),
        "ma_grad_min": (float(payload["ma_grad_min"]) if payload.get("ma_grad_min") is not None else None),
        "ma_grad_max": (float(payload["ma_grad_max"]) if payload.get("ma_grad_max") is not None else None),
        "ma_cfar_max_diff": (float(payload["ma_cfar_max_diff"]) if payload.get("ma_cfar_max_diff") is not None else None),
        "ma2_cfar_diff_min": (float(payload["ma2_cfar_diff_min"]) if payload.get("ma2_cfar_diff_min") is not None else None),
        "ma2_cfar_diff_max": (float(payload["ma2_cfar_diff_max"]) if payload.get("ma2_cfar_diff_max") is not None else None),
        "stop_loss_usd": (float(payload["stop_loss_usd"]) if payload.get("stop_loss_usd") is not None else None),
        "ma_grad_exit": (float(payload["ma_grad_exit"]) if payload.get("ma_grad_exit") is not None else None),
        "ma_period": (
            int(payload["ma_period"])
            if payload.get("ma_period") is not None
            else 20
        ),
        "ma_exit_period": (
            int(payload["ma_exit_period"])
            if payload.get("ma_exit_period") is not None
            else None
        ),
        "ma_exit_on": bool(payload.get("ma_exit_on", True)),
        "ma_dir_align_entry": bool(payload.get("ma_dir_align_entry", False)),
        "ma_dir_oppose_entry": bool(payload.get("ma_dir_oppose_entry", False)),
        "ma_exit_grad_min": (float(payload["ma_exit_grad_min"]) if payload.get("ma_exit_grad_min") is not None else None),
        "ma_exit_gate_on": bool(payload.get("ma_exit_gate_on", False)),
        "ma_exit_grad_lookback": (int(payload["ma_exit_grad_lookback"]) if payload.get("ma_exit_grad_lookback") is not None else None),
        "ma_grad_exit_on": bool(payload.get("ma_grad_exit_on", False)),
    }


def _import_row(row: object) -> Tick | None:
    try:
        if isinstance(row, dict):
            ts, bid, ask = float(row["ts"]), float(row["bid"]), float(row["ask"])
        elif isinstance(row, (list, tuple)) and len(row) >= 3:
            ts, bid, ask = float(row[0]), float(row[1]), float(row[2])
        else:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(ts) and math.isfinite(bid) and math.isfinite(ask)):
        return None
    if ts <= 0 or bid <= 0 or ask < bid:
        return None
    return Tick(ts, bid, ask)


def _history_docs(text: str) -> list[list[Tick]]:
    """Split a history file into per-document tick lists.

    Handles multi-document concatenated JSON (the studio's own selection exports:
    ``{"selection": ..., "quotes": [...]}``, day wrappers: ``{"ticks": [...]}``,
    single tick rows), and falls back to JSONL / CSV lines. Documents with no
    usable ticks are skipped. Always returns one list per data document so day
    boundaries stay known for stitching and seam lines.
    """
    dec = json.JSONDecoder()
    docs: list[list[Tick]] = []
    i = 0
    parsed_any = False
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        try:
            obj, j = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            parsed_any = False
            docs = []
            break
        parsed_any = True
        i = j
        rows: object
        if isinstance(obj, dict):
            if isinstance(obj.get("ticks"), list):
                rows = obj["ticks"]
            elif isinstance(obj.get("quotes"), list):
                rows = obj["quotes"]
            elif "ts" in obj:
                rows = [obj]
            else:
                rows = []
        elif isinstance(obj, (list, tuple)) and obj and not isinstance(obj[0], (list, tuple, dict)):
            rows = [obj]
        else:
            rows = obj
        ticks: list[Tick] = []
        if isinstance(rows, list):
            for row in rows:
                tick = _import_row(row)
                if tick is not None:
                    ticks.append(tick)
        if ticks:
            docs.append(ticks)
    if parsed_any:
        return docs
    # fallback: JSONL or CSV lines (ts,bid,ask)
    ticks = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        row: object
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            parts = [piece.strip() for piece in line.split(",")]
            row = parts if len(parts) >= 3 else None
        tick = _import_row(row) if row is not None else None
        if tick is not None:
            ticks.append(tick)
    return [ticks] if ticks else []


def _gunzip_limited(raw: bytes, max_bytes: int = 256 * 1024 * 1024) -> bytes:
    """Decompress a gzip upload while bounding the uncompressed size (256 MiB)."""
    out = bytearray()
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
        while len(out) <= max_bytes:
            chunk = gz.read(1024 * 1024)
            if not chunk:
                break
            out.extend(chunk)
    if len(out) > max_bytes:
        raise ValueError("decompressed file is larger than 256 MiB (file is too large)")
    return bytes(out)


def _parse_history_text(text: str, name: str, max_ticks: int = MAX_LOCAL_TICKS) -> tuple[list[Tick], int]:
    """Parse an imported history file into one flat tick list.

    Returns (ticks, bad_lines); raises ValueError when the file has no tick rows.
    Supports recorder JSONL (.jsonl/.jsonl.gz), concatenated JSON documents,
    studio selection exports, CSV/TSV, and MT5 <DATE>/<TIME>/<BID>/<ASK> exports.
    """
    if name.lower().endswith(".candles.json"):
        sibling = name[: -len(".candles.json")] + ".jsonl.gz"
        raise ValueError(
            f"{name} فایل OHLC کندل است و تیک ندارد — فایل تیک همان روز "
            f"({sibling}) یا پوشهٔ تاریخچه را انتخاب کن"
        )
    _head = text[:800].lower()
    _sep = any(ch in _head for ch in (",", "\t", ";"))
    if (
        _sep
        and not re.search(r"\bbid\b|\bask\b", _head)
        and re.search(r"(^|[,;\t])[\s\"']*(open|high|low|close)[\s\"']*([,;\t]|$)", _head)
    ):
        raise ValueError(
            f"{name} فایل کندل OHLC است (ستون‌های open/high/low/close) و تیک bid/ask ندارد — "
            "اگر آن را به‌جای تیک بارگذاری کنی، open به‌جای bid و high به‌جای ask خوانده می‌شود و "
            "کندل‌ها/اسپرد/رنگ‌ها و معامله‌های اسکالپ همه اشتباه می‌شوند؛ "
            "فایل تیک همان ماه (ticks.csv.gz یا .jsonl.gz با ts/bid/ask) را بارگذاری کن"
        )
    clean = name.lower().removesuffix(".gz")
    if clean.endswith((".jsonl", ".ndjson")):
        try:
            fresh, bad_lines = parse_tick_text(text, name, max_ticks=max_ticks)
            if fresh:
                return fresh, bad_lines
        except ValueError:
            pass
    docs = _history_docs(text)
    fresh = [tick for doc in docs for tick in doc]
    if fresh:
        return fresh, 0
    try:
        fresh, bad_lines = parse_tick_text(text, name, max_ticks=max_ticks)
        if fresh:
            return fresh, bad_lines
    except ValueError as exc:
        msg = str(exc)
        if "OHLC" in msg or "OHLC" in text[:400]:
            sibling = name + ".jsonl.gz"
            raise ValueError(
                f"{name}: فایل OHLC کندل است و تیک ندارد — فایل تیک همان روز ({sibling}) یا فایل .jsonl.gz تیک را انتخاب کن"
            ) from None
        raise ValueError(
            f"{name}: در این فایل ردیف تیک bid/ask معتبر پیدا نشد ({msg}) — "
            "فایل باید تیک خام (.jsonl یا .jsonl.gz با ts/bid/ask یا CSV/TSV اکسپورت تیک MT5 با ستون‌های <BID> و <ASK>) باشد؛ "
            "فایل OHLC کندل (.candles.json یا OHLC .jsonl.gz) تیک ندارد"
        ) from None
    raise ValueError(f"no tick rows found in {name}")



_DATE_ISO_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
_DATE_YMD_RE = re.compile(r"(?<!\d)(20\d{6})(?!\d)")


class _HistoryLimitExceeded(Exception):
    pass


def _valid_day_from_name(name: str) -> str | None:
    """Extract YYYY-MM-DD from a tick day filename without opening the file."""
    for m in _DATE_ISO_RE.finditer(name):
        ds = m.group(1)
        try:
            date.fromisoformat(ds)
            return ds
        except ValueError:
            continue
    m = _DATE_YMD_RE.search(name)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y%m%d").date().isoformat()
        except ValueError:
            return None
    return None


def history_external_roots(home: Path, tick_dirs: list[Path] | None = None) -> list[Path]:
    """Shallow candidate roots for downloaded tick months (never raw CSV caches)."""
    cands: list[Path] = []
    try:
        for p in sorted(home.glob("xau_m*")):
            if p.is_dir():
                cands.append(p)
    except OSError:
        pass
    default_out = home / "xau_1s_data"
    if default_out.is_dir():
        cands.append(default_out)
    for d in tick_dirs or []:
        dp = Path(d).expanduser()
        if dp.is_dir():
            cands.append(dp)
    out: list[Path] = []
    seen: set[Path] = set()
    for c in cands:
        try:
            r = c.resolve()
        except OSError:
            continue
        if r in seen or r.name == "weekly" or "xau_duka_cache" in r.parts:
            continue
        seen.add(r)
        out.append(r)
    return out


def _day_files_in(d: Path) -> list[tuple[str, Path]]:
    res: list[tuple[str, Path]] = []
    try:
        items = sorted(d.iterdir(), key=lambda x: x.name)
    except OSError:
        return res
    for fp in items:
        try:
            if not fp.is_file():
                continue
        except OSError:
            continue
        low = fp.name.lower()
        if ".candles." in low or not (low.endswith(".jsonl") or low.endswith(".jsonl.gz")):
            continue
        ds = _valid_day_from_name(fp.name)
        if ds:
            res.append((ds, fp.resolve()))
    return res


def scan_external_history(
    home: Path, tick_dirs: list[Path] | None = None,
) -> tuple[list[dict], list[str], dict[str, Path]]:
    """Build month/day tree entries from file names + sizes only (zero gunzip reads).

    Returns (entries, indexed_root_strings, key_to_path). Each entry represents one
    day file (doc=0) and is loaded from disk lazily only when selected by the user.
    """
    entries: list[dict] = []
    path_map: dict[str, Path] = {}
    seen_files: set[Path] = set()
    used_roots: list[str] = []
    for root in history_external_roots(home, tick_dirs):
        dirs = [root]
        try:
            for ch in sorted(root.iterdir(), key=lambda x: x.name):
                if ch.is_dir() and not ch.name.startswith(".") and ch.name.lower() not in ("other", "cache"):
                    dirs.append(ch)
        except OSError:
            pass
        root_found = 0
        for d in dirs:
            for ds, fp in _day_files_in(d):
                if fp in seen_files:
                    continue
                seen_files.add(fp)
                y, m, dd = (int(x) for x in ds.split("-"))
                start = datetime(y, m, dd, tzinfo=timezone.utc).timestamp()
                tag = d.name if d != root else root.name
                key = str(fp)
                path_map[key] = fp
                entries.append({
                    "file": key, "doc": 0, "start": start, "end": start + 86399,
                    "ticks": None, "date": ds, "label": fp.name, "tag": tag, "ext": True,
                })
                root_found += 1
        if root_found:
            used_roots.append(str(root))
    return entries, used_roots, path_map


def _day_cache_paths(fp: Path, home: Path) -> tuple[Path, Path]:
    h = hashlib.sha1(str(fp).encode("utf-8")).hexdigest()[:20]
    d = home / ".tick_cache"
    return d / f"hist_{h}.bin", d / f"hist_{h}.json"


def _read_day_ticks_fast(fp: Path, max_ticks: int, cache_home: Path) -> tuple[list[Tick], int]:
    """Read one local day tick file (.jsonl/.jsonl.gz) quickly, with a binary cache."""
    try:
        st = fp.stat()
    except OSError:
        raise ValueError(f"فایل پیدا نشد: {fp.name}") from None
    bin_p, meta_p = _day_cache_paths(fp, cache_home)
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        n = int(meta.get("n", -1))
        if meta.get("size") == st.st_size and meta.get("mtime_ns") == st.st_mtime_ns and n >= 0:
            if n > max_ticks:
                raise _HistoryLimitExceeded()
            buf = bin_p.read_bytes()
            if len(buf) == n * 24:
                arr = array("d")
                arr.frombytes(buf)
                return list(map(Tick, arr[0::3], arr[1::3], arr[2::3])), int(meta.get("bad", 0))
    except _HistoryLimitExceeded:
        raise
    except Exception:
        pass

    ticks: list[Tick] = []
    bad = 0
    opener = gzip.open if fp.name.lower().endswith(".gz") else open
    try:
        with opener(fp, "rt", encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                if not line.strip():
                    continue
                if len(ticks) >= max_ticks:
                    raise _HistoryLimitExceeded()
                try:
                    r = json.loads(line)
                    if isinstance(r, dict) and "ts" in r and "bid" in r and "ask" in r:
                        ts = float(r["ts"])
                        bid = float(r["bid"])
                        ask = float(r["ask"])
                    else:
                        t = _import_row(r)
                        if t is None:
                            bad += 1
                            continue
                        ticks.append(t)
                        continue
                    if ts > 1e11:
                        ts *= 0.001
                    if ts > 0 and bid > 0 and ask >= bid and math.isfinite(ts) and math.isfinite(bid) and math.isfinite(ask):
                        ticks.append(Tick(ts, bid, ask))
                    else:
                        bad += 1
                except (json.JSONDecodeError, KeyError, TypeError, ValueError, OverflowError):
                    bad += 1
    except _HistoryLimitExceeded:
        raise
    except OSError as exc:
        raise ValueError(f"خواندن فایل {fp.name} ناموفق بود: {exc}") from None

    try:
        bin_p.parent.mkdir(parents=True, exist_ok=True)
        arr = array("d")
        for t in ticks:
            arr.extend((t.ts, t.bid, t.ask))
        tmp_b = Path(str(bin_p) + ".tmp")
        tmp_b.write_bytes(arr.tobytes())
        os.replace(tmp_b, bin_p)
        meta_p.write_text(
            json.dumps({"size": st.st_size, "mtime_ns": st.st_mtime_ns, "n": len(ticks), "bad": bad}),
            encoding="utf-8",
        )
    except OSError:
        pass
    return ticks, bad


basket_cache: dict[str, object] = {}
bar_cache: dict[str, object] = {}


class State:
    ticks: list[Tick] | None = None
    filename = ""
    source_files: list[str] = []
    load_stats: list[dict] = []
    last_replay: dict | None = None
    last_seconds = 0
    loaded_at = 0.0
    days_dir: Path | None = None
    settings_dir: Path | None = None
    commit: str = ""
    started_at: float = 0.0
    seams: list[tuple[float, bool]] = []
    history_index: dict[str, object] | None = None
    loading = True
    load_progress = ""
    load_error = ""
    searched: list[str] = []
    max_ticks = MAX_LOCAL_TICKS
    manual_override = False
    home_dir: Path | None = None
    tick_files: list[Path] = []
    tick_dirs: list[Path] = []
    history_paths: dict[str, Path] = {}
    idle_hint = ""
    scalp_cache: dict = {}



class _BasketError(Exception):
    """Raised by Handler._basket_context when there is nothing to run on."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# ─── پنجرهٔ بومی فایل برای ذخیره/باز کردن ستینگ ───────────────────────────────
# مرورگر داخل iframe (یا مرورگری که File System Access ندارد) نمی‌تواند پنجرهٔ فایل باز کند.
# سرور روی همین رایانهٔ دسکتاپ بالا آمده، پس خودش یک پنجرهٔ واقعی GTK/KDE/Tk باز می‌کند و
# همان فایل را می‌نویسد یا می‌خواند؛ نتیجه (مسیر کامل) به مرورگر برگردانده می‌شود.


def _dialog_env_ok() -> bool:
    forced = os.environ.get("CANDLE_DIALOG", "").strip().lower()
    if forced in ("0", "off", "no", "false"):
        return False
    if forced in ("1", "on", "yes", "true"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or sys.platform in ("win32", "darwin"))


def _tk_command(kind: str, suggested: Path) -> list[str] | None:
    tk_script = (
        "import sys\n"
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
        "p = filedialog.%s(%s)\n"
        "print(p or '')\n"
    ) % (
        "asksaveasfilename" if kind == "save" else "askopenfilename",
        ("initialdir=%r, initialfile=%r, defaultextension='.json', filetypes=[('JSON', '*.json')]"
         % (str(suggested.parent), suggested.name)) if kind == "save"
        else ("initialdir=%r, filetypes=[('JSON', '*.json')]" % str(suggested.parent)),
    )
    try:
        import tkinter  # noqa: F401  (فقط برای اینکه بدانیم Tk نصب است)
    except Exception:
        return None
    return [sys.executable, "-c", tk_script]


def _dialog_attempts(kind: str, suggested: Path) -> list[tuple[list[str], str]]:
    """همهٔ تلاش‌ها به ترتیب؛ اولین پنجره‌ای که کاربر تأیید کند برنده است.

    برای ذخیره، اگر نسخهٔ zenity گزینه‌ای را نپذیرفت، همان پنجره بدون آن گزینه باز می‌شود
    (به‌جای اینکه صامت به «ذخیره روی دیسک» سقوط کند).
    """
    title = "ذخیرهٔ ستینگ اسکالپ" if kind == "save" else "باز کردن ستینگ اسکالپ"
    out: list[tuple[list[str], str]] = []
    if shutil.which("zenity"):
        if kind == "save":
            out += [
                (["zenity", "--file-selection", "--save", "--confirm-overwrite",
                  f"--title={title}", f"--filename={suggested}"], "zenity"),
                (["zenity", "--file-selection", "--save",
                  f"--title={title}", f"--filename={suggested}"], "zenity"),
                (["zenity", "--file-selection",
                  f"--title={title}", f"--filename={suggested.parent}"], "zenity"),
            ]
        else:
            out.append((["zenity", "--file-selection", f"--title={title}",
                         f"--filename={suggested.parent}", "--file-filter=JSON | *.json"], "zenity"))
        return out
    if shutil.which("kdialog"):
        if kind == "save":
            out.append((["kdialog", "--getsavefilename", str(suggested), "*.json"], "kdialog"))
        else:
            out.append((["kdialog", "--getopenfilename", str(suggested.parent), "*.json"], "kdialog"))
        return out
    cmd = _tk_command(kind, suggested)
    if cmd:
        out.append((cmd, "tk"))
    return out


def _dialog_command(kind: str, suggested: Path) -> tuple[list[str] | None, str]:
    """فرمان اولِ پنجرهٔ بومی (برای نمایش وضعیت در UI)."""
    attempts = _dialog_attempts(kind, suggested)
    if not attempts:
        return None, "none"
    return attempts[0]


def _dialog_log(msg: str) -> None:
    print(f"[settings-dialog] {msg}", flush=True)


def _native_file_dialog(kind: str, suggested: Path) -> dict:
    """پنجرهٔ بومی را باز می‌کند و {ok, path|error|cancelled, how, detail} برمی‌گرداند."""
    if not _dialog_env_ok():
        _dialog_log(f"{kind}: skipped (no DISPLAY/WAYLAND and CANDLE_DIALOG not forcing)")
        return {"ok": False, "how": "no-gui", "error": "no-dialog",
                "detail": "DISPLAY/WAYLAND خالی است؛ سرور را از ترمینال دسکتاپ اجرا کن"}
    attempts = _dialog_attempts(kind, suggested)
    if not attempts:
        _dialog_log(f"{kind}: no dialog tool (zenity/kdialog/tk all missing)")
        return {"ok": False, "how": "none", "error": "no-dialog",
                "detail": "zenity/kdialog/Tk هیچ‌کدام نصب نیست (sudo apt install zenity)"}
    last: dict = {"ok": False, "how": attempts[0][1], "error": "no-dialog", "detail": ""}
    for cmd, how in attempts:
        _dialog_log(f"{kind}: {' '.join(cmd[:4])} …")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.SubprocessError) as exc:
            _dialog_log(f"{kind}: failed to run {how}: {exc}")
            last = {"ok": False, "how": how, "error": f"dialog failed: {exc}", "detail": str(exc)}
            continue
        err = (proc.stderr or "").strip().splitlines()
        detail = err[-1][:300] if err else ""
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        picked = lines[-1] if lines else ""
        _dialog_log(f"{kind}: exit={proc.returncode} path={picked!r} stderr={detail!r}")
        if proc.returncode == 0 and picked:
            return {"ok": True, "how": how, "path": picked}
        if proc.returncode == 1 and not detail:
            # کاربر خودش پنجره را بست
            return {"ok": False, "how": how, "cancelled": True}
        last = {"ok": False, "how": how, "error": f"{how} exit {proc.returncode}", "detail": detail}
    return last


class Handler(BaseHTTPRequestHandler):
    def _basket_context(self, payload: dict) -> dict:
        """Ticks + minute bars for the basket engine, cached per data window.

        Shared by /api/basket and /api/basket-gradient so both always run on exactly
        the same data as the chart above them.
        """
        from trade_mcp import countertrend_basket as basket

        settings = payload.get("settings") if isinstance(payload.get("settings"), dict) else {}
        dfrom = str(payload.get("from") or "") or None
        dto = str(payload.get("to") or "") or None
        # The basket engine reads the 1-second quote files at full resolution
        # (State.ticks is capped at 2M rows, which would silently truncate a 6+
        # month window and break parity with the research lab).
        files = [str(item) for item in (State.tick_files or discover_local_tick_files(
            home=State.home_dir, extra_dirs=State.tick_dirs or None,
            only_extra_dirs=bool(State.tick_dirs)))]
        # "auto" = whatever the user is looking at.
        source = str(payload.get("source") or "auto")
        if source == "files":
            mode = "files" if files else ""
        elif source == "ticks":
            mode = "ticks" if State.ticks else ""
        else:
            mode = "ticks" if (State.manual_override and State.ticks) else (
                "files" if files else ("ticks" if State.ticks else ""))
        if not mode:
            raise _BasketError(409, "no ticks loaded in the studio and no tick files "
                                    "found for the basket engine")
        key = (mode, tuple(files), dfrom, dto, len(State.ticks or ()),
               float(State.ticks[0].ts) if mode == "ticks" and State.ticks else 0.0,
               float(State.ticks[-1].ts) if mode == "ticks" and State.ticks else 0.0)
        if basket_cache.get("key") != key:
            if mode == "files":
                b_ts, b_bid, b_ask = basket.load_points(files, dfrom=dfrom, dto=dto)
                dated = all(basket._DAY_IN_NAME.search(Path(item).name) for item in files)
            else:  # ticks imported by hand in the UI (day files already filtered there)
                b_ts = [float(t.ts) for t in State.ticks or ()]
                b_bid = [float(t.bid) for t in State.ticks or ()]
                b_ask = [float(t.ask) for t in State.ticks or ()]
                dated = False
            if len(b_ts) == 0:
                raise _BasketError(409, "no ticks inside the requested window")
            basket_cache.clear()
            basket_cache.update(key=key, ts=b_ts, bid=b_bid, ask=b_ask, dated=dated)
            bar_cache.clear()
        ts, bid, ask = basket_cache["ts"], basket_cache["bid"], basket_cache["ask"]
        if bar_cache.get("key") != key:
            bar_cache.update(key=key, bars=basket.minute_bars(
                ts, bid, ask,
                dfrom=None if basket_cache["dated"] else dfrom,
                dto=None if basket_cache["dated"] else dto,
            ))
        bars = bar_cache["bars"]
        meta = {
            "from": dfrom,
            "to": dto,
            "ticks": int(len(ts)),
            "minutes": int(len(bars["C"])),
            "bars": int(basket.count_bars(bars)),
            "first_bar": int(bars["m0"]),
            "first_day": bars["day"][0],
            "last_day": bars["day"][-1],
            "source_files": files if mode == "files" else ["(imported ticks)"],
            "source": mode,
            "orders": 0,
        }
        return {"settings": settings, "ts": ts, "bid": bid, "ask": ask, "bars": bars, "meta": meta}

    server_version = "CandleReplayStudio/1.0"

    def log_message(self, _fmt: str, *_args: object) -> None:
        pass

    def _send(self, status: int, body: str | bytes, content_type: str = "application/json") -> None:
        payload = body.encode("utf-8") if isinstance(body, str) else body
        if status >= 400:
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status >= 400:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def _read_body(self, length: int) -> bytes:
        """Read exactly Content-Length bytes before writing any response (avoids TCP RST/BrokenPipe)."""
        parts: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 1024 * 1024))
            if not chunk:
                break
            parts.append(chunk)
            remaining -= len(chunk)
        return b"".join(parts)

    def _json(self, status: int, data: object) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            try:
                self._send(200, PAGE.read_text(encoding="utf-8"), "text/html; charset=utf-8")
            except OSError as exc:
                self._json(500, {"error": str(exc)})
        elif path == "/api/status":
            if State.loading:
                self._json(200, {
                    "loaded": False, "loading": True, "progress": State.load_progress,
                    "ticks": 0, "orders": 0, "timeframes": list(TIMEFRAMES),
                    "searched": State.searched, "load_error": State.load_error, "idle_hint": "",
                })
                return
            ticks = State.ticks or []
            self._json(200, {
                "loaded": bool(ticks), "loading": False, "filename": State.filename,
                "source_files": State.source_files, "load_stats": State.load_stats,
                "searched": State.searched, "load_error": State.load_error,
                "idle_hint": "" if ticks else State.idle_hint,
                "ticks": len(ticks), "first_ts": ticks[0].ts if ticks else None,
                "last_ts": ticks[-1].ts if ticks else None,
            "timeframes": list(TIMEFRAMES), "orders": 0,
        })
        elif path.startswith("/api/candles"):
            query = parse_qs(urlparse(self.path).query)
            timeframe = (query.get("tf") or ["M1"])[0]
            if timeframe not in TIMEFRAMES:
                self._json(400, {"error": "unsupported timeframe"})
                return
            if not State.ticks:
                self._json(409, {"error": "no local Alpari bid/ask ticks discovered"})
                return
            bars = aggregate_ticks(State.ticks, TIMEFRAMES[timeframe])
            self._json(200, {
                "timeframe": timeframe,
                "timeframe_seconds": TIMEFRAMES[timeframe],
                "candles": [bar.payload() for bar in bars],
            })
        elif path == "/api/version":
            _, tool = _dialog_command("save", Path.home() / "x.json")
            self._json(200, {
                "commit": State.commit,
                "started_at": State.started_at,
                "settings_dir": str((State.settings_dir or (Path.home() / "candle-replay-settings")).resolve()),
                "dialog_tool": tool,
                "display": os.environ.get("DISPLAY", ""),
            })
        elif path == "/api/settings/dialog-status":
            _, tool = _dialog_command("save", Path.home() / "x.json")
            self._json(200, {
                "gui": _dialog_env_ok(),
                "display": os.environ.get("DISPLAY", ""),
                "wayland": os.environ.get("WAYLAND_DISPLAY", ""),
                "tool": tool,
                "forced": os.environ.get("CANDLE_DIALOG", ""),
                "settings_dir": str((State.settings_dir or (Path.home() / "candle-replay-settings")).resolve()),
            })
        elif path == "/api/settings/list":
            root = (State.settings_dir or (Path.home() / "candle-replay-settings")).resolve()
            files = sorted(root.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True) if root.is_dir() else []
            self._json(200, {
                "dir": str(root),
                "files": [{"name": f.name, "bytes": f.stat().st_size,
                           "saved_at": f.stat().st_mtime} for f in files if f.is_file()],
            })
        elif path == "/api/export-days":
            root = (State.days_dir or (Path.home() / "candle-replay-days")).resolve()
            files = sorted(root.glob("*.json")) if root.is_dir() else []
            self._json(200, {
                "dir": str(root),
                "files": [
                    {"name": f.name, "bytes": f.stat().st_size, "url": f"/api/export-days/{f.name}"}
                    for f in files
                ],
            })
        elif path.startswith("/api/export-days/"):
            root = (State.days_dir or (Path.home() / "candle-replay-days")).resolve()
            name = path.rsplit("/", 1)[-1]
            if not name or "/" in name or ".." in name or not name.endswith(".json"):
                self._json(400, {"error": "invalid file name"})
                return
            target = (root / name).resolve()
            if target.parent != root or not target.is_file():
                self._json(404, {"error": "day file not found"})
                return
            try:
                blob = target.read_bytes()
            except OSError as exc:
                self._json(500, {"error": str(exc)})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(blob)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(blob)
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            limit = 64 * 1024 * 1024 if path.path == "/api/import-history" else 64 * 1024
            if length < 0:
                raise ValueError("invalid Content-Length")
            raw_body = self._read_body(min(length, limit))
            if length > limit:
                self.close_connection = True
                self._json(413, {"error": "request too large"})
                return
            if path.path == "/api/replay":
                if not State.ticks:
                    self._json(409, {"error": "no local Alpari bid/ask ticks discovered"})
                    return
                payload = json.loads(raw_body or b"{}")
                timeframe = str(payload.get("timeframe", "M1"))
                if timeframe not in TIMEFRAMES:
                    raise ValueError("unsupported timeframe")
                settings = _parse_settings(payload)
                stream_extra = {}
                if "tick_enabled" in payload:
                    stream_extra["tick_enabled"] = bool(payload.get("tick_enabled"))
                speed_payload = payload.get("speed_settings")
                if isinstance(speed_payload, dict) and speed_payload:
                    stream_extra["speed_settings"] = _parse_settings(speed_payload)
                same_payload = payload.get("same_settings")
                if isinstance(same_payload, dict) and same_payload:
                    stream_extra["same_settings"] = _parse_settings(same_payload)
                cross_payload = payload.get("cross_settings")
                if cross_payload is not None:
                    stream_extra["cross_settings"] = _parse_settings(cross_payload)
                cfar_payload = payload.get("cfar_settings")
                if cfar_payload is not None:
                    stream_extra["cfar_settings"] = _parse_settings(cfar_payload)
                stream_extra["seam_reset_ts"] = [ts for ts, cont in (State.seams or []) if not cont]
                result = timeframe_matrix(State.ticks, seconds=TIMEFRAMES[timeframe], **settings, **stream_extra)
                State.last_replay = result
                State.last_seconds = TIMEFRAMES[timeframe]
                result.update({"timeframe": timeframe, "filename": State.filename, "source_files": State.source_files, "orders": 0,
                               "seams": [{"ts": ts, "continuous": cont} for ts, cont in (State.seams or [])]})
                self._json(200, result)
            elif path.path == "/api/scalp":
                # موتور اسکالپ EMA10/EMA20 (قانون رنگ‌بندی M2) — نتیجه روی همان تیک‌های بارگذاری‌شده
                if not State.ticks:
                    self._json(409, {"error": "no local Alpari bid/ask ticks discovered"})
                    return
                try:
                    payload = json.loads(raw_body or b"{}")
                    result = scalp_motor.run_payload(State.ticks, scalp_motor.with_default_exits(payload), State.scalp_cache)
                except (ValueError, TypeError) as exc:
                    self._json(400, {"error": str(exc)})
                    return
                self._json(200, result)
            elif path.path == "/api/basket":
                # works with or without numpy (pure-python fallback inside the module)
                from trade_mcp import countertrend_basket as basket

                try:
                    ctx = self._basket_context(json.loads(raw_body or b"{}"))
                except _BasketError as exc:
                    self._json(exc.status, {"error": exc.message})
                    return
                trades = basket.simulate(ctx["bars"], ctx["settings"])
                result = basket.report(trades, ctx["settings"])
                result.update(ctx["meta"])
                result["trades"] = [{k: t[k] for k in ("date", "hour", "dir", "legs", "lots",
                                                       "pnl", "reason", "mae", "mfe", "dur",
                                                       "sig0", "depth_sig", "entry_z",
                                                       "entry_ts", "exit_ts", "entry_px",
                                                       "exit_px", "stop_px", "legs_px")}
                                    for t in trades]
                self._json(200, result)
            elif path.path == "/api/basket-gradient":
                # "does the smoothed MA2 gradient say anything about the baskets?"
                from trade_mcp import basket_gradient
                from trade_mcp import countertrend_basket as basket

                payload = json.loads(raw_body or b"{}")
                try:
                    ctx = self._basket_context(payload)
                except _BasketError as exc:
                    self._json(exc.status, {"error": exc.message})
                    return
                trades = basket.simulate(ctx["bars"], ctx["settings"])
                grad = payload.get("grad") if isinstance(payload.get("grad"), dict) else {}
                analysis = basket_gradient.report(trades, ctx["ts"], ctx["bid"], ctx["ask"], grad)
                tot = basket.summary(trades)
                analysis["basket"] = {"baskets": tot["baskets"], "win_rate": tot["win_rate"],
                                      "net": round(tot["net"], 2), "pf": tot["pf"]}
                analysis["meta"] = ctx["meta"]
                self._json(200, analysis)
            elif path.path == "/api/ali-filter":
                # «فیلتر علی»: lot per basket from the slope of the average MA2 gradient
                from trade_mcp import ali_filter, basket_gradient
                from trade_mcp import countertrend_basket as basket

                payload = json.loads(raw_body or b"{}")
                try:
                    ctx = self._basket_context(payload)
                except _BasketError as exc:
                    self._json(exc.status, {"error": exc.message})
                    return
                trades = basket.simulate(ctx["bars"], ctx["settings"])
                grad = payload.get("grad") if isinstance(payload.get("grad"), dict) else {}
                grad.setdefault("ma2_n", 1000)
                grad.setdefault("g2_n", 4)
                grad.setdefault("ga2_w", 5000)
                grad.setdefault("slope_n", 100)
                feats = basket_gradient.report(trades, ctx["ts"], ctx["bid"], ctx["ask"], grad)
                rows = [{"date": trade.get("date"), "pnl": float(trade["pnl"]),
                         "legs": trade.get("legs", 1), "dir": trade.get("dir"),
                         "entry_ts": trade.get("entry_ts"), "reason": trade.get("reason"),
                         "slope": feat.get("slope"), "grad": feat.get("grad")}
                        for trade, feat in zip(trades, feats["rows"])]
                ali = payload.get("ali") if isinstance(payload.get("ali"), dict) else {}
                tot = basket.summary(trades)
                summary = {"baskets": tot["baskets"], "win_rate": tot["win_rate"],
                           "net": round(tot["net"], 2), "pf": tot["pf"]}
                if ali.get("train") or ali.get("train_count"):
                    cfg = dict(ali)
                    cfg.pop("all", None)
                    plan = ali_filter.plan_train(rows, cfg)
                    plan["basket"] = summary
                    plan["grad_params"] = feats["params"]
                    plan["meta"] = ctx["meta"]
                    self._json(200, plan)
                    return
                if ali.get("all"):
                    # one call, all four variants: quintile/monotone x walkforward/insample
                    plans = {}
                    for rule in ("quintile", "monotone"):
                        for mode in ("walkforward", "insample"):
                            cfg = dict(ali)
                            cfg.update(rule=rule, mode=mode)
                            cfg.pop("all", None)
                            plans[f"{rule}_{mode}"] = ali_filter.plan(rows, cfg)
                    self._json(200, {"plans": plans, "basket": summary,
                                     "grad_params": feats["params"], "meta": ctx["meta"]})
                    return
                plan = ali_filter.plan(rows, ali)
                plan["basket"] = summary
                plan["grad_params"] = feats["params"]
                plan["meta"] = ctx["meta"]
                self._json(200, plan)
            elif path.path == "/api/basket/defaults":
                from trade_mcp import countertrend_basket as basket

                self._json(200, {
                    "settings": basket.DEFAULT_SETTINGS,
                    "presets": [
                        {"name": "optimal (section 29)", "settings": basket.DEFAULT_SETTINGS},
                    ],
                })
            elif path.path == "/api/motors":
                if not State.ticks:
                    self._json(409, {"error": "no local Alpari bid/ask ticks discovered"})
                    return
                from trade_mcp.motors import run_motors

                payload = json.loads(raw_body or b"{}")
                motors_cfg = payload.get("motors")
                if not isinstance(motors_cfg, list) or not motors_cfg:
                    raise ValueError("motors must be a non-empty list")
                contract_value = float(payload.get("contract_value") or 100.0)
                seam_reset = [ts for ts, cont in (State.seams or []) if not cont]
                # Motors trade on the tick-second stream (last quote per
                # second) -- the stream the user's CFAR tab runs on. On raw
                # quotes the gradient-sum gates are scaled ~3-7x smaller and
                # never open (verified on 2026-09-18 raw vs 1s).
                results = run_motors(
                    State.ticks, motors_cfg,
                    seam_reset_ts=seam_reset,
                    contract_value=contract_value,
                    one_second=True,
                )
                _ticks = State.ticks
                _step = max(1, len(_ticks) // 2000)
                _sample = [float(_ticks[i].ts) for i in range(0, len(_ticks), _step)]
                _gaps = sorted(b - a for a, b in zip(_sample, _sample[1:]))
                stream_diag = {
                    "raw_rows": len(_ticks),
                    "ts_first": _sample[0] if _sample else None,
                    "ts_last": _sample[-1] if _sample else None,
                    "span_seconds": (_sample[-1] - _sample[0]) if len(_sample) > 1 else 0,
                    "median_gap_sample": _gaps[len(_gaps) // 2] if _gaps else None,
                    "segments": len(seam_reset) + 1,
                }
                self._json(200, {
                    "motors": results,
                    "stream_diag": stream_diag,
                    "filename": State.filename,
                    "source_files": State.source_files,
                    "seams": [{"ts": ts, "continuous": cont} for ts, cont in (State.seams or [])],
                })
            elif path.path == "/api/report":
                if not State.ticks:
                    self._json(409, {"error": "no local Alpari bid/ask ticks discovered"})
                    return
                payload = json.loads(raw_body or b"{}")
                settings = _parse_settings(payload)
                requested = payload.get("timeframes") or ["M1", "M5", "M15", "M30"]
                timeframes = [str(tf) for tf in requested]
                rows = report_matrix(State.ticks, timeframes=timeframes, settings=settings)
                hours = hour_range_rows(State.ticks)
                ticks = State.ticks
                sample = ticks[::max(1, len(ticks) // 1000)]
                spreads = sorted(tick.ask - tick.bid for tick in sample)
                stats = {
                    "files": len(State.source_files),
                    "unique_quotes": len(ticks),
                    "first_ts": ticks[0].ts,
                    "last_ts": ticks[-1].ts,
                    "spread_mean": sum(spreads) / len(spreads),
                    "spread_p50": spreads[len(spreads) // 2],
                    "spread_p90": spreads[int(len(spreads) * 0.9)],
                    "duplicates": sum(item["duplicates"] for item in State.load_stats),
                    "bad_lines": sum(item["bad_lines"] for item in State.load_stats),
                }
                self._json(200, {
                    "rows": rows, "hours": hours, "stats": stats,
                    "settings": {k: (sorted(v) if isinstance(v, set) else v) for k, v in settings.items()},
                    "orders": 0,
                })
            elif path.path == "/api/optimize":
                if not State.ticks:
                    self._json(409, {"error": "no local Alpari bid/ask ticks discovered"})
                    return
                payload = json.loads(raw_body or b"{}")
                settings = _parse_settings(payload)
                grid_raw = payload.get("grid")
                if not isinstance(grid_raw, dict) or not grid_raw:
                    raise ValueError("grid must be a non-empty object of parameter -> list of values")
                grid: dict[str, list] = {}
                for name, values in grid_raw.items():
                    if not isinstance(name, str) or not isinstance(values, list) or not values:
                        raise ValueError(f"grid[{name!r}] must be a non-empty list of values")
                    grid[name] = values
                tf = str(payload.get("timeframe", "M1"))
                if tf not in TIMEFRAMES:
                    raise ValueError("unsupported timeframe")
                result = optimize_settings(
                    State.ticks,
                    timeframes=[tf],
                    grid=grid,
                    base=settings,
                    objective=str(payload.get("objective", "net")),
                    min_trades=int(payload.get("min_trades", 10)),
                    min_days=int(payload.get("min_days", 0)),
                    time_budget_seconds=float(payload.get("time_budget_seconds", 300)),
                )
                result["orders"] = 0
                self._json(200, result)
            elif path.path == "/api/selection":
                if not State.ticks:
                    self._json(409, {"error": "load a data file first"})
                    return
                payload = json.loads(raw_body or b"{}")
                data = selection_payload(
                    State.ticks,
                    State.last_replay,
                    start_ts=float(payload.get("start_ts")),
                    end_ts=float(payload.get("end_ts")),
                    timeframe_seconds=int(payload.get("timeframe_seconds") or State.last_seconds or 60),
                    max_quotes=500_000,
                    lookback_ticks=int(payload.get("lookback_ticks") or 0),
                )
                data["seams"] = [{"ts": ts, "continuous": cont} for ts, cont in (State.seams or [])]
                self._json(200, data)
            elif path.path == "/api/export-days":
                if not State.ticks:
                    self._json(409, {"error": "no local Alpari bid/ask ticks discovered"})
                    return
                root = (State.days_dir or (Path.home() / "candle-replay-days")).resolve()
                root.mkdir(parents=True, exist_ok=True)
                days: dict[str, list[Tick]] = {}
                for tick in State.ticks:
                    day = datetime.fromtimestamp(tick.ts, tz=timezone.utc).date().isoformat()
                    days.setdefault(day, []).append(tick)
                written = []
                for day in sorted(days):
                    day_ticks = days[day]
                    target = root / f"{day}.json"
                    blob = {
                        "date": day,
                        "source": "CandleReplayStudio",
                        "ticks": [[tick.ts, tick.bid, tick.ask] for tick in day_ticks],
                        "candles": {
                            tf: [bar.payload() for bar in aggregate_ticks(day_ticks, seconds)]
                            for tf, seconds in TIMEFRAMES.items()
                        },
                    }
                    target.write_text(
                        json.dumps(blob, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8",
                    )
                    written.append({"date": day, "ticks": len(day_ticks), "file": target.name})
                self._json(200, {"dir": str(root), "days": written, "total_ticks": len(State.ticks)})
            elif path.path == "/api/history":
                root = (State.days_dir or (Path.home() / "candle-replay-days")).resolve()
                root.mkdir(parents=True, exist_ok=True)
                other = root / "other"
                entries: list[dict[str, object]] = []
                moved: list[str] = []
                suffixes = {".json", ".csv", ".jsonl", ".txt", ".gz", ".dat"}
                for fp in sorted(root.iterdir()):
                    if not fp.is_file() or fp.suffix.lower() not in suffixes:
                        continue
                    docs: list[list[Tick]] = []
                    try:
                        raw = fp.read_bytes()
                        if raw[:2] == b"\x1f\x8b":
                            raw = gzip.decompress(raw)
                        docs = _history_docs(raw.decode("utf-8-sig", errors="replace"))
                    except Exception:
                        docs = []
                    if not docs:
                        # files without any usable tick do not belong in the app folder
                        other.mkdir(exist_ok=True)
                        try:
                            fp.replace(other / fp.name)
                            moved.append(fp.name)
                        except OSError:
                            pass
                        continue
                    for di, doci in enumerate(docs):
                        entries.append({
                            "file": fp.name, "doc": di,
                            "start": doci[0].ts, "end": doci[-1].ts, "ticks": len(doci),
                            "date": datetime.fromtimestamp(doci[0].ts, tz=timezone.utc).date().isoformat(),
                        })
                home = (State.home_dir or Path.home()).resolve()
                ext_entries, used_roots, path_map = scan_external_history(home, State.tick_dirs)
                entries.extend(ext_entries)
                State.history_paths = path_map
                entries.sort(key=lambda e: (float(e["start"]), str(e["file"]), int(e["doc"])))
                other_files = sorted(fp.name for fp in other.iterdir() if fp.is_file()) if other.is_dir() else []
                self._json(200, {"dir": str(root), "entries": entries, "moved": moved,
                                 "other_dir": str(other), "other_files": other_files,
                                 "indexed_roots": used_roots})
            elif path.path == "/api/settings/save-dialog":
                # پنجرهٔ ذخیرهٔ واقعیِ سیستم (همان رایانه‌ای که سرور رویش است) + نوشتن فایل
                payload = json.loads(raw_body or b"{}")
                blob = payload.get("settings")
                if not isinstance(blob, dict):
                    raise ValueError("settings must be an object")
                root = (State.settings_dir or (Path.home() / "candle-replay-settings")).resolve()
                root.mkdir(parents=True, exist_ok=True)
                default_name = str(payload.get("name") or "").strip() or datetime.now(timezone.utc).strftime(
                    "candle-settings-%Y-%m-%d-%H%M%S.json")
                if "/" in default_name or ".." in default_name:
                    raise ValueError("invalid file name")
                res = _native_file_dialog("save", root / default_name)
                if not res.get("ok"):
                    self._json(200, res)  # no-dialog / cancelled → مرورگر راه دیگری را امتحان می‌کند
                    return
                target = Path(res["path"]).expanduser()
                if target.is_dir():
                    # پنجرهٔ ساده فقط پوشه برگرداند → همان نام پیشنهادی داخلش
                    target = target / default_name
                if target.suffix.lower() != ".json":
                    target = target.with_suffix(".json")
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(blob, ensure_ascii=False, indent=2), encoding="utf-8")
                except OSError as exc:
                    raise ValueError(f"cannot write settings: {exc}") from exc
                self._json(200, {"ok": True, "how": res["how"], "path": str(target), "name": target.name})
            elif path.path == "/api/settings/open-dialog":
                # پنجرهٔ باز کردن فایل واقعی + خواندن همان فایل
                payload = json.loads(raw_body or b"{}")
                root = (State.settings_dir or (Path.home() / "candle-replay-settings")).resolve()
                root.mkdir(parents=True, exist_ok=True)
                res = _native_file_dialog("open", root)
                if not res.get("ok"):
                    self._json(200, res)
                    return
                target = Path(res["path"]).expanduser()
                try:
                    data = json.loads(target.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise ValueError(f"cannot read settings: {exc}") from exc
                self._json(200, {"ok": True, "how": res["how"], "path": str(target), "settings": data})
            elif path.path == "/api/settings/load":
                payload = json.loads(raw_body or b"{}")
                name = str(payload.get("name") or "").strip()
                if not name or "/" in name or "\\" in name or ".." in name or not name.endswith(".json"):
                    raise ValueError("invalid file name")
                root = (State.settings_dir or (Path.home() / "candle-replay-settings")).resolve()
                target = (root / name).resolve()
                if target.parent != root or not target.is_file():
                    self._json(404, {"error": "settings file not found"})
                    return
                try:
                    data = json.loads(target.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise ValueError(f"cannot read settings: {exc}") from exc
                self._json(200, {"ok": True, "name": name, "settings": data})
            elif path.path == "/api/settings/save":
                # «ذخیرهٔ ستینگ»: همان فایل JSON روی دیسک همین سرور، تا مرورگرِ داخل iframe هم بتواند ذخیره کند
                payload = json.loads(raw_body or b"{}")
                blob = payload.get("settings")
                if not isinstance(blob, dict):
                    raise ValueError("settings must be an object")
                name = str(payload.get("name") or "").strip()
                if not name:
                    name = datetime.now(timezone.utc).strftime("candle-settings-%Y-%m-%d-%H%M%S.json")
                if not name.endswith(".json"):
                    name += ".json"
                if "/" in name or "\\" in name or ".." in name or name.startswith("."):
                    raise ValueError("invalid file name")
                root = (State.settings_dir or (Path.home() / "candle-replay-settings")).resolve()
                root.mkdir(parents=True, exist_ok=True)
                target = (root / name).resolve()
                if target.parent != root:
                    raise ValueError("invalid file name")
                target.write_text(json.dumps(blob, ensure_ascii=False, indent=2), encoding="utf-8")
                self._json(200, {"ok": True, "path": str(target), "name": target.name, "dir": str(root)})
            elif path.path == "/api/history/load":
                root = (State.days_dir or (Path.home() / "candle-replay-days")).resolve()
                payload = json.loads(raw_body or b"{}")
                items = payload.get("items")
                if not isinstance(items, list) or not items:
                    raise ValueError("items must be a non-empty list of {file, doc}")
                max_gap = float(payload.get("seam_max_gap_s") or 3 * 86400)
                picked: list[tuple[float, list[Tick], str]] = []
                home_for_cache = (State.home_dir or Path.home()).resolve()
                try:
                    counted = 0
                    for it in items:
                        if not isinstance(it, dict):
                            raise ValueError("items must be objects with file and doc")
                        fname = str(it.get("file") or "")
                        di = int(it.get("doc") or 0)
                        mapped = State.history_paths.get(fname)
                        if mapped is not None:
                            budget = State.max_ticks - counted
                            if budget <= 0:
                                raise _HistoryLimitExceeded()
                            ticks_day, bad_day = _read_day_ticks_fast(mapped, budget, home_for_cache)
                            if ticks_day:
                                picked.append((ticks_day[0].ts, ticks_day, mapped.name))
                                counted += len(ticks_day)
                            continue
                        fp = (root / fname).resolve()
                        if not fname or fp.parent != root or not fp.is_file():
                            raise ValueError(f"history file not found: {fname}")
                        raw = fp.read_bytes()
                        if raw[:2] == b"\x1f\x8b":
                            raw = gzip.decompress(raw)
                        docs = _history_docs(raw.decode("utf-8-sig", errors="replace"))
                        if di < 0 or di >= len(docs):
                            raise ValueError(f"doc {di} not in {fname}")
                        picked.append((docs[di][0].ts, docs[di], f"{fname}#{di}"))
                        counted += len(docs[di])
                    if not picked:
                        raise ValueError("روزهای انتخاب‌شده فایل تیک قابل خواندنی نداشتند")
                except _HistoryLimitExceeded:
                    self._json(400, {"error": (
                        f"تیک‌های انتخاب‌شده از سقف حافظهٔ فعلی (--max-ticks = {State.max_ticks:,} تیک) بیشتر شد و قبل از پر شدن حافظه متوقف شد. "
                        "روزهای/ماه‌های کمتری تیک بزن (یک ماه تیک یک‌ثانیه حدود ۱٫۵ میلیون تیک دارد)، یا Studio را با --max-ticks بالاتر اجرا کن."
                    )})
                    return
                picked.sort(key=lambda rec: rec[0])
                stitched: list[Tick] = []
                seams: list[tuple[float, bool]] = []
                for pi, (_t0, ticks_d, _label) in enumerate(picked):
                    if pi > 0:
                        prev_last = stitched[-1].ts if stitched else ticks_d[0].ts
                        gap = ticks_d[0].ts - prev_last
                        seams.append((float(ticks_d[0].ts), gap <= max_gap))
                    stitched.extend(ticks_d)
                stitched.sort(key=lambda tick: tick.ts)
                deduped: list[Tick] = []
                seen: set[tuple[float, float, float]] = set()
                for tick in stitched:
                    key = (tick.ts, tick.bid, tick.ask)
                    if key not in seen:
                        seen.add(key)
                        deduped.append(tick)
                State.ticks = deduped
                State.seams = seams
                State.source_files = [label for _, _, label in picked]
                State.filename = f"history: {len(State.source_files)} بخش"
                State.load_stats = []
                State.last_replay = None
                State.last_seconds = State.last_seconds or 60
                State.manual_override = True
                State.loading = False
                State.idle_hint = ""
                # بازهٔ واقعیِ محتوای هر بخش: نام فایل ممکن است با تاریخ تیک‌های داخلش یکی نباشد
                parts_detail = []
                for _t0, ticks_d, label in picked:
                    name_day = _valid_day_from_name(Path(label).name) or ""
                    content_from = datetime.fromtimestamp(ticks_d[0].ts, timezone.utc).strftime("%Y-%m-%d")
                    content_to = datetime.fromtimestamp(ticks_d[-1].ts, timezone.utc).strftime("%Y-%m-%d")
                    parts_detail.append({
                        "name": label, "ticks": len(ticks_d),
                        "name_day": name_day, "from": content_from, "to": content_to,
                        "mismatch": bool(name_day) and content_from[:7] != name_day[:7],
                    })
                self._json(200, {
                    "ticks": len(deduped), "parts": State.source_files,
                    "parts_detail": parts_detail,
                    "first_ts": deduped[0].ts if deduped else None,
                    "last_ts": deduped[-1].ts if deduped else None,
                    "from": (datetime.fromtimestamp(deduped[0].ts, timezone.utc).strftime("%Y-%m-%d")
                             if deduped else ""),
                    "to": (datetime.fromtimestamp(deduped[-1].ts, timezone.utc).strftime("%Y-%m-%d")
                           if deduped else ""),
                    "mismatched_parts": sum(1 for p in parts_detail if p["mismatch"]),
                    "seams": [{"ts": ts, "continuous": cont} for ts, cont in seams],
                    "seam_max_gap_s": max_gap,
                })
            elif path.path == "/api/import-history":
                payload = json.loads(raw_body or b"{}")
                name = str(payload.get("name") or "history.json")
                bad_lines = 0
                if "payload_b64" in payload:
                    try:
                        raw = base64.b64decode(str(payload["payload_b64"]), validate=True)
                    except (ValueError, TypeError):
                        raise ValueError(f"payload_b64 is not valid base64 for {name}") from None
                    if raw[:2] == b"\x1f\x8b":
                        try:
                            raw = _gunzip_limited(raw)
                        except Exception as exc:
                            raise ValueError(f"could not decompress {name}: {exc}") from None
                    fresh, bad_lines = _parse_history_text(raw.decode("utf-8-sig", errors="replace"), name, State.max_ticks)
                else:
                    triples = payload.get("ticks")
                    if not isinstance(triples, list) or not triples:
                        raise ValueError("payload_b64 or ticks array is required")
                    fresh = []
                    for row in triples:
                        tick = _import_row(row)
                        if tick is None:
                            raise ValueError("tick rows must be [ts, bid, ask]")
                        fresh.append(tick)
                reset = bool(payload.get("reset")) or not State.ticks
                merged = fresh if reset else list(State.ticks) + fresh
                merged.sort(key=lambda tick: tick.ts)
                deduped: list[Tick] = []
                seen: set[tuple[float, float, float]] = set()
                for tick in merged:
                    key = (tick.ts, tick.bid, tick.ask)
                    if key not in seen:
                        seen.add(key)
                        deduped.append(tick)
                if len(deduped) > State.max_ticks:
                    raise ValueError(
                        f"total unique ticks ({len(deduped):,}) exceeds --max-ticks ({State.max_ticks:,}) — "
                        f"سرور را با --max-ticks بالاتر اجرا کن"
                    )
                # Success: claim manual control so the background scanner never overwrites manual files.
                State.ticks = deduped
                State.seams = []
                State.source_files = [name] if reset else [*State.source_files, name]
                State.filename = f"imported history: {len(State.source_files)} file(s)"
                prev_stats = [] if reset else list(State.load_stats or [])
                State.load_stats = [*prev_stats, {"path": name, "quotes": len(fresh), "bad_lines": bad_lines, "duplicates": len(merged) - len(deduped)}]
                State.last_replay = None
                State.last_seconds = 0
                State.manual_override = True
                State.loading = False
                State.load_error = ""
                State.load_progress = ""
                self._json(200, {
                    "ticks": len(State.ticks),
                    "first_ts": State.ticks[0].ts if State.ticks else None,
                    "last_ts": State.ticks[-1].ts if State.ticks else None,
                    "files": State.source_files,
                    "bad_lines": bad_lines,
                })
            else:
                self._json(404, {"error": "not found"})
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
            self._json(400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # keep failures visible, never pretend a blank result is valid
            self._json(500, {"error": f"replay failed: {exc}"})


def _progress_factory(paths: list[Path]):
    counter = {"n": 0}
    def _progress(path: Path) -> None:
        counter["n"] += 1
        State.load_progress = f"[{counter['n']}/{len(paths)}] {path.name}"
        print(State.load_progress, flush=True)
    return _progress


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline one-candle replay viewer (read-only; ORDERS=0)")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--home", type=Path, default=Path.home(), help="home directory to scan (normally auto-detected)")
    parser.add_argument("--tick-dir", dest="tick_dirs", action="append", type=Path, default=[],
                        help="folder with tick files to scan (repeatable). When given, ONLY these folders (and their symbol subfolders) are auto-scanned")
    parser.add_argument("--symbol", default="XAUUSD_i",
                        help="symbol to discover during scanning (default XAUUSD_i; pass all to disable symbol filter)")
    parser.add_argument("--tick-file", dest="tick_files", action="append", type=Path, default=[],
                        help="specific tick file (.jsonl/.jsonl.gz/.csv/...) to load first (repeatable)")
    parser.add_argument("--max-ticks", type=int, default=MAX_LOCAL_TICKS,
                        help=f"unique-quote safety cap when loading local files (default {MAX_LOCAL_TICKS:,})")
    args = parser.parse_args()
    if args.max_ticks <= 0:
        parser.error("--max-ticks must be positive")
    State.days_dir = args.home / "candle-replay-days"
    State.settings_dir = Path(os.environ.get("CANDLE_SETTINGS_DIR")
                              or (args.home / "candle-replay-settings"))
    State.started_at = time.time()
    try:
        State.commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, text=True, timeout=10,
        ).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        State.commit = "unknown"
    State.home_dir = args.home.expanduser()
    State.tick_dirs = list(args.tick_dirs or [])
    State.max_ticks = args.max_ticks
    State.searched = [str(d.expanduser()) for d in args.tick_dirs] if args.tick_dirs else [str(d) for d in discovery_search_paths(args.home)]
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    shown_url_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    print(f"Candle Replay Studio · read-only · ORDERS=0 · http://{shown_url_host}:{args.port}", flush=True)
    print(f"Searching folders: {', '.join(str(d) for d in args.tick_dirs) if args.tick_dirs else 'auto (standard locations + TRADE_MCP_TICK_DIR)'}", flush=True)

    def _search_roots() -> list[Path]:
        if args.tick_dirs:
            return [d.expanduser() for d in args.tick_dirs]
        return discovery_search_paths(args.home)

    def _explicit_files() -> tuple[list[Path], list[Path]]:
        good: list[Path] = []
        missing: list[Path] = []
        for raw in args.tick_files:
            p = raw.expanduser()
            (good if p.is_file() else missing).append(p.resolve() if p.is_file() else p)
        return good, missing

    def _find_paths() -> list[Path]:
        good_files, _ = _explicit_files()
        found = good_files + discover_local_tick_files(
            args.home, extra_dirs=args.tick_dirs or None, only_extra_dirs=bool(args.tick_dirs),
            symbol=args.symbol,
        )
        return list(dict.fromkeys(found))

    def _load_in_background() -> None:
        missing_reported = False
        while not State.manual_override:
            State.searched = [str(r) for r in _search_roots()]
            paths = _find_paths()
            if paths:
                break
            State.load_error = ""
            if not args.tick_dirs and not args.tick_files:
                ext_ready, used_roots, _pmap = scan_external_history(args.home.expanduser(), None)
                if ext_ready:
                    State.loading = False
                    State.load_progress = ""
                    State.idle_hint = (
                        f"فهرست {len(ext_ready)} روز از ماه‌های دانلودشده آماده است — "
                        "در «توضیحات» (زیر ردیف تب‌ها) ← «تاریخچه» روی ماه یا روزهای دلخواه تیک بزن"
                    )
                    months_dirs = sorted({str(Path(p).parent) for p in [e["file"] for e in ext_ready]})
                    print(
                        f"Ready ({len(months_dirs)} month folder(s) indexed in History tree — not loading ticks until you pick them):",
                        flush=True,
                    )
                    for md in months_dirs[:12]:
                        print(f"  - {md}", flush=True)
                    print("Open the URL above -> «توضیحات» (below the tab row) -> «تاریخچه», then tick a month.", flush=True)
                    return
            good_files, missing_files = _explicit_files()
            miss_txt = (" فایل‌های --tick-file که هنوز نیستند: " + "، ".join(str(p) for p in missing_files[:4])) if missing_files else ""
            State.load_progress = (
                f"دادهٔ تیک {args.symbol} در مسیرهای جست‌وجو پیدا نشد — جست‌وجوی خودکار هر ۵ ثانیه ادامه دارد و نیازی به ری‌استارت نیست. "
                "می‌توانی از تب «توضیحات» با دکمهٔ «انتخاب فایل (چند روز)» فایل‌های .jsonl یا .jsonl.gz تیک را دستی هم وارد کنی، "
                "یا سرور را با --tick-dir <پوشهٔ تیک> اجرا کنی. مسیرهای فعلی: "
                + ("، ".join(State.searched[:6]) or "—") + miss_txt
            )
            if not missing_reported or int(time.time()) % 30 < 5:
                print(f"No local {args.symbol} tick files found yet; re-scanning every 5s (manual upload via UI also works).", flush=True)
            missing_reported = True
            time.sleep(5)
        while not State.manual_override:
            try:
                State.seams = []
                loaded_ticks = load_local_tick_files(
                    paths, max_ticks=args.max_ticks, file_stats=State.load_stats, progress=_progress_factory(paths),
                    cache_dir=args.home / ".tick_cache",
                )
                if State.manual_override:
                    return
                State.ticks = loaded_ticks
                State.tick_files = list(paths)
                used_paths = [str(s["path"]) for s in State.load_stats if s.get("quotes", 0) > 0]
                State.source_files = used_paths or [str(path) for path in paths]
                State.filename = f"{len(used_paths) or len(paths)} local file(s) · {paths[0].parent.name}"
                duplicates = sum(item["duplicates"] for item in State.load_stats)
                bad_lines = sum(item["bad_lines"] for item in State.load_stats)
                print(
                    f"Detected {len(paths)} local file(s), loaded {len(State.ticks):,} unique real quotes; "
                    f"removed {duplicates:,} exact overlaps and skipped {bad_lines:,} damaged lines.",
                    flush=True,
                )
                break
            except ValueError as exc:
                State.load_stats = []
                State.load_error = (
                    f"فایل‌ها پیدا شدند ولی بارگذاری کامل نشد: {exc} — "
                    "اگر علت محدودیت سقف تیک (--max-ticks) است، سرور را با --max-ticks بالاتر (مثلاً 20000000) و بدون فیلترهای اضافی اجرا کن؛ "
                    "هر ۵ ثانیه دوباره تلاش می‌شود یا می‌توانی دستی فایل‌ها را از تب «توضیحات» وارد کنی."
                )
                State.load_progress = State.load_error
                print(f"Local files found but none could be loaded: {exc}; retrying in 5s.", flush=True)
                time.sleep(5)
                paths = _find_paths() or paths
        if not State.manual_override:
            State.loading = False
            State.load_progress = ""
            State.load_error = ""

    threading.Thread(target=_load_in_background, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
